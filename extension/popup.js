const API_BASE = "http://127.0.0.1:8765";
const qs = (s) => document.querySelector(s);

const FONT_SIZES = ["small", "medium", "large", "xlarge", "xxlarge"];
const FONT_LABELS = {
  small: "Küçük",
  medium: "Orta",
  large: "Büyük",
  xlarge: "Çok Büyük",
  xxlarge: "Dev",
};

let liveRunning = false;
let currentFontSize = "medium";
let currentBottomPct = 10;

function applyAppearanceUI(fontSize, bottomPct) {
  currentFontSize = FONT_SIZES.includes(fontSize) ? fontSize : "medium";
  const numPct = Number(bottomPct);
  currentBottomPct = Number.isFinite(numPct) ? Math.round(Math.max(4, Math.min(85, numPct))) : 10;

  const idx = FONT_SIZES.indexOf(currentFontSize);
  qs("#pop-size-val").textContent = FONT_LABELS[currentFontSize] || "Orta";
  qs("#btn-size-dec").disabled = idx <= 0;
  qs("#btn-size-inc").disabled = idx >= FONT_SIZES.length - 1;

  qs("#pop-pos-val").textContent = `%${currentBottomPct}`;
  qs("#btn-pos-down").disabled = currentBottomPct <= 4;
  qs("#btn-pos-up").disabled = currentBottomPct >= 85;
}

async function pushStyleToActiveTab() {
  if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) {
    try {
      await chrome.storage.local.set({
        vas_style: {
          font_size: currentFontSize,
          subtitle_bottom_pct: currentBottomPct,
          ts: Date.now(),
        },
      });
    } catch {}
  }

  let delivered = false;
  try {
    const tabs = await chrome.tabs.query({ active: true });
    for (const tab of tabs) {
      if (!tab || !tab.id) continue;
      try {
        const resp = await chrome.tabs.sendMessage(tab.id, {
          type: "UPDATE_SUBTITLE_STYLE",
          font_size: currentFontSize,
          subtitle_bottom_pct: currentBottomPct,
        });
        if (resp && resp.ok) delivered = true;
      } catch {}
    }
  } catch {}
  return delivered;
}

function applyTtsUI(ttsMode) {
  document.querySelectorAll(".tts-opt").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.tts === ttsMode);
  });
  qs("#pop-free-voice-wrap").hidden = ttsMode !== "free";
  qs("#pop-api-voice-wrap").hidden = ttsMode !== "api";
  qs("#btn-start-page").textContent = ttsMode === "off" ? "Bu Videoda Başlat" : "Sesli Çeviriyi Başlat";
}

function applyModeUI(mode) {
  document.querySelectorAll(".mode-opt").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.mode === mode);
  });
}

async function loadState() {
  try {
    const [hRes, sRes] = await Promise.all([
      fetch(`${API_BASE}/api/health`),
      fetch(`${API_BASE}/api/settings`),
    ]);
    const h = await hRes.json();
    const s = await sRes.json();

    qs("#pop-health").textContent = h.whisper?.cuda_available ? "Bağlı (CUDA)" : "Bağlı (CPU)";
    applyTtsUI(s.tts_mode || "off");
    applyModeUI(s.mode || "hybrid");
    applyAppearanceUI(s.font_size || "medium", s.subtitle_bottom_pct ?? 10);
    qs("#pop-free-voice").value = s.tts_free_voice || "tr-TR-AhmetNeural";
    qs("#pop-api-provider").value = s.tts_api_provider || "gemini";
    qs("#pop-api-voice").value = s.tts_api_voice || "Charon";
  } catch {
    qs("#pop-health").textContent = "Sunucu kapalı";
    qs("#pop-health").style.color = "#b91c1c";
    qs("#pop-msg").textContent = "Baslat.cmd çalıştırın";
  }
}

async function savePatch(patch, customMsg = "") {
  try {
    await fetch(`${API_BASE}/api/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    qs("#pop-msg").textContent = customMsg || "Kaydedildi";
    setTimeout(() => { qs("#pop-msg").textContent = ""; }, 2400);
  } catch {
    qs("#pop-msg").textContent = "Kaydedilemedi";
  }
}

document.addEventListener("DOMContentLoaded", () => {
  loadState();

  document.querySelectorAll(".tts-opt").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyTtsUI(btn.dataset.tts);
      savePatch({ tts_mode: btn.dataset.tts });
    });
  });

  document.querySelectorAll(".mode-opt").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyModeUI(btn.dataset.mode);
      savePatch({ mode: btn.dataset.mode });
    });
  });

  qs("#pop-free-voice").addEventListener("change", (e) => savePatch({ tts_free_voice: e.target.value }));
  qs("#pop-api-provider").addEventListener("change", (e) => savePatch({ tts_api_provider: e.target.value }));
  qs("#pop-api-voice").addEventListener("change", (e) => savePatch({ tts_api_voice: e.target.value }));

  async function applyAndSyncStyle(patch) {
    const [delivered] = await Promise.all([
      pushStyleToActiveTab(),
      savePatch(patch),
    ]);
    if (!delivered) {
      qs("#pop-msg").textContent = "Kaydedildi (sekmeyi F5 yenileyin)";
    }
  }

  qs("#btn-size-dec").addEventListener("click", () => {
    const idx = FONT_SIZES.indexOf(currentFontSize);
    if (idx > 0) {
      applyAppearanceUI(FONT_SIZES[idx - 1], currentBottomPct);
      applyAndSyncStyle({ font_size: currentFontSize });
    }
  });

  qs("#btn-size-inc").addEventListener("click", () => {
    const idx = FONT_SIZES.indexOf(currentFontSize);
    if (idx < FONT_SIZES.length - 1) {
      applyAppearanceUI(FONT_SIZES[idx + 1], currentBottomPct);
      applyAndSyncStyle({ font_size: currentFontSize });
    }
  });

  qs("#btn-pos-down").addEventListener("click", () => {
    const next = Math.max(4, currentBottomPct - 5);
    applyAppearanceUI(currentFontSize, next);
    applyAndSyncStyle({ subtitle_bottom_pct: currentBottomPct });
  });

  qs("#btn-pos-up").addEventListener("click", () => {
    const next = Math.min(85, currentBottomPct + 5);
    applyAppearanceUI(currentFontSize, next);
    applyAndSyncStyle({ subtitle_bottom_pct: currentBottomPct });
  });

  qs("#btn-start-page").addEventListener("click", async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab && tab.id) {
      chrome.tabs.sendMessage(tab.id, { type: "TOGGLE_SUBTITLES" }).catch(() => {});
      window.close();
    }
  });

  qs("#btn-live-tab").addEventListener("click", async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id) return;
    if (!liveRunning) {
      chrome.runtime.sendMessage({ type: "START_TAB_CAPTURE", tabId: tab.id });
      liveRunning = true;
      qs("#btn-live-tab").textContent = "Canlı Sekme Sesini Durdur";
    } else {
      chrome.runtime.sendMessage({ type: "STOP_TAB_CAPTURE" });
      liveRunning = false;
      qs("#btn-live-tab").textContent = "Canlı Sekme Sesi (DRM)";
    }
  });

  qs("#btn-open-panel").addEventListener("click", () => {
    chrome.tabs.create({ url: API_BASE });
  });
});
