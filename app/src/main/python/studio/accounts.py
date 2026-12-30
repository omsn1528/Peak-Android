"""Each user's connected social accounts, app credentials, and posting settings (YouTube, Instagram, TikTok, X, LinkedIn, Threads, and Zernio)."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from . import config, ctx, db, pxlog

_lock = threading.RLock()
_states: dict = {}
_pkce: dict = {}
_apps_seen = {"at": None, "data": {}}

YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
IG = "https://graph.instagram.com"
FB = "https://graph.facebook.com/v21.0"
IG_UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
IG_SCOPES = "instagram_business_basic,instagram_business_content_publish"
TT = "https://open.tiktokapis.com/v2"
TT_SCOPES = "user.info.basic,video.publish,video.upload"
XAPI = "https://api.x.com/2"
X_SCOPES = "tweet.read tweet.write users.read media offline.access"
LI_AUTH = "https://www.linkedin.com/oauth/v2"
LI_API = "https://api.linkedin.com"
LI_SCOPES = "openid profile w_member_social"
TH = "https://graph.threads.com"
TH_SCOPES = "threads_basic,threads_content_publish"

PLATFORM_NAMES = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "twitter": "X",
    "linkedin": "LinkedIn",
    "threads": "Threads",
}
ZERNIO_NAMES = {**PLATFORM_NAMES}

MAX_DAILY_SLOTS = 12
SLOT_FULL_MSG = "Your schedule is full right now. Remove or pause a slot before adding another."
AUTO_SLOT_GAP_CHOICES = (30, 60, 120, 180)
RANDOM_RANGE_CHOICES = (0, 1, 2, 3, 5)
VIDEO_QUALITY_CHOICES = (480, 720, 1080)
DEFAULT_LANG_CHOICES = ("auto", "en", "hi")
DEFAULT_SLOTS = [
    {"id": "slot_0900", "time": "09:00", "enabled": True},
]

APPS = {
    "google": ("Client ID", "Client secret", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
    "instagram": ("Instagram app ID", "Instagram app secret", "PEAKCUT_IG_APP_ID", "PEAKCUT_IG_APP_SECRET"),
    "tiktok": ("Client key", "Client secret", "PEAKCUT_TIKTOK_CLIENT_KEY", "PEAKCUT_TIKTOK_CLIENT_SECRET"),
    "x": ("Client ID", "Client secret", "PEAKCUT_X_CLIENT_ID", "PEAKCUT_X_CLIENT_SECRET"),
    "linkedin": ("Client ID", "Primary client secret", "PEAKCUT_LINKEDIN_CLIENT_ID", "PEAKCUT_LINKEDIN_CLIENT_SECRET"),
    "threads": ("Threads app ID", "Threads app secret", "PEAKCUT_THREADS_APP_ID", "PEAKCUT_THREADS_APP_SECRET"),
}
APP_FOR = {
    "youtube": "google",
    "instagram": "instagram",
    "tiktok": "tiktok",
    "twitter": "x",
    "linkedin": "linkedin",
    "threads": "threads",
}

SECRET_KEYS = ("discord_webhook", "telegram_token")
SETTING_DEFAULTS = {
    "discord_webhook": "",
    "telegram_token": "",
    "telegram_chat": "",
    "paused": False,
    "digest_hour": 8,
    "last_digest": "",
    "tour_done": False,
    "os_seen": False,
    "rated": False,
    "day_limit": 5,
    "custom_slots": list(DEFAULT_SLOTS),
    "auto_slots_paused": False,
    "auto_slot_gap_min": 60,
    "auto_slot_autofill": False,
    "random_schedule": False,
    "random_range": 3,
    "video_quality": 720,
    "default_lang": "auto",
    "default_clip_speed": 1.0,
    "default_captions": True,
    "default_cap_lang": "rom",
    "default_hook_enabled": False,
    "default_hook_text": "",
    "default_desc_enabled": False,
    "default_desc_text": "",
}


def _dir() -> Path:
    d = config.DATA_DIR / "users" / (ctx.uid() or "local")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(name: str, default):
    if config.ACCOUNTS and config.DATABASE_URL:
        val = db.get_doc(ctx.uid(), name)
        return default if val is None else val
    f = _dir() / name
    if not f.exists():
        # migrate legacy subfolder if needed
        alt = _dir() / "accounts" / name
        if not alt.exists():
            return default
        f = alt
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(name: str, val):
    if config.ACCOUNTS and config.DATABASE_URL:
        db.put_doc(ctx.uid(), name, val)
        return
    p = _dir() / name
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(val, indent=2), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(p)
    ctx.bump()


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_saved() -> dict:
    f = _apps_file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _apps_seen["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _apps_seen.update(at=at, data=data if isinstance(data, dict) else {})
    return _apps_seen["data"]


def app_keys(name: str) -> tuple[str, str]:
    saved = _apps_saved().get(name) or {}
    if saved.get("id") and saved.get("secret"):
        cid = str(saved["id"]).strip()
        if name == "google":
            cid = re.sub(r"^https?://", "", cid, flags=re.I).strip("/")
        return cid, str(saved["secret"]).strip()
    if name == "google":
        cid, sec = config.google_client()
        cid = re.sub(r"^https?://", "", cid, flags=re.I).strip("/")
        return cid, sec
    if name not in APPS:
        return "", ""
    _l1, _l2, id_env, secret_env = APPS[name]
    return (config.env(id_env) or "").strip(), (config.env(secret_env) or "").strip()


def ig_config() -> str:
    return str((_apps_saved().get("instagram") or {}).get("config") or config.env("PEAKCUT_IG_CONFIG_ID") or "").strip()


def app_open(platform: str) -> bool:
    if platform not in APP_FOR:
        return False
    return bool((_apps_saved().get(APP_FOR[platform]) or {}).get("open", True))


def can_connect(platform: str) -> bool:
    if platform not in APP_FOR:
        return False
    return all(app_keys(APP_FOR[platform]))


def redirect_for(platform: str) -> str:
    if os.environ.get("PEAKCUT_ANDROID") == "1" and not config.env("PEAKCUT_PUBLIC_URL"):
        # Meta strictly requires https:// for Instagram / Facebook Login for Business redirect URIs.
        scheme = "https" if platform == "instagram" else "http"
        base = f"{scheme}://127.0.0.1:{config.PORT}"
    else:
        base = (config.PUBLIC_URL or f"http://127.0.0.1:{config.PORT}").rstrip("/")
    return f"{base}/oauth/{platform}/callback"


def apps_public() -> dict:
    out = {}
    for platform, name in APP_FOR.items():
        cid, secret = app_keys(name)
        out[platform] = {
            "ready": bool(cid and secret),
            "set": bool(cid and secret),
            "id_label": APPS[name][0],
            "secret_label": APPS[name][1],
            "id": cid,
            "id_hint": cid[:6] + "…" if len(cid) > 10 else cid,
            "secret_set": bool(secret),
            "redirect": redirect_for(platform),
            "https": config.PUBLIC_URL.startswith("https://"),
            "from_dashboard": bool((_apps_saved().get(name) or {}).get("id")),
            "open": app_open(platform),
        }
    out["instagram"].update(
        config_label="Login configuration ID (Facebook login, newer Meta apps)",
        facebook=bool(ig_config()),
        config_hint=ig_config()[:6] + "…" if len(ig_config()) > 10 else ig_config(),
    )
    if "google" not in out:
        out["google"] = dict(out["youtube"])
    return out


def save_app(platform: str, cid: str = None, secret: str = None, config_id=None, opened=None,
             client_id: str = None, client_secret: str = None) -> dict:
    p = (platform or "").lower().strip()
    if p == "google":
        p = "youtube"
    if p not in APP_FOR:
        raise ValueError("Unknown platform.")
    name = APP_FOR[p]
    raw_id = cid if cid is not None else client_id
    raw_sec = secret if secret is not None else client_secret
    old = _apps_saved().get(name) or {}
    cval = str(raw_id or "").strip()[:200]
    if p == "youtube":
        cval = re.sub(r"^https?://", "", cval, flags=re.I).strip("/")
    sval = str(raw_sec or "").strip()[:300]
    if sval == "••••••••":
        sval = ""
    if raw_id is None and raw_sec is None and opened is not None and old.get("id") and old.get("secret"):
        cval, sval = old["id"], old["secret"]
    else:
        if not cval and not sval:
            raise ValueError(f"Paste the {APPS[name][0]} and {APPS[name][1]}.")
        cval = cval or old.get("id", "")
        if not re.fullmatch(r"[\w.\-]{4,200}", cval):
            raise ValueError(f"Paste the {APPS[name][0]} exactly as the platform shows it.")
        sval = sval or (old.get("secret") if old.get("id") == cval else "")
        if not sval:
            raise ValueError(f"Paste the {APPS[name][1]} too.")
    cfg = str(config_id if config_id is not None else old.get("config", "")).strip()[:60]
    if cfg and not re.fullmatch(r"\d{5,30}", cfg):
        raise ValueError("The login configuration ID is only digits. Paste it exactly as Meta shows it.")
    with _lock:
        data = dict(_apps_saved())
        was_open = (_apps_saved().get(name) or {}).get("open", True)
        data[name] = {
            "id": cval,
            "secret": sval,
            "open": bool(opened) if opened is not None else was_open,
            **({"config": cfg} if cfg and p == "instagram" else {}),
        }
        tmp = _apps_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(_apps_file())
        _apps_seen["at"] = None
    return apps_public()


def _new_state(platform: str) -> str:
    state = secrets.token_urlsafe(16)
    now = time.time()
    for k in [k for k, v in list(_states.items()) if now - v[1] > 900]:
        _states.pop(k, None)
    _states[state] = (ctx.uid(), now, platform)
    return state


def _take_state(state: str, platform: str):
    got = _states.pop(state or "", None)
    if not got or got[0] != ctx.uid() or got[2] != platform or time.time() - got[1] > 900:
        raise ValueError("This sign-in has expired. Press Connect again.")


def connect_url(platform: str) -> str:
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    if not can_connect(platform):
        raise ValueError(f"Add your {PLATFORM_NAMES[platform]} app keys under Settings -> Connected apps first.")
    cid, _ = app_keys(APP_FOR[platform])
    state, redirect = _new_state(platform), redirect_for(platform)
    if platform == "youtube":
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": YT_SCOPES,
            "access_type": "offline", "prompt": "consent", "state": state})
    if platform == "instagram" and ig_config():
        return "https://www.facebook.com/dialog/oauth?" + urlencode({
            "client_id": cid, "config_id": ig_config(), "display": "popup", "override_default_response_type": "true",
            "redirect_uri": redirect, "response_type": "code", "state": state, "prompt": "login"})
    if platform == "instagram":
        return "https://www.instagram.com/oauth/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": IG_SCOPES, "state": state})
    if platform == "twitter":
        verifier = secrets.token_urlsafe(48)
        _pkce[state] = verifier
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return "https://x.com/i/oauth2/authorize?" + urlencode({
            "response_type": "code", "client_id": cid, "redirect_uri": redirect, "scope": X_SCOPES, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"}, quote_via=quote)
    if platform == "linkedin":
        return f"{LI_AUTH}/authorization?" + urlencode({
            "response_type": "code", "client_id": cid, "redirect_uri": redirect, "scope": LI_SCOPES, "state": state}, quote_via=quote)
    if platform == "threads":
        return "https://threads.com/oauth/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": TH_SCOPES, "state": state})
    return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": cid, "redirect_uri": redirect, "response_type": "code", "scope": TT_SCOPES, "state": state})


def connect_finish(platform: str, code: str, state: str) -> dict:
    _take_state(state, platform)
    verifier = _pkce.pop(state or "", "")
    code = (code or "").split("#")[0].strip()
    if not code:
        raise ValueError("The platform did not send a sign-in code. Try again.")
    if platform == "twitter":
        return _x_finish(code, verifier)
    return {
        "youtube": _youtube_finish,
        "instagram": _instagram_finish,
        "tiktok": _tiktok_finish,
        "linkedin": _linkedin_finish,
        "threads": _threads_finish,
    }[platform](code)


def instagram_finish_code(code: str) -> dict:
    clean = (code or "").split("#")[0].strip()
    if not clean:
        raise ValueError("No sign-in code found in that URL. Copy the full address bar URL after tapping Allow on Meta.")
    return _instagram_finish(clean)


def is_zernio(acc) -> bool:
    return bool(acc) and acc.get("via") == "zernio"


def _all() -> list:
    raw = _read("accounts.json", [])
    if not isinstance(raw, list):
        return []
    return [a for a in raw if isinstance(a, dict) and a.get("platform") in (ZERNIO_NAMES if is_zernio(a) else PLATFORM_NAMES)]


def get(aid):
    return next((a for a in _all() if a["id"] == aid), None)


def list_accounts() -> list:
    return [
        {
            "id": a["id"],
            "platform": a["platform"],
            "label": ZERNIO_NAMES.get(a["platform"], a["platform"]),
            "name": a["name"],
            "added": a["added"],
            "detail": a.get("detail", ""),
            "via": a.get("via", ""),
            **({"reconnect": "video.upload" not in a.get("scopes", "")} if a["platform"] == "tiktok" and not is_zernio(a) else {}),
        }
        for a in _all()
    ]


def by_platform(platform: str) -> list:
    return [a["id"] for a in _all() if a["platform"] == platform]


def _put(acc: dict):
    with _lock:
        rest = [a for a in _all() if a["id"] != acc["id"]]
        _write("accounts.json", rest + [acc])


def remove(aid: str):
    with _lock:
        _write("accounts.json", [a for a in _all() if a["id"] != aid])


def _check(r, what: str):
    if r.status_code >= 400:
        raise RuntimeError(f"{what} failed ({r.status_code}): {r.text[:300]}")
    return r


# ------------------------------------------------------------------ YouTube
def youtube_ready() -> bool:
    return can_connect("youtube")


def _youtube_finish(code: str) -> dict:
    cid, secret = app_keys("google")
    tok = _check(
        httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": cid,
                "client_secret": secret,
                "redirect_uri": redirect_for("youtube"),
                "grant_type": "authorization_code",
            },
            timeout=30,
        ),
        "Google sign-in",
    ).json()
    if "refresh_token" not in tok:
        raise ValueError("Google did not return a refresh token. Remove PeakExe access in your Google Account and connect again.")
    ch = _check(
        httpx.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {tok['access_token']}"},
            timeout=30,
        ),
        "Reading YouTube channel",
    ).json()
    if not ch.get("items"):
        raise ValueError("This Google account has no YouTube channel. Create a channel on YouTube first.")
    item = ch["items"][0]
    acc = {
        "id": f"yt_{item['id']}",
        "platform": "youtube",
        "name": item["snippet"]["title"],
        "added": time.time(),
        "refresh_token": tok["refresh_token"],
        "access_token": tok["access_token"],
        "expires": time.time() + tok.get("expires_in", 3600) - 60,
    }
    _put(acc)
    pxlog.log("info", "youtube", "connect", "ok", context={"channel": acc["name"]})
    return acc


def _yt_token(acc: dict) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    cid, secret = app_keys("google")
    tok = _check(
        httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": cid,
                "client_secret": secret,
                "refresh_token": acc["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=30,
        ),
        "Refreshing YouTube sign-in",
    ).json()
    acc.update(access_token=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600) - 60)
    _put(acc)
    return acc["access_token"]


def youtube_upload(acc: dict, path: Path, title: str, description: str, tags: list, privacy: str = "private",
                   publish_at_utc: str = None, lang: str = "", recorded: float = 0):
    token = _yt_token(acc)
    status = {"selfDeclaredMadeForKids": False}
    if publish_at_utc:
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at_utc
    else:
        status["privacyStatus"] = privacy if privacy in ("public", "private", "unlisted") else "private"

    snippet = {
        "title": re.sub(r"[<>]", "", title)[:100] or "Short",
        "description": re.sub(r"[<>]", "", description)[:4900],
        "tags": (tags or [])[:15],
        "categoryId": "20",
        **({"defaultAudioLanguage": lang, "defaultLanguage": lang} if lang else {}),
    }
    meta = {
        "snippet": snippet,
        "status": {
            **status,
            "embeddable": True,
            "publicStatsViewable": True,
            "license": "youtube",
            "containsSyntheticMedia": False,
        },
        **({"recordingDetails": {"recordingDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(recorded))}} if recorded else {}),
    }
    parts = "snippet,status" + (",recordingDetails" if recorded else "")
    size = path.stat().st_size
    pxlog.log("info", "youtube", "upload_start", "starting",
              context={"size_mb": round(size / (1024 * 1024), 2), "privacy": status["privacyStatus"],
                       "publish_at_utc": publish_at_utc or ""})
    start = _check(
        httpx.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": parts},
            json=meta,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Upload-Content-Type": "video/mp4",
                "X-Upload-Content-Length": str(size),
            },
            timeout=60,
        ),
        "Starting YouTube upload",
    )
    upload_url = start.headers["Location"]

    def _chunks():
        with path.open("rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk

    done = _check(
        httpx.put(
            upload_url,
            content=_chunks(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(size),
            },
            timeout=httpx.Timeout(connect=30.0, read=120.0, write=120.0, pool=30.0),
        ),
        "Uploading video to YouTube",
    ).json()
    vid = done["id"]
    pxlog.log("info", "youtube", "upload", "ok", context={"video_id": vid, "publish_at_utc": publish_at_utc or ""})
    return vid, f"https://www.youtube.com/shorts/{vid}"


def youtube_update_status(acc: dict, video_id: str, privacy: str = "private", publish_at_utc: str = None) -> dict:
    token = _yt_token(acc)
    st = {"selfDeclaredMadeForKids": False}
    if publish_at_utc:
        st["privacyStatus"] = "private"
        st["publishAt"] = publish_at_utc
    else:
        st["privacyStatus"] = privacy if privacy in ("public", "private", "unlisted") else "private"
    r = _check(
        httpx.put(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "status"},
            json={"id": video_id, "status": st},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        ),
        "Updating YouTube video status",
    )
    return r.json()


def youtube_video_info(acc: dict, video_id: str) -> dict:
    token = _yt_token(acc)
    r = _check(
        httpx.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "status,processingDetails", "id": video_id},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        ),
        "Reading YouTube video status",
    ).json()
    items = r.get("items") or []
    return items[0] if items else {}


def youtube_states(acc: dict, ids: list) -> dict:
    if not ids:
        return {}
    token = _yt_token(acc)
    out = {}
    for i in range(0, len(ids), 50):
        batch = ids[i:i + 50]
        r = _check(
            httpx.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "status,processingDetails", "id": ",".join(batch)},
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            ),
            "Checking YouTube upload status",
        ).json()
        got = {x["id"]: x for x in r.get("items", [])}
        for vid in batch:
            x = got.get(vid)
            if not x:
                out[vid] = ("deleted", "")
                continue
            st = x.get("status", {})
            proc = x.get("processingDetails", {})
            if st.get("uploadStatus") == "rejected":
                out[vid] = ("rejected", st.get("rejectionReason", ""))
            elif st.get("uploadStatus") in ("processed", "uploaded") and proc.get("processingStatus", "succeeded") == "succeeded":
                out[vid] = ("processed", "")
            else:
                out[vid] = ("processing", "")
    return out


def youtube_views(acc: dict, ids: list) -> dict:
    if not ids:
        return {}
    token = _yt_token(acc)
    out = {}
    for i in range(0, len(ids), 50):
        batch = ids[i:i + 50]
        r = _check(
            httpx.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "statistics", "id": ",".join(batch)},
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            ),
            "Reading YouTube views",
        ).json()
        for item in r.get("items", []):
            views = item.get("statistics", {}).get("viewCount")
            if views is not None:
                out[item["id"]] = int(views)
    return out


# ------------------------------------------------------------------ Instagram
def _fb_long(token: str, cid: str = "", secret: str = "") -> str:
    if not cid:
        cid, secret = app_keys("instagram")
    r = _check(httpx.get(f"{FB}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": cid, "client_secret": secret, "fb_exchange_token": token}, timeout=30),
        "Keeping the Instagram sign-in").json()
    return r.get("access_token") or token


def _ig_probe(token: str):
    ids, notes = [], []
    sub = "id,instagram_business_account{id},connected_instagram_account{id}"
    tries = [
        ("me", f"{FB}/me", {"fields": "id"}),
        ("assigned_ig", f"{FB}/me/assigned_instagram_accounts", {"fields": "id", "limit": 100}),
        ("assigned_pages", f"{FB}/me/assigned_pages", {"fields": sub}),
        ("ig_accounts", f"{FB}/me/instagram_accounts", {"fields": "id"}),
        ("ig_business", f"{FB}/me/instagram_business_accounts", {"fields": "id"}),
    ]
    for name, url, params in tries:
        try:
            r = httpx.get(url, params={**params, "access_token": token}, timeout=20)
        except Exception:  # noqa: BLE001
            notes.append(f"{name}:x"); continue
        try:
            j = r.json() or {}
        except Exception:  # noqa: BLE001
            j = {}
        if r.status_code >= 400:
            notes.append(f"{name}:{(j.get('error') or {}).get('code', r.status_code)}"); continue
        rows = j.get("data") if isinstance(j.get("data"), list) else None
        notes.append(f"{name}:{len(rows) if rows is not None else 'ok'}")
        for row in rows or []:
            if name == "assigned_pages":
                ids += [str((row.get(k) or {}).get("id")) for k in ("instagram_business_account", "connected_instagram_account")
                        if (row.get(k) or {}).get("id")]
            elif row.get("id"):
                ids.append(str(row["id"]))
    if not ids:
        try:
            r = httpx.get(f"{IG}/me", params={"fields": "user_id"}, headers={"Authorization": f"Bearer {token}"}, timeout=20)
            notes.append(f"instagram_api:{r.status_code}")
            if r.status_code < 400 and r.json().get("user_id"):
                return ["ig"], notes
        except Exception:  # noqa: BLE001
            notes.append("instagram_api:x")
    return list(dict.fromkeys(ids)), notes


def _instagram_save_fb(token: str, ig_id: str, fb_user: str = "") -> dict:
    me = _check(httpx.get(f"{FB}/{ig_id}", params={"fields": "id,username", "access_token": token}, timeout=30),
                "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    acc = {"id": f"ig_{me.get('id') or ig_id}", "platform": "instagram", "api": "facebook",
           "name": "@" + str(me.get("username") or ig_id), "added": time.time(),
           "user_id": str(me.get("id") or ig_id), "token": token, "token_time": time.time(),
           "fb_user": fb_user, "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), "")}
    _put(acc)
    return acc


def _instagram_finish_fb(code: str) -> dict:
    cid, secret = app_keys("instagram")
    tok = _check(httpx.get(f"{FB}/oauth/access_token", params={
        "client_id": cid, "client_secret": secret, "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30),
        "Instagram sign-in").json()
    try:
        token = _fb_long(tok["access_token"], cid, secret)
    except Exception:  # noqa: BLE001
        token = tok["access_token"]
    ids, fb_user, scopes, page_ids = [], "", set(), []
    try:
        info = _check(httpx.get(f"{FB}/debug_token", params={"input_token": token, "access_token": f"{cid}|{secret}"}, timeout=30),
                      "Reading what was shared").json().get("data", {})
        fb_user = str(info.get("user_id") or "")
        scopes = set(info.get("scopes") or [])
        for g in info.get("granular_scopes") or []:
            sc = str(g.get("scope", ""))
            scopes.add(sc)
            if sc.startswith("instagram"):
                ids += [str(i) for i in g.get("target_ids") or []]
            elif sc.startswith("pages_"):
                page_ids += [str(i) for i in g.get("target_ids") or []]
    except Exception:  # noqa: BLE001
        pass
    fields = "instagram_business_account{id},connected_instagram_account{id}"
    pages = []
    try:
        pages = _check(httpx.get(f"{FB}/me/accounts", params={"fields": "id," + fields, "limit": 100, "access_token": token}, timeout=30),
                       "Reading the Instagram accounts").json().get("data", []) or []
    except Exception:  # noqa: BLE001
        pass
    seen = {str(p.get("id")) for p in pages}
    for pid in [p for p in dict.fromkeys(page_ids) if p not in seen][:20]:
        try:
            pages.append(_check(httpx.get(f"{FB}/{pid}", params={"fields": "id," + fields, "access_token": token}, timeout=30),
                                "Reading a Page").json())
        except Exception:  # noqa: BLE001
            pass
    for p in pages:
        for k in ("instagram_business_account", "connected_instagram_account"):
            if (p.get(k) or {}).get("id"):
                ids.append(str(p[k]["id"]))
    ids = list(dict.fromkeys(ids))
    notes = []
    if not ids:
        ids, notes = _ig_probe(token)
        if ids and ids[0] == "ig":
            return _instagram_save(token)
    if not ids:
        why = f" (Meta shared: {', '.join(sorted(scopes)) or 'no permissions'}; Pages: {len(pages)}; {' '.join(notes)})"
        if scopes and not {"instagram_basic", "instagram_content_publish"} <= scopes:
            raise ValueError("Instagram was not shared. Connect again and leave every permission ticked." + why)
        if not pages:
            raise ValueError("No Instagram account was shared. Connect again and pick your Instagram account when Meta asks." + why)
        raise ValueError("The shared Facebook Page has no Instagram account linked. Link your Instagram Business or Creator account to that Page, then connect again." + why)
    first = None
    for ig_id in ids[:5]:
        acc = _instagram_save_fb(token, ig_id, fb_user)
        first = first or acc
    return first


def meta_user(signed_request: str) -> str:
    try:
        sig, payload = (signed_request or "").split(".", 1)
        want = base64.urlsafe_b64encode(hmac.new(app_keys("instagram")[1].encode(), payload.encode(), hashlib.sha256).digest()).rstrip(b"=")
        if not hmac.compare_digest(sig.encode(), want):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(data["user_id"])
    except Exception:  # noqa: BLE001
        raise ValueError("That request was not signed by Meta.") from None


def forget_facebook_user(fb_user: str) -> int:
    if not fb_user:
        return 0
    n = 0
    users = config.DATA_DIR / "users"
    for d in users.iterdir() if users.is_dir() else []:
        f = d / "accounts.json"
        if not f.exists():
            f = d / "accounts" / "accounts.json"
        try:
            items = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        keep = [a for a in items if not (a.get("platform") == "instagram" and a.get("fb_user") == fb_user)]
        if len(keep) != len(items):
            with _lock:
                f.write_text(json.dumps(keep, indent=1), encoding="utf-8")
            n += len(items) - len(keep)
    return n


def _instagram_finish(code: str) -> dict:
    if ig_config():
        return _instagram_finish_fb(code)
    cid, secret = app_keys("instagram")
    short = _check(httpx.post("https://api.instagram.com/oauth/access_token", data={
        "client_id": cid, "client_secret": secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30), "Instagram sign-in").json()
    if isinstance(short.get("data"), list) and short["data"]:
        short = short["data"][0]
    if "instagram_business_content_publish" not in str(short.get("permissions", "instagram_business_content_publish")):
        raise ValueError("PeakExe needs permission to publish. Connect again and leave every box ticked.")
    long = _check(httpx.get(f"{IG}/access_token", params={"grant_type": "ig_exchange_token", "client_secret": secret,
                                                         "access_token": short["access_token"]}, timeout=30),
                  "Keeping the Instagram sign-in").json()
    return _instagram_save(long["access_token"])


def _instagram_save(token: str) -> dict:
    me = _check(httpx.get(f"{IG}/me", params={"fields": "user_id,username,account_type"},
                          headers={"Authorization": f"Bearer {token}"}, timeout=30), "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    acc = {"id": f"ig_{me['user_id']}", "platform": "instagram", "name": "@" + me["username"], "added": time.time(),
           "user_id": str(me["user_id"]), "token": token, "token_time": time.time(),
           "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), "")}
    _put(acc)
    return acc


def instagram_add(token: str) -> dict:
    return _instagram_save(token.strip())


def _ig_host(acc) -> str:
    return FB if acc.get("api") == "facebook" else IG


def _ig_token(acc) -> str:
    if acc.get("api") == "facebook":
        if time.time() - acc.get("token_time", 0) > 7 * 86400:
            try:
                acc.update(token=_fb_long(acc["token"]), token_time=time.time())
                _put(acc)
            except Exception:  # noqa: BLE001
                pass
        return acc["token"]
    if time.time() - acc.get("token_time", 0) > 7 * 86400:
        try:
            r = _check(httpx.get(f"{IG}/refresh_access_token", params={"grant_type": "ig_refresh_token"},
                                 headers={"Authorization": f"Bearer {acc['token']}"}, timeout=30), "Refreshing").json()
            acc.update(token=r["access_token"], token_time=time.time())
            _put(acc)
        except Exception:  # noqa: BLE001
            pass
    return acc["token"]


def instagram_upload(acc, path: Path, caption: str, job_id: str = ""):
    token = _ig_token(acc)
    auth = {"Authorization": f"Bearer {token}"}
    uid, host = acc["user_id"], _ig_host(acc)
    if _public_link_ok() and job_id:
        box = _check(httpx.post(f"{host}/{uid}/media", data={"media_type": "REELS", "video_url": clip_link(job_id, path.name),
                                                             "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram post").json()
    else:
        box = _check(httpx.post(f"{host}/{uid}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                             "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram upload").json()
        with path.open("rb") as f:
            _UPLOAD_TIMEOUT = httpx.Timeout(connect=15.0, read=120.0, write=600.0, pool=15.0)
            _check(httpx.post(f"{IG_UPLOAD}/{box['id']}", content=f.read(),
                              headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(path.stat().st_size)}, timeout=_UPLOAD_TIMEOUT),
                   "Uploading to Instagram (or connect through Zernio if Meta requires a public URL)")
    for _ in range(90):
        st = _check(httpx.get(f"{host}/{box['id']}", params={"fields": "status_code,status"}, headers=auth, timeout=30),
                    "Checking the Instagram upload").json()
        if st.get("status_code") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status', st['status_code'])}")
        time.sleep(6)
    else:
        raise RuntimeError("Instagram took too long to process the video.")
    pub = _check(httpx.post(f"{host}/{uid}/media_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60),
                 "Publishing on Instagram").json()
    link = ""
    try:
        link = httpx.get(f"{host}/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


def instagram_views(acc, media_id: str):
    r = httpx.get(f"{_ig_host(acc)}/{media_id}/insights", params={"metric": "views"},
                  headers={"Authorization": f"Bearer {_ig_token(acc)}"}, timeout=30)
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    return int(data[0]["values"][0]["value"]) if data else None


# ------------------------------------------------------------------ TikTok
def _tt(r, what):
    try:
        data = r.json()
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if r.status_code >= 400 or (err and err.get("code") not in (None, "ok")) or isinstance(data.get("error"), str):
        code = err.get("code") or data.get("error") or r.status_code
        msg = err.get("message") or data.get("error_description") or r.text[:200]
        e = RuntimeError(f"{what} failed ({code}): {msg}")
        e.code = code
        raise e
    return data


def _tt_tokens(form: dict) -> dict:
    cid, secret = app_keys("tiktok")
    return _tt(httpx.post(f"{TT}/oauth/token/", data={"client_key": cid, "client_secret": secret, **form},
                          headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "TikTok sign-in")


def _tiktok_finish(code: str) -> dict:
    tok = _tt_tokens({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_for("tiktok")})
    if "video.publish" not in str(tok.get("scope", "")):
        raise ValueError("PeakExe needs permission to post videos. Connect again and allow posting.")
    acc = {"id": f"tt_{tok['open_id']}", "platform": "tiktok", "name": "TikTok account", "added": time.time(),
           "open_id": tok["open_id"], "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
           "scopes": str(tok.get("scope", "")),
           "expires": time.time() + int(tok.get("expires_in", 7200)) - 120}
    try:
        info = _tiktok_creator(acc)
        acc["name"] = "@" + info["creator_username"] if info.get("creator_username") else info.get("creator_nickname") or acc["name"]
    except Exception:  # noqa: BLE001
        pass
    _put(acc)
    return acc


def _tt_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    tok = _tt_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=time.time() + int(tok.get("expires_in", 7200)) - 120)
    _put(acc)
    return acc["access_token"]


def _tt_post(acc, path_, body, what):
    return _tt(httpx.post(f"{TT}{path_}", json=body, timeout=60,
                          headers={"Authorization": f"Bearer {_tt_token(acc)}", "Content-Type": "application/json; charset=UTF-8"}),
               what).get("data") or {}


def _tiktok_creator(acc) -> dict:
    return _tt_post(acc, "/post/publish/creator_info/query/", {}, "Reading the TikTok account")


TT_PRIVACY = {
    "public": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS"],
    "unlisted": ["MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"],
    "private": ["SELF_ONLY"],
}
TT_LEVELS = ("PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY")


def _tt_chunks(size: int) -> tuple:
    if size <= 64_000_000:
        return size, 1
    return 10_000_000, size // 10_000_000


def tiktok_upload(acc, path: Path, caption: str, privacy: str = "public"):
    info = _tiktok_creator(acc)
    options = info.get("privacy_level_options") or ["SELF_ONLY"]
    level = next((p for p in TT_PRIVACY.get(privacy, ["SELF_ONLY"]) if p in options), "SELF_ONLY" if "SELF_ONLY" in options else options[0])
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)

    def init(lv):
        return _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": caption[:2200], "privacy_level": lv, "disable_duet": False, "disable_comment": False,
                          "disable_stitch": False, "video_cover_timestamp_ms": 1000},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}},
            "Starting the TikTok post")
    note = ""
    try:
        box = init(level)
    except RuntimeError as e:
        if "unaudited" not in str(getattr(e, "code", "")) or level == "SELF_ONLY" or "SELF_ONLY" not in options:
            raise
        level, note = "SELF_ONLY", "Posted as private: this TikTok app hasn't passed TikTok's review yet."
        box = init(level)
    _tt_send(box, path, size, chunk, count)
    st = _tt_wait(acc, box["publish_id"], ("PUBLISH_COMPLETE",))
    ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
    user = info.get("creator_username") or ""
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    if note:
        acc["detail"] = "Posts are private until the TikTok app is reviewed"
        _put(acc)
    return str(ids[0]) if ids else box["publish_id"], url


def tiktok_info(aid) -> dict:
    acc = get(aid)
    if not acc or acc.get("platform") != "tiktok" or is_zernio(acc):
        raise ValueError("That TikTok account isn't connected.")
    d = _tiktok_creator(acc)
    return {
        "nickname": d.get("creator_nickname") or acc["name"],
        "username": d.get("creator_username") or "",
        "privacy": [x for x in d.get("privacy_level_options") or [] if x in TT_LEVELS],
        "comment_off": bool(d.get("comment_disabled")),
        "duet_off": bool(d.get("duet_disabled")),
        "stitch_off": bool(d.get("stitch_disabled")),
        "max_seconds": int(d.get("max_video_post_duration_sec") or 0),
    }


def tiktok_choices(raw):
    if not isinstance(raw, dict) or raw.get("mode") not in ("draft", "direct"):
        return None
    if raw["mode"] == "draft":
        return {"mode": "draft"}
    if raw.get("privacy") not in TT_LEVELS:
        raise ValueError("Choose who can see the TikTok post.")
    out = {"mode": "direct", "privacy": raw["privacy"], "title": str(raw.get("title") or "").strip()[:2200],
           **{k: raw.get(k) is True for k in ("comment", "duet", "stitch", "own_brand", "branded")}}
    if raw.get("disclose") is not True:
        out["own_brand"] = out["branded"] = False
    elif not (out["own_brand"] or out["branded"]):
        raise ValueError("Say if the video promotes yourself, a third party, or both.")
    if out["branded"] and out["privacy"] == "SELF_ONLY":
        raise ValueError("Branded content visibility cannot be set to private.")
    return out


def _tt_send(box: dict, path: Path, size: int, chunk: int, count: int):
    with path.open("rb") as f:
        for n in range(count):
            first = n * chunk
            last = size - 1 if n == count - 1 else first + chunk - 1
            part = f.read(last - first + 1)
            r = httpx.put(box["upload_url"], content=part, timeout=httpx.Timeout(connect=15.0, read=120.0, write=600.0, pool=15.0), headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(part)), "Content-Range": f"bytes {first}-{last}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"Uploading to TikTok failed ({r.status_code}): {r.text[:200]}")


def _tt_wait(acc, publish_id: str, done: tuple) -> dict:
    for _ in range(120):
        st = _tt_post(acc, "/post/publish/status/fetch/", {"publish_id": publish_id}, "Checking the TikTok post")
        if st.get("status") in done:
            return st
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok did not publish the video: {st.get('fail_reason') or 'no reason given'}")
        time.sleep(5)
    raise RuntimeError("TikTok took too long with the video.")


def tiktok_draft(acc, path: Path):
    if "video.upload" not in acc.get("scopes", ""):
        raise ValueError("Connect this TikTok account again (Settings, Connected apps) so clips can go to its drafts.")
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)
    box = _tt_post(acc, "/post/publish/inbox/video/init/", {
        "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}},
        "Sending the clip to TikTok")
    _tt_send(box, path, size, chunk, count)
    _tt_wait(acc, box["publish_id"], ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"))
    return box["publish_id"], ""


def tiktok_direct(acc, path: Path, choices: dict):
    info = _tiktok_creator(acc)
    level = choices["privacy"]
    if level not in (info.get("privacy_level_options") or []):
        raise ValueError("TikTok no longer offers that choice of who can see it. Post it again and choose again.")
    most = float(info.get("max_video_post_duration_sec") or 0)
    from . import media
    if most and media.probe(path)["duration"] > most + 0.5:
        raise ValueError(f"This TikTok account can post videos up to {int(most)} seconds. Make the clip shorter.")
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)
    try:
        box = _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": choices["title"], "privacy_level": level,
                          "disable_comment": not choices["comment"] or bool(info.get("comment_disabled")),
                          "disable_duet": not choices["duet"] or bool(info.get("duet_disabled")),
                          "disable_stitch": not choices["stitch"] or bool(info.get("stitch_disabled")),
                          "brand_organic_toggle": choices["own_brand"], "brand_content_toggle": choices["branded"],
                          "video_cover_timestamp_ms": 1000},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}},
            "Starting the TikTok post")
    except RuntimeError as e:
        if "unaudited" in str(getattr(e, "code", "")):
            raise ValueError("This TikTok app hasn't passed TikTok's review yet, so it can only post as Only you.")
        raise
    _tt_send(box, path, size, chunk, count)
    st = _tt_wait(acc, box["publish_id"], ("PUBLISH_COMPLETE",))
    ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
    user = info.get("creator_username") or ""
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    return str(ids[0]) if ids else box["publish_id"], url


def _fit(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _public_link_ok() -> bool:
    return config.PUBLIC_URL.startswith("https://") and not any(
        h in config.PUBLIC_URL for h in ("localhost", "127.0.0.1", "[::1]", ".local", ".test")
    )


# ------------------------------------------------------------------ X (OAuth 2.0 PKCE + v2 media upload)
def _x_tokens(form: dict) -> dict:
    cid, secret = app_keys("x")
    return _check(httpx.post(f"{XAPI}/oauth2/token", data={**form, "client_id": cid}, auth=(cid, secret), timeout=30),
                  "X sign-in").json()


def _x_finish(code: str, verifier: str) -> dict:
    if not verifier:
        raise ValueError("This sign-in has expired. Press Connect again.")
    tok = _x_tokens({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_for("twitter"),
                     "code_verifier": verifier})
    scope = str(tok.get("scope", ""))
    if "tweet.write" not in scope or not ("media" in scope.split() or "media.write" in scope.split()):
        raise ValueError("PeakExe needs permission to post and upload videos. Connect again and allow both.")
    me = _check(httpx.get(f"{XAPI}/users/me", headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30),
                "Reading the X account").json().get("data") or {}
    acc = {"id": f"x_{me['id']}", "platform": "twitter", "name": "@" + me.get("username", "account"), "added": time.time(),
           "user_id": str(me["id"]), "username": me.get("username", ""), "access_token": tok["access_token"],
           "refresh_token": tok.get("refresh_token", ""), "expires": time.time() + int(tok.get("expires_in", 7200)) - 120}
    _put(acc)
    return acc


def _x_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    if not acc.get("refresh_token"):
        raise RuntimeError("The X sign-in has ended. Connect X again in Settings, Connected apps.")
    tok = _x_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=time.time() + int(tok.get("expires_in", 7200)) - 120)
    _put(acc)
    return acc["access_token"]


X_CHUNK = 4 * 1024 * 1024


def x_upload(acc, path: Path, text: str):
    auth = {"Authorization": f"Bearer {_x_token(acc)}"}
    size = path.stat().st_size
    box = _check(httpx.post(f"{XAPI}/media/upload/initialize", json={"media_type": "video/mp4", "total_bytes": size,
                                                                       "media_category": "tweet_video"},
                            headers=auth, timeout=60), "Starting the X upload").json()
    mid = str((box.get("data") or {}).get("id") or "")
    if not mid:
        raise RuntimeError("X didn't say where to upload the video.")
    with path.open("rb") as f:
        n = 0
        while True:
            part = f.read(X_CHUNK)
            if not part:
                break
            _check(httpx.post(f"{XAPI}/media/upload/{mid}/append", data={"segment_index": str(n)},
                              files={"media": ("clip.mp4", part, "application/octet-stream")}, headers=auth, timeout=300),
                   "Uploading to X")
            n += 1
    info = (_check(httpx.post(f"{XAPI}/media/upload/{mid}/finalize", headers=auth, timeout=60), "Finishing the X upload")
            .json().get("data") or {}).get("processing_info")
    for _ in range(120):
        if not info or info.get("state") == "succeeded":
            break
        if info.get("state") == "failed":
            why = (info.get("error") or {}).get("message") if isinstance(info.get("error"), dict) else ""
            raise RuntimeError(f"X couldn't process the video{': ' + why if why else '.'}")
        time.sleep(max(1, min(30, int(info.get("check_after_secs") or 5))))
        info = (_check(httpx.get(f"{XAPI}/media/upload", params={"command": "STATUS", "media_id": mid}, headers=auth, timeout=30),
                       "Checking the X upload").json().get("data") or {}).get("processing_info")
    else:
        raise RuntimeError("X took too long to process the video.")
    post = _check(httpx.post(f"{XAPI}/tweets", json={"text": _fit(text, 280), "media": {"media_ids": [mid]}},
                             headers=auth, timeout=60), "Posting on X").json().get("data") or {}
    pid = str(post.get("id") or "")
    user = acc.get("username") or ""
    return pid, (f"https://x.com/{user}/status/{pid}" if pid and user else "")


# ------------------------------------------------------------------ LinkedIn
def _li_headers(acc) -> dict:
    return {"Authorization": f"Bearer {_li_token(acc)}", "LinkedIn-Version": config.LINKEDIN_VERSION,
            "X-Restli-Protocol-Version": "2.0.0"}


def _linkedin_finish(code: str) -> dict:
    cid, secret = app_keys("linkedin")
    tok = _check(httpx.post(f"{LI_AUTH}/accessToken", data={
        "grant_type": "authorization_code", "code": code, "client_id": cid, "client_secret": secret,
        "redirect_uri": redirect_for("linkedin")}, timeout=30), "LinkedIn sign-in").json()
    if "w_member_social" not in str(tok.get("scope", "w_member_social")):
        raise ValueError("PeakExe needs permission to post. Connect again and allow it.")
    me = _check(httpx.get(f"{LI_API}/v2/userinfo", headers={"Authorization": f"Bearer {tok['access_token']}"}, timeout=30),
                "Reading the LinkedIn profile").json()
    until = time.time() + int(tok.get("expires_in", 5184000)) - 3600
    acc = {"id": f"li_{me['sub']}", "platform": "linkedin", "name": me.get("name") or "LinkedIn profile", "added": time.time(),
           "urn": f"urn:li:person:{me['sub']}", "access_token": tok["access_token"], "refresh_token": tok.get("refresh_token", ""),
           "expires": until, "detail": "Connect again by " + time.strftime("%d %b %Y", time.localtime(until))}
    _put(acc)
    return acc


def _li_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return acc["access_token"]
    if not acc.get("refresh_token"):
        raise RuntimeError("The LinkedIn sign-in has ended (60 days). Connect LinkedIn again in Settings, Connected apps.")
    cid, secret = app_keys("linkedin")
    tok = _check(httpx.post(f"{LI_AUTH}/accessToken", data={"grant_type": "refresh_token", "refresh_token": acc["refresh_token"],
                                                            "client_id": cid, "client_secret": secret}, timeout=30),
                 "Refreshing the LinkedIn sign-in").json()
    until = time.time() + int(tok.get("expires_in", 5184000)) - 3600
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]), expires=until)
    _put(acc)
    return acc["access_token"]


_LITTLE = re.compile(r"([\\|{}@\[\]()<>#*_~])")


def _li_text(text: str) -> str:
    return _LITTLE.sub(r"\\\1", _fit(text, 2900))


def linkedin_upload(acc, path: Path, text: str, title: str):
    h = _li_headers(acc)
    size = path.stat().st_size
    init = _check(httpx.post(f"{LI_API}/rest/videos", params={"action": "initializeUpload"}, headers=h, timeout=60, json={
        "initializeUploadRequest": {"owner": acc["urn"], "fileSizeBytes": size, "uploadCaptions": False, "uploadThumbnail": False}}),
        "Starting the LinkedIn upload").json().get("value") or {}
    video, steps = init.get("video"), init.get("uploadInstructions") or []
    if not video or not steps:
        raise RuntimeError("LinkedIn didn't say where to upload the video.")
    tags = []
    with path.open("rb") as f:
        for st in steps:
            first, last = int(st["firstByte"]), int(st["lastByte"])
            f.seek(first)
            r = httpx.put(st["uploadUrl"], content=f.read(last - first + 1), timeout=600,
                          headers={"Content-Type": "application/octet-stream"})
            if r.status_code >= 400:
                raise RuntimeError(f"Uploading to LinkedIn failed ({r.status_code}).")
            tags.append(r.headers.get("etag", ""))
    _check(httpx.post(f"{LI_API}/rest/videos", params={"action": "finalizeUpload"}, headers=h, timeout=60, json={
        "finalizeUploadRequest": {"video": video, "uploadToken": init.get("uploadToken", ""), "uploadedPartIds": tags}}),
        "Finishing the LinkedIn upload")
    for _ in range(120):
        st = _check(httpx.get(f"{LI_API}/rest/videos/{quote(video, safe='')}", headers=h, timeout=30),
                    "Checking the LinkedIn upload").json()
        if st.get("status") == "AVAILABLE":
            break
        if st.get("status") == "PROCESSING_FAILED":
            raise RuntimeError(f"LinkedIn couldn't process the video: {st.get('processingFailureReason') or 'no reason given'}")
        time.sleep(5)
    else:
        raise RuntimeError("LinkedIn took too long to process the video.")
    r = _check(httpx.post(f"{LI_API}/rest/posts", headers=h, timeout=60, json={
        "author": acc["urn"], "commentary": _li_text(text), "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "content": {"media": {"title": (title or "Clip")[:200], "id": video}},
        "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}), "Posting on LinkedIn")
    urn = r.headers.get("x-restli-id", "")
    return urn, (f"https://www.linkedin.com/feed/update/{urn}/" if urn else "")


# ------------------------------------------------------------------ Threads
def _threads_finish(code: str) -> dict:
    cid, secret = app_keys("threads")
    short = _check(httpx.post(f"{TH}/oauth/access_token", data={
        "client_id": cid, "client_secret": secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("threads"), "code": code}, timeout=30), "Threads sign-in").json()
    long = _check(httpx.get(f"{TH}/access_token", params={"grant_type": "th_exchange_token", "client_secret": secret,
                                                          "access_token": short["access_token"]}, timeout=30),
                  "Keeping the Threads sign-in").json()
    uid = str(short.get("user_id") or "")
    me = _check(httpx.get(f"{TH}/v1.0/{uid or 'me'}", params={"fields": "id,username"},
                          headers={"Authorization": f"Bearer {long['access_token']}"}, timeout=30), "Reading the Threads profile").json()
    uid = str(me.get("id") or uid)
    acc = {"id": f"th_{uid}", "platform": "threads", "name": "@" + (me.get("username") or "threads"), "added": time.time(),
           "user_id": uid, "token": long["access_token"], "token_time": time.time()}
    _put(acc)
    return acc


def _th_token(acc) -> str:
    if time.time() - acc.get("token_time", 0) > 7 * 86400:
        try:
            r = _check(httpx.get(f"{TH}/refresh_access_token", params={"grant_type": "th_refresh_token", "access_token": acc["token"]},
                                 timeout=30), "Refreshing").json()
            acc.update(token=r["access_token"], token_time=time.time())
            _put(acc)
        except Exception:  # noqa: BLE001
            pass
    return acc["token"]


TH_REASONS = {
    "FAILED_DOWNLOADING_VIDEO": "Threads couldn't download the clip from this server.",
    "INVALID_DURATION": "Threads takes videos of up to 5 minutes.",
    "INVALID_ASPEC_RATIO": "Threads didn't accept the video's shape.",
    "FAILED_PROCESSING_VIDEO": "Threads couldn't process the video.",
    "FAILED_PROCESSING_AUDIO": "Threads couldn't process the sound.",
}


def threads_upload(acc, path: Path, text: str, job_id: str):
    if not _public_link_ok():
        raise RuntimeError("Threads direct posting needs a public HTTPS address. Connect Threads through Zernio for direct phone uploads.")
    auth = {"Authorization": f"Bearer {_th_token(acc)}"}
    uid = acc["user_id"]
    box = _check(httpx.post(f"{TH}/v1.0/{uid}/threads", data={"media_type": "VIDEO", "video_url": clip_link(job_id, path.name),
                                                              "text": _fit(text, 500)}, headers=auth, timeout=60),
                 "Starting the Threads post").json()
    for _ in range(60):
        time.sleep(10)
        st = _check(httpx.get(f"{TH}/v1.0/{box['id']}", params={"fields": "status,error_message"}, headers=auth, timeout=30),
                    "Checking the Threads post").json()
        if st.get("status") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status") in ("ERROR", "EXPIRED"):
            why = st.get("error_message") or st["status"]
            raise RuntimeError(TH_REASONS.get(why) or f"Threads didn't accept the video ({why}).")
    else:
        raise RuntimeError("Threads took too long to process the video.")
    pub = _check(httpx.post(f"{TH}/v1.0/{uid}/threads_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60),
                 "Publishing on Threads").json()
    link = ""
    try:
        link = httpx.get(f"{TH}/v1.0/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


# ------------------------------------------------------------------ Signed temporary links & settings
def _link_key() -> bytes:
    f = config.DATA_DIR / "link.key"
    if not f.exists():
        with _lock:
            if not f.exists():
                f.write_bytes(secrets.token_bytes(32))
    return f.read_bytes()


def clip_link(job_id: str, file_name: str, seconds: int = 3600) -> str:
    body = json.dumps([ctx.uid(), job_id, file_name, int(time.time() + seconds)], separators=(",", ":")).encode()
    b = base64.urlsafe_b64encode(body).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
    base = (config.PUBLIC_URL or f"http://127.0.0.1:{config.PORT}").rstrip("/")
    return f"{base}/pub/{b}.{sig}.mp4"


def read_clip_link(token: str):
    try:
        b, sig = token.split(".", 1)
        want = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
        if not hmac.compare_digest(sig, want):
            return None
        uid, jid, fn, exp = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        if time.time() > exp:
            return None
        return uid, jid, fn
    except Exception:
        return None


def settings() -> dict:
    s = dict(SETTING_DEFAULTS)
    saved = _read("account_settings.json", {})
    if isinstance(saved, dict):
        s.update(saved)
    if not isinstance(s.get("custom_slots"), list):
        s["custom_slots"] = list(DEFAULT_SLOTS)
    return s


def save_settings(patch: dict) -> dict:
    with _lock:
        s = settings()
        for k in ("tour_done", "paused", "rated", "os_seen", "auto_slots_paused", "auto_slot_autofill", "random_schedule",
                  "default_captions", "default_hook_enabled", "default_desc_enabled"):
            if k in patch:
                s[k] = bool(patch[k])
        for k in ("discord_webhook", "telegram_token", "telegram_chat", "last_digest"):
            if k in patch and isinstance(patch[k], str):
                s[k] = patch[k].strip()[:300]
        if "video_quality" in patch:
            if isinstance(patch["video_quality"], bool):
                raise ValueError("Video quality must be 480, 720, or 1080.")
            try:
                vq = int(patch["video_quality"])
            except (TypeError, ValueError):
                raise ValueError("Video quality must be 480, 720, or 1080.")
            if vq not in VIDEO_QUALITY_CHOICES:
                raise ValueError("Video quality must be 480, 720, or 1080.")
            s["video_quality"] = vq
        if "default_lang" in patch:
            raw_lang = patch["default_lang"]
            if not isinstance(raw_lang, str):
                raise ValueError("Default language must be auto, en, or hi.")
            dl = raw_lang.strip().lower()
            if dl not in DEFAULT_LANG_CHOICES:
                raise ValueError("Default language must be auto, en, or hi.")
            s["default_lang"] = dl
        if "default_clip_speed" in patch:
            raw_spd = patch["default_clip_speed"]
            if isinstance(raw_spd, bool):
                raise ValueError("Default clip speed must be a number.")
            try:
                spd = float(raw_spd)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("Default clip speed must be a number.")
            if not math.isfinite(spd):
                raise ValueError("Default clip speed must be a number.")
            s["default_clip_speed"] = round(max(0.5, min(2.0, spd)), 2)
        if "default_cap_lang" in patch:
            from . import brain
            raw_cl = patch["default_cap_lang"]
            if not isinstance(raw_cl, str) or raw_cl.strip() not in brain.CAP_LANGS:
                raise ValueError("Unsupported default caption language.")
            s["default_cap_lang"] = raw_cl.strip()
        if "default_hook_text" in patch:
            from . import creators
            s["default_hook_text"] = creators.clean_hook(patch["default_hook_text"])
        if "default_desc_text" in patch:
            from . import creators
            s["default_desc_text"] = creators.clean_description(patch["default_desc_text"])
        if "digest_hour" in patch:
            try:
                s["digest_hour"] = max(0, min(23, int(patch["digest_hour"])))
            except (TypeError, ValueError):
                pass
        if "day_limit" in patch:
            try:
                s["day_limit"] = max(1, min(20, int(patch["day_limit"])))
            except (TypeError, ValueError):
                pass
        if "auto_slot_gap_min" in patch:
            try:
                gap = int(patch["auto_slot_gap_min"])
            except (TypeError, ValueError):
                raise ValueError("Gap between uploads must be 30, 60, 120, or 180 minutes.")
            if isinstance(patch["auto_slot_gap_min"], bool) or gap not in AUTO_SLOT_GAP_CHOICES:
                raise ValueError("Gap between uploads must be 30, 60, 120, or 180 minutes.")
            s["auto_slot_gap_min"] = gap
        if "random_range" in patch:
            try:
                rng = int(patch["random_range"])
            except (TypeError, ValueError):
                raise ValueError("Random schedule range must be 0, 1, 2, 3, or 5 days.")
            if isinstance(patch["random_range"], bool) or rng not in RANDOM_RANGE_CHOICES:
                raise ValueError("Random schedule range must be 0, 1, 2, 3, or 5 days.")
            s["random_range"] = rng
        if "custom_slots" in patch and isinstance(patch["custom_slots"], list):
            new_slots = patch["custom_slots"]
            existing_len = len(s.get("custom_slots") or [])
            if len(new_slots) > MAX_DAILY_SLOTS and len(new_slots) > existing_len:
                raise ValueError(SLOT_FULL_MSG)
            s["custom_slots"] = new_slots
        _write("account_settings.json", s)
        return s


def public_settings() -> dict:
    s = settings()
    return {k: (bool(v) if k in SECRET_KEYS else v) for k, v in s.items()}
