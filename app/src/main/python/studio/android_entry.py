"""Android entrypoint invoked by PeakCutService via Chaquopy."""
import os
import traceback
from pathlib import Path


_server = None


def stop():
    """Gracefully stop the embedded uvicorn server (invoked by PeakCutService EXIT action)."""
    global _server
    srv = _server
    if srv is not None:
        srv.should_exit = True


def start(context, files_dir: str, cache_dir: str):
    global _server
    os.environ["PEAKCUT_ANDROID"] = "1"
    os.environ["PEAKCUT_DATA"] = str(Path(files_dir) / "data")
    os.environ["PEAKCUT_WEB_DIR"] = str(Path(files_dir) / "web")
    os.environ["PEAKCUT_FONTS_DIR"] = str(Path(files_dir) / "fonts")
    os.environ["PEAKCUT_LIBRARY_DIR"] = str(Path(files_dir) / "library")
    os.environ["PEAKCUT_CACHE_DIR"] = cache_dir
    os.environ["PEAKCUT_PUBLIC_URL"] = "http://127.0.0.1:8765"
    os.environ["PEAKCUT_ACCOUNTS"] = "0"
    os.environ["PEAKCUT_UPDATE_CHECK"] = "1"
    os.environ.setdefault("PEAKCUT_KEEP_DAYS", "7")

    from . import android_bridge, pxlog
    android_bridge.init(context, cache_dir)
    pxlog.start()
    pxlog.log("info", "system", "app_boot", "starting", context={"files_dir": files_dir})

    try:
        import uvicorn
        from . import server
        cfg = uvicorn.Config(server.app, host="127.0.0.1", port=8765, log_level="warning")
        srv = uvicorn.Server(cfg)
        _server = srv
        # Uvicorn runs in a Kotlin background thread, not Python's main thread
        srv.install_signal_handlers = lambda: None
        android_bridge.update_notification("PeakExe is ready")
        pxlog.log("info", "system", "server_ready", "ok", context={"port": 8765})
        srv.run()
    except BaseException as exc:
        err = traceback.format_exc()
        pxlog.log_exc("system", "app_boot", exc, level="critical")
        Path(files_dir, "boot_error.txt").write_text(err, encoding="utf-8")
        android_bridge.update_notification(f"PeakExe startup error: {exc}")
        raise
