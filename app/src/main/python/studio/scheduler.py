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


def get_slots(only_enabled: bool = False) -> List[Dict]:
    raw = accounts.settings().get("custom_slots") or []
    out = []
    seen_times = set()
    for s in raw:
        try:
            hh, mm = _parse_hhmm(s.get("time"))
        except ValueError:
            continue
        norm = f"{hh:02d}:{mm:02d}"
        if norm in seen_times:
            continue
        seen_times.add(norm)
        en = bool(s.get("enabled", True))
        if only_enabled and not en:
            continue
        out.append({
            "id": str(s.get("id") or f"slot_{hh:02d}{mm:02d}"),
            "time": norm,
            "hour": hh,
            "minute": mm,
            "enabled": en,
        })
    out.sort(key=lambda x: (x["hour"], x["minute"]))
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


def add_slot(time_str: str) -> List[Dict]:
    hh, mm = _parse_hhmm(time_str)
    norm = f"{hh:02d}:{mm:02d}"
    slots = get_slots()
    if any(s["time"] == norm for s in slots):
        raise ValueError(f"Slot {norm} already exists.")
    if len(slots) >= accounts.MAX_DAILY_SLOTS:
        raise ValueError(f"You can add up to {accounts.MAX_DAILY_SLOTS} daily slots.")
    slots.append({
        "id": f"slot_{secrets.token_hex(4)}",
        "time": norm,
        "enabled": True,
    })
    cleaned = [{"id": s["id"], "time": s["time"], "enabled": s["enabled"]} for s in slots]
    cleaned.sort(key=lambda x: x["time"])
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def update_slot(slot_id: str, time_str: Optional[str] = None, enabled: Optional[bool] = None, posts: list = None) -> List[Dict]:
    slots = get_slots()
    target = next((s for s in slots if s["id"] == slot_id), None)
    if not target:
        raise ValueError("Slot not found.")
    if _slot_uploaded_today(target["hour"], target["minute"], posts):
        raise ValueError("A clip has already been uploaded to this slot today, so it cannot be edited until tomorrow.")
    if time_str is not None:
        hh, mm = _parse_hhmm(time_str)
        norm = f"{hh:02d}:{mm:02d}"
        if any(s["time"] == norm and s["id"] != slot_id for s in slots):
            raise ValueError(f"Slot {norm} already exists.")
        target["time"] = norm
    if enabled is not None:
        target["enabled"] = bool(enabled)
    cleaned = [{"id": s["id"], "time": s["time"], "enabled": s["enabled"]} for s in slots]
    cleaned.sort(key=lambda x: x["time"])
    accounts.save_settings({"custom_slots": cleaned})
    return get_slots()


def delete_slot(slot_id: str, posts: list = None) -> List[Dict]:
    slots = get_slots()
    target = next((s for s in slots if s["id"] == slot_id), None)
    if not target:
        raise ValueError("Slot not found.")
    if _slot_uploaded_today(target["hour"], target["minute"], posts):
        raise ValueError("A clip has already been uploaded to this slot today, so it cannot be deleted until tomorrow.")
    cleaned = [{"id": s["id"], "time": s["time"], "enabled": s["enabled"]} for s in slots if s["id"] != slot_id]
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
                         random_range: int = 0) -> List[Dict]:
    if count <= 0:
        return []
    slots = get_slots(only_enabled=True)
    if not slots:
        return []

    cur_time = after_dt if after_dt else now_ist()
    if cur_time.tzinfo is None:
        cur_time = cur_time.replace(tzinfo=IST_TZ)
    else:
        cur_time = cur_time.astimezone(IST_TZ)

    occupied = occupied_slot_keys(account_id, posts, platform=platform)
    pool_target = count + (max(1, int(random_range)) if (random_range and int(random_range) > 0) else (3 if random_jitter else 0))
    candidates = []
    check_date = cur_time.date()
    days_checked = 0
    max_days = 365

    while len(candidates) < pool_target and days_checked < max_days:
        for s in slots:
            slot_dt = datetime.combine(check_date, dtime(s["hour"], s["minute"], 0), tzinfo=IST_TZ)
            if slot_dt <= cur_time + timedelta(seconds=60):
                continue
            key = get_slot_key(slot_dt)
            if key in occupied:
                continue
            occupied.add(key)
            candidates.append({
                "slot_id": s["id"],
                "slot_hour": s["hour"],
                "slot_minute": s["minute"],
                "slot_datetime_ist": slot_dt,
                "publish_at_utc": to_utc_iso(slot_dt),
                "publish_at_ist": to_ist_str(slot_dt),
                "due_at": slot_dt.timestamp(),
                "timezone": str(IST_TZ),
            })
            if len(candidates) >= pool_target:
                break
        check_date += timedelta(days=1)
        days_checked += 1

    if (random_range and int(random_range) > 0) or random_jitter:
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
        "slots": slots_out,
    }
