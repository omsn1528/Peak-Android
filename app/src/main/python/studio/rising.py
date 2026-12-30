"""Rising now: which of your streamers' newest YouTube videos are gaining views fastest, so you know what to clip first."""
import re
import statistics
import time
import xml.etree.ElementTree as ET
from datetime import datetime

from . import creators, discover, profiles

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id="
EVERY = 15 * 60
DAYS = 14
HOT = 1.5
MAX_FEED = 2_000_000
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}
_ids: dict = {}


def channel_id(url: str) -> str:
    m = re.search(r"/channel/(UC[\w-]{22})", url)
    if m:
        return m.group(1)
    if url not in _ids:
        _, raw = profiles._get(url)
        html = raw.decode("utf-8", "replace")
        m = (re.search(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"', html)
             or re.search(r'"(?:channelId|externalId)":"(UC[\w-]{22})"', html))
        if not m:
            raise ValueError("YouTube did not say which channel this is")
        _ids[url] = m.group(1)
    return _ids[url]


def parse(xml: bytes, now: float) -> list:
    out = []
    for e in ET.fromstring(xml).findall("a:entry", NS):
        vid, link = e.findtext("yt:videoId", "", NS), e.find("a:link", NS)
        if not re.fullmatch(r"[\w-]{11}", vid) or (link is not None and "/shorts/" in (link.get("href") or "")):
            continue
        try:
            went_up = datetime.fromisoformat(e.findtext("a:published", "", NS)).timestamp()
        except ValueError:
            continue
        st = e.find("media:group/media:community/media:statistics", NS)
        views = int((st.get("views") if st is not None else 0) or 0)
        out.append({"id": vid, "url": "https://www.youtube.com/watch?v=" + vid, "title": e.findtext("a:title", "", NS)[:200],
                    "published": went_up, "views": views, "per_hour": round(views / max(1.0, (now - went_up) / 3600), 1)})
    return out


_refused: dict = {}
RETRY = 5 * 60


def channel(url: str) -> list:
    if time.time() - _refused.get(url, 0) < RETRY:
        raise OSError("YouTube did not answer for this channel a moment ago")
    try:
        cid = channel_id(url)
        return discover._shared("rise:" + cid, EVERY, lambda: parse(profiles._get(FEED + cid, "application/atom+xml", MAX_FEED)[1], time.time()))
    except Exception:
        _refused[url] = time.time()
        raise


def mine(clipped=()) -> dict:
    cs = [c for c in creators.all_creators() if (c.get("channels") or {}).get("youtube")]
    reads = {c["id"]: profiles._pool.submit(channel, c["channels"]["youtube"]) for c in cs}
    now, videos, failed = time.time(), [], []
    for c in cs:
        try:
            feed = reads[c["id"]].result(timeout=20)
        except Exception:  # noqa: BLE001
            failed.append(c["name"])
            continue
        usual = statistics.median([v["per_hour"] for v in feed]) if feed else 0
        for v in feed:
            if now - v["published"] > DAYS * 86400:
                continue
            pace = round(v["per_hour"] / usual, 1) if usual else 0
            thumb_url = f"https://i.ytimg.com/vi/{v['id']}/mqdefault.jpg"
            videos.append({**v, "video_id": v["id"], "creator": c["id"], "name": c["name"], "pace": pace, "rising": pace >= HOT,
                           "clipped": v["id"] in clipped, "thumb": discover.pic(thumb_url, 640) or thumb_url})
    videos.sort(key=lambda v: -v["per_hour"])
    return {"videos": videos, "channels": len(cs), "failed": failed,
            "without": [c["name"] for c in creators.all_creators() if not (c.get("channels") or {}).get("youtube")]}
