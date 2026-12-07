"""Configuration management for Video Altyazi Studyosu."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"
CACHE_DIR = BASE_DIR / ".cache"

ModeType = Literal["hybrid", "cloud", "local"]
CloudSttProvider = Literal["gemini", "groq", "openai"]
TranslationProvider = Literal["gemini", "groq", "openai", "ollama"]
FontSizeType = Literal["small", "medium", "large", "xlarge", "xxlarge"]
TtsModeType = Literal["off", "free", "api"]
TtsApiProvider = Literal["gemini", "openrouter"]


class AppSettings(BaseModel):
    """Persisted user settings."""

    mode: ModeType = "hybrid"
    local_whisper_model: str = "base"
    local_device: Literal["auto", "cuda", "cpu"] = "auto"

    cloud_stt_provider: CloudSttProvider = "gemini"
    translation_provider: TranslationProvider = "gemini"
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_model: str = "llama-3.3-70b-versatile"
    openai_model: str = "gpt-4o-mini"

    ollama_url: str = "http://127.0.0.1:11434/v1"
    ollama_model: str = "qwen2.5:3b"

    source_lang: str = "auto"
    target_lang: str = "tr"
    bilingual: bool = False
    prebuffer_seconds: int = Field(default=60, ge=15, le=180)
    prefer_existing_subtitles: bool = True
    use_auto_captions: bool = False
    pause_while_buffering: bool = True
    font_size: FontSizeType = "medium"
    subtitle_bottom_pct: int = Field(default=10, ge=4, le=85)

    tts_mode: TtsModeType = "off"
    tts_free_voice: str = "tr-TR-AhmetNeural"
    tts_api_provider: TtsApiProvider = "gemini"
    tts_api_voice: str = "Charon"
    duck_volume: float = Field(default=0.15, ge=0.0, le=0.8)
    ema_python_path: str = ""

    gemini_api_key: str = ""
    groq_api_key: str = ""
    openai_api_key: str = ""
    openrouter_api_key: str = ""


class SettingsUpdate(BaseModel):
    """Partial update payload for settings."""

    mode: Optional[ModeType] = None
    local_whisper_model: Optional[str] = None
    local_device: Optional[Literal["auto", "cuda", "cpu"]] = None

    cloud_stt_provider: Optional[CloudSttProvider] = None
    translation_provider: Optional[TranslationProvider] = None
    gemini_model: Optional[str] = None
    groq_model: Optional[str] = None
    openai_model: Optional[str] = None

    ollama_url: Optional[str] = None
    ollama_model: Optional[str] = None

    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    bilingual: Optional[bool] = None
    prebuffer_seconds: Optional[int] = Field(default=None, ge=15, le=180)
    prefer_existing_subtitles: Optional[bool] = None
    use_auto_captions: Optional[bool] = None
    pause_while_buffering: Optional[bool] = None
    font_size: Optional[FontSizeType] = None
    subtitle_bottom_pct: Optional[int] = Field(default=None, ge=4, le=85)

    tts_mode: Optional[TtsModeType] = None
    tts_free_voice: Optional[str] = None
    tts_api_provider: Optional[TtsApiProvider] = None
    tts_api_voice: Optional[str] = None
    duck_volume: Optional[float] = Field(default=None, ge=0.0, le=0.8)
    ema_python_path: Optional[str] = None

    gemini_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None
    openrouter_api_key: Optional[str] = None


def load_settings() -> AppSettings:
    """Load settings from config.json, falling back to defaults."""
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return AppSettings.model_validate(raw)
        except Exception:
            pass
    return AppSettings()


def save_settings(settings: AppSettings) -> AppSettings:
    """Persist settings to config.json."""
    CONFIG_PATH.write_text(
        json.dumps(settings.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return settings


def update_settings(patch: SettingsUpdate) -> AppSettings:
    """Apply non-null fields from patch and save."""
    current = load_settings()
    data = current.model_dump()
    patch_dict = patch.model_dump(exclude_unset=True)
    for k, v in patch_dict.items():
        if v is None:
            continue
        # Keep stored secret if UI sends masked placeholder
        if k.endswith("_api_key") and isinstance(v, str) and "***" in v:
            continue
        data[k] = v
    updated = AppSettings.model_validate(data)
    return save_settings(updated)


def resolve_api_key(settings: AppSettings, provider: str) -> str:
    """Resolve API key from config first, then environment variables."""
    if provider == "gemini":
        return (
            settings.gemini_api_key.strip()
            or os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip()
        )
    if provider == "groq":
        return settings.groq_api_key.strip() or os.environ.get("GROQ_API_KEY", "").strip()
    if provider == "openai":
        return settings.openai_api_key.strip() or os.environ.get("OPENAI_API_KEY", "").strip()
    if provider == "openrouter":
        return settings.openrouter_api_key.strip() or os.environ.get("OPENROUTER_API_KEY", "").strip()
    return ""


def resolve_ema_python(settings: AppSettings) -> str:
    """Resolve optional Python executable path for local EMA Lightning TTS."""
    return (settings.ema_python_path or "").strip() or os.environ.get("EMA_TTS_PYTHON", "").strip()


def mask_key(key: str) -> str:
    """Mask an API key for safe display in UI responses."""
    if not key:
        return ""
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}***{key[-4:]}"


def public_settings_dict(settings: AppSettings) -> dict[str, object]:
    """Return settings dict with masked secrets and availability booleans."""
    gemini_key = resolve_api_key(settings, "gemini")
    groq_key = resolve_api_key(settings, "groq")
    openai_key = resolve_api_key(settings, "openai")
    openrouter_key = resolve_api_key(settings, "openrouter")

    d = settings.model_dump()
    d["gemini_api_key"] = mask_key(settings.gemini_api_key)
    d["groq_api_key"] = mask_key(settings.groq_api_key)
    d["openai_api_key"] = mask_key(settings.openai_api_key)
    d["openrouter_api_key"] = mask_key(settings.openrouter_api_key)
    d["has_gemini_key"] = bool(gemini_key)
    d["has_groq_key"] = bool(groq_key)
    d["has_openai_key"] = bool(openai_key)
    d["has_openrouter_key"] = bool(openrouter_key)
    d["gemini_key_source"] = (
        "config" if settings.gemini_api_key.strip() else ("env" if gemini_key else "none")
    )
    d["groq_key_source"] = (
        "config" if settings.groq_api_key.strip() else ("env" if groq_key else "none")
    )
    d["openai_key_source"] = (
        "config" if settings.openai_api_key.strip() else ("env" if openai_key else "none")
    )
    d["openrouter_key_source"] = (
        "config" if settings.openrouter_api_key.strip() else ("env" if openrouter_key else "none")
    )
    return d
