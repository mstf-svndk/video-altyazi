"""One-click Windows installer/uninstaller for silent background auto-start."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHORTCUT_NAME = "VideoAltyaziStudyosu.lnk"
HOST = "127.0.0.1"
PORT = 8765


def _startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA ortam değişkeni bulunamadı.")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _shortcut_path() -> Path:
    return _startup_dir() / SHORTCUT_NAME


def _pythonw_executable() -> Path:
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    return pyw if pyw.is_file() else py


def _is_listening() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((HOST, PORT)) == 0


def _stop_existing_server() -> None:
    if os.name != "nt":
        return
    ps = (
        f"Get-NetTCPConnection -LocalPort {PORT} -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        check=False,
    )
    for _ in range(10):
        if not _is_listening():
            break
        time.sleep(0.3)


def _create_startup_shortcut(target: Path, args: str, workdir: Path) -> Path:
    lnk = _shortcut_path()
    lnk.parent.mkdir(parents=True, exist_ok=True)
    t_esc = str(target).replace("'", "''")
    a_esc = args.replace("'", "''")
    w_esc = str(workdir).replace("'", "''")
    l_esc = str(lnk).replace("'", "''")
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{l_esc}'); "
        f"$sc.TargetPath = '{t_esc}'; "
        f"$sc.Arguments = '{a_esc}'; "
        f"$sc.WorkingDirectory = '{w_esc}'; "
        "$sc.Description = 'Video Altyazi Studyosu arka plan servisi'; "
        "$sc.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    return lnk


def _ensure_dependencies() -> None:
    required = ["fastapi", "uvicorn", "faster_whisper", "yt_dlp", "edge_tts", "google.genai"]
    missing = []
    for mod in required:
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    if missing:
        print(f"Eksik paketler kuruluyor ({', '.join(missing)})...")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
            check=True,
        )
    if not shutil.which("ffmpeg"):
        print("UYARI: ffmpeg bulunamadı. Video ses çıkarma için gerekli: winget install Gyan.FFmpeg")


def _wait_for_health(timeout_s: float = 15.0) -> bool:
    deadline = time.time() + timeout_s
    url = f"http://{HOST}:{PORT}/api/health"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def _spawn_detached_service(pyw: Path, runner: Path, lnk: Path) -> None:
    """Launch pythonw.exe outside the caller's Windows Job Object so it survives terminal exit."""
    # 1. Primary: Explorer shell launch of the Startup .lnk (inherits Explorer's desktop session, not terminal job)
    if os.name == "nt" and lnk.is_file():
        subprocess.run(["explorer.exe", str(lnk)], check=False)
        if _wait_for_health(timeout_s=6.0):
            return

    # 2. Secondary: WMI Win32_Process.Create (spawns under WmiPrvSE outside any terminal Job Object)
    if os.name == "nt":
        cmd_str = f'"{pyw}" "{runner}"'.replace("'", "''")
        root_esc = str(ROOT).replace("'", "''")
        ps = (
            "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
            f"-Arguments @{{ CommandLine = '{cmd_str}'; CurrentDirectory = '{root_esc}' }} | Out-Null"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, check=False)
        if _wait_for_health(timeout_s=8.0):
            return

    # 3. Fallback: standard detached Popen
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [str(pyw), str(runner)],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    if not _wait_for_health(timeout_s=10.0):
        log_file = ROOT / ".cache" / "service.log"
        raise RuntimeError(f"Arka plan servisi yanıt vermedi. Günlük dosyası: {log_file}")


def install(open_browser: bool = True) -> None:
    _ensure_dependencies()

    pyw = _pythonw_executable()
    runner = ROOT / "backend" / "run_service.py"
    lnk = _create_startup_shortcut(pyw, f'"{runner}"', ROOT)
    print(f"Başlangıç kısayolu oluşturuldu: {lnk}")

    _stop_existing_server()
    _spawn_detached_service(pyw, runner, lnk)

    print(f"Arka plan servisi sessizce başlatıldı: http://{HOST}:{PORT}")
    print(f"Tarayıcı eklentisi klasörü: {ROOT / 'extension'}")
    if open_browser:
        webbrowser.open(f"http://{HOST}:{PORT}")


def uninstall() -> None:
    lnk = _shortcut_path()
    if lnk.is_file():
        lnk.unlink()
        print(f"Başlangıç kısayolu kaldırıldı: {lnk}")
    else:
        print("Başlangıç kısayolu zaten yoktu.")
    _stop_existing_server()
    print("Arka plan servisi durduruldu.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Video Altyazi Studyosu Windows otomatik kurulum")
    parser.add_argument("--uninstall", action="store_true", help="Otomatik başlatmayı ve servisi kaldır")
    parser.add_argument("--no-browser", action="store_true", help="Kurulum sonunda tarayıcıyı açma")
    args = parser.parse_args()

    if args.uninstall:
        uninstall()
    else:
        install(open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
