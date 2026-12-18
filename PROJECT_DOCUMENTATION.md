# ClassPulse AI — Technical Documentation

## 1. Architecture Overview

ClassPulse AI separates local edge sensing (browser) from lightweight state persistence and reasoning (Python standard library + SQLite):

```text
Browser (frontend/)
  ├── WebRTC Camera (Luminance, Motion, Skin-Region Proxy, Pixelation)
  ├── Web Audio API (FFT Band Energy, Noise Floor, SNR dB)
  └── Simulation Presets & Educator Q&A
        │  JSON / REST over HTTP
        ▼
Python Standard-Library Server (backend/app.py)
  ├── http.server.ThreadingHTTPServer (127.0.0.1 & ::1, port 8000)
  ├── Multimodal Fusion + Low-Light Compensation Engine
  ├── Hybrid OARR AI Agent (Local Offline Engine + Optional Gemini API)
  └── SQLite3 Persistence (classpulse.db)
```

---

## 2. Multimodal Fusion & Signal Compensation Formulas

Let normalized modal weights be:

$$w_v' = \frac{w_v}{w_v + w_a + w_t}, \quad w_a' = \frac{w_a}{w_v + w_a + w_t}, \quad w_t' = \frac{w_t}{w_v + w_a + w_t}$$

Default weights: $w_v = 0.45$, $w_a = 0.35$, $w_t = 0.20$.

### 2.1 Low-Light Compensation

When `low_light_compensation` is enabled and scene luminance $L < L_{\text{thresh}}$ (default $L_{\text{thresh}} = 35$):

$$\text{deficit} = \text{clamp}\left(\frac{L_{\text{thresh}} - L}{L_{\text{thresh}}},\ 0,\ 1\right)$$

$$\text{boost\_factor} = 1.0 + 0.45 \times \text{deficit} \quad (\text{max } 1.45\times)$$

$$V_{\text{eff}} = \min(100,\ V_{\text{raw}} \times \text{boost\_factor})$$

Otherwise, $\text{boost\_factor} = 1.0$ and $V_{\text{eff}} = \text{clamp}(V_{\text{raw}}, 0, 100)$.

### 2.2 Noise-Floor Audio Gating

When acoustic $\text{SNR} < \text{noise\_floor\_db}$ (default $12\text{ dB}$):

$$\text{snr\_factor} = \text{clamp}\left(\frac{\text{SNR}}{\max(1,\ \text{noise\_floor\_db})},\ 0.35,\ 1.0\right)$$

$$A_{\text{eff}} = \min\left(100,\ A_{\text{raw}} \times (0.60 + 0.40 \times \text{snr\_factor})\right)$$

### 2.3 Fused Engagement, Attention & Confusion Index

$$\text{Engagement} = \text{clamp}\left(w_v' V_{\text{eff}} + w_a' A_{\text{eff}} + w_t' T,\ 0,\ 100\right)$$

$$\text{Attention} = \text{clamp}\left(0.60 V_{\text{eff}} + 0.25 \left(100 - |A_{\text{eff}} - 55| \times 0.7\right) + 0.15 T,\ 0,\ 100\right)$$

Emotion distribution $(E_{\text{happy}}, E_{\text{focused}}, E_{\text{confused}})$ is normalized to sum to $100\%$, and the Confusion Index is:

$$\text{Confusion Index} = \text{clamp}\left(0.70 E_{\text{confused}} + 0.30 \max(0,\ 65 - \text{Engagement}),\ 0,\ 100\right)$$

---

## 3. Privacy & Security Model

1. **SHA-256 Anonymization**: Every enrolled student receives an irreversible identifier `ANON-<12-hex-chars>` derived from `SHA-256(student_code + ":" + salt)`. When `privacy_anonymize` is active, real student names and codes are redacted in dashboard payloads and exported reports.
2. **Ephemeral Media Processing**: Camera frames and microphone audio buffers remain strictly in browser RAM (`<canvas>` pixel buffers and `AnalyserNode` frequency bins). Only aggregate scalar telemetry (`video_activity`, `audio_activity`, `luminance`, `snr_db`) is transmitted to `/api/signals`.
3. **Secret Masking**: `.env` is loaded server-side only. The `/api/health`, `/api/dashboard`, and `/api/settings` endpoints expose only:
   ```json
   "api_config": { "configured": true, "masked": "AQ.Ab8...-3qw" }
   ```
4. **Offline-First Hybrid AI**: Cloud Gemini inference runs only when `use_cloud_ai` is explicitly set to `true` and a valid key is configured. Any network failure, HTTP error, or timeout immediately falls back to the deterministic local OARR engine.

---

## 4. API Endpoints Reference

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Service health, DB check, privacy & masked API config |
| `GET` | `/api/dashboard` | Full summary, trend series, students, OARR insight, settings |
| `POST` | `/api/signals` | Ingest multimodal telemetry, compute fusion & update insight |
| `POST` | `/api/attendance/auto-scan` | Run CV-assisted attendance scan & increment roll-call time saved |
| `POST` | `/api/attendance/override` | Manually set `Present`, `Late`, or `Absent` for a student |
| `GET` | `/api/students` | List enrolled students (anonymized when privacy is enabled) |
| `POST` | `/api/students` | Enroll a new student and generate SHA-256 `ANON-...` ID |
| `POST` | `/api/agent/reason` | Trigger Observe → Analyze → Reason → Recommend cycle |
| `POST` | `/api/agent/ask` | Educator Assistant Q&A (Gemini cloud or local offline fallback) |
| `GET` | `/api/reports/export?format=csv\|json` | Download session attendance & engagement report |
| `POST` | `/api/settings` | Update privacy, calibration, fusion weights, and `use_cloud_ai` |
| `POST` | `/api/reset` | Reset session telemetry and restore seeded baseline |

---

## 5. Troubleshooting Guide

- **Port `8000` already in use**: Set a different port via environment variable `PORT=8010 python backend/app.py`.
- **Camera or Microphone permission denied**: Use the built-in simulation presets (**High Focus**, **Q&A Spike**, **Confusion**, **Low Light**) or Analytics sliders — no hardware is required.
- **Cloud AI fallback active**: If `use_cloud_ai` is enabled without internet access or with an invalid/restricted key, the agent automatically returns `mode: "local_fallback"` with a clear `fallback_reason` while continuing to answer accurately using live classroom data.
- **Resetting corrupted local DB**: Stop the server, delete `classpulse.db`, and restart `python backend/app.py` to recreate and reseed automatically.
