"""Pure navigation helpers for an approved public resource catalog.

No Telegram handlers, database calls, or production data writes live here.
"""
from html import escape
from urllib.parse import urlsplit

PAGE_SIZE = 8
MAX_CALLBACK_BYTES = 64
FILTER_KINDS = {"scenario", "region", "category"}

SCENARIO_FILTERS = [
    {"id": "official_alerts", "label": "官方公告与紧急预警"},
    {"id": "news", "label": "新闻与公共资讯"},
    {"id": "work_education", "label": "求职、教育与校园"},
    {"id": "public_services", "label": "政府生活服务"},
    {"id": "health_safety", "label": "健康与公共安全"},
    {"id": "travel_miles", "label": "旅行、里程与信用卡积分"},
    {"id": "deals_shopping", "label": "优惠、返现与购物"},
    {"id": "events_lifestyle", "label": "活动与本地生活"},
    {"id": "developer_tools", "label": "开发者工具"},
]
REGION_FILTERS = [
    {"id": "global", "label": "全球/平台"},
    {"id": "singapore", "label": "新加坡"},
    {"id": "malaysia", "label": "马来西亚"},
    {"id": "philippines", "label": "菲律宾"},
    {"id": "taiwan", "label": "台湾"},
    {"id": "macau", "label": "澳门"},
    {"id": "indonesia", "label": "印度尼西亚"},
]
CATEGORY_FILTERS = [
    {"id": "news", "label": "新闻资讯"},
    {"id": "tools", "label": "实用工具"},
    {"id": "overseas", "label": "海外生活"},
    {"id": "education", "label": "学习教育"},
    {"id": "groups", "label": "交流群"},
    {"id": "benefits", "label": "优惠福利"},
    {"id": "shopping", "label": "购物优惠"},
    {"id": "events", "label": "活动专区"},
    {"id": "gaming", "label": "游戏娱乐"},
    {"id": "official", "label": "官方频道"},
]
CATEGORY_LABEL_TO_KEY = {item["label"]: item["id"] for item in CATEGORY_FILTERS}
CATEGORY_KEY_TO_LABEL = {item["id"]: item["label"] for item in CATEGORY_FILTERS}


def _safe_key(value):
    key = str(value or "").strip()
    if not key or len(key) > 32 or not all(ch.isalnum() or ch in "_-" for ch in key):
        raise ValueError("filter key must be a short stable slug")
    return key


def callback_data(kind, key, page=0):
    if kind not in FILTER_KINDS:
        raise ValueError("unsupported filter kind")
    key = _safe_key(key)
    if not isinstance(page, int) or page < 0:
        raise ValueError("page must be a non-negative integer")
    payload = f"dir|{kind[0]}|{key}|{page}"
    if len(payload.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError("callback data exceeds Telegram limit")
    return payload


def parse_callback(payload):
    parts = str(payload or "").split("|")
    if parts == ["dir", "home"]:
        return {"action": "home"}
    if parts == ["dir", "regions"]:
        return {"action": "regions"}
    if parts == ["dir", "scenarios"]:
        return {"action": "scenarios"}
    if parts == ["dir", "categories"]:
        return {"action": "categories"}
    if len(parts) == 3 and parts[:2] == ["dir", "v"]:
        try:
            candidate_id = _safe_key(parts[2])
        except ValueError:
            return None
        return {"action": "view", "candidate_id": candidate_id}
    if len(parts) != 4 or parts[0] != "dir":
        return None
    kind_map = {"s": "scenario", "r": "region", "c": "category"}
    kind = kind_map.get(parts[1])
    if kind not in FILTER_KINDS:
        return None
    try:
        key = _safe_key(parts[2])
        page = int(parts[3])
    except (ValueError, TypeError):
        return None
    if page < 0:
        return None
    return {"kind": kind, "key": key, "page": page}


def resource_callback_data(candidate_id):
    candidate_id = _safe_key(candidate_id)
    payload = f"dir|v|{candidate_id}"
    if len(payload.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError("callback data exceeds Telegram limit")
    return payload


def filter_resources(resources, kind, key):
    if kind not in FILTER_KINDS:
        raise ValueError("unsupported filter kind")
    key = _safe_key(key)
    field = {"scenario": "scenario_tags", "region": "region_code", "category": "category"}[kind]
    result = []
    for item in resources:
        if item.get("publication_status") != "approved":
            continue
        if kind == "scenario":
            matched = key in item.get(field, [])
        else:
            matched = str(item.get(field) or "") == key
        if matched:
            result.append(item)
    return sorted(result, key=lambda item: (
        {"A": 0, "B": 1, "C": 2}.get(item.get("recommendation_tier"), 3),
        str(item.get("name") or "").casefold(),
    ))


def paginate(resources, page=0, page_size=PAGE_SIZE):
    if not isinstance(page, int) or page < 0:
        raise ValueError("page must be a non-negative integer")
    if not isinstance(page_size, int) or page_size < 1 or page_size > 20:
        raise ValueError("page_size must be between 1 and 20")
    items = list(resources)
    total = len(items)
    pages = max(1, (total + page_size - 1) // page_size)
    if page >= pages:
        page = pages - 1
    start = page * page_size
    return {
        "items": items[start:start + page_size],
        "page": page,
        "pages": pages,
        "total": total,
        "has_previous": page > 0,
        "has_next": page + 1 < pages,
    }


def build_filter_menu(kind, entries):
    """Return rows of (label, callback_data), two entries per row."""
    if kind not in FILTER_KINDS:
        raise ValueError("unsupported filter kind")
    rows, row = [], []
    for entry in entries:
        key = _safe_key(entry.get("id"))
        label = str(entry.get("label") or "").strip()
        if not label:
            raise ValueError("filter label is required")
        row.append((label, callback_data(kind, key, 0)))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return rows


def resource_detail_text(item):
    """Render only the public card fields; escape user-controlled markup."""
    if item.get("publication_status") != "approved":
        raise ValueError("resource is not approved")
    link = str(item.get("link") or "").strip()
    parsed = urlsplit(link)
    if parsed.scheme != "https" or parsed.hostname not in {"t.me", "telegram.me"}:
        raise ValueError("resource link is not an approved Telegram URL")
    lines = [
        f"📌 <b>{escape(str(item.get('name') or '未命名资源'))}</b>",
        f"🌏 地区：{escape(str(item.get('region_label') or '未标注'))}",
        f"📂 分类：{escape(str(item.get('category') or '未分类'))}",
        f"📝 介绍：{escape(str(item.get('description') or '暂无介绍'))}",
    ]
    if item.get("source_type"):
        lines.append(f"🏷 来源：{escape(str(item['source_type']))}")
    if item.get("recommendation_tier"):
        lines.append(f"⭐ 推荐层级：{escape(str(item['recommendation_tier']))}")
    if item.get("public_caveat"):
        lines.append(f"⚠️ 提示：{escape(str(item['public_caveat']))}")
    lines.append("请自行核对资源真实性及最新信息。")
    return "\n".join(lines)
