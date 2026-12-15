"""
Capa de Persistencia Relacional y Motor de Métricas SQLite (telemetry.db)
Wi-Fi & Enterprise Application Telemetry Analyzer.

Provee:
1. Conexiones thread-safe con modo WAL (Write-Ahead Logging) y PRAGMA busy_timeout=5000.
2. Tablas relacionales con índices optimizados:
   - telemetry_samples: Muestras sincronizadas de RF (dBm, canal, bitrates), ping local y HTTP.
   - roaming_events: Saltos entre Access Points (handoffs), deltas dBm y veredictos automáticos.
   - http_probe_history: Fases de latencia de Capa 7 (DNS, TCP, TLS, TTFB y Transferencia).
   - net_diag_history: Diagnósticos periódicos de multi-ping (Gateway, DNS) y Traceroute.
   - config: Configuración persistente del motor de telemetría y autenticación.
3. Agregaciones estadísticas avanzadas: Percentiles (P50, P90, P95, P99), Jitter (RFC 3550) y Uptime.
4. Generación de paquetes de auditoría (.ZIP con 4 CSVs y ficha técnica .TXT).
5. Sincronización jerárquica con el catálogo maestro data/sedes_zonas.json.
6. Purga segura de historiales con compactación y truncado de archivo WAL.
"""

import sqlite3
import datetime
import math
import json
import contextlib
import os
import csv
import io
from typing import Dict, Any, List, Optional, Tuple

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(CURRENT_DIR)
DB_FILE = os.path.join(CURRENT_DIR, "telemetry.db")
SEDES_ZONAS_FILE = os.path.join(PROJECT_ROOT, "data", "sedes_zonas.json")
if not os.path.exists(SEDES_ZONAS_FILE):
    alt_file = os.path.join(CURRENT_DIR, "sedes_zonas.json")
    if os.path.exists(alt_file):
        SEDES_ZONAS_FILE = alt_file

@contextlib.contextmanager
def get_connection():
    """Thread-safe context manager with WAL mode and busy timeout."""
    conn = sqlite3.connect(DB_FILE, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()

def init_db():
    """Initializes SQLite tables and creates indexes."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")

        # 1. Telemetry Samples (Wi-Fi RF + HTTP Probe)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS telemetry_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                location TEXT DEFAULT 'Sede Principal',
                zone TEXT DEFAULT '',
                -- Wi-Fi RF Metrics
                interface TEXT,
                ssid TEXT,
                bssid TEXT,
                ap_name TEXT,
                vendor TEXT,
                signal_dbm INTEGER,
                signal_pct INTEGER,
                noise_dbm INTEGER,
                snr_db INTEGER,
                snr_source TEXT DEFAULT '',
                channel INTEGER,
                band TEXT,
                tx_bitrate TEXT,
                rx_bitrate TEXT,
                gw_ping_ms REAL,
                -- HTTP Probe Metrics
                target_url TEXT,
                dns_ms REAL,
                tcp_ms REAL,
                tls_ms REAL,
                ttfb_ms REAL,
                transfer_ms REAL,
                total_ms REAL,
                cold_total_ms REAL,
                status_code INTEGER DEFAULT 0,
                is_error INTEGER DEFAULT 0,
                error_message TEXT,
                response_size_bytes INTEGER DEFAULT 0
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_loc ON telemetry_samples(location, timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_time ON telemetry_samples(timestamp)")

        # Non-destructive column migration for existing SQLite databases (SNR & Noise Floor)
        cursor.execute("PRAGMA table_info(telemetry_samples)")
        existing_cols = {row["name"] for row in cursor.fetchall()}
        if "noise_dbm" not in existing_cols:
            cursor.execute("ALTER TABLE telemetry_samples ADD COLUMN noise_dbm INTEGER")
        if "snr_db" not in existing_cols:
            cursor.execute("ALTER TABLE telemetry_samples ADD COLUMN snr_db INTEGER")
        if "snr_source" not in existing_cols:
            cursor.execute("ALTER TABLE telemetry_samples ADD COLUMN snr_source TEXT DEFAULT ''")

        # 2. Roaming Events
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS roaming_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                location TEXT DEFAULT 'Sede Principal',
                zone TEXT DEFAULT '',
                ssid TEXT,
                prev_bssid TEXT,
                prev_ap_name TEXT,
                prev_signal_dbm INTEGER,
                prev_snr_db INTEGER,
                prev_noise_dbm INTEGER,
                new_bssid TEXT,
                new_ap_name TEXT,
                new_signal_dbm INTEGER,
                new_snr_db INTEGER,
                new_noise_dbm INTEGER,
                delta_dbm INTEGER,
                delta_snr_db INTEGER,
                gw_ping_ms REAL,
                app_latency_ms REAL,
                verdict TEXT
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_roaming_time ON roaming_events(timestamp)")

        # Non-destructive column migration for existing SQLite databases (Roaming SNR & Noise)
        cursor.execute("PRAGMA table_info(roaming_events)")
        existing_roaming_cols = {row["name"] for row in cursor.fetchall()}
        for col_name in ("prev_snr_db", "prev_noise_dbm", "new_snr_db", "new_noise_dbm", "delta_snr_db"):
            if col_name not in existing_roaming_cols:
                cursor.execute(f"ALTER TABLE roaming_events ADD COLUMN {col_name} INTEGER")

        # 3. Network Diagnostics History
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS net_diag_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                location TEXT DEFAULT 'Sede Principal',
                zone TEXT DEFAULT '',
                target_url TEXT,
                results_json TEXT NOT NULL
            )
        """)

        # 4. HTTP Probe History (Individual Phase Latency Tests)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS http_probe_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                location TEXT DEFAULT 'Sede Principal',
                zone TEXT DEFAULT '',
                bssid TEXT,
                ap_name TEXT,
                signal_dbm INTEGER DEFAULT -100,
                target_url TEXT,
                dns_ms REAL DEFAULT 0.0,
                tcp_ms REAL DEFAULT 0.0,
                tls_ms REAL DEFAULT 0.0,
                ttfb_ms REAL DEFAULT 0.0,
                transfer_ms REAL DEFAULT 0.0,
                total_ms REAL DEFAULT 0.0,
                cold_total_ms REAL DEFAULT 0.0,
                status_code INTEGER DEFAULT 0,
                is_error INTEGER DEFAULT 0,
                error_message TEXT,
                response_size_bytes INTEGER DEFAULT 0
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_probe_hist_time ON http_probe_history(timestamp DESC)")

        # 5. Config Key-Value Store
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        # 6. Physical Environment Context Profiles per (location, zone)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS zone_context_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                location TEXT NOT NULL,
                zone TEXT NOT NULL,
                environment_type TEXT DEFAULT '',
                ceiling_height TEXT DEFAULT '',
                obstacles TEXT DEFAULT '',
                test_mode TEXT DEFAULT '',
                client_device_type TEXT DEFAULT '',
                interference_notes TEXT DEFAULT '',
                expected_users TEXT DEFAULT '',
                custom_description TEXT DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(location, zone)
            )
        """)

        # 7. Real-time Situational Field Annotations (User answers to AI in-loop questions)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_annotations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                location TEXT NOT NULL,
                zone TEXT NOT NULL,
                trigger_type TEXT DEFAULT 'manual',
                question_text TEXT DEFAULT '',
                user_answer TEXT NOT NULL,
                telemetry_snapshot_json TEXT DEFAULT '{}'
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_annotations_loc ON agent_annotations(location, zone, timestamp DESC)")

        # 8. AI Diagnosis & Multi-turn Conversation History
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ai_diagnosis_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                location TEXT DEFAULT '',
                zone TEXT DEFAULT '',
                model TEXT DEFAULT 'gemini-4-hydrogen',
                interaction_id TEXT DEFAULT '',
                previous_interaction_id TEXT DEFAULT '',
                mode TEXT DEFAULT 'chat',
                user_prompt TEXT NOT NULL,
                ai_response TEXT NOT NULL,
                tools_used_json TEXT DEFAULT '[]',
                context_summary_json TEXT DEFAULT '{}'
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ai_hist_time ON ai_diagnosis_history(timestamp DESC)")

        # 9. AI Generated PDF Reports Metadata
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ai_generated_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                created_at TEXT NOT NULL,
                filename TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                location TEXT DEFAULT '',
                zone TEXT DEFAULT '',
                severity TEXT DEFAULT 'INFORMATIVO',
                severity_key TEXT DEFAULT 'info',
                model TEXT DEFAULT 'gemini-4-hydrogen',
                findings_count INTEGER DEFAULT 0,
                recommendations_count INTEGER DEFAULT 0,
                file_size_bytes INTEGER DEFAULT 0,
                engine TEXT DEFAULT ''
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ai_reports_time ON ai_generated_reports(timestamp DESC)")

        # Default configuration values
        default_zones = {
            "Bodega_CLEN": ["Rack:1-5", "Rack:6-10", "Rack:11-15", "Rack:16-20", "Muelles:Entrada", "Muelles:Despacho", "Mezanine", "Bunker"],
            "Tienda_Principal": ["Cajas:1-4", "Cajas:5-8", "Piso de Ventas:Pasillo Central", "Mostrador Atencion", "Bodega Tienda", "Probadores"],
            "Sede_Administrativa": ["Recepcion Piso 1", "Presidencia y Gerencia", "Sala de Juntas A", "Operaciones Piso 2", "Tecnologia e Infraestructura"]
        }

        defaults = {
            "target_url": "https://1.1.1.1",
            "active_preset": "custom",
            "probe_interval_seconds": "5",
            "probe_timeout_seconds": "5",
            "auto_probe_enabled": "1",
            "verify_ssl": "1",
            "location_name": "Tienda_Principal",
            "current_zone": "Cajas:1-4",
            "zones_by_location": json.dumps(default_zones, ensure_ascii=False),
            "auth_enabled": "0",
            "auth_type": "none",
            "auth_domain": "",
            "auth_user": "",
            "auth_password": "",
            "auth_token": "",
            "net_diag_interval_minutes": "10",
            "extra_ping_targets": "8.8.8.8, 1.1.1.1",
            "excluded_ping_targets": "",
            "selected_wifi_interface": "",
            "capture_enabled": "1",
            "gemini_api_key_enc": "",
            "gemini_model": "gemini-4-hydrogen"
        }
        for k, v in defaults.items():
            cursor.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", (k, v))

        # Auto-migración de modelos Gemini obsoletos guardados en instalaciones previas
        legacy_model_migrations = {
            "gemini-4-argon": "gemini-4-carbon",
            "gemini-3.8-flash": "gemini-4-hydrogen",
            "gemini-3.7-flash": "gemini-4-hydrogen",
            "gemini-3-pro-preview": "gemini-4-carbon",
            "gemini-2.5-pro": "gemini-4-hydrogen",
            "gemini-2.5-flash": "gemini-3.5-flash-lite",
        }
        cursor.execute("SELECT value FROM config WHERE key = 'gemini_model'")
        row_model = cursor.fetchone()
        if row_model and row_model["value"] in legacy_model_migrations:
            cursor.execute(
                "UPDATE config SET value = ? WHERE key = 'gemini_model'",
                (legacy_model_migrations[row_model["value"]],),
            )
        conn.commit()

    auto_preload_sedes_zonas()

def get_config() -> Dict[str, str]:
    """Retrieves all configuration keys and values."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM config")
        return {row['key']: row['value'] for row in cursor.fetchall()}

def set_config(key: str, value: str):
    """Sets or updates a single configuration key."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, str(value)))
        conn.commit()

def update_config(data: Dict[str, Any]):
    """Updates multiple configuration keys in a transaction."""
    with get_connection() as conn:
        cursor = conn.cursor()
        for k, v in data.items():
            cursor.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (k, str(v)))
        conn.commit()

def save_telemetry_sample(sample: Dict[str, Any]) -> int:
    """Inserts a combined Wi-Fi + HTTP telemetry sample into SQLite."""
    ts = sample.get('timestamp') or datetime.datetime.now().timestamp()
    created_at = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    cfg = get_config()
    loc = sample.get('location') or cfg.get('location_name', 'Sede Principal')
    zone = sample.get('zone') if sample.get('zone') is not None else cfg.get('current_zone', '')

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO telemetry_samples (
                timestamp, created_at, location, zone,
                interface, ssid, bssid, ap_name, vendor,
                signal_dbm, signal_pct, noise_dbm, snr_db, snr_source, channel, band,
                tx_bitrate, rx_bitrate, gw_ping_ms,
                target_url, dns_ms, tcp_ms, tls_ms, ttfb_ms, transfer_ms,
                total_ms, cold_total_ms, status_code, is_error, error_message, response_size_bytes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ts, created_at, loc, zone,
            sample.get('interface'),
            sample.get('ssid'),
            sample.get('bssid'),
            sample.get('ap_name'),
            sample.get('vendor'),
            sample.get('signal_dbm', -100),
            sample.get('signal_pct', 0),
            sample.get('noise_dbm'),
            sample.get('snr_db'),
            sample.get('snr_source', ''),
            sample.get('channel', 0),
            sample.get('band', 'Desconocida'),
            sample.get('tx_bitrate', 'N/A'),
            sample.get('rx_bitrate', 'N/A'),
            sample.get('gw_ping_ms'),
            sample.get('target_url'),
            sample.get('dns_ms', 0.0),
            sample.get('tcp_ms', 0.0),
            sample.get('tls_ms', 0.0),
            sample.get('ttfb_ms', 0.0),
            sample.get('transfer_ms', 0.0),
            sample.get('total_ms', 0.0),
            sample.get('cold_total_ms', 0.0),
            sample.get('status_code', 0),
            1 if sample.get('is_error') else 0,
            sample.get('error_message'),
            sample.get('response_size_bytes', 0)
        ))
        conn.commit()
        return cursor.lastrowid

def save_roaming_event(event: Dict[str, Any]) -> int:
    """Inserts a roaming handoff event with location and latency impact into SQLite."""
    ts = event.get('timestamp_raw') or datetime.datetime.now().timestamp()
    created_at = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    cfg = get_config()
    loc = event.get('location') or cfg.get('location_name', 'Sede Principal')
    zone = event.get('zone') if event.get('zone') is not None else cfg.get('current_zone', '')

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO roaming_events (
                timestamp, created_at, location, zone,
                ssid, prev_bssid, prev_ap_name, prev_signal_dbm, prev_snr_db, prev_noise_dbm,
                new_bssid, new_ap_name, new_signal_dbm, new_snr_db, new_noise_dbm,
                delta_dbm, delta_snr_db,
                gw_ping_ms, app_latency_ms, verdict
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ts, created_at, loc, zone,
            event.get('ssid'),
            event.get('prev_bssid'),
            event.get('prev_ap_name'),
            event.get('prev_signal_dbm'),
            event.get('prev_snr_db'),
            event.get('prev_noise_dbm'),
            event.get('new_bssid'),
            event.get('new_ap_name'),
            event.get('new_signal_dbm'),
            event.get('new_snr_db'),
            event.get('new_noise_dbm'),
            event.get('delta_dbm'),
            event.get('delta_snr_db'),
            event.get('gw_ping_ms') or event.get('ping_ms'),
            event.get('app_latency_ms'),
            event.get('verdict')
        ))
        conn.commit()
        return cursor.lastrowid

def parse_date_range(start_date: Optional[str] = None, end_date: Optional[str] = None) -> Tuple[Optional[float], Optional[float]]:
    """Converts YYYY-MM-DD string inputs to UTC timestamps (start at 00:00:00, end at next day 00:00:00)."""
    start_ts = None
    end_ts = None
    if start_date and str(start_date).strip() not in ('', 'all', 'null', 'undefined'):
        try:
            dt = datetime.datetime.strptime(str(start_date).strip(), "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
            start_ts = dt.timestamp()
        except Exception:
            pass
    if end_date and str(end_date).strip() not in ('', 'all', 'null', 'undefined'):
        try:
            dt = (datetime.datetime.strptime(str(end_date).strip(), "%Y-%m-%d") + datetime.timedelta(days=1)).replace(tzinfo=datetime.timezone.utc)
            end_ts = dt.timestamp()
        except Exception:
            pass
    return start_ts, end_ts

def get_roaming_events(
    limit: int = 50,
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Retrieves roaming events with optional filtering."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM roaming_events WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != 'all':
            query += " AND zone = ?"
            params.append(zone_filter)
        start_ts, end_ts = parse_date_range(start_date, end_date)
        if start_ts is not None:
            query += " AND timestamp >= ?"
            params.append(start_ts)
        if end_ts is not None:
            query += " AND timestamp < ?"
            params.append(end_ts)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        rows = cursor.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            # Add formatted date and time for UI convenience
            dt = datetime.datetime.fromtimestamp(d['timestamp'])
            d['time'] = dt.strftime("%H:%M:%S")
            d['date'] = dt.strftime("%Y-%m-%d")
            d['ping_ms'] = d['gw_ping_ms']
            result.append(d)
        return result

def save_net_diag(results: List[Dict[str, Any]], location: Optional[str] = None, zone: Optional[str] = None, target_url: Optional[str] = None) -> int:
    """Saves a complete network diagnostic run (multi-ping + traceroutes)."""
    ts = datetime.datetime.now().timestamp()
    created_at = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    cfg = get_config()
    loc = location or cfg.get('location_name', 'Sede Principal')
    z = zone if zone is not None else cfg.get('current_zone', '')
    url = target_url or cfg.get('target_url', '')

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO net_diag_history (timestamp, created_at, location, zone, target_url, results_json)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (ts, created_at, loc, z, url, json.dumps(results, ensure_ascii=False)))
        conn.commit()
        return cursor.lastrowid

def get_net_diag_history(limit: int = 15, location_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retrieves recent network diagnostic runs."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM net_diag_history WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            query += " AND location = ?"
            params.append(location_filter)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        rows = cursor.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            try:
                d['results'] = json.loads(d['results_json'])
            except Exception:
                d['results'] = []
            result.append(d)
        return result

def save_http_probe(
    probe_res: Dict[str, Any],
    location: Optional[str] = None,
    zone: Optional[str] = None,
    bssid: Optional[str] = None,
    ap_name: Optional[str] = None,
    signal_dbm: Optional[int] = None
) -> int:
    """Saves an individual HTTP latency test probe record."""
    ts = probe_res.get('timestamp') or datetime.datetime.now().timestamp()
    created_at = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    cfg = get_config()
    loc = location or cfg.get('location_name', 'Sede Principal')
    z = zone if zone is not None else cfg.get('current_zone', '')
    url = probe_res.get('url') or cfg.get('target_url', '')

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO http_probe_history (
                timestamp, created_at, location, zone,
                bssid, ap_name, signal_dbm, target_url,
                dns_ms, tcp_ms, tls_ms, ttfb_ms, transfer_ms,
                total_ms, cold_total_ms, status_code, is_error,
                error_message, response_size_bytes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            ts, created_at, loc, z,
            bssid or '', ap_name or '', signal_dbm if signal_dbm is not None else -100,
            url,
            probe_res.get('dns_ms', 0.0) or 0.0,
            probe_res.get('tcp_ms', 0.0) or 0.0,
            probe_res.get('tls_ms', 0.0) or 0.0,
            probe_res.get('ttfb_ms', 0.0) or 0.0,
            probe_res.get('transfer_ms', 0.0) or 0.0,
            probe_res.get('total_ms', 0.0) or 0.0,
            probe_res.get('cold_total_ms', 0.0) or 0.0,
            probe_res.get('status_code', 0) or 0,
            1 if probe_res.get('is_error') else 0,
            probe_res.get('error_message') or '',
            probe_res.get('response_size_bytes', 0) or 0
        ))
        conn.commit()
        return cursor.lastrowid

def get_http_probe_history(
    limit: int = 50,
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Retrieves recent HTTP latency probe tests."""
    with get_connection() as conn:
        cursor = conn.cursor()
        start_ts, end_ts = parse_date_range(start_date, end_date)

        def _query_probes(loc_f: Optional[str], zone_f: Optional[str]) -> List[Dict[str, Any]]:
            q = "SELECT * FROM http_probe_history WHERE 1=1"
            p: List[Any] = []
            if loc_f and loc_f not in ('all', ''):
                q += " AND location = ?"
                p.append(loc_f)
            if zone_f and zone_f not in ('all', ''):
                q += " AND zone = ?"
                p.append(zone_f)
            if start_ts is not None:
                q += " AND timestamp >= ?"
                p.append(start_ts)
            if end_ts is not None:
                q += " AND timestamp < ?"
                p.append(end_ts)
            q += " ORDER BY id DESC LIMIT ?"
            p.append(limit)
            cursor.execute(q, p)
            out = []
            for r in cursor.fetchall():
                d = dict(r)
                dt = datetime.datetime.fromtimestamp(d['timestamp'])
                d['time'] = dt.strftime("%H:%M:%S")
                d['date'] = dt.strftime("%Y-%m-%d")
                out.append(d)
            return out

        def _query_samples_fallback(loc_f: Optional[str], zone_f: Optional[str]) -> List[Dict[str, Any]]:
            qf = """
                SELECT id, timestamp, created_at, location, zone, bssid, ap_name, signal_dbm,
                       target_url, dns_ms, tcp_ms, tls_ms, ttfb_ms, transfer_ms,
                       total_ms, cold_total_ms, status_code, is_error, error_message, response_size_bytes
                FROM telemetry_samples
                WHERE total_ms > 0
            """
            pf: List[Any] = []
            if loc_f and loc_f not in ('all', ''):
                qf += " AND location = ?"
                pf.append(loc_f)
            if zone_f and zone_f not in ('all', ''):
                qf += " AND zone = ?"
                pf.append(zone_f)
            if start_ts is not None:
                qf += " AND timestamp >= ?"
                pf.append(start_ts)
            if end_ts is not None:
                qf += " AND timestamp < ?"
                pf.append(end_ts)
            qf += " ORDER BY id DESC LIMIT ?"
            pf.append(limit)
            cursor.execute(qf, pf)
            out = []
            for r in cursor.fetchall():
                d = dict(r)
                dt = datetime.datetime.fromtimestamp(d['timestamp'])
                d['time'] = dt.strftime("%H:%M:%S")
                d['date'] = dt.strftime("%Y-%m-%d")
                out.append(d)
            return out

        # 1. Exact (location, zone) match in http_probe_history
        result = _query_probes(location_filter, zone_filter)

        # 2. Exact (location, zone) match in telemetry_samples
        if not result:
            result = _query_samples_fallback(location_filter, zone_filter)

        # 3. Same location (any zone) if current zone was just switched and has no probes yet
        if not result and location_filter and location_filter not in ('all', '') and zone_filter not in ('all', '', None):
            result = _query_probes(location_filter, 'all') or _query_samples_fallback(location_filter, 'all')

        # 4. Global recent probes if current location was just switched and has no probes yet
        if not result and (location_filter not in ('all', '', None) or zone_filter not in ('all', '', None)):
            result = _query_probes('all', 'all') or _query_samples_fallback('all', 'all')

        return result

def get_recent_samples(limit: int = 60, location_filter: Optional[str] = None, zone_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    """Returns recent telemetry samples for live charts."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM telemetry_samples WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != 'all':
            query += " AND zone = ?"
            params.append(zone_filter)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        rows = cursor.fetchall()
        # Return in chronological order
        result = [dict(r) for r in reversed(rows)]
        for r in result:
            dt = datetime.datetime.fromtimestamp(r['timestamp'])
            r['time'] = dt.strftime("%H:%M:%S")
            r['ping_ms'] = r['gw_ping_ms']
        return result

def calculate_percentile(sorted_list: List[float], p: float) -> float:
    """Calculates percentile p (0 to 100) from a sorted list of floats."""
    if not sorted_list:
        return 0.0
    n = len(sorted_list)
    if n == 1:
        return sorted_list[0]
    k = (n - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_list[int(k)]
    d0 = sorted_list[int(f)] * (c - k)
    d1 = sorted_list[int(c)] * (k - f)
    return round(d0 + d1, 2)

def get_statistics(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> Dict[str, Any]:
    """Calculates overall statistics, averages, percentiles, and Wi-Fi health."""
    with get_connection() as conn:
        cursor = conn.cursor()
        where_clause = " WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            where_clause += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != 'all':
            where_clause += " AND zone = ?"
            params.append(zone_filter)
        start_ts, end_ts = parse_date_range(start_date, end_date)
        if start_ts is not None:
            where_clause += " AND timestamp >= ?"
            params.append(start_ts)
        if end_ts is not None:
            where_clause += " AND timestamp < ?"
            params.append(end_ts)

        cursor.execute(f"SELECT COUNT(*) FROM telemetry_samples{where_clause}", params)
        total_samples = cursor.fetchone()[0]

        if total_samples == 0:
            return {
                "total_samples": 0,
                "successful_samples": 0,
                "error_samples": 0,
                "uptime_percentage": 100.0,
                "averages": {"total": 0, "dns": 0, "tcp": 0, "tls": 0, "ttfb": 0, "transfer": 0, "signal_dbm": 0, "noise_dbm": None, "snr_db": None, "gw_ping": 0},
                "peaks": {"total": 0, "signal_dbm": 0, "snr_db": None, "gw_ping": 0},
                "mins": {"total": 0, "signal_dbm": 0, "snr_db": None, "gw_ping": 0},
                "percentiles": {"p50": 0, "p90": 0, "p95": 0, "p99": 0},
                "jitter": 0.0,
                "roaming_count": 0
            }

        cursor.execute(f"SELECT COUNT(*) FROM telemetry_samples{where_clause} AND is_error = 0 AND total_ms > 0", params)
        successful_samples = cursor.fetchone()[0]
        error_samples = total_samples - successful_samples
        uptime_percentage = round((successful_samples / total_samples) * 100, 2) if total_samples > 0 else 100.0

        # Wi-Fi & HTTP Averages
        cursor.execute(f"""
            SELECT 
                AVG(total_ms), AVG(dns_ms), AVG(tcp_ms), AVG(tls_ms), AVG(ttfb_ms), AVG(transfer_ms),
                MAX(total_ms), MIN(total_ms),
                AVG(signal_dbm), MAX(signal_dbm), MIN(signal_dbm),
                AVG(gw_ping_ms), MAX(gw_ping_ms), MIN(gw_ping_ms)
            FROM telemetry_samples {where_clause} AND is_error = 0 AND total_ms > 0
        """, params)
        row = cursor.fetchone()

        # SNR & Noise Floor statistics across all RF samples in scope (independent of HTTP status)
        cursor.execute(f"""
            SELECT AVG(snr_db), MAX(snr_db), MIN(snr_db), AVG(noise_dbm)
            FROM telemetry_samples {where_clause} AND snr_db IS NOT NULL
        """, params)
        snr_row = cursor.fetchone()
        avg_snr = round(snr_row[0], 1) if snr_row and snr_row[0] is not None else None
        max_snr = round(snr_row[1], 1) if snr_row and snr_row[1] is not None else None
        min_snr = round(snr_row[2], 1) if snr_row and snr_row[2] is not None else None
        avg_noise = round(snr_row[3], 1) if snr_row and snr_row[3] is not None else None

        averages = {
            "total": round(row[0] or 0, 2), "dns": round(row[1] or 0, 2), "tcp": round(row[2] or 0, 2),
            "tls": round(row[3] or 0, 2), "ttfb": round(row[4] or 0, 2), "transfer": round(row[5] or 0, 2),
            "signal_dbm": round(row[8] or 0, 1), "noise_dbm": avg_noise, "snr_db": avg_snr, "gw_ping": round(row[11] or 0, 2)
        }
        peaks = {
            "total": round(row[6] or 0, 2),
            "signal_dbm": round(row[9] or 0, 1),
            "snr_db": max_snr,
            "gw_ping": round(row[12] or 0, 2)
        }
        mins = {
            "total": round(row[7] or 0, 2),
            "signal_dbm": round(row[10] or 0, 1),
            "snr_db": min_snr,
            "gw_ping": round(row[13] or 0, 2)
        }

        # Percentiles & Jitter
        cursor.execute(f"SELECT total_ms FROM telemetry_samples {where_clause} AND is_error = 0 AND total_ms > 0 ORDER BY total_ms ASC", params)
        latencies = [r[0] for r in cursor.fetchall()]
        percentiles = {
            "p50": calculate_percentile(latencies, 50),
            "p90": calculate_percentile(latencies, 90),
            "p95": calculate_percentile(latencies, 95),
            "p99": calculate_percentile(latencies, 99)
        }

        jitter = 0.0
        if len(latencies) >= 2:
            diffs = [abs(latencies[i] - latencies[i-1]) for i in range(1, len(latencies))]
            jitter = round(sum(diffs) / len(diffs), 2)

        # Count roaming events in same scope
        cursor.execute(f"SELECT COUNT(*) FROM roaming_events{where_clause}", params)
        roaming_count = cursor.fetchone()[0]

        return {
            "total_samples": total_samples,
            "successful_samples": successful_samples,
            "error_samples": error_samples,
            "uptime_percentage": uptime_percentage,
            "averages": averages,
            "peaks": peaks,
            "mins": mins,
            "percentiles": percentiles,
            "jitter": jitter,
            "roaming_count": roaming_count
        }

def get_locations(only_with_data: bool = False, configured_only: bool = False) -> List[str]:
    """Returns list of distinct configured/recorded locations."""
    if configured_only:
        cfg = get_config()
        raw = cfg.get("zones_by_location", "")
        try:
            mapping = json.loads(raw) if raw else {}
        except Exception:
            mapping = {}
        if not mapping:
            mapping = get_location_zones_map()
        return list(mapping.keys())

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT location FROM telemetry_samples WHERE location IS NOT NULL AND location != '' ORDER BY location ASC")
        db_locs = [r[0] for r in cursor.fetchall()]

    if only_with_data:
        return db_locs

    cfg = get_config()
    raw = cfg.get("zones_by_location", "")
    try:
        mapping = json.loads(raw) if raw else {}
    except Exception:
        mapping = {}

    curr_loc = cfg.get("location_name", "")
    all_locs = []
    # Prioritize configured sedes in mapping
    for l in (list(mapping.keys()) + ([curr_loc] if curr_loc else []) + db_locs):
        l_str = str(l).strip()
        if l_str and l_str not in all_locs:
            all_locs.append(l_str)
    return all_locs

def get_location_zones_map() -> Dict[str, List[str]]:
    """
    Returns mapping of Sede -> list of configured zones.
    Only returns currently configured zones from config or sedes_zonas.json.
    Does NOT contaminate active configuration with obsolete historical samples.
    """
    cfg = get_config()
    raw = cfg.get("zones_by_location", "")
    mapping: Dict[str, List[str]] = {}
    if raw:
        try:
            mapping = json.loads(raw)
        except Exception:
            mapping = {}

    if not mapping and os.path.exists(SEDES_ZONAS_FILE):
        try:
            with open(SEDES_ZONAS_FILE, "r", encoding="utf-8") as f:
                file_data = json.load(f)
            if isinstance(file_data, dict):
                mapping = file_data
                set_config("zones_by_location", json.dumps(mapping, ensure_ascii=False))
        except Exception:
            pass

    return mapping

def set_location_zones(location: str, zones: List[str]):
    """Replaces zones list for a specific location."""
    mapping = get_location_zones_map()
    mapping[location] = [z.strip() for z in zones if z.strip()]
    set_config("zones_by_location", json.dumps(mapping, ensure_ascii=False))

def add_zone_to_location(location: str, zone: str):
    """Adds a single zone to a location."""
    mapping = get_location_zones_map()
    if location not in mapping:
        mapping[location] = []
    z_clean = zone.strip()
    if z_clean and z_clean not in mapping[location]:
        mapping[location].append(z_clean)
        set_config("zones_by_location", json.dumps(mapping, ensure_ascii=False))

def remove_zone_from_location(location: str, zone: str):
    """Removes a single zone from a location in the active configuration."""
    mapping = get_location_zones_map()
    if location in mapping:
        z_clean = zone.strip()
        mapping[location] = [z for z in mapping[location] if z != z_clean]
        set_config("zones_by_location", json.dumps(mapping, ensure_ascii=False))

def delete_location(location: str):
    """Removes a location from configuration."""
    mapping = get_location_zones_map()
    if location in mapping:
        del mapping[location]
        set_config("zones_by_location", json.dumps(mapping, ensure_ascii=False))

def reload_sedes_zonas_file(overwrite: bool = True) -> Dict[str, List[str]]:
    """
    Reloads sedes_zonas.json cleanly into SQLite config.
    When overwrite=True (default when clicking 'Recargar sedes_zonas.json'):
    - Sedes present in sedes_zonas.json have their zones cleanly replaced by the exact JSON list.
    - Eliminates obsolete / combined historical zones that are no longer in the JSON.
    - Preserves custom sedes added by user that are not present in the JSON file.
    """
    if not os.path.exists(SEDES_ZONAS_FILE):
        return get_location_zones_map()

    try:
        with open(SEDES_ZONAS_FILE, "r", encoding="utf-8") as f:
            file_data = json.load(f)
    except Exception:
        return get_location_zones_map()

    if not isinstance(file_data, dict):
        return get_location_zones_map()

    clean_file_map: Dict[str, List[str]] = {}
    for loc, zones in file_data.items():
        loc_clean = str(loc).strip()
        if not loc_clean:
            continue
        clean_file_map[loc_clean] = []
        if isinstance(zones, list):
            for z in zones:
                z_str = str(z).strip()
                if z_str and z_str not in clean_file_map[loc_clean]:
                    clean_file_map[loc_clean].append(z_str)

    cfg = get_config()
    raw = cfg.get("zones_by_location", "")
    try:
        current_map = json.loads(raw) if raw else {}
    except Exception:
        current_map = {}

    if overwrite:
        # Strictly replace zones for all sedes present in sedes_zonas.json
        result_map: Dict[str, List[str]] = {}
        # 1. Sedes from file in exact order
        for loc, zones in clean_file_map.items():
            result_map[loc] = list(zones)
        # 2. Preserve any user-created custom sedes not in file
        for loc, zones in current_map.items():
            if loc not in result_map:
                result_map[loc] = list(zones)
    else:
        result_map = dict(current_map)
        for loc, zones in clean_file_map.items():
            if loc not in result_map:
                result_map[loc] = list(zones)
            else:
                for z in zones:
                    if z not in result_map[loc]:
                        result_map[loc].append(z)

    set_config("zones_by_location", json.dumps(result_map, ensure_ascii=False))
    return result_map

def auto_preload_sedes_zonas():
    """Loads sedes_zonas.json into config if not yet configured."""
    cfg = get_config()
    raw = cfg.get("zones_by_location", "")
    if not raw or raw == "{}":
        reload_sedes_zonas_file(overwrite=True)

def import_sedes_zonas_data(content: str, overwrite: bool = False) -> Dict[str, Any]:
    """
    Parses and imports Sedes & Zonas from JSON or CSV text.
    Supports:
    - JSON mapping: {"Sede": ["Zona 1", "Zona 2"]}
    - JSON list: [{"sede": "...", "zona": "..."}, ...] or [{"location": "...", "zones": [...]}]
    - CSV / Delimited: Sede,Zona (with autodetection of delimiter and header)
    """
    if not content or not content.strip():
        raise ValueError("El archivo está vacío")

    new_map: Dict[str, List[str]] = {}
    content_clean = content.strip()

    # 1. Try parsing as JSON first
    parsed_json = None
    if content_clean.startswith('{') or content_clean.startswith('['):
        try:
            parsed_json = json.loads(content_clean)
        except Exception:
            parsed_json = None

    if parsed_json is not None:
        if isinstance(parsed_json, dict):
            for loc, zones in parsed_json.items():
                loc_clean = str(loc).strip()
                if not loc_clean:
                    continue
                if loc_clean not in new_map:
                    new_map[loc_clean] = []
                if isinstance(zones, list):
                    for z in zones:
                        z_str = str(z).strip()
                        if z_str and z_str not in new_map[loc_clean]:
                            new_map[loc_clean].append(z_str)
                elif isinstance(zones, str) and zones.strip():
                    new_map[loc_clean].append(zones.strip())
        elif isinstance(parsed_json, list):
            for item in parsed_json:
                if isinstance(item, dict):
                    loc = item.get('sede') or item.get('location') or item.get('nombre') or item.get('name')
                    zones = item.get('zonas') or item.get('zones') or item.get('zona') or item.get('zone')
                    if loc:
                        loc_clean = str(loc).strip()
                        if loc_clean not in new_map:
                            new_map[loc_clean] = []
                        if isinstance(zones, list):
                            for z in zones:
                                z_str = str(z).strip()
                                if z_str and z_str not in new_map[loc_clean]:
                                    new_map[loc_clean].append(z_str)
                        elif zones:
                            z_str = str(zones).strip()
                            if z_str and z_str not in new_map[loc_clean]:
                                new_map[loc_clean].append(z_str)

    # 2. If not JSON, parse as CSV/Delimited
    if not new_map:
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        if not lines:
            raise ValueError("No se encontraron líneas con datos en el archivo")

        first_line = lines[0]
        # Auto-detect delimiter
        delimiter = ','
        for d in [',', ';', '\t', '|']:
            if d in first_line:
                delimiter = d
                break

        reader = csv.reader(lines, delimiter=delimiter)
        for i, row in enumerate(reader):
            if not row:
                continue
            cleaned_row = [c.strip() for c in row if c.strip()]
            if not cleaned_row:
                continue

            # Check if first row is header
            if i == 0:
                first_cell = cleaned_row[0].lower()
                if any(h in first_cell for h in ['sede', 'location', 'tienda', 'almacen', 'site']):
                    continue

            loc = cleaned_row[0]
            if not loc:
                continue
            if loc not in new_map:
                new_map[loc] = []

            # Remaining columns are zones
            if len(cleaned_row) > 1:
                for z in cleaned_row[1:]:
                    if z and z not in new_map[loc]:
                        new_map[loc].append(z)
            else:
                if 'Zona General' not in new_map[loc]:
                    new_map[loc].append('Zona General')

    if not new_map:
        raise ValueError("No se pudieron identificar Sedes y Zonas válidas en el archivo")

    current_map = {} if overwrite else get_location_zones_map()

    total_added_sedes = 0
    total_added_zones = 0

    for loc, zones in new_map.items():
        if loc not in current_map:
            current_map[loc] = []
            total_added_sedes += 1
        for z in zones:
            if z not in current_map[loc]:
                current_map[loc].append(z)
                total_added_zones += 1

    # Save to config
    set_config("zones_by_location", json.dumps(current_map, ensure_ascii=False))

    # Also sync to SEDES_ZONAS_FILE if possible
    try:
        os.makedirs(os.path.dirname(SEDES_ZONAS_FILE), exist_ok=True)
        with open(SEDES_ZONAS_FILE, "w", encoding="utf-8") as f:
            json.dump(current_map, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    return {
        "status": "success",
        "sedes_count": len(current_map),
        "zones_count": sum(len(v) for v in current_map.values()),
        "imported_sedes": total_added_sedes,
        "imported_zones": total_added_zones,
        "locations": list(current_map.keys()),
        "mapping": current_map
    }

def export_sedes_zonas_csv() -> str:
    """Exports current Sedes & Zonas to CSV."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Sede", "Zona"])
    mapping = get_location_zones_map()
    for loc, zones in sorted(mapping.items()):
        if not zones:
            writer.writerow([loc, "Zona General"])
        else:
            for z in zones:
                writer.writerow([loc, z])
    return output.getvalue()

def export_telemetry_csv(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> str:
    """Exports all telemetry samples into CSV string with date range filtering."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "Fecha_Hora_UTC", "Timestamp", "Sede", "Zona",
        "SSID", "BSSID", "Nombre_AP", "Fabricante", "Signal_dBm", "Signal_Pct",
        "Noise_dBm", "SNR_dB", "SNR_Fuente",
        "Canal", "Banda", "TX_Rate", "RX_Rate", "Ping_Gateway_ms",
        "Target_URL", "DNS_ms", "TCP_ms", "TLS_ms", "TTFB_ms", "Transfer_ms",
        "Total_HTTP_ms", "Cold_Total_ms", "Status_Code", "Error", "Error_Msg"
    ])
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM telemetry_samples WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != 'all':
            query += " AND zone = ?"
            params.append(zone_filter)
        start_ts, end_ts = parse_date_range(start_date, end_date)
        if start_ts is not None:
            query += " AND timestamp >= ?"
            params.append(start_ts)
        if end_ts is not None:
            query += " AND timestamp < ?"
            params.append(end_ts)
        query += " ORDER BY id ASC"
        cursor.execute(query, params)
        for r in cursor.fetchall():
            writer.writerow([
                r['id'], r['created_at'], r['timestamp'], r['location'], r['zone'],
                r['ssid'], r['bssid'], r['ap_name'], r['vendor'], r['signal_dbm'], r['signal_pct'],
                r['noise_dbm'] if 'noise_dbm' in r.keys() else '',
                r['snr_db'] if 'snr_db' in r.keys() else '',
                r['snr_source'] if 'snr_source' in r.keys() else '',
                r['channel'], r['band'], r['tx_bitrate'], r['rx_bitrate'], r['gw_ping_ms'],
                r['target_url'], r['dns_ms'], r['tcp_ms'], r['tls_ms'], r['ttfb_ms'], r['transfer_ms'],
                r['total_ms'], r['cold_total_ms'], r['status_code'], r['is_error'], r['error_message']
            ])
    return output.getvalue()

def export_roaming_csv(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> str:
    """Exports roaming handoff events into CSV string with date range filtering."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "Fecha_Hora_UTC", "Timestamp", "Sede", "Zona", "SSID",
        "AP_Anterior_BSSID", "AP_Anterior_Nombre", "Signal_Anterior_dBm", "SNR_Anterior_dB", "Ruido_Anterior_dBm",
        "AP_Nuevo_BSSID", "AP_Nuevo_Nombre", "Signal_Nuevo_dBm", "SNR_Nuevo_dB", "Ruido_Nuevo_dBm",
        "Delta_dBm", "Delta_SNR_dB", "Ping_Gateway_ms", "Latencia_App_ms", "Veredicto"
    ])
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM roaming_events WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != 'all':
            query += " AND zone = ?"
            params.append(zone_filter)
        start_ts, end_ts = parse_date_range(start_date, end_date)
        if start_ts is not None:
            query += " AND timestamp >= ?"
            params.append(start_ts)
        if end_ts is not None:
            query += " AND timestamp < ?"
            params.append(end_ts)
        query += " ORDER BY id ASC"
        cursor.execute(query, params)
        for r in cursor.fetchall():
            cols = r.keys()
            writer.writerow([
                r['id'], r['created_at'], r['timestamp'], r['location'], r['zone'], r['ssid'],
                r['prev_bssid'], r['prev_ap_name'], r['prev_signal_dbm'],
                r['prev_snr_db'] if 'prev_snr_db' in cols else '',
                r['prev_noise_dbm'] if 'prev_noise_dbm' in cols else '',
                r['new_bssid'], r['new_ap_name'], r['new_signal_dbm'],
                r['new_snr_db'] if 'new_snr_db' in cols else '',
                r['new_noise_dbm'] if 'new_noise_dbm' in cols else '',
                r['delta_dbm'],
                r['delta_snr_db'] if 'delta_snr_db' in cols else '',
                r['gw_ping_ms'], r['app_latency_ms'], r['verdict']
            ])
    return output.getvalue()

def export_http_probes_csv(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> str:
    """Exports HTTP probe phase latency history into CSV string with date range filtering."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "Fecha_Hora_UTC", "Timestamp", "Hora", "Fecha", "Sede", "Zona",
        "AP_Nombre", "BSSID", "Signal_dBm", "Target_URL", "HTTP_Status",
        "DNS_ms", "TCP_ms", "TLS_ms", "TTFB_ms", "Transfer_ms",
        "Total_Activo_ms", "Cold_Total_ms", "Error", "Error_Msg"
    ])
    probes = get_http_probe_history(limit=50000, location_filter=location_filter, zone_filter=zone_filter, start_date=start_date, end_date=end_date)
    for r in probes:
        writer.writerow([
            r.get('id', ''), r.get('created_at', ''), r.get('timestamp', 0), r.get('time', ''), r.get('date', ''),
            r.get('location', ''), r.get('zone', ''), r.get('ap_name', ''), r.get('bssid', ''),
            r.get('signal_dbm', ''), r.get('target_url', ''), r.get('status_code', 0),
            r.get('dns_ms', 0), r.get('tcp_ms', 0), r.get('tls_ms', 0), r.get('ttfb_ms', 0),
            r.get('transfer_ms', 0), r.get('total_ms', 0), r.get('cold_total_ms', 0),
            r.get('is_error', 0), r.get('error_message', '')
        ])
    return output.getvalue()

def export_icmp_diag_csv(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None
) -> str:
    """Exports ICMP ping & traceroute diagnostic history into CSV string with date range filtering."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Run_ID", "Fecha_Hora_UTC", "Timestamp", "Sede", "Zona", "Target_URL_Configurada",
        "Target_Tipo", "Target_Nombre", "Target_Host", "Estado",
        "Ping_Min_ms", "Ping_Avg_ms", "Ping_Max_ms", "Jitter_mdev_ms",
        "Perdida_Pct", "Traceroute_Saltos", "Traceroute_Alcanzado", "Traceroute_Ruta", "Error"
    ])
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM net_diag_history WHERE 1=1"
        params = []
        if location_filter and location_filter != 'all':
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != 'all':
            query += " AND zone = ?"
            params.append(zone_filter)
        start_ts, end_ts = parse_date_range(start_date, end_date)
        if start_ts is not None:
            query += " AND timestamp >= ?"
            params.append(start_ts)
        if end_ts is not None:
            query += " AND timestamp < ?"
            params.append(end_ts)
        query += " ORDER BY id ASC"
        cursor.execute(query, params)
        for r in cursor.fetchall():
            run_id = r['id']
            created_at = r['created_at']
            ts = r['timestamp']
            loc = r['location']
            z = r['zone']
            url = r['target_url'] or ''
            try:
                targets = json.loads(r['results_json'])
            except Exception:
                targets = []
            for t in targets:
                p = t.get('ping', {})
                tr = t.get('traceroute', {})
                hops = tr.get('hops', [])
                path_parts = []
                for h in hops:
                    rtt = f"{h.get('rtt_ms')}ms" if h.get('rtt_ms') is not None else "timeout"
                    path_parts.append(f"#{h.get('hop')}:{h.get('ip')} ({rtt})")
                path_str = " -> ".join(path_parts) if path_parts else ""

                writer.writerow([
                    run_id, created_at, ts, loc, z, url,
                    t.get('type', 'target'), t.get('name', t.get('host', '')), t.get('host', ''), t.get('status', 'healthy'),
                    p.get('min_ms', ''), p.get('avg_ms', ''), p.get('max_ms', ''), p.get('mdev_ms', ''),
                    p.get('loss_pct', 0.0), tr.get('hops_count', len(hops)), tr.get('reached', False),
                    path_str, p.get('error') or tr.get('error') or ''
                ])
    return output.getvalue()

def clear_history(scope: str = 'all'):
    """Clears history tables according to scope ('telemetry', 'roaming', 'diag', 'probes', 'ai', 'all')."""
    with get_connection() as conn:
        cursor = conn.cursor()
        if scope in ('telemetry', 'all'):
            cursor.execute("DELETE FROM telemetry_samples")
        if scope in ('roaming', 'all'):
            cursor.execute("DELETE FROM roaming_events")
        if scope in ('diag', 'all'):
            cursor.execute("DELETE FROM net_diag_history")
        if scope in ('probes', 'all'):
            cursor.execute("DELETE FROM http_probe_history")
        if scope in ('ai', 'all'):
            cursor.execute("DELETE FROM ai_diagnosis_history")
            cursor.execute("DELETE FROM agent_annotations")
        conn.commit()
        if scope == 'all':
            try:
                cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass


# ==============================================================================
# Zone Physical Context Profiles & AI Agent History Persistence
# ==============================================================================

def get_zone_context_profile(location: Optional[str] = None, zone: Optional[str] = None) -> Dict[str, Any]:
    """Retrieves the physical environment profile for a specific (location, zone).
    Supports hierarchical inheritance: if a specific zone has no profile configured,
    it automatically falls back to the Sede Master Walk-Test profile (zone = '__ALL__' or zone = '').
    """
    cfg = get_config()
    loc = (location or cfg.get("location_name", "Tienda_Principal")).strip()
    zn = (zone if zone is not None else cfg.get("current_zone", "")).strip()
    with get_connection() as conn:
        cursor = conn.cursor()
        # 1. Try exact match for (location, zone)
        cursor.execute(
            "SELECT * FROM zone_context_profiles WHERE location = ? AND zone = ?",
            (loc, zn),
        )
        row = cursor.fetchone()

        # 2. If no exact match or zone profile is empty, try Sede Master Profile (__ALL__ or '')
        is_inherited = False
        inherited_from = ""
        if not row and zn not in ("", "__ALL__", "Todas las Zonas (Recorrido)"):
            cursor.execute(
                "SELECT * FROM zone_context_profiles WHERE location = ? AND zone IN ('__ALL__', '') ORDER BY (zone = '__ALL__') DESC LIMIT 1",
                (loc,),
            )
            fallback_row = cursor.fetchone()
            if fallback_row:
                row = fallback_row
                is_inherited = True
                inherited_from = f"Perfil Maestro de Recorrido ({loc})"

        if not row:
            return {
                "location": loc,
                "zone": zn,
                "configured": False,
                "is_inherited": False,
                "inherited_from": "",
                "environment_type": "",
                "ceiling_height": "",
                "obstacles": "",
                "test_mode": "",
                "client_device_type": "",
                "interference_notes": "",
                "expected_users": "",
                "custom_description": "",
                "updated_at": "",
            }
        data = dict(row)
        data["configured"] = bool(
            data.get("environment_type")
            or data.get("ceiling_height")
            or data.get("obstacles")
            or data.get("test_mode")
            or data.get("client_device_type")
            or data.get("custom_description")
        )
        data["is_inherited"] = is_inherited
        data["inherited_from"] = inherited_from
        return data


def save_zone_context_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Saves or updates the physical environment context profile for a (location, zone).
    If apply_to_all_zones is True, saves it as the Sede Master Walk-Test Profile ('__ALL__')
    and propagates it to all zones within the location.
    """
    cfg = get_config()
    loc = (profile.get("location") or cfg.get("location_name", "Tienda_Principal")).strip()
    zn = (profile.get("zone") if profile.get("zone") is not None else cfg.get("current_zone", "")).strip()
    apply_to_all = bool(profile.get("apply_to_all_zones") or zn in ("__ALL__", "Todas las Zonas (Recorrido)", "all"))
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    env_type = str(profile.get("environment_type", "")).strip()
    ceiling = str(profile.get("ceiling_height", "")).strip()
    obstacles = profile.get("obstacles", "")
    if isinstance(obstacles, list):
        obstacles = ", ".join(str(x).strip() for x in obstacles if str(x).strip())
    else:
        obstacles = str(obstacles).strip()
    test_mode = str(profile.get("test_mode", "")).strip()
    device_type = str(profile.get("client_device_type", "")).strip()
    interference = profile.get("interference_notes", "")
    if isinstance(interference, list):
        interference = ", ".join(str(x).strip() for x in interference if str(x).strip())
    else:
        interference = str(interference).strip()
    expected_users = str(profile.get("expected_users", "")).strip()
    custom_desc = str(profile.get("custom_description", "")).strip()

    target_zones = [zn]
    if apply_to_all:
        target_zones = ["__ALL__", ""]
        if zn and zn not in target_zones:
            target_zones.append(zn)
        # Also include all registered zones for this location in sedes_zonas.json
        try:
            catalogs = get_all_sedes_zonas()
            for s in catalogs:
                if s.get("name") == loc:
                    for z in s.get("zones", []):
                        z_name = z if isinstance(z, str) else z.get("name")
                        if z_name and z_name not in target_zones:
                            target_zones.append(z_name)
        except Exception:
            pass

    with get_connection() as conn:
        cursor = conn.cursor()
        for target_zn in target_zones:
            cursor.execute(
                """
                INSERT INTO zone_context_profiles (
                    location, zone, environment_type, ceiling_height, obstacles,
                    test_mode, client_device_type, interference_notes, expected_users,
                    custom_description, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(location, zone) DO UPDATE SET
                    environment_type = excluded.environment_type,
                    ceiling_height = excluded.ceiling_height,
                    obstacles = excluded.obstacles,
                    test_mode = excluded.test_mode,
                    client_device_type = excluded.client_device_type,
                    interference_notes = excluded.interference_notes,
                    expected_users = excluded.expected_users,
                    custom_description = excluded.custom_description,
                    updated_at = excluded.updated_at
                """,
                (
                    loc, target_zn, env_type, ceiling, obstacles,
                    test_mode, device_type, interference, expected_users,
                    custom_desc, now_iso,
                ),
            )
        conn.commit()
    return get_zone_context_profile(loc, zn)


def get_all_zone_context_profiles(location_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists all configured zone physical context profiles."""
    with get_connection() as conn:
        cursor = conn.cursor()
        if location_filter and location_filter != "all":
            cursor.execute(
                "SELECT * FROM zone_context_profiles WHERE location = ? ORDER BY updated_at DESC",
                (location_filter,),
            )
        else:
            cursor.execute("SELECT * FROM zone_context_profiles ORDER BY location ASC, zone ASC")
        return [dict(r) for r in cursor.fetchall()]


def save_agent_annotation(annotation: Dict[str, Any]) -> Dict[str, Any]:
    """Saves a real-time situational observation answered by the user during capture."""
    cfg = get_config()
    ts = annotation.get("timestamp") or datetime.datetime.now().timestamp()
    now_iso = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    loc = (annotation.get("location") or cfg.get("location_name", "Tienda_Principal")).strip()
    zn = (annotation.get("zone") if annotation.get("zone") is not None else cfg.get("current_zone", "")).strip()
    trigger_type = str(annotation.get("trigger_type", "situational")).strip()
    question_text = str(annotation.get("question_text", "")).strip()
    user_answer = str(annotation.get("user_answer", "")).strip()
    snap = annotation.get("telemetry_snapshot") or {}
    snap_json = json.dumps(snap, ensure_ascii=False) if isinstance(snap, dict) else str(snap)

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO agent_annotations (
                timestamp, created_at, location, zone, trigger_type,
                question_text, user_answer, telemetry_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, now_iso, loc, zn, trigger_type, question_text, user_answer, snap_json),
        )
        conn.commit()
        row_id = cursor.lastrowid
    return {
        "id": row_id,
        "timestamp": ts,
        "created_at": now_iso,
        "location": loc,
        "zone": zn,
        "trigger_type": trigger_type,
        "question_text": question_text,
        "user_answer": user_answer,
    }


def get_agent_annotations(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    """Retrieves recent situational annotations for a location/zone."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM agent_annotations WHERE 1=1"
        params: List[Any] = []
        if location_filter and location_filter != "all":
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != "all":
            query += " AND zone = ?"
            params.append(zone_filter)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        rows = []
        for r in cursor.fetchall():
            d = dict(r)
            try:
                d["telemetry_snapshot"] = json.loads(d.get("telemetry_snapshot_json") or "{}")
            except Exception:
                d["telemetry_snapshot"] = {}
            rows.append(d)
        return rows


def save_ai_diagnosis(entry: Dict[str, Any]) -> int:
    """Persists an AI diagnosis turn into ai_diagnosis_history."""
    cfg = get_config()
    ts = entry.get("timestamp") or datetime.datetime.now().timestamp()
    now_iso = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    loc = (entry.get("location") or cfg.get("location_name", "Tienda_Principal")).strip()
    zn = (entry.get("zone") if entry.get("zone") is not None else cfg.get("current_zone", "")).strip()
    model = str(entry.get("model", "gemini-4-hydrogen"))
    interaction_id = str(entry.get("interaction_id", "") or "")
    prev_id = str(entry.get("previous_interaction_id", "") or "")
    mode = str(entry.get("mode", "chat"))
    user_prompt = str(entry.get("user_prompt", ""))
    ai_response = str(entry.get("ai_response", ""))
    tools_used = entry.get("tools_used") or []
    ctx_summary = entry.get("context_summary") or {}

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO ai_diagnosis_history (
                timestamp, created_at, location, zone, model,
                interaction_id, previous_interaction_id, mode,
                user_prompt, ai_response, tools_used_json, context_summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts, now_iso, loc, zn, model,
                interaction_id, prev_id, mode,
                user_prompt, ai_response,
                json.dumps(tools_used, ensure_ascii=False),
                json.dumps(ctx_summary, ensure_ascii=False),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_ai_diagnosis_history(
    location_filter: Optional[str] = None,
    zone_filter: Optional[str] = None,
    limit: int = 25,
) -> List[Dict[str, Any]]:
    """Retrieves recent AI diagnosis conversations."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM ai_diagnosis_history WHERE 1=1"
        params: List[Any] = []
        if location_filter and location_filter != "all":
            query += " AND location = ?"
            params.append(location_filter)
        if zone_filter and zone_filter != "all":
            query += " AND zone = ?"
            params.append(zone_filter)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        result = []
        for r in cursor.fetchall():
            d = dict(r)
            try:
                d["tools_used"] = json.loads(d.get("tools_used_json") or "[]")
            except Exception:
                d["tools_used"] = []
            try:
                d["context_summary"] = json.loads(d.get("context_summary_json") or "{}")
            except Exception:
                d["context_summary"] = {}
            result.append(d)
        return result


def save_ai_generated_report(meta: Dict[str, Any]) -> int:
    """Persists metadata for a PDF report generated by the AI module."""
    ts = meta.get("timestamp") or datetime.datetime.now().timestamp()
    created_at = str(meta.get("created_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    filename = str(meta.get("filename") or "").strip()
    if not filename:
        return 0
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR REPLACE INTO ai_generated_reports (
                timestamp, created_at, filename, title, location, zone,
                severity, severity_key, model, findings_count,
                recommendations_count, file_size_bytes, engine
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                created_at,
                filename,
                str(meta.get("title") or "Informe Técnico IA"),
                str(meta.get("location") or ""),
                str(meta.get("zone") or ""),
                str(meta.get("severity") or "INFORMATIVO"),
                str(meta.get("severity_key") or "info"),
                str(meta.get("model") or "gemini-4-hydrogen"),
                int(meta.get("findings_count") or 0),
                int(meta.get("recommendations_count") or 0),
                int(meta.get("file_size_bytes") or 0),
                str(meta.get("engine") or ""),
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_ai_generated_reports(
    location_filter: Optional[str] = None,
    limit: int = 30,
    reports_dir: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Lists generated PDF reports ordered from newest to oldest."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = "SELECT * FROM ai_generated_reports WHERE 1=1"
        params: List[Any] = []
        if location_filter and location_filter != "all":
            query += " AND location = ?"
            params.append(location_filter)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, params)
        rows = []
        for r in cursor.fetchall():
            d = dict(r)
            fn = d.get("filename", "")
            if reports_dir and not os.path.isfile(os.path.join(reports_dir, fn)):
                continue
            d["file_size_kb"] = round((d.get("file_size_bytes") or 0) / 1024.0, 1)
            d["download_url"] = f"/api/agent/reports/download/{fn}"
            d["preview_url"] = f"/api/agent/reports/download/{fn}?inline=1"
            rows.append(d)
        return rows


def delete_ai_generated_report(filename: str) -> bool:
    """Removes a report record by filename."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM ai_generated_reports WHERE filename = ?", (filename,))
        conn.commit()
        return cursor.rowcount > 0

if __name__ == '__main__':
    print("Initializing SQLite database telemetry.db...")
    init_db()
    print("Database initialized successfully.")
    cfg = get_config()
    print("Loaded config count:", len(cfg))
    locs = get_locations()
    print("Available locations:", locs)
