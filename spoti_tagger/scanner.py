"""Escáner del Inbox de iCloud y de la biblioteca existente en Spotify Local Files."""

from __future__ import annotations

import ctypes
import difflib
import hashlib
import json
import os
import time
import re
import threading
import unicodedata
import zipfile
from ctypes import wintypes
from pathlib import Path
from typing import Any

import mutagen

from .audio import AUDIO_EXTENSIONS, read_audio_info
from .config import LIBRARY_INDEX_FILE
from .parser import parse_text_with_rules

ARCHIVE_EXTENSIONS = {".zip", ".rar", ".7z"}

# Atributos de Windows para archivos de iCloud / OneDrive que aún están solo en la nube
WIN_ATTR_OFFLINE = 0x1000
WIN_ATTR_RECALL_ON_OPEN = 0x00040000
WIN_ATTR_RECALL_ON_DATA_ACCESS = 0x00400000


def is_cloud_placeholder(path: Path) -> bool:
    """Detecta si un archivo de iCloud en Windows aún no está descargado localmente."""
    try:
        st = os.stat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(
            attrs & (WIN_ATTR_OFFLINE | WIN_ATTR_RECALL_ON_OPEN | WIN_ATTR_RECALL_ON_DATA_ACCESS)
        )
    except Exception:
        return False


_QUOTES_RE = re.compile("[\u2019\u2018\u00b4`'\"]")
_DATE_RE = re.compile(r"(?<![a-z0-9])\d{1,4}[./\-]\d{1,2}(?:[./\-]\d{1,4})?(?![a-z0-9])")
_ARTIST_SEP_RE = re.compile(
    r"\s+x\s+|[,;&+/]|\s+and\s+|\s+y\s+|(?<![a-z0-9])feat\.?(?=\s|$)|(?<![a-z0-9])ft\.?(?=\s|$)"
    r"|\bwith\b|\bw/|\s+vs\.?\s+"
)

_index_lock = threading.Lock()


def _ascii_lower(text: str) -> str:
    text = _QUOTES_RE.sub("", text or "")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()


def _normalize_match_key(text: str) -> str:
    text = _ascii_lower(text)
    # Quitar paréntesis/corchetes de versiones primero para no confundir títulos numéricos como "24 (Extended)"
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text).strip()
    # Quitar número de pista inicial solo si queda texto detrás
    stripped = re.sub(r"^\s*\d{1,3}[\s.\-_]+(?=[a-z0-9])", "", text)
    if stripped.strip():
        text = stripped
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return text


def split_artists(text: str) -> list[str]:
    """Separa una cadena de artistas (tags o nombre de archivo) en nombres normalizados únicos."""
    if not text:
        return []
    text = _ascii_lower(text)
    text = re.sub(r"[()\[\]{}]", " ", text)
    text = _DATE_RE.sub(",", text)
    out: list[str] = []
    for part in _ARTIST_SEP_RE.split(text):
        name = re.sub(r"[^a-z0-9]+", " ", part or "").strip()
        if len(name) < 2 or not re.search(r"[a-z]", name):
            continue
        if name not in out:
            out.append(name)
    return out


def _track_artist_names(artist: str, album_artist: str, stem: str) -> list[str]:
    names = split_artists(artist)
    for n in split_artists(album_artist):
        if n not in names:
            names.append(n)
    if " - " in stem:
        for n in split_artists(stem.split(" - ", 1)[0]):
            if n not in names:
                names.append(n)
    return names


def _read_library_tags(path: Path) -> dict[str, Any]:
    entry = {"title": "", "artist": "", "album_artist": "", "album": "", "year": "", "genre": "", "duration": 0.0}
    try:
        f = mutagen.File(str(path), easy=True)
        if f is None:
            return entry

        def first(key: str) -> str:
            try:
                val = f.get(key) if f.tags is not None else None
            except Exception:
                return ""
            if isinstance(val, (list, tuple)):
                val = val[0] if val else ""
            return str(val or "").strip()

        entry["title"] = first("title")
        entry["artist"] = first("artist")
        entry["album_artist"] = first("albumartist")
        entry["album"] = first("album")
        entry["year"] = first("date")[:4]
        entry["genre"] = first("genre")
        if getattr(f, "info", None) is not None:
            entry["duration"] = round(float(getattr(f.info, "length", 0.0) or 0.0), 2)
    except Exception:
        pass
    return entry


def _load_library_index() -> dict[str, Any]:
    try:
        data = json.loads(LIBRARY_INDEX_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_library_index(index: dict[str, Any]) -> None:
    with _index_lock:
        try:
            LIBRARY_INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = LIBRARY_INDEX_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, LIBRARY_INDEX_FILE)
        except Exception:
            pass


def scan_spotify_library(spotify_dir: Path) -> dict[str, Any]:
    """Lista carpetas de álbum existentes y todos los archivos en Spotify para detectar variantes."""
    if not spotify_dir.exists():
        return {"exists": False, "album_folders": [], "tracks": [], "total_tracks": 0}

    album_folders: list[str] = []
    tracks: list[dict[str, Any]] = []
    old_index = _load_library_index()
    new_index: dict[str, Any] = {}
    changed = False

    def add_track(path: Path, folder: str) -> None:
        nonlocal changed
        try:
            st = path.stat()
            sz, mtime_ns = st.st_size, st.st_mtime_ns
        except Exception:
            sz, mtime_ns = 0, 0
        rel = str(path.relative_to(spotify_dir))
        entry = old_index.get(rel)
        # "year" se añadió después: las entradas viejas sin ese campo se releen una vez
        if not (
            isinstance(entry, dict)
            and entry.get("size") == sz
            and entry.get("mtime_ns") == mtime_ns
            and "year" in entry
        ):
            entry = {"size": sz, "mtime_ns": mtime_ns, **_read_library_tags(path)}
            changed = True
        new_index[rel] = entry
        stem = path.stem
        match_key = _normalize_match_key(stem)
        tracks.append(
            {
                "name": path.name,
                "stem": stem,
                "folder": folder,
                "rel_path": rel,
                "size_bytes": sz,
                "match_key": match_key,
                "title": entry.get("title", ""),
                "artist": entry.get("artist", ""),
                "album_artist": entry.get("album_artist", ""),
                "album": entry.get("album", ""),
                "year": entry.get("year", ""),
                "genre": entry.get("genre", ""),
                "duration": float(entry.get("duration") or 0.0),
                "title_key": _normalize_match_key(entry.get("title") or "") or match_key,
                "artist_names": _track_artist_names(
                    entry.get("artist", ""), entry.get("album_artist", ""), stem
                ),
            }
        )

    try:
        for entry in sorted(spotify_dir.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir():
                album_folders.append(entry.name)
                for sub in entry.rglob("*"):
                    if sub.is_file() and sub.suffix.lower() in AUDIO_EXTENSIONS:
                        add_track(sub, entry.name)
            elif entry.is_file() and entry.suffix.lower() in AUDIO_EXTENSIONS:
                add_track(entry, "")
    except Exception:
        pass

    if changed or set(old_index) != set(new_index):
        _save_library_index(new_index)

    return {
        "exists": True,
        "album_folders": album_folders,
        "tracks": tracks,
        "total_tracks": len(tracks),
    }


def _contains_words(haystack: str, needle: str) -> bool:
    return f" {needle} " in f" {haystack} "


def _title_score(q: str, keys: tuple[str, ...]) -> float:
    best = 0.0
    for k in keys:
        if not k:
            continue
        if q == k:
            return 1.0
        if (len(q) >= 4 and _contains_words(k, q)) or (len(k) >= 4 and _contains_words(q, k)):
            best = max(best, 0.8)
            continue
        if best >= 0.8:
            continue
        la, lb = len(q), len(k)
        if abs(la - lb) > 0.4 * max(la, lb):
            continue
        sm = difflib.SequenceMatcher(None, q, k)
        if sm.real_quick_ratio() < 0.85 or sm.quick_ratio() < 0.85:
            continue
        ratio = sm.ratio()
        if ratio >= 0.85:
            best = max(best, ratio * 0.8)
    return best


def _artist_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 3 and len(b) >= 3:
        return _contains_words(b, a) or _contains_words(a, b)
    return False


def _variant_dict(
    tr: dict[str, Any], score: float, reasons: list[str], audio_sim: float = 0.0
) -> dict[str, Any]:
    return {
        "audio_sim": round(float(audio_sim), 3),
        "name": tr["name"],
        "folder": tr["folder"] or "Raíz",
        "rel_path": tr["rel_path"],
        "size_bytes": tr.get("size_bytes", 0),
        "title": tr.get("title", ""),
        "artist": tr.get("artist", ""),
        "score": int(round(score)),
        "reasons": reasons,
    }


def find_existing_variants(
    title: str,
    spotify_tracks: list[dict[str, Any]],
    artist: str = "",
    raw_name: str = "",
    duration: float = 0.0,
    limit: int = 8,
    audio_matches: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Busca en la biblioteca de Spotify canciones que coincidan por título, artistas y duración
    (y, si se pasa `audio_matches` rel_path -> similitud, por huella acústica)."""
    audio_matches = audio_matches or {}
    q_title = _normalize_match_key(title or "")
    if len(q_title) < 2:
        q_title = ""
    q_artists = split_artists(artist)
    for n in split_artists(raw_name):
        if n not in q_artists:
            q_artists.append(n)
    duration = float(duration or 0.0)
    if not q_title and not q_artists and duration <= 0 and not audio_matches:
        return []

    scored: list[tuple[float, int, dict[str, Any], list[str], float]] = []
    for i, tr in enumerate(spotify_tracks):
        t_score = 0.0
        if q_title:
            t_score = _title_score(q_title, (tr.get("title_key") or "", tr.get("match_key") or ""))

        # Por nº de artistas que coinciden (no fracción: los nombres de archivo traen ruido tipo "pbc", "rk")
        a_score = 0.0
        hits = 0
        names = tr.get("artist_names") or []
        if q_artists and names:
            hits = sum(1 for qa in q_artists if any(_artist_match(qa, n) for n in names))
            a_score = 1.0 if hits >= 2 else (0.5 if hits == 1 else 0.0)

        d_score = 0.0
        tdur = tr.get("duration") or 0.0
        if duration > 0 and tdur > 0:
            diff = abs(duration - tdur)
            d_score = 1.0 if diff <= 1.5 else (0.5 if diff <= 4 else 0.0)

        a_sim = float(audio_matches.get(tr.get("rel_path", ""), 0.0))
        include = (
            a_sim >= 0.35
            or t_score >= 0.8
            or (a_score > 0 and d_score >= 0.5)
            or (t_score > 0 and (a_score > 0 or d_score > 0))
            or hits >= 2  # dos o más artistas en común
        )
        if not include:
            continue

        reasons: list[str] = []
        if a_sim >= 0.80:
            reasons.append(f"audio {round(a_sim * 100)}%")
        elif a_sim >= 0.35:
            reasons.append(f"audio parecido {round(a_sim * 100)}%")
        if t_score >= 0.8:
            reasons.append("título")
        elif t_score > 0:
            reasons.append("título parecido")
        if a_score > 0:
            reasons.append("artista")
        if d_score >= 1.0:
            reasons.append("duración")
        elif d_score > 0:
            reasons.append("duración ±4s")

        score = 60 * t_score + 25 * a_score + 30 * d_score
        if a_sim >= 0.80:
            score += 70 * a_sim
        elif a_sim >= 0.35:
            score += 40 * a_sim
        scored.append((score, i, tr, reasons, a_sim))

    scored.sort(key=lambda x: (-x[0], x[1]))
    return [_variant_dict(tr, sc, rs, asim) for sc, _, tr, rs, asim in scored[:limit]]


def scan_inbox(inbox_dir: Path, spotify_dir: Path) -> dict[str, Any]:
    """Escanea el Inbox de iCloud (archivos sueltos, subcarpetas y ZIPs) y detecta los que ya están en Spotify."""
    if not inbox_dir.exists():
        return {
            "exists": False,
            "inbox_dir": str(inbox_dir),
            "items": [],
            "archives": [],
            "folders": [],
            "already_in_spotify_count": 0,
        }

    lib = scan_spotify_library(spotify_dir)
    spotify_tracks = lib["tracks"]
    spotify_by_name: dict[str, list[dict[str, Any]]] = {}
    spotify_by_size: dict[int, list[dict[str, Any]]] = {}
    spotify_stems: set[str] = set()
    for t in spotify_tracks:
        spotify_by_name.setdefault(t["name"].lower(), []).append(t)
        if t.get("size_bytes", 0) > 0:
            spotify_by_size.setdefault(t["size_bytes"], []).append(t)
        spotify_stems.add(t["stem"].lower())
    spotify_folder_keys = {_normalize_match_key(f) for f in lib["album_folders"]}

    items: list[dict[str, Any]] = []
    archives: list[dict[str, Any]] = []
    folders_set: set[str] = set()
    already_count = 0
    exact_duplicate_count = 0
    exact_duplicate_bytes = 0

    for root, dirs, files in os.walk(inbox_dir):
        dirs.sort(key=str.lower)
        files.sort(key=str.lower)
        root_path = Path(root)
        rel_dir = "" if root_path == inbox_dir else str(root_path.relative_to(inbox_dir))

        for fname in files:
            fpath = root_path / fname
            ext = fpath.suffix.lower()

            if ext in ARCHIVE_EXTENSIONS:
                cloud_only = is_cloud_placeholder(fpath)
                try:
                    size_bytes = fpath.stat().st_size
                except Exception:
                    size_bytes = 0
                zip_key = re.sub(r"\b(?:mp3|flac|wav|m4a|sessions)\b", "", _normalize_match_key(fpath.stem)).strip()
                archives.append(
                    {
                        "id": str(fpath.relative_to(inbox_dir)),
                        "filename": fname,
                        "ext": ext,
                        "subfolder": rel_dir,
                        "size_bytes": size_bytes,
                        "cloud_only": cloud_only,
                        "can_extract": ext == ".zip",
                        "likely_in_spotify": bool(
                            len(zip_key) >= 4
                            and any(zip_key in fk or fk in zip_key for fk in spotify_folder_keys if len(fk) >= 4)
                        ),
                    }
                )
                continue

            if ext not in AUDIO_EXTENSIONS:
                continue

            if rel_dir:
                folders_set.add(rel_dir)

            cloud_only = is_cloud_placeholder(fpath)
            try:
                size_bytes = fpath.stat().st_size
                mtime = fpath.stat().st_mtime
            except Exception:
                size_bytes = 0
                mtime = 0.0

            # Evita forzar descarga masiva de iCloud al listar; si está local, lee tags embebidos
            existing_tags = {} if cloud_only else read_audio_info(fpath)
            parsed = parse_text_with_rules(
                raw_input=fname,
                folder_hint=rel_dir,
                existing_tags=existing_tags,
            )

            dest_mode = "album" if (rel_dir or parsed.get("album")) else "root"
            dest_folder = parsed.get("album") or (Path(rel_dir).name if rel_dir else "")

            # Detección en 2 niveles:
            # 1) "exact": mismo nombre + mismo tamaño exacto en bytes (100% copia idéntica sin bajar de iCloud)
            # 2) "name_only": mismo nombre o stem, pero distinto tamaño (puede llevar carátula o ser otra versión)
            duplicate_kind = "none"
            duplicate_match = ""
            name_matches = spotify_by_name.get(fname.lower(), [])
            if name_matches:
                exact_sz = next((m for m in name_matches if size_bytes > 0 and m.get("size_bytes") == size_bytes), None)
                if exact_sz:
                    duplicate_kind = "exact"
                    duplicate_match = exact_sz["rel_path"]
                else:
                    duplicate_kind = "name_only"
                    duplicate_match = name_matches[0]["rel_path"]
            elif fpath.stem.lower() in spotify_stems:
                duplicate_kind = "name_only"

            already_in_spotify = duplicate_kind == "exact"
            if duplicate_kind == "exact":
                already_count += 1
                exact_duplicate_count += 1
                exact_duplicate_bytes += size_bytes

            variants = find_existing_variants(
                title=parsed.get("title") or fpath.stem,
                spotify_tracks=spotify_tracks,
                artist=parsed.get("artist") or "",
                raw_name=fpath.stem,
                duration=float(existing_tags.get("duration") or 0.0),
            )
            # Asegura que el archivo coincidente exacto o por nombre aparezca siempre en el comparador A/B
            if duplicate_match and not any(v["rel_path"] == duplicate_match for v in variants):
                m_obj = next((t for t in spotify_tracks if t["rel_path"] == duplicate_match), None)
                if m_obj:
                    variants.insert(
                        0,
                        {
                            "name": m_obj["name"],
                            "folder": m_obj["folder"] or "Raíz",
                            "rel_path": m_obj["rel_path"],
                            "size_bytes": m_obj.get("size_bytes", 0),
                            "title": m_obj.get("title", ""),
                            "artist": m_obj.get("artist", ""),
                            "score": 100,
                            "reasons": ["mismo archivo"],
                        },
                    )

            items.append(
                {
                    "id": str(fpath.relative_to(inbox_dir)),
                    "path": str(fpath),
                    "filename": fname,
                    "ext": ext,
                    "subfolder": rel_dir,
                    "size_bytes": size_bytes,
                    "mtime": mtime,
                    "cloud_only": cloud_only,
                    "needs_convert": ext not in (".mp3", ".m4a"),
                    "already_in_spotify": already_in_spotify,
                    "duplicate_kind": duplicate_kind,
                    "duplicate_match": duplicate_match,
                    "duration": existing_tags.get("duration", 0.0),
                    "bitrate": existing_tags.get("bitrate", 0),
                    "has_embedded_cover": bool(existing_tags.get("has_cover", False)),
                    "suggested": {
                        **parsed,
                        "dest_mode": dest_mode,
                        "dest_folder": dest_folder,
                    },
                    "existing_variants": variants,
                }
            )

    return {
        "exists": True,
        "inbox_dir": str(inbox_dir),
        "items": items,
        "archives": archives,
        "folders": sorted(folders_set, key=str.lower),
        "already_in_spotify_count": already_count,
        "exact_duplicate_count": exact_duplicate_count,
        "exact_duplicate_bytes": exact_duplicate_bytes,
        "spotify_folders": lib["album_folders"],
        "spotify_total_tracks": lib["total_tracks"],
    }


def _send_to_recycle_bin(paths: list[Path]) -> bool:
    """Envía una lista de rutas a la Papelera de reciclaje de Windows (reversible)."""
    if not paths:
        return True
    if os.name != "nt":
        for p in paths:
            p.unlink(missing_ok=True)
        return True

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    # pFrom debe terminar en doble nulo (\0\0)
    joined = "\0".join(str(p) for p in paths) + "\0\0"
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = joined
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted


def trash_files_safely(paths: list[Path], root_dir: Path) -> dict[str, Any]:
    """Envía archivos concretos a la Papelera de reciclaje y limpia carpetas que queden vacías."""
    existing = [p for p in paths if p.exists() and p.is_file()]
    if not existing:
        return {"ok": True, "removed_files": 0, "removed_folders": 0, "freed_bytes": 0}

    freed_bytes = 0
    for p in existing:
        try:
            freed_bytes += p.stat().st_size
        except Exception:
            pass

    # Si un archivo sigue abierto (p. ej. el reproductor aún lo estaba leyendo), reintentar unos instantes
    ok = False
    for attempt in range(6):
        ok = _send_to_recycle_bin([p for p in existing if p.exists()])
        if ok and not any(p.exists() for p in existing):
            break
        time.sleep(0.25 * (attempt + 1))
    if any(p.exists() for p in existing):
        raise RuntimeError("Windows no pudo mover el archivo a la Papelera (puede que esté en uso)")

    removed_folders = 0
    root_resolved = root_dir.resolve()
    for root, dirs, files in os.walk(root_resolved, topdown=False):
        root_p = Path(root)
        if root_p == root_resolved:
            continue
        try:
            if not any(root_p.iterdir()):
                root_p.rmdir()
                removed_folders += 1
        except Exception:
            pass

    return {
        "ok": True,
        "removed_files": len(existing),
        "removed_folders": removed_folders,
        "freed_bytes": freed_bytes,
    }


def clean_exact_duplicates(inbox_dir: Path, spotify_dir: Path) -> dict[str, Any]:
    """Envía a la Papelera SOLO los archivos del Inbox con nombre y tamaño exactos en Spotify."""
    scan = scan_inbox(inbox_dir, spotify_dir)
    if not scan.get("exists"):
        raise FileNotFoundError(f"Carpeta Inbox no encontrada: {inbox_dir}")

    exact_paths = [
        Path(it["path"])
        for it in scan["items"]
        if it.get("duplicate_kind") == "exact" and Path(it["path"]).exists()
    ]
    freed_bytes = sum(
        int(it.get("size_bytes") or 0)
        for it in scan["items"]
        if it.get("duplicate_kind") == "exact"
    )

    if not exact_paths:
        return {"ok": True, "removed_files": 0, "removed_folders": 0, "freed_bytes": 0}

    ok = _send_to_recycle_bin(exact_paths)
    if not ok:
        raise RuntimeError("Windows no pudo mover algunos archivos a la Papelera.")

    # Borrar subcarpetas del Inbox que hayan quedado totalmente vacías
    removed_folders = 0
    for root, dirs, files in os.walk(inbox_dir, topdown=False):
        root_p = Path(root)
        if root_p == inbox_dir:
            continue
        try:
            if not any(root_p.iterdir()):
                root_p.rmdir()
                removed_folders += 1
        except Exception:
            pass

    return {
        "ok": True,
        "removed_files": len(exact_paths),
        "removed_folders": removed_folders,
        "freed_bytes": freed_bytes,
    }


def extract_zip_safely(zip_path: Path) -> dict[str, Any]:
    """Descomprime un .zip en una subcarpeta segura junto al archivo original (sin sobrescribir fuera)."""
    if zip_path.suffix.lower() != ".zip":
        raise ValueError("Solo se pueden descomprimir automáticamente archivos .zip.")
    if not zip_path.exists():
        raise FileNotFoundError(f"No se encontró el archivo: {zip_path}")

    target_dir = (zip_path.parent / zip_path.stem).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    extracted_files = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            # Ignorar metadatos basura de macOS (__MACOSX)
            if "__MACOSX" in member.filename or Path(member.filename).name.startswith("._"):
                continue
            dest = (target_dir / member.filename).resolve()
            try:
                dest.relative_to(target_dir)
            except ValueError:
                continue  # Protege contra zip-slip
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src_f, open(dest, "wb") as dst_f:
                while chunk := src_f.read(1024 * 256):
                    dst_f.write(chunk)
            extracted_files += 1

    return {
        "ok": True,
        "target_dir": str(target_dir),
        "folder_name": target_dir.name,
        "extracted_files": extracted_files,
    }
