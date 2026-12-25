"""Connected YouTube accounts, OAuth, and user-defined daily schedule settings (Android PeakExe)."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import config, ctx, db, pxlog

PLATFORM_NAMES = {"youtube": "YouTube"}
APP_FOR = {"youtube": "google"}
APPS = ("google",)
YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"

DEFAULT_SLOTS = [
    {"id": "slot_0900", "time": "09:00", "enabled": True},
    {"id": "slot_1300", "time": "13:00", "enabled": True},
    {"id": "slot_1800", "time": "18:00", "enabled": True},
]

_lock = threading.RLock()
_states: dict = {}
_apps_seen = {"at": None}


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
        return default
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
    tmp.replace(p)


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_saved() -> dict:
    f = _apps_file()
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def app_keys(app_name: str) -> tuple[str, str]:
    saved = _apps_saved().get(app_name) or {}
    cid = (saved.get("id") or os.environ.get("PEAKCUT_GOOGLE_CLIENT_ID") or getattr(config, "GOOGLE_CLIENT_ID", "") or "").strip()
    cid = re.sub(r"^https?://", "", cid, flags=re.I).strip("/")
    sec = (saved.get("secret") or os.environ.get("PEAKCUT_GOOGLE_CLIENT_SECRET") or getattr(config, "GOOGLE_CLIENT_SECRET", "") or "").strip()
    return cid, sec


def app_open(platform: str) -> bool:
    if platform not in APP_FOR:
        return False
    saved = _apps_saved().get(APP_FOR[platform]) or {}
    return bool(saved.get("open", True))


def can_connect(platform: str) -> bool:
    if platform not in APP_FOR:
        return False
    cid, sec = app_keys(APP_FOR[platform])
    return bool(cid and sec)


def youtube_ready() -> bool:
    return can_connect("youtube")


def redirect_for(platform: str) -> str:
    base = (config.PUBLIC_URL or f"http://127.0.0.1:{config.PORT}").rstrip("/")
    return f"{base}/oauth/{platform}/callback"


def apps_public() -> dict:
    cid, sec = app_keys("google")
    return {
        "google": {
            "set": bool(cid and sec),
            "id": cid,
            "secret_set": bool(sec),
            "open": app_open("youtube"),
            "redirect": redirect_for("youtube"),
        }
    }


def save_app(platform: str, client_id=None, client_secret=None, config_id=None, opened=None) -> dict:
    p = (platform or "").lower().strip()
    if p in ("youtube", "google"):
        name = "google"
    else:
        raise ValueError("Only Google / YouTube app keys are supported on PeakExe.")
    with _lock:
        data = dict(_apps_saved())
        old = data.get(name) or {}
        cid = old.get("id", "") if client_id is None else str(client_id).strip()
        cid = re.sub(r"^https?://", "", cid, flags=re.I).strip("/")
        if cid and not cid.endswith(".apps.googleusercontent.com"):
            raise ValueError("Client ID should look like '123456-abc.apps.googleusercontent.com' (without https://).")
        sec = old.get("secret", "") if (client_secret is None or str(client_secret).strip() in ("", "••••••••")) else str(client_secret).strip()
        if not cid or not sec:
            raise ValueError("Enter both Client ID and Client Secret.")
        was_open = old.get("open", True)
        data[name] = {
            "id": cid,
            "secret": sec,
            "open": bool(opened) if opened is not None else was_open,
        }
        tmp = _apps_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(_apps_file())
        _apps_seen["at"] = None
    return apps_public()


def _new_state(platform: str, mode: str = "") -> str:
    state = secrets.token_urlsafe(16)
    now = time.time()
    for k in [k for k, v in list(_states.items()) if now - v[1] > 900]:
        _states.pop(k, None)
    _states[state] = (ctx.uid(), now, platform, mode)
    return state


def _take_state(state: str, platform: str) -> str:
    got = _states.pop(state or "", None)
    if not got or got[0] != ctx.uid() or got[2] != platform or time.time() - got[1] > 900:
        raise ValueError("This sign-in has expired. Press Connect again.")
    return got[3] if len(got) > 3 else ""


def connect_url(platform: str) -> str:
    if platform != "youtube":
        raise ValueError("Only YouTube connection is supported. Use Share to Instagram for Reels.")
    if not can_connect("youtube"):
        raise ValueError("Add your Google OAuth Client ID and Client Secret in Settings first.")
    cid, _ = app_keys("google")
    redirect = redirect_for("youtube")
    state = _new_state("youtube")
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": cid,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": YT_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    })


def connect_finish(platform: str, code: str, state: str) -> dict:
    if platform != "youtube":
        raise ValueError("Unknown platform.")
    _take_state(state, platform)
    code = (code or "").split("#")[0].strip()
    if not code:
        raise ValueError("Google did not send a sign-in code. Try again.")
    return _youtube_finish(code)


def _all() -> list:
    return [a for a in _read("accounts.json", []) if a.get("platform") == "youtube"]


def get(aid):
    return next((a for a in _all() if a["id"] == aid), None)


def list_accounts() -> list:
    return [
        {
            "id": a["id"],
            "platform": a["platform"],
            "label": PLATFORM_NAMES.get(a["platform"], a["platform"]),
            "name": a["name"],
            "added": a["added"],
            "detail": a.get("detail", ""),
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
    pxlog.log("youtube", "connect", "success", details={"channel": acc["name"]})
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


def youtube_upload(acc: dict, path: Path, title: str, description: str, tags: list, privacy: str, publish_at_utc: str = None):
    token = _yt_token(acc)
    status = {"selfDeclaredMadeForKids": False}
    if publish_at_utc:
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at_utc
    else:
        status["privacyStatus"] = privacy if privacy in ("public", "private", "unlisted") else "private"

    meta = {
        "snippet": {
            "title": re.sub(r"[<>]", "", title)[:100] or "Short",
            "description": re.sub(r"[<>]", "", description)[:4900],
            "tags": (tags or [])[:15],
            "categoryId": "20",
        },
        "status": {
            **status,
            "embeddable": True,
            "publicStatsViewable": True,
            "license": "youtube",
            "containsSyntheticMedia": False,
        },
    }
    size = path.stat().st_size
    start = _check(
        httpx.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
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
            timeout=900,
        ),
        "Uploading video to YouTube",
    ).json()
    vid = done["id"]
    pxlog.log("youtube", "upload", "success", details={"video_id": vid, "publish_at_utc": publish_at_utc or ""})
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
    return f"{b}.{sig}"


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
    s = {"tour_done": False, "paused": False, "day_limit": 5, "rated": False, "custom_slots": list(DEFAULT_SLOTS)}
    saved = _read("account_settings.json", {})
    if isinstance(saved, dict):
        s.update(saved)
    if not isinstance(s.get("custom_slots"), list):
        s["custom_slots"] = list(DEFAULT_SLOTS)
    return s


def save_settings(patch: dict) -> dict:
    with _lock:
        s = settings()
        for k in ("tour_done", "paused", "rated"):
            if k in patch:
                s[k] = bool(patch[k])
        if "day_limit" in patch:
            try:
                s["day_limit"] = max(1, min(12, int(patch["day_limit"])))
            except Exception:
                pass
        if "custom_slots" in patch and isinstance(patch["custom_slots"], list):
            s["custom_slots"] = patch["custom_slots"]
        _write("account_settings.json", s)
        return s
