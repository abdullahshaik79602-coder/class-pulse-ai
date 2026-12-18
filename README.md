# ClassPulse AI

**ClassPulse AI** is a privacy-preserving, offline-first multimodal classroom attendance and engagement monitoring web application. It runs on the Python standard library (`http.server` + `sqlite3`) with zero external database servers or third-party runtime dependencies.

## Features

- **Offline-First & Zero Runtime Dependencies**: Pure Python 3 standard-library backend (`backend/app.py`) + vanilla HTML/CSS/SVG/JS frontend (`frontend/`).
- **Privacy by Design**:
  - Deterministic SHA-256 student ID anonymization (`ANON-...`).
  - Ephemeral in-memory WebRTC camera & Web Audio API FFT/SNR processing in the browser (no raw video or audio is ever written to disk or uploaded).
  - Optional camera feed pixelation overlay.
  - `.env` API keys are masked before reaching the UI (`api_config: {"configured": true, "masked": "AQ.Ab8...-3qw"}`).
- **Multimodal Fusion**: Combines visual activity, audio energy/SNR, and text participation with dynamic low-light compensation and noise-floor gating.
- **Observe → Analyze → Reason → Recommend (OARR) Agent**: Local offline reasoning engine with optional Gemini cloud escalation (`use_cloud_ai`) and automatic offline fallback on network/API errors.
- **Auto-Attendance & Exports**: One-click CV attendance scan, manual Present/Late/Absent overrides, student enrollment, roll-call time-saved tracking, and CSV/JSON session report downloads.

## Quick Start

### 1. Manual Run (Recommended for Local Use)

Run from the project root (`C:\Users\USER\Desktop\class pulse-ai`):

```bash
# Ensure .env exists (or copy .env.example to .env)
python backend/app.py
```

Or run from inside `backend/`:

```bash
cd backend
python app.py
```

Open your browser at: **http://127.0.0.1:8000/** (also listening on `http://[::1]:8000/` when IPv6 loopback is available).  
> **Note:** `backend/app.py` serves both the `/api/*` endpoints and the `frontend/` UI. You do **not** need a separate web server for `frontend/` (though opening `frontend/index.html` directly or via a static server also auto-connects to `http://127.0.0.1:8000` while `backend/app.py` is running).

### 2. Run Automated Tests

```bash
python -m pytest backend/tests -v
```

### 3. Containerized Run (Docker Compose)

```bash
docker compose up --build
```

- Frontend (Nginx): `http://localhost:8080/`
- Backend API: `http://localhost:8000/api/health`

## Project Structure

```text
class pulse-ai/
├── backend/
│   ├── app.py              # Standard-library HTTP server, SQLite store, fusion & AI agent
│   ├── Dockerfile          # Container image for backend service
│   ├── requirements.txt    # Standard-library runtime (optional pytest for testing)
│   └── tests/
│       └── test_api.py     # Unit & integration test suite
├── frontend/
│   ├── index.html          # Single-page dashboard (5 tabs)
│   ├── styles.css          # Responsive light/dark-accent dashboard styles
│   ├── app.js              # SVG charts, WebRTC/WebAudio analysis, presets, Q&A
│   └── nginx.conf          # Reverse proxy & static serving config
├── .env                    # Local API secrets (git-ignored)
├── .env.example            # Template for environment variables
├── .dockerignore
├── .gitignore
├── docker-compose.yml
├── README.md
└── PROJECT_DOCUMENTATION.md
```
