# SpotiTagger

Organizador y etiquetador de escritorio pensado para colecciones de **leaks / unreleased** y archivos locales de **Spotify**.

## Cómo abrirlo
- **Modo ventana de escritorio (normal):** haz doble clic en `Launch SpotiTagger.vbs` (abre su propia ventana sin consola negra ni pestañas de navegador).
- **Modo servidor (para el futuro servidor / abrir desde el móvil en tu Wi-Fi):** ejecuta `start_server.bat` o:
  ```powershell
  .\.venv\Scripts\python.exe app.py --server --host 0.0.0.0 --port 8765
  ```

## Requisitos
- Windows, Python 3.11+ y Microsoft Edge (para la ventana de escritorio).
- `ffmpeg` y `yt-dlp` en el PATH (conversión y descargas).
- `fpcalc.exe` de [Chromaprint](https://acoustid.org/chromaprint) en `tools/` (huellas acústicas; no incluido en el repo).

## Instalación
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

## Carpetas
Se configuran en **Ajustes** (por defecto `~/Music/Inbox` y `~/Music/Spotify Local Files`).
- **Inbox:** carpeta de entrada con los archivos sin etiquetar.
- **Spotify Local Files:** carpeta que Spotify lee como archivos locales. Canción suelta en la raíz; álbum/era en `<carpeta>/<Álbum>/`.

## Qué incluye
- **Organizador rápido por reglas** (sin necesitar IA): limpia nombres sucios y separa pista, artista, feat, versión, álbum/era y año.
- **Botón de IA Local (Qwen / Ollama):** listo en la interfaz para activarlo cuando decidas instalarlo en el PC o en tu futuro servidor.
- **Gestión de versiones (`v1`, `v2`, `OG`, `Demo`, `Extended`, `ULTIMATE`...):** chips rápidos y aviso automático si ya tienes otra versión de esa canción en `E:\musica spoti`.
- **Conversor FFmpeg sin tocar dinámicos:** los `.mp3` y `.m4a` no se recodifican; `.flac`, `.wav`, `.opus`, `.webm` y `.ogg` se convierten a MP3 320 kbps sin normalización de volumen.
- **Carátulas rápidas:** arrastrar imagen, pegar con `Ctrl+V`, buscador en Internet por Era (ej. *Yandhi*, *Whole Lotta Red V1*) con recorte automático 1:1 a JPEG para Spotify, y **Presets de Eras** aplicables en 1 clic o por lotes.
- **Comparador A/B mejorado:** editar la versión de Spotify, *Reemplazar*, *Ya la tengo*, *Rellenar datos* y veredicto de calidad y audio.
- **Huellas acústicas (Chromaprint):** detecta la misma grabación aunque tenga otro nombre; se actualiza sola al añadir canciones.
- **Reproductor con forma de onda** tipo SoundCloud, con salto cruzado A/B.
- **Selección múltiple** con Ctrl/Shift+clic, **edición por lotes**, **deshacer guardado** y guardado en lote en paralelo.

Detalles técnicos de todo esto en `CONTEXT.md` (sección 7).
