let mediaStream = null;
let recorder = null;
let audioCtx = null;
let activeTabId = null;
let stopFlag = false;
let chunkTimer = null;

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

function stopCapture() {
  stopFlag = true;
  clearTimeout(chunkTimer);
  chunkTimer = null;
  if (recorder && recorder.state !== "inactive") {
    try { recorder.stop(); } catch {}
  }
  recorder = null;
  if (audioCtx) {
    try { audioCtx.close(); } catch {}
    audioCtx = null;
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((t) => t.stop());
    mediaStream = null;
  }
}

function recordSlice() {
  if (stopFlag || !mediaStream) return;
  const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
    ? "audio/webm;codecs=opus"
    : "audio/webm";
  const parts = [];
  recorder = new MediaRecorder(mediaStream, { mimeType: mime });
  recorder.ondataavailable = (e) => {
    if (e.data && e.data.size > 0) parts.push(e.data);
  };
  recorder.onstop = async () => {
    if (!stopFlag && parts.length) {
      const blob = new Blob(parts, { type: mime });
      const buf = await blob.arrayBuffer();
      const b64 = arrayBufferToBase64(buf);
      chrome.runtime.sendMessage({
        type: "OFFSCREEN_LIVE_CHUNK",
        audioBase64: b64,
        mimeType: mime,
        offsetSeconds: 0,
        tabId: activeTabId,
      }).catch(() => {});
    }
    if (!stopFlag) {
      recordSlice();
    }
  };
  recorder.start();
  chunkTimer = setTimeout(() => {
    if (recorder && recorder.state === "recording") {
      recorder.stop();
    }
  }, 5500);
}

async function startCapture(streamId, tabId) {
  stopCapture();
  stopFlag = false;
  activeTabId = tabId;

  mediaStream = await navigator.mediaDevices.getUserMedia({
    audio: {
      mandatory: {
        chromeMediaSource: "tab",
        chromeMediaSourceId: streamId,
      },
    },
    video: false,
  });

  // Route audio back to speakers so user still hears the video
  audioCtx = new AudioContext();
  const src = audioCtx.createMediaStreamSource(mediaStream);
  src.connect(audioCtx.destination);

  recordSlice();
}

let fallbackAudio = null;

function playBase64Audio(base64, mimeType, rate) {
  stopFallbackAudio();
  const bin = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  const blob = new Blob([bin], { type: mimeType || "audio/mpeg" });
  const url = URL.createObjectURL(blob);
  fallbackAudio = new Audio(url);
  fallbackAudio.playbackRate = rate || 1.0;
  fallbackAudio.preservesPitch = true;
  fallbackAudio.onended = () => {
    URL.revokeObjectURL(url);
  };
  fallbackAudio.play().catch(() => {});
}

function stopFallbackAudio() {
  if (fallbackAudio) {
    try {
      fallbackAudio.pause();
    } catch {}
    fallbackAudio = null;
  }
}

chrome.runtime.onMessage.addListener((msg) => {
  if (!msg || msg.target !== "offscreen") return;
  if (msg.type === "OFFSCREEN_START") {
    startCapture(msg.streamId, msg.tabId).catch(() => {});
  } else if (msg.type === "OFFSCREEN_STOP") {
    stopCapture();
  } else if (msg.type === "OFFSCREEN_PLAY_AUDIO") {
    playBase64Audio(msg.base64, msg.mimeType, msg.rate);
  } else if (msg.type === "OFFSCREEN_STOP_AUDIO") {
    stopFallbackAudio();
  }
});
