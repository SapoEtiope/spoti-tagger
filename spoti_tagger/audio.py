"""Lectura/escritura de metadatos de audio y conversión segura con FFmpeg (sin tocar dinámicos)."""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

# Evita que cada llamada a ffmpeg/yt-dlp abra una ventana de CMD (la app corre sin consola con pythonw)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

import mutagen
from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    ID3NoHeaderError,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TRCK,
)
from mutagen.mp4 import MP4, MP4Cover

from .covers import decode_data_url, fetch_remote_image, get_cover_path, process_cover_bytes

AUDIO_EXTENSIONS = {
    ".mp3",
    ".m4a",
    ".mp4",
    ".flac",
    ".wav",
    ".ogg",
    ".opus",
    ".webm",
    ".aac",
    ".wma",
    ".aiff",
    ".aif",
}

INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str) -> str:
    cleaned = INVALID_WIN_CHARS.sub("", name)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip().rstrip(".")
    return cleaned or "Sin titulo"


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


# Serializa la elección del nombre de destino cuando se exporta en paralelo (evita que dos hilos usen el mismo)
_DST_LOCK = threading.Lock()
_RESERVED: set[Path] = set()  # nombres de destino en uso por exportaciones en curso


def _part_path(dst: Path) -> Path:
    """Archivo temporal junto al destino, con extensión que Spotify no indexa."""
    return dst.with_name(f".{dst.name}.part")


def _publish(tmp: Path, dst: Path) -> None:
    """Sustituye dst por tmp de forma atómica, para que Spotify nunca vea un archivo a medias."""
    for attempt in range(6):
        try:
            os.replace(tmp, dst)
            return
        except PermissionError:
            if attempt == 5:
                raise RuntimeError("El archivo está en uso: cierra Spotify o el reproductor y vuelve a intentarlo.")
            time.sleep(0.25 * (attempt + 1))

_PEAKS_CACHE: dict[tuple, dict] = {}
_PEAKS_CACHE_MAX = 300
_PEAKS_RATE = 4000


def compute_peaks(path: Path, buckets: int = 200) -> dict:
    """Devuelve picos normalizados (0..1) por tramo y la duración en segundos."""
    import array

    path = Path(path)
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size, buckets)
    cached = _PEAKS_CACHE.get(key)
    if cached is not None:
        return cached
    if not has_ffmpeg():
        raise RuntimeError("ffmpeg no está disponible.")
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path),
             "-vn", "-ac", "1", "-ar", str(_PEAKS_RATE), "-f", "s16le", "-"],
            capture_output=True, timeout=60, creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ffmpeg tardó demasiado.") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("ffmpeg no pudo decodificar el audio.")
    data = proc.stdout
    if len(data) % 2:
        data = data[:-1]
    samples = array.array("h")
    samples.frombytes(data)
    n = len(samples)
    if n == 0:
        raise RuntimeError("Audio vacío.")
    peaks: list[float] = []
    for i in range(buckets):
        chunk = samples[i * n // buckets:(i + 1) * n // buckets]
        if len(chunk) == 0:
            peaks.append(0.0)
        else:
            peaks.append(max(max(chunk), -min(chunk)) / 32768)
    top = max(peaks)
    if top > 0:
        peaks = [p / top for p in peaks]
    result = {"peaks": [round(p, 3) for p in peaks], "duration": n / _PEAKS_RATE}
    if len(_PEAKS_CACHE) >= _PEAKS_CACHE_MAX:
        _PEAKS_CACHE.pop(next(iter(_PEAKS_CACHE)))
    _PEAKS_CACHE[key] = result
    return result


def _first_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return str(val[0]) if val else ""
    return str(val)


def read_audio_info(file_path: Path) -> dict[str, Any]:
    """Lee metadatos básicos, duración y si tiene carátula embebida."""
    info: dict[str, Any] = {
        "title": "",
        "artist": "",
        "album_artist": "",
        "album": "",
        "year": "",
        "track_number": "",
        "genre": "",
        "comment": "",
        "duration": 0.0,
        "bitrate": 0,
        "has_cover": False,
    }

    try:
        audio = mutagen.File(str(file_path))
        if audio is None:
            return info

        if hasattr(audio, "info") and audio.info is not None:
            info["duration"] = round(float(getattr(audio.info, "length", 0.0) or 0.0), 1)
            info["bitrate"] = int(getattr(audio.info, "bitrate", 0) or 0)

        ext = file_path.suffix.lower()
        if ext == ".mp3":
            tags = audio.tags
            if tags:
                info["title"] = _first_str(tags.get("TIT2"))
                info["artist"] = _first_str(tags.get("TPE1"))
                info["album_artist"] = _first_str(tags.get("TPE2"))
                info["album"] = _first_str(tags.get("TALB"))
                info["year"] = _first_str(tags.get("TDRC") or tags.get("TYER"))[:4]
                trck = _first_str(tags.get("TRCK"))
                info["track_number"] = trck.split("/")[0].strip() if trck else ""
                info["genre"] = _first_str(tags.get("TCON"))
                comms = tags.getall("COMM") if hasattr(tags, "getall") else []
                if comms:
                    info["comment"] = _first_str(comms[0].text)
                apics = tags.getall("APIC") if hasattr(tags, "getall") else []
                info["has_cover"] = len(apics) > 0
        elif ext in (".m4a", ".mp4"):
            tags = audio.tags or {}
            info["title"] = _first_str(tags.get("\xa9nam"))
            info["artist"] = _first_str(tags.get("\xa9ART"))
            info["album_artist"] = _first_str(tags.get("aART"))
            info["album"] = _first_str(tags.get("\xa9alb"))
            info["year"] = _first_str(tags.get("\xa9day"))[:4]
            trkn = tags.get("trkn")
            if trkn and isinstance(trkn, list) and trkn[0]:
                info["track_number"] = str(trkn[0][0])
            info["genre"] = _first_str(tags.get("\xa9gen"))
            info["comment"] = _first_str(tags.get("\xa9cmt"))
            info["has_cover"] = bool(tags.get("covr"))
        else:
            # FLAC / OGG / OPUS / WAV
            easy = mutagen.File(str(file_path), easy=True)
            if easy and easy.tags:
                info["title"] = _first_str(easy.tags.get("title"))
                info["artist"] = _first_str(easy.tags.get("artist"))
                info["album_artist"] = _first_str(easy.tags.get("albumartist"))
                info["album"] = _first_str(easy.tags.get("album"))
                info["year"] = _first_str(easy.tags.get("date"))[:4]
                tr = _first_str(easy.tags.get("tracknumber"))
                info["track_number"] = tr.split("/")[0].strip() if tr else ""
                info["genre"] = _first_str(easy.tags.get("genre"))
            if hasattr(audio, "pictures") and audio.pictures:
                info["has_cover"] = True
    except Exception:
        pass

    return info


def extract_embedded_cover(file_path: Path) -> tuple[bytes, str] | None:
    """Devuelve (bytes, mime) de la carátula embebida si existe."""
    try:
        audio = mutagen.File(str(file_path))
        if audio is None:
            return None
        ext = file_path.suffix.lower()
        if ext == ".mp3" and audio.tags:
            apics = audio.tags.getall("APIC")
            if apics:
                return bytes(apics[0].data), apics[0].mime or "image/jpeg"
        elif ext in (".m4a", ".mp4") and audio.tags:
            covr = audio.tags.get("covr")
            if covr:
                c = covr[0]
                mime = "image/png" if getattr(c, "imageformat", None) == MP4Cover.FORMAT_PNG else "image/jpeg"
                return bytes(c), mime
        elif hasattr(audio, "pictures") and audio.pictures:
            pic = audio.pictures[0]
            return bytes(pic.data), pic.mime or "image/jpeg"
    except Exception:
        pass
    return None


def format_display_title(
    title: str,
    featured: str = "",
    version: str = "",
    version_format: str = "parens",
) -> str:
    """Construye el título limpio para Spotify incluyendo feat y versión."""
    out = title.strip()
    feat = featured.strip()
    ver = version.strip()

    if feat and f"feat." not in out.lower() and f"ft." not in out.lower():
        out = f"{out} (feat. {feat})"

    if ver and version_format != "filename_only":
        if version_format == "brackets":
            out = f"{out} [{ver}]"
        else:
            out = f"{out} ({ver})"

    return out


def build_output_filename(
    artist: str,
    title: str,
    featured: str = "",
    version: str = "",
    track_number: str = "",
    version_format: str = "parens",
    include_track: bool = False,
    ext: str = ".mp3",
) -> str:
    display_title = format_display_title(
        title=title,
        featured=featured,
        version=version,
        version_format="parens" if version_format == "filename_only" else version_format,
    )
    parts: list[str] = []
    if include_track and track_number.strip().isdigit():
        parts.append(f"{int(track_number.strip()):02d}")
    if artist.strip():
        base = f"{artist.strip()} - {display_title}"
    else:
        base = display_title
    if parts:
        base = f"{parts[0]} {base}"
    return f"{sanitize_filename(base)}{ext}"


def _convert_to_mp3_320(src: Path, dst: Path) -> None:
    """Convierte audio incompatible a MP3 320kbps CBR sin aplicar normalización ni tocar dinámicos."""
    if not has_ffmpeg():
        raise RuntimeError(
            "FFmpeg no está disponible en el PATH para convertir este formato a MP3."
        )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src),
        "-vn",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "320k",
        "-map_metadata",
        "-1",
        "-f",
        "mp3",
        str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError(f"Error de FFmpeg al convertir: {proc.stderr.strip() or proc.stdout.strip()}")


def _write_mp3_tags(dst: Path, tags: dict[str, str], cover_bytes: bytes | None) -> None:
    try:
        id3 = ID3(str(dst))
    except ID3NoHeaderError:
        id3 = ID3()

    # Limpia comentarios basura y carátulas antiguas
    id3.delall("COMM")
    id3.delall("APIC")

    if tags.get("title"):
        id3["TIT2"] = TIT2(encoding=3, text=tags["title"])
    if tags.get("artist"):
        id3["TPE1"] = TPE1(encoding=3, text=tags["artist"])
    if tags.get("album_artist"):
        id3["TPE2"] = TPE2(encoding=3, text=tags["album_artist"])
    if tags.get("album"):
        id3["TALB"] = TALB(encoding=3, text=tags["album"])
    if tags.get("year"):
        id3["TDRC"] = TDRC(encoding=3, text=tags["year"])
    if tags.get("track_number"):
        id3["TRCK"] = TRCK(encoding=3, text=tags["track_number"])
    if tags.get("genre"):
        id3["TCON"] = TCON(encoding=3, text=tags["genre"])
    if tags.get("comment"):
        id3.add(COMM(encoding=3, lang="spa", desc="", text=tags["comment"]))

    if cover_bytes:
        id3.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # Front cover
                desc="Cover",
                data=cover_bytes,
            )
        )

    # ID3v2.3 es el estándar más compatible con Spotify Local Files en Windows e iOS
    id3.save(str(dst), v2_version=3)


def _write_m4a_tags(dst: Path, tags: dict[str, str], cover_bytes: bytes | None) -> None:
    mp4 = MP4(str(dst))
    if mp4.tags is None:
        mp4.add_tags()
    if tags.get("title"):
        mp4["\xa9nam"] = [tags["title"]]
    if tags.get("artist"):
        mp4["\xa9ART"] = [tags["artist"]]
    if tags.get("album_artist"):
        mp4["aART"] = [tags["album_artist"]]
    if tags.get("album"):
        mp4["\xa9alb"] = [tags["album"]]
    if tags.get("year"):
        mp4["\xa9day"] = [tags["year"]]
    if tags.get("track_number") and tags["track_number"].isdigit():
        mp4["trkn"] = [(int(tags["track_number"]), 0)]
    if tags.get("genre"):
        mp4["\xa9gen"] = [tags["genre"]]
    if tags.get("comment"):
        mp4["\xa9cmt"] = [tags["comment"]]
    if cover_bytes:
        mp4["covr"] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
    mp4.save()


def resolve_cover_bytes(
    src_path: Path,
    payload: dict[str, Any],
    config: dict[str, Any],
) -> bytes | None:
    """Resuelve la carátula final desde base64, preset cover_id, URL remota o embebida."""
    auto_square = bool(config.get("auto_square_cover", True))
    max_size = int(config.get("cover_max_size", 1000) or 1000)

    cover_data_url = payload.get("cover_data_url") or ""
    cover_id = payload.get("cover_id") or ""
    cover_url = payload.get("cover_url") or ""
    keep_embedded = bool(payload.get("keep_embedded_cover", True))

    if cover_data_url:
        return process_cover_bytes(decode_data_url(cover_data_url), auto_square=auto_square, max_size=max_size)
    if cover_id:
        p = get_cover_path(cover_id)
        if p:
            return process_cover_bytes(p.read_bytes(), auto_square=auto_square, max_size=max_size)
    if cover_url:
        return fetch_remote_image(cover_url, auto_square=auto_square, max_size=max_size)
    if keep_embedded:
        emb = extract_embedded_cover(src_path)
        if emb:
            return process_cover_bytes(emb[0], auto_square=auto_square, max_size=max_size)
    return None


def export_track_to_spotify(
    src_path: Path,
    payload: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Convierte (solo si hace falta), escribe metadatos + cover y guarda en <spotify_dir>."""
    if not src_path.exists():
        raise FileNotFoundError(f"No se encontró el archivo original: {src_path}")

    spotify_dir = Path(config["spotify_dir"])
    if not spotify_dir.exists():
        spotify_dir.mkdir(parents=True, exist_ok=True)

    dest_mode = payload.get("dest_mode") or "root"  # "root" | "album"
    dest_folder = sanitize_filename(payload.get("dest_folder") or payload.get("album") or "")
    if dest_mode == "album" and dest_folder:
        target_dir = spotify_dir / dest_folder
        target_dir.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = spotify_dir

    src_ext = src_path.suffix.lower()
    convert_non_mp3 = bool(config.get("convert_non_mp3", True))
    keep_m4a = bool(config.get("keep_m4a", True))

    needs_convert = False
    if src_ext == ".mp3":
        out_ext = ".mp3"
    elif src_ext == ".m4a" and keep_m4a:
        out_ext = ".m4a"
    elif convert_non_mp3:
        out_ext = ".mp3"
        needs_convert = True
    else:
        out_ext = src_ext

    title = (payload.get("title") or "").strip() or src_path.stem
    artist = (payload.get("artist") or "").strip()
    featured = (payload.get("featured") or "").strip()
    version = (payload.get("version") or "").strip()
    album = (payload.get("album") or "").strip()
    album_artist = (payload.get("album_artist") or "").strip() or artist
    year = str(payload.get("year") or "").strip()
    track_number = str(payload.get("track_number") or "").strip()
    genre = (payload.get("genre") or "").strip()
    comment = (payload.get("comment") or "").strip()
    version_format = payload.get("version_format") or config.get("version_format", "parens")
    include_track = bool(
        payload.get("include_track_in_filename", config.get("include_track_in_filename", False))
    )

    display_title = format_display_title(
        title=title,
        featured=featured,
        version=version,
        version_format=version_format,
    )

    out_name = build_output_filename(
        artist=artist,
        title=title,
        featured=featured,
        version=version,
        track_number=track_number,
        version_format=version_format,
        include_track=include_track,
        ext=out_ext,
    )

    overwrite = bool(payload.get("overwrite", False))
    with _DST_LOCK:
        def taken(p: Path) -> bool:
            return p.exists() or p in _RESERVED

        dst_path = target_dir / out_name
        if taken(dst_path) and not (overwrite and dst_path not in _RESERVED):
            stem = dst_path.stem
            counter = 2
            while taken(target_dir / f"{stem} ({counter}){out_ext}"):
                counter += 1
            dst_path = target_dir / f"{stem} ({counter}){out_ext}"
        _RESERVED.add(dst_path)  # reservar el nombre para otros hilos sin crear el archivo

    # Todo se prepara en un .part oculto y se publica al final de una vez: si Spotify
    # ve el archivo vacío o a medio escribir, cachea una duración inválida (1193046:28:15).
    tmp_path = _part_path(dst_path)
    try:
        cover_bytes = resolve_cover_bytes(src_path, payload, config)

        # Paso 1: Copiar sin pérdida o convertir con FFmpeg (sin tocar dinámicos)
        if needs_convert:
            _convert_to_mp3_320(src_path, tmp_path)
        else:
            shutil.copy2(src_path, tmp_path)
        _finish_export(tmp_path, dst_path, payload, out_ext, cover_bytes,
                       display_title=display_title, artist=artist, album_artist=album_artist,
                       album=album, year=year, track_number=track_number, genre=genre,
                       comment=comment, version=version, version_format=version_format)
    finally:
        tmp_path.unlink(missing_ok=True)
        with _DST_LOCK:
            _RESERVED.discard(dst_path)

    return _after_export(src_path, dst_path, payload, config, cover_bytes, needs_convert)


def _finish_export(tmp_path: Path, dst_path: Path, payload: dict[str, Any], out_ext: str,
                   cover_bytes: bytes | None, *, display_title: str, artist: str, album_artist: str,
                   album: str, year: str, track_number: str, genre: str, comment: str,
                   version: str, version_format: str) -> None:
    # Paso 2: Escribir etiquetas limpias y carátula (sobre el temporal)
    comment_final = comment
    if version and version_format == "filename_only" and version.lower() not in comment_final.lower():
        comment_final = f"Version: {version}" + (f" | {comment_final}" if comment_final else "")

    tag_map = {
        "title": display_title,
        "artist": artist,
        "album_artist": album_artist,
        "album": album,
        "year": year,
        "track_number": track_number,
        "genre": genre,
        "comment": comment_final,
    }

    if out_ext == ".mp3":
        _write_mp3_tags(tmp_path, tag_map, cover_bytes)
    elif out_ext in (".m4a", ".mp4"):
        _write_m4a_tags(tmp_path, tag_map, cover_bytes)

    _publish(tmp_path, dst_path)


def _after_export(src_path: Path, dst_path: Path, payload: dict[str, Any], config: dict[str, Any],
                  cover_bytes: bytes | None, needs_convert: bool) -> dict[str, Any]:
    # Paso 3: Si el usuario eligió "move", borrar el original solo tras verificar que el destino existe
    file_action = payload.get("file_action") or config.get("file_action", "copy")
    removed_source = False
    pending_trash = False
    move_error = ""
    if file_action == "move" and payload.get("_defer_trash") and dst_path.exists() and dst_path.stat().st_size > 0:
        pending_trash = True  # el lote lo enviará a la Papelera junto con los demás, en una sola operación
    elif file_action == "move" and dst_path.exists() and dst_path.stat().st_size > 0:
        try:
            # Papelera de Windows (reversible) en vez de borrado permanente
            from .scanner import trash_files_safely  # import local: evita import circular

            inbox_root = Path(config.get("inbox_dir") or src_path.parent)
            trash_files_safely([src_path], inbox_root)
            removed_source = not src_path.exists()
        except Exception as exc:
            removed_source = False
            move_error = str(exc)

    return {
        "ok": True,
        "output_path": str(dst_path),
        "output_name": dst_path.name,
        "converted": needs_convert,
        "removed_source": removed_source,
        "pending_trash": pending_trash,
        "move_error": move_error,
        "cover_applied": cover_bytes is not None,
    }


def update_spotify_track_in_place(
    src_path: Path,
    payload: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Edita metadatos, carátula, nombre y carpeta de una canción que YA está en <spotify_dir>."""
    if not src_path.exists():
        raise FileNotFoundError(f"No se encontró el archivo en Spotify: {src_path}")

    spotify_dir = Path(config["spotify_dir"]).resolve()
    src_resolved = src_path.resolve()

    dest_mode = payload.get("dest_mode") or "root"
    dest_folder = sanitize_filename(payload.get("dest_folder") or payload.get("album") or "")
    if dest_mode == "album" and dest_folder:
        target_dir = (spotify_dir / dest_folder).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = spotify_dir

    src_ext = src_resolved.suffix.lower()
    convert_non_mp3 = bool(config.get("convert_non_mp3", True))
    keep_m4a = bool(config.get("keep_m4a", True))

    needs_convert = False
    if src_ext == ".mp3":
        out_ext = ".mp3"
    elif src_ext == ".m4a" and keep_m4a:
        out_ext = ".m4a"
    elif convert_non_mp3:
        out_ext = ".mp3"
        needs_convert = True
    else:
        out_ext = src_ext

    title = (payload.get("title") or "").strip() or src_resolved.stem
    artist = (payload.get("artist") or "").strip()
    featured = (payload.get("featured") or "").strip()
    version = (payload.get("version") or "").strip()
    album = (payload.get("album") or "").strip()
    album_artist = (payload.get("album_artist") or "").strip() or artist
    year = str(payload.get("year") or "").strip()
    track_number = str(payload.get("track_number") or "").strip()
    genre = (payload.get("genre") or "").strip()
    comment = (payload.get("comment") or "").strip()
    version_format = payload.get("version_format") or config.get("version_format", "parens")
    include_track = bool(
        payload.get("include_track_in_filename", config.get("include_track_in_filename", False))
    )

    display_title = format_display_title(
        title=title,
        featured=featured,
        version=version,
        version_format=version_format,
    )

    out_name = build_output_filename(
        artist=artist,
        title=title,
        featured=featured,
        version=version,
        track_number=track_number,
        version_format=version_format,
        include_track=include_track,
        ext=out_ext,
    )

    dst_path = (target_dir / out_name).resolve()
    same_path = dst_path == src_resolved

    # Evitar pisar otra canción distinta si el nuevo nombre ya existe
    if not same_path and dst_path.exists():
        stem = dst_path.stem
        counter = 2
        while (target_dir / f"{stem} ({counter}){out_ext}").exists():
            counter += 1
        dst_path = (target_dir / f"{stem} ({counter}){out_ext}").resolve()

    cover_bytes = resolve_cover_bytes(src_resolved, payload, config)

    old_parent = src_resolved.parent
    comment_final = comment
    if version and version_format == "filename_only" and version.lower() not in comment_final.lower():
        comment_final = f"Version: {version}" + (f" | {comment_final}" if comment_final else "")

    tag_map = {
        "title": display_title,
        "artist": artist,
        "album_artist": album_artist,
        "album": album,
        "year": year,
        "track_number": track_number,
        "genre": genre,
        "comment": comment_final,
    }

    # Se prepara una copia .part y se publica de una vez (ver export_track_to_spotify)
    tmp_path = _part_path(dst_path)
    try:
        if needs_convert:
            _convert_to_mp3_320(src_resolved, tmp_path)
        else:
            shutil.copy2(src_resolved, tmp_path)

        if out_ext == ".mp3":
            _write_mp3_tags(tmp_path, tag_map, cover_bytes)
        elif out_ext in (".m4a", ".mp4"):
            _write_m4a_tags(tmp_path, tag_map, cover_bytes)
        _publish(tmp_path, dst_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    # Si cambió el nombre/carpeta o el formato, borrar el archivo antiguo tras verificar el nuevo
    if not same_path and dst_path.exists() and dst_path.stat().st_size > 0:
        try:
            src_resolved.unlink()
        except Exception:
            pass

    # Si movimos la canción fuera de una carpeta que quedó vacía, limpiarla
    if old_parent != spotify_dir and old_parent != dst_path.parent:
        try:
            if old_parent.exists() and not any(old_parent.iterdir()):
                old_parent.rmdir()
        except Exception:
            pass

    new_rel = str(dst_path.relative_to(spotify_dir))
    return {
        "ok": True,
        "new_rel": new_rel,
        "output_path": str(dst_path),
        "output_name": dst_path.name,
        "converted": needs_convert,
        "cover_applied": cover_bytes is not None,
    }
