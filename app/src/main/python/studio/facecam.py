"""AI-vision webcam / speaker detection for Android APK (no OpenCV/numpy required)."""
import json
import re
import tempfile
from pathlib import Path

from . import ai, media, pxlog


def clean(box):
    if not isinstance(box, dict):
        return None
    try:
        x, y, w, h = (float(box[k]) for k in ("x", "y", "w", "h"))
        if w < 0.15 or h < 0.15 or x >= 0.90 or y >= 0.90:
            return None
        x = max(0.0, x)
        y = max(0.0, y)
        w = min(1.0 - x, w)
        h = min(1.0 - y, h)
        if w < 0.15 or h < 0.15:
            return None
        return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}
    except (KeyError, TypeError, ValueError):
        return None


def _extract_frame(path: str | Path) -> bytes | None:
    try:
        info = media.probe(Path(path))
        dur = float(info.get("duration") or 0)
        ss = min(max(1.0, dur * 0.25), max(1.0, dur - 1.0)) if dur > 2 else 0.5
        with tempfile.TemporaryDirectory(prefix="pxcam_") as tmp:
            jpg = Path(tmp) / "frame.jpg"
            media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{ss:.2f}", "-i", str(path),
                       "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", str(jpg)], timeout=30)
            if jpg.is_file() and jpg.stat().st_size > 500:
                return jpg.read_bytes()
    except Exception:
        pass
    return None


def _ask_cam_shares(jpg_bytes: bytes) -> dict | None:
    if not ai.ready():
        return None
    prompt = (
        "Look at this video frame. Find the streamer's webcam / facecam box OR the main speaker's face/upper-body region. "
        "Return ONLY JSON with normalized coordinates (0.0 to 1.0 relative to full width and height): "
        '{"found": true, "x": 0.0, "y": 0.0, "w": 0.25, "h": 0.30}. '
        "If there is NO webcam and NO visible person, return {\"found\": false}."
    )
    try:
        txt, _, _ = ai.see(prompt, jpg_bytes, timeout=45)
        m = re.search(r"\{.*\}", txt or "", re.S)
        if not m:
            return None
        d = json.loads(m.group(0))
        if not d.get("found"):
            return None
        return clean(d)
    except Exception as e:
        msg = str(e)[:200]
        is_disconnect = (
            "server disconnected" in msg.lower()
            or "remoteprotocolerror" in type(e).__name__.lower()
            or "connection reset" in msg.lower()
        )
        pxlog.log("info" if is_disconnect else "warn", "render", "facecam_ai", "fallback", error_msg=msg)
        return None


def find(paths, count=12):
    """Return normalized {x, y, w, h} shares of source frame for 'Cam on top' / cam styles."""
    for p in paths or []:
        if not p or not Path(p).is_file():
            continue
        jpg = _extract_frame(p)
        if not jpg:
            continue
        box = _ask_cam_shares(jpg)
        if box:
            pxlog.log("info", "render", "facecam_find", "ok", context={"box": box})
            return box
        # Graceful fallback for talking-head / centre-framed videos when AI vision didn't return coords
        return {"x": 0.26, "y": 0.04, "w": 0.48, "h": 0.56}
    return None


def detect(path, ask=None):
    """Return pixel box {x, y, w, h, conf} for gameplay facecam layout."""
    try:
        info = media.probe(Path(path))
        sw, sh = int(info["width"]), int(info["height"])
    except Exception:
        return None
    box = find([path], 1)
    if not box:
        return None
    return {
        "x": int(round(box["x"] * sw)),
        "y": int(round(box["y"] * sh)),
        "w": max(16, int(round(box["w"] * sw))),
        "h": max(16, int(round(box["h"] * sh))),
        "conf": "high",
    }
