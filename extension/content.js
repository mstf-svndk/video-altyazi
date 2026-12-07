(() => {
  if (window.__vasStudioInjected) return;
  window.__vasStudioInjected = true;

  const state = {
    video: null,
    host: null,
    shadow: null,
    rootEl: null,
    pillBtn: null,
    muteBtn: null,
    subBox: null,
    waitBox: null,
    waitText: null,
    sessionId: null,
    sessionUrl: null,
    lastCueId: 0,
    cues: [],
    liveCues: [],
    liveMode: false,
    pollTimer: null,
    idleTimer: null,
    previewTimer: null,
    renderedCueKey: "",
    scanQueued: false,
    userBypassWait: false,
    settings: {
      bilingual: false,
      font_size: "medium",
      subtitle_bottom_pct: 10,
      pause_while_buffering: true,
      tts_mode: "off",
      duck_volume: 0.15,
    },
  };

  function sendBg(msg) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage(msg, (resp) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
          return;
        }
        if (!resp || !resp.ok) {
          reject(new Error((resp && resp.error) || "İstek başarısız"));
          return;
        }
        resolve(resp.data);
      });
    });
  }

  class ExtDubbingController {
    constructor() {
      this.audio = new Audio();
      this.audio.preload = "auto";
      this.audio.preservesPitch = true;
      this.blobCache = new Map(); // audio_id -> { url, base64, mimeType }
      this.fetching = new Set();
      this.spokenCueId = null;
      this.muted = false;
      this.active = false;
      this.duckVolume = 0.15;
      this.baseVolume = 1.0;
      this.baseRate = 1.0;
      this.isDucking = false;
      this.isProgrammaticVol = false;
      this.isProgrammaticRate = false;
      this.restoreTimer = null;

      this.audio.addEventListener("ended", () => {
        clearTimeout(this.restoreTimer);
        this.restoreTimer = setTimeout(() => {
          if (this.audio.paused) {
            this.restoreVideoAudio();
          }
        }, 320);
      });
    }

    bindVideo(video) {
      this.baseVolume = video.volume ?? 1.0;
      this.baseRate = video.playbackRate || 1.0;
      video.addEventListener("volumechange", () => {
        if (!this.isProgrammaticVol) {
          this.baseVolume = video.volume;
        }
      });
      video.addEventListener("ratechange", () => {
        if (!this.isProgrammaticRate) {
          this.baseRate = video.playbackRate;
        }
      });
      video.addEventListener("pause", () => {
        if (!this.audio.paused) this.audio.pause();
      });
      video.addEventListener("play", () => {
        if (this.active && !this.muted && this.audio.src && this.audio.paused && this.audio.currentTime > 0 && !this.audio.ended) {
          this.audio.play().catch(() => {});
        }
      });
      video.addEventListener("seeking", () => this.resetPlaybackState());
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
        chrome.runtime.sendMessage({ type: "OFFSCREEN_STOP_AUDIO" }).catch(() => {});
      }
    }

    resetPlaybackState() {
      clearTimeout(this.restoreTimer);
      this.audio.pause();
      this.audio.removeAttribute("src");
      this.spokenCueId = null;
      this.restoreVideoAudio();
      chrome.runtime.sendMessage({ type: "OFFSCREEN_STOP_AUDIO" }).catch(() => {});
    }

    setVideoVolume(val) {
      if (!state.video) return;
      this.isProgrammaticVol = true;
      state.video.volume = Math.max(0, Math.min(1, val));
      setTimeout(() => { this.isProgrammaticVol = false; }, 0);
    }

    setVideoRate(val) {
      if (!state.video) return;
      this.isProgrammaticRate = true;
      state.video.playbackRate = val;
      setTimeout(() => { this.isProgrammaticRate = false; }, 0);
    }

    applyDucking() {
      if (!state.video) return;
      if (!this.isDucking) {
        this.baseVolume = state.video.volume;
        this.isDucking = true;
      }
      const floor = state.liveMode ? Math.max(0.65, this.duckVolume) : this.duckVolume;
      this.setVideoVolume(this.baseVolume * floor);
    }

    restoreVideoAudio() {
      if (this.isDucking) {
        this.isDucking = false;
        this.setVideoVolume(this.baseVolume);
      }
      if (state.video && Math.abs(state.video.playbackRate - this.baseRate) > 0.01) {
        this.setVideoRate(this.baseRate);
      }
    }

    async fetchAudioEntry(audioId) {
      if (!audioId) return null;
      if (this.blobCache.has(audioId)) return this.blobCache.get(audioId);
      if (this.fetching.has(audioId)) return null;
      this.fetching.add(audioId);
      try {
        const data = await sendBg({
          type: "API_REQUEST",
          path: `/api/tts/${audioId}.b64`,
        });
        const bin = Uint8Array.from(atob(data.base64), (c) => c.charCodeAt(0));
        const blob = new Blob([bin], { type: data.mime_type || "audio/mpeg" });
        const url = URL.createObjectURL(blob);
        const entry = { url, base64: data.base64, mimeType: data.mime_type || "audio/mpeg" };
        this.blobCache.set(audioId, entry);
        return entry;
      } catch {
        return null;
      } finally {
        this.fetching.delete(audioId);
      }
    }

    prefetchAround(cues, currentTime) {
      if (!this.active) return;
      for (const c of cues) {
        if (!c.audio_id || this.blobCache.has(c.audio_id) || this.fetching.has(c.audio_id)) continue;
        if (c.start >= currentTime - 1.0 && c.start <= currentTime + 25.0) {
          this.fetchAudioEntry(c.audio_id);
        }
      }
    }

    async playEntry(entry, rate) {
      this.audio.playbackRate = rate;
      this.audio.preservesPitch = true;
      this.audio.src = entry.url;
      try {
        await this.audio.play();
      } catch {
        // Fallback through offscreen document if page CSP blocks blob: audio
        chrome.runtime.sendMessage({
          type: "OFFSCREEN_PLAY_AUDIO",
          base64: entry.base64,
          mimeType: entry.mimeType,
          rate,
        }).catch(() => {});
      }
    }

    onTimeUpdate(cues) {
      if (!this.active || this.muted || !state.video || state.video.paused || !cues.length) return;
      const t = state.video.currentTime;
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
      if (ratio > 1.25) {
        const slowFactor = Math.max(0.78, this.baseRate * (1.25 / ratio));
        this.setVideoRate(slowFactor);
      } else {
        this.setVideoRate(this.baseRate);
      }

      this.applyDucking();
      const existing = this.blobCache.get(cue.audio_id);
      if (existing) {
        this.playEntry(existing, ttsRate);
      } else {
        this.fetchAudioEntry(cue.audio_id).then((entry) => {
          if (entry && this.spokenCueId === cue.id && !this.muted && state.video && !state.video.paused) {
            this.playEntry(entry, ttsRate);
          }
        });
      }
    }
  }

  const dubCtrl = new ExtDubbingController();

  function getShadowRootOf(el) {
    if (!el) return null;
    if (el.shadowRoot) return el.shadowRoot;
    if (typeof chrome !== "undefined" && chrome.dom && typeof chrome.dom.openOrClosedShadowRoot === "function") {
      try {
        return chrome.dom.openOrClosedShadowRoot(el) || null;
      } catch {
        return null;
      }
    }
    return null;
  }

  function collectVideosDeep(root, out = [], depth = 0) {
    if (!root) return out;
    out.push(...root.querySelectorAll("video"));
    if (depth < 6) {
      for (const el of root.querySelectorAll("*")) {
        const sr = getShadowRootOf(el);
        if (sr) collectVideosDeep(sr, out, depth + 1);
      }
    }
    return out;
  }

  function pickLargestVideo(videos) {
    let best = null;
    let bestArea = 0;
    for (const v of videos) {
      const r = v.getBoundingClientRect();
      if (r.width < 180 || r.height < 110) continue;
      const area = r.width * r.height;
      if (area > bestArea) {
        bestArea = area;
        best = v;
      }
    }
    return best;
  }

  function findPrimaryVideo() {
    const direct = pickLargestVideo(document.querySelectorAll("video"));
    if (direct) return direct;
    return pickLargestVideo(collectVideosDeep(document, [], 0));
  }

  function createShadowOverlay() {
    const host = document.createElement("div");
    host.id = "vas-studio-overlay-host";
    host.style.cssText =
      "position:fixed;inset:0;pointer-events:none;z-index:2147483646;";

    const shadow = host.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        .vas-root {
          position: fixed;
          pointer-events: none;
          font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
          box-sizing: border-box;
        }
        .vas-controls {
          position: absolute;
          top: 12px;
          right: 12px;
          display: flex;
          gap: 6px;
          pointer-events: auto;
        }
        .vas-pill {
          background: rgba(15, 23, 42, 0.86);
          color: #f8fafc;
          border: 1px solid rgba(255, 255, 255, 0.22);
          border-radius: 999px;
          padding: 7px 14px;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
          opacity: 0.92;
          transition: opacity 180ms ease-out, background-color 180ms ease-out;
          backdrop-filter: blur(6px);
        }
        .vas-pill:hover {
          background: #0f766e;
          opacity: 1 !important;
        }
        .vas-pill.is-idle {
          opacity: 0;
        }
        .vas-pill.is-active {
          background: #0f766e;
          border-color: rgba(94, 234, 212, 0.45);
        }
        .vas-pill[hidden] {
          display: none;
        }
        .vas-wait {
          position: absolute;
          left: 50%;
          top: 50%;
          transform: translate(-50%, -50%);
          pointer-events: auto;
          background: rgba(11, 18, 32, 0.9);
          color: #f8fafc;
          border: 1px solid rgba(255, 255, 255, 0.16);
          border-radius: 10px;
          padding: 14px 18px;
          min-width: 240px;
          max-width: 340px;
          text-align: center;
          display: flex;
          flex-direction: column;
          gap: 8px;
          box-shadow: 0 12px 30px rgba(0, 0, 0, 0.4);
        }
        .vas-wait[hidden] {
          display: none;
        }
        .vas-wait-title {
          font-size: 14px;
          font-weight: 700;
        }
        .vas-wait-msg {
          font-size: 12.5px;
          color: #cbd5e1;
        }
        .vas-wait-skip {
          background: transparent;
          border: 0;
          color: #5eead4;
          font-size: 12.5px;
          font-weight: 600;
          text-decoration: underline;
          cursor: pointer;
        }
        .vas-subs {
          position: absolute;
          left: 5%;
          right: 5%;
          bottom: 10%;
          display: flex;
          flex-direction: column;
          align-items: center;
          gap: 4px;
          text-align: center;
          pointer-events: none;
        }
        .vas-line-tr {
          display: inline-block;
          padding: 6px 14px;
          border-radius: 6px;
          background: rgba(10, 15, 28, 0.85);
          color: #ffffff;
          font-size: var(--vas-font-size, 21px);
          font-weight: 600;
          line-height: 1.35;
          text-shadow: 0 1px 2px rgba(0, 0, 0, 0.85);
          pointer-events: auto;
          cursor: ns-resize;
          user-select: none;
        }
        .vas-line-orig {
          display: inline-block;
          padding: 3px 10px;
          border-radius: 5px;
          background: rgba(10, 15, 28, 0.72);
          color: #cbd5e1;
          font-size: var(--vas-orig-size, 14px);
          pointer-events: auto;
          cursor: ns-resize;
          user-select: none;
        }
        .size-small .vas-line-tr { font-size: var(--vas-font-size, 16px); }
        .size-medium .vas-line-tr { font-size: var(--vas-font-size, 21px); }
        .size-large .vas-line-tr { font-size: var(--vas-font-size, 27px); }
        .size-xlarge .vas-line-tr { font-size: var(--vas-font-size, 34px); }
        .size-xxlarge .vas-line-tr { font-size: var(--vas-font-size, 42px); }
        .size-xlarge .vas-line-orig { font-size: var(--vas-orig-size, 18px); }
        .size-xxlarge .vas-line-orig { font-size: var(--vas-orig-size, 21px); }
      </style>
      <div class="vas-root size-medium" id="vas-root">
        <div class="vas-controls">
          <button type="button" class="vas-pill" id="vas-mute" hidden>Sesi Sustur</button>
          <button type="button" class="vas-pill" id="vas-pill">Altyazıyı Başlat</button>
        </div>
        <div class="vas-wait" id="vas-wait" hidden>
          <div class="vas-wait-title">Çeviri hazırlanıyor...</div>
          <div class="vas-wait-msg" id="vas-wait-msg">İlk bölüm çözümleniyor...</div>
          <button type="button" class="vas-wait-skip" id="vas-wait-skip">Beklemeden oynat</button>
        </div>
        <div class="vas-subs" id="vas-subs"></div>
      </div>
    `;

    state.host = host;
    state.shadow = shadow;
    state.rootEl = shadow.getElementById("vas-root");
    state.pillBtn = shadow.getElementById("vas-pill");
    state.muteBtn = shadow.getElementById("vas-mute");
    state.subBox = shadow.getElementById("vas-subs");
    state.waitBox = shadow.getElementById("vas-wait");
    state.waitText = shadow.getElementById("vas-wait-msg");

    state.pillBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleSubtitles();
    });

    state.muteBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const next = !dubCtrl.muted;
      dubCtrl.setMuted(next);
      state.muteBtn.textContent = next ? "Ses Açık" : "Sesi Sustur";
    });

    shadow.getElementById("vas-wait-skip").addEventListener("click", (e) => {
      e.stopPropagation();
      state.userBypassWait = true;
      state.waitBox.hidden = true;
      if (state.video) state.video.play().catch(() => {});
    });

    // Vertical-only drag on subtitle overlay; bind move/up on window so cue swaps never drop it
    let dragActive = false;
    let dragMoved = false;
    let dragStartY = 0;
    let dragStartPct = 10;

    state.subBox.addEventListener("pointerdown", (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      e.stopPropagation();
      e.preventDefault();
      dragActive = true;
      dragMoved = false;
      dragStartY = e.clientY;
      dragStartPct = Number(state.settings.subtitle_bottom_pct ?? 10);
    });

    window.addEventListener("pointermove", (e) => {
      if (!dragActive || !state.rootEl) return;
      const rect = state.rootEl.getBoundingClientRect();
      const deltaPct = ((dragStartY - e.clientY) / Math.max(120, rect.height)) * 100;
      const nextPct = Math.round(Math.max(4, Math.min(85, dragStartPct + deltaPct)));
      if (nextPct !== Number(state.settings.subtitle_bottom_pct ?? 10)) {
        dragMoved = true;
        applySubtitleAppearance(state.settings.font_size, nextPct, false);
      }
    });

    function finishSubDrag() {
      if (!dragActive) return;
      dragActive = false;
      if (dragMoved) {
        if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
          try {
            chrome.storage.local.set({
              vas_style: {
                font_size: state.settings.font_size,
                subtitle_bottom_pct: state.settings.subtitle_bottom_pct,
                ts: Date.now(),
              },
            });
          } catch {}
        }
        sendBg({
          type: "API_REQUEST",
          method: "POST",
          path: "/api/settings",
          body: { subtitle_bottom_pct: state.settings.subtitle_bottom_pct },
        }).catch(() => {});
      }
    }

    window.addEventListener("pointerup", finishSubDrag);
    window.addEventListener("pointercancel", finishSubDrag);
    state.subBox.addEventListener("click", (e) => e.stopPropagation());

    applySubtitleAppearance(state.settings.font_size, state.settings.subtitle_bottom_pct);
    mountHost();
  }

  function composedContains(ancestor, node) {
    let n = node;
    while (n) {
      if (n === ancestor) return true;
      if (n.parentNode) {
        n = n.parentNode;
      } else if (typeof n.getRootNode === "function") {
        const root = n.getRootNode();
        n = root && root.host ? root.host : null;
      } else {
        n = null;
      }
    }
    return false;
  }

  function mountHost() {
    if (!state.host) return;
    let fsEl = document.fullscreenElement;
    while (fsEl) {
      const sr = getShadowRootOf(fsEl);
      if (sr && sr.fullscreenElement) {
        fsEl = sr.fullscreenElement;
      } else {
        break;
      }
    }
    const targetParent = fsEl && (!state.video || composedContains(fsEl, state.video)) ? fsEl : document.body;
    if (targetParent && state.host.parentElement !== targetParent) {
      targetParent.appendChild(state.host);
    }
    syncOverlayRect();
  }

  function syncOverlayRect() {
    checkUrlChange();
    if (!state.video || !state.rootEl) return;
    const r = state.video.getBoundingClientRect();
    if (r.width < 100 || r.height < 80) {
      state.rootEl.style.display = "none";
      return;
    }
    state.rootEl.style.display = "block";
    state.rootEl.style.left = `${Math.max(0, r.left)}px`;
    state.rootEl.style.top = `${Math.max(0, r.top)}px`;
    state.rootEl.style.width = `${r.width}px`;
    state.rootEl.style.height = `${r.height}px`;
  }

  function bumpActivity() {
    if (!state.pillBtn) return;
    state.pillBtn.classList.remove("is-idle");
    clearTimeout(state.idleTimer);
    if (state.sessionId || state.liveMode) return;
    state.idleTimer = setTimeout(() => {
      if (state.pillBtn && !state.sessionId && !state.liveMode) {
        state.pillBtn.classList.add("is-idle");
      }
    }, 3200);
  }

  function renderSubtitles() {
    if (!state.video || !state.subBox) return;

    if (state.liveMode) {
      const latest = state.liveCues[state.liveCues.length - 1];
      if (!latest) {
        if (state.subBox.dataset.preview !== "1") {
          state.subBox.innerHTML = "";
          state.renderedCueKey = "";
        }
        return;
      }
      renderCueDom(latest);
      return;
    }

    if (!state.sessionId || !state.cues.length) {
      if (state.subBox.dataset.preview !== "1") {
        state.subBox.innerHTML = "";
        state.renderedCueKey = "";
      }
      return;
    }

    const t = state.video.currentTime;
    const active = state.cues.find((c) => t >= c.start && t <= c.end + 0.18);
    if (!active) {
      if (state.subBox.dataset.preview !== "1") {
        state.subBox.innerHTML = "";
        state.renderedCueKey = "";
      }
      return;
    }
    renderCueDom(active);
  }

  function renderCueDom(cue) {
    const showOrig = Boolean(state.settings.bilingual && cue.original && cue.original !== cue.translated);
    const key = `${cue.id ?? ""}|${cue.translated || cue.original}|${showOrig ? cue.original : ""}`;
    if (state.renderedCueKey === key && state.subBox.dataset.preview !== "1") {
      return;
    }

    clearTimeout(state.previewTimer);
    delete state.subBox.dataset.preview;
    state.renderedCueKey = key;

    const tr = document.createElement("div");
    tr.className = "vas-line-tr";
    tr.title = "Yukarı veya aşağı sürükleyerek konumlandırın";
    tr.textContent = cue.translated || cue.original;
    state.subBox.replaceChildren(tr);

    if (showOrig) {
      const orig = document.createElement("div");
      orig.className = "vas-line-orig";
      orig.title = "Yukarı veya aşağı sürükleyerek konumlandırın";
      orig.textContent = cue.original;
      state.subBox.appendChild(orig);
    }
  }

  const SIZE_PX_MAP = {
    small: [16, 12],
    medium: [21, 14],
    large: [27, 16],
    xlarge: [34, 18],
    xxlarge: [42, 21],
  };

  function applySubtitleAppearance(fontSize, bottomPct, showPreview = false) {
    const size = Object.prototype.hasOwnProperty.call(SIZE_PX_MAP, fontSize) ? fontSize : "medium";
    const [mainPx, origPx] = SIZE_PX_MAP[size];
    const numPct = Number(bottomPct);
    const pct = Number.isFinite(numPct) ? Math.round(Math.max(4, Math.min(85, numPct))) : 10;

    state.settings.font_size = size;
    state.settings.subtitle_bottom_pct = pct;

    if (state.rootEl) {
      state.rootEl.classList.remove("size-small", "size-medium", "size-large", "size-xlarge", "size-xxlarge");
      state.rootEl.classList.add(`size-${size}`);
      state.rootEl.style.setProperty("--vas-font-size", `${mainPx}px`);
      state.rootEl.style.setProperty("--vas-orig-size", `${origPx}px`);
    }
    if (state.subBox) {
      state.subBox.style.setProperty("bottom", `${pct}%`, "important");
      if (showPreview && state.video && (!state.subBox.children.length || state.subBox.dataset.preview === "1")) {
        clearTimeout(state.previewTimer);
        state.subBox.dataset.preview = "1";
        state.renderedCueKey = "";
        const tr = document.createElement("div");
        tr.className = "vas-line-tr";
        tr.title = "Yukarı veya aşağı sürükleyerek konumlandırın";
        tr.textContent = "Altyazı önizleme";
        state.subBox.replaceChildren(tr);
        state.previewTimer = setTimeout(() => {
          if (state.subBox && state.subBox.dataset.preview === "1") {
            delete state.subBox.dataset.preview;
            state.renderedCueKey = "";
            renderSubtitles();
          }
        }, 2500);
      }
    }
  }

  function collectSubtitleTracks(video) {
    const tracks = [];
    for (const tr of Array.from(video.querySelectorAll("track"))) {
      if (tr.src && (tr.kind === "subtitles" || tr.kind === "captions" || !tr.kind)) {
        tracks.push({ src: tr.src, srclang: tr.srclang || "", label: tr.label || "" });
      }
    }
    return tracks;
  }

  async function refreshSettings() {
    try {
      const s = await sendBg({ type: "API_REQUEST", path: "/api/settings" });
      state.settings = s;
      applySubtitleAppearance(s.font_size || "medium", s.subtitle_bottom_pct ?? 10);
    } catch {}
  }

  async function stopSession() {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
    state.sessionUrl = null;
    if (state.sessionId) {
      const sid = state.sessionId;
      state.sessionId = null;
      sendBg({ type: "API_REQUEST", method: "POST", path: `/api/session/${sid}/stop` }).catch(() => {});
    }
    dubCtrl.configure(false, state.settings.duck_volume);
    state.cues = [];
    state.lastCueId = 0;
    state.liveMode = false;
    state.liveCues = [];
    if (state.waitBox) state.waitBox.hidden = true;
    if (state.muteBtn) state.muteBtn.hidden = true;
    if (state.subBox) {
      clearTimeout(state.previewTimer);
      delete state.subBox.dataset.preview;
      state.subBox.innerHTML = "";
      state.renderedCueKey = "";
    }
    if (state.pillBtn) {
      state.pillBtn.textContent = "Altyazıyı Başlat";
      state.pillBtn.classList.remove("is-active");
    }
  }

  async function startSession() {
    if (!state.video) return;
    await refreshSettings();
    await stopSession();
    state.sessionUrl = window.location.href;
    state.userBypassWait = false;

    state.pillBtn.textContent = "Hazırlanıyor...";
    state.pillBtn.classList.add("is-active");

    if (state.settings.pause_while_buffering !== false) {
      state.video.pause();
      state.waitBox.hidden = false;
      state.waitText.textContent = "Video kaynağı analiz ediliyor...";
    }

    try {
      const data = await sendBg({
        type: "START_SESSION",
        payload: {
          page_url: window.location.href,
          video_src: state.video.currentSrc || state.video.src || "",
          subtitle_tracks: collectSubtitleTracks(state.video),
          title: document.title,
          duration: Number.isFinite(state.video.duration) ? state.video.duration : 0,
          current_time: state.video.currentTime || 0,
        },
      });
      state.sessionId = data.session_id;
      const isDubActive = (data.tts_mode || state.settings.tts_mode || "off") !== "off";
      dubCtrl.setMuted(false);
      dubCtrl.configure(isDubActive, Number(data.duck_volume ?? state.settings.duck_volume ?? 0.15));
      if (state.muteBtn) {
        state.muteBtn.hidden = !isDubActive;
        state.muteBtn.textContent = "Sesi Sustur";
      }

      handleSessionPayload(data);
      if (data.status !== "completed" && data.status !== "error") {
        schedulePoll();
      }
    } catch (err) {
      state.waitBox.hidden = false;
      state.waitText.textContent = `Sunucu/akış hatası: ${err.message}`;
      state.pillBtn.textContent = "Altyazıyı Kapat";
    }
  }

  function handleSessionPayload(data) {
    if (!state.sessionId || data.session_id !== state.sessionId) return;
    if (data.font_size || data.subtitle_bottom_pct !== undefined) {
      applySubtitleAppearance(
        data.font_size ?? state.settings.font_size,
        data.subtitle_bottom_pct ?? state.settings.subtitle_bottom_pct,
        false
      );
    }
    if (data.cues && data.cues.length) {
      state.cues = state.cues.concat(data.cues);
      state.lastCueId = data.cues[data.cues.length - 1].id;
      dubCtrl.prefetchAround(state.cues, state.video ? state.video.currentTime : 0);
    }

    if (data.ready_to_play) {
      state.pillBtn.textContent = dubCtrl.active ? "Çeviriyi Kapat" : "Altyazıyı Kapat";
      if (!state.waitBox.hidden && !state.userBypassWait) {
        state.waitBox.hidden = true;
        state.video.play().catch(() => {});
      }
    } else {
      state.waitText.textContent = data.status_message || "İşleniyor...";
    }

    if (data.status === "error") {
      state.waitBox.hidden = false;
      state.waitText.textContent = data.error || "Altyazı oluşturulamadı.";
      state.pillBtn.textContent = "Altyazıyı Kapat";
    }

    renderSubtitles();
    dubCtrl.onTimeUpdate(state.cues);
  }

  function schedulePoll() {
    if (!state.sessionId) return;
    state.pollTimer = setTimeout(async () => {
      if (!state.sessionId) return;
      try {
        const data = await sendBg({
          type: "API_REQUEST",
          path: `/api/session/${state.sessionId}?since=${state.lastCueId}`,
        });
        handleSessionPayload(data);
        if (data.status !== "completed" && data.status !== "error" && data.status !== "stopped") {
          schedulePoll();
        }
      } catch {
        schedulePoll();
      }
    }, 850);
  }

  function toggleSubtitles() {
    if (state.sessionId || state.liveMode) {
      if (state.liveMode) {
        chrome.runtime.sendMessage({ type: "STOP_TAB_CAPTURE" }).catch(() => {});
      }
      stopSession();
    } else {
      startSession();
    }
  }

  function attachToVideo(video) {
    if (state.video === video) return;
    state.video = video;
    if (!state.host) {
      createShadowOverlay();
      refreshSettings();
    }
    dubCtrl.bindVideo(video);

    video.addEventListener("timeupdate", () => {
      renderSubtitles();
      dubCtrl.onTimeUpdate(state.cues);
    });
    video.addEventListener("seeked", () => {
      renderSubtitles();
      dubCtrl.resetPlaybackState();
      if (state.sessionId) {
        sendBg({
          type: "API_REQUEST",
          method: "POST",
          path: `/api/session/${state.sessionId}/seek`,
          body: { target_time: video.currentTime || 0 },
        }).catch(() => {});
      }
    });
    video.addEventListener("mousemove", bumpActivity);
    video.addEventListener("pause", bumpActivity);
    syncOverlayRect();
    bumpActivity();
  }

  function checkUrlChange() {
    if (state.sessionId && state.sessionUrl && window.location.href !== state.sessionUrl) {
      stopSession();
    }
  }

  function scan() {
    checkUrlChange();
    if (state.video && state.video.isConnected) {
      const r = state.video.getBoundingClientRect();
      if (r.width >= 180 && r.height >= 110) {
        syncOverlayRect();
        return;
      }
    }
    const v = findPrimaryVideo();
    if (v) {
      attachToVideo(v);
      syncOverlayRect();
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg) return;
    if (msg.type === "TOGGLE_SUBTITLES") {
      scan();
      toggleSubtitles();
      sendResponse({ ok: true, active: Boolean(state.sessionId || state.liveMode) });
    } else if (msg.type === "START_SUBTITLES") {
      scan();
      if (!state.sessionId) startSession();
      sendResponse({ ok: true });
    } else if (msg.type === "LIVE_MODE_STARTED") {
      scan();
      if (!state.video && window !== window.top) return;
      stopSession().then(() => {
        refreshSettings().then(() => {
          state.liveMode = true;
          const isDub = (state.settings.tts_mode || "off") !== "off";
          dubCtrl.setMuted(false);
          dubCtrl.configure(isDub, Number(state.settings.duck_volume ?? 0.15));
          if (state.pillBtn) {
            state.pillBtn.textContent = "Canlı Modu Kapat";
            state.pillBtn.classList.add("is-active");
          }
          if (state.muteBtn) state.muteBtn.hidden = !isDub;
        });
      });
    } else if (msg.type === "LIVE_MODE_STOPPED") {
      stopSession();
    } else if (msg.type === "UPDATE_SUBTITLE_STYLE") {
      applySubtitleAppearance(
        msg.font_size ?? state.settings.font_size,
        msg.subtitle_bottom_pct ?? state.settings.subtitle_bottom_pct,
        true
      );
      sendResponse({ ok: true, hasVideo: Boolean(state.video) });
    } else if (msg.type === "LIVE_CUES") {
      if (!state.video && window !== window.top) return;
      state.liveMode = true;
      state.liveCues = msg.cues || [];
      renderSubtitles();
      if (dubCtrl.active && !dubCtrl.muted && state.liveCues.length) {
        const latest = state.liveCues[state.liveCues.length - 1];
        if (latest.audio_id && dubCtrl.spokenCueId !== latest.audio_id) {
          dubCtrl.spokenCueId = latest.audio_id;
          dubCtrl.applyDucking();
          dubCtrl.fetchAudioEntry(latest.audio_id).then((entry) => {
            if (entry && !dubCtrl.muted) dubCtrl.playEntry(entry, 1.15);
          });
        }
      }
    }
  });

  if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.onChanged) {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.vas_style && changes.vas_style.newValue) {
        const v = changes.vas_style.newValue;
        applySubtitleAppearance(
          v.font_size ?? state.settings.font_size,
          v.subtitle_bottom_pct ?? state.settings.subtitle_bottom_pct,
          true
        );
      }
    });
  }

  document.addEventListener("fullscreenchange", mountHost);
  window.addEventListener("resize", syncOverlayRect);
  window.addEventListener("scroll", syncOverlayRect, { passive: true });
  document.addEventListener("mousemove", bumpActivity, { passive: true });

  const observer = new MutationObserver(() => {
    if (state.scanQueued) return;
    state.scanQueued = true;
    setTimeout(() => {
      state.scanQueued = false;
      scan();
    }, 250);
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });
  setInterval(syncOverlayRect, 1200);
  setInterval(scan, 1500);
  scan();
})();
