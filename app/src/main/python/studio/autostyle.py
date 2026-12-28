"""Intelligent Auto Style engine: picks caption style, music, visual effects, and SFX ONLY for 'auto' style.

Respects user Auto Style toggles (add_music, add_sfx, add_effects, change_styles, switch_style,
intensity, use_ai, music_volume, sfx_volume) and consumes AI tokens via brain.ask_ai when enabled.
Never adds clutter: every effect and SFX must genuinely fit the moment, spaced by intensity rules.
"""
import io
import json
import os
import re
import traceback
from pathlib import Path

from . import brain, media, pxlog, templates

SKIP = {"b-cam"}
TILE_W, TILE_H, COLS = 320, 180, 4

EFFECTS = {
    "zoom_punch": "Quick punch-in zoom on a strong hook, punchline, reveal, or shock word.",
    "shake": "Brief camera shake on chaos, scream, loud fail, explosion, or intense impact.",
    "flash": "Short white flash cut on a dramatic reveal, plot twist, or beat drop.",
    "slow_motion": "Momentary slow-mo emphasis on a clutch play, dramatic fall, or emotional beat.",
    "speed_up": "Brief fast-forward through a dead setup or quick montage action.",
}

SFX_CATALOG = {
    # Reactions
    "ding": ("Reactions", "Correct point, tip, idea, or clean realization"),
    "bong": ("Reactions", "Deep comedic pause, meme emphasis, or blunt statement"),
    "glass-ting": ("Reactions", "Subtle spark, classy realization, or tiny highlight"),
    "wrong": ("Reactions", "Mistake, myth busted, bad take, or fail answer"),
    "huh": ("Reactions", "Confusion, weird question, unexpected pause, or 'wait what?'"),
    "bell": ("Reactions", "Big announcement, round start, or key takeaway"),
    "ding-ding": ("Reactions", "Winner, milestone, jackpot, or double confirmation"),
    "tick-tock": ("Reactions", "Countdown, suspense, waiting, or tense pause"),
    "sad-trombone": ("Reactions", "Fail, loss, disappointment, or tragic comedic ending"),
    # Transitions
    "glitch": ("Transitions", "Digital jump cut, distortion, or abrupt switch"),
    "scratch": ("Transitions", "Record scratch freeze-frame or sudden contradiction"),
    "swoop-up": ("Transitions", "Upward energy lift or opening hook reveal"),
    "swoop-down": ("Transitions", "Drop-in cut or punchline comedown"),
    "whoosh": ("Transitions", "Clean scene/topic shift or fast whip transition"),
    "riser": ("Transitions", "Tension build leading directly into a big moment"),
    # Pops and clicks
    "pop": ("Pops and clicks", "Crisp callout, list item, or on-screen text pop"),
    "click": ("Pops and clicks", "Subtle UI snap or quick micro-accent"),
    "drop": ("Pops and clicks", "Soft playful pop-down accent"),
    "pluck": ("Pops and clicks", "Light curious note or tiny transition tick"),
    "toggle": ("Pops and clicks", "Quick switch, before/after flip, or bullet toggle"),
    # Hits
    "punch": ("Hits", "Hard comic hit, knockout, or punchline impact"),
    "slap": ("Hits", "Sharp clap-back, roast hit, or comedic smack"),
    "metal-clang": ("Hits", "Heavy metallic bonk, fail impact, or block"),
    "glass-smash": ("Hits", "Shattered expectation, broken record, or dramatic break"),
    "thud": ("Hits", "Heavy fall, facepalm drop, or blunt landing"),
    "plate-crash": ("Hits", "Messy chaos, clumsy spill, or noisy fail"),
    "boom": ("Hits", "Big vine-style boom, dramatic reveal, or shock punch"),
    "bass-drop": ("Hits", "Heavy bass drop on a beat hit, clutch, or epic twist"),
}

INTENSITY_LIMITS = {
    "subtle": {"max_effects": 1, "max_sfx": 2, "min_gap": 6.0},
    "medium": {"max_effects": 3, "max_sfx": 4, "min_gap": 3.5},
    "high": {"max_effects": 5, "max_sfx": 6, "min_gap": 2.2},
}

PROMPT = """You choose the caption style for short vertical clips cut from one video.
The picture shows the video. Title: "{title}". Channel: "{uploader}".

Pick the ONE style below that fits this video's topic, mood and audience best. Choose by what the video is
(gaming, podcast, news, sport, music, business, comedy, vlog, education, tech...), and by the picture: two
people side by side talking suits "b-podcast"; a calm talk suits a calm style; hype suits a loud one.
Do not always pick the same safe style: pick the one a top creator in this niche would use.

Styles (id: what it suits):
{styles}

Answer with JSON: {{"id": "<one id from the list>"}}"""

DIRECTOR_PROMPT = """You are an elite short-form video editor directing an AUTO-styled clip.
ONLY add music, effects, or SFX where they genuinely improve the clip. Do NOT spam effects.
If a moment does not truly warrant an effect or SFX, leave the list shorter or empty.

Video title: "{title}"
Channel: "{uploader}"
Current caption style: "{style_id}"
Clip duration: {duration:.1f}s
Intensity: "{intensity}" (max {max_effects} effects, max {max_sfx} sfx, minimum {min_gap:.1f}s gap between cues)

Settings (OBEY STRICTLY — if a toggle is false, return null / empty list for it):
- add_music: {add_music}
- add_sfx: {add_sfx}
- add_effects: {add_effects}
- change_styles: {change_styles}
- switch_style: {switch_style}

Available Music tracks (id: name [mood]):
{music_list}

Available Visual Effects (type: when to use):
{effects_list}

Available Sound Effects (id [group]: when to use):
{sfx_list}

Available Styles (id: description):
{styles_list}

Timestamped Transcript:
{transcript}

Return STRICT JSON matching the schema."""

_HEURISTIC_SFX = [
    (r"\b(wait what|huh|confused|what the|why would|how did|kya|kyun|kaise)\b|\?\s*$", "huh"),
    (r"\b(wrong|false|myth|mistake|nope|fake|lie|lies|incorrect|galat|jhoot|scam)\b", "wrong"),
    (r"\b(fail|failed|lost|lose|rip|tragic|sad|cry|crying|ruined|barbad)\b", "sad-trombone"),
    (r"\b(bingo|exactly|correct|true|tip|lesson|secret|pro tip|sach|raaz)\b", "ding"),
    (r"\b(winner|jackpot|million|billion|record|first place|let's go|crore|lakh)\b", "ding-ding"),
    (r"\b(announcement|breaking|listen up|round one|alert|warning|khatra|khatre)\b", "bell"),
    (r"\b(countdown|seconds left|waiting|timer|clock)\b", "tick-tock"),
    (r"\b(plot twist|actually|record scratch|freeze|hold on|ruko|asli)\b", "scratch"),
    (r"\b(next|meanwhile|switch|later|however|now watch|ab dekho)\b", "whoosh"),
    (r"\b(build up|here comes|ready for|watch this|about to)\b", "riser"),
    (r"\b(boom|exploded|explode|nuked|obliterated|dhamaka)\b", "boom"),
    (r"\b(drop|beat drop|clutch|insane|paisa|bank)\b", "bass-drop"),
    (r"\b(punch|knockout|ko|hit him|smack)\b", "punch"),
    (r"\b(crash|smashed|shattered|broke)\b", "glass-smash"),
]

_HEURISTIC_EFFECTS = [
    (r"\b(boom|insane|crazy|unbelievable|shocked|omg|no way|bro|bhai|khatra|khatre|scam)\b", "zoom_punch", 0.35),
    (r"\b(explode|explosion|crash|scream|screaming|rage|earthquake|chaos|alert)\b", "shake", 0.45),
    (r"\b(reveal|boom|drop|twist|surprise|finally|sach|asli)\b", "flash", 0.2),
    (r"\b(slow|clutch|dramatic|epic|almost|saved)\b", "slow_motion", 1.2),
]

_MOOD_KEYWORDS = {
    "Tense": ("secret", "danger", "horror", "scary", "caught", "exposed", "drama", "war", "fight", "khatra", "khatre", "scam", "bank", "security"),
    "Mystery": ("mystery", "unsolved", "weird", "theory", "strange", "hidden", "truth", "alien", "raaz", "sach"),
    "Epic": ("epic", "clutch", "champion", "world record", "boss", "legend", "victory", "comeback"),
    "Energetic": ("crazy", "insane", "hype", "gaming", "fast", "challenge", "sport", "workout", "paisa"),
    "Chill": ("chill", "podcast", "talk", "interview", "relax", "lofi", "review", "routine"),
    "Calm": ("calm", "story", "history", "doc", "guide", "explain", "study", "peaceful"),
    "Upbeat": ("funny", "meme", "happy", "vlog", "best", "fun", "tips", "hack", "day"),
}


def choices() -> dict:
    return {t["id"]: templates.ABOUT.get(t["id"], t["name"]) for t in templates.BUILTIN if t["id"] not in SKIP}


def should_apply(template_id=None, opts=None) -> bool:
    """Strictly True ONLY when the clip uses 'auto' style (never for manually chosen styles)."""
    opts = opts if isinstance(opts, dict) else {}
    if template_id is not None:
        return str(template_id).strip().lower() == templates.AUTO_ID
    if opts.get("template") == templates.AUTO_ID:
        return True
    return bool(opts.get("auto_style")) and (
        not opts.get("template") or opts.get("template") == templates.AUTO_ID or bool(opts.get("auto_picked"))
    )


def resolve_settings(opts=None) -> dict:
    """Merge persisted user Auto Style settings with optional per-job overrides."""
    try:
        base = templates.get_auto_settings()
    except Exception:  # noqa: BLE001
        base = dict(templates.AUTO_STYLE_DEFAULTS)
    override = (opts or {}).get("auto_settings") if isinstance(opts, dict) else None
    if isinstance(override, dict) and override:
        merged = {**base, **override}
        return templates.clean_auto_settings(merged)
    return base


def _load_library() -> dict:
    candidates = []
    env_dir = os.environ.get("PEAKCUT_LIBRARY_DIR")
    if env_dir:
        candidates.append(Path(env_dir) / "library.json")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "library" / "library.json")
    for p in candidates:
        try:
            if p.is_file():
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
    return {"music": [], "sounds": []}


def _music_catalog() -> list[dict]:
    lib = _load_library()
    items = lib.get("music") or []
    return [
        {"id": str(m["id"]), "name": str(m.get("name") or m["id"]), "mood": str(m.get("mood") or "Upbeat"), "dur": float(m.get("dur") or 0)}
        for m in items if isinstance(m, dict) and m.get("id")
    ]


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


def pick(title="", uploader="", video=None, thumb=None, opts=None):
    """The id of the ready-made look the AI picks for this video, or None (then the usual look is used)."""
    settings = resolve_settings(opts)
    if not settings.get("change_styles", True) or not settings.get("use_ai", True):
        return None
    opts_map = choices()
    try:
        pic = picture(video, thumb)
        prompt = PROMPT.format(
            title=(title or "")[:200].replace('"', "'"),
            uploader=(uploader or "")[:80].replace('"', "'"),
            styles="\n".join(f"- {k}: {v}" for k, v in opts_map.items()),
        )
        schema = {"type": "OBJECT", "properties": {"id": {"type": "STRING", "enum": list(opts_map)}}, "required": ["id"]}
        out, _m, _u = brain.ask_ai(
            prompt, schema, purpose="Video: picking a style", temperature=0.2, cheap=True,
            images=[(pic, "image/jpeg")] if pic else None,
        )
        got = (out or {}).get("id") if isinstance(out, dict) else None
        return got if got in opts_map else None
    except Exception as e:  # noqa: BLE001
        pxlog.log("info", "autostyle", "pick_fallback", "fallback", error_msg=str(e)[:200])
        return None


def _format_transcript(words, duration: float) -> str:
    if not words:
        return "(no transcript available)"
    lines = []
    bucket = []
    bucket_start = None
    for w in words:
        if not isinstance(w, dict):
            continue
        txt = str(w.get("w") or w.get("word") or w.get("text") or "").strip()
        if not txt:
            continue
        s = float(w.get("s") or w.get("start") or 0.0)
        if duration and s > duration + 0.5:
            continue
        if bucket_start is None:
            bucket_start = s
        bucket.append(txt)
        if len(bucket) >= 10 or (s - bucket_start) >= 3.5:
            lines.append(f"[{bucket_start:5.1f}s] {' '.join(bucket)}")
            bucket = []
            bucket_start = None
    if bucket and bucket_start is not None:
        lines.append(f"[{bucket_start:5.1f}s] {' '.join(bucket)}")
    return "\n".join(lines[:120]) or "(no transcript available)"


def _space_cues(items: list[dict], max_count: int, min_gap: float, duration: float) -> list[dict]:
    """Sort by time, clamp inside clip duration, enforce minimum gap and maximum count."""
    out = []
    for it in sorted(items, key=lambda x: float(x.get("t") or 0.0)):
        t = round(max(0.0, float(it.get("t") or 0.0)), 2)
        if duration > 0 and t >= max(0.0, duration - 0.15):
            continue
        if out and (t - out[-1]["t"]) < min_gap:
            continue
        row = dict(it)
        row["t"] = t
        out.append(row)
        if len(out) >= max_count:
            break
    return out


def _pick_music_mood(text: str) -> str:
    low = (text or "").lower()
    best_mood, best_hits = "Upbeat", 0
    for mood, kws in _MOOD_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in low)
        if hits > best_hits:
            best_mood, best_hits = mood, hits
    return best_mood


def _heuristic_plan(words, duration: float, title: str, style_id, settings: dict, music_items: list[dict]) -> dict:
    """Conservative, rule-based fallback when AI is disabled or unavailable."""
    limits = INTENSITY_LIMITS.get(settings["intensity"], INTENSITY_LIMITS["medium"])
    full_text = " ".join(
        [title or ""] + [str(w.get("w") or w.get("word") or w.get("text") or "") for w in (words or []) if isinstance(w, dict)]
    )

    music_pick = None
    if settings["add_music"] and music_items:
        mood = _pick_music_mood(full_text)
        match = next((m for m in music_items if m["mood"].lower() == mood.lower()), None) or music_items[0]
        music_pick = {
            "id": match["id"],
            "mood": match["mood"],
            "volume": settings["music_volume"],
            "reason": f"Matched '{match['mood']}' mood to clip content",
        }

    sfx_raw = []
    fx_raw = []
    if words:
        for w in words:
            if not isinstance(w, dict):
                continue
            token = str(w.get("w") or w.get("word") or w.get("text") or "").strip().lower()
            t = float(w.get("s") or w.get("start") or 0.0)
            if settings["add_sfx"]:
                for pat, sid in _HEURISTIC_SFX:
                    if re.search(pat, token):
                        grp = SFX_CATALOG[sid][0]
                        sfx_raw.append({
                            "id": sid,
                            "group": grp,
                            "t": t,
                            "volume": settings["sfx_volume"],
                            "reason": f"Triggered on '{token}'",
                        })
                        break
            if settings["add_effects"]:
                for pat, etype, dur in _HEURISTIC_EFFECTS:
                    if re.search(pat, token):
                        fx_raw.append({
                            "type": etype,
                            "t": t,
                            "dur": dur,
                            "strength": 0.6 if settings["intensity"] == "subtle" else (1.0 if settings["intensity"] == "high" else 0.8),
                            "reason": f"Emphasis on '{token}'",
                        })
                        break

    return {
        "enabled": True,
        "used_ai": False,
        "intensity": settings["intensity"],
        "settings": settings,
        "style_id": style_id if settings["change_styles"] else None,
        "switch_style": None,
        "music": music_pick,
        "effects": _space_cues(fx_raw, limits["max_effects"], limits["min_gap"], duration) if settings["add_effects"] else [],
        "sfx": _space_cues(sfx_raw, limits["max_sfx"], limits["min_gap"], duration) if settings["add_sfx"] else [],
    }


def _sanitize_ai_plan(out: dict, duration: float, style_id, settings: dict, music_items: list[dict], style_opts: dict) -> dict:
    limits = INTENSITY_LIMITS.get(settings["intensity"], INTENSITY_LIMITS["medium"])
    valid_music = {m["id"]: m for m in music_items}

    chosen_style = style_id
    if settings["change_styles"] and out.get("style_id") in style_opts:
        chosen_style = out["style_id"]
    elif not settings["change_styles"]:
        chosen_style = None

    switch_style = None
    if settings["switch_style"] and out.get("switch_style") in style_opts and out.get("switch_style") != chosen_style:
        switch_style = out["switch_style"]

    music_pick = None
    if settings["add_music"] and isinstance(out.get("music_id"), str) and out["music_id"] in valid_music:
        m = valid_music[out["music_id"]]
        music_pick = {
            "id": m["id"],
            "mood": m["mood"],
            "volume": settings["music_volume"],
            "reason": str(out.get("music_reason") or f"AI selected '{m['mood']}' track")[:120],
        }

    fx_raw = []
    if settings["add_effects"] and isinstance(out.get("effects"), list):
        for e in out["effects"]:
            if not isinstance(e, dict):
                continue
            etype = str(e.get("type") or "").strip().lower()
            if etype not in EFFECTS:
                continue
            try:
                t = float(e.get("t") or 0.0)
                dur = max(0.15, min(2.5, float(e.get("dur") or 0.35)))
                strength = max(0.2, min(1.0, float(e.get("strength") or 0.8)))
            except (TypeError, ValueError):
                continue
            fx_raw.append({
                "type": etype,
                "t": t,
                "dur": round(dur, 2),
                "strength": round(strength, 2),
                "reason": str(e.get("reason") or "")[:100],
            })

    sfx_raw = []
    if settings["add_sfx"] and isinstance(out.get("sfx"), list):
        for s in out["sfx"]:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "").strip().lower()
            if sid not in SFX_CATALOG:
                continue
            try:
                t = float(s.get("t") or 0.0)
            except (TypeError, ValueError):
                continue
            grp = SFX_CATALOG[sid][0]
            sfx_raw.append({
                "id": sid,
                "group": grp,
                "t": t,
                "volume": settings["sfx_volume"],
                "reason": str(s.get("reason") or "")[:100],
            })

    return {
        "enabled": True,
        "used_ai": True,
        "intensity": settings["intensity"],
        "settings": settings,
        "style_id": chosen_style,
        "switch_style": switch_style,
        "music": music_pick,
        "effects": _space_cues(fx_raw, limits["max_effects"], limits["min_gap"], duration) if settings["add_effects"] else [],
        "sfx": _space_cues(sfx_raw, limits["max_sfx"], limits["min_gap"], duration) if settings["add_sfx"] else [],
    }


def plan_clip(
    transcript_words=None,
    duration: float = 0.0,
    title: str = "",
    uploader: str = "",
    style_id=None,
    opts=None,
    template_id=templates.AUTO_ID,
    video=None,
    thumb=None,
) -> dict:
    """Create an intelligent Auto Style edit plan (music, effects, SFX, style switch) ONLY for 'auto' style."""
    if not should_apply(template_id, opts):
        return {
            "enabled": False,
            "reason": "not_auto",
            "used_ai": False,
            "style_id": style_id,
            "switch_style": None,
            "music": None,
            "effects": [],
            "sfx": [],
        }

    settings = resolve_settings(opts)
    music_items = _music_catalog()
    style_opts = choices()

    if not any((settings["add_music"], settings["add_sfx"], settings["add_effects"], settings["change_styles"], settings["switch_style"])):
        return {
            "enabled": True,
            "used_ai": False,
            "intensity": settings["intensity"],
            "settings": settings,
            "style_id": style_id,
            "switch_style": None,
            "music": None,
            "effects": [],
            "sfx": [],
        }

    if settings["use_ai"]:
        try:
            limits = INTENSITY_LIMITS.get(settings["intensity"], INTENSITY_LIMITS["medium"])
            pic = picture(video, thumb) if (video or thumb) else b""
            prompt = DIRECTOR_PROMPT.format(
                title=(title or "")[:200].replace('"', "'"),
                uploader=(uploader or "")[:80].replace('"', "'"),
                style_id=style_id or "auto",
                duration=max(1.0, float(duration or 30.0)),
                intensity=settings["intensity"],
                max_effects=limits["max_effects"],
                max_sfx=limits["max_sfx"],
                min_gap=limits["min_gap"],
                add_music=str(settings["add_music"]).lower(),
                add_sfx=str(settings["add_sfx"]).lower(),
                add_effects=str(settings["add_effects"]).lower(),
                change_styles=str(settings["change_styles"]).lower(),
                switch_style=str(settings["switch_style"]).lower(),
                music_list="\n".join(f"- {m['id']}: {m['name']} [{m['mood']}]" for m in music_items) or "(none)",
                effects_list="\n".join(f"- {k}: {v}" for k, v in EFFECTS.items()),
                sfx_list="\n".join(f"- {k} [{grp}]: {desc}" for k, (grp, desc) in SFX_CATALOG.items()),
                styles_list="\n".join(f"- {k}: {v}" for k, v in style_opts.items()),
                transcript=_format_transcript(transcript_words, float(duration or 0.0)),
            )
            schema = {
                "type": "OBJECT",
                "properties": {
                    "style_id": {"type": "STRING"},
                    "switch_style": {"type": "STRING"},
                    "music_id": {"type": "STRING"},
                    "music_reason": {"type": "STRING"},
                    "effects": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "type": {"type": "STRING", "enum": list(EFFECTS.keys())},
                                "t": {"type": "NUMBER"},
                                "dur": {"type": "NUMBER"},
                                "strength": {"type": "NUMBER"},
                                "reason": {"type": "STRING"},
                            },
                            "required": ["type", "t"],
                        },
                    },
                    "sfx": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "id": {"type": "STRING", "enum": list(SFX_CATALOG.keys())},
                                "t": {"type": "NUMBER"},
                                "reason": {"type": "STRING"},
                            },
                            "required": ["id", "t"],
                        },
                    },
                },
            }
            out, _m, _u = brain.ask_ai(
                prompt,
                schema,
                purpose="Auto Style: directing music, effects & SFX",
                temperature=0.25,
                cheap=True,
                images=[(pic, "image/jpeg")] if pic else None,
            )
            if isinstance(out, dict):
                return _sanitize_ai_plan(out, float(duration or 0.0), style_id, settings, music_items, style_opts)
        except Exception as e:  # noqa: BLE001
            pxlog.log("info", "autostyle", "plan_fallback", "fallback", error_msg=str(e)[:200])

    return _heuristic_plan(transcript_words, float(duration or 0.0), title, style_id, settings, music_items)


def apply_plan_to_options(opts: dict, plan: dict) -> dict:
    """Apply an Auto Style plan onto a job/clip options dict only when plan['enabled'] is True."""
    if not isinstance(opts, dict) or not isinstance(plan, dict) or not plan.get("enabled"):
        return opts
    out = dict(opts)
    out["auto_plan"] = {
        "used_ai": bool(plan.get("used_ai")),
        "intensity": plan.get("intensity", "medium"),
        "style_id": plan.get("style_id"),
        "switch_style": plan.get("switch_style"),
        "effects": list(plan.get("effects") or []),
        "sfx": list(plan.get("sfx") or []),
    }
    music_pick = plan.get("music")
    if isinstance(music_pick, dict) and music_pick.get("id"):
        if not out.get("music_track"):
            out["music_mode"] = "auto"
            out["music_track"] = music_pick["id"]
            out["music_volume"] = music_pick.get("volume", 0.16)
    return out
