"""Auto style picker: the AI looks at one grid of 12 frames (or thumbnail) and picks the ready-made look that suits it."""
import io
import traceback

from . import brain, media, templates

SKIP = {"b-cam"}
TILE_W, TILE_H, COLS = 320, 180, 4

PROMPT = """You choose the caption style for short vertical clips cut from one video.
The picture shows the video. Title: "{title}". Channel: "{uploader}".

Pick the ONE style below that fits this video's topic, mood and audience best. Choose by what the video is
(gaming, podcast, news, sport, music, business, comedy, vlog, education, tech...), and by the picture: two
people side by side talking suits "b-podcast"; a calm talk suits a calm style; hype suits a loud one.
Do not always pick the same safe style: pick the one a top creator in this niche would use.

Styles (id: what it suits):
{styles}

Answer with JSON: {{"id": "<one id from the list>"}}"""


def choices() -> dict:
    return {t["id"]: templates.ABOUT.get(t["id"], t["name"]) for t in templates.BUILTIN if t["id"] not in SKIP}


def _grid(pics: list) -> bytes:
    """Pictures in one JPEG, COLS across, each fitted into a TILE_W x TILE_H cell."""
    from PIL import Image
    ims = []
    for b in pics:
        try:
            im = Image.open(io.BytesIO(b)).convert("RGB")
            im.thumbnail((TILE_W, TILE_H))
            ims.append(im)
        except Exception:  # noqa: BLE001
            continue
    if not ims:
        return b""
    cols = min(COLS, len(ims))
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * TILE_W, rows * TILE_H), (0, 0, 0))
    for k, im in enumerate(ims):
        x, y = (k % cols) * TILE_W + (TILE_W - im.width) // 2, (k // cols) * TILE_H + (TILE_H - im.height) // 2
        sheet.paste(im, (x, y))
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=78)
    return out.getvalue()


def picture(video=None, thumb=None) -> bytes:
    """One picture of the video: 12 frames of the file when there is one, else its thumbnail. b"" if neither."""
    if video:
        try:
            got = _grid(media.frames(video, 12))
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
    if thumb:
        try:
            return _grid([thumb.read_bytes() if hasattr(thumb, "read_bytes") else thumb])
        except Exception:  # noqa: BLE001
            pass
    return b""


def pick(title="", uploader="", video=None, thumb=None):
    """The id of the ready-made look the AI picks for this video, or None (then the usual look is used)."""
    opts = choices()
    try:
        pic = picture(video, thumb)
        prompt = PROMPT.format(title=(title or "")[:200].replace('"', "'"), uploader=(uploader or "")[:80].replace('"', "'"),
                               styles="\n".join(f"- {k}: {v}" for k, v in opts.items()))
        schema = {"type": "OBJECT", "properties": {"id": {"type": "STRING", "enum": list(opts)}}, "required": ["id"]}
        out, _m, _u = brain.ask_ai(prompt, schema, purpose="Video: picking a style", temperature=0.2, cheap=True,
                                   images=[(pic, "image/jpeg")] if pic else None)
        got = (out or {}).get("id") if isinstance(out, dict) else None
        return got if got in opts else None
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return None
