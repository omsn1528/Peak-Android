"""Stub for removed live module on standalone Android APK."""
SESSIONS = {}
def start(): pass
def resume_sessions(): pass
def recover(): pass
def list_active(*a, **k): return []
def active(*a, **k): return []
def active_for(*a, **k): return None
def mine(*a, **k): return []
def any_active(*a, **k): return False
def counts(*a, **k): return {}
def is_live(*a, **k): return False
def get(*a, **k): return None
def attach(*a, **k): return None
def check_now(*a, **k): return None
def follow_campaign(*a, **k): return None
def normalize(url: str = "", *a, **k) -> str:
    """Normalize a YouTube, Twitch, or Kick channel link for validation and previews."""
    import re
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        from . import creators
        cleaned = creators.channel_link(raw)
        if cleaned:
            raw = cleaned
    except Exception:
        pass
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw
    return raw
def start_session(*a, **k): raise RuntimeError("Live recording is not included in PeakExe.")
