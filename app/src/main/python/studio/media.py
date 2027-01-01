"""Getting video in: link download, probing, audio extraction, loudness."""
import array
import json
import math
import re
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path

from . import android_bridge, config, pxlog

_SECTION_LOCK = __import__("threading").Lock()
_JOB_DL_LOCKS: dict[str, object] = {}
_SECTION_DIRECT_FAILED: set[str] = set()


def _scrub_urls(text: str) -> str:
    """Redact signed URLs and query blobs from ffmpeg errors so diagnostics keep the real error reason."""
    s = re.sub(r"https?://\S+", "[url]", text or "")
    s = re.sub(
        r"(?:^|\S*[&?\"'\s])(?:ui|spc|mime|vprv|rqh|svpuc|initcwndbps|lsparams|lsig|expire|bui|sig|signature|itag|clen|txp|pot)=\S*",
        "[signed-url]",
        s,
    )
    s = re.sub(r"(\[signed-url\]\s*)+", "[signed-url] ", s)
    return s.strip()


_CODEC_ERR_TOKENS = (
    "mediacodec",
    "encoder",
    "decoder",
    "hwaccel",
    "initialize",
    "initializing",
    "unsupported",
    "invalid argument",
    "color format",
    "configure",
    "codec",
    "omx",
    "c2.",
    "not divisible",
    "resource",
    "conversion failed",
    "error while opening",
)


def _is_codec_error(msg: str) -> bool:
    low = (msg or "").lower()
    return any(tok in low for tok in _CODEC_ERR_TOKENS)


def _dl_lock(job_dir: Path):
    import threading
    key = str(job_dir)
    with _SECTION_LOCK:
        lk = _JOB_DL_LOCKS.get(key)
        if lk is None:
            lk = _JOB_DL_LOCKS[key] = threading.Lock()
        return lk

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---------------------------------------------------------------- when YouTube refuses this server
# YouTube sometimes refuses a server's downloads altogether ("sign in to confirm you're not a bot"). It is a
# refusal of one way of asking from one address, not of the video. So YouTube is asked in several ways, in order:
# straight from this machine; from this machine as another YouTube app (YouTube often still answers those); then
# through each address in PEAKCUT_YT_PROXIES, if you set any (optional: proxies of your own, comma-separated). A way
# that was refused is skipped for a few minutes. Only when every way is refused is the link turned away, with a
# clear message. Saved YouTube cookies (Settings, Connected apps) are sent on every way.
YT_PAUSE = 30
YT_ROUTE_REFUSED_PAUSE = 180
YT_ROUTE_PO_REFUSED_PAUSE = 900
_yt_refused_until = 0.0
_ROUTE_REFUSED_FILE = config.DATA_DIR / "yt_route_refused.json"
_ROUTE_LAST_FILE = config.DATA_DIR / "yt_route_last.txt"
_ROUTE_TLS = __import__("threading").local()
_DEFAULT_UA = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"


def _load_route_refused() -> dict:
    try:
        raw = json.loads(_ROUTE_REFUSED_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        now = time.time()
        return {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float)) and float(v) > now}
    except Exception:
        return {}


def _save_route_refused() -> None:
    try:
        now = time.time()
        live = {k: round(float(v), 1) for k, v in _ROUTE_REFUSED.items() if float(v) > now}
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        if live:
            _ROUTE_REFUSED_FILE.write_text(json.dumps(live), encoding="utf-8")
        else:
            _ROUTE_REFUSED_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _mark_route_refused(name: str, pause_s: float) -> None:
    if not name:
        return
    _ROUTE_REFUSED[name] = time.time() + max(0.0, float(pause_s))
    _save_route_refused()


def _clear_route_refused(name: str) -> None:
    if name in _ROUTE_REFUSED:
        _ROUTE_REFUSED.pop(name, None)
        _save_route_refused()


_ROUTE_REFUSED: dict = _load_route_refused()           # route name -> refused until (persisted across restarts)


def _load_route_last() -> str:
    try:
        return _ROUTE_LAST_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _save_route_last(name: str) -> None:
    global _ROUTE_LAST
    _clear_route_refused(name)
    if not name or _ROUTE_LAST == name:
        return
    _ROUTE_LAST = name
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _ROUTE_LAST_FILE.write_text(name, encoding="utf-8")
    except Exception:
        pass


def _clear_route_last(name: str) -> None:
    global _ROUTE_LAST
    if not name or _ROUTE_LAST != name:
        return
    _ROUTE_LAST = ""
    try:
        _ROUTE_LAST_FILE.unlink(missing_ok=True)
    except Exception:
        pass


_ROUTE_LAST = _load_route_last()      # the last route that worked: tried first next time


def _routes() -> list:
    if android_bridge.is_android():
        has_cookies = config.YT_COOKIES.is_file()
        if has_cookies:
            # Cookies are the strongest zero-sidecar workaround; try cookie-bearing routes before cookie-stripped ones.
            out = [
                ("direct", {}),
                ("web_embedded", {"extractor_args": {"youtube": {"player_client": ["web_embedded", "default"]}}}),
                ("android_vr", {"cookiefile": None, "extractor_args": {"youtube": {"player_client": ["android_vr"]}}}),
                ("ios", {"cookiefile": None, "extractor_args": {"youtube": {"player_client": ["ios"]}}}),
                ("tv_simply", {"extractor_args": {"youtube": {"player_client": ["tv_simply"]}}}),
            ]
        else:
            # Try JS-free clients first on Android (no JS runtime bundled) before web/default clients.
            out = [
                ("android_vr", {"cookiefile": None, "extractor_args": {"youtube": {"player_client": ["android_vr"]}}}),
                ("ios", {"cookiefile": None, "extractor_args": {"youtube": {"player_client": ["ios"]}}}),
                ("tv_simply", {"extractor_args": {"youtube": {"player_client": ["tv_simply"]}}}),
                ("direct", {}),
                ("web_embedded", {"extractor_args": {"youtube": {"player_client": ["web_embedded", "default"]}}}),
            ]
    else:
        out = [
            ("android_vr", {"extractor_args": {"youtube": {"player_client": ["android_vr"]}}}),
            ("android", {"extractor_args": {"youtube": {"player_client": ["android"]}}}),
            ("ios", {"extractor_args": {"youtube": {"player_client": ["ios", "tv"]}}}),
            ("tv_web", {"extractor_args": {"youtube": {"player_client": ["tv_simply", "web_safari"]}}}),
            ("mweb", {"extractor_args": {"youtube": {"player_client": ["mweb", "web"]}}}),
            ("direct", {}),
        ]
    for n, p in enumerate(config.YT_PROXIES):
        out.append((f"via{n}", {"proxy": p}))
        out.append((f"via{n}-apps", {"proxy": p, "extractor_args": {"youtube": {"player_client": ["android_vr", "ios", "tv_embedded"]}}}))
    if android_bridge.is_android() and config.YT_COOKIES.is_file():
        # Cookie-free fallback in case saved cookies cause a client mismatch
        out.append(("tv_nocookie", {"cookiefile": None, "extractor_args": {"youtube": {"player_client": ["tv_embedded", "web_safari"]}}}))
    if _ROUTE_LAST:
        out.sort(key=lambda r: r[0] != _ROUTE_LAST)
    return out


def _yt(url, work):
    """work(extra yt-dlp options) for a link. For YouTube, every route is tried in turn until one is not refused."""
    global _yt_refused_until, _ROUTE_LAST
    if not is_youtube(url):
        return work({})
    check_youtube(url)
    now = time.time()
    tried, missing, drm_hits, last_err = 0, None, 0, None
    for name, extra in _routes():
        if _ROUTE_REFUSED.get(name, 0) > now:
            continue
        tried += 1
        _ROUTE_TLS.po_token_hit = False
        try:
            try:
                got = work(extra)
            except Exception as e:  # noqa: BLE001 - one refused download is often a hiccup: once more, on fresh links
                err_s = str(e)
                po_hit = bool(getattr(_ROUTE_TLS, "po_token_hit", False)) or bool(_PO_TOKEN_ERR.search(err_s))
                if _OFFLINE_OR_DNS.search(err_s):
                    time.sleep(2)
                    try:
                        got = work(extra)
                    except Exception as e2:
                        if _OFFLINE_OR_DNS.search(str(e2)):
                            pxlog.log("warn", "download", f"yt_route_{name}", "offline_dns", error_msg=str(e2)[:160])
                            raise RuntimeError(NET_OFFLINE) from e2
                        raise
                elif po_hit or not _DATA_REFUSED.search(err_s) or _BOT_CHECK.search(err_s) or _RATE_LIMIT.search(err_s) or _RELOAD_OR_CHALLENGE.search(err_s) or "403" in err_s:
                    raise
                else:
                    time.sleep(2)
                    retry_extra = {**extra, "source_address": "0.0.0.0"} if _TLS_OR_EOF.search(err_s) else extra
                    got = work(retry_extra)
        except Exception as e:  # noqa: BLE001
            last_err = e
            msg = str(e)
            po_hit = bool(getattr(_ROUTE_TLS, "po_token_hit", False)) or bool(_PO_TOKEN_ERR.search(msg))
            if msg == NET_OFFLINE or _OFFLINE_OR_DNS.search(msg):
                raise RuntimeError(NET_OFFLINE) from e
            if _NO_PICTURE.search(msg) or _DRM_PROTECTED.search(msg):
                missing = missing or e
                _clear_route_last(name)
                if _DRM_PROTECTED.search(msg):
                    drm_hits += 1
                    pxlog.log("warn", "download", f"yt_route_{name}", "drm_protected", error_msg=_scrub_urls(msg)[:160])
                    if drm_hits >= 2:
                        raise missing
                    continue
                _mark_route_refused(name, YT_ROUTE_PO_REFUSED_PAUSE if po_hit else max(YT_PAUSE, 120))
                pxlog.log("warn", "download", f"yt_route_{name}", "retry_next", error_msg=_scrub_urls(msg)[:160])
                continue
            if _RATE_LIMIT.search(msg):
                _clear_route_last(name)
                _mark_route_refused(name, max(YT_PAUSE, 120))
                _yt_refused_until = time.time() + max(YT_PAUSE, 120)
                pxlog.log("warn", "download", f"yt_route_{name}", "rate_limited", error_msg=_scrub_urls(msg)[:160])
                raise YouTubeBlocked(YT_RATE_LIMITED) from e
            if po_hit or _BOT_CHECK.search(msg) or _DATA_REFUSED.search(msg) or _RELOAD_OR_CHALLENGE.search(msg) or (extra.get("proxy") and _PROXY_DOWN.search(msg)):
                _clear_route_last(name)
                is_po_or_403 = po_hit or ("403" in msg)
                is_hard_block = is_po_or_403 or _BOT_CHECK.search(msg) or _RELOAD_OR_CHALLENGE.search(msg)
                pause = YT_ROUTE_PO_REFUSED_PAUSE if is_po_or_403 else (YT_ROUTE_REFUSED_PAUSE if is_hard_block else YT_PAUSE)
                _mark_route_refused(name, pause)
                pxlog.log("warn", "download", f"yt_route_{name}", "retry_next", error_msg=_scrub_urls(msg)[:160])
                continue
            raise
        _save_route_last(name)
        return got
    if missing:
        raise missing
    if last_err and _RELOAD_OR_CHALLENGE.search(str(last_err)) and not _BOT_CHECK.search(str(last_err)):
        pxlog.log("warn", "download", "yt_all_routes_challenged", "blocked", error_msg=str(last_err)[:200])
        raise YouTubeBlocked(YT_BLOCKED)
    # every way is refused right now: turn YouTube links away for a little while instead of each one waiting to fail
    _yt_refused_until = time.time() + (YT_PAUSE if tried else 60)
    raise YouTubeBlocked(YT_BLOCKED)


_PROXY_DOWN = re.compile(r"Unable to connect to proxy|ProxyError|Tunnel connection failed|Connection refused", re.I)
YT_BLOCKED = ("YouTube isn't letting Peak Exe download this video right now. Try again in a moment, upload the video file, or add YouTube cookies in Settings → YouTube.")
YT_RATE_LIMITED = ("YouTube temporarily rate-limited this connection (HTTP 429) or requested verification. Wait a few minutes, switch network/Wi-Fi, add YouTube cookies in Settings → YouTube, or upload the video file.")
NET_OFFLINE = "Network/DNS unavailable — check your internet connection and tap Retry."
_OFFLINE_OR_DNS = re.compile(
    r"No address associated with hostname|Errno 7|NameResolutionError|Temporary failure in name resolution"
    r"|Network is unreachable|ENETUNREACH|getaddrinfo failed",
    re.I,
)
_NO_PICTURE = re.compile(r"Requested format is not available|Only images are available|No video formats found", re.I)
_PO_TOKEN_ERR = re.compile(r"gvs po token|po token|po_token", re.I)
_DRM_PROTECTED = re.compile(r"DRM protected|drm_protected", re.I)
_BOT_CHECK = re.compile(r"not a bot|confirm you.?re not|sign in to confirm(?! your age)", re.I)
_RATE_LIMIT = re.compile(r"HTTP Error 429|Too Many Requests|429: Too Many", re.I)
_RELOAD_OR_CHALLENGE = re.compile(
    r"page needs to be reloaded|reload the page|UNPLAYABLE|Signature extraction|nsig extraction|n-sig|challenge|Unable to extract player|No player URL available",
    re.I,
)
# YouTube can also hand over the page and then refuse the video itself ("unable to download video data:
# HTTP Error 403: Forbidden"): that is a refusal too, so the next way is tried
_DATA_REFUSED = re.compile(
    r"HTTP Error 403|HTTP Error 429|403: Forbidden|429: Too Many|ffmpeg exited with code 8|urlopen error|IncompleteRead"
    r"|timed out|TimeoutError|ConnectionResetError|Connection aborted|RemoteDisconnected"
    r"|NameResolutionError|Temporary failure in name resolution|Network is unreachable|SSLError|EOF occurred",
    re.I,
)
_TLS_OR_EOF = re.compile(
    r"SSLError|EOF occurred|UNEXPECTED_EOF|ConnectionResetError|Connection aborted|RemoteDisconnected",
    re.I,
)


class YouTubeBlocked(RuntimeError):
    pass


def is_youtube(url: str) -> bool:
    from urllib.parse import urlparse
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host in ("youtube.com", "youtu.be") or host.endswith((".youtube.com", ".youtu.be"))


def youtube_paused() -> bool:
    return time.time() < _yt_refused_until


def check_youtube(url: str):
    """Raise YouTubeBlocked straight away if YouTube is refusing this server right now."""
    if is_youtube(url) and youtube_paused():
        raise YouTubeBlocked(YT_BLOCKED)


def note_refusal(url: str, err) -> bool:
    """Is this error YouTube refusing the server? (The routes in _yt are already tried by then.)"""
    s = str(err)
    return bool(is_youtube(url) and (_BOT_CHECK.search(s) or _RATE_LIMIT.search(s) or _DATA_REFUSED.search(s) or _RELOAD_OR_CHALLENGE.search(s)))


def clear_refusal():
    """Clear any active refusal cooldown so retries or new links run immediately."""
    global _yt_refused_until
    _yt_refused_until = 0.0
    _ROUTE_REFUSED.clear()


def site_allowed(url: str) -> bool:
    """Links are fetched by the server, so only known video sites are accepted (never arbitrary addresses)."""
    from urllib.parse import urlparse
    if not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw:
        return False
    try:
        u = urlparse(raw)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and any(host == s or host.endswith("." + s) for s in config.ALLOWED_SITES)


def run(cmd, cwd=None, timeout=3600):
    if android_bridge.is_android() and Path(str(cmd[0])).name == "ffmpeg":
        rc, out = android_bridge.run_ffmpeg(cmd, cwd=cwd)
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed: {_scrub_urls(out)[-1500:]}")
        return out
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=NO_WINDOW, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{Path(str(cmd[0])).name} took too long and was stopped.")
    if p.returncode != 0:
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed: {p.stderr[-1500:]}")
    return p.stdout


_YDL_SEEN_NOTICES: set[str] = set()


class _YdlLogger:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m):
        s = _scrub_urls(str(m or "")).strip()
        if not s:
            return
        if _PO_TOKEN_ERR.search(s):
            _ROUTE_TLS.po_token_hit = True
        for key in (
            "No supported JavaScript runtime could be found",
            "writing DASH m4a",
            "Remote end closed connection without response",
            "Failed to download m3u8 information",
            "SABR streaming",
            "Some web_safari client https formats have been skipped",
            "Some web client https formats have been skipped",
            "n challenge solving failed",
            "Signature solving failed",
            "challenge solver",
            "missing a url",
            "YouTube is forcing SABR",
        ):
            if key.lower() in s.lower():
                if key in _YDL_SEEN_NOTICES:
                    return
                _YDL_SEEN_NOTICES.add(key)
                pxlog.log("info", "download", "yt_dlp", "notice", error_msg=s[:300])
                return
        pxlog.log("warn", "download", "yt_dlp", "warning", error_msg=s[:300])
    def error(self, m):
        s = _scrub_urls(str(m or "")).strip()
        if not s:
            return
        low = s.lower()
        # Recoverable route-switch errors are retried by _yt(); demote to info unless all routes fail.
        if any(tok in low for tok in (
            "http error 403",
            "403: forbidden",
            "unable to download video data",
            "requested format is not available",
            "page needs to be reloaded",
            "signature extraction",
            "nsig extraction",
        )):
            pxlog.log("info", "download", "yt_dlp", "route_error", error_msg=s[:300])
            return
        pxlog.log("warn", "download", "yt_dlp", "error", error_msg=s[:300])


def cookie_opts() -> dict:
    """The YouTube cookies an admin saved (Settings, Connected apps), if any. yt-dlp only sends them to YouTube."""
    return {"cookiefile": str(config.YT_COOKIES)} if config.YT_COOKIES.is_file() else {}


def _ydl(opts):
    import yt_dlp
    # a channel or playlist link is answered as "a list" straight away, never walked video by video
    is_and = android_bridge.is_android()
    base = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "logger": _YdlLogger(),
        "extract_flat": "in_playlist",
        "playlistend": 1,
        "socket_timeout": 20 if is_and else 25,
        "retries": 3 if is_and else 12,
        "fragment_retries": 3 if is_and else 12,
        "file_access_retries": 3 if is_and else 8,
        "retry_sleep": 2,
        "continuedl": True,
        "buffersize": 1024 * 64,
        "concurrent_fragment_downloads": 1 if is_and else 2,
    }
    if is_and:
        base["http_chunk_size"] = 10 * 1024 * 1024
    else:
        base["remote_components"] = ["ejs:github"]
        base["js_runtimes"] = {"node": {}}
    return yt_dlp.YoutubeDL({**base, **cookie_opts(), **opts})


def _download_resilient(url: str, opts: dict, max_tries=None):
    """Download with automatic resumption and retry if a transient SSL or network drop occurs."""
    is_and = android_bridge.is_android()
    tries = max_tries if max_tries is not None else (2 if is_and else 3)
    last_exc = None
    for attempt in range(tries):
        cur_opts = dict(opts)
        if attempt > 0:
            # Fall back to single-threaded sequential download (and IPv4 on TLS/EOF drops)
            cur_opts["concurrent_fragment_downloads"] = 1
            cur_opts["socket_timeout"] = 25 if is_and else 45
            if last_exc and _TLS_OR_EOF.search(str(last_exc)):
                cur_opts["source_address"] = "0.0.0.0"
            time.sleep(2 * attempt)
        try:
            with _youtube_guard(url), _ydl(cur_opts) as ydl:
                ydl.download([url])
            return
        except YouTubeBlocked:
            raise
        except Exception as e:
            last_exc = e
            err_msg = str(e)
            if _OFFLINE_OR_DNS.search(err_msg) or "sign in to confirm" in err_msg.lower() or "bot" in err_msg.lower():
                raise
    if last_exc:
        raise last_exc


def _video_format(height):
    h = max(360, min(int(height or 720), 2160))
    # Strictly respect requested height (480p/720p/1080p) to save mobile data.
    return (
        f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a][abr<=128]"
        f"/bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]"
        f"/bv*[height<={h}]+ba"
        f"/bestvideo[height<={h}]+bestaudio"
        f"/b[height<={h}][ext=mp4]/b[height<={h}]"
    )


def _biggest(job_dir: Path, stem: str) -> Path:
    files = sorted((p for p in job_dir.glob(stem + ".*") if p.suffix not in (".part", ".ytdl")),
                   key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("Download finished but no file was produced.")
    return files[0]


def info(url: str) -> dict:
    """Title, channel and length, without downloading anything."""
    def work(x):
        with _ydl(x) as ydl:
            return ydl.extract_info(url, download=False)
    i = _yt(url, work)
    return {"title": i.get("title") or "", "uploader": i.get("uploader") or i.get("channel") or "",
            "duration": float(i.get("duration") or 0), "is_live": bool(i.get("is_live")),
            "thumbnail": i.get("thumbnail") or "", "kind": i.get("_type") or "video"}


def youtube_words(url: str):
    """YouTube's own transcript of a video, word by word: ([{'w', 's', 'e'}, ...], language), or None if the video
    has none. Only the transcript in the language that was spoken is used, never a translation."""
    if not is_youtube(url):
        return None
    import json
    def work(x):
        with _ydl(x) as ydl:
            i = ydl.extract_info(url, download=False)
            auto = i.get("automatic_captions") or {}
            # the track in the language that was spoken: never YouTube's translation of it into English
            lang = str(i.get("language") or "").strip().lower()
            base = lang.split("-")[0] if lang else ""
            candidates = [f"{lang}-orig", lang, f"{base}-orig", base]
            key = next((c for c in candidates if c and c in auto), None)
            if not key:
                key = next((k for k in auto if k.endswith("-orig")), None)
            track = next((f for f in auto.get(key) or [] if f.get("ext") == "json3" and f.get("url")), None) if key else None
            if not track:
                return None
            return ydl.urlopen(track["url"]).read(40_000_000), key
    got = _yt(url, work)
    if not got:
        return None
    raw, key = got
    return _caption_words(json.loads(raw)), key.replace("-orig", "")


def youtube_english_words(url: str):
    """YouTube's English captions of a video spoken in another language: ones a person wrote if there are any,
    otherwise YouTube's own translation of its transcript. Word list like youtube_words, or None."""
    if not is_youtube(url):
        return None
    import json
    def work(x):
        with _ydl(x) as ydl:
            i = ydl.extract_info(url, download=False)
            tracks = []
            for group in (i.get("subtitles") or {}, i.get("automatic_captions") or {}):
                for k in ("en", "en-US", "en-GB"):
                    tracks.append(next((f for f in group.get(k) or [] if f.get("ext") == "json3" and f.get("url")), None))
            track = next((t for t in tracks if t), None)
            return ydl.urlopen(track["url"]).read(40_000_000) if track else None
    raw = _yt(url, work)
    if not raw:
        return None
    words = _caption_words(json.loads(raw))
    return words or None


def _caption_words(data: dict) -> list:
    out = []
    for ev in data.get("events") or []:
        segs = [x for x in ev.get("segs") or [] if (x.get("utf8") or "").strip()]
        if not segs:
            continue
        t0, dur = float(ev.get("tStartMs") or 0), float(ev.get("dDurationMs") or 0)
        timed = len(segs) > 1 or "tOffsetMs" in segs[0]
        for x in segs:
            parts = x["utf8"].split()
            for n, w in enumerate(parts):
                if re.fullmatch(r"[\[(].*[\])]", w) or w in ("[", "]", "__"):
                    continue                      # [Music], [Applause], and words YouTube blanked out
                # a line with no word timings: its words are spread evenly over the time the line was on screen
                at = t0 + float(x.get("tOffsetMs") or 0) if timed else t0 + dur * n / max(1, len(parts))
                out.append({"w": w, "s": round(at / 1000, 2)})
    out.sort(key=lambda w: w["s"])
    for n, w in enumerate(out):
        nxt = out[n + 1]["s"] if n + 1 < len(out) else w["s"] + 0.4
        w["e"] = round(max(w["s"] + 0.08, min(nxt, w["s"] + 0.6)), 2)
    return out


_PREVIEWS: dict = {}


def _oembed(url: str) -> dict:
    """YouTube's public oEmbed answer for a video: title, channel and picture, without asking its player. Empty if
    it has none (a channel, a private video...)."""
    import urllib.parse
    import urllib.request
    try:
        q = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(urllib.request.Request(q, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
            d = json.loads(r.read(200_000))
    except Exception:  # noqa: BLE001
        return {}
    if not d.get("title"):
        return {}
    return {"title": d["title"], "uploader": d.get("author_name") or "", "duration": 0.0, "kind": "video",
            "is_live": "/live/" in urllib.parse.urlparse(url).path, "thumbnail": d.get("thumbnail_url") or ""}


def preview(url: str, deep: bool = True) -> dict:
    """What the user will get from a link, checked before any work starts. The thumbnail comes back inline
    (the page may only load images from this site). Cached, so retyping a link costs nothing. A YouTube link is
    looked up through oEmbed, never YouTube's player; with deep=False nothing else is ever asked."""
    url = url.strip()
    if url in _PREVIEWS:
        return _PREVIEWS[url]
    i = _oembed(url) if is_youtube(url) else {}
    if not i:
        if is_youtube(url) and not deep:
            raise ValueError("Couldn't open that video. Check the link is public and complete.")
        i = info(url)
    if i["kind"] != "video" or not i["title"]:
        raise ValueError("That link is a channel or playlist, not a single video.")
    thumb = ""
    t = i.get("thumbnail") or ""
    if t.startswith("https://"):
        import base64
        import urllib.request
        try:
            req = urllib.request.Request(t, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
                data = r.read(600_000 + 1)
            if ctype in ("image/jpeg", "image/png", "image/webp") and len(data) <= 600_000:
                thumb = f"data:{ctype};base64," + base64.b64encode(data).decode()
        except Exception:
            thumb = ""
    out = {"title": i["title"][:200], "uploader": i["uploader"][:120], "duration": i["duration"],
           "is_live": i["is_live"], "thumb": thumb}
    if len(_PREVIEWS) > 300:
        _PREVIEWS.pop(next(iter(_PREVIEWS)))
    _PREVIEWS[url] = out
    return out


_FRAMES: dict = {}


def preview_frames(url: str, n: int = 12) -> dict:
    """Length and small thumbnails along a link from its storyboard sheets (using Pillow on Android, zero ffmpeg overhead)."""
    url = url.strip()
    if url in _FRAMES:
        return _FRAMES[url]

    def work(x):
        with _ydl(x) as ydl:
            return ydl.extract_info(url, download=False, process=False)
    i = _yt(url, work)
    dur = float(i.get("duration") or 0)
    out = {"duration": dur, "frames": []}
    boards = sorted((f for f in i.get("formats") or [] if f.get("format_note") == "storyboard"
                     and f.get("fragments") and f.get("rows") and f.get("columns") and f.get("width") and f.get("height")),
                    key=lambda f: f["width"])
    sb = next((f for f in boards if f["width"] >= 120), boards[-1] if boards else None)
    if sb and dur > 0:
        import base64
        import io
        import urllib.request
        from concurrent.futures import ThreadPoolExecutor
        from PIL import Image
        per, frags, w, h = int(sb["rows"]) * int(sb["columns"]), sb["fragments"], int(sb["width"]), int(sb["height"])
        step = float(frags[0].get("duration") or dur / max(1, len(frags))) / max(1, per)
        want = []
        for k in range(n):
            at = int((k + 0.5) * dur / n / max(0.01, step))
            fi = min(len(frags) - 1, at // max(1, per))
            want.append((fi, min(per - 1, at - fi * per)))

        def get(fi):
            u = str(frags[fi].get("url") or "")
            if not u.startswith("https://"):
                return fi, b""
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    return fi, r.read(4_000_000)
            except Exception:  # noqa: BLE001
                return fi, b""
        with ThreadPoolExecutor(4) as ex:
            sheets = dict(ex.map(get, sorted({fi for fi, _ in want})))
        cols = max(1, int(sb["columns"]))
        for fi, c in want:
            raw = sheets.get(fi)
            if not raw:
                continue
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    x, y = (c % cols) * w, (c // cols) * h
                    tile = im.crop((x, y, x + w, y + h)).convert("RGB")
                    buf = io.BytesIO()
                    tile.save(buf, format="JPEG", quality=78)
                    out["frames"].append("data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode())
            except Exception:  # noqa: BLE001
                pass
    if len(_FRAMES) > 60:
        _FRAMES.pop(next(iter(_FRAMES)))
    if dur:
        _FRAMES[url] = out
    return out


def frames(video: Path, n: int = 12) -> list:
    """n small frames spread evenly over a video file, as JPEG bytes (only key frames are read)."""
    import tempfile
    d = max(1.0, probe(Path(video))["duration"])
    with tempfile.TemporaryDirectory(prefix="pxfrm_") as t:
        run(["ffmpeg", "-y", "-loglevel", "error", "-skip_frame", "nokey", "-i", str(video), "-an",
             "-vf", f"fps={n / d:.6f}:start_time={d / n / 2:.3f},scale=-2:240", "-frames:v", str(n), "-q:v", "4",
             str(Path(t) / "f%02d.jpg")], timeout=90)
        return [f.read_bytes() for f in sorted(Path(t).glob("f*.jpg"))]


def mosaics(video: Path, out_dir: Path, duration: float) -> dict:
    """A storyboard of a video file for its timeline: 5x5 frames of 160x90."""
    out_dir.mkdir(parents=True, exist_ok=True)
    iv = max(2.0, float(duration or 10.0) / 400.0)
    run(["ffmpeg", "-y", "-loglevel", "error", "-skip_frame", "nokey", "-i", str(video), "-an",
         "-vf", f"fps={1 / iv:.6f},scale=160:90:force_original_aspect_ratio=decrease,pad=160:90:(ow-iw)/2:(oh-ih)/2,tile=5x5",
         "-q:v", "5", "-start_number", "0", str(out_dir / "%d.jpg")], timeout=900)
    return {"n": len(list(out_dir.glob("*.jpg"))), "rows": 5, "cols": 5, "fps": 1 / iv, "w": 160, "h": 90}


def save_thumb(job_dir: Path, url: str = "", video: Path = None) -> bool:
    """A small picture for the video list: the link's own thumbnail, or a frame from an uploaded file."""
    import base64
    out = Path(job_dir) / "clips" / "thumb.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url:
            p = _PREVIEWS.get(url.strip()) or preview(url)
            if not p.get("thumb"):
                return False
            out.write_bytes(base64.b64decode(p["thumb"].split(",", 1)[1]))
            return True
        if video:
            d = probe(video).get("duration") or 0
            run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{min(3.0, d / 3):.2f}", "-i", str(video),
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)])
            return out.is_file()
    except Exception:
        return False
    return False


def _ffmpeg_headers_args(headers: dict | None, *, is_hls: bool = False) -> list[str]:
    """Build ffmpeg HTTP header + reconnect flags so googlevideo CDN accepts direct seeks."""
    args = ["-rw_timeout", "20000000"]
    if not is_hls:
        args += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2"]
    if not isinstance(headers, dict) or not headers:
        return args
    ua = ""
    hdr_lines = []
    for k, v in headers.items():
        if v is None:
            continue
        ks, vs = str(k).strip(), str(v).replace("\r", " ").replace("\n", " ").strip()
        if not ks or not vs:
            continue
        if ks.lower() == "user-agent":
            ua = vs
        else:
            hdr_lines.append(f"{ks}: {vs}")
    if ua:
        args += ["-user_agent", ua]
    if hdr_lines:
        args += ["-headers", "\r\n".join(hdr_lines) + "\r\n"]
    return args


def _local_http_proxy(streams: dict[str, tuple[str, dict]]):
    """Context manager: local 127.0.0.1 HTTP->HTTPS Range proxy so FFmpegKit (built without TLS) can seek HTTPS URLs."""
    import contextlib
    import http.server
    import threading
    import httpx

    @contextlib.contextmanager
    def _cm():
        client = httpx.Client(follow_redirects=True, timeout=httpx.Timeout(20.0, connect=8.0, read=15.0))

        class _ProxyHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _handle(self, send_body: bool):
                key = self.path.split("?", 1)[0].lstrip("/")
                entry = streams.get(key)
                if not entry or not entry[0]:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                target_url, base_hdrs = entry
                req_hdrs = {
                    str(k): str(v)
                    for k, v in (base_hdrs or {}).items()
                    if v is not None and str(k).lower() not in ("host", "connection", "accept-encoding")
                }
                req_hdrs.setdefault("User-Agent", _DEFAULT_UA)
                req_hdrs["Accept-Encoding"] = "identity"
                for hname in ("Range", "If-Range"):
                    val = self.headers.get(hname)
                    if val:
                        req_hdrs[hname] = val
                method = "GET" if send_body else "HEAD"
                for attempt in (1, 2):
                    try:
                        with client.stream(method, target_url, headers=req_hdrs) as resp:
                            if resp.status_code >= 500 and attempt == 1:
                                time.sleep(0.4)
                                continue
                            self.send_response(resp.status_code)
                            for hk in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                                hv = resp.headers.get(hk)
                                if hv:
                                    self.send_header(hk, hv)
                            self.send_header("Connection", "close")
                            self.end_headers()
                            if send_body:
                                for chunk in resp.iter_bytes(65536):
                                    if chunk:
                                        self.wfile.write(chunk)
                            return
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    except httpx.TransportError:
                        if attempt == 1:
                            time.sleep(0.4)
                            continue
                        break
                    except Exception:
                        break
                try:
                    self.send_response(502)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except Exception:
                    pass

            def do_GET(self):
                self._handle(True)

            def do_HEAD(self):
                self._handle(False)

        class _Server(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        srv = _Server(("127.0.0.1", 0), _ProxyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            yield {k: f"{base}/{k}" for k in streams}
        finally:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass

    return _cm()


def _extract_streams(url: str, height: int = 720) -> tuple[str, str, dict, dict]:
    """Return direct (video_url, audio_url, video_headers, audio_headers) without downloading."""
    h = max(360, min(int(height or 720), 1080))
    fmt = (
        f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a][abr<=128]"
        f"/bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]"
        f"/bv*[height<={h}]+ba"
        f"/b[height<={h}][ext=mp4]/b[height<={h}]/b"
    )
    def work(x):
        with _ydl({"format": fmt, "format_sort": [f"res:{h}", "vcodec:h264", "acodec:m4a"], **x}) as ydl:
            return ydl.extract_info(url, download=False)
    info_d = _yt(url, work)
    base_hdrs = dict(info_d.get("http_headers") or {})
    reqs = info_d.get("requested_formats") or []
    if len(reqs) >= 2:
        vh = {**base_hdrs, **(reqs[0].get("http_headers") or {})}
        ah = {**base_hdrs, **(reqs[1].get("http_headers") or {})}
        return reqs[0].get("url") or "", reqs[1].get("url") or "", vh, ah
    if info_d.get("url"):
        return info_d["url"], "", base_hdrs, {}
    return "", "", {}, {}


def download_audio_range(url: str, job_dir: Path, start: float = 0.0, end: float | None = None, on_progress=None) -> tuple[Path, float]:
    """Download only [start, end] of audio on Android when range is specified. Returns (path, actual_start_offset)."""
    job_dir.mkdir(parents=True, exist_ok=True)
    if android_bridge.is_android() and (end is not None or start > 0):
        try:
            def work_a(x):
                with _ydl({"format": "ba[ext=m4a]/ba/bestaudio/b[ext=mp4]/b/best", **x}) as ydl:
                    return ydl.extract_info(url, download=False)
            info_d = _yt(url, work_a)
            a_url = info_d.get("url") or ""
            a_hdrs = dict(info_d.get("http_headers") or {})
            if not a_url and info_d.get("requested_formats"):
                af = info_d["requested_formats"][-1]
                a_url = af.get("url") or ""
                a_hdrs = {**a_hdrs, **(af.get("http_headers") or {})}
            if a_url and ".m3u8" not in a_url.lower():
                out = job_dir / "audio_src.m4a"
                ss = max(0.0, float(start or 0.0))
                with _local_http_proxy({"a": (a_url, a_hdrs)}) as urls:
                    cmd = ["ffmpeg", "-y", "-v", "error", *_ffmpeg_headers_args(None, is_hls=False), "-ss", f"{ss:.2f}"]
                    if end is not None and float(end) > ss:
                        cmd += ["-t", f"{float(end) - ss:.2f}"]
                    cmd += ["-i", urls["a"], "-vn", "-c:a", "aac", "-b:a", "96k", str(out)]
                    run(cmd, timeout=300)
                if out.is_file() and out.stat().st_size > 2000:
                    pxlog.log("info", "download", "audio_range", "ok", context={"start": ss, "end": end})
                    return out, ss
        except Exception as e:
            pxlog.log("warn", "download", "audio_range_fallback", "fallback", error_msg=_scrub_urls(str(e))[:300])
    return download_audio(url, job_dir, on_progress), 0.0


def download_audio(url: str, job_dir: Path, on_progress=None) -> Path:
    """Audio only: a few seconds even for long videos, and all the AI needs to pick clips."""
    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if on_progress and d.get("status") == "downloading" and total:
            on_progress(d.get("downloaded_bytes", 0) / total)

    fmt = "ba[ext=m4a]/ba/bestaudio/b[ext=mp4]/b/best"

    def _run(extra, frags=None):
        opts = {
            "format": fmt,
            "outtmpl": str(job_dir / "audio_src.%(ext)s"),
            "progress_hooks": [hook],
            **extra,
        }
        if frags is not None:
            opts["concurrent_fragment_downloads"] = frags
        with _ydl(opts) as ydl:
            ydl.download([url])

    def work(x):
        try:
            _run(x)
        except Exception as e:
            err_s = str(e)
            if _DATA_REFUSED.search(err_s) and not _BOT_CHECK.search(err_s) and "403" not in err_s:
                pxlog.log("warn", "download", "audio_retry_single_frag", "retry", error_msg=err_s[:160])
                _run(x, frags=1)
            else:
                raise
    _yt(url, work)
    return _biggest(job_dir, "audio_src")


def download(url: str, job_dir: Path, height=720) -> Path:
    """The whole video. On Android, merges video+audio via FFmpegBridge (yt-dlp has no CLI ffmpeg)."""
    t0 = time.time()
    job_dir.mkdir(parents=True, exist_ok=True)
    if android_bridge.is_android():
        h = max(360, min(int(height or 720), 1080))
        for old in job_dir.glob("source_*.*"):
            old.unlink(missing_ok=True)
        out = job_dir / "source.mp4"
        v_fmt = (
            f"bv*[height<={h}][vcodec^=avc1]"
            f"/bv*[height<={h}]"
            f"/bestvideo[height<={h}]"
            f"/b[height<={h}][ext=mp4]/b[height<={h}]/b"
        )
        a_fmt = "ba[ext=m4a][abr<=128]/ba[ext=m4a]/ba[abr<=128]/ba/bestaudio/b"
        try:
            muxed_flag = [False]

            def work_va(x):
                for stale in job_dir.glob("source_*.*"):
                    stale.unlink(missing_ok=True)
                with _ydl({"format": v_fmt, "format_sort": [f"res:{h}", "vcodec:h264", "acodec:m4a"],
                           "outtmpl": str(job_dir / "source_v.%(ext)s"), **x}) as ydl:
                    v_info = ydl.extract_info(url, download=True) or {}
                acodec = str(v_info.get("acodec") or "none").lower()
                if acodec != "none" and v_info.get("acodec"):
                    muxed_flag[0] = True
                    return
                muxed_flag[0] = False
                with _ydl({"format": a_fmt, "outtmpl": str(job_dir / "source_a.%(ext)s"), **x}) as ydl:
                    ydl.download([url])
            _yt(url, work_va)
            vf = _biggest(job_dir, "source_v")
            if muxed_flag[0]:
                try:
                    run(["ffmpeg", "-y", "-v", "error", "-i", str(vf),
                         "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out)])
                except Exception:
                    vf.replace(out)
                finally:
                    vf.unlink(missing_ok=True)
                mode = "single_strict"
            else:
                af = _biggest(job_dir, "source_a")
                try:
                    run(["ffmpeg", "-y", "-v", "error", "-i", str(vf), "-i", str(af),
                         "-map", "0:v:0", "-map", "1:a:0?",
                         "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out)])
                except Exception:
                    run(["ffmpeg", "-y", "-v", "error", "-i", str(vf), "-i", str(af),
                         "-map", "0:v:0", "-map", "1:a:0?",
                         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                         "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                         "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", "-shortest", str(out)])
                finally:
                    vf.unlink(missing_ok=True)
                    af.unlink(missing_ok=True)
                mode = "split_merge"
            actual_h = 0
            try:
                actual_h = int(probe(out).get("height") or 0)
            except Exception:
                pass
            pxlog.log("info", "download", "video_full", "ok",
                      duration_ms=int((time.time() - t0) * 1000),
                      context={"height": h, "actual_height": actual_h, "mode": mode})
            return out
        except Exception as e:
            for old in job_dir.glob("source_*.*"):
                old.unlink(missing_ok=True)
            # Fallback to single pre-muxed progressive stream strictly capped at requested height
            try:
                def work_single(x):
                    with _ydl({"format": f"b[height<={h}][ext=mp4]/b[height<={h}]/b",
                               "format_sort": [f"res:{h}", "vcodec:h264", "acodec:m4a"],
                               "outtmpl": str(job_dir / "source.%(ext)s"), **x}) as ydl:
                        ydl.download([url])
                _yt(url, work_single)
                got = _biggest(job_dir, "source")
                actual_h = 0
                try:
                    actual_h = int(probe(got).get("height") or 0)
                except Exception:
                    pass
                pxlog.log("info", "download", "video_full", "ok",
                          duration_ms=int((time.time() - t0) * 1000),
                          context={"height": h, "actual_height": actual_h, "mode": "single"})
                return got
            except Exception as e2:
                pxlog.log_exc("download", "video_full", e2, context={"first_err": _scrub_urls(str(e))[:200]})
                raise
    def work(x):
        with _ydl({"format": _video_format(height), "merge_output_format": "mp4",
                   "outtmpl": str(job_dir / "source.%(ext)s"), **x}) as ydl:
            ydl.download([url])
    _yt(url, work)
    return _biggest(job_dir, "source")


def _trim_local_section(existing: Path, piece: Path, ss: float, dur: float, exact: bool = False) -> Path:
    """Slice a local source video into `piece`. Uses fast `-c copy` when safe (`not exact`),
    falling back cleanly to mediacodec -> libx264 -> post-input accurate seek on failure."""
    if not exact:
        copy_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{ss:.2f}", "-t", f"{dur:.2f}",
            "-i", str(existing),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            str(piece),
        ]
        try:
            run(copy_cmd)
            if piece.is_file() and piece.stat().st_size >= 1000:
                pxlog.log("info", "download", "trim_stream_copy", "ok", context={"dur": round(dur, 1)})
                return piece
            piece.unlink(missing_ok=True)
        except Exception as e_copy:
            piece.unlink(missing_ok=True)
            pxlog.log("warn", "download", "trim_copy_fallback", "fallback", error_msg=_scrub_urls(str(e_copy))[:300])
    use_mc_trim = android_bridge.mediacodec_ok()
    trim_mc_vcodec = ["-c:v", "h264_mediacodec", "-b:v", "4500k", "-pix_fmt", "yuv420p"]
    trim_sw_vcodec = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"]
    trim_head = ["ffmpeg", "-y", "-v", "error", "-ss", f"{ss:.2f}",
                 "-t", f"{dur:.2f}", "-i", str(existing),
                 "-map", "0:v:0", "-map", "0:a:0?",
                 "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,setpts=PTS-STARTPTS", "-af", "asetpts=PTS-STARTPTS"]
    trim_tail = ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                 "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(piece)]
    # Retry up to 2 times with progressive fallbacks: mediacodec -> software libx264 -> accurate-seek re-download.
    last_err = None
    for attempt in range(3):
        try:
            if attempt == 0 and use_mc_trim:
                run([*trim_head, *trim_mc_vcodec, *trim_tail])
            elif attempt <= 1:
                run([*trim_head, *trim_sw_vcodec, *trim_tail])
            else:
                # Final retry: accurate post-input seek with safe fps/audio normalization
                safe_cmd = [
                    "ffmpeg", "-y", "-v", "error", "-i", str(existing),
                    "-ss", f"{ss:.2f}", "-t", f"{dur:.2f}",
                    "-map", "0:v:0", "-map", "0:a:0?",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,setpts=PTS-STARTPTS",
                    "-af", "asetpts=PTS-STARTPTS",
                    *trim_sw_vcodec, *trim_tail,
                ]
                run(safe_cmd)
            if piece.is_file() and piece.stat().st_size >= 1000:
                last_err = None
                break
        except Exception as e_trim:
            last_err = e_trim
            piece.unlink(missing_ok=True)
            if attempt == 0 and use_mc_trim:
                pxlog.log("warn", "download", "trim_mc_fallback", "fallback", error_msg=_scrub_urls(str(e_trim))[:300])
                android_bridge.disable_mediacodec()
            else:
                pxlog.log("warn", "download", "trim_retry", "retry",
                          context={"attempt": attempt + 1}, error_msg=_scrub_urls(str(e_trim))[:300])
                time.sleep(0.8 * (attempt + 1))
    if last_err is not None:
        raise last_err
    if not piece.is_file() or piece.stat().st_size < 1000:
        raise RuntimeError("Could not trim clip segment from video.")
    return piece


def download_section(url: str, out_dir: Path, stem: str, start: float, end: float, height=720, exact=False) -> Path:
    """Just one stretch of the video. On Android, tries direct HTTP seek via FFmpegBridge first (saves GBs of data),
    falling back to downloading source once at chosen quality if direct stream seek is refused."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if android_bridge.is_android():
        job_dir = out_dir.parent
        piece = out_dir / f"{stem}.mp4"
        ss = max(0.0, float(start))
        dur = max(1.0, float(end) - ss)
        h = min(int(height or 720), 1080)
        existing = next((p for p in job_dir.glob("source.*")
                         if p.suffix not in (".part", ".ytdl") and p.is_file() and p.stat().st_size > 10000), None)
        if not existing:
            job_key = str(job_dir)
            with _SECTION_LOCK:
                skip_direct = job_key in _SECTION_DIRECT_FAILED
            # 1) Try direct stream seek with frame-accurate video decode so audio & video start at exact `ss` (zero GOP slip).
            #    Once it fails for a job, skip retrying direct seek on subsequent clips to avoid wasting minutes per clip.
            if not skip_direct:
                try:
                    v_url, a_url, v_hdrs, a_hdrs = _extract_streams(url, h)
                    v_hls = bool(v_url and ".m3u8" in v_url.lower())
                    a_hls = bool(a_url and ".m3u8" in a_url.lower())
                    if v_url and not v_hls and not a_hls:
                        use_mc = android_bridge.mediacodec_ok()
                        mc_vcodec = ["-c:v", "h264_mediacodec", "-b:v", "4500k", "-pix_fmt", "yuv420p"]
                        sw_vcodec = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"]
                        vcodec = mc_vcodec if use_mc else sw_vcodec
                        vf_str = "scale=trunc(iw/2)*2:trunc(ih/2)*2,setpts=PTS-STARTPTS"
                        proxy_map = {"v": (v_url, v_hdrs)}
                        if a_url:
                            proxy_map["a"] = (a_url, a_hdrs or v_hdrs)
                        v_ua = next((str(v) for k, v in (v_hdrs or {}).items() if str(k).lower() == "user-agent" and v), _DEFAULT_UA)
                        a_ua = next((str(v) for k, v in (a_hdrs or v_hdrs or {}).items() if str(k).lower() == "user-agent" and v), v_ua)
                        with _local_http_proxy(proxy_map) as urls:
                            if a_url:
                                cmd_head = ["ffmpeg", "-y", "-v", "error",
                                            *_ffmpeg_headers_args({"User-Agent": v_ua}, is_hls=False), "-ss", f"{ss:.2f}", "-t", f"{dur:.2f}", "-i", urls["v"],
                                            *_ffmpeg_headers_args({"User-Agent": a_ua}, is_hls=False), "-ss", f"{ss:.2f}", "-t", f"{dur:.2f}", "-i", urls["a"],
                                            "-map", "0:v:0", "-map", "1:a:0", "-vf", vf_str, "-af", "asetpts=PTS-STARTPTS"]
                            else:
                                cmd_head = ["ffmpeg", "-y", "-v", "error",
                                            *_ffmpeg_headers_args({"User-Agent": v_ua}, is_hls=False), "-ss", f"{ss:.2f}", "-t", f"{dur:.2f}", "-i", urls["v"],
                                            "-vf", vf_str, "-af", "asetpts=PTS-STARTPTS"]
                            cmd_tail = ["-c:a", "aac", "-b:a", "128k", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(piece)]
                            try:
                                run([*cmd_head, *vcodec, *cmd_tail], timeout=90)
                            except Exception as e_mc:
                                if use_mc and _is_codec_error(str(e_mc)):
                                    piece.unlink(missing_ok=True)
                                    pxlog.log("warn", "download", "section_direct_mc_fallback", "fallback",
                                              error_msg=_scrub_urls(str(e_mc))[:300])
                                    run([*cmd_head, *sw_vcodec, *cmd_tail], timeout=90)
                                    android_bridge.disable_mediacodec()
                                else:
                                    raise
                        if piece.is_file() and piece.stat().st_size > 10000:
                            pxlog.log("info", "download", "section_direct", "ok", context={"height": h, "dur": round(dur, 1)})
                            return piece
                except Exception as e:
                    with _SECTION_LOCK:
                        _SECTION_DIRECT_FAILED.add(job_key)
                    pxlog.log("warn", "download", "section_direct_fallback", "fallback", error_msg=_scrub_urls(str(e))[:300])
                    piece.unlink(missing_ok=True)
            # 2) Fallback: download full video once at chosen quality under per-job lock
            with _dl_lock(job_dir):
                existing = next((p for p in job_dir.glob("source.*")
                                 if p.suffix not in (".part", ".ytdl") and p.is_file() and p.stat().st_size > 10000), None)
                if not existing:
                    existing = download(url, job_dir, height=h)
        return _trim_local_section(existing, piece, ss, dur, exact=exact)
    from yt_dlp.utils import download_range_func
    opts = {"format": _video_format(height), "merge_output_format": "mp4", "outtmpl": str(out_dir / (stem + ".%(ext)s")),
            "download_ranges": download_range_func(None, [(max(0.0, start), end)])}
    if exact:
        opts["force_keyframes_at_cuts"] = True
    def work(x):
        with _ydl({**opts, **x}) as ydl:
            ydl.download([url])
    _yt(url, work)
    return _biggest(out_dir, stem)


def find_offset(full, part, expected: float, search=20.0, audio_base: float = 0.0) -> float:
    """Where in the full audio (seconds) a downloaded piece really begins, via zero-mean normalized cross-correlation."""
    n = min(len(part), 30 * 16000)
    rel_exp = max(0.0, float(expected) - float(audio_base or 0.0))
    a0 = max(0, int((rel_exp - search) * 16000))
    hay = full[a0: int((rel_exp + search) * 16000) + n]
    if n < 16000 or len(hay) < n:
        return expected
    step = 160  # 100 Hz envelope
    h_env = [sum(abs(hay[i + j]) for j in range(0, step, 8)) for i in range(0, len(hay) - step, step)]
    n_env = [sum(abs(part[i + j]) for j in range(0, step, 8)) for i in range(0, n - step, step)]
    if not n_env or len(h_env) < len(n_env) or (sum(n_env) / len(n_env)) < 400:
        return expected
    m = len(n_env)
    n_sub = [n_env[k] for k in range(0, m, 2)]
    n_mean = sum(n_sub) / len(n_sub)
    n_zn = [v - n_mean for v in n_sub]
    n_norm = math.sqrt(sum(v * v for v in n_zn))
    if n_norm < 1e-3:
        return expected
    exp_i = max(0, int((rel_exp * 16000 - a0) / step))
    best_i, best_r = exp_i, -2.0
    for i in range(len(h_env) - m + 1):
        w = [h_env[i + k] for k in range(0, m, 2)]
        w_mean = sum(w) / len(w)
        num = sum((w[j] - w_mean) * n_zn[j] for j in range(len(w)))
        w_norm = math.sqrt(sum((v - w_mean) * (v - w_mean) for v in w))
        if w_norm < 1e-3:
            continue
        r = num / (w_norm * n_norm)
        # Tiny tie-break preference for expected offset if identical windows occur
        score = r - 0.002 * abs(i - exp_i) / 100.0
        if score > best_r:
            best_r, best_i = score, i
    if best_r < 0.35:
        return expected
    return float(audio_base or 0.0) + (a0 + best_i * step) / 16000


def probe(path: Path) -> dict:
    if android_bridge.is_android():
        info = android_bridge.probe(str(path))
        w, h, dur = info["width"], info["height"], info["duration"]
        if w < 16 or h < 16 or w * h > 3840 * 2160:
            raise RuntimeError("This video's resolution isn't supported (4K is the largest).")
        return {"width": w, "height": h, "duration": dur}
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    data = json.loads(out)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if not v:
        raise RuntimeError("This file has no video track.")
    if not any(s["codec_type"] == "audio" for s in data["streams"]):
        raise RuntimeError("This file has no audio track, so there is nothing to transcribe.")
    w, h = int(v["width"]), int(v["height"])
    if w * h > 3840 * 2160 or w < 16 or h < 16:
        raise RuntimeError("This video's resolution isn't supported (4K is the largest).")
    rot = str((v.get("side_data_list") or [{}])[0].get("rotation", "0"))
    if rot.lstrip("-") in ("90", "270"):
        w, h = h, w
    return {"width": w, "height": h, "duration": float(data["format"]["duration"])}


def extract_audio(src: Path, wav: Path):
    # first_pts=0 pads any gap before the audio starts, so second 0 of the wav is second 0 of the file
    # -t: never more audio than the longest video allowed, whatever the file claims about itself
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-t", str(int(config.MAX_VIDEO_HOURS * 3600) + 60),
         "-af", "aresample=async=1:first_pts=0", "-c:a", "pcm_s16le", str(wav)])


def _find_wav_data_offset(path: Path) -> tuple[int, int]:
    """Return (data_offset, nframes) for a 16 kHz mono 16-bit PCM WAV file."""
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        sw = w.getsampwidth()
        nframes = w.getnframes()
        if sr != 16000 or ch != 1 or sw != 2:
            raise ValueError(f"Expected 16kHz mono 16-bit PCM WAV, got {sr}Hz ch={ch} sw={sw}")
    with open(path, "rb") as f:
        header = f.read(12)
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            raise ValueError("Invalid WAV header")
        while True:
            ch_hdr = f.read(8)
            if len(ch_hdr) < 8:
                raise ValueError("WAV data chunk not found")
            cid, csize = struct.unpack("<4sI", ch_hdr)
            if cid == b"data":
                return f.tell(), nframes
            # RIFF chunks are padded to even byte boundaries
            f.seek(csize + (csize & 1), 1)


class DiskAudio:
    """Thread-safe disk-backed 16 kHz mono int16 WAV reader.

    Supports len(), indexing, and slicing returning array('h') without loading
    multi-hour PCM buffers into RAM.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._data_offset, self._nframes = _find_wav_data_offset(self.path)
        self._lock = threading.Lock()
        self._fh = open(self.path, "rb")

    def __len__(self) -> int:
        return self._nframes

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, stop, step = key.indices(self._nframes)
            if start >= stop:
                return array.array("h")
            if step == 1:
                return self.read_frames(start, stop)
            raw = self.read_frames(start, stop)
            return raw[::step]
        idx = int(key)
        if idx < 0:
            idx += self._nframes
        if idx < 0 or idx >= self._nframes:
            raise IndexError(idx)
        return self.read_frames(idx, idx + 1)[0]

    def read_frames(self, start: int, stop: int):
        a = max(0, int(start))
        b = min(self._nframes, int(stop))
        if b <= a:
            return array.array("h")
        n = b - a
        with self._lock:
            if self._fh is None or self._fh.closed:
                return array.array("h")
            self._fh.seek(self._data_offset + a * 2)
            raw = self._fh.read(n * 2)
        arr = array.array("h")
        arr.frombytes(raw[: (len(raw) // 2) * 2])
        return arr

    def close(self):
        with self._lock:
            fh = self._fh
            self._fh = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def open_audio(wav: Path) -> DiskAudio:
    """Open a 16 kHz mono int16 WAV for low-RAM disk-backed chunked access."""
    return DiskAudio(wav)


def load_audio(wav: Path):
    with wave.open(str(wav), "rb") as w:
        assert w.getframerate() == 16000
        raw = w.readframes(w.getnframes())
    arr = array.array("h")
    arr.frombytes(raw)
    return arr


def loudness_per_second_range(audio, start_sample: int = 0, end_sample: int | None = None, chunk_secs: int = 60) -> list[float]:
    """RMS level in dB for each second in [start_sample:end_sample], reading in small chunks."""
    total = len(audio)
    lo = max(0, int(start_sample))
    hi = total if end_sample is None else min(total, int(end_sample))
    n = (hi - lo) // 16000
    if n <= 0:
        return [0.0]
    out: list[float] = []
    inv = 1.0 / (32768.0 * 32768.0 * 16000.0)
    step_sec = max(1, int(chunk_secs))
    for s0 in range(0, n, step_sec):
        secs = min(step_sec, n - s0)
        a = lo + s0 * 16000
        b = a + secs * 16000
        chunk = audio[a:b]
        for sec in range(secs):
            base = sec * 16000
            # Stride by 4 (4 kHz RMS) for 4x speed on mobile CPU with <0.1 dB difference
            sq = sum(chunk[i] * chunk[i] for i in range(base, base + 16000, 4)) * 4.0
            out.append(10.0 * math.log10(sq * inv + 1e-10))
    return out


def loudness_per_second(audio) -> list[float]:
    """RMS level in dB for each second of audio (pure Python, zero numpy)."""
    return loudness_per_second_range(audio, 0, len(audio))
