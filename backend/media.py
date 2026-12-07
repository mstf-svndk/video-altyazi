"""Media source resolution, existing VTT subtitle parsing, and audio chunk extraction."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import unquote, urlparse

import httpx

from .config import BASE_DIR, CACHE_DIR
from .cues import Cue

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHUNKS_DIR = CACHE_DIR / "chunks"
CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
_SUBPROC_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ResolvedMedia:
    """Resolved media source metadata."""

    page_url: str
    title: str
    duration: float
    audio_source: str  # Local path or remote stream URL
    is_local_file: bool = False
    http_headers: Dict[str, str] = field(default_factory=dict)
    existing_vtt_url: Optional[str] = None
    existing_vtt_lang: Optional[str] = None
    existing_is_auto: bool = False
    source_kind: str = "stream"  # "local" | "ytdlp" | "captured_stream" | "video_src" | "subtitle"
    cookie_file: Optional[str] = None


def _is_direct_media_url(url: str) -> bool:
    if not url:
        return False
    low = url.lower().split("?")[0]
    return low.endswith((".mp4", ".m4a", ".mp3", ".webm", ".ogg", ".wav", ".aac", ".m3u8", ".mpd"))


def _resolve_local_path(url: str) -> Optional[Path]:
    if not url:
        return None
    if url.startswith(("http://127.0.0.1:8765/static/", "http://localhost:8765/static/")):
        rel = unquote(url.split("/static/", 1)[1].split("?", 1)[0])
        candidate = (STATIC_DIR / rel).resolve()
        if candidate.is_file():
            return candidate
    if url.startswith("file:///"):
        p = Path(unquote(url[8:].lstrip("/")) if os.name == "nt" else unquote(url[7:]))
        if p.is_file():
            return p
    p = Path(url)
    if p.is_file():
        return p
    return None


def _ffprobe_duration(source: str, headers: Optional[Dict[str, str]] = None) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
    ]
    if headers and source.startswith(("http://", "https://")):
        hdr_lines = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k.lower() != "host")
        if hdr_lines:
            cmd.extend(["-headers", hdr_lines])
    cmd.append(source)
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            creationflags=_SUBPROC_FLAGS,
        )
        val = (res.stdout or "").strip()
        if val and val != "N/A":
            return max(0.0, float(val))
    except Exception:
        pass
    return 0.0


def _write_netscape_cookies(cookies: List[dict], key_seed: str) -> Optional[str]:
    if not cookies:
        return None
    CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(key_seed.encode("utf-8", errors="ignore")).hexdigest()[:12]
    cookie_path = CHUNKS_DIR / f"cookies_{digest}.txt"
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        domain = str(c.get("domain", "")).strip()
        if not domain:
            continue
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(c.get("path", "/"))
        secure = "TRUE" if c.get("secure") else "FALSE"
        exp = int(c.get("expirationDate") or 0)
        name = str(c.get("name", ""))
        value = str(c.get("value", ""))
        lines.append(f"{domain}\t{flag}\t{path}\t{secure}\t{exp}\t{name}\t{value}")
    if len(lines) <= 1:
        return None
    cookie_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(cookie_path)


def _pick_best_subtitle(
    subtitles: dict,
    automatic_captions: dict,
    source_lang: str,
    use_auto_captions: bool,
) -> tuple[Optional[str], Optional[str], bool]:
    """Select best VTT/JSON3 subtitle URL from yt-dlp info dict."""
    preferred_langs = []
    if source_lang and source_lang != "auto":
        preferred_langs.append(source_lang)
    preferred_langs.extend(["en", "en-US", "en-GB", "tr"])

    def pick_from_map(sub_map: dict) -> tuple[Optional[str], Optional[str]]:
        if not sub_map:
            return None, None
        ordered_keys = []
        for lang in preferred_langs:
            if lang in sub_map:
                ordered_keys.append(lang)
        for k in sub_map.keys():
            if k not in ordered_keys and k != "live_chat":
                ordered_keys.append(k)
        for lang in ordered_keys:
            entries = sub_map.get(lang) or []
            for pref_ext in ("vtt", "srt"):
                for entry in entries:
                    if entry.get("ext") == pref_ext and entry.get("url"):
                        return str(entry["url"]), str(lang)
        return None, None

    url, lang = pick_from_map(subtitles or {})
    if url:
        return url, lang, False
    if use_auto_captions:
        url, lang = pick_from_map(automatic_captions or {})
        if url:
            return url, lang, True
    return None, None, False


def _resolve_with_ytdlp_sync(
    page_url: str,
    source_lang: str,
    use_auto_captions: bool,
    cookie_file: Optional[str],
) -> Optional[ResolvedMedia]:
    import yt_dlp

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": "bestaudio/best",
        "socket_timeout": 15,
    }
    if cookie_file and Path(cookie_file).is_file():
        ydl_opts["cookiefile"] = cookie_file

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(page_url, download=False)
        if not info:
            return None
        if "entries" in info and info["entries"]:
            info = next((e for e in info["entries"] if e), None)
            if not info:
                return None

        title = str(info.get("title") or page_url)
        duration = float(info.get("duration") or 0.0)
        audio_url = info.get("url") or ""
        headers = dict(info.get("http_headers") or {})

        # Prefer pure audio format if requested_formats exists
        if not audio_url and info.get("requested_formats"):
            for fmt in info["requested_formats"]:
                if fmt.get("acodec") != "none" and fmt.get("url"):
                    audio_url = fmt["url"]
                    headers = dict(fmt.get("http_headers") or headers)
                    break

        sub_url, sub_lang, is_auto = _pick_best_subtitle(
            info.get("subtitles") or {},
            info.get("automatic_captions") or {},
            source_lang=source_lang,
            use_auto_captions=use_auto_captions,
        )

        if not audio_url and not sub_url:
            return None

        return ResolvedMedia(
            page_url=page_url,
            title=title,
            duration=duration,
            audio_source=audio_url or page_url,
            is_local_file=False,
            http_headers=headers,
            existing_vtt_url=sub_url,
            existing_vtt_lang=sub_lang,
            existing_is_auto=is_auto,
            source_kind="ytdlp",
            cookie_file=cookie_file,
        )


async def resolve_media_source(
    page_url: str,
    video_src: Optional[str] = None,
    captured_streams: Optional[List[str]] = None,
    subtitle_tracks: Optional[List[dict]] = None,
    cookies: Optional[List[dict]] = None,
    title: Optional[str] = None,
    duration: Optional[float] = None,
    source_lang: str = "auto",
    use_auto_captions: bool = False,
) -> ResolvedMedia:
    """Resolve the best local file, existing subtitle track, or audio stream for a video."""
    captured_streams = captured_streams or []
    subtitle_tracks = subtitle_tracks or []
    cookies = cookies or []

    # 1. Check local file URLs first (fast path for control panel test video or local MP4s)
    for candidate in (video_src or "", page_url):
        local_path = _resolve_local_path(candidate)
        if local_path is not None:
            dur = float(duration or 0.0)
            if dur <= 0:
                dur = await asyncio.to_thread(_ffprobe_duration, str(local_path))
            return ResolvedMedia(
                page_url=page_url,
                title=title or local_path.name,
                duration=dur,
                audio_source=str(local_path),
                is_local_file=True,
                source_kind="local",
            )

    cookie_file = _write_netscape_cookies(cookies, page_url)

    # 2. Check explicit <track kind="subtitles"> provided by content script
    track_url = None
    track_lang = None
    for tr in subtitle_tracks:
        src = str(tr.get("src") or "").strip()
        if src.startswith(("http://", "https://")):
            track_url = src
            track_lang = str(tr.get("srclang") or tr.get("lang") or "en")
            break

    # 3. Try yt-dlp for web pages (YouTube, X, Vimeo, Reddit, Udemy, etc.)
    if page_url.startswith(("http://", "https://")) and not _is_direct_media_url(page_url):
        try:
            resolved = await asyncio.to_thread(
                _resolve_with_ytdlp_sync,
                page_url,
                source_lang,
                use_auto_captions,
                cookie_file,
            )
            if resolved:
                if not resolved.existing_vtt_url and track_url:
                    resolved.existing_vtt_url = track_url
                    resolved.existing_vtt_lang = track_lang
                if title and (not resolved.title or resolved.title == page_url):
                    resolved.title = title
                if resolved.duration <= 0 and duration:
                    resolved.duration = float(duration)
                return resolved
        except Exception:
            pass

    # 4. Fallback to network-captured stream (.m3u8 / .mp4 / .m4a) or direct <video src>
    direct_candidates = [u for u in captured_streams if u and not u.startswith("blob:")]
    if video_src and not video_src.startswith("blob:"):
        direct_candidates.append(video_src)
    if _is_direct_media_url(page_url):
        direct_candidates.append(page_url)

    if direct_candidates:
        chosen = direct_candidates[-1]
        hdrs: Dict[str, str] = {}
        if page_url.startswith(("http://", "https://")):
            parsed = urlparse(page_url)
            hdrs["Referer"] = page_url
            hdrs["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
        if cookies:
            hdrs["Cookie"] = "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name"))

        dur = float(duration or 0.0)
        if dur <= 0:
            dur = await asyncio.to_thread(_ffprobe_duration, chosen, hdrs)
        return ResolvedMedia(
            page_url=page_url,
            title=title or urlparse(page_url).netloc or "Video",
            duration=dur,
            audio_source=chosen,
            is_local_file=False,
            http_headers=hdrs,
            existing_vtt_url=track_url,
            existing_vtt_lang=track_lang,
            source_kind="captured_stream" if chosen in captured_streams else "video_src",
            cookie_file=cookie_file,
        )

    raise RuntimeError(
        "Videonun ses akışı yakalanamadı (muhtemelen blob/DRM korumalı oynatıcı). "
        "Uzantı açılır penceresinden 'Canlı Sekme Sesi Modu'nu kullanabilirsiniz."
    )


def _parse_timestamp(ts: str) -> float:
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    return float(ts)


def parse_vtt_or_srt(raw_text: str) -> List[Cue]:
    """Parse WebVTT or SRT subtitle text into normalized Cue objects."""
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: List[Cue] = []
    time_re = re.compile(
        r"((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})"
    )
    i = 0
    cid = 1
    while i < len(lines):
        line = lines[i].strip()
        m = time_re.search(line)
        if not m:
            i += 1
            continue
        start = _parse_timestamp(m.group(1))
        end = _parse_timestamp(m.group(2))
        i += 1
        text_lines = []
        while i < len(lines) and lines[i].strip() != "":
            cleaned = re.sub(r"<[^>]+>", "", lines[i]).strip()
            cleaned = html.unescape(cleaned)
            if cleaned:
                text_lines.append(cleaned)
            i += 1
        body = re.sub(r"\s+", " ", " ".join(text_lines)).strip()
        if body and end > start:
            # Deduplicate identical rolling auto-caption overlap lines
            if cues and cues[-1].original == body and abs(cues[-1].end - start) < 0.4:
                cues[-1].end = round(end, 3)
            else:
                cues.append(Cue(id=cid, start=round(start, 3), end=round(end, 3), original=body))
                cid += 1
        i += 1
    return cues


async def fetch_existing_subtitles(media: ResolvedMedia) -> List[Cue]:
    """Download and parse an existing VTT/SRT subtitle track."""
    if not media.existing_vtt_url:
        return []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(media.existing_vtt_url, headers=media.http_headers)
        resp.raise_for_status()
        return parse_vtt_or_srt(resp.text)


def _extract_chunk_ffmpeg_sync(
    media: ResolvedMedia,
    start_sec: float,
    duration_sec: float,
    output_path: Path,
) -> Path:
    cmd = ["ffmpeg", "-nostdin", "-y"]
    if not media.is_local_file and media.http_headers and media.audio_source.startswith(("http://", "https://")):
        hdr_lines = "".join(f"{k}: {v}\r\n" for k, v in media.http_headers.items() if k.lower() != "host")
        if hdr_lines:
            cmd.extend(["-headers", hdr_lines])

    if start_sec > 0.05:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", media.audio_source])
    cmd.extend(
        [
            "-t",
            f"{duration_sec:.3f}",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "48k",
            str(output_path),
        ]
    )

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
        creationflags=_SUBPROC_FLAGS,
    )
    if proc.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 1000:
        return output_path

    # Fallback via yt-dlp --download-sections if ffmpeg HTTP direct seek fails
    if not media.is_local_file and media.page_url.startswith(("http://", "https://")):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_tpl = str(Path(tmpdir) / "chunk.%(ext)s")
            end_sec = start_sec + duration_sec
            ydl_cmd = [
                "yt-dlp",
                "--no-playlist",
                "-f",
                "bestaudio/best",
                "--download-sections",
                f"*{start_sec:.2f}-{end_sec:.2f}",
                "-x",
                "--audio-format",
                "mp3",
                "--audio-quality",
                "48K",
                "--postprocessor-args",
                "ffmpeg:-ac 1 -ar 16000",
                "-o",
                out_tpl,
            ]
            if media.cookie_file and Path(media.cookie_file).is_file():
                ydl_cmd.extend(["--cookies", media.cookie_file])
            ydl_cmd.append(media.page_url)
            ydl_proc = subprocess.run(
                ydl_cmd,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                creationflags=_SUBPROC_FLAGS,
            )
            if ydl_proc.returncode == 0:
                files = list(Path(tmpdir).glob("chunk.*"))
                if files:
                    best = files[0]
                    output_path.write_bytes(best.read_bytes())
                    if output_path.stat().st_size > 1000:
                        return output_path

    stderr_tail = (proc.stderr or "")[-400:]
    raise RuntimeError(f"Ses parçası çıkarılamadı ({start_sec:.1f}s): {stderr_tail}")


async def extract_audio_chunk(
    media: ResolvedMedia,
    session_id: str,
    chunk_index: int,
    start_sec: float,
    duration_sec: float,
) -> Path:
    """Extract a mono 16 kHz MP3 chunk for transcription."""
    out_dir = CHUNKS_DIR / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    output_path = out_dir / f"chunk_{chunk_index:04d}_{int(start_sec)}.mp3"
    return await asyncio.to_thread(
        _extract_chunk_ffmpeg_sync,
        media,
        start_sec,
        duration_sec,
        output_path,
    )
