"""Parser inteligente por reglas pensado para leaks, unreleased y nombres sucios.

Incluye un gancho preparado para conectar una IA local (Ollama / Qwen) en el futuro.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Etiquetas de basura típicas de webs de descarga / YouTube / SoundCloud
JUNK_PATTERNS = [
    r"\b(?:official\s+(?:music\s+)?video|official\s+audio|lyric\s+video|lyrics|audio|visualizer|hd|hq|4k)\b",
    r"\b(?:320\s*kbps|256\s*kbps|192\s*kbps|128\s*kbps|mp3|flac|wav|m4a|lossless|cdq)\b",
    r"(?:yt5s(?:\.io)?|y2mate(?:\.com)?|ssyoutube|cobalt|soundcloudaud\.com|soundloadmate\.com|soundcloud|onlyfiles|krakenfiles|pillowcase|dbree)",
    r"\b(?:free\s+download|download|rip|leaked|leak)\b",
]

# Palabras clave que indican versión / variante de un tema
VERSION_KEYWORDS = [
    r"v\d+(?:\.\d+)?",
    r"ver(?:sion)?\s*\d+(?:\.\d+)?",
    r"og(?:\s+(?:mix|version|beat|intro|outro|file))?",
    r"demo(?:\s*\d+)?",
    r"ref(?:erence)?(?:\s*\d+)?",
    r"alt(?:ernate)?(?:\s+(?:mix|version|beat|intro|outro|prod))?",
    r"extended(?:\s+(?:mix|version|intro|outro))?",
    r"ultimate(?:\s+(?:mix|version|edit))?",
    r"solo(?:\s+version)?",
    r"no\s+feat(?:ure)?s?",
    r"unmastered|mastered|rough\s+mix|final\s+mix|stem\s+edit|edit|rework|remaster(?:ed)?",
    r"slowed(?:\s*(?:\+|&|and)\s*reverb)?",
    r"sped\s*up|nightcore",
    r"remix|acoustic|instrumental|acapella|live|session(?:\s*\d+)?",
    r"explicit|clean|censored|uncensored|deluxe|bonus",
    r"prod\.?\s+[^()\[\]]+",
]

VERSION_REGEX = re.compile(
    r"^(?:" + "|".join(VERSION_KEYWORDS) + r")(?:\s*[/,+&-]\s*(?:" + "|".join(VERSION_KEYWORDS) + r"))*$",
    re.IGNORECASE,
)

INLINE_VERSION_REGEX = re.compile(
    r"\b(v\d+(?:\.\d+)?|og\s+mix|og\s+version|\bog\b|demo\s*\d*|ref(?:erence)?\s*\d*|alt\s+mix|extended|ultimate|solo\s+version|no\s+feat(?:ure)?s?|slowed(?:\s*\+\s*reverb)?|sped\s*up|rework|remastered|instrumental|acapella)\b",
    re.IGNORECASE,
)

FEAT_REGEX = re.compile(
    r"(?:\s*[\(\[]\s*|\s+)(?:feat\.?|ft\.?|featuring|with)\s+(.+?)(?=\s+-\s+|\s*[\)\]]|$)",
    re.IGNORECASE,
)

YEAR_REGEX = re.compile(r"\b(19[7-9]\d|20[0-3]\d)\b")
TRACK_PREFIX_REGEX = re.compile(r"^\s*(\d{1,3})\s*(?:[\.\)\-_]+\s*|\s+(?=[A-Za-zÀ-ÿ$¥@#\"']))")


def _clean_spaces(text: str) -> str:
    text = text.replace("_", " ")
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" -–—·|")


def _is_junk(segment: str) -> bool:
    s = segment.strip()
    if not s:
        return True
    cleaned = s
    for pat in JUNK_PATTERNS:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[\s\-_.,/\\|]+", "", cleaned)
    return len(cleaned) == 0


def _normalize_version_label(raw: str) -> str:
    s = _clean_spaces(raw)
    low = s.lower()
    if re.fullmatch(r"v\d+(?:\.\d+)?", low):
        return low
    if low == "og":
        return "OG"
    if low == "ultimate":
        return "ULTIMATE"
    return s


def parse_text_with_rules(
    raw_input: str,
    folder_hint: str = "",
    existing_tags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extrae metadatos limpios desde un nombre de archivo o una línea escrita por el usuario."""
    existing = existing_tags or {}
    text = raw_input.strip()

    # Si parece un nombre de archivo con extensión de audio (incluso doble ej. .wav.wav), quita la extensión
    while True:
        ext_match = re.search(r"\.(mp3|flac|wav|m4a|mp4|ogg|opus|webm|aac|aiff)$", text, re.IGNORECASE)
        if not ext_match:
            break
        text = text[: ext_match.start()]

    # Convierte llaves {v2} a paréntesis para que las detecte como versión
    text = re.sub(r"\{([^{}]+)\}", r"(\1)", text)

    # Normaliza separadores raros pero respeta guiones de artista - título
    text = text.replace("—", " - ").replace("–", " - ")
    text = re.sub(r"\s+_\s+", " / ", text)

    track_number = ""
    year = ""
    album = ""
    artist = ""
    featured: list[str] = []
    versions: list[str] = []

    # 1. Extraer número de pista inicial (ej. "01 Bodies", "11 - Artist - Song", "09. Song")
    # Cuidado: no quitar años que sean el título completo como "2024" o "2093 Phase 3"
    m_track = TRACK_PREFIX_REGEX.match(text)
    if m_track:
        num = m_track.group(1)
        rest = text[m_track.end() :].strip()
        if len(num) <= 2 and rest and not re.match(r"^(?:19|20)\d{2}$", text.strip()):
            track_number = str(int(num))
            text = rest

    # 2. Revisar bloques entre corchetes [...] y paréntesis (...)
    bracket_tokens: list[tuple[str, str, str]] = []  # (full_match, kind, content)
    for m in re.finditer(r"(\[([^\[\]]+)\])|(\(([^()]+)\))", text):
        if m.group(1):
            bracket_tokens.append((m.group(1), "bracket", m.group(2).strip()))
        else:
            bracket_tokens.append((m.group(3), "paren", m.group(4).strip()))

    for full_match, kind, content in bracket_tokens:
        if not content:
            text = text.replace(full_match, " ", 1)
            continue

        # ¿Es un feat?
        m_feat = re.match(r"^(?:feat\.?|ft\.?|featuring|with)\s+(.+)$", content, re.IGNORECASE)
        if m_feat:
            featured.append(_clean_spaces(m_feat.group(1)))
            text = text.replace(full_match, " ", 1)
            continue

        # ¿Es un año puro?
        if re.fullmatch(r"(?:19[7-9]\d|20[0-3]\d)", content):
            if not year:
                year = content
            text = text.replace(full_match, " ", 1)
            continue

        # ¿Es basura de descarga?
        if _is_junk(content):
            text = text.replace(full_match, " ", 1)
            continue

        # ¿Es una versión conocida?
        if VERSION_REGEX.match(content):
            norm = _normalize_version_label(content)
            if norm.lower() != "explicit":  # Explicit suele ensuciar el título en Spotify
                versions.append(norm)
            text = text.replace(full_match, " ", 1)
            continue

        # En corchetes [...], si no es versión ni basura, suele ser Era / Álbum (ej. [Yandhi], [WLR V1])
        if kind == "bracket":
            # Comprobar si lleva año dentro ej. [Yandhi 2018]
            m_y = YEAR_REGEX.search(content)
            cleaned_album = content
            if m_y and not year:
                year = m_y.group(1)
                cleaned_album = _clean_spaces(content.replace(m_y.group(0), ""))
            if cleaned_album and not album:
                album = cleaned_album
            text = text.replace(full_match, " ", 1)
            continue

    # 3. Quitar basura suelta fuera de paréntesis
    for pat in JUNK_PATTERNS:
        text = re.sub(pat, " ", text, flags=re.IGNORECASE)

    # 4. Extraer año suelto al final si hay más texto (sin romper títulos como "2024")
    stripped_now = _clean_spaces(text)
    if not year and len(stripped_now.split()) > 1:
        m_end_year = re.search(r"(?:\s+|[-/])(19[7-9]\d|20[0-3]\d)\s*$", stripped_now)
        if m_end_year:
            year = m_end_year.group(1)
            text = stripped_now[: m_end_year.start()]

    # 5. Extraer "feat. / ft." en línea
    m_feat_inline = FEAT_REGEX.search(text)
    if m_feat_inline:
        feat_str = _clean_spaces(m_feat_inline.group(1))
        # Si detrás del feat había una versión inline, sepárala
        m_v_in_feat = INLINE_VERSION_REGEX.search(feat_str)
        if m_v_in_feat:
            versions.append(_normalize_version_label(m_v_in_feat.group(1)))
            feat_str = _clean_spaces(feat_str[: m_v_in_feat.start()] + " " + feat_str[m_v_in_feat.end() :])
        if feat_str:
            featured.append(feat_str)
        text = text[: m_feat_inline.start()] + " " + text[m_feat_inline.end() :]

    text = _clean_spaces(text)

    # 6. Separar Artista - Título (soporta "Artista - Título" y "Artista - Álbum - Título")
    parts = [p.strip() for p in re.split(r"\s+-\s+", text) if p.strip()]
    if len(parts) == 2:
        artist = parts[0]
        title = parts[1]
    elif len(parts) >= 3:
        artist = parts[0]
        if not album:
            album = parts[1]
        title = " - ".join(parts[2:])
    else:
        title = text

    # 7. Detectar versiones inline al final del título (ej. "Pissy Pamper v2 og")
    if title and not versions:
        found_inline: list[str] = []
        def _collect_ver(match: re.Match[str]) -> str:
            found_inline.append(_normalize_version_label(match.group(1)))
            return " "

        # Solo extraer si el título queda con contenido real
        candidate = INLINE_VERSION_REGEX.sub(_collect_ver, title)
        candidate = _clean_spaces(candidate)
        if found_inline and candidate:
            versions.extend(found_inline)
            title = candidate

    # Limpiar restos de separadores en título/artista
    title = _clean_spaces(title)
    artist = _clean_spaces(artist)

    # Deduplicar versiones preservando orden
    seen_v: set[str] = set()
    clean_versions: list[str] = []
    for v in versions:
        key = v.lower()
        if key not in seen_v:
            seen_v.add(key)
            clean_versions.append(v)
    version_str = " / ".join(clean_versions)

    # Usar carpeta padre como pista de álbum/era si viene de una subcarpeta del Inbox
    folder_album = ""
    folder_year = ""
    if folder_hint:
        folder_name = Path(folder_hint).name
        m_fy = re.search(r"\((\d{4})\)", folder_name)
        if m_fy:
            folder_year = m_fy.group(1)
        folder_album = _clean_spaces(re.sub(r"^\(\d{4}\)\s*[-–]?\s*", "", folder_name))
        folder_album = _clean_spaces(re.sub(r"\s*-\s*MP3$", "", folder_album, flags=re.IGNORECASE))

    # Combinar con metadatos ya embebidos si faltan campos
    final_artist = artist or str(existing.get("artist") or "").strip()
    final_title = title or str(existing.get("title") or "").strip() or raw_input
    final_album = album or str(existing.get("album") or "").strip() or folder_album
    final_year = year or str(existing.get("year") or "").strip() or folder_year
    final_track = track_number or str(existing.get("track_number") or "").strip()
    final_feat = ", ".join(dict.fromkeys([f for f in featured if f]))

    return {
        "title": final_title,
        "artist": final_artist,
        "featured": final_feat,
        "album": final_album,
        "album_artist": str(existing.get("album_artist") or "").strip() or final_artist,
        "year": final_year,
        "track_number": final_track,
        "version": version_str,
        "genre": str(existing.get("genre") or "").strip(),
        "comment": str(existing.get("comment") or "").strip(),
        "engine": "rules",
    }


def parse_with_ai_stub(
    raw_input: str,
    folder_hint: str = "",
    existing_tags: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Punto de extensión reservado para IA local (Ollama / Qwen).

    Actualmente desactivado a petición del usuario; devuelve el resultado del parser
    por reglas junto con un aviso explicativo.
    """
    result = parse_text_with_rules(raw_input, folder_hint=folder_hint, existing_tags=existing_tags)
    result["ai_status"] = "not_installed"
    result["ai_message"] = (
        "La IA local (Ollama / Qwen) está preparada pero aún no activada. "
        "Se usó el organizador rápido por reglas."
    )
    return result
