"""Progressive chunked subtitle session pipeline, seek prioritization, and JSON cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .config import CACHE_DIR, AppSettings
from .cues import Cue, apply_chunk_boundary_handoff, normalize_segments_into_cues
from .media import (
    CHUNKS_DIR,
    ResolvedMedia,
    extract_audio_chunk,
    fetch_existing_subtitles,
    resolve_media_source,
)
from .stt import transcribe_chunk
from .translator import translate_cues_batch
from .tts import get_tts_mp3_path, synthesize_cues_tts

SESSIONS_CACHE_DIR = CACHE_DIR / "subtitles"
SESSIONS_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def normalize_video_url(url: str) -> str:
    """Normalize URL by stripping volatile tracking parameters while keeping video identity params."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    drop_params = {"utm_source", "utm_medium", "utm_campaign", "si", "feature", "pp", "ab_channel"}
    q = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in drop_params]
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(q), ""))


def make_cache_key(url: str, settings: AppSettings) -> str:
    norm = normalize_video_url(url)
    stt_id = settings.local_whisper_model if settings.mode in ("hybrid", "local") else settings.cloud_stt_provider
    tx_id = "ollama" if settings.mode == "local" else settings.translation_provider
    if settings.tts_mode == "free":
        tts_id = f"free:{settings.tts_free_voice}"
    elif settings.tts_mode == "api":
        tts_id = f"api:{settings.tts_api_provider}:{settings.tts_api_voice}"
    else:
        tts_id = "off"
    raw = f"{norm}|{settings.mode}|{stt_id}|{tx_id}|{settings.source_lang}|{settings.target_lang}|{tts_id}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


@dataclass
class SubtitleSession:
    """Active subtitle generation session for a single video playback."""

    session_id: str
    cache_key: str
    page_url: str
    title: str
    duration: float
    settings: AppSettings
    status: str = "resolving"  # resolving | buffering | ready | completed | error | stopped
    status_message: str = "Video kaynağı analiz ediliyor..."
    ready_to_play: bool = False
    progress: float = 0.0
    buffered_until: float = 0.0
    buffered_ranges: List[Tuple[float, float]] = field(default_factory=list)
    cues: List[Cue] = field(default_factory=list)
    next_cue_id: int = 1
    detected_language: str = ""
    engine_summary: str = ""
    first_chunk_seconds: Optional[float] = None
    from_cache: bool = False
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)

    media: Optional[ResolvedMedia] = None
    worker_task: Optional[asyncio.Task] = None
    stop_requested: bool = False
    pending_seek: Optional[float] = None
    seek_event: asyncio.Event = field(default_factory=asyncio.Event)

    def to_status_dict(self, since_id: int = 0) -> dict[str, object]:
        new_cues = [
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
            for c in self.cues
            if c.id > since_id
        ]
        return {
            "session_id": self.session_id,
            "cache_key": self.cache_key,
            "title": self.title,
            "page_url": self.page_url,
            "duration": round(self.duration, 2),
            "status": self.status,
            "status_message": self.status_message,
            "ready_to_play": self.ready_to_play,
            "progress": round(self.progress, 3),
            "buffered_until": round(self.buffered_until, 2),
            "buffered_ranges": [[round(a, 2), round(b, 2)] for a, b in self.buffered_ranges],
            "detected_language": self.detected_language,
            "engine_summary": self.engine_summary,
            "tts_mode": self.settings.tts_mode,
            "duck_volume": self.settings.duck_volume,
            "first_chunk_seconds": self.first_chunk_seconds,
            "from_cache": self.from_cache,
            "error": self.error,
            "total_cues": len(self.cues),
            "cues": new_cues,
        }


class SessionManager:
    """Coordinates active subtitle sessions and disk caching."""

    def __init__(self) -> None:
        self.sessions: Dict[str, SubtitleSession] = {}

    def _cache_path(self, cache_key: str) -> Path:
        return SESSIONS_CACHE_DIR / f"{cache_key}.json"

    def _load_cache(self, cache_key: str) -> Optional[dict]:
        p = self._cache_path(cache_key)
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _save_cache(self, session: SubtitleSession) -> None:
        if not session.cues:
            return
        payload = {
            "cache_key": session.cache_key,
            "page_url": session.page_url,
            "title": session.title,
            "duration": session.duration,
            "detected_language": session.detected_language,
            "engine_summary": session.engine_summary,
            "mode": session.settings.mode,
            "tts_mode": session.settings.tts_mode,
            "target_lang": session.settings.target_lang,
            "created_at": session.created_at,
            "cues": [
                {
                    "id": c.id,
                    "start": c.start,
                    "end": c.end,
                    "original": c.original,
                    "translated": c.translated,
                    "audio_id": c.audio_id,
                    "audio_duration": c.audio_duration,
                }
                for c in session.cues
            ],
        }
        self._cache_path(session.cache_key).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_cache(self) -> List[dict]:
        items: List[dict] = []
        for p in SESSIONS_CACHE_DIR.glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                items.append(
                    {
                        "cache_key": data.get("cache_key", p.stem),
                        "title": data.get("title") or data.get("page_url") or p.stem,
                        "page_url": data.get("page_url", ""),
                        "duration": float(data.get("duration") or 0.0),
                        "cue_count": len(data.get("cues") or []),
                        "mode": data.get("mode", ""),
                        "target_lang": data.get("target_lang", "tr"),
                        "engine_summary": data.get("engine_summary", ""),
                        "created_at": float(data.get("created_at") or p.stat().st_mtime),
                    }
                )
            except Exception:
                continue
        items.sort(key=lambda x: x["created_at"], reverse=True)
        return items

    def delete_cache(self, cache_key: Optional[str] = None) -> int:
        removed = 0
        if cache_key:
            p = self._cache_path(cache_key)
            if p.is_file():
                p.unlink()
                removed = 1
        else:
            for p in SESSIONS_CACHE_DIR.glob("*.json"):
                p.unlink()
                removed += 1
        return removed

    async def start_session(
        self,
        page_url: str,
        settings: AppSettings,
        video_src: Optional[str] = None,
        captured_streams: Optional[List[str]] = None,
        subtitle_tracks: Optional[List[dict]] = None,
        cookies: Optional[List[dict]] = None,
        title: Optional[str] = None,
        duration: Optional[float] = None,
        current_time: float = 0.0,
        force_refresh: bool = False,
    ) -> SubtitleSession:
        cache_key = make_cache_key(page_url or (video_src or ""), settings)
        session_id = uuid.uuid4().hex[:12]

        # Fast path: serve from cache when available
        if not force_refresh:
            cached = self._load_cache(cache_key)
            if cached and cached.get("cues"):
                cues = [
                    Cue(
                        id=int(c["id"]),
                        start=float(c["start"]),
                        end=float(c["end"]),
                        original=str(c["original"]),
                        translated=str(c["translated"]),
                        audio_id=c.get("audio_id") if settings.tts_mode != "off" else None,
                        audio_duration=float(c.get("audio_duration") or 0.0) if settings.tts_mode != "off" else 0.0,
                    )
                    for c in cached["cues"]
                ]
                if settings.tts_mode != "off":
                    missing_audio = [
                        c for c in cues
                        if not c.audio_id or not get_tts_mp3_path(c.audio_id).is_file()
                    ]
                    if missing_audio:
                        await synthesize_cues_tts(missing_audio, settings)
                dur = float(cached.get("duration") or duration or (cues[-1].end if cues else 0.0))
                sess = SubtitleSession(
                    session_id=session_id,
                    cache_key=cache_key,
                    page_url=page_url,
                    title=str(cached.get("title") or title or page_url),
                    duration=dur,
                    settings=settings,
                    status="completed",
                    status_message="Önbellekten anında yüklendi.",
                    ready_to_play=True,
                    progress=1.0,
                    buffered_until=dur,
                    buffered_ranges=[(0.0, dur)] if dur > 0 else [],
                    cues=cues,
                    next_cue_id=(cues[-1].id + 1) if cues else 1,
                    detected_language=str(cached.get("detected_language") or ""),
                    engine_summary=str(cached.get("engine_summary") or "Önbellek"),
                    first_chunk_seconds=0.0,
                    from_cache=True,
                )
                self.sessions[session_id] = sess
                return sess

        sess = SubtitleSession(
            session_id=session_id,
            cache_key=cache_key,
            page_url=page_url,
            title=title or page_url,
            duration=float(duration or 0.0),
            settings=settings,
            status="resolving",
            status_message="Video kaynağı analiz ediliyor...",
        )
        self.sessions[session_id] = sess
        sess.worker_task = asyncio.create_task(
            self._run_session(
                sess=sess,
                video_src=video_src,
                captured_streams=captured_streams,
                subtitle_tracks=subtitle_tracks,
                cookies=cookies,
                start_time=max(0.0, float(current_time or 0.0)),
            )
        )
        return sess

    def get_session(self, session_id: str) -> Optional[SubtitleSession]:
        return self.sessions.get(session_id)

    def stop_session(self, session_id: str) -> bool:
        sess = self.sessions.get(session_id)
        if not sess:
            return False
        sess.stop_requested = True
        sess.status = "stopped"
        sess.status_message = "Oturum durduruldu."
        sess.seek_event.set()
        if sess.worker_task and not sess.worker_task.done():
            sess.worker_task.cancel()
        return True

    def request_seek(self, session_id: str, target_time: float) -> Optional[SubtitleSession]:
        sess = self.sessions.get(session_id)
        if not sess:
            return None
        t = max(0.0, float(target_time))
        # Check if already covered by buffered ranges
        for a, b in sess.buffered_ranges:
            if a <= t <= b:
                return sess
        sess.pending_seek = t
        sess.seek_event.set()
        return sess

    def _is_range_covered(self, sess: SubtitleSession, start_t: float) -> bool:
        for a, b in sess.buffered_ranges:
            if a <= start_t < (b - 2.0):
                return True
        return False

    def _merge_buffered_range(self, sess: SubtitleSession, start_t: float, end_t: float) -> None:
        ranges = sorted(sess.buffered_ranges + [(start_t, end_t)], key=lambda r: r[0])
        merged: List[Tuple[float, float]] = []
        for a, b in ranges:
            if not merged or a > merged[-1][1] + 0.5:
                merged.append((a, b))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        sess.buffered_ranges = merged
        if merged and merged[0][0] <= 0.5:
            sess.buffered_until = merged[0][1]
        else:
            sess.buffered_until = max((b for _, b in merged), default=0.0)

    def _insert_cues_sorted(self, sess: SubtitleSession, new_cues: List[Cue]) -> None:
        if not new_cues:
            return
        # Remove any existing cues strictly overlapped by this newly processed interval
        min_s = new_cues[0].start
        max_e = new_cues[-1].end
        kept = [c for c in sess.cues if c.end <= min_s + 0.05 or c.start >= max_e - 0.05]
        combined = kept + new_cues
        combined.sort(key=lambda c: (c.start, c.end))
        sess.cues = combined

    async def _run_session(
        self,
        sess: SubtitleSession,
        video_src: Optional[str],
        captured_streams: Optional[List[str]],
        subtitle_tracks: Optional[List[dict]],
        cookies: Optional[List[dict]],
        start_time: float,
    ) -> None:
        t0 = time.perf_counter()
        try:
            media = await resolve_media_source(
                page_url=sess.page_url,
                video_src=video_src,
                captured_streams=captured_streams,
                subtitle_tracks=subtitle_tracks,
                cookies=cookies,
                title=sess.title,
                duration=sess.duration,
                source_lang=sess.settings.source_lang,
                use_auto_captions=sess.settings.use_auto_captions,
            )
            sess.media = media
            sess.title = media.title or sess.title
            if media.duration > 0:
                sess.duration = media.duration

            # Fast path 1: existing manual/auto subtitles available
            if sess.settings.prefer_existing_subtitles and media.existing_vtt_url:
                sess.status = "buffering"
                sess.status_message = "Mevcut altyazı indiriliyor ve çevriliyor..."
                raw_cues = await fetch_existing_subtitles(media)
                if raw_cues:
                    sess.detected_language = media.existing_vtt_lang or sess.settings.source_lang
                    sess.engine_summary = f"Mevcut altyazı + {sess.settings.translation_provider}"
                    # Translate first 60s window first so playback starts almost immediately
                    first_cutoff = start_time + sess.settings.prebuffer_seconds
                    first_batch = [c for c in raw_cues if c.end >= start_time and c.start <= first_cutoff]
                    if not first_batch:
                        first_batch = raw_cues[:40]
                    await translate_cues_batch(
                        first_batch,
                        sess.settings,
                        detected_source_lang=sess.detected_language,
                    )
                    if sess.settings.tts_mode != "off":
                        init_tts, rest_tts = self._split_initial_tts_cues(first_batch, start_time)
                        await synthesize_cues_tts(init_tts, sess.settings)
                        sess.cues = list(init_tts)
                        sess.next_cue_id = (max(c.id for c in raw_cues) + 1) if raw_cues else 1
                        sess.first_chunk_seconds = round(time.perf_counter() - t0, 2)
                        sess.ready_to_play = True
                        sess.status = "ready"
                        sess.status_message = "İlk sesli bölüm hazır, devamı hazırlanıyor..."
                        self._merge_buffered_range(sess, 0.0, init_tts[-1].end)
                        if rest_tts:
                            await synthesize_cues_tts(rest_tts, sess.settings)
                            self._insert_cues_sorted(sess, rest_tts)
                            self._merge_buffered_range(sess, 0.0, first_batch[-1].end)
                    else:
                        sess.cues = list(first_batch)
                        sess.next_cue_id = (max(c.id for c in raw_cues) + 1) if raw_cues else 1
                        sess.first_chunk_seconds = round(time.perf_counter() - t0, 2)
                        sess.ready_to_play = True
                        sess.status = "ready"
                        sess.status_message = "İlk bölüm hazır, kalan altyazılar çevriliyor..."
                        self._merge_buffered_range(sess, 0.0, first_batch[-1].end)

                    remaining = [c for c in raw_cues if c not in first_batch]
                    if remaining:
                        await translate_cues_batch(
                            remaining,
                            sess.settings,
                            context_cues=first_batch[-2:],
                            detected_source_lang=sess.detected_language,
                        )
                        if sess.settings.tts_mode != "off":
                            await synthesize_cues_tts(remaining, sess.settings)
                        sess.cues = sorted(raw_cues, key=lambda c: (c.start, c.end))

                    total_dur = max(sess.duration, sess.cues[-1].end if sess.cues else 0.0)
                    sess.duration = total_dur
                    self._merge_buffered_range(sess, 0.0, total_dur)
                    sess.progress = 1.0
                    sess.status = "completed"
                    sess.status_message = "Tüm altyazılar hazır."
                    self._save_cache(sess)
                    return

            # Progressive chunked audio transcription + translation path
            sess.status = "buffering"
            chunk_sec = float(sess.settings.prebuffer_seconds)
            cursor = max(0.0, start_time)
            # Snap start_time near 0 to 0.0 so the beginning isn't skipped
            if cursor < 5.0:
                cursor = 0.0

            chunk_idx = 0
            trailing_context: List[Cue] = []
            max_safety_chunks = 240

            while not sess.stop_requested and chunk_idx < max_safety_chunks:
                if sess.pending_seek is not None:
                    cursor = max(0.0, sess.pending_seek - 1.0)
                    sess.pending_seek = None
                    sess.seek_event.clear()
                    trailing_context = []

                if sess.duration > 0 and cursor >= sess.duration - 0.35:
                    # Check if there is an earlier gap (e.g. if user started mid-video or seeked)
                    gap_start = self._find_next_unbuffered_start(sess)
                    if gap_start is None:
                        break
                    cursor = gap_start
                    trailing_context = []

                if self._is_range_covered(sess, cursor + 1.0):
                    gap_start = self._find_next_unbuffered_start(sess)
                    if gap_start is None:
                        break
                    cursor = gap_start
                    trailing_context = []

                has_more = (sess.duration <= 0) or (cursor + chunk_sec < sess.duration - 1.0)
                extract_dur = chunk_sec + (2.5 if has_more else 0.0)
                if sess.duration > 0:
                    extract_dur = min(extract_dur, max(1.0, sess.duration - cursor))

                if not sess.ready_to_play:
                    sess.status_message = f"İlk {int(min(chunk_sec, extract_dur))} sn hazırlanıyor..."
                else:
                    sess.status_message = f"Arka planda hazırlanıyor ({int(cursor)}s - {int(cursor + extract_dur)}s)..."

                chunk_path = await extract_audio_chunk(
                    media=media,
                    session_id=sess.session_id,
                    chunk_index=chunk_idx,
                    start_sec=cursor,
                    duration_sec=extract_dur,
                )

                stt_res = await transcribe_chunk(chunk_path, sess.settings, time_offset=cursor)
                if stt_res.detected_language and not sess.detected_language:
                    sess.detected_language = stt_res.detected_language

                tx_label = "ollama" if sess.settings.mode == "local" else sess.settings.translation_provider
                sess.engine_summary = f"{stt_res.engine_label} -> {tx_label}"

                raw_cues = normalize_segments_into_cues(stt_res.segments, start_id=sess.next_cue_id)
                nominal_end = cursor + chunk_sec
                extracted_end = cursor + extract_dur

                if raw_cues:
                    final_cues, next_cursor = apply_chunk_boundary_handoff(
                        raw_cues,
                        chunk_start=cursor,
                        extracted_end=extracted_end,
                        nominal_chunk_end=nominal_end,
                        has_more_video=has_more,
                    )
                    sess.next_cue_id += len(raw_cues) + 1
                    await translate_cues_batch(
                        final_cues,
                        sess.settings,
                        context_cues=trailing_context,
                        detected_source_lang=sess.detected_language,
                    )
                    if sess.settings.tts_mode != "off" and not sess.ready_to_play:
                        init_tts, rest_tts = self._split_initial_tts_cues(final_cues, cursor)
                        sess.status_message = "İlk seslendirme hazırlanıyor..."
                        await synthesize_cues_tts(init_tts, sess.settings)
                        self._insert_cues_sorted(sess, init_tts)
                        self._merge_buffered_range(sess, cursor, max(cursor + 1.0, init_tts[-1].end))
                        sess.first_chunk_seconds = round(time.perf_counter() - t0, 2)
                        sess.ready_to_play = True
                        sess.status = "ready"
                        if rest_tts:
                            sess.status_message = "İlk bölüm oynatılıyor, kalan sesler hazırlanıyor..."
                            await synthesize_cues_tts(rest_tts, sess.settings)
                            self._insert_cues_sorted(sess, rest_tts)
                    else:
                        if sess.settings.tts_mode != "off":
                            await synthesize_cues_tts(final_cues, sess.settings)
                        self._insert_cues_sorted(sess, final_cues)
                    trailing_context = final_cues[-2:]
                else:
                    next_cursor = nominal_end

                covered_end = min(extracted_end, next_cursor) if has_more else extracted_end
                self._merge_buffered_range(sess, cursor, max(cursor + 1.0, covered_end))

                if not sess.ready_to_play:
                    sess.first_chunk_seconds = round(time.perf_counter() - t0, 2)
                    sess.ready_to_play = True
                    sess.status = "ready"

                if sess.duration > 0:
                    total_covered = sum(b - a for a, b in sess.buffered_ranges)
                    sess.progress = min(0.99, total_covered / max(1.0, sess.duration))
                else:
                    sess.progress = 0.5

                # Clean up chunk MP3 to keep disk clean
                try:
                    chunk_path.unlink(missing_ok=True)
                except Exception:
                    pass

                if not has_more:
                    if sess.duration <= 0 and sess.cues:
                        sess.duration = sess.cues[-1].end
                    gap_start = self._find_next_unbuffered_start(sess)
                    if gap_start is None:
                        break
                    cursor = gap_start
                else:
                    cursor = next_cursor

                chunk_idx += 1

            if not sess.stop_requested:
                sess.ready_to_play = True
                sess.progress = 1.0
                sess.status = "completed"
                sess.status_message = "Tüm video altyazıları hazır."
                self._save_cache(sess)

        except asyncio.CancelledError:
            sess.status = "stopped"
            sess.status_message = "Oturum iptal edildi."
        except Exception as exc:
            sess.status = "error"
            sess.error = str(exc)
            sess.status_message = f"Hata: {exc}"
        finally:
            sess_chunk_dir = CHUNKS_DIR / sess.session_id
            if sess_chunk_dir.is_dir():
                for f in sess_chunk_dir.glob("*"):
                    try:
                        f.unlink()
                    except Exception:
                        pass
                try:
                    sess_chunk_dir.rmdir()
                except Exception:
                    pass

    def _split_initial_tts_cues(
        self,
        cues: List[Cue],
        start_time: float,
    ) -> Tuple[List[Cue], List[Cue]]:
        """Split initial chunk so first ~20s (3-4 cues) synthesize before playback starts."""
        if len(cues) <= 4:
            return cues, []
        cutoff = start_time + 20.0
        init: List[Cue] = []
        for c in cues:
            if len(init) < 3 or (c.start <= cutoff and len(init) < 4):
                init.append(c)
            else:
                break
        rest = cues[len(init) :]
        return init, rest

    def _find_next_unbuffered_start(self, sess: SubtitleSession) -> Optional[float]:
        if sess.duration <= 0:
            return None
        cur = 0.0
        for a, b in sorted(sess.buffered_ranges):
            if a > cur + 2.0:
                return cur
            cur = max(cur, b)
        if cur < sess.duration - 1.5:
            return cur
        return None


SESSION_MANAGER = SessionManager()
