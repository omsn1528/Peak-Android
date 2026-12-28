"""All-in-one multi-platform posting via Zernio v2 API (YouTube, Instagram, TikTok, X, LinkedIn, Threads)."""
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import accounts, config, ctx, pxlog

PLATFORMS = ("youtube", "instagram", "tiktok", "twitter", "linkedin", "threads")
LIMITS = {"twitter": 280, "threads": 500, "linkedin": 3000, "instagram": 2200, "tiktok": 2200, "youtube": 5000}
WAIT_MAX = 6 * 3600
_FILE = "zernio.json"


class ZernioError(RuntimeError):
    pass


def _saved() -> dict:
    d = accounts._read(_FILE, {})
    return d if isinstance(d, dict) else {}


def _env_key() -> str:
    return "" if config.ACCOUNTS else config.zernio_env_key()


def key() -> str:
    if not config.ZERNIO_ON:
        return ""
    return str(_saved().get("key") or "").strip() or _env_key()


def status() -> dict:
    k, saved = key(), str(_saved().get("key") or "")
    return {
        "on": config.ZERNIO_ON,
        "ready": bool(k),
        "from_env": bool(k) and not saved,
        "hint": ("…" + k[-4:]) if len(k) >= 12 else ("saved" if k else ""),
        "link": config.ZERNIO_LINK,
        "synced_at": _saved().get("synced_at") or 0,
        "accounts": sum(1 for a in accounts.list_accounts() if a.get("via") == "zernio"),
    }


def save_key(new_key: str) -> dict:
    if not config.ZERNIO_ON:
        raise ValueError("Zernio is turned off.")
    new_key = str(new_key or "").strip()
    if not new_key:
        raise ValueError("Paste your Zernio API key.")
    if len(new_key) > 300 or not new_key.isascii() or any(c.isspace() or not c.isprintable() for c in new_key):
        raise ValueError("That doesn't look like a Zernio API key. Copy it again from zernio.com.")
    found = _list_accounts(new_key)
    accounts._write(_FILE, {"key": new_key, "synced_at": time.time()})
    _keep_accounts(found)
    return status()


def forget():
    with accounts._lock:
        accounts._write(_FILE, {})
        accounts._write("accounts.json", [a for a in accounts._read("accounts.json", []) if a.get("via") != "zernio"])


_looked: dict = {}
FRESH = 30


def fresh() -> None:
    if not config.ZERNIO_ON:
        return
    uid = ctx.uid()
    if time.time() - _looked.get(uid, 0) < FRESH:
        return
    _looked[uid] = time.time()
    k = key()
    if not k:
        return
    try:
        _keep_accounts(_list_accounts(k))
    except Exception:  # noqa: BLE001
        pass


def sync() -> dict:
    k = key()
    if not k:
        raise ValueError("Add your Zernio API key first.")
    _keep_accounts(_list_accounts(k))
    _looked[ctx.uid()] = time.time()
    d = _saved()
    if d.get("key"):
        accounts._write(_FILE, {**d, "synced_at": time.time()})
    return status()


def _why(r) -> str:
    try:
        body = r.json()
    except ValueError:
        body = {}
    msg = str((body.get("error") if isinstance(body, dict) else "") or "").strip()[:300]
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        msg = str(body["error"].get("message") or "")[:300]
    if isinstance(body, dict) and isinstance(body.get("error"), dict) and body["error"].get("code") == "duplicate_content":
        return "Zernio already has this same clip for this account from the last 24 hours."
    if r.status_code == 401:
        return "Zernio didn't accept the API key. Check it on zernio.com and paste it again in Settings, Connected apps."
    if r.status_code in (402, 403):
        return "Zernio said no: " + (msg or "your plan doesn't allow this.")
    if r.status_code == 429:
        return "Zernio is getting too many requests right now. It will try again in a few minutes."
    if r.status_code >= 500:
        return f"Zernio is having trouble right now ({r.status_code}). It will try again in a few minutes."
    return f"Zernio turned this down ({r.status_code}): {msg or r.text[:200]}"


def _call(method: str, path: str, k: str, **kw):
    if not k:
        raise ZernioError("Add your Zernio API key in Settings, Connected apps, to post through Zernio.")
    headers = {"Authorization": f"Bearer {k}", "Accept": "application/json", "Connection": "close", **kw.pop("headers", {})}
    timeout = kw.pop("timeout", 30)
    idempotent = method.upper() == "GET" or bool(headers.get("Idempotency-Key"))
    r = None
    for attempt in (1, 2):
        try:
            with httpx.Client(http2=False, timeout=timeout) as client:
                r = client.request(method, config.ZERNIO_API + path, headers=headers, **kw)
            break
        except httpx.HTTPError as e:
            if idempotent and attempt == 1 and isinstance(e, (httpx.RemoteProtocolError, httpx.ConnectError)):
                time.sleep(0.5)
                continue
            raise ZernioError(f"Couldn't reach Zernio ({type(e).__name__}). Check your internet connection.") from None
    if r is None:
        raise ZernioError("Couldn't reach Zernio. Check your internet connection.")
    if r.status_code >= 400:
        raise ZernioError(_why(r))
    try:
        return r.json()
    except ValueError:
        raise ZernioError("Zernio sent back something PeakExe couldn't read.") from None


def _list_accounts(k: str) -> list:
    out, cursor = [], ""
    for _ in range(30):
        try:
            data = _call("GET", "/accounts", k, params={"limit": 100, **({"cursor": cursor} if cursor else {})})
        except ZernioError as e:
            raise ValueError(str(e)) from None
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("Zernio sent back something PeakExe couldn't read.")
        out += rows
        page = data.get("pagination") or {}
        cursor = str(page.get("nextCursor") or "")
        if not page.get("hasMore") or not cursor:
            return out
    raise ValueError("Zernio has more accounts than PeakExe can list.")


def _tidy(name) -> str:
    return " ".join(w for w in str(name or "").split() if w.lower() not in ("undefined", "null", "none"))


def _keep_accounts(found: list):
    with accounts._lock:
        mine = accounts._read("accounts.json", [])
        old = {a.get("zid"): a for a in mine if a.get("via") == "zernio"}
        fresh_list = []
        for z in found:
            if not isinstance(z, dict):
                continue
            plat, zid = str(z.get("platform") or "").lower(), str(z.get("id") or "")
            if plat not in PLATFORMS or not zid or z.get("isActive") is False or z.get("isEnabled") is False or z.get("status") in ("disconnected", "parked"):
                continue
            user = _tidy(z.get("username"))
            name = _tidy(z.get("displayName")) or (user if user.startswith("@") or not user else "@" + user) or accounts.ZERNIO_NAMES[plat]
            fresh_list.append({
                "id": (old.get(zid) or {}).get("id") or "zn_" + zid[-24:],
                "via": "zernio",
                "zid": zid,
                "platform": plat,
                "name": name[:80],
                "added": (old.get(zid) or {}).get("added") or time.time(),
                "detail": f"{accounts.ZERNIO_NAMES[plat]} through Zernio",
            })
        before = [(a.get("id"), a.get("name"), a.get("platform")) for a in mine if a.get("via") == "zernio"]
        if before == [(a["id"], a["name"], a["platform"]) for a in fresh_list]:
            return False
        accounts._write("accounts.json", [a for a in mine if a.get("via") != "zernio"] + fresh_list)
        return True


def _clip_text(platform: str, title: str, caption: str) -> str:
    text = caption if platform == "youtube" else f"{title}\n\n{caption}".strip()
    n = LIMITS.get(platform, 2200)
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def build_post(acc: dict, media_url: str, title: str, caption: str, privacy: str = "public", tags=None, scheduled_utc: str = None) -> dict:
    plat = acc["platform"]
    target = {"platform": plat, "accountId": acc["zid"]}
    if plat == "youtube":
        target["platformOptions"] = {
            "title": (title or "Clip")[:100],
            "madeForKids": False,
            "visibility": privacy if privacy in ("public", "unlisted", "private") else "public",
        }
    elif plat == "tiktok":
        level = {"public": "PUBLIC_TO_EVERYONE", "unlisted": "MUTUAL_FOLLOW_FRIENDS", "private": "SELF_ONLY"}.get(privacy, "PUBLIC_TO_EVERYONE")
        target["platformOptions"] = {
            "privacyLevel": level,
            "allowComment": True,
            "allowDuet": True,
            "allowStitch": True,
            "contentPreviewConfirmed": True,
            "expressConsentGiven": True,
        }
    when = scheduled_utc or (datetime.now(timezone.utc) + timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {
        "content": _clip_text(plat, title, caption),
        "title": (title or "Clip")[:100],
        "mediaItems": [{"type": "video", "url": media_url}],
        "platforms": [target],
        "scheduledFor": when,
    }
    if plat == "youtube":
        body["tags"] = _yt_tags(tags or [])
    return body


def _yt_tags(tags: list) -> list:
    out, total = [], 0
    for t in tags:
        t = str(t).strip().lstrip("#")[:100]
        if t and t not in out and total + len(t) <= 500:
            out.append(t)
            total += len(t)
    return out


def upload(path: Path, k: str) -> str:
    size = path.stat().st_size
    got = _call("POST", "/media/uploads", k, json={"filename": path.name, "contentType": "video/mp4", "size": size},
                headers={"Idempotency-Key": secrets.token_hex(16)})
    uid, put_to, url = got.get("id"), got.get("uploadUrl"), got.get("url")
    if not uid or not put_to or not url or (config.ZERNIO_API.startswith("https://") and not str(put_to).startswith("https://")):
        raise ZernioError("Zernio didn't give an address to upload the clip to.")
    try:
        with open(path, "rb") as f:
            r = httpx.put(put_to, content=f, headers={"Content-Type": "video/mp4", "Content-Length": str(size)}, timeout=httpx.Timeout(connect=15.0, read=120.0, write=600.0, pool=15.0))
    except httpx.HTTPError as e:
        raise ZernioError(f"Sending the clip to Zernio stopped ({type(e).__name__}).") from None
    if r.status_code >= 400:
        raise ZernioError(f"Sending the clip to Zernio failed ({r.status_code}).")
    for left in (2, 1, 0):
        try:
            done = _call("POST", f"/media/uploads/{uid}/complete", k)
            return str(done.get("url") or url)
        except ZernioError as e:
            if not left or "(404)" not in str(e):
                raise
            time.sleep(2)


def post(acc: dict, path: Path, title: str, caption: str, privacy: str, tags, attempt_id: str, memo: dict = None, keep=None, scheduled_utc: str = None) -> str:
    k = key()
    if not k:
        raise ZernioError("Add your Zernio API key in Settings, Connected apps, to post through Zernio.")
    memo = {} if memo is None else memo
    if memo.get("attempt") == attempt_id and memo.get("body"):
        body = memo["body"]
    else:
        body = build_post(acc, upload(path, k), title, caption, privacy, tags, scheduled_utc=scheduled_utc)
        memo.clear()
        memo.update(attempt=attempt_id, body=body)
        if keep:
            keep()
    got = _call("POST", "/posts", k, json=body, headers={"Idempotency-Key": attempt_id}, timeout=120)
    post_id = got.get("id") if isinstance(got, dict) else None
    if not post_id:
        raise ZernioError("Zernio didn't say which post it made.")
    memo.clear()
    return str(post_id)


def _link(platform, url) -> str:
    url = str(url or "")
    if not url.startswith("https://"):
        return ""
    if platform == "youtube":
        m = re.match(r"https://(?:www\.|m\.)?(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]{11})", url)
        if m:
            return f"https://www.youtube.com/shorts/{m.group(1)}"
    return url


def state(post_id: str) -> tuple:
    zpost = _call("GET", f"/posts/{post_id}", key())
    if not isinstance(zpost, dict):
        return "waiting", ""
    plats = [x for x in zpost.get("platforms") or [] if isinstance(x, dict)]
    t = plats[0] if plats else {}
    st = str(t.get("status") or zpost.get("status") or "").lower()
    if st == "published":
        return "posted", _link(t.get("platform"), t.get("platformPostUrl"))
    if st in ("failed", "cancelled"):
        why = ""
        for e in (t.get("error"), t.get("platformError")):
            why = str((e.get("message") if isinstance(e, dict) else e) or "").strip()
            if why:
                break
        return "failed", (why or "Zernio couldn't post it.")[:300]
    return "waiting", st or "pending"


def check(p: dict) -> tuple:
    try:
        result = state(p["remote_id"])
    except ZernioError as e:
        pxlog.log("warn", "zernio", "poll_error", "error",
                  error_msg=str(e)[:260],
                  context={"post_id": p.get("id", ""), "remote_id": p.get("remote_id", "")})
        if "didn't accept the API key" in str(e):
            return "failed", str(e)
        result = ("waiting", f"poll error: {str(e)[:80]}")
    if result[0] == "waiting" and time.time() - p.get("uploaded_at", time.time()) > WAIT_MAX:
        return "failed", "Zernio didn't finish this post within 6 hours. Check it on zernio.com."
    return result
