"""Background music for clips, from the owner's own royalty-free files.

Three ways to use it, all optional and off by default:

1. Trending YouTube Shorts audio (manual). PeakCut only suggests search words and the steps to
   add a sound inside YouTube. It never downloads or embeds someone else's trending song, and it
   never pretends to know a live trend chart it cannot see.
2. A chosen royalty-free track. PeakCut mixes one of the owner's rights-cleared audio files (for
   example a YouTube Audio Library download) under the speech, quietly, with a fade in and out.
3. Auto. PeakCut reads the clip's title, hook, description, hashtags and spoken words, works out
   its tone (phonk, serious, sad, buildup, comedy, trap, old, new, trending and more), and picks
   the track from the owner's library whose mood fits best. If nothing is tagged with that mood
   it uses the nearest mood family, so a small library still works.

In every automatic case the music dips whenever somebody talks (FFmpeg "sidechaincompress"), the
finished sound is brought to -14 LUFS, the loudness YouTube Shorts expect, and the picture is
copied, never re-encoded. A clip that already carries music of its own is left alone.

Each owner has their own folder, `users/<user id>/music/`, with a small `tracks.json` beside the
audio files. Nothing is shared between accounts, and a track can only be used by the person who
added it.
"""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import config, ctx
from .media import NO_WINDOW

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"}
MAX_TRACK_MB = 50
MUSIC_MODES = ("off", "trending_manual", "auto_royalty_free", "auto")

# A mood profile is a small, plain-language description of a kind of clip. The words are also
# used to suggest what to search for in the YouTube Shorts audio picker, in English and for an
# Indian (Hindi/Hinglish) audience. The families let Auto fall back sensibly when the owner has
# not tagged a track with the exact mood yet (see FAMILY_FALLBACKS below).
def _profile(label: str, mood: str, family: str, volume: float, keywords: list[str],
             global_queries: list[str], indian_queries: list[str], *,
             tone: str = "", energy: int = 3, valence: int = 3, priority: int = 1) -> dict[str, Any]:
    return {
        "label": label,
        "mood": mood,
        "family": family,
        "tone": tone or mood.lower(),
        "energy": energy,          # 1 (calm) to 5 (frantic)
        "valence": valence,        # 1 (sad/dark) to 5 (happy/bright)
        "priority": priority,      # keeps the long-standing five profiles ahead on a tie
        "suggested_volume": volume,
        "youtube_shorts_queries": list(global_queries),
        "indian_queries": list(indian_queries),
        "keywords": list(keywords),
    }


MOOD_PROFILES: dict[str, dict[str, Any]] = {
    # ---------------------------------------------------------------- hype
    "gaming_hype": _profile(
        "Gaming / High-Energy Clutch", "Energetic & Hype", "hype", 0.16,
        ["clutch", "ace", "bgmi", "valorant", "free fire", "gta", "kill", "headshot", "gaming",
         "op", "rank", "win", "clutch god", "1v4", "1v5", "1v3", "god level", "sniper", "montage", "gameplay"],
        ["brazilian phonk instrumental shorts", "gaming montage hype beat", "intense trap beat no vocals"],
        ["bgmi montage phonk beat", "desi hip hop instrumental hype", "gaming clutch bgm no copyright"],
        tone="hype", energy=5, valence=4, priority=2),
    "phonk": _profile(
        "Phonk / Drift & Gym Edit", "Dark & Aggressive", "hype", 0.18,
        ["phonk", "drift", "sigma", "edit", "gym", "car", "bike", "race", "skrrt", "aggressive",
         "bass", "night drive", "mustang", "supra", "burnout", "phonk music", "troll", "trollface",
         "chad", "gigachad", "brazilian phonk", "kordhell", "funk", "slowed", "reverb", "bass boosted",
         "hardstyle", "drift edit", "phonk edit"],
        ["phonk drift instrumental", "dark aggressive phonk beat", "gym phonk edit no vocals"],
        ["phonk bgmi montage beat", "desi drift phonk instrumental", "gym phonk hindi edit"],
        tone="phonk", energy=5, valence=3),
    "trap": _profile(
        "Trap / 808 Hype", "Confident & Hard", "hype", 0.17,
        ["trap", "808", "rap", "hip hop", "hustle", "flex", "beast mode", "savage", "boss", "dope",
         "swag", "rapper", "freestyle"],
        ["trap beat 808 instrumental", "hard rap beat no vocals", "hustle trap bgm"],
        ["desi hip hop trap beat", "gully rap instrumental", "hindi trap bgm no vocals"],
        tone="trap", energy=5, valence=3),
    "edm_party": _profile(
        "EDM / Party & Festival", "Euphoric & Dance", "hype", 0.18,
        ["party", "edm", "festival", "dance", "club", "remix", "dj", "celebration", "banger",
         "drop", "rave", "night out"],
        ["edm festival drop instrumental", "party dance beat no vocals", "club remix bgm"],
        ["indian wedding party edm", "bollywood party remix instrumental", "desi celebration dance beat"],
        tone="party", energy=5, valence=5),
    "workout_gym": _profile(
        "Workout / Gym Motivation", "Driven & Powerful", "hype", 0.17,
        ["gym", "workout", "fitness", "bodybuilding", "no excuse", "grind", "discipline", "reps",
         "bulk", "cut", "training", "transformation"],
        ["gym motivation beat instrumental", "workout hardstyle no vocals", "training pump up music"],
        ["gym motivation hindi bgm", "desi fitness workout beat", "no excuse gym phonk"],
        tone="workout", energy=5, valence=4),

    # ---------------------------------------------------------------- comedy
    "comedy_desi": _profile(
        "Comedy / Desi Funny Moment", "Playful & Lighthearted", "comedy", 0.14,
        ["funny", "comedy", "roast", "hasna", "haso", "lol", "meme", "prank", "maza", "bhai",
         "pagal", "laugh", "majak", "thugesh", "triggered", "desi roast", "carryminati", "bakchodi", "bhaiya"],
        ["quirky comedy background instrumental", "funny ukulele pizzicato loop", "upbeat comedic shorts bgm"],
        ["funny hindi comedy bgm instrumental", "desi roast playful beat", "upbeat quirky indian shorts sound"],
        tone="comedy", energy=3, valence=5, priority=2),
    "comedy_quirky": _profile(
        "Comedy / Quirky & Meme", "Silly & Playful", "comedy", 0.14,
        ["meme", "funny", "fail", "prank", "lol", "lmao", "awkward", "sarcastic", "roast", "troll",
         "epic fail", "comedy", "cringe", "vine", "laugh", "comedy sound", "comedy video", "bruh", "joke", "hilarious"],
        ["quirky comedy background music", "funny meme sound instrumental", "playful cartoon bgm"],
        ["indian meme funny bgm", "desi comedy roast beat", "funny hindi shorts sound"],
        tone="comedy", energy=4, valence=5),

    # ---------------------------------------------------------------- calm / story
    "podcast_story": _profile(
        "Podcast / Motivation & Storytelling", "Warm & Focused", "calm", 0.13,
        ["story", "podcast", "life", "mindset", "motivation", "success", "paisa", "business",
         "lesson", "truth", "sach", "advice", "interview", "experience"],
        ["soft motivational piano ambient", "podcast storytelling lofi bed", "subtle emotional cinematic underscore"],
        ["motivational hindi podcast bgm", "emotional soft flute piano instrumental", "deep talk ambient beat shorts"],
        tone="story", energy=2, valence=3, priority=2),
    "motivational": _profile(
        "Motivational / Inspiring", "Uplifting & Determined", "serious", 0.14,
        ["motivation", "motivational", "inspire", "dream", "never give up", "success", "hustle", "mindset", "growth",
         "believe", "goal", "winner", "discipline", "startup", "rules", "grind", "quote", "billionaire", "hard work"],
        ["inspirational cinematic piano", "motivational speech background music", "uplifting build beat"],
        ["motivational hindi bgm instrumental", "success mindset background music", "inspirational desi beat"],
        tone="motivational", energy=3, valence=4),
    "serious": _profile(
        "Serious / Documentary & News", "Solemn & Important", "serious", 0.13,
        ["documentary", "news", "report", "investigation", "serious", "important", "warning", "law",
         "police", "politics", "economy", "case", "real story", "explained"],
        ["serious documentary background music", "news report underscore", "solemn investigation score"],
        ["hindi news background music", "documentary bgm india", "serious desi story underscore"],
        tone="serious", energy=2, valence=3),
    "sad": _profile(
        "Sad / Emotional & Heartbreak", "Melancholic & Tender", "sad", 0.12,
        ["sad", "emotional", "heartbreak", "breakup", "cry", "tears", "alone", "loss", "miss",
         "sorry", "regret", "depression", "broken", "dukhi", "rona", "crying", "heartbroken", "dard", "depressed"],
        ["sad emotional piano instrumental", "heartbreak ambient music", "melancholic cinematic underscore"],
        ["sad hindi instrumental bgm", "emotional breakup background music", "dukhi heart touching bgm"],
        tone="sad", energy=2, valence=1),
    "romantic": _profile(
        "Romantic / Love & Wedding", "Warm & Romantic", "romantic", 0.13,
        ["love", "romance", "girlfriend", "boyfriend", "shaadi", "wedding", "crush", "pyar", "ishq",
         "proposal", "date", "couple", "valentine", "dil"],
        ["romantic soft piano instrumental", "love background music", "wedding romantic strings"],
        ["romantic hindi instrumental", "shaadi wedding bgm", "pyar love background music"],
        tone="romantic", energy=2, valence=5),
    "lofi_chill": _profile(
        "Lo-fi / Chill & Study", "Calm & Cozy", "calm", 0.12,
        ["lofi", "chill", "relax", "study", "sleep", "calm", "cozy", "aesthetic", "rainy", "coffee",
         "peaceful", "slow", "night"],
        ["lofi chill beat no vocals", "cozy rainy study music", "calm aesthetic background"],
        ["lofi hindi instrumental", "chill desi study beat", "cozy indian lofi bgm"],
        tone="lofi", energy=1, valence=3),
    "nature_calm": _profile(
        "Nature / Ambient & Travel", "Peaceful & Open", "calm", 0.11,
        ["nature", "travel", "mountains", "ocean", "sunset", "peaceful", "drone", "ambience", "forest",
         "river", "sky", "wander", "vlog"],
        ["ambient nature soundscape", "peaceful travel background music", "soft cinematic drone"],
        ["indian travel bgm instrumental", "nature calm hindi background", "peaceful desi vlog music"],
        tone="calm", energy=1, valence=4),
    "devotional": _profile(
        "Devotional / Spiritual", "Serene & Devotional", "calm", 0.11,
        ["bhajan", "devotional", "god", "temple", "prayer", "spiritual", "om", "shanti", "bhakti",
         "puja", "mantra", "divine", "mandir"],
        ["devotional ambient flute", "spiritual meditation music", "temple bells calm"],
        ["hindi bhajan instrumental", "mandir devotional bgm", "om chanting background"],
        tone="devotional", energy=1, valence=4),

    # ---------------------------------------------------------------- suspense / epic
    "buildup": _profile(
        "Buildup / Riser & Reveal", "Suspenseful & Rising", "suspense", 0.16,
        ["reveal", "wait", "buildup", "suspense", "riser", "countdown", "before", "after",
         "transformation", "surprise", "expect", "tension", "drop", "last chance",
         "wait for it", "wait till end", "wait for the end", "twist", "shocking", "cliffhanger", "climax", "end tak dekho"],
        ["cinematic riser buildup", "suspense reveal sound", "countdown tension music"],
        ["suspense buildup hindi bgm", "reveal background music shorts", "transformation before after bgm"],
        tone="buildup", energy=4, valence=3),
    "dramatic_suspense": _profile(
        "Drama / Reveal & Suspense", "Tense & Cinematic", "suspense", 0.17,
        ["shocking", "exposed", "scam", "dark", "mystery", "horror", "twist", "unbelievable",
         "secret", "warning", "alert", "conspiracy"],
        ["dark cinematic tension riser", "mystery documentary suspense pulse", "dramatic reveal bass hit instrumental"],
        ["suspense thriller shorts bgm", "mystery story hindi background music", "cinematic dark tension beat"],
        tone="suspense", energy=4, valence=2, priority=2),
    "horror": _profile(
        "Horror / Creepy & Haunted", "Dark & Eerie", "suspense", 0.15,
        ["horror", "scary", "ghost", "haunted", "creepy", "paranormal", "dark", "night", "cursed",
         "demon", "exorcism", "scream", "bhoot"],
        ["horror ambient creepy music", "haunted house soundscape", "dark eerie drone"],
        ["horror hindi bgm", "bhootiya background music", "scary desi story sound"],
        tone="horror", energy=3, valence=1),
    "epic_cinematic": _profile(
        "Epic / Cinematic Trailer", "Heroic & Grand", "epic", 0.17,
        ["epic", "cinematic", "trailer", "hero", "battle", "victory", "legendary", "universe",
         "avengers", "climax", "warrior", "kingdom", "entry"],
        ["epic cinematic trailer music", "heroic orchestral battle", "grand victory theme"],
        ["epic indian cinematic bgm", "hero entry background music", "grand desi trailer score"],
        tone="epic", energy=5, valence=4),

    # ---------------------------------------------------------------- modern / retro / festive
    "tech_explainer": _profile(
        "Tech / Facts & Quick Tips", "Clean & Modern", "modern", 0.15,
        ["tech", "ai", "phone", "app", "trick", "hack", "secret", "facts", "review", "update",
         "coding", "tips", "gadget", "software"],
        ["minimal tech corporate lo-fi beat", "clean explainer background groove", "modern electronic subtle pulse"],
        ["tech facts hindi shorts bgm", "clean modern lo-fi beat no vocals", "explainer documentary background music"],
        tone="tech", energy=3, valence=4, priority=2),
    "modern_new": _profile(
        "New / Modern & Future", "Fresh & Futuristic", "modern", 0.15,
        ["new", "2026", "latest", "update", "launch", "future", "futuristic", "next gen", "trend",
         "modern", "innovation", "startup"],
        ["modern futuristic beat", "new tech launch music", "clean future pop instrumental"],
        ["new hindi shorts bgm", "modern desi tech beat", "futuristic indian background music"],
        tone="new", energy=4, valence=4),
    "trending_now": _profile(
        "Trending / Viral Now", "Catchy & Current", "modern", 0.16,
        ["trending", "viral", "reels", "shorts", "fyp", "foryou", "trend", "challenge", "tiktok",
         "instagram", "explore", "hit", "fhaah", "faah", "fah", "viral sound", "popular", "trending sound", "trending audio"],
        ["trending shorts instrumental", "viral reels beat no vocals", "catchy tiktok background music"],
        ["trending hindi reels bgm", "viral indian shorts sound", "fyp desi beat instrumental"],
        tone="trending", energy=4, valence=5),
    "retro_old": _profile(
        "Old / Retro & Nostalgic", "Nostalgic & Warm", "retro", 0.13,
        ["old", "retro", "90s", "80s", "nostalgia", "classic", "vintage", "throwback", "purana",
         "yaad", "memory", "cassette"],
        ["retro 80s synth instrumental", "nostalgic old school beat", "vintage throwback music"],
        ["old hindi song instrumental", "90s bollywood retro bgm", "purane gaane nostalgia music"],
        tone="old", energy=3, valence=4),
    "retro_bollywood": _profile(
        "Retro Bollywood / Desi Classic", "Filmy & Nostalgic", "retro", 0.13,
        ["bollywood", "hindi song", "90s", "kishore", "lata", "old hindi", "desi classic", "gaana",
         "filmy", "retro hindi", "asha"],
        ["retro bollywood instrumental", "old hindi film music", "classic indian cinema bgm"],
        ["purana hindi gaana instrumental", "90s bollywood romantic bgm", "kishore kumar style instrumental"],
        tone="old", energy=3, valence=4),
    "festive_desi": _profile(
        "Festive / Wedding & Festival", "Joyful & Celebratory", "festive", 0.16,
        ["wedding", "shaadi", "festival", "diwali", "holi", "eid", "navratri", "celebration",
         "dhol", "baraat", "sangeet", "mehndi", "rakhi"],
        ["festive celebration dhol beat", "wedding party instrumental", "joyful festival music"],
        ["shaadi dhol bgm", "diwali festive instrumental", "navratri garba beat"],
        tone="festive", energy=5, valence=5),

    # ---------------------------------------------------------------- classy / cute / food / fashion
    "jazz_lounge": _profile(
        "Jazz / Lounge & Classy", "Smooth & Elegant", "classy", 0.12,
        ["jazz", "lounge", "classy", "luxury", "business", "restaurant", "smooth", "elegant",
         "suit", "whiskey", "office", "corporate"],
        ["smooth jazz lounge instrumental", "classy corporate background", "elegant restaurant music"],
        ["classy indian lounge music", "corporate hindi bgm", "luxury desi lounge beat"],
        tone="classy", energy=2, valence=4),
    "kids_cute": _profile(
        "Kids / Cute & Playful", "Innocent & Cheerful", "cute", 0.14,
        ["kids", "baby", "cute", "puppy", "cat", "dog", "children", "toy", "innocent", "family",
         "pet", "funny baby"],
        ["cute playful kids music", "happy cartoon background", "sweet baby animal music"],
        ["bacchon ka cute bgm", "kids hindi cartoon music", "playful indian family bgm"],
        tone="cute", energy=3, valence=5),
    "food_warm": _profile(
        "Food / Cooking & Warm", "Homely & Appetising", "calm", 0.12,
        ["food", "recipe", "cooking", "kitchen", "tasty", "street food", "biryani", "chai",
         "restaurant", "chef", "eat", "mukbang"],
        ["warm cooking background music", "cozy kitchen jazz", "food vlog instrumental"],
        ["indian street food bgm", "cooking hindi vlog music", "chai biryani food instrumental"],
        tone="warm", energy=2, valence=4),
    "fashion_glam": _profile(
        "Fashion / Glam & Style", "Chic & Confident", "modern", 0.15,
        ["fashion", "outfit", "style", "makeup", "beauty", "glam", "lookbook", "saree", "lehenga",
         "model", "runway", "ootd"],
        ["fashion runway beat", "glam makeup background music", "chic style instrumental"],
        ["indian fashion lookbook bgm", "saree lehenga glam music", "desi beauty vlog beat"],
        tone="glam", energy=4, valence=4),
}

# Auto's second choice when the exact mood is not in the owner's library. Each family lists the
# families that sound closest to it, so a small library is still useful.
FAMILY_FALLBACKS: dict[str, list[str]] = {
    "hype": ["modern", "epic"],
    "comedy": ["cute", "calm"],
    "calm": ["romantic", "serious"],
    "serious": ["calm", "epic"],
    "sad": ["calm", "romantic"],
    "romantic": ["calm", "sad"],
    "suspense": ["epic", "hype"],
    "epic": ["hype", "serious"],
    "modern": ["hype", "calm"],
    "retro": ["comedy", "calm"],
    "festive": ["hype", "romantic"],
    "classy": ["calm", "serious"],
    "cute": ["comedy", "calm"],
}

FAMILY_LABELS: dict[str, str] = {
    "hype": "Hype & Energy",
    "comedy": "Comedy & Fun",
    "calm": "Calm & Story",
    "serious": "Serious & Motivation",
    "sad": "Sad & Emotional",
    "romantic": "Romantic & Love",
    "suspense": "Suspense & Drama",
    "epic": "Epic & Cinematic",
    "modern": "Modern & Trending",
    "retro": "Old & Retro",
    "festive": "Festive & Wedding",
    "classy": "Classy & Lounge",
    "cute": "Cute & Family",
}

# Common short names people type for a mood. They all point at one of the profiles above, so a
# track tagged "old", "new" or "trending" is understood by Auto without changing the library.
MOOD_ALIASES: dict[str, str] = {
    "hype": "gaming_hype", "gaming": "gaming_hype", "clutch": "gaming_hype",
    "phonk": "phonk", "drift": "phonk", "trap": "trap", "rap": "trap",
    "party": "edm_party", "edm": "edm_party", "workout": "workout_gym", "gym": "workout_gym",
    "comedy": "comedy_quirky", "funny": "comedy_quirky", "meme": "comedy_quirky",
    "desi comedy": "comedy_desi", "story": "podcast_story", "podcast": "podcast_story",
    "motivation": "motivational", "motivational": "motivational",
    "serious": "serious", "documentary": "serious", "news": "serious",
    "sad": "sad", "emotional": "sad", "heartbreak": "sad",
    "romantic": "romantic", "love": "romantic", "wedding": "festive_desi",
    "buildup": "buildup", "build": "buildup", "suspense": "dramatic_suspense",
    "horror": "horror", "scary": "horror", "epic": "epic_cinematic", "cinematic": "epic_cinematic",
    "lofi": "lofi_chill", "chill": "lofi_chill", "calm": "nature_calm", "nature": "nature_calm",
    "tech": "tech_explainer", "new": "modern_new", "modern": "modern_new",
    "trending": "trending_now", "viral": "trending_now",
    "old": "retro_old", "retro": "retro_old", "nostalgia": "retro_old",
    "bollywood": "retro_bollywood", "festive": "festive_desi", "festival": "festive_desi",
    "devotional": "devotional", "bhajan": "devotional",
    "jazz": "jazz_lounge", "classy": "jazz_lounge",
    "kids": "kids_cute", "cute": "kids_cute",
    "food": "food_warm", "cooking": "food_warm",
    "fashion": "fashion_glam", "glam": "fashion_glam",
}

EMOJI_TONES: tuple[tuple[str, str], ...] = (
    ("🔥", "gaming_hype"), ("💀", "phonk"), ("😂", "comedy_quirky"), ("🤣", "comedy_quirky"),
    ("😭", "sad"), ("😢", "sad"), ("💔", "sad"), ("❤️", "romantic"), ("❤", "romantic"),
    ("😱", "dramatic_suspense"), ("🎉", "festive_desi"), ("💪", "workout_gym"),
    ("🙏", "devotional"), ("🌙", "lofi_chill"), ("🚀", "modern_new"), ("👑", "epic_cinematic"),
    ("🎮", "gaming_hype"), ("🍳", "food_warm"), ("👗", "fashion_glam"), ("🐶", "kids_cute"),
    ("🐱", "kids_cute"), ("🗿", "phonk"), ("🏎️", "phonk"), ("🚗", "phonk"),
    ("⚡", "trending_now"), ("✨", "trending_now"), ("🤡", "comedy_quirky"),
    ("👀", "buildup"), ("🎯", "gaming_hype"), ("🤫", "phonk"),
)


def normalize_mood(mood: str | None, default: str = "podcast_story") -> str:
    """A known profile id, from an id, a short alias such as "old", or the default."""
    key = str(mood or "").strip().lower().replace("-", "_").replace(" ", "_")
    key = MOOD_ALIASES.get(key, key)
    return key if key in MOOD_PROFILES else default


def mood_groups() -> list[dict[str, Any]]:
    """The moods, grouped for a tidy picker in Settings and the clip editor."""
    out = []
    for family, label in FAMILY_LABELS.items():
        ids = [k for k, p in MOOD_PROFILES.items() if p["family"] == family]
        if ids:
            out.append({"id": family, "label": label, "moods": ids})
    return out


def music_dir() -> Path:
    """The signed-in owner's music folder, made when first needed."""
    d = config.user_dir(ctx.uid()) / "music"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _meta_file() -> Path:
    return music_dir() / "tracks.json"


def _load_meta() -> dict[str, dict[str, Any]]:
    f = _meta_file()
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_meta(meta: dict[str, dict[str, Any]]) -> None:
    tmp = _meta_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    os.replace(tmp, _meta_file())


def _probe_duration(path: Path) -> float:
    from . import android_bridge
    if android_bridge.is_android():
        try:
            return round(float((android_bridge.probe(str(path)) or {}).get("duration") or 0), 2)
        except Exception:
            return 0.0
    try:
        p = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW,
        )
        return round(float((p.stdout or "0").strip() or 0), 2)
    except Exception:  # noqa: BLE001 - a track with no readable length still plays
        return 0.0


def starter_dir() -> Path:
    """The central folder of curated royalty-free starter tracks and meme SFX."""
    p1 = Path(__file__).resolve().parent / "assets" / "music" / "starter"
    if p1.is_dir():
        return p1
    p2 = config.DATA_DIR / "music" / "starter"
    if p2.is_dir():
        return p2
    return p1


def list_starter_tracks() -> list[dict[str, Any]]:
    """List curated royalty-free starter tracks available to seed."""
    sdir = starter_dir()
    manifest_file = sdir / "manifest.json"
    if not manifest_file.is_file():
        return []
    try:
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def list_sfx() -> list[dict[str, Any]]:
    """List built-in meme and transition sound effects."""
    sfx_dir = starter_dir() / "sfx"
    if not sfx_dir.is_dir():
        return []
    out = []
    for f in sorted(sfx_dir.iterdir()):
        if f.is_file() and f.suffix.lower() in AUDIO_EXTS:
            out.append({
                "name": f.stem.replace("_", " ").title(),
                "file": f.name,
                "size_bytes": f.stat().st_size,
            })
    return out


def seed_starter_tracks(uid: str | None = None, *, overwrite: bool = False) -> list[dict[str, Any]]:
    """Copy curated royalty-free starter audio tracks into the owner's music library."""
    target_uid = uid or ctx.uid()
    dest_dir = config.user_dir(target_uid) / "music"
    dest_dir.mkdir(parents=True, exist_ok=True)
    meta_file = dest_dir / "tracks.json"
    meta: dict[str, dict[str, Any]] = {}
    if meta_file.is_file() and not overwrite:
        try:
            loaded = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded
        except Exception:
            meta = {}

    sdir = starter_dir()
    manifest = list_starter_tracks()
    changed = False

    for item in manifest:
        src = sdir / item.get("file", "")
        if not src.is_file():
            continue
        already = any(v.get("file") == src.name or v.get("name") == item.get("name") for v in meta.values())
        if already and not overwrite:
            continue
        dest = dest_dir / src.name
        if not dest.is_file() or overwrite:
            dest.write_bytes(src.read_bytes())
        tid = next((k for k, v in meta.items() if v.get("file") == src.name), None) or uuid.uuid4().hex[:10]
        meta[tid] = {
            "id": tid,
            "name": item.get("name") or src.stem.replace("_", " ").title(),
            "file": src.name,
            "mood": normalize_mood(item.get("mood")),
            "license": item.get("license") or "CC0 1.0 Universal Public Domain",
            "duration_sec": _probe_duration(dest),
            "added_at": time.time(),
        }
        changed = True

    if changed:
        tmp = meta_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        os.replace(tmp, meta_file)

    return [
        _row(k, v, (dest_dir / v["file"]).stat().st_size)
        for k, v in meta.items()
        if (dest_dir / v.get("file", "")).is_file()
    ]


def _row(tid: str, meta: dict[str, Any], size: int) -> dict[str, Any]:
    row = dict(meta)
    row["id"] = tid
    row["mood"] = normalize_mood(row.get("mood"))
    row["size_bytes"] = size
    row["audio_url"] = f"/api/music/tracks/{tid}/audio"
    return row


_LIB_MOODS = {
    "happy-clappy": "comedy_quirky",
    "8-bit-bossa": "lofi_chill",
    "jazz-flute": "jazz_lounge",
    "determined-to-fly": "epic_cinematic",
    "adventure": "gaming_hype",
    "awesomeness": "trending_now",
    "covert-operations": "dramatic_suspense",
    "unsolved": "buildup",
    "sunset-plains": "podcast_story",
    "mysterious-clock": "horror",
    "warped": "phonk",
    "town-theme": "nature_calm",
    "retro-sports": "workout_gym",
    "super-action": "trap",
}


def _library_tracks() -> list[dict[str, Any]]:
    from . import clipstudio
    lib = clipstudio.library()
    out = []
    for it in lib.get("music") or []:
        iid = str(it.get("id") or "")
        p = clipstudio.lib_file("music", iid)
        if not p:
            continue
        mood = _LIB_MOODS.get(iid) or normalize_mood(it.get("mood"), "podcast_story")
        tid = f"lib-{iid}"
        out.append({
            "id": tid,
            "name": it.get("name") or iid,
            "file": it.get("file") or p.name,
            "mood": mood,
            "license": f"Built-in Starter ({it.get('license') or 'CC0'})",
            "duration_sec": float(it.get("dur") or 0),
            "added_at": 0,
            "size_bytes": p.stat().st_size,
            "audio_url": f"/api/studio/lib/{it.get('file')}",
            "builtin": True,
        })
    return out


def list_tracks() -> list[dict[str, Any]]:
    """User-added tracks first (from Settings/Sources), plus built-in CC0 starter tracks for Auto Music."""
    d = music_dir()
    meta = _load_meta()
    changed = False
    tracks: list[dict[str, Any]] = []
    seen_files: set[str] = set()

    for f in sorted(d.iterdir()):
        if not f.is_file() or f.suffix.lower() not in AUDIO_EXTS:
            continue
        seen_files.add(f.name)
        tid = next((k for k, v in meta.items() if v.get("file") == f.name), None)
        if not tid:
            tid = uuid.uuid4().hex[:10]
            meta[tid] = {
                "id": tid,
                "name": f.stem.replace("_", " ").replace("-", " ").strip() or f.name,
                "file": f.name,
                "mood": "podcast_story",
                "license": "User-supplied rights-cleared / royalty-free",
                "duration_sec": _probe_duration(f),
                "added_at": time.time(),
            }
            changed = True
        tracks.append(_row(tid, meta[tid], f.stat().st_size))

    for k in list(meta.keys()):
        if meta[k].get("file") not in seen_files:
            del meta[k]
            changed = True
    if changed:
        _save_meta(meta)
    return tracks + _library_tracks()


def get_track(track_id: str) -> tuple[dict[str, Any] | None, Path | None]:
    if not track_id or not re.fullmatch(r"[\w\-]{4,60}", str(track_id)):
        return None, None
    if str(track_id).startswith("lib-"):
        from . import clipstudio
        iid = str(track_id)[4:]
        p = clipstudio.lib_file("music", iid)
        row = next((t for t in _library_tracks() if t["id"] == track_id), None)
        if row and p:
            return row, p
    for t in list_tracks():
        if t["id"] == track_id and not t.get("builtin"):
            p = music_dir() / t["file"]
            if p.is_file():
                return t, p
    return None, None


def _clean_name(filename: str) -> str:
    return re.sub(r"[^\w.\- ]", "_", Path(filename or "track.mp3").name)[:100]


def save_track(filename: str, data: bytes, *, name: str = "", mood: str = "podcast_story",
               license_note: str = "YouTube Audio Library / Royalty-Free") -> dict[str, Any]:
    """Save one uploaded royalty-free audio file and remember what it is for."""
    clean_orig = _clean_name(filename)
    ext = Path(clean_orig).suffix.lower()
    if ext not in AUDIO_EXTS:
        raise ValueError("That is not an audio file PeakCut can use. Add an MP3, WAV, M4A, OGG, AAC or FLAC.")
    if not data:
        raise ValueError("The audio file is empty.")
    if len(data) > MAX_TRACK_MB * 1024 * 1024:
        raise ValueError(f"A music track can be up to {MAX_TRACK_MB} MB.")
    tid = uuid.uuid4().hex[:10]
    dest = music_dir() / f"{tid}{ext}"
    dest.write_bytes(data)
    mood_key = normalize_mood(mood)
    meta = _load_meta()
    meta[tid] = {
        "id": tid,
        "name": (name or Path(clean_orig).stem.replace("_", " ").replace("-", " ")).strip()[:80]
                or "Royalty-Free Track",
        "file": dest.name,
        "mood": mood_key,
        "license": (license_note or "User-supplied rights-cleared / royalty-free").strip()[:120],
        "duration_sec": _probe_duration(dest),
        "added_at": time.time(),
    }
    _save_meta(meta)
    return _row(tid, meta[tid], len(data))


def save_track_base64(filename: str, data_base64: str, **kw) -> dict[str, Any]:
    """The same upload for browsers that send the file inside JSON instead of a form."""
    raw = str(data_base64 or "")
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The audio file could not be read. Try adding it again.")
    return save_track(filename, data, **kw)


def update_track(track_id: str, *, name: str | None = None, mood: str | None = None,
                 license_note: str | None = None) -> dict[str, Any] | None:
    """Change the name or mood of a track. The audio file itself is not touched."""
    t, p = get_track(track_id)
    if not t or not p:
        return None
    meta = _load_meta()
    row = meta.get(track_id)
    if not row:
        return None
    if name is not None and str(name).strip():
        row["name"] = str(name).strip()[:80]
    if mood is not None:
        row["mood"] = normalize_mood(mood)
    if license_note is not None and str(license_note).strip():
        row["license"] = str(license_note).strip()[:120]
    _save_meta(meta)
    return _row(track_id, row, p.stat().st_size)


def delete_track(track_id: str) -> bool:
    t, p = get_track(track_id)
    if not t:
        return False
    if p and p.is_file():
        p.unlink(missing_ok=True)
    meta = _load_meta()
    meta.pop(track_id, None)
    _save_meta(meta)
    return True


def analyze_clip_audio(video_path: Path | str | None) -> dict[str, Any]:
    """Tell whether a finished clip already has music of its own.

    It listens for silence between words and for how steady the sound is. A clip where the sound
    never really drops (little silence, steady loudness) almost always has music already, so
    PeakCut leaves it alone instead of putting a second song on top.
    """
    result: dict[str, Any] = {
        "analyzed": False,
        "has_background_music": False,
        "confidence": 0.0,
        "silence_ratio": 0.0,
        "rms_db": -90.0,
        "dynamic_range_db": 0.0,
        "duration_sec": 0.0,
        "reason": "The clip is not ready to listen to yet.",
    }
    if not video_path:
        return result
    p = Path(video_path)
    if not p.is_file():
        return result

    dur = _probe_duration(p)
    if dur <= 0.5:
        result["reason"] = "This clip has no sound, or is too short to check."
        return result
    result["duration_sec"] = dur

    try:
        from . import android_bridge
        if android_bridge.is_android():
            rc, out = android_bridge.run_ffmpeg(
                ["ffmpeg", "-v", "info", "-i", str(p),
                 "-vn", "-af", "silencedetect=noise=-32dB:d=0.35,astats=metadata=0:reset=0",
                 "-f", "null", "-"]
            )
            stderr = out or ""
        else:
            proc = subprocess.run(
                ["ffmpeg", "-v", "info", "-i", str(p),
                 "-vn", "-af", "silencedetect=noise=-32dB:d=0.35,astats=metadata=0:reset=0",
                 "-f", "null", "-"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, creationflags=NO_WINDOW,
            )
            stderr = proc.stderr or ""
    except Exception as e:  # noqa: BLE001 - no analysis just means the owner decides
        result["reason"] = f"PeakExe could not listen to this clip ({e})."
        return result

    sil_durs = [float(m) for m in re.findall(r"silence_duration:\s*([0-9.]+)", stderr)]
    silence_ratio = min(1.0, sum(sil_durs) / max(dur, 0.1))
    rms_vals = [float(m) for m in re.findall(r"RMS level dB:\s*(-?[0-9.]+)", stderr)]
    peak_vals = [float(m) for m in re.findall(r"Peak level dB:\s*(-?[0-9.]+)", stderr)]
    rms_db = rms_vals[-1] if rms_vals else -30.0
    peak_db = peak_vals[-1] if peak_vals else -6.0
    dyn = max(0.0, peak_db - rms_db)

    has_music = silence_ratio < 0.07 and rms_db > -26.0 and dyn < 15.5
    conf = 0.82 if has_music else (0.78 if silence_ratio >= 0.12 else 0.62)
    result.update({
        "analyzed": True,
        "has_background_music": has_music,
        "confidence": round(conf, 2),
        "silence_ratio": round(silence_ratio, 3),
        "rms_db": round(rms_db, 1),
        "dynamic_range_db": round(dyn, 1),
        "reason": (
            "This clip already has music of its own, so PeakCut will not add another song."
            if has_music else
            "The clip is mostly speech with natural pauses, so background music is safe to add."
        ),
    })
    return result


def _tone_scores(title: str = "", description: str = "", hook: str = "",
                 hashtags: list[str] | None = None, transcript: str = "") -> tuple[list[tuple[str, float, list[str]]], str]:
    """Score every mood against the clip's words. Returns (best first, the whole lower-case text).

    The title and hook count most, hashtags next, and the spoken words least, because a title is
    what the owner and the audience see first. Longer keywords count double: "headshot" says more
    than "op". This is deliberately local and free: no AI call, no service, no trend chart.
    """
    fields = {
        "title": str(title or "").lower(),
        "hook": str(hook or "").lower(),
        "description": str(description or "").lower(),
        "hashtags": " ".join(str(h) for h in (hashtags or [])).lower(),
        "transcript": str(transcript or "").lower()[:4000],
    }
    blob = " ".join(v for v in fields.values() if v)
    scored: list[tuple[str, float, list[str]]] = []
    for key, prof in MOOD_PROFILES.items():
        score = 0.0
        hits: list[str] = []
        for keyword in prof.get("keywords", []):
            word = str(keyword).lower().strip()
            if not word:
                continue
            count = blob.count(word)
            if not count:
                continue
            score += count * (2.0 if len(word) >= 6 else 1.0)
            if word in fields["title"]:
                score += 3.0
            if word in fields["hook"]:
                score += 3.0
            if word in fields["hashtags"]:
                score += 2.0
            hits.append(word)
        # "phonk", "buildup", "trending" and the like may be typed as the mood itself.
        for token in (key.replace("_", " "), prof.get("tone", ""), prof.get("label", "")):
            token = str(token or "").lower().strip()
            if token and token in blob:
                score += 4.0
                hits.append(token)
        # Emojis in clip text directly boost the matching mood
        for emoji, emoji_key in EMOJI_TONES:
            if emoji_key == key and emoji in blob:
                score += 5.0
                hits.append(emoji)
        if score > 0:
            scored.append((key, score, list(dict.fromkeys(hits))))
    scored.sort(key=lambda x: (-x[1], -MOOD_PROFILES[x[0]].get("priority", 0), x[0]))
    return scored, blob


def _emoji_tone(blob: str) -> str:
    for emoji, key in EMOJI_TONES:
        if emoji in blob:
            return key
    return ""


def _is_indian_audience(blob: str, lang: str) -> bool:
    return (
        str(lang or "").lower().startswith("hi")
        or bool(re.search(r"[\u0900-\u097F]", blob))
        or any(w in blob for w in ("bhai", "yaar", "desi", "hindi", "hinglish", "india", "indian",
                                   "bgmi", "kya", "nahi", "paisa", "bhaiya", "didi", "shaadi",
                                   "chai", "biryani", "thugesh", "triggered"))
    )


def infer_mood_profile(title: str = "", description: str = "", hook: str = "",
                       hashtags: list[str] | None = None, lang: str = "en",
                       transcript: str = "") -> tuple[str, dict[str, Any], bool]:
    """Pick the mood that fits the clip, and notice a Hindi/Hinglish audience."""
    scored, blob = _tone_scores(title, description, hook, hashtags, transcript)
    best_key = scored[0][0] if scored else (_emoji_tone(blob) or "podcast_story")
    return best_key, MOOD_PROFILES[best_key], _is_indian_audience(blob, lang)


def infer_tone(title: str = "", description: str = "", hook: str = "",
               hashtags: list[str] | None = None, lang: str = "en",
               transcript: str = "") -> dict[str, Any]:
    """A richer answer for the page: the tone, how sure PeakCut is, and the next-best tones."""
    scored, blob = _tone_scores(title, description, hook, hashtags, transcript)
    if scored:
        best_key, best_score, hits = scored[0]
        confidence = min(0.95, 0.45 + 0.05 * best_score)
    else:
        best_key, best_score, hits = (_emoji_tone(blob) or "podcast_story"), 0.0, []
        confidence = 0.35
    prof = MOOD_PROFILES[best_key]
    alternatives = [
        {"id": k, "label": MOOD_PROFILES[k]["label"], "score": round(s, 1)}
        for k, s, _ in scored[1:6] if k != best_key
    ]
    return {
        "id": best_key,
        "label": prof["label"],
        "mood": prof["mood"],
        "tone": prof.get("tone", ""),
        "family": prof.get("family", "calm"),
        "energy": prof.get("energy", 3),
        "valence": prof.get("valence", 3),
        "confidence": round(confidence, 2),
        "matched_keywords": hits[:8],
        "alternatives": alternatives,
    }


def pick_track_for_tone(tone_id: str, tracks: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any] | None, str, list[dict[str, Any]]]:
    """The best track in the owner's library for a tone, and why it was chosen.

    Tracks added by the user (Settings -> Music) always take precedence over built-in starter
    tracks so previously added music is preserved and preferred. Within each tier: exact mood
    first, then same mood family, then a close family.
    """
    tracks = list_tracks() if tracks is None else list(tracks)
    if not tracks:
        return None, "none", []
    tone_id = normalize_mood(tone_id)
    prof = MOOD_PROFILES[tone_id]
    family = prof.get("family", "calm")
    user_tracks = [t for t in tracks if not t.get("builtin")]
    lib_tracks = [t for t in tracks if t.get("builtin")]
    tiers = [user_tracks, lib_tracks] if user_tracks else [tracks]

    for pool in tiers:
        exact = [t for t in pool if normalize_mood(t.get("mood")) == tone_id]
        if exact:
            return exact[0], "exact", exact
    for pool in tiers:
        same = [t for t in pool if MOOD_PROFILES.get(normalize_mood(t.get("mood")), {}).get("family") == family]
        if same:
            return same[0], "family", same
    for pool in tiers:
        for related in FAMILY_FALLBACKS.get(family, []):
            close = [t for t in pool if MOOD_PROFILES.get(normalize_mood(t.get("mood")), {}).get("family") == related]
            if close:
                return close[0], "related", close
    fallback = user_tracks or tracks
    return fallback[0], "any", fallback


def _auto_reason(tone: dict[str, Any], track: dict[str, Any] | None, match: str) -> str:
    if not track:
        return ("No royalty-free track is in your library yet. Add one in Settings → Music, or use "
                "the trending search words above to add a sound by hand in YouTube.")
    name = track.get("name") or "your track"
    label = tone.get("label") or "this kind of clip"
    if match == "exact":
        return f"This clip reads as {label}, and “{name}” is tagged with that mood."
    if match == "family":
        return (f"No track is tagged {label}, so PeakCut picked “{name}” from the same "
                f"{tone.get('family', 'mood')} family.")
    if match == "related":
        return (f"No track is tagged {label}, so PeakCut picked the closest mood it could find: "
                f"“{name}”.")
    return f"Your library has no close match for {label}, so PeakCut used “{name}” rather than silence."


def recommend_music(
    *,
    title: str = "",
    description: str = "",
    hook: str = "",
    hashtags: list[str] | None = None,
    lang: str = "en",
    transcript: str = "",
    audio_analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """What PeakCut suggests for this clip: a tone, search words, and the owner's matching tracks."""
    tone = infer_tone(title, description, hook, hashtags, lang, transcript)
    mood_key = tone["id"]
    prof = MOOD_PROFILES[mood_key]
    is_indian = _is_indian_audience(" ".join([title or "", description or "", hook or "",
                                               " ".join(hashtags or []), transcript or ""]), lang)
    has_music = bool((audio_analysis or {}).get("has_background_music"))
    tracks = list_tracks()
    matching = [t for t in tracks if normalize_mood(t.get("mood")) == mood_key]
    ordered = matching + [t for t in tracks if normalize_mood(t.get("mood")) != mood_key]
    auto_track, auto_match, _ = pick_track_for_tone(mood_key, tracks)
    queries = prof["indian_queries"] if is_indian else prof["youtube_shorts_queries"]
    return {
        "has_background_music": has_music,
        "should_auto_add_music": not has_music,
        "skip_reason": (
            "This clip already has music of its own. PeakCut will not put a second song on top."
            if has_music else ""
        ),
        "detected_profile": {
            "id": mood_key,
            "label": prof["label"],
            "mood": prof["mood"],
            "tone": tone["tone"],
            "family": tone["family"],
            "energy": tone["energy"],
            "valence": tone["valence"],
            "confidence": tone["confidence"],
            "matched_keywords": tone["matched_keywords"],
            "audience_region": "IN (Hindi/Hinglish)" if is_indian else "Global",
            "suggested_volume": prof["suggested_volume"],
        },
        "tone": tone,
        "audio_analysis": audio_analysis or {},
        "mode_1_trending_manual": {
            "mode": "trending_manual",
            "title": "Mode 1 · Trending YouTube Shorts audio (added by hand in YouTube)",
            "automatic_embedding": False,
            "compliance_note": (
                "PeakCut does not download or embed someone else's trending song, and does not invent "
                "live trend charts. Search these words in the YouTube Shorts audio picker instead."
            ),
            "search_queries": queries,
            "steps": [
                "Upload the Short from PeakCut (scheduled or private) with your own speech.",
                "Open the Short in the YouTube app or YouTube Studio before it is published.",
                "Tap Add sound, search one of the words above, and pick a sound trending now.",
                "Keep the added music at 10%–20% so your speech stays clear.",
            ],
        },
        "mode_2_auto_royalty_free": {
            "mode": "auto_royalty_free",
            "title": "Mode 2 · Automatic background music (your royalty-free files)",
            "automatic_embedding": True,
            "compliance_note": (
                "Mixes only the rights-cleared audio files you added, with the music dipping under "
                "speech and a smooth fade in and out."
            ),
            "default_volume": prof["suggested_volume"],
            "recommended_track_id": ordered[0]["id"] if ordered else "",
            "tracks": ordered,
        },
        "mode_3_auto": {
            "mode": "auto",
            "title": "Mode 3 · Auto · matched to this clip's tone",
            "automatic_embedding": True,
            "compliance_note": (
                "Reads the clip's own words, picks the best-fitting rights-cleared track from your "
                "library, and mixes it under the speech. No external service and no copyrighted song."
            ),
            "tone": tone,
            "default_volume": prof["suggested_volume"],
            "recommended_track_id": auto_track["id"] if auto_track else "",
            "recommended_track": auto_track,
            "match": auto_match,
            "reason": _auto_reason(tone, auto_track, auto_match),
            "tracks": ordered,
        },
    }


def _mix_command(video_path: Path, track_path: Path, out_path: Path, duration: float,
                 vol: float, fade: float) -> list[str]:
    fade_out_start = max(0.0, duration - fade)
    # The speech is high-passed lightly to clean low rumble, then split: one copy stays as it is,
    # the other tells the music when to dip with a smooth 420ms release.
    fc = (
        f"[0:a]highpass=f=80,asplit=2[voice][sc];"
        f"[1:a]volume={vol:.3f},"
        f"afade=t=in:st=0:d={fade:.2f},"
        f"afade=t=out:st={fade_out_start:.2f}:d={fade:.2f}[bgm];"
        f"[bgm][sc]sidechaincompress=threshold=0.04:ratio=5:attack=15:release=420[ducked];"
        f"[voice][ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
        f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
    )
    return [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(video_path),
        "-stream_loop", "-1", "-i", str(track_path),
        "-t", f"{duration:.2f}",
        "-filter_complex", fc,
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy",                       # the picture is never re-encoded
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out_path),
    ]


def _sfx_mix_command(video_path: Path, cues: list[tuple[Path, float, float]], out_path: Path, duration: float) -> list[str]:
    """Build an FFmpeg command that overlays resolved (path, t_sec, volume) SFX cues without re-encoding video."""
    inputs = ["-i", str(video_path)]
    parts = ["[0:a]aformat=sample_rates=48000:channel_layouts=stereo[base]"]
    labels = ["[base]"]
    for i, (sfx_path, t_sec, vol) in enumerate(cues, start=1):
        inputs += ["-i", str(sfx_path)]
        ms = int(round(max(0.0, t_sec) * 1000))
        parts.append(
            f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol:.3f},adelay={ms}|{ms}[s{i}]"
        )
        labels.append(f"[s{i}]")
    parts.append(
        "".join(labels)
        + f"amix=inputs={len(labels)}:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.95[aout]"
    )
    return [
        "ffmpeg", "-y", "-v", "error",
        *inputs,
        "-t", f"{duration:.2f}",
        "-filter_complex", ";".join(parts),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out_path),
    ]


def mix_sfx_cues(
    video_path: Path,
    sfx_cues: list[dict[str, Any]],
    out_path: Path,
    *,
    default_volume: float = 0.35,
) -> tuple[Path, int]:
    """Mix bundled Auto Style SFX cues into a clip's audio track (copying video). Returns (out_path, cues_mixed)."""
    from . import clipstudio
    video_path, out_path = Path(video_path), Path(out_path)
    if not video_path.is_file() or not sfx_cues:
        return video_path, 0
    dur = _probe_duration(video_path)
    if dur <= 0.5:
        return video_path, 0
    resolved: list[tuple[Path, float, float]] = []
    for cue in sfx_cues:
        if not isinstance(cue, dict):
            continue
        sid = str(cue.get("id") or "").strip()
        if not sid:
            continue
        p = clipstudio.lib_file("sounds", sid)
        if not p:
            continue
        try:
            t_sec = float(cue.get("t") if cue.get("t") is not None else cue.get("at") or 0.0)
        except (TypeError, ValueError):
            continue
        if t_sec < 0.0 or t_sec >= max(0.0, dur - 0.05):
            continue
        try:
            vol = float(cue.get("volume") if cue.get("volume") is not None else default_volume)
        except (TypeError, ValueError):
            vol = default_volume
        resolved.append((p, round(t_sec, 3), max(0.05, min(1.0, vol))))
    if not resolved:
        return video_path, 0
    cmd = _sfx_mix_command(video_path, resolved, out_path, dur)
    from . import android_bridge
    if android_bridge.is_android():
        rc, out = android_bridge.run_ffmpeg(cmd)
        if rc != 0:
            raise RuntimeError(f"Adding SFX did not work: {(out or '')[-500:]}")
        return out_path, len(resolved)
    p = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180, creationflags=NO_WINDOW,
    )
    if p.returncode != 0:
        raise RuntimeError(f"Adding SFX did not work: {(p.stderr or '')[-500:]}")
    return out_path, len(resolved)


def mix_background_music(
    video_path: Path,
    track_path: Path,
    out_path: Path,
    *,
    music_volume: float = 0.16,
    fade_sec: float = 1.5,
) -> Path:
    """Put a royalty-free track under a clip's speech and write a new file.

    The music is looped when it is shorter than the clip, faded at both ends, dipped under the
    voice, and the finished sound is normalized to -14 LUFS. The video stream is copied, so the
    picture does not lose quality.
    """
    video_path, track_path, out_path = Path(video_path), Path(track_path), Path(out_path)
    if not video_path.is_file():
        raise FileNotFoundError("The finished clip could not be found for adding music.")
    if not track_path.is_file():
        raise FileNotFoundError("That music track is no longer in the library.")

    dur = _probe_duration(video_path)
    if dur <= 0.5:
        raise ValueError("This clip is too short to add music to.")

    vol = max(0.05, min(0.40, float(music_volume)))
    fade = max(0.2, min(float(fade_sec), dur / 4.0))
    cmd = _mix_command(video_path, track_path, out_path, dur, vol, fade)
    from . import android_bridge
    if android_bridge.is_android():
        rc, out = android_bridge.run_ffmpeg(cmd)
        if rc != 0:
            raise RuntimeError(f"Adding the music did not work: {(out or '')[-500:]}")
        return out_path
    p = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180, creationflags=NO_WINDOW,
    )
    if p.returncode != 0:
        raise RuntimeError(f"Adding the music did not work: {(p.stderr or '')[-500:]}")
    return out_path


def audio_type(path: Path) -> str:
    """The browser needs the real type to play a preview."""
    return mimetypes.guess_type(str(path))[0] or "application/octet-stream"
