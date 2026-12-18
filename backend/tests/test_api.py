"""Unit and integration tests for ClassPulse AI."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

# Ensure backend/ is importable
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as cp_app  # noqa: E402


class ClassPulseAPITestCase(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["CLASSPULSE_QUIET"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_classpulse.db"
        self.env_path = Path(self.tmpdir.name) / ".env"
        self.env_path.write_text(
            "GEMINI_API_KEY=TEST_DUMMY_KEY_000000000000_9999\n"
            "CLASSPULSE_API_KEY=TEST_DUMMY_KEY_000000000000_9999\n",
            encoding="utf-8",
        )
        # Clear cached env keys so test .env is verified cleanly
        self._orig_gemini = os.environ.pop("GEMINI_API_KEY", None)
        self._orig_cp = os.environ.pop("CLASSPULSE_API_KEY", None)

        self.store = cp_app.ClassPulseStore(db_path=self.db_path, env_path=self.env_path)
        handler = cp_app.make_handler(self.store)
        self.server = cp_app.ReusableThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()
        if self._orig_gemini is not None:
            os.environ["GEMINI_API_KEY"] = self._orig_gemini
        else:
            os.environ.pop("GEMINI_API_KEY", None)
        if self._orig_cp is not None:
            os.environ["CLASSPULSE_API_KEY"] = self._orig_cp
        else:
            os.environ.pop("CLASSPULSE_API_KEY", None)

    def _request(self, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, str, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), dict(exc.headers)

    def test_health_and_ui_serving(self) -> None:
        status, html, headers = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("ClassPulse AI", html)
        self.assertIn("text/html", headers.get("Content-Type", ""))

        status_css, css, _ = self._request("/styles.css")
        self.assertEqual(status_css, 200)
        self.assertIn("--primary", css)

        status_js, js, _ = self._request("/app.js")
        self.assertEqual(status_js, 200)
        self.assertIn("PRESETS", js)

        status_health, raw_health, _ = self._request("/api/health")
        self.assertEqual(status_health, 200)
        health = json.loads(raw_health)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["db"], "connected")
        self.assertTrue(health["api_config"]["configured"])
        self.assertEqual(health["api_config"]["masked"], "TEST_D...9999")
        self.assertNotIn("TEST_DUMMY_KEY_000000000000_9999", raw_health)

    def test_sha256_id_masking_and_dashboard_seeding(self) -> None:
        anon1 = cp_app.anonymize_student_id("STU-1001")
        anon2 = cp_app.anonymize_student_id("STU-1001")
        self.assertTrue(anon1.startswith("ANON-"))
        self.assertEqual(anon1, anon2)
        self.assertEqual(len(anon1), 17)  # ANON- + 12 hex chars

        status, raw, _ = self._request("/api/dashboard")
        self.assertEqual(status, 200)
        dash = json.loads(raw)
        self.assertEqual(len(dash["students"]), 10)
        self.assertTrue(all(s["anon_id"].startswith("ANON-") for s in dash["students"]))
        self.assertTrue(all(s["display_name"].startswith("Learner ") for s in dash["students"]))
        self.assertTrue(dash["api_config"]["configured"])
        self.assertEqual(dash["api_config"]["masked"], "TEST_D...9999")
        self.assertNotIn("Aarav Patel", raw)

    def test_multimodal_fusion_and_low_light_compensation(self) -> None:
        # Normal lighting
        status1, raw1, _ = self._request(
            "/api/signals",
            method="POST",
            body={
                "video_activity": 60,
                "audio_activity": 60,
                "text_participation": 60,
                "luminance": 75,
                "snr_db": 22,
                "preset": "high_focus",
            },
        )
        self.assertEqual(status1, 200)
        sig1 = json.loads(raw1)["signal"]
        self.assertEqual(sig1["low_light_boost"], 1.0)
        self.assertAlmostEqual(sig1["engagement_score"], 60.0, places=1)

        # Low light (luminance below threshold 35)
        status2, raw2, _ = self._request(
            "/api/signals",
            method="POST",
            body={
                "video_activity": 60,
                "audio_activity": 60,
                "text_participation": 60,
                "luminance": 15,
                "snr_db": 22,
                "preset": "low_light",
            },
        )
        self.assertEqual(status2, 200)
        sig2 = json.loads(raw2)["signal"]
        self.assertGreater(sig2["low_light_boost"], 1.2)
        self.assertGreater(sig2["effective_video"], sig2["video_activity"])
        self.assertGreater(sig2["engagement_score"], sig2["raw_engagement"])

    def test_confusion_reasoning_oarr(self) -> None:
        status, raw, _ = self._request(
            "/api/signals",
            method="POST",
            body={
                "video_activity": 40,
                "audio_activity": 66,
                "text_participation": 35,
                "luminance": 68,
                "snr_db": 18,
                "preset": "confusion",
                "emotions": {"happy": 10, "focused": 32, "confused": 58},
            },
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        insight = data["insight"]
        self.assertEqual(insight["alert_level"], "intervention")
        self.assertIn("confusion", insight["reason"].lower())
        self.assertTrue(len(insight["recommend"]) > 15)

    def test_auto_attendance_override_and_enrollment(self) -> None:
        # Enroll new student
        status_new, raw_new, _ = self._request(
            "/api/students",
            method="POST",
            body={"name": "Elena Vance", "seat_zone": "Row 4 - Left", "attendance_status": "Absent"},
        )
        self.assertEqual(status_new, 201)
        enrolled = json.loads(raw_new)["student"]
        self.assertTrue(enrolled["anon_id"].startswith("ANON-"))
        self.assertEqual(enrolled["attendance_status"], "Absent")

        # Run auto-scan
        status_scan, raw_scan, _ = self._request("/api/attendance/auto-scan", method="POST", body={})
        self.assertEqual(status_scan, 200)
        scan = json.loads(raw_scan)
        self.assertGreater(scan["newly_verified"], 0)
        self.assertGreater(scan["roll_call_seconds_saved"], 180)
        self.assertTrue(all(s["attendance_status"] == "Present" for s in scan["students"]))

        # Manual override
        status_ov, raw_ov, _ = self._request(
            "/api/attendance/override",
            method="POST",
            body={"student_id": enrolled["id"], "status": "Late"},
        )
        self.assertEqual(status_ov, 200)
        updated = json.loads(raw_ov)["student"]
        self.assertEqual(updated["attendance_status"], "Late")
        self.assertEqual(updated["attendance_source"], "manual")

    def test_agent_ask_local_and_cloud_fallback(self) -> None:
        # Offline local answer
        status_local, raw_local, _ = self._request(
            "/api/agent/ask",
            method="POST",
            body={"question": "How many students are absent?", "use_cloud_ai": False},
        )
        self.assertEqual(status_local, 200)
        ans_local = json.loads(raw_local)
        self.assertEqual(ans_local["mode"], "local")
        self.assertIn("Present", ans_local["answer"])

        # Cloud enabled with mocked network failure -> clean fallback
        with mock.patch.object(self.store, "_call_gemini", return_value=(None, "Simulated timeout")):
            status_fb, raw_fb, _ = self._request(
                "/api/agent/ask",
                method="POST",
                body={"question": "Why is confusion rising?", "use_cloud_ai": True},
            )
        self.assertEqual(status_fb, 200)
        ans_fb = json.loads(raw_fb)
        self.assertEqual(ans_fb["mode"], "local_fallback")
        self.assertEqual(ans_fb["fallback_reason"], "Simulated timeout")
        self.assertTrue(len(ans_fb["answer"]) > 10)

    def test_csv_and_json_reports_export_and_reset(self) -> None:
        status_csv, csv_text, csv_headers = self._request("/api/reports/export?format=csv")
        self.assertEqual(status_csv, 200)
        self.assertIn("text/csv", csv_headers.get("Content-Type", ""))
        self.assertIn("Section,Key_or_AnonID", csv_text)
        self.assertIn("ANON-", csv_text)

        status_json, json_text, json_headers = self._request("/api/reports/export?format=json")
        self.assertEqual(status_json, 200)
        self.assertIn("application/json", json_headers.get("Content-Type", ""))
        parsed = json.loads(json_text)
        self.assertEqual(parsed["service"], "ClassPulse AI")
        self.assertEqual(len(parsed["students"]), 10)

        # Modify settings & reset
        self._request("/api/settings", method="POST", body={"privacy_anonymize": False})
        status_rst, raw_rst, _ = self._request("/api/reset", method="POST", body={})
        self.assertEqual(status_rst, 200)
        rst = json.loads(raw_rst)
        self.assertTrue(rst["settings"]["privacy_anonymize"])


if __name__ == "__main__":
    unittest.main()
