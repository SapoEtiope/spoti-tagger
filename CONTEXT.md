# SpotiTagger — Contexto técnico y arquitectura

> Documentación de referencia del proyecto la carpeta del proyecto para futuras modificaciones, mantenimiento o despliegue en servidor.

## 1. Objetivo del proyecto
Aplicación de escritorio para Windows (preparada para ejecutarse en modo servidor web en el futuro) diseñada específicamente para gestionar colecciones de **leaks / unreleased** y **archivos locales de Spotify**:
- Escanea un buzón de entrada en iCloud (`<inbox_dir>`) y la biblioteca de Spotify Local Files (`<spotify_dir>`).
- Permite escuchar canciones, compararlas A/B con versiones ya existentes en Spotify, organizar metadatos, buscar o pegar carátulas 1:1, aplicar Presets de Eras, convertir formatos incompatibles con FFmpeg **sin tocar dinámicos ni normalizar volumen**, descargar audio desde enlaces (SoundCloud, YouTube, X, TikTok...) y editar o enviar a la Papelera archivos tanto del Inbox como de la biblioteca de Spotify.

---

## 2. Estructura de archivos

```text
spoti-tagger/
├── SpotiTagger.exe                # Lanzador nativo WinExe (.NET Framework) con icono incrustado (anclable a barra de tareas)
├── Launch SpotiTagger.vbs         # Lanzador alternativo VBS sin consola
├── start_server.bat               # Arranque en modo servidor HTTP (--server) para futuro acceso desde red local / móvil
├── app.py                         # Entrypoint Python: ventana dedicada Edge --app (con heartbeat) o --server
├── requirements.txt               # Dependencias Python (.venv con Python 3.14; incluye numpy>=2.0 para huellas)
├── README.md                      # Guía rápida de uso
├── CONTEXT.md                     # Este documento técnico
├── tools\
│   └── fpcalc.exe                 # Chromaprint 1.5.1 (acoustid/chromaprint en GitHub) para huellas acústicas
├── launcher\
│   └── SpotiTaggerLauncher.cs     # Código fuente C# de SpotiTagger.exe (compilable con csc.exe)
├── assets\
│   ├── spotitagger.ico            # Icono multi-resolución (16..256 px RGBA)
│   └── spotitagger.png            # Icono 256x256 PNG transparente
├── data\                          # Estado persistente (generado automáticamente)
│   ├── config.json                # Rutas, preferencias de conversión, formato de versión y config futura de Ollama
│   ├── presets.json               # Presets de Eras / Álbumes guardados
│   ├── covers\                    # Portadas JPEG 1:1 guardadas para los Presets
│   ├── exported.json              # Canciones del Inbox ya guardadas en Spotify (marca "Guardada" + deshacer)
│   ├── library_index.json         # Caché de tags de <spotify_dir> (clave tamaño + mtime_ns)
│   ├── fingerprints.json          # Huellas Chromaprint de la biblioteca (base64 uint32, clave tamaño + mtime_ns)
│   ├── window_profile\            # Perfil aislado de Edge para modo --app (su caché se limpia al arrancar)
│   ├── downloads.json             # Fecha de cada descarga por enlace (aviso de descargas sin usar a los 14 días)
│   ├── audio_backups\             # Originales antes de editar con el editor de audio (+ index.json; se borran a los 30 días)
│   ├── youtube_cookies.txt        # Sesión de YouTube (cookies.txt Netscape) subida con el botón 🍪 · PRIVADO, no compartir
│   └── app.log                    # Log de ejecución cuando corre bajo pythonw.exe (se recorta si pasa de 1 MB)
├── spoti_tagger\
│   ├── __init__.py
│   ├── config.py                  # Carga/guardado de config.json y presets.json
│   ├── parser.py                  # Parser por reglas para nombres sucios/leaks + stub preparado para IA local (Ollama/Qwen)
│   ├── audio.py                   # Lectura/escritura ID3v2.3 / M4A (mutagen), conversión FFmpeg 320k, exportación y edición in-place
│   ├── covers.py                  # Recorte 1:1 JPEG baseline (Pillow), proxy descarga remota y búsqueda web (ddgs + iTunes)
│   ├── scanner.py                 # Escáner de Inbox/Spotify, detección cloud iCloud, duplicados 2 niveles, ZIP seguro y Papelera Win32
│   ├── fingerprint.py             # Huellas acústicas (fpcalc): índice en segundo plano y comparación por BER
│   ├── downloader.py              # Descarga de audio desde URL (pillows.su + enlaces directos + yt-dlp con cookies + fallbacks fxtwitter / tikwm)
│   ├── audio_edit.py              # Editor de audio en el servidor: corte, fundidos, volumen, EQ, loudness (FFmpeg) y copias de seguridad
│   ├── maintenance.py             # Limpieza automática al arrancar (log, caché de la ventana, portadas huérfanas, backups viejos)
│   └── server.py                  # Backend FastAPI (API REST + streaming HTTP Range + archivos estáticos)
└── web\
    ├── index.html                 # Interfaz de 3 zonas (Inbox/Biblioteca | Editor + A/B | Carátula + Eras)
    ├── styles.css                 # Glassmorphism, fondo difuminado dinámico, acento adaptativo y micro-animaciones
    ├── app.js                     # Lógica frontend, extractor de color en canvas, comparador A/B y gestión de estado
    ├── waveform.js                # Reproductor con forma de onda tipo SoundCloud (clase WaveformPlayer)
    ├── audio-editor.js            # Editor de audio visual (modal #audio-editor-modal, objeto AudioEditor)
    └── favicon.ico                # Icono de ventana/pestaña
```



---

## 3. Decisiones técnicas clave y detalles importantes

### Arranque en Windows (`app.py` + `SpotiTagger.exe`)
- **`pythonw.exe` sin consola:** `sys.stdout` y `sys.stderr` son `None`, lo que hacía crashear el logger por defecto de `uvicorn` (`isatty()`). Se solucionó redirigiendo streams a `data/app.log` y usando `log_config=None`.
- **Ventana dedicada:** abre `msedge.exe --app=http://127.0.0.1:<port> --user-data-dir=data/window_profile` (o `pywebview` si se instala en el futuro).
- **Heartbeat (`/api/heartbeat`):** `app.js` envía un ping cada 2,5 s para que, si Edge delega la ventana a otro proceso existente, el backend no se cierre prematuramente y sí se cierre limpio tras cerrar la ventana.
- **Recompilar `SpotiTagger.exe`** (solo si cambia `SpotiTaggerLauncher.cs` o `assets\spotitagger.ico`; los cambios en Python/HTML/CSS/JS **no** requieren recompilar):
  ```powershell
  & "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /optimize+ `
    /win32icon:"assets/spotitagger.ico" `
    /reference:System.Windows.Forms.dll `
    /out:"SpotiTagger.exe" `
    "launcher/SpotiTaggerLauncher.cs"
  ```

### Audio, metadatos y compatibilidad con Spotify Local Files (`audio.py`)
- **Sin normalización de volumen:** nunca aplica `loudnorm` ni ReplayGain para preservar los dinámicos originales.
- **Sin recodificar lo compatible:** `.mp3` (y `.m4a` si `keep_m4a=True`) se copian/mueven intactos y solo se reescriben los tags.
- **Conversión automática:** `.flac`, `.wav`, `.opus`, `.webm`, `.ogg`, `.aac`, `.wma`, `.aiff` → **MP3 320 kbps CBR** (`libmp3lame -b:a 320k -map_metadata -1`) con FFmpeg.
- **Etiquetas:** se guardan en **ID3v2.3** (`v2_version=3`) y las portadas como **JPEG baseline no progresivo** (`progressive=False`, 1:1, máx. `1000x1000`) para máxima compatibilidad en Spotify Windows e iOS.
- **Organización destino (`<spotify_dir>`):**
  - `dest_mode="root"` → canción suelta en `<spotify_dir>\<archivo>`
  - `dest_mode="album"` → subcarpeta `<spotify_dir>\<Carpeta>\<archivo>` (autocompleta carpetas existentes o crea una nueva).
- **Edición in-place (`update_spotify_track_in_place`):** permite editar metadatos, carátula, renombrar o cambiar de carpeta archivos que ya están en `<spotify_dir>`, limpiando carpetas que queden vacías.

### Detección de duplicados, ZIPs y borrado seguro (`scanner.py`)
- **Detección en 2 niveles:**
  - `exact`: mismo nombre de archivo **y** mismo tamaño exacto en bytes en `<spotify_dir>` (verificado en local con SHA-256 = 100% clones idénticos). Solo estos se incluyen en el botón `Limpiar (N)`.
  - `name_only`: mismo nombre/stem pero distinto tamaño (p. ej. distinta versión/bitrate o archivo ya editado con carátula) → marcado como `Otro tamaño` para revisión manual; nunca se borra automáticamente.
- **Papelera de reciclaje (`SHFileOperationW` con `FOF_ALLOWUNDO`):** tanto la limpieza masiva como el borrado individual/lote (de Inbox, Biblioteca Spotify o `.zip`) envían los archivos a la Papelera de Windows (reversible) y borran subcarpetas vacías.
- **Descompresión `.zip`:** `extract_zip_safely` ignora basura `__MACOSX`/`._*` y valida rutas contra *zip-slip*.

### Descargador de enlaces (`downloader.py`)
- Reutiliza la estrategia multi-motor de `otro proyecto del autor`:
  0. **pillows.su / pillowcase.su** (ver 7.14).
  1. Enlace directo a archivo de audio (`.mp3`, `.flac`, `.wav`, `.m4a`...).
  2. **`yt-dlp` + `ffmpeg`** (SoundCloud, YouTube, YouTube Music, Bandcamp, TikTok, X, Instagram, **Imgur**, **Google Drive** y **Dropbox** públicos): extrae mejor audio a MP3 320k, lee `info.json`, parsea título/artista/año/versión y embebe la miniatura 1:1. Soporta `--no-playlist` por defecto o playlist completa (máx. 35 temas) activando la casilla.
  3. **Fallbacks:** `api.fxtwitter.com` para X/Twitter y `tikwm.com` para TikTok si `yt-dlp` falla.
- **No soportados aún:** `krakenfiles.com`, `pixeldrain.com`, `dbree` (`yt-dlp` no tiene extractores nativos para ellos; Krakenfiles suele usar tokens/protección Cloudflare).
- YouTube con restricción de edad o "confirma que no eres un bot": ver 7.15 (cookies + motor JS).

### Interfaz (`web/index.html`, `styles.css`, `app.js`)
- **3 zonas diferenciadas:** `01 · Entrada / Disco destino` (selector `Inbox iCloud` | `Biblioteca Spotify`), `02 · Editor + Comparador A/B` (escenario central transparente sobre el fondo), `03 · Arte y Eras` (carátula protagonista + pestañas `Buscar por Era` y `Presets`).
- **Fondo difuminado y color adaptativo:** proyecta la carátula activa detrás de la app (`blur(28px) saturate(1.75) brightness(0.76)`) con movimiento ambiental suave y extrae en `<canvas>` el color dominante para ajustar `--accent-r/g/b` dinámicamente (monocromo → plateado; sin portada → verde Spotify).
- **Comparador A/B:** permite reproducir cualquier versión coincidente de `<spotify_dir>` (`/api/spotify/stream` con HTTP 206 Range + `/api/spotify/info` para duración/bitrate) con auto-pausa mutua respecto al reproductor principal y barritas de ecualizador animadas.

---

## 4. Endpoints principales (`spoti_tagger/server.py`)

| Método | Ruta | Función |
|---|---|---|
| `GET` | `/api/status` | Config, disponibilidad de FFmpeg/yt-dlp/carpetas, `youtube_cookies` y `stale_downloads` |
| `POST` | `/api/config` | Actualiza `data/config.json` |
| `POST` | `/api/heartbeat` | Latido de ventana de escritorio |
| `GET` | `/api/inbox` | Escanea Inbox iCloud (audio, duplicados, variantes, `.zip`) |
| `GET` | `/api/library` | Lista rápida de todas las canciones/carpetas de `<spotify_dir>` |
| `GET` | `/api/variants` | Busca variantes en Spotify por título, artista, nombre crudo, duración y huella (`title, artist, raw, duration, rel`) |
| `GET` | `/api/fingerprint/status` | Progreso del indexado de huellas (`running, done, total, available`) |
| `GET` | `/api/fingerprint/compare` | Similitud de audio entre un archivo del Inbox (`rel`) y uno de Spotify (`spotify_rel`) |
| `GET` | `/api/peaks` | Picos de forma de onda (FFmpeg, cacheados) para el reproductor |
| `POST` | `/api/parse` | Organizador rápido por reglas (o stub IA si `use_ai=true`) |
| `GET` | `/api/audio/stream` / `/api/audio/cover` | Stream y portada embebida de un archivo del Inbox |
| `GET` | `/api/spotify/stream` / `/api/spotify/info` / `/api/spotify/cover` | Stream (HTTP 206), metadatos y portada de un archivo de `<spotify_dir>` |
| `POST` | `/api/covers/search` / `/api/covers/fetch` / `/api/covers/upload` | Búsqueda de portadas por Era (ddgs + iTunes), descarga proxy y subida 1:1 |
| `GET/POST/DELETE` | `/api/presets` | Gestión de Presets de Eras (guarda también portadas embebidas) |
| `POST` | `/api/export` / `/api/export/batch` | Exporta 1 o varias canciones del Inbox a `<spotify_dir>` (lote en paralelo, 4 hilos) |
| `POST` | `/api/export/undo` | Deshace un guardado: manda la copia de Spotify a la Papelera y desmarca "Guardada" |
| `POST` | `/api/replace` | Sustituye una canción de Spotify por la del Inbox (la vieja a la Papelera) |
| `POST` | `/api/spotify/update` / `/api/spotify/update/batch` | Edita in-place 1 o varias canciones en `<spotify_dir>` |
| `POST` | `/api/download` | Descarga audio desde URL al Inbox (401 si YouTube pide sesión y faltan cookies o han caducado) |
| `POST/DELETE` | `/api/youtube-cookies` | Sube (valida formato Netscape + cookies de youtube.com) o borra `data/youtube_cookies.txt` |
| `POST` | `/api/spotify/move-to-inbox` | Mueve canciones de `<spotify_dir>` a la raíz del Inbox tal cual (renombra `x (2).mp3` si ya existe, borra carpetas vacías) |
| `POST` | `/api/inbox/move-saved` | Manda a la Papelera el original del Inbox de una canción ya guardada (comprueba que la copia de Spotify existe) |
| `GET` | `/api/audio/edit/info` | Formato, si hay copia de seguridad y si hay FFmpeg |
| `POST` | `/api/audio/loudness` | Mide LUFS integrados y pico real (para Normalizar) |
| `POST` | `/api/audio/edit` / `/api/audio/edit/undo` | Aplica la edición sobre el archivo del Inbox / restaura el original |
| `POST` | `/api/inbox/extract-zip` | Descomprime un `.zip` del Inbox |
| `POST` | `/api/inbox/clean-duplicates` | Envía a la Papelera los duplicados exactos del Inbox |
| `POST` | `/api/files/trash` | Envía archivos concretos (`inbox` o `spotify`) a la Papelera |
| `POST` | `/api/open-folder` | Abre Inbox o carpeta de Spotify en el Explorador de Windows |

---

## 5. Limpieza realizada y notas de entorno
- Notas de entorno personales eliminadas de la versión pública.

---

## 6. Extensiones preparadas para el futuro
1. **IA Local (Ollama + Qwen):**
   - El interruptor en la barra superior y los campos `ai_base_url` / `ai_model` en `config.json` ya existen.
   - Para activarlo en el futuro: instalar Ollama (`ollama pull qwen2.5:7b` o Qwen 4), implementar la llamada HTTP a `{ai_base_url}/api/generate` en `parse_with_ai_stub()` dentro de `spoti_tagger/parser.py` devolviendo el mismo JSON estructurado (`title, artist, featured, album, year, version, track_number`) con fallback al parser por reglas si falla.
2. **Despliegue en servidor propio (acceso desde el móvil en LAN/VPN):**
   - Arrancar con `start_server.bat` o `python app.py --server --host 0.0.0.0 --port 8765`.
   - Opcional en el futuro: añadir autenticación básica si se expone fuera de red local / Tailscale, y un diseño responsive para pantalla de móvil en `styles.css`.
3. **Más hosts en `downloader.py`:**
   - Añadir extractor directo para **Pixeldrain** vía su API pública (`https://pixeldrain.com/api/file/<id>` y `/info`).
4. **Integración USB iPhone en la UI:**
   - `pymobiledevice3` ya está instalado en `.venv`, por lo que se podría añadir una tercera pestaña `iPhone USB` en la barra lateral para pasar o comparar archivos de `com.spotify.client/Documents` directamente desde la interfaz.

---

## 7. Cambios de la sesión con Claude (dic 2026)

> Para retocar: los cambios de backend (`spoti_tagger/*.py`) requieren **cerrar y reabrir SpotiTagger**; los de `web/*` solo **F5**. No hay repo git: antes de tocar algo grande, haz una copia del archivo.

### 7.1 Comparador A/B y edición de la versión de Spotify
- Botones en el comparador (`.ab-actions` en `index.html`):
  - **Editar esta versión** (`editActiveSpotifyVariant`) abre la canción morada en el editor; **← Volver al Inbox** (`backToInbox`) regresa.
  - **⤵ Rellenar datos** (`#btn-fill-from-spoti-ab`).
  - **Ya la tengo · borrar del Inbox** (`#btn-discard-inbox-ab`).
  - **Reemplazar** (`#btn-replace-ab` → `replaceWithInbox` → `/api/replace`).
- **Veredicto de calidad** (`qualityScore`/`qualityLabel`) y recomendación resaltada (`.ab-recommended`). Tiene en cuenta el audio:
  - Si es otra versión, no recomienda nada y muestra un aviso.
  - Si es la misma grabación con calidad parecida, recomienda "Ya la tengo".
- **Insignia de audio** `#ab-audio-verdict` en la esquina del cuadro morado:
  - igual ≥ 0,8
  - parecida ≥ 0,35
  - distinta por debajo
  - desconocido si aún no hay huella
- **Reemplazar:**
  - Si el archivo del Inbox no es MP3 (p. ej. WAV), avisa de que se reconvertirá a MP3 320k. Si la calidad es parecida, el aviso dice "Similar en la práctica".
  - Si el nombre limpio coincide con el viejo, renombra con sufijo de colisión. Solo en ese caso, para no romper títulos como "Song (2023)".
- **Rellenar datos / Reemplazar** (`fillDraftFromSpotify` + `describeFill` en `app.js`, campos en `FILL_FIELDS`):
  - Campo vacío → copia el valor de Spotify.
  - Mismo texto con otro formato (mayúsculas, tildes, puntuación; `_looseKey`) → usa el de Spotify (`projects` → `Projects`).
  - Distinto, sin editar por el usuario (igual al autoparseado `item.suggested` o al stem) **y** misma grabación (`state.activeAudioSim >= 0.8`) → lo sustituye.
  - Distinto y escrito por el usuario → se respeta y se avisa ("Se mantienen tus cambios en: …").
  - Reemplazar además copia la carpeta/destino de la versión de Spotify (`withLocation=true`).
- Al saltar al Inbox después de editar, `selectTrack` siempre llama a `scheduleVariantCheck()`. Así no quedan variantes viejas.
- 128 kbps no se puede "subir" a 320: la información perdida no se recupera (explicado al usuario; no hay función para ello).

### 7.2 Guardado, mover y deshacer
- **Mover del Inbox** manda el original a la **Papelera** (no lo borra).
- `data/exported.json` recuerda qué se guardó:
  - `config.py`: `load_exported`, `mark_exported`, `unmark_exported`; `server._remember_export`.
  - `api_scan_inbox` marca `exported` y la lista muestra "Guardada".
- **Deshacer guardado:** `#btn-undo-save` (una canción) y `#btn-batch-undo` (lote) → `/api/export/undo` (`undoSaves` en `app.js`).
- **Lote rápido** (`api_export_batch`):
  - `ThreadPoolExecutor` de 4 hilos.
  - `_DST_LOCK` + `touch()` en `audio.export_track_to_spotify` reservan el nombre destino para evitar colisiones.
  - Los originales se juntan (`_defer_trash` → `pending_trash`) y van a la Papelera en **una sola** llamada.
  - Se registra `[export/batch]` con tiempos en `data/app.log`.

### 7.3 Lista lateral: selección y estado por pestaña
- **Ctrl+clic** alterna y **Shift+clic** selecciona un rango (`state.selAnchor`, `selectRange`, `syncChecks` en `renderTrackList`). **✕ Quitar** (`#btn-clear-selection`) limpia la selección.
- Al cambiar entre *Inbox iCloud* y *Biblioteca Spotify* se conserva canción activa, scroll, búsqueda, filtro de carpeta y selección (`state.viewByMode[mode]` en `switchSourceMode`; `state.pendingScroll` / `state.pendingFilter`).
- Tras papelera/reemplazar asíncronos ya no salta al principio: `trashTracks` captura el modo y la siguiente canción, y `loadInbox(keepSelection, preferId)` respeta lo que el usuario haya seleccionado entretanto.

### 7.4 Edición por lotes (`#batch-edit-modal`, `openBatchEditModal` / `applyBatchEdit`)
- Campos comunes `be-*` (álbum, artista, año, género…). Si cambia el álbum y no tocaste la carpeta, la carpeta sigue al álbum (comparación con `dataset.orig`).
- Opciones del conjunto:
  - mover/copiar del Inbox (`be-file-action`)
  - número de pista en el nombre (`be-include-track`)
  - carátula de la canción activa / embebida / ninguna (`be-cover`)
  - comentario (`be-comment`)
  - renumerar pistas (`be-renumber`)

### 7.5 Motor de búsqueda de versiones (`scanner.py`)
- `_normalize_match_key` quita apóstrofes (`lets do it` ≈ `LET'S DO IT`).
- `split_artists` separa `x`, `&`, `feat.`, comas, etc.
- `find_existing_variants(title, tracks, artist, raw_name, duration, limit, audio_matches)` puntúa título, artistas, nombre crudo y duración:
  - Artistas por **conteo**: 2 o más coincidencias = 1,0 (y basta para incluir); 1 = 0,5.
  - Busca aunque no haya título.
- **Caché de tags** `data/library_index.json` en `scan_spotify_library`: escaneo en frío unos 27 s, en caliente unos 0,06 s.

### 7.6 Huellas acústicas (`fingerprint.py` + `tools/fpcalc.exe`)
- `fpcalc -raw -length 120 -json`: huella de los primeros 120 s.
- Similitud = mejor tasa de error de bits (BER) en desplazamientos de ±80 frames (unos ±10 s), con `np.bitwise_count`. `sim = max(0, (0.5 - ber) / 0.5)`.
- `best_matches` hace una pasada gruesa vectorizada (`sliding_window_view`) y luego una fina sobre los 40 mejores.
- **Actualización automática:** `_refresh_spotify_cache` llama a `ensure_library_fingerprints`.
  - Un hilo daemon `fp-indexer` calcula solo las canciones nuevas o cambiadas (tamaño + mtime) y guarda cada 25.
  - Los archivos que fallan se apuntan en `_meta` para no reintentarlos.
  - El progreso sale en la barra superior (`/api/fingerprint/status`).
- Referencias medidas:
  - recodificado 0,997
  - con silencio añadido 0,941
  - canción distinta 0,059

### 7.7 Reproductor con forma de onda (`web/waveform.js`)
- `WaveformPlayer`: canvas con barras y reflejo, arrastrar para buscar (pointer capture), `ResizeObserver`.
- Picos desde `/api/peaks` (`audio.compute_peaks`, con caché). Los `<audio>` siguen existiendo, ocultos.
- Instancias `state.waveMain` (Inbox) y `state.waveSpotify` (morado `rgb(192,132,252)`).
- **Búsqueda cruzada A/B:** clic en una onda pausa la otra y reproduce en ese punto.

### 7.8 Carátulas (`covers.py` + estilos)
- Más resultados; **iTunes primero**. Genius vía DDG `site:genius.com`, con filtro `_looks_square`, en `_search_ddgs(query, max_results, raw, source)`.
  - Se probó `primp` con *impersonate* y falló (valor no válido). Se dejó así a petición del usuario.
- Rejilla de "cartas" apiladas e inclinadas (`.cover-thumb` en filas de 46 px, `.cover-card` absoluta con `pointer-events:none`, giro con `--rot` / `--dx`) para que el hover no tape la fila siguiente.
- Botón de buscar alineado (`.cover-search-row`).

### 7.9 Ventanas CMD y barra superior
- Todas las llamadas a `subprocess` (FFmpeg, yt-dlp, fpcalc) usan `creationflags=CREATE_NO_WINDOW` (`_NO_WINDOW` en `audio.py`, `downloader.py`, `fingerprint.py`) para que no salgan consolas bajo `pythonw`.
- **Barra de enlace:** `#url-drawer` vive en `.topbar-actions`, a la izquierda de **+ Enlace**, en una sola línea: input, casilla Playlist, **Bajar** y estado. Estilos en `.url-drawer` dentro de `styles.css`.

### 7.10 Descartado / no posible
- **Meter archivos locales en playlists de Spotify por script:** la Web API no permite añadir pistas locales a playlists. El usuario lo descartó.

### 7.11 Limpieza automática (`maintenance.py`, se llama en `app.py`)
- `trim_log`: si `app.log` pasa de 1 MB, se queda con los últimos 200 KB (antes de abrirlo).
- `run_startup_cleanup` (tras `parse_args`):
  - borra solo las carpetas de **caché** de `data/window_profile` (no cookies ni ajustes de la ventana)
  - portadas de `data/covers` que ningún preset usa y con más de 7 días
  - copias de `data/audio_backups` con más de 30 días (`audio_edit.clean_old_backups`)
- **Descargas sin usar:** `record_downloads` apunta cada descarga por enlace en `data/downloads.json`. Si a los 14 días sigue en el Inbox sin guardar, `/api/status` la devuelve y sale un aviso. **No se borra sola.**
- La primera limpieza liberó unos 505 MB.

### 7.12 Mover del Inbox después de guardar + bug del archivo bloqueado
- Botón **Mover del Inbox** (`.btn-move-saved`) en la tarjeta de canciones "Guardada" → `moveSavedOutOfInbox` → `/api/inbox/move-saved`. Sirve para cuando se guardó sin marcar "Mover del Inbox".
- **Bug resuelto (Windows bloquea archivos abiertos):** el `<audio>` del reproductor deja la descarga a medias y el servidor mantiene el archivo abierto. Windows no deja moverlo, renombrarlo ni mandarlo a la Papelera, y el error se tragaba en silencio (canción "Guardada" pero aún en el Inbox).
  - `releaseMainAudio()` / `restoreMainAudio()` en `app.js`: se suelta el reproductor (y se cierra el comparador) antes de guardar, guardar en lote, mover y abrir el editor de audio; luego se vuelve a cargar.
  - `scanner.trash_files_safely` reintenta 6 veces con espera creciente y, si el archivo sigue ahí, lanza error.
  - `audio.export_track_to_spotify` devuelve `move_error`; el lote pone `"archivo en uso"`. La interfaz avisa y sugiere el botón de la tarjeta.
  - **Regla:** cualquier función nueva que mueva, renombre o sobrescriba un archivo del Inbox debe llamar antes a `releaseMainAudio()`.

### 7.13 Editor de audio (`web/audio-editor.js` + `spoti_tagger/audio_edit.py`)
- Botón **✂ Editar audio** (`#btn-edit-audio`, oculto en modo Biblioteca Spotify) → `AudioEditor.open(rel, title, onAudioEdited, restoreMainAudio)`.
- **Interfaz:** onda principal con zoom (rueda) y vista general arrastrable; asas INICIO/FIN; arrastrar = seleccionar rango; clic = ir a ese punto. Tarjetas Corte (con **Recortar silencio** por umbral), Fundidos, Volumen (+ **Normalizar** a -14 LUFS con techo -1 dBTP, ganancia estática) y Ecualizador de 5 bandas con curva y espectro en vivo. Medidor con indicador CLIP, bucle, A/B (sin efectos) y atajos (Espacio, I, O, B, L, +, -, Inicio, Esc).
- **Vista previa** con Web Audio (Biquad highpass / lowshelf 120 Hz / peaking 1 kHz Q 0,8 / highshelf 8 kHz) que imita los mismos filtros de FFmpeg (`atrim`, `highpass`, `lowshelf`/`highshelf` `t=s:w=1`, `equalizer t=q`, `volume`, `afade`). La curva de EQ se dibuja con filtros sueltos, no con los de la vista previa.
- **Aplicar:** escribe primero un temporal `.{stem}.editando{ext}`, copia los tags (mutagen: mp3/m4a/flac) y **guarda el original solo la primera vez** en `data/audio_backups`. Luego `os.replace` con 6 reintentos. Si solo hay corte en mp3/m4a se hace sin pérdida (`-c copy`); si no, se recodifica (mp3 320k, m4a AAC 256k, flac, wav pcm_s16le, ogg, opus). **Deshacer** restaura el original.
- Probado: backend aplicar/deshacer con archivo generado; interfaz en el navegador (detección de silencio, medición de LUFS). "Aplicar" no se probó desde la interfaz con archivos reales.

### 7.14 Descarga desde pillows.su (`_download_pillows` en `downloader.py`)
- Hosts aceptados: `pillows.su`, `api.pillows.su`, `pillowcase.su` (`PILLOWS_HOSTS`). Enlaces tipo `pillows.su/f/<id>`.
- Descarga de `https://api.pillows.su/api/download/<id>` (sacado del JS de su web, SvelteKit). Nombre desde `Content-Disposition` (soporta `filename*=UTF-8''`).
- **Formato original sin recodificar** (FLAC/WAV/MP3…); se pasa a MP3 al guardar si está activada la conversión. Los `.zip` se descomprimen (solo audio; si hay varios, en una carpeta con el nombre del zip).
- Errores claros: 404 (borrado), 401/403 (privado o requiere sesión), HTML/JSON en vez de archivo (verificación de Cloudflare o caído).
- Probado con servidor local simulado y con un ID falso contra la API real. **Falta probarlo con un enlace real.**

### 7.15 YouTube: restricción de edad y anti-bot (cookies + motor JS)
- Sin sesión no hay forma: se probaron los clientes `tv_embedded`, `web_embedded`, `tv`, `mweb` y `android_vr`, y todos piden iniciar sesión.
- `--cookies-from-browser` **no funciona** en este PC: Chrome bloquea su base de cookies mientras está abierto y Chrome/Edge usan cifrado *App-Bound* que yt-dlp no descifra ("Failed to decrypt with DPAPI"). No hay Firefox.
- **Solución:** botón **🍪** junto a **Bajar** (`#btn-yt-cookies`, `onYtCookiesClick` / `uploadYtCookies` en `app.js`). Se exporta con la extensión de Chrome **"Get cookies.txt LOCALLY"** estando en youtube.com con sesión iniciada. Gris = sin cookies; color = cargadas; parpadea si un vídeo las necesita.
  - `_download_with_ytdlp` prueba **primero sin cookies**; solo si el error contiene `SIGN_IN_MARKERS` reintenta con `--cookies data/youtube_cookies.txt` (yt-dlp lo reescribe y mantiene la sesión fresca).
  - `NeedsCookiesError` → HTTP 401 con mensaje en español: "sube tu cookies.txt" o "han caducado, vuelve a exportarlas".
  - Recomendado al usuario: usar una **cuenta de Google secundaria** para las cookies.
- **Motor JavaScript (importante):** YouTube exige resolver un reto JS ("n challenge"). yt-dlp solo busca **Deno** por defecto; sin él, con sesión iniciada, falla con un engañoso *"This video is age-restricted and only available on YouTube"*. Como hay **Node v24** en el PC, si no existe `deno` se pasa `--js-runtimes node`.
- Probado con un vídeo real con restricción de edad: descarga correcta (MP3 de 6,3 MB con carátula).
- yt-dlp instalado: 2026.11.23 (WinGet). Si YouTube vuelve a fallar de golpe, lo primero es actualizarlo (`winget upgrade yt-dlp`).
- Webs tipo y2mate funcionan sin cookies tuyas porque usan sus propias cuentas y proxies rotativos; se descartó usarlas por detrás (frágiles, con anuncios, audio recomprimido).

### 7.16 Biblioteca → Inbox y buscador por campos
- **Mover al Inbox** (solo en *Biblioteca Spotify*): botón **→ Mover al Inbox** (`#btn-to-inbox-current`) en el editor y **→ Inbox (N)** (`#btn-batch-to-inbox`) en la barra de lote → `moveSpotifyToInbox` → `/api/spotify/move-to-inbox`.
  - `shutil.move` (E: → C: es copia + borrado) con 6 reintentos si el archivo está en uso; si la copia llegó pero el original no se pudo borrar, borra la copia para no duplicar. Suelta antes el reproductor (`releaseMainAudio`).
  - No toca `exported.json`: si era una canción guardada desde el Inbox, "Deshacer guardado" ya no encontrará la copia (normal).
- **Buscador** (`getFilteredItems` + `parseSearchQuery` / `searchFieldsOf` en `app.js`), en ambas pestañas:
  - Busca en nombre, título, artista (y feat./artista del álbum), álbum, año, carpeta, género, versión y comentario. Sin tildes ni mayúsculas (`foldText`).
  - Varias palabras = todas tienen que aparecer. `"frases entre comillas"`.
  - Prefijos para un campo: `artista:` `album:` `año:` `era:` (álbum o carpeta) `titulo:` `carpeta:` `genero:` `version:` (alias cortos `a:` `al:` `y:` `t:`).
  - En la Biblioteca usa los tags del índice (`item.tags` en `/api/library`), sin abrir cada archivo. `library_index.json` guarda ahora también `year` y `genre`; las entradas viejas sin `year` se releen una vez (primer arranque más lento, unos 30 s).
  - La lista de la Biblioteca muestra artista · álbum · año desde esos tags.

