/* ClassPulse AI — Offline-first client controller, SVG charts & ephemeral WebRTC/WebAudio sensing */

const PRESETS = {
  high_focus: {
    label: "High Focus",
    video_activity: 88,
    audio_activity: 48,
    text_participation: 76,
    luminance: 72,
    snr_db: 26,
    emotions: { happy: 28, focused: 64, confused: 8 },
  },
  qa_spike: {
    label: "Q&A Spike",
    video_activity: 82,
    audio_activity: 86,
    text_participation: 90,
    luminance: 70,
    snr_db: 23,
    emotions: { happy: 38, focused: 48, confused: 14 },
  },
  confusion: {
    label: "Confusion",
    video_activity: 44,
    audio_activity: 68,
    text_participation: 38,
    luminance: 66,
    snr_db: 18,
    emotions: { happy: 12, focused: 34, confused: 54 },
  },
  low_light: {
    label: "Low Light",
    video_activity: 58,
    audio_activity: 54,
    text_participation: 64,
    luminance: 16,
    snr_db: 20,
    emotions: { happy: 22, focused: 58, confused: 20 },
  },
};

const state = {
  dashboard: null,
  sensorsActive: false,
  mediaStream: null,
  audioCtx: null,
  analyser: null,
  sensorIntervalId: null,
  drawRafId: null,
  prevGrayFrame: null,
  liveMetrics: {
    video_activity: 75,
    audio_activity: 55,
    text_participation: 64,
    luminance: 68,
    snr_db: 22,
  },
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function showToast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.remove("show"), 3200);
}

let apiBase = window.location.protocol === "file:" ? "http://127.0.0.1:8000" : "";

function apiUrl(path) {
  return `${apiBase}${path}`;
}

function syncExportLinks() {
  const csvLink = $("#export-csv-link");
  const jsonLink = $("#export-json-link");
  if (csvLink) csvLink.href = apiUrl("/api/reports/export?format=csv");
  if (jsonLink) jsonLink.href = apiUrl("/api/reports/export?format=json");
}

async function apiFetch(url, options = {}) {
  const reqOpts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  let resp = await fetch(apiUrl(url), reqOpts);
  if (!resp.ok && !apiBase && (resp.status === 404 || resp.status === 405 || resp.status === 501)) {
    // Fallback when frontend/ is served separately from backend (e.g. Live Server or python -m http.server)
    apiBase = "http://127.0.0.1:8000";
    syncExportLinks();
    resp = await fetch(apiUrl(url), reqOpts);
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

/* ---------------- Tabs ---------------- */
function initTabs() {
  $$(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      switchTab(target);
    });
  });
  $("#btn-goto-analytics").addEventListener("click", () => switchTab("analytics"));
}

function switchTab(tabName) {
  $$(".tab-btn").forEach((b) => {
    const active = b.dataset.tab === tabName;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "reports") {
    loadReportPreview();
  }
}

/* ---------------- SVG Charts ---------------- */
function renderRingGauge(score) {
  const circumference = 2 * Math.PI * 56;
  const pct = Math.max(0, Math.min(100, Number(score) || 0));
  const offset = circumference * (1 - pct / 100);
  const fill = $("#engagement-ring-fill");
  fill.style.strokeDasharray = `${circumference}`;
  fill.style.strokeDashoffset = `${offset}`;
  fill.style.stroke = pct >= 70 ? "#10b981" : pct >= 50 ? "#f59e0b" : "#f43f5e";
  $("#engagement-value").textContent = `${pct.toFixed(0)}%`;
}

function renderSparkline(trend) {
  const svg = $("#sparkline-svg");
  if (!trend || trend.length === 0) {
    svg.innerHTML = "";
    return;
  }
  const w = 260;
  const h = 54;
  const pad = 6;
  const vals = trend.map((d) => Number(d.attention_score) || 0);
  const step = vals.length > 1 ? (w - pad * 2) / (vals.length - 1) : 0;
  const pts = vals.map((v, i) => {
    const x = pad + i * step;
    const y = h - pad - ((v / 100) * (h - pad * 2));
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const areaPts = `${pad},${h - pad} ${pts.join(" ")} ${pad + (vals.length - 1) * step},${h - pad}`;
  svg.innerHTML = `
    <polygon points="${areaPts}" fill="rgba(56, 189, 248, 0.16)" />
    <polyline points="${pts.join(" ")}" fill="none" stroke="#38bdf8" stroke-width="2.2" stroke-linecap="round" />
  `;
}

function renderTrendChart(trend) {
  const svg = $("#trend-chart-svg");
  if (!trend || trend.length === 0) {
    svg.innerHTML = "";
    return;
  }
  const w = 640;
  const h = 220;
  const padX = 36;
  const padY = 18;
  const usableW = w - padX * 1.4;
  const usableH = h - padY * 2;
  const n = trend.length;
  const step = n > 1 ? usableW / (n - 1) : usableW;

  const toPoints = (field) =>
    trend
      .map((d, i) => {
        const x = padX + i * step;
        const val = Math.max(0, Math.min(100, Number(d[field]) || 0));
        const y = padY + usableH * (1 - val / 100);
        return [x, y];
      });

  const engPts = toPoints("engagement_score");
  const attPts = toPoints("attention_score");
  const confPts = toPoints("confusion_index");

  const gridLines = [0, 25, 50, 75, 100]
    .map((tick) => {
      const y = padY + usableH * (1 - tick / 100);
      return `
        <line x1="${padX}" y1="${y.toFixed(1)}" x2="${(padX + usableW).toFixed(1)}" y2="${y.toFixed(1)}" stroke="#1e293b" stroke-width="1" />
        <text x="6" y="${(y + 4).toFixed(1)}" fill="#64748b" font-size="10">${tick}</text>
      `;
    })
    .join("");

  const engPoly = engPts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  const engArea = `${padX},${padY + usableH} ${engPoly} ${(padX + (n - 1) * step).toFixed(1)},${padY + usableH}`;
  const attPoly = attPts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  const confPoly = confPts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");

  svg.innerHTML = `
    <defs>
      <linearGradient id="engGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#10b981" stop-opacity="0.35" />
        <stop offset="100%" stop-color="#10b981" stop-opacity="0.02" />
      </linearGradient>
    </defs>
    ${gridLines}
    <polygon points="${engArea}" fill="url(#engGrad)" />
    <polyline points="${engPoly}" fill="none" stroke="#10b981" stroke-width="2.6" stroke-linejoin="round" />
    <polyline points="${attPoly}" fill="none" stroke="#38bdf8" stroke-width="2" stroke-dasharray="5 3" />
    <polyline points="${confPoly}" fill="none" stroke="#f43f5e" stroke-width="2" />
  `;
}

function renderEmotionDonut(emotions) {
  const svg = $("#emotion-donut-svg");
  const happy = Number(emotions.happy) || 0;
  const focused = Number(emotions.focused) || 0;
  const confused = Number(emotions.confused) || 0;
  const total = Math.max(1, happy + focused + confused);

  const r = 64;
  const c = 2 * Math.PI * r;
  const segments = [
    { val: happy, color: "#34d399" },
    { val: focused, color: "#38bdf8" },
    { val: confused, color: "#fb7185" },
  ];

  let offset = 0;
  const circles = segments
    .map((seg) => {
      const len = (seg.val / total) * c;
      const circle = `
        <circle cx="90" cy="90" r="${r}" fill="none"
          stroke="${seg.color}" stroke-width="20"
          stroke-dasharray="${len.toFixed(2)} ${c.toFixed(2)}"
          stroke-dashoffset="${(-offset).toFixed(2)}"
          transform="rotate(-90 90 90)" />
      `;
      offset += len;
      return circle;
    })
    .join("");

  const dominant = focused >= happy && focused >= confused ? "Focused" : happy >= confused ? "Happy" : "Confused";
  svg.innerHTML = `
    <circle cx="90" cy="90" r="${r}" fill="none" stroke="#1e293b" stroke-width="20" />
    ${circles}
    <text x="90" y="86" text-anchor="middle" fill="#e2e8f0" font-size="14" font-weight="700">${dominant}</text>
    <text x="90" y="104" text-anchor="middle" fill="#94a3b8" font-size="10">DOMINANT</text>
  `;

  $("#emo-happy").textContent = `${happy.toFixed(1)}%`;
  $("#emo-focused").textContent = `${focused.toFixed(1)}%`;
  $("#emo-confused").textContent = `${confused.toFixed(1)}%`;
}

/* ---------------- Dashboard Rendering ---------------- */
function renderDashboard(data) {
  state.dashboard = data;
  const { summary, trend, students, latest_insight, settings, api_config } = data;

  $("#session-title-label").textContent = settings.session_name;
  $("#privacy-pill").textContent = `SHA-256 Anon: ${settings.privacy_anonymize ? "ON" : "OFF"}`;
  $("#api-status-pill").textContent = api_config.configured
    ? `API: ${api_config.masked}`
    : "API: Offline Only";

  // KPI cards
  renderRingGauge(summary.engagement_score);
  $("#meta-video").textContent = `${summary.video_activity.toFixed(0)}%`;
  $("#meta-audio").textContent = `${summary.audio_activity.toFixed(0)}%`;
  $("#meta-text").textContent = `${summary.text_participation.toFixed(0)}%`;
  $("#lowlight-boost-badge").textContent = `${summary.low_light_boost.toFixed(2)}x Light Gain`;

  $("#attention-value").textContent = `${summary.attention_score.toFixed(1)}%`;
  $("#attention-bar").style.width = `${Math.min(100, summary.attention_score)}%`;
  const attBadge = $("#attention-badge");
  attBadge.textContent = summary.attention_score >= 70 ? "High Focus" : summary.attention_score >= 50 ? "Moderate" : "Drifting";

  $("#confusion-value").textContent = `${summary.confusion_index.toFixed(1)}%`;
  const confBadge = $("#confusion-badge");
  confBadge.textContent = summary.confusion_index >= 36 ? "Elevated" : summary.confusion_index >= 22 ? "Watch" : "Low";
  confBadge.className = `badge ${summary.confusion_index >= 36 ? "badge-danger" : summary.confusion_index >= 22 ? "badge-warn" : ""}`;

  $("#luminance-value").textContent = `${summary.luminance.toFixed(0)}%`;
  $("#snr-value").textContent = `${summary.snr_db.toFixed(1)} dB`;
  $("#attendance-rate-value").textContent = `${summary.attendance.rate.toFixed(0)}%`;
  $("#time-saved-dash").textContent = `${summary.roll_call_seconds_saved}s`;

  renderSparkline(trend);
  renderTrendChart(trend);
  renderEmotionDonut(summary.emotions);

  // Pixelation badge & OARR
  $("#pixelation-badge").textContent = `Pixelation ${settings.privacy_pixelate ? "ON" : "OFF"}`;
  $("#dash-oarr-reason").textContent = latest_insight.reason;
  $("#dash-oarr-recommend").textContent = latest_insight.recommend;
  const dashAlert = $("#dash-alert-badge");
  dashAlert.textContent = latest_insight.alert_level;
  dashAlert.className = `badge ${
    latest_insight.alert_level === "intervention"
      ? "badge-danger"
      : latest_insight.alert_level === "watch"
      ? "badge-warn"
      : ""
  }`;

  // Analytics OARR
  $("#oarr-observe").textContent = latest_insight.observe;
  $("#oarr-analyze").textContent = latest_insight.analyze;
  $("#oarr-reason").textContent = latest_insight.reason;
  $("#oarr-recommend").textContent = latest_insight.recommend;
  $("#oarr-mode-badge").textContent = latest_insight.mode;

  // Fusion weights sync
  $("#w-video").value = settings.weight_video;
  $("#w-audio").value = settings.weight_audio;
  $("#w-text").value = settings.weight_text;
  updateWeightLabels();

  // Students tab
  $("#st-total").textContent = summary.attendance.total;
  $("#st-present").textContent = summary.attendance.present;
  $("#st-late").textContent = summary.attendance.late;
  $("#st-absent").textContent = summary.attendance.absent;
  $("#st-saved").textContent = `${summary.roll_call_seconds_saved}s`;
  renderStudentsTable(students);

  // Settings tab
  $("#set-session-name").value = settings.session_name;
  $("#set-privacy-anon").checked = settings.privacy_anonymize;
  $("#set-privacy-pixelate").checked = settings.privacy_pixelate;
  $("#set-ephemeral-media").checked = settings.ephemeral_media_only;
  $("#set-low-light").checked = settings.low_light_compensation;
  $("#set-lum-thresh").value = settings.low_light_threshold;
  $("#val-set-lum").textContent = `${settings.low_light_threshold}%`;
  $("#set-noise-floor").value = settings.noise_floor_db;
  $("#val-set-noise").textContent = `${settings.noise_floor_db} dB`;
  $("#set-cloud-ai").checked = settings.use_cloud_ai;

  $("#api-configured-val").textContent = api_config.configured ? "True (Loaded from .env)" : "False";
  $("#api-masked-val").textContent = api_config.masked || "Not configured";
  $("#settings-api-badge").textContent = api_config.configured ? "Configured" : "Offline";
}

function renderStudentsTable(students) {
  const tbody = $("#students-tbody");
  tbody.innerHTML = students
    .map(
      (s) => `
      <tr>
        <td><code>${s.anon_id}</code></td>
        <td>${escapeHtml(s.display_name)}</td>
        <td>${escapeHtml(s.seat_zone)}</td>
        <td><span class="status-chip status-${s.attendance_status}">${s.attendance_status}</span></td>
        <td>${s.attendance_source}</td>
        <td>${Math.round(s.confidence * 100)}%</td>
        <td>
          <div class="override-group">
            <button class="override-btn" data-id="${s.id}" data-status="Present">Present</button>
            <button class="override-btn" data-id="${s.id}" data-status="Late">Late</button>
            <button class="override-btn" data-id="${s.id}" data-status="Absent">Absent</button>
          </div>
        </td>
      </tr>
    `
    )
    .join("");

  tbody.querySelectorAll(".override-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await apiFetch("/api/attendance/override", {
          method: "POST",
          body: JSON.stringify({ student_id: Number(btn.dataset.id), status: btn.dataset.status }),
        });
        await refreshDashboard();
        showToast(`Updated attendance to ${btn.dataset.status}`);
      } catch (err) {
        showToast(`Override failed: ${err.message}`);
      }
    });
  });
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/* ---------------- WebRTC & WebAudio Local Ephemeral Sensors ---------------- */
async function toggleSensors() {
  if (state.sensorsActive) {
    stopSensors();
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showToast("WebRTC getUserMedia unavailable in this browser context; using simulation.");
    return;
  }

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { width: 320, height: 200 }, audio: true });
    state.mediaStream = stream;
    state.sensorsActive = true;

    const video = $("#local-video");
    video.srcObject = stream;
    await video.play().catch(() => {});

    // Web Audio API FFT setup
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    if (AudioContext && stream.getAudioTracks().length > 0) {
      state.audioCtx = new AudioContext();
      const source = state.audioCtx.createMediaStreamSource(stream);
      state.analyser = state.audioCtx.createAnalyser();
      state.analyser.fftSize = 256;
      source.connect(state.analyser);
    }

    $("#camera-placeholder").style.display = "none";
    $("#btn-toggle-sensors").textContent = "Stop Camera & Mic";
    $("#sensor-status-badge").textContent = "Sensors: Live (In-Memory)";
    showToast("Local ephemeral camera & mic active.");

    startSensorProcessingLoop();
  } catch (err) {
    showToast(`Camera/Mic unavailable (${err.message}); simulation controls remain active.`);
  }
}

function stopSensors() {
  state.sensorsActive = false;
  cancelAnimationFrame(state.drawRafId);
  clearInterval(state.sensorIntervalId);
  if (state.mediaStream) {
    state.mediaStream.getTracks().forEach((t) => t.stop());
    state.mediaStream = null;
  }
  if (state.audioCtx) {
    state.audioCtx.close().catch(() => {});
    state.audioCtx = null;
    state.analyser = null;
  }
  state.prevGrayFrame = null;
  $("#camera-placeholder").style.display = "grid";
  $("#btn-toggle-sensors").textContent = "Enable Camera & Mic";
  $("#sensor-status-badge").textContent = "Sensors: Simulated";
  showToast("Local sensors stopped; no media saved.");
}

function startSensorProcessingLoop() {
  const video = $("#local-video");
  const canvas = $("#privacy-canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const offscreen = document.createElement("canvas");
  offscreen.width = 64;
  offscreen.height = 40;
  const offCtx = offscreen.getContext("2d", { willReadFrequently: true });

  const processFrame = () => {
    if (!state.sensorsActive) return;

    if (video.readyState >= 2) {
      offCtx.drawImage(video, 0, 0, offscreen.width, offscreen.height);
      const frame = offCtx.getImageData(0, 0, offscreen.width, offscreen.height);
      const data = frame.data;
      const gray = new Float32Array(offscreen.width * offscreen.height);

      let lumSum = 0;
      let skinPixels = 0;
      let motionSum = 0;

      for (let i = 0, p = 0; i < data.length; i += 4, p++) {
        const r = data[i];
        const g = data[i + 1];
        const b = data[i + 2];
        const y = 0.299 * r + 0.587 * g + 0.114 * b;
        gray[p] = y;
        lumSum += y;
        if (r > 95 && g > 40 && b > 20 && r > g && r > b && Math.abs(r - g) > 15) {
          skinPixels++;
        }
        if (state.prevGrayFrame) {
          motionSum += Math.abs(y - state.prevGrayFrame[p]);
        }
      }

      state.prevGrayFrame = gray;
      const pixelCount = gray.length;
      const luminancePct = Math.min(100, (lumSum / pixelCount / 255) * 100);
      const motionPct = Math.min(100, (motionSum / pixelCount) * 2.4);
      const skinPct = Math.min(100, (skinPixels / pixelCount) * 260);
      const videoActivity = Math.min(100, 0.55 * skinPct + 0.45 * Math.max(25, motionPct + 35));

      state.liveMetrics.luminance = Number(luminancePct.toFixed(1));
      state.liveMetrics.video_activity = Number(videoActivity.toFixed(1));

      // Render privacy-pixelated or regular preview on local canvas
      const pixelate = state.dashboard?.settings?.privacy_pixelate ?? true;
      ctx.imageSmoothingEnabled = !pixelate;
      if (pixelate) {
        ctx.drawImage(offscreen, 0, 0, 20, 13);
        ctx.drawImage(canvas, 0, 0, 20, 13, 0, 0, canvas.width, canvas.height);
      } else {
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      }
    }

    // Web Audio FFT energy & SNR estimate
    if (state.analyser) {
      const bins = new Uint8Array(state.analyser.frequencyBinCount);
      state.analyser.getByteFrequencyData(bins);
      let speechEnergy = 0;
      let noiseFloor = 0;
      const split = Math.floor(bins.length * 0.45);
      for (let i = 0; i < bins.length; i++) {
        if (i < split) speechEnergy += bins[i];
        else noiseFloor += bins[i];
      }
      const avgSpeech = speechEnergy / Math.max(1, split);
      const avgNoise = Math.max(1, noiseFloor / Math.max(1, bins.length - split));
      const snrDb = Math.max(4, Math.min(40, 20 * Math.log10((avgSpeech + 4) / avgNoise) + 12));
      const audioActivity = Math.min(100, (avgSpeech / 180) * 100);
      state.liveMetrics.audio_activity = Number(audioActivity.toFixed(1));
      state.liveMetrics.snr_db = Number(snrDb.toFixed(1));
    }

    $("#edge-motion").textContent = `${state.liveMetrics.video_activity.toFixed(0)}%`;
    $("#edge-lum").textContent = `${state.liveMetrics.luminance.toFixed(0)}%`;
    $("#edge-fft").textContent = `${state.liveMetrics.audio_activity.toFixed(0)}%`;
    $("#edge-snr").textContent = `${state.liveMetrics.snr_db.toFixed(1)} dB`;

    state.drawRafId = requestAnimationFrame(processFrame);
  };

  state.drawRafId = requestAnimationFrame(processFrame);
  state.sensorIntervalId = setInterval(() => {
    if (!state.sensorsActive) return;
    pushSignal({ ...state.liveMetrics, preset: "live_sensors" }).catch(() => {});
  }, 4000);
}

/* ---------------- Actions & Forms ---------------- */
async function pushSignal(payload) {
  await apiFetch("/api/signals", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  await refreshDashboard();
}

async function refreshDashboard() {
  const data = await apiFetch("/api/dashboard");
  renderDashboard(data);
}

function updateWeightLabels() {
  const wv = Number($("#w-video").value);
  const wa = Number($("#w-audio").value);
  const wt = Number($("#w-text").value);
  $("#val-w-video").textContent = wv.toFixed(2);
  $("#val-w-audio").textContent = wa.toFixed(2);
  $("#val-w-text").textContent = wt.toFixed(2);
  $("#weight-sum-label").textContent = `Raw sum: ${(wv + wa + wt).toFixed(2)} (auto-normalized)`;
}

async function loadReportPreview() {
  try {
    const resp = await fetch(apiUrl("/api/reports/export?format=json"));
    const text = await resp.text();
    $("#report-preview-box").textContent = text;
  } catch (err) {
    $("#report-preview-box").textContent = `Error loading preview: ${err.message}`;
  }
}

function bindEvents() {
  // Simulation presets
  $$(".btn-preset").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.dataset.preset;
      const p = PRESETS[key];
      if (!p) return;
      try {
        await pushSignal({
          video_activity: p.video_activity,
          audio_activity: p.audio_activity,
          text_participation: p.text_participation,
          luminance: p.luminance,
          snr_db: p.snr_db,
          emotions: p.emotions,
          preset: key,
        });
        $("#edge-lum").textContent = `${p.luminance}%`;
        $("#edge-snr").textContent = `${p.snr_db} dB`;
        showToast(`Applied "${p.label}" simulation preset.`);
      } catch (err) {
        showToast(`Preset error: ${err.message}`);
      }
    });
  });

  $("#btn-toggle-sensors").addEventListener("click", toggleSensors);

  // Analytics signal sliders
  const syncSimLabels = () => {
    $("#val-sim-video").textContent = `${$("#sim-video").value}%`;
    $("#val-sim-audio").textContent = `${$("#sim-audio").value}%`;
    $("#val-sim-text").textContent = `${$("#sim-text").value}%`;
    $("#val-sim-lum").textContent = `${$("#sim-lum").value}%`;
    $("#val-sim-snr").textContent = `${$("#sim-snr").value} dB`;
  };
  ["#sim-video", "#sim-audio", "#sim-text", "#sim-lum", "#sim-snr"].forEach((id) => {
    $(id).addEventListener("input", syncSimLabels);
  });

  $("#signal-sim-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await pushSignal({
        video_activity: Number($("#sim-video").value),
        audio_activity: Number($("#sim-audio").value),
        text_participation: Number($("#sim-text").value),
        luminance: Number($("#sim-lum").value),
        snr_db: Number($("#sim-snr").value),
        preset: "custom_simulator",
      });
      showToast("Custom multimodal signal fused & recorded.");
    } catch (err) {
      showToast(`Signal error: ${err.message}`);
    }
  });

  // Fusion weights
  ["#w-video", "#w-audio", "#w-text"].forEach((id) => {
    $(id).addEventListener("input", updateWeightLabels);
  });

  $("#weights-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          weight_video: Number($("#w-video").value),
          weight_audio: Number($("#w-audio").value),
          weight_text: Number($("#w-text").value),
        }),
      });
      await refreshDashboard();
      showToast("Fusion weights updated.");
    } catch (err) {
      showToast(`Error saving weights: ${err.message}`);
    }
  });

  // OARR reasoning
  $("#btn-run-reason").addEventListener("click", async () => {
    try {
      await apiFetch("/api/agent/reason", { method: "POST", body: JSON.stringify({}) });
      await refreshDashboard();
      showToast("OARR reasoning cycle completed.");
    } catch (err) {
      showToast(`Reasoning error: ${err.message}`);
    }
  });

  // Educator Assistant Q&A
  $("#agent-ask-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#agent-question-input");
    const question = input.value.trim();
    if (!question) return;

    const log = $("#agent-chat-log");
    const userDiv = document.createElement("div");
    userDiv.className = "chat-msg chat-user";
    userDiv.textContent = question;
    log.appendChild(userDiv);
    input.value = "";
    log.scrollTop = log.scrollHeight;

    try {
      const res = await apiFetch("/api/agent/ask", {
        method: "POST",
        body: JSON.stringify({ question }),
      });
      const botDiv = document.createElement("div");
      botDiv.className = "chat-msg chat-bot";
      const suffix = res.fallback_reason ? ` [${res.mode}: ${res.fallback_reason}]` : ` [${res.mode}]`;
      botDiv.textContent = `${res.answer}${suffix}`;
      log.appendChild(botDiv);
      log.scrollTop = log.scrollHeight;
    } catch (err) {
      showToast(`Assistant error: ${err.message}`);
    }
  });

  // Auto-attendance scan
  $("#btn-auto-scan").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/attendance/auto-scan", { method: "POST", body: JSON.stringify({}) });
      await refreshDashboard();
      showToast(`CV Auto-Scan verified ${res.newly_verified} learner(s). Time saved: ${res.roll_call_seconds_saved}s.`);
    } catch (err) {
      showToast(`Auto-scan error: ${err.message}`);
    }
  });

  // Enroll student
  $("#enroll-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("/api/students", {
        method: "POST",
        body: JSON.stringify({
          name: $("#enroll-name").value.trim(),
          student_code: $("#enroll-code").value.trim(),
          seat_zone: $("#enroll-zone").value.trim(),
          attendance_status: $("#enroll-status").value,
        }),
      });
      $("#enroll-name").value = "";
      $("#enroll-code").value = "";
      await refreshDashboard();
      showToast(`Enrolled ${res.student.anon_id}.`);
    } catch (err) {
      showToast(`Enrollment failed: ${err.message}`);
    }
  });

  // Reports preview
  $("#btn-preview-report").addEventListener("click", loadReportPreview);

  // Settings sliders & save
  $("#set-lum-thresh").addEventListener("input", () => {
    $("#val-set-lum").textContent = `${$("#set-lum-thresh").value}%`;
  });
  $("#set-noise-floor").addEventListener("input", () => {
    $("#val-set-noise").textContent = `${$("#set-noise-floor").value} dB`;
  });

  $("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          session_name: $("#set-session-name").value.trim(),
          privacy_anonymize: $("#set-privacy-anon").checked,
          privacy_pixelate: $("#set-privacy-pixelate").checked,
          ephemeral_media_only: $("#set-ephemeral-media").checked,
          low_light_compensation: $("#set-low-light").checked,
          low_light_threshold: Number($("#set-lum-thresh").value),
          noise_floor_db: Number($("#set-noise-floor").value),
          use_cloud_ai: $("#set-cloud-ai").checked,
        }),
      });
      await refreshDashboard();
      showToast("Settings saved.");
    } catch (err) {
      showToast(`Settings save failed: ${err.message}`);
    }
  });

  $("#btn-reset-session").addEventListener("click", async () => {
    try {
      const data = await apiFetch("/api/reset", { method: "POST", body: JSON.stringify({}) });
      renderDashboard(data);
      showToast("Session reset to clean seeded baseline.");
    } catch (err) {
      showToast(`Reset error: ${err.message}`);
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  initTabs();
  bindEvents();
  syncExportLinks();
  try {
    await refreshDashboard();
    syncExportLinks();
  } catch (err) {
    showToast(`Failed to connect to backend (${apiUrl("/api/dashboard")}): ${err.message}`);
  }
});
