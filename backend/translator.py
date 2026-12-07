"""Context-aware batch subtitle translation using Gemini Interactions API or OpenAI-compatible/Ollama endpoints."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from .config import AppSettings, resolve_api_key
from .cues import Cue


class TranslatedCueItem(BaseModel):
    id: int = Field(description="Numeric id matching the input cue.")
    text: str = Field(description="Natural, concise subtitle translation in target language.")


class TranslatedBatchResponse(BaseModel):
    translations: List[TranslatedCueItem]


LANG_NAMES = {
    "tr": "Turkish",
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "ar": "Arabic",
    "ja": "Japanese",
}


def _build_translation_prompt(
    cues: List[Cue],
    target_lang: str,
    context_cues: Optional[List[Cue]] = None,
    concise_for_dubbing: bool = False,
) -> tuple[str, str]:
    target_name = LANG_NAMES.get(target_lang, target_lang)
    system_instruction = (
        f"You are a professional subtitle translator translating spoken video dialogue into natural, "
        f"idiomatic {target_name}. Preserve full sentence meaning across adjacent cues, avoid stiff "
        f"word-by-word literal translation, keep each line concise for subtitle reading speed, and "
        f"return valid JSON mapping every input cue id to its translated text. Do not translate or "
        f"include the read-only context cues in the output array."
    )
    if concise_for_dubbing:
        system_instruction += (
            " Because these lines will be spoken aloud as synchronized voiceover dubbing, phrase each "
            "translation concisely and naturally so its spoken duration closely matches the original "
            "cue's brevity without omitting core facts."
        )

    payload: dict[str, object] = {
        "target_language": target_name,
        "cues": [{"id": c.id, "text": c.original} for c in cues],
    }
    if context_cues:
        payload["previous_context_read_only"] = [c.original for c in context_cues[-2:]]

    user_prompt = (
        "Translate every item in `cues` preserving exact `id` values.\n"
        + json.dumps(payload, ensure_ascii=False)
    )
    return system_instruction, user_prompt


def _extract_json_object(raw_text: str) -> dict:
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", txt)
        if m:
            return json.loads(m.group(0))
        raise


def _translate_gemini_sync(
    cues: List[Cue],
    api_key: str,
    model_name: str,
    target_lang: str,
    context_cues: Optional[List[Cue]],
    concise_for_dubbing: bool = False,
) -> Dict[int, str]:
    from google import genai

    client = genai.Client(api_key=api_key)
    sys_inst, prompt = _build_translation_prompt(
        cues, target_lang, context_cues, concise_for_dubbing=concise_for_dubbing
    )

    interaction = client.interactions.create(
        model=model_name,
        input=prompt,
        system_instruction=sys_inst,
        store=False,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": TranslatedBatchResponse.model_json_schema(),
        },
    )
    parsed = TranslatedBatchResponse.model_validate_json(interaction.output_text or "{}")
    return {item.id: item.text.strip() for item in parsed.translations if item.text.strip()}


async def _translate_openai_compatible(
    cues: List[Cue],
    base_url: str,
    api_key: str,
    model_name: str,
    target_lang: str,
    context_cues: Optional[List[Cue]],
    concise_for_dubbing: bool = False,
) -> Dict[int, str]:
    sys_inst, prompt = _build_translation_prompt(
        cues, target_lang, context_cues, concise_for_dubbing=concise_for_dubbing
    )
    endpoint = base_url.rstrip("/") + "/chat/completions"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    body: dict[str, object] = {
        "model": model_name,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": sys_inst},
            {
                "role": "user",
                "content": (
                    'Respond strictly with JSON matching {"translations": [{"id": 1, "text": "..."}]}.\n'
                    + prompt
                ),
            },
        ],
    }
    if "127.0.0.1" not in base_url and "localhost" not in base_url:
        body["response_format"] = {"type": "json_object"}

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(endpoint, headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()

    content = data["choices"][0]["message"]["content"]
    raw_obj = _extract_json_object(content)
    parsed = TranslatedBatchResponse.model_validate(raw_obj)
    return {item.id: item.text.strip() for item in parsed.translations if item.text.strip()}


async def translate_cues_batch(
    cues: List[Cue],
    settings: AppSettings,
    context_cues: Optional[List[Cue]] = None,
    detected_source_lang: str = "",
    concise_for_dubbing: Optional[bool] = None,
) -> List[Cue]:
    """Translate a list of Cue objects in chunks of up to 45 cues while keeping full sentence context."""
    if not cues:
        return cues

    if detected_source_lang and detected_source_lang.lower().startswith(settings.target_lang.lower()):
        for c in cues:
            c.translated = c.original
        return cues

    dubbing_mode = (settings.tts_mode != "off") if concise_for_dubbing is None else concise_for_dubbing
    provider = "ollama" if settings.mode == "local" else settings.translation_provider
    batch_size = 45
    prev_ctx = list(context_cues or [])

    for idx in range(0, len(cues), batch_size):
        batch = cues[idx : idx + batch_size]

        if provider == "gemini":
            api_key = resolve_api_key(settings, "gemini")
            if not api_key:
                raise RuntimeError("Çeviri için Gemini API anahtarı bulunamadı.")
            mapping = await asyncio.to_thread(
                _translate_gemini_sync,
                batch,
                api_key,
                settings.gemini_model or "gemini-3.5-flash-lite",
                settings.target_lang,
                prev_ctx,
                dubbing_mode,
            )
        elif provider == "groq":
            api_key = resolve_api_key(settings, "groq")
            if not api_key:
                raise RuntimeError("Çeviri için Groq API anahtarı bulunamadı.")
            mapping = await _translate_openai_compatible(
                batch,
                "https://api.groq.com/openai/v1",
                api_key,
                settings.groq_model or "llama-3.3-70b-versatile",
                settings.target_lang,
                prev_ctx,
                dubbing_mode,
            )
        elif provider == "openai":
            api_key = resolve_api_key(settings, "openai")
            if not api_key:
                raise RuntimeError("Çeviri için OpenAI API anahtarı bulunamadı.")
            mapping = await _translate_openai_compatible(
                batch,
                "https://api.openai.com/v1",
                api_key,
                settings.openai_model or "gpt-4o-mini",
                settings.target_lang,
                prev_ctx,
                dubbing_mode,
            )
        elif provider == "ollama":
            mapping = await _translate_openai_compatible(
                batch,
                settings.ollama_url or "http://127.0.0.1:11434/v1",
                "",
                settings.ollama_model or "qwen2.5:3b",
                settings.target_lang,
                prev_ctx,
                dubbing_mode,
            )
        else:
            raise RuntimeError(f"Desteklenmeyen çeviri sağlayıcısı: {provider}")

        for c in batch:
            c.translated = mapping.get(c.id) or c.original

        prev_ctx = batch[-2:]

    return cues
