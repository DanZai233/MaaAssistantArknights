"""Live intelligence: drop rates, stages open today, events, announcements and web search."""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
import re
import time
from math import ceil
from urllib.parse import quote
from urllib.request import Request, urlopen

from . import gamedata

PENGUIN = "https://penguin-stats.io/PenguinStats/api/v2"
MAA_ACTIVITY = "https://api.maa.plus/MaaAssistantArknights/api/gui/StageActivityV2.json"
BULLETIN = "https://ak-webview.hypergryph.com/api/game"
DEEPSEEK = "https://api.deepseek.com"
CN = dt.timezone(dt.timedelta(hours=8))
WEEKDAYS = "一二三四五六日"
# Stage families MaaCore's Fight task can navigate to by code (tough_ shares codes with main_).
_NAVIGABLE = ("main_", "sub_", "wk_", "pro_")
_MIN_SAMPLES = 300


def _http(url, ttl=0, body=None, headers=None, limit=24 * 1024 * 1024):
    """GET/POST JSON with an on-disk cache for GET requests."""
    cache = None
    if ttl and body is None:
        name = hashlib.sha1(url.encode()).hexdigest()[:20]
        cache = gamedata.state_dir() / "cache" / f"{name}.json"
        if cache.is_file() and time.time() - cache.stat().st_mtime < ttl:
            return json.loads(cache.read_bytes())
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers={"Accept": "application/json",
                                               "User-Agent": "maa-box-manager/0.2", **(headers or {})})
    with urlopen(request, timeout=30) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"Response too large: {url}")
    payload = json.loads(raw)
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(cache)
    return payload


# ---------------------------------------------------------------- time & stages

def now() -> dt.datetime:
    return dt.datetime.now(CN)


def game_day(moment: dt.datetime | None = None) -> int:
    """ISO weekday (1=Monday) of the CN server day, which starts at 04:00 UTC+8."""
    moment = (moment or now()).astimezone(CN)
    return (moment - dt.timedelta(hours=4)).isoweekday()


def penguin_stages() -> list[dict]:
    return _http(f"{PENGUIN}/stages?server=CN", ttl=12 * 3600)


def _stage_index():
    stages = {}
    for stage in penguin_stages():
        stages[stage["stageId"]] = stage
        stages.setdefault(stage.get("code", "").casefold(), stage)
    return stages


def _weekly():
    return gamedata.table("zone_table")["weeklyAdditionInfo"]


def stage_open(stage: dict, moment: dt.datetime | None = None) -> bool:
    moment = moment or now()
    weekly = _weekly().get(stage.get("zoneId"))
    if weekly:
        return game_day(moment) in weekly["daysOfWeek"]
    existence = (stage.get("existence") or {}).get("CN") or {}
    if not existence.get("exist", False):
        return False
    stamp = moment.timestamp() * 1000
    return existence.get("openTime", 0) <= stamp and stamp < (existence.get("closeTime") or float("inf"))


def find_stage(code: str) -> dict | None:
    return _stage_index().get(code) or _stage_index().get(code.casefold())


def open_days(code: str) -> str | None:
    stage = find_stage(code)
    weekly = _weekly().get((stage or {}).get("zoneId"))
    if not weekly:
        return None
    return "周" + "".join(WEEKDAYS[d - 1] for d in weekly["daysOfWeek"])


def today(moment: dt.datetime | None = None) -> dict:
    """Which weekly resource zones are open in the current server day."""
    moment = moment or now()
    zones = gamedata.table("zone_table")["zones"]
    day = game_day(moment)
    opened, closed = [], []
    for zone, info in _weekly().items():
        name = zones.get(zone, {}).get("zoneNameSecond") or zone
        (opened if day in info["daysOfWeek"] else closed).append(name)
    return {"server_time": moment.strftime("%Y-%m-%d %H:%M"), "server_weekday": "周" + WEEKDAYS[day - 1],
            "open_resource_zones": opened, "closed_resource_zones": closed}


# ---------------------------------------------------------------- drops

def drop_matrix() -> list[dict]:
    return _http(f"{PENGUIN}/result/matrix?server=CN", ttl=6 * 3600)["matrix"]


def farm_options(item_id: str, limit: int = 5, only_open: bool = True, navigable: bool = True) -> list[dict]:
    """Stages ranked by expected sanity per item, from Penguin Statistics (CN server)."""
    stages = _stage_index()
    moment = now()
    options = []
    for row in drop_matrix():
        if row.get("itemId") != item_id or row.get("end") or row.get("times", 0) < _MIN_SAMPLES:
            continue
        stage = stages.get(row["stageId"])
        if not stage or not stage.get("apCost") or not row.get("quantity"):
            continue
        if navigable and not row["stageId"].startswith(_NAVIGABLE):
            continue
        is_open = stage_open(stage, moment)
        if only_open and not is_open:
            continue
        rate = row["quantity"] / row["times"]
        options.append({"stage": stage["code"], "stage_id": row["stageId"], "ap_cost": stage["apCost"],
                        "drop_rate": round(rate, 4), "sanity_per_item": round(stage["apCost"] / rate, 2),
                        "samples": row["times"], "open_now": is_open})
    options.sort(key=lambda o: o["sanity_per_item"])
    return options[:limit]


def expected(option: dict, short: int) -> dict:
    runs = ceil(short / option["drop_rate"]) if option["drop_rate"] else None
    return {"expected_runs": runs, "expected_sanity": runs * option["ap_cost"] if runs else None}


# ---------------------------------------------------------------- events & news

def _when(text, zone):
    try:
        moment = dt.datetime.strptime(text, "%Y/%m/%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=dt.timezone(dt.timedelta(hours=zone or 0)))


def _window(entry, moment):
    start = _when(entry.get("UtcStartTime"), entry.get("TimeZone"))
    end = _when(entry.get("UtcExpireTime"), entry.get("TimeZone"))
    state = "active" if start and end and start <= moment < end else (
        "upcoming" if start and moment < start else "ended")
    fmt = "%Y-%m-%d %H:%M"
    return {"start": start.astimezone(CN).strftime(fmt) if start else None,
            "end": end.astimezone(CN).strftime(fmt) if end else None, "state": state}


def events() -> dict:
    """Current and upcoming side stories with farmable stages, from MAA's activity feed (UTC+8)."""
    data = _http(MAA_ACTIVITY, ttl=3 * 3600).get("Official", {})
    items = gamedata.table("item_table")["items"]
    moment = now()
    stories = []
    for key, entry in (data.get("sideStoryStage") or {}).items():
        activity = entry.get("Activity") or {}
        stages = []
        for stage in entry.get("Stages", []):
            drop = stage.get("Drop")
            stages.append({"code": stage.get("Display") or stage.get("Value"),
                           "drop": items.get(drop, {}).get("name", drop)})
        stories.append({"key": key, "tip": activity.get("Tip"), "name": activity.get("StageName"),
                        **_window(activity, moment), "stages": stages})
    collection = data.get("resourceCollection") or {}
    return {"side_stories": stories,
            "resource_collection": _window(collection, moment) if collection else None}


def _text(fragment: str) -> str:
    fragment = re.sub(r"<(br|/p|/div|/li)[^>]*>", "\n", fragment or "", flags=re.I)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(fragment)).strip()


def announcements(limit: int = 12) -> list[dict]:
    data = _http(f"{BULLETIN}/bulletinList?target=IOS", ttl=1800)["data"]["list"]
    kinds = {1: "活动", 2: "系统", 3: "公告", 4: "其他"}
    return [{"id": b["cid"], "title": b["title"].replace("\\n", " "), "date": b.get("displayTime"),
             "category": kinds.get(b.get("category"), b.get("category"))} for b in data[:limit]]


def announcement(cid: str) -> dict:
    if not re.fullmatch(r"\d{1,8}", str(cid)):
        raise ValueError("announcement id must be numeric")
    data = _http(f"{BULLETIN}/bulletin/{quote(str(cid))}", ttl=3600)["data"]
    return {"id": cid, "title": data.get("title", "").replace("\\n", " "), "date": data.get("displayTime"),
            "text": _text(data.get("content", ""))[:6000], "banner": data.get("bannerImageUrl"),
            "link": data.get("jumpLink")}


# ---------------------------------------------------------------- web

def _deepseek(path: str, body: dict) -> dict:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise ValueError("Set DEEPSEEK_API_KEY to search the web")
    return _http(f"{DEEPSEEK}{path}", body=body, headers={"Authorization": f"Bearer {key}",
                                                          "Content-Type": "application/json"})


def web_search(query: str, count: int = 6) -> list[dict]:
    """DeepSeek Search API. Good sources: prts.wiki, bilibili columns, NGA, ak.hypergryph.com."""
    results = _deepseek("/v1/tools/search", {"query": query[:128], "count": max(1, min(count, 10))})
    return [{"title": r.get("title"), "url": r.get("url"), "date": r.get("date"),
             "summary": r.get("summary") or r.get("snippet")} for r in results.get("results", [])]


def web_fetch(url: str, limit: int = 12000) -> dict:
    if not re.match(r"https?://", url):
        raise ValueError("Only http(s) URLs can be fetched")
    page = _deepseek("/v1/tools/fetch", {"url": url})
    content = page.get("content", "")
    return {"title": page.get("title"), "content": content[:limit], "truncated": len(content) > limit}
