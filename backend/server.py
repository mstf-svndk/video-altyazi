"""FastAPI local server for Video Altyazi Studyosu."""

from __future__ import annotations

import asyncio
import base64
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import (
    BASE_DIR,
    AppSettings,
    SettingsUpdate,
    load_settings,
    public_settings_dict,
    resolve_api_key,
    update_settings,
)
from .cues import normalize_segments_into_cues
from .pipeline import SESSION_MANAGER
from .stt import WHISPER_MANAGER, transcribe_chunk
from .translator import translate_cues_batch
from .tts import EMA_WORKER_CLIENT, detect_ema_availability, get_tts_mp3_path, synthesize_cues_tts

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Video Altyazı Stüdyosu", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SessionStartRequest(BaseModel):
    page_url: str
    video_src: Optional[str] = None
    captured_streams: List[str] = Field(default_factory=list)
    subtitle_tracks: List[Dict[str, Any]] = Field(default_factory=list)
    cookies: List[Dict[str, Any]] = Field(default_factory=list)
    title: Optional[str] = None
    duration: Optional[float] = None
    current_time: float = 0.0
    force_refresh: bool = False


class SeekRequest(BaseModel):
    target_time: float = Field(ge=0.0)


class TestConnectionRequest(BaseModel):
    provider: Optional[str] = None


@app.get("/api/health")
async def get_health() -> dict[str, object]:
    settings = load_settings()
    whisper_status = WHISPER_MANAGER.get_status()
    return {
        "ok": True,
        "version": "1.0.0",
        "mode": settings.mode,
        "whisper": whisper_status,
        "has_gemini_key": bool(resolve_api_key(settings, "gemini")),
        "has_groq_key": bool(resolve_api_key(settings, "groq")),
        "has_openai_key": bool(resolve_api_key(settings, "openai")),
        "has_openrouter_key": bool(resolve_api_key(settings, "openrouter")),
        "ema": detect_ema_availability(settings),
        "extension_dir": str((BASE_DIR / "extension").resolve()),
    }


@app.on_event("shutdown")
def _on_shutdown() -> None:
    EMA_WORKER_CLIENT.shutdown()


@app.get("/api/settings")
async def get_settings() -> dict[str, object]:
    return public_settings_dict(load_settings())


@app.post("/api/settings")
async def post_settings(patch: SettingsUpdate) -> dict[str, object]:
    updated = update_settings(patch)
    return public_settings_dict(updated)


@app.post("/api/test-connection")
async def test_connection(req: TestConnectionRequest) -> dict[str, object]:
    settings = load_settings()
    provider = req.provider or ("ollama" if settings.mode == "local" else settings.translation_provider)

    if provider == "gemini":
        key = resolve_api_key(settings, "gemini")
        if not key:
            return {"ok": False, "provider": "gemini", "message": "Gemini API anahtarı bulunamadı."}
        try:
            def _ping() -> str:
                from google import genai

                client = genai.Client(api_key=key)
                res = client.interactions.create(
                    model=settings.gemini_model or "gemini-3.5-flash-lite",
                    input="Reply with OK.",
                    store=False,
                )
                return (res.output_text or "").strip()

            out = await asyncio.to_thread(_ping)
            return {"ok": True, "provider": "gemini", "message": f"Bağlantı başarılı ({settings.gemini_model}): {out[:40]}"}
        except Exception as exc:
            return {"ok": False, "provider": "gemini", "message": f"Gemini hatası: {exc}"}

    if provider in ("groq", "openai"):
        key = resolve_api_key(settings, provider)
        if not key:
            return {"ok": False, "provider": provider, "message": f"{provider.upper()} API anahtarı bulunamadı."}
        url = (
            "https://api.groq.com/openai/v1/models"
            if provider == "groq"
            else "https://api.openai.com/v1/models"
        )
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers={"Authorization": f"Bearer {key}"})
                resp.raise_for_status()
            return {"ok": True, "provider": provider, "message": f"{provider.upper()} bağlantısı doğrulandı."}
        except Exception as exc:
            return {"ok": False, "provider": provider, "message": f"Bağlantı hatası: {exc}"}

    if provider == "ollama":
        url = (settings.ollama_url or "http://127.0.0.1:11434/v1").rstrip("/")
        tags_url = url[:-3] + "/api/tags" if url.endswith("/v1") else url + "/api/tags"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(tags_url)
                resp.raise_for_status()
                models = [m.get("name") for m in resp.json().get("models", [])]
            return {
                "ok": True,
                "provider": "ollama",
                "message": f"Ollama çalışıyor. Modeller: {', '.join(models[:5]) or 'yüklü model yok'}",
            }
        except Exception as exc:
            return {"ok": False, "provider": "ollama", "message": f"Ollama erişilemedi: {exc}"}

    return {"ok": False, "provider": provider, "message": "Bilinmeyen sağlayıcı."}


@app.post("/api/session/start")
async def start_session(req: SessionStartRequest) -> dict[str, object]:
    settings = load_settings()
    sess = await SESSION_MANAGER.start_session(
        page_url=req.page_url,
        settings=settings,
        video_src=req.video_src,
        captured_streams=req.captured_streams,
        subtitle_tracks=req.subtitle_tracks,
        cookies=req.cookies,
        title=req.title,
        duration=req.duration,
        current_time=req.current_time,
        force_refresh=req.force_refresh,
    )
    data = sess.to_status_dict(since_id=0)
    data["font_size"] = settings.font_size
    data["subtitle_bottom_pct"] = settings.subtitle_bottom_pct
    return data


@app.get("/api/session/{session_id}")
async def get_session(session_id: str, since: int = 0) -> dict[str, object]:
    sess = SESSION_MANAGER.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Oturum bulunamadı.")
    cur_settings = load_settings()
    data = sess.to_status_dict(since_id=since)
    data["font_size"] = cur_settings.font_size
    data["subtitle_bottom_pct"] = cur_settings.subtitle_bottom_pct
    return data


@app.post("/api/session/{session_id}/seek")
async def seek_session(session_id: str, req: SeekRequest) -> dict[str, object]:
    sess = SESSION_MANAGER.request_seek(session_id, req.target_time)
    if not sess:
        raise HTTPException(status_code=404, detail="Oturum bulunamadı.")
    return {"ok": True, "target_time": req.target_time}


@app.post("/api/session/{session_id}/stop")
async def stop_session(session_id: str) -> dict[str, object]:
    ok = SESSION_MANAGER.stop_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Oturum bulunamadı.")
    return {"ok": True}


@app.post("/api/live/chunk")
async def live_audio_chunk(
    audio: UploadFile = File(...),
    offset_seconds: float = Form(0.0),
) -> dict[str, object]:
    """Stateless 6-second live audio chunk endpoint for DRM/tabCapture fallback."""
    settings = load_settings()
    raw = await audio.read()
    if len(raw) < 400:
        return {"cues": [], "detected_language": ""}

    suffix = Path(audio.filename or "chunk.webm").suffix or ".webm"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(raw)
        tmp_path = Path(tmp.name)

    try:
        stt_res = await transcribe_chunk(tmp_path, settings, time_offset=offset_seconds)
        cues = normalize_segments_into_cues(stt_res.segments, start_id=1)
        if cues:
            await translate_cues_batch(
                cues,
                settings,
                detected_source_lang=stt_res.detected_language,
            )
            if settings.tts_mode != "off":
                await synthesize_cues_tts(cues, settings)
        return {
            "detected_language": stt_res.detected_language,
            "engine_summary": stt_res.engine_label,
            "tts_mode": settings.tts_mode,
            "duck_volume": settings.duck_volume,
            "cues": [
                {
                    "id": c.id,
                    "start": c.start,
                    "end": c.end,
                    "original": c.original,
                    "translated": c.translated,
                    "audio_id": c.audio_id,
                    "audio_url": f"/api/tts/{c.audio_id}.mp3" if c.audio_id else None,
                    "audio_duration": round(c.audio_duration, 3),
                }
                for c in cues
            ],
        }
    finally:
        tmp_path.unlink(missing_ok=True)


@app.get("/api/tts/{audio_id}.mp3")
async def get_tts_mp3(audio_id: str) -> FileResponse:
    mp3_path = get_tts_mp3_path(audio_id)
    if not mp3_path.is_file():
        raise HTTPException(status_code=404, detail="Ses dosyası bulunamadı.")
    return FileResponse(
        mp3_path,
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=86400, immutable"},
    )


@app.get("/api/tts/{audio_id}.b64")
async def get_tts_b64(audio_id: str) -> dict[str, str]:
    mp3_path = get_tts_mp3_path(audio_id)
    if not mp3_path.is_file():
        raise HTTPException(status_code=404, detail="Ses dosyası bulunamadı.")
    b64 = base64.b64encode(mp3_path.read_bytes()).decode("ascii")
    return {"audio_id": audio_id, "mime_type": "audio/mpeg", "base64": b64}


@app.get("/api/cache")
async def list_cache() -> dict[str, object]:
    return {"items": SESSION_MANAGER.list_cache()}


@app.delete("/api/cache")
async def clear_all_cache() -> dict[str, object]:
    count = SESSION_MANAGER.delete_cache(None)
    return {"ok": True, "removed": count}


@app.delete("/api/cache/{cache_key}")
async def delete_cache_item(cache_key: str) -> dict[str, object]:
    count = SESSION_MANAGER.delete_cache(cache_key)
    return {"ok": True, "removed": count}


@app.post("/api/upload-local-test")
async def upload_local_video(file: UploadFile = File(...)) -> dict[str, object]:
    """Save a user-chosen local video to temporary static test slot and return its local URL."""
    uploads_dir = STATIC_DIR / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "video.mp4").name
    target = uploads_dir / safe_name
    target.write_bytes(await file.read())
    return {
        "ok": True,
        "url": f"http://127.0.0.1:8765/static/uploads/{safe_name}",
        "title": safe_name,
    }


@app.get("/")
async def index_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
