const API_BASE = "http://127.0.0.1:8765";
const qs = (s) => document.querySelector(s);

let liveRunning = false;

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
    qs("#pop-free-voice").value = s.tts_free_voice || "tr-TR-AhmetNeural";
    qs("#pop-api-provider").value = s.tts_api_provider || "gemini";
    qs("#pop-api-voice").value = s.tts_api_voice || "Charon";
  } catch {
    qs("#pop-health").textContent = "Sunucu kapalı";
    qs("#pop-health").style.color = "#b91c1c";
    qs("#pop-msg").textContent = "Baslat.cmd çalıştırın";
  }
}

async function savePatch(patch) {
  try {
    await fetch(`${API_BASE}/api/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    qs("#pop-msg").textContent = "Kaydedildi";
    setTimeout(() => { qs("#pop-msg").textContent = ""; }, 1800);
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
