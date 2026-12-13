"""Descargador de audio desde URLs (SoundCloud, YouTube, TikTok, X, Instagram, Bandcamp, enlaces directos).

Reutiliza la estrategia multi-motor de whatsapp-sticker-bot (yt-dlp + fallbacks fxtwitter / tikwm)
adaptada a audio en máxima calidad (MP3 320 kbps sin normalización de dinámicos).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

# Evita que cada llamada a ffmpeg/yt-dlp abra una ventana de CMD (la app corre sin consola con pythonw)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
from urllib.parse import urlparse

import httpx

from .config import DATA_DIR
from .audio import AUDIO_EXTENSIONS, has_ffmpeg, sanitize_filename, _write_mp3_tags
from .covers import fetch_remote_image, process_cover_bytes
from .parser import parse_text_with_rules

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


PILLOWS_HOSTS = ("pillows.su", "api.pillows.su", "pillowcase.su", "api.pillowcase.su")
PILLOWS_API = "https://api.pillows.su"


# Sesión de YouTube exportada por el usuario (formato Netscape cookies.txt).
# Chrome/Edge cifran sus cookies (App-Bound Encryption) y yt-dlp no puede leerlas directamente.
YT_COOKIES_FILE = DATA_DIR / "youtube_cookies.txt"
SIGN_IN_MARKERS = ("sign in to confirm", "confirm your age", "inappropriate for some users", "login required", "members-only")


class NeedsCookiesError(RuntimeError):
    """YouTube pide iniciar sesión (edad o anti-bot) y no hay cookies o han caducado."""


def has_youtube_cookies() -> bool:
    return YT_COOKIES_FILE.exists() and YT_COOKIES_FILE.stat().st_size > 0


def save_youtube_cookies(raw: bytes) -> int:
    """Valida y guarda un cookies.txt. Devuelve cuántas cookies de YouTube/Google contiene."""
    text = raw.decode("utf-8", errors="replace").lstrip("﻿").replace("\r\n", "\n")
    lines = [l for l in text.splitlines() if l.strip() and (not l.startswith("#") or l.startswith("#HttpOnly_"))]
    valid = [l for l in lines if len(l.split("\t")) >= 7]
    yt = [l for l in valid if "youtube.com" in l.split("\t")[0] or "google.com" in l.split("\t")[0]]
    if not valid:
        raise ValueError("Ese archivo no es un cookies.txt válido (formato Netscape).")
    if not yt:
        raise ValueError("El cookies.txt no tiene cookies de youtube.com. Expórtalo estando en youtube.com con la sesión iniciada.")
    if not text.startswith("# Netscape HTTP Cookie File") and not text.startswith("# HTTP Cookie File"):
        text = "# Netscape HTTP Cookie File\n" + text
    YT_COOKIES_FILE.parent.mkdir(parents=True, exist_ok=True)
    YT_COOKIES_FILE.write_text(text, encoding="utf-8")
    return len(yt)


def delete_youtube_cookies() -> None:
    YT_COOKIES_FILE.unlink(missing_ok=True)


def resolve_yt_dlp() -> str | None:
    """Localiza yt-dlp en PATH o en las carpetas de WinGet (igual que whatsapp-sticker-bot)."""
    found = shutil.which("yt-dlp")
    if found:
        return found

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            winget_link = Path(local_app) / "Microsoft" / "WinGet" / "Links" / "yt-dlp.exe"
            if winget_link.exists():
                return str(winget_link)
            winget_pkgs = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
            if winget_pkgs.exists():
                for entry in winget_pkgs.iterdir():
                    if "yt-dlp" in entry.name.lower() and entry.is_dir():
                        for cand in entry.rglob("yt-dlp.exe"):
                            return str(cand)
    return None


def classify_platform(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except Exception:
        return "other"
    host = host.lower().removeprefix("www.")
    if "soundcloud.com" in host or host == "on.soundcloud.com":
        return "soundcloud"
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"):
        return "youtube"
    if host in ("x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com"):
        return "x"
    if "tiktok.com" in host:
        return "tiktok"
    if host in ("instagram.com", "m.instagram.com", "instagr.am"):
        return "instagram"
    if "bandcamp.com" in host:
        return "bandcamp"
    if host in PILLOWS_HOSTS:
        return "pillows"
    return "other"


def _normalize_url(url: str, platform: str) -> str:
    clean = url.strip()
    if platform == "x":
        clean = re.sub(
            r"^https?://(?:www\.)?(?:fxtwitter|vxtwitter|fixupx|fixvx)\.com",
            "https://x.com",
            clean,
            flags=re.IGNORECASE,
        )
    return clean


def _unique_dest_path(target_dir: Path, stem: str, ext: str) -> Path:
    safe_stem = sanitize_filename(stem)
    cand = target_dir / f"{safe_stem}{ext}"
    if not cand.exists():
        return cand
    i = 2
    while (target_dir / f"{safe_stem} ({i}){ext}").exists():
        i += 1
    return target_dir / f"{safe_stem} ({i}){ext}"


def _extract_audio_to_mp3(src_media: Path, dst_mp3: Path) -> None:
    if not has_ffmpeg():
        raise RuntimeError("FFmpeg no está disponible para extraer el audio a MP3.")
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_media),
        "-vn",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "320k",
        "-map_metadata",
        "-1",
        str(dst_mp3),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg falló extrayendo audio: {proc.stderr.strip()}")


def _try_direct_audio_download(url: str, dest_dir: Path) -> list[dict[str, Any]] | None:
    """Si el enlace apunta directamente a un archivo de audio (.mp3, .wav, .flac, .m4a...), lo baja directo."""
    parsed = urlparse(url)
    path_name = Path(parsed.path).name
    ext = Path(path_name).suffix.lower()
    if ext not in AUDIO_EXTENSIONS:
        return None

    with httpx.Client(timeout=60.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        if not resp.content:
            raise ValueError("El archivo descargado está vacío.")
        out_path = _unique_dest_path(dest_dir, Path(path_name).stem or "descarga", ext)
        out_path.write_bytes(resp.content)
        return [
            {
                "path": str(out_path),
                "filename": out_path.name,
                "source": "direct",
                "title": Path(path_name).stem,
            }
        ]

def _filename_from_disposition(header: str) -> str:
    """Saca el nombre de archivo de Content-Disposition (soporta filename*=UTF-8''...)."""
    if not header:
        return ""
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", header)
    if m:
        from urllib.parse import unquote

        return unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"([^"]+)"', header) or re.search(r"filename\s*=\s*([^;]+)", header)
    return m.group(1).strip() if m else ""


def _pillows_file_id(url: str) -> str:
    path = urlparse(url).path
    m = re.search(r"/(?:f|api/download|api/get)/([A-Za-z0-9_-]+)", path)
    if not m:
        raise ValueError("No se encontró el ID del archivo en el enlace de pillows.su (debe ser tipo pillows.su/f/XXXX).")
    return m.group(1)


def _download_pillows(url: str, dest_dir: Path) -> list[dict[str, Any]]:
    """Descarga un archivo de pillows.su (antes pillowcase.su) en su formato original, sin recodificar.

    La web enlaza el botón de descarga a https://api.pillows.su/api/download/<id>.
    Si el archivo es un .zip, se extraen los audios que contenga.
    """
    file_id = _pillows_file_id(url)
    dl_url = f"{PILLOWS_API}/api/download/{file_id}"
    headers = {"User-Agent": USER_AGENT, "Referer": f"https://pillows.su/f/{file_id}"}

    with tempfile.TemporaryDirectory(prefix="spotitagger_pillows_") as tmp:
        tmp_file = Path(tmp) / "descarga.bin"
        with httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=True, headers=headers) as client:
            with client.stream("GET", dl_url) as resp:
                if resp.status_code == 404:
                    raise ValueError("pillows.su dice que el archivo no existe o fue borrado.")
                if resp.status_code in (401, 403):
                    raise ValueError("pillows.su no permite descargar este archivo sin iniciar sesión (o es privado).")
                resp.raise_for_status()
                ctype = (resp.headers.get("content-type") or "").lower()
                if "text/html" in ctype or "application/json" in ctype:
                    raise ValueError("pillows.su no devolvió un archivo (puede pedir verificación o estar caído).")
                name = _filename_from_disposition(resp.headers.get("content-disposition", ""))
                if not name:
                    name = Path(urlparse(str(resp.url)).path).name or file_id
                with tmp_file.open("wb") as fh:
                    for chunk in resp.iter_bytes(1024 * 256):
                        fh.write(chunk)

        if tmp_file.stat().st_size == 0:
            raise ValueError("El archivo descargado de pillows.su está vacío.")

        stem, ext = Path(name).stem, Path(name).suffix.lower()
        source_note = f"pillows.su/f/{file_id}"
        results: list[dict[str, Any]] = []

        if ext == ".zip":
            import zipfile

            with zipfile.ZipFile(tmp_file) as zf:
                members = [m for m in zf.infolist() if not m.is_dir() and Path(m.filename).suffix.lower() in AUDIO_EXTENSIONS
                           and not Path(m.filename).name.startswith("._") and "__MACOSX" not in m.filename]
                if not members:
                    raise ValueError("El .zip de pillows.su no contiene archivos de audio.")
                target_dir = dest_dir
                if len(members) > 1:
                    target_dir = dest_dir / sanitize_filename(stem or file_id)
                    target_dir.mkdir(parents=True, exist_ok=True)
                for m in members:
                    inner = Path(m.filename)
                    out_path = _unique_dest_path(target_dir, inner.stem or "pista", inner.suffix.lower())
                    with zf.open(m) as src, out_path.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    results.append({"path": str(out_path), "filename": out_path.name, "source": "pillows", "title": inner.stem, "note": source_note})
            return results

        if ext not in AUDIO_EXTENSIONS:
            raise ValueError(f"El archivo de pillows.su no es de audio ({name}).")

        out_path = _unique_dest_path(dest_dir, stem or file_id, ext)
        shutil.move(str(tmp_file), str(out_path))
        return [{"path": str(out_path), "filename": out_path.name, "source": "pillows", "title": stem, "note": source_note}]


def _download_with_ytdlp(
    url: str,
    dest_dir: Path,
    allow_playlist: bool = False,
    auto_square_cover: bool = True,
    cover_max_size: int = 1000,
) -> list[dict[str, Any]]:
    """Primero sin sesión; si YouTube pide iniciar sesión (edad / anti-bot), reintenta con el cookies.txt."""
    try:
        return _download_with_ytdlp_once(url, dest_dir, allow_playlist, auto_square_cover, cover_max_size, None)
    except RuntimeError as exc:
        if not any(m in str(exc).lower() for m in SIGN_IN_MARKERS):
            raise
        if not has_youtube_cookies():
            raise NeedsCookiesError(
                "YouTube pide iniciar sesión para este vídeo (restricción de edad o anti-bot). "
                "Sube tu cookies.txt de YouTube con el botón 🍪 junto a Bajar."
            ) from exc
    try:
        return _download_with_ytdlp_once(url, dest_dir, allow_playlist, auto_square_cover, cover_max_size, YT_COOKIES_FILE)
    except RuntimeError as exc:
        if any(m in str(exc).lower() for m in SIGN_IN_MARKERS):
            raise NeedsCookiesError(
                "YouTube sigue pidiendo iniciar sesión aunque se usaron tus cookies: probablemente han caducado. "
                "Vuelve a exportar el cookies.txt y súbelo con el botón 🍪."
            ) from exc
        raise


def _download_with_ytdlp_once(
    url: str,
    dest_dir: Path,
    allow_playlist: bool,
    auto_square_cover: bool,
    cover_max_size: int,
    cookies_file: Path | None,
) -> list[dict[str, Any]]:
    yt_dlp = resolve_yt_dlp()
    if not yt_dlp:
        raise RuntimeError("yt-dlp no está instalado en el sistema.")

    with tempfile.TemporaryDirectory(prefix="spotitagger_dl_") as tmp:
        tmp_dir = Path(tmp)
        out_tpl = str(tmp_dir / "%(autonumber)03d_%(id)s.%(ext)s")

        cmd = [
            yt_dlp,
            "--no-warnings",
            "--no-progress",
            "--extract-audio",
            "--audio-format",
            "mp3",
            "--audio-quality",
            "320K",
            "--write-info-json",
            "--write-thumbnail",
            "-o",
            out_tpl,
        ]
        if not allow_playlist:
            cmd.append("--no-playlist")
        else:
            cmd.extend(["--playlist-end", "35"])

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            cmd.extend(["--ffmpeg-location", str(Path(ffmpeg_bin).parent)])
        # YouTube exige resolver un reto JavaScript ("n challenge"); yt-dlp solo busca Deno por defecto.
        # Sin motor JS, con sesión iniciada falla con "This video is age-restricted and only available on YouTube".
        if not shutil.which("deno") and shutil.which("node"):
            cmd.extend(["--js-runtimes", "node"])
        if cookies_file is not None:
            # yt-dlp reescribe el archivo al terminar: así la sesión se mantiene fresca
            cmd.extend(["--cookies", str(cookies_file)])

        cmd.append(url)

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, creationflags=_NO_WINDOW)
        if proc.returncode != 0:
            err_lines = [l.strip() for l in (proc.stderr or proc.stdout or "").splitlines() if l.strip()]
            raise RuntimeError(err_lines[-1] if err_lines else "yt-dlp no pudo descargar el enlace.")

        mp3_files = sorted(tmp_dir.glob("*.mp3"), key=lambda p: p.name)
        if not mp3_files:
            raise RuntimeError("yt-dlp terminó pero no generó ningún archivo MP3.")

        results: list[dict[str, Any]] = []
        for mp3_path in mp3_files:
            stem = mp3_path.stem
            info_path = tmp_dir / f"{stem}.info.json"
            info: dict[str, Any] = {}
            if info_path.exists():
                try:
                    info = json.loads(info_path.read_text(encoding="utf-8"))
                except Exception:
                    info = {}

            raw_title = str(info.get("track") or info.get("title") or stem).strip()
            uploader = str(info.get("artist") or info.get("uploader") or info.get("channel") or "").strip()
            uploader = re.sub(r"\s*-\s*Topic$", "", uploader, flags=re.IGNORECASE)
            album = str(info.get("album") or info.get("playlist_title") or "").strip()
            year = str(info.get("release_year") or info.get("upload_date") or "")[:4]

            # Parseamos el título descargado con nuestras reglas para separar Artista - Título / Versión
            parsed = parse_text_with_rules(raw_title)
            final_artist = parsed.get("artist") or uploader
            final_title = parsed.get("title") or raw_title

            # Buscar miniatura descargada junto al mp3 (webp/jpg/png)
            cover_bytes: bytes | None = None
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                thumb = tmp_dir / f"{stem}{ext}"
                if thumb.exists():
                    try:
                        cover_bytes = process_cover_bytes(
                            thumb.read_bytes(),
                            auto_square=auto_square_cover,
                            max_size=cover_max_size,
                        )
                        break
                    except Exception:
                        pass

            # Si no hubo miniatura local pero hay URL de thumbnail en info.json
            if cover_bytes is None and info.get("thumbnail"):
                try:
                    cover_bytes = fetch_remote_image(
                        str(info["thumbnail"]),
                        auto_square=auto_square_cover,
                        max_size=cover_max_size,
                    )
                except Exception:
                    pass

            # Escribir metadatos iniciales limpios + carátula 1:1 en el MP3 recién bajado
            _write_mp3_tags(
                mp3_path,
                {
                    "title": final_title,
                    "artist": final_artist,
                    "album_artist": final_artist,
                    "album": album,
                    "year": year if year.isdigit() else "",
                    "track_number": str(info.get("playlist_index") or ""),
                    "comment": f"Source: {url}",
                },
                cover_bytes,
            )

            # Nombre de archivo limpio en el Inbox
            base_name = f"{final_artist} - {final_title}" if final_artist and final_artist.lower() not in final_title.lower() else final_title
            if parsed.get("version"):
                base_name = f"{base_name} ({parsed['version']})"

            target_dir = dest_dir
            if allow_playlist and album and len(mp3_files) > 1:
                target_dir = dest_dir / sanitize_filename(album)
                target_dir.mkdir(parents=True, exist_ok=True)

            dst_path = _unique_dest_path(target_dir, base_name, ".mp3")
            shutil.move(str(mp3_path), str(dst_path))
            results.append(
                {
                    "path": str(dst_path),
                    "filename": dst_path.name,
                    "source": "yt-dlp",
                    "title": final_title,
                    "artist": final_artist,
                    "has_cover": cover_bytes is not None,
                }
            )

        return results


def _download_fallback_fxtwitter(url: str, dest_dir: Path, auto_square_cover: bool = True) -> list[dict[str, Any]]:
    """Fallback de whatsapp-sticker-bot para tweets de X con vídeo/audio."""
    m = re.search(r"/status/(\d+)", url, re.IGNORECASE)
    if not m:
        raise ValueError("No se encontró el ID del post de X.")
    status_id = m.group(1)

    with httpx.Client(timeout=25.0, follow_redirects=True, headers={"User-Agent": "SpotiTagger/1.0"}) as client:
        resp = client.get(f"https://api.fxtwitter.com/i/status/{status_id}")
        resp.raise_for_status()
        data = resp.json()

        tweet = data.get("tweet") or {}
        videos = (tweet.get("media") or {}).get("videos") or []
        if not videos:
            raise ValueError("El post de X no contiene vídeo con audio.")

        vid = videos[0]
        media_url = vid.get("url")
        if not media_url:
            raise ValueError("No se encontró URL descargable en X.")

        author = (tweet.get("author") or {}).get("name") or "X"
        raw_text = (tweet.get("text") or "").splitlines()[0][:60].strip() or f"X_{status_id}"

        with tempfile.TemporaryDirectory(prefix="spotitagger_x_") as tmp:
            tmp_mp4 = Path(tmp) / f"{uuid.uuid4().hex}.mp4"
            v_resp = client.get(media_url)
            v_resp.raise_for_status()
            tmp_mp4.write_bytes(v_resp.content)

            dst_mp3 = _unique_dest_path(dest_dir, f"{author} - {raw_text}", ".mp3")
            _extract_audio_to_mp3(tmp_mp4, dst_mp3)

            cover_bytes = None
            thumb_url = vid.get("thumbnail_url")
            if thumb_url:
                try:
                    cover_bytes = fetch_remote_image(thumb_url, auto_square=auto_square_cover)
                except Exception:
                    pass

            _write_mp3_tags(
                dst_mp3,
                {"title": raw_text, "artist": author, "comment": f"Source: {url}"},
                cover_bytes,
            )
            return [{"path": str(dst_mp3), "filename": dst_mp3.name, "source": "fxtwitter", "title": raw_text}]


def _download_fallback_tikwm(url: str, dest_dir: Path, auto_square_cover: bool = True) -> list[dict[str, Any]]:
    """Fallback de whatsapp-sticker-bot para TikTok (extrae audio limpio)."""
    with httpx.Client(timeout=25.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.get("https://www.tikwm.com/api/", params={"url": url})
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 0 or not payload.get("data"):
            raise ValueError(payload.get("msg") or "tikwm no devolvió datos.")

        d = payload["data"]
        media_url = d.get("music") or d.get("play")
        if not media_url:
            raise ValueError("tikwm no encontró audio ni vídeo.")

        author = (d.get("author") or {}).get("nickname") or "TikTok"
        title = (d.get("title") or "").strip()[:70] or f"TikTok_{d.get('id', 'audio')}"

        with tempfile.TemporaryDirectory(prefix="spotitagger_tt_") as tmp:
            tmp_media = Path(tmp) / "media.bin"
            m_resp = client.get(media_url)
            m_resp.raise_for_status()
            tmp_media.write_bytes(m_resp.content)

            dst_mp3 = _unique_dest_path(dest_dir, f"{author} - {title}", ".mp3")
            _extract_audio_to_mp3(tmp_media, dst_mp3)

            cover_bytes = None
            if d.get("cover"):
                try:
                    cover_bytes = fetch_remote_image(str(d["cover"]), auto_square=auto_square_cover)
                except Exception:
                    pass

            _write_mp3_tags(
                dst_mp3,
                {"title": title, "artist": author, "comment": f"Source: {url}"},
                cover_bytes,
            )
            return [{"path": str(dst_mp3), "filename": dst_mp3.name, "source": "tikwm", "title": title}]


def download_audio_from_url(
    raw_url: str,
    inbox_dir: Path,
    allow_playlist: bool = False,
    auto_square_cover: bool = True,
    cover_max_size: int = 1000,
) -> dict[str, Any]:
    """Descarga audio desde cualquier enlace soportado y lo deja listo en el Inbox."""
    url = raw_url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError("Introduce un enlace válido que empiece por http:// o https://")

    inbox_dir.mkdir(parents=True, exist_ok=True)
    platform = classify_platform(url)
    norm_url = _normalize_url(url, platform)

    # 0. pillows.su (host de unreleased): descarga el archivo original tal cual (FLAC/WAV/MP3...)
    if platform == "pillows":
        items = _download_pillows(norm_url, inbox_dir)
        for item in items:
            item["rel"] = str(Path(item["path"]).relative_to(inbox_dir))
        return {"ok": True, "platform": platform, "items": items}

    # 1. Enlace directo a un archivo de audio (.mp3, .flac, .wav...)
    direct = _try_direct_audio_download(norm_url, inbox_dir)
    if direct:
        for item in direct:
            item["rel"] = str(Path(item["path"]).relative_to(inbox_dir))
        return {"ok": True, "platform": "direct", "items": direct}

    errors: list[str] = []

    # 2. Motor principal: yt-dlp (SoundCloud, YouTube, Bandcamp, TikTok, X, Instagram...)
    try:
        items = _download_with_ytdlp(
            norm_url,
            inbox_dir,
            allow_playlist=allow_playlist,
            auto_square_cover=auto_square_cover,
            cover_max_size=cover_max_size,
        )
        for item in items:
            item["rel"] = str(Path(item["path"]).relative_to(inbox_dir))
        return {"ok": True, "platform": platform, "items": items}
    except NeedsCookiesError:
        raise
    except Exception as exc:
        errors.append(f"yt-dlp: {exc}")

    # 3. Fallbacks rápidos reutilizados del bot de WhatsApp para X y TikTok
    if platform == "x":
        try:
            items = _download_fallback_fxtwitter(norm_url, inbox_dir, auto_square_cover=auto_square_cover)
            for item in items:
                item["rel"] = str(Path(item["path"]).relative_to(inbox_dir))
            return {"ok": True, "platform": platform, "items": items}
        except Exception as exc:
            errors.append(f"fxtwitter: {exc}")
    elif platform == "tiktok":
        try:
            items = _download_fallback_tikwm(norm_url, inbox_dir, auto_square_cover=auto_square_cover)
            for item in items:
                item["rel"] = str(Path(item["path"]).relative_to(inbox_dir))
            return {"ok": True, "platform": platform, "items": items}
        except Exception as exc:
            errors.append(f"tikwm: {exc}")

    raise RuntimeError("No se pudo descargar el enlace. " + " | ".join(errors))
