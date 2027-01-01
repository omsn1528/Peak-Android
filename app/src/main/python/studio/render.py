"""Turns a time range into a vertical clip: 9:16 layout, bouncy word captions, animated hook title, cover, and AV-synced PTS."""
import math
import os
import re
import shutil
import subprocess
import tempfile
import traceback
from pathlib import Path

from . import android_bridge, config, pxlog, roman, templates
from .media import NO_WINDOW, run

W, H = config.OUT_W, config.OUT_H
_SX = W / 1080.0
_SY = H / 1920.0

STYLES = {
    "bounce": {"label": "Bounce", "font": "Poppins ExtraBold", "size": 132, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Anton", "size": 152, "base": "FFFFFF", "active": "3C3CFF",
             "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Poppins ExtraBold", "size": 100, "base": "FFFFFF", "active": "6BD7FF",
              "strong": "FFFFFF", "outline": 5, "pop": 106, "upper": False, "per": 4},
}
HOOK = {
    "font": "Poppins ExtraBold",
    "size": int(round(92 * _SX)),
    "ink": "14100E",
    "box": "FFFFFF",
    "pad_x": max(14, int(round(36 * _SX))),
    "pad_y": max(10, int(round(22 * _SY))),
    "radius": max(10, int(round(26 * _SX))),
    "max_w": int(round(900 * _SX)),
}
SCRIPT_FONTS = {
    "ur": ("Noto Sans Arabic ExtraBold", "NotoSansArabic-ExtraBold.ttf", 1.0),
    "hi": ("Noto Sans Devanagari", "NotoSansDevanagari-Bold.ttf", 1.05),
    "vi": ("Be Vietnam Pro Bold", "BeVietnamPro-Bold.ttf", 1.0),
}
SIDE_MARGIN = int(round(72 * _SX))
CYRILLIC_FONTS = {
    "Montserrat ExtraBold": "Montserrat-ExtraBold.ttf",
    "Montserrat Black": "Montserrat-Black.ttf",
    "Oswald Bold": "Oswald-Bold.ttf",
}
HAS_CYRILLIC = {*CYRILLIC_FONTS, "Russo One", "Pacifico", "Press Start 2P", "Rubik Mono One"}
CYRILLIC_FOR = {
    "Poppins ExtraBold": "Montserrat ExtraBold", "Righteous": "Montserrat ExtraBold",
    "Anton": "Oswald Bold", "Bebas Neue": "Oswald Bold", "Barlow Condensed ExtraBold": "Oswald Bold",
    "Bangers": "Russo One", "Luckiest Guy": "Russo One", "Lilita One": "Russo One", "Titan One": "Russo One",
}
FONT_FILES = {**templates.FONTS, **{n: f for n, f, _ in SCRIPT_FONTS.values()}, **CYRILLIC_FONTS}


def cyrillic_font(name: str, text: str) -> str:
    if not roman.has_cyrillic(text) or name in HAS_CYRILLIC:
        return name
    return CYRILLIC_FOR.get(name, "Montserrat Black")


CAP_MAX_W = int(round(920 * _SX))


def font_search_dirs() -> list[Path]:
    """Candidate directories for caption TTF fonts, resolved dynamically at call time."""
    dirs: list[Path] = []
    seen: set[str] = set()

    def _add(p):
        if not p:
            return
        try:
            sp = str(p)
        except Exception:
            return
        if sp and sp not in seen:
            seen.add(sp)
            dirs.append(Path(sp))

    _add(os.environ.get("PEAKCUT_FONTS_DIR"))
    _add(config.FONTS_DIR)
    _add(Path(__file__).resolve().parent / "fonts")
    web_env = os.environ.get("PEAKCUT_WEB_DIR")
    if web_env:
        wp = Path(web_env)
        _add(wp / "fonts")
        _add(wp.parent / "fonts")
    data_env = os.environ.get("PEAKCUT_DATA")
    if data_env:
        dp = Path(data_env)
        _add(dp / "fonts")
        _add(dp.parent / "fonts")
    return dirs


def find_font_path(fname: str) -> Path | None:
    """Resolve a TTF font file across all candidate dirs, falling back to Poppins-ExtraBold.ttf or any .ttf."""
    cands = [fname]
    default_f = FONT_FILES.get("Poppins ExtraBold", "Poppins-ExtraBold.ttf")
    if default_f not in cands:
        cands.append(default_f)
    dirs = font_search_dirs()
    for name in cands:
        for d in dirs:
            p = d / name
            if p.is_file():
                return p
    for d in dirs:
        try:
            if d.is_dir():
                for p in d.glob("*.ttf"):
                    if p.is_file():
                        return p
        except Exception:
            continue
    return None


class _Font:
    _cache: dict = {}

    def __init__(self, name):
        import struct
        fname = FONT_FILES.get(name, FONT_FILES["Poppins ExtraBold"])
        path = find_font_path(fname)
        if path is None:
            pxlog.log("warn", "render.font_missing", f"Font file not found: {fname}; using fallback metrics")
            self.upm = 1000
            self.asc = 1050
            self.desc = 350
            self.cap = 700
            self.path = ""
            self._pil = {}
            return
        d = path.read_bytes()
        tables = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, _ = struct.unpack(">4sIII", d[12 + 16 * i: 28 + 16 * i])
            tables[tag] = off
        self.upm = struct.unpack(">H", d[tables[b"head"] + 18: tables[b"head"] + 20])[0]
        o = tables[b"OS/2"]
        self.asc, self.desc = struct.unpack(">HH", d[o + 74: o + 78])
        self.cap = struct.unpack(">h", d[o + 88: o + 90])[0] or int(self.upm * 0.7)
        self.path = str(path)
        self._pil = {}

    @classmethod
    def get(cls, name):
        if name not in cls._cache:
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        try:
            from PIL import ImageFont
            if "f" not in self._pil:
                self._pil["f"] = ImageFont.truetype(self.path, 200)
            return self._pil["f"].getlength(text) * self.em(size) / 200
        except Exception:  # noqa: BLE001
            return len(text) * self.em(size) * 0.62

    def cap_shift(self, size):
        return ((self.asc - self.desc) / 2 - self.cap / 2) * size / (self.asc + self.desc)


EMOJI = re.compile(
    "["
    "\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF"
    "](?:\ufe0f|\u200d[\U0001F300-\U0001FAFF\u2600-\u27bf])*"
)
_EMOJI_EXTRA = re.compile(r"[\ufe0e\ufe0f\u200d\U0001F3FB-\U0001F3FF]")
EMOJI_FONTS = ("/system/fonts/NotoColorEmoji.ttf", "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", r"C:\Windows\Fonts\seguiemj.ttf")


def emoji_font():
    return any(Path(f).is_file() for f in EMOJI_FONTS) or Path(config.EMOJI_DIR).is_dir()


def _emoji_file(ch: str):
    d = Path(config.EMOJI_DIR)
    if not d.is_dir():
        return None
    full = "-".join(f"{ord(c):x}" for c in ch if c not in ("\ufe0f", "\ufe0e"))
    for name in (full, full.split("-")[0]):
        f = d / f"{name}.png"
        if f.is_file():
            return f
    return None


def split_hook(hook: str):
    text = _EMOJI_EXTRA.sub("", hook or "")
    return re.sub(r"\s{2,}", " ", EMOJI.sub("", text)).strip(), EMOJI.findall(text)[:2]


def emoji_png(ch: str, path: Path, px: int) -> bool:
    own = _emoji_file(ch)
    if own:
        try:
            from PIL import Image
            im = Image.open(own).convert("RGBA")
            box = im.getbbox()
            im = im.crop(box) if box else im
            side = max(im.size)
            sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
            sq.resize((px, px), Image.LANCZOS).save(path)
            return True
        except Exception:  # noqa: BLE001
            pass
    font = next((f for f in EMOJI_FONTS if Path(f).is_file()), None)
    if not font:
        return False
    try:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGBA", (280, 280), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((70, 60), ch, font=ImageFont.truetype(font, 109), embedded_color=True)
        box = im.getbbox()
        if not box:
            return False
        im = im.crop(box)
        side = max(im.size)
        sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        sq.resize((px, px), Image.LANCZOS).save(path)
        return True
    except Exception:  # noqa: BLE001
        return False


def _split_lines(words, n, widest):
    best = [None, None]

    def go(start, left, acc):
        if left == 1:
            lines = acc + [" ".join(words[start:])]
            w = widest(lines)
            if best[0] is None or w < best[0]:
                best[0], best[1] = w, lines
            return
        for cut in range(start + 1, len(words) - left + 2):
            go(cut, left - 1, acc + [" ".join(words[start:cut])])
    go(0, n, [])
    return best[1]


CAPTION_LEAD = 0.05  # 50ms lead compensates for 30fps frame quantization so captions appear right on speech onset
MAX_WORD_DUR = 0.85  # cap any single word so subtitles never stick/freeze on screen
GROUP_HOLD_PAD = 0.35  # brief visual tail after the last spoken word ends
GROUP_BRIDGE_GAP = 0.65  # bridge short gaps between consecutive groups so captions don't flicker


def install_fonts():
    dst_env = os.environ.get("PEAKCUT_FONTS_DIR")
    dst_dir = Path(dst_env) if dst_env else config.FONTS_DIR
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return
    for src in font_search_dirs():
        if src == dst_dir or not src.is_dir():
            continue
        for f in src.glob("*.ttf"):
            target = dst_dir / f.name
            if not target.exists():
                try:
                    shutil.copyfile(f, target)
                except Exception:
                    pass


LAYOUTS = {
    "blur": "Full frame + blurred fill",
    "zoom": "Zoomed in + blurred fill",
    "crop": "Fill the screen (centre crop)",
    "left": "Fill the screen, keep the left side",
    "right": "Fill the screen, keep the right side",
    "fit": "Full frame on black",
    "split": "Split screen: left half on top, right half below (two people)",
    "gameplay": "Gameplay fills the screen, facecam in the corner",
    "podcast": "Podcast split screen (two speakers)",
    "track": "Follow the speaker (full screen)",
}
_FILLS = ("crop", "left", "right", "gameplay", "podcast", "track")


def _ts(t):
    t = max(0.0, t)
    h, m = int(t // 3600), int(t % 3600 // 60)
    return f"{h}:{m:02d}:{t % 60:05.2f}"


def _clean(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^\w']|_", "", word.lower().replace("ё", "е"))


def _groups(words, per):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= per or sum(len(x["w"]) for x in cur) + len(w["w"]) > 18
                    or w["s"] - cur[-1]["e"] > 0.60 or cur[-1]["w"][-1:] in ".?!"):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    # Rebalance 1-word orphan groups by borrowing the last word from a neighbor with >= 3 words.
    for i in range(1, len(out)):
        if len(out[i]) == 1 and len(out[i - 1]) >= 3:
            out[i].insert(0, out[i - 1].pop())
    if len(out) >= 2 and len(out[0]) == 1 and len(out[1]) >= 3:
        out[0].append(out[1].pop(0))
    return out


def _group_end(g, nxt, end_t):
    raw_end = g[-1]["e"]
    if nxt is not None:
        nxt_s = nxt[0]["s"]
        if nxt_s - raw_end <= GROUP_BRIDGE_GAP:
            return max(raw_end, nxt_s)
        return min(raw_end + GROUP_HOLD_PAD, nxt_s)
    return min(raw_end + GROUP_HOLD_PAD, end_t)


def geometry(src_w, src_h, layout):
    if src_h >= src_w and layout != "crop":
        layout = "crop"
    if layout not in LAYOUTS:
        layout = "blur"
    if layout in ("blur", "fit"):
        fg_h = min(H, max(2, int(round(W * src_h / src_w / 2)) * 2))
    elif layout == "zoom":
        # Cap zoom at ~1.15x over fit height so landscape text cards/overlays aren't clipped at the edges.
        fit_h = W * src_h / src_w
        fg_h = min(H, max(2, int(round(min(1000 * _SY, fit_h * 1.15) / 2)) * 2))
    else:
        fg_h = H
    top = (H - fg_h) // 2
    if layout in _FILLS:
        return layout, fg_h, int(round(300 * _SY)), int(round(1380 * _SY))
    if layout == "split":
        return layout, fg_h, int(round(230 * _SY)), H // 2
    return layout, fg_h, max(int(round(230 * _SY)), top - int(round(190 * _SY))), min(int(round(1640 * _SY)), top + fg_h + int(round(180 * _SY)))


def hook_scale(font) -> float:
    base, f = _Font.get(HOOK["font"]), _Font.get(font)
    return (base.cap / (base.asc + base.desc)) / (f.cap / (f.asc + f.desc))


HOOK_SPEED = {"quick": 0.25, "normal": 0.45, "slow": 0.8}
HOOK_IN = {
    "fade": [(0, 1, 0, 0, 1, 1, 255, 0)],
    "pop": [(0, .65, 0, 0, .3, 1.1, 255, 0), (.65, 1, 0, 0, 1.1, 1, 0, 0)],
    "zoom": [(0, 1, 0, 0, 1.5, 1, 255, 0)],
    "down": [(0, 1, -120, 0, 1, 1, 255, 0)],
    "up": [(0, 1, 120, 0, 1, 1, 255, 0)],
    "bounce": [(0, .55, -220, 0, 1, 1, 255, 0), (.55, .77, 0, -38, 1, 1, 0, 0), (.77, 1, -38, 0, 1, 1, 0, 0)],
}
HOOK_OUT = {
    "fade": [(0, 1, 0, 0, 1, 1, 0, 255)],
    "pop": [(0, .35, 0, 0, 1, 1.1, 0, 0), (.35, 1, 0, 0, 1.1, .3, 0, 255)],
    "zoom": [(0, 1, 0, 0, 1, 1.4, 0, 255)],
    "up": [(0, 1, 0, -120, 1, 1, 0, 255)],
    "down": [(0, 1, 0, 120, 1, 1, 0, 255)],
}


def hook_times(look, dur, words=1):
    look = look or {}
    base = HOOK_SPEED.get(look.get("speed"), HOOK_SPEED["quick"])
    kind = look.get("in", "fade")
    t_in = 0.0 if kind == "none" else base * 1.5 if kind == "bounce" else max(base, words * base * 0.4) if kind == "words" else base
    out = look.get("out", "none")
    at = max(float(look.get("after", 4)), t_in + 0.3)
    if out == "none" or at + base >= dur - 0.05:
        return t_in, None
    return t_in, (at, base)


def _hook_events(hook, dur, y, info=None, look=None):
    if look:
        font, ink, boxc, boxed = look["font"], _bgr(look["color"]), _bgr(look["bgc"]), look["bg"]
    else:
        font, ink, boxc, boxed = HOOK["font"], HOOK["ink"], HOOK["box"], True
    f, size = _Font.get(font), int(round(((look.get("size", 96) if look else 96) * _SX) * hook_scale(font)))
    text, emoji = split_hook(hook)
    if look and look.get("upper"):
        text = text.upper()
    if info is None or not emoji_font():
        emoji = []
    words = text.split()
    if not words and not emoji:
        return []
    gap = lambda sz: sz * 0.16  # noqa: E731
    e_w = lambda sz: f.em(sz) * 1.02  # noqa: E731
    extra = lambda sz: len(emoji) * (e_w(sz) + gap(sz))  # noqa: E731

    def widths(lines, sz):
        ws = [f.width(l, sz) for l in lines]
        ws[-1] += extra(sz)
        return ws
    lines = [" ".join(words)]
    for n in (1, 2):
        if n > max(1, len(words)):
            break
        lines = _split_lines(words, n, lambda ls: max(widths(ls, size))) if words else [""]
        if max(widths(lines, size)) <= HOOK["max_w"]:
            break
    widest = max(widths(lines, size))
    if widest > HOOK["max_w"]:
        size = max(int(round(36 * _SX)), int(size * HOOK["max_w"] / widest))
        widest = max(widths(lines, size))
    line_h = f.em(size) * 1.16
    bw, bh = widest + 2 * HOOK["pad_x"], line_h * len(lines) + 2 * HOOK["pad_y"]
    align, rot = (look or {}).get("align", "center"), int((look or {}).get("rot") or 0)
    side = SIDE_MARGIN
    mx = W / 2 if align == "center" else side + bw / 2 if align == "left" else W - side - bw / 2
    rad = (look or {}).get("r")
    rad_scaled = HOOK["radius"] if rad is None else rad * _SX
    x0, y0, r = mx - bw / 2, y - bh / 2, min(rad_scaled, bh / 2)
    x1, y1 = x0 + bw, y0 + bh
    n = lambda v: f"{v:.0f}"  # noqa: E731
    edge = max(0, int(round((look.get("outline", 0 if boxed else 6) if look else 0) * _SX)))
    txt = (f"\\fn{font}\\c&H{ink}&" + (f"\\bord{edge}\\3c&H000000&" if edge else "")) if look else ""
    n_words = max(1, len(words))
    t_in, t_out = hook_times(look, dur, n_words)
    kind_in = (look or {}).get("in", "fade")
    kind_out = (look or {}).get("out", "none")
    rbox = (f"m {n(r)} 0 l {n(bw - r)} 0 b {n(bw)} 0 {n(bw)} 0 {n(bw)} {n(r)} l {n(bw)} {n(bh - r)} b {n(bw)} {n(bh)} {n(bw)} {n(bh)} "
            f"{n(bw - r)} {n(bh)} l {n(r)} {n(bh)} b 0 {n(bh)} 0 {n(bh)} 0 {n(bh - r)} l 0 {n(r)} b 0 0 0 0 {n(r)} 0")
    parts = []
    if boxed:
        parts.append((3, "box", f"\\c&H{boxc}&\\p1}}{rbox}{{\\p0", 0, 0))
    cs_, sn_ = math.cos(math.radians(rot)), math.sin(math.radians(rot))

    def turned(px, py):
        dx, dy = px - mx, py - y
        return mx + dx * cs_ + dy * sn_, y - dx * sn_ + dy * cs_

    for i, line in enumerate(lines):
        mid = y - line_h * (len(lines) - 1) / 2 + i * line_h
        tw = f.width(line, size) if line else 0.0
        whole = tw + (extra(size) if emoji and i == len(lines) - 1 else 0)
        start = mx - whole / 2 if align == "center" else x0 + HOOK["pad_x"] if align == "left" else x1 - HOOK["pad_x"] - whole
        cx = start + tw / 2
        if emoji and i == len(lines) - 1:
            x = start + tw + gap(size)
            for ch in emoji:
                ex, ey = turned(x + e_w(size) / 2, mid)
                info["emoji"].append({"ch": ch, "x": int(round(ex - e_w(size) / 2)), "y": int(round(ey - e_w(size) / 2)), "size": int(round(e_w(size)))})
                x += e_w(size) + gap(size)
        if line:
            parts.append((4, "text", line, cx - mx, mid - f.cap_shift(size) - y))
    word_no = [0]

    def draw(p, a, b, s0=1.0, s1=1.0, dy0=0.0, dy1=0.0, a0=0, a1=0, words_from=None):
        layer, kind, what, ox, oy = p
        if b - a < 0.005:
            return
        dy0_s, dy1_s = dy0 * _SY, dy1 * _SY
        ms = int(round((b - a) * 1000))
        if kind == "box":
            xa, ya = mx - bw * s0 / 2, y + dy0_s - bh * s0 / 2
            xb, yb = mx - bw * s1 / 2, y + dy1_s - bh * s1 / 2
            al = "\\an7"
        else:
            xa, ya, xb, yb = mx + ox * s0, y + oy * s0 + dy0_s, mx + ox * s1, y + oy * s1 + dy1_s
            al = "\\an5"
        if rot:
            al += f"\\org({mx:.0f},{y + dy0_s:.0f})\\frz{rot}"
        where = (f"\\pos({xa:.0f},{ya:.0f})" if (round(xa), round(ya)) == (round(xb), round(yb))
                 else f"\\move({xa:.0f},{ya:.0f},{xb:.0f},{yb:.0f},0,{ms})")
        tags = al + where
        if (s0, s1) != (1.0, 1.0):
            tags += f"\\fscx{s0 * 100:.0f}\\fscy{s0 * 100:.0f}"
        if a0:
            tags += f"\\alpha&H{a0:02X}&"
        moves = ("" if s0 == s1 else f"\\fscx{s1 * 100:.0f}\\fscy{s1 * 100:.0f}") + ("" if a0 == a1 else f"\\alpha&H{a1:02X}&")
        if moves:
            tags += f"\\t(0,{ms},{moves})"
        if kind == "box":
            body = f"{{{tags}{what}}}"
        else:
            body = f"{{{tags}\\fs{size}{txt}}}"
            if words_from is not None:
                step = words_from
                out_w = []
                for w in what.split(" "):
                    t0 = int(round(word_no[0] * step * 1000))
                    out_w.append(f"{{\\alpha&HFF&\\t({t0},{t0 + 90},\\alpha&H00&)}}{w}")
                    word_no[0] += 1
                body += " ".join(out_w)
            else:
                body += what
        ev.append(f"Dialogue: {layer},{_ts(a)},{_ts(b)},Hook,,0,0,0,,{body}")

    ev = []
    hold_to = t_out[0] if t_out else dur
    for p in parts:
        steps = HOOK_IN.get(kind_in)
        if kind_in == "words":
            if p[1] == "box":
                draw(p, 0, min(t_in, hold_to) * 0.4, a0=255, a1=0)
                draw(p, min(t_in, hold_to) * 0.4, hold_to)
            else:
                draw(p, 0, hold_to, words_from=t_in / n_words)
        elif steps:
            for f0, f1, d0, d1, s0, s1, a0, a1 in steps:
                draw(p, f0 * t_in, f1 * t_in, s0, s1, d0, d1, a0, a1)
            draw(p, t_in, hold_to)
        else:
            draw(p, 0, hold_to)
        if t_out:
            for f0, f1, d0, d1, s0, s1, a0, a1 in HOOK_OUT[kind_out]:
                draw(p, t_out[0] + f0 * t_out[1], t_out[0] + f1 * t_out[1], s0, s1, d0, d1, a0, a1)
    if info is not None:
        info["bottom"] = y1
        info["hook_in"] = (max(0.0, t_in - 0.16), 0.16)
        info["hook_out"] = t_out
    return ev


def _bgr(rgb):
    return rgb[4:6] + rgb[2:4] + rgb[0:2]


def _cap_style(cap):
    if not isinstance(cap, dict):
        cap = templates.legacy(cap if cap in STYLES else "bounce")["cap"]
    cap = templates.clean_look({"cap": cap})["cap"]
    size = max(24, int(round(cap["size"] * _SX)))
    pop = cap["pop"] if cap["anim"] == "pop" else 100
    return {
        "font": cap["font"],
        "size": size,
        "base": _bgr(cap["color"]),
        "active": _bgr(cap["hi"]),
        "strong": _bgr(cap["key"]),
        "outline": max(0, int(round(cap["outline"] * _SX))),
        "shadow": max(0, int(round(4 * _SX))) if cap["shadow"] else 0,
        "pop": pop,
        "upper": cap["upper"],
        "per": cap["per"],
        "anim": cap["anim"],
        "bg": cap["bg"],
        "bgc": _bgr(cap["bgc"]),
    }


def _round_box(x0, y0, x1, y1, r):
    n = lambda v: f"{v:.0f}"  # noqa: E731
    return (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
            f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
            f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
            f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")


_SCRIPT_RANGES = {
    "ur": re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]"),
    "hi": re.compile(r"[\u0900-\u097F]"),
    "vi": re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯ\u1EA0-\u1EF9]"),
}


def _in_script(text, script) -> bool:
    rx, letters = _SCRIPT_RANGES.get(script), [c for c in str(text or "") if c.isalpha()]
    if script == "vi":
        return bool(rx and any(rx.match(c) for c in letters))
    return bool(rx and letters and sum(1 for c in letters if rx.match(c)) >= len(letters) / 2)


def _placed(groups, places, start):
    def at(w):
        t = w["s"] - start
        return next((i for i, (a, b, _y) in enumerate(places) if t < b), len(places) - 1)
    out, spots = [], []
    for g in groups:
        cur, here = [], None
        for w in g:
            i = at(w)
            if cur and places[i][2] != places[here][2]:
                out.append(cur)
                spots.append((places[here][2], places[here][1]))
                cur = []
            cur.append(w)
            here = i
        out.append(cur)
        last = here
        while last + 1 < len(places) and places[last + 1][2] == places[here][2]:
            last += 1
        spots.append((places[here][2], places[last][1]))
    return out, spots


def _shift(event, by):
    def t(v):
        h, m, s = v.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    head, a, b, rest = event.split(",", 3)
    return f"{head},{_ts(t(a) + by)},{_ts(t(b) + by)},{rest}"


def _move_x(event, dx):
    def pos(m):
        return "\\pos(%.0f,%s)" % (float(m.group(1)) + dx, m.group(2))

    def mov(m):
        g = m.groups()
        return "\\move(%.0f,%s,%.0f,%s%s)" % (float(g[0]) + dx, g[1], float(g[2]) + dx, g[3], g[4] or "")
    event = re.sub(r"\\pos\(([-\d.]+),([-\d.]+)\)", pos, event)
    return re.sub(r"\\move\(([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+)((?:,[-\d.]+){0,2})\)", mov, event)


def text_layers_ass(texts, times):
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for t in texts:
        a, b = times(t["at"]), times(t["at"] + t["dur"])
        if b - a < 0.1:
            continue
        look = templates.clean_look({"hook": {**t, "out": t.get("out") if t.get("out") not in (None, "none") else "fade", "after": max(1, round(b - a - 0.25))}})["hook"]
        look["font"] = cyrillic_font(look["font"], t["text"])
        look["after"] = max(0.3, b - a - HOOK_SPEED.get(look.get("speed"), 0.25) - 0.1)
        dx = int(round(W * (t.get("x", 50) - 50) / 100))
        for e in _hook_events(_clean(t["text"]), b - a, int(H * t.get("y", 50) / 100), None, look):
            ev.append(_shift(_move_x(e, dx) if dx else e, a))
    return head + "\n".join(ev) + "\n"


def _emoji_fade(in_at, in_d, out, off):
    parts = []
    a = in_at - off
    if a + in_d > 0:
        parts.append(f"fade=t=in:st={max(0.0, a):.2f}:d={in_d if a >= 0 else a + in_d:.2f}:alpha=1")
    if out:
        b = out[0] - off
        if b + out[1] <= 0:
            return "colorchannelmixer=aa=0"
        parts.append(f"fade=t=out:st={max(0.0, b):.2f}:d={out[1] if b >= 0 else b + out[1]:.2f}:alpha=1")
    return ",".join(parts) or "null"


def build_ass(words, start, end, hook, style_name, highlight, hook_y, cap_y, note="", info=None, show_hook=True, hook_look=None,
              script="", places=None, hook_at=0.0) -> str:
    st = _cap_style(style_name)
    if script in SCRIPT_FONTS:
        name, _f, grow = SCRIPT_FONTS[script]
        st.update(font=name, size=int(st["size"] * grow), upper=False)
        if _in_script(hook, script):
            hook_look = dict(hook_look or templates.clean_look({})["hook"], font=name, upper=False)
    elif roman.has_cyrillic(" ".join(w.get("w", "") for w in words)):
        st.update(font=cyrillic_font(st["font"], "Ж"))
    if roman.has_cyrillic(hook) and not _in_script(hook, script):
        hl = hook_look or templates.clean_look({})["hook"]
        hook_look = dict(hl, font=cyrillic_font(hl["font"], hook))
    strong = {_key(h) for h in highlight if _key(h)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H70000000,0,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},5,0,0,0,{-1 if script == 'ur' else 1}
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1
Style: Note,{HOOK['font']},{max(22, int(round(46 * _SX)))},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = end - start
    ev = _hook_events(_clean(hook), max(0.5, dur - hook_at), hook_y, info, hook_look) if show_hook else []
    if hook_at > 0:
        ev = [_shift(e, hook_at) for e in ev]
    note = _clean(note)[:60]
    if note:
        nfont = cyrillic_font(HOOK["font"], note)
        nf, ns = _Font.get(nfont), max(22, int(round(46 * _SX)))
        max_note_w = int(round(940 * _SX))
        if nf.width(note, ns) > max_note_w:
            ns = max(18, int(ns * max_note_w / nf.width(note, ns)))
        ny = ((info or {}).get("bottom") or hook_y) + int(round(50 * _SY))
        fn = f"\\fn{nfont}" if nfont != HOOK["font"] else ""
        ev.append(f"Dialogue: 4,{_ts(0)},{_ts(dur)},Note,,0,0,0,,{{\\an5\\pos({W // 2},{ny:.0f})\\fs{ns}{fn}}}{note}")
    f = _Font.get(st["font"])
    inside = [dict(w, w=_clean(w["w"])) for w in words if ((w["s"] + w["e"]) * 0.5) >= start and w["s"] < end - 0.02]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    try:
        from . import pxlog
        pxlog.log("info", "stt", "caption_trace", "ok", context={
            "start": round(start, 2), "end": round(end, 2), "raw_n": len(words), "kept_n": len(inside),
            "head": [[w["w"], round(w["s"] - start, 2), round(w["e"] - start, 2)] for w in inside[:5]],
            "tail": [[w["w"], round(w["s"] - start, 2), round(w["e"] - start, 2)] for w in inside[-3:]],
        })
    except Exception:
        pass
    for w in inside:
        w["s"] = max(start, w["s"] - CAPTION_LEAD)
        w["e"] = max(w["s"] + 0.06, min(end, min(w["e"] - CAPTION_LEAD, w["s"] + MAX_WORD_DUR)))
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"] + 0.04, min(w["e"], inside[i + 1]["s"]))
    groups = _groups(inside, st["per"])
    spots = None
    if places and groups:
        groups, spots = _placed(groups, places, start)
    if script in SCRIPT_FONTS:
        for gi, g in enumerate(groups):
            g_start = max(0.0, g[0]["s"] - start)
            g_end = _group_end(g, groups[gi + 1] if gi + 1 < len(groups) else None, end) - start
            if spots:
                cap_y, until = spots[gi]
                g_end = min(g_end, max(until, g_start + 0.1))
            if g_end - g_start < 0.02:
                continue
            texts = [re.sub(r"[.,;:]+$", "", x["w"]) for x in g]
            size = st["size"]
            wide = f.width(" ".join(texts), size)
            if wide > CAP_MAX_W:
                size = max(24, int(size * CAP_MAX_W / wide))
            pos = f"\\an5\\pos({W // 2},{cap_y - f.cap_shift(size):.0f})\\fs{size}"
            base = [st["strong"] if _key(x["w"]) in strong else st["base"] for x in g]

            def line(on):
                parts = []
                for i, t in enumerate(texts):
                    lit = st["anim"] != "none" and (i == on or (st["anim"] == "fill" and 0 <= i < on))
                    parts.append(f"{{\\c&H{st['active'] if lit else base[i]}&}}{t}")
                return " ".join(parts)
            marks = [max(g_start, x["s"] - start) for x in g] + [g_end]
            if st["anim"] == "none":
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
                continue
            if marks[0] - g_start >= 0.02:
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(marks[0])},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
            for i in range(len(g)):
                a = marks[i]
                w_end = min(g_end, max(a + 0.06, g[i]["e"] - start))
                b = min(w_end + 0.12, marks[i + 1]) if i + 1 < len(g) else g_end
                if b - a >= 0.02:
                    ev.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}}}{line(i)}")
                if marks[i + 1] - b >= 0.02:
                    ev.append(f"Dialogue: 1,{_ts(b)},{_ts(marks[i + 1])},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
        return head + "\n".join(ev) + "\n"
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - start)
        g_end = _group_end(g, groups[gi + 1] if gi + 1 < len(groups) else None, end) - start
        if spots:
            cap_y, until = spots[gi]
            g_end = min(g_end, max(until, g_start + 0.1))
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        if not all(roman.drawable(t) for t in texts):
            line = " ".join(texts)
            fs = max(int(round(32 * _SX)), min(int(st["size"] * 0.7), int(1500 * _SX / max(1, len(line)) * 1.6)))
            ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,{SIDE_MARGIN},{SIDE_MARGIN},0,,{{\\an5\\pos({W // 2},{cap_y:.0f})\\q0\\fs{fs}}}{line}")
            continue
        size = st["size"]
        gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6 * _SX) * size / st["size"] + (size * 0.2 if st["anim"] == "box" else 0)
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:
            size = max(24, int(size * CAP_MAX_W / total))
            gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6 * _SX) * size / st["size"] + (size * 0.2 if st["anim"] == "box" else 0)
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = cap_y - f.cap_shift(size)
        x = (W - total) / 2
        if st["bg"]:
            ch = f.cap * size / (f.asc + f.desc)
            px, py = size * 0.28, ch * 0.55
            box = _round_box(x - px, cap_y - ch / 2 - py, x + total + px, cap_y + ch / 2 + py, min(size * 0.22, ch))
            ev.append(f"Dialogue: 0,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['bgc']}&\\p1}}{box}{{\\p0}}")
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = f.width(t, size)
            p = max(104, min(st["pop"], 100 + int(2200 * _SX / max(wd, 1)))) if st["pop"] > 100 else 100
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, w["s"] - start)
            w_end = min(g_end, max(a + 0.06, w["e"] - start))
            b = min(w_end + 0.12, g[i + 1]["s"] - start) if i + 1 < len(g) else g_end
            b = max(a, min(b, g_end))
            base = st["strong"] if _key(w["w"]) in strong else st["base"]
            anim = st["anim"]
            if anim == "none":
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
                continue
            if a - g_start >= 0.02:
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
            if b - a >= 0.02:
                if anim == "pop":
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                              f"\\t(0,90,0.45,\\fscx{p}\\fscy{p})\\t(90,210,0.6,\\fscx{p - 5}\\fscy{p - 5})}}{t}")
                elif anim == "box":
                    cx, mid = x - gap - wd / 2, cap_y
                    ch = f.cap * size / (f.asc + f.desc)
                    px, py = size * 0.16, ch * 0.42
                    box = _round_box(cx - wd / 2 - px, mid - ch / 2 - py, cx + wd / 2 + px, mid + ch / 2 + py, min(size * 0.16, ch))
                    ev.append(f"Dialogue: 0,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['active']}&\\p1}}{box}{{\\p0}}")
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\bord0\\shad0\\c&H{base}&}}{t}")
                else:
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&}}{t}")
            if g_end - b >= 0.02:
                if anim == "pop":
                    ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&\\fscx{p - 5}\\fscy{p - 5}"
                              f"\\t(0,110,0.55,\\fscx100\\fscy100)}}{t}")
                else:
                    ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{st['active'] if anim == 'fill' else base}&}}{t}")
    return head + "\n".join(ev) + "\n"


PIP_W = max(160, int(round(380 * W / 1080)))
PIP_MAX_H = max(140, int(round(300 * H / 1920)))


def _pip_box(facecam):
    if not facecam or len(facecam) != 4:
        return None
    fx, fy, fw, fh = (int(v) for v in facecam)
    if fw <= 8 or fh <= 8:
        return None
    pip_w, pip_h = PIP_W, max(2, int(round(PIP_W * fh / fw)))
    if pip_h > PIP_MAX_H:
        pip_w, pip_h = max(2, int(round(PIP_MAX_H * fw / fh))), PIP_MAX_H
    pip_w, pip_h = pip_w // 2 * 2, pip_h // 2 * 2
    x = max(0, min(W - pip_w, int(round(config.CAM_X * _SX))))
    y = max(0, min(H - pip_h, int(round(config.CAM_Y * _SY))))
    return x, y, pip_w, pip_h


def _filter(layout, fg_h, facecam=None, fill=None):
    # Reset input PTS to 0 right after -ss seek so video frames, audio, and ASS subtitles align with zero keyframe shift.
    head = f"[0:v]setpts=PTS-STARTPTS,fps={config.OUT_FPS}"
    colour = fill
    pip = _pip_box(facecam) if layout == "gameplay" else None
    if pip:
        fx, fy, fw, fh = (int(v) for v in facecam)
        px, py, pw, ph = pip
        return (f"{head},split=2[base][fc];"
                f"[base]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[b];"
                f"[fc]crop={fw}:{fh}:{fx}:{fy},scale={pw}:{ph},setsar=1[p];"
                f"[b][p]overlay={px}:{py}[v0];")
    fill_vf = f"{head},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    if layout == "crop" or (layout == "gameplay" and not facecam):
        return fill_vf + ",setsar=1[v0];"
    if layout == "left":
        return fill_vf + ":0:0,setsar=1[v0];"
    if layout == "right":
        return fill_vf + ":in_w-out_w:0,setsar=1[v0];"
    if layout == "fit":
        return f"{head},scale={W}:{fg_h},pad={W}:{H}:0:(oh-ih)/2:black,setsar=1[v0];"
    if layout == "split":
        half = f"scale={W}:{H // 2}:force_original_aspect_ratio=increase,crop={W}:{H // 2}"
        return (f"{head},split=2[l][r];[l]crop=iw/2:ih:0:0,{half}[t];"
                f"[r]crop=iw/2:ih:iw/2:0,{half}[u];[t][u]vstack,setsar=1[v0];")
    if colour:
        return (f"{head},split=2[a][b];[a]scale=16:16,drawbox=x=0:y=0:w=iw:h=ih:color=0x{colour}:t=fill,scale={W}:{H},setsar=1[bg];"
                f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];"
                f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")
    speed = _effective_render_speed()
    # Option D: downscale -> boxblur -> eq (at tiny resolution) -> upscale for much faster Android blur rendering.
    if speed == "fast":
        bg_vf = f"[a]scale=72:128:force_original_aspect_ratio=increase,crop=72:128,boxblur=3:1,scale={W}:{H}:flags=fast_bilinear[bg];"
    elif speed == "balanced":
        bg_vf = (f"[a]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,boxblur=4:1,"
                 f"eq=brightness=-0.14:saturation=1.15,scale={W}:{H}:flags=bilinear[bg];")
    else:
        bg_vf = (f"[a]scale=135:240:force_original_aspect_ratio=increase,crop=135:240,boxblur=5:2,"
                 f"eq=brightness=-0.14:saturation=1.15,scale={W}:{H}:flags=bilinear[bg];")
    return (f"{head},split=2[a][b];"
            f"{bg_vf}"
            f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];"
            f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")


def _effective_render_speed() -> str:
    """Resolve user render_speed ('auto' -> smart hardware detection)."""
    try:
        pref = str(templates.get_auto_settings().get("render_speed") or "auto").strip().lower()
    except Exception:
        pref = "auto"
    if pref in ("fast", "balanced", "quality"):
        return pref
    try:
        return str(templates.hardware_profile().get("detected") or "balanced")
    except Exception:
        return "balanced"


def _hook_y(layout, hook_y, facecam=None):
    pip = _pip_box(facecam) if layout == "gameplay" else None
    if pip:
        hook_half = int(round(130 * _SY))
        if pip[1] <= hook_y + hook_half and hook_y - hook_half <= pip[1] + pip[3]:
            return min(H - hook_half, pip[1] + pip[3] + int(round(150 * _SY)))
    return hook_y


def _even(v):
    return max(2, int(v) // 2 * 2)


def cam_plan(dst, src_box, src_w, src_h):
    if not dst or not src_box:
        return None
    bw, bh = _even(W * dst["w"] / 100), _even(H * dst["h"] / 100)
    bx, by = max(0, min(W - bw, _even(W * dst["x"] / 100))), max(0, min(H - bh, _even(H * dst["y"] / 100)))
    bw, bh = min(bw, W - bx), min(bh, H - by)
    stack = bw >= W - 4 and (by <= 4 or by + bh >= H - 4)
    if stack:
        bx, bw = 0, W
        by = 0 if by <= 4 else H - bh
    sx, sy = _even(src_w * src_box["x"]) if src_box["x"] else 0, _even(src_h * src_box["y"]) if src_box["y"] else 0
    sw, sh = min(_even(src_w * src_box["w"]), src_w - sx), min(_even(src_h * src_box["h"]), src_h - sy)
    return {"bx": bx, "by": by, "bw": bw, "bh": bh, "sx": sx, "sy": sy, "sw": sw, "sh": sh, "stack": stack,
            "seam": by + bh if by == 0 else by}


QUALITIES = (720, 1080, 1440) if android_bridge.is_android() else (1080, 1440, 2160)
SLACK = 1.4


def needed_height(look, cam_src=None, aspect=16 / 9) -> int:
    look = templates.clean_look(look) if isinstance(look, dict) else templates.legacy()
    gs = look.get("game_src") or {"x": 0, "y": 0, "w": 1.0, "h": 1.0}
    cam = cam_plan(look.get("cam"), cam_src or {"x": 0, "y": 0, "w": 0.22, "h": 0.22}, 1920, 1080) if look.get("cam") else None

    def want(rw, rh, dw, dh):
        return max(dw / (rw * aspect), dh / rh) / SLACK
    if cam and cam["stack"]:
        dw, dh = W, H - cam["bh"]
    elif look["layout"] in _FILLS:
        dw, dh = W, H
    elif look["layout"] == "zoom":
        dw, dh = W, int(round(1000 * _SY))
    elif look["layout"] == "split":
        dw, dh = W * 2, H / 2
    else:
        dw, dh = W, W * gs["h"] / (gs["w"] * aspect)
    need = want(gs["w"], gs["h"], dw, dh)
    if cam:
        box = cam_src or {"w": 0.22, "h": 0.22}
        need = max(need, want(box["w"], box["h"], cam["bw"], cam["bh"]))
    return next((q for q in QUALITIES if q >= need), QUALITIES[-1])


def cam_frame(cam, look_style, out_dir: Path, name: str) -> dict:
    st = look_style or {}
    r, bw, out = int(st.get("r") or 0), int(st.get("bw") or 0), {}
    if not (r or bw):
        return out
    from PIL import Image, ImageDraw
    w, h = cam["bw"], cam["bh"]
    r = int(min(w, h) * min(r, 50) / 100)
    k = 3
    if r:
        m = Image.new("L", (w * k, h * k), 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=255)
        out["mask"] = out_dir / f"{name}.cammask.png"
        m.resize((w, h), Image.LANCZOS).save(out["mask"])
    if bw:
        rgb = tuple(int(str(st.get("bc") or "FFFFFF")[i:i + 2], 16) for i in (0, 2, 4))
        b = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        half = bw * k / 2
        ImageDraw.Draw(b).rounded_rectangle((half, half, w * k - 1 - half, h * k - 1 - half), radius=max(0, (r - bw / 2)) * k,
                                            outline=rgb + (255,), width=bw * k)
        out["border"] = out_dir / f"{name}.camborder.png"
        b.resize((w, h), Image.LANCZOS).save(out["border"])
    return out


def cam_filter(cam, layout, fg_h, crop="", frame=None):
    frame = frame or {}
    fps = config.OUT_FPS
    if cam["stack"]:
        gy, gh = (cam["bh"], H - cam["bh"]) if cam["by"] == 0 else (0, cam["by"])
        game = (f"[s0]{crop}setpts=PTS-STARTPTS,fps={fps},format=yuv420p,scale={W}:{gh}:force_original_aspect_ratio=increase,crop={W}:{gh},"
                f"pad={W}:{H}:0:{gy}:black,setsar=1[vg];")
    else:
        game = _filter(layout, fg_h).replace("[0:v]", "[s0]" + crop, 1).replace("[v0];", "[vg];")
    return ("[0:v]split=2[s0][s1];" + game +
            f"[s1]setpts=PTS-STARTPTS,fps={fps},format=yuv420p,crop={cam['sw']}:{cam['sh']}:{cam['sx']}:{cam['sy']},"
            f"scale={cam['bw']}:{cam['bh']}:force_original_aspect_ratio=increase,crop={cam['bw']}:{cam['bh']},setsar=1"
            + (f",format=rgba[cr];[{frame['mask']}:v]format=gray,scale={cam['bw']}:{cam['bh']}[cmk];[cr][cmk]alphamerge[cm];"
               if "mask" in frame else "[cm];")
            + (f"[vg][cm]overlay={cam['bx']}:{cam['by']}:shortest=1[vc];[vc][{frame['border']}:v]overlay={cam['bx']}:{cam['by']}:shortest=1[v0];"
               if "border" in frame else f"[vg][cm]overlay={cam['bx']}:{cam['by']}:shortest=1[v0];"))


LOGO_BOX = {"s": (max(100, int(220 * _SX)), max(36, int(70 * _SY))),
            "m": (max(140, int(320 * _SX)), max(50, int(100 * _SY))),
            "l": (max(180, int(420 * _SX)), max(65, int(130 * _SY)))}
LOGO_AT = {"tl": "30:38", "tc": "(W-w)/2:38", "tr": "W-w-30:38", "bl": "30:H-h-200", "bc": "(W-w)/2:H-h-200", "br": "W-w-30:H-h-200"}
LOGO_STILL, LOGO_MOVING = (".png", ".jpg", ".jpeg", ".webp"), (".gif", ".mp4", ".mov", ".webm")


def _logo(logo, n):
    path = Path(logo["path"])
    ext = path.suffix.lower()
    args = ["-ignore_loop", "0"] if ext == ".gif" else ["-stream_loop", "-1"] if ext in LOGO_MOVING else ["-loop", "1"]
    if logo.get("pos") == "full":
        return args + ["-i", str(path)], f"[{n}:v]scale={W}:{H},format=rgba[lg]", "0:0"
    bw, bh = LOGO_BOX.get(logo.get("size"), LOGO_BOX["m"])
    return (args + ["-i", str(path)], f"[{n}:v]scale=w={bw}:h={bh}:force_original_aspect_ratio=decrease,format=rgba[lg]",
            LOGO_AT.get(logo.get("pos"), LOGO_AT["tl"]))


_qsv_ok = None
RENDER_SECONDS = 600


def render_clip(src: Path, out_dir: Path, name: str, clip: dict, words: list, src_w: int, src_h: int, extras: dict = None) -> dict:
    extras = extras or {}
    start, end = float(clip["start"]), float(clip["end"])
    if start < 0:
        start = 0.0
    if end <= start:
        raise ValueError(f"Invalid clip timestamps: start ({start:.2f}s) must be before end ({end:.2f}s).")
    out_dir.mkdir(parents=True, exist_ok=True)
    look = templates.clean_look(clip["look"]) if isinstance(clip.get("look"), dict) else templates.legacy(clip.get("style", "bounce"), clip.get("layout", "blur"))
    gs, crop = look.get("game_src"), ""
    if gs:
        gx, gy = _even(src_w * gs["x"]) if gs["x"] else 0, _even(src_h * gs["y"]) if gs["y"] else 0
        gw, gh = min(_even(src_w * gs["w"]), src_w - gx), min(_even(src_h * gs["h"]), src_h - gy)
        if gw < 2 or gh < 2:
            gs, crop = None, ""
        else:
            crop = f"crop={gw}:{gh}:{gx}:{gy},"
    seen_w, seen_h = (gw, gh) if gs else (src_w, src_h)
    want = look["layout"]
    if want == "podcast":
        want = "split" if seen_w >= seen_h * 1.25 else "crop"
    elif want == "track":
        want = "crop"
    layout, fg_h, hook_y, cap_y = geometry(seen_w, seen_h, want)
    cam = cam_plan(look.get("cam"), look.get("cam_src") or extras.get("cam"), src_w, src_h)
    face = clip.get("facecam") if layout == "gameplay" and not cam and not gs else None
    if layout == "gameplay" and not (face and len(face) == 4):
        layout, face = "crop", None
    hook_y = _hook_y(layout, hook_y, face)
    if cam and cam["stack"]:
        cap_y = cam["seam"]
        hook_y = H - int(round(380 * _SY)) if cam["by"] == 0 else int(round(300 * _SY))
    if look["cap"]["y"] is not None:
        cap_y = int(H * look["cap"]["y"] / 100)
    if look["hook"]["y"] is not None:
        hook_y = int(H * look["hook"]["y"] / 100)
    info = {"emoji": []}
    show_caps = look["cap"]["show"] and clip.get("captions", True) is not False
    ass = build_ass(words if show_caps else [], start, end, clip.get("hook", ""), look["cap"], clip.get("highlight_words", []),
                    hook_y, cap_y, note=extras.get("note", ""), info=info, show_hook=look["hook"]["show"],
                    hook_look=look["hook"], script=clip.get("script") or "")
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        meta = {"title": clip.get("title") or "", "description": clip.get("description") or "", "comment": clip.get("description") or ""}
        got = _render_in(work, src, out_dir, name, start, end, layout, fg_h, ass, look, cam, crop, face, info, extras, meta)
        got = _add_music(clip, work, out_dir, name, got)
        got = _add_sfx(clip, work, out_dir, name, got)
        return dict(got, layout=layout, hook_y=hook_y, cap_y=cap_y)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cut_clip(full: Path, out_dir: Path, name: str, a: float, b: float, meta=None) -> dict:
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, a):.3f}", "-i", str(full), "-t", f"{b - a:.3f}",
               "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-crf", "22", "-preset", "veryfast", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-ar", "48000"]
        for k, v in (meta or {}).items():
            if v:
                cmd += ["-metadata", f"{k}={v}"]
        cmd += ["-movflags", "+faststart", f"{name}.mp4"]
        if android_bridge.is_android():
            rc, out = android_bridge.run_ffmpeg(cmd, cwd=work)
            if rc != 0:
                raise RuntimeError(f"Cutting the clip failed: {out[-600:]}")
        else:
            p = subprocess.run(cmd, cwd=work, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=RENDER_SECONDS)
            if p.returncode != 0:
                raise RuntimeError(f"Cutting the clip failed: {p.stderr[-600:]}")
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{min(1.2, (b - a) / 2):.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
             "-q:v", "3", f"{name}.jpg"], cwd=work)
        for ext in ("mp4", "jpg"):
            shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
        return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _add_music(clip, work: Path, out_dir: Path, name: str, res: dict) -> dict:
    mode = str(clip.get("music_mode") or "off").lower()
    if mode not in ("trending_manual", "auto_royalty_free", "auto"):
        return res
    from . import music as _music
    mp4 = out_dir / res["file"]
    analysis = _music.analyze_clip_audio(mp4)
    res["music_detected"] = bool(analysis.get("has_background_music"))
    res["audio_analysis"] = analysis
    res["music_applied"] = False
    res["music_mode"] = mode
    if mode == "trending_manual" or analysis.get("has_background_music"):
        return res
    rec = _music.recommend_music(
        title=clip.get("title") or "", description=clip.get("description") or "",
        hook=clip.get("hook") or "", hashtags=clip.get("hashtags") or [],
        transcript=clip.get("spoken") or clip.get("transcript") or "",
        audio_analysis=analysis,
    )
    volume = float(clip.get("music_volume") or 0.16)
    track, track_path = None, None
    if mode == "auto":
        planned_tid = str(clip.get("music_track") or "").strip()
        if planned_tid:
            track, track_path = _music.get_track(planned_tid)
            if not track_path and not planned_tid.startswith("lib-"):
                track, track_path = _music.get_track(f"lib-{planned_tid}")
        if track and track_path:
            res["music_tone"] = rec.get("tone") or {}
            res["music_match"] = "planned"
            res["music_reason"] = f"Using planned track '{track['name']}'"
        else:
            auto = rec.get("mode_3_auto") or {}
            tid = str(auto.get("recommended_track_id") or "").strip()
            if tid:
                track, track_path = _music.get_track(tid)
            if abs(volume - 0.16) < 0.001:
                volume = float(auto.get("default_volume") or volume)
            res["music_tone"] = auto.get("tone") or rec.get("tone") or {}
            res["music_match"] = auto.get("match") or ""
            res["music_reason"] = auto.get("reason") or ""
    else:
        tid = str(clip.get("music_track") or "").strip()
        track, track_path = _music.get_track(tid) if tid else (None, None)
        if not track_path:
            rec_id = (rec.get("mode_2_auto_royalty_free") or {}).get("recommended_track_id") or ""
            if rec_id:
                track, track_path = _music.get_track(rec_id)
    if not (track and track_path):
        res["music_note"] = "No royalty-free track matched this clip's tone, so it kept its own sound."
        return res
    mixed = work / f"{name}_mixed.mp4"
    _music.mix_background_music(mp4, track_path, mixed, music_volume=volume)
    shutil.move(str(mixed), str(mp4))
    res["music_applied"] = True
    res["music_track"] = track["id"]
    res["music_track_name"] = track["name"]
    res["music_volume"] = round(volume, 3)
    return res


def _add_sfx(clip, work: Path, out_dir: Path, name: str, res: dict) -> dict:
    """Mix planned Auto Style SFX cues into the rendered clip when present."""
    cues = clip.get("auto_sfx") or (clip.get("auto_plan") or {}).get("sfx") or []
    if not cues or not isinstance(cues, list):
        return res
    from . import music as _music
    mp4 = out_dir / res["file"]
    mixed = work / f"{name}_sfx.mp4"
    try:
        out_p, count = _music.mix_sfx_cues(mp4, cues, mixed)
        if count > 0 and out_p == mixed and mixed.is_file():
            shutil.move(str(mixed), str(mp4))
            res["sfx_applied"] = True
            res["sfx_count"] = count
        else:
            res["sfx_applied"] = False
            res["sfx_count"] = 0
    except Exception as e:  # noqa: BLE001 - SFX failure must never drop the rendered clip
        mixed.unlink(missing_ok=True)
        pxlog.log("warn", "render", "add_sfx_failed", "fallback", error_msg=str(e)[:300], context={"clip": name})
        res["sfx_applied"] = False
        res["sfx_error"] = str(e)[:200]
    return res


def _render_in(work: Path, src: Path, out_dir: Path, name: str, start, end, layout, fg_h, ass: str, look, cam, crop, face,
               info, extras, meta) -> dict:
    global _qsv_ok
    (work / f"{name}.ass").write_text(ass, encoding="utf-8")
    (work / "f").mkdir()
    for f in config.FONTS_DIR.glob("*.ttf"):
        shutil.copyfile(f, work / "f" / f.name)
    more, last, n, frame = [], "v1", 1, {}
    if cam:
        for k, f in cam_frame(cam, look.get("cam_style"), work, name).items():
            more += ["-loop", "1", "-i", f.name]
            frame[k] = n
            n += 1
    if cam:
        fc = cam_filter(cam, layout, fg_h, crop, frame)
    else:
        fc = _filter(layout, fg_h, face, (look or {}).get("fill") if isinstance(look, dict) else None).replace("[0:v]", "[0:v]" + crop, 1)
    fc += f"[v0]ass={name}.ass:fontsdir=f[v1]"
    logo = extras.get("logo")
    if logo and Path(logo.get("path", "")).is_file():
        args, scale, at = _logo(logo, n)
        more += args
        fc += f";{scale};[{last}][lg]overlay={at}:shortest=1[vl]"
        last, n = "vl", n + 1
    for i, e in enumerate(info["emoji"]):
        png = work / f"{name}.e{i}.png"
        if emoji_png(e["ch"], png, e["size"]):
            more += ["-loop", "1", "-i", png.name]
            hi_, ho_ = info.get("hook_in") or (0.0, 0.16), info.get("hook_out")
            fc += (f";[{n}:v]format=rgba,{_emoji_fade(hi_[0], hi_[1], ho_, 0)}[e{i}];"
                   f"[{last}][e{i}]overlay={e['x']}:{e['y']}:shortest=1[ve{i}]")
            last, n = f"ve{i}", n + 1
    dur_s = max(0.2, end - start)
    # Sample-exact head + tail fades (areverse avoids AAC duration-rounding mismatches on tail cuts)
    afade = ",afade=t=in:st=0:d=0.14,areverse,afade=t=in:st=0:d=0.22,areverse" if dur_s > 0.5 else ""
    af_filter = (
        f"asetpts=PTS-STARTPTS,aresample=async=1:first_pts=0,acompressor=threshold=-18dB:ratio=3:attack=10:release=120,alimiter=limit=0.92{afade}"
        if android_bridge.is_android()
        else f"asetpts=PTS-STARTPTS,aresample=async=1:first_pts=0,loudnorm=I=-14:TP=-1.5:LRA=11{afade}"
    )
    base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src), *more,
            "-filter_complex", fc, "-map", f"[{last}]", "-map", "0:a:0", "-af", af_filter,
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-r", str(config.OUT_FPS), "-fps_mode", "cfr", "-g", "30", "-keyint_min", "30", "-sc_threshold", "0",
            "-avoid_negative_ts", "make_zero"]
    for k, v in (meta or {}).items():
        if v:
            base += ["-metadata", f"{k}={v}"]
    base += ["-movflags", "+faststart", "-pix_fmt"]
    encoders = []
    if android_bridge.is_android() and android_bridge.mediacodec_ok():
        encoders.append(("mediacodec", ["yuv420p", "-c:v", "h264_mediacodec", "-b:v", "2800k"]))
    elif not android_bridge.is_android() and _qsv_ok is not False:
        encoders.append(("qsv", ["nv12", "-c:v", "h264_qsv", "-global_quality", "23", "-preset", "fast"]))
    x264_preset = "ultrafast" if _effective_render_speed() == "fast" else "veryfast"
    encoders.append(("x264", ["yuv420p", "-c:v", "libx264", "-crf", "23", "-preset", x264_preset, "-maxrate", "3500k", "-bufsize", "7000k"]))
    err, ok, mc_failed = None, False, False
    for label, enc in encoders:
        if android_bridge.is_android():
            rc, out = android_bridge.run_ffmpeg(base + enc + [f"{name}.mp4"], cwd=work)
            if rc == 0:
                ok = True
                if mc_failed:
                    android_bridge.disable_mediacodec()
                break
            err = out[-1200:]
            (work / f"{name}.mp4").unlink(missing_ok=True)
            if label == "mediacodec":
                mc_failed = True
            pxlog.log("warn", "render", f"encoder_{label}_failed", "fallback", error_code=f"FFMPEG_{rc}", error_msg=err[:400], context={"clip": name})
        else:
            p = subprocess.run(base + enc + [f"{name}.mp4"], cwd=work, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=RENDER_SECONDS)
            if p.returncode == 0:
                if label == "qsv":
                    _qsv_ok = True
                ok = True
                break
            err = p.stderr[-1200:]
            if label == "qsv":
                _qsv_ok = False
    if not ok:
        raise RuntimeError(f"Render failed: {err}")
    cover_t = min(1.2, (end - start) / 2)
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{cover_t:.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
         "-q:v", "3", f"{name}.jpg"], cwd=work)
    for ext in ("mp4", "jpg", "ass"):
        shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}
