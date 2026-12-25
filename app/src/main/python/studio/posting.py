"""YouTube Shorts post queue, slot scheduling, and background upload worker (Android PeakExe)."""
import json
import secrets
import threading
import time
from pathlib import Path

from . import accounts, config, ctx, jobs, pxlog, scheduler

OPEN = ("scheduled", "posting", "processing")
TAKEN = OPEN + ("uploaded_scheduled", "uploaded_private", "uploaded_unlisted", "posted", "published")

_lock = threading.RLock()
_posts: list = []
_loaded = False
_started = False
_active = set()
_active_lock = threading.Lock()


def _posts_file() -> Path:
    d = config.DATA_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d / "posts.json"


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
                    for p in raw:
                        if p.get("status") == "posting":
                            p["status"] = "scheduled"
                    _posts = raw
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
            "platform": p.get("platform", "youtube"),
            "status": p.get("status"),
            "due_at": p.get("due_at"),
            "publish_at_utc": p.get("publish_at_utc"),
            "publish_at_ist": p.get("publish_at_ist"),
            "url": p.get("url"),
            "error": p.get("error"),
        }
        cl["posts"] = posts_map
        jobs._save_job(job) if hasattr(jobs, "_save_job") else None
    except Exception:
        pass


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
    t = max(time.time() + 10, (taken[-1] + gap_min * 60) if taken else time.time() + 10)
    return t


def enqueue(job, clip, account_ids, now=False, at=None, day=None, gap_min=None, cap=None,
            visibility="public", schedule_mode="scheduling", publish_at_utc=None,
            publish_at_ist=None, random_jitter=False) -> list:
    _ensure_loaded()
    at_ts = None if now or at is None else _when(at)
    made = []
    with _lock:
        for aid in (account_ids or []):
            acc = accounts.get(aid)
            if not acc or acc.get("platform") != "youtube":
                continue
            if any(p.get("job") == job["id"] and p.get("clip") == clip["id"] and p.get("account") == aid
                   and p.get("status") in TAKEN for p in _mine()):
                continue
            mode = schedule_mode if schedule_mode in ("scheduling", "private", "unlisted", "public") else "scheduling"
            p_utc = publish_at_utc
            p_ist = publish_at_ist
            vis = visibility

            if at_ts is not None:
                due = time.time()
                dt = scheduler.parse_publish_time(at_ts)
                if dt and not p_utc:
                    p_utc = scheduler.to_utc_iso(dt)
                    p_ist = scheduler.to_ist_str(dt)
                vis = "private"
            elif mode == "scheduling" and not now:
                if not p_utc:
                    slot = scheduler.next_available_slot(aid, _mine(), random_jitter=random_jitter, platform="youtube")
                    if slot:
                        p_utc = slot["publish_at_utc"]
                        p_ist = slot["publish_at_ist"]
                vis = "private"
                due = time.time()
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
                "file": clip.get("file", ""),
                "title": clip.get("title") or clip.get("hook") or "Short",
                "description": clip.get("caption") or clip.get("title") or "",
                "tags": clip.get("tags") or [],
                "account": aid,
                "account_name": acc.get("name", "YouTube"),
                "platform": "youtube",
                "visibility": vis,
                "schedule_mode": mode,
                "publish_at_utc": p_utc,
                "publish_at_ist": p_ist,
                "due_at": due,
                "now": bool(now),
                "status": "scheduled",
                "paused": False,
                "tries": 0,
                "created_at": time.time(),
                "error": None,
                "url": None,
                "remote_id": None,
            }
            _posts.append(p)
            made.append(p)
            _mirror(p)
        if made:
            _save()
            pxlog.log("youtube", "enqueue", "success", details={"count": len(made), "mode": schedule_mode})
    return made


def on_job_ready(job):
    """Auto-schedule clips when a job finishes with auto_upload enabled."""
    try:
        opts = job.get("options") or {}
        if not opts.get("auto_upload"):
            return
        yt_accs = accounts.by_platform("youtube")
        if not yt_accs:
            return
        mode = str(opts.get("schedule_mode") or "scheduling").lower()
        rr = int(opts.get("random_range") or 3)
        ready = [cl for cl in (job.get("clips") or []) if cl.get("status") == "done" and not is_banned_clip(cl)]
        if not ready:
            return
        if mode == "public":
            for cl in ready:
                enqueue(job, cl, yt_accs, now=True, visibility="public", schedule_mode="public")
            return
        # Batch-aware slot allocation across existing Schedule tab slots
        use_rand = (mode == "random")
        for aid in yt_accs:
            batch_slots = scheduler.next_available_slots(
                aid, len(ready), list_mine(), platform="youtube",
                random_jitter=use_rand, random_range=(rr if use_rand else 0),
            )
            for idx, cl in enumerate(ready):
                sl = batch_slots[idx] if idx < len(batch_slots) else None
                enqueue(
                    job, cl, [aid],
                    visibility="private",
                    schedule_mode="scheduling",
                    publish_at_utc=sl["publish_at_utc"] if sl else None,
                    publish_at_ist=sl["publish_at_ist"] if sl else None,
                    random_jitter=use_rand,
                )
    except Exception as e:
        pxlog.log("youtube", "auto_schedule", "error", details={"error": str(e)})


def bulk_post(pairs: list, mode: str = "scheduling", target_accounts: list = None) -> dict:
    accs = target_accounts or accounts.by_platform("youtube")
    queued = 0
    for jid, cid in pairs:
        job = jobs.get(jid)
        if not job:
            continue
        cl = next((c for c in job.get("clips", []) if c["id"] == cid and c.get("status") == "done"), None)
        if not cl or is_banned_clip(cl):
            continue
        queued += len(enqueue(job, cl, accs, schedule_mode=mode or "scheduling"))
    return {"queued": queued}


def schedule(start: float, end: float) -> list:
    with _lock:
        out = []
        for p in _mine():
            dt = scheduler.parse_publish_time(p.get("publish_at_utc")) or scheduler.parse_publish_time(p.get("due_at"))
            ts = dt.timestamp() if dt else float(p.get("due_at") or 0)
            if start <= ts <= end:
                item = dict(p)
                item["display_at"] = ts
                out.append(item)
        return out


def move(pid: str, at=None, day=None):
    at_ts = _when(at)
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        dt = scheduler.parse_publish_time(at_ts)
        p_utc = scheduler.to_utc_iso(dt) if dt else None
        p_ist = scheduler.to_ist_str(dt) if dt else None
        if p.get("remote_id"):
            acc = accounts.get(p["account"])
            if acc:
                accounts.youtube_update_status(acc, p["remote_id"], privacy="private", publish_at_utc=p_utc)
        p["publish_at_utc"] = p_utc
        p["publish_at_ist"] = p_ist
        p["due_at"] = time.time() if not p.get("remote_id") else at_ts
        _save()
        _mirror(p)


def retry(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p or p["status"] not in ("failed", "cancelled"):
            raise ValueError("Only failed or cancelled posts can be retried.")
        p.update(status="scheduled", due_at=time.time(), tries=0, error=None, paused=False)
        _save()
        _mirror(p)


def cancel(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        p["status"] = "cancelled"
        p["paused"] = False
        _save()
        _mirror(p)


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
        p.update(due_at=time.time(), now=True, paused=False, publish_at_utc=None, publish_at_ist=None, visibility="public", schedule_mode="public")
        if p["status"] in ("failed", "cancelled"):
            p.update(status="scheduled", tries=0, error=None)
        _save()
        _mirror(p)


def cancel_schedule(pid: str):
    with _lock:
        p = next((x for x in _mine() if x["id"] == pid), None)
        if not p:
            raise ValueError("Post not found.")
        if p.get("remote_id"):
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
        if p.get("remote_id"):
            acc = accounts.get(p["account"])
            if acc:
                accounts.youtube_update_status(acc, p["remote_id"], privacy="public", publish_at_utc=None)
            p.update(status="posted", posted_at=time.time(), visibility="public", publish_at_utc=None, publish_at_ist=None)
            _save()
            _mirror(p)
            return p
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


def sync_all(platform: str = "", schedule_mode: str = "scheduling", random_jitter: bool = False, limit: int = 50) -> dict:
    accs = accounts.by_platform("youtube")
    if not accs:
        raise ValueError("Connect your YouTube channel in Settings first.")
    queued = 0
    for j in jobs.list_jobs()[:limit]:
        for cl in (j.get("clips") or []):
            if cl.get("status") == "done" and not is_banned_clip(cl):
                queued += len(enqueue(j, cl, accs, schedule_mode=schedule_mode, random_jitter=random_jitter))
                if queued >= limit:
                    break
        if queued >= limit:
            break
    return {"queued": queued}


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
            move(pid, at=at)
            return dict(p)
        _save()
        _mirror(p)
        return dict(p)


def reorder(order: list):
    with _lock:
        base = time.time()
        for idx, pid in enumerate(order or []):
            p = next((x for x in _mine() if x["id"] == pid), None)
            if p:
                p["priority"] = base + idx
        _save()


def remove(pid: str):
    with _lock:
        global _posts
        _posts = [p for p in _posts if not (p["id"] == pid and p.get("user", ctx.uid()) == ctx.uid())]
        _save()


def _post(p: dict):
    acc = accounts.get(p["account"])
    if not acc:
        with _lock:
            p.update(status="failed", error="YouTube account was disconnected.")
            _save()
            _mirror(p)
        return
    job = jobs.get(p["job"])
    if not job:
        with _lock:
            p.update(status="failed", error="Source video was deleted.")
            _save()
            _mirror(p)
        return
    clip_path = jobs.clip_path(p["job"], p["file"])
    if not clip_path or not clip_path.is_file():
        with _lock:
            p.update(status="failed", error="Clip file is missing.")
            _save()
            _mirror(p)
        return
    try:
        vid, url = accounts.youtube_upload(
            acc,
            clip_path,
            p.get("title") or "Short",
            p.get("description") or "",
            p.get("tags") or [],
            p.get("visibility") or "private",
            publish_at_utc=p.get("publish_at_utc"),
        )
        with _lock:
            p["remote_id"] = vid
            p["url"] = url
            p["posted_at"] = time.time()
            if p.get("publish_at_utc"):
                p["status"] = "uploaded_scheduled"
            elif p.get("visibility") == "private":
                p["status"] = "uploaded_private"
            elif p.get("visibility") == "unlisted":
                p["status"] = "uploaded_unlisted"
            else:
                p["status"] = "posted"
            p["error"] = None
            _save()
            _mirror(p)
    except Exception as e:
        with _lock:
            p["tries"] = int(p.get("tries", 0)) + 1
            p["error"] = str(e)[:300]
            if p["tries"] < 3:
                p["status"] = "scheduled"
                p["due_at"] = time.time() + 30 * p["tries"]
            else:
                p["status"] = "failed"
            _save()
            _mirror(p)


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
                with ctx.as_user(p.get("user", ctx.uid())):
                    if accounts.settings().get("paused") and not p.get("now"):
                        continue
                with _lock:
                    if p["status"] != "scheduled" or p.get("paused"):
                        continue
                    p["status"] = "posting"
                    _save()
                with _active_lock:
                    _active.add(p["id"])

                def _worker(item):
                    try:
                        with ctx.as_user(item.get("user", ctx.uid())):
                            _post(item)
                    finally:
                        with _active_lock:
                            _active.discard(item["id"])

                threading.Thread(target=_worker, args=(p,), daemon=True).start()
        except Exception:
            pass


def start():
    global _started
    if _started:
        return
    _started = True
    _ensure_loaded()
    threading.Thread(target=_run, daemon=True).start()
