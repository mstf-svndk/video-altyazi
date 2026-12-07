const API_BASE = "http://127.0.0.1:8765";
const tabStreams = new Map();
let activeLiveTabId = null;

const MEDIA_EXT_RE = /\.(m3u8|mpd|mp4|m4a|webm)(\?|$)/i;
const RANGE_FRAG_RE = /([?&](range|bytestart|sq)=|\.ts(\?|$)|\.m4s(\?|$)|seg-\d+)/i;

chrome.webRequest.onSendHeaders.addListener(
  (details) => {
    if (details.tabId < 0) return;
    const url = details.url || "";
    if (!url.startsWith("http")) return;
    if (RANGE_FRAG_RE.test(url)) return;

    const isMedia = MEDIA_EXT_RE.test(url) || url.includes("mime=audio") || url.includes("mime=video");
    if (!isMedia) return;

    const list = tabStreams.get(details.tabId) || [];
    if (!list.includes(url)) {
      list.push(url);
      if (list.length > 10) list.shift();
      tabStreams.set(details.tabId, list);
    }
  },
  { urls: ["<all_urls>"] }
);

chrome.tabs.onRemoved.addListener((tabId) => {
  tabStreams.delete(tabId);
  if (activeLiveTabId === tabId) {
    stopOffscreenCapture().catch(() => {});
  }
});

async function apiFetch(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, options);
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }
  if (!res.ok) {
    const msg = (data && (data.detail || data.error)) || `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data;
}

async function getTabCookies(url) {
  try {
    if (!url || !url.startsWith("http")) return [];
    return await chrome.cookies.getAll({ url });
  } catch {
    return [];
  }
}

async function ensureOffscreen() {
  const existing = await chrome.offscreen.hasDocument();
  if (!existing) {
    await chrome.offscreen.createDocument({
      url: "offscreen.html",
      reasons: ["USER_MEDIA", "AUDIO_PLAYBACK"],
      justification: "DRM korumalı videolarda sekme sesini yakalamak ve CSP kısıtlı sayfalarda seslendirme oynatmak için.",
    });
  }
}

async function startOffscreenCapture(tabId) {
  await stopOffscreenCapture();
  await ensureOffscreen();
  const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
  activeLiveTabId = tabId;
  await chrome.runtime.sendMessage({
    target: "offscreen",
    type: "OFFSCREEN_START",
    streamId,
    tabId,
  });
  return { ok: true, tabId };
}

async function stopOffscreenCapture() {
  if (activeLiveTabId !== null) {
    const tid = activeLiveTabId;
    activeLiveTabId = null;
    try {
      await chrome.runtime.sendMessage({ target: "offscreen", type: "OFFSCREEN_STOP" });
    } catch {}
    try {
      await chrome.tabs.sendMessage(tid, { type: "LIVE_MODE_STOPPED" });
    } catch {}
  }
}

chrome.commands.onCommand.addListener(async (command) => {
  if (command !== "toggle-subtitles") return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab && tab.id) {
    chrome.tabs.sendMessage(tab.id, { type: "TOGGLE_SUBTITLES" }).catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.target === "offscreen") return false;

  (async () => {
    if (msg.type === "API_REQUEST") {
      const init = {
        method: msg.method || "GET",
        headers: msg.headers || { "Content-Type": "application/json" },
      };
      if (msg.body !== undefined) {
        init.body = typeof msg.body === "string" ? msg.body : JSON.stringify(msg.body);
      }
      const data = await apiFetch(msg.path, init);
      sendResponse({ ok: true, data });
      return;
    }

    if (msg.type === "START_SESSION") {
      const tabId = sender.tab?.id ?? msg.tabId;
      const pageUrl = msg.payload?.page_url || sender.tab?.url || "";
      const streams = tabId ? (tabStreams.get(tabId) || []) : [];
      const cookies = await getTabCookies(pageUrl);
      const fullPayload = {
        ...msg.payload,
        page_url: pageUrl,
        captured_streams: Array.from(new Set([...(msg.payload?.captured_streams || []), ...streams])),
        cookies,
      };
      const data = await apiFetch("/api/session/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fullPayload),
      });
      sendResponse({ ok: true, data });
      return;
    }

    if (msg.type === "START_TAB_CAPTURE") {
      const res = await startOffscreenCapture(msg.tabId);
      chrome.tabs.sendMessage(msg.tabId, { type: "LIVE_MODE_STARTED" }).catch(() => {});
      sendResponse({ ok: true, data: res });
      return;
    }

    if (msg.type === "STOP_TAB_CAPTURE") {
      await stopOffscreenCapture();
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === "OFFSCREEN_PLAY_AUDIO" || msg.type === "OFFSCREEN_STOP_AUDIO") {
      await ensureOffscreen();
      await chrome.runtime.sendMessage({
        target: "offscreen",
        ...msg,
      });
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === "OFFSCREEN_LIVE_CHUNK") {
      const { audioBase64, mimeType, offsetSeconds, tabId } = msg;
      const bin = Uint8Array.from(atob(audioBase64), (c) => c.charCodeAt(0));
      const blob = new Blob([bin], { type: mimeType || "audio/webm" });
      const fd = new FormData();
      fd.append("audio", blob, "live_chunk.webm");
      fd.append("offset_seconds", String(offsetSeconds || 0));

      const res = await fetch(`${API_BASE}/api/live/chunk`, { method: "POST", body: fd });
      const data = await res.json();
      if (tabId && data.cues && data.cues.length) {
        chrome.tabs.sendMessage(tabId, {
          type: "LIVE_CUES",
          cues: data.cues,
          engine: data.engine_summary || "",
        }).catch(() => {});
      }
      sendResponse({ ok: true });
      return;
    }
  })().catch((err) => {
    sendResponse({ ok: false, error: err.message || String(err) });
  });

  return true;
});
