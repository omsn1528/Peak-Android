"""Bridge between Chaquopy Python and Kotlin FFmpegBridge / GallerySaver / PeakCutService."""
import os
import re
from pathlib import Path

_ctx = None
_cache_dir = ""
_mc_ok = None


def init(context, cache_dir: str):
    global _ctx, _cache_dir
    _ctx = context
    _cache_dir = cache_dir


def is_android() -> bool:
    return os.environ.get("PEAKCUT_ANDROID") == "1"


def mediacodec_ok() -> bool:
    global _mc_ok
    if _mc_ok is not None:
        return _mc_ok
    if not is_android():
        _mc_ok = False
        return False
    try:
        from com.peakcut.app import FFmpegBridge
        _mc_ok = bool(FFmpegBridge.mediacodecOk(_cache_dir))
    except Exception:
        _mc_ok = False
    return _mc_ok


def run_ffmpeg(cmd: list, cwd=None) -> tuple[int, str]:
    """Execute an ffmpeg command list via FFmpegKit on Android."""
    from com.peakcut.app import FFmpegBridge
    args = [str(x) for x in cmd[1:]]
    if cwd:
        cwd_p = Path(cwd)
        fixed = []
        i = 0
        while i < len(args):
            a = args[i]
            if a == "-i" and i + 1 < len(args):
                inp_raw = args[i + 1]
                fixed.append("-i")
                if "://" in inp_raw:
                    fixed.append(inp_raw)
                else:
                    inp = Path(inp_raw)
                    fixed.append(str(inp if inp.is_absolute() else (cwd_p / inp)))
                i += 2
                continue
            if "ass=" in a:
                fonts_dir = os.environ.get("PEAKCUT_FONTS_DIR", str(cwd_p / "f"))
                a = re.sub(
                    r"ass=([^:]+):fontsdir=[^\[]+",
                    lambda m: f"ass={cwd_p / m.group(1)}:fontsdir={fonts_dir}",
                    a,
                )
                fixed.append(a)
                i += 1
                continue
            fixed.append(a)
            i += 1
        if fixed and fixed[-1] not in ("-", "null") and not fixed[-1].startswith("-"):
            out_p = Path(fixed[-1])
            if not out_p.is_absolute():
                fixed[-1] = str(cwd_p / out_p)
        args = fixed
    res = FFmpegBridge.run(args)
    ok = bool(res.get("ok"))
    return (0 if ok else int(res.get("code") or 1)), str(res.get("output") or "")


def probe(path: str) -> dict:
    from com.peakcut.app import FFmpegBridge
    res = FFmpegBridge.probe(str(path))
    if not res.get("ok"):
        raise RuntimeError(str(res.get("error") or "ffprobe failed"))
    return {
        "duration": float(res.get("duration") or 0.0),
        "width": int(res.get("width") or 0),
        "height": int(res.get("height") or 0),
    }


def save_to_gallery(path: str, title: str) -> str:
    if not is_android() or _ctx is None:
        return str(path)
    from com.peakcut.app import GallerySaver
    return str(GallerySaver.saveClip(_ctx, str(path), title or "PeakExe_Clip"))


def update_notification(text: str):
    if not is_android():
        return
    try:
        from com.peakcut.app import PeakCutService
        svc = PeakCutService.Companion.getInstance()
        if svc is not None:
            svc.updateStatus(str(text))
    except Exception:
        pass


def notify_done(title: str, body: str, job_id: str = "", is_error: bool = False):
    """Show a high-priority Android notification (visible while user is in YouTube or another app)."""
    if not is_android():
        return
    try:
        from com.peakcut.app import PeakCutService
        svc = PeakCutService.Companion.getInstance()
        if svc is not None:
            svc.notifyDone(str(title), str(body), str(job_id or ""), bool(is_error))
    except Exception:
        pass


def device_info() -> str:
    try:
        from com.peakcut.app import PeakCutService
        svc = PeakCutService.Companion.getInstance()
        if svc is not None:
            return str(svc.deviceInfo())
    except Exception:
        pass
    return "Android Device"
