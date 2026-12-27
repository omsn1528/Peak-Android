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


def disable_mediacodec():
    """Disable MediaCodec HW encoding for the rest of this session after a real encode failure."""
    global _mc_ok
    _mc_ok = False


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
                def _fix_ass(m):
                    p = Path(m.group(1))
                    ap = p if p.is_absolute() else (cwd_p / p)
                    return f"ass={ap}:fontsdir={fonts_dir}"
                a = re.sub(
                    r"ass=(?:filename=)?([^:;\[]+):fontsdir=[^\[;\]]+",
                    _fix_ass,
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


def app_update_info() -> dict:
    """Return installed Android APK versionCode, versionName, buildDate, signing cert SHA-256, and installer permission."""
    if not is_android() or _ctx is None:
        return {}
    try:
        import hashlib
        from android.os import Build
        from android.content.pm import PackageManager
        pm = _ctx.getPackageManager()
        pkg = _ctx.getPackageName()
        flags = PackageManager.GET_SIGNING_CERTIFICATES if Build.VERSION.SDK_INT >= 28 else PackageManager.GET_SIGNATURES
        info = pm.getPackageInfo(pkg, flags)
        vcode = int(info.getLongVersionCode()) if Build.VERSION.SDK_INT >= 28 else int(info.versionCode)
        vname = str(info.versionName or "").strip()
        cert_hex = ""
        try:
            sigs = []
            if Build.VERSION.SDK_INT >= 28:
                si = info.signingInfo
                if si is not None:
                    sigs = list(si.getApkContentsSigners() or si.getSigningCertificateHistory() or [])
            else:
                sigs = list(info.signatures or [])
            if sigs:
                cert_bytes = bytes(sigs[0].toByteArray())
                cert_hex = hashlib.sha256(cert_bytes).hexdigest().lower()
        except Exception:
            cert_hex = ""
        can_inst = True
        if Build.VERSION.SDK_INT >= 26:
            try:
                can_inst = bool(pm.canRequestPackageInstalls())
            except Exception:
                can_inst = True
        build_date = ""
        try:
            res = _ctx.getResources()
            rid = res.getIdentifier("build_date", "string", pkg)
            if rid:
                build_date = str(res.getString(rid) or "")
        except Exception:
            pass
        abi = "arm64-v8a"
        try:
            from android.os import Process
            abi = "arm64-v8a" if bool(Process.is64Bit()) else "armeabi-v7a"
        except Exception:
            try:
                import struct
                abi = "arm64-v8a" if struct.calcsize("P") >= 8 else "armeabi-v7a"
            except Exception:
                abi = "arm64-v8a"
        ota_ver = ""
        try:
            prefs = _ctx.getSharedPreferences("peakexe_prefs", 0)
            ota_ver = str(prefs.getString("ota_version", "") or "").strip()
        except Exception:
            ota_ver = ""
        return {
            "versionCode": vcode,
            "versionName": vname,
            "buildDate": build_date,
            "certSha256": cert_hex,
            "canInstall": can_inst,
            "abi": abi,
            "otaVersion": ota_ver,
        }
    except Exception:
        return {}
