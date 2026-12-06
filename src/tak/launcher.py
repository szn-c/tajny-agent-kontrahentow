"""Zero-admin desktop launcher binding FastAPI strictly on 127.0.0.1 and opening Edge/Chrome."""

from __future__ import annotations

import argparse
import io
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import uvicorn

from tak.paths import get_app_root, get_data_dir
from tak.web.app import create_app


def find_free_port(preferred: int = 8765, host: str = "127.0.0.1") -> int:
    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    raise RuntimeError("Nie udało się znaleźć wolnego portu lokalnego.")


def find_app_browser() -> str | None:
    """Locate Microsoft Edge or Google Chrome/Chromium for borderless --app desktop mode."""
    exe_names = [
        "msedge",
        "msedge.exe",
        "chrome",
        "chrome.exe",
        "google-chrome",
        "chromium",
        "chromium-browser",
    ]
    for name in exe_names:
        found = shutil.which(name)
        if found:
            return found

    if sys.platform == "win32":
        win_roots = [
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_paths = [
            r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
        ]
        for root in win_roots:
            if not root:
                continue
            for rel in rel_paths:
                candidate = Path(root) / rel
                if candidate.is_file():
                    return str(candidate)
    return None


def open_desktop_window(url: str) -> None:
    browser_exe = find_app_browser()
    if browser_exe:
        try:
            subprocess.Popen(
                [browser_exe, f"--app={url}", "--new-window"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


class _NullStream(io.TextIOBase):
    """No-op text stream for windowed (console=False) builds where stdio is None."""

    encoding = "utf-8"

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        return len(s)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False


def configure_launcher_logging(app_root: Path) -> Path:
    """Redirect None stdio in windowed Windows builds and configure rotating file logging."""
    log_path = get_data_dir(app_root) / "tak.log"
    stderr_is_real_tty = sys.stderr is not None and bool(
        getattr(sys.stderr, "isatty", lambda: False)()
    )
    if sys.stdout is None:
        sys.stdout = _NullStream()
    if sys.stderr is None:
        sys.stderr = _NullStream()

    root_logger = logging.getLogger()
    resolved_target = log_path.resolve()
    has_file_handler = any(
        isinstance(handler, RotatingFileHandler)
        and Path(handler.baseFilename).resolve() == resolved_target
        for handler in root_logger.handlers
    )
    if not has_file_handler:
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

        if stderr_is_real_tty:
            stream_handler = logging.StreamHandler(sys.stderr)
            stream_handler.setFormatter(formatter)
            root_logger.addHandler(stream_handler)

    if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
        root_logger.setLevel(logging.INFO)

    return log_path


def build_uvicorn_config(app: Any, port: int, host: str = "127.0.0.1") -> uvicorn.Config:
    """Build a uvicorn Config safe for PyInstaller console=False builds (no isatty formatter)."""
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        log_config=None,
        use_colors=False,
        access_log=False,
        loop="asyncio",
        http="h11",
        ws="none",
        lifespan="on",
    )


def _wait_and_open(url: str, no_browser: bool) -> None:
    health_url = f"{url}/api/health"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.15)
    if not no_browser:
        open_desktop_window(url)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="TAK – Tajny Agent Kontrahentów")
    parser.add_argument("--port", type=int, default=8765, help="Preferowany port localhost")
    parser.add_argument("--no-browser", action="store_true", help="Nie otwieraj automatycznie okna")
    args = parser.parse_args(argv)

    app_root = get_app_root()
    configure_launcher_logging(app_root)
    logger = logging.getLogger("tak.launcher")

    try:
        port = find_free_port(preferred=args.port, host="127.0.0.1")
        url = f"http://127.0.0.1:{port}"
        server_ref: dict[str, uvicorn.Server] = {}

        def request_shutdown() -> None:
            srv = server_ref.get("server")
            if srv is not None:
                srv.should_exit = True

        app = create_app(app_root=app_root, shutdown_callback=request_shutdown)
        config = build_uvicorn_config(app, port=port, host="127.0.0.1")
        server = uvicorn.Server(config)
        server_ref["server"] = server

        opener = threading.Thread(target=_wait_and_open, args=(url, args.no_browser), daemon=True)
        opener.start()

        logger.info("TAK uruchomiony lokalnie pod adresem: %s", url)
        print(f"TAK uruchomiony lokalnie pod adresem: {url}")
        server.run()
    except Exception:
        logger.exception("Krytyczny błąd uruchomienia TAK")
        raise


if __name__ == "__main__":
    main()
