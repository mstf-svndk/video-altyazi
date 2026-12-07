"""Generate extension PNG icons and spoken English sample video (sample_en.mp4)."""

from __future__ import annotations

import math
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT / "extension" / "icons"
STATIC_DIR = ROOT / "backend" / "static"


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_icon_png(path: Path, size: int) -> None:
    """Create a crisp RGBA PNG icon without external dependencies."""
    w = h = size
    rows = []
    radius = size * 0.22
    cx = cy = (size - 1) / 2.0

    for y in range(h):
        row = bytearray([0])  # Filter type 0
        for x in range(w):
            # Rounded square SDF
            dx = max(abs(x - cx) - (size / 2.0 - radius), 0.0)
            dy = max(abs(y - cy) - (size / 2.0 - radius), 0.0)
            dist = math.hypot(dx, dy) - radius

            if dist > 0.7:
                row.extend((0, 0, 0, 0))
                continue

            alpha = 255 if dist < -0.5 else int(max(0.0, min(1.0, 0.7 - dist)) * 255)
            # Deep ink slate background (#0f172a -> #132a3e subtle gradient)
            t = (x + y) / max(1.0, (w + h - 2))
            r = int(15 + t * 8)
            g = int(23 + t * 24)
            b = int(42 + t * 26)

            # Subtitle bars + play triangle motif
            nx = x / size
            ny = y / size

            # Teal play triangle in upper center
            in_tri = (
                0.38 <= nx <= 0.66
                and 0.22 <= ny <= 0.56
                and abs(ny - 0.39) <= (0.66 - nx) * 0.58
            )
            # Two crisp subtitle bars near bottom
            in_bar1 = 0.20 <= nx <= 0.80 and 0.64 <= ny <= 0.73
            in_bar2 = 0.28 <= nx <= 0.72 and 0.78 <= ny <= 0.86

            if in_tri:
                r, g, b = 20, 184, 166  # Teal #14b8a6
            elif in_bar1:
                r, g, b = 248, 250, 252  # Crisp white
            elif in_bar2:
                r, g, b = 245, 158, 11  # Warm amber #f59e0b

            row.extend((r, g, b, alpha))
        rows.append(bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack("!IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=9))
        + _png_chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def generate_sample_video(output_mp4: Path) -> None:
    """Create a 24-second spoken English MP4 test video using Windows SpeechSynthesizer + ffmpeg."""
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    if output_mp4.is_file() and output_mp4.stat().st_size > 50_000:
        print(f"Sample video already exists: {output_mp4}")
        return

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        wav_path = tmp / "speech.wav"
        ps_script = tmp / "tts.ps1"
        ps_script.write_text(
            f"""
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$enVoice = $synth.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -like "en-*" }} | Select-Object -First 1
if ($enVoice) {{ $synth.SelectVoice($enVoice.VoiceInfo.Name) }}
$synth.Rate = -1
$synth.SetOutputToWaveFile("{str(wav_path).replace('\\', '\\\\')}")
$pb = New-Object System.Speech.Synthesis.PromptBuilder ([System.Globalization.CultureInfo]::GetCultureInfo("en-US"))
$pb.AppendText("Welcome to Video Subtitle Studio.")
$pb.AppendBreak([TimeSpan]::FromMilliseconds(600))
$pb.AppendText("This local assistant prepares full sentence translations before playback starts.")
$pb.AppendBreak([TimeSpan]::FromMilliseconds(700))
$pb.AppendText("Instead of broken word by word fragments, you read clear and natural Turkish subtitles.")
$pb.AppendBreak([TimeSpan]::FromMilliseconds(700))
$pb.AppendText("Let us verify how smoothly the captions stay synchronized with the spoken audio.")
$synth.Speak($pb)
$synth.Dispose()
""".strip(),
            encoding="utf-8",
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script)],
            check=True,
            capture_output=True,
            text=True,
        )

        # Probe wav duration
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(wav_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        dur = max(16.0, float(probe.stdout.strip()) + 1.5)

        # Render dark slate visual with animated timecode/grid using ffmpeg
        vf = (
            "drawgrid=w=80:h=80:t=1:c=0x1e293b@0.7,"
            "drawbox=x=120:y=110:w=1040:h=420:color=0x0f172a@0.85:t=fill,"
            "drawbox=x=120:y=110:w=1040:h=420:color=0x14b8a6@0.35:t=2"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x0b1220:s=1280x720:r=24:d={dur:.2f}",
            "-i",
            str(wav_path),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            str(output_mp4),
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        print(f"Generated sample video: {output_mp4} ({dur:.1f}s)")


def main() -> None:
    for size in (16, 48, 128):
        write_icon_png(ICONS_DIR / f"icon{size}.png", size)
        print(f"Generated icon{size}.png")
    generate_sample_video(STATIC_DIR / "sample_en.mp4")


if __name__ == "__main__":
    main()
