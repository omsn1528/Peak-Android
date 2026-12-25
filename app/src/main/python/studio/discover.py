"""Discover helpers (Android keeps live discovery off while providing shared cache + safe thumbnail lookup for rising.py)."""
import time
import urllib.parse

GROUPS = ()
IMG_HOSTS = ("i.ytimg.com", "yt3.googleusercontent.com", "yt3.ggpht.com", "static-cdn.jtvnw.net", "files.kick.com")
LANGS = ()
_CACHE: dict = {}


def _shared(key: str, ttl: float, make):
    now = time.time()
    got = _CACHE.get(key)
    if got and now - got[0] < ttl:
        return got[1]
    val = make()
    if len(_CACHE) > 200:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (now, val)
    return val


def pic(url: str, width: int = 0) -> str:
    try:
        u = urllib.parse.urlparse(str(url or ""))
        if u.scheme == "https" and (u.hostname or "").lower() in IMG_HOSTS:
            return url
    except ValueError:
        pass
    return ""


def list_creators(*a, **k): return []
def search(*a, **k): return []
def warm_up(*a, **k): pass
def famous(*a, **k): return []
def game_live(*a, **k): return []
def top_live(*a, **k): return []
def image(*a, **k): return None
