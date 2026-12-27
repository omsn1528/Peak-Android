"""Deleting and packaging clips/videos/creators on Android."""
import shutil
import time
import zipfile
from pathlib import Path

from . import auth, config, creators, ctx, db, jobs, live, pxlog, usage


class Busy(Exception):
    """Something is still being worked on."""


def _busy(job) -> bool:
    return job["status"] in ("queued", "running", "live") or job["id"] in live.SESSIONS


def delete_clip(jid: str, cid: str) -> bool:
    job = jobs.get(jid)
    if not job:
        return False
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        return False
    if clip.get("status") in ("queued", "rendering"):
        raise Busy("This clip is still being made. Wait for it to finish first.")
    job["clips"] = [c for c in job["clips"] if c["id"] != cid]
    jobs.save(job)
    d = Path(job["dir"])
    clips_dir = d / "clips"
    stems = {cid}
    for name in (clip.get("file"), clip.get("cover")):
        if name:
            nm = Path(str(name)).name
            stems.add(Path(nm).stem)
            (clips_dir / nm).unlink(missing_ok=True)
    for stem in stems:
        for ext in ("mp4", "jpg", "jpeg", "png", "webp", "ass", "json", "srt", "vtt", "part"):
            (clips_dir / f"{stem}.{ext}").unlink(missing_ok=True)
        for left in clips_dir.glob(f"{stem}.*"):
            if left.is_file():
                left.unlink(missing_ok=True)
    src = clip.get("src")
    if src:
        p = Path(src)
        try:
            mine = p.resolve().parent in (clips_dir.resolve(), d.resolve()) and p.name.startswith(f"{cid}.src")
        except OSError:
            mine = False
        if mine:
            p.unlink(missing_ok=True)
    for left in clips_dir.glob(f"{cid}.src.*"):
        left.unlink(missing_ok=True)
    pxlog.log("info", "clips", "delete_clip", "ok", job_id=jid, context={"clip_id": cid})
    ctx.bump()
    return True


VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ts", ".flv", ".m4a", ".wav", ".part", ".ytdl")


def drop_video(jid: str) -> bool:
    job = jobs.get(jid)
    if not job:
        return False
    if not [c for c in job.get("clips", []) if c.get("status") != "dropped"]:
        return jobs.delete(jid)
    d = Path(job["dir"])
    for f in d.iterdir() if d.is_dir() else []:
        if f.is_file() and f.suffix.lower() in VIDEO_EXT:
            f.unlink(missing_ok=True)
    for sub in ("buffer", "pieces", "segments", "chunks"):
        shutil.rmtree(d / sub, ignore_errors=True)
    job.update(video_deleted=True, source_path="")
    jobs.save(job)
    ctx.bump()
    return True


def delete_many(job_ids: list, clip_ids: list, keep_clips: bool = False) -> dict:
    out = {"videos": 0, "clips": 0, "skipped": 0}
    whole = set()
    for jid in dict.fromkeys(job_ids):
        job = jobs.get(jid)
        if not job:
            continue
        if _busy(job):
            out["skipped"] += 1
            continue
        if drop_video(jid) if keep_clips else jobs.delete(jid):
            whole.add(jid)
            out["videos"] += 1
    for jid, cid in dict.fromkeys(clip_ids):
        if jid in whole:
            continue
        try:
            out["clips"] += bool(delete_clip(jid, cid))
        except Busy:
            out["skipped"] += 1
    return out


def clip_title_name(clip: dict, fallback: str = "clip") -> str:
    text = clip.get("title") or clip.get("hook") or fallback
    return "".join(ch if ch.isalnum() or ch in " -_" else "" for ch in text)[:60].strip() or fallback


def zip_clips(clip_ids: list, limit_gb: float = 4.0) -> Path:
    files, total, seen = [], 0, set()
    for jid, cid in dict.fromkeys(clip_ids):
        job = jobs.get(jid)
        clip = next((c for c in (job or {}).get("clips", []) if c["id"] == cid and c.get("status") == "done"), None)
        if not clip or not clip.get("file"):
            continue
        f = Path(job["dir"]) / "clips" / Path(str(clip["file"])).name
        if not f.is_file():
            continue
        total += f.stat().st_size
        if total > limit_gb * 1e9:
            raise ValueError(f"That is more than {limit_gb:g} GB of clips. Download them in smaller groups.")
        base = clip_title_name(clip, cid)
        name, n = f"{base}.mp4", 2
        while name.lower() in seen:
            name, n = f"{base} ({n}).mp4", n + 1
        seen.add(name.lower())
        files.append((f, name))
    if not files:
        raise ValueError("None of those clips are ready to download.")
    tmp = config.user_dir(ctx.uid()) / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    for old in tmp.glob("clips-*.zip"):
        if time.time() - old.stat().st_mtime > 3600:
            old.unlink(missing_ok=True)
    out = tmp / f"clips-{int(time.time() * 1000)}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for f, name in files:
            z.write(f, name)
    pxlog.log("info", "download", "zip_clips", "ok", context={"count": len(files)})
    return out


def _unfile(job):
    old = Path(job["dir"])
    new = config.user_dir(ctx.uid()) / "jobs" / job["id"]
    new.parent.mkdir(parents=True, exist_ok=True)
    if old.is_dir() and not new.exists():
        shutil.move(str(old), str(new))
    o, n = str(old), str(new)
    fix = lambda v: (n + v[len(o):]) if isinstance(v, str) and v.startswith(o) else v
    job.update(dir=n, creator=None, source_path=fix(job.get("source_path")))
    if isinstance(job.get("source"), dict) and job["source"].get("path"):
        job["source"]["path"] = fix(job["source"]["path"])
    for c in job.get("clips", []):
        if c.get("src"):
            c["src"] = fix(c["src"])
    jobs.save(job)


def delete_creator(cid: str, keep_videos: bool = False) -> dict:
    c = creators.get(cid)
    if not c:
        return {"ok": False}
    if live.active_for(cid):
        raise Busy("This creator is being recorded. Stop the recording first.")
    mine = [j for j in jobs.list_jobs() if j.get("creator") == cid]
    if any(_busy(j) for j in mine):
        raise Busy("One of this creator's videos is still being made. Wait for it to finish first.")
    for j in mine:
        if keep_videos:
            _unfile(jobs.get(j["id"]))
        else:
            jobs.delete(j["id"])
    with creators._lock:
        creators._mine().pop(cid, None)
    shutil.rmtree(creators.root(cid), ignore_errors=True)
    ctx.bump()
    return {"ok": True, "videos": len(mine), "kept": keep_videos}


def delete_account(uid: str) -> dict:
    u = auth.get_user(uid)
    if not u:
        return {"ok": False}
    if u.is_admin:
        raise Busy("Admin accounts can't be deleted.")
    with ctx.as_user(uid):
        mine = jobs.list_jobs()
        if any(_busy(j) for j in mine):
            raise Busy("A video is still being made. Wait for it to finish.")
        for j in mine:
            jobs.delete(j["id"])
    with db.engine.begin() as c:
        for t in reversed(db.meta.sorted_tables):
            if t.name != "users" and "user_id" in t.c:
                c.execute(t.delete().where(t.c.user_id == uid))
        c.execute(db.users.delete().where(db.users.c.id == uid))
    auth.forget(uid)
    creators._mem.pop(uid, None)
    usage.forget(uid)
    shutil.rmtree(config.user_dir(uid), ignore_errors=True)
    return {"ok": True}


def delete_user(*a, **k):
    return True
