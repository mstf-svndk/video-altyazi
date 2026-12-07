const state = {
  settings: null,
  sessionId: null,
  lastCueId: 0,
  cues: [],
  pollTimer: null,
  userBypassWait: false,
  cacheItems: [],
  activeView: "workspace",
  ttsMode: "off",
  duckVolume: 0.15,
};

const MODE_NOTES = {
  hybrid: "Ses çözme bilgisayarınızda çalışır, çeviri bulut API ile yapılır.",
  cloud: "Hem ses çözme hem çeviri seçtiğiniz bulut API üzerinden yürür.",
  local: "Hem ses çözme (Whisper) hem çeviri (Ollama) bilgisayarınızda çalışır.",
};

const qs = (sel) => document.querySelector(sel);
const qsa = (sel) => Array.from(document.querySelectorAll(sel));

class DubbingController {
  constructor(video) {
    this.video = video;
    this.audio = new Audio();
    this.audio.preload = "auto";
    this.audio.preservesPitch = true;
    this.prefetched = new Set();
    this.spokenCueId = null;
    this.muted = false;
    this.active = false;
    this.duckVolume = 0.15;
    this.baseVolume = video.volume ?? 1.0;
    this.baseRate = 1.0;
    this.isDucking = false;
    this.isProgrammaticVol = false;
    this.isProgrammaticRate = false;
    this.restoreTimer = null;

    this.video.addEventListener("volumechange", () => {
      if (!this.isProgrammaticVol) {
        this.baseVolume = this.video.volume;
      }
    });
    this.video.addEventListener("ratechange", () => {
      if (!this.isProgrammaticRate) {
        this.baseRate = this.video.playbackRate;
      }
    });
    this.video.addEventListener("pause", () => {
      if (!this.audio.paused) this.audio.pause();
    });
    this.video.addEventListener("play", () => {
      if (this.active && !this.muted && this.audio.src && this.audio.paused && this.audio.currentTime > 0 && !this.audio.ended) {
        this.audio.play().catch(() => {});
      }
    });
    this.video.addEventListener("seeking", () => this.resetPlaybackState());

    this.audio.addEventListener("ended", () => {
      clearTimeout(this.restoreTimer);
      this.restoreTimer = setTimeout(() => {
        if (this.audio.paused) {
          this.restoreVideoAudio();
        }
      }, 320);
    });
  }

  configure(active, duckVolume) {
    this.active = Boolean(active);
    this.duckVolume = Number.isFinite(duckVolume) ? duckVolume : 0.15;
    if (!this.active) {
      this.resetPlaybackState();
    }
  }

  setMuted(muted) {
    this.muted = Boolean(muted);
    if (this.muted) {
      this.audio.pause();
      this.restoreVideoAudio();
    }
  }

  resetPlaybackState() {
    clearTimeout(this.restoreTimer);
    this.audio.pause();
    this.audio.removeAttribute("src");
    this.spokenCueId = null;
    this.restoreVideoAudio();
  }

  setVideoVolume(val) {
    this.isProgrammaticVol = true;
    this.video.volume = Math.max(0, Math.min(1, val));
    setTimeout(() => { this.isProgrammaticVol = false; }, 0);
  }

  setVideoRate(val) {
    this.isProgrammaticRate = true;
    this.video.playbackRate = val;
    setTimeout(() => { this.isProgrammaticRate = false; }, 0);
  }

  applyDucking() {
    if (!this.isDucking) {
      this.baseVolume = this.video.volume;
      this.isDucking = true;
    }
    this.setVideoVolume(this.baseVolume * this.duckVolume);
  }

  restoreVideoAudio() {
    if (this.isDucking) {
      this.isDucking = false;
      this.setVideoVolume(this.baseVolume);
    }
    if (Math.abs(this.video.playbackRate - this.baseRate) > 0.01) {
      this.setVideoRate(this.baseRate);
    }
  }

  prefetchAround(cues, currentTime) {
    if (!this.active) return;
    for (const c of cues) {
      if (!c.audio_url || this.prefetched.has(c.audio_id)) continue;
      if (c.start >= currentTime - 1.0 && c.start <= currentTime + 25.0) {
        this.prefetched.add(c.audio_id);
        fetch(c.audio_url).catch(() => {});
      }
    }
  }

  onTimeUpdate(cues) {
    if (!this.active || this.muted || this.video.paused || !cues.length) return;

    const t = this.video.currentTime;
    this.prefetchAround(cues, t);

    const idx = cues.findIndex((c) => t >= c.start - 0.05 && t < c.end - 0.08 && c.audio_id);
    if (idx < 0) return;

    const cue = cues[idx];
    if (this.spokenCueId === cue.id) return;

    clearTimeout(this.restoreTimer);
    this.spokenCueId = cue.id;

    const nextCue = cues[idx + 1];
    const nextStart = nextCue ? nextCue.start : cue.end + 1.5;
    const windowSec = Math.max(0.8, Math.min(nextStart - t - 0.06, (cue.end - t) + 1.2));
    const audioDur = cue.audio_duration || 2.5;
    const ratio = audioDur / windowSec;

    const ttsRate = Math.min(1.25, Math.max(1.0, ratio));
    this.audio.playbackRate = ttsRate;
    this.audio.preservesPitch = true;

    if (ratio > 1.25) {
      const slowFactor = Math.max(0.78, this.baseRate * (1.25 / ratio));
      this.setVideoRate(slowFactor);
    } else {
      this.setVideoRate(this.baseRate);
    }

    this.applyDucking();
    this.audio.src = cue.audio_url;
    this.audio.play().catch(() => {
      this.restoreVideoAudio();
    });
  }
}

let dubController = null;

function formatTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function switchView(viewName) {
  state.activeView = viewName;
  qsa(".nav-link").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.view === viewName);
  });
  qsa(".view").forEach((el) => {
    const match = el.id === `view-${viewName}`;
    el.hidden = !match;
    el.classList.toggle("is-active", match);
  });
  if (viewName === "cache") {
    loadCacheList();
  }
}

function applyTtsVisibility(ttsMode) {
  state.ttsMode = ttsMode;
  qsa(".tts-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.tts === ttsMode));
  qs("#tts-free-fields").hidden = ttsMode !== "free";
  qs("#tts-api-fields").hidden = ttsMode !== "api";
  updatePrimaryButtonLabel();
}

function applyModeVisibility(mode) {
  qsa(".mode-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.mode === mode));
  qs("#mode-note").textContent = MODE_NOTES[mode] || "";
  qs("#vram-warning").hidden = mode !== "local";
  qs("#local-stt-fields").hidden = mode === "cloud";
  qs("#cloud-stt-fields").hidden = mode !== "cloud";

  const txProvider = mode === "local" ? "ollama" : qs("#translation_provider").value;
  qs("#cloud-tx-fields").hidden = mode === "local";
  qs("#ollama-fields").hidden = !(mode === "local" || txProvider === "ollama");
  qs("#gemini-model-row").hidden = mode === "local" || txProvider !== "gemini";
}

function updatePrimaryButtonLabel() {
  const btn = qs("#btn-toggle-subtitles");
  if (state.sessionId) {
    btn.textContent = state.ttsMode === "off" ? "Altyazıyı Kapat" : "Çeviriyi Kapat";
  } else {
    btn.textContent = state.ttsMode === "off" ? "Altyazıyı Başlat" : "Sesli Çeviriyi Başlat";
  }
}

function applySubtitleStyle() {
  const overlay = qs("#subtitle-overlay");
  overlay.classList.remove("size-small", "size-medium", "size-large", "size-xlarge", "size-xxlarge");
  const size = qs("#font_size").value || "medium";
  overlay.classList.add(`size-${size}`);

  const pctInput = qs("#subtitle_bottom_pct");
  const rawPct = Number(pctInput ? pctInput.value : 10);
  const pct = Number.isFinite(rawPct) ? Math.round(Math.max(4, Math.min(85, rawPct))) : 10;
  if (pctInput && Number(pctInput.value) !== pct) {
    pctInput.value = String(pct);
  }
  overlay.style.bottom = `${pct}%`;
  const valEl = qs("#subtitle_bottom_pct_val");
  if (valEl) valEl.textContent = `%${pct}`;
}

async function fetchHealthAndSettings() {
  try {
    const [healthRes, setRes] = await Promise.all([
      fetch("/api/health"),
      fetch("/api/settings"),
    ]);
    const health = await healthRes.json();
    const settings = await setRes.json();
    state.settings = settings;

    const w = health.whisper || {};
    const gpuTxt = w.cuda_available
      ? `CUDA hazır (${w.cuda_device_count} GPU)`
      : "CPU modu (CUDA algılanmadı)";
    const keyTxt = health.has_gemini_key ? "Gemini anahtarı hazır" : "API anahtarı gerekli";
    qs("#hardware-summary").textContent = `${gpuTxt}, ${keyTxt}`;
    if (qs("#ema-state")) {
      qs("#ema-state").textContent = health.ema?.available ? "(hazır)" : "(kurulu değil)";
    }
    if (health.extension_dir && qs("#ext-path-code")) {
      qs("#ext-path-code").textContent = health.extension_dir;
    }

    populateSettingsForm(settings);
  } catch (err) {
    qs("#hardware-summary").textContent = `Sunucu erişim hatası: ${err.message}`;
  }
}

function populateSettingsForm(s) {
  const fields = [
    "tts_free_voice",
    "tts_api_provider",
    "tts_api_voice",
    "local_whisper_model",
    "local_device",
    "cloud_stt_provider",
    "translation_provider",
    "gemini_model",
    "ollama_url",
    "ollama_model",
    "source_lang",
    "target_lang",
    "prebuffer_seconds",
    "font_size",
    "subtitle_bottom_pct",
    "duck_volume",
    "ema_python_path",
  ];
  fields.forEach((id) => {
    const el = qs(`#${id}`);
    if (el && s[id] !== undefined) el.value = String(s[id]);
  });

  qs("#bilingual").checked = Boolean(s.bilingual);
  qs("#pause_while_buffering").checked = Boolean(s.pause_while_buffering);
  qs("#prefer_existing_subtitles").checked = Boolean(s.prefer_existing_subtitles);

  qs("#gemini-key-state").textContent = s.has_gemini_key ? `(${s.gemini_key_source})` : "(yok)";
  qs("#openrouter-key-state").textContent = s.has_openrouter_key ? `(${s.openrouter_key_source})` : "(yok)";
  qs("#groq-key-state").textContent = s.has_groq_key ? `(${s.groq_key_source})` : "(yok)";
  qs("#openai-key-state").textContent = s.has_openai_key ? `(${s.openai_key_source})` : "(yok)";

  state.duckVolume = Number(s.duck_volume ?? 0.15);
  applyTtsVisibility(s.tts_mode || "off");
  applyModeVisibility(s.mode || "hybrid");
  applySubtitleStyle();
}

function readSettingsPayload() {
  const activeModeBtn = qs(".mode-btn.is-active");
  const activeTtsBtn = qs(".tts-btn.is-active");
  const payload = {
    tts_mode: activeTtsBtn ? activeTtsBtn.dataset.tts : "off",
    tts_free_voice: qs("#tts_free_voice").value,
    tts_api_provider: qs("#tts_api_provider").value,
    tts_api_voice: qs("#tts_api_voice").value,
    duck_volume: Number(qs("#duck_volume").value),
    mode: activeModeBtn ? activeModeBtn.dataset.mode : "hybrid",
    local_whisper_model: qs("#local_whisper_model").value,
    local_device: qs("#local_device").value,
    cloud_stt_provider: qs("#cloud_stt_provider").value,
    translation_provider: qs("#translation_provider").value,
    gemini_model: qs("#gemini_model").value,
    ollama_url: qs("#ollama_url").value.trim(),
    ollama_model: qs("#ollama_model").value.trim(),
    source_lang: qs("#source_lang").value,
    target_lang: qs("#target_lang").value,
    prebuffer_seconds: Number(qs("#prebuffer_seconds").value),
    font_size: qs("#font_size").value,
    subtitle_bottom_pct: Number(qs("#subtitle_bottom_pct").value),
    bilingual: qs("#bilingual").checked,
    pause_while_buffering: qs("#pause_while_buffering").checked,
    prefer_existing_subtitles: qs("#prefer_existing_subtitles").checked,
    ema_python_path: qs("#ema_python_path").value.trim(),
  };

  const gKey = qs("#gemini_api_key").value.trim();
  const orKey = qs("#openrouter_api_key").value.trim();
  const grKey = qs("#groq_api_key").value.trim();
  const oKey = qs("#openai_api_key").value.trim();
  if (gKey) payload.gemini_api_key = gKey;
  if (orKey) payload.openrouter_api_key = orKey;
  if (grKey) payload.groq_api_key = grKey;
  if (oKey) payload.openai_api_key = oKey;
  return payload;
}

let saveIndicatorTimer = null;
async function saveSettings(showSavedLabel = true) {
  const payload = readSettingsPayload();
  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const saved = await res.json();
  state.settings = saved;
  state.duckVolume = Number(saved.duck_volume ?? 0.15);
  if (dubController) {
    dubController.configure(Boolean(state.sessionId && saved.tts_mode !== "off"), state.duckVolume);
  }
  if (showSavedLabel) {
    const badge = qs("#save-status");
    badge.textContent = "Kaydedildi";
    clearTimeout(saveIndicatorTimer);
    saveIndicatorTimer = setTimeout(() => {
      badge.textContent = "";
    }, 1800);
  }
}

async function testConnection() {
  await saveSettings(true);
  const el = qs("#conn-test-result");
  el.textContent = "Bağlantı test ediliyor...";
  const res = await fetch("/api/test-connection", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await res.json();
  el.textContent = data.message || (data.ok ? "Bağlantı başarılı." : "Bağlantı başarısız.");
}

function renderCueOverlay() {
  const video = qs("#demo-video");
  const overlay = qs("#subtitle-overlay");
  if (!state.sessionId || !state.cues.length) {
    overlay.innerHTML = "";
    delete overlay.dataset.cueKey;
    return;
  }
  const t = video.currentTime;
  const active = state.cues.find((c) => t >= c.start && t <= c.end + 0.15);
  if (!active) {
    overlay.innerHTML = "";
    delete overlay.dataset.cueKey;
    return;
  }
  const showOrig = Boolean(qs("#bilingual").checked && active.original && active.original !== active.translated);
  const key = `${active.id}|${active.translated || active.original}|${showOrig ? active.original : ""}`;
  if (overlay.dataset.cueKey === key) return;
  overlay.dataset.cueKey = key;

  const trLine = document.createElement("div");
  trLine.className = "sub-line-tr";
  trLine.textContent = active.translated || active.original;
  overlay.replaceChildren(trLine);

  if (showOrig) {
    const origLine = document.createElement("div");
    origLine.className = "sub-line-orig";
    origLine.textContent = active.original;
    overlay.appendChild(origLine);
  }

  qsa(".cue-item").forEach((row) => {
    row.classList.toggle("is-current", Number(row.dataset.id) === active.id);
  });
}

function appendCuesToList(newCues) {
  if (!newCues || !newCues.length) return;
  const listEl = qs("#cue-list");
  if (state.cues.length === newCues.length) {
    listEl.innerHTML = "";
  }
  const video = qs("#demo-video");

  newCues.forEach((c) => {
    const item = document.createElement("div");
    item.className = "cue-item";
    item.dataset.id = String(c.id);

    const tCol = document.createElement("div");
    tCol.className = "cue-time";
    const durNote = c.audio_duration ? ` (${c.audio_duration.toFixed(1)}s)` : "";
    tCol.textContent = `${formatTime(c.start)} -> ${formatTime(c.end)}${durNote}`;

    const txtCol = document.createElement("div");
    txtCol.className = "cue-texts";
    const strong = document.createElement("strong");
    strong.textContent = c.translated || c.original;
    const orig = document.createElement("span");
    orig.textContent = c.original;
    txtCol.append(strong, orig);

    item.append(tCol, txtCol);
    item.addEventListener("click", () => {
      video.currentTime = c.start;
      video.play().catch(() => {});
    });
    listEl.appendChild(item);
  });
  qs("#cue-count-text").textContent = `${state.cues.length} satır`;
}

async function stopActiveSession() {
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  if (state.sessionId) {
    const sid = state.sessionId;
    state.sessionId = null;
    await fetch(`/api/session/${sid}/stop`, { method: "POST" }).catch(() => {});
  }
  if (dubController) {
    dubController.configure(false, state.duckVolume);
  }
  state.cues = [];
  state.lastCueId = 0;
  qs("#buffer-banner").hidden = true;
  qs("#btn-toggle-dub-mute").hidden = true;
  qs("#subtitle-overlay").innerHTML = "";
  updatePrimaryButtonLabel();
  qs("#session-status-text").textContent = "Hazır";
  qs("#session-engine-text").textContent = "";
}

async function startSession() {
  await saveSettings(false);
  await stopActiveSession();

  const video = qs("#demo-video");
  const urlInput = qs("#video-url-input").value.trim() || video.currentSrc;
  state.userBypassWait = false;

  qs("#cue-list").innerHTML = `<p class="empty-hint">İlk bölüm hazırlanıyor...</p>`;
  qs("#cue-count-text").textContent = "0 satır";

  if (qs("#pause_while_buffering").checked) {
    video.pause();
    qs("#buffer-banner").hidden = false;
    qs("#buffer-title").textContent = state.ttsMode === "off" ? "Altyazı hazırlanıyor..." : "Türkçe seslendirme hazırlanıyor...";
    qs("#buffer-detail").textContent = "İlk bölüm çözümleniyor, hazır olduğunda video otomatik başlayacak.";
  }

  const res = await fetch("/api/session/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      page_url: urlInput,
      video_src: video.currentSrc || urlInput,
      duration: Number.isFinite(video.duration) ? video.duration : 0,
      current_time: video.currentTime || 0,
    }),
  });
  const data = await res.json();
  state.sessionId = data.session_id;
  updatePrimaryButtonLabel();

  const isDubActive = (data.tts_mode || state.ttsMode) !== "off";
  if (dubController) {
    dubController.setMuted(false);
    dubController.configure(isDubActive, Number(data.duck_volume ?? state.duckVolume));
  }
  qs("#btn-toggle-dub-mute").hidden = !isDubActive;
  qs("#btn-toggle-dub-mute").textContent = "Sesi Sustur";

  handleSessionUpdate(data);
  if (data.status !== "completed" && data.status !== "error") {
    schedulePoll();
  }
}

function handleSessionUpdate(data) {
  if (!state.sessionId || data.session_id !== state.sessionId) return;

  if (data.font_size && qs("#font_size").value !== data.font_size) {
    qs("#font_size").value = data.font_size;
    applySubtitleStyle();
  }
  if (data.subtitle_bottom_pct !== undefined && Number(qs("#subtitle_bottom_pct").value) !== Number(data.subtitle_bottom_pct)) {
    qs("#subtitle_bottom_pct").value = String(data.subtitle_bottom_pct);
    applySubtitleStyle();
  }

  if (data.cues && data.cues.length) {
    state.cues = state.cues.concat(data.cues);
    state.lastCueId = data.cues[data.cues.length - 1].id;
    appendCuesToList(data.cues);
    if (dubController) {
      dubController.prefetchAround(state.cues, qs("#demo-video").currentTime || 0);
    }
  }

  qs("#session-status-text").textContent = data.status_message || data.status;
  qs("#session-engine-text").textContent = data.engine_summary
    ? `${data.engine_summary}${data.first_chunk_seconds !== null ? ` (${data.first_chunk_seconds} sn)` : ""}`
    : "";

  const video = qs("#demo-video");
  if (data.ready_to_play && !qs("#buffer-banner").hidden && !state.userBypassWait) {
    qs("#buffer-banner").hidden = true;
    video.play().catch(() => {});
  } else if (!data.ready_to_play && !qs("#buffer-banner").hidden) {
    qs("#buffer-detail").textContent = data.status_message || "İşleniyor...";
  }

  if (data.status === "error") {
    qs("#buffer-banner").hidden = true;
    qs("#session-status-text").textContent = data.error || "Altyazı üretilemedi.";
  }

  renderCueOverlay();
  if (dubController) {
    dubController.onTimeUpdate(state.cues);
  }
}

function schedulePoll() {
  if (!state.sessionId) return;
  state.pollTimer = setTimeout(async () => {
    if (!state.sessionId) return;
    try {
      const res = await fetch(`/api/session/${state.sessionId}?since=${state.lastCueId}`);
      if (!res.ok) return;
      const data = await res.json();
      handleSessionUpdate(data);
      if (data.status !== "completed" && data.status !== "error" && data.status !== "stopped") {
        schedulePoll();
      }
    } catch {
      schedulePoll();
    }
  }, 750);
}

async function loadCacheList() {
  const res = await fetch("/api/cache");
  const data = await res.json();
  state.cacheItems = data.items || [];
  renderCacheList();
}

function renderCacheList() {
  const wrap = qs("#cache-table-wrap");
  const sortMode = qs("#cache-sort").value;
  const items = [...state.cacheItems];

  if (sortMode === "duration") {
    items.sort((a, b) => (b.duration || 0) - (a.duration || 0));
  } else if (sortMode === "title") {
    items.sort((a, b) => (a.title || "").localeCompare(b.title || "", "tr"));
  } else {
    items.sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
  }

  if (!items.length) {
    wrap.innerHTML = `<p class="empty-hint">Henüz önbelleğe alınmış video yok.</p>`;
    return;
  }

  wrap.innerHTML = "";
  items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "cache-row";

    const meta = document.createElement("div");
    meta.className = "cache-meta";
    const strong = document.createElement("strong");
    strong.textContent = item.title || item.page_url;
    const sub = document.createElement("span");
    sub.className = "tabular";
    sub.textContent = `${formatTime(item.duration)} | ${item.cue_count} satır | ${item.engine_summary || item.mode}`;
    meta.append(strong, sub);

    const actions = document.createElement("div");
    actions.className = "cache-actions";
    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "secondary-action";
    openBtn.textContent = "Oynatıcıda Aç";
    openBtn.addEventListener("click", () => {
      qs("#video-url-input").value = item.page_url;
      if (item.page_url.startsWith("http://127.0.0.1:8765/static/")) {
        qs("#demo-video").src = item.page_url;
      }
      switchView("workspace");
      startSession();
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "secondary-action";
    delBtn.textContent = "Sil";
    delBtn.addEventListener("click", async () => {
      await fetch(`/api/cache/${item.cache_key}`, { method: "DELETE" });
      await loadCacheList();
    });

    actions.append(openBtn, delBtn);
    row.append(meta, actions);
    wrap.appendChild(row);
  });
}

function bindEvents() {
  const video = qs("#demo-video");
  dubController = new DubbingController(video);

  qsa(".nav-link").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  qsa("[data-back]").forEach((btn) => {
    btn.addEventListener("click", () => switchView("workspace"));
  });

  qsa(".tts-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyTtsVisibility(btn.dataset.tts);
      saveSettings(true);
    });
  });

  qsa(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyModeVisibility(btn.dataset.mode);
      saveSettings(true);
    });
  });

  [
    "tts_free_voice",
    "tts_api_provider",
    "tts_api_voice",
    "local_whisper_model",
    "local_device",
    "cloud_stt_provider",
    "translation_provider",
    "gemini_model",
    "source_lang",
    "target_lang",
    "prebuffer_seconds",
    "font_size",
    "subtitle_bottom_pct",
    "duck_volume",
    "bilingual",
    "pause_while_buffering",
    "prefer_existing_subtitles",
  ].forEach((id) => {
    const el = qs(`#${id}`);
    if (!el) return;
    el.addEventListener("change", () => {
      if (id === "translation_provider") {
        const active = qs(".mode-btn.is-active");
        applyModeVisibility(active ? active.dataset.mode : "hybrid");
      } else if (id === "font_size") {
        applySubtitleStyle();
      } else if (id === "bilingual") {
        renderCueOverlay();
      }
      saveSettings(true);
    });
  });

  qs("#subtitle_bottom_pct").addEventListener("input", applySubtitleStyle);
  qs("#subtitle_bottom_pct").addEventListener("change", () => {
    applySubtitleStyle();
    saveSettings(true);
  });

  const overlay = qs("#subtitle-overlay");
  const frame = qs("#player-frame");
  let dragActive = false;
  let dragMoved = false;
  let dragStartY = 0;
  let dragStartPct = 10;

  overlay.addEventListener("pointerdown", (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    dragActive = true;
    dragMoved = false;
    dragStartY = e.clientY;
    dragStartPct = Number(qs("#subtitle_bottom_pct").value || 10);
  });

  window.addEventListener("pointermove", (e) => {
    if (!dragActive) return;
    const rect = frame.getBoundingClientRect();
    const deltaPct = ((dragStartY - e.clientY) / Math.max(120, rect.height)) * 100;
    const nextPct = Math.round(Math.max(4, Math.min(85, dragStartPct + deltaPct)));
    const input = qs("#subtitle_bottom_pct");
    if (nextPct !== Number(input.value)) {
      dragMoved = true;
      input.value = String(nextPct);
      applySubtitleStyle();
    }
  });

  function finishOverlayDrag() {
    if (!dragActive) return;
    dragActive = false;
    if (dragMoved) {
      saveSettings(true);
    }
  }

  window.addEventListener("pointerup", finishOverlayDrag);
  window.addEventListener("pointercancel", finishOverlayDrag);
  overlay.addEventListener("click", (e) => e.stopPropagation());

  window.addEventListener("focus", async () => {
    try {
      const res = await fetch("/api/settings");
      if (!res.ok) return;
      const s = await res.json();
      if (s.font_size) qs("#font_size").value = s.font_size;
      if (s.subtitle_bottom_pct !== undefined) qs("#subtitle_bottom_pct").value = String(s.subtitle_bottom_pct);
      applySubtitleStyle();
    } catch {}
  });

  ["ollama_url", "ollama_model", "ema_python_path"].forEach((id) => {
    qs(`#${id}`).addEventListener("change", () => saveSettings(true));
  });

  qs("#btn-test-conn").addEventListener("click", testConnection);

  qs("#btn-toggle-subtitles").addEventListener("click", () => {
    if (state.sessionId) {
      stopActiveSession();
    } else {
      startSession();
    }
  });

  qs("#btn-toggle-dub-mute").addEventListener("click", () => {
    if (!dubController) return;
    const nextMuted = !dubController.muted;
    dubController.setMuted(nextMuted);
    qs("#btn-toggle-dub-mute").textContent = nextMuted ? "Ses Açık" : "Sesi Sustur";
  });

  qs("#btn-play-now").addEventListener("click", () => {
    state.userBypassWait = true;
    qs("#buffer-banner").hidden = true;
    video.play().catch(() => {});
  });

  qs("#btn-load-url").addEventListener("click", () => {
    const u = qs("#video-url-input").value.trim();
    if (!u) return;
    if (/\.(mp4|webm|ogg|m4a)(\?|$)/i.test(u)) {
      video.src = u;
    }
    startSession();
  });

  qs("#local-file-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/upload-local-test", { method: "POST", body: fd });
    const data = await res.json();
    if (data.url) {
      qs("#video-url-input").value = data.url;
      video.src = data.url;
      startSession();
    }
  });

  video.addEventListener("timeupdate", () => {
    renderCueOverlay();
    if (dubController) dubController.onTimeUpdate(state.cues);
  });

  video.addEventListener("seeked", () => {
    renderCueOverlay();
    if (dubController) dubController.resetPlaybackState();
    if (state.sessionId) {
      fetch(`/api/session/${state.sessionId}/seek`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_time: video.currentTime || 0 }),
      }).catch(() => {});
    }
  });

  qs("#cache-sort").addEventListener("change", renderCacheList);
  qs("#btn-clear-all-cache").addEventListener("click", async () => {
    await fetch("/api/cache", { method: "DELETE" });
    await loadCacheList();
  });

  qs("#btn-copy-ext-path").addEventListener("click", async () => {
    const p = qs("#ext-path-code").textContent;
    await navigator.clipboard.writeText(p);
    qs("#copy-path-msg").textContent = "Klasör yolu panoya kopyalandı.";
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  fetchHealthAndSettings();
});
