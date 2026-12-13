"""Limpieza automática de lo que se acumula en data/ con el uso.

Se ejecuta al arrancar la app. Nunca toca la música del usuario: las descargas antiguas
del Inbox solo se avisan, no se borran.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from .config import COVERS_DIR, DATA_DIR, load_exported, load_presets

DOWNLOADS_FILE = DATA_DIR / "downloads.json"
WINDOW_PROFILE_DIR = DATA_DIR / "window_profile"

LOG_MAX_BYTES = 1_000_000  # Al pasar de ~1 MB se recorta...
LOG_KEEP_BYTES = 200_000  # ...dejando solo los últimos ~200 KB
ORPHAN_COVER_DAYS = 7
STALE_DOWNLOAD_DAYS = 14

# Solo cachés que Edge/Chrome regeneran solas; el resto del perfil (sesión, ajustes) se conserva
_PROFILE_CACHE_DIRS = (
    "Default/Cache",
    "Default/Code Cache",
    "Default/GPUCache",
    "Default/DawnGraphiteCache",
    "Default/DawnWebGPUCache",
    "Default/Service Worker/CacheStorage",
    "Default/Service Worker/ScriptCache",
    "GrShaderCache",
    "ShaderCache",
    "GraphiteDawnCache",
    "component_crx_cache",
)


def trim_log(log_path: Path) -> None:
    """Si el log crece demasiado, conserva solo su parte final."""
    try:
        if not log_path.exists() or log_path.stat().st_size <= LOG_MAX_BYTES:
            return
        with open(log_path, "rb") as f:
            f.seek(-LOG_KEEP_BYTES, 2)
            tail = f.read()
        nl = tail.find(b"\n")
        if nl != -1:
            tail = tail[nl + 1 :]
        log_path.write_bytes(b"[... log recortado automaticamente ...]\n" + tail)
    except Exception:
        pass


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except Exception:
            pass
    return total


def clean_window_cache() -> int:
    """Vacía las cachés del perfil de la ventana de la app. Devuelve bytes liberados."""
    freed = 0
    for rel in _PROFILE_CACHE_DIRS:
        target = WINDOW_PROFILE_DIR / rel
        if not target.is_dir():
            continue
        size = _dir_size(target)
        shutil.rmtree(target, ignore_errors=True)
        if not target.exists():
            freed += size
    return freed


def clean_orphan_covers() -> int:
    """Borra carátulas guardadas que ningún preset usa y tienen más de unos días."""
    try:
        used = {str(p.get("cover_id") or "") for p in load_presets()}
    except Exception:
        return 0  # Si no se pueden leer los presets, no arriesgamos borrar nada
    limit = time.time() - ORPHAN_COVER_DAYS * 86400
    removed = 0
    for p in COVERS_DIR.glob("*.jpg"):
        try:
            if p.stem not in used and p.stat().st_mtime < limit:
                p.unlink()
                removed += 1
        except Exception:
            pass
    return removed


def _load_downloads() -> dict[str, float]:
    try:
        data = json.loads(DOWNLOADS_FILE.read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_downloads(data: dict[str, float]) -> None:
    try:
        DOWNLOADS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def record_downloads(rels: list[str]) -> None:
    """Apunta qué archivos del Inbox vinieron de una descarga por enlace y cuándo."""
    data = _load_downloads()
    now = time.time()
    for rel in rels:
        if rel:
            data[rel] = now
    _save_downloads(data)


def stale_downloads(inbox_dir: Path) -> list[str]:
    """Descargas por enlace que siguen en el Inbox sin exportar tras STALE_DOWNLOAD_DAYS.

    De paso olvida las que ya no existen en el Inbox (borradas o movidas).
    """
    data = _load_downloads()
    if not data:
        return []
    exported = load_exported()
    limit = time.time() - STALE_DOWNLOAD_DAYS * 86400
    kept: dict[str, float] = {}
    stale: list[str] = []
    for rel, ts in data.items():
        if not (inbox_dir / rel).is_file():
            continue
        kept[rel] = ts
        if rel not in exported and ts < limit:
            stale.append(rel)
    if len(kept) != len(data):
        _save_downloads(kept)
    return sorted(stale, key=str.lower)


def run_startup_cleanup() -> dict[str, Any]:
    """Limpieza segura al arrancar (antes de abrir la ventana, para que la caché no esté en uso)."""
    result: dict[str, Any] = {}
    try:
        result["cache_freed_bytes"] = clean_window_cache()
    except Exception as exc:
        result["cache_error"] = str(exc)
    try:
        result["covers_removed"] = clean_orphan_covers()
    except Exception as exc:
        result["covers_error"] = str(exc)
    try:
        from .audio_edit import clean_old_backups

        result["audio_backups_removed"] = clean_old_backups()
    except Exception as exc:
        result["audio_backups_error"] = str(exc)
    return result
