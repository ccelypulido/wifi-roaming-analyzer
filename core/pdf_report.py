"""
Generador de Informes Técnicos en PDF para el Módulo de IA (core/pdf_report.py)
Wi-Fi & Enterprise Application Telemetry Analyzer.

Arquitectura Zero-Pip / 100% Offline-Ready con motor dual:
1. Motor Primario (HTML -> PDF vía Microsoft Edge / Google Chrome headless local):
   Genera un informe corporativo de alta calidad tipográfica sin dependencias externas
   ni peticiones de red (CSS y fuentes del sistema 100% locales).
2. Motor de Respaldo Nativo (PDF 1.4 en Python puro con librería estándar):
   Garantiza generación de PDF válida, multipágina y con soporte de acentos en español
   (WinAnsi / cp1252) incluso en servidores sin navegador instalado.
"""

import datetime
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import uuid
import zlib
from typing import Any, Dict, List, Optional, Tuple


# ==============================================================================
# Utilidades comunes de saneamiento y formato
# ==============================================================================

SEVERITY_META = {
    "critico": {"label": "CRÍTICO", "bg": "#fee2e2", "fg": "#991b1b", "border": "#dc2626", "rgb": (0.86, 0.15, 0.15)},
    "crítico": {"label": "CRÍTICO", "bg": "#fee2e2", "fg": "#991b1b", "border": "#dc2626", "rgb": (0.86, 0.15, 0.15)},
    "critical": {"label": "CRÍTICO", "bg": "#fee2e2", "fg": "#991b1b", "border": "#dc2626", "rgb": (0.86, 0.15, 0.15)},
    "alto": {"label": "ALTO", "bg": "#ffedd5", "fg": "#9a3412", "border": "#ea580c", "rgb": (0.92, 0.35, 0.05)},
    "high": {"label": "ALTO", "bg": "#ffedd5", "fg": "#9a3412", "border": "#ea580c", "rgb": (0.92, 0.35, 0.05)},
    "medio": {"label": "MEDIO", "bg": "#fef3c7", "fg": "#92400e", "border": "#d97706", "rgb": (0.85, 0.47, 0.02)},
    "medium": {"label": "MEDIO", "bg": "#fef3c7", "fg": "#92400e", "border": "#d97706", "rgb": (0.85, 0.47, 0.02)},
    "bajo": {"label": "BAJO", "bg": "#e0f2fe", "fg": "#075985", "border": "#0284c7", "rgb": (0.01, 0.52, 0.78)},
    "low": {"label": "BAJO", "bg": "#e0f2fe", "fg": "#075985", "border": "#0284c7", "rgb": (0.01, 0.52, 0.78)},
    "saludable": {"label": "SALUDABLE", "bg": "#dcfce7", "fg": "#166534", "border": "#16a34a", "rgb": (0.09, 0.64, 0.29)},
    "healthy": {"label": "SALUDABLE", "bg": "#dcfce7", "fg": "#166534", "border": "#16a34a", "rgb": (0.09, 0.64, 0.29)},
    "ok": {"label": "SALUDABLE", "bg": "#dcfce7", "fg": "#166534", "border": "#16a34a", "rgb": (0.09, 0.64, 0.29)},
    "info": {"label": "INFORMATIVO", "bg": "#f1f5f9", "fg": "#334155", "border": "#64748b", "rgb": (0.39, 0.45, 0.55)},
}


def _get_severity_meta(sev: Optional[str]) -> Dict[str, Any]:
    key = str(sev or "info").strip().lower()
    return SEVERITY_META.get(key, SEVERITY_META["info"])


def _sanitize_slug(value: Optional[str], max_len: int = 24) -> str:
    txt = str(value or "").strip()
    replacements = {
        "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u", "ü": "u", "ñ": "n",
        "Á": "A", "É": "E", "Í": "I", "Ó": "O", "Ú": "U", "Ü": "U", "Ñ": "N",
    }
    for k, v in replacements.items():
        txt = txt.replace(k, v)
    txt = re.sub(r"[^A-Za-z0-9_-]+", "_", txt).strip("_")
    return (txt[:max_len] or "General")


def _fmt_num(val: Any, suffix: str = "", default: str = "N/A") -> str:
    if val is None or val == "":
        return default
    try:
        f = float(val)
        if f.is_integer():
            return f"{int(f)}{suffix}"
        return f"{f:.1f}{suffix}"
    except Exception:
        return f"{val}{suffix}"


def _markdown_to_safe_html(md_text: str) -> str:
    """Convierte Markdown básico a HTML seguro sin dependencias externas."""
    if not md_text:
        return ""
    lines = str(md_text).replace("\r\n", "\n").split("\n")
    out: List[str] = []
    in_ul = False
    in_ol = False

    def close_lists():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def inline_fmt(text: str) -> str:
        s = html.escape(text)
        s = re.sub(r"`([^`]+)`", r'<code class="mono-inline">\1</code>', s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", s)
        return s

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            close_lists()
            continue
        if line.startswith("#### "):
            close_lists()
            out.append(f'<h4 class="md-h4">{inline_fmt(line[5:])}</h4>')
        elif line.startswith("### "):
            close_lists()
            out.append(f'<h3 class="md-h3">{inline_fmt(line[4:])}</h3>')
        elif line.startswith("## "):
            close_lists()
            out.append(f'<h3 class="md-h2">{inline_fmt(line[3:])}</h3>')
        elif line.startswith("# "):
            close_lists()
            out.append(f'<h2 class="md-h2">{inline_fmt(line[2:])}</h2>')
        elif line.startswith("> "):
            close_lists()
            out.append(f'<blockquote class="md-quote">{inline_fmt(line[2:])}</blockquote>')
        elif re.match(r"^[-*•]\s+", line):
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append('<ul class="md-list">')
                in_ul = True
            item = re.sub(r"^[-*•]\s+", "", line)
            out.append(f"<li>{inline_fmt(item)}</li>")
        elif re.match(r"^\d+\.\s+", line):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append('<ol class="md-list">')
                in_ol = True
            item = re.sub(r"^\d+\.\s+", "", line)
            out.append(f"<li>{inline_fmt(item)}</li>")
        else:
            close_lists()
            out.append(f'<p class="md-p">{inline_fmt(line)}</p>')

    close_lists()
    return "\n".join(out)


# ==============================================================================
# Motor 1: Generación HTML Corporativo + Compilación vía Edge / Chrome Headless
# ==============================================================================

def _find_headless_browser() -> Optional[str]:
    """Localiza Microsoft Edge o Google Chrome/Chromium instalado localmente."""
    candidates: List[str] = []
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates.extend([
            os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
        ])
        if local_app:
            candidates.extend([
                os.path.join(local_app, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe"),
            ])
        for cmd in ("msedge", "chrome", "chromium"):
            found = shutil.which(cmd)
            if found:
                candidates.append(found)
    elif sys.platform == "darwin":
        candidates.extend([
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ])
    else:
        for cmd in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(cmd)
            if found:
                candidates.append(found)

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _build_report_html(report_data: Dict[str, Any]) -> str:
    """Construye un documento HTML autocontenido (100% offline) optimizado para impresión A4."""
    title = str(report_data.get("title") or "Informe Técnico de Diagnóstico Wi-Fi y Aplicaciones")
    location = str(report_data.get("location") or "General")
    zone = str(report_data.get("zone") or "Todas las zonas")
    model = str(report_data.get("model") or "gemini-4-hydrogen")
    generated_at = str(report_data.get("generated_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    sev = _get_severity_meta(report_data.get("overall_severity", "info"))
    exec_summary = str(report_data.get("executive_summary") or "").strip()
    conclusions = str(report_data.get("conclusions") or "").strip()
    raw_markdown = str(report_data.get("raw_markdown") or "").strip()

    findings: List[Dict[str, Any]] = report_data.get("findings") or []
    recommendations: List[Dict[str, Any]] = report_data.get("recommendations") or []
    snapshot: Dict[str, Any] = report_data.get("telemetry_snapshot") or {}
    http_stats: Dict[str, Any] = report_data.get("http_stats") or {}
    roaming_summary: Dict[str, Any] = report_data.get("roaming_summary") or {}
    spectrum_summary: Dict[str, Any] = report_data.get("spectrum_summary") or {}
    field_annotations: List[Dict[str, Any]] = report_data.get("field_annotations") or []

    rf = snapshot.get("rf_state") or {}
    net = snapshot.get("local_network") or {}
    http_latest = snapshot.get("http_probe_latest") or {}
    profile = snapshot.get("physical_context_profile") or {}
    cons_stats = http_stats.get("consolidated_statistics") or {}
    phase_avgs = http_stats.get("recent_phase_averages_ms") or {}

    # KPI values
    sig_dbm = rf.get("signal_dbm")
    sig_pct = rf.get("signal_pct")
    snr_db = rf.get("snr_db")
    noise_dbm = rf.get("noise_dbm")
    snr_qual = rf.get("snr_quality") or ""
    sig_str = f"{_fmt_num(sig_dbm, ' dBm')} ({_fmt_num(sig_pct, '%')})" if sig_dbm is not None else "N/A"
    snr_kpi_str = f"SNR {_fmt_num(snr_db, ' dB')} ({snr_qual})" if snr_db is not None else "SNR N/A"
    ap_str = rf.get("ap_name") or rf.get("bssid") or "N/A"
    band_ch = f"{rf.get('band') or 'N/A'} • Canal {rf.get('channel') or 'N/A'} • {snr_kpi_str}"

    gw_ping_str = _fmt_num(net.get("gateway_ping_ms"), " ms")
    gw_ip_str = str(net.get("gateway_ip") or "N/A")

    p95_val = cons_stats.get("p95_latency_ms") or cons_stats.get("p95_ms")
    ttfb_val = phase_avgs.get("ttfb_ms") if phase_avgs.get("ttfb_ms") else http_latest.get("ttfb_ms")
    http_kpi_str = _fmt_num(p95_val, " ms") if p95_val is not None else _fmt_num(http_latest.get("total_active_ms"), " ms")
    http_sub_str = f"TTFB: {_fmt_num(ttfb_val, ' ms')} • HTTP {http_latest.get('status_code') or 'N/A'}"

    roam_total = roaming_summary.get("total_events_returned")
    sticky_flag = spectrum_summary.get("sticky_client_detected")
    cci_count = spectrum_summary.get("co_channel_interferers_count")
    roam_kpi_str = f"{roam_total if roam_total is not None else 0} saltos"
    roam_sub_str = f"Sticky Client: {'Sí' if sticky_flag else 'No'} • Co-canal: {cci_count if cci_count is not None else 0}"

    # Physical profile HTML
    if profile.get("configured"):
        phys_html = f"""
        <div class="grid-2 info-box">
          <div><span class="lbl">Tipo de Recinto:</span> {html.escape(str(profile.get('environment_type') or 'N/A'))}</div>
          <div><span class="lbl">Altura / Montaje APs:</span> {html.escape(str(profile.get('ceiling_height') or 'N/A'))}</div>
          <div><span class="lbl">Obstáculos RF:</span> {html.escape(str(profile.get('obstacles') or 'Ninguno reportado'))}</div>
          <div><span class="lbl">Dinámica de Prueba:</span> {html.escape(str(profile.get('test_mode') or 'N/A'))}</div>
          <div><span class="lbl">Terminal Evaluada:</span> {html.escape(str(profile.get('client_device_type') or 'N/A'))}</div>
          <div><span class="lbl">Interferencia / Concurrencia:</span> {html.escape(str(profile.get('interference_notes') or 'N/A'))}</div>
          {f'<div class="span-2"><span class="lbl">Notas del Sitio:</span> {html.escape(str(profile.get("custom_description")))}</div>' if profile.get("custom_description") else ''}
        </div>
        """
    else:
        phys_html = '<div class="muted-box">Perfil físico de zona no configurado al momento de generar el informe.</div>'

    # Findings HTML
    findings_blocks: List[str] = []
    for idx, f in enumerate(findings, 1):
        fsev = _get_severity_meta(f.get("severity", "medio"))
        f_title = html.escape(str(f.get("title") or f"Hallazgo #{idx}"))
        f_layer = html.escape(str(f.get("layer") or "Diagnóstico General"))
        f_evidence = html.escape(str(f.get("evidence") or ""))
        f_desc = _markdown_to_safe_html(str(f.get("description") or ""))
        findings_blocks.append(f"""
        <div class="finding-card" style="border-left-color: {fsev['border']};">
          <div class="finding-head">
            <div class="finding-title">{idx}. {f_title}</div>
            <div class="finding-badges">
              <span class="pill layer-pill">{f_layer}</span>
              <span class="pill" style="background:{fsev['bg']}; color:{fsev['fg']};">{fsev['label']}</span>
            </div>
          </div>
          {f'<div class="evidence-line"><span class="lbl">Evidencia / Métricas:</span> <code>{f_evidence}</code></div>' if f_evidence else ''}
          <div class="finding-desc">{f_desc}</div>
        </div>
        """)
    findings_section = (
        f'<section class="section"><h2 class="sec-title">Hallazgos Técnicos Identificados ({len(findings)})</h2>'
        + "\n".join(findings_blocks)
        + "</section>"
        if findings_blocks else ""
    )

    # Recommendations HTML
    rec_rows: List[str] = []
    for idx, r in enumerate(recommendations, 1):
        prio = str(r.get("priority") or f"P{min(idx, 3)}")
        prio_low = prio.lower()
        if "p1" in prio_low or "inmediat" in prio_low or "crit" in prio_low or "alta" in prio_low:
            p_bg, p_fg = "#fee2e2", "#991b1b"
        elif "p2" in prio_low or "corto" in prio_low or "medi" in prio_low:
            p_bg, p_fg = "#fef3c7", "#92400e"
        else:
            p_bg, p_fg = "#e0f2fe", "#075985"
        rec_rows.append(f"""
        <tr>
          <td style="width: 15%;"><span class="pill" style="background:{p_bg}; color:{p_fg};">{html.escape(prio)}</span></td>
          <td style="width: 19%; font-weight: 600; color: #334155;">{html.escape(str(r.get('owner') or 'Infraestructura / Red'))}</td>
          <td style="width: 39%;">{_markdown_to_safe_html(str(r.get('action') or ''))}</td>
          <td style="width: 27%; color: #475569;">{html.escape(str(r.get('expected_impact') or 'Mejora en estabilidad y latencia'))}</td>
        </tr>
        """)
    recommendations_section = (
        f"""
        <section class="section">
          <h2 class="sec-title">Plan de Recomendaciones Priorizadas ({len(recommendations)})</h2>
          <table class="data-table">
            <thead>
              <tr>
                <th>Prioridad</th>
                <th>Responsable</th>
                <th>Acción Recomendada</th>
                <th>Impacto Esperado</th>
              </tr>
            </thead>
            <tbody>
              {''.join(rec_rows)}
            </tbody>
          </table>
        </section>
        """
        if rec_rows else ""
    )

    # Consolidated telemetry table
    telemetry_rows = [
        ("SSID / BSSID Activo", f"{rf.get('ssid') or 'N/A'} / {rf.get('bssid') or 'N/A'}"),
        ("Access Point / Fabricante", f"{ap_str} ({rf.get('vendor') or 'N/A'})"),
        ("Señal RF / Banda / Canal", f"{sig_str} — {band_ch}"),
        (
            "SNR / Piso de Ruido",
            f"SNR: {_fmt_num(snr_db, ' dB')} ({snr_qual or 'N/A'}) | Piso de Ruido: {_fmt_num(noise_dbm, ' dBm')} | "
            f"Origen: {rf.get('snr_source_label') or rf.get('snr_source') or 'N/A'}"
        ),
        ("Bitrates Tx / Rx", f"{rf.get('tx_bitrate') or 'N/A'} / {rf.get('rx_bitrate') or 'N/A'}"),
        ("Gateway IP / Ping Local", f"{gw_ip_str} — {gw_ping_str}"),
        ("URL Objetivo Sonda HTTP", str(http_latest.get("target_url") or http_stats.get("target_url") or "N/A")),
        (
            "Fases HTTP Promedio (ms)",
            f"DNS {_fmt_num(phase_avgs.get('dns_ms', http_latest.get('dns_ms')), 'ms')} | "
            f"TCP {_fmt_num(phase_avgs.get('tcp_ms', http_latest.get('tcp_ms')), 'ms')} | "
            f"TLS {_fmt_num(phase_avgs.get('tls_ms', http_latest.get('tls_ms')), 'ms')} | "
            f"TTFB {_fmt_num(phase_avgs.get('ttfb_ms', http_latest.get('ttfb_ms')), 'ms')} | "
            f"Transfer {_fmt_num(phase_avgs.get('transfer_ms', http_latest.get('transfer_ms')), 'ms')}"
        ),
        (
            "Percentiles HTTP / Uptime",
            f"P50: {_fmt_num(cons_stats.get('p50_latency_ms') or cons_stats.get('p50_ms'), ' ms')} | "
            f"P95: {_fmt_num(cons_stats.get('p95_latency_ms') or cons_stats.get('p95_ms'), ' ms')} | "
            f"P99: {_fmt_num(cons_stats.get('p99_latency_ms') or cons_stats.get('p99_ms'), ' ms')} | "
            f"Uptime: {_fmt_num(cons_stats.get('uptime_pct'), '%')}"
        ),
        (
            "Espectro RF y Roaming",
            f"Vecinos totales: {spectrum_summary.get('total_neighbor_aps', rf.get('total_neighbor_aps', 'N/A'))} | "
            f"Co-canal: {cci_count if cci_count is not None else 'N/A'} | "
            f"Eventos Roaming: {roam_total if roam_total is not None else 'N/A'} | "
            f"Handoffs críticos: {roaming_summary.get('critical_handoffs_count', 0)}"
        ),
    ]
    telemetry_table_rows = "\n".join(
        f"<tr><td class='kv-key'>{html.escape(k)}</td><td class='kv-val'>{html.escape(v)}</td></tr>"
        for k, v in telemetry_rows
    )

    # Field annotations section
    annotations_html = ""
    if field_annotations:
        ann_items = []
        for a in field_annotations[:8]:
            t_str = str(a.get("created_at") or "")[-12:-4] if a.get("created_at") else ""
            q_str = html.escape(str(a.get("question_text") or "Observación en campo"))
            ans_str = html.escape(str(a.get("user_answer") or ""))
            ann_items.append(f"<li><code>{html.escape(t_str)}</code> <strong>{q_str}:</strong> {ans_str}</li>")
        annotations_html = f"""
        <section class="section">
          <h2 class="sec-title">Observaciones Situacionales Registradas en Campo</h2>
          <ul class="md-list">{''.join(ann_items)}</ul>
        </section>
        """

    # Raw markdown section (when generated directly from a chat response without structured arrays)
    raw_md_section = ""
    if raw_markdown and (not findings_blocks or not rec_rows):
        raw_md_section = f"""
        <section class="section">
          <h2 class="sec-title">Análisis Técnico Detallado</h2>
          <div class="prose-box">{_markdown_to_safe_html(raw_markdown)}</div>
        </section>
        """

    conclusions_section = ""
    if conclusions:
        conclusions_section = f"""
        <section class="section">
          <h2 class="sec-title">Conclusiones y Próximos Pasos</h2>
          <div class="callout-box">{_markdown_to_safe_html(conclusions)}</div>
        </section>
        """

    exec_summary_section = ""
    if exec_summary:
        exec_summary_section = f"""
        <section class="section">
          <h2 class="sec-title">Resumen Ejecutivo</h2>
          <div class="summary-box">{_markdown_to_safe_html(exec_summary)}</div>
        </section>
        """

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<title>{html.escape(title)}</title>
<style>
  @page {{
    size: A4 portrait;
    margin: 14mm 14mm 16mm 14mm;
    @bottom-left {{
      content: "Wi-Fi & Enterprise Telemetry Analyzer • Informe Generado por Copiloto IA";
      font-family: "Segoe UI", Arial, Helvetica, sans-serif;
      font-size: 7.5pt;
      color: #64748b;
    }}
    @bottom-right {{
      content: "Página " counter(page) " de " counter(pages);
      font-family: "Segoe UI", Arial, Helvetica, sans-serif;
      font-size: 7.5pt;
      color: #64748b;
    }}
  }}

  * {{ box-sizing: border-box; }}
  body {{
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif;
    color: #0f172a;
    background: #ffffff;
    font-size: 9pt;
    line-height: 1.5;
    margin: 0;
    padding: 0;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}

  .header-banner {{
    background: linear-gradient(135deg, #1e1b4b 0%, #3730a3 55%, #0284c7 100%);
    color: #ffffff;
    border-radius: 10px;
    padding: 18px 22px;
    margin-bottom: 14px;
  }}
  .header-top {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 8px;
    gap: 10px;
  }}
  .brand-tag {{
    font-size: 7.5pt;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    background: rgba(255, 255, 255, 0.16);
    padding: 3px 9px;
    border-radius: 999px;
  }}
  .sev-hero {{
    font-size: 8pt;
    font-weight: 800;
    padding: 4px 11px;
    border-radius: 999px;
    letter-spacing: 0.04em;
    background: {sev['bg']};
    color: {sev['fg']};
  }}
  .doc-title {{
    font-size: 16pt;
    font-weight: 800;
    margin: 0 0 6px 0;
    line-height: 1.2;
  }}
  .doc-meta {{
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
    font-size: 8pt;
    color: rgba(255, 255, 255, 0.9);
  }}

  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 9px;
    margin-bottom: 14px;
  }}
  .kpi-card {{
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-top: 3px solid #4f46e5;
    border-radius: 8px;
    padding: 9px 10px;
    break-inside: avoid;
  }}
  .kpi-label {{
    font-size: 7.2pt;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: #64748b;
    font-weight: 700;
    margin-bottom: 3px;
  }}
  .kpi-value {{
    font-size: 11.5pt;
    font-weight: 800;
    color: #0f172a;
    margin-bottom: 2px;
  }}
  .kpi-sub {{
    font-size: 7.3pt;
    color: #475569;
  }}

  .section {{
    margin-bottom: 14px;
  }}
  .sec-title {{
    font-size: 10.8pt;
    font-weight: 800;
    color: #1e1b4b;
    border-bottom: 2px solid #e2e8f0;
    padding-bottom: 4px;
    margin: 0 0 8px 0;
    page-break-after: avoid;
  }}

  .summary-box {{
    background: #f5f3ff;
    border: 1px solid #ddd6fe;
    border-left: 4px solid #6d28d9;
    border-radius: 7px;
    padding: 10px 13px;
  }}
  .callout-box {{
    background: #ecfeff;
    border: 1px solid #a5f3fc;
    border-left: 4px solid #0891b2;
    border-radius: 7px;
    padding: 10px 13px;
  }}
  .prose-box {{
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 7px;
    padding: 10px 13px;
  }}
  .info-box {{
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 7px;
    padding: 9px 12px;
    font-size: 8.3pt;
  }}
  .muted-box {{
    background: #f8fafc;
    border: 1px dashed #cbd5e1;
    border-radius: 7px;
    padding: 8px 11px;
    color: #64748b;
    font-size: 8.2pt;
  }}
  .grid-2 {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 6px 14px;
  }}
  .span-2 {{ grid-column: 1 / -1; }}
  .lbl {{ font-weight: 700; color: #334155; }}

  .finding-card {{
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-left: 4px solid #4f46e5;
    border-radius: 7px;
    padding: 9px 12px;
    margin-bottom: 8px;
    break-inside: avoid;
  }}
  .finding-head {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 8px;
    margin-bottom: 5px;
  }}
  .finding-title {{
    font-size: 9.6pt;
    font-weight: 700;
    color: #0f172a;
  }}
  .finding-badges {{
    display: flex;
    gap: 5px;
    flex-shrink: 0;
  }}
  .pill {{
    display: inline-block;
    font-size: 7pt;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    white-space: nowrap;
  }}
  .layer-pill {{
    background: #eef2ff;
    color: #3730a3;
  }}
  .evidence-line {{
    font-size: 8pt;
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 5px;
    padding: 4px 8px;
    margin-bottom: 5px;
  }}
  .evidence-line code, .mono-inline {{
    font-family: Consolas, "Courier New", monospace;
    font-size: 8pt;
    background: #f1f5f9;
    padding: 1px 4px;
    border-radius: 3px;
    color: #1e293b;
  }}
  .finding-desc {{ font-size: 8.6pt; color: #1e293b; }}

  .data-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 8.2pt;
  }}
  .data-table th {{
    background: #1e1b4b;
    color: #ffffff;
    text-align: left;
    padding: 6px 8px;
    font-weight: 700;
    font-size: 7.8pt;
  }}
  .data-table td {{
    border-bottom: 1px solid #e2e8f0;
    padding: 6px 8px;
    vertical-align: top;
  }}
  .data-table tr {{ break-inside: avoid; }}
  .data-table tbody tr:nth-child(even) {{ background: #f8fafc; }}
  .kv-key {{ width: 30%; font-weight: 700; color: #334155; }}
  .kv-val {{ width: 70%; font-family: Consolas, "Segoe UI", monospace; font-size: 8pt; color: #0f172a; }}

  .md-p {{ margin: 0 0 5px 0; }}
  .md-p:last-child {{ margin-bottom: 0; }}
  .md-h2, .md-h3 {{ font-size: 9.8pt; color: #1e1b4b; margin: 8px 0 4px 0; }}
  .md-h4 {{ font-size: 9pt; color: #334155; margin: 6px 0 3px 0; }}
  .md-list {{ margin: 4px 0 6px 18px; padding: 0; }}
  .md-list li {{ margin-bottom: 3px; }}
  .md-quote {{
    margin: 5px 0;
    padding: 5px 9px;
    border-left: 3px solid #94a3b8;
    background: #f8fafc;
    color: #475569;
    font-size: 8.3pt;
  }}
  .footer-note {{
    margin-top: 12px;
    padding-top: 7px;
    border-top: 1px solid #e2e8f0;
    font-size: 7.4pt;
    color: #64748b;
    display: flex;
    justify-content: space-between;
  }}
</style>
</head>
<body>
  <header class="header-banner">
    <div class="header-top">
      <span class="brand-tag">Wi-Fi &amp; Enterprise Telemetry Analyzer • Copiloto IA CWNE</span>
      <span class="sev-hero">ESTADO GLOBAL: {sev['label']}</span>
    </div>
    <h1 class="doc-title">{html.escape(title)}</h1>
    <div class="doc-meta">
      <span><strong>Sede:</strong> {html.escape(location)}</span>
      <span><strong>Zona:</strong> {html.escape(zone)}</span>
      <span><strong>Fecha:</strong> {html.escape(generated_at)}</span>
      <span><strong>Motor IA:</strong> {html.escape(model)}</span>
    </div>
  </header>

  <section class="kpi-grid">
    <div class="kpi-card">
      <div class="kpi-label">Señal Wi-Fi (RF)</div>
      <div class="kpi-value">{html.escape(sig_str)}</div>
      <div class="kpi-sub">{html.escape(band_ch)}</div>
    </div>
    <div class="kpi-card" style="border-top-color: #0891b2;">
      <div class="kpi-label">Ping Gateway Local</div>
      <div class="kpi-value">{html.escape(gw_ping_str)}</div>
      <div class="kpi-sub">GW: {html.escape(gw_ip_str)}</div>
    </div>
    <div class="kpi-card" style="border-top-color: #7c3aed;">
      <div class="kpi-label">Latencia App (P95 / Total)</div>
      <div class="kpi-value">{html.escape(http_kpi_str)}</div>
      <div class="kpi-sub">{html.escape(http_sub_str)}</div>
    </div>
    <div class="kpi-card" style="border-top-color: #059669;">
      <div class="kpi-label">Roaming &amp; Espectro</div>
      <div class="kpi-value">{html.escape(roam_kpi_str)}</div>
      <div class="kpi-sub">{html.escape(roam_sub_str)}</div>
    </div>
  </section>

  {exec_summary_section}

  <section class="section">
    <h2 class="sec-title">Contexto Físico de la Zona Evaluada</h2>
    {phys_html}
  </section>

  {findings_section}
  {recommendations_section}
  {raw_md_section}

  <section class="section">
    <h2 class="sec-title">Resumen de Telemetría Capturada</h2>
    <table class="data-table">
      <tbody>
        {telemetry_table_rows}
      </tbody>
    </table>
  </section>

  {annotations_html}
  {conclusions_section}

  <div class="footer-note">
    <span>Documento técnico generado automáticamente desde el módulo de Copiloto IA.</span>
    <span>Modelo: {html.escape(model)} • {html.escape(generated_at)}</span>
  </div>
</body>
</html>
"""


def _render_pdf_via_browser(report_data: Dict[str, Any], output_pdf_path: str) -> Tuple[bool, str]:
    """Compila el informe HTML a PDF usando Edge/Chrome headless en modo 100% offline."""
    browser = _find_headless_browser()
    if not browser:
        return False, "No browser found"

    temp_dir = tempfile.mkdtemp(prefix="wifi_pdf_gen_")
    html_path = os.path.join(temp_dir, "report.html")
    profile_dir = os.path.join(temp_dir, "profile")
    try:
        html_content = _build_report_html(report_data)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)

        file_url = "file:///" + os.path.abspath(html_path).replace("\\", "/")
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--disable-background-networking",
            f"--user-data-dir={profile_dir}",
            "--no-pdf-header-footer",
            f"--print-to-pdf={os.path.abspath(output_pdf_path)}",
            file_url,
        ]
        creationflags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=False,
            creationflags=creationflags,
        )
        if os.path.isfile(output_pdf_path) and os.path.getsize(output_pdf_path) > 1024:
            with open(output_pdf_path, "rb") as pf:
                if pf.read(5) == b"%PDF-":
                    return True, f"headless:{os.path.basename(browser)}"
        return False, "Browser did not produce valid PDF"
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:
            pass


# ==============================================================================
# Motor 2: Generador PDF 1.4 Nativo en Python Puro (100% Zero Dependencies)
# ==============================================================================

def _to_winansi_pdf_literal(text: str) -> bytes:
    """Codifica texto Unicode a WinAnsi (cp1252) y escapa caracteres especiales de PDF."""
    if not text:
        return b""
    # Reemplazar caracteres comunes fuera de cp1252 con equivalentes limpios
    repl = {
        "\u2192": "->", "\u2190": "<-", "\u2194": "<->",
        "\u2265": ">=", "\u2264": "<=", "\u2248": "~=",
        "\u2014": "-", "\u2013": "-", "\u2022": "*",
        "\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'",
        "\u00a0": " ",
    }
    clean = str(text)
    for k, v in repl.items():
        clean = clean.replace(k, v)
    # Limpiar marcadores markdown simples si quedaron
    clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
    clean = re.sub(r"`([^`]+)`", r"\1", clean)
    raw = clean.encode("cp1252", errors="ignore")
    # Escapar \, (, )
    out = bytearray()
    for b in raw:
        if b in (0x5C, 0x28, 0x29):
            out.append(0x5C)
        out.append(b)
    return bytes(out)


class _PurePythonPdfBuilder:
    """Constructor multipágina PDF 1.4 usando únicamente librería estándar (zlib + Type1 WinAnsi)."""

    PAGE_W = 595.28
    PAGE_H = 841.89
    MARGIN_L = 42.0
    MARGIN_R = 42.0
    MARGIN_TOP = 46.0
    MARGIN_BOT = 50.0

    def __init__(self, doc_title: str, subtitle: str):
        self.doc_title = doc_title
        self.subtitle = subtitle
        self.pages: List[List[bytes]] = []
        self.y = self.PAGE_H - self.MARGIN_TOP
        self._new_page()

    @property
    def content_width(self) -> float:
        return self.PAGE_W - self.MARGIN_L - self.MARGIN_R

    def _new_page(self):
        self.pages.append([])
        self.y = self.PAGE_H - self.MARGIN_TOP

    def _emit(self, cmd: bytes):
        self.pages[-1].append(cmd)

    def _ensure_space(self, needed_pt: float):
        if self.y - needed_pt < self.MARGIN_BOT:
            self._new_page()

    def _draw_rect(self, x: float, y: float, w: float, h: float, fill_rgb=None, stroke_rgb=None, line_w: float = 0.6):
        cmds = [b"q"]
        if fill_rgb is not None:
            cmds.append(f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg".encode("ascii"))
        if stroke_rgb is not None:
            cmds.append(f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG {line_w:.2f} w".encode("ascii"))
        op = b"B" if (fill_rgb is not None and stroke_rgb is not None) else (b"f" if fill_rgb is not None else b"S")
        cmds.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re ".encode("ascii") + op)
        cmds.append(b"Q")
        self._emit(b"\n".join(cmds))

    def _draw_text(self, x: float, y: float, text: str, font: str = "F1", size: float = 9.5, rgb=(0.06, 0.09, 0.16)):
        lit = _to_winansi_pdf_literal(text)
        if not lit:
            return
        cmd = (
            f"BT /{font} {size:.1f} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg "
            f"1 0 0 1 {x:.2f} {y:.2f} Tm (".encode("ascii")
            + lit
            + b") Tj ET"
        )
        self._emit(cmd)

    def _wrap(self, text: str, font_size: float, width_pt: float) -> List[str]:
        avg_char = font_size * 0.50
        max_chars = max(18, int(width_pt / max(avg_char, 1.0)))
        result: List[str] = []
        for para in str(text or "").replace("\r\n", "\n").split("\n"):
            p = para.strip()
            if not p:
                result.append("")
                continue
            wrapped = textwrap.wrap(p, width=max_chars, break_long_words=True, replace_whitespace=True)
            result.extend(wrapped or [""])
        return result

    def add_header_banner(self, title: str, meta_line: str, sev_label: str, sev_rgb: Tuple[float, float, float]):
        banner_h = 74.0
        self._ensure_space(banner_h + 12)
        top_y = self.y
        self._draw_rect(self.MARGIN_L, top_y - banner_h, self.content_width, banner_h, fill_rgb=(0.12, 0.11, 0.29))
        # Accent bar on left
        self._draw_rect(self.MARGIN_L, top_y - banner_h, 5.0, banner_h, fill_rgb=sev_rgb)
        self._draw_text(self.MARGIN_L + 14, top_y - 17, "WI-FI & ENTERPRISE TELEMETRY ANALYZER - COPILOTO IA CWNE", font="F2", size=7.5, rgb=(0.78, 0.84, 0.98))
        # Severity badge on right
        badge_w = 115.0
        self._draw_rect(self.PAGE_W - self.MARGIN_R - badge_w - 10, top_y - 23, badge_w, 15, fill_rgb=sev_rgb)
        self._draw_text(self.PAGE_W - self.MARGIN_R - badge_w - 3, top_y - 18.5, f"ESTADO: {sev_label}", font="F2", size=7.5, rgb=(1.0, 1.0, 1.0))

        title_lines = self._wrap(title, 13.0, self.content_width - 28)[:2]
        ty = top_y - 36
        for tl in title_lines:
            self._draw_text(self.MARGIN_L + 14, ty, tl, font="F2", size=13.0, rgb=(1.0, 1.0, 1.0))
            ty -= 15.0
        self._draw_text(self.MARGIN_L + 14, top_y - banner_h + 10, meta_line, font="F1", size=8.0, rgb=(0.86, 0.90, 0.98))
        self.y = top_y - banner_h - 14.0

    def add_section_heading(self, title: str):
        self._ensure_space(28.0)
        self.y -= 4.0
        self._draw_text(self.MARGIN_L, self.y, title, font="F2", size=11.0, rgb=(0.12, 0.11, 0.29))
        self._draw_rect(self.MARGIN_L, self.y - 4.5, self.content_width, 1.2, fill_rgb=(0.31, 0.27, 0.90))
        self.y -= 16.0

    def add_paragraph(self, text: str, font: str = "F1", size: float = 9.0, indent: float = 0.0, rgb=(0.12, 0.16, 0.23)):
        lines = self._wrap(text, size, self.content_width - indent)
        line_h = size * 1.42
        for line in lines:
            if not line:
                self.y -= line_h * 0.45
                continue
            self._ensure_space(line_h + 2)
            self._draw_text(self.MARGIN_L + indent, self.y, line, font=font, size=size, rgb=rgb)
            self.y -= line_h
        self.y -= 3.0

    def add_kv_pairs(self, pairs: List[Tuple[str, str]]):
        for k, v in pairs:
            lines = self._wrap(f"{k}: {v}", 8.5, self.content_width - 14)
            box_h = max(16.0, len(lines) * 11.5 + 5.0)
            self._ensure_space(box_h + 2)
            self._draw_rect(self.MARGIN_L, self.y - box_h + 4, self.content_width, box_h, fill_rgb=(0.97, 0.98, 0.99), stroke_rgb=(0.89, 0.91, 0.94), line_w=0.4)
            cy = self.y - 7.5
            for idx, ln in enumerate(lines):
                self._draw_text(self.MARGIN_L + 7, cy, ln, font=("F2" if idx == 0 else "F1"), size=8.4, rgb=(0.12, 0.16, 0.23))
                cy -= 11.5
            self.y -= (box_h + 2.0)
        self.y -= 4.0

    def add_finding_card(self, idx: int, finding: Dict[str, Any]):
        sev = _get_severity_meta(finding.get("severity", "medio"))
        title = f"{idx}. {finding.get('title') or 'Hallazgo'}  [{finding.get('layer') or 'General'} | {sev['label']}]"
        evidence = str(finding.get("evidence") or "").strip()
        desc = str(finding.get("description") or "").strip()

        t_lines = self._wrap(title, 9.5, self.content_width - 20)
        e_lines = self._wrap(f"Evidencia: {evidence}", 8.2, self.content_width - 20) if evidence else []
        d_lines = self._wrap(desc, 8.8, self.content_width - 20) if desc else []

        total_h = 10.0 + len(t_lines) * 13.0 + len(e_lines) * 11.5 + len(d_lines) * 12.2 + 6.0
        self._ensure_space(min(total_h + 6.0, 260.0))

        top_y = self.y
        self._draw_rect(self.MARGIN_L, top_y - total_h, self.content_width, total_h, fill_rgb=(0.99, 0.99, 1.0), stroke_rgb=(0.86, 0.89, 0.93), line_w=0.6)
        self._draw_rect(self.MARGIN_L, top_y - total_h, 4.0, total_h, fill_rgb=sev["rgb"])

        cy = top_y - 13.0
        for ln in t_lines:
            self._draw_text(self.MARGIN_L + 11, cy, ln, font="F2", size=9.5, rgb=(0.06, 0.09, 0.16))
            cy -= 13.0
        for ln in e_lines:
            self._draw_text(self.MARGIN_L + 11, cy, ln, font="F3", size=8.0, rgb=(0.28, 0.33, 0.41))
            cy -= 11.5
        for ln in d_lines:
            self._draw_text(self.MARGIN_L + 11, cy, ln, font="F1", size=8.8, rgb=(0.15, 0.20, 0.28))
            cy -= 12.2

        self.y = top_y - total_h - 7.0

    def add_recommendation_item(self, idx: int, rec: Dict[str, Any]):
        prio = str(rec.get("priority") or f"P{min(idx, 3)}")
        owner = str(rec.get("owner") or "Infraestructura / Red")
        action = str(rec.get("action") or "").strip()
        impact = str(rec.get("expected_impact") or "").strip()

        head = f"{idx}. [{prio}] ({owner})"
        a_lines = self._wrap(action, 8.8, self.content_width - 18)
        i_lines = self._wrap(f"Impacto esperado: {impact}", 8.3, self.content_width - 18) if impact else []

        total_h = 10.0 + 13.0 + len(a_lines) * 12.2 + len(i_lines) * 11.5 + 5.0
        self._ensure_space(min(total_h + 6.0, 220.0))

        top_y = self.y
        self._draw_rect(self.MARGIN_L, top_y - total_h, self.content_width, total_h, fill_rgb=(0.97, 0.99, 0.98), stroke_rgb=(0.82, 0.91, 0.87), line_w=0.6)
        self._draw_rect(self.MARGIN_L, top_y - total_h, 3.5, total_h, fill_rgb=(0.05, 0.58, 0.53))

        cy = top_y - 13.0
        self._draw_text(self.MARGIN_L + 10, cy, head, font="F2", size=9.2, rgb=(0.06, 0.35, 0.32))
        cy -= 13.0
        for ln in a_lines:
            self._draw_text(self.MARGIN_L + 10, cy, ln, font="F1", size=8.8, rgb=(0.09, 0.13, 0.20))
            cy -= 12.2
        for ln in i_lines:
            self._draw_text(self.MARGIN_L + 10, cy, ln, font="F1", size=8.3, rgb=(0.30, 0.37, 0.45))
            cy -= 11.5

        self.y = top_y - total_h - 6.0

    def finalize_bytes(self) -> bytes:
        total_pages = len(self.pages)
        # Añadir pie de página en cada página
        for p_idx, page_cmds in enumerate(self.pages, 1):
            footer_line = f"{self.MARGIN_L:.2f} 34.00 {self.content_width:.2f} 0.50 re 0.85 0.87 0.91 rg f".encode("ascii")
            left_txt = _to_winansi_pdf_literal(f"Wi-Fi & Enterprise Telemetry Analyzer - {self.subtitle}")
            right_txt = _to_winansi_pdf_literal(f"Pagina {p_idx} de {total_pages}")
            f_left = b"BT /F1 7.5 Tf 0.42 0.47 0.54 rg 1 0 0 1 42.00 22.00 Tm (" + left_txt + b") Tj ET"
            f_right = f"BT /F1 7.5 Tf 0.42 0.47 0.54 rg 1 0 0 1 {self.PAGE_W - self.MARGIN_R - 62:.2f} 22.00 Tm (".encode("ascii") + right_txt + b") Tj ET"
            page_cmds.extend([footer_line, f_left, f_right])

        # Ensamblar objetos PDF 1.4
        # 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold, 5: F3 Courier
        objects: List[bytes] = []
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        page_obj_nums: List[int] = []
        # Placeholder for obj 2 (/Pages)
        objects.append(b"")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")

        for page_cmds in self.pages:
            stream_raw = b"\n".join(page_cmds)
            stream_comp = zlib.compress(stream_raw, level=6)
            content_obj_num = len(objects) + 1
            objects.append(
                f"<< /Length {len(stream_comp)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
                + stream_comp
                + b"\nendstream"
            )
            page_obj_num = len(objects) + 1
            page_obj_nums.append(page_obj_num)
            objects.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.PAGE_W:.2f} {self.PAGE_H:.2f}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
                f"/Contents {content_obj_num} 0 R >>".encode("ascii")
            )

        kids_str = " ".join(f"{n} 0 R" for n in page_obj_nums)
        objects[1] = f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_nums)} >>".encode("ascii")

        buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: List[int] = [0]
        for idx, obj_body in enumerate(objects, 1):
            offsets.append(len(buf))
            buf.extend(f"{idx} 0 obj\n".encode("ascii"))
            buf.extend(obj_body)
            buf.extend(b"\nendobj\n")

        xref_pos = len(buf)
        buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        buf.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        buf.extend(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return bytes(buf)


def _render_pdf_pure_python(report_data: Dict[str, Any], output_pdf_path: str) -> Tuple[bool, str]:
    """Genera un PDF 1.4 válido usando únicamente Python estándar."""
    title = str(report_data.get("title") or "Informe Técnico de Diagnóstico Wi-Fi y Aplicaciones")
    location = str(report_data.get("location") or "General")
    zone = str(report_data.get("zone") or "Todas las zonas")
    model = str(report_data.get("model") or "gemini-4-hydrogen")
    generated_at = str(report_data.get("generated_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    sev = _get_severity_meta(report_data.get("overall_severity", "info"))

    pdf = _PurePythonPdfBuilder(title, f"{location} / {zone} ({generated_at})")
    meta_line = f"Sede: {location}  |  Zona: {zone}  |  Fecha: {generated_at}  |  Motor IA: {model}"
    pdf.add_header_banner(title, meta_line, sev["label"], sev["rgb"])

    exec_summary = str(report_data.get("executive_summary") or "").strip()
    if exec_summary:
        pdf.add_section_heading("Resumen Ejecutivo")
        pdf.add_paragraph(exec_summary)

    snapshot = report_data.get("telemetry_snapshot") or {}
    rf = snapshot.get("rf_state") or {}
    net = snapshot.get("local_network") or {}
    http_latest = snapshot.get("http_probe_latest") or {}
    profile = snapshot.get("physical_context_profile") or {}
    http_stats = report_data.get("http_stats") or {}
    cons_stats = http_stats.get("consolidated_statistics") or {}
    phase_avgs = http_stats.get("recent_phase_averages_ms") or {}
    roaming_summary = report_data.get("roaming_summary") or {}
    spectrum_summary = report_data.get("spectrum_summary") or {}

    if profile.get("configured"):
        pdf.add_section_heading("Contexto Físico del Sitio")
        phys_pairs = [
            ("Recinto / Altura APs", f"{profile.get('environment_type') or 'N/A'} | {profile.get('ceiling_height') or 'N/A'}"),
            ("Obstáculos RF", str(profile.get("obstacles") or "Ninguno reportado")),
            ("Dinámica / Terminal", f"{profile.get('test_mode') or 'N/A'} | {profile.get('client_device_type') or 'N/A'}"),
        ]
        if profile.get("custom_description"):
            phys_pairs.append(("Notas del sitio", str(profile.get("custom_description"))))
        pdf.add_kv_pairs(phys_pairs)

    findings = report_data.get("findings") or []
    if findings:
        pdf.add_section_heading(f"Hallazgos Técnicos Identificados ({len(findings)})")
        for idx, f in enumerate(findings, 1):
            pdf.add_finding_card(idx, f)

    recommendations = report_data.get("recommendations") or []
    if recommendations:
        pdf.add_section_heading(f"Plan de Recomendaciones Priorizadas ({len(recommendations)})")
        for idx, r in enumerate(recommendations, 1):
            pdf.add_recommendation_item(idx, r)

    raw_md = str(report_data.get("raw_markdown") or "").strip()
    if raw_md and (not findings or not recommendations):
        pdf.add_section_heading("Análisis Técnico Detallado")
        pdf.add_paragraph(raw_md)

    pdf.add_section_heading("Resumen de Telemetría Capturada")
    pdf.add_kv_pairs([
        ("SSID / AP / BSSID", f"{rf.get('ssid') or 'N/A'} | {rf.get('ap_name') or 'N/A'} ({rf.get('bssid') or 'N/A'})"),
        ("Señal RF / Banda / Canal", f"{_fmt_num(rf.get('signal_dbm'), ' dBm')} ({_fmt_num(rf.get('signal_pct'), '%')}) | {rf.get('band') or 'N/A'} Ch {rf.get('channel') or 'N/A'}"),
        ("SNR / Piso de Ruido", f"SNR: {_fmt_num(rf.get('snr_db'), ' dB')} ({rf.get('snr_quality') or 'N/A'}) | Ruido: {_fmt_num(rf.get('noise_dbm'), ' dBm')} ({rf.get('snr_source_label') or 'N/A'})"),
        ("Gateway Local / Ping", f"{net.get('gateway_ip') or 'N/A'} | {_fmt_num(net.get('gateway_ping_ms'), ' ms')}"),
        (
            "HTTP Sonda / Percentiles",
            f"URL: {http_latest.get('target_url') or 'N/A'} | TTFB: {_fmt_num(phase_avgs.get('ttfb_ms', http_latest.get('ttfb_ms')), ' ms')} | "
            f"P50: {_fmt_num(cons_stats.get('p50_latency_ms') or cons_stats.get('p50_ms'), ' ms')} | "
            f"P95: {_fmt_num(cons_stats.get('p95_latency_ms') or cons_stats.get('p95_ms'), ' ms')} | "
            f"Uptime: {_fmt_num(cons_stats.get('uptime_pct'), '%')}",
        ),
        (
            "Roaming y Espectro",
            f"Eventos: {roaming_summary.get('total_events_returned', 0)} | Críticos: {roaming_summary.get('critical_handoffs_count', 0)} | "
            f"Sticky Client: {'Sí' if spectrum_summary.get('sticky_client_detected') else 'No'} | "
            f"Co-canal: {spectrum_summary.get('co_channel_interferers_count', 0)}",
        ),
    ])

    conclusions = str(report_data.get("conclusions") or "").strip()
    if conclusions:
        pdf.add_section_heading("Conclusiones y Próximos Pasos")
        pdf.add_paragraph(conclusions)

    pdf_bytes = pdf.finalize_bytes()
    with open(output_pdf_path, "wb") as f:
        f.write(pdf_bytes)
    return True, "pure-python-pdf14"


# ==============================================================================
# Punto de entrada público
# ==============================================================================

def generate_ai_pdf_report(
    report_data: Dict[str, Any],
    output_dir: str,
    prefer_pure_python: bool = False,
) -> Dict[str, Any]:
    """
    Genera un archivo PDF técnico de hallazgos y recomendaciones en `output_dir`.
    Retorna metadatos del archivo creado (filename, full_path, file_size_bytes, engine, etc.).
    """
    os.makedirs(output_dir, exist_ok=True)
    now = datetime.datetime.now()
    generated_at = report_data.get("generated_at") or now.strftime("%Y-%m-%d %H:%M:%S")
    data_copy = dict(report_data)
    data_copy["generated_at"] = generated_at

    loc_slug = _sanitize_slug(data_copy.get("location") or "Sede", max_len=20)
    zone_slug = _sanitize_slug(data_copy.get("zone") or "Zona", max_len=20)
    ts_slug = now.strftime("%Y%m%d_%H%M%S")
    short_id = uuid.uuid4().hex[:6]
    filename = f"Informe_IA_{loc_slug}_{zone_slug}_{ts_slug}_{short_id}.pdf"
    full_path = os.path.join(output_dir, filename)

    ok = False
    engine = ""
    if not prefer_pure_python:
        ok, engine = _render_pdf_via_browser(data_copy, full_path)
    if not ok:
        ok, engine = _render_pdf_pure_python(data_copy, full_path)

    file_size = os.path.getsize(full_path) if os.path.isfile(full_path) else 0
    return {
        "status": "success" if ok and file_size > 0 else "error",
        "filename": filename,
        "full_path": full_path,
        "title": str(data_copy.get("title") or "Informe Técnico de Diagnóstico Wi-Fi y Aplicaciones"),
        "location": str(data_copy.get("location") or ""),
        "zone": str(data_copy.get("zone") or ""),
        "severity": _get_severity_meta(data_copy.get("overall_severity", "info"))["label"],
        "severity_key": str(data_copy.get("overall_severity") or "info").lower(),
        "model": str(data_copy.get("model") or ""),
        "findings_count": len(data_copy.get("findings") or []),
        "recommendations_count": len(data_copy.get("recommendations") or []),
        "file_size_bytes": file_size,
        "file_size_kb": round(file_size / 1024.0, 1),
        "engine": engine,
        "created_at": generated_at,
        "download_url": f"/api/agent/reports/download/{filename}",
        "preview_url": f"/api/agent/reports/download/{filename}?inline=1",
    }
