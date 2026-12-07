"""SQLite persistence for forecast snapshots, alerts, rules, and notification settings."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .alerts import DEFAULT_ALERT_RULES
from .models import SnowAlert


class SnowWatchStorage:
    """Thread-safe SQLite store for snow watch state and history."""

    def __init__(self, db_path: str | Path = "snow_watch.db"):
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fetched_at TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS alerts (
                    id TEXT PRIMARY KEY,
                    campsite_id TEXT NOT NULL,
                    campsite_name TEXT NOT NULL,
                    rule_code TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    gear_advice TEXT NOT NULL,
                    triggered_at TEXT NOT NULL,
                    models_json TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    notified INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );

                -- IMD measured district-average rainfall (24 h to 08:30 IST). IMD's page only shows
                -- the latest day, so the app keeps each day it sees to build up a history.
                CREATE TABLE IF NOT EXISTS imd_rainfall (
                    district TEXT NOT NULL,
                    date TEXT NOT NULL,
                    actual_mm REAL,
                    normal_mm REAL,
                    period TEXT,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (district, date)
                );
                """
            )
            # Seed default rules if missing
            cur = conn.execute("SELECT value_json FROM settings WHERE key = 'alert_rules'")
            if cur.fetchone() is None:
                conn.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?)",
                    ("alert_rules", json.dumps(DEFAULT_ALERT_RULES)),
                )
            cur = conn.execute("SELECT value_json FROM settings WHERE key = 'notifications'")
            if cur.fetchone() is None:
                conn.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?)",
                    (
                        "notifications",
                        json.dumps({
                            "macos_desktop": False,
                            "webhook_url": "",
                            "min_severity": "ADVISORY",
                        }),
                    ),
                )

    def get_rules(self) -> Dict[str, float]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = 'alert_rules'").fetchone()
            if not row:
                return dict(DEFAULT_ALERT_RULES)
            saved = json.loads(row["value_json"])
            return {**DEFAULT_ALERT_RULES, **saved}

    def update_rules(self, new_rules: Dict[str, Any]) -> Dict[str, float]:
        current = self.get_rules()
        for k, v in new_rules.items():
            if k in DEFAULT_ALERT_RULES:
                current[k] = float(v)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value_json) VALUES (?, ?)",
                ("alert_rules", json.dumps(current)),
            )
        return current

    def get_notification_config(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM settings WHERE key = 'notifications'").fetchone()
            if not row:
                return {"macos_desktop": False, "webhook_url": "", "min_severity": "ADVISORY"}
            return json.loads(row["value_json"])

    def update_notification_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        current = self.get_notification_config()
        if "macos_desktop" in cfg:
            current["macos_desktop"] = bool(cfg["macos_desktop"])
        if "webhook_url" in cfg:
            current["webhook_url"] = str(cfg["webhook_url"]).strip()
        if "min_severity" in cfg and cfg["min_severity"] in ("WATCH", "ADVISORY", "WARNING"):
            current["min_severity"] = cfg["min_severity"]
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value_json) VALUES (?, ?)",
                ("notifications", json.dumps(current)),
            )
        return current

    def save_snapshot(self, fetched_at: str, mode: str, payload: Dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO snapshots (fetched_at, mode, payload_json) VALUES (?, ?, ?)",
                (fetched_at, mode, json.dumps(payload)),
            )
            # Keep last 60 snapshots to avoid unbounded DB growth
            conn.execute(
                """
                DELETE FROM snapshots
                WHERE id NOT IN (SELECT id FROM snapshots ORDER BY id DESC LIMIT 60)
                """
            )

    def upsert_imd_rainfall(self, district: str, record: Dict[str, Any], fetched_at: str) -> None:
        if not record or not record.get("date"):
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO imd_rainfall (district, date, actual_mm, normal_mm, period, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(district, date) DO UPDATE SET
                    actual_mm = excluded.actual_mm,
                    normal_mm = excluded.normal_mm,
                    period = excluded.period,
                    fetched_at = excluded.fetched_at
                """,
                (district, record["date"], record.get("actual_mm"), record.get("normal_mm"), record.get("period"), fetched_at),
            )

    def get_imd_rainfall(self, district: str, limit: int = 7) -> List[Dict[str, Any]]:
        """Most recent `limit` days, oldest first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT date, actual_mm, normal_mm, period FROM imd_rainfall WHERE district = ? ORDER BY date DESC LIMIT ?",
                (district, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_latest_snapshot(self) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
            return json.loads(row["payload_json"]) if row else None

    def get_snapshot_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, fetched_at, mode, payload_json FROM snapshots ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            history = []
            for r in rows:
                data = json.loads(r["payload_json"])
                history.append(
                    {
                        "id": r["id"],
                        "fetched_at": r["fetched_at"],
                        "mode": r["mode"],
                        "overall_level": data.get("overall_level"),
                        "peak_snow_72h_cm": data.get("peak_snow_72h_cm"),
                        "active_alert_count": data.get("active_alert_count"),
                    }
                )
            return history

    def upsert_alerts(self, alerts: List[SnowAlert]) -> List[SnowAlert]:
        """Store alerts and return newly inserted (unnotified) alerts."""
        newly_created: List[SnowAlert] = []
        with self._lock, self._connect() as conn:
            for a in alerts:
                existing = conn.execute("SELECT acknowledged, notified FROM alerts WHERE id = ?", (a.id,)).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO alerts (
                            id, campsite_id, campsite_name, rule_code, severity,
                            title, message, gear_advice, triggered_at,
                            models_json, metrics_json, acknowledged, notified
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)
                        """,
                        (
                            a.id,
                            a.campsite_id,
                            a.campsite_name,
                            a.rule_code,
                            a.severity,
                            a.title,
                            a.message,
                            a.gear_advice,
                            a.triggered_at,
                            json.dumps(a.models_supporting),
                            json.dumps(a.metrics),
                        ),
                    )
                    newly_created.append(a)
                else:
                    a.acknowledged = bool(existing["acknowledged"])
                    conn.execute(
                        """
                        UPDATE alerts
                        SET message = ?, gear_advice = ?, triggered_at = ?, models_json = ?, metrics_json = ?
                        WHERE id = ?
                        """,
                        (
                            a.message,
                            a.gear_advice,
                            a.triggered_at,
                            json.dumps(a.models_supporting),
                            json.dumps(a.metrics),
                            a.id,
                        ),
                    )
        return newly_created

    def unnotified_ids(self, alert_ids: List[str]) -> List[str]:
        """The given alerts that have been neither notified nor acknowledged."""
        if not alert_ids:
            return []
        with self._lock, self._connect() as conn:
            placeholders = ",".join("?" for _ in alert_ids)
            rows = conn.execute(
                f"SELECT id FROM alerts WHERE notified = 0 AND acknowledged = 0 AND id IN ({placeholders})", alert_ids
            ).fetchall()
        return [r["id"] for r in rows]

    def mark_notified(self, alert_ids: List[str]) -> None:
        if not alert_ids:
            return
        with self._lock, self._connect() as conn:
            placeholders = ",".join("?" for _ in alert_ids)
            conn.execute(f"UPDATE alerts SET notified = 1 WHERE id IN ({placeholders})", alert_ids)

    def acknowledge_alert(self, alert_id: str, ack: bool = True) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE alerts SET acknowledged = ? WHERE id = ?", (1 if ack else 0, alert_id))
            return cur.rowcount > 0

    def list_alerts(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alerts ORDER BY triggered_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                out.append(
                    {
                        "id": r["id"],
                        "campsite_id": r["campsite_id"],
                        "campsite_name": r["campsite_name"],
                        "rule_code": r["rule_code"],
                        "severity": r["severity"],
                        "title": r["title"],
                        "message": r["message"],
                        "gear_advice": r["gear_advice"],
                        "triggered_at": r["triggered_at"],
                        "models_supporting": json.loads(r["models_json"]),
                        "metrics": json.loads(r["metrics_json"]),
                        "acknowledged": bool(r["acknowledged"]),
                        "notified": bool(r["notified"]),
                    }
                )
            return out
