"""Job pipeline: get video -> audio -> transcript -> AI picks -> rendered clips. One heavy task at a time."""
import collections
import json
import os
import math
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import ai, android_bridge, brain, config, creators, ctx, facecam, fetch_model, games, hashtags, load, media, music, pxlog, quality, render, roman, safe, templates, transcribe, usage

class _FairQueue:
    """Whose video is next. Each person has their own line and the lines take turns, so someone who adds ten
    videos does not make everyone else wait behind all ten. Small tasks (re-making one clip) go first."""

    def __init__(self):
        self.cv = threading.Condition()
        self.quick = collections.deque()
        self.lines = {}                       # user -> their waiting videos, oldest first
        self.turn = collections.deque()       # users with something waiting, in the order they will be served
        self.epoch = 0                        # goes up whenever the line moves
        self._pos = (0.0, {})
        self.running = 0                      # videos being worked on right now
        self.last_start = 0.0
        self.held = False                     # videos are waiting only because the machine is near full

    def _room(self) -> bool:
        """May one more video start? One always may. More only while the machine has room, and a few seconds
        after the last one started, so its weight is already showing in the measurements."""
        if self.running == 0:
            return True
        return self.running < config.JOB_WORKERS and time.time() - self.last_start > 6 and not load.busy()

    def done(self, jid=None):
        with self.cv:
            self.running = max(0, self.running - 1)
            self.cv.notify_all()

    def put(self, item, user=None):
        with self.cv:
            if user is None:
                self.quick.append(item)
            else:
                if user not in self.lines:
                    self.lines[user] = collections.deque()
                    self.turn.append(user)
                self.lines[user].append(item)
            self.epoch += 1
            self.cv.notify()

    def get(self, quick_only=False):
        with self.cv:
            while True:
                if self.quick:
                    self.epoch += 1
                    return self.quick.popleft()
                if not quick_only and self.turn:
                    if self._room():
                        break
                    if not self.held:
                        self.held = True
                        self.epoch += 1
                elif self.held:
                    self.held = False
                    self.epoch += 1
                self.cv.wait(1.0)             # looked at again every second: the line moves the moment there is room
            self.epoch += 1
            self.held = False
            self.running += 1
            self.last_start = time.time()
            user = self.turn.popleft()
            item = self.lines[user].popleft()
            if self.lines[user]:
                self.turn.append(user)
            else:
                del self.lines[user]
            return item

    def ahead(self) -> dict:
        """job id -> how many videos will start before it. Worked out at most once a second."""
        with self.cv:
            if time.time() - self._pos[0] < 1:
                return self._pos[1]
            out, lines, order, n = {}, {u: list(q) for u, q in self.lines.items()}, list(self.turn), 0
            depth = 0
            while order:
                nxt = []
                for u in order:
                    if depth < len(lines[u]):
                        out[lines[u][depth][1]] = n
                        n += 1
                        if depth + 1 < len(lines[u]):
                            nxt.append(u)
                order, depth = nxt, depth + 1
            self._pos = (time.time(), out)
            return out


_q = _FairQueue()
_live_q: "queue.Queue" = queue.Queue()   # live clips never wait behind a long video
_jobs: dict = {}
_by_user: dict = {}                       # user -> {job id: job}: listing one person's videos never scans everyone's
_lock = threading.RLock()
on_clip_ready: list = []   # callbacks (job, clip), run once when a clip first finishes
on_job_ready: list = []    # callbacks (job), run once when every clip of a video has finished

# Pause and end: the page asks, the worker stops at the next safe point. A file is never cut in half,
# and clips already made are kept.
_control: dict = {}        # job id -> "pause" or "stop"
_claimed: set = set()      # jobs a worker has picked up (a stale queue entry can then never run twice)
STOPPED_CLIP = "Stopped by you before this clip was made. Press Start to finish it."


class _Halt(Exception):
    """The owner paused or ended this video: stop at the next safe point and keep what is done."""

    def __init__(self, action: str):
        super().__init__(action)
        self.action = action


def _signal(jid, action):
    with _lock:
        _control[jid] = action


def control_of(jid):
    with _lock:
        return _control.get(jid)


def _checkpoint(job):
    """Stop here when the owner paused or ended this video. Only ever called between files and steps."""
    action = control_of(job["id"])
    if not action:                       # a job saved as paused or stopped never starts work again by itself
        status = job.get("status")
        action = "pause" if status == "paused" else "stop" if status == "stopped" else None
    if action:
        raise _Halt(action)


def _unfinished(clip) -> bool:
    return clip.get("status") in ("queued", "rendering")


def _mark_paused(job):
    """The worker reached a safe point after Pause: keep every finished clip and wait for Start."""
    with _lock:
        _control.pop(job["id"], None)
    for c in job.get("clips", []):
        if _unfinished(c):
            c.update(status="queued", error=None)   # made again when the video is started
    _set(job, status="paused", stage="Paused by you")


def _mark_stopped(job):
    """The worker reached a safe point after End: keep every finished clip, stop the rest."""
    with _lock:
        _control.pop(job["id"], None)
    for c in job.get("clips", []):
        if _unfinished(c):
            c.update(status="error", error=STOPPED_CLIP)
    _set(job, status="stopped", stage="Stopped by you", finished=time.time())


def pause(jid):
    """Pause a queued or running video. Work stops at the next safe point; finished clips stay."""
    job = get(jid)
    if not job:
        raise KeyError(jid)
    if job["status"] in ("paused", "stopped"):
        return job                                   # pressing Pause twice is not an error
    if job["status"] not in ("queued", "running"):
        raise ValueError("This video is not being worked on, so it cannot be paused.")
    _signal(jid, "pause")
    if job["status"] == "queued":
        _mark_paused(job)                            # it never started: nothing has to stop
    else:
        _set(job, stage="Pausing after this step")
    ctx.bump()
    return job


def resume(jid):
    """Start a paused or stopped video again from where it stopped. Finished clips are not made twice."""
    job = get(jid)
    if not job:
        raise KeyError(jid)
    if job["status"] == "running":
        raise ValueError("This video is still being worked on. Wait for it to pause, then start it.")
    if job["status"] not in ("paused", "stopped"):
        raise ValueError("This video is not paused or stopped.")
    with _lock:
        _control.pop(jid, None)
        for c in job.get("clips", []):
            if c.get("status") == "error" and str(c.get("error") or "").startswith("Stopped by you"):
                c.update(status="queued", error=None)
        nxt_step = "clips" if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])) else "video"
        job.update(status="queued", stage="Picking up where it stopped", step=nxt_step, error=None, resume=True)
        save(job)
        enqueue(job)
    ctx.bump()
    return job


def end(jid):
    """End a queued, running or paused video. Finished clips stay; the rest is not processed."""
    job = get(jid)
    if not job:
        raise KeyError(jid)
    if job["status"] in ("done", "stopped"):
        return job                                   # pressing End twice is not an error
    if job["status"] not in ("queued", "running", "paused"):
        raise ValueError("This video is not being worked on, so it cannot be ended.")
    _signal(jid, "stop")
    if job["status"] in ("queued", "paused"):
        _mark_stopped(job)                           # nothing is running: stop it now
    else:
        _set(job, stage="Stopping after this step")
    ctx.bump()
    return job

DEFAULTS = {"max_clips": 6, "min_len": 15, "max_len": 60, "style": "bounce", "layout": "blur", "quality": 720,
            "range_start": None, "range_end": None, "captions": True, "hook_text": "", "description_text": "",
            "lang": "auto",                                # lang: the language spoken
            "template": "", "cap_lang": "rom", "ask": "",  # ask: Tell AI. cap_lang: Hinglish default
            "auto_count": False, "auto_len": False,        # left to the AI: how many clips, and how long each is
            "min_score": 0,                                # only clips scoring this or higher are made; 0 leaves it to the AI
            "clip_speed": 1.0,                             # playback speed multiplier (0.5x to 2.0x)
            "music_mode": "off", "music_track": "", "music_volume": 0.16,   # optional background music
            "auto_upload": False, "upload_mode": "scheduling", "random_range": 3, "upload_scope": "all",
            "upload_visibility": None}   # None: use the creator's privacy
AUTO_LEN = (10, 90)      # Length on Auto: each clip as long as its moment, inside these


LIMITS = {"max_clips": (1, 50), "min_len": (5, 10800), "max_len": (10, 10800), "quality": (360, 2160), "min_score": (0, 100)}


def _scored(o: dict, found: list, model) -> list:
    """The moments that reach the score asked for. Without the AI and on 'Clip anyway' there is no floor."""
    low = 0 if o.get("force") or not model else int(o.get("min_score") or 0)
    return [c for c in found if c.get("score", 0) >= low]


# How a finished Short reaches YouTube / connected platforms:
#   scheduling - upload now as scheduled/private and publish at next slot
#   private    - upload as private and leave it there
#   unlisted   - upload now as unlisted (anyone with the link can watch)
#   public     - upload and publish immediately
#   random     - upload on a randomized schedule within random_range days (3 or 5)
UPLOAD_MODES = ("scheduling", "private", "unlisted", "public", "random")
# Which clips Auto Upload sends when the whole video is finished:
#   all - every clip, best - only the highest-scoring clip, top3 - the three best clips
UPLOAD_SCOPES = ("all", "best", "top3")
VISIBILITIES = ("public", "private", "unlisted")


def clean_options(options) -> dict:
    """Only known settings, each inside its allowed range. Raises ValueError on nonsense."""
    out = {}
    for k, v in (options if isinstance(options, dict) else {}).items():
        if k == "captions":
            if not isinstance(v, bool):
                raise ValueError("Captions must be on or off.")
            out[k] = v
            continue
        if k in ("auto_count", "auto_len"):      # left to the AI: how many clips, and how long each is
            out[k] = v is True
            continue
        if k in ("hook_text", "description_text"):     # kept even when empty: it clears the creator's own text for this video
            out[k] = creators.clean_hook(v) if k == "hook_text" else creators.clean_description(v)
            continue
        if k == "auto_upload":                          # the Auto Upload switch on the New video form
            if isinstance(v, str):
                v = v.strip().lower() in ("1", "true", "yes", "on")
            out[k] = bool(v)
            continue
        if k == "upload_mode":                          # scheduling, private, unlisted, public or random
            out[k] = v if v in UPLOAD_MODES else DEFAULTS["upload_mode"]
            continue
        if k == "random_range":                         # optional randomized upload window: 3 or 5 days
            if v in ("", None):
                continue
            try:
                rv = int(v)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("Random range must be 3 or 5.")
            if rv not in (3, 5):
                raise ValueError("Random range must be 3 or 5.")
            out[k] = rv
            continue
        if k == "upload_scope":                         # all clips, the best one, or the top three
            out[k] = v if v in UPLOAD_SCOPES else DEFAULTS["upload_scope"]
            continue
        if k == "upload_visibility":
            out[k] = v if v in VISIBILITIES else DEFAULTS["upload_visibility"]
            continue
        if k == "music_mode":                           # off, or one of the optional music ways
            mm = str(v or "off").strip().lower()
            out[k] = mm if mm in music.MUSIC_MODES else DEFAULTS["music_mode"]
            continue
        if k == "music_track":                          # the id of one of the owner's own or library tracks
            out[k] = str(v or "").strip()[:40]
            continue
        if k == "music_volume":                         # 5% to 40%: louder than that buries the speech
            try:
                out[k] = round(max(0.05, min(0.40, float(v))), 3)
            except (TypeError, ValueError):
                out[k] = DEFAULTS["music_volume"]
            continue
        if k not in DEFAULTS or v in ("", None):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            try:
                num = float(v)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("That setting isn't a number.")
            if not math.isfinite(num):
                raise ValueError("That setting isn't a number.")
            v = max(lo, min(hi, int(num)))
        elif k == "clip_speed":
            if isinstance(v, bool):
                raise ValueError("Clip speed must be a number.")
            try:
                num = float(v)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("Clip speed must be a number.")
            if not math.isfinite(num):
                raise ValueError("Clip speed must be a number.")
            v = round(max(0.5, min(2.0, num)), 2)
        elif k == "style":
            v = v if v in render.STYLES else DEFAULTS["style"]
        elif k == "layout":
            v = v if v in render.LAYOUTS else DEFAULTS["layout"]
        elif k == "lang":
            v = v if fetch_model.known(v) else DEFAULTS["lang"]
        elif k == "template":
            v = str(v)[:12]                      # checked when the video is created (templates.pick)
        elif k == "ask":                         # Tell AI: what to look for in this video, in their own words
            v = " ".join(str(v).split())[:300]
            if not v:
                continue
        elif k == "cap_lang":                    # the captions' language: "" is the language spoken
            v = v if v in brain.CAP_LANGS else ""
        else:                                    # range_start, range_end: seconds into the video
            try:
                v = float(v)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("That part of the video isn't valid.")
            if not math.isfinite(v) or v < 0:
                raise ValueError("That part of the video isn't valid.")
        out[k] = v
    if out.get("range_end") is not None and out["range_end"] <= out.get("range_start", 0):
        raise ValueError("The end of the chosen part must be after its start.")
    return out


def job_dir(jid) -> Path:
    return Path(_jobs[jid]["dir"])


HIDDEN = ("dir", "user", "source_path", "recover", "live_state")


STEP_VALUES = ("video", "words", "moments", "clips", "done")


def _job_step(job: dict) -> str:
    """Named progress step for the 4-step UI bar: video | words | moments | clips | done."""
    if job.get("status") == "done":
        return "done"
    if any(c.get("status") in ("queued", "rendering", "done") for c in job.get("clips") or []):
        return "clips"
    st = str(job.get("stage") or "").lower()
    if any(k in st for k in ("finishing", "rendering", "making clip", "clip ")):
        return "clips"
    if any(k in st for k in ("moment", "best moment", "looking closely")):
        return "moments"
    if any(k in st for k in ("transcript", "listening", "word", "heard")):
        return "words"
    if any(k in st for k in ("speech model", "getting the audio", "getting the video", "waiting", "queued")):
        return "video"
    prog = float(job.get("progress") or 0)
    if prog >= 0.80:
        return "clips"
    if prog >= 0.55:
        return "moments"
    if prog >= 0.20:
        return "words"
    return "video"


def public(job) -> dict:
    """What the browser may see: no server paths, no owner id."""
    out = {k: v for k, v in job.items() if k not in HIDDEN}
    raw_step = job.get("step")
    if job.get("status") == "done":
        out["step"] = "done"
    elif raw_step in STEP_VALUES:
        out["step"] = raw_step
    else:
        out["step"] = _job_step(job)
    out["thumb_url"] = f"/media/{job['id']}/thumb.jpg" if job.get("thumb") else (job.get("thumbUrl") or "")
    out["source"] = {k: v for k, v in job["source"].items() if k != "path"}
    out["clips"] = [{k: v for k, v in c.items() if k not in ("src", "fixed_words", "fixed_for", "heard", "trans_words", "trans_for", "layers")}
                    for c in job["clips"] if c.get("status") != "dropped"]
    for o in out["clips"]:
        c = next((x for x in job["clips"] if x["id"] == o["id"]), {})
        if c.get("layers"):
            o["layers"] = {"file": c["layers"].get("file"), "ok": layers_ready(job, c)}
    if job.get("kind") != "live" and job.get("status") == "done":
        out["kept"] = kept(job)
    ai = job.get("ai") or {}
    out["ai"] = {"tokens": ai.get("tokens", 0), "note": ai.get("note", ""), "used": bool(ai.get("model"))}   # never the model, never raw errors
    try:
        from . import posting
        c = creators.get(job.get("creator")) if ctx.uid_or_none() else None
        out["credit"] = posting.credit_line(c, job.get("uploader", "")) if c and hasattr(posting, "credit_line") else ""
    except Exception:  # noqa: BLE001
        out["credit"] = ""
    if job.get("status") == "queued":
        n = _q.ahead().get(job["id"])
        if n:
            out["stage"] = (f"High demand right now: {n} video{'s' if n != 1 else ''} ahead of yours" if _q.held else
                            f"Waiting in line: {n} video{'s' if n != 1 else ''} ahead of yours")
        elif n == 0 and _q.held:
            out["stage"] = "High demand right now: yours is next"
    return out


def save(job):
    ctx.bump(job.get("user"))
    with _lock:
        d = Path(job["dir"])
        for _ in range(5):
            try:
                text = json.dumps(job, indent=1)
                break
            except RuntimeError:  # changed mid-dump by another thread
                time.sleep(0.05)
        else:
            return
        tmp = d / "job.json.tmp"
        tmp.write_text(text, encoding="utf-8")
        _put_in_place(tmp, d / "job.json")


def _words_chunk_dir(d: Path) -> Path:
    return d / "words_chunks"


def _has_words(d: Path) -> bool:
    """True if a job has either a flushed words.json or incremental chunk checkpoints."""
    if (d / "words.json").is_file():
        return True
    cd = _words_chunk_dir(d)
    return cd.is_dir() and any(cd.glob("*.json"))


def _write_words_chunk(d: Path, bi: int, chunk_words: list):
    """Write one block's words atomically so long jobs never rewrite full words.json on every block."""
    cd = _words_chunk_dir(d)
    cd.mkdir(parents=True, exist_ok=True)
    target = cd / f"{bi:04d}.json"
    tmp = cd / f"{bi:04d}.json.tmp"
    tmp.write_text(json.dumps(chunk_words), encoding="utf-8")
    _put_in_place(tmp, target)


def _saved_chunk_count(d: Path) -> int:
    """Count contiguous saved chunk files starting from 0000.json (recovers kills before job['done_blocks'] save)."""
    cd = _words_chunk_dir(d)
    if not cd.is_dir():
        return 0
    idxs = set()
    for f in cd.glob("*.json"):
        try:
            if f.stat().st_size >= 2:
                idxs.add(int(f.stem))
        except (OSError, ValueError):
            continue
    count = 0
    while count in idxs:
        count += 1
    return count


def _load_words_chunk(d: Path, bi: int) -> list | None:
    """Load a single saved chunk file by block index, or None if missing/corrupt."""
    f = _words_chunk_dir(d) / f"{bi:04d}.json"
    if not f.is_file():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else None
    except (OSError, ValueError):
        return None


def _valid_audio_wav(wav: Path, expected_dur: float = 0.0) -> bool:
    """Validate an existing 16kHz mono 16-bit PCM WAV before reusing it on resume."""
    try:
        if not wav.is_file():
            return False
        size = wav.stat().st_size
        if size <= 44:
            return False
        data_offset, nframes = media._find_wav_data_offset(wav)
        if nframes <= 0 or size < data_offset + nframes * 2:
            return False
        if expected_dur > 0:
            dur = nframes / 16000.0
            min_ok = min(expected_dur * 0.90, max(0.0, expected_dur - 15.0))
            if dur < min_ok:
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


def _load_words_checkpoint(d: Path, max_blocks: int | None = None) -> list:
    """Load words from incremental chunk files (preferred) or legacy words.json."""
    cd = _words_chunk_dir(d)
    if cd.is_dir():
        files = sorted(cd.glob("*.json"))
        if files:
            out: list = []
            for f in files:
                try:
                    idx = int(f.stem)
                except ValueError:
                    continue
                if max_blocks is not None and idx >= max_blocks:
                    continue
                try:
                    part = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(part, list):
                    out.extend(part)
            if out or max_blocks == 0:
                return out
    wf = d / "words.json"
    if wf.is_file():
        try:
            data = json.loads(wf.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []
    return []


def _flush_words(d: Path, words: list):
    """Write merged words.json atomically once and remove temporary chunk checkpoints."""
    _write_words_atomic(d, words)
    shutil.rmtree(_words_chunk_dir(d), ignore_errors=True)


def _write_words_atomic(d: Path, words: list):
    """Write words.json atomically (temp file + os.replace) so mid-crash kills never corrupt checkpoints."""
    target = d / "words.json"
    tmp = d / "words.json.tmp"
    tmp.write_text(json.dumps(words), encoding="utf-8")
    _put_in_place(tmp, target)


def _words_for_clip(words: list, clip: dict, before: float = 150.0, after: float = 22.0) -> list:
    """Return only the time-window slice of words a clip render needs instead of copying the whole transcript."""
    lo = float(clip.get("start") or 0.0) - before
    hi = float(clip.get("end") or 0.0) + after
    return [w for w in words if isinstance(w, dict) and lo <= _f(w.get("s")) <= hi]


def _put_in_place(tmp: Path, target: Path):
    """Move the freshly written job.json over the old one.

    Windows refuses this ("Access is denied") for a moment whenever anything else has the old file open: a virus
    scanner, the search indexer, or another part of PeakCut reading it. A download saves many times a second, so it
    happens, and it used to stop the whole video. So it is tried again a few times, and if the file is still busy
    it is written in place; as a last resort this save is skipped, because the next one carries the same news."""
    for i in range(8):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            time.sleep(0.05 * (i + 1))
    try:
        target.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


class Cancelled(Exception):
    """The owner cancelled this video: its work stops at the next step."""


_last_notif = [0.0]


def _set(job, **kw):
    if job.get("cancel_asked") and "status" not in kw and not kw.get("_final"):
        raise Cancelled()
    kw.pop("_final", None)
    if "step" not in kw:
        if kw.get("status") == "done":
            kw["step"] = "done"
        elif "stage" in kw:
            st_l = str(kw["stage"] or "").lower()
            if any(k in st_l for k in ("speech model", "getting the audio", "getting the video", "waiting")):
                kw["step"] = "video"
            elif any(k in st_l for k in ("writing the transcript", "reading the transcript")):
                kw["step"] = "words"
            elif any(k in st_l for k in ("finding the best moments", "looking closely for the best moments")):
                kw["step"] = "moments"
            elif any(k in st_l for k in ("finishing the clips", "rendering", "making clip")):
                kw["step"] = "clips"
    with _lock:
        job.update(kw)
    save(job)
    if android_bridge.is_android() and ("stage" in kw or "progress" in kw):
        now = time.time()
        if now - _last_notif[0] >= 2.5 or "stage" in kw:
            _last_notif[0] = now
            pct = f" ({int(float(job.get('progress') or 0) * 100)}%)" if job.get("progress") else ""
            st = str(job.get("stage") or "Working")
            try:
                android_bridge.update_notification(f"{st}{pct}")
            except Exception:  # noqa: BLE001
                pass


CANCELLED = "Cancelled by you."


def cancel(job) -> dict:
    """Stop a video that is waiting or being made. Clips already finished are kept; the rest are dropped."""
    if job.get("kind") == "live" or job.get("status") not in ("queued", "running"):
        raise ValueError("Only a video that is still being made can be cancelled.")
    job["cancel_asked"] = True
    for c in job["clips"]:
        if c.get("status") in ("queued", "rendering"):
            c.update(status="dropped", error=None)        # not made: gone, not shown as a failed clip
    _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
    return job


def _remap(path, folder: Path):
    """Paths saved before data moved into per-user folders (or on another machine): find the file by name."""
    if path and not Path(path).exists():
        cand = folder / Path(str(path).replace("\\", "/")).name
        if cand.exists():
            return str(cand)
    return path


def _load_file(f: Path, uid: str):
    try:
        job = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    for c in job.get("clips") or []:          # cancelled before this fix: those unfinished clips were left as errors
        if c.get("status") == "error" and c.get("error") == "Cancelled.":
            c.update(status="dropped", error=None)
    job.update(dir=str(f.parent), user=uid)
    job.setdefault("kind", "video")
    job.setdefault("creator", None)
    job.setdefault("options", {}).setdefault("captions", True)
    is_ext = bool((job.get("source") or {}).get("external"))
    if job.get("source_path") and not is_ext:
        job["source_path"] = _remap(job["source_path"], f.parent)
    if job.get("source", {}).get("path") and not is_ext:
        job["source"]["path"] = _remap(job["source"]["path"], f.parent)
    if job.get("status") in ("queued", "running") and job.get("kind") != "live":
        # Picked up again as soon as the server is back (jobs.start), from the last finished part of the transcript.
        job.update(status="queued", stage="Picking up where it stopped", error=None, resume=True)
    if job.get("status") == "live":
        from . import capture
        if capture.running(job["id"]):
            job["attach"] = True          # the recorder kept recording through the update: live.start picks it up
        else:
            job.update(status="done", stage="Recording paused by a server update", was_live=True, finished=time.time())
    buffered = job.get("kind") == "live" and any((f.parent / "buffer").glob("*.ts"))
    for c in job.get("clips", []):
        c.setdefault("captions", job["options"]["captions"])
        if c.get("src"):
            c["src"] = _remap(c["src"], f.parent / "clips")
        if c.get("status") in ("rendering", "queued"):
            if job.get("attach"):
                c["status"] = "queued"  # the recording is still going: live.attach finishes these
            elif buffered and not c.get("src"):
                c["status"] = "queued"  # the stream is still on disk: live.recover() finishes these
                job["recover"] = True
            elif job.get("resume"):
                c["status"] = "queued"  # the video is being picked up again: this clip is made then
            elif job.get("kind") != "live" and _has_words(f.parent):
                c["status"] = "queued"  # a single clip being re-made: jobs.start() makes it again
                job.setdefault("remake", []).append(c["id"])
            else:
                c.update(status="error", error="Interrupted by a restart. Open it and press Save and re-make.")
    _jobs[job["id"]] = job
    _by_user.setdefault(uid, {})[job["id"]] = job


def load_user(uid: str):
    d = config.USERS_DIR / uid
    for f in list((d / "jobs").glob("*/job.json")) + list((d / "creators").glob("*/*/*/job.json")):
        _load_file(f, uid)


def load_all():
    for d in config.USERS_DIR.iterdir():
        if d.is_dir():
            load_user(d.name)


def all_jobs() -> list:
    """Every user's jobs. Only for background work; never send this to a browser."""
    with _lock:
        return list(_jobs.values())


def list_jobs():
    u = ctx.uid()
    with _lock:
        return sorted((dict(j) for j in _by_user.get(u, {}).values()), key=lambda j: -j["created"])


def get(jid):
    """The job, only if it belongs to whoever this code is running for."""
    job = _jobs.get(jid)
    if not job:
        try:
            u = ctx.uid()
            f = config.USERS_DIR / u / "jobs" / jid / "job.json"
            if f.exists():
                _load_file(f, u)
                job = _jobs.get(jid)
        except Exception:  # noqa: BLE001
            pass
    return job if job and job["user"] == ctx.uid() else None


def busy_count() -> int:
    u = ctx.uid()
    return sum(1 for j in list(_by_user.get(u, {}).values()) if j["kind"] == "video" and j["status"] in ("queued", "running"))


def waiting_total() -> int:
    return sum(1 for j in list(_jobs.values()) if j["kind"] == "video" and j["status"] == "queued")


def queue_epoch() -> int:
    return _q.epoch


def running_now() -> int:
    return _q.running


def _resolve_cap_lang(tl: str, spoken: str) -> str:
    """Auto caption rule: keep English audio in English instead of translating into Hinglish."""
    lang = (spoken or "").split("-")[0].strip().lower()
    if tl == "rom" and lang == "en":
        return "en"
    return tl


def _user_video_defaults() -> dict:
    """Saved Settings -> Video & Downloads defaults for Make Clips fallbacks."""
    from . import accounts
    s = accounts.settings()
    return {
        "quality": s.get("video_quality", DEFAULTS["quality"]),
        "lang": s.get("default_lang", DEFAULTS["lang"]),
        "clip_speed": s.get("default_clip_speed", DEFAULTS["clip_speed"]),
        "captions": s.get("default_captions", DEFAULTS["captions"]),
        "cap_lang": s.get("default_cap_lang", DEFAULTS["cap_lang"]),
        "hook_text": creators.clean_hook(s.get("default_hook_text")) if s.get("default_hook_enabled") else "",
        "description_text": creators.clean_description(s.get("default_desc_text")) if s.get("default_desc_enabled") else "",
    }


def create(source: dict, options: dict, enqueue=True, creator=None, kind="video") -> dict:
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    c = creators.get(creator) if creator else None
    asked = creators.campaign(c, (options or {}).get("campaign"))      # a video without a streamer can have one too
    camp = ((options or {}).get("campaign") if asked and asked.get("ready", True) else (c or {}).get("campaign_use", "")) or ""
    user_defaults = _user_video_defaults()
    if c:
        d = creators.root(c["id"]) / ("live" if kind == "live" else "videos") / jid
        s = creators.settings_for(c, camp)          # a campaign's own result rules win over the creator's
        base = {**DEFAULTS, **user_defaults,
                **{k: s[k] for k in ("max_clips", "min_len", "max_len", "style", "layout", "captions", "lang") if k in s},
                "hook_text": creators.clean_hook(s.get("hook_text")) or user_defaults["hook_text"],
                "description_text": creators.clean_description(s.get("description_text")) or user_defaults["description_text"]}
        if s.get("focus"):
            base["focus"] = s["focus"]
    else:
        d, base, creator = config.user_dir(ctx.uid()) / "jobs" / jid, {**DEFAULTS, **user_defaults}, None
        if camp and asked:                          # no streamer: the campaign's own result rules
            base.update({k: asked["rules"][k] for k in ("max_clips", "min_len", "max_len", "style", "layout") if k in asked["rules"]})
            if asked["rules"].get("focus"):
                base["focus"] = asked["rules"]["focus"]
    d.mkdir(parents=True)
    if c and c.get("cap_lang"):                     # the streamer's caption language, unless the video picks its own
        base.update(cap_lang=c.get("cap_lang"))
    picked = clean_options(options)
    opts = {**base, **picked}
    # the look of its clips: the template picked for this video, else the streamer's, else the account's default
    auto = opts.get("template") == templates.AUTO_ID
    opts["template"], opts["look"] = templates.pick(None if auto else opts.get("template"), c)
    if auto:
        opts.update(template=templates.AUTO_ID, auto_style=True, auto_q="quality" not in picked)
        if not picked.get("music_track") and (not opts.get("music_mode") or opts.get("music_mode") == "off"):
            try:
                if music.list_tracks():
                    opts["music_mode"] = "auto"
            except Exception:  # noqa: BLE001
                pass
    if picked.get("layout") and not picked.get("template"):    # a layout chosen for this video (e.g. gameplay) wins
        opts["look"] = {**opts["look"], "layout": picked["layout"]}
    opts["layout"] = opts["look"]["layout"]
    if "quality" not in picked and opts.get("quality") is None:
        need_q = render.needed_height(opts["look"], (c or {}).get("cam"))
        opts["quality"] = min(720, need_q) if android_bridge.is_android() else need_q
    if opts.get("auto_len"):
        opts["min_len"], opts["max_len"] = AUTO_LEN
    if opts["min_len"] >= opts["max_len"]:
        opts["min_len"] = max(5, opts["max_len"] - 5)
    job = {"id": jid, "user": ctx.uid(), "kind": kind, "creator": creator, "dir": str(d), "created": time.time(), "source": source,
           "options": opts, "status": "queued", "stage": "Waiting", "step": "video", "progress": 0.0,
           "title": source.get("name", ""), "uploader": "", "duration": 0, "clips": [], "error": None, "ai": {},
           # the campaign this video or recording is clipped for: the creator's campaign in use, unless one is named
           "campaign": camp}
    with _lock:
        _jobs[jid] = job
        _by_user.setdefault(job["user"], {})[jid] = job
    save(job)
    if enqueue:
        _q.put(("job", jid, None), user=job["user"])
    return job


def enqueue(job):
    save(job)
    _q.put(("job", job["id"], None), user=job["user"])


def retry_job(job):
    """Re-queue an existing video job in sequence, clearing any previous error."""
    with _lock:
        _control.pop(job["id"], None)
        job["status"] = "queued"
        job["stage"] = "Picking up where it stopped"
        job["step"] = "clips" if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])) else "video"
        job["error"] = None
        job["resume"] = True
        save(job)
        enqueue(job)
    ctx.bump()


def submit(fn):
    """Run any heavy task (a render, a cleanup) on the single worker, in order."""
    _q.put(("fn", ctx.bind(fn), None))


def submit_live(fn):
    """Live-stream renders and cleanups: their own workers (config.LIVE_RENDER_WORKERS), so a long video can never
    hold them up."""
    _live_q.put(ctx.bind(fn))


def _live_worker():
    while True:
        fn = _live_q.get()
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def delete(jid):
    with _lock:
        _control.pop(jid, None)
        job = _jobs.pop(jid, None)
        if job:
            _by_user.get(job["user"], {}).pop(jid, None)
    if job:
        ctx.bump(job["user"])
        shutil.rmtree(job["dir"], ignore_errors=True)
        # Clean up any app-staged fallback video in cacheDir/picked_videos/, never user gallery/external files.
        try:
            cache_env = os.environ.get("PEAKCUT_CACHE_DIR", "").strip()
            src_path = str((job.get("source") or {}).get("path") or "").strip()
            if cache_env and src_path:
                staged_root = (Path(cache_env) / "picked_videos").resolve()
                sp = Path(src_path).resolve()
                if str(sp).startswith(str(staged_root) + os.sep) and sp.is_file():
                    sp.unlink(missing_ok=True)
        except OSError:
            pass
    return bool(job)


# ---------------------------------------------------------------- tidy up finished work
CLEANUP_STATUSES = ("done", "error", "stopped")


def _finished_at(job) -> float:
    """When a video stopped working, for jobs saved before `finished` was recorded too."""
    when = job.get("finished")
    if isinstance(when, (int, float)) and when > 0:
        return float(when)
    made = [float(c.get("done_at") or c.get("made_at") or 0) for c in job.get("clips") or []]
    made = [t for t in made if t > 0]
    if made:
        return max(made)
    return float(job.get("created") or 0) + float(job.get("took") or 0)


def _remove_clip_files(job, clip):
    """Delete the files of one clip, and nothing else in the video's folder."""
    from . import clipstudio
    folder = Path(job["dir"]) / "clips"
    names = {f"{clip.get('id')}.{ext}" for ext in ("mp4", "jpg", "ass", "json")}
    for key in ("file", "cover"):
        if clip.get(key):
            names.add(str(clip[key]))
    names.update(clipstudio.files_of(clip))
    for name in names:
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            pass


def cleanup_old(days=None, now=None) -> dict:
    """Remove finished videos and clips older than `days` days (7 by default).

    A finished video takes its whole folder with it. A finished clip inside a video that is still listed is
    removed on its own. Nothing is removed while a post for it is still waiting, scheduled, uploading, or
    already published: those belong to YouTube/Instagram now, and their record stays in Uploads. Live
    recordings and work that is still running are never touched. Returns a small report for the tests and
    the dashboard.
    """
    from . import posting
    keep = config.KEEP_DAYS if days is None else max(0, int(days))
    cutoff = (time.time() if now is None else float(now)) - keep * 86400
    report = {"days": keep, "cutoff": cutoff, "jobs": 0, "clips": 0, "kept_for_posts": 0}
    if keep <= 0:
        return report
    for job in list(all_jobs()):
        if job.get("status") in ("queued", "running", "live", "paused"):
            continue
        if job.get("status") in CLEANUP_STATUSES and _finished_at(job) <= cutoff:
            if posting.open_for_job(job["id"]):
                report["kept_for_posts"] += 1
                continue
            if delete(job["id"]):
                report["jobs"] += 1
            continue
        kept, changed = [], False
        for clip in job.get("clips") or []:
            when = float(clip.get("done_at") or clip.get("made_at") or 0)
            old = clip.get("status") == "done" and when > 0 and when <= cutoff
            if old and not posting.clip_has_post(job["id"], clip.get("id") or ""):
                _remove_clip_files(job, clip)
                report["clips"] += 1
                changed = True
            else:
                kept.append(clip)
        if changed:
            job["clips"] = kept
            save(job)
    if report["jobs"] or report["clips"]:
        print(f"  Tidy up: removed {report['jobs']} finished video(s) and {report['clips']} old clip(s) "
              f"older than {keep} day(s).", flush=True)
    return report


_cleanup_thread = None


def _cleanup_loop():
    while True:
        try:
            cleanup_old()
        except Exception:  # noqa: BLE001 - the tidy up must never stop the server
            traceback.print_exc()
        time.sleep(max(3600, config.CLEANUP_HOURS * 3600))


def start_cleanup():
    """Look for old finished work now, then every few hours, in the background."""
    global _cleanup_thread
    with _lock:
        if _cleanup_thread and _cleanup_thread.is_alive():
            return
        _cleanup_thread = threading.Thread(target=_cleanup_loop, name="peakcut-cleanup", daemon=True)
    _cleanup_thread.start()


def _tags(v) -> list:
    raw = v if isinstance(v, list) else str(v or "").replace(",", " ").split()
    out = []
    for t in raw:
        t = re.sub(r"[^\w]", "", str(t).lstrip("#"))[:40]
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out[:30]


def update_text(jid, cid, changes: dict):
    """The post text only (title, description, hashtags): saved straight away, the video is not made again."""
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    for k, n in (("title", 100), ("description", 2000)):
        if k in changes:
            clip[k] = str(changes[k] or "")[:n]
    if "hashtags" in changes:
        clip["hashtags"] = _tags(changes["hashtags"])
    if "draft" in changes:
        d = changes["draft"] if isinstance(changes["draft"], dict) else {}
        keep = {}
        for k in ("hook", "style", "layout", "template"):
            if k in d:
                keep[k] = str(d[k])[:60 if k == "hook" else 20]
        for k in ("start", "end"):
            if k in d:
                try:
                    v = round(float(d[k]), 2)
                    if math.isfinite(v) and v >= 0:
                        keep[k] = v
                except (TypeError, ValueError):
                    pass
        if keep:
            clip["draft"] = keep
        else:
            clip.pop("draft", None)
    save(job)
    f = Path(job["dir"]) / "clips" / f"{cid}.json"
    if f.parent.is_dir():
        f.write_text(json.dumps({k: clip.get(k) for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}, indent=1), encoding="utf-8")
    return clip


def copy_clip(jid, cid, changes: dict):
    """A new clip from this one, with the changes: the original and where it was posted stay as they are."""
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    n = 2
    while any(c["id"] == f"{cid}-{n}" for c in job["clips"]):
        n += 1
    new = {k: v for k, v in clip.items() if k not in ("posts", "file", "cover", "made_at")}
    new.update(id=f"{cid}-{n}", status="queued", error=None, asked=True)   # its version carries on: no second listen, no auto-post
    job["clips"].insert(job["clips"].index(clip) + 1, new)
    save(job)
    try:
        request_render(jid, new["id"], changes)
    except Exception:
        job["clips"].remove(new)
        save(job)
        raise
    return new["id"]


def restyle():
    """A style was changed, deleted or made the default: videos and recordings still being worked on make their
    clips that haven't been made yet with it as it is now (the clip's own template, else the streamer's or the
    default). Clips already made keep their look."""
    for j in list_jobs():
        if j.get("status") not in ("queued", "running", "live"):
            continue
        job = _jobs.get(j["id"])
        if not job:
            continue
        o = job.get("options") or {}
        c = creators.get(job["creator"]) if job.get("creator") else None
        changed = False
        if o.get("look"):
            tid, look = templates.pick(o.get("template") if templates.get(o.get("template")) else None, c)
            if look != o["look"]:
                o.update(template=tid, look=look, layout=look["layout"])
                changed = True
        for clip in job.get("clips") or []:
            if clip.get("status") != "queued" or not clip.get("look"):
                continue
            tid, look = templates.pick(clip.get("template") if templates.get(clip.get("template")) else None, c)
            if look != clip["look"]:
                clip.update(template=tid, look=look, layout=look["layout"])
                changed = True
        if changed:
            save(job)


def request_render(jid, cid, changes: dict):
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    new = dict(clip)
    if "captions" in changes:
        new.update(clean_options({"captions": changes["captions"]}))
    for k in ("start", "end"):
        if k in changes:
            try:
                new[k] = round(float(changes[k]), 2)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("Those times aren't valid.")
    if "src_offset" in clip:  # live clip: can only move inside the saved piece of stream
        new["start"] = max(new["start"], clip["src_offset"])
        new["end"] = min(new["end"], clip["src_end"])
    if not (math.isfinite(new["start"]) and math.isfinite(new["end"])) or new["start"] < 0:
        raise ValueError("Those times aren't valid.")
    if "src_offset" in clip and new["end"] - new["start"] < 3 and "start" not in changes and "end" not in changes:
        raise ValueError("This moment was not in the saved part of the stream, so it can't be made again.")
    if not 3 <= new["end"] - new["start"] <= 10800:
        raise ValueError("A clip can be 3 seconds to 3 hours long.")
    for k in ("hook", "title", "description", "style", "layout"):
        if k in changes:
            new[k] = str(changes[k])[:{"hook": 80, "title": 100, "description": 2000}.get(k, 20)]
    if "music_mode" in changes:
        mm = str(changes["music_mode"] or "off").strip().lower()
        new["music_mode"] = mm if mm in music.MUSIC_MODES else DEFAULTS["music_mode"]
    if "music_track" in changes:
        new["music_track"] = str(changes["music_track"] or "").strip()[:40]
    if "music_volume" in changes:
        try:
            new["music_volume"] = round(max(0.05, min(0.40, float(changes["music_volume"]))), 3)
        except (TypeError, ValueError):
            pass
    if isinstance(changes.get("look"), dict):
        look = templates.clean_look(changes["look"])
        new.update(look=look, layout=look["layout"])
    elif changes.get("template"):                      # made again with another template
        t = templates.get(str(changes["template"])[:12])
        if not t:
            raise ValueError("That style isn't there any more. Pick another one.")
        new.update(template=t["id"], look=templates.clean_look(t["look"]), layout=t["look"]["layout"])
    elif "style" in changes or "layout" in changes:  # the old caption style and layout choices
        new.pop("look", None)
        new["template"] = ""
    if "hashtags" in changes:
        new["hashtags"] = _tags(changes["hashtags"])
    if new.get("style") not in render.STYLES:
        new["style"] = DEFAULTS["style"]
    if new.get("layout") not in render.LAYOUTS:
        new["layout"] = DEFAULTS["layout"]
    new.pop("draft", None)
    old_start, old_end = clip["start"], clip["end"]
    clip.update(new, status="queued")
    clip.pop("draft", None)
    if clip.get("studio") and (old_start != clip["start"] or old_end != clip["end"]):
        from . import clipstudio
        clip["studio"] = clipstudio.shift(clip, clip["start"] - old_start, clip["end"] - clip["start"])
    st = clip.get("studio") or {}
    if "hook" in changes and st.get("over"):
        st["hook"] = {**(st.get("hook") or {}), "text": clip.get("hook") or ""}
    job["step"] = "clips"
    save(job)
    _q.put(("clip", jid, cid))


def clean_hashtags(v) -> list:
    """Hashtags typed by a person ("#funny gaming") or sent by the page as a list: plain words, at most 8."""
    if isinstance(v, str):
        v = v.split()
    if not isinstance(v, list):
        raise ValueError("Hashtags must be words separated by spaces.")
    tags = [re.sub(r"\W", "", str(h))[:30] for h in v[:50] if isinstance(h, (str, int))]
    return [t for t in tags if t][:8]


def save_post_text(job, clip, changes: dict):
    """Change a clip's title, description and hashtags without making the clip again. Posting reads them
    from the clip when it uploads, so the next post (or one still waiting in the queue) uses the new text."""
    text = {k: str(changes[k] or "")[:{"title": 100, "description": 2000}[k]] for k in ("title", "description") if k in changes}
    if "hashtags" in changes:
        text["hashtags"] = clean_hashtags(changes["hashtags"])
    if clip.get("hashtags_in_description") and not clip.get("fixed_description") and text:
        # This clip's description ends with its hashtags, and posting does not add them again. So the
        # description is put back together from the Hashtags box: the words, then one line of tags.
        desc = hashtags._TAG_IN_TEXT.sub("", text.get("description", clip.get("description") or "")).strip()
        line = " ".join("#" + t for t in text.get("hashtags", clip.get("hashtags") or []))
        text["description"] = ((desc + "\n\n" + line).strip() if desc else line)[:2000]
    with _lock:
        clip.update(text)
    save(job)
    side = Path(job["dir"]) / "clips" / f"{clip['id']}.json"   # the copy that sits next to the video file
    try:
        if side.is_file():
            side.write_text(json.dumps({**json.loads(side.read_text(encoding="utf-8")), **text}, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass


def spoken_in(job, clip) -> str:
    """What is said during a clip, from the video's transcript."""
    try:
        words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return " ".join(str(w.get("w", "")) for w in words
                    if isinstance(w, dict) and clip["start"] - 0.5 <= _f(w.get("s")) <= clip["end"] + 0.5)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return -1.0


# Seconds of sound the AI hears before and after a decided clip, to find where it really starts and ends. More after:
# what a moment builds up to (the lift, the reveal, the punchline) often comes just after where it was first cut.
HEAR_BEFORE, HEAR_AFTER = 8, 20


def _clip_sound(src: Path, a: float, b: float) -> tuple:
    """This stretch of a file's sound: small and compressed for the AI, and as 16 kHz samples to find quiet moments."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="pc-listen-") as tmp:
        wav, small = Path(tmp) / "a.wav", Path(tmp) / "a.ogg"
        media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, a):.2f}", "-t", f"{b - a:.2f}", "-i", str(src), "-vn",
                   "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
        pcm = media.load_audio(wav)
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(small)])
            return (small.read_bytes(), "audio/ogg"), pcm
        except Exception:  # noqa: BLE001 - no Opus in this ffmpeg: the plain sound, larger but the same to the AI
            return (wav.read_bytes(), "audio/wav"), pcm


def shows(job, clip) -> tuple:
    """(captions, heading): what this clip's style draws on it. Only these are asked of the AI, so a style without
    captions or without a heading costs nothing for them."""
    look = clip.get("look") if isinstance(clip.get("look"), dict) else (job.get("options") or {}).get("look")
    if not isinstance(look, dict):
        return True, True
    return (look.get("cap") or {}).get("show", True) is not False, (look.get("hook") or {}).get("show", True) is not False


def _listen(job, clip, src: Path, off: float, words: list):
    """A decided clip, heard by the AI once: it moves the start and end onto sentence boundaries and writes the
    captions from the sound. Sets clip["heard"] (its words on the video's clock) and the new start and end."""
    lo = clip.get("src_offset", 0.0) if clip.get("src") else 0.0
    hi = clip.get("src_end") or job.get("duration") or clip["end"]
    a, b = max(lo, clip["start"] - HEAR_BEFORE), min(hi, clip["end"] + HEAR_AFTER)
    if b - a < 3 or b - a > 240:
        return
    sound, pcm = _clip_sound(src, a - off, b - off)
    o = job.get("options") or {}
    caps, head = shows(job, clip)
    caps = caps and clip.get("captions", True)      # captions turned off for this clip: no words asked for
    # The words' timing comes from the local model run on this very sound, so it matches the video exactly: the
    # recording's transcript can sit seconds away from the video when its clocks have slipped.
    try:
        local = transcribe.transcribe(pcm, lang=_speech(job))
    except Exception:  # noqa: BLE001 - the transcript the clip was found with
        local = [dict(w, s=w["s"] - a, e=w["e"] - a) for w in words if a <= w["s"] <= b]
    got = brain.listen(sound, pcm, b - a, clip["start"] - a, clip["end"] - a, int(o.get("min_len", 15)), int(o.get("max_len", 60)),
                       local, near=bool(clip.get("asked")), title=job.get("title") or "", why=clip.get("reason") or "",
                       hook=clip.get("hook") or "", retime=(lambda lang: brain.word_times(sound, lang)) if caps else None,
                       spoken=job.get("lang") or "", heading=head)
    if caps:
        try:                             # the last pass: misheard words fixed from what is being talked about
            talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
            got["words"] = brain.fix_heard(got["words"], talk, job.get("title") or "")
        except Exception:  # noqa: BLE001 - the words as heard
            pass
    if got.get("hook") and head and not o.get("hook_text"):   # a heading written for the final cut (never over the person's own)
        clip.update(hook=got["hook"], first_hook=clip.get("hook") or "")
    clip.update(start=round(a + got["start"], 2), end=round(a + got["end"], 2),
                heard={"a": round(a + got["start"], 2), "b": round(a + got["end"], 2), "lang": got["lang"],
                       "words": [dict(w, s=round(w["s"] + a, 2), e=round(w["e"] + a, 2)) for w in got["words"]],
                **({} if caps else {"raw": True})})     # not proofread: done if the captions are turned on later


def can_listen() -> bool:
    """May a decided clip be heard by the AI (studio/brain.listen)? That sends the clip's sound, which only Gemini
    takes, so with any other provider the clip is made with the local speech-to-text words, as they are."""
    try:
        return config.LISTEN and ai.ready() and ai.provider() == "gemini"
    except Exception:  # noqa: BLE001
        return False


def _speech(job) -> str:
    """The language spoken in a video, for the local speech-to-text model: what YouTube says was spoken when its model
    is here, else the language chosen for the video (English unless another was chosen)."""
    said = str(job.get("lang") or "").lower().split("-")[0]
    if fetch_model.known(said) and (said == fetch_model.DEFAULT or fetch_model.ready(said)):
        return said
    lang = str((job.get("options") or {}).get("lang") or "").lower()
    return lang if fetch_model.known(lang) else fetch_model.DEFAULT


def _cam_box(job, who, src):
    """Where the streamer's cam is in this video: the streamer's own (found once, or set by hand), else found in this
    video and kept on it (and on the streamer). None when there's no separate cam to cut out."""
    from . import facecam
    if who and who.get("cam"):
        return who["cam"]
    if "cam_src" in job:
        return job["cam_src"]
    try:
        box = facecam.find([src], 12)
    except Exception:  # noqa: BLE001 - no cam: the clip is made with the style's other parts
        box = None
    job["cam_src"] = box
    if who and box:
        creators.update(who["id"], {"cam": box, "cam_auto": True})
        creators.log(who["id"], "Found the streamer's camera in the stream")
    save(job)
    return box


def sources_of(creator_id, limit=8) -> list:
    """Files of this streamer's newest videos and recordings, to look for their cam in."""
    out = []
    for j in list_jobs():
        if j.get("creator") != creator_id:
            continue
        cands = [j.get("source_path")] + [c.get("src") for c in reversed(j.get("clips") or [])]
        buf = Path(j["dir"]) / "buffer"
        if buf.is_dir():
            cands += [str(p) for p in sorted(buf.glob("*.ts"))[-limit:]]
        out += [p for p in cands if p and Path(p).is_file() and p not in out]
        if len(out) >= limit:
            break
    return out[:limit]


TRIM_ROOM = float(config.env("PEAKCUT_TRIM_ROOM", "0" if android_bridge.is_android() else "10"))


def clip_path(jid: str, file_name: str):
    job = _jobs.get(jid)
    if not job or not file_name:
        return None
    p = Path(job["dir"]) / "clips" / Path(str(file_name)).name
    return p if p.is_file() else None


def _clip_speed(job) -> float:
    raw = (job.get("options") or {}).get("clip_speed", DEFAULTS["clip_speed"])
    try:
        spd = float(DEFAULTS["clip_speed"] if raw in (None, "") else raw)
    except (OverflowError, TypeError, ValueError):
        return DEFAULTS["clip_speed"]
    if not math.isfinite(spd):
        return DEFAULTS["clip_speed"]
    return round(max(0.5, min(2.0, spd)), 2)


def _has_audio_stream(clip_path: Path, info: dict | None = None) -> bool:
    if isinstance(info, dict):
        if "has_audio" in info:
            return bool(info["has_audio"])
        streams = info.get("streams")
        if isinstance(streams, list):
            return any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)
    if android_bridge.is_android():
        try:
            rc, _ = android_bridge.run_ffmpeg(
                ["ffmpeg", "-v", "error", "-i", str(clip_path), "-map", "0:a:0", "-t", "0.01", "-f", "null", "-"]
            )
            return rc == 0
        except Exception:
            return False
    try:
        probe_out = media.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", str(clip_path)],
            timeout=30,
        )
        return bool(probe_out.strip())
    except Exception:
        return False


def _apply_clip_speed(clip_path: Path, out: dict, spd: float) -> dict:
    """Apply FFmpeg video/audio speed adjustment atomically in-place to clip_path."""
    spd = round(max(0.5, min(2.0, float(spd))), 2)
    if abs(spd - 1.0) < 0.01:
        return out
    info = {}
    try:
        info = media.probe(clip_path) or {}
    except Exception:
        info = {}
    has_audio = _has_audio_stream(clip_path, info)
    tmp_path = clip_path.with_name(f"{clip_path.stem}.speed.mp4")
    base = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(clip_path),
        "-vf", f"setpts=PTS/{spd:.4f}",
    ]
    if has_audio:
        base += ["-af", f"atempo={spd:.4f}", "-c:a", "aac", "-b:a", "128k"]
    else:
        base += ["-an"]
    base += ["-movflags", "+faststart", "-pix_fmt"]

    encoders = []
    if android_bridge.is_android() and android_bridge.mediacodec_ok():
        encoders.append(("mediacodec", ["yuv420p", "-c:v", "h264_mediacodec", "-b:v", "2800k"]))
    encoders.append(("x264", ["yuv420p", "-c:v", "libx264", "-crf", "23", "-preset", "veryfast"]))

    err, ok, mc_failed = None, False, False
    try:
        for label, enc in encoders:
            tmp_path.unlink(missing_ok=True)
            cmd = base + enc + [str(tmp_path)]
            if android_bridge.is_android():
                rc, ff_out = android_bridge.run_ffmpeg(cmd)
                if rc == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                    ok = True
                    if mc_failed:
                        android_bridge.disable_mediacodec()
                    break
                err = (ff_out or "")[-1200:]
                tmp_path.unlink(missing_ok=True)
                if label == "mediacodec":
                    mc_failed = True
                pxlog.log("warn", "render", f"speed_encoder_{label}_failed", "fallback",
                          error_code=f"FFMPEG_{rc}", error_msg=err[:400], context={"clip": clip_path.name, "speed": spd})
            else:
                try:
                    media.run(cmd, timeout=600)
                    if tmp_path.is_file() and tmp_path.stat().st_size > 0:
                        ok = True
                        break
                    err = "Output file is empty"
                except Exception as e:
                    err = str(e)[-1200:]
                    tmp_path.unlink(missing_ok=True)
        if not ok or not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise RuntimeError(f"Clip speed adjustment failed: {err or 'empty output'}")
        os.replace(tmp_path, clip_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    dur = float(out.get("duration") or info.get("duration") or 0)
    if dur > 0:
        out["duration"] = round(dur / spd, 2)
    return out


def _draw_key(job, clip) -> str:
    o = job.get("options") or {}
    who = creators.get(job["creator"]) if job.get("creator") else None
    extras = creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else None
    tl = ((who or {}).get("cap_lang") if job.get("kind") == "live" else o.get("cap_lang")) or ""
    return json.dumps([clip.get(k) for k in ("look", "style", "layout", "template", "hook", "captions", "highlight_words",
                                             "music_mode", "music_track", "music_volume")]
                      + [tl, extras, _clip_speed(job)], sort_keys=True, default=str)


def can_cut(job, clip) -> bool:
    full = clip.get("full") or {}
    return bool(full and clip.get("version") and full.get("key") == _draw_key(job, clip)
                and (Path(job["dir"]) / "clips" / full["file"]).is_file()
                and full["a"] - 0.05 <= clip["start"] < clip["end"] <= full["b"] + 0.05)


def _cut_from_full(job, clip):
    d = Path(job["dir"]) / "clips"
    full = clip["full"]
    meta = {"title": clip.get("title") or "", "description": clip.get("description") or "", "comment": clip.get("description") or ""}
    out = render.cut_clip(d / full["file"], d, clip["id"], clip["start"] - full["at"], clip["end"] - full["at"], meta)
    out = _apply_clip_speed(d / out["file"], out, _clip_speed(job))
    clip.update(out, status="done", version=clip.get("version", 0) + 1, error=None, done_at=time.time())
    post = {k: clip[k] for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}
    (d / f"{clip['id']}.json").write_text(json.dumps(post, indent=1), encoding="utf-8")


def render_one(job, clip, words):
    """Make the clip; then, when it was edited in the Studio, put that work back on it."""
    d = Path(job["dir"])
    try:
        _render_one(job, clip, words)
    finally:
        clip.pop("hook_y", None)
        clip.pop("cap_y", None)
    if clip.get("status") == "done":
        from . import clipstudio
        try:
            if clipstudio.has_work(clip):
                _studio_layer(job, clip)
                clipstudio.apply(job, clip, fresh=True)
            else:
                clipstudio.base(job, clip).unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001 - the clip itself is made; the Studio's work can be saved again
            traceback.print_exc()
            clip["studio_error"] = safe.friendly(e, 300)
        if android_bridge.is_android():
            try:
                android_bridge.save_to_gallery(str(d / "clips" / clip["file"]), clip.get("title") or clip["id"])
                android_bridge.update_notification(f"Saved clip: {clip.get('title') or clip['id']}")
                pxlog.log("info", "gallery", "save_clip", "ok", job_id=job["id"], context={"clip_id": clip["id"]})
            except Exception as ge:
                pxlog.log_exc("gallery", "save_clip", ge, level="warn", job_id=job["id"], context={"clip_id": clip["id"]})
        save(job)


def _render_one(job, clip, words):
    d = Path(job["dir"])
    clip["status"] = "rendering"
    save(job)
    if can_cut(job, clip):
        try:
            _cut_from_full(job, clip)
            save(job)
            return
        except Exception:  # noqa: BLE001 - drawn again the usual way
            traceback.print_exc()
            clip["status"] = "rendering"
    try:
        if not clip.get("src") and not job.get("source_path"):
            _piece_again(job, clip)
        off = clip.get("src_offset", 0.0)
        src = Path(clip["src"]) if clip.get("src") else Path(job["source_path"])
        if not src.is_file():
            raise RuntimeError("The original video is no longer kept, so this clip can't be made again. Add the video again to get new clips from it.")
        if not clip.get("src") and job.get("duration"):
            new_end = min(clip["end"], job["duration"])
            if new_end <= clip["start"]:
                raise RuntimeError(f"Invalid clip timestamps: start ({clip['start']:.2f}s) must be before end ({new_end:.2f}s).")
            clip["end"] = new_end
        if clip["end"] <= clip["start"]:
            raise RuntimeError(f"Invalid clip timestamps: start ({clip['start']:.2f}s) must be before end ({clip['end']:.2f}s).")
        if not clip.get("heard") and not clip.get("version") and not clip.get("listen_error") and can_listen():
            try:                         # the first time only: a clip someone has re-trimmed keeps their cut
                usage.set_context(job.get("creator"), job.get("title") or "")
                _listen(job, clip, src, off, words)
            except brain.NoSpeech as e:
                if not clip.get("asked"):        # a break screen or music: left out (a clip someone asked for is still made)
                    clip.update(status="dropped", error=None)
                    if clip.get("src"):
                        Path(clip["src"]).unlink(missing_ok=True)
                    if job.get("creator"):
                        creators.log(job["creator"], "A clip was left out: nobody talks in it")
                    save(job)
                    return
                clip["listen_error"] = safe.friendly(e, 200)
            except Exception as e:  # noqa: BLE001 - the clip is still made, with the local transcript
                clip["listen_error"] = safe.friendly(e, 200)
        if not clip.get("version") and not (job.get("options") or {}).get("hook_text") and render.split_hook(clip.get("hook") or "")[1]:
            # emoji on about one clip in three of a video or recording; the clips with the best scores keep theirs
            others = [c for c in job["clips"] if c is not clip and c.get("status") != "dropped"]
            allowed = max(1, -(-(len(others) + 1) // 3))
            ahead = [c for c in others if render.split_hook(c.get("hook") or "")[1] and c.get("score", 0) >= clip.get("score", 0)]
            if len(ahead) >= allowed:
                clip["hook"] = render.split_hook(clip["hook"])[0]
        heard = clip.get("heard")
        caps = shows(job, clip)[0] and clip.get("captions", True)     # the style shows captions, and they are not turned off
        local = dict(clip, start=clip["start"] - off, end=clip["end"] - off, hook=roman.to_roman(clip.get("hook") or ""))
        # What is said, in the original words, for Auto music. It never needs a second AI call.
        local["spoken"] = " ".join(str(w.get("w", "")) for w in words
                                   if isinstance(w, dict)
                                   and clip["start"] - 0.5 <= _f(w.get("s")) <= clip["end"] + 0.5)[:4000]
        span = [round(clip["start"], 2), round(clip["end"], 2), "en2"]      # "en2": captions made always-English
        if not caps:                           # a style without captions: no words, and no AI call for them
            raw = []
        elif heard and heard["a"] - 0.5 <= clip["start"] and clip["end"] <= heard["b"] + 0.5:
            raw = [w for w in heard["words"] if clip["start"] - 0.3 <= w["s"] < clip["end"]]   # what the AI heard
            if heard.get("raw") and raw:       # heard while the captions were off: proofread now, once
                try:
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
                    fixed = brain.fix_heard(raw, talk, job.get("title") or "", heard.get("lang") or job.get("lang") or "")
                    keep = [w for w in heard["words"] if not (clip["start"] - 0.3 <= w["s"] < clip["end"])]
                    heard.update(words=sorted(keep + fixed, key=lambda w: w["s"]))
                    heard.pop("raw", None)
                    raw = fixed
                except Exception:  # noqa: BLE001 - the words as heard
                    pass
        elif clip.get("fixed_for") == span and clip.get("fixed_words") and not any(
                roman.needs_roman(w.get("w", "")) for w in clip["fixed_words"]):
            raw = clip["fixed_words"]          # already tidied for this exact span: no second AI call
        else:                                  # the AI couldn't listen, or the clip was moved past what it heard
            raw = [w for w in words if clip["start"] - 1 <= w["s"] <= clip["end"] + 1]
            try:
                usage.set_context(job.get("creator"), job.get("title") or "")
                raw = brain.english_captions(raw, job.get("lang") or "", job.get("title") or "",
                                             youtube_english=lambda: _english_part(job, clip))
                try:                       # then read as one passage and proofread, each word on its own moment
                    talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
                    raw = brain.fix_heard(raw, talk, job.get("title") or "", job.get("lang") or "")
                except Exception:  # noqa: BLE001 - the tidied words
                    pass
                clip.update(fixed_words=raw, fixed_for=span)
            except Exception:  # noqa: BLE001 - captions still render with the words as heard
                pass
        who0 = creators.get(job["creator"]) if job.get("creator") else None
        raw_tl = ((who0 or {}).get("cap_lang") if job.get("kind") == "live" else (job.get("options") or {}).get("cap_lang")) or ""
        spoken = ((heard or {}).get("lang") or job.get("lang") or "").split("-")[0].strip().lower()
        tl = _resolve_cap_lang(raw_tl, spoken)
        if tl and raw and not (tl == "rom" and spoken in ("hi", "ur")) and (spoken != tl or tl in ("hi", "ur")):
            tkey = span + [tl]
            if clip.get("trans_for") == tkey and clip.get("trans_words"):
                raw = clip["trans_words"]
            else:
                try:
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    own = bool((job.get("options") or {}).get("hook_text"))
                    todo = clip.get("hook") if clip.get("hook_lang") != tl and not own else ""
                    raw, hk = brain.translate_captions(raw, tl, job.get("title") or "", todo or "")
                    clip.update(trans_words=raw, trans_for=tkey)
                    if todo and hk and hk != todo:
                        clip.update(hook=hk[:80], hook_lang=tl)
                except Exception:  # noqa: BLE001 - the captions in the language spoken
                    pass
            if (clip.get("hook") and clip.get("hook_lang") != tl
                    and (clip.get("trans_for") == tkey or (tl == "rom" and spoken in ("hi", "ur")))
                    and not (job.get("options") or {}).get("hook_text")):
                try:
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    clip.update(hook=brain.translate_heading(clip["hook"], tl, job.get("title") or "")[:80], hook_lang=tl)
                except Exception:  # noqa: BLE001
                    pass
        elif tl == "rom" and clip.get("hook") and clip.get("hook_lang") != "rom" and not (job.get("options") or {}).get("hook_text"):
            try:
                usage.set_context(job.get("creator"), job.get("title") or "")
                clip.update(hook=brain.translate_heading(clip["hook"], "rom", job.get("title") or "")[:80], hook_lang="rom")
            except Exception:  # noqa: BLE001
                pass
        if tl in ("hi", "ur"):
            script = tl if raw and clip.get("trans_for") == span + [tl] else ""
        elif tl == "vi":
            script = "vi" if raw and (spoken == "vi" or clip.get("trans_for") == span + [tl]) else ""
        elif not tl and spoken == "vi":
            script = "vi" if raw else ""
        else:
            script = ""
        local.update(script=script, cap_lang=tl)
        o_job = job.get("options") or {}
        if o_job.get("auto_style") and not clip.get("version") and not clip.get("auto_plan"):
            try:
                from . import autostyle
                plan_opts = {**o_job, "music_track": clip.get("music_track") or o_job.get("music_track") or ""}
                clip_words = [
                    dict(w, s=round(max(0.0, w["s"] - local["start"]), 2), e=round(max(0.0, w["e"] - local["start"]), 2))
                    for w in near
                    if local["start"] - 0.1 <= w["s"] <= local["end"] + 0.1
                ]
                plan = autostyle.plan_clip(
                    transcript_words=clip_words,
                    duration=max(0.5, float(local["end"]) - float(local["start"])),
                    title=clip.get("title") or job.get("title") or "",
                    uploader=job.get("uploader") or "",
                    style_id=clip.get("template") or o_job.get("template") or templates.AUTO_ID,
                    opts=plan_opts,
                    template_id=templates.AUTO_ID,
                )
                if plan.get("enabled"):
                    applied = autostyle.apply_plan_to_options(plan_opts, plan)
                    clip["auto_plan"] = applied.get("auto_plan")
                    local["auto_plan"] = applied.get("auto_plan")
                    if applied.get("music_track") and not clip.get("music_track"):
                        clip["music_mode"] = applied.get("music_mode", "auto")
                        clip["music_track"] = applied["music_track"]
                        clip["music_volume"] = applied.get("music_volume", clip.get("music_volume", 0.16))
                        local["music_mode"] = clip["music_mode"]
                        local["music_track"] = clip["music_track"]
                        local["music_volume"] = clip["music_volume"]
                    if plan.get("sfx"):
                        local["auto_sfx"] = list(plan["sfx"])
            except Exception:  # noqa: BLE001 - auto style planning must never break rendering
                traceback.print_exc()
        elif isinstance(clip.get("auto_plan"), dict):
            local["auto_plan"] = clip["auto_plan"]
            if clip["auto_plan"].get("sfx"):
                local["auto_sfx"] = list(clip["auto_plan"]["sfx"])
        cyr = tl == "ru" or (not tl and roman.has_cyrillic(" ".join(w["w"] for w in raw)))
        local["hook"] = (clip.get("hook") or "") if (script or cyr) else roman.to_roman(clip.get("hook") or "")
        near = [dict(w, s=w["s"] - off, e=w["e"] - off) for w in (raw if (script or cyr or not raw) else roman.words(raw))]
        who = creators.get(job["creator"]) if job.get("creator") else None
        if who or job.get("campaign"):   # its campaign's hashtags first, the campaign's logo and small text on the video
            clip["hashtags"] = creators.with_tags(who, clip.get("hashtags"), job.get("campaign"))
        extras = creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else None
        if isinstance(clip.get("look"), dict) and clip["look"].get("cam"):       # a style with the streamer's cam
            box = clip["look"].get("cam_src") or _cam_box(job, who, src)          # drawn on the style, else found
            if box:
                extras = {**(extras or {}), "cam": box}
        need, got_h = int((job.get("options") or {}).get("quality") or 1080), int(job.get("height") or 0)
        clip["soft"] = bool(got_h and need > 1080 and got_h < need / 2)
        t_ren = time.time()
        lo_s = clip.get("src_offset", 0.0) if clip.get("src") else 0.0
        hi_s = clip.get("src_end") or job.get("duration") or clip["end"]
        fa, fb, wide = clip["start"], clip["end"], list(near)
        moving = templates.hook_moves(clip.get("look")) and ((clip.get("look") or {}).get("hook") or {}).get("show", True)
        if not moving and TRIM_ROOM > 0:
            if not caps:
                fa, fb = max(lo_s, clip["start"] - TRIM_ROOM), min(hi_s, clip["end"] + TRIM_ROOM)
            elif not script and raw and clip.get("trans_for") != span + [tl] and heard and (
                    heard["a"] - 0.5 <= clip["start"] and clip["end"] <= heard["b"] + 0.5):
                fa = max(lo_s, clip["start"] - TRIM_ROOM, heard["a"])
                fb = min(hi_s, clip["end"] + TRIM_ROOM, heard["b"])
                more = [w for w in heard["words"] if fa - 0.3 <= w["s"] < fb and not (clip["start"] - 0.3 <= w["s"] < clip["end"])]
                wide = sorted(near + [dict(w, s=w["s"] - off, e=w["e"] - off) for w in roman.words(more)], key=lambda w: w["s"])
        fa, fb = round(min(fa, clip["start"]), 2), round(max(fb, clip["end"]), 2)
        if fb - fa > clip["end"] - clip["start"] + 0.5:
            fname = f"{clip['id']}-full"
            got = render.render_clip(src, d / "clips", fname, dict(local, start=max(0.0, fa - off), end=max(0.0, fb - off)), wide,
                                     job["width"], job["height"], extras=extras)
            (d / "clips" / f"{fname}.jpg").unlink(missing_ok=True)
            clip["full"] = {"file": got["file"], "a": fa, "b": fb, "at": fa, "key": _draw_key(job, clip)}
            out = render.cut_clip(d / "clips" / got["file"], d / "clips", clip["id"], clip["start"] - clip["full"]["at"],
                                  clip["end"] - clip["full"]["at"], {"title": clip.get("title") or "", "description": clip.get("description") or ""})
            out["layout"] = got.get("layout")
        else:
            out = render.render_clip(src, d / "clips", clip["id"], local, near, job["width"], job["height"], extras=extras)
            if clip.get("full"):
                (d / "clips" / clip.pop("full")["file"]).unlink(missing_ok=True)
        out = _apply_clip_speed(d / "clips" / out["file"], out, _clip_speed(job))
        clip.update(out, status="done", version=clip.get("version", 0) + 1, error=None, done_at=time.time())
        pxlog.log("info", "render", "render_clip", "ok", job_id=job["id"], stage="render",
                  duration_ms=int((time.time() - t_ren) * 1000), context={"clip_id": clip["id"], "layout": out.get("layout")})
        post = {k: clip[k] for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}
        (d / "clips" / f"{clip['id']}.json").write_text(json.dumps(post, indent=1), encoding="utf-8")
        if clip["version"] == 1:
            clip.setdefault("made_at", time.time())
            creators.log(job["creator"], f"Clip ready (score {clip['score']}): {clip['title'] or clip['hook']}")
            save(job)
            if job.get("status") not in ("paused", "stopped"):
                for fn in on_clip_ready:
                    try:
                        fn(job, clip)
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
    except Exception as e:  # noqa: BLE001
        clip.update(status="error", error=safe.friendly(e, 400))
        pxlog.log_exc("render", "render_clip", e, job_id=job["id"], stage="render", context={"clip_id": clip["id"]})
        creators.log(job["creator"], f"Clip failed: {safe.friendly(e, 200)}")
    save(job)


CLIP_MINUTES = float(config.env("PEAKCUT_CLIP_MINUTES", "25"))     # the longest one clip may take to make


def _wait_for_clips(job, futures, began, workers, clip_stage=None):
    """Wait for a video's clips, but not for ever. A clip that hangs (a download that stalls, an encoder that
    freezes) used to keep the whole video "in progress", and no other clip could be re-made. Now it is marked as
    failed after CLIP_MINUTES in its current substage (download/stt/render) and the video finishes with the clips
    that did work."""
    left = list(futures)
    late = "This clip took too long and was stopped. Open it and press Save and re-make to try again."
    budget_s = CLIP_MINUTES * 60
    while left:
        _checkpoint(job)              # paused or ended while clips were being made
        still = []
        for f, clip in left:
            if f.done():
                f.result()
                continue
            cid = clip["id"]
            t = began.get(cid)
            if t:
                stage_name, stage_at = (clip_stage or {}).get(cid, ("render", t))
                now = time.time()
                stage_elapsed = now - stage_at
                if stage_elapsed > budget_s:
                    # Guard against false timeout if the future completed right around the deadline.
                    if f.done():
                        f.result()
                        continue
                    if clip.get("status") == "done":
                        continue
                    cancelled = f.cancel()
                    total_elapsed_s = round(now - t, 1)
                    stage_elapsed_s = round(stage_elapsed, 1)
                    clip.update(status="error", error=late)
                    pxlog.log(
                        "error",
                        "render",
                        "clip_timeout",
                        "error",
                        job_id=job.get("id", ""),
                        stage=stage_name,
                        error_code="RENDER_TIMEOUT",
                        error_msg=late,
                        duration_ms=int(total_elapsed_s * 1000),
                        context={
                            "clip_id": cid,
                            "stage": stage_name,
                            "elapsed_s": total_elapsed_s,
                            "stage_elapsed_s": stage_elapsed_s,
                            "clip_minutes": CLIP_MINUTES,
                            "cancelled": cancelled,
                            "thread_already_started": not cancelled,
                        },
                    )
                    creators.log(
                        job["creator"],
                        f"Clip stopped after {CLIP_MINUTES:g} minutes in {stage_name}: {clip.get('title') or clip.get('hook') or cid}",
                    )
                    save(job)
                    continue
            still.append((f, clip))
        left = still
        if left:
            time.sleep(1)


def _english_part(job, clip):
    """YouTube's English captions for just this clip, for a video in another language. Fetched once per video."""
    if (job.get("source") or {}).get("type") != "url":
        return None
    f = Path(job["dir"]) / "words_en.json"
    if f.is_file():
        en = json.loads(f.read_text(encoding="utf-8"))
    else:
        try:
            en = media.youtube_english_words(job["source"]["url"]) or []
        except Exception:  # noqa: BLE001 - YouTube often refuses its translations: the AI translates instead
            en = []
        f.write_text(json.dumps(en), encoding="utf-8")       # asked once per video, refused or not
    return [w for w in en if clip["start"] - 0.5 <= w["s"] <= clip["end"] + 0.5]


# ---------------------------------------------------------------- only the clips are kept
def _source_files(job) -> list:
    """The whole video (downloaded or uploaded) in this job's folder, if it is still there."""
    d = Path(job["dir"])
    found = {p for p in d.glob("source.*") if p.is_file()}
    for key in (job.get("source_path"), (job.get("source") or {}).get("path")):
        if key and Path(key).is_file() and Path(key).parent == d:
            found.add(Path(key))
    return [p for p in found if p.suffix.lower() not in (".json", ".txt")]


def _sole_source(job) -> Path | None:
    """Read-only lookup for the original video (including zero-copy external paths). NEVER pass this to unlink/tidy."""
    local = _source_files(job)
    if local:
        return local[0]
    src = job.get("source") or {}
    if src.get("external") and src.get("path"):
        p = Path(src["path"])
        if p.is_file():
            return p
    return None


def tidies_sources() -> bool:
    """May PeakCut tidy people's files by itself? Off unless PEAKCUT_TIDY=1: then whole videos are deleted once their
    clips are made (each clip keeps its own stretch), clip stretches sharper than 1080p are made 1080p after a few
    days, and leftover stream pieces of finished recordings are deleted. Off, nothing is ever deleted or re-encoded."""
    return bool(getattr(config, "TIDY", False))


def slim(job, audio=None, force=False) -> int:
    """Delete a finished video's source, keeping what each clip needs: its own stretch with a few seconds either side."""
    if not (tidies_sources() or force) or job.get("kind") == "live":
        return 0
    if not job.get("clips") and time.time() - float(job.get("empty_since") or 0) < KEEP_EMPTY_DAYS * 86400:
        return 0                         # nothing was clipped: kept a while, in case they press "Clip anyway"
    if audio is None and job.get("status") in ("queued", "running", "live"):
        return 0                         # still being worked on (the pipeline itself calls with the audio, at its end)
    files = _source_files(job)
    if not files:
        return 0
    d = Path(job["dir"])
    src = Path(job["source_path"]) if job.get("source_path") and Path(job["source_path"]).is_file() else files[0]
    todo = [c for c in job.get("clips", []) if c.get("status") == "done" and not c.get("src")]
    opened_audio = None
    if todo:
        if audio is None:
            wav = d / "slim.wav"
            try:
                media.extract_audio(src, wav)
                opened_audio = media.open_audio(wav)
                audio = opened_audio
            except Exception:
                if opened_audio is not None:
                    opened_audio.close()
                wav.unlink(missing_ok=True)
                raise
        made = []
        try:
            for clip in todo:
                want = max(0.0, clip["start"] - PAD)
                until = min(job.get("duration") or clip["end"] + PAD, clip["end"] + PAD)
                piece = d / "clips" / f"{clip['id']}.src{src.suffix.lower() or '.mp4'}"
                media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{want:.2f}", "-t", f"{until - want:.2f}", "-i", str(src),
                           "-c", "copy", "-avoid_negative_ts", "make_zero", str(piece)], timeout=900)
                wav_p = d / "clips" / f"{clip['id']}.slim.wav"
                try:
                    media.extract_audio(piece, wav_p)
                    part = media.load_audio(wav_p)
                finally:
                    wav_p.unlink(missing_ok=True)
                meta = media.probe(piece)
                if meta["duration"] < (clip["end"] - clip["start"]) * 0.9:
                    raise RuntimeError("the kept stretch came out too short")
                off = media.find_offset(audio, part, want)
                made.append((clip, piece, round(off, 2), round(off + meta["duration"], 2)))
        except Exception:
            for _c, piece, _a, _b in made:
                piece.unlink(missing_ok=True)
            raise
        finally:
            if opened_audio is not None:
                opened_audio.close()
                (d / "slim.wav").unlink(missing_ok=True)
        for clip, piece, a, b in made:
            clip.update(src=str(piece), src_offset=a, src_end=b)
        save(job)
    freed = 0
    for f in files:
        try:
            freed += f.stat().st_size
            f.unlink()
        except OSError:
            pass
    for f in list(d.glob("*.part")) + list(d.glob("*.ytdl")):
        f.unlink(missing_ok=True)
    return freed


SHRINK_DAYS = 3


def shrink_stretches(job) -> int:
    """A finished video's clips keep their stretch of the source so they can be re-made. Fetched sharper than 1080p
    for a style that zooms in, after SHRINK_DAYS each is made 1080p (same moments, same timing), so high quality
    rarely stays on the disk for long. Bytes freed. Only with PEAKCUT_TIDY=1."""
    if not tidies_sources():
        return 0
    freed = 0
    for c in job.get("clips") or []:
        src = Path(c.get("src") or "")
        if not src.is_file() or c.get("shrunk"):
            continue
        try:
            if media.probe(src)["height"] <= 1080:
                c["shrunk"] = True
                continue
            tmp = src.with_name(src.stem + ".1080" + src.suffix)
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0", "-vf", "scale=-2:1080", "-c:v", "libx264",
                       "-preset", "veryfast", "-crf", "20", "-c:a", "copy", str(tmp)], timeout=1800)
            before = src.stat().st_size
            tmp.replace(src)
            freed += max(0, before - src.stat().st_size)
            c["shrunk"] = True
        except Exception:  # noqa: BLE001 - left as it is
            pass
    if freed:
        save(job)
    return freed


KEEP_CHOICES = (0, 24, 72, 168)


def _keep_file() -> Path:
    return config.DATA_DIR / "keep.json"


def keep_hours() -> int:
    """How many hours a finished video is kept whole once its clips are made (0: for good)."""
    try:
        h = int(json.loads(_keep_file().read_text(encoding="utf-8")).get("hours") or 0)
        return h if h in KEEP_CHOICES else 0
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


def set_keep_hours(hours) -> int:
    h = int(hours or 0)
    if h not in KEEP_CHOICES:
        raise ValueError("Pick one of the choices.")
    _keep_file().write_text(json.dumps({"hours": h}), encoding="utf-8")
    ctx.bump()
    return h


def gone_at(job):
    h = keep_hours()
    if not h or job.get("kind") == "live" or job.get("status") != "done" or not job.get("clips") or not _source_files(job):
        return None
    base = float(job.get("done_at") or job.get("finished") or (float(job.get("created") or 0) + float(job.get("took") or 0)))
    return base + h * 3600


def expire_videos() -> int:
    n = 0
    for j in all_jobs():
        job = _jobs.get(j["id"])
        g = gone_at(job) if job else None
        if g is None or g > time.time() or any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
            continue
        token = ctx._uid.set(job["user"])
        try:
            if slim(job, force=True):
                n += 1
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            ctx._uid.reset(token)
    return n


def _expire_loop():
    time.sleep(90)
    while True:
        try:
            expire_videos()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(300)


def housekeep() -> dict:
    """Free the space that finished work no longer needs, for every account: whole videos whose clips are made,
    and the stream pieces left behind by recordings that a restart interrupted. Clips are never touched."""
    from . import live
    out = {"videos": 0, "recordings": 0, "bytes": 0}
    if not tidies_sources():             # off unless PEAKCUT_TIDY=1: nobody's files are touched
        return out
    for job in all_jobs():
        try:
            if job.get("status") in ("queued", "running", "live") or job["id"] in live.SESSIONS or job.get("recover") \
                    or job.get("resume") or job.get("remake"):
                continue
            if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
                continue
            if job.get("kind") == "live":
                got = 0
                for f in (Path(job["dir"]) / "buffer").glob("*"):
                    try:
                        got += f.stat().st_size
                        f.unlink()
                    except OSError:
                        pass
                if got:
                    out["recordings"] += 1
                    out["bytes"] += got
            if time.time() - float(job.get("created") or 0) > SHRINK_DAYS * 86400:
                out["bytes"] += shrink_stretches(job)
            if job.get("kind") == "live":
                continue
            elif tidies_sources() and _source_files(job):
                token = ctx._uid.set(job["user"])
                try:
                    got = slim(job)
                finally:
                    ctx._uid.reset(token)
                if got:
                    out["videos"] += 1
                    out["bytes"] += got
        except Exception:  # noqa: BLE001 - one video that cannot be tidied is left as it is
            pass
    return out


def _housekeeping_loop():
    time.sleep(120)                      # after start-up has picked up interrupted work
    while True:
        try:
            got = housekeep()
            if got["bytes"]:
                print(f"[PeakCut] housekeeping freed {got['bytes'] / 1e9:.1f} GB: {got['videos']} finished videos, "
                      f"{got['recordings']} old recordings", flush=True)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(6 * 3600)


LONG_VIDEO = (8 * 60) if os.environ.get("PEAKCUT_ANDROID") == "1" else (40 * 60)   # above this, fetch only clip pieces
KEEP_EMPTY_DAYS = 3    # a video with no clips keeps its source this long, for "Clip anyway"
PAD = 8                # seconds kept either side of a fetched piece, so clips can be re-trimmed


def _piece_again(job, clip):
    """Remaking a clip whose own piece of the video was never fetched (its first try failed) and whose whole video
    is not here: fetch the piece now, cut exactly at the asked time, so no sound matching is needed."""
    src = job.get("source") or {}
    if src.get("type") != "url" or not src.get("url"):
        raise RuntimeError("The original video is no longer here, so this clip can't be made again. Add the video again.")
    d = Path(job["dir"])
    want = max(0.0, clip["start"] - PAD)
    until = clip["end"] + PAD if not job.get("duration") else min(job["duration"], clip["end"] + PAD)
    try:
        piece = media.download_section(src["url"], d / "clips", f"{clip['id']}.src", want, until,
                                       int(job["options"]["quality"]), exact=True)
        meta = media.probe(piece)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Could not fetch this part of the video: {safe.friendly(e, 250)}") from e
    clip.update(src=str(piece), src_offset=round(want, 2), src_end=round(want + meta["duration"], 2))
    clip["end"] = min(clip["end"], clip["src_end"])
    job.setdefault("width", meta["width"])
    job.setdefault("height", meta["height"])


PIECE_TRIES = (0, 4) if os.environ.get("PEAKCUT_ANDROID") == "1" else (0, 20, 60)


def _fetch_piece(job, clip, full_audio, audio_offset: float = 0.0):
    """Long videos: download just this clip's stretch and pin down exactly where it starts. Tried a few times, a
    little apart (YouTube now and then refuses one stretch, or every download for a few minutes)."""
    for i, wait in enumerate(PIECE_TRIES):
        if wait:
            time.sleep(wait)
            if job.get("cancel_asked"):
                break
        clip.update(status="rendering" if clip.get("status") == "error" else clip.get("status"), error=None)
        _fetch_piece_once(job, clip, full_audio, audio_offset=audio_offset)
        if clip.get("status") != "error":
            return
        if i < len(PIECE_TRIES) - 1:
            media._yt_refused_until = 0.0          # the next try asks YouTube again, every way
            media._ROUTE_REFUSED.clear()


def _fetch_piece_once(job, clip, full_audio, audio_offset: float = 0.0):
    d = Path(job["dir"])
    o = job["options"]
    try:
        # enough either side for the AI to hear where the moment really starts and what it builds up to after
        want = max(0.0, clip["start"] - max(PAD, HEAR_BEFORE))
        until = min(job["duration"], clip["end"] + max(PAD, HEAR_AFTER + 2))
        stem = f"{clip['id']}.src"
        for old in (d / "clips").glob(f"{clip['id']}.src*.*"):   # an earlier try's file (often the kept copy itself)
            try:
                old.unlink(missing_ok=True)
            except OSError:                        # still open (being played): this try writes under a new name
                stem = f"{clip['id']}.src{int(time.time())}"
        # with no sound of the whole video to match against (a clip made again later), it is cut at exactly `want`
        exact = len(full_audio) == 0
        piece = media.download_section(job["source"]["url"], d / "clips", stem, want, until, int(o["quality"]), exact=exact)
        part = None
        if not exact:
            wav = d / "clips" / f"{clip['id']}.wav"
            media.extract_audio(piece, wav)
            part = media.load_audio(wav)
            wav.unlink(missing_ok=True)
        meta = media.probe(piece)
        off = want if exact else media.find_offset(full_audio, part, want, audio_base=audio_offset)
        clip.update(src=str(piece), src_offset=round(off, 2), src_end=round(off + meta["duration"], 2))
        clip["start"], clip["end"] = max(clip["start"], clip["src_offset"]), min(clip["end"], clip["src_end"])
        job.setdefault("width", meta["width"])
        job.setdefault("height", meta["height"])
    except media.YouTubeBlocked:
        clip.update(status="error", error="YouTube didn't send this part of the video just now. Press Try again in a few minutes.")
    except Exception as e:  # noqa: BLE001
        clip.update(status="error", error=f"Could not fetch this part of the video: {safe.friendly(e, 250)}")


BLOCK = 10 * 60         # long videos are transcribed and clipped one block at a time
PROGRESSIVE_FROM = 20 * 60


def _covers(words: list, start: float, end: float) -> bool:
    """Is a borrowed transcript good enough to find clips with? It has to reach the end of the part being clipped
    and have a normal amount of talking in it; otherwise our own model writes the transcript."""
    inside = [w for w in words if start <= w["s"] <= end]
    minutes = max(0.5, (end - start) / 60)
    return len(inside) >= 25 * minutes and inside[-1]["s"] >= start + 0.85 * (end - start)


def _auto_style(job, o, d, video=None):
    """An Auto video: one small AI look at a picture of it picks the ready-made look all its clips get."""
    if not o.get("auto_style") or o.get("auto_picked"):
        return
    from . import autostyle
    c = creators.get(job["creator"]) if job.get("creator") else None
    thumb = Path(d) / "clips" / "thumb.jpg"
    usage.set_context(job.get("creator"), job.get("title") or "")
    got = autostyle.pick(job.get("title") or "", job.get("uploader") or "", video=video, thumb=thumb if thumb.is_file() else None)
    if got:
        tid, look = templates.pick(got, c)
        o.update(template=tid, look=look, layout=look["layout"])
        if o.get("auto_q"):
            need_q = render.needed_height(look, (c or {}).get("cam"))
            o["quality"] = min(720, need_q) if android_bridge.is_android() else need_q
    # Auto style also enables auto background music when user has not picked a specific track or disabled it manually.
    if (not o.get("music_mode") or o.get("music_mode") == "off") and not o.get("music_track"):
        try:
            from . import music
            if music.list_tracks():
                o["music_mode"] = "auto"
                if not o.get("music_volume"):
                    o["music_volume"] = 0.16
        except Exception:
            pass
    o["auto_picked"] = got or "default"
    save(job)


def _webcam_in(path) -> list | None:
    if not path or not Path(path).is_file():
        return None
    try:
        box = facecam.detect(path, ask=brain.look_for_facecam)
    except Exception:  # noqa: BLE001
        return None
    if not box or box.get("conf") != "high":
        return None
    return [box["x"], box["y"], box["w"], box["h"]]


def _facecam(job) -> list | None:
    return _facecam_at(job, job.get("source_path"))


_cam_locks: dict = {}


def _facecam_at(job, src) -> list | None:
    with _cam_locks.setdefault(job.get("id"), threading.Lock()):
        if job.get("facecam") or job.get("facecam_checked"):
            return job.get("facecam")
        box, whole = _webcam_in(src), job.get("source_path")
        if not box and whole and str(whole) != str(src):
            box = _webcam_in(whole)
        job["facecam"], job["facecam_checked"] = box, True
        if job.get("dir"):
            save(job)
        return box


def _run_job(job):
    from concurrent.futures import ThreadPoolExecutor
    from . import ai as ai_mod
    ai_mod.reset_failover_state()
    _checkpoint(job)                 # paused or ended while it was waiting in line
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    # Which game this is: what the creator set, or what the title says. It decides the extra rules the AI
    # reads and the tags every post carries.
    game = job.get("game") or ""
    if not game and job.get("creator"):
        try:
            game = (creators.get(job["creator"]) or {}).get("game") or ""
        except Exception:  # noqa: BLE001
            game = ""
    if not game:
        game = games.detect(job["title"], src.get("name"))[0] or ""
    if game and job.get("game") != game:
        job["game"] = game
    t0 = time.time()
    job.setdefault("started_at", t0)
    notes = []
    face = False       # where the webcam is in the source, found once; False means not looked for yet
    usage.set_context(job["creator"], job["title"] or src.get("name"))
    resume_requested = bool(job.pop("resume", False))
    resuming = resume_requested and _has_words(d)
    # "Clip anyway": the transcript is already written; only the moments are picked again, and the AI must return
    # the best there are instead of none
    forcing = bool(o.get("force")) and not resuming and _has_words(d)
    if resuming:   # after a restart: keep the transcript parts, clips and AI answers already made, and carry on
        _set(job, status="running", stage="Picking up where it stopped", step=_job_step(job), error=None)
    elif forcing:
        _set(job, status="running", stage="Getting the video again", step="video", progress=0.05, error=None, clips=[], done_blocks=0)
    elif resume_requested and (d / "audio.wav").is_file():
        _set(job, status="running", stage="Picking up where it stopped", step="video", error=None, clips=[], ai={}, done_blocks=0)
    else:
        _set(job, status="running", stage="Getting the audio", step="video", progress=0.03, error=None, clips=[], ai={}, done_blocks=0)
    speech = o.get("lang") if fetch_model.known(o.get("lang")) else fetch_model.DEFAULT   # the language spoken
    if not forcing:
        if speech == fetch_model.DEFAULT and not transcribe.model_ready() and not transcribe.REMOTE:
            _set(job, stage="Getting the speech model (one time, about 480 MB)", step="video")
            fetch_model.ensure()
            _set(job, stage="Getting the audio", step="video")
        could_borrow = src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"])
        if speech != fetch_model.DEFAULT and not transcribe.REMOTE and not could_borrow and fetch_model.status(speech) == "missing":
            fetch_model.ensure(speech, start=False)      # says what to do, before any time is spent on the download
    fetch = ThreadPoolExecutor(1)
    video = None
    audio_offset = 0.0
    audio_from_video = False
    wav = d / "audio.wav"
    reuse_wav = False
    if src["type"] == "url":
        meta = media.info(src["url"])
        if meta["kind"] != "video":
            raise RuntimeError("That link is a channel or playlist, not a single video. Paste the link of one video.")
        if ((o["range_end"] or meta["duration"]) - (o["range_start"] or 0)) > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That is longer than {config.MAX_VIDEO_HOURS:g} hours. Choose a shorter part of it under Options.")
        if meta["is_live"]:
            raise RuntimeError("This link is a live stream, so it would never finish downloading. Open the creator, "
                               "put this link under Setup, and press Start recording instead.")
        meta_kw = {"title": meta["title"], "uploader": meta["uploader"], "duration": meta["duration"]}
        if meta.get("thumb") and not job.get("thumbUrl"):
            meta_kw["thumbUrl"] = meta["thumb"]
        _set(job, **meta_kw)
        _checkpoint(job)
        if not job.get("thumb") and media.save_thumb(d, url=src["url"]):
            _set(job, thumb=True)
        usage.set_context(job["creator"], meta["title"])
        _auto_style(job, o, d)
        span = (o["range_end"] or meta["duration"]) - (o["range_start"] or 0)
        # long videos, and styles that zoom in: only each clip's stretch is fetched (huge data savings!)
        pieces = span > LONG_VIDEO or meta["duration"] <= 0 or int(o["quality"]) > 1080
        if not pieces:  # shorter video: fetch all of it in the background while the audio is worked on
            video = fetch.submit(media.download, src["url"], d, int(o["quality"]))
        can_reuse_offset = (not o.get("range_start")) or ("audio_offset" in job)
        reuse_wav = resume_requested and can_reuse_offset and _valid_audio_wav(wav, float(span or 0.0))
        if reuse_wav:
            audio_offset = float(job.get("audio_offset") or 0.0)
            audio_file = wav
            notes.append("Reused validated audio.wav on resume")
        else:
            seen = [-1.0]

            def got(p):                       # the bar moves in whole percents: no need to save the file a hundred times a second
                if p - seen[0] >= 0.01 or p >= 1:
                    seen[0] = p
                    nxt = 0.03 + 0.1 * p
                    _set(job, progress=max(float(job.get("progress") or 0.0), nxt) if resuming else nxt)

            try:
                audio_file, audio_offset = media.download_audio_range(src["url"], d, o.get("range_start") or 0, o.get("range_end"), got)
            except Exception as e:  # noqa: BLE001
                if video is None:
                    raise
                notes.append(f"Audio download failed ({str(e)[-80:]}), using video file instead")
                audio_file = video.result()
                audio_offset = 0.0
                audio_from_video = True
            job["audio_offset"] = audio_offset
    else:
        pieces, audio_file = False, Path(src["path"])
        info = media.probe(audio_file)
        if info["duration"] > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That video is longer than {config.MAX_VIDEO_HOURS:g} hours, which is the limit.")
        _set(job, source_path=str(audio_file), width=info["width"], height=info["height"], duration=info["duration"])
        if not job.get("thumb") and media.save_thumb(d, video=audio_file):
            _set(job, thumb=True)
        _auto_style(job, o, d, video=audio_file)
        reuse_wav = resume_requested and _valid_audio_wav(wav, float(info["duration"] or 0.0))
        if reuse_wav:
            notes.append("Reused validated audio.wav on resume")
    if not reuse_wav:
        media.extract_audio(audio_file, wav)
    audio = media.open_audio(wav)
    try:
        if src["type"] == "url" and not audio_from_video and not reuse_wav:
            audio_file.unlink(missing_ok=True)
        if not job["duration"]:
            job["duration"] = len(audio) / 16000
        if audio_offset > 0:
            # Pad silence prefix for [0..audio_offset] or map lo/hi cleanly to the downloaded slice
            lo = 0
            hi = len(audio)
        else:
            lo = int((o["range_start"] or 0) * 16000)
            hi = min(len(audio), int(o["range_end"] * 16000)) if o["range_end"] else len(audio)
        span = (hi - lo) / 16000
        db = media.loudness_per_second_range(audio, lo, hi)
        _checkpoint(job)

        vlock, vstate = threading.Lock(), {}

        def whole_video():
            """Wait for the background download once; retry it, or give up and use pieces."""
            with vlock:
                if "path" not in vstate:
                    path = None
                    try:
                        path = video.result()
                    except Exception as e:  # noqa: BLE001 - sites sometimes refuse a download
                        notes.append(f"Video download refused once ({str(e)[-80:]}), retrying")
                        try:
                            path = media.download(src["url"], d, int(o["quality"]))
                        except Exception as e2:  # noqa: BLE001
                            notes.append(f"Whole-video download failed ({str(e2)[-80:]}), fetching clip parts instead")
                    if path:
                        info = media.probe(path)
                        job.update(source_path=str(path), width=info["width"], height=info["height"])
                    vstate["path"] = path
                return vstate["path"]

        exact = {}      # clip id -> (from, to, words): our own model's words for just that clip

        began = {}       # clip id -> when work on it started
        clip_stage = {}  # clip id -> (substage: download|stt|render, substage_started_at)

        def make(clip, words_now):
            _checkpoint(job)                 # paused or ended: do not start another clip
            cid = clip["id"]
            began[cid] = time.time()
            if src["type"] == "url" and (pieces or not whole_video()):
                clip_stage[cid] = ("download", time.time())
                _fetch_piece(job, clip, audio, audio_offset=audio_offset)
                _checkpoint(job)
            # Skip the narrow clip-only STT pass when _listen() is about to transcribe the full
            # padded clip window [start - HEAR_BEFORE, end + HEAR_AFTER] for this clip.
            will_listen = not clip.get("heard") and not clip.get("version") and not clip.get("listen_error") and can_listen()
            if clip["status"] != "error" and clip.get("captions", True) and yt_model and not will_listen:
                clip_stage[cid] = ("stt", time.time())
                a0 = max(lo, int((clip["start"] - audio_offset - 1.5) * 16000))
                b0 = min(hi, int((clip["end"] - audio_offset + 1.5) * 16000))
                try:
                    base_sec = audio_offset + a0 / 16000
                    tw = [dict(w, s=round(w["s"] + base_sec, 2), e=round(w["e"] + base_sec, 2))
                          for w in transcribe.transcribe(audio[a0:b0], lang=yt_model)]
                except Exception:  # noqa: BLE001 - the clip is still made, with YouTube's words
                    tw = []
                if len(tw) >= 3:
                    exact[clip["id"]] = (audio_offset + a0 / 16000, audio_offset + b0 / 16000, tw)
                    words_now = tw
            if clip["status"] != "error":
                _checkpoint(job)             # do not start a render after Pause or End
                clip_stage[cid] = ("render", time.time())
                render_one(job, clip, words_now)

        is_android = android_bridge.is_android()
        cpus = os.cpu_count() or 4
        # Option C: Network-only overlap — keep renders=1 on Android so FFmpegKit encode/slice work
        # is strictly serialized (reinforced by FFmpegBridge.ffmpegLock on Kotlin side).
        renders = ThreadPoolExecutor(1, thread_name_prefix="render") if is_android else ThreadPoolExecutor(max(2, min(6, cpus // 3)))
        futures = []
        # Android checkpoints ~5 min blocks on videos >8 min; desktop keeps 10m / 20m timing.
        block_sec = 5 * 60 if is_android else BLOCK
        prog_from = 8 * 60 if is_android else PROGRESSIVE_FROM
        step = block_sec * 16000 if span > prog_from else hi - lo
        blocks = [(x, min(hi, x + step)) for x in range(lo, hi, step)] or [(lo, hi)]
        words, tokens, model = [], 0, None
        done_blocks = 0
        saved_chunks = 0
        yt = None
        if src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"]) and not forcing:
            try:
                yt = media.youtube_words(src["url"])
            except Exception:  # noqa: BLE001 - no transcript to borrow: ours is written as usual
                yt = None
            if yt and not _covers(yt[0], lo / 16000, hi / 16000):
                yt = None
            job["transcript_from"] = "youtube" if yt else "own"
        # The language spoken decides the captions: YouTube's word for it when its transcript is used, else the choice
        # made. ("Clip anyway" keeps what the first run found.)
        if not forcing:
            job["lang"] = yt[1] if yt else speech
        # A clip found with YouTube's transcript gets its on-screen words from our own speech model (cloud STT on Android
        # works for any language so YouTube's lagged captions never stay out of sync).
        yt_code = (yt[1].lower().split("-")[0] if yt else "")
        yt_model = (yt_code or "auto") if (yt and is_android) else (yt_code if fetch_model.known(yt_code) and (yt_code == fetch_model.DEFAULT or fetch_model.ready(yt_code)) else "")
        if not yt and not forcing and speech != fetch_model.DEFAULT and not transcribe.REMOTE and not fetch_model.ready(speech):
            if fetch_model.state[speech]["doing"]:
                _set(job, stage=f"Waiting for the {fetch_model.label(speech)} speech model to finish downloading", step="video")
            fetch_model.ensure(speech, start=False)      # waits for a download already running, else says what to do
        if forcing:
            words = _load_words_checkpoint(d)
        elif not resuming:
            shutil.rmtree(_words_chunk_dir(d), ignore_errors=True)
        if resuming:
            saved_chunks = min(_saved_chunk_count(d), len(blocks))
            done_blocks = min(int(job.get("done_blocks", 0)), len(blocks))
            if saved_chunks > done_blocks:
                # Killed after _write_words_chunk(d, bi) and before job["done_blocks"] = bi + 1 was saved:
                # keep done_blocks for AI clip-finding replay, but reuse saved transcript chunks without re-transcribing.
                notes.append(f"Recovered {saved_chunks} saved transcript chunk(s) (done_blocks={done_blocks})")
            words = _load_words_checkpoint(d, max_blocks=done_blocks)
            if not _has_words(d):
                done_blocks = 0
                saved_chunks = 0
            tokens, model = int((job.get("ai") or {}).get("tokens", 0)), (job.get("ai") or {}).get("model")
            if done_blocks < len(blocks):     # words past the last finished part are transcribed again
                cut = (blocks[done_blocks][0] / 16000) + audio_offset
                words = [w for w in words if w["s"] < cut]
            for c in job["clips"]:            # clips found before the restart that were not finished yet
                if c.get("status") not in ("done", "error", "dropped"):
                    c["status"] = "queued"
                    cw = _words_for_clip(words, c)
                    futures.append((renders.submit(ctx.bind(make), c, cw), c))
            save(job)
        # Option C: Allow ahead=1 strictly for pure-network AI/Groq HTTP calls overlapping the active render.
        # On Android, network_only=True prevents the ahead thread from ever invoking FFmpegKit.
        ahead = ThreadPoolExecutor(1, thread_name_prefix="ahead") if is_android else ThreadPoolExecutor(2, thread_name_prefix="ahead")
        heard, now_on = {}, [done_blocks]

        def hear(i):
            if i < len(blocks) and i >= done_blocks and i not in heard:
                a_, b_ = blocks[i]
                last = [0.0]

                def tp(p, i=i, a_=a_, b_=b_):
                    if now_on[0] == i and p - last[0] > 0.05:      # only the part being shown moves the bar
                        last[0] = p
                        _set(job, progress=max(job["progress"], 0.14 + 0.78 * ((a_ - lo) + p * (b_ - a_)) / max(1, hi - lo)))
                heard[i] = ahead.submit(ctx.bind(transcribe.transcribe), audio[a_:b_], tp, speech, network_only=is_android)

        # The ad breaks and static screens of the whole video, found once. It reads the video end to end,
        # so it is done here rather than for each clip, and only when asked for.
        statics = quality.static_ranges(job.get("source_path") or "") if config.SKIP_STATIC else []
        spare = []
        if o.get("auto_count"):
            if not job.get("auto_n"):
                job["auto_n"] = max(3, min(20, round(sum(b - a for a, b in blocks) / 16000 / 240)))
                save(job)
            o["max_clips"] = job["auto_n"]
        if o.get("ask") and "ask_count" not in job:
            try:
                usage.set_context(job.get("creator"), job.get("title") or "")
                job["ask_count"] = brain.ask_count(o["ask"])
            except Exception:  # noqa: BLE001
                job["ask_count"] = None
            if job["ask_count"]:
                o["max_clips"] = min(int(o["max_clips"]), job["ask_count"])
            save(job)
        for bi, (a, b) in enumerate(blocks):
            if bi < done_blocks:
                continue                      # transcribed and checked by the AI before the restart
            _checkpoint(job)                  # paused or ended: stop between parts, never mid-file
            shift = (a / 16000) + audio_offset
            b_sec = shift + (b - a) / 16000
            where = f" (minute {round((a - lo) / 16000 / 60)} of {round(span / 60)})" if len(blocks) > 1 else ""
            reused_chunk = None
            if resuming and not forcing and bi < saved_chunks:
                reused_chunk = _load_words_chunk(d, bi)
            if forcing:
                _set(job, stage="Looking closely for the best moments" + where, step="moments")
                bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in words if shift <= w["s"] < b_sec]
            elif reused_chunk is not None:
                _set(job, stage="Reading saved transcript" + where, step="words")
                bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in reused_chunk]
            elif yt:
                _set(job, stage="Reading the transcript" + where, step="words")
                bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in yt[0] if shift <= w["s"] < b_sec]
            else:
                _set(job, stage="Writing the transcript" + where, step="words")
                now_on[0] = bi
                hear(bi)
                hear(bi + 1)
                bw = heard.pop(bi).result()
            _checkpoint(job)
            _set(job, progress=max(job["progress"], 0.14 + 0.78 * (b - lo) / max(1, hi - lo)))
            if not forcing:
                if reused_chunk is not None:
                    words.extend(reused_chunk)
                else:
                    shifted = [dict(w, s=round(w["s"] + shift, 2), e=round(w["e"] + shift, 2)) for w in bw]
                    words.extend(shifted)
                    _write_words_chunk(d, bi, shifted)
            _set(job, stage=("Looking closely for the best moments" if forcing else "Finding the best moments") + where, step="moments", word_count=len(words))
            left = int(o["max_clips"]) - len(job["clips"])
            if left <= 0 or len(bw) < 8:
                job["done_blocks"] = bi + 1
                save(job)
                continue
            quota = max(1, math.ceil(left / (len(blocks) - bi)))
            s0 = int((a - lo) / 16000)
            _checkpoint(job)
            try:
                found, ai = brain.find_clips(bw, db[s0: s0 + int((b - a) / 16000) + 1], (b - a) / 16000, job["title"],
                                             job["uploader"], quota, int(o["min_len"]), int(o["max_len"]), notes.append,
                                             game=game, force=bool(o.get("force")), focus=o.get("focus", ""), ask=o.get("ask", ""))
            except brain.NoAI as e:
                if not job["clips"]:
                    raise RuntimeError(f"No clips were made. {e}") from e
                notes.append("Part of the video was skipped because the AI stopped answering.")
                found, ai = [], {}
            _checkpoint(job)
            tokens += ai.get("tokens", 0)
            model = ai.get("model") or model
            found = _scored(o, found, ai.get("model"))
            spare += [dict(c, start=round(c["start"] + shift, 2), end=round(c["end"] + shift, 2))
                      for c in _scored(o, ai.get("spare") or [], ai.get("model"))]
            if ai.get("note"):
                notes.append(ai["note"])
            if config.ai_ready() and not ai.get("model") and bi < len(blocks) - 1:
                notes.append(f"AI check on block {bi+1} had a temporary error; skipping to subsequent blocks for AI highlights.")
                found = []
            if found and statics:
                keep = []
                for c in found:
                    a_s, b_s = c["start"] + shift, c["end"] + shift
                    inside = quality.static_overlap(a_s, b_s, statics)
                    if inside > 0.5 * max(1.0, b_s - a_s):
                        notes.append(f"A clip from {round(a_s)}s was left out: it sat in an ad break or a static screen.")
                    else:
                        keep.append(c)
                found = keep
            for c in found:
                _checkpoint(job)
                c.update(id=f"clip{len(job['clips']) + 1:02d}", start=round(c["start"] + shift, 2),
                         end=round(c["end"] + shift, 2), style=o["style"], layout=o["layout"],
                         captions=o.get("captions", True), status="queued", version=0,
                         music_mode=o.get("music_mode", "off"), music_track=o.get("music_track", ""),
                         music_volume=o.get("music_volume", 0.16))
                if o.get("look"):
                    c.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
                if o.get("hook_text"):
                    c["hook"] = o["hook_text"]
                if o.get("description_text"):
                    c["description"], c["fixed_description"] = o["description_text"], True
                else:
                    hashtags.apply(c, words, job["title"], job["uploader"], game)
                if o["layout"] == "gameplay" and face is False:
                    face = _facecam(job)
                if face:
                    c["facecam"] = face
                job["clips"].append(c)
                cw = _words_for_clip(words, c)
                futures.append((renders.submit(ctx.bind(make), c, cw), c))
            job["ai"] = {"model": model, "tokens": tokens, "note": "", "log": notes[-5:]}
            job["done_blocks"] = bi + 1
            save(job)
        if o.get("ask") and not job["clips"] and spare:
            job["ask_result"] = "none"
            taken = []
            for c in sorted(spare, key=lambda c: -c.get("score", 0)):
                if len(taken) >= int(o["max_clips"]) or any(c["start"] < t["end"] and t["start"] < c["end"] for t in taken):
                    continue
                taken.append(c)
            for c in sorted(taken, key=lambda c: c["start"]):
                c.update(id=f"clip{len(job['clips']) + 1:02d}", style=o["style"], layout=o["layout"],
                         captions=o.get("captions", True), status="queued", version=0,
                         music_mode=o.get("music_mode", "off"), music_track=o.get("music_track", ""),
                         music_volume=o.get("music_volume", 0.16))
                if o.get("look"):
                    c.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
                if o.get("hook_text"):
                    c["hook"] = o["hook_text"]
                if o.get("description_text"):
                    c["description"], c["fixed_description"] = o["description_text"], True
                else:
                    hashtags.apply(c, words, job["title"], job["uploader"], game)
                job["clips"].append(c)
                cw = _words_for_clip(words, c)
                futures.append((renders.submit(ctx.bind(make), c, cw), c))
            save(job)
        elif o.get("ask") and job["clips"]:
            job["ask_result"] = "matched"
        if futures:
            _set(job, stage="Finishing the clips", step="clips", progress=max(job["progress"], 0.92))
        if renders is not None:
            _wait_for_clips(job, futures, began, renders._max_workers, clip_stage=clip_stage)
        if exact:
            for a_s, b_s, tw in exact.values():
                words = [w for w in words if not a_s <= w["s"] < b_s] + tw
            words.sort(key=lambda w: w["s"])
        if not forcing or exact:
            _flush_words(d, words)
        if renders is not None:
            renders.shutdown(wait=False)
        if ahead is not None:
            ahead.shutdown(wait=False)
        fetch.shutdown(wait=False)
        o.pop("force", None)
        clips = [c for c in job["clips"] if c.get("status") != "dropped"]
        done_clips = [c for c in clips if c.get("status") == "done"]
        err_clips = [c for c in clips if c.get("status") == "error"]
        if not clips:
            job["empty_since"] = time.time()
        job["ai"] = {"model": model, "tokens": tokens, "log": notes[-5:], "note": ""}
        if done_clips:
            stage = "Done"
        elif err_clips:
            stage = f"Finished with {len(err_clips)} failed clip{'s' if len(err_clips) != 1 else ''}"
        elif o.get("min_score"):
            stage = f"Done, but no moment scored {o['min_score']} or higher"
        else:
            stage = "Done, but nothing clip-worthy was found"
        with _lock:
            _control.pop(job["id"], None)
        if forcing and not clips:
            stage = "Done, but there was no speech to clip"
        _set(job, status="done", step="done", stage=stage, progress=1.0, took=round(time.time() - t0),
             finished=time.time(), done_at=round(time.time()))
        pxlog.log("info" if not err_clips else "warn", "clips", "job_finished",
                  "ok" if done_clips else "partial_or_failed",
                  job_id=job["id"], stage=stage, duration_ms=int((time.time() - t0) * 1000),
                  context={"done": len(done_clips), "errors": len(err_clips), "model": model or "none"})
        # Every clip is made: this is the moment Auto Upload queues the finished Shorts, all together.
        for fn in on_job_ready:
            try:
                fn(job)
            except Exception:  # noqa: BLE001 - a posting problem must never mark the video as failed
                traceback.print_exc()
        try:
            from . import notices
            name = job.get("title") or job["source"].get("name") or "your video"
            if done_clips:
                n_title = f"{len(done_clips)} clip{'s' if len(done_clips) != 1 else ''} ready"
                n_err = False
            elif err_clips:
                n_title = f"Could not make {len(err_clips)} clip{'s' if len(err_clips) != 1 else ''}"
                n_err = True
            else:
                n_title = "Nothing clip-worthy found"
                n_err = False
            notices.add(job.get("user"), "clips", n_title, name,
                        f"/app/creators/{job['creator']}" if job.get("creator") else "/app/videos")
            if android_bridge.is_android() and (done_clips or err_clips):
                android_bridge.notify_done(n_title, name, job_id=job["id"], is_error=n_err)
                android_bridge.update_notification("PeakExe is ready")
        except Exception:  # noqa: BLE001
            pass
        creators.log(job["creator"], f"Video finished with {len(clips)} clips in {round(time.time() - t0)}s: {job['title']}")
        # Tidying up comes after "ready": the clips are done and announced the moment the last one is made, and only
        # then is the whole video cut down to each clip's own stretch (which can take a while on a long video).
        try:
            slim(job, audio)                 # only the clips are kept from here on (only with PEAKCUT_TIDY=1)
        except Exception:  # noqa: BLE001 - the video is done either way; housekeeping tries again later
            traceback.print_exc()
    finally:
        audio.close()
        wav.unlink(missing_ok=True)
        fetch.shutdown(wait=False)
    del audio


def _worker(quick_only=False):
    while True:
        kind, a, cid = _q.get(quick_only)
        if kind == "fn":
            try:
                a()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            continue
        job = _jobs.get(a)
        if not job:
            if kind == "job":
                _q.done(a)
            continue
        if kind == "job":
            with _lock:
                if a in _claimed or job.get("status") not in ("queued", "running"):
                    job = None                       # paused, stopped, or already being worked on
                else:
                    _claimed.add(a)
            if job is None:
                _q.done()
                continue
        token = ctx._uid.set(job["user"])  # everything this job does runs as its owner
        try:
            if kind == "job":
                _run_job(job)
            else:
                clip = next(c for c in job["clips"] if c["id"] == cid)
                try:
                    words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    words = []          # no transcript kept: the clip is made without one
                srcf = clip.get("src") or job.get("source_path") or ""
                if (job.get("source") or {}).get("type") == "url" and not (srcf and Path(srcf).is_file()):
                    # its stretch of the video is not here (its first try failed, or the video was tidied away):
                    # fetched again, cut at exactly the asked time
                    import array
                    clip.pop("src", None)
                    _fetch_piece(job, clip, array.array("h"))
                    if clip.get("status") == "error":
                        save(job)
                        continue
                render_one(job, clip, words)
        except _Halt as h:
            try:
                if h.action == "pause":
                    _mark_paused(job)
                    creators.log(job["creator"], f"Video paused by you: {job['title']}")
                else:
                    _mark_stopped(job)
                    creators.log(job["creator"], f"Video ended by you: {job['title']}")
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        except Cancelled:
            for c in job["clips"]:
                if c.get("status") in ("queued", "rendering"):
                    c.update(status="dropped", error=None)        # not made: gone, not shown as a failed clip
            _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
        except Exception as e:  # noqa: BLE001
            (Path(job["dir"]) / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
            pxlog.log_exc("clips", "job_worker" if kind == "job" else "clip_worker", e, level="critical", job_id=a, stage=job.get("stage") or "")
            if kind == "job":
                with _lock:
                    _control.pop(a, None)
                for c in job["clips"]:
                    if c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error="The video stopped before this clip was made.")
                _set(job, status="error", error=safe.friendly(e), stage="Stopped", finished=time.time())
                creators.log(job["creator"], f"Video failed: {safe.friendly(e)[:200]}")
                if android_bridge.is_android():
                    android_bridge.notify_done("Video failed", safe.friendly(e, 140), job_id=a, is_error=True)
                    android_bridge.update_notification("PeakExe is ready")
        finally:
            ctx._uid.reset(token)
            if kind == "job":
                with _lock:
                    _claimed.discard(a)
                _q.done(a)


def _pick_up_after_restart():
    """Videos and single clips that were being made when the server stopped: queued again, oldest first."""
    waiting = sorted((j for j in all_jobs() if j.get("status") == "queued" and j.get("resume")), key=lambda j: j["created"])
    for j in waiting:
        _q.put(("job", j["id"], None), user=j["user"])
    for j in all_jobs():
        for cid in j.pop("remake", []):
            _q.put(("clip", j["id"], cid))
        if j.get("status") == "done":
            save(j)


def start():
    load.start()
    load_all()
    _pick_up_after_restart()
    for _ in range(max(1, config.JOB_WORKERS)):
        threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_worker, args=(True,), daemon=True).start()   # re-making a single clip never waits behind whole videos
    for _ in range(max(1, config.LIVE_RENDER_WORKERS)):
        threading.Thread(target=_live_worker, daemon=True).start()
    threading.Thread(target=_housekeeping_loop, daemon=True).start()
    threading.Thread(target=_expire_loop, daemon=True).start()


# ---------------------------------------------------------------- Studio (studio/clipstudio.py) & Interactive tools
_layering, _layer_lock = set(), threading.Lock()
_LAYER_SLOTS = threading.BoundedSemaphore(2)


def _clip_of(jid, cid):
    job = _jobs.get(jid)
    return job, next((c for c in (job or {}).get("clips", []) if c["id"] == cid), None)


def layer_key(clip):
    look = clip.get("look") if isinstance(clip.get("look"), dict) else {}
    pic = {k: look.get(k) for k in ("layout", "cam", "cam_src", "cam_style", "game_src", "video")}
    return [round(clip["start"], 2), round(clip["end"], 2), clip.get("template"), json.dumps(pic, sort_keys=True), "L2"]


def layers_ready(job, clip) -> bool:
    lay = clip.get("layers") or {}
    return bool(lay.get("file")) and lay.get("key") == layer_key(clip) and (Path(job["dir"]) / "clips" / lay["file"]).is_file()


def _drawn_words(job, clip) -> list:
    a, b = clip["start"], clip["end"]
    inside = lambda ws: [w for w in ws if a - 0.3 <= w["s"] < b]                                  # noqa: E731
    span = [round(a, 2), round(b, 2), "en2"]
    tf = clip.get("trans_for") or []
    if clip.get("trans_words") and tf[:2] == span[:2]:
        return inside(clip["trans_words"])
    heard = clip.get("heard")
    if heard and heard["a"] - 0.5 <= a and b <= heard["b"] + 0.5:
        return inside(heard["words"])
    if clip.get("fixed_words") and clip.get("fixed_for") == span:
        return inside(clip["fixed_words"])
    f = Path(job["dir"]) / "words.json"
    return inside(json.loads(f.read_text(encoding="utf-8"))) if f.is_file() else []


def _draw_layer(job, clip, progress=lambda p: None):
    d = Path(job["dir"]) / "clips"
    off = clip.get("src_offset", 0.0)
    src = Path(clip["src"]) if clip.get("src") else Path(job.get("source_path") or "")
    if not src.is_file():
        raise RuntimeError("The original video is no longer kept, so this clip's captions and heading can't be edited.")
    lk = templates.clean_look(clip["look"]) if isinstance(clip.get("look"), dict) else \
        templates.legacy(clip.get("style") if clip.get("style") in render.STYLES else "bounce",
                         clip.get("layout") if clip.get("layout") in render.LAYOUTS else "blur")
    plain = {**lk, "cap": {**lk["cap"], "show": False}, "hook": {**lk["hook"], "show": False}, "frame": None}
    a, b = max(0.0, clip["start"] - off), clip["end"] - off
    local = dict(clip, start=a, end=b, hook="", look=plain, title="", description="")
    who = creators.get(job["creator"]) if job.get("creator") else None
    extras = {}
    if lk.get("cam"):
        box = lk.get("cam_src") or _cam_box(job, who, src)
        if box:
            extras["cam"] = box
    info = media.probe(src)
    progress(0.15)
    name = f"{clip['id']}-rawdraw"
    out = render.render_clip(src, d, name, local, [], info["width"], info["height"], extras)
    raw_f = d / f"{clip['id']}-raw.mp4"
    (d / out["file"]).replace(raw_f)
    for x in (".jpg", ".ass"):
        (d / f"{name}{x}").unlink(missing_ok=True)
    ws = _drawn_words(job, clip)
    text = " ".join(w["w"] for w in ws)
    tf = clip.get("trans_for") or []
    if tf[-1:] in (["ur"], ["hi"]):
        script = tf[-1]
    elif tf[-1:] == ["ru"] or roman.has_cyrillic(text):
        script = "ru"
    else:
        ws = roman.words(ws)
        script = "vi" if re.search(r"[ăâđêôơưĂÂĐÊÔƠƯ\u1EA0-\u1EF9]", text) else ""
    s0 = clip["start"]
    clip["layers"] = {"file": raw_f.name, "key": layer_key(clip), "hook_y": out.get("hook_y"),
                      "cap_y": out.get("cap_y"), "script": script,
                      "words": [{"w": w["w"], "s": round(max(0.0, w["s"] - s0), 3), "e": round(w["e"] - s0, 3)} for w in ws]}


def request_layers(jid, cid) -> str:
    job, clip = _clip_of(jid, cid)
    if not clip or clip.get("status") != "done":
        return "no"
    if layers_ready(job, clip):
        return "ready"
    if not (clip.get("src") and Path(clip["src"]).is_file()) and not (job.get("source_path") and Path(job["source_path"]).is_file()):
        return "no"
    key = (jid, cid)
    with _layer_lock:
        if key in _layering:
            return "making"
        _layering.add(key)
    clip["layer_prog"] = {"p": 0.02, "step": "Drawing the video"}

    def work():
        try:
            with _LAYER_SLOTS, ctx.as_user(job["user"]):
                _draw_layer(job, clip, lambda p: clip.__setitem__("layer_prog", {"p": p, "step": "Drawing the video"}))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            clip.pop("layer_prog", None)
            with _layer_lock:
                _layering.discard(key)
            save(job)
    threading.Thread(target=work, daemon=True, name=f"layers-{cid}").start()
    return "making"


def layer_prog(jid, cid) -> dict:
    _job, clip = _clip_of(jid, cid)
    return dict((clip or {}).get("layer_prog") or {"p": 0.02, "step": ""})


def campaign_extras(job) -> dict:
    if not job:
        return {}
    try:
        who = creators.get(job["creator"]) if job.get("creator") else None
        return creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else {}
    except Exception:  # noqa: BLE001
        return {}


def layers_info(jid, cid) -> dict:
    job, clip = _clip_of(jid, cid)
    lay = (clip or {}).get("layers") or {}
    ex = campaign_extras(job)
    lg = ex.get("logo") if ex.get("logo") and Path(ex["logo"].get("path", "")).is_file() else None
    camp = {**({"logo": {"pos": lg.get("pos"), "size": lg.get("size"), "box": lg.get("box"), "ext": Path(lg["path"]).suffix.lower()}} if lg else {}),
            **({"note": ex["note"], "note_box": ex.get("note_box")} if ex.get("note") else {})}
    return {"file": lay.get("file"), "hook_y": lay.get("hook_y"), "cap_y": lay.get("cap_y"),
            "words": lay.get("words") or [], "words_made": lay.get("words") or [],
            "hook_edit": {}, "campaign": camp}


def studio_look(clip, lay) -> bool:
    lk = templates.clean_look(clip.get("look")) if isinstance(clip.get("look"), dict) else None
    if not lk or not isinstance(lay, dict) or not any(k in lay for k in ("cap", "hook_style", "frame", "game_src")):
        return False
    new_look = templates.clean_look({**lk, "cap": {**lk["cap"], **(lay.get("cap") or {})},
                                     "hook": {**lk["hook"], **(lay.get("hook_style") or {})},
                                     **({"frame": lay["frame"]} if "frame" in lay else {}),
                                     **({"game_src": lay["game_src"]} if "game_src" in lay else {})})
    if new_look == lk:
        return False
    clip["look"] = new_look
    return True


def _studio_layer(job, clip):
    if (clip.get("studio") or {}).get("over") and not layers_ready(job, clip):
        _draw_layer(job, clip)


def studio_export(jid, cid, settings):
    job, clip = _clip_of(jid, cid)
    if not clip:
        raise ValueError("That clip isn't there any more.")
    from . import clipstudio
    st = dict(clip.get("studio") or {})
    for k in clipstudio.SETTINGS:
        st.pop(k, None)
    st.update(clipstudio.clean(settings, clip))
    clip["studio"] = st
    clip["status"] = "rendering"
    clip.pop("studio_error", None)
    save(job)

    def work():
        with ctx.as_user(job["user"]):
            try:
                with _LAYER_SLOTS:
                    _studio_layer(job, clip)
                    clipstudio.apply(job, clip)
                if android_bridge.is_android() and clip.get("file"):
                    try:
                        android_bridge.save_to_gallery(str(Path(job["dir"]) / "clips" / clip["file"]),
                                                       clip.get("title") or clip["id"])
                    except Exception:
                        pass
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                clip["studio_error"] = safe.friendly(e, 300)
            clip.update(status="done", version=clip.get("version", 0) + 1, done_at=time.time())
            save(job)
    threading.Thread(target=work, daemon=True, name=f"studio-{cid}").start()
    return job


LIVE_ASK_MAX = 200


def set_live_ask(jid, text):
    job = _jobs.get(jid)
    if not job or job.get("kind") != "live":
        raise ValueError("That's not a live recording.")
    job.setdefault("options", {})["ask"] = " ".join(str(text or "").split())[:LIVE_ASK_MAX]
    save(job)
    return job


def add_range(jid, a, b, hook=""):
    job = _jobs.get(jid)
    if not job or job.get("kind") == "live":
        raise ValueError("This isn't a video that can be clipped by hand here.")
    if job.get("status") != "done":
        raise ValueError("Wait until this video is ready, then mark your clip.")
    dur = float(job.get("duration") or 0)
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        raise ValueError("Those times aren't valid.")
    if not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError("Those times aren't valid.")
    a, b = max(0.0, min(a, b)), min(dur or max(a, b), max(a, b))
    if b - a < 3:
        raise ValueError("Mark at least 3 seconds.")
    if b - a > 10800:
        raise ValueError("A clip can be 3 hours at most.")
    d = Path(job["dir"])
    piece = None
    if not _sole_source(job) and (job.get("source") or {}).get("type") != "url":
        piece = next((c for c in job["clips"] if c.get("src") and Path(c["src"]).is_file() and c.get("src_offset") is not None
                      and float(c["src_offset"]) - 0.5 <= a and b <= float(c.get("src_end") or c["end"]) + 0.5), None)
        if not piece:
            raise ValueError("This part can't be clipped: the original video is no longer here. Mark inside one of your clips.")
        a, b = max(a, float(piece["src_offset"])), min(b, float(piece.get("src_end") or piece["end"]))
        if b - a < 3:
            raise ValueError("Mark at least 3 seconds.")
    if sum(1 for c in job["clips"] if c.get("status") in ("queued", "rendering")) >= 5:
        raise ValueError("5 clips of this video are being made already. Wait for one to finish.")
    o = job.get("options") or {}
    try:
        words = json.loads((d / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        words = []
    text = " ".join(w["w"] for w in words if a <= w["s"] <= b)
    name = (" ".join(text.split()[:8]) + "...") if text.strip() else (job.get("title") or "Hand-made clip")
    heading = " ".join(str(hook or "").split())[:80]
    n = len(job["clips"]) + 1
    while any(c["id"] == f"clip{n:02d}" for c in job["clips"]):
        n += 1
    clip = {"id": f"clip{n:02d}", "start": round(a, 2), "end": round(b, 2), "score": 0, "category": "other",
            "hook": (heading or name)[:80], "title": name[:100], "description": "", "hashtags": [], "highlight_words": [],
            "reason": "Clipped by hand.", "asked": True, "hand": True, "style": o.get("style") or DEFAULTS["style"],
            "layout": o.get("layout") or DEFAULTS["layout"], "captions": o.get("captions", True),
            "music_mode": o.get("music_mode", "off"), "music_track": o.get("music_track", ""),
            "music_volume": o.get("music_volume", 0.16),
            "status": "queued", "version": 0, "made_at": time.time()}
    if o.get("look"):
        clip.update(look=o["look"], template=o.get("template", "") if o.get("template") != templates.AUTO_ID else "")
    if o.get("hook_text") and not heading:
        clip["hook"] = o["hook_text"]
    if piece:
        clip.update(src=piece["src"], src_offset=piece["src_offset"], src_end=piece.get("src_end") or piece["end"])
    with _lock:
        job["clips"].append(clip)
        job["step"] = "clips"
    save(job)

    def write():
        try:
            usage.set_context(job.get("creator"), job.get("title") or "")
            got = brain.describe(text, job.get("title") or "", job.get("uploader") or "")
            for k in ("title", "description", "hashtags", "category"):
                if got.get(k):
                    clip[k] = got[k]
            if not heading and not o.get("hook_text") and got.get("hook"):
                clip["hook"] = got["hook"]
            save(job)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    if text.strip():
        threading.Thread(target=ctx.bind(write), daemon=True).start()
    _q.put(("clip", jid, clip["id"]))
    return clip["id"]


def storyboard(job) -> dict:
    if job.get("sb") or job.get("kind") == "live" or job.get("status") != "done":
        return job.get("sb") or {}
    src_file = _sole_source(job)
    if not src_file or job.get("sb_tried"):
        return {}
    job["sb_tried"] = True
    try:
        job["sb"] = media.mosaics(src_file, Path(job["dir"]) / "sb", float(job.get("duration") or media.probe(src_file)["duration"]))
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    save(job)
    return job.get("sb") or {}


def kept(job) -> dict:
    has_src = _sole_source(job) is not None
    whole = has_src or ((job.get("source") or {}).get("type") == "url" and not job.get("video_deleted"))
    parts = sorted([round(float(c["src_offset"]), 2), round(float(c.get("src_end") or c["end"]), 2)]
                   for c in job.get("clips", []) if c.get("src") and Path(c["src"]).is_file() and c.get("src_offset") is not None)
    g = gone_at(job)
    return {"whole": whole, "parts": parts, "here": has_src, "tidy": tidies_sources(),
            "until": round(g) if g else None}
