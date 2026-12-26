"""Templates: how a clip looks (23 built-in styles + Auto AI style + custom templates)."""
import copy
import json
import re
import secrets
import threading
from pathlib import Path

from . import config, ctx

FONTS = {
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Poppins Black": "Poppins-Black.ttf",
    "Anton": "Anton-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
    "Bebas Neue": "BebasNeue-Regular.ttf",
    "Bangers": "Bangers-Regular.ttf",
    "Luckiest Guy": "LuckiestGuy-Regular.ttf",
    "Lilita One": "LilitaOne-Regular.ttf",
    "Titan One": "TitanOne-Regular.ttf",
    "Permanent Marker": "PermanentMarker-Regular.ttf",
    "Righteous": "Righteous-Regular.ttf",
    "Kanit ExtraBold": "Kanit-ExtraBold.ttf",
    "Barlow Condensed ExtraBold": "BarlowCondensed-ExtraBold.ttf",
    "Paytone One": "PaytoneOne-Regular.ttf",
    "Bungee": "Bungee-Regular.ttf",
    "Rubik Mono One": "RubikMonoOne-Regular.ttf",
    "Black Ops One": "BlackOpsOne-Regular.ttf",
    "Press Start 2P": "PressStart2P-Regular.ttf",
    "Pacifico": "Pacifico-Regular.ttf",
    "Russo One": "RussoOne-Regular.ttf",
}
ANIMS = {"pop": "Pop", "box": "Box", "fill": "Fill", "none": "Plain"}
HOOK_IN = ("none", "fade", "pop", "zoom", "down", "up", "bounce", "words")
HOOK_OUT = ("none", "fade", "pop", "zoom", "up", "down")
HOOK_SPEEDS = ("quick", "normal", "slow")
ALIGNS = ("center", "left", "right")
LAYOUTS = ("blur", "zoom", "crop", "left", "right", "fit", "split", "gameplay", "podcast", "track")
MAX_OWN = 30

_CAP = {
    "show": True, "anim": "pop", "font": "Poppins ExtraBold", "color": "FFFFFF", "hi": "FFF000", "key": "FFFFFF",
    "outline": 7, "shadow": False, "size": 132, "per": 3, "upper": True, "pop": 112, "y": None, "bg": False, "bgc": "000000",
}
_HOOK = {"show": True, "y": None, "font": "Poppins ExtraBold", "color": "0E1014", "bg": True, "bgc": "FFFFFF"}


def _look(cap=None, layout="blur", hook=None, cam=None, fill=None):
    return {"cap": {**_CAP, **(cap or {})}, "hook": {**_HOOK, **(hook or {})}, "layout": layout, "cam": cam, "fill": fill,
            "cam_src": None, "game_src": None}


LEGACY = {
    "bounce": {},
    "hype": {"font": "Anton", "size": 152, "hi": "FF3C3C", "key": "FFD700", "per": 2, "pop": 114},
    "clean": {"size": 100, "hi": "FFD76B", "outline": 5, "upper": False, "per": 4, "pop": 106},
}
LEGACY_NAMES = {"bounce": "Bounce", "hype": "Hype", "clean": "Clean"}
LAYOUT_NAMES = {
    "blur": "Full + blur", "zoom": "Zoomed in", "crop": "Fill the screen",
    "left": "Fill, keep the left side", "right": "Fill, keep the right side", "fit": "Full frame on black",
    "split": "Split screen (two people)", "gameplay": "Gameplay + facecam on the left",
    "podcast": "Podcast split (two speakers)", "track": "Follow the speaker",
}

BUILTIN = [
    {"id": "b-bounce", "name": "Bounce", "look": _look(LEGACY["bounce"])},
    {"id": "b-hype", "name": "Hype", "look": _look(LEGACY["hype"])},
    {"id": "b-clean", "name": "Clean", "look": _look(LEGACY["clean"])},
    {"id": "b-box", "name": "Box", "look": _look({"anim": "box", "font": "Poppins Black", "size": 118, "hi": "FF2E63",
                                                  "outline": 0, "shadow": True, "per": 3})},
    {"id": "b-fill", "name": "Fill", "look": _look({"anim": "fill", "font": "Titan One", "size": 112, "hi": "4ADE80",
                                                    "outline": 8, "upper": False, "per": 4})},
    {"id": "b-word", "name": "One word", "look": _look({"font": "Luckiest Guy", "size": 172, "hi": "FFE600", "outline": 9, "per": 1, "pop": 108})},
    {"id": "b-minimal", "name": "Minimal", "look": _look({"anim": "none", "size": 80, "outline": 0, "shadow": True,
                                                          "upper": False, "per": 5, "y": 76}, hook={"show": False})},
    {"id": "b-full", "name": "Full screen", "look": _look(LEGACY["hype"], layout="crop")},
    {"id": "b-podcast", "name": "Podcast split", "look": _look(LEGACY["bounce"], layout="podcast")},
    {"id": "b-standup", "name": "Stand-up", "look": _look(LEGACY["bounce"], layout="track", hook={"bg": False, "color": "FFFFFF", "font": "Bebas Neue", "size": 148,
                                                                                                 "outline": 6, "upper": True, "in": "zoom"})},
    {"id": "b-cam", "name": "Cam on top", "look": _look(LEGACY["bounce"], layout="crop", cam={"x": 0, "y": 0, "w": 100, "h": 40})},
    {"id": "b-news", "name": "Breaking", "look": _look({"font": "Poppins ExtraBold", "size": 96, "hi": "FFE600", "outline": 0, "per": 3,
                                                        "pop": 108, "bg": True, "bgc": "E11D48", "y": 72},
                                                       hook={"y": 20, "bgc": "0E1014", "color": "FFFFFF", "upper": True,
                                                             "size": 100, "r": 4, "in": "down"}, fill="FFFFFF")},
    {"id": "b-sticker", "name": "Sticker", "look": _look({"font": "Luckiest Guy", "size": 128, "hi": "FFE600", "key": "FF8B33",
                                                          "outline": 10, "per": 2, "pop": 114},
                                                         hook={"bgc": "FFE600", "color": "0E1014", "font": "Poppins ExtraBold", "rot": -5,
                                                               "size": 106, "r": 10, "in": "pop", "y": 20})},
    {"id": "b-gamer", "name": "Gamer", "look": _look({"font": "Bangers", "size": 140, "hi": "22D3EE", "key": "A3E635", "outline": 11,
                                                      "per": 2, "pop": 116, "shadow": True},
                                                     hook={"bgc": "7C3AED", "color": "FFFFFF", "font": "Poppins ExtraBold", "size": 116, "rot": 3,
                                                           "r": 14, "in": "bounce", "y": 20})},
    {"id": "b-cinema", "name": "Cinematic", "look": _look({"anim": "none", "font": "Bebas Neue", "size": 104, "outline": 4, "shadow": True,
                                                           "per": 4, "y": 80}, layout="crop",
                                                          hook={"bg": False, "color": "FFFFFF", "font": "Bebas Neue", "size": 146,
                                                                "outline": 4, "upper": True, "y": 17, "out": "fade", "after": 4, "speed": "slow"})},
    {"id": "b-talk", "name": "Talk show", "look": _look({"anim": "fill", "font": "Poppins ExtraBold", "size": 92, "hi": "7DD3FC",
                                                         "outline": 6, "shadow": True, "upper": False, "per": 4, "y": 68},
                                                        hook={"y": 17, "size": 104, "r": 14, "in": "up", "bgc": "0F172A", "color": "7DD3FC"}, layout="zoom")},
    {"id": "b-marker", "name": "Marker", "look": _look({"font": "Permanent Marker", "size": 116, "hi": "FF6B6B", "key": "FFE600",
                                                        "outline": 8, "upper": False, "per": 3, "pop": 110},
                                                       hook={"font": "Permanent Marker", "rot": 4, "size": 98, "r": 6, "in": "pop", "y": 20}, fill="F4EBDD")},
    {"id": "b-redbox", "name": "Red box", "look": _look({"anim": "box", "font": "Poppins ExtraBold", "size": 104, "hi": "E11D48",
                                                         "outline": 0, "shadow": True, "per": 2, "y": 70},
                                                        hook={"y": 20, "bgc": "E11D48", "color": "FFFFFF", "size": 100, "r": 8, "in": "down"})},
    {"id": "b-karaoke", "name": "Karaoke", "look": _look({"anim": "fill", "font": "Lilita One", "size": 128, "hi": "FFC300",
                                                          "outline": 10, "per": 3, "upper": False},
                                                         hook={"bgc": "0E1014", "color": "FFFFFF", "font": "Poppins ExtraBold", "size": 106,
                                                               "r": 60, "in": "zoom", "y": 17}, layout="zoom", fill="14213D")},
    {"id": "b-docu", "name": "Documentary", "look": _look({"anim": "none", "font": "Poppins ExtraBold", "size": 82, "outline": 0,
                                                           "upper": False, "per": 5, "bg": True, "bgc": "0E1014", "y": 84}, layout="zoom",
                                                          hook={"bg": False, "color": "FFFFFF", "font": "Poppins ExtraBold", "size": 110,
                                                                "outline": 7, "y": 17, "in": "words"}, fill="0E1014")},
    {"id": "b-money", "name": "Money", "look": _look({"font": "Titan One", "size": 124, "hi": "22C55E", "key": "FFE600", "outline": 11,
                                                      "per": 2, "pop": 116},
                                                     hook={"bgc": "22C55E", "color": "0E1014", "font": "Poppins ExtraBold", "size": 104,
                                                           "rot": -4, "r": 18, "in": "bounce", "y": 17}, layout="zoom")},
    {"id": "b-neon", "name": "Neon", "look": _look({"font": "Righteous", "size": 118, "hi": "FF4FD8", "key": "39FF88", "outline": 5,
                                                    "shadow": True, "per": 3, "pop": 112},
                                                   hook={"bgc": "111827", "color": "39FF88", "font": "Poppins ExtraBold", "size": 104, "r": 20,
                                                         "in": "fade", "y": 17}, layout="zoom")},
    {"id": "b-viral", "name": "Viral", "look": _look({"font": "Bangers", "size": 168, "hi": "FFFFFF", "key": "FFFFFF", "outline": 12,
                                                      "per": 1, "pop": 108, "y": 80},
                                                     hook={"bgc": "FFFFFF", "color": "0E1014", "font": "Poppins ExtraBold", "size": 84,
                                                           "r": 4, "in": "none", "y": 13}, layout="crop")},
]

ABOUT = {
    "b-bounce": "classic bouncy captions, everyday clips",
    "b-hype": "loud hype, sports, gaming, motivation",
    "b-clean": "calm clean subtitles, education, serious talk",
    "b-box": "pink word box, punchy opinions",
    "b-fill": "playful green fill, music, fun",
    "b-word": "one huge word at a time, fast funny moments",
    "b-minimal": "small, quiet, no heading, cinematic or storytelling",
    "b-full": "full screen face, one person talking to the camera",
    "b-podcast": "two people talking, podcast or interview",
    "b-standup": "one person moving on a stage: stand-up, a talk",
    "b-cam": "streamer cam on top",
    "b-news": "news, facts, serious talk",
    "b-sticker": "funny moments, memes",
    "b-gamer": "gaming, streams, reactions",
    "b-cinema": "cinematic, travel, storytelling",
    "b-talk": "podcast, interview, talking",
    "b-marker": "creative, vlogs, casual",
    "b-redbox": "bold opinions, debates",
    "b-karaoke": "music, singing, fun",
    "b-docu": "documentary, education, history",
    "b-money": "business, money, hustle",
    "b-neon": "tech, night, nightlife",
    "b-viral": "streamer moments, reposts, reactions",
}
AUTO_ID = "auto"
DEFAULT_ID = "b-bounce"
_BY_ID = {t["id"]: t for t in BUILTIN}

AUTO_INTENSITIES = ("subtle", "medium", "high")
RENDER_SPEEDS = ("auto", "fast", "balanced", "quality")
AUTO_EFFECTS = ("zoom_punch", "shake", "flash", "slow_motion", "speed_up")
AUTO_SFX_GROUPS = {
    "Reactions": ("ding", "bong", "glass-ting", "wrong", "huh", "bell", "ding-ding", "tick-tock", "sad-trombone"),
    "Transitions": ("glitch", "scratch", "swoop-up", "swoop-down", "whoosh", "riser"),
    "Pops and clicks": ("pop", "click", "drop", "pluck", "toggle"),
}
AUTO_STYLE_DEFAULTS = {
    "add_music": True,
    "add_sfx": True,
    "add_effects": True,
    "change_styles": True,
    "switch_style": False,
    "intensity": "medium",
    "use_ai": True,
    "music_volume": 0.16,
    "sfx_volume": 0.45,
    "render_speed": "auto",
}


def clean_auto_settings(raw) -> dict:
    """Validate and normalize Auto Style feature toggles and intensity settings."""
    r = raw if isinstance(raw, dict) else {}
    d = AUTO_STYLE_DEFAULTS
    intensity = str(r.get("intensity", d["intensity"]) or d["intensity"]).strip().lower()
    if intensity not in AUTO_INTENSITIES:
        intensity = d["intensity"]
    render_speed = str(r.get("render_speed", d["render_speed"]) or d["render_speed"]).strip().lower()
    if render_speed not in RENDER_SPEEDS:
        render_speed = d["render_speed"]
    try:
        mvol = max(0.0, min(0.6, float(r.get("music_volume", d["music_volume"]))))
    except (TypeError, ValueError):
        mvol = d["music_volume"]
    try:
        svol = max(0.0, min(1.0, float(r.get("sfx_volume", d["sfx_volume"]))))
    except (TypeError, ValueError):
        svol = d["sfx_volume"]
    return {
        "add_music": bool(r.get("add_music", d["add_music"])),
        "add_sfx": bool(r.get("add_sfx", d["add_sfx"])),
        "add_effects": bool(r.get("add_effects", d["add_effects"])),
        "change_styles": bool(r.get("change_styles", d["change_styles"])),
        "switch_style": bool(r.get("switch_style", d["switch_style"])),
        "intensity": intensity,
        "use_ai": bool(r.get("use_ai", d["use_ai"])),
        "music_volume": round(mvol, 2),
        "sfx_volume": round(svol, 2),
        "render_speed": render_speed,
    }


def hardware_profile() -> dict:
    """Detect device CPU/RAM/ABI/MediaCodec capabilities and recommend a render speed tier."""
    import os
    import struct
    cores = int(os.cpu_count() or 4)
    is_64bit = struct.calcsize("P") == 8
    ram_gb = 0.0
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for ln in fh:
                if ln.startswith("MemTotal:"):
                    kb = int(ln.split()[1])
                    ram_gb = round(kb / (1024 * 1024), 1)
                    break
    except Exception:
        pass
    mediacodec = False
    try:
        from . import android_bridge
        if android_bridge.is_android():
            mediacodec = bool(android_bridge.mediacodec_ok())
    except Exception:
        pass
    if not is_64bit or (ram_gb and ram_gb <= 3.2) or cores <= 4:
        detected = "fast"
    elif ram_gb >= 5.5 and cores >= 8 and mediacodec:
        detected = "quality"
    else:
        detected = "balanced"
    return {
        "detected": detected,
        "cores": cores,
        "ram_gb": ram_gb,
        "is_64bit": is_64bit,
        "mediacodec": mediacodec,
    }


def get_auto_settings() -> dict:
    return clean_auto_settings(_read().get("auto_settings"))


def save_auto_settings(raw) -> dict:
    with _lock:
        d = _read()
        cleaned = clean_auto_settings(raw)
        d["auto_settings"] = cleaned
        _write(d)
        return copy.deepcopy(cleaned)

_lock = threading.RLock()
_sample_lock = threading.Lock()
_mem: dict = {}


def _hex(v, d):
    v = str(v or "").strip().lstrip("#").upper()
    return v if re.fullmatch(r"[0-9A-F]{6}", v) else d


def _num(v, lo, hi, d):
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        return d


def _pct(v):
    if v in (None, "", "auto"):
        return None
    try:
        return max(5.0, min(95.0, round(float(v), 1)))
    except (TypeError, ValueError):
        return None


def clean_look(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    c = raw.get("cap") if isinstance(raw.get("cap"), dict) else {}
    h = raw.get("hook") if isinstance(raw.get("hook"), dict) else {}
    cap = {
        "show": bool(c.get("show", True)),
        "anim": c.get("anim") if c.get("anim") in ANIMS else _CAP["anim"],
        "font": c.get("font") if c.get("font") in FONTS else _CAP["font"],
        "color": _hex(c.get("color"), _CAP["color"]),
        "hi": _hex(c.get("hi"), _CAP["hi"]),
        "key": _hex(c.get("key"), _hex(c.get("color"), _CAP["key"])),
        "outline": _num(c.get("outline"), 0, 14, _CAP["outline"]),
        "shadow": bool(c.get("shadow")),
        "size": _num(c.get("size"), 60, 200, _CAP["size"]),
        "per": _num(c.get("per"), 1, 5, _CAP["per"]),
        "upper": bool(c.get("upper", _CAP["upper"])),
        "pop": _num(c.get("pop"), 100, 120, _CAP["pop"]),
        "y": _pct(c.get("y")),
        "bg": bool(c.get("bg")),
        "bgc": _hex(c.get("bgc"), _CAP["bgc"]),
    }
    hook = {
        "show": bool(h.get("show", True)),
        "y": _pct(h.get("y")),
        "font": h.get("font") if h.get("font") in FONTS else _HOOK["font"],
        "color": _hex(h.get("color"), _HOOK["color"]),
        "bg": bool(h.get("bg", True)),
        "bgc": _hex(h.get("bgc"), _HOOK["bgc"]),
    }
    hook["outline"] = _num(h.get("outline"), 0, 14, 0 if hook["bg"] else 6)
    hook["size"] = _num(h.get("size"), 60, 160, 96)
    hook["upper"] = bool(h.get("upper"))
    hook["in"] = h.get("in") if h.get("in") in HOOK_IN else "fade"
    hook["out"] = h.get("out") if h.get("out") in HOOK_OUT else "none"
    hook["after"] = _num(h.get("after"), 2, 15, 4)
    hook["speed"] = h.get("speed") if h.get("speed") in HOOK_SPEEDS else "quick"
    hook["align"] = h.get("align") if h.get("align") in ALIGNS else "center"
    hook["rot"] = _num(h.get("rot"), -10, 10, 0)
    hook["r"] = None if h.get("r") in (None, "") else _num(h.get("r"), 0, 60, 26)
    from . import facecam
    cs = raw.get("cam_style") if isinstance(raw.get("cam_style"), dict) else {}
    cam_style = {"r": _num(cs.get("r"), 0, 50, 0), "bw": _num(cs.get("bw"), 0, 24, 0), "bc": _hex(cs.get("bc"), "FFFFFF")}
    layout = raw.get("layout") if raw.get("layout") in LAYOUTS else "blur"
    cam = None if layout in ("podcast", "track") else _cam(raw.get("cam"))
    fill = _hex(raw.get("fill"), "") if raw.get("fill") and layout in ("blur", "zoom") else None
    return {
        "cap": cap,
        "hook": hook,
        "cam": cam,
        "cam_style": cam_style,
        "fill": fill or None,
        "cam_src": facecam.clean(raw.get("cam_src")),
        "game_src": facecam.clean(raw.get("game_src")),
        "layout": layout,
    }


def hook_moves(look) -> bool:
    h = (look or {}).get("hook") or {}
    return h.get("in", "fade") not in ("fade", "none") or h.get("out", "none") != "none"


def _cam(v):
    if not isinstance(v, dict):
        return None
    try:
        w, h = max(15.0, min(100.0, float(v["w"]))), max(8.0, min(100.0, float(v["h"])))
        x, y = max(0.0, min(100.0 - w, float(v["x"]))), max(0.0, min(100.0 - h, float(v["y"])))
    except (KeyError, TypeError, ValueError):
        return None
    return {"x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1)}


def legacy(style="bounce", layout="blur") -> dict:
    return _look(LEGACY.get(style, LEGACY["bounce"]), layout if layout in LAYOUTS else "blur")


def _name(v):
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f<>{}]+", " ", str(v or ""))).strip()[:40]


def _file():
    return config.user_dir(ctx.uid()) / "templates.json"


def _read() -> dict:
    u = ctx.uid()
    got = _mem.get(u)
    if got is None:
        try:
            raw = json.loads(_file().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
        own = []
        for t in raw.get("list") or []:
            if isinstance(t, dict) and re.fullmatch(r"t-[0-9a-f]{8}", str(t.get("id", ""))):
                own.append({"id": t["id"], "name": _name(t.get("name")) or "My style", "look": clean_look(t.get("look"))})
        got = {
            "list": own[:MAX_OWN],
            "default": str(raw.get("default") or ""),
            "auto_settings": clean_auto_settings(raw.get("auto_settings")),
        }
        _mem[u] = got
    return copy.deepcopy(got)


def _write(data: dict):
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(f)
        _mem[ctx.uid()] = copy.deepcopy(data)
    ctx.bump()


def all_templates() -> dict:
    from . import render
    d = _read()
    hq = lambda t: dict(t, hq=render.needed_height(t["look"]) > 1080)  # noqa: E731
    return {
        "builtin": [hq(dict(t, builtin=True)) for t in copy.deepcopy(BUILTIN)],
        "own": [hq(t) for t in d["list"]],
        "default": default_id(d),
        "fonts": dict(FONTS),
        "anims": ANIMS,
        "layouts": LAYOUT_NAMES,
        "em": {n: round(render._Font.get(n).em(1), 4) for n in FONTS},
        "hk": {n: round(render.hook_scale(n), 4) for n in FONTS},
        "auto_settings": clean_auto_settings(d.get("auto_settings")),
        "auto_effects": list(AUTO_EFFECTS),
        "auto_sfx_groups": {k: list(v) for k, v in AUTO_SFX_GROUPS.items()},
        "sample_cam": _sample_cam_quiet(),
        "sample_v": sample_v(),
    }


def _sample_cam_quiet():
    f = config.user_dir(ctx.uid()) / "style-sample-cam.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("cam") if f.is_file() else None
    except Exception:  # noqa: BLE001
        return None


def default_id(d=None) -> str:
    d = d or _read()
    ids = {t["id"] for t in d["list"]} | set(_BY_ID) | {AUTO_ID}
    return d["default"] if d["default"] in ids else AUTO_ID


def get(tid):
    if tid in _BY_ID:
        return copy.deepcopy(_BY_ID[tid])
    if not tid or ctx.uid_or_none() is None:
        return None
    return next((t for t in _read()["list"] if t["id"] == tid), None)


def pick(tid=None, creator=None):
    for t in (tid, (creator or {}).get("template")):
        got = get(t) if t else None
        if got:
            return got["id"], clean_look(got["look"])
    if ctx.uid_or_none() is None:
        return DEFAULT_ID, clean_look(_BY_ID[DEFAULT_ID]["look"])
    d = default_id()
    if d == AUTO_ID:
        return DEFAULT_ID, clean_look(_BY_ID[DEFAULT_ID]["look"])
    return d, clean_look(get(d)["look"])


def add(data: dict) -> dict:
    d = _read()
    if len(d["list"]) >= MAX_OWN:
        raise ValueError(f"You can keep up to {MAX_OWN} styles. Delete one to make room.")
    name = _name(data.get("name")) or "My style"
    t = {"id": "t-" + secrets.token_hex(4), "name": name, "look": clean_look(data.get("look"))}
    d["list"].append(t)
    if data.get("default"):
        d["default"] = t["id"]
    _write(d)
    return t


def edit(tid: str, data: dict) -> dict:
    d = _read()
    t = next((x for x in d["list"] if x["id"] == tid), None)
    if not t:
        raise KeyError("No such template")
    if "name" in data:
        t["name"] = _name(data["name"]) or t["name"]
    if "look" in data:
        t["look"] = clean_look(data["look"])
    _write(d)
    return t


def drop(tid: str):
    d = _read()
    if not any(x["id"] == tid for x in d["list"]):
        raise KeyError("No such template")
    d["list"] = [x for x in d["list"] if x["id"] != tid]
    if d["default"] == tid:
        d["default"] = ""
    _write(d)


def set_default(tid: str):
    if tid != AUTO_ID and not get(tid):
        raise KeyError("No such template")
    d = _read()
    d["default"] = tid
    _write(d)


def for_legacy(style, layout) -> str:
    style = style if style in LEGACY else "bounce"
    layout = layout if layout in LAYOUTS else "blur"
    if layout == "blur":
        return "b-" + style
    if style == "hype" and layout == "crop":
        return "b-full"
    look = clean_look(legacy(style, layout))
    d = _read()
    same = next((t for t in d["list"] if t["look"] == look), None)
    if same:
        return same["id"]
    if len(d["list"]) >= MAX_OWN:
        return "b-" + style
    return add({"name": f"{LEGACY_NAMES[style]} · {LAYOUT_NAMES[layout]}", "look": look})["id"]


SAMPLE_SECONDS = 10


def _job_sources(j) -> list:
    out = [j.get("source_path")] + [c.get("src") for c in reversed(j.get("clips") or []) if c.get("status") == "done"]
    buf = Path(j.get("dir") or "") / "buffer"
    if j.get("dir") and buf.is_dir() and j.get("status") != "live":
        out += [str(p) for p in sorted(buf.glob("*.ts"), key=lambda p: -p.stat().st_size)[:4]]
    return [x for x in out if x and Path(x).is_file()]


def sample_videos() -> list:
    from . import creators, jobs
    picked = _picked()
    out = []
    for j in jobs.list_jobs():
        if not _job_sources(j):
            continue
        c = creators.get(j["creator"]) if j.get("creator") else None
        out.append({
            "id": j["id"],
            "title": j.get("title") or (j.get("source") or {}).get("name") or "Video",
            "kind": j.get("kind"),
            "streamer": c["name"] if c else "",
            "created": j.get("created"),
            "picked": j["id"] == picked,
            "live": j.get("status") == "live",
            "thumb": j.get("thumbUrl") or (f"/media/{j['id']}/thumb.jpg" if j.get("thumb") else f"/api/templates/videos/{j['id']}/thumb.jpg"),
        })
        if len(out) >= 40:
            break
    return out


def video_thumb(job_id: str):
    from . import jobs, media
    j = next((x for x in jobs.list_jobs() if x["id"] == job_id), None)
    if not j:
        return None
    out = Path(j["dir"]) / "style-thumb.jpg"
    if out.is_file():
        return out
    for src in _job_sources(j)[:3]:
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", src, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", str(out)], timeout=60)
        except Exception:
            pass
        if out.is_file() and out.stat().st_size > 1000:
            return out
    return None


def _picked() -> str:
    f = config.user_dir(ctx.uid()) / "style-sample-pick.txt"
    return f.read_text(encoding="utf-8").strip() if f.is_file() else ""


def pick_sample(job_id: str):
    from . import jobs
    j = next((x for x in jobs.list_jobs() if x["id"] == job_id), None)
    if not j or not _job_sources(j):
        raise KeyError("That video can't be used for previews.")
    d = config.user_dir(ctx.uid())
    (d / "style-sample-pick.txt").write_text(job_id, encoding="utf-8")
    for n in ("style-sample.txt", "style-sample-cam.json"):
        (d / n).unlink(missing_ok=True)
    sample()
    return sample_cam()


def sample_v() -> int:
    f = config.user_dir(ctx.uid()) / "style-sample.mp4"
    return int(f.stat().st_mtime) if f.is_file() else 0


def _make_default_sample_images(jpg: Path, blur: Path):
    from PIL import Image, ImageDraw, ImageFilter
    w, h = 640, 360
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        ty = y / max(1, h - 1)
        for x in range(w):
            tx = x / max(1, w - 1)
            r = int(42 + 165 * (0.65 * (1 - ty) + 0.35 * tx))
            g = int(28 + 86 * (0.6 * (1 - ty) + 0.4 * (1 - abs(tx - 0.5))))
            b = int(38 + 90 * (0.55 * ty + 0.45 * (1 - tx)))
            px[x, y] = (min(255, r), min(255, g), min(255, b))
    draw = ImageDraw.Draw(im)
    draw.ellipse((190, 60, 450, 300), fill=(215, 118, 62))
    draw.ellipse((255, 105, 385, 235), fill=(255, 168, 92))
    im = im.filter(ImageFilter.GaussianBlur(radius=18))
    im.save(jpg, format="JPEG", quality=88)
    bl = im.filter(ImageFilter.GaussianBlur(radius=28)).resize((320, 180))
    bl.save(blur, format="JPEG", quality=82)


def sample() -> tuple:
    from . import jobs, media
    d = config.user_dir(ctx.uid())
    d.mkdir(parents=True, exist_ok=True)
    mp4, jpg, made, blur = d / "style-sample.mp4", d / "style-sample.jpg", d / "style-sample.txt", d / "style-sample-blur.jpg"
    picked, cands = _picked(), []
    for j in jobs.list_jobs():
        if j["id"] == picked:
            cands = _job_sources(j) + cands
        else:
            cands += _job_sources(j)[:2]
        if len(cands) >= 12 and not picked:
            break
    cands = list(dict.fromkeys(cands))[:12]
    if mp4.is_file() and mp4.stat().st_size > 1000 and jpg.is_file() and blur.is_file() and made.is_file():
        was = made.read_text(encoding="utf-8")
        if (was == "colours" and not cands) or (was != "colours" and Path(was).is_file()):
            return mp4, jpg
    tmp = d / "style-sample.tmp.mp4"
    with _sample_lock:
        if mp4.is_file() and mp4.stat().st_size > 1000 and jpg.is_file() and blur.is_file() and made.is_file():
            was = made.read_text(encoding="utf-8")
            if (was == "colours" and not cands) or (was != "colours" and Path(was).is_file()):
                return mp4, jpg

        def make(inp):
            try:
                media.run(["ffmpeg", "-y", "-v", "error", *inp, "-an", "-vf", "scale=640:360:force_original_aspect_ratio=increase,crop=640:360,fps=24",
                           "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)],
                          timeout=120)
            except Exception:
                return False
            return tmp.is_file() and tmp.stat().st_size > 1000

        ok, key = False, "colours"
        for src in cands:
            try:
                dur = float((media.probe(Path(src)) or {}).get("duration") or 0)
            except Exception:
                continue
            if dur < 3:
                continue
            start = max(0.0, min(dur * 0.3, dur - SAMPLE_SECONDS - 1)) if dur > SAMPLE_SECONDS + 2 else 0.0
            if make(["-ss", f"{start:.1f}", "-t", str(SAMPLE_SECONDS), "-i", src]):
                ok, key = True, src
                break
        if ok:
            tmp.replace(mp4)
            media.run(["ffmpeg", "-y", "-v", "error", "-ss", "0", "-i", str(mp4), "-frames:v", "1", "-q:v", "4", str(jpg)], timeout=60)
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(jpg), "-vf", "scale=96:54,boxblur=6:2,eq=brightness=-0.14:saturation=1.15,scale=320:180",
                       "-q:v", "5", str(blur)], timeout=60)
        else:
            _make_default_sample_images(jpg, blur)
            if not make(["-loop", "1", "-t", str(SAMPLE_SECONDS), "-i", str(jpg)]):
                mp4.write_bytes(b"")
            else:
                tmp.replace(mp4)
        made.write_text(key, encoding="utf-8")
        (d / "style-sample-cam.json").unlink(missing_ok=True)
        return mp4, jpg


def sample_cam():
    from . import facecam
    d = config.user_dir(ctx.uid())
    f, mp4 = d / "style-sample-cam.json", d / "style-sample.mp4"
    if f.is_file():
        try:
            return json.loads(f.read_text(encoding="utf-8")).get("cam")
        except Exception:  # noqa: BLE001
            pass
    if not mp4.is_file():
        return None
    src = (d / "style-sample.txt").read_text(encoding="utf-8") if (d / "style-sample.txt").is_file() else ""
    try:
        cam = facecam.find([src if src != "colours" and Path(src).is_file() else mp4], 12)
    except Exception:  # noqa: BLE001
        cam = None
    f.write_text(json.dumps({"cam": cam}), encoding="utf-8")
    return cam


def label(tid) -> str:
    t = get(tid)
    return t["name"] if t else ""
