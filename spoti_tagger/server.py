"""Servidor FastAPI de SpotiTagger (usado tanto en modo app de escritorio como en modo servidor LAN)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, UploadFile, File
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .audio import (
    compute_peaks,
    export_track_to_spotify,
    extract_embedded_cover,
    has_ffmpeg,
    read_audio_info,
    update_spotify_track_in_place,
)
from .config import (
    PROJECT_ROOT,
    load_exported,
    mark_exported,
    unmark_exported,
    delete_preset,
    load_config,
    load_presets,
    save_config,
    upsert_preset,
)
from .covers import (
    decode_data_url,
    encode_data_url,
    fetch_remote_image,
    get_cover_path,
    process_cover_bytes,
    save_cover_file,
    search_era_covers,
)
from .audio_edit import apply_edit, has_backup, measure_loudness, undo_edit
from .downloader import (
    NeedsCookiesError,
    delete_youtube_cookies,
    download_audio_from_url,
    has_youtube_cookies,
    resolve_yt_dlp,
    save_youtube_cookies,
)
from .maintenance import STALE_DOWNLOAD_DAYS, record_downloads, stale_downloads
from .fingerprint import (
    best_matches,
    ensure_library_fingerprints,
    fp_for_file,
    fpcalc_path,
    library_fp,
    similarity as fp_similarity,
    status as fingerprint_status,
)
from .parser import parse_text_with_rules, parse_with_ai_stub
from .scanner import (
    clean_exact_duplicates,
    extract_zip_safely,
    find_existing_variants,
    scan_inbox,
    scan_spotify_library,
    trash_files_safely,
)

WEB_DIR = PROJECT_ROOT / "web"

app = FastAPI(title="SpotiTagger", version=__version__)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

# Caché ligera en memoria del índice de Spotify (se refresca al escanear inbox o exportar)
_spotify_cache: dict[str, Any] = {"tracks": [], "album_folders": [], "total_tracks": 0}
_last_heartbeat: float = 0.0


def get_last_heartbeat() -> float:
    return _last_heartbeat


def _resolve_inbox_file(rel: str) -> Path:
    cfg = load_config()
    inbox_root = Path(cfg["inbox_dir"]).resolve()
    target = (inbox_root / rel).resolve()
    try:
        target.relative_to(inbox_root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Ruta fuera de la carpeta Inbox.") from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado en el Inbox.")
    return target


def _resolve_spotify_file(rel: str) -> Path:
    cfg = load_config()
    spoti_root = Path(cfg["spotify_dir"]).resolve()
    target = (spoti_root / rel).resolve()
    try:
        target.relative_to(spoti_root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Ruta fuera de la carpeta de Spotify.") from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado en Spotify.")
    return target


def _refresh_spotify_cache() -> dict[str, Any]:
    global _spotify_cache
    cfg = load_config()
    _spotify_cache = scan_spotify_library(Path(cfg["spotify_dir"]))
    ensure_library_fingerprints(Path(cfg["spotify_dir"]), _spotify_cache.get("tracks", []))
    return _spotify_cache


class ParseRequest(BaseModel):
    text: str
    folder_hint: str = ""
    use_ai: bool = False


class CoverSearchRequest(BaseModel):
    query: str
    limit: int = 16


class CoverFetchRequest(BaseModel):
    url: str
    auto_square: bool | None = None


class CoverSaveDataUrlRequest(BaseModel):
    data_url: str


class ExportItemRequest(BaseModel):
    rel: str
    title: str = ""
    artist: str = ""
    featured: str = ""
    album: str = ""
    album_artist: str = ""
    year: str = ""
    track_number: str = ""
    version: str = ""
    genre: str = ""
    comment: str = ""
    dest_mode: str = "root"  # "root" | "album"
    dest_folder: str = ""
    version_format: str | None = None
    include_track_in_filename: bool | None = None
    file_action: str | None = None
    overwrite: bool = False
    cover_data_url: str = ""
    cover_id: str = ""
    cover_url: str = ""
    keep_embedded_cover: bool = True


class ReplaceRequest(ExportItemRequest):
    replace_rel: str
    trash_inbox: bool = True


class BatchExportRequest(BaseModel):
    items: list[ExportItemRequest]


class OpenFolderRequest(BaseModel):
    target: str  # "inbox" | "spotify"


class ExtractZipRequest(BaseModel):
    rel: str


class DownloadUrlRequest(BaseModel):
    url: str
    allow_playlist: bool = False


class TrashFilesRequest(BaseModel):
    source: str  # "spotify" | "inbox"
    rels: list[str]


@app.get("/")
def index() -> FileResponse:
    return FileResponse(str(WEB_DIR / "index.html"))


@app.post("/api/heartbeat")
def api_heartbeat() -> dict[str, Any]:
    global _last_heartbeat
    _last_heartbeat = time.time()
    return {"ok": True}


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    cfg = load_config()
    inbox = Path(cfg["inbox_dir"])
    spotify = Path(cfg["spotify_dir"])
    return {
        "version": __version__,
        "config": cfg,
        "ffmpeg_available": has_ffmpeg(),
        "ytdlp_available": resolve_yt_dlp() is not None,
        "youtube_cookies": has_youtube_cookies(),
        "inbox_exists": inbox.exists(),
        "spotify_exists": spotify.exists(),
        "stale_downloads": stale_downloads(inbox) if inbox.exists() else [],
        "stale_download_days": STALE_DOWNLOAD_DAYS,
    }


@app.post("/api/config")
def api_update_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = save_config(updates)
    _refresh_spotify_cache()
    return {"ok": True, "config": cfg}


@app.get("/api/inbox")
def api_scan_inbox() -> dict[str, Any]:
    cfg = load_config()
    inbox_dir = Path(cfg["inbox_dir"])
    spotify_dir = Path(cfg["spotify_dir"])
    _refresh_spotify_cache()
    result = scan_inbox(inbox_dir, spotify_dir)
    # Marcar como "Guardada" lo que ya se exportó antes (mismo archivo y la copia sigue en Spotify)
    exported = load_exported()
    for item in result.get("items", []):
        rec = exported.get(item.get("id"))
        if rec and rec.get("size") == item.get("size_bytes") and Path(rec.get("output_path", "")).exists():
            item["exported"] = True
    return result


def _remember_export(src_path: Path, rel: str, res: dict[str, Any]) -> None:
    if res.get("ok", True) and not res.get("removed_source") and res.get("output_path"):
        try:
            mark_exported(rel, src_path.stat().st_size, res["output_path"])
        except Exception:
            pass


@app.get("/api/variants")
def api_check_variants(
    title: str = Query(default=""),
    artist: str = Query(default=""),
    raw: str = Query(default=""),
    duration: float = Query(default=0.0),
    rel: str = Query(default=""),
) -> dict[str, Any]:
    if not _spotify_cache.get("tracks"):
        _refresh_spotify_cache()
    tracks = _spotify_cache.get("tracks", [])
    audio_matches: dict[str, float] | None = None
    if rel and fpcalc_path():
        try:
            fp = fp_for_file(_resolve_inbox_file(rel))
            if fp is not None:
                audio_matches = dict(best_matches(fp, tracks)) or None
        except Exception:
            audio_matches = None
    matches = find_existing_variants(
        title, tracks, artist=artist, raw_name=raw, duration=duration, audio_matches=audio_matches
    )
    return {"variants": matches}


@app.get("/api/fingerprint/compare")
def api_fingerprint_compare(rel: str = Query(...), spotify_rel: str = Query(...)) -> dict[str, Any]:
    """Parecido de audio (0..1) entre una canción del Inbox y una de la biblioteca de Spotify."""
    if not fpcalc_path():
        return {"available": False, "sim": None}
    try:
        a = fp_for_file(_resolve_inbox_file(rel))
        b = library_fp(spotify_rel)
        if b is None:
            b = fp_for_file(_resolve_spotify_file(spotify_rel))
        if a is None or b is None:
            return {"available": True, "sim": None}
        return {"available": True, "sim": round(float(fp_similarity(a, b)), 3)}
    except Exception:
        return {"available": True, "sim": None}


@app.get("/api/fingerprint/status")
def api_fingerprint_status() -> dict[str, Any]:
    return fingerprint_status()


@app.post("/api/parse")
def api_parse(req: ParseRequest) -> dict[str, Any]:
    cfg = load_config()
    if req.use_ai or cfg.get("ai_enabled"):
        return parse_with_ai_stub(req.text, folder_hint=req.folder_hint, config=cfg)
    return parse_text_with_rules(req.text, folder_hint=req.folder_hint)


@app.get("/api/audio/stream")
def api_stream_audio(rel: str = Query(...)) -> FileResponse:
    path = _resolve_inbox_file(rel)
    return FileResponse(str(path))


@app.get("/api/peaks")
def api_peaks(source: str = Query(...), rel: str = Query(...), buckets: int = Query(200)) -> dict:
    if source == "inbox":
        path = _resolve_inbox_file(rel)
    elif source == "spotify":
        path = _resolve_spotify_file(rel)
    else:
        raise HTTPException(status_code=400, detail="Fuente no válida.")
    buckets = max(50, min(400, buckets))
    try:
        return compute_peaks(path, buckets)
    except (RuntimeError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class AudioEditRequest(BaseModel):
    rel: str
    params: dict[str, Any] = {}


@app.get("/api/audio/edit/info")
def api_audio_edit_info(rel: str = Query(...)) -> dict[str, Any]:
    path = _resolve_inbox_file(rel)
    return {"has_backup": has_backup(rel), "ext": path.suffix.lower(), "ffmpeg": has_ffmpeg()}


@app.post("/api/audio/loudness")
def api_audio_loudness(req: AudioEditRequest) -> dict[str, Any]:
    path = _resolve_inbox_file(req.rel)
    try:
        return measure_loudness(path, req.params)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/audio/edit")
def api_audio_edit(req: AudioEditRequest) -> dict[str, Any]:
    path = _resolve_inbox_file(req.rel)
    try:
        return apply_edit(path, req.rel, req.params)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/audio/edit/undo")
def api_audio_edit_undo(req: AudioEditRequest) -> dict[str, Any]:
    path = _resolve_inbox_file(req.rel)
    try:
        return undo_edit(path, req.rel)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/spotify/stream")
def api_stream_spotify(rel: str = Query(...)) -> FileResponse:
    path = _resolve_spotify_file(rel)
    return FileResponse(str(path))


@app.get("/api/spotify/info")
def api_spotify_track_info(rel: str = Query(...)) -> dict[str, Any]:
    path = _resolve_spotify_file(rel)
    info = read_audio_info(path)
    try:
        size_bytes = path.stat().st_size
    except Exception:
        size_bytes = 0
    folder = "" if path.parent.resolve() == Path(load_config()["spotify_dir"]).resolve() else path.parent.name
    parsed = parse_text_with_rules(path.name, folder_hint=folder, existing_tags=info)
    return {
        "rel": rel,
        "filename": path.name,
        "ext": path.suffix.lower(),
        "folder": folder,
        "size_bytes": size_bytes,
        "suggested": {
            **parsed,
            "dest_mode": "album" if folder else "root",
            "dest_folder": folder or parsed.get("album") or "",
        },
        **info,
    }


@app.get("/api/spotify/cover")
def api_spotify_cover(rel: str = Query(...)) -> Response:
    path = _resolve_spotify_file(rel)
    emb = extract_embedded_cover(path)
    if not emb:
        raise HTTPException(status_code=404, detail="Sin carátula embebida.")
    return Response(content=emb[0], media_type=emb[1])


@app.get("/api/library")
def api_list_spotify_library() -> dict[str, Any]:
    cfg = load_config()
    spoti_dir = Path(cfg["spotify_dir"])
    lib = scan_spotify_library(spoti_dir)
    _refresh_spotify_cache()
    items = []
    for t in lib["tracks"]:
        ext = Path(t["name"]).suffix.lower()
        items.append(
            {
                "id": t["rel_path"],
                "filename": t["name"],
                "stem": t["stem"],
                "ext": ext,
                "subfolder": t["folder"],
                "size_bytes": t.get("size_bytes", 0),
                "needs_convert": ext not in (".mp3", ".m4a"),
                # Tags del índice en caché, para buscar por artista/álbum/año sin abrir cada archivo
                "tags": {
                    "title": t.get("title", ""),
                    "artist": t.get("artist", ""),
                    "album_artist": t.get("album_artist", ""),
                    "album": t.get("album", ""),
                    "year": t.get("year", ""),
                    "genre": t.get("genre", ""),
                },
            }
        )
    return {
        "exists": lib["exists"],
        "spotify_dir": str(spoti_dir),
        "items": items,
        "folders": lib["album_folders"],
        "total_tracks": lib["total_tracks"],
    }


@app.post("/api/spotify/update")
def api_update_spotify_single(req: ExportItemRequest) -> dict[str, Any]:
    cfg = load_config()
    src_path = _resolve_spotify_file(req.rel)
    try:
        res = update_spotify_track_in_place(src_path, req.model_dump(exclude_none=True), cfg)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _refresh_spotify_cache()
    return res


@app.post("/api/spotify/update/batch")
def api_update_spotify_batch(req: BatchExportRequest) -> dict[str, Any]:
    cfg = load_config()
    results: list[dict[str, Any]] = []
    for item in req.items:
        try:
            src_path = _resolve_spotify_file(item.rel)
            res = update_spotify_track_in_place(src_path, item.model_dump(exclude_none=True), cfg)
            results.append({"rel": item.rel, **res})
        except Exception as exc:
            results.append({"rel": item.rel, "ok": False, "error": str(exc)})
    _refresh_spotify_cache()
    return {
        "total": len(results),
        "succeeded": sum(1 for r in results if r.get("ok")),
        "results": results,
    }


@app.post("/api/files/trash")
def api_trash_files(req: TrashFilesRequest) -> dict[str, Any]:
    cfg = load_config()
    if req.source == "spotify":
        root_dir = Path(cfg["spotify_dir"])
        paths = [_resolve_spotify_file(r) for r in req.rels]
    elif req.source == "inbox":
        root_dir = Path(cfg["inbox_dir"])
        paths = [_resolve_inbox_file(r) for r in req.rels]
    else:
        raise HTTPException(status_code=400, detail="Origen inválido.")
    try:
        res = trash_files_safely(paths, root_dir)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _refresh_spotify_cache()
    return res


class MoveToInboxRequest(BaseModel):
    rels: list[str]


def _free_path(dst: Path) -> Path:
    """Devuelve dst o, si ya existe, «nombre (2).ext», «nombre (3).ext»..."""
    if not dst.exists():
        return dst
    n = 2
    while True:
        cand = dst.with_name(f"{dst.stem} ({n}){dst.suffix}")
        if not cand.exists():
            return cand
        n += 1


@app.post("/api/spotify/move-to-inbox")
def api_spotify_move_to_inbox(req: MoveToInboxRequest) -> dict[str, Any]:
    """Saca canciones de la carpeta de Spotify (E:) y las devuelve a la raíz del Inbox de iCloud
    (se mueven tal cual, con sus tags y carátula). Limpia carpetas que queden vacías."""
    cfg = load_config()
    inbox_root = Path(cfg["inbox_dir"])
    spoti_root = Path(cfg["spotify_dir"]).resolve()
    if not inbox_root.is_dir():
        raise HTTPException(status_code=400, detail=f"No existe la carpeta Inbox: {inbox_root}")
    moved: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    for rel in req.rels:
        try:
            src = _resolve_spotify_file(rel)
        except HTTPException as exc:
            errors.append({"rel": rel, "error": str(exc.detail)})
            continue
        dst = _free_path(inbox_root / src.name)
        last_exc: Exception | None = None
        # Windows puede tener el archivo abierto un instante (reproductor): reintentar
        for attempt in range(6):
            try:
                shutil.move(str(src), str(dst))
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.25 * (attempt + 1))
            except Exception as exc:
                last_exc = exc
                break
        if last_exc is not None or src.exists():
            # Si la copia llegó al Inbox pero el original no se pudo borrar, no dejar duplicado
            if src.exists() and dst.exists():
                try:
                    dst.unlink()
                except Exception:
                    pass
            msg = "archivo en uso" if isinstance(last_exc, PermissionError) else str(last_exc or "no se pudo mover")
            errors.append({"rel": rel, "error": msg})
            continue
        moved.append({"rel": rel, "inbox_rel": dst.name})
        # Quitar carpetas de álbum que se hayan quedado vacías
        parent = src.parent
        while parent != spoti_root and spoti_root in parent.parents:
            try:
                if any(parent.iterdir()):
                    break
                parent.rmdir()
            except Exception:
                break
            parent = parent.parent
    print(f"[move-to-inbox] movidas={len(moved)} errores={len(errors)}", flush=True)
    _refresh_spotify_cache()
    return {"ok": True, "moved": moved, "errors": errors}


class MoveSavedRequest(BaseModel):
    rels: list[str]


@app.post("/api/inbox/move-saved")
def api_move_saved(req: MoveSavedRequest) -> dict[str, Any]:
    """Para canciones ya guardadas en Spotify: quita el original del Inbox (a la Papelera),
    como si se hubiera marcado "Mover del Inbox" al guardar. Solo si la copia guardada sigue existiendo."""
    cfg = load_config()
    inbox_root = Path(cfg["inbox_dir"])
    exported = load_exported()
    to_trash: list[Path] = []
    rels_ok: list[str] = []
    skipped: list[str] = []
    for rel in req.rels:
        rec = exported.get(rel) or {}
        out = Path(str(rec.get("output_path") or ""))
        try:
            src = _resolve_inbox_file(rel)
        except Exception:
            skipped.append(rel)
            continue
        if rec and out.is_file() and out.stat().st_size > 0 and src.is_file():
            to_trash.append(src)
            rels_ok.append(rel)
        else:
            skipped.append(rel)
    if to_trash:
        try:
            trash_files_safely(to_trash, inbox_root)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    moved = [r for r, p in zip(rels_ok, to_trash) if not p.exists()]
    unmark_exported(moved)
    return {"ok": True, "moved": moved, "skipped": skipped}


class UndoExportRequest(BaseModel):
    rels: list[str]


@app.post("/api/export/undo")
def api_export_undo(req: UndoExportRequest) -> dict[str, Any]:
    try:
        cfg = load_config()
        root = Path(cfg["spotify_dir"]).resolve()
        exported = load_exported()
        to_trash: list[Path] = []
        done_rels: list[str] = []
        not_found = 0
        for rel in req.rels:
            rec = exported.get(rel)
            if not rec:
                not_found += 1
                continue
            out = Path(str(rec.get("output_path") or "")).resolve()
            if not out.is_relative_to(root):
                not_found += 1
                continue
            done_rels.append(rel)
            if out.is_file():
                to_trash.append(out)
        if to_trash:
            trash_files_safely(to_trash, Path(cfg["spotify_dir"]))
        unmark_exported(done_rels)
        _refresh_spotify_cache()
        return {"ok": True, "undone": len(done_rels), "trashed_files": len(to_trash), "not_found": not_found}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/audio/cover")
def api_embedded_cover(rel: str = Query(...)) -> Response:
    path = _resolve_inbox_file(rel)
    emb = extract_embedded_cover(path)
    if not emb:
        raise HTTPException(status_code=404, detail="Sin carátula embebida.")
    return Response(content=emb[0], media_type=emb[1])


@app.post("/api/covers/search")
def api_search_covers(req: CoverSearchRequest) -> dict[str, Any]:
    results = search_era_covers(req.query, limit=req.limit)
    return {"query": req.query, "results": results}


@app.post("/api/covers/fetch")
def api_fetch_cover(req: CoverFetchRequest) -> dict[str, Any]:
    cfg = load_config()
    auto_sq = cfg.get("auto_square_cover", True) if req.auto_square is None else req.auto_square
    try:
        jpeg_bytes = fetch_remote_image(
            req.url,
            auto_square=bool(auto_sq),
            max_size=int(cfg.get("cover_max_size", 1000) or 1000),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo descargar la carátula: {exc}") from exc
    return {"data_url": encode_data_url(jpeg_bytes)}


@app.post("/api/covers/save")
def api_save_cover_data_url(req: CoverSaveDataUrlRequest) -> dict[str, Any]:
    cfg = load_config()
    try:
        raw = decode_data_url(req.data_url)
        cover_id = save_cover_file(
            raw,
            auto_square=bool(cfg.get("auto_square_cover", True)),
            max_size=int(cfg.get("cover_max_size", 1000) or 1000),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Imagen inválida: {exc}") from exc
    return {"cover_id": cover_id, "url": f"/api/covers/saved/{cover_id}"}


@app.post("/api/covers/upload")
async def api_upload_cover(file: UploadFile = File(...)) -> dict[str, Any]:
    cfg = load_config()
    raw = await file.read()
    try:
        processed = process_cover_bytes(
            raw,
            auto_square=bool(cfg.get("auto_square_cover", True)),
            max_size=int(cfg.get("cover_max_size", 1000) or 1000),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo procesar la imagen: {exc}") from exc
    return {"data_url": encode_data_url(processed)}


@app.get("/api/covers/saved/{cover_id}")
def api_get_saved_cover(cover_id: str) -> FileResponse:
    p = get_cover_path(cover_id)
    if not p:
        raise HTTPException(status_code=404, detail="Carátula no encontrada.")
    return FileResponse(str(p), media_type="image/jpeg")


@app.get("/api/presets")
def api_list_presets() -> dict[str, Any]:
    return {"presets": load_presets()}


@app.post("/api/presets")
def api_upsert_preset(preset: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    auto_sq = bool(cfg.get("auto_square_cover", True))
    max_sz = int(cfg.get("cover_max_size", 1000) or 1000)
    # Si llega una data_url de carátula, guárdala como archivo de preset
    if preset.get("cover_data_url") and not preset.get("cover_id"):
        try:
            raw = decode_data_url(preset["cover_data_url"])
            preset["cover_id"] = save_cover_file(raw, auto_square=auto_sq, max_size=max_sz)
        except Exception:
            pass
    # Si la carátula venía embebida en el archivo de audio, también la guardamos en el preset
    elif preset.get("source_rel") and not preset.get("cover_id"):
        try:
            if preset.get("source_mode") == "spotify":
                src_path = _resolve_spotify_file(str(preset["source_rel"]))
            else:
                src_path = _resolve_inbox_file(str(preset["source_rel"]))
            emb = extract_embedded_cover(src_path)
            if emb:
                preset["cover_id"] = save_cover_file(emb[0], auto_square=auto_sq, max_size=max_sz)
        except Exception:
            pass
    saved = upsert_preset(preset)
    return {"ok": True, "preset": saved, "presets": load_presets()}


@app.delete("/api/presets/{preset_id}")
def api_delete_preset(preset_id: str) -> dict[str, Any]:
    deleted = delete_preset(preset_id)
    return {"ok": deleted, "presets": load_presets()}


@app.post("/api/export")
def api_export_single(req: ExportItemRequest) -> dict[str, Any]:
    cfg = load_config()
    src_path = _resolve_inbox_file(req.rel)
    try:
        res = export_track_to_spotify(src_path, req.model_dump(exclude_none=True), cfg)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _remember_export(src_path, req.rel, res)
    _refresh_spotify_cache()
    return res


@app.post("/api/replace")
def api_replace(req: ReplaceRequest) -> dict[str, Any]:
    cfg = load_config()
    src = _resolve_inbox_file(req.rel)
    old = _resolve_spotify_file(req.replace_rel)
    payload = req.model_dump(exclude_none=True)
    payload.pop("replace_rel", None)
    payload.pop("trash_inbox", None)
    payload["file_action"] = "copy"
    payload["overwrite"] = False

    has_cover = any(
        str(payload.get(k) or "").strip() for k in ("cover_data_url", "cover_id", "cover_url")
    )
    if not has_cover and payload.get("keep_embedded_cover", True) and extract_embedded_cover(src) is None:
        old_cover = extract_embedded_cover(old)
        if old_cover:
            payload["cover_data_url"] = encode_data_url(old_cover[0], old_cover[1] or "image/jpeg")

    try:
        res = export_track_to_spotify(src, payload, cfg)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    spotify_root = Path(cfg["spotify_dir"])
    try:
        trash_files_safely([old], spotify_root)
    except Exception as exc:
        _refresh_spotify_cache()
        raise HTTPException(
            status_code=400,
            detail=f"La nueva versión se guardó, pero no se pudo enviar la antigua a la Papelera: {exc}",
        ) from exc

    new_path = Path(res["output_path"])
    m = re.match(r"^(.*) \(\d+\)$", new_path.stem)
    if m:
        clean_path = new_path.with_name(m.group(1) + new_path.suffix)
        # Solo deshacer el sufijo de colisión si el nombre limpio era justo el archivo antiguo reemplazado
        # (evita tocar títulos legítimos tipo "Song (2023)")
        if os.path.normcase(str(clean_path.resolve())) == os.path.normcase(str(old.resolve())) and not clean_path.exists():
            try:
                new_path.rename(clean_path)
                new_path = clean_path
                res["output_path"] = str(clean_path)
                res["output_name"] = clean_path.name
            except Exception:
                pass

    if req.trash_inbox:
        try:
            trash_files_safely([src], Path(cfg["inbox_dir"]))
            res["inbox_trashed"] = True
        except Exception:
            res["inbox_trashed"] = False

    _refresh_spotify_cache()
    res["replaced_rel"] = req.replace_rel
    try:
        res["new_rel"] = str(new_path.resolve().relative_to(spotify_root.resolve()))
    except ValueError:
        res["new_rel"] = new_path.name
    return res


@app.post("/api/export/batch")
def api_export_batch(req: BatchExportRequest) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor

    cfg = load_config()
    t0 = time.perf_counter()

    def work(item: ExportItemRequest):
        try:
            src_path = _resolve_inbox_file(item.rel)
            payload = item.model_dump(exclude_none=True)
            payload["_defer_trash"] = True
            return item, src_path, export_track_to_spotify(src_path, payload, cfg), None
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            return item, None, None, detail

    # Varias canciones a la vez (FFmpeg y copias en paralelo); ex.map conserva el orden
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(req.items)))) as ex:
        outs = list(ex.map(work, req.items))
    t1 = time.perf_counter()

    # "Mover del Inbox": todos los originales a la Papelera en UNA sola operación
    to_trash = [src for _, src, res, _ in outs if res and res.get("pending_trash")]
    trashed: set[Path] = set()
    if to_trash:
        try:
            trash_files_safely(to_trash, Path(cfg["inbox_dir"]))
        except Exception:
            pass
        trashed = {p for p in to_trash if not p.exists()}
    t2 = time.perf_counter()

    results: list[dict[str, Any]] = []
    for item, src_path, res, err in outs:
        if err is not None:
            results.append({"rel": item.rel, "ok": False, "error": err})
            continue
        if res.pop("pending_trash", False):
            res["removed_source"] = src_path in trashed
            if not res["removed_source"]:
                res["move_error"] = "archivo en uso"
        _remember_export(src_path, item.rel, res)
        results.append({"rel": item.rel, **res})
    _refresh_spotify_cache()
    print(
        f"[export/batch] {len(req.items)} canciones: exportar {t1 - t0:.1f}s · "
        f"papelera ({len(to_trash)}) {t2 - t1:.1f}s · total {time.perf_counter() - t0:.1f}s",
        flush=True,
    )
    return {
        "total": len(results),
        "succeeded": sum(1 for r in results if r.get("ok")),
        "results": results,
    }


@app.post("/api/inbox/extract-zip")
def api_extract_zip(req: ExtractZipRequest) -> dict[str, Any]:
    zip_path = _resolve_inbox_file(req.rel)
    try:
        return extract_zip_safely(zip_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/inbox/clean-duplicates")
def api_clean_duplicates() -> dict[str, Any]:
    cfg = load_config()
    try:
        res = clean_exact_duplicates(Path(cfg["inbox_dir"]), Path(cfg["spotify_dir"]))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _refresh_spotify_cache()
    return res


@app.post("/api/download")
def api_download_url(req: DownloadUrlRequest) -> dict[str, Any]:
    cfg = load_config()
    try:
        res = download_audio_from_url(
            raw_url=req.url,
            inbox_dir=Path(cfg["inbox_dir"]),
            allow_playlist=req.allow_playlist,
            auto_square_cover=bool(cfg.get("auto_square_cover", True)),
            cover_max_size=int(cfg.get("cover_max_size", 1000) or 1000),
        )
    except NeedsCookiesError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_downloads([str(item.get("rel") or "") for item in res.get("items", [])])
    return res


@app.post("/api/youtube-cookies")
async def api_upload_youtube_cookies(file: UploadFile = File(...)) -> dict[str, Any]:
    raw = await file.read()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="El archivo es demasiado grande para ser un cookies.txt.")
    try:
        count = save_youtube_cookies(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "count": count}


@app.delete("/api/youtube-cookies")
def api_delete_youtube_cookies() -> dict[str, Any]:
    delete_youtube_cookies()
    return {"ok": True}


@app.post("/api/open-folder")
def api_open_folder(req: OpenFolderRequest) -> dict[str, Any]:
    cfg = load_config()
    path = Path(cfg["inbox_dir"] if req.target == "inbox" else cfg["spotify_dir"])
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"La carpeta no existe: {path}")
    if os.name == "nt":
        subprocess.Popen(["explorer", str(path)])
    return {"ok": True, "path": str(path)}
