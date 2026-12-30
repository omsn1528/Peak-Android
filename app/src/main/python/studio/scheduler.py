"""YouTube Shorts automated scheduling engine with user-defined daily slots.

Supports Add / Edit / Delete of daily fixed times (HH:MM), timezone conversion (local/IST <-> UTC ISO 8601),
slot reservation, next-day rollover, and preventing edit/delete of slots already uploaded today.
"""
from datetime import datetime, timedelta, timezone, time as dtime
import random
import re
import secrets
from typing import List, Dict, Optional

from . import accounts, config

try:
    from zoneinfo import ZoneInfo
    IST_TZ = ZoneInfo(config.SCHEDULE_TIMEZONE)
    UTC_TZ = ZoneInfo("UTC")
except Exception:
    IST_TZ = timezone(timedelta(hours=5, minutes=30), "IST")
    UTC_TZ = timezone.utc

UPLOADED_STATUSES = {"posting", "processing", "uploaded_scheduled", "uploaded_private", "uploaded_unlisted", "posted", "published"}
ACTIVE_STATUSES = {"scheduled", *UPLOADED_STATUSES}
ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]
VALID_VISIBILITIES = ("public", "unlisted", "private")
RULE_KEYS = ("auto_slots_paused", "auto_slot_gap_min", "auto_slot_autofill", "random_schedule", "random_range")
_PLATFORM_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

SLOT_PRESETS = {
    "once_daily": {
        "id": "once_daily",
        "name": "Once Daily",
        "description": "One morning upload every day.",
        "slots": [
            {"time": "09:00", "label": "Morning", "days": list(ALL_DAYS)},
        ],
    },
    "twice_daily": {
        "id": "twice_daily",
        "name": "Twice Daily",
        "description": "Morning and evening uploads every day.",
        "slots": [
            {"time": "09:00", "label": "Morning", "days": list(ALL_DAYS)},
            {"time": "18:00", "label": "Evening", "days": list(ALL_DAYS)},
        ],
    },
    "three_daily": {
        "id": "three_daily",
        "name": "Three Daily",
        "description": "Morning, afternoon, and night uploads every day.",
        "slots": [
            {"time": "09:00", "label": "Morning", "days": list(ALL_DAYS)},
            {"time": "14:00", "label": "Afternoon", "days": list(ALL_DAYS)},
            {"time": "20:00", "label": "Night", "days": list(ALL_DAYS)},
        ],
    },
    "weekdays_only": {
        "id": "weekdays_only",
        "name": "Weekdays Only",
        "description": "Twice a day Monday through Friday.",
        "slots": [
            {"time": "09:00", "label": "Morning", "days": [0, 1, 2, 3, 4]},
            {"time": "18:00", "label": "Evening", "days": [0, 1, 2, 3, 4]},
        ],
    },
    "peak_shorts": {
        "id": "peak_shorts",
        "name": "Peak Shorts",
        "description": "Lunch, after-work, and prime-time slots.",
        "slots": [
            {"time": "12:00", "label": "Lunch Peak", "days": list(ALL_DAYS)},
            {"time": "17:30", "label": "After Work", "days": list(ALL_DAYS)},
            {"time": "21:00", "label": "Prime Time", "days": list(ALL_DAYS)},
        ],
    },
}


def now_ist() -> datetime:
    return datetime.now(IST_TZ)


def to_utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST_TZ)
    return dt.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_ist_str(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST_TZ)
    return dt.astimezone(IST_TZ).strftime("%Y-%m-%d %I:%M %p IST")


def parse_publish_time(time_val) -> Optional[datetime]:
    if not time_val:
        return None
    try:
        if isinstance(time_val, (int, float)):
            return datetime.fromtimestamp(time_val, tz=UTC_TZ).astimezone(IST_TZ)
        if isinstance(time_val, str):
            clean_str = time_val.strip()
            if clean_str.endswith(" IST"):
                clean_str = clean_str[:-4].strip()
            try:
                iso_str = clean_str.replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso_str)
                return dt.astimezone(IST_TZ) if dt.tzinfo else dt.replace(tzinfo=IST_TZ)
            except Exception:
                pass
            for fmt in ("%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    return datetime.strptime(clean_str, fmt).replace(tzinfo=IST_TZ)
                except Exception:
                    continue
    except Exception:
        return None
    return None


def _parse_hhmm(time_str: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(time_str or ""))
    if not m:
        raise ValueError("Enter time in HH:MM format (e.g. 09:30 or 18:00).")
    hh, mm = int(m.group(1)), int(m.group(2))
    if hh < 0 or hh > 23 or mm < 0 or mm > 59:
        raise ValueError("Hour must be 0-23 and minute 0-59.")
    return hh, mm


def _normalize_label(label) -> str:
    if label is None:
        return ""
    return str(label).strip()[:60]


def _normalize_days(days) -> List[int]:
    if days is None or (isinstance(days, str) and days.strip().lower() in ("", "all")):
        return list(ALL_DAYS)
    if not isinstance(days, list):
        raise ValueError("Days must be a list of integers 0-6 (Mon-Sun) or \"all\".")
    out = set()
    for d in days:
        if isinstance(d, bool) or not isinstance(d, int) or d < 0 or d > 6:
            raise ValueError("Days must be integers from 0 (Mon) to 6 (Sun).")
        out.add(d)
    if not out:
        raise ValueError("Pick at least one day for the slot.")
    return sorted(out)


def _normalize_platform(platform) -> str:
    if platform is None:
        return "all"
    val = str(platform).strip().lower()
    if not val or val == "all":
        return "all"
    if not _PLATFORM_SLUG_RE.match(val):
        raise ValueError("Platform must be \"all\" or a valid lowercase platform key.")
    return val


def _normalize_visibility(visibility) -> str:
    if visibility is None or str(visibility).strip() == "":
        return "public"
    val = str(visibility).strip().lower()
    if val not in VALID_VISIBILITIES:
        raise ValueError("Visibility must be \"public\", \"unlisted\", or \"private\".")
    return val


def _clean_slot(s: Dict) -> Dict:
    return {
        "id": str(s["id"]),
        "time": s["time"],
        "enabled": bool(s.get("enabled", True)),
        "label": _normalize_label(s.get("label")),
        "days": _normalize_days(s.get("days")),
        "platform": _normalize_platform(s.get("platform")),
        "visibility": _normalize_visibility(s.get("visibility")),
    }


def _safe_days(days) -> List[int]:
    try:
        return _normalize_days(days)
    except ValueError:
        return list(ALL_DAYS)


def _safe_platform(platform) -> str:
    try:
        return _normalize_platform(platform)
    except ValueError:
        return "all"


def _safe_visibility(visibility) -> str:
    try:
        return _normalize_visibility(visibility)
    except ValueError:
        return "public"


def get_rules() -> Dict:
    s = accounts.settings()
    return {
        "auto_slots_paused": bool(s.get("auto_slots_paused", False)),
        "auto_slot_gap_min": int(s.get("auto_slot_gap_min", 60)),
        "auto_slot_autofill": bool(s.get("auto_slot_autofill", False)),
        "random_schedule": bool(s.get("random_schedule", False)),
        "random_range": int(s.get("random_range", 3)),
    }


def update_rules(patch: Dict) -> Dict:
    if not isinstance(patch, dict):
        raise ValueError("Invalid rules payload.")
    filtered = {k: patch[k] for k in RULE_KEYS if k in patch}
    if filtered:
        accounts.save_settings(filtered)
    return get_rules()


def list_presets() -> List[Dict]:
    return [dict(v, slots=[dict(sl) for sl in v["slots"]]) for v in SLOT_PRESETS.values()]


def get_slots(only_enabled: bool = False, platform: Optional[str] = None, day: Optional[int] = None) -> List[Dict]:
    raw = accounts.settings().get("custom_slots") or []
    plat_filter = _safe_platform(platform) if platform else None
    out = []
    seen_keys = set()
    for s in raw:
        if not isinstance(s, dict):
            continue
        try:
            hh, mm = _parse_hhmm(s.get("time"))
        except ValueError:
            continue
        norm = f"{hh:02d}:{mm:02d}"
        plat = _safe_platform(s.get("platform"))
        dedup_key = (norm, plat)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        en = bool(s.get("enabled", True))
        if only_enabled and not en:
            continue
        days = _safe_days(s.get("days"))
        if plat_filter and plat_filter != "all" and plat != "all" and plat != plat_filter:
            continue
        if day is not None and day not in days:
            continue
        out.append({
            "id": str(s.get("id") or f"slot_{hh:02d}{mm:02d}"),
            "time": norm,
            "hour": hh,
            "minute": mm,
            "enabled": en,
            "label": _normalize_label(s.get("label")),
            "days": days,
            "platform": plat,
            "visibility": _safe_visibility(s.get("visibility")),
        })
    out.sort(key=lambda x: (x["hour"], x["minute"], x["platform"]))
    return out


def _slot_uploaded_today(hh: int, mm: int, posts: list) -> bool:
    today = now_ist().date()
    for p in (posts or []):
        if p.get("status") not in UPLOADED_STATUSES:
            continue
        dt = parse_publish_time(p.get("publish_at_utc")) or parse_publish_time(p.get("due_at"))
        if dt and dt.date() == today and dt.hour == hh and dt.minute == mm:
            return True
    return False


def add_slot(time_str: str, label: str = "", days=None, platform: str = "all",
             visibility: str = "public", enabled: bool = True) -> List[Dict]:
    hh, mm = _parse_hhmm(time_str)
    norm = f"{hh:02d}:{mm:02d}"
    norm_label = _normalize_label(label)
    norm_days = _normalize_days(days)
    norm_plat = _normalize_platform(platform)
    norm_vis = _normalize_visibility(visibility)
    slots = get_slots()
    if any(s["time"] == norm and s["platform"] == norm_plat for s in slots):
        where = f" for {norm_plat}" if norm_plat != "all" else ""
        raise ValueError(f"Slot {norm}{where} already exists.")
    if len(slots) >= accounts.MAX_DAILY_SLOTS:
        raise ValueError(accounts.SLOT_FULL_MSG)
    slots.append({
        "id": f"slot_{secrets.token_hex(4)}",
        "time": norm,
        "enabled": bool(enabled),
        "label": norm_label,
        "days": norm_days,
        "platform": norm_plat,
        "visibility": norm_vis,
    })
    cleaned = [_clean_slot(s) for s in slots]
    cleaned.sort(key=lambda x: (x["time"], x["platform"]))
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def update_slot(slot_id: str, time_str: Optional[str] = None, enabled: Optional[bool] = None,
                posts: list = None, label: Optional[str] = None, days=None,
                platform: Optional[str] = None, visibility: Optional[str] = None) -> List[Dict]:
    slots = get_slots()
    target = next((s for s in slots if s["id"] == slot_id), None)
    if not target:
        raise ValueError("Slot not found.")
    if _slot_uploaded_today(target["hour"], target["minute"], posts):
        raise ValueError("A clip has already been uploaded to this slot today, so it cannot be edited until tomorrow.")
    new_time = target["time"]
    if time_str is not None:
        hh, mm = _parse_hhmm(time_str)
        new_time = f"{hh:02d}:{mm:02d}"
    new_plat = _normalize_platform(platform) if platform is not None else target["platform"]
    if any(s["time"] == new_time and s["platform"] == new_plat and s["id"] != slot_id for s in slots):
        where = f" for {new_plat}" if new_plat != "all" else ""
        raise ValueError(f"Slot {new_time}{where} already exists.")
    target["time"] = new_time
    target["platform"] = new_plat
    if enabled is not None:
        target["enabled"] = bool(enabled)
    if label is not None:
        target["label"] = _normalize_label(label)
    if days is not None:
        target["days"] = _normalize_days(days)
    if visibility is not None:
        target["visibility"] = _normalize_visibility(visibility)
    cleaned = [_clean_slot(s) for s in slots]
    cleaned.sort(key=lambda x: (x["time"], x["platform"]))
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def delete_slot(slot_id: str, posts: list = None) -> List[Dict]:
    slots = get_slots()
    target = next((s for s in slots if s["id"] == slot_id), None)
    if not target:
        raise ValueError("Slot not found.")
    if _slot_uploaded_today(target["hour"], target["minute"], posts):
        raise ValueError("A clip has already been uploaded to this slot today, so it cannot be deleted until tomorrow.")
    cleaned = [_clean_slot(s) for s in slots if s["id"] != slot_id]
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def apply_preset(preset_id: str, platform: str = "all", visibility: str = "public") -> List[Dict]:
    key = str(preset_id or "").strip().lower()
    preset = SLOT_PRESETS.get(key)
    if not preset:
        raise ValueError("Unknown slot preset.")
    norm_plat = _normalize_platform(platform)
    norm_vis = _normalize_visibility(visibility)
    cleaned = []
    for item in preset["slots"][:accounts.MAX_DAILY_SLOTS]:
        hh, mm = _parse_hhmm(item["time"])
        cleaned.append(_clean_slot({
            "id": f"slot_{hh:02d}{mm:02d}_{secrets.token_hex(2)}",
            "time": f"{hh:02d}:{mm:02d}",
            "enabled": True,
            "label": item.get("label", ""),
            "days": item.get("days", ALL_DAYS),
            "platform": norm_plat,
            "visibility": norm_vis,
        }))
    cleaned.sort(key=lambda x: (x["time"], x["platform"]))
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def reset_slots() -> List[Dict]:
    cleaned = [_clean_slot(s) for s in accounts.DEFAULT_SLOTS]
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def get_slot_key(dt: datetime) -> str:
    ist_dt = dt.astimezone(IST_TZ) if dt.tzinfo else dt.replace(tzinfo=IST_TZ)
    return ist_dt.strftime("%Y-%m-%d-%H-%M")


def occupied_slot_keys(account_id: str = "", posts: list = None, platform: Optional[str] = None) -> set:
    keys = set()
    for p in (posts or []):
        if account_id and p.get("account") != account_id:
            continue
        if platform and p.get("platform") != platform:
            continue
        if p.get("status") not in ACTIVE_STATUSES:
            continue
        dt = parse_publish_time(p.get("publish_at_utc")) or parse_publish_time(p.get("due_at"))
        if dt:
            keys.add(get_slot_key(dt))
    return keys


def next_available_slots(account_id: str, count: int, posts: list, after_dt: Optional[datetime] = None,
                         random_jitter: bool = False, platform: Optional[str] = None,
                         random_range: Optional[int] = None) -> List[Dict]:
    if count <= 0:
        return []
    rules = get_rules()
    if rules["auto_slots_paused"]:
        return []
    slots = get_slots(only_enabled=True, platform=platform)
    if not slots:
        return []

    cur_time = after_dt if after_dt else now_ist()
    if cur_time.tzinfo is None:
        cur_time = cur_time.replace(tzinfo=IST_TZ)
    else:
        cur_time = cur_time.astimezone(IST_TZ)

    use_random = bool(random_jitter or rules["random_schedule"])
    eff_range = int(random_range) if random_range is not None else (rules["random_range"] if use_random else 0)
    gap_sec = max(0, int(rules["auto_slot_gap_min"]) * 60)

    occupied = occupied_slot_keys(account_id, posts, platform=platform)
    occupied_ts = []
    for p in (posts or []):
        if account_id and p.get("account") != account_id:
            continue
        if platform and p.get("platform") != platform:
            continue
        if p.get("status") not in ACTIVE_STATUSES:
            continue
        dt = parse_publish_time(p.get("publish_at_utc")) or parse_publish_time(p.get("due_at"))
        if dt:
            occupied_ts.append(dt.timestamp())

    pool_target = count + (max(1, eff_range) if (eff_range > 0 and use_random) else (3 if use_random else 0))
    candidates = []
    check_date = cur_time.date()
    days_checked = 0
    max_days = 365

    while len(candidates) < pool_target and days_checked < max_days:
        weekday = check_date.weekday()
        for s in slots:
            if weekday not in s["days"]:
                continue
            slot_dt = datetime.combine(check_date, dtime(s["hour"], s["minute"], 0), tzinfo=IST_TZ)
            if slot_dt <= cur_time + timedelta(seconds=60):
                continue
            key = get_slot_key(slot_dt)
            if key in occupied:
                continue
            slot_ts = slot_dt.timestamp()
            if gap_sec > 0 and any(abs(slot_ts - ts) < gap_sec for ts in occupied_ts):
                continue
            occupied.add(key)
            occupied_ts.append(slot_ts)
            candidates.append({
                "slot_id": s["id"],
                "slot_hour": s["hour"],
                "slot_minute": s["minute"],
                "slot_label": s["label"],
                "slot_platform": s["platform"],
                "slot_visibility": s["visibility"],
                "slot_datetime_ist": slot_dt,
                "publish_at_utc": to_utc_iso(slot_dt),
                "publish_at_ist": to_ist_str(slot_dt),
                "due_at": slot_ts,
                "timezone": str(IST_TZ),
            })
            if len(candidates) >= pool_target:
                break
        check_date += timedelta(days=1)
        days_checked += 1

    if use_random and (eff_range > 0 or random_jitter):
        picked = random.sample(candidates, min(count, len(candidates)))
        picked.sort(key=lambda x: x["slot_datetime_ist"])
        return picked
    return candidates[:count]


def next_available_slot(account_id: str, posts: list, after_dt: Optional[datetime] = None,
                        random_jitter: bool = False, platform: Optional[str] = None) -> Optional[Dict]:
    slots = next_available_slots(account_id, 1, posts, after_dt=after_dt, random_jitter=random_jitter, platform=platform)
    return slots[0] if slots else None


def get_daily_slots_overview(account_id: str = "", posts: list = None, target_date: Optional[datetime] = None,
                             platform: Optional[str] = None) -> Dict:
    cur = now_ist()
    posts = posts or []
    if target_date is None:
        target_date = cur
    elif target_date.tzinfo is None:
        target_date = target_date.replace(tzinfo=IST_TZ)
    else:
        target_date = target_date.astimezone(IST_TZ)

    target_d = target_date.date()
    user_slots = get_slots(only_enabled=False)
    slots_out = []

    posts_by_hm = {}
    for p in posts:
        if account_id and p.get("account") != account_id:
            continue
        if platform and p.get("platform") != platform:
            continue
        if p.get("status") not in ACTIVE_STATUSES:
            continue
        dt = parse_publish_time(p.get("publish_at_utc")) or parse_publish_time(p.get("due_at"))
        if dt and dt.date() == target_d:
            posts_by_hm[(dt.hour, dt.minute)] = p

    for idx, s in enumerate(user_slots, start=1):
        slot_dt = datetime.combine(target_d, dtime(s["hour"], s["minute"], 0), tzinfo=IST_TZ)
        time_label = slot_dt.strftime("%I:%M %p")
        assigned_post = posts_by_hm.get((s["hour"], s["minute"]))
        uploaded_today = bool(assigned_post and assigned_post.get("status") in UPLOADED_STATUSES)

        if not s["enabled"]:
            status = "disabled"
        elif assigned_post:
            status = "occupied"
        elif slot_dt < cur:
            status = "passed"
        else:
            status = "open"

        slots_out.append({
            "id": s["id"],
            "slot_num": idx,
            "time": s["time"],
            "hour": s["hour"],
            "minute": s["minute"],
            "enabled": s["enabled"],
            "label": s["label"],
            "days": s["days"],
            "platform": s["platform"],
            "visibility": s["visibility"],
            "locked_today": uploaded_today,
            "time_label": time_label,
            "status": status,
            "publish_at_ist": to_ist_str(slot_dt),
            "publish_at_utc": to_utc_iso(slot_dt),
            "post": {
                "id": assigned_post.get("id"),
                "title": assigned_post.get("title"),
                "status": assigned_post.get("status"),
                "remote_id": assigned_post.get("remote_id") or assigned_post.get("yt_video_id"),
                "url": assigned_post.get("url"),
            } if assigned_post else None,
        })

    return {
        "date": target_d.isoformat(),
        "timezone": str(IST_TZ),
        "total_slots": len(user_slots),
        "occupied_count": sum(1 for s in slots_out if s["status"] == "occupied"),
        "open_count": sum(1 for s in slots_out if s["status"] == "open"),
        "passed_count": sum(1 for s in slots_out if s["status"] == "passed"),
        "rules": get_rules(),
        "slots": slots_out,
    }
