"""End-to-end verification and static copy audit for Video Altyazi Studyosu."""

from __future__ import annotations

import base64
import json
import re
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = "http://127.0.0.1:8765"
TEST_VIDEO_URL = f"{API}/static/sample_en.mp4"


def run_static_audit() -> None:
    """Verify zero em-dashes, zero en-dashes, valid manifest, and zero 'AI' in UI copy."""
    exts = {".py", ".js", ".html", ".css", ".md", ".json"}
    bad_chars = []
    for p in ROOT.rglob("*"):
        if not p.is_file() or p.suffix not in exts:
            continue
        if any(part in {".cache", "__pycache__", "venv"} for part in p.parts):
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        if "\u2014" in txt or "\u2013" in txt:
            bad_chars.append(str(p.relative_to(ROOT)))

        if p.suffix == ".html":
            visible = re.sub(r"<[^>]+>", " ", txt)
            if re.search(r"\bAI\b", visible):
                raise AssertionError(f"User-facing 'AI' abbreviation found in {p}")

    if bad_chars:
        raise AssertionError(f"Em-dash or en-dash found in: {bad_chars}")

    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    for icon_path in manifest["icons"].values():
        assert (ROOT / "extension" / icon_path).is_file(), f"Missing icon {icon_path}"
    print("[PASS] Static audit: 0 em/en-dashes, 0 user-facing 'AI', valid MV3 manifest + icons.")


def poll_until_completed(client: httpx.Client, session_id: str, timeout_s: float = 180.0) -> dict:
    deadline = time.perf_counter() + timeout_s
    first_ready_elapsed = None
    t0 = time.perf_counter()
    while time.perf_counter() < deadline:
        r = client.get(f"{API}/api/session/{session_id}")
        r.raise_for_status()
        data = r.json()
        if data["status"] == "error":
            raise AssertionError(f"Session failed: {data.get('error')}")
        if data["ready_to_play"] and first_ready_elapsed is None:
            first_ready_elapsed = round(time.perf_counter() - t0, 2)
        if data["status"] == "completed":
            return data
        time.sleep(0.5)
    raise TimeoutError(f"Session {session_id} timed out")


def assert_valid_turkish_cues(cues: list[dict], label: str, expect_audio: bool = False) -> None:
    assert len(cues) >= 2, f"{label}: Expected >= 2 cues, got {len(cues)}"
    prev_start = -1.0
    for c in cues:
        assert c["start"] < c["end"], f"{label}: Invalid timestamp {c}"
        assert c["start"] >= prev_start - 0.05, f"{label}: Non-monotonic start {c}"
        prev_start = c["start"]
        assert c["original"].strip(), f"{label}: Empty original text"
        assert c["translated"].strip(), f"{label}: Empty translated text"
        if expect_audio:
            assert c.get("audio_id"), f"{label}: Missing audio_id on cue {c}"
            assert float(c.get("audio_duration") or 0.0) > 0.5, f"{label}: Invalid audio_duration on {c}"
        else:
            assert not c.get("audio_id"), f"{label}: Unexpected audio_id when tts_mode=off"
    print(f"[PASS] {label}: {len(cues)} cues verified. Sample: '{cues[0]['translated']}'")


def verify_tts_endpoints(client: httpx.Client, audio_id: str, label: str) -> None:
    mp3_r = client.get(f"{API}/api/tts/{audio_id}.mp3")
    assert mp3_r.status_code == 200, f"{label}: MP3 status {mp3_r.status_code}"
    assert len(mp3_r.content) > 2000, f"{label}: MP3 too small ({len(mp3_r.content)} bytes)"

    b64_r = client.get(f"{API}/api/tts/{audio_id}.b64")
    assert b64_r.status_code == 200, f"{label}: B64 status {b64_r.status_code}"
    decoded = base64.b64decode(b64_r.json()["base64"])
    assert len(decoded) == len(mp3_r.content), f"{label}: B64 size mismatch"
    print(f"[PASS] {label} audio endpoints: {len(mp3_r.content)} bytes MP3 + B64 verified.")


def main() -> None:
    run_static_audit()

    with httpx.Client(timeout=45.0) as client:
        h = client.get(f"{API}/api/health").json()
        assert h.get("ok") is True
        assert h.get("has_gemini_key") is True, "GEMINI_API_KEY must be available"
        print(f"[PASS] /api/health: cuda={h['whisper'].get('cuda_available')} has_gemini_key={h['has_gemini_key']}")

        client.delete(f"{API}/api/cache").raise_for_status()

        # 1. Subtitle-only mode (hybrid)
        client.post(
            f"{API}/api/settings",
            json={
                "mode": "hybrid",
                "tts_mode": "off",
                "local_whisper_model": "base",
                "local_device": "auto",
                "translation_provider": "gemini",
                "gemini_model": "gemini-3.5-flash-lite",
                "source_lang": "en",
                "target_lang": "tr",
            },
        ).raise_for_status()

        t0 = time.perf_counter()
        s1 = client.post(
            f"{API}/api/session/start",
            json={"page_url": TEST_VIDEO_URL, "video_src": TEST_VIDEO_URL, "force_refresh": True},
        ).json()
        res1 = poll_until_completed(client, s1["session_id"])
        print(f"[METRIC] Subtitle-only (hybrid): total={round(time.perf_counter()-t0, 2)}s first_chunk={res1.get('first_chunk_seconds')}s")
        assert_valid_turkish_cues(res1["cues"], "Subtitle-only hybrid", expect_audio=False)

        # 2. Free Turkish dubbing mode (edge-tts + hybrid)
        client.post(
            f"{API}/api/settings",
            json={
                "mode": "hybrid",
                "tts_mode": "free",
                "tts_free_voice": "tr-TR-AhmetNeural",
                "duck_volume": 0.15,
                "source_lang": "en",
                "target_lang": "tr",
            },
        ).raise_for_status()

        t1 = time.perf_counter()
        s2 = client.post(
            f"{API}/api/session/start",
            json={"page_url": TEST_VIDEO_URL, "video_src": TEST_VIDEO_URL, "force_refresh": True},
        ).json()
        res2 = poll_until_completed(client, s2["session_id"])
        print(f"[METRIC] Free dubbing (edge-tts): total={round(time.perf_counter()-t1, 2)}s first_chunk={res2.get('first_chunk_seconds')}s")
        assert_valid_turkish_cues(res2["cues"], "Free dubbing", expect_audio=True)
        verify_tts_endpoints(client, res2["cues"][0]["audio_id"], "Free dubbing")

        # 3. API Turkish dubbing mode (gemini-3.8-flash-lite-tts + hybrid)
        client.post(
            f"{API}/api/settings",
            json={
                "mode": "hybrid",
                "tts_mode": "api",
                "tts_api_provider": "gemini",
                "tts_api_voice": "Charon",
                "duck_volume": 0.15,
                "source_lang": "en",
                "target_lang": "tr",
            },
        ).raise_for_status()

        t2 = time.perf_counter()
        s3 = client.post(
            f"{API}/api/session/start",
            json={"page_url": TEST_VIDEO_URL, "video_src": TEST_VIDEO_URL, "force_refresh": True},
        ).json()
        res3 = poll_until_completed(client, s3["session_id"])
        print(f"[METRIC] API dubbing (Gemini 3.8 TTS): total={round(time.perf_counter()-t2, 2)}s first_chunk={res3.get('first_chunk_seconds')}s")
        assert_valid_turkish_cues(res3["cues"], "API dubbing", expect_audio=True)
        verify_tts_endpoints(client, res3["cues"][0]["audio_id"], "API dubbing")

        # 3b. Local EMA Lightning dubbing mode (when available on machine)
        if h.get("ema", {}).get("available"):
            client.post(
                f"{API}/api/settings",
                json={
                    "mode": "hybrid",
                    "tts_mode": "free",
                    "tts_free_voice": "ema:local",
                    "duck_volume": 0.15,
                    "source_lang": "en",
                    "target_lang": "tr",
                },
            ).raise_for_status()

            t_ema = time.perf_counter()
            s_ema = client.post(
                f"{API}/api/session/start",
                json={"page_url": TEST_VIDEO_URL, "video_src": TEST_VIDEO_URL, "force_refresh": True},
            ).json()
            res_ema = poll_until_completed(client, s_ema["session_id"])
            print(f"[METRIC] Local EMA Lightning dubbing: total={round(time.perf_counter()-t_ema, 2)}s first_chunk={res_ema.get('first_chunk_seconds')}s")
            assert_valid_turkish_cues(res_ema["cues"], "EMA Lightning dubbing", expect_audio=True)
            verify_tts_endpoints(client, res_ema["cues"][0]["audio_id"], "EMA Lightning dubbing")
        else:
            print("[SKIP] EMA Lightning not configured/installed in this environment.")

        # 4. Cache hit on Free dubbing mode
        t3 = time.perf_counter()
        client.post(
            f"{API}/api/settings",
            json={"tts_mode": "free", "tts_free_voice": "tr-TR-AhmetNeural"},
        ).raise_for_status()
        s4 = client.post(
            f"{API}/api/session/start",
            json={"page_url": TEST_VIDEO_URL, "video_src": TEST_VIDEO_URL, "force_refresh": False},
        ).json()
        cache_dt = round(time.perf_counter() - t3, 3)
        assert s4["ready_to_play"] is True and s4["from_cache"] is True
        assert s4["cues"][0].get("audio_id"), "Cache hit lost audio_id"
        print(f"[PASS] Cache hit (with audio_id) verified in {cache_dt}s.")

        # 5. Restore clean default settings
        client.post(
            f"{API}/api/settings",
            json={
                "mode": "hybrid",
                "tts_mode": "off",
                "tts_free_voice": "tr-TR-AhmetNeural",
                "tts_api_provider": "gemini",
                "tts_api_voice": "Charon",
                "duck_volume": 0.15,
                "local_whisper_model": "base",
                "local_device": "auto",
                "translation_provider": "gemini",
                "gemini_model": "gemini-3.5-flash-lite",
                "source_lang": "auto",
                "target_lang": "tr",
                "prebuffer_seconds": 60,
                "font_size": "medium",
            },
        ).raise_for_status()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
