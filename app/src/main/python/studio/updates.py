"""Android GitHub Releases auto-updater (DataFlow-style latest-update.json manifest + certificate track matching)."""
import re
import threading
import time

import httpx

from . import android_bridge, config, pxlog

REPO = (config.env("PEAKCUT_UPDATE_REPO") or "omsn1528/PeakExe-Android").strip().strip("/")
ON = config.env("PEAKCUT_UPDATE_CHECK", "1") != "0" and bool(re.fullmatch(r"[\w.\-]+/[\w.\-]+", REPO))
EVERY = 900
UA = {
    "User-Agent": "PeakExe-Android-Updater",
    "Accept": "application/json,application/vnd.github+json",
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}
_state = {"checked": 0.0, "result": None}
_lock = threading.Lock()
_started = False
_client = None


def _http_client() -> httpx.Client:
    """Reuse a single pooled HTTP client with short timeouts so manual update checks feel instant."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.Client(
            http2=False,
            follow_redirects=True,
            timeout=httpx.Timeout(connect=4.0, read=6.0, write=4.0, pool=4.0),
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            headers=UA,
        )
    return _client


def _ver_tuple(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))[:4]]
    return tuple(nums or [0])


def _norm_sha(s: str) -> str:
    return re.sub(r"[^a-f0-9]", "", str(s or "").lower())


def current_version() -> str:
    app = android_bridge.app_update_info()
    if app.get("versionName"):
        return str(app["versionName"]).split("-")[0].strip().lstrip("vV")
    raw = str(getattr(pxlog, "APP_VERSION", "1.4.2")).split("-")[0].strip().lstrip("vV")
    return raw or "1.4.2"


def _local_meta() -> dict:
    app = android_bridge.app_update_info()
    abi = str(app.get("abi") or "").strip().lower()
    if not abi:
        try:
            import struct
            abi = "arm64-v8a" if struct.calcsize("P") >= 8 else "armeabi-v7a"
        except Exception:
            abi = "arm64-v8a"
    cur_v = current_version()
    applied_ota = str(app.get("otaVersion") or "").strip().lstrip("vV")
    display_v = applied_ota if _ver_tuple(applied_ota) > _ver_tuple(cur_v) else cur_v
    return {
        "current": cur_v,
        "applied_ota": applied_ota,
        "display_version": display_v,
        "current_code": int(app.get("versionCode") or 0),
        "installed_build_date": str(app.get("buildDate") or ""),
        "installed_cert": _norm_sha(app.get("certSha256") or ""),
        "can_install": bool(app.get("canInstall", True)),
        "abi": abi,
    }


def _is_newer_apk(latest_ver: str, cur_ver: str, remote_code: int, cur_code: int) -> bool:
    if latest_ver:
        lt = _ver_tuple(latest_ver)
        ct = _ver_tuple(cur_ver)
        ver_cmp = -1 if lt < ct else (1 if lt > ct else 0)
    else:
        ver_cmp = 0
    if ver_cmp < 0:
        return False
    if ver_cmp > 0:
        return True if (remote_code <= 0 or cur_code <= 0) else (remote_code >= cur_code)
    return (remote_code > cur_code) if (remote_code > 0 and cur_code > 0) else False


def _is_arm32(here: dict) -> bool:
    abi = str(here.get("abi") or "").strip().lower()
    return abi in ("armeabi-v7a", "armeabi", "arm32")


def _ota_fields(d: dict, here: dict) -> dict:
    ota_ver = str(d.get("otaVersion") or "").strip().lstrip("vV")
    ota_min_code = int(d.get("otaMinCode") or 0)
    ota_url = str(d.get("otaUrl") or "").strip()
    ota_sha = _norm_sha(d.get("otaSha256") or "")
    ota_size = int(d.get("otaSize") or 0)
    cur_code = int(here.get("current_code") or 0)
    applied_ota = str(here.get("applied_ota") or (android_bridge.app_update_info() or {}).get("otaVersion") or "").strip().lstrip("vV")
    eff_ver = applied_ota if _ver_tuple(applied_ota) > _ver_tuple(here["current"]) else here["current"]
    has_ota = bool(
        ota_url and ota_sha and ota_ver
        and (ota_min_code <= 0 or cur_code >= ota_min_code)
        and _ver_tuple(ota_ver) > _ver_tuple(eff_ver)
    )
    raw_ota_notes = d.get("otaChangelog")
    if isinstance(raw_ota_notes, list):
        ota_notes = [str(x).strip()[:160] for x in raw_ota_notes if str(x).strip()][:8]
    else:
        ota_notes = [re.sub(r"^[-*•#\s]+", "", ln).strip()[:160] for ln in str(raw_ota_notes or "").replace(";", "\n").splitlines() if ln.strip()][:8]
    return {
        "has_ota": has_ota,
        "ota_version": ota_ver,
        "ota_url": ota_url,
        "ota_sha256": ota_sha,
        "ota_size": ota_size,
        "ota_notes": ota_notes,
    }


def _check_manifest(here: dict, now: float) -> dict | None:
    url = f"https://github.com/{REPO}/releases/download/latest/latest-update.json?ts={int(now)}"
    r = _http_client().get(url)
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise RuntimeError(f"manifest HTTP {r.status_code}")
    d = r.json() if isinstance(r.json(), dict) else {}
    if not d:
        return None
    arm32 = _is_arm32(here)
    cur_code = here["current_code"]
    latest_ver = str(d.get("versionName") or "").strip().lstrip("vV")
    if arm32:
        remote_code = int(d.get("arm32VersionCode") or 0)
        arm32_url = str(d.get("arm32ApkUrl") or "").strip()
        # Do not falsely offer the 64-bit APK (or its higher CI build number) to a 32-bit install.
        if not arm32_url or remote_code <= 0:
            return {
                **here,
                "has_update": False,
                **_ota_fields(d, here),
                "latest": latest_ver or here["current"],
                "versionCode": cur_code,
                "buildDate": str(d.get("arm32BuildDate") or d.get("buildDate") or here["installed_build_date"]),
                "tag": str(d.get("tag") or "latest"),
                "checked_at": int(now),
            }
        has_newer = _is_newer_apk(latest_ver, here["current"], remote_code, cur_code)
    else:
        remote_code = int(d.get("versionCode") or 0)
        has_newer = _is_newer_apk(latest_ver, here["current"], remote_code, cur_code)
    if not has_newer:
        return {
            **here,
            "has_update": False,
            **_ota_fields(d, here),
            "latest": latest_ver or here["current"],
            "versionCode": remote_code or cur_code,
            "buildDate": str((d.get("arm32BuildDate") if arm32 else None) or d.get("buildDate") or here["installed_build_date"]),
            "tag": str(d.get("tag") or "latest"),
            "checked_at": int(now),
        }
    signed_cert = _norm_sha((d.get("arm32CertSha256") if arm32 else None) or d.get("signedCertSha256") or "")
    debug_cert = _norm_sha(d.get("debugCertSha256") or "")
    inst_cert = here["installed_cert"]
    if arm32:
        signed_url = str(d.get("arm32ApkUrl") or "").strip()
        debug_url = ""
    else:
        signed_url = str(d.get("signedApkUrl") or "").strip()
        debug_url = str(d.get("debugApkUrl") or "").strip()

    track = "signed"
    sig_ok = True
    if inst_cert and debug_cert and inst_cert == debug_cert and debug_url:
        track = "debug"
    elif inst_cert and signed_cert and inst_cert == signed_cert and signed_url:
        track = "signed"
    elif not signed_url and debug_url:
        track = "debug"
        sig_ok = (not inst_cert or not debug_cert or inst_cert == debug_cert)
    elif inst_cert and signed_cert and inst_cert != signed_cert:
        sig_ok = False

    if track == "debug" and debug_url:
        apk_url = debug_url
        apk_name = str(d.get("debugApkName") or f"PeakExe-v{latest_ver}-debug.apk")
        apk_size = int(d.get("debugApkSize") or 0)
        apk_sha = _norm_sha(d.get("debugApkSha256") or "")
        rem_cert = debug_cert
    elif arm32:
        apk_url = signed_url
        apk_name = str(d.get("arm32ApkName") or f"PeakExe-v{latest_ver}-32bit-armeabi-v7a.apk")
        apk_size = int(d.get("arm32ApkSize") or 0)
        apk_sha = _norm_sha(d.get("arm32ApkSha256") or "")
        rem_cert = signed_cert
    else:
        apk_url = signed_url or debug_url
        apk_name = str(d.get("signedApkName") or f"PeakExe-v{latest_ver}-64bit-arm64-v8a.apk")
        apk_size = int(d.get("signedApkSize") or 0)
        apk_sha = _norm_sha(d.get("signedApkSha256") or "")
        rem_cert = signed_cert

    raw_notes = d.get("changelog")
    if isinstance(raw_notes, list):
        notes = [str(x).strip()[:160] for x in raw_notes if str(x).strip()]
    else:
        notes = [re.sub(r"^[-*#\s]+", "", ln).strip()[:160] for ln in str(raw_notes or "").splitlines() if ln.strip()]
    return {
        **here,
        "has_update": bool(apk_url),
        **_ota_fields(d, here),
        "latest": latest_ver or here["current"],
        "versionCode": remote_code,
        "buildDate": str(d.get("buildDate") or ""),
        "tag": str(d.get("tag") or "latest"),
        "title": f"Update available · v{latest_ver or here['current']}",
        "notes": notes[:10],
        "body": "\n".join(f"• {n}" for n in notes[:10]),
        "apk_url": apk_url,
        "apk_name": apk_name,
        "apk_size": apk_size,
        "apk_sha256": apk_sha,
        "signedCertSha256": signed_cert,
        "debugCertSha256": debug_cert,
        "remote_cert": rem_cert,
        "track": track,
        "signatureCompatible": sig_ok,
        "url": f"https://github.com/{REPO}/releases/tag/{d.get('tag') or 'latest'}",
        "checked_at": int(now),
    }


def _check_release_api(here: dict, now: float) -> dict | None:
    r = _http_client().get(f"https://api.github.com/repos/{REPO}/releases/latest")
    if r.status_code != 200:
        return None
    d = r.json() if isinstance(r.json(), dict) else {}
    tag = str(d.get("tag_name") or "").strip()
    latest_ver = tag.lstrip("vV")
    if not latest_ver or _ver_tuple(latest_ver) <= _ver_tuple(here["current"]):
        return {**here, "has_update": False, "latest": latest_ver or here["current"], "tag": tag or f"v{here['current']}", "checked_at": int(now)}
    assets = d.get("assets") or []
    arm32 = _is_arm32(here)
    if arm32:
        apk = next(
            (a for a in assets if str(a.get("name", "")).lower().endswith(".apk") and "armeabi-v7a" in str(a.get("name", "")).lower()),
            None,
        )
    else:
        apk = (
            next((a for a in assets if str(a.get("name", "")).lower().endswith(".apk") and "armeabi-v7a" not in str(a.get("name", "")).lower() and "debug" not in str(a.get("name", "")).lower()), None)
            or next((a for a in assets if str(a.get("name", "")).lower().endswith(".apk") and "armeabi-v7a" not in str(a.get("name", "")).lower()), None)
        )
    raw_body = str(d.get("body") or "").strip()
    notes = [re.sub(r"^[-*#\s]+", "", ln).strip()[:160] for ln in raw_body.splitlines() if ln.strip()]
    return {
        **here,
        "has_update": bool(apk),
        "latest": latest_ver,
        "versionCode": 0,
        "buildDate": str(d.get("published_at") or "")[:10],
        "tag": tag,
        "title": str(d.get("name") or f"PeakExe {tag}")[:100],
        "body": raw_body[:3000],
        "notes": notes[:10],
        "apk_url": str((apk or {}).get("browser_download_url") or ""),
        "apk_name": str((apk or {}).get("name") or f"PeakExe-{tag}.apk"),
        "apk_size": int((apk or {}).get("size") or 0),
        "apk_sha256": "",
        "track": "debug" if apk and "debug" in str(apk.get("name", "")).lower() else "signed",
        "signatureCompatible": True,
        "url": str(d.get("html_url") or f"https://github.com/{REPO}/releases/latest"),
        "published_at": str(d.get("published_at") or "")[:10],
        "checked_at": int(now),
    }


def check(force: bool = False):
    if not ON:
        return None
    with _lock:
        now = time.time()
        if not force and now - _state["checked"] < EVERY and _state["result"] is not None:
            return _state["result"]
        _state["checked"] = now
        here = _local_meta()
        res = None
        try:
            res = _check_manifest(here, now)
        except Exception:  # noqa: BLE001
            res = None
        if res is None:
            try:
                res = _check_release_api(here, now)
            except Exception:  # noqa: BLE001
                res = None
        if res is not None:
            _state["result"] = res
        return _state["result"]


def latest():
    if not ON:
        return None
    res = _state["result"]
    return res if (res and res.get("has_update")) else None


def start():
    global _started
    if not ON or _started:
        return
    _started = True

    def loop():
        time.sleep(8)
        while True:
            try:
                check(force=False)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(EVERY)
    threading.Thread(target=loop, daemon=True, name="updates").start()
