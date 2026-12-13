"""Gestión de configuración y presets de Eras / Álbumes."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
COVERS_DIR = DATA_DIR / "covers"
CONFIG_FILE = DATA_DIR / "config.json"
PRESETS_FILE = DATA_DIR / "presets.json"
EXPORTED_FILE = DATA_DIR / "exported.json"
LIBRARY_INDEX_FILE = DATA_DIR / "library_index.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "inbox_dir": str(Path.home() / "Music" / "Inbox"),
    "spotify_dir": str(Path.home() / "Music" / "Spotify Local Files"),
    "file_action": "copy",  # "copy" (seguro) o "move" (limpia el inbox)
    "convert_non_mp3": True,  # Convierte flac/wav/opus/webm/ogg -> mp3 320k sin tocar dinámicos
    "keep_m4a": True,  # Si es .m4a compatible, mantenerlo sin recodificar
    "version_format": "parens",  # "parens" -> Tema (v2), "brackets" -> Tema [v2], "filename_only"
    "filename_template": "{artist} - {title}",  # Soporta {track}, {artist}, {title}
    "include_track_in_filename": False,
    "auto_square_cover": True,
    "cover_max_size": 1000,
    "ai_enabled": False,  # Botón activable preparado para el futuro (Ollama / Qwen)
    "ai_provider": "ollama",
    "ai_base_url": "http://localhost:11434",
    "ai_model": "qwen2.5:7b",
}


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict[str, Any]:
    ensure_data_dirs()
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    else:
        save_config(cfg)
    return cfg


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    ensure_data_dirs()
    cfg = load_config() if CONFIG_FILE.exists() else dict(DEFAULT_CONFIG)
    for k, v in updates.items():
        if k in DEFAULT_CONFIG:
            cfg[k] = v
    CONFIG_FILE.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cfg


def load_presets() -> list[dict[str, Any]]:
    ensure_data_dirs()
    if not PRESETS_FILE.exists():
        PRESETS_FILE.write_text("[]", encoding="utf-8")
        return []
    try:
        data = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_presets(presets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ensure_data_dirs()
    PRESETS_FILE.write_text(
        json.dumps(presets, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return presets


def upsert_preset(preset_data: dict[str, Any]) -> dict[str, Any]:
    presets = load_presets()
    preset_id = preset_data.get("id") or str(uuid.uuid4())[:8]
    entry = {
        "id": preset_id,
        "name": (preset_data.get("name") or preset_data.get("album") or "Sin nombre").strip(),
        "artist": (preset_data.get("artist") or "").strip(),
        "album_artist": (preset_data.get("album_artist") or "").strip(),
        "album": (preset_data.get("album") or "").strip(),
        "year": str(preset_data.get("year") or "").strip(),
        "genre": (preset_data.get("genre") or "").strip(),
        "dest_mode": preset_data.get("dest_mode") or "album",  # "album" | "root"
        "dest_folder": (preset_data.get("dest_folder") or "").strip(),
        "cover_id": preset_data.get("cover_id") or "",
    }
    updated = False
    for idx, existing in enumerate(presets):
        if existing.get("id") == preset_id:
            presets[idx] = entry
            updated = True
            break
    if not updated:
        presets.append(entry)
    save_presets(presets)
    return entry


def delete_preset(preset_id: str) -> bool:
    presets = load_presets()
    new_presets = [p for p in presets if p.get("id") != preset_id]
    if len(new_presets) == len(presets):
        return False
    save_presets(new_presets)
    return True


# ==================== Registro de canciones del Inbox ya guardadas en Spotify ====================

def load_exported() -> dict[str, Any]:
    try:
        return json.loads(EXPORTED_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def unmark_exported(rels: list[str]) -> None:
    """Olvida los registros de guardado de los `rels` indicados."""
    ensure_data_dirs()
    data = load_exported()
    for r in rels:
        data.pop(r, None)
    EXPORTED_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def mark_exported(rel: str, size_bytes: int, output_path: str) -> None:
    """Recuerda que el archivo del Inbox `rel` (con ese tamaño) ya se guardó en `output_path`."""
    ensure_data_dirs()
    data = load_exported()
    data[rel] = {"size": int(size_bytes), "output_path": output_path}
    EXPORTED_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
