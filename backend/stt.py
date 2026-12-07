"""Speech-to-Text engines: Local faster-whisper (CUDA/CPU) and Cloud APIs (Gemini 3.5 Transcribe, Groq, OpenAI)."""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from .config import AppSettings, resolve_api_key
from .cuda_setup import detect_cuda_status, register_cuda_dlls
from .cues import RawSegment


@dataclass
class TranscriptionResult:
    """Normalized STT output for one audio chunk."""

    segments: List[RawSegment]
    detected_language: str
    engine_label: str


class LocalFasterWhisperManager:
    """Thread-safe lazy loader and transcriber for faster-whisper with automatic CPU fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._model = None
        self._loaded_key: Optional[Tuple[str, str]] = None
        self._active_device: str = "unloaded"
        self._last_fallback_reason: str = ""

    def get_status(self) -> dict[str, object]:
        cuda_info = detect_cuda_status()
        return {
            "active_device": self._active_device,
            "loaded_model": self._loaded_key[0] if self._loaded_key else None,
            "fallback_reason": self._last_fallback_reason,
            **cuda_info,
        }

    def _ensure_model(self, model_size: str, preferred_device: str):
        register_cuda_dlls()
        from faster_whisper import WhisperModel

        want_cuda = preferred_device in ("auto", "cuda")
        if want_cuda:
            cuda_info = detect_cuda_status()
            if not cuda_info.get("cuda_available"):
                want_cuda = False

        target_device = "cuda" if want_cuda else "cpu"
        with self._lock:
            if self._model is not None and self._loaded_key == (model_size, self._active_device):
                if target_device == self._active_device or preferred_device == "auto":
                    return self._model

            if target_device == "cuda":
                for compute_type in ("int8_float16", "float16"):
                    try:
                        model = WhisperModel(model_size, device="cuda", compute_type=compute_type)
                        self._model = model
                        self._loaded_key = (model_size, "cuda")
                        self._active_device = f"cuda ({compute_type})"
                        self._last_fallback_reason = ""
                        return model
                    except Exception as exc:
                        self._last_fallback_reason = f"CUDA {compute_type} başarısız: {exc}"

            # CPU fallback (or explicit CPU choice)
            model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=4)
            self._model = model
            self._loaded_key = (model_size, "cpu")
            self._active_device = "cpu (int8)"
            return model

    def transcribe_sync(
        self,
        audio_path: Path,
        model_size: str,
        preferred_device: str,
        source_lang: str,
        time_offset: float,
    ) -> TranscriptionResult:
        model = self._ensure_model(model_size, preferred_device)
        lang_arg = None if source_lang in ("", "auto") else source_lang

        try:
            segments_iter, info = model.transcribe(
                str(audio_path),
                language=lang_arg,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400},
                word_timestamps=True,
            )
            seg_list = list(segments_iter)
        except Exception as exc:
            # If CUDA runtime fails mid-inference (e.g., missing cuBLAS/cuDNN or OOM), fall back to CPU
            if "cuda" in self._active_device.lower():
                self._last_fallback_reason = f"CUDA çıkarım hatası, CPU'ya geçildi: {exc}"
                with self._lock:
                    from faster_whisper import WhisperModel

                    model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=4)
                    self._model = model
                    self._loaded_key = (model_size, "cpu")
                    self._active_device = "cpu (int8)"
                segments_iter, info = model.transcribe(
                    str(audio_path),
                    language=lang_arg,
                    vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 400},
                    word_timestamps=True,
                )
                seg_list = list(segments_iter)
            else:
                raise

        out_segments: List[RawSegment] = []
        for s in seg_list:
            words = getattr(s, "words", None)
            if words:
                for w in words:
                    wt = (w.word or "").strip()
                    if wt:
                        out_segments.append(
                            RawSegment(
                                start=time_offset + float(w.start),
                                end=time_offset + float(w.end),
                                text=wt,
                                is_word=True,
                            )
                        )
            else:
                txt = (s.text or "").strip()
                if txt:
                    out_segments.append(
                        RawSegment(
                            start=time_offset + float(s.start),
                            end=time_offset + float(s.end),
                            text=txt,
                            is_word=False,
                        )
                    )

        detected = getattr(info, "language", None) or (lang_arg or "en")
        return TranscriptionResult(
            segments=out_segments,
            detected_language=str(detected),
            engine_label=f"faster-whisper:{model_size}@{self._active_device}",
        )


WHISPER_MANAGER = LocalFasterWhisperManager()


def _parse_offset_seconds(val: Optional[str]) -> float:
    if not val:
        return 0.0
    s = str(val).strip()
    if s.endswith("s"):
        s = s[:-1]
    try:
        return float(s)
    except ValueError:
        return 0.0


def _guess_audio_mime(audio_path: Path) -> str:
    ext = audio_path.suffix.lower()
    if ext == ".mp3":
        return "audio/mp3"
    if ext == ".wav":
        return "audio/wav"
    if ext == ".webm":
        return "audio/webm"
    if ext == ".ogg":
        return "audio/ogg"
    if ext == ".m4a":
        return "audio/m4a"
    guessed, _ = mimetypes.guess_type(str(audio_path))
    return guessed or "audio/mp3"


def _transcribe_gemini_sync(
    audio_path: Path,
    api_key: str,
    source_lang: str,
    time_offset: float,
) -> TranscriptionResult:
    from google import genai

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    mode_cfg: dict[str, object] = {
        "type": "verbatim",
        "timestamp_granularities": ["word"],
    }
    tx_cfg: dict[str, object] = {"mode": mode_cfg}
    if source_lang and source_lang != "auto":
        # BCP-47 hint improves accuracy when known
        bcp = {"en": "en-US", "tr": "tr-TR", "de": "de-DE", "fr": "fr-FR", "es": "es-ES"}.get(
            source_lang, source_lang
        )
        tx_cfg["language_codes"] = [bcp]

    mime_type = _guess_audio_mime(audio_path)
    raw_bytes = audio_path.read_bytes()
    uploaded_file = None

    try:
        if len(raw_bytes) <= 15 * 1024 * 1024:
            audio_input = [
                {
                    "type": "audio",
                    "data": base64.b64encode(raw_bytes).decode("utf-8"),
                    "mime_type": mime_type,
                }
            ]
        else:
            uploaded_file = client.files.upload(file=str(audio_path))
            audio_input = [uploaded_file]

        response = client.interactions.create(
            model="gemini-3.5-transcribe",
            input=audio_input,
            store=False,
            generation_config={"transcription_config": tx_cfg},
        )
    finally:
        if uploaded_file is not None:
            try:
                client.files.delete(name=uploaded_file.name)
            except Exception:
                pass

    words: List[RawSegment] = []
    full_texts: List[str] = []
    for step in getattr(response, "steps", []) or []:
        if getattr(step, "type", None) != "model_output":
            continue
        for part in getattr(step, "content", []) or []:
            if getattr(part, "type", None) != "text":
                continue
            if getattr(part, "text", None):
                full_texts.append(part.text)
            for ann in getattr(part, "annotations", None) or []:
                if getattr(ann, "type", None) == "word_info":
                    wtxt = (getattr(ann, "text", None) or "").strip()
                    if not wtxt:
                        continue
                    s_off = _parse_offset_seconds(getattr(ann, "start_offset", None))
                    e_off = _parse_offset_seconds(getattr(ann, "end_offset", None))
                    if e_off <= s_off:
                        e_off = s_off + 0.25
                    words.append(
                        RawSegment(
                            start=time_offset + s_off,
                            end=time_offset + e_off,
                            text=wtxt,
                            is_word=True,
                        )
                    )

    if not words:
        fallback_text = (getattr(response, "output_text", None) or " ".join(full_texts)).strip()
        if fallback_text:
            words.append(
                RawSegment(
                    start=time_offset,
                    end=time_offset + 5.0,
                    text=fallback_text,
                    is_word=False,
                )
            )

    return TranscriptionResult(
        segments=words,
        detected_language=source_lang if source_lang != "auto" else "auto",
        engine_label="gemini-3.5-transcribe",
    )


async def _transcribe_openai_compatible(
    audio_path: Path,
    provider: str,
    api_key: str,
    source_lang: str,
    time_offset: float,
) -> TranscriptionResult:
    if provider == "groq":
        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        model = "whisper-large-v3-turbo"
    else:
        url = "https://api.openai.com/v1/audio/transcriptions"
        model = "whisper-1"

    data = {
        "model": model,
        "response_format": "verbose_json",
    }
    if source_lang and source_lang != "auto":
        data["language"] = source_lang

    mime_type = _guess_audio_mime(audio_path)
    async with httpx.AsyncClient(timeout=90.0) as client:
        with audio_path.open("rb") as f:
            files = {"file": (audio_path.name, f, mime_type)}
            headers = {"Authorization": f"Bearer {api_key}"}
            resp = await client.post(url, headers=headers, data=data, files=files)
            resp.raise_for_status()
            payload = resp.json()

    segments: List[RawSegment] = []
    for seg in payload.get("segments") or []:
        txt = (seg.get("text") or "").strip()
        if txt:
            segments.append(
                RawSegment(
                    start=time_offset + float(seg.get("start", 0.0)),
                    end=time_offset + float(seg.get("end", 0.0)),
                    text=txt,
                    is_word=False,
                )
            )

    if not segments and payload.get("text"):
        segments.append(
            RawSegment(
                start=time_offset,
                end=time_offset + 5.0,
                text=str(payload["text"]).strip(),
                is_word=False,
            )
        )

    detected = str(payload.get("language") or (source_lang if source_lang != "auto" else "auto"))
    return TranscriptionResult(
        segments=segments,
        detected_language=detected,
        engine_label=f"{provider}:{model}",
    )


async def transcribe_chunk(
    audio_path: Path,
    settings: AppSettings,
    time_offset: float = 0.0,
) -> TranscriptionResult:
    """Run speech-to-text according to the configured mode (hybrid/local/cloud)."""
    if settings.mode in ("hybrid", "local"):
        return await asyncio.to_thread(
            WHISPER_MANAGER.transcribe_sync,
            audio_path,
            settings.local_whisper_model,
            settings.local_device,
            settings.source_lang,
            time_offset,
        )

    provider = settings.cloud_stt_provider
    api_key = resolve_api_key(settings, provider)
    if not api_key:
        raise RuntimeError(
            f"Tam API modu için '{provider}' API anahtarı bulunamadı. Ayarlar panelinden girin."
        )

    if provider == "gemini":
        return await asyncio.to_thread(
            _transcribe_gemini_sync,
            audio_path,
            api_key,
            settings.source_lang,
            time_offset,
        )

    return await _transcribe_openai_compatible(
        audio_path=audio_path,
        provider=provider,
        api_key=api_key,
        source_lang=settings.source_lang,
        time_offset=time_offset,
    )
