"""Resident stdio worker for local EMA Lightning Turkish TTS."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
from pathlib import Path

_MATH_SIMPLE = {
    "×": " çarpı ",
    "÷": " bölü ",
    "±": " artı eksi ",
    "√": " karekök ",
    "=": " eşittir ",
    "+": " artı ",
    "−": " eksi ",
    "°": " derece ",
    "%": " yüzde ",
    "→": " ok ",
    "<": " küçüktür ",
    ">": " büyüktür ",
    "≤": " küçük eşittir ",
    "≥": " büyük eşittir ",
    "≠": " eşit değildir ",
    "²": " kare ",
    "³": " küp ",
    "½": " yarım ",
    "¼": " çeyrek ",
    "&": " ve ",
    "@": " et ",
    "€": " euro ",
    "$": " dolar ",
    "₺": " lira ",
}

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\u2b00-\u2bff\ufe0f\u200d]",
    flags=re.UNICODE,
)
_FRAC_RE = re.compile(r"(?<![\w/])(\d{1,3})\s*/\s*(\d{1,3})(?![\w/])")
_SUP_RE = re.compile(r"\b([A-Za-z])\s*²")
_MDLINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HTML_RE = re.compile(r"<[^>]+>")
_MULTISPACE_RE = re.compile(r"[ \t]{2,}")


def normalize_for_speech(text: str) -> str:
    """Normalize Turkish text and symbols for natural EMA Lightning speech."""
    s = (text or "").replace("\r", " ").replace("\n", " ")
    s = _HTML_RE.sub(" ", s)
    s = _MDLINK_RE.sub(r"\1", s)
    s = _EMOJI_RE.sub(" ", s)
    s = _SUP_RE.sub(r"\1 kare", s)
    s = _FRAC_RE.sub(lambda m: f"{m.group(1)} bölü {m.group(2)}", s)
    for k, v in _MATH_SIMPLE.items():
        s = s.replace(k, v)
    s = s.replace("−", " ").replace("\u2013", " ").replace("\u2014", " ")
    s = re.sub(r"\s*\.\.\.\s*", ", ", s)
    s = s.replace("…", ", ")
    s = _MULTISPACE_RE.sub(" ", s)
    return s.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Resident EMA Lightning TTS worker")
    parser.add_argument("--hf-home", default="", help="Optional HuggingFace cache directory")
    parser.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    args = parser.parse_args()

    if args.hf_home and Path(args.hf_home).is_dir():
        os.environ["HF_HOME"] = args.hf_home
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

    model = None
    target_device = "cpu"

    def ensure_model():
        nonlocal model, target_device
        if model is not None:
            return model
        with contextlib.redirect_stdout(sys.stderr):
            import torch
            from ema_lightning import EMA

            torch.set_num_threads(min(4, os.cpu_count() or 1))
            if args.device == "auto":
                target_device = "cuda" if torch.cuda.is_available() else "cpu"
            else:
                target_device = args.device

            class DesktopEMA(EMA):
                # Bound batch size to keep 4 GB laptop GPUs around ~70 MB VRAM.
                def best_batch_size(self):
                    return 1

            model = DesktopEMA(device=target_device)
        return model

    # Signal worker ready
    sys.stdout.write(json.dumps({"ready": True}) + "\n")
    sys.stdout.flush()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if req.get("cmd") == "quit":
                break
            text = normalize_for_speech(str(req.get("text") or ""))
            out_path = Path(str(req.get("output") or "")).resolve()
            speed = float(req.get("speed") or 1.0)
            if not text:
                raise ValueError("Okunacak metin boş.")
            out_path.parent.mkdir(parents=True, exist_ok=True)

            with contextlib.redirect_stdout(sys.stderr):
                import numpy as np
                import torch

                m = ensure_model()
                speech = m.say(text, path=str(out_path), speed=speed, seed=0)
                if target_device == "cuda":
                    torch.cuda.synchronize()
                if len(speech.audio) == 0 or not np.isfinite(speech.audio).all() or np.max(np.abs(speech.audio)) < 1e-5:
                    raise RuntimeError("EMA modeli geçerli bir ses üretemedi.")
                dur = float(getattr(speech, "duration", 0.0) or 0.0)

            sys.stdout.write(
                json.dumps({"ok": True, "duration": round(dur, 3), "device": target_device}, ensure_ascii=False) + "\n"
            )
            sys.stdout.flush()
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
