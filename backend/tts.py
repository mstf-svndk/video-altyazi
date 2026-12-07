"""Synchronized Turkish voiceover TTS synthesis (Free edge-tts + Gemini/OpenRouter API TTS)."""

from __future__ import annotations

import asyncio
import atexit
import base64
import hashlib
import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from .config import CACHE_DIR, AppSettings, resolve_api_key, resolve_ema_python
from .cues import Cue

TTS_CACHE_DIR = CACHE_DIR / "tts"
TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
_SUBPROC_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _select_free_voice(settings: AppSettings) -> str:
    if (settings.tts_free_voice or "").strip() == "ema:local":
        return "ema:local"
    lang = (settings.target_lang or "tr").lower()
    if lang == "tr":
        return settings.tts_free_voice or "tr-TR-AhmetNeural"
    if lang == "en":
        return "en-US-AndrewNeural"
    if lang == "de":
        return "de-DE-ConradNeural"
    return settings.tts_free_voice or "tr-TR-AhmetNeural"


def detect_ema_availability(settings: AppSettings) -> dict[str, object]:
    """Check whether local EMA Lightning Python environment is configured or installed."""
    cfg_py = resolve_ema_python(settings)
    if cfg_py:
        exists = Path(cfg_py).is_file()
        return {"available": exists, "source": "configured" if exists else "invalid_path"}
    has_current = importlib.util.find_spec("ema_lightning") is not None
    return {"available": has_current, "source": "current_env" if has_current else "none"}


class EmaWorkerClient:
    """Persistent subprocess client for local EMA Lightning TTS."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._python_exe: str = ""
        atexit.register(self.shutdown)

    def shutdown(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _resolve_python_and_hf(self, settings: AppSettings) -> tuple[str, str]:
        cfg_py = resolve_ema_python(settings)
        if cfg_py:
            py_path = Path(cfg_py)
            if not py_path.is_file():
                raise RuntimeError(
                    f"Belirtilen EMA Python dosyası bulunamadı: {cfg_py}. Ayarlardan kontrol edin."
                )
            python_exe = str(py_path)
            # Check <root>/cache/huggingface if inside <root>/.venv/Scripts/python.exe
            hf_home = ""
            for parent in py_path.parents:
                cand = parent / "cache" / "huggingface"
                if cand.is_dir():
                    hf_home = str(cand)
                    break
            return python_exe, hf_home

        if importlib.util.find_spec("ema_lightning") is None:
            raise RuntimeError(
                "EMA Lightning bu Python ortamında kurulu değil. Gelişmiş Ayarlardan EMA Python yolunu girin "
                "veya seslendirmen olarak Ahmet/Emel (edge-tts) seçin."
            )
        return sys.executable, ""

    def _ensure_proc_sync(self, python_exe: str, hf_home: str) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None and self._python_exe == python_exe:
            return self._proc
        self.shutdown()
        worker_script = Path(__file__).resolve().parent / "ema_worker.py"
        cmd = [python_exe, str(worker_script)]
        if hf_home:
            cmd.extend(["--hf-home", hf_home])

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=_SUBPROC_FLAGS,
        )
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        if not ready_line:
            err_tail = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"EMA TTS işçisi başlatılamadı: {err_tail[:300]}")
        self._proc = proc
        self._python_exe = python_exe
        return proc

    def _synthesize_sync(self, text: str, out_wav: Path, python_exe: str, hf_home: str) -> None:
        proc = self._ensure_proc_sync(python_exe, hf_home)
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps({"text": text, "output": str(out_wav), "speed": 1.0}, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        resp_line = proc.stdout.readline().strip()
        if not resp_line:
            self.shutdown()
            raise RuntimeError("EMA TTS işçisinden yanıt alınamadı.")
        resp = json.loads(resp_line)
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error") or "EMA TTS ses üretemedi.")

    async def synthesize_to_mp3(self, text: str, settings: AppSettings, out_mp3: Path) -> float:
        async with self._lock:
            python_exe, hf_home = self._resolve_python_and_hf(settings)
            with tempfile.TemporaryDirectory() as tmpdir:
                wav_path = Path(tmpdir) / "ema_out.wav"
                await asyncio.to_thread(self._synthesize_sync, text, wav_path, python_exe, hf_home)
                return await asyncio.to_thread(_finalize_tts_audio_sync, wav_path, out_mp3)


EMA_WORKER_CLIENT = EmaWorkerClient()


def _make_audio_id(provider_tag: str, voice: str, text: str) -> str:
    raw = f"v1|{provider_tag}|{voice}|{text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def get_tts_mp3_path(audio_id: str) -> Path:
    safe = "".join(ch for ch in audio_id if ch.isalnum() or ch in ("_", "-"))
    return TTS_CACHE_DIR / f"{safe}.mp3"


def _probe_duration_sync(path: Path) -> float:
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            creationflags=_SUBPROC_FLAGS,
        )
        val = (res.stdout or "").strip()
        if val and val != "N/A":
            return max(0.0, float(val))
    except Exception:
        pass
    return 0.0


def _finalize_tts_audio_sync(raw_input_path: Path, out_mp3_path: Path) -> float:
    """Trim leading/trailing silence and encode clean 24 kHz mono 128 kbps MP3."""
    out_mp3_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_mp3_path.with_suffix(".tmp.mp3")

    cmd_trim = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-i",
        str(raw_input_path),
        "-af",
        (
            "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-42dB,"
            "areverse,"
            "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-42dB,"
            "areverse"
        ),
        "-ac",
        "1",
        "-ar",
        "24000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        str(tmp_out),
    ]
    proc = subprocess.run(
        cmd_trim,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
        creationflags=_SUBPROC_FLAGS,
    )
    dur = _probe_duration_sync(tmp_out) if proc.returncode == 0 and tmp_out.is_file() else 0.0

    if dur < 0.15:
        cmd_plain = [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-i",
            str(raw_input_path),
            "-ac",
            "1",
            "-ar",
            "24000",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(tmp_out),
        ]
        proc2 = subprocess.run(
            cmd_plain,
            capture_output=True,
            text=True,
            timeout=45,
            check=True,
            creationflags=_SUBPROC_FLAGS,
        )
        _ = proc2
        dur = _probe_duration_sync(tmp_out)

    tmp_out.replace(out_mp3_path)
    return round(max(0.2, dur), 3)


def _wrap_pcm_as_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    """Wrap raw 16-bit mono PCM in a valid RIFF WAVE header with explicit chunk IDs."""
    byte_rate = sample_rate * 2
    fmt_chunk = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, byte_rate, 2, 16)
    data_chunk = b"data" + struct.pack("<I", len(pcm_bytes)) + pcm_bytes
    body = fmt_chunk + data_chunk
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WAVE" + body


async def _synth_edge_tts(text: str, voice: str, out_mp3: Path) -> float:
    import edge_tts

    with tempfile.TemporaryDirectory() as tmpdir:
        raw_mp3 = Path(tmpdir) / "raw.mp3"
        await edge_tts.Communicate(text, voice).save(str(raw_mp3))
        return await asyncio.to_thread(_finalize_tts_audio_sync, raw_mp3, out_mp3)


def _synth_gemini_tts_sync(text: str, voice: str, api_key: str, out_mp3: Path) -> float:
    from google import genai

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    interaction = client.interactions.create(
        model="gemini-3.8-flash-lite-tts",
        input=[
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": text,
                        "annotations": [
                            {
                                "type": "speech_metadata",
                                "style": "natural, clear documentary voiceover",
                            }
                        ],
                    }
                ],
            }
        ],
        store=False,
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": voice}]},
    )

    audio_obj = getattr(interaction, "output_audio", None)
    if not audio_obj or not getattr(audio_obj, "data", None):
        raise RuntimeError("Gemini TTS boş ses yanıtı döndürdü.")

    raw_bytes = base64.b64decode(audio_obj.data)
    with tempfile.TemporaryDirectory() as tmpdir:
        raw_path = Path(tmpdir) / "gemini_out.wav"
        if raw_bytes[:4] == b"RIFF":
            raw_path.write_bytes(raw_bytes)
        else:
            raw_path.write_bytes(_wrap_pcm_as_wav(raw_bytes, sample_rate=24000))
        return _finalize_tts_audio_sync(raw_path, out_mp3)


async def _synth_openrouter_tts(text: str, voice: str, api_key: str, out_mp3: Path) -> float:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "google/gemini-3.8-flash-lite-tts",
        "input": text,
        "voice": voice,
        "response_format": "pcm",
        "instructions": "natural, clear documentary voiceover",
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post("https://openrouter.ai/api/v1/audio/speech", headers=headers, json=payload)
        resp.raise_for_status()
        ctype = resp.headers.get("content-type", "")
        if "application/json" in ctype:
            obj = resp.json()
            b64 = obj.get("data") or obj.get("b64_json") or ""
            if not b64:
                raise RuntimeError("OpenRouter TTS JSON yanıtında ses verisi yok.")
            pcm = base64.b64decode(b64)
        else:
            pcm = resp.content

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "or_out.wav"
        if pcm[:4] == b"RIFF":
            wav_path.write_bytes(pcm)
        else:
            wav_path.write_bytes(_wrap_pcm_as_wav(pcm, sample_rate=24000))
        return await asyncio.to_thread(_finalize_tts_audio_sync, wav_path, out_mp3)


async def synthesize_single_text(
    text: str,
    settings: AppSettings,
) -> Optional[Tuple[str, float]]:
    """Synthesize a single subtitle string and return (audio_id, duration_seconds)."""
    clean_text = (text or "").strip()
    if not clean_text or settings.tts_mode == "off":
        return None

    if settings.tts_mode == "free":
        voice = _select_free_voice(settings)
        provider_tag = "ema" if voice == "ema:local" else "edge"
    else:
        provider_tag = settings.tts_api_provider or "gemini"
        voice = settings.tts_api_voice or "Charon"

    audio_id = _make_audio_id(provider_tag, voice, clean_text)
    mp3_path = get_tts_mp3_path(audio_id)
    meta_path = mp3_path.with_suffix(".json")

    if mp3_path.is_file() and meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            dur = float(meta.get("duration") or 0.0)
            if dur > 0.0:
                return audio_id, dur
        except Exception:
            pass

    if settings.tts_mode == "free":
        if voice == "ema:local":
            dur = await EMA_WORKER_CLIENT.synthesize_to_mp3(clean_text, settings, mp3_path)
        else:
            dur = await _synth_edge_tts(clean_text, voice, mp3_path)
    elif provider_tag == "openrouter":
        or_key = resolve_api_key(settings, "openrouter")
        if not or_key:
            raise RuntimeError("OpenRouter TTS için API anahtarı bulunamadı.")
        dur = await _synth_openrouter_tts(clean_text, voice, or_key, mp3_path)
    else:
        gem_key = resolve_api_key(settings, "gemini")
        if not gem_key:
            raise RuntimeError("Gemini TTS için API anahtarı bulunamadı.")
        try:
            dur = await asyncio.to_thread(_synth_gemini_tts_sync, clean_text, voice, gem_key, mp3_path)
        except Exception as exc:
            # Automatic fallback to OpenRouter when Gemini returns 402/billing error and key exists
            or_key = resolve_api_key(settings, "openrouter")
            if or_key and ("402" in str(exc) or "billing" in str(exc).lower()):
                dur = await _synth_openrouter_tts(clean_text, voice, or_key, mp3_path)
            else:
                raise

    meta_path.write_text(json.dumps({"duration": dur}), encoding="utf-8")
    return audio_id, dur


async def synthesize_cues_tts(
    cues: List[Cue],
    settings: AppSettings,
    concurrency: int = 4,
) -> None:
    """Synthesize MP3 audio for all cues concurrently when dubbing is enabled."""
    if not cues or settings.tts_mode == "off":
        return

    effective_conc = 1 if (settings.tts_mode == "free" and settings.tts_free_voice == "ema:local") else max(1, concurrency)
    sem = asyncio.Semaphore(effective_conc)

    async def _one(cue: Cue) -> None:
        txt = (cue.translated or cue.original or "").strip()
        if not txt:
            return
        async with sem:
            res = await synthesize_single_text(txt, settings)
            if res is not None:
                cue.audio_id, cue.audio_duration = res

    await asyncio.gather(*[_one(c) for c in cues])
