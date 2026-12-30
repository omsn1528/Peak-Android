"""Multi-platform post queue, daily slot scheduling, Zernio relay polling, and background upload worker."""
import json
import re
import secrets
import threading
import time
from pathlib import Path

from . import accounts, config, creators, ctx, jobs, pxlog, scheduler, zernio

OPEN = ("scheduled", "posting", "processing")
TAKEN = OPEN + ("uploaded_scheduled", "uploaded_private", "uploaded_unlisted", "posted", "published")
CLEARABLE_HISTORY = ("posted", "published", "cancelled", "uploaded_private", "uploaded_unlisted")
DELETABLE_SAFE = CLEARABLE_HISTORY + ("failed",)


class PostConflict(Exception):
    """Raised when a post cannot be deleted safely without violating state rules (HTTP 409)."""

_lock = threading.RLock()
_posts: list = []
_loaded = False
_started = False
_active = set()
_active_lock = threading.Lock()
_yt_pause = [0.0]


def _posts_file() -> Path:
    d = config.DATA_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d / "posts.json"


def _owner_uid() -> str:
    try:
        from . import auth
        return auth.local_user().id
    except Exception:  # noqa: BLE001
        return "u_local"


def _ensure_loaded():
    global _posts, _loaded
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        f = _posts_file()
        if f.exists():
            try:
                raw = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    fallback_uid = _owner_uid()
                    clean = []
                    for p in raw:
                        if not isinstance(p, dict):
                            continue
                        if not p.get("user") or p.get("user") == "local":
                            p["user"] = fallback_uid
                        if p.get("status") == "posting" and not p.get("remote_id"):
                            p["status"] = "scheduled"
                            p["processing"] = False
                        clean.append(p)
                    _posts = clean
            except Exception:
                _posts = []
        _loaded = True


def _save():
    _ensure_loaded()
    f = _posts_file()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(_posts, indent=2), encoding="utf-8")
    tmp.replace(f)
    ctx.bump()


def _mine() -> list:
    _ensure_loaded()
    uid = ctx.uid()
    return [p for p in _posts if p.get("user", uid) == uid]


def _mirror(p: dict):
    try:
        job = jobs.get(p.get("job"))
        if not job:
            return
        cl = next((c for c in job.get("clips", []) if c["id"] == p.get("clip")), None)
        if not cl:
            return
        posts_map = dict(cl.get("posts") or {})
        posts_map[p["account"]] = {
            "id": p["id"],
            "account": p["account"],
            "account_name": p.get("account_name", ""),
            "platform": p.get("platform", "youtube"),
            "status": p.get("status"),
            "due_at": p.get("due_at"),
            "publish_at_utc": p.get("publish_at_utc"),
            "publish_at_ist": p.get("publish_at_ist"),
            "url": p.get("url"),
            "error": p.get("error"),
            "processing": bool(p.get("processing")),
            "via": p.get("via", ""),
            "draft": bool(p.get("draft")),
            "tries": int(p.get("tries") or 0),
            "last_event": p.get("last_event", ""),
            "last_event_at": p.get("last_event_at") or 0,
            "started_at": p.get("started_at") or 0,
        }
        cl["posts"] = posts_map
        jobs.save(job)
    except Exception:
        pass


def _unmirror(p: dict):
    try:
        job = jobs.get(p.get("job"))
        if not job:
            return
        cl = next((c for c in job.get("clips", []) if c["id"] == p.get("clip")), None)
        if not cl:
            return
        posts_map = dict(cl.get("posts") or {})
        acc = p.get("account")
        if acc in posts_map and posts_map[acc].get("id") == p.get("id"):
            posts_map.pop(acc, None)
            cl["posts"] = posts_map
            jobs.save(job)
    except Exception:
        pass


def _still_live(p: dict):
    """Must be called with _lock held. Returns the live dict in _posts, or None if deleted/removed."""
    if not p or p.get("status") == "deleted":
        return None
    pid = p.get("id")
    actual = next((x for x in _posts if x is p or (pid and x.get("id") == pid)), None)
    if actual is None or actual.get("status") == "deleted":
        return None
    return actual


def list_mine() -> list:
    with _lock:
        return [dict(p) for p in _mine()]


def waiting() -> int:
    with _lock:
        return sum(1 for p in _mine() if p.get("status") in OPEN)


def posted() -> int:
    with _lock:
        return sum(1 for p in _mine() if p.get("status") in ("posted", "published", "uploaded_scheduled"))


def is_banned_clip(clip: dict) -> bool:
    txt = ((clip.get("hook") or "") + " " + (clip.get("title") or "")).strip().lower()
    return txt in ("wait for it", "loud moment", "clip")


_CHANNEL = re.compile(
    r"(?:^|[/.])(?:(youtube)\.com/(@[\w.\-]+)|(twitch)\.tv/(?!(?:videos|directory|clip|popout|moderator)(?:[/?]|$))(\w+)(?=/?(?:$|[?#]))"
    r"|(kick)\.com/(?!(?:video|videos|clips|categories|browse)(?:[/?]|$))([\w\-]+)(?=/?(?:$|[?#])))",
    re.I,
)


def _who(creator: dict, uploader: str = "") -> tuple:
    for url in [creator.get("channel", "")] + list((creator.get("channels") or {}).values()):
        m = _CHANNEL.search(url or "")
        if m:
            site, name = next((s, n) for s, n in zip(m.groups()[::2], m.groups()[1::2]) if n)
            return name, "" if site.lower() == "youtube" else f" on {site.capitalize()}"
    return uploader or creator.get("name", ""), ""


def credit_line(creator: dict, uploader: str = "") -> str:
    if not creator:
        return ""
    who, site = _who(creator, uploader) if creator.get("post_credit") else ("", "")
    if not who or re.search(rf"(?<![\w.\-]){re.escape(who.lstrip('@'))}(?![\w\-])", creator.get("post_footer") or "", re.I):
        return ""
    return f"Credit: {who}{site}"


def _caption(clip: dict, creator: dict, uploader: str = "") -> str:
    tags = "" if clip.get("fixed_description") or clip.get("hashtags_in_description") else " ".join(
        "#" + str(h).lstrip("#") for h in (clip.get("hashtags") or [])
    )
    return "\n\n".join(x for x in (clip.get("description", ""), credit_line(creator, uploader), tags,
                                    (creator or {}).get("post_footer", "")) if x)


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _when(at) -> float:
    try:
        t = float(at)
    except (TypeError, ValueError):
        raise ValueError("Pick a valid date and time.")
    if t != t or t < time.time() - 60:
        raise ValueError("That time has already passed. Pick a future time.")
    if t > time.time() + 366 * 86400:
        raise ValueError("Posts can be scheduled up to 1 year ahead.")
    return max(t, time.time())


def _next_slot_fallback(aid: str, gap_min: int = 120) -> float:
    taken = sorted(
        p["due_at"] for p in _mine()
        if p.get("account") == aid and p.get("status") in TAKEN and p.get("due_at")
    )
    return max(time.time() + 10, (taken[-1] + gap_min * 60) if taken else time.time() + 10)


def enqueue(job, clip, account_ids, now=False, at=None, day=None, gap_min=None, cap=None,
            visibility="public", schedule_mode="scheduling", publish_at_utc=None,
            publish_at_ist=None, random_jitter=False, tiktok=None) -> list:
    _ensure_loaded()
    at_ts = None if now or at is None else _when(at)
    tt = accounts.tiktok_choices(tiktok)
    made = []
    with _lock:
        if day is not None and at_ts is not None:
            d0 = float(day)
            dcap = int(accounts.settings().get("day_limit", 5))
            want = {}
            for aid in (account_ids or []):
                acc = accounts.get(aid)
                if acc:
                    want[acc["platform"]] = want.get(acc["platform"], 0) + 1
            for plat, n in want.items():
                used = sum(1 for p in _mine() if p.get("status") in OPEN + ("posted", "uploaded_scheduled")
                           and p.get("platform") == plat and d0 <= (p.get("posted_at") or p.get("due_at", 0)) < d0 + 86400)
                if used + n > dcap:
                    name = accounts.ZERNIO_NAMES.get(plat, plat)
                    raise ValueError(f"{name} already has {used} of {dcap} posts on this day. Pick another day for {name}.")

        for aid in (account_ids or []):
            acc = accounts.get(aid)
            if not acc or acc.get("platform") not in accounts.ZERNIO_NAMES:
                continue
            plat = acc["platform"]
            if any(p.get("job") == job["id"] and p.get("clip") == clip["id"] and p.get("account") == aid
                   and p.get("status") in TAKEN for p in _mine()):
                continue
            mode = schedule_mode if schedule_mode in ("scheduling", "private", "unlisted", "public") else "scheduling"
            p_utc = publish_at_utc
            p_ist = publish_at_ist
            vis = visibility
            yt_direct = (plat == "youtube" and not accounts.is_zernio(acc))

            if now:
                due = time.time()
                p_utc, p_ist = None, None
                vis = visibility if visibility in ("public", "private", "unlisted") else "public"
            elif at_ts is not None:
                dt = scheduler.parse_publish_time(at_ts)
                if dt and not p_utc:
                    p_utc = scheduler.to_utc_iso(dt)
                    p_ist = scheduler.to_ist_str(dt)
                if yt_direct:
                    due = time.time()
                    vis = "private"
                else:
                    due = at_ts
                    vis = visibility if visibility in ("public", "private", "unlisted") else "public"
            elif mode == "scheduling":
                slot = None
                if not p_utc:
                    slot = scheduler.next_available_slot(aid, _mine(), random_jitter=random_jitter, platform=plat)
                    if slot:
                        p_utc = slot["publish_at_utc"]
                        p_ist = slot["publish_at_ist"]
                if yt_direct:
                    due = time.time()
                    vis = "private"
                else:
                    due = float(slot["due_at"]) if slot else _next_slot_fallback(aid, gap_min or 120)
                    vis = visibility if visibility in ("public", "private", "unlisted") else "public"
            elif mode == "private":
                vis, p_utc, p_ist, due = "private", None, None, time.time()
            elif mode == "unlisted":
                vis, p_utc, p_ist, due = "unlisted", None, None, time.time()
            else:
                vis, p_utc, p_ist, due = "public", None, None, time.time()

            p = {
                "id": f"post_{secrets.token_hex(5)}",
                "user": ctx.uid(),
                "job": job["id"],
                "clip": clip["id"],
                "creator": job.get("creator"),
                "file": clip.get("file", ""),
                "title": clip.get("title") or clip.get("hook") or "Short",
                "description": clip.get("description") or clip.get("caption") or clip.get("title") or "",
                "tags": clip.get("hashtags") or clip.get("tags") or [],
                "score": clip.get("score", 0),
                "account": aid,
                "account_name": acc.get("name", accounts.ZERNIO_NAMES.get(plat, plat)),
                "platform": plat,
                "via": "zernio" if accounts.is_zernio(acc) else "direct",
                "visibility": vis,
                "schedule_mode": mode,
                "publish_at_utc": p_utc,
                "publish_at_ist": p_ist,
                "due_at": due,
                "now": bool(now),
                "status": "scheduled",
                "paused": False,
                "tries": 0,
                "round": 0,
                "created_at": time.time(),
                "error": None,
                "url": None,
                "remote_id": None,
            }
            if tt and plat == "tiktok" and not accounts.is_zernio(acc):
                p.update(draft=(tt["mode"] == "draft"), tt=tt)
            _posts.append(p)
            made.append(p)
            _mirror(p)
        if made:
            _save()
            pxlog.log("info", "posting", "enqueue", "ok", context={"count": len(made), "mode": schedule_mode})
    return made


def on_clip_ready(job, clip):
    e = creators.campaign(None, job.get("campaign")) if job.get("campaign") else None
    ap = (e or {}).get("autopost") or {}
    if e and e.get("ready", True) and ap.get("on") and ap.get("accounts"):
        if clip.get("score", 0) < ap.get("min_score", 0):
            return
        mine = {a["id"] for a in accounts.list_accounts()}
        made = enqueue(job, clip, [a for a in ap["accounts"] if a in mine], gap_min=ap.get("gap_min"), cap=ap.get("cap"))
        if made and job.get("creator"):
            creators.log(job["creator"], f"{e['name']}: queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")
        return
    c = creators.get(job["creator"]) if job.get("creator") else None
    if not c or not c.get("autopost") or not c.get("accounts"):
        return
    if clip.get("score", 0) < c.get("post_min_score", 0):
        return
    made = enqueue(job, clip, c["accounts"])
    if made:
        creators.log(c["id"], f"Queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")


def on_job_ready(job):
    try:
        opts = job.get("options") or {}
        if not opts.get("auto_upload"):
            return
        all_accs = [a["id"] for a in accounts.list_accounts()]
        if not all_accs:
            return
        mode = str(opts.get("upload_mode") or opts.get("schedule_mode") or "scheduling").lower()
        scope = str(opts.get("upload_scope") or "all").lower()
        vis = opts.get("upload_visibility") or "public"
        ready = [cl for cl in (job.get("clips") or []) if cl.get("status") == "done" and not is_banned_clip(cl)]
        if not ready:
            return
        if scope == "best":
            ready = [max(ready, key=lambda c: c.get("score", 0))]
        elif scope == "top3":
            ready = sorted(ready, key=lambda c: -c.get("score", 0))[:3]
        if mode in ("public", "private", "unlisted"):
            for cl in ready:
                enqueue(job, cl, all_accs, now=(mode == "public"),
                        visibility=(mode if mode != "public" else vis), schedule_mode=mode)
            return
        for aid in all_accs:
            acc = accounts.get(aid)
            if not acc:
                continue
            plat = acc["platform"]
            batch_slots = scheduler.next_available_slots(aid, len(ready), list_mine(), platform=plat)
            for idx, cl in enumerate(ready):
                sl = batch_slots[idx] if idx < len(batch_slots) else None
                enqueue(
                    job, cl, [aid],
                    visibility=vis if not (plat == "youtube" and not accounts.is_zernio(acc)) else "private",
                    schedule_mode="scheduling",
                    publish_at_utc=sl["publish_at_utc"] if sl else None,
                    publish_at_ist=sl["publish_at_ist"] if sl else None,
                )
    except Exception as e:
        pxlog.log("error", "posting", "auto_schedule", "error", error_msg=str(e)[:200])


def bulk_post(pairs: list, mode: str = "scheduling", target_accounts: list = None) -> dict:
    accs = target_accounts or [a["id"] for a in accounts.list_accounts()]
    queued = 0
    clips_queued = 0
    skipped = 0
    for jid, cid in pairs:
        job = jobs.get(jid)
        if not job:
            skipped += 1
            continue
        cl = next((c for c in job.get("clips", []) if c["id"] == cid and c.get("status") == "done"), None)
        if not cl or is_banned_clip(cl):
            skipped += 1
            continue
        made = enqueue(job, cl, accs, now=(mode == "public"), schedule_mode=mode or "scheduling")
        if made:
            clips_queued += 1
            queued += len(made)
        else:
            skipped += 1
    return {"queued": queued, "clips": clips_queued, "skipped": skipped}


def _row(p: dict, names: dict) -> dict:
    r = {k: v for k, v in p.items() if k not in ("user", "remote_id", "tries", "waited", "zn")}
    r["creator_name"] = names.get(p.get("creator"), "")
    r["at"] = p.get("posted_at") if p.get("status") == "posted" and p.get("posted_at") else p.get("due_at")
    job = jobs.get(p.get("job"))
    clip = next((c for c in job.get("clips", []) if c["id"] == p.get("clip")), None) if job else None
    r["cover"] = f"/media/{job['id']}/{clip['cover']}?v={clip.get('version', 0)}" if clip and clip.get("cover") else ""
    r["clip_ok"] = bool(clip and clip.get("status") == "done")
    return r


def schedule(start, end) -> dict:
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise ValueError("Pick the days to show.")
    if not (start == start and end == end) or end <= start or end - start > 62 * 86400:
        raise ValueError("Show at most two months at a time.")
    names = {c["id"]: c["name"] for c in creators.all_creators()}
    rows = []
    with _lock:
        for p in _mine():
            dt = scheduler.parse_publish_time(p.get("publish_at_utc")) or scheduler.parse_publish_time(p.get("due_at"))
            t = dt.timestamp() if dt else float(p.get("posted_at") or p.get("due_at") or 0)
            if start <= t < end:
                row = _row(p, names)
                row["at"] = t
                row["display_at"] = t
                rows.append(row)
    rows.sort(key=lambda r: r["at"])
    scheduled_n = sum(1 for r in rows if r.get("status") in OPEN + ("uploaded_scheduled",))
    posted_n = sum(1 for r in rows if r.get("status") in ("posted", "published", "uploaded_private", "uploaded_unlisted"))
    return {
        "posts": rows,
        "counts": {
            "all": len(rows),
            "scheduled": scheduled_n,
            "posted": posted_n,
        },
        "paused": accounts.settings().get("paused", False),
        "accounts": [{"id": a["id"], "platform": a["platform"], "name": a["name"]} for a in accounts.list_accounts()],
        "waiting": waiting(),
        "day_limit": int(accounts.settings().get("day_limit", 5)),
    }


def move(pid: str, at=None, day=None):
    if str(at or "").lower() in ("up", "down"):
        direction = str(at).lower()
        with _lock:
            items = sorted([x for x in _mine() if x.get("status") == "scheduled"],
                           key=lambda x: x.get("priority", x.get("due_at", 0)))
            idx = next((i for i, x in enumerate(items) if x["id"] == pid), -1)
            if idx == -1:
                raise ValueError("Post not found.")
            swap = idx - 1 if direction == "up" else idx + 1
            if 0 <= swap < len(items):
                a, b = items[idx], items[swap]
                pa = a.get("priority", a.get("due_at", 0))
                pb = b.get("priority", b.get("due_at", 0))
                if pa == pb:
                    pb = pa + (1 if direction == "down" else -1)
                a["priority"], b["priority"] = pb, pa
                _save()
                _mirror(a)
                _mirror(b)
        return {"ok": True}

    at_ts = _when(at)
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        dt = scheduler.parse_publish_time(at_ts)
        p_utc = scheduler.to_utc_iso(dt) if dt else None
        p_ist = scheduler.to_ist_str(dt) if dt else None
        if p.get("remote_id") and p.get("platform") == "youtube" and not accounts.is_zernio(accounts.get(p["account"])):
            acc = accounts.get(p["account"])
            if acc:
                accounts.youtube_update_status(acc, p["remote_id"], privacy="private", publish_at_utc=p_utc)
        p["publish_at_utc"] = p_utc
        p["publish_at_ist"] = p_ist
        p["due_at"] = time.time() if (p.get("platform") == "youtube" and p.get("via") != "zernio" and not p.get("remote_id")) else at_ts
        p["waited"] = 0
        _save()
        _mirror(p)
        return _row(p, {})


def retry(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p or p["status"] not in ("failed", "cancelled"):
            raise ValueError("Only failed or cancelled posts can be retried.")
        p.update(status="scheduled", due_at=time.time(), tries=0, error=None, paused=False,
                 round=p.get("round", 0) + 1,
                 last_event="Queued for retry", last_event_at=time.time())
        p.pop("next_check", None)
        _save()
        _mirror(p)
    pxlog.log("info", "posting", "retry_manual", "ok", job_id=p.get("job", ""),
              context={"post_id": pid, "platform": p.get("platform", "")})


def cancel(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        p.update(status="cancelled", paused=False,
                 last_event="Cancelled by user", last_event_at=time.time())
        _save()
        _mirror(p)
    pxlog.log("info", "posting", "cancel", "ok", job_id=p.get("job", ""),
              context={"post_id": pid, "platform": p.get("platform", "")})


def stop(pid: str):
    cancel(pid)


def pause(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        p["paused"] = True
        if p["status"] == "posting":
            p["status"] = "scheduled"
        _save()
        _mirror(p)


def resume(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        p["paused"] = False
        if p["status"] in ("cancelled", "failed"):
            p.update(status="scheduled", tries=0, error=None)
        _save()
        _mirror(p)


def expedite(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        p.update(due_at=time.time(), paused=False, priority=time.time() - 3600)
        if p["status"] in ("failed", "cancelled"):
            p.update(status="scheduled", tries=0, error=None)
        _save()
        _mirror(p)


def post_now(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        p.update(due_at=time.time(), now=True, paused=False, publish_at_utc=None,
                 publish_at_ist=None, visibility="public", schedule_mode="public")
        if p["status"] in ("failed", "cancelled"):
            p.update(status="scheduled", tries=0, error=None)
        _save()
        _mirror(p)


def cancel_schedule(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        if p.get("remote_id") and p.get("platform") == "youtube" and p.get("via") != "zernio":
            acc = accounts.get(p["account"])
            if acc:
                accounts.youtube_update_status(acc, p["remote_id"], privacy="private", publish_at_utc=None)
        p.update(schedule_mode="private", publish_at_utc=None, publish_at_ist=None, visibility="private")
        if p["status"] == "uploaded_scheduled":
            p["status"] = "uploaded_private"
        _save()
        _mirror(p)


def publish_now(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        if p.get("remote_id") and p.get("platform") == "youtube" and p.get("via") != "zernio":
            acc = accounts.get(p["account"])
            if acc:
                accounts.youtube_update_status(acc, p["remote_id"], privacy="public", publish_at_utc=None)
            p.update(status="posted", posted_at=time.time(), visibility="public", publish_at_utc=None, publish_at_ist=None,
                     last_event="Published publicly now", last_event_at=time.time())
            _save()
            _mirror(p)
            return p
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if p:
            p.update(last_event="Queued to post now", last_event_at=time.time(), due_at=time.time(), now=True, paused=False)
            _save()
            _mirror(p)
    post_now(pid)


def expedite_all(platform=None):
    with _lock:
        now = time.time()
        for p in _mine():
            if platform and p.get("platform") != platform:
                continue
            if p.get("status") in ("scheduled", "failed", "cancelled"):
                p.update(status="scheduled", due_at=now, paused=False, tries=0, error=None)
        _save()


def sync_all_clips(platform: str = None, schedule_mode: str = "scheduling",
                   random_jitter: bool = False, limit: int = 50) -> list:
    all_accs = [a["id"] for a in accounts.list_accounts() if not platform or a["platform"] == platform]
    if not all_accs:
        raise ValueError("Connect at least one account under Settings -> Connected apps first.")
    enqueued = []
    for j in jobs.list_jobs()[:limit]:
        for cl in (j.get("clips") or []):
            if cl.get("status") == "done" and not is_banned_clip(cl):
                enqueued.extend(enqueue(j, cl, all_accs, schedule_mode=schedule_mode, random_jitter=random_jitter))
                if len(enqueued) >= limit:
                    break
        if len(enqueued) >= limit:
            break
    return enqueued


def sync_all(platform: str = "", schedule_mode: str = "scheduling",
             random_jitter: bool = False, limit: int = 50) -> dict:
    enq = sync_all_clips(platform=platform or None, schedule_mode=schedule_mode,
                         random_jitter=random_jitter, limit=limit)
    return {"queued": len(enq)}


def update_post(pid: str, visibility: str = None, at=None, priority=None) -> dict:
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        if visibility in ("public", "private", "unlisted"):
            p["visibility"] = visibility
        if priority is not None:
            p["priority"] = float(priority)
        if at is not None:
            return move(pid, at=at)
        _save()
        _mirror(p)
        return dict(p)


def update(pid: str, body: dict) -> dict:
    body = body or {}
    return update_post(
        pid,
        visibility=body.get("visibility"),
        at=body.get("at") or body.get("publish_at_utc"),
        priority=body.get("priority"),
    )


def reorder(order: list):
    with _lock:
        base = time.time()
        for idx, pid in enumerate(order or []):
            p = next((x for x in _mine() if x["id"] == pid), None)
            if p:
                p["priority"] = base + idx
        _save()


def remove(pid: str):
    uid = ctx.uid()
    with _lock:
        global _posts
        _posts = [p for p in _posts if not (p["id"] == pid and (p.get("user") or uid) == uid)]
        _save()


def delete(pid: str, force: bool = False) -> dict:
    """Safely delete a post entry locally (never deletes live videos on YouTube/IG/etc.).

    - posted / published / cancelled / uploaded_private / uploaded_unlisted / failed: allowed directly.
    - scheduled / uploaded_scheduled: raises PostConflict (409) unless force=True.
    - posting / processing: always raises PostConflict (409).
    """
    _ensure_loaded()
    with _lock:
        p = next((x for x in _mine() if x.get("id") == pid), None)
        if not p:
            raise LookupError("Post not found.")
        st = str(p.get("status") or "")
        if st in ("posting", "processing"):
            raise PostConflict("This post is currently uploading or processing. Wait until it finishes before removing it.")
        if st in ("scheduled", "uploaded_scheduled"):
            if not force:
                label = st.replace("_", " ")
                raise PostConflict(
                    f"This post is {label}. Pass force=true to remove it locally (live videos on the platform will not be deleted)."
                )
        elif st not in DELETABLE_SAFE and not force:
            raise PostConflict(f"Post status '{st}' cannot be deleted without force=true.")
        p["status"] = "deleted"
        _posts[:] = [x for x in _posts if x is not p]
        _save()
    _unmirror(p)
    pxlog.log(
        "info", "posting", "delete", "ok",
        job_id=p.get("job", ""),
        context={"post_id": pid, "prev_status": st, "force": bool(force)},
    )
    return {
        "ok": True,
        "id": pid,
        "previous_status": st,
        "forced": bool(force),
        "remote_untouched": bool(p.get("remote_id")),
    }


def clear_history() -> dict:
    """Bulk-clear posted/published/cancelled/uploaded_private/uploaded_unlisted history only (preserves scheduled/posting/processing/failed/uploaded_scheduled)."""
    _ensure_loaded()
    removed = []
    with _lock:
        uid = ctx.uid()
        keep = []
        for p in _posts:
            if (p.get("user") or uid) == uid and p.get("status") in CLEARABLE_HISTORY:
                p["status"] = "deleted"
                removed.append(p)
            else:
                keep.append(p)
        if removed:
            _posts[:] = keep
            _save()
    for p in removed:
        _unmirror(p)
    if removed:
        pxlog.log("info", "posting", "clear_history", "ok", context={"count": len(removed)})
    return {"ok": True, "cleared": len(removed)}


def _pacific_midnight() -> float:
    from datetime import datetime, timedelta
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("America/Los_Angeles"))
    except Exception:
        return time.time() + 12 * 3600
    return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def _post(p: dict):
    with _lock:
        actual = _still_live(p)
        if actual is None:
            return
        p = actual
    acc = accounts.get(p["account"])
    if p.get("platform") == "youtube" and time.time() < _yt_pause[0] and not accounts.is_zernio(acc):
        with _lock:
            actual = _still_live(p)
            if actual is None:
                return
            actual.update(status="scheduled", due_at=_yt_pause[0] + 60)
            _save()
        return
    job = jobs.get(p["job"])
    clip = next((c for c in job.get("clips", []) if c["id"] == p.get("clip")), None) if job else None
    try:
        if clip and clip.get("status") in ("queued", "rendering"):
            with _lock:
                actual = _still_live(p)
                if actual is None:
                    return
                actual.update(status="scheduled", due_at=time.time() + 30)
                _save()
            return
        if not clip or clip.get("status") != "done":
            raise RuntimeError("The clip no longer exists or is not finished.")
        if not acc:
            raise RuntimeError("That account was disconnected.")
        clip_path = jobs.clip_path(p["job"], p.get("file") or clip.get("file"))
        if not clip_path or not clip_path.is_file():
            raise RuntimeError("Clip file is missing.")
        creator = creators.get(job["creator"]) if job.get("creator") else dict(creators.DEFAULTS, name="clips")
        creator = creator or dict(creators.DEFAULTS, name="clips")
        title = p.get("title") or clip.get("title") or clip.get("hook") or "Short"
        cap = _caption(clip, creator, job.get("uploader", ""))
        vis = p.get("visibility") or creator.get("privacy") or "public"
        tags = p.get("tags") or clip.get("hashtags") or []

        if accounts.is_zernio(acc):
            with _lock:
                actual = _still_live(p)
                if actual is None:
                    return
                actual.update(started_at=time.time(), last_event="Uploading to Zernio", last_event_at=time.time())
                _save()
            pxlog.log("info", "posting", "start", "starting", job_id=p.get("job", ""),
                      context={"post_id": p["id"], "platform": acc["platform"], "via": "zernio",
                               "try": int(p.get("tries", 0)) + 1})
            rid = zernio.post(
                acc, clip_path, title,
                cap + ("\n\n#Shorts" if acc["platform"] == "youtube" else ""),
                vis, tags, f"{p['id']}-{p.get('round', 0)}",
                p.setdefault("zn", {}), _save,
            )
            with _lock:
                actual = _still_live(p)
                if actual is None:
                    return
                actual.update(status="posting", processing=True, via="zernio", uploaded_at=time.time(),
                              remote_id=rid, url="", error=None,
                              last_event="Sent to Zernio — waiting for publish", last_event_at=time.time())
                _save()
                _mirror(actual)
            pxlog.log("info", "posting", "zernio_submitted", "ok", job_id=p.get("job", ""),
                      context={"post_id": p["id"], "platform": acc["platform"], "remote_id": rid})
            return

        plat = acc["platform"]
        with _lock:
            actual = _still_live(p)
            if actual is None:
                return
            actual.update(started_at=time.time(), via="direct",
                          last_event=f"Uploading to {plat.title()}", last_event_at=time.time())
            _save()
        pxlog.log("info", "posting", "start", "starting", job_id=p.get("job", ""),
                  context={"post_id": p["id"], "platform": plat, "via": "direct",
                           "try": int(p.get("tries", 0)) + 1, "mode": p.get("schedule_mode", "")})
        if plat == "youtube":
            lang = ((job.get("options") or {}).get("cap_lang") or (clip.get("heard") or {}).get("lang") or job.get("lang") or "")[:2]
            lang = {"ro": "hi"}.get(lang, lang)
            rid, url = accounts.youtube_upload(
                acc, clip_path, title, cap + ("\n\n#Shorts" if "#shorts" not in cap.lower() else ""),
                tags, vis, publish_at_utc=p.get("publish_at_utc"),
                lang=lang, recorded=float(job.get("created") or 0),
            )
            with _lock:
                actual = _still_live(p)
                if actual is None:
                    return
                actual["remote_id"] = rid
                actual["url"] = url
                actual["posted_at"] = time.time()
                actual["uploaded_at"] = time.time()
                if actual.get("publish_at_utc"):
                    actual.update(status="uploaded_scheduled", processing=False,
                                  last_event=f"Uploaded & scheduled ({actual.get('publish_at_ist') or actual.get('publish_at_utc')})",
                                  last_event_at=time.time())
                elif vis == "private":
                    actual.update(status="uploaded_private", processing=False,
                                  last_event="Uploaded as Private", last_event_at=time.time())
                elif vis == "unlisted":
                    actual.update(status="uploaded_unlisted", processing=False,
                                  last_event="Uploaded as Unlisted", last_event_at=time.time())
                else:
                    actual.update(status="posting", processing=True,
                                  last_event="Uploaded — YouTube is processing", last_event_at=time.time())
                actual["error"] = None
                _save()
                _mirror(actual)
            pxlog.log("info", "posting", "done", "ok", job_id=p.get("job", ""),
                      context={"post_id": p["id"], "platform": "youtube", "via": "direct",
                               "status": actual["status"], "remote_id": rid, "url": url})
            return

        if plat == "instagram":
            rid, url = accounts.instagram_upload(acc, clip_path, f"{title}\n\n{cap}", job["id"])
        elif plat == "tiktok":
            if (p.get("tt") or {}).get("mode") == "direct":
                rid, url = accounts.tiktok_direct(acc, clip_path, p["tt"])
            elif p.get("draft"):
                rid, url = accounts.tiktok_draft(acc, clip_path)
            else:
                rid, url = accounts.tiktok_upload(acc, clip_path, f"{title}\n\n{cap}", vis)
        elif plat == "twitter":
            rid, url = accounts.x_upload(acc, clip_path, f"{title}\n\n{cap}")
        elif plat == "linkedin":
            rid, url = accounts.linkedin_upload(acc, clip_path, f"{title}\n\n{cap}", title)
        elif plat == "threads":
            rid, url = accounts.threads_upload(acc, clip_path, f"{title}\n\n{cap}", job["id"])
        else:
            raise RuntimeError("That kind of account is no longer supported.")

        with _lock:
            actual = _still_live(p)
            if actual is None:
                return
            actual.update(status="posted", processing=False, posted_at=time.time(),
                          remote_id=rid, url=url, error=None,
                          last_event=f"Posted to {acc['name']}", last_event_at=time.time())
            _save()
            _mirror(actual)
        pxlog.log("info", "posting", "done", "ok", job_id=p.get("job", ""),
                  context={"post_id": p["id"], "platform": plat, "via": "direct",
                           "remote_id": rid, "url": url})
        if p.get("creator"):
            creators.log(p["creator"], f"Posted to {acc['name']}: {title}")
    except Exception as e:  # noqa: BLE001
        ours = not accounts.is_zernio(acc)
        err_txt = str(e)[-300:] or type(e).__name__
        with _lock:
            actual = _still_live(p)
            if actual is None:
                return
            p = actual
            if ours and "spam_risk_too_many_pending_share" in str(e) and p.get("waited", 0) < 8:
                p["waited"] = p.get("waited", 0) + 1
                p.update(status="scheduled", due_at=time.time() + 6 * 3600,
                         error="TikTok already has 5 drafts waiting on this account.",
                         last_event="Waiting (TikTok draft limit)", last_event_at=time.time())
                _save()
                _mirror(p)
                pxlog.log("warn", "posting", "retry", "waiting", job_id=p.get("job", ""),
                          error_msg=p["error"], context={"post_id": p["id"], "platform": p.get("platform", "")})
                return
            if ours and ("quotaExceeded" in str(e) or "dailyLimitExceeded" in str(e)):
                _yt_pause[0] = _pacific_midnight()
                p.update(status="scheduled", due_at=_yt_pause[0] + 60,
                         error="YouTube's daily upload allowance is used up. Waiting for reset.",
                         last_event="Paused (YouTube quota reset)", last_event_at=time.time())
                _save()
                _mirror(p)
                pxlog.log("warn", "posting", "retry", "quota_wait", job_id=p.get("job", ""),
                          error_msg=p["error"], context={"post_id": p["id"], "platform": "youtube"})
                return
            if ours and ("uploadLimitExceeded" in str(e) or "exceeded the number of videos" in str(e)) and p.get("waited", 0) < 3:
                p["waited"] = p.get("waited", 0) + 1
                lt = time.localtime(time.time() + 86400)
                p.update(status="scheduled", due_at=time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1)),
                         error="YouTube's daily channel limit was reached. Waiting until tomorrow.",
                         last_event="Paused (YouTube channel limit)", last_event_at=time.time())
                _save()
                _mirror(p)
                pxlog.log("warn", "posting", "retry", "channel_limit", job_id=p.get("job", ""),
                          error_msg=p["error"], context={"post_id": p["id"], "platform": "youtube"})
                return
            p["tries"] = int(p.get("tries", 0)) + 1
            p["error"] = err_txt
            p["last_event_at"] = time.time()
            if p["tries"] < 3 and clip and acc:
                delay = 60 * p["tries"]
                p.update(status="scheduled", due_at=time.time() + delay,
                         last_event=f"Retry {p['tries']}/3 in {delay}s")
                pxlog.log("warn", "posting", "retry", "retry", job_id=p.get("job", ""),
                          error_msg=err_txt,
                          context={"post_id": p["id"], "platform": p.get("platform", ""),
                                   "via": "zernio" if not ours else "direct",
                                   "tries": p["tries"], "retry_in_s": delay})
            else:
                p["status"] = "failed"
                p["last_event"] = f"Failed after {p['tries']} attempt(s)"
                pxlog.log("error", "posting", "failed", "failed", job_id=p.get("job", ""),
                          error_msg=err_txt,
                          context={"post_id": p["id"], "platform": p.get("platform", ""),
                                   "via": "zernio" if not ours else "direct",
                                   "tries": p["tries"]})
                if p.get("creator"):
                    creators.log(p["creator"], f"Post failed on {p['account_name']}: {p['error']}")
            _save()
            _mirror(p)


PROCESSING_MAX = 3 * 3600
REASONS = {
    "duplicate": "YouTube found it's the same as a video already on the channel.",
    "length": "YouTube says the video is too long.",
    "copyright": "YouTube rejected it for copyright.",
    "uploadAborted": "The upload stopped before it finished.",
    "tooSmall": "YouTube says the file is too small.",
    "codec": "YouTube couldn't read the video.",
}


def _check_zernio(waiting_list):
    changed = False
    for p in waiting_list:
        now = time.time()
        if now < p.get("next_check", 0):
            continue
        try:
            with ctx.as_user(p.get("user") or _owner_uid()):
                what, info = zernio.check(p)
                if what == "posted":
                    p.update(status="posted", processing=False, posted_at=time.time(), url=info, error=None,
                             last_event="Published via Zernio", last_event_at=time.time())
                    pxlog.log("info", "posting", "zernio_done", "ok", job_id=p.get("job", ""),
                              context={"post_id": p["id"], "platform": p.get("platform", ""),
                                       "remote_id": p.get("remote_id", ""), "url": info})
                elif what == "failed":
                    p.update(status="failed", processing=False, error=info,
                             last_event="Failed via Zernio", last_event_at=time.time())
                    pxlog.log("error", "posting", "zernio_failed", "failed", job_id=p.get("job", ""),
                              error_msg=str(info)[:300],
                              context={"post_id": p["id"], "platform": p.get("platform", ""),
                                       "remote_id": p.get("remote_id", "")})
                else:
                    if info:
                        p["last_event"] = f"Zernio status: {info}"
                        p["last_event_at"] = time.time()
                        changed = True
                    if now - p.get("uploaded_at", now) > 600:
                        p["next_check"] = now + 300
                    continue
                p.pop("next_check", None)
                _mirror(p)
                changed = True
        except Exception as e:  # noqa: BLE001
            pxlog.log("warn", "posting", "zernio_poll_error", "error", job_id=p.get("job", ""),
                      error_msg=f"{type(e).__name__}: {str(e)[:240]}",
                      context={"post_id": p.get("id", ""), "remote_id": p.get("remote_id", "")})
    if changed:
        _save()


LINK_WAIT = 3 * 86400


def _zernio_links():
    changed, now = False, time.time()
    for p in list(_posts):
        since = now - float(p.get("posted_at") or 0)
        if p.get("via") == "zernio" and p.get("url") and zernio._link(p["platform"], p["url"]) not in ("", p["url"]):
            p["url"] = zernio._link(p["platform"], p["url"])
            with ctx.as_user(p.get("user") or _owner_uid()):
                _mirror(p)
            changed = True
        if p.get("via") != "zernio" or p.get("status") != "posted" or p.get("url") or not p.get("remote_id") \
                or since > LINK_WAIT or now < p.get("next_check", 0):
            continue
        p["next_check"] = now + (60 if since < 900 else 1800)
        try:
            with ctx.as_user(p.get("user") or _owner_uid()):
                what, info = zernio.check(p)
                if what == "posted" and info:
                    p["url"] = info
                    p.pop("next_check", None)
                    _mirror(p)
                    changed = True
        except Exception:  # noqa: BLE001
            pass
    if changed:
        _save()


def check_processing():
    _zernio_links()
    with _lock:
        waiting_list = [p for p in _posts if p.get("status") == "posting" and p.get("processing")]
    _check_zernio([p for p in waiting_list if p.get("via") == "zernio"])
    yt_wait = [p for p in waiting_list if p.get("via") != "zernio" and p.get("platform") == "youtube"]
    for uid in {p.get("user") or _owner_uid() for p in yt_wait}:
        try:
            with ctx.as_user(uid):
                mine = [p for p in yt_wait if (p.get("user") or _owner_uid()) == uid]
                for aid in {p["account"] for p in mine}:
                    acc = accounts.get(aid)
                    ps = [p for p in mine if p["account"] == aid and p.get("remote_id")]
                    if not acc:
                        for p in ps:
                            p.update(status="failed", processing=False, error="That account was disconnected.")
                            _mirror(p)
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("uploaded", ""))
                        late = time.time() - p.get("uploaded_at", time.time()) > PROCESSING_MAX
                        if state == "processed" or (state == "uploaded" and late):
                            p.update(status="posted", processing=False, posted_at=time.time(), error=None)
                        elif state in ("failed", "rejected", "deleted"):
                            msg = REASONS.get(why) or f"YouTube couldn't finish the video ({why or state})."
                            p.update(status="failed", processing=False, error=msg)
                        else:
                            continue
                        _mirror(p)
        except Exception:  # noqa: BLE001
            pass
    if yt_wait:
        _save()


def _stats_for(recent):
    recent = [p for p in recent if p.get("via") != "zernio"]
    for aid in {p["account"] for p in recent if p["platform"] == "youtube"}:
        acc = accounts.get(aid)
        if acc:
            ids = [p["remote_id"] for p in recent if p["account"] == aid and p.get("remote_id")]
            views = accounts.youtube_views(acc, ids) if ids else {}
            for p in recent:
                if p["account"] == aid and p.get("remote_id") in views:
                    p["views"] = views[p["remote_id"]]
    for p in recent:
        acc = accounts.get(p["account"]) if p["platform"] == "instagram" and p.get("remote_id") else None
        if acc:
            v = accounts.instagram_views(acc, p["remote_id"])
            if v is not None:
                p["views"] = v


def _stats_loop():
    while True:
        time.sleep(1800)
        for uid in {p.get("user") or _owner_uid() for p in list(_posts)}:
            try:
                with ctx.as_user(uid):
                    _stats_for([p for p in _mine() if p.get("status") == "posted" and time.time() - (p.get("posted_at") or 0) < 14 * 86400])
            except Exception:  # noqa: BLE001
                pass
        _save()


def _processing_loop():
    while True:
        time.sleep(20)
        try:
            check_processing()
        except Exception:  # noqa: BLE001
            pass


def overview() -> dict:
    today = _day(time.time())
    ps_all = _mine()
    rows = []
    all_cs, all_js = creators.all_creators(), jobs.list_jobs()
    for c in all_cs:
        js = [j for j in all_js if j.get("creator") == c["id"]]
        clips = [k for j in js for k in j.get("clips", []) if k.get("status") == "done"]
        ps = [p for p in ps_all if p.get("creator") == c["id"]]
        views = sum(p.get("views") or 0 for p in ps)
        rows.append({
            "id": c["id"], "name": c["name"],
            "state": "idle",
            "autopost": c.get("autopost") and bool(c.get("accounts")),
            "clips_today": sum(1 for k in clips if _day(k.get("made_at", 0)) == today),
            "clips_total": len(clips),
            "posted_today": sum(1 for p in ps if p.get("status") == "posted" and _day(p.get("posted_at") or 0) == today),
            "posted_total": sum(1 for p in ps if p.get("status") == "posted"),
            "queued": sum(1 for p in ps if p.get("status") in OPEN),
            "failed": sum(1 for p in ps if p.get("status") == "failed"),
            "views": views,
            "earnings": round(views / 1000 * c.get("rate_per_1k", 0), 2),
        })
    names = {c["id"]: c["name"] for c in all_cs}
    queue = sorted((p for p in ps_all if p.get("status") in OPEN), key=lambda p: p.get("due_at", 0))
    done = sorted((p for p in ps_all if p.get("status") in ("posted", "failed", "uploaded_scheduled")),
                  key=lambda p: -(p.get("posted_at") or p.get("due_at", 0)))[:15]
    show = [{**{k: v for k, v in p.items() if k != "user"}, "creator_name": names.get(p.get("creator"), "")} for p in queue + done]
    days = [_day(time.time() - 86400 * i) for i in range(13, -1, -1)]
    made, posted_m, views_m = {d: 0 for d in days}, {d: 0 for d in days}, {d: 0 for d in days}
    for j in all_js:
        for k in j.get("clips", []):
            d = _day(k.get("made_at") or j.get("created") or 0)
            if k.get("status") == "done" and d in made:
                made[d] += 1
    for p in ps_all:
        if p.get("status") in ("posted", "uploaded_scheduled") and _day(p.get("posted_at") or p.get("due_at") or 0) in posted_m:
            d = _day(p.get("posted_at") or p.get("due_at") or 0)
            posted_m[d] += 1
            views_m[d] += p.get("views") or 0
    daily = [{"day": d, "clips": made[d], "posted": posted_m[d], "views": views_m[d]} for d in days]
    return {"paused": accounts.settings().get("paused", False), "creators": rows, "posts": show, "daily": daily,
            "alerts": False, "recording": 0}


def digest_text() -> str:
    o = overview()
    lines = ["PeakExe daily summary"]
    for r in o["creators"]:
        lines.append(f"- {r['name']}: {r['clips_today']} clips today, {r['posted_today']} posted today, {r['queued']} waiting")
    if o["paused"]:
        lines.append("Posting is paused.")
    return "\n".join(lines)


def _run():
    while True:
        time.sleep(3)
        try:
            _ensure_loaded()
            now = time.time()
            with _lock:
                due = sorted(
                    [p for p in _posts if p.get("status") == "scheduled" and p.get("due_at", 0) <= now and not p.get("paused")],
                    key=lambda x: x.get("priority", x.get("due_at", 0)),
                )
            for p in due:
                with _active_lock:
                    if p["id"] in _active:
                        continue
                uid = p.get("user") or _owner_uid()
                with ctx.as_user(uid):
                    if accounts.settings().get("paused") and not p.get("now"):
                        continue
                with _lock:
                    if p["status"] != "scheduled" or p.get("paused"):
                        continue
                    p["status"] = "posting"
                    p["started_at"] = time.time()
                    p["last_event"] = "Starting upload…"
                    p["last_event_at"] = time.time()
                    _save()
                    _mirror(p)
                with _active_lock:
                    _active.add(p["id"])

                def _worker(item):
                    try:
                        with ctx.as_user(item.get("user") or _owner_uid()):
                            _post(item)
                    except Exception as e:  # noqa: BLE001
                        pxlog.log("error", "posting", "worker_crash", "error",
                                  job_id=item.get("job", ""),
                                  error_msg=f"{type(e).__name__}: {str(e)[:240]}",
                                  context={"post_id": item.get("id", "")})
                    finally:
                        with _active_lock:
                            _active.discard(item["id"])

                threading.Thread(target=_worker, args=(p,), daemon=True).start()
        except Exception as e:  # noqa: BLE001
            pxlog.log("warn", "posting", "loop_error", "error",
                      error_msg=f"{type(e).__name__}: {str(e)[:240]}")


def start():
    global _started
    if _started:
        return
    _started = True
    _ensure_loaded()
    jobs.on_clip_ready.append(on_clip_ready)
    jobs.on_job_ready.append(on_job_ready)
    threading.Thread(target=_run, daemon=True).start()
    threading.Thread(target=_processing_loop, daemon=True).start()
    threading.Thread(target=_stats_loop, daemon=True).start()
