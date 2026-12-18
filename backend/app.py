"""ClassPulse AI — Privacy-preserving, offline-first multimodal classroom backend.

Runs solely on the Python 3 standard library (http.server + sqlite3 + urllib).
Serves both /api/* JSON/export endpoints and static frontend assets.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import mimetypes
import os
import socket
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
DEFAULT_DB_PATH = ROOT_DIR / "classpulse.db"
DEFAULT_ENV_PATH = ROOT_DIR / ".env"

SEED_STUDENTS = [
    ("STU-1001", "Aarav Patel", "Row 1 - Left", "Present", "cv_auto", 0.96, 86.0),
    ("STU-1002", "Maya Lin", "Row 1 - Center", "Present", "cv_auto", 0.94, 89.0),
    ("STU-1003", "Liam O'Connor", "Row 1 - Right", "Present", "cv_auto", 0.91, 81.0),
    ("STU-1004", "Sofia Rossi", "Row 2 - Left", "Present", "cv_auto", 0.95, 84.0),
    ("STU-1005", "Noah Kim", "Row 2 - Center", "Late", "manual", 0.78, 72.0),
    ("STU-1006", "Zara Al-Mansoor", "Row 2 - Right", "Present", "cv_auto", 0.93, 88.0),
    ("STU-1007", "Ethan Brooks", "Row 3 - Left", "Absent", "manual", 0.0, 62.0),
    ("STU-1008", "Priya Nair", "Row 3 - Center", "Present", "cv_auto", 0.92, 85.0),
    ("STU-1009", "Lucas Silva", "Row 3 - Right", "Absent", "manual", 0.0, 64.0),
    ("STU-1010", "Hannah Meyer", "Row 4 - Center", "Present", "cv_auto", 0.90, 79.0),
]

SEED_SIGNALS = [
    {"video": 74.0, "audio": 52.0, "text": 60.0, "lum": 68.0, "snr": 22.0, "preset": "baseline"},
    {"video": 78.0, "audio": 56.0, "text": 64.0, "lum": 70.0, "snr": 23.0, "preset": "baseline"},
    {"video": 81.0, "audio": 61.0, "text": 70.0, "lum": 72.0, "snr": 24.0, "preset": "high_focus"},
    {"video": 79.0, "audio": 68.0, "text": 74.0, "lum": 69.0, "snr": 21.0, "preset": "qa_spike"},
    {"video": 83.0, "audio": 59.0, "text": 72.0, "lum": 71.0, "snr": 24.0, "preset": "high_focus"},
]

DEFAULT_SETTINGS: dict[str, str] = {
    "privacy_anonymize": "true",
    "privacy_pixelate": "true",
    "ephemeral_media_only": "true",
    "low_light_compensation": "true",
    "low_light_threshold": "35",
    "noise_floor_db": "12",
    "weight_video": "0.45",
    "weight_audio": "0.35",
    "weight_text": "0.20",
    "use_cloud_ai": "false",
    "roll_call_seconds_saved": "180",
    "session_name": "CS-301: Multimodal Machine Learning",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def parse_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def load_env_file(env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load KEY=VALUE pairs from .env using only the Python standard library."""
    loaded: dict[str, str] = {}
    if not env_path.exists():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        if key:
            loaded[key] = val
            os.environ.setdefault(key, val)
    return loaded


def mask_api_key(key: str) -> str:
    """Return a masked representation like 'AQ.Ab8...-3qw' without leaking the secret."""
    cleaned = (key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 10:
        if len(cleaned) <= 4:
            return "***"
        return f"{cleaned[:2]}...{cleaned[-2:]}"
    return f"{cleaned[:6]}...{cleaned[-4:]}"


def anonymize_student_id(student_code: str, salt: str = "classpulse-v1") -> str:
    """Generate a deterministic SHA-256 ANON-... identifier."""
    digest = hashlib.sha256(f"{salt}:{student_code}".encode("utf-8")).hexdigest()[:12].upper()
    return f"ANON-{digest}"


class ClassPulseStore:
    """Thread-safe SQLite repository and multimodal analytics engine."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH, env_path: Path = DEFAULT_ENV_PATH) -> None:
        self.db_path = Path(db_path)
        self.env_path = Path(env_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._env_values = load_env_file(self.env_path)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_api_key(self) -> str:
        # Refresh from .env if not already present in environment
        if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("CLASSPULSE_API_KEY"):
            self._env_values = load_env_file(self.env_path)
        return (
            os.environ.get("GEMINI_API_KEY")
            or os.environ.get("CLASSPULSE_API_KEY")
            or self._env_values.get("GEMINI_API_KEY")
            or self._env_values.get("CLASSPULSE_API_KEY")
            or ""
        ).strip()

    def get_api_config(self) -> dict[str, Any]:
        key = self.get_api_key()
        return {
            "configured": bool(key),
            "masked": mask_api_key(key),
            "provider": "gemini",
        }

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS students (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_code TEXT UNIQUE NOT NULL,
                    anon_id TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    display_label TEXT NOT NULL,
                    seat_zone TEXT NOT NULL,
                    attendance_status TEXT NOT NULL DEFAULT 'Absent',
                    attendance_source TEXT NOT NULL DEFAULT 'manual',
                    confidence REAL NOT NULL DEFAULT 0.0,
                    last_seen_at TEXT NOT NULL,
                    engagement_score REAL NOT NULL DEFAULT 75.0,
                    enrolled_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS signal_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    video_activity REAL NOT NULL,
                    audio_activity REAL NOT NULL,
                    text_participation REAL NOT NULL,
                    luminance REAL NOT NULL,
                    snr_db REAL NOT NULL,
                    low_light_boost REAL NOT NULL,
                    raw_engagement REAL NOT NULL,
                    engagement_score REAL NOT NULL,
                    attention_score REAL NOT NULL,
                    confusion_index REAL NOT NULL,
                    emotion_happy REAL NOT NULL,
                    emotion_focused REAL NOT NULL,
                    emotion_confused REAL NOT NULL,
                    preset TEXT NOT NULL DEFAULT 'live'
                );

                CREATE TABLE IF NOT EXISTS agent_insights (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    observe TEXT NOT NULL,
                    analyze TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    recommend TEXT NOT NULL,
                    alert_level TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

            count = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
            if count == 0:
                self._seed_initial_data(conn)
            conn.commit()

    def _seed_initial_data(self, conn: sqlite3.Connection) -> None:
        now = utc_now_iso()
        for code, name, zone, status, source, conf, eng in SEED_STUDENTS:
            anon_id = anonymize_student_id(code)
            label = f"Learner {anon_id[-4:]}"
            conn.execute(
                """
                INSERT INTO students (
                    student_code, anon_id, name, display_label, seat_zone,
                    attendance_status, attendance_source, confidence,
                    last_seen_at, engagement_score, enrolled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, anon_id, name, label, zone, status, source, conf, now, eng, now),
            )

        settings = self._read_settings_from_conn(conn)
        for sig in SEED_SIGNALS:
            metrics = self._compute_fusion(
                video_activity=sig["video"],
                audio_activity=sig["audio"],
                text_participation=sig["text"],
                luminance=sig["lum"],
                snr_db=sig["snr"],
                settings=settings,
                preset=sig["preset"],
            )
            conn.execute(
                """
                INSERT INTO signal_logs (
                    timestamp, video_activity, audio_activity, text_participation,
                    luminance, snr_db, low_light_boost, raw_engagement,
                    engagement_score, attention_score, confusion_index,
                    emotion_happy, emotion_focused, emotion_confused, preset
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    metrics["video_activity"],
                    metrics["audio_activity"],
                    metrics["text_participation"],
                    metrics["luminance"],
                    metrics["snr_db"],
                    metrics["low_light_boost"],
                    metrics["raw_engagement"],
                    metrics["engagement_score"],
                    metrics["attention_score"],
                    metrics["confusion_index"],
                    metrics["emotion_happy"],
                    metrics["emotion_focused"],
                    metrics["emotion_confused"],
                    sig["preset"],
                ),
            )

        insight = self._build_local_oarr(conn, settings)
        self._save_insight(conn, insight)

    def _read_settings_from_conn(self, conn: sqlite3.Connection) -> dict[str, Any]:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw = dict(DEFAULT_SETTINGS)
        for row in rows:
            raw[row["key"]] = row["value"]
        return {
            "privacy_anonymize": parse_bool(raw["privacy_anonymize"], True),
            "privacy_pixelate": parse_bool(raw["privacy_pixelate"], True),
            "ephemeral_media_only": parse_bool(raw["ephemeral_media_only"], True),
            "low_light_compensation": parse_bool(raw["low_light_compensation"], True),
            "low_light_threshold": clamp(parse_float(raw["low_light_threshold"], 35.0), 5.0, 80.0),
            "noise_floor_db": clamp(parse_float(raw["noise_floor_db"], 12.0), 1.0, 35.0),
            "weight_video": clamp(parse_float(raw["weight_video"], 0.45), 0.0, 1.0),
            "weight_audio": clamp(parse_float(raw["weight_audio"], 0.35), 0.0, 1.0),
            "weight_text": clamp(parse_float(raw["weight_text"], 0.20), 0.0, 1.0),
            "use_cloud_ai": parse_bool(raw["use_cloud_ai"], False),
            "roll_call_seconds_saved": int(clamp(parse_float(raw["roll_call_seconds_saved"], 180.0), 0.0, 100000.0)),
            "session_name": raw.get("session_name") or DEFAULT_SETTINGS["session_name"],
        }

    def get_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            return self._read_settings_from_conn(conn)

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed_bool = {
            "privacy_anonymize",
            "privacy_pixelate",
            "ephemeral_media_only",
            "low_light_compensation",
            "use_cloud_ai",
        }
        allowed_num = {
            "low_light_threshold": (5.0, 80.0),
            "noise_floor_db": (1.0, 35.0),
            "weight_video": (0.0, 1.0),
            "weight_audio": (0.0, 1.0),
            "weight_text": (0.0, 1.0),
            "roll_call_seconds_saved": (0.0, 100000.0),
        }
        with self._lock, self._connect() as conn:
            for key, val in updates.items():
                if key in allowed_bool:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (key, "true" if parse_bool(val) else "false"),
                    )
                elif key in allowed_num:
                    lo, hi = allowed_num[key]
                    num = clamp(parse_float(val, parse_float(DEFAULT_SETTINGS[key], 0.0)), lo, hi)
                    formatted = str(int(num)) if key == "roll_call_seconds_saved" else f"{num:.4g}"
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (key, formatted),
                    )
                elif key == "session_name" and isinstance(val, str) and val.strip():
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        ("session_name", val.strip()[:120]),
                    )
            conn.commit()
            return self._read_settings_from_conn(conn)

    def _compute_fusion(
        self,
        video_activity: float,
        audio_activity: float,
        text_participation: float,
        luminance: float,
        snr_db: float,
        settings: dict[str, Any],
        preset: str = "live",
        emotions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        v_raw = clamp(parse_float(video_activity, 65.0), 0.0, 100.0)
        a_raw = clamp(parse_float(audio_activity, 50.0), 0.0, 100.0)
        t_raw = clamp(parse_float(text_participation, 55.0), 0.0, 100.0)
        lum = clamp(parse_float(luminance, 65.0), 0.0, 100.0)
        snr = clamp(parse_float(snr_db, 20.0), 0.0, 45.0)

        w_v = settings["weight_video"]
        w_a = settings["weight_audio"]
        w_t = settings["weight_text"]
        w_sum = w_v + w_a + w_t
        if w_sum <= 1e-6:
            w_v, w_a, w_t = 0.45, 0.35, 0.20
        else:
            w_v, w_a, w_t = w_v / w_sum, w_a / w_sum, w_t / w_sum

        raw_engagement = clamp(w_v * v_raw + w_a * a_raw + w_t * t_raw, 0.0, 100.0)

        # Low-light compensation
        threshold = settings["low_light_threshold"]
        if settings["low_light_compensation"] and lum < threshold:
            deficit = clamp((threshold - lum) / max(1.0, threshold), 0.0, 1.0)
            boost_factor = 1.0 + 0.45 * deficit
        else:
            boost_factor = 1.0
        v_eff = min(100.0, v_raw * boost_factor)

        # Noise-floor SNR gating
        noise_floor = settings["noise_floor_db"]
        if snr < noise_floor:
            snr_factor = clamp(snr / max(1.0, noise_floor), 0.35, 1.0)
            a_eff = min(100.0, a_raw * (0.60 + 0.40 * snr_factor))
        else:
            a_eff = a_raw

        engagement = clamp(w_v * v_eff + w_a * a_eff + w_t * t_raw, 0.0, 100.0)
        attention = clamp(0.60 * v_eff + 0.25 * (100.0 - abs(a_eff - 55.0) * 0.7) + 0.15 * t_raw, 0.0, 100.0)

        if emotions and all(k in emotions for k in ("happy", "focused", "confused")):
            h = max(0.0, parse_float(emotions["happy"], 25.0))
            f = max(0.0, parse_float(emotions["focused"], 55.0))
            c = max(0.0, parse_float(emotions["confused"], 20.0))
        else:
            if preset == "confusion":
                h, f, c = 12.0, 36.0, 52.0
            elif preset == "qa_spike":
                h, f, c = 38.0, 48.0, 14.0
            elif preset == "low_light":
                h, f, c = 22.0, 58.0, 20.0
            elif preset == "high_focus":
                h, f, c = 28.0, 64.0, 8.0
            else:
                # Infer affective distribution from multimodal activity
                c = clamp(58.0 - 0.55 * engagement + (0.25 * a_eff if v_eff < 50.0 else 0.0), 6.0, 65.0)
                h = clamp(12.0 + 0.28 * a_eff + 0.12 * t_raw, 10.0, 50.0)
                f = clamp(100.0 - c - h * 0.6, 20.0, 78.0)

        total_emo = max(1e-6, h + f + c)
        happy_pct = round(100.0 * h / total_emo, 1)
        focused_pct = round(100.0 * f / total_emo, 1)
        confused_pct = round(max(0.0, 100.0 - happy_pct - focused_pct), 1)

        confusion_index = clamp(0.70 * confused_pct + 0.30 * max(0.0, 65.0 - engagement), 0.0, 100.0)

        return {
            "video_activity": round(v_raw, 2),
            "audio_activity": round(a_raw, 2),
            "text_participation": round(t_raw, 2),
            "effective_video": round(v_eff, 2),
            "effective_audio": round(a_eff, 2),
            "luminance": round(lum, 2),
            "snr_db": round(snr, 2),
            "low_light_boost": round(boost_factor, 3),
            "raw_engagement": round(raw_engagement, 2),
            "engagement_score": round(engagement, 2),
            "attention_score": round(attention, 2),
            "confusion_index": round(confusion_index, 2),
            "emotion_happy": happy_pct,
            "emotion_focused": focused_pct,
            "emotion_confused": confused_pct,
            "preset": (preset or "live")[:40],
        }

    def ingest_signal(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            settings = self._read_settings_from_conn(conn)
            metrics = self._compute_fusion(
                video_activity=payload.get("video_activity", 70.0),
                audio_activity=payload.get("audio_activity", 55.0),
                text_participation=payload.get("text_participation", 60.0),
                luminance=payload.get("luminance", 65.0),
                snr_db=payload.get("snr_db", 20.0),
                settings=settings,
                preset=str(payload.get("preset", "live")),
                emotions=payload.get("emotions") if isinstance(payload.get("emotions"), dict) else None,
            )
            now = utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO signal_logs (
                    timestamp, video_activity, audio_activity, text_participation,
                    luminance, snr_db, low_light_boost, raw_engagement,
                    engagement_score, attention_score, confusion_index,
                    emotion_happy, emotion_focused, emotion_confused, preset
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    metrics["video_activity"],
                    metrics["audio_activity"],
                    metrics["text_participation"],
                    metrics["luminance"],
                    metrics["snr_db"],
                    metrics["low_light_boost"],
                    metrics["raw_engagement"],
                    metrics["engagement_score"],
                    metrics["attention_score"],
                    metrics["confusion_index"],
                    metrics["emotion_happy"],
                    metrics["emotion_focused"],
                    metrics["emotion_confused"],
                    metrics["preset"],
                ),
            )
            metrics["id"] = cur.lastrowid
            metrics["timestamp"] = now

            insight = self._build_local_oarr(conn, settings)
            self._save_insight(conn, insight)
            conn.commit()
            return {"signal": metrics, "insight": insight}

    def _serialize_students(self, conn: sqlite3.Connection, anonymize: bool) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM students ORDER BY id ASC").fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = {
                "id": row["id"],
                "anon_id": row["anon_id"],
                "display_name": row["display_label"] if anonymize else row["name"],
                "student_code": f"***-{row['anon_id'][-4:]}" if anonymize else row["student_code"],
                "seat_zone": row["seat_zone"],
                "attendance_status": row["attendance_status"],
                "attendance_source": row["attendance_source"],
                "confidence": round(float(row["confidence"]), 2),
                "last_seen_at": row["last_seen_at"],
                "engagement_score": round(float(row["engagement_score"]), 1),
                "enrolled_at": row["enrolled_at"],
                "anonymized": anonymize,
            }
            result.append(item)
        return result

    def list_students(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            settings = self._read_settings_from_conn(conn)
            return self._serialize_students(conn, settings["privacy_anonymize"])

    def enroll_student(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name", "")).strip()
        if not name:
            raise ValueError("Student name is required.")
        seat_zone = str(payload.get("seat_zone", "Row 4 - General")).strip() or "Row 4 - General"
        status = str(payload.get("attendance_status", "Present")).strip().title()
        if status not in {"Present", "Late", "Absent"}:
            status = "Present"

        with self._lock, self._connect() as conn:
            next_num = conn.execute("SELECT COALESCE(MAX(id), 0) + 1001 FROM students").fetchone()[0]
            student_code = str(payload.get("student_code", "")).strip() or f"STU-{next_num}"
            anon_id = anonymize_student_id(student_code)
            label = f"Learner {anon_id[-4:]}"
            now = utc_now_iso()
            conf = 0.94 if status == "Present" else (0.76 if status == "Late" else 0.0)
            try:
                cur = conn.execute(
                    """
                    INSERT INTO students (
                        student_code, anon_id, name, display_label, seat_zone,
                        attendance_status, attendance_source, confidence,
                        last_seen_at, engagement_score, enrolled_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (student_code, anon_id, name, label, seat_zone, status, "manual", conf, now, 78.0, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Student code '{student_code}' already exists.") from exc
            conn.commit()
            settings = self._read_settings_from_conn(conn)
            students = self._serialize_students(conn, settings["privacy_anonymize"])
            created = next(s for s in students if s["id"] == cur.lastrowid)
            return created

    def auto_scan_attendance(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            settings = self._read_settings_from_conn(conn)
            rows = conn.execute("SELECT * FROM students ORDER BY id ASC").fetchall()
            marked_present = 0
            marked_late = 0
            target_ids = payload.get("target_ids")

            for row in rows:
                should_scan = False
                if isinstance(target_ids, list) and target_ids:
                    should_scan = row["id"] in target_ids or row["anon_id"] in target_ids
                else:
                    should_scan = row["attendance_status"] != "Present"

                if should_scan:
                    new_status = "Present" if row["attendance_status"] in {"Absent", "Late"} else "Present"
                    conf = 0.91 if row["attendance_status"] == "Absent" else 0.95
                    if row["attendance_status"] == "Absent" and payload.get("mark_new_as_late"):
                        new_status = "Late"
                        marked_late += 1
                    else:
                        marked_present += 1
                    conn.execute(
                        """
                        UPDATE students
                        SET attendance_status = ?, attendance_source = 'cv_auto',
                            confidence = ?, last_seen_at = ?
                        WHERE id = ?
                        """,
                        (new_status, conf, now, row["id"]),
                    )
                elif row["attendance_status"] == "Present":
                    conn.execute(
                        "UPDATE students SET last_seen_at = ?, confidence = MAX(confidence, 0.90) WHERE id = ?",
                        (now, row["id"]),
                    )

            updated_count = marked_present + marked_late
            added_seconds = max(15, updated_count * 12) if updated_count > 0 else 10
            total_saved = settings["roll_call_seconds_saved"] + added_seconds
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('roll_call_seconds_saved', ?)",
                (str(total_saved),),
            )
            conn.commit()
            students = self._serialize_students(conn, settings["privacy_anonymize"])
            return {
                "scanned_at": now,
                "newly_verified": updated_count,
                "roll_call_seconds_saved": total_saved,
                "students": students,
            }

    def override_attendance(self, payload: dict[str, Any]) -> dict[str, Any]:
        status = str(payload.get("status", "")).strip().title()
        if status not in {"Present", "Late", "Absent"}:
            raise ValueError("Status must be Present, Late, or Absent.")

        student_id = payload.get("student_id")
        anon_id = payload.get("anon_id")
        if student_id is None and not anon_id:
            raise ValueError("student_id or anon_id is required.")

        now = utc_now_iso()
        conf = 1.0 if status == "Present" else (0.8 if status == "Late" else 0.0)
        with self._lock, self._connect() as conn:
            if student_id is not None:
                row = conn.execute("SELECT id FROM students WHERE id = ?", (student_id,)).fetchone()
            else:
                row = conn.execute("SELECT id FROM students WHERE anon_id = ?", (str(anon_id),)).fetchone()
            if not row:
                raise KeyError("Student not found.")

            conn.execute(
                """
                UPDATE students
                SET attendance_status = ?, attendance_source = 'manual',
                    confidence = ?, last_seen_at = ?
                WHERE id = ?
                """,
                (status, conf, now, row["id"]),
            )
            conn.commit()
            settings = self._read_settings_from_conn(conn)
            students = self._serialize_students(conn, settings["privacy_anonymize"])
            return next(s for s in students if s["id"] == row["id"])

    def _build_local_oarr(self, conn: sqlite3.Connection, settings: dict[str, Any], mode: str = "local") -> dict[str, Any]:
        logs = conn.execute("SELECT * FROM signal_logs ORDER BY id DESC LIMIT 10").fetchall()
        students = conn.execute("SELECT attendance_status FROM students").fetchall()
        total_students = len(students)
        present_count = sum(1 for s in students if s["attendance_status"] == "Present")
        late_count = sum(1 for s in students if s["attendance_status"] == "Late")

        if not logs:
            return {
                "timestamp": utc_now_iso(),
                "mode": mode,
                "observe": "Awaiting live multimodal telemetry from classroom sensors.",
                "analyze": "Baseline signal buffer empty; default readiness assumed.",
                "reason": "No anomalies detected yet.",
                "recommend": "Activate camera/mic sensors or run a simulation preset.",
                "alert_level": "nominal",
            }

        latest = logs[0]
        prev_eng = sum(float(r["engagement_score"]) for r in logs[1:]) / max(1, len(logs) - 1) if len(logs) > 1 else float(latest["engagement_score"])
        delta = round(float(latest["engagement_score"]) - prev_eng, 1)
        delta_str = f"+{delta}%" if delta >= 0 else f"{delta}%"

        eng = float(latest["engagement_score"])
        att = float(latest["attention_score"])
        conf_idx = float(latest["confusion_index"])
        lum = float(latest["luminance"])
        snr = float(latest["snr_db"])
        boost = float(latest["low_light_boost"])
        confused_pct = float(latest["emotion_confused"])

        observe = (
            f"Engagement {eng:.1f}%, Attention {att:.1f}%, Confusion Index {conf_idx:.1f}% "
            f"(Happy {latest['emotion_happy']:.0f}% / Focused {latest['emotion_focused']:.0f}% / "
            f"Confused {confused_pct:.0f}%). Attendance: {present_count + late_count}/{total_students} active."
        )

        lighting_note = (
            f"Low-light compensation active ({boost:.2f}x visual gain at luminance {lum:.0f}%)."
            if boost > 1.01
            else f"Ambient lighting nominal ({lum:.0f}% luminance)."
        )
        audio_note = (
            f"Audio SNR {snr:.1f} dB is below noise floor ({settings['noise_floor_db']:.0f} dB); gating applied."
            if snr < settings["noise_floor_db"]
            else f"Audio SNR healthy at {snr:.1f} dB."
        )
        analyze = f"Rolling engagement delta is {delta_str} vs recent window. {lighting_note} {audio_note}"

        if conf_idx >= 36.0 or confused_pct >= 32.0:
            alert_level = "intervention"
            reason = (
                "Elevated cognitive load / concept bottleneck detected: confusion cues rose while "
                "sustained visual focus dipped below optimal pace."
            )
            recommend = (
                "Pause new slides for 90 seconds, walk through a concrete worked example, and run a "
                "quick anonymized comprehension poll before advancing."
            )
        elif eng < 55.0:
            alert_level = "watch"
            reason = (
                "Attention drift detected across visual and participation channels, suggesting mid-lecture fatigue."
            )
            recommend = (
                "Trigger a 2-minute Think-Pair-Share prompt or ask an open-ended question to re-anchor focus."
            )
        elif float(latest["audio_activity"]) >= 65.0 and eng >= 75.0:
            alert_level = "nominal"
            reason = (
                "Active Q&A and collaborative discourse spike: high vocal energy paired with strong engagement."
            )
            recommend = (
                "Capture key student questions on the board and synthesize takeaways before transitioning topics."
            )
        else:
            alert_level = "nominal"
            reason = (
                "Classroom cognitive state is balanced with steady visual focus and low confusion pressure."
            )
            recommend = (
                "Maintain current instructional tempo and check in with late/remote zones at the next milestone."
            )

        return {
            "timestamp": utc_now_iso(),
            "mode": mode,
            "observe": observe,
            "analyze": analyze,
            "reason": reason,
            "recommend": recommend,
            "alert_level": alert_level,
        }

    def _save_insight(self, conn: sqlite3.Connection, insight: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO agent_insights (timestamp, mode, observe, analyze, reason, recommend, alert_level)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                insight["timestamp"],
                insight["mode"],
                insight["observe"],
                insight["analyze"],
                insight["reason"],
                insight["recommend"],
                insight["alert_level"],
            ),
        )

    def _call_gemini(self, prompt: str, timeout_sec: float = 6.0) -> tuple[str | None, str | None]:
        """Call Gemini REST API with strict timeout; return (text, error_reason)."""
        api_key = self.get_api_key()
        if not api_key:
            return None, "API key not configured"
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.5-flash:generateContent?key={urllib.parse.quote(api_key)}"
        )
        body = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.3, "maxOutputTokens": 450},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            candidates = raw.get("candidates") or []
            if not candidates:
                return None, "Empty response from Gemini API"
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
            if not text:
                return None, "Gemini returned no text content"
            return text, None
        except urllib.error.HTTPError as exc:
            return None, f"Gemini HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, f"Network/timeout error: {exc}"
        except Exception as exc:
            return None, f"Cloud AI error: {exc}"

    def run_agent_reasoning(self, use_cloud_override: bool | None = None) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            settings = self._read_settings_from_conn(conn)
            local_insight = self._build_local_oarr(conn, settings, mode="local")
            use_cloud = settings["use_cloud_ai"] if use_cloud_override is None else bool(use_cloud_override)

            if not use_cloud:
                self._save_insight(conn, local_insight)
                conn.commit()
                return local_insight

            prompt = (
                "You are ClassPulse AI, a privacy-preserving classroom analytics assistant. "
                "Return strict JSON with keys observe, analyze, reason, recommend, alert_level (nominal|watch|intervention).\n"
                f"Context:\nObserve: {local_insight['observe']}\nAnalyze: {local_insight['analyze']}"
            )
            text, err = self._call_gemini(prompt)
            if text:
                try:
                    cleaned = text.strip()
                    if cleaned.startswith("```"):
                        cleaned = cleaned.strip("`")
                        if cleaned.startswith("json"):
                            cleaned = cleaned[4:].strip()
                    parsed = json.loads(cleaned)
                    if all(k in parsed for k in ("observe", "analyze", "reason", "recommend")):
                        cloud_insight = {
                            "timestamp": utc_now_iso(),
                            "mode": "cloud",
                            "observe": str(parsed["observe"]),
                            "analyze": str(parsed["analyze"]),
                            "reason": str(parsed["reason"]),
                            "recommend": str(parsed["recommend"]),
                            "alert_level": str(parsed.get("alert_level", local_insight["alert_level"])),
                        }
                        self._save_insight(conn, cloud_insight)
                        conn.commit()
                        return cloud_insight
                except Exception as parse_err:
                    err = f"Invalid JSON from cloud model: {parse_err}"

            local_insight["mode"] = "local_fallback"
            local_insight["fallback_reason"] = err or "Cloud AI unavailable"
            self._save_insight(conn, local_insight)
            conn.commit()
            return local_insight

    def ask_agent(self, question: str, use_cloud_override: bool | None = None) -> dict[str, Any]:
        q = (question or "").strip()
        if not q:
            raise ValueError("Question cannot be empty.")

        dashboard = self.get_dashboard()
        summary = dashboard["summary"]
        insight = dashboard["latest_insight"]
        settings = dashboard["settings"]
        use_cloud = settings["use_cloud_ai"] if use_cloud_override is None else bool(use_cloud_override)

        if use_cloud:
            prompt = (
                "You are ClassPulse AI Educator Assistant. Answer concisely in 2-4 sentences using ONLY the "
                "aggregated anonymized metrics below (never request or invent student PII).\n"
                f"Session: {settings['session_name']}\n"
                f"Engagement: {summary['engagement_score']}%, Attention: {summary['attention_score']}%, "
                f"Confusion Index: {summary['confusion_index']}%\n"
                f"Emotions: Happy {summary['emotions']['happy']}%, Focused {summary['emotions']['focused']}%, "
                f"Confused {summary['emotions']['confused']}%\n"
                f"Attendance: {summary['attendance']['present']} Present, {summary['attendance']['late']} Late, "
                f"{summary['attendance']['absent']} Absent (Roll-call saved: {summary['roll_call_seconds_saved']}s)\n"
                f"Latest Insight: {insight['reason']} | Recommendation: {insight['recommend']}\n"
                f"Educator Question: {q}"
            )
            text, err = self._call_gemini(prompt)
            if text:
                return {
                    "question": q,
                    "answer": text,
                    "mode": "cloud",
                    "timestamp": utc_now_iso(),
                }
            fallback_reason = err or "Cloud AI unavailable"
            mode = "local_fallback"
        else:
            fallback_reason = None
            mode = "local"

        ql = q.lower()
        att = summary["attendance"]
        if any(w in ql for w in ("attend", "absent", "late", "present", "roll")):
            answer = (
                f"Currently {att['present']} students are Present, {att['late']} Late, and {att['absent']} Absent "
                f"out of {att['total']} enrolled (saving {summary['roll_call_seconds_saved']}s in roll-call time). "
                f"You can run a CV Auto-Scan or manually override statuses in the Students tab."
            )
        elif any(w in ql for w in ("confus", "struggl", "help", "recommend", "what should")):
            answer = (
                f"Confusion Index is {summary['confusion_index']}% (Confused emotion share: "
                f"{summary['emotions']['confused']}%). Diagnosis: {insight['reason']} "
                f"Recommended action: {insight['recommend']}"
            )
        elif any(w in ql for w in ("light", "luminance", "dark", "audio", "noise", "snr")):
            answer = (
                f"Current scene luminance is {summary['luminance']}% (low-light boost: {summary['low_light_boost']}x) "
                f"and audio SNR is {summary['snr_db']} dB against a {settings['noise_floor_db']} dB noise floor."
            )
        elif any(w in ql for w in ("privac", "anon", "gdpr", "ferpa", "key", "data")):
            answer = (
                f"All student IDs are irreversibly hashed with SHA-256 (ANON-...) and media frames stay in browser memory. "
                f"Privacy anonymization is {'ON' if settings['privacy_anonymize'] else 'OFF'} and pixelation is "
                f"{'ON' if settings['privacy_pixelate'] else 'OFF'}."
            )
        else:
            answer = (
                f"Live session '{settings['session_name']}' shows {summary['engagement_score']}% engagement, "
                f"{summary['attention_score']}% attention, and {summary['confusion_index']}% confusion. "
                f"OARR guidance: {insight['recommend']}"
            )

        res: dict[str, Any] = {
            "question": q,
            "answer": answer,
            "mode": mode,
            "timestamp": utc_now_iso(),
        }
        if fallback_reason:
            res["fallback_reason"] = fallback_reason
        return res

    def get_dashboard(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            settings = self._read_settings_from_conn(conn)
            students = self._serialize_students(conn, settings["privacy_anonymize"])
            logs = conn.execute("SELECT * FROM signal_logs ORDER BY id DESC LIMIT 20").fetchall()
            trend = [dict(r) for r in reversed(logs)]
            latest = dict(logs[0]) if logs else {
                "engagement_score": 0.0,
                "attention_score": 0.0,
                "confusion_index": 0.0,
                "luminance": 65.0,
                "snr_db": 20.0,
                "low_light_boost": 1.0,
                "emotion_happy": 25.0,
                "emotion_focused": 60.0,
                "emotion_confused": 15.0,
                "video_activity": 70.0,
                "audio_activity": 55.0,
                "text_participation": 60.0,
            }

            insight_row = conn.execute("SELECT * FROM agent_insights ORDER BY id DESC LIMIT 1").fetchone()
            latest_insight = dict(insight_row) if insight_row else self._build_local_oarr(conn, settings)

            present = sum(1 for s in students if s["attendance_status"] == "Present")
            late = sum(1 for s in students if s["attendance_status"] == "Late")
            absent = sum(1 for s in students if s["attendance_status"] == "Absent")

            return {
                "summary": {
                    "engagement_score": round(float(latest["engagement_score"]), 1),
                    "attention_score": round(float(latest["attention_score"]), 1),
                    "confusion_index": round(float(latest["confusion_index"]), 1),
                    "luminance": round(float(latest["luminance"]), 1),
                    "snr_db": round(float(latest["snr_db"]), 1),
                    "low_light_boost": round(float(latest["low_light_boost"]), 3),
                    "video_activity": round(float(latest["video_activity"]), 1),
                    "audio_activity": round(float(latest["audio_activity"]), 1),
                    "text_participation": round(float(latest["text_participation"]), 1),
                    "roll_call_seconds_saved": settings["roll_call_seconds_saved"],
                    "emotions": {
                        "happy": round(float(latest["emotion_happy"]), 1),
                        "focused": round(float(latest["emotion_focused"]), 1),
                        "confused": round(float(latest["emotion_confused"]), 1),
                    },
                    "attendance": {
                        "total": len(students),
                        "present": present,
                        "late": late,
                        "absent": absent,
                        "rate": round(100.0 * (present + late) / max(1, len(students)), 1),
                    },
                },
                "trend": trend,
                "students": students,
                "latest_insight": latest_insight,
                "settings": settings,
                "api_config": self.get_api_config(),
            }

    def export_report(self, fmt: str = "json") -> tuple[str, str, str]:
        """Return (content_type, filename, payload_text) for csv or json report."""
        dashboard = self.get_dashboard()
        fmt_clean = (fmt or "json").strip().lower()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

        if fmt_clean == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["Section", "Key_or_AnonID", "Metric_or_Name", "Status_or_Value", "Confidence_or_Boost", "Notes"])
            s = dashboard["summary"]
            writer.writerow(["Summary", "Session", dashboard["settings"]["session_name"], f"Engagement {s['engagement_score']}%", f"Attention {s['attention_score']}%", f"Confusion {s['confusion_index']}%"])
            writer.writerow(["Summary", "Attendance", f"Total {s['attendance']['total']}", f"Present {s['attendance']['present']} / Late {s['attendance']['late']} / Absent {s['attendance']['absent']}", f"Rate {s['attendance']['rate']}%", f"Roll-call saved {s['roll_call_seconds_saved']}s"])
            for st in dashboard["students"]:
                writer.writerow(["Student", st["anon_id"], st["display_name"], st["attendance_status"], st["confidence"], st["seat_zone"]])
            for log in dashboard["trend"]:
                writer.writerow(["Signal", log["timestamp"], f"Eng {log['engagement_score']}%", f"Att {log['attention_score']}%", f"Boost {log['low_light_boost']}x", log["preset"]])
            return "text/csv; charset=utf-8", f"classpulse_report_{stamp}.csv", buf.getvalue()

        payload = {
            "generated_at": utc_now_iso(),
            "service": "ClassPulse AI",
            "privacy_anonymized": dashboard["settings"]["privacy_anonymize"],
            "summary": dashboard["summary"],
            "latest_insight": dashboard["latest_insight"],
            "students": dashboard["students"],
            "signal_history": dashboard["trend"],
        }
        return "application/json; charset=utf-8", f"classpulse_report_{stamp}.json", json.dumps(payload, indent=2)

    def reset_session(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM signal_logs")
            conn.execute("DELETE FROM agent_insights")
            conn.execute("DELETE FROM students")
            conn.execute("DELETE FROM settings")
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
            self._seed_initial_data(conn)
            conn.commit()
        return self.get_dashboard()


def make_handler(store: ClassPulseStore, frontend_dir: Path = FRONTEND_DIR) -> type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to a specific ClassPulseStore instance."""

    resolved_frontend = frontend_dir.resolve()

    class ClassPulseHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Quiet during tests; guard against closed stderr pipes in daemon/background runs
            if os.environ.get("CLASSPULSE_QUIET") != "1":
                try:
                    super().log_message(format, *args)
                except (OSError, ValueError):
                    pass

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, status: int, content_type: str, body: bytes, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError as exc:
                raise ValueError("Invalid JSON request body.") from exc

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/api/health":
                settings = store.get_settings()
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "service": "ClassPulse AI",
                        "db": "connected",
                        "privacy_mode": settings["privacy_anonymize"],
                        "api_config": store.get_api_config(),
                        "timestamp": utc_now_iso(),
                    },
                )
                return

            if path == "/api/dashboard":
                self._send_json(200, store.get_dashboard())
                return

            if path == "/api/students":
                self._send_json(200, {"students": store.list_students()})
                return

            if path == "/api/settings":
                self._send_json(200, {"settings": store.get_settings(), "api_config": store.get_api_config()})
                return

            if path == "/api/reports/export":
                fmt = (query.get("format", ["json"])[0] or "json").lower()
                if fmt not in {"csv", "json"}:
                    self._send_json(400, {"error": "Unsupported export format. Use csv or json."})
                    return
                ctype, filename, text = store.export_report(fmt)
                self._send_bytes(
                    200,
                    ctype,
                    text.encode("utf-8"),
                    {"Content-Disposition": f'attachment; filename="{filename}"'},
                )
                return

            if path == "/favicon.ico":
                self._send_bytes(204, "image/x-icon", b"")
                return

            if path.startswith("/api/"):
                self._send_json(404, {"error": f"Unknown API endpoint: {path}"})
                return

            # Static frontend asset serving
            rel = "index.html" if path in {"", "/"} else path.lstrip("/")
            candidate = (resolved_frontend / rel).resolve()
            if not str(candidate).startswith(str(resolved_frontend)) or not candidate.is_file():
                self._send_json(404, {"error": "Resource not found"})
                return

            mime, _ = mimetypes.guess_type(str(candidate))
            if candidate.suffix == ".js":
                mime = "application/javascript"
            elif candidate.suffix == ".css":
                mime = "text/css"
            elif candidate.suffix == ".html":
                mime = "text/html"
            content_type = f"{mime or 'application/octet-stream'}; charset=utf-8"
            self._send_bytes(200, content_type, candidate.read_bytes())

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._read_json_body()
                if path == "/api/signals":
                    self._send_json(200, store.ingest_signal(body))
                elif path == "/api/attendance/auto-scan":
                    self._send_json(200, store.auto_scan_attendance(body))
                elif path == "/api/attendance/override":
                    self._send_json(200, {"student": store.override_attendance(body)})
                elif path == "/api/students":
                    self._send_json(201, {"student": store.enroll_student(body)})
                elif path == "/api/agent/reason":
                    use_cloud = body.get("use_cloud_ai") if "use_cloud_ai" in body else None
                    self._send_json(200, {"insight": store.run_agent_reasoning(use_cloud_override=use_cloud)})
                elif path == "/api/agent/ask":
                    use_cloud = body.get("use_cloud_ai") if "use_cloud_ai" in body else None
                    self._send_json(200, store.ask_agent(str(body.get("question", "")), use_cloud_override=use_cloud))
                elif path == "/api/settings":
                    self._send_json(200, {"settings": store.update_settings(body), "api_config": store.get_api_config()})
                elif path == "/api/reset":
                    self._send_json(200, store.reset_session())
                else:
                    self._send_json(404, {"error": f"Unknown API endpoint: {path}"})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})

        def do_PUT(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/settings":
                self.do_POST()
            else:
                self._send_json(405, {"error": "Method not allowed"})

        def do_PATCH(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/settings":
                self.do_POST()
            else:
                self._send_json(405, {"error": "Method not allowed"})

    return ClassPulseHandler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR allows double-binding an actively listening port;
    # keep it disabled on Windows so port conflicts fail loudly.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


class ReusableIPv6ThreadingHTTPServer(ReusableThreadingHTTPServer):
    address_family = socket.AF_INET6


def start_servers(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: Path | str = DEFAULT_DB_PATH,
    env_path: Path = DEFAULT_ENV_PATH,
) -> tuple[list[ThreadingHTTPServer], ClassPulseStore]:
    """Start HTTP server(s) on IPv4 (and ::1 when binding local loopback)."""
    store = ClassPulseStore(db_path=db_path, env_path=env_path)
    handler = make_handler(store)
    servers: list[ThreadingHTTPServer] = []

    primary = ReusableThreadingHTTPServer((host, port), handler)
    servers.append(primary)
    actual_port = primary.server_address[1]

    if host in {"127.0.0.1", "localhost"}:
        try:
            ipv6_srv = ReusableIPv6ThreadingHTTPServer(("::1", actual_port), handler)
            servers.append(ipv6_srv)
        except OSError:
            pass

    return servers, store


def main() -> None:
    load_env_file(DEFAULT_ENV_PATH)
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    db_path = Path(os.environ.get("CLASSPULSE_DB_PATH", str(DEFAULT_DB_PATH)))

    try:
        servers, store = start_servers(host=host, port=port, db_path=db_path, env_path=DEFAULT_ENV_PATH)
    except OSError as exc:
        print(
            f"Error: Cannot bind ClassPulse AI to http://{host}:{port}/ ({exc}).\n"
            f"Another process is already using port {port}. Stop it first or run with another port, e.g.:\n"
            f"  PowerShell: $env:PORT='8001'; python backend/app.py\n"
            f"  CMD:        set PORT=8001 && python backend\\app.py"
        )
        raise SystemExit(1) from exc
    api_cfg = store.get_api_config()
    print(f"ClassPulse AI server listening on http://{host}:{port}/")
    if len(servers) > 1:
        print(f"Also listening on IPv6 loopback http://[::1]:{port}/")
    print(f"SQLite DB: {db_path}")
    print(f"API Key Status: configured={api_cfg['configured']} masked={api_cfg['masked']}")

    for srv in servers[1:]:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ClassPulse AI...")
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    main()
