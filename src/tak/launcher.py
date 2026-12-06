"""Zero-admin desktop launcher binding FastAPI strictly on 127.0.0.1 and opening Edge/Chrome."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from tak.paths import get_app_root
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
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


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

    port = find_free_port(preferred=args.port, host="127.0.0.1")
    url = f"http://127.0.0.1:{port}"
    server_ref: dict[str, uvicorn.Server] = {}

    def request_shutdown() -> None:
        srv = server_ref.get("server")
        if srv is not None:
            srv.should_exit = True

    app = create_app(app_root=get_app_root(), shutdown_callback=request_shutdown)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    server_ref["server"] = server

    opener = threading.Thread(target=_wait_and_open, args=(url, args.no_browser), daemon=True)
    opener.start()

    print(f"TAK uruchomiony lokalnie pod adresem: {url}")
    server.run()


if __name__ == "__main__":
    main()
