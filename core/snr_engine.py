"""
Motor Multiplataforma de Medición y Estimación de SNR (Signal-to-Noise Ratio) y Piso de Ruido
(core/snr_engine.py) — Wi-Fi & Enterprise Application Telemetry Analyzer.

Soporte nativo Linux y Windows (Zero Pip Dependencies):
- Linux:
  1. `iw dev <iface> survey dump` (piso de ruido real de hardware en canal activo `[in use]`).
  2. `iwconfig <iface>` (`Noise level=-XX dBm`).
  3. `/proc/net/wireless` (columna de ruido del kernel).
  4. Fallback espectral basado en banda + interferencia co-canal/adyacente si el driver no reporta ruido.
- Windows:
  1. Lectura real de RSSI de hardware vía `netsh` (`Rssi : -XX`) y `wlanapi.dll`
     (`WlanQueryInterface` con `wlan_intf_opcode_rssi = 0x10000102`), evitando el tope artificial de -50 dBm.
  2. Lectura de campo `Noise`/`Ruido` si el controlador lo expone en `netsh`.
  3. Modelo espectral RF basado en física 802.11: piso térmico por banda (2.4 / 5 / 6 GHz) +
     suma de potencia en mW de APs vecinos co-canal y adyacentes (2.4 GHz) + divergencia entre
     calidad de enlace del driver (`signal_pct`) y RSSI real de hardware.
"""

import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple


# Umbrales CWNE / Cisco / Aruba de SNR (dB)
def classify_snr(snr_db: Optional[int]) -> Tuple[str, str]:
    """Devuelve (etiqueta_calidad, color_hex) según estándares empresariales CWNE."""
    if snr_db is None:
        return "Sin datos", "#94a3b8"
    if snr_db >= 40:
        return "Excelente", "#10b981"   # Emerald - Máximo MCS / 1024-4096 QAM
    if snr_db >= 25:
        return "Óptimo", "#06b6d4"      # Cyan - Apto VoIP, WMS/PDA, Video
    if snr_db >= 15:
        return "Regular", "#f59e0b"     # Amber - Datos básicos, posibles reintentos
    if snr_db >= 10:
        return "Pobre", "#f97316"       # Orange - Ruido alto, degradación severa
    return "Crítico", "#ef4444"         # Red - Enlace inestable / piso de ruido severo


# ==============================================================================
# Parsers y Colectores Linux (Hardware real primero)
# ==============================================================================

def parse_linux_iw_survey(survey_output: str, target_freq_mhz: int = 0) -> Tuple[Optional[int], Optional[float]]:
    """
    Parsea la salida de `iw dev <iface> survey dump`.
    Retorna `(noise_dbm, channel_busy_pct)` del canal marcado como `[in use]`
    (o el que coincida con `target_freq_mhz`).
    """
    if not survey_output:
        return None, None

    blocks = re.split(r"^\s*Survey data from[^\n]*\n|(?=^\s*frequency:)", survey_output, flags=re.MULTILINE)
    in_use_noise: Optional[int] = None
    in_use_busy: Optional[float] = None
    freq_match_noise: Optional[int] = None
    freq_match_busy: Optional[float] = None

    for blk in blocks:
        if not blk or "frequency:" not in blk:
            continue
        freq_m = re.search(r"frequency:\s*(\d+)\s*MHz(\s*\[in use\])?", blk, re.IGNORECASE)
        if not freq_m:
            continue
        blk_freq = int(freq_m.group(1))
        is_in_use = bool(freq_m.group(2))

        noise_m = re.search(r"noise:\s*(-?\d+)\s*dBm", blk, re.IGNORECASE)
        noise_val: Optional[int] = None
        if noise_m:
            n = int(noise_m.group(1))
            if -120 <= n <= -40:
                noise_val = n

        busy_pct: Optional[float] = None
        act_m = re.search(r"channel active time:\s*(\d+)\s*ms", blk, re.IGNORECASE)
        bsy_m = re.search(r"channel busy time:\s*(\d+)\s*ms", blk, re.IGNORECASE)
        if act_m and bsy_m:
            act_ms = int(act_m.group(1))
            bsy_ms = int(bsy_m.group(1))
            if act_ms > 0:
                busy_pct = round(max(0.0, min(100.0, (bsy_ms / act_ms) * 100.0)), 1)

        if is_in_use and noise_val is not None:
            in_use_noise = noise_val
            in_use_busy = busy_pct
            break
        if target_freq_mhz and blk_freq == int(target_freq_mhz) and noise_val is not None:
            freq_match_noise = noise_val
            freq_match_busy = busy_pct

    if in_use_noise is not None:
        return in_use_noise, in_use_busy
    return freq_match_noise, freq_match_busy


def parse_linux_iwconfig_noise(iwconfig_output: str) -> Optional[int]:
    """Parsea `Noise level=-XX dBm` desde la salida de `iwconfig <iface>`."""
    if not iwconfig_output:
        return None
    m = re.search(r"Noise\s+level\s*[=:]\s*(-?\d+)\s*dBm", iwconfig_output, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        if -120 <= val <= -40:
            return val
    return None


def parse_linux_proc_wireless_noise(proc_content: str, iface: str) -> Optional[int]:
    """
    Parsea `/proc/net/wireless` para la interfaz `iface`.
    Formato típico:
      wlp2s0: 0000   58.  -52.  -92.  0  0  0  0  0  0
    Si el valor está en formato unsigned 8-bit (>128), convierte `val - 256`.
    """
    if not proc_content or not iface:
        return None
    target = iface.strip().lower()
    for line in proc_content.splitlines():
        if ":" not in line:
            continue
        left, right = line.split(":", 1)
        if left.strip().lower() != target:
            continue
        parts = right.split()
        # parts[0]=status, parts[1]=link, parts[2]=level, parts[3]=noise
        if len(parts) >= 4:
            raw_noise = parts[3].rstrip(".")
            try:
                val = int(float(raw_noise))
                if val > 128:
                    val = val - 256
                if -120 <= val <= -40:
                    return val
            except ValueError:
                pass
    return None


def get_linux_hardware_noise(iface: str, freq_mhz: int = 0) -> Tuple[Optional[int], str, Optional[float]]:
    """
    Intenta leer el piso de ruido real desde el hardware Wi-Fi en Linux.
    Retorna `(noise_dbm, source, channel_busy_pct)`.
    """
    if not iface:
        return None, "none", None

    # 1. iw dev <iface> survey dump (nl80211 moderno)
    try:
        out = subprocess.check_output(
            ["iw", "dev", iface, "survey", "dump"],
            text=True,
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        noise, busy_pct = parse_linux_iw_survey(out, target_freq_mhz=freq_mhz)
        if noise is not None:
            return noise, "hardware-iw-survey", busy_pct
    except Exception:
        pass

    # 2. iwconfig <iface> (drivers WEXT / compatibilidad)
    try:
        out = subprocess.check_output(
            ["iwconfig", iface],
            text=True,
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        noise = parse_linux_iwconfig_noise(out)
        if noise is not None:
            return noise, "hardware-iwconfig", None
    except Exception:
        pass

    # 3. /proc/net/wireless (kernel directo, cero subprocesos)
    try:
        if os.path.isfile("/proc/net/wireless"):
            with open("/proc/net/wireless", "r", encoding="utf-8", errors="ignore") as f:
                noise = parse_linux_proc_wireless_noise(f.read(), iface)
            if noise is not None:
                return noise, "hardware-proc-wireless", None
    except Exception:
        pass

    return None, "none", None


def parse_linux_iw_scan_signals(scan_output: str) -> Dict[str, int]:
    """
    Parsea `iw dev <iface> scan dump` y retorna un mapa `{BSSID_UPPER: signal_dbm}`
    con el RSSI real en dBm reportado por el kernel para cada BSS en caché.
    """
    signals: Dict[str, int] = {}
    if not scan_output:
        return signals

    current_bssid: Optional[str] = None
    for line in scan_output.splitlines():
        bss_m = re.match(r"^BSS\s+([0-9a-fA-F:]{17})", line)
        if bss_m:
            current_bssid = bss_m.group(1).upper()
            continue
        if current_bssid:
            sig_m = re.match(r"^\s*signal:\s*(-?\d+(?:\.\d+)?)\s*dBm", line, re.IGNORECASE)
            if sig_m:
                try:
                    dbm = int(round(float(sig_m.group(1))))
                    if -100 <= dbm <= -10:
                        signals[current_bssid] = dbm
                except ValueError:
                    pass
                current_bssid = None
    return signals


def get_linux_iw_scan_signals(iface: str) -> Dict[str, int]:
    """
    Consulta el caché BSS del kernel vía `iw dev <iface> scan dump` (sin requerir root)
    para obtener el RSSI real en dBm de los APs vecinos y evitar la distorsión de % de nmcli.
    """
    if not iface:
        return {}
    try:
        out = subprocess.check_output(
            ["iw", "dev", iface, "scan", "dump"],
            text=True,
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return parse_linux_iw_scan_signals(out)
    except Exception:
        return {}


# ==============================================================================
# Colectores Nativos Windows (wlanapi.dll + netsh)
# ==============================================================================

def parse_windows_netsh_rssi_and_noise(block_text: str) -> Tuple[Optional[int], Optional[int]]:
    """
    Extrae RSSI real en dBm (`Rssi : -66`) y ruido si está presente (`Noise/Ruido : -92`)
    desde un bloque de `netsh wlan show interfaces`.
    """
    if not block_text:
        return None, None

    rssi_val: Optional[int] = None
    rssi_m = re.search(r"(?i)^\s*Rssi\s*:\s*(-?\d+)", block_text, re.MULTILINE)
    if rssi_m:
        v = int(rssi_m.group(1))
        if -120 <= v <= -5:
            rssi_val = v

    noise_val: Optional[int] = None
    noise_m = re.search(r"(?i)^\s*(?:Noise|Ruido|Noise\s+Floor)\s*:\s*(-?\d+)", block_text, re.MULTILINE)
    if noise_m:
        nv = int(noise_m.group(1))
        if -120 <= nv <= -40:
            noise_val = nv

    return rssi_val, noise_val


def get_windows_native_rssi() -> Optional[int]:
    """
    Consulta el RSSI real de hardware en dBm mediante `wlanapi.dll`
    (`WlanQueryInterface` con `wlan_intf_opcode_rssi = 0x10000102`).
    Funciona en Windows 10 y Windows 11 sin dependencias externas.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class WLAN_INTERFACE_INFO(ctypes.Structure):
            _fields_ = [
                ("InterfaceGuid", GUID),
                ("strInterfaceDescription", wintypes.WCHAR * 256),
                ("isState", wintypes.DWORD),
            ]

        class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
            _fields_ = [
                ("dwNumberOfItems", wintypes.DWORD),
                ("dwIndex", wintypes.DWORD),
                ("InterfaceInfo", WLAN_INTERFACE_INFO * 1),
            ]

        WLAN_INTF_OPCODE_RSSI = 0x10000102
        wlanapi = ctypes.windll.wlanapi
        neg = wintypes.DWORD()
        handle = wintypes.HANDLE()
        if wlanapi.WlanOpenHandle(2, None, ctypes.byref(neg), ctypes.byref(handle)) != 0:
            return None
        try:
            pp_list = ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)()
            if wlanapi.WlanEnumInterfaces(handle, None, ctypes.byref(pp_list)) != 0:
                return None
            try:
                cnt = pp_list.contents.dwNumberOfItems
                if cnt == 0:
                    return None
                arr = ctypes.cast(
                    ctypes.addressof(pp_list.contents.InterfaceInfo),
                    ctypes.POINTER(WLAN_INTERFACE_INFO * cnt),
                ).contents
                # Priorizar interfaz en estado conectado (isState == 1)
                ordered = sorted(range(cnt), key=lambda idx: 0 if arr[idx].isState == 1 else 1)
                for idx in ordered:
                    data_size = wintypes.DWORD()
                    p_data = ctypes.c_void_p()
                    opcode_type = wintypes.DWORD()
                    qres = wlanapi.WlanQueryInterface(
                        handle,
                        ctypes.byref(arr[idx].InterfaceGuid),
                        WLAN_INTF_OPCODE_RSSI,
                        None,
                        ctypes.byref(data_size),
                        ctypes.byref(p_data),
                        ctypes.byref(opcode_type),
                    )
                    if qres == 0 and p_data.value:
                        try:
                            val = int(ctypes.cast(p_data, ctypes.POINTER(ctypes.c_long)).contents.value)
                            if -120 <= val <= -5:
                                return val
                        finally:
                            wlanapi.WlanFreeMemory(p_data)
            finally:
                wlanapi.WlanFreeMemory(pp_list)
        finally:
            wlanapi.WlanCloseHandle(handle, None)
    except Exception:
        return None
    return None


# ==============================================================================
# Modelo Espectral RF de Piso de Ruido (Windows y Fallback Linux)
# ==============================================================================

def _radio_group_key(bssid: str, channel: int) -> str:
    """Agrupa BSSIDs virtuales (MBSSID/Multi-SSID) de la misma radio física (mismo prefijo /44 + canal)."""
    clean = str(bssid or "").strip().upper()
    if len(clean) >= 16:
        return f"{clean[:16]}|{channel}"
    return f"{clean}|{channel}"


def estimate_spectral_noise_floor(
    signal_dbm: int,
    signal_pct: int,
    band: str,
    channel: int,
    candidate_aps: Optional[List[Dict[str, Any]]] = None,
    connected_bssid: Optional[str] = None,
) -> int:
    """
    Estima el piso de ruido ambiental (dBm) usando un modelo calibrado IEEE 802.11:
      1. Piso térmico + figura de ruido base según banda:
         - 6 GHz: -96 dBm | 5.0 GHz: -95 dBm | 2.4 GHz: -92 dBm.
      2. Deduplicación de radios físicas (ignora BSSIDs virtuales/Multi-SSID del mismo AP
         físico conectado y agrupa radios vecinas por prefijo de radio + canal).
      3. Elevación realista del piso de ruido por radios vecinas co-canal (máx +10 dB) y
         solapamiento de canales adyacentes en 2.4 GHz (máx +5 dB).
      4. Ajuste conservador por divergencia entre `signal_pct` reportado por el driver
         y la calidad nominal esperada para el `signal_dbm` medido (ruido no-Wi-Fi, máx +7 dB).
    """
    band_str = str(band or "").lower()
    if "6" in band_str:
        base_floor = -96.0
    elif "5" in band_str:
        base_floor = -95.0
    else:
        base_floor = -92.0

    curr_bssid_u = (connected_bssid or "").strip().upper()
    try:
        curr_ch = int(channel or 0)
    except Exception:
        curr_ch = 0
    curr_radio_key = _radio_group_key(curr_bssid_u, curr_ch) if curr_bssid_u else ""

    # Deduplicar radios físicas vecinas conservando el mayor RSSI observado por radio
    co_channel_radios: Dict[str, float] = {}
    adj_channel_radios: Dict[str, float] = {}

    for ap in (candidate_aps or []):
        ap_bssid = str(ap.get("bssid") or "").strip().upper()
        if not ap_bssid or (curr_bssid_u and ap_bssid == curr_bssid_u):
            continue
        try:
            ap_ch = int(ap.get("channel") or 0)
        except Exception:
            ap_ch = 0
        ap_dbm = ap.get("signal_dbm")
        if ap_dbm is None:
            continue
        try:
            ap_dbm_f = float(ap_dbm)
        except Exception:
            continue
        if ap_dbm_f <= -100.0 or ap_dbm_f > -10.0:
            continue

        r_key = _radio_group_key(ap_bssid, ap_ch)
        # Ignorar BSSIDs virtuales (Multi-SSID) pertenecientes a la misma radio física del AP conectado
        if curr_radio_key and r_key == curr_radio_key:
            continue

        if curr_ch > 0 and ap_ch == curr_ch:
            if r_key not in co_channel_radios or ap_dbm_f > co_channel_radios[r_key]:
                co_channel_radios[r_key] = ap_dbm_f
        elif "2.4" in band_str and curr_ch > 0 and ap_ch > 0 and 1 <= abs(ap_ch - curr_ch) <= 4:
            if r_key not in adj_channel_radios or ap_dbm_f > adj_channel_radios[r_key]:
                adj_channel_radios[r_key] = ap_dbm_f

    cci_penalty = 0.0
    for r_dbm in co_channel_radios.values():
        if r_dbm >= -65.0:
            cci_penalty += 2.0
        elif r_dbm >= -75.0:
            cci_penalty += 1.2
        elif r_dbm >= -85.0:
            cci_penalty += 0.5
    cci_penalty = min(10.0, cci_penalty)

    aci_penalty = 0.0
    for r_dbm in adj_channel_radios.values():
        if r_dbm >= -78.0:
            aci_penalty += 0.8
    aci_penalty = min(5.0, aci_penalty)

    # Divergencia calidad de enlace vs RSSI (indicio de ruido no-Wi-Fi / interferencia en aire)
    non_wifi_penalty = 0.0
    if signal_dbm > -99 and signal_pct and signal_pct > 0:
        expected_pct = max(0.0, min(100.0, (signal_dbm + 100.0) * 2.0))
        deficit = expected_pct - float(signal_pct)
        if deficit > 8.0:
            non_wifi_penalty = min(7.0, (deficit - 8.0) * 0.25)

    noise_est = base_floor + cci_penalty + aci_penalty + non_wifi_penalty
    noise_clamped = int(round(max(-98.0, min(-74.0, noise_est))))
    return noise_clamped


# ==============================================================================
# Punto de entrada unificado
# ==============================================================================

SOURCE_LABELS = {
    "hardware-iw-survey": "Medido por Hardware (iw survey)",
    "hardware-iwconfig": "Medido por Driver (iwconfig)",
    "hardware-proc-wireless": "Medido por Kernel (/proc/net/wireless)",
    "hardware-netsh": "Medido por Driver (netsh)",
    "estimado-espectro-win": "Estimado RF (RSSI + Espectro Windows)",
    "estimado-espectro-linux": "Estimado RF (RSSI + Espectro Linux)",
    "none": "Sin conexión",
}


def compute_snr_metrics(
    signal_dbm: int,
    signal_pct: int,
    band: str,
    channel: int,
    candidate_aps: Optional[List[Dict[str, Any]]] = None,
    connected_bssid: Optional[str] = None,
    hardware_noise_dbm: Optional[int] = None,
    hardware_source: str = "none",
    channel_busy_pct: Optional[float] = None,
    is_windows: bool = False,
) -> Dict[str, Any]:
    """
    Calcula el diccionario unificado de métricas SNR + Piso de Ruido para Linux y Windows.
    """
    if not connected_bssid or signal_dbm is None or signal_dbm <= -100:
        return {
            "noise_dbm": None,
            "snr_db": None,
            "snr_quality": "Sin datos",
            "snr_color": "#94a3b8",
            "snr_source": "none",
            "snr_source_label": SOURCE_LABELS["none"],
            "snr_measured": False,
            "channel_busy_pct": None,
        }

    if hardware_noise_dbm is not None and -120 <= hardware_noise_dbm <= -40:
        noise_dbm = int(hardware_noise_dbm)
        source = hardware_source if hardware_source in SOURCE_LABELS else "hardware-iw-survey"
        measured = True
    else:
        noise_dbm = estimate_spectral_noise_floor(
            signal_dbm=signal_dbm,
            signal_pct=signal_pct,
            band=band,
            channel=channel,
            candidate_aps=candidate_aps,
            connected_bssid=connected_bssid,
        )
        source = "estimado-espectro-win" if is_windows else "estimado-espectro-linux"
        measured = False

    snr_db = max(0, int(signal_dbm) - int(noise_dbm))
    quality, color = classify_snr(snr_db)

    return {
        "noise_dbm": noise_dbm,
        "snr_db": snr_db,
        "snr_quality": quality,
        "snr_color": color,
        "snr_source": source,
        "snr_source_label": SOURCE_LABELS.get(source, source),
        "snr_measured": measured,
        "channel_busy_pct": channel_busy_pct,
    }
