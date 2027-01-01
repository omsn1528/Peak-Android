"""Android entrypoint invoked by PeakCutService via Chaquopy."""
import errno
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path


_HOST = "127.0.0.1"
_PORT = 8765
_HEALTH_URL = f"http://{_HOST}:{_PORT}/healthz"

_start_lock = threading.Lock()
_running = False
_server = None


def _is_server_healthy(timeout: float = 0.8) -> bool:
    """Return True if our local FastAPI server is already responding on /healthz."""
    try:
        with urllib.request.urlopen(_HEALTH_URL, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            body = resp.read(256)
            return b'"ok":true' in body.replace(b" ", b"") or b'"ok": true' in body
    except Exception:
        return False


def _bind_socket_with_retry(host: str, port: int, retries: int = 6, base_delay: float = 0.25):
    """Bind a reusable listening socket with short backoff.

    Returns:
        socket.socket when bound successfully, or None if an existing healthy server
        is already answering on host:port.
    """
    last_exc = None
    for attempt in range(retries):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            sock.listen(128)
            return sock
        except OSError as exc:
            last_exc = exc
            try:
                sock.close()
            except OSError:
                pass
            if exc.errno == errno.EADDRINUSE:
                if _is_server_healthy():
                    return None
                if attempt < retries - 1:
                    time.sleep(base_delay * (attempt + 1))
                    continue
            raise
    if last_exc is not None:
        raise last_exc
    return None


def stop():
    """Gracefully stop the embedded uvicorn server (invoked by PeakCutService EXIT action)."""
    global _server
    srv = _server
    if srv is not None:
        srv.should_exit = True


def start(context, files_dir: str, cache_dir: str):
    global _server, _running

    with _start_lock:
        if _running:
            return
        _running = True

    srv = None
    sock = None
    try:
        os.environ["PEAKCUT_ANDROID"] = "1"
        os.environ["PEAKCUT_DATA"] = str(Path(files_dir) / "data")
        web_dir = Path(files_dir) / "web"
        os.environ["PEAKCUT_WEB_DIR"] = str(web_dir)
        # If studio.config / studio.server were already imported before env was set, patch their cached paths.
        _cfg_mod = sys.modules.get("studio.config")
        if _cfg_mod is not None:
            _cfg_mod.WEB_DIR = web_dir
        _srv_mod = sys.modules.get("studio.server")
        if _srv_mod is not None:
            _srv_mod.WEB = web_dir
        os.environ["PEAKCUT_FONTS_DIR"] = str(Path(files_dir) / "fonts")
        os.environ["PEAKCUT_LIBRARY_DIR"] = str(Path(files_dir) / "library")
        os.environ["PEAKCUT_CACHE_DIR"] = cache_dir
        os.environ["PEAKCUT_PUBLIC_URL"] = f"http://{_HOST}:{_PORT}"
        os.environ["PEAKCUT_ACCOUNTS"] = "0"
        os.environ["PEAKCUT_UPDATE_CHECK"] = "1"
        os.environ.setdefault("PEAKCUT_KEEP_DAYS", "7")

        from . import android_bridge, pxlog
        android_bridge.init(context, cache_dir)
        pxlog.start()

        # If a previous server thread is still alive and healthy (rapid open/close/open),
        # reuse it cleanly instead of colliding on port 8765.
        if _is_server_healthy():
            pxlog.log("info", "system", "server_already_running", "ok", context={"port": _PORT})
            android_bridge.update_notification("PeakExe is ready")
            return

        pxlog.log("info", "system", "app_boot", "starting", context={"files_dir": files_dir})

        sock = _bind_socket_with_retry(_HOST, _PORT)
        if sock is None:
            pxlog.log("info", "system", "server_already_running", "ok", context={"port": _PORT})
            android_bridge.update_notification("PeakExe is ready")
            return

        import uvicorn
        from . import server
        cfg = uvicorn.Config(server.app, host=_HOST, port=_PORT, log_level="warning")
        srv = uvicorn.Server(cfg)
        with _start_lock:
            _server = srv
        # Uvicorn runs in a Kotlin background thread, not Python's main thread
        srv.install_signal_handlers = lambda: None
        android_bridge.update_notification("PeakExe is ready")
        pxlog.log("info", "system", "server_ready", "ok", context={"port": _PORT})
        bound_sock = sock
        sock = None  # ownership transferred to uvicorn
        srv.run(sockets=[bound_sock])
    except SystemExit as exc:
        # Never let SystemExit propagate across Chaquopy as an uncaught PyException crash.
        if _is_server_healthy():
            pxlog.log("info", "system", "server_already_running", "ok", context={"port": _PORT, "exit_code": exc.code})
            android_bridge.update_notification("PeakExe is ready")
            return
        code = exc.code
        if code not in (None, 0):
            err = traceback.format_exc()
            pxlog.log_exc("system", "app_boot", exc, level="error")
            Path(files_dir, "boot_error.txt").write_text(err, encoding="utf-8")
            android_bridge.update_notification(f"PeakExe startup error: SystemExit({code})")
        return
    except BaseException as exc:
        if _is_server_healthy():
            pxlog.log("info", "system", "server_already_running", "ok", context={"port": _PORT, "error": str(exc)})
            android_bridge.update_notification("PeakExe is ready")
            return
        err = traceback.format_exc()
        pxlog.log_exc("system", "app_boot", exc, level="critical")
        Path(files_dir, "boot_error.txt").write_text(err, encoding="utf-8")
        android_bridge.update_notification(f"PeakExe startup error: {exc}")
        raise
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        with _start_lock:
            _running = False
            if srv is not None and _server is srv:
                _server = None
