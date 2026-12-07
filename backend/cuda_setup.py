"""Windows CUDA DLL path registration before importing ctranslate2 / faster_whisper."""

from __future__ import annotations

import os
import site
import sys
from pathlib import Path

_REGISTERED_DIRS: list[str] = []
_DLL_HANDLES: list[object] = []


def register_cuda_dlls() -> list[str]:
    """Locate nvidia cublas/cudnn bin directories in site-packages and register them."""
    if _REGISTERED_DIRS:
        return list(_REGISTERED_DIRS)

    if os.name != "nt":
        return []

    candidate_roots: list[Path] = []
    for p in list(sys.path) + site.getsitepackages():
        if p:
            candidate_roots.append(Path(p))
    user_site = site.getusersitepackages()
    if user_site:
        candidate_roots.append(Path(user_site))

    seen: set[Path] = set()
    dll_dirs: list[Path] = []
    for root in candidate_roots:
        for sub in (
            Path("nvidia") / "cublas" / "bin",
            Path("nvidia") / "cudnn" / "bin",
            Path("nvidia") / "cuda_runtime" / "bin",
        ):
            target = (root / sub).resolve()
            if target.is_dir() and target not in seen:
                seen.add(target)
                dll_dirs.append(target)

    current_path = os.environ.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    for d in dll_dirs:
        d_str = str(d)
        if hasattr(os, "add_dll_directory"):
            try:
                _DLL_HANDLES.append(os.add_dll_directory(d_str))
            except OSError:
                pass
        if d_str not in path_parts:
            path_parts.insert(0, d_str)
        _REGISTERED_DIRS.append(d_str)

    if dll_dirs:
        os.environ["PATH"] = os.pathsep.join(path_parts)

    return list(_REGISTERED_DIRS)


def detect_cuda_status() -> dict[str, object]:
    """Inspect CUDA availability via ctranslate2 after registering NVIDIA DLL dirs."""
    registered = register_cuda_dlls()
    try:
        import ctranslate2

        count = int(ctranslate2.get_cuda_device_count())
        return {
            "cuda_available": count > 0,
            "cuda_device_count": count,
            "registered_dll_dirs": registered,
        }
    except Exception as exc:
        return {
            "cuda_available": False,
            "cuda_device_count": 0,
            "registered_dll_dirs": registered,
            "error": f"{type(exc).__name__}: {exc}",
        }
