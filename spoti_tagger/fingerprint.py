"""Huellas acústicas (Chromaprint / fpcalc) para detectar la misma grabación en la biblioteca."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np

from .config import DATA_DIR, PROJECT_ROOT

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Sobrescribible (tests)
FINGERPRINT_FILE: Path = DATA_DIR / "fingerprints.json"

MAX_OFFSET = 80  # frames (~0.124 s cada uno) -> ±10 s
MIN_OVERLAP = 50

_lock = threading.RLock()
_fps: dict[str, np.ndarray] = {}
_meta: dict[str, dict[str, int]] = {}  # rel -> {"size", "mtime_ns"}
_loaded = False
_thread: threading.Thread | None = None
_progress = {"done": 0, "total": 0}


def fpcalc_path() -> str | None:
    p = PROJECT_ROOT / "tools" / "fpcalc.exe"
    if p.exists():
        return str(p)
    return shutil.which("fpcalc")


def compute_fp(path: Path | str) -> np.ndarray | None:
    exe = fpcalc_path()
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-raw", "-length", "120", "-json", str(path)],
            capture_output=True,
            timeout=30,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        fp = data.get("fingerprint")
        if not fp:
            return None
        return (np.array(fp, dtype=np.int64) & 0xFFFFFFFF).astype(np.uint32)
    except Exception:
        return None


# ---------- índice de biblioteca ----------

def _load_locked() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(FINGERPRINT_FILE.read_text(encoding="utf-8"))
        for rel, e in data.items():
            try:
                arr = np.frombuffer(base64.b64decode(e["fp"]), dtype="<u4").astype(np.uint32)
                _fps[rel] = arr
                _meta[rel] = {"size": int(e["size"]), "mtime_ns": int(e["mtime_ns"])}
            except Exception:
                continue
    except Exception:
        pass


def _save_locked() -> None:
    try:
        out = {
            rel: {
                "size": _meta[rel]["size"],
                "mtime_ns": _meta[rel]["mtime_ns"],
                "fp": base64.b64encode(arr.astype("<u4").tobytes()).decode("ascii"),
            }
            for rel, arr in _fps.items()
            if rel in _meta
        }
        FINGERPRINT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FINGERPRINT_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(out), encoding="utf-8")
        os.replace(tmp, FINGERPRINT_FILE)
    except Exception:
        pass


def _worker(spotify_dir: Path, todo: list[tuple[str, int, int]]) -> None:
    global _thread
    try:
        since_save = 0
        for rel, size, mtime_ns in todo:
            fp = compute_fp(spotify_dir / rel)
            with _lock:
                if fp is not None and len(fp) > 0:
                    _fps[rel] = fp
                    since_save += 1
                # También se apunta si falló (archivo corrupto): no reintentar hasta que cambie
                _meta[rel] = {"size": size, "mtime_ns": mtime_ns}
                _progress["done"] += 1
                if since_save >= 25:
                    _save_locked()
                    since_save = 0
        with _lock:
            _save_locked()
    except Exception:
        pass
    finally:
        with _lock:
            _thread = None


def ensure_library_fingerprints(spotify_dir: Path, tracks: list[dict[str, Any]]) -> None:
    """Lanza (si hace falta) un hilo que calcula las huellas pendientes. Nunca lanza."""
    global _thread
    try:
        if not fpcalc_path():
            return
        spotify_dir = Path(spotify_dir)
        with _lock:
            _load_locked()
            current = {t["rel_path"] for t in tracks}
            removed = [r for r in set(_fps) | set(_meta) if r not in current]
            for r in removed:
                _fps.pop(r, None)
                _meta.pop(r, None)
            todo: list[tuple[str, int, int]] = []
            for t in tracks:
                rel = t["rel_path"]
                try:
                    st = (spotify_dir / rel).stat()
                except Exception:
                    continue
                m = _meta.get(rel)
                if m and m["size"] == st.st_size and m["mtime_ns"] == st.st_mtime_ns:
                    continue
                todo.append((rel, st.st_size, st.st_mtime_ns))
            if removed and not todo:
                _save_locked()
            if not todo:
                return
            if _thread is not None and _thread.is_alive():
                return  # el hilo en curso se encargará en un refresco posterior
            _progress["done"] = 0
            _progress["total"] = len(todo)
            _thread = threading.Thread(
                target=_worker, args=(spotify_dir, todo), daemon=True, name="fp-indexer"
            )
            _thread.start()
    except Exception:
        pass


def status() -> dict[str, Any]:
    with _lock:
        running = _thread is not None and _thread.is_alive()
        return {
            "running": running,
            "done": _progress["done"] if running else 0,
            "total": _progress["total"] if running else 0,
            "available": fpcalc_path() is not None,
        }


# ---------- huella del Inbox ----------

_file_cache: "OrderedDict[tuple[str, int, int], np.ndarray | None]" = OrderedDict()


def fp_for_file(path: Path | str) -> np.ndarray | None:
    try:
        p = Path(path)
        st = p.stat()
        key = (str(p), st.st_size, st.st_mtime_ns)
    except Exception:
        return None
    with _lock:
        if key in _file_cache:
            _file_cache.move_to_end(key)
            return _file_cache[key]
    fp = compute_fp(p)
    with _lock:
        _file_cache[key] = fp
        while len(_file_cache) > 200:
            _file_cache.popitem(last=False)
    return fp


# ---------- comparación ----------

def _ber_at(a: np.ndarray, b: np.ndarray, off: int) -> float | None:
    """BER con b desplazado `off` frames respecto a a (off>0: a[off:] vs b[:])."""
    if off >= 0:
        x, y = a[off:], b
    else:
        x, y = a, b[-off:]
    n = min(len(x), len(y))
    if n < MIN_OVERLAP:
        return None
    return float(np.bitwise_count(x[:n] ^ y[:n]).sum()) / (32.0 * n)


def _sim_offsets(a: np.ndarray, b: np.ndarray, offsets) -> float:
    best = 1.0
    for off in offsets:
        ber = _ber_at(a, b, off)
        if ber is not None and ber < best:
            best = ber
    return max(0.0, (0.5 - best) / 0.5)


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return _sim_offsets(a, b, range(-MAX_OFFSET, MAX_OFFSET + 1))


def best_matches(
    query_fp: np.ndarray, tracks: list[dict[str, Any]] | None = None, min_sim: float = 0.35, limit: int = 8
) -> list[tuple[str, float]]:
    with _lock:
        _load_locked()
        items = list(_fps.items())
    if tracks is not None:
        allowed = {t["rel_path"] for t in tracks}
        items = [(r, f) for r, f in items if r in allowed]
    # Pasada gruesa: ventana de ~100 frames del centro de la consulta contra todos los
    # desplazamientos ±80 de cada pista, vectorizada con sliding_window_view.
    L = 100
    if len(query_fp) < L + 2 * MAX_OFFSET:
        L = max(MIN_OVERLAP, len(query_fp) - 2 * MAX_OFFSET)
    start = max(MAX_OFFSET, (len(query_fp) - L) // 2)
    q = query_fp[start : start + L]
    cands: list[tuple[float, str, np.ndarray]] = []
    if len(q) >= MIN_OVERLAP:
        for rel, fp in items:
            seg = fp[max(0, start - MAX_OFFSET) : start + L + MAX_OFFSET]
            if len(seg) < len(q):
                continue
            win = np.lib.stride_tricks.sliding_window_view(seg, len(q))
            ber = float(np.bitwise_count(win ^ q).sum(axis=1).min()) / (32.0 * len(q))
            c = max(0.0, (0.5 - ber) / 0.5)
            if c > 0.15:
                cands.append((c, rel, fp))
    else:
        for rel, fp in items:
            c = _sim_offsets(query_fp, fp, range(-MAX_OFFSET, MAX_OFFSET + 1, 8))
            if c > 0.15:
                cands.append((c, rel, fp))
    cands.sort(key=lambda x: -x[0])
    out: list[tuple[str, float]] = []
    for _, rel, fp in cands[:40]:
        s = similarity(query_fp, fp)
        if s >= min_sim:
            out.append((rel, s))
    out.sort(key=lambda x: -x[1])
    return out[:limit]


def library_fp(rel: str) -> np.ndarray | None:
    """Huella ya indexada de una canción de la biblioteca (None si aún no está)."""
    with _lock:
        _load_locked()
        return _fps.get(rel)
