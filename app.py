"""Punto de entrada de SpotiTagger.

- Por defecto abre una ventana propia de escritorio (sin pestañas de navegador).
- Con `--server` arranca en modo servidor HTTP para acceder desde la red local / móvil en el futuro.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path

from spoti_tagger.config import DATA_DIR, ensure_data_dirs
from spoti_tagger.maintenance import run_startup_cleanup, trim_log


def _setup_windowless_streams() -> None:
    """En Windows con pythonw.exe, sys.stdout y sys.stderr son None.
    Redirige ambos a data/app.log para que uvicorn y los logs nunca fallen.
    """
    ensure_data_dirs()
    log_path = DATA_DIR / "app.log"
    trim_log(log_path)
    if sys.stdout is None or sys.stderr is None:
        log_file = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file


def _show_error_box(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
        except Exception:
            pass


def _find_free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return 8765


def _wait_until_ready(url: str, timeout: float = 12.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _find_app_browser() -> str | None:
    """Busca Edge o Chrome para abrir una ventana de app dedicada (--app sin barras ni pestañas)."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return shutil.which("msedge") or shutil.which("chrome")


def _run_desktop_window(port: int) -> None:
    import uvicorn
    from spoti_tagger.server import app

    url = f"http://127.0.0.1:{port}"
    ensure_data_dirs()

    # log_config=None evita cualquier crash de colores/isatty bajo pythonw.exe
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not _wait_until_ready(f"{url}/api/status"):
        _show_error_box(
            "SpotiTagger",
            "El servidor local no pudo arrancar a tiempo. Revisa data/app.log para más detalles.",
        )
        return

    # 1. Intentar pywebview si está instalado
    try:
        import webview  # type: ignore

        webview.create_window(
            "SpotiTagger",
            url,
            width=1360,
            height=860,
            min_size=(1024, 680),
            background_color="#121212",
        )
        webview.start()
        server.should_exit = True
        return
    except Exception:
        pass

    # 2. Ventana nativa dedicada con Edge/Chrome en modo --app (perfil aislado, sin pestañas ni barra URL)
    browser = _find_app_browser()
    if browser:
        from spoti_tagger.server import get_last_heartbeat

        profile_dir = DATA_DIR / "window_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        launched_at = time.time()
        proc = subprocess.Popen(
            [
                browser,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1380,880",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=TranslateUI",
            ]
        )
        proc.wait()

        # Si Edge delegó la ventana a otro proceso existente y el lanzador cerró rápido,
        # mantenemos el backend vivo mientras la ventana siga enviando heartbeats.
        if time.time() - launched_at < 6.0:
            grace_until = time.time() + 18.0
            while thread.is_alive():
                now = time.time()
                last_hb = get_last_heartbeat()
                if last_hb > 0 and (now - last_hb) > 8.0:
                    break
                if last_hb == 0 and now > grace_until:
                    break
                time.sleep(1.0)

        server.should_exit = True
        return

    # 3. Último recurso: navegador por defecto
    import webbrowser

    webbrowser.open(url)
    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        server.should_exit = True


def main() -> None:
    _setup_windowless_streams()

    parser = argparse.ArgumentParser(description="SpotiTagger - Organizador de Spotify Local Files")
    parser.add_argument(
        "--server",
        action="store_true",
        help="Arranca en modo servidor HTTP (preparado para servidor propio / acceso desde móvil).",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Host en modo --server (por defecto 0.0.0.0).")
    parser.add_argument("--port", type=int, default=8765, help="Puerto HTTP (por defecto 8765).")
    args = parser.parse_args()

    cleanup = run_startup_cleanup()
    freed_mb = cleanup.get("cache_freed_bytes", 0) / 1_000_000
    if freed_mb >= 1 or cleanup.get("covers_removed"):
        print(f"[limpieza] caché liberada: {freed_mb:.0f} MB · carátulas huérfanas borradas: {cleanup.get('covers_removed', 0)}")

    try:
        if args.server:
            import uvicorn
            from spoti_tagger.server import app

            print(f"SpotiTagger (Modo Servidor) escuchando en http://{args.host}:{args.port}")
            uvicorn.run(app, host=args.host, port=args.port)
        else:
            port = _find_free_port(args.port)
            _run_desktop_window(port)
    except Exception:
        tb = traceback.format_exc()
        try:
            (DATA_DIR / "app.log").write_text(tb, encoding="utf-8")
        except Exception:
            pass
        _show_error_box("Error al iniciar SpotiTagger", tb[-1200:])
        raise


if __name__ == "__main__":
    main()
