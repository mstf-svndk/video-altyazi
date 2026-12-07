"""Subtitle cue merging, splitting, and chunk-boundary handoff utilities."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class RawSegment:
    """Timed speech segment from an STT engine."""

    start: float
    end: float
    text: str
    is_word: bool = False


@dataclass
class Cue:
    """Subtitle cue displayed to the user."""

    id: int
    start: float
    end: float
    original: str
    translated: str = ""
    audio_id: Optional[str] = None
    audio_duration: float = 0.0


_TERMINAL_RE = re.compile(r"[.!?…][\"'”’)\]]*$")
_CLAUSE_RE = re.compile(r"[,;:][\"'”’)\]]*$")


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def merge_words_into_cues(
    words: List[RawSegment],
    start_id: int = 1,
    max_chars: int = 88,
    max_duration: float = 5.5,
    min_duration: float = 1.1,
    pause_gap: float = 0.75,
) -> List[Cue]:
    """Group word-level segments into readable sentence/clause subtitle cues."""
    cues: List[Cue] = []
    buf: List[RawSegment] = []

    def flush() -> None:
        nonlocal buf, start_id
        if not buf:
            return
        text = _clean_text(" ".join(w.text for w in buf))
        if text:
            s = max(0.0, float(buf[0].start))
            e = max(s + 0.35, float(buf[-1].end))
            cues.append(Cue(id=start_id, start=round(s, 3), end=round(e, 3), original=text))
            start_id += 1
        buf = []

    for seg in words:
        tok = _clean_text(seg.text)
        if not tok:
            continue
        if buf:
            prev = buf[-1]
            gap = seg.start - prev.end
            cur_text = " ".join(w.text for w in buf)
            projected_len = len(cur_text) + 1 + len(tok)
            cur_dur = seg.end - buf[0].start
            if gap >= pause_gap and (prev.end - buf[0].start) >= 0.8:
                flush()
            elif projected_len > max_chars and (prev.end - buf[0].start) >= min_duration:
                flush()
            elif cur_dur > max_duration and (prev.end - buf[0].start) >= min_duration:
                flush()

        buf.append(RawSegment(start=seg.start, end=seg.end, text=tok, is_word=True))

        cur_dur = buf[-1].end - buf[0].start
        cur_len = len(" ".join(w.text for w in buf))
        if _TERMINAL_RE.search(tok) and cur_dur >= min_duration:
            flush()
        elif _CLAUSE_RE.search(tok) and (cur_len >= max_chars * 0.65 or cur_dur >= 3.2):
            flush()

    flush()
    return cues


def normalize_segments_into_cues(
    segments: List[RawSegment],
    start_id: int = 1,
    max_chars: int = 90,
    max_duration: float = 6.0,
) -> List[Cue]:
    """Convert either word-level or phrase-level STT segments into clean Cue objects."""
    cleaned = [
        RawSegment(start=max(0.0, s.start), end=max(s.start + 0.1, s.end), text=_clean_text(s.text), is_word=s.is_word)
        for s in segments
        if _clean_text(s.text)
    ]
    if not cleaned:
        return []

    # Check if segments are predominantly word-level
    word_like = sum(1 for s in cleaned if s.is_word or len(s.text.split()) <= 2 and (s.end - s.start) < 0.85)
    if word_like >= max(3, int(len(cleaned) * 0.65)):
        return merge_words_into_cues(cleaned, start_id=start_id, max_chars=max_chars, max_duration=max_duration)

    cues: List[Cue] = []
    cid = start_id
    for s in cleaned:
        text = s.text
        dur = s.end - s.start
        if len(text) <= max_chars and dur <= max_duration:
            cues.append(Cue(id=cid, start=round(s.start, 3), end=round(max(s.start + 0.4, s.end), 3), original=text))
            cid += 1
            continue

        # Split long phrase proportionally across sentence/clause boundaries
        parts = _split_long_text(text, max_chars=max_chars)
        total_chars = max(1, sum(len(p) for p in parts))
        cursor = s.start
        for idx, part in enumerate(parts):
            share = dur * (len(part) / total_chars)
            part_end = s.end if idx == len(parts) - 1 else min(s.end, cursor + max(0.7, share))
            cues.append(Cue(id=cid, start=round(cursor, 3), end=round(max(cursor + 0.4, part_end), 3), original=part))
            cid += 1
            cursor = part_end
    return cues


def _split_long_text(text: str, max_chars: int = 90) -> List[str]:
    words = text.split()
    if not words:
        return []
    lines: List[str] = []
    cur: List[str] = []
    for w in words:
        cand = " ".join(cur + [w])
        if cur and len(cand) > max_chars:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
            if _TERMINAL_RE.search(w) and len(" ".join(cur)) >= max_chars * 0.45:
                lines.append(" ".join(cur))
                cur = []
    if cur:
        lines.append(" ".join(cur))
    return lines


def apply_chunk_boundary_handoff(
    cues: List[Cue],
    chunk_start: float,
    extracted_end: float,
    nominal_chunk_end: float,
    has_more_video: bool,
) -> Tuple[List[Cue], float]:
    """
    Prevent mid-sentence cuts across chunk boundaries.

    If a trailing cue runs up near extracted_end without terminal punctuation and starts
    well into the chunk, drop it from this chunk and resume the next chunk at its start.
    """
    if not cues or not has_more_video:
        return cues, nominal_chunk_end

    last = cues[-1]
    near_edge = last.end >= (extracted_end - 0.55)
    has_terminal = bool(_TERMINAL_RE.search(last.original))
    well_into_chunk = (last.start - chunk_start) >= 12.0

    if near_edge and not has_terminal and well_into_chunk and len(cues) > 1:
        next_start = max(chunk_start + 5.0, round(last.start - 0.15, 3))
        return cues[:-1], next_start

    # Avoid overlap/gap if cues finish beyond nominal_chunk_end
    kept = [c for c in cues if c.start < nominal_chunk_end]
    if not kept:
        return cues, nominal_chunk_end
    next_start = max(nominal_chunk_end, round(kept[-1].end, 3)) if kept[-1].end > nominal_chunk_end else nominal_chunk_end
    return kept, next_start
