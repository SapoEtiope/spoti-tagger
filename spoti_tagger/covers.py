"""Búsqueda de carátulas por era/álbum y procesamiento 1:1 para Spotify."""

from __future__ import annotations

import base64
import io
import uuid
import re
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageOps

from .config import COVERS_DIR, ensure_data_dirs

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def process_cover_bytes(
    raw_bytes: bytes,
    auto_square: bool = True,
    max_size: int = 1000,
) -> bytes:
    """Convierte cualquier imagen a JPEG baseline optimizado (y 1:1 si auto_square=True)."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (18, 18, 18))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        else:
            img = img.convert("RGB")

        if auto_square and img.width != img.height:
            side = min(img.width, img.height)
            left = (img.width - side) // 2
            top = (img.height - side) // 2
            img = img.crop((left, top, left + side, top + side))

        if max_size and (img.width > max_size or img.height > max_size):
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)

        out = io.BytesIO()
        # progressive=False asegura compatibilidad total con Spotify Windows e iOS
        img.save(out, format="JPEG", quality=92, optimize=True, progressive=False)
        return out.getvalue()


def decode_data_url(data_url: str) -> bytes:
    if "," in data_url:
        _, b64 = data_url.split(",", 1)
    else:
        b64 = data_url
    return base64.b64decode(b64)


def encode_data_url(jpeg_bytes: bytes, mime: str = "image/jpeg") -> str:
    return f"data:{mime};base64,{base64.b64encode(jpeg_bytes).decode('ascii')}"


def save_cover_file(raw_bytes: bytes, auto_square: bool = True, max_size: int = 1000) -> str:
    ensure_data_dirs()
    processed = process_cover_bytes(raw_bytes, auto_square=auto_square, max_size=max_size)
    cover_id = str(uuid.uuid4())[:12]
    path = COVERS_DIR / f"{cover_id}.jpg"
    path.write_bytes(processed)
    return cover_id


def get_cover_path(cover_id: str) -> Path | None:
    if not cover_id:
        return None
    safe_id = Path(cover_id).name
    p = COVERS_DIR / f"{safe_id}.jpg"
    return p if p.exists() else None


def fetch_remote_image(url: str, auto_square: bool = True, max_size: int = 1000) -> bytes:
    with httpx.Client(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        resp = client.get(url)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        if "image" not in content_type and len(resp.content) < 128:
            raise ValueError("La URL no devolvió una imagen válida.")
        return process_cover_bytes(resp.content, auto_square=auto_square, max_size=max_size)


def _search_ddgs(query: str, max_results: int = 12, raw: bool = False, source: str = "Web") -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        from ddgs import DDGS

        search_q = query.strip()
        if not raw and "cover" not in search_q.lower() and "art" not in search_q.lower():
            search_q = f"{search_q} album cover art"

        with DDGS() as ddgs:
            items = ddgs.images(search_q, max_results=max_results)
            for item in items or []:
                img_url = item.get("image") or ""
                thumb_url = item.get("thumbnail") or img_url
                if not img_url:
                    continue
                results.append(
                    {
                        "title": item.get("title") or query,
                        "url": img_url,
                        "thumbnail": thumb_url,
                        "width": item.get("width") or 0,
                        "height": item.get("height") or 0,
                        "source": source,
                    }
                )
    except Exception:
        pass
    return results


def _search_itunes(query: str, limit: int = 6) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=8.0, headers={"User-Agent": USER_AGENT}) as client:
            resp = client.get(
                "https://itunes.apple.com/search",
                params={"term": query, "entity": "album", "limit": limit},
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            for item in data.get("results", []):
                art = item.get("artworkUrl100")
                if not art:
                    continue
                hi_res = art.replace("100x100bb", "1000x1000bb")
                results.append(
                    {
                        "title": f"{item.get('artistName', '')} - {item.get('collectionName', '')}".strip(" -"),
                        "url": hi_res,
                        "thumbnail": art.replace("100x100bb", "300x300bb"),
                        "width": 1000,
                        "height": 1000,
                        "source": "iTunes",
                    }
                )
    except Exception:
        pass
    return results


def _looks_square(item: dict[str, Any]) -> bool:
    """True si la imagen es ~1:1 (usa width/height o el patrón WxH de las URLs de images.genius.com)."""
    w, h = int(item.get("width") or 0), int(item.get("height") or 0)
    m = re.search(r"\.(\d+)x(\d+)x\d+\.\w+$", item.get("url", ""))
    if m:
        w, h = int(m.group(1)), int(m.group(2))
    if not w or not h:
        return True
    return 0.9 <= w / h <= 1.1


def search_era_covers(query: str, limit: int = 16) -> list[dict[str, Any]]:
    """Busca carátulas relacionadas con una era/álbum (Web + iTunes)."""
    clean_q = query.strip()
    if not clean_q:
        return []

    seen: set[str] = set()
    merged: list[dict[str, Any]] = []

    # Primero iTunes (arte oficial 1000x1000, pocos resultados) para que el corte final nunca los deje fuera
    for item in _search_itunes(clean_q, limit=10):
        if item["url"] not in seen:
            seen.add(item["url"])
            merged.append(item)

    # Genius (vía buscador de imágenes, solo genius.com): suele tener arte de leaks/unreleased
    for item in _search_ddgs(f"site:genius.com {clean_q}", max_results=25, raw=True, source="Genius"):
        if not _looks_square(item):
            continue  # Genius mezcla banners/capturas: quedarse solo con portadas ~1:1
        if item["url"] not in seen:
            seen.add(item["url"])
            merged.append(item)

    # Después búsqueda web (ideal para eras unreleased como Yandhi, WLR V1, Donda 2...)
    for item in _search_ddgs(clean_q, max_results=limit):
        if item["url"] not in seen:
            seen.add(item["url"])
            merged.append(item)

    return merged[:limit]
