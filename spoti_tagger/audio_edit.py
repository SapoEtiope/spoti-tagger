"""Editor de audio: corte, fundidos, volumen, ecualizador y normalización con FFmpeg.

El navegador previsualiza los cambios con Web Audio usando los mismos parámetros que aquí se
traducen a filtros de FFmpeg, para que lo que se oye sea lo que se guarda.

Antes de modificar un archivo se guarda una copia del ORIGINAL en data/audio_backups/
(solo la primera vez: varias ediciones seguidas siempre se pueden deshacer hasta el original).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .config import DATA_DIR

BACKUP_DIR = DATA_DIR / "audio_backups"
BACKUP_INDEX = BACKUP_DIR / "index.json"
BACKUP_MAX_DAYS = 30

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Códec de salida por extensión (se conserva el formato del archivo)
_ENCODERS: dict[str, list[str]] = {
    ".mp3": ["-c:a", "libmp3lame", "-b:a", "320k"],
    ".m4a": ["-c:a", "aac", "-b:a", "256k"],
    ".flac": ["-c:a", "flac"],
    ".wav": ["-c:a", "pcm_s16le"],
    ".ogg": ["-c:a", "libvorbis", "-q:a", "7"],
    ".opus": ["-c:a", "libopus", "-b:a", "192k"],
}
_LOSSLESS_CUT_EXTS = {".mp3", ".m4a"}  # corte sin recodificar (-c copy)
_ALWAYS_LOSSLESS = {".flac", ".wav"}  # recodificar estos no pierde calidad


# ==================== Parámetros de edición ====================

def _f(params: dict[str, Any], key: str, default: float = 0.0) -> float:
    try:
        v = float(params.get(key, default))
        return v if v == v else default  # descarta NaN
    except (TypeError, ValueError):
        return default


def _clean_params(params: dict[str, Any], duration: float) -> dict[str, float]:
    start = max(0.0, _f(params, "start"))
    end = _f(params, "end", duration)
    if duration > 0:
        end = min(end, duration)
    if end - start < 0.1:
        raise ValueError("El tramo seleccionado es demasiado corto.")
    length = end - start
    fade_in = min(max(0.0, _f(params, "fade_in")), length / 2)
    fade_out = min(max(0.0, _f(params, "fade_out")), length / 2)
    return {
        "start": start,
        "end": end,
        "fade_in": fade_in,
        "fade_out": fade_out,
        "gain_db": min(max(_f(params, "gain_db"), -30.0), 30.0),
        "low_db": min(max(_f(params, "low_db"), -15.0), 15.0),
        "mid_db": min(max(_f(params, "mid_db"), -15.0), 15.0),
        "high_db": min(max(_f(params, "high_db"), -15.0), 15.0),
        "highpass_hz": min(max(_f(params, "highpass_hz"), 0.0), 400.0),
    }


def _eq_filters(p: dict[str, float]) -> list[str]:
    """Mismos filtros que la previsualización Web Audio (biquads del Audio EQ Cookbook)."""
    out: list[str] = []
    if p["highpass_hz"] >= 10:
        out.append(f"highpass=f={p['highpass_hz']:.1f}:p=2:t=q:w=0.7071")
    if abs(p["low_db"]) >= 0.05:
        out.append(f"lowshelf=f=120:t=s:w=1:g={p['low_db']:.2f}")
    if abs(p["mid_db"]) >= 0.05:
        out.append(f"equalizer=f=1000:t=q:w=0.8:g={p['mid_db']:.2f}")
    if abs(p["high_db"]) >= 0.05:
        out.append(f"highshelf=f=8000:t=s:w=1:g={p['high_db']:.2f}")
    return out


def _filter_chain(p: dict[str, float], with_gain_and_fades: bool = True) -> list[str]:
    length = p["end"] - p["start"]
    chain = [f"atrim=start={p['start']:.4f}:end={p['end']:.4f}", "asetpts=PTS-STARTPTS"]
    chain += _eq_filters(p)
    if with_gain_and_fades:
        if abs(p["gain_db"]) >= 0.05:
            chain.append(f"volume={p['gain_db']:.2f}dB")
        if p["fade_in"] >= 0.01:
            chain.append(f"afade=t=in:st=0:d={p['fade_in']:.3f}")
        if p["fade_out"] >= 0.01:
            chain.append(f"afade=t=out:st={length - p['fade_out']:.3f}:d={p['fade_out']:.3f}")
    return chain


def _only_cut(p: dict[str, float]) -> bool:
    return (
        p["fade_in"] < 0.01
        and p["fade_out"] < 0.01
        and abs(p["gain_db"]) < 0.05
        and abs(p["low_db"]) < 0.05
        and abs(p["mid_db"]) < 0.05
        and abs(p["high_db"]) < 0.05
        and p["highpass_hz"] < 10
    )


# ==================== FFmpeg ====================

def _probe_duration(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return 0.0


def _run_ffmpeg(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        lines = [l for l in (proc.stderr or "").splitlines() if l.strip()]
        raise RuntimeError("FFmpeg falló: " + (lines[-1] if lines else "error desconocido"))
    return proc


def measure_loudness(path: Path, params: dict[str, Any]) -> dict[str, float | None]:
    """Mide sonoridad integrada (LUFS) y pico real (dBTP) del tramo con el EQ aplicado,
    sin volumen ni fundidos (son justo lo que la normalización va a decidir)."""
    p = _clean_params(params, _probe_duration(path))
    chain = _filter_chain(p, with_gain_and_fades=False) + ["ebur128=peak=true"]
    proc = _run_ffmpeg(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", ",".join(chain), "-f", "null", "-"],
        timeout=180,
    )
    summary = proc.stderr.rsplit("Summary:", 1)[-1]
    m_i = re.search(r"I:\s*(-?[\d.]+|-inf)\s*LUFS", summary)
    m_p = re.search(r"Peak:\s*(-?[\d.]+|-inf)\s*dBFS", summary)

    def num(m: re.Match | None) -> float | None:
        if not m or "inf" in m.group(1):
            return None
        return float(m.group(1))

    return {"lufs": num(m_i), "true_peak": num(m_p)}


def _copy_tags(src: Path, dst: Path) -> None:
    """Pasa etiquetas y carátula del original al archivo editado."""
    ext = dst.suffix.lower()
    try:
        if ext == ".mp3":
            from mutagen.id3 import ID3, ID3NoHeaderError

            try:
                tags = ID3(src)
            except ID3NoHeaderError:
                return
            tags.save(dst, v2_version=3)
        elif ext == ".m4a":
            from mutagen.mp4 import MP4

            s, d = MP4(src), MP4(dst)
            if s.tags:
                if d.tags is None:
                    d.add_tags()
                d.tags.clear()
                d.tags.update(s.tags)
                d.save()
        elif ext == ".flac":
            from mutagen.flac import FLAC

            s, d = FLAC(src), FLAC(dst)
            d.clear()
            d.clear_pictures()
            if s.tags:
                for k, v in s.tags.items():
                    d[k] = v
            for pic in s.pictures:
                d.add_picture(pic)
            d.save()
    except Exception:
        pass  # el audio editado vale aunque no se puedan copiar las etiquetas


# ==================== Copias de seguridad ====================

def _load_index() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(BACKUP_INDEX.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_index(data: dict[str, dict[str, Any]]) -> None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_INDEX.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def has_backup(rel: str) -> bool:
    rec = _load_index().get(rel)
    return bool(rec) and (BACKUP_DIR / rec["file"]).is_file()


def apply_edit(path: Path, rel: str, params: dict[str, Any]) -> dict[str, Any]:
    """Aplica la edición sobre el archivo del Inbox (guardando antes el original)."""
    ext = path.suffix.lower()
    if ext not in _ENCODERS:
        raise ValueError(f"El formato {ext} no se puede editar todavía.")
    p = _clean_params(params, _probe_duration(path))
    lossless_cut = ext in _LOSSLESS_CUT_EXTS and _only_cut(p)

    tmp = path.with_name(f".{path.stem}.editando{ext}")
    if lossless_cut:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{p['start']:.4f}", "-to", f"{p['end']:.4f}", "-i", str(path),
            "-map", "0:a", "-c", "copy", "-map_metadata", "-1", str(tmp),
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(path),
            "-map", "0:a:0", "-af", ",".join(_filter_chain(p)), *_ENCODERS[ext],
            "-map_metadata", "-1", str(tmp),
        ]
    try:
        _run_ffmpeg(cmd)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise RuntimeError("FFmpeg no generó el archivo editado.")
        _copy_tags(path, tmp)

        # Copia del original (solo la primera vez, para poder volver siempre al original)
        index = _load_index()
        rec = index.get(rel)
        if not rec or not (BACKUP_DIR / rec["file"]).is_file():
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            backup_name = f"{uuid.uuid4().hex[:12]}{ext}"
            shutil.copy2(path, BACKUP_DIR / backup_name)
            index[rel] = {"file": backup_name, "created": time.time()}
            _save_index(index)

        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise RuntimeError("El archivo está en uso: cierra el reproductor y vuelve a intentarlo.")
                time.sleep(0.25 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)

    return {
        "ok": True,
        "mode": "lossless" if (lossless_cut or ext in _ALWAYS_LOSSLESS) else "reencode",
        "duration": round(p["end"] - p["start"], 3),
        "size_bytes": path.stat().st_size,
    }


def undo_edit(path: Path, rel: str) -> dict[str, Any]:
    index = _load_index()
    rec = index.get(rel)
    backup = BACKUP_DIR / rec["file"] if rec else None
    if not backup or not backup.is_file():
        raise ValueError("No hay copia del original para esta canción.")
    shutil.copy2(backup, path)
    backup.unlink(missing_ok=True)
    index.pop(rel, None)
    _save_index(index)
    return {"ok": True}


def clean_old_backups() -> int:
    """Borra copias de originales de más de BACKUP_MAX_DAYS días (o cuyo índice se perdió)."""
    if not BACKUP_DIR.is_dir():
        return 0
    index = _load_index()
    limit = time.time() - BACKUP_MAX_DAYS * 86400
    removed = 0
    keep: dict[str, dict[str, Any]] = {}
    for rel, rec in index.items():
        f = BACKUP_DIR / str(rec.get("file", ""))
        if float(rec.get("created", 0)) < limit:
            f.unlink(missing_ok=True)
            removed += 1
        elif f.is_file():
            keep[rel] = rec
    known = {r["file"] for r in keep.values()}
    for f in BACKUP_DIR.iterdir():
        if f.is_file() and f.name != BACKUP_INDEX.name and f.name not in known:
            f.unlink(missing_ok=True)
            removed += 1
    if keep != index:
        _save_index(keep)
    return removed
