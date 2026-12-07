"""Silent background service runner for Video Altyazi Studyosu (safe under pythonw.exe)."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

HOST = "127.0.0.1"
PORT = 8765


def _is_port_listening(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def _redirect_streams(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
        log_path.write_text("", encoding="utf-8")
    stream = log_path.open("a", encoding="utf-8", buffering=1)
    sys.stdout = stream
    sys.stderr = stream


def main() -> None:
    os.chdir(BASE_DIR)
    if _is_port_listening(HOST, PORT):
        return

    log_path = BASE_DIR / ".cache" / "service.log"
    _redirect_streams(log_path)

    import uvicorn

    config = uvicorn.Config(
        "backend.server:app",
        host=HOST,
        port=PORT,
        log_level="info",
        use_colors=False,
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.run()


if __name__ == "__main__":
    main()
