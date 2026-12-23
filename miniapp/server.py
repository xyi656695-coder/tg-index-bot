"""SOUSOU Mini App: independent read-only catalog service, no bot polling."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from http.client import HTTPSConnection

if __package__:
    from .commerce import configured_bot_link, database_view, database_order_detail, database_admin_orders, ORDER_STATUSES
    from . import resources_workflow as workflow
    from . import operations as ops
else:
    from commerce import configured_bot_link, database_view, database_order_detail, database_admin_orders, ORDER_STATUSES
    import resources_workflow as workflow
    import operations as ops

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent
USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
RESERVED = {"joinchat", "share", "addstickers", "addemoji", "setlanguage", "proxy",
            "socks", "login", "confirmphone", "iv", "c", "s", "boost", "invoice",
            "giftcode", "contact", "addlist", "m", "nft"}
PAGE_SIZE = 10
AUTH_MAX_AGE = 3600
VERSION = "2.4"
MAX_BETA_USERS = 20
MAX_CONNECTIONS = 32
HOT_TERMS = ("Python", "AI", "编程", "新闻", "游戏", "学习", "工具", "科技",
             "资讯", "短剧", "小说", "音乐", "影视", "中文", "海外",
             "菲律宾", "新加坡", "马来西亚", "电报工具")
log = logging.getLogger("sousou-miniapp")


class Unauthorized(ValueError):
    pass


def verify_init_data(init_data: str, token: str, now: int | None = None) -> dict:
    """Validate Telegram's signed query string, not initDataUnsafe."""
    if not token or not init_data or len(init_data) > 16384:
        raise Unauthorized("请从 Telegram 机器人打开搜搜")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True,
                          max_num_fields=30, encoding="utf-8", errors="strict")
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("duplicate keys")
        received = values.pop("hash")
        check = "\n".join(f"{key}={values[key]}" for key in sorted(values))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not re.fullmatch(r"[0-9a-f]{64}", received) or not hmac.compare_digest(expected, received):
            raise ValueError("bad signature")
        now = int(time.time()) if now is None else now
        age = now - int(values["auth_date"])
        if age < -60 or age > AUTH_MAX_AGE:
            raise ValueError("expired")
        user = json.loads(values["user"])
        if not isinstance(user, dict) or type(user.get("id")) is not int or not 1 <= user["id"] <= 2**63 - 1:
            raise ValueError("invalid user")
        return {"id": user["id"], "name": str(user.get("first_name", ""))[:100],
                "username": str(user.get("username", ""))[:40]}
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise Unauthorized("身份验证失败，请关闭小程序后从机器人重新打开") from exc


def telegram_link(value: object) -> str:
    """Accept only public Telegram usernames; merge preview/post URLs."""
    try:
        u = urlsplit(str(value or "").strip())
        if u.scheme not in {"https", "http"} or u.netloc.lower() not in {"t.me", "telegram.me"}:
            return ""
        parts = [p for p in u.path.split("/") if p]
        if parts and parts[0].lower() == "s":
            parts = parts[1:]
        if not parts or not USER_RE.fullmatch(parts[0]) or parts[0].lower() in RESERVED:
            return ""
        if len(parts) > 2 or (len(parts) == 2 and not parts[1].isdigit()):
            return ""
        return f"https://t.me/{parts[0].lower()}"
    except ValueError:
        return ""


def as_item(row: dict, source: str) -> dict | None:
    link = telegram_link(row.get("link") or row.get("链接") or row.get("url"))
    if not link:
        return None
    name = str(row.get("name") or row.get("名称") or row.get("title") or link.rsplit("/", 1)[1]).strip()
    return {"id": link.rsplit("/", 1)[1], "name": name[:150], "link": link,
            "description": str(row.get("description") or row.get("介绍") or row.get("content") or "")[:500],
            "category": str(row.get("category") or "未分类")[:60],
            "source": source, **({"reportable": bool(re.fullmatch(r"[1-9][0-9]{0,18}",str(row.get("directory_id") or "")))} if source=="catalog" else {})}


def merge_catalog(rows: list[dict], legacy: list[dict]) -> tuple[list[dict], set[str]]:
    # Conservative: any non-approved status for a canonical link suppresses it.
    blocked = {telegram_link(row.get("link")) for row in rows
               if row.get("status") != "approved" or not row.get("active", True)} - {""}
    blocked_ids = {str(row["directory_id"]) for row in rows
                   if (row.get("status") != "approved" or not row.get("active", True))
                   and row.get("directory_id") is not None}
    items = {}
    for row in rows:
        item = as_item(row, "catalog")
        if item and row.get("status") == "approved" and row.get("active", True) and item["link"] not in blocked:
            items.setdefault(item["link"], item)
    for row in legacy:
        if not isinstance(row, dict) or str(row.get("id")) in blocked_ids or row.get("status", "approved") != "approved":
            continue
        item = as_item(row, "catalog")
        if item and item["link"] not in blocked:
            items.setdefault(item["link"], item)
    return sorted(items.values(), key=lambda item: (item["category"], item["name"].casefold())), blocked


def normalize_search(value: object) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def compact_search(value: str) -> str:
    return re.sub(r"[\W_]+", "", value)


def requested_username(query: str) -> str:
    """A pasted public Telegram URL/@handle is an exact identity query."""
    value = normalize_search(query)
    if value.startswith("@"):
        handle = value[1:]
        return handle if USER_RE.fullmatch(handle) and handle not in RESERVED else ""
    if value.startswith(("t.me/", "telegram.me/")):
        value = "https://" + value
    link = telegram_link(value)
    return link.rsplit("/", 1)[1] if link else ""


def looks_like_link(query: str) -> bool:
    return normalize_search(query).startswith(("@", "http://", "https://", "t.me/", "telegram.me/"))


# Small transparent vocabulary; no claims of automatic language identification
# or broad, unbounded fuzzy matching. Exact identity queries never expand.
SEARCH_SYNONYMS = (
    ("编程", "編程", "程序设计", "程式設計", "程序开发", "程式開發", "programming"),
    ("教程", "教學", "教学", "教學指南", "指南", "tutorial"),
    ("新闻", "新聞", "资讯", "資訊", "news"),
    ("工具", "实用工具", "實用工具", "tool", "tools"),
    ("软件", "軟件", "软体", "軟體", "software"),
    ("开源", "開源", "open source", "opensource"),
    ("人工智能", "人工智慧", "artificial intelligence", "ai"),
    ("中文", "華語", "华语", "chinese"),
    ("游戏", "遊戲", "game", "games", "gaming"),
    ("学习", "學習", "learning"),
    ("音乐", "音樂", "music"),
    ("电影", "電影", "movie", "movies"),
    ("小说", "小說", "novel"),
    ("短剧", "短劇"),
    ("订阅", "訂閱", "rss"),
    ("效率", "生产力", "生產力", "productivity"),
    ("开发", "開發", "development"),
    ("项目", "項目", "專案", "专案", "project"),
    ("资源", "資源", "resource", "resources"),
    ("数码", "數碼", "数字科技", "數字科技"),
    ("科技", "technology"),
    ("教育", "education"),

    ("群组", "群組"),
    ("频道", "頻道"),
    ("电报", "電報", "telegram"),
    ("菲律宾", "菲律賓", "philippines"),
    ("马来西亚", "馬來西亞", "malaysia"),
    ("日语", "日語", "日文", "日本语", "日本語", "japanese"),
    ("韩语", "韓語", "韩文", "韓文", "korean"),
    ("摄影", "攝影", "photography"),
    ("手机", "手機"),
    ("安卓", "android"),
    ("服务器", "伺服器", "server"),
)
SYNONYM_MAP = {word: tuple(group) for group in SEARCH_SYNONYMS for word in group}
HAN_RE = re.compile(r"[㐀-鿿]")
HAN_TERMS = sorted((word for word in SYNONYM_MAP if HAN_RE.fullmatch(word[0]) and all(HAN_RE.fullmatch(c) for c in word)), key=lambda x:(-len(x),x))


def has_han_text(item: dict) -> bool:
    # Excludes category and username: neither proves the resource text is Chinese.
    return bool(HAN_RE.search(str(item.get("name") or "")) or HAN_RE.search(str(item.get("description") or "")))


def split_known_han(fragment: str) -> list[str]:
    # Segment only a fully recognized phrase; never discard unknown characters
    # or turn a specific unknown name into an unrelated broad query.
    paths = {len(fragment): []}
    for end in range(len(fragment)-1, -1, -1):
        for word in HAN_TERMS:
            stop = end + len(word)
            if stop in paths and fragment.startswith(word,end):
                paths[end] = [word, *paths[stop]]
                break
    return paths.get(0,[fragment])


def query_tokens(value: str) -> list[str]:
    value = normalize_search(value)
    parts=re.findall(r"(?<![a-z0-9])(?:open source|artificial intelligence)(?![a-z0-9])|c\+\+|c#|[㐀-鿿]+|[^\W_㐀-鿿]+",value)
    tokens=[]
    for part in parts:
        tokens.extend(split_known_han(part) if HAN_RE.fullmatch(part[0]) else [part])
    return list(dict.fromkeys(tokens))


def valid_external_keyword(query: str) -> bool:
    tokens=query_tokens(query)
    return bool(tokens and (len(compact_search(normalize_search(query)))>=2 or any(t in {"c++","c#"} for t in tokens)))


def field_has_term(term: str, field: str, compact: str) -> bool:
    # Prevent short terms such as AI, Go/JS from matching ordinary English
    # words like daily, Google and JSON. Han characters are valid boundaries.
    if re.fullmatch(r"[a-z0-9]{1,3}",term):
        return bool(re.search(r"(?<![a-z0-9])"+re.escape(term)+r"(?![a-z0-9])",field))
    if term in {"c++","c#"}:
        return bool(re.search(r"(?<![a-z0-9])"+re.escape(term)+r"(?![a-z0-9])",field))
    needle=compact_search(term)
    return term in field or bool(needle and needle in compact)


def search_score(item: dict, query: str, *, external: bool = False) -> int | None:
    value = normalize_search(query)
    if not value:
        return 0
    target = requested_username(value)
    username = normalize_search(item.get("id", ""))
    if target:
        return 1000 if username == target else None
    if looks_like_link(value):
        return None
    title = normalize_search(item.get("name"))
    category = "" if external else normalize_search(item.get("category"))
    desc = normalize_search(item.get("description"))
    fields = [(username, 65), (title, 45), (category, 18), (desc, 9)]
    prepared = [(field,compact_search(field),weight) for field,weight in fields]
    tokens = query_tokens(value)
    if not tokens:
        return None
    score=0
    for token in tokens:
        exact=[weight for field,compact,weight in prepared if field_has_term(token,field,compact)]
        expanded=[max(1,weight-16) for alt in SYNONYM_MAP.get(token,()) if alt!=token
                  for field,compact,weight in prepared if field_has_term(alt,field,compact)]
        # Every requested concept must match; expansion never bypasses identity,
        # blocked resources or additional unmatched words.
        if not exact and not expanded:
            return None
        score+=max(exact+expanded)+12
        if exact:
            score+=12
    phrase = compact_search(value)
    # Don't let punctuation-bearing technical terms become ordinary letters.
    if value == username or (phrase and phrase == compact_search(username) and not any(t in {"c++","c#"} for t in tokens)):
        score += 320
    if value == title or (phrase and phrase == compact_search(title) and not any(t in {"c++","c#"} for t in tokens)):
        score += 220
    if title.startswith(value):
        score += 40
    if value in title or (len(phrase)>=4 and phrase in compact_search(title)):
        score += 30
    if value == category:
        score += 20
    if external:
        if HAN_RE.search(title):
            score += 48
        if len(HAN_RE.findall(desc)) >= 3:
            score += 24
    return score


def search_catalog(items: list[dict], query: str, category: str = "") -> list[dict]:
    matches = []
    for item in items:
        if category and item["category"] != category:
            continue
        score = search_score(item, query)
        if score is not None:
            matches.append((score, item))
    return [item for _, item in sorted(matches, key=lambda entry: (-entry[0], entry[1]["name"].casefold(), entry[1]["id"]))]


def one_edit_apart(a: str, b: str) -> bool:
    """One ASCII typo (insertion, deletion, substitution or adjacent swap)."""
    if abs(len(a)-len(b)) > 1 or a == b:
        return False
    if len(a) == len(b):
        differences = [i for i,(x,y) in enumerate(zip(a,b)) if x != y]
        return len(differences)==1 or (len(differences)==2 and differences[1]==differences[0]+1
            and a[differences[0]]==b[differences[1]] and a[differences[1]]==b[differences[0]])
    if len(a)>len(b):
        a,b=b,a
    i=0
    while i<len(a) and a[i]==b[i]:
        i+=1
    return a[i:]==b[i+1:]


def spelling_hint(item: dict, value: str) -> bool:
    """Allow one typo in a short query, with every other concept still matching."""
    tokens = query_tokens(value)
    if not 1 <= len(tokens) <= 4:
        return False
    fields = (normalize_search(item["name"]), normalize_search(item["id"]))
    words = set(re.findall(r"[a-z]{4,24}", " ".join(fields)))
    unmatched = [token for token in tokens if search_score(item, token) is None]
    if len(unmatched) != 1 or not re.fullmatch(r"[a-z]{4,24}", unmatched[0]):
        return False
    return any(one_edit_apart(unmatched[0], word) for word in words)


def catalog_suggestions(items: list[dict], blocked: set[str], query: str) -> list[dict]:
    """Only live approved catalog candidates. Typo hints are never auto-searched."""
    value=normalize_search(query)
    if not 2<=len(value)<=80 or looks_like_link(value) or not valid_external_keyword(value):
        return []
    if "@" in value or "://" in value or re.search(r"(?:t\.me|telegram\.me)/",value):
        return []
    needle=compact_search(value)
    found={}
    for item in items:
        if item.get("source")!="catalog" or item["link"] in blocked or telegram_link(item["link"])!=item["link"]:
            continue
        title=normalize_search(item["name"])
        username=normalize_search(item["id"])
        score=search_score(item,value)
        kind="related"
        if title.startswith(value) or username.startswith(value):
            rank=390 if username==value else 360 if title==value else 300
            kind="prefix"
        elif score is not None:
            rank=100+min(score,150)
        elif spelling_hint(item,value):
            rank=40
            kind="spelling"
        elif needle and len(needle)>=3 and (needle in compact_search(title) or needle in compact_search(username)):
            rank=70
            kind="prefix"
        else:
            continue
        found[item["link"]]=(rank,{"id":item["id"],"name":item["name"],"category":item["category"],"match":kind})
    return [item for _,item in sorted(found.values(),key=lambda entry:(-entry[0],entry[1]["name"].casefold(),entry[1]["id"]))[:6]]


def clean_external_title(name: str, username: str) -> str:
    name = " ".join(name.split())
    if re.fullmatch(r"Telegram:\s*View\s+@[A-Za-z0-9_]+", name, flags=re.I):
        return "@" + username
    name = re.sub(r"\s+[-–—|]\s*Telegram\s*$", "", name, flags=re.I).strip()
    return name or "@" + username


def project_provider_rows(raw: list) -> list[dict]:
    """Keep at most 20 relevant-format public preview records, never raw payload."""
    projected=[]
    for row in raw[:100]:
        if not isinstance(row,dict):
            continue
        link=telegram_link(row.get("url") or row.get("link"))
        if not link:
            continue
        projected.append({"url":link,
                          "title":str(row.get("title") or row.get("name") or link.rsplit("/",1)[1])[:150],
                          "content":str(row.get("content") or row.get("description") or "")[:500]})
        if len(projected)>=20:
            break
    return projected


def external_items(raw: list, blocked: set[str], query: str = "") -> list[dict]:
    results = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        item = as_item({**row, "category": "外部搜索"}, "external")
        if not item or item["link"] in blocked:
            continue
        item["name"] = clean_external_title(item["name"], item["id"])
        item["description"] = " ".join(item["description"].split())
        score = search_score(item, query, external=True)
        if score is None:
            continue
        current = results.get(item["link"])
        # Prefer the most informative/relevant preview of a deduplicated channel.
        if current is None or score > current[0]:
            results[item["link"]] = (score, item)
    # Stable sort keeps the provider's order for ties.
    return [entry[1] for entry in sorted(results.values(), key=lambda entry: -entry[0])]


def telegram_public_chat(target: str) -> tuple[list[dict], str, set[str]]:
    """Read only public channel/supergroup metadata via Bot API getChat.

    The token stays in an HTTPS request to the fixed Telegram API host.
    Never return chat IDs, invite links, users, addresses or the raw response.
    A lookup failure is not evidence that the target does not exist.
    """
    if not USER_RE.fullmatch(target) or target in RESERVED:
        return [], "", set()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        return [], "", set()
    connection = HTTPSConnection("api.telegram.org", timeout=6)
    try:
        connection.request("POST", "/bot" + token + "/getChat",
                           body=json.dumps({"chat_id": "@" + target}).encode("utf-8"),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return [], "", set()
        payload = json.loads(response.read(1_000_001))
        chat = payload.get("result") if payload.get("ok") is True else None
        if not isinstance(chat, dict) or chat.get("type") not in {"channel", "supergroup"}:
            return [], "", set()
        if chat.get("is_direct_messages") or str(chat.get("username", "")).casefold() != target:
            return [], "", set()
        title = chat.get("title")
        if not isinstance(title, str) or not title.strip():
            return [], "", set()
        aliases = {"https://t.me/" + target}
        for alias in chat.get("active_usernames") or []:
            if isinstance(alias, str) and USER_RE.fullmatch(alias):
                aliases.add("https://t.me/" + alias.lower())
        return [{"url": "https://t.me/" + target, "title": title[:150],
                 "content": str(chat.get("description") or "")[:500]}], chat["type"], aliases
    except Exception as exc:
        log.warning("Telegram public lookup unavailable (%s)", type(exc).__name__)
        return [], "", set()
    finally:
        connection.close()


def render_external(raw: list, blocked: set[str], query: str,
                    verified_type: str = "", aliases: set[str] | None = None) -> tuple[list[dict], str]:
    if aliases and blocked.intersection(aliases):
        return [], "该资源暂无可展示结果。"
    results = external_items(raw, blocked, query)
    if verified_type in {"channel", "supergroup"}:
        for item in results:
            item["lookup"] = "telegram"
            item["chat_type"] = verified_type
    note = "" if results else "没有找到符合关键词且未重复的公开 Telegram 资源。"
    return results, note


def search_scope(catalog, items: list[dict], blocked: set[str], query: str, category: str,
                 scope: str, user_id: int, *, language: str = "all") -> tuple[list[dict], str, str, int]:
    """Catalog-first default; explicit combined search adds external candidates."""
    if scope not in {"auto", "catalog", "external", "combined"}:
        raise ValueError("invalid source scope")
    # Defensive even if a caller supplies an unfiltered catalog.
    items=[item for item in items if item["link"] not in blocked]
    local = search_catalog(items, query, category)
    if language=="han" and not requested_username(query):
        local=[item for item in local if has_han_text(item)]
    if looks_like_link(query) and not requested_username(query):
        return [], "请输入关键词、公开 Telegram 用户名或公开 Telegram 链接。", "catalog", 0
    handle = requested_username(query)
    if handle and "https://t.me/" + handle in blocked:
        return [], "该资源暂无可展示结果。", "catalog", 0
    if query and not handle and not query_tokens(query):
        return [], "请输入有意义的搜索关键词。", "catalog", 0
    if scope == "catalog" or category or not query or (scope == "auto" and local) or (scope=="combined" and handle and local):
        if scope == "external" and (category or not query):
            return [], "请输入关键词后再搜索外部资源。", "external", len(local)
        return local, "", "catalog", len(local)
    excluded = blocked | {item["link"] for item in items}
    if handle and "https://t.me/" + handle in excluded:
        return [], "该资源已收录，请切换已收录搜索。", "external", len(local)
    if not handle and not valid_external_keyword(query):
        return (local if scope=="combined" else []), "外部搜索请输入至少两个有效字符。", "combined" if scope=="combined" else "external", len(local)
    results, notice = catalog.external(query, user_id, excluded)
    unique={}
    for item in results:
        if item["link"] not in excluded and item["source"]=="external":
            unique.setdefault(item["link"],item)
    if scope=="combined":
        return local+list(unique.values()),notice,"combined",len(local)
    return list(unique.values()), notice, "external", len(local)


class RateLimit:
    def __init__(self, limit: int, period: float):
        self.limit, self.period = limit, period
        self.events = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key: object) -> bool:
        now = time.monotonic()
        with self.lock:
            # Cap size; discard only expired buckets so new keys cannot evict live quotas.
            if len(self.events) >= 4096 and key not in self.events:
                for old in list(self.events):
                    if not self.events[old] or self.events[old][-1] <= now - self.period:
                        del self.events[old]
                if len(self.events) >= 4096:
                    return False
            events = self.events[key]
            while events and events[0] <= now - self.period:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True


def hot_term(query: str, items: list[dict]) -> str:
    """Only aggregate exact matches to public catalog categories or fixed safe topics."""
    terms = {term.casefold(): term for term in HOT_TERMS}
    for item in items:
        term = str(item["category"]).strip()
        if 1 <= len(term) <= 60:
            terms.setdefault(term.casefold(), term)
    return terms.get(query.strip().casefold(), "")


def rank_resources(items: list[dict], rows: list[dict]) -> list[dict]:
    """Existing click totals; intersect with current approved catalog; no zero padding."""
    visible = {item["link"]: item for item in items}
    ranks = {}
    for row in rows:
        link = telegram_link(row.get("link"))
        item = visible.get(link)
        if not item or str(row.get("name", ""))[:150] != item["name"]:
            continue
        try:
            clicks = int(row.get("clicks", 0))
        except (TypeError, ValueError):
            continue
        if clicks > 0:
            ranks[link] = {**item, "clicks": max(clicks, ranks.get(link, {}).get("clicks", 0))}
    return sorted(ranks.values(), key=lambda item: (-item["clicks"], item["name"].casefold()))[:10]


class HotSearch:
    """Separate local aggregate store; never writes PostgreSQL or persists user IDs/raw queries."""
    def __init__(self, db_path: Path, enabled: bool):
        self.path = db_path
        self.enabled = enabled
        self.dedupe = RateLimit(1, 600)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=3)
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS hot_daily (
                day TEXT NOT NULL, term TEXT NOT NULL, count INTEGER NOT NULL,
                PRIMARY KEY(day, term))""")
            conn.commit()
            return conn
        except Exception:
            conn.close()
            raise

    def record(self, query: str, items: list[dict], user_id: int):
        term = hot_term(query, items)
        if not self.enabled or not term or not self.dedupe.allow((user_id, term.casefold())):
            return
        try:
            conn = self.connect()
            try:
                with conn:
                    conn.execute("""INSERT INTO hot_daily VALUES(date('now'), ?, 1)
                        ON CONFLICT(day, term) DO UPDATE SET count=count+1""", (term,))
                    conn.execute("DELETE FROM hot_daily WHERE day < date('now', '-30 days')")
            finally:
                conn.close()
        except Exception as exc:
            log.warning("Hot search count unavailable (%s)", type(exc).__name__)

    def top(self, items: list[dict]) -> list[dict]:
        if not self.enabled or not self.path.exists():
            return []
        conn = self.connect()
        try:
            rows = conn.execute("""SELECT term, SUM(count) AS hits FROM hot_daily
                WHERE day BETWEEN date('now','-6 days') AND date('now')
                GROUP BY term HAVING SUM(count) >= 3
                ORDER BY hits DESC, term ASC""").fetchall()
            # Remove terms that are no longer on the public allowlist.
            return [{"term": term, "count": int(count)}
                    for term, count in rows if hot_term(term, items) == term][:10]
        finally:
            conn.close()


class MiniClicks:
    """Only aggregate taps of current catalog resources, without persistent user IDs."""
    def __init__(self, db_path: Path, enabled: bool):
        self.path = db_path
        self.enabled = enabled
        self.dedupe = RateLimit(1, 600)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=3)
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS mini_click_daily (
                day TEXT NOT NULL, link TEXT NOT NULL, name TEXT NOT NULL,
                count INTEGER NOT NULL, PRIMARY KEY(day, link, name))""")
            conn.commit()
            return conn
        except Exception:
            conn.close()
            raise

    def record(self, username: str, items: list[dict], user_id: int) -> bool:
        if not self.enabled:
            return False
        item = next((x for x in items if x["source"] == "catalog" and x["id"] == username), None)
        if not item or not self.dedupe.allow((user_id, username)):
            return False
        try:
            conn = self.connect()
            try:
                with conn:
                    conn.execute("""INSERT INTO mini_click_daily VALUES(date('now'), ?, ?, 1)
                        ON CONFLICT(day, link, name) DO UPDATE SET count=count+1""",
                        (item["link"], item["name"]))
                    conn.execute("DELETE FROM mini_click_daily WHERE day < date('now','-30 days')")
            finally:
                conn.close()
            return True
        except Exception as exc:
            log.warning("Mini App click count unavailable (%s)", type(exc).__name__)
            return False

    def top(self, items: list[dict]) -> list[dict]:
        if not self.enabled or not self.path.exists():
            return []
        conn = self.connect()
        try:
            rows = conn.execute("""SELECT link, name, SUM(count)
                FROM mini_click_daily WHERE day BETWEEN date('now','-6 days') AND date('now')
                GROUP BY link, name""").fetchall()
            return rank_resources(items, [{"link":link,"name":name,"clicks":count} for link,name,count in rows])
        finally:
            conn.close()


def recommendations(items: list[dict], limit: int = 6) -> list[dict]:
    """Round-robin current approved categories, no fabricated popularity."""
    buckets = defaultdict(deque)
    counts = Counter(item["category"] for item in items if item.get("source") == "catalog")
    for item in items:
        if item.get("source") == "catalog":
            buckets[item["category"]].append(item)
    order = sorted(buckets, key=lambda c: (-counts[c], c))
    selected = []
    while len(selected) < limit and any(buckets.values()):
        for category in order:
            if buckets[category]:
                selected.append(buckets[category].popleft())
                if len(selected) >= limit:
                    break
    return selected


class TypeIndex:
    """Small, bounded, in-memory cache of actual Telegram getChat types."""
    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.lock = threading.Lock()
        self.cache = {}
        self.pending = {}
        self.user_limit = RateLimit(12, 60)
        self.global_limit = RateLimit(48, 3600)
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sousou-types")

    def remember(self, username: str, kind: str, aliases: set[str]):
        with self.lock:
            now = time.monotonic()
            if len(self.cache) >= 256 and username not in self.cache:
                self.cache = {k:v for k,v in self.cache.items() if v[0] > now}
                if len(self.cache) >= 256:
                    self.cache.pop(next(iter(self.cache)))
            self.cache[username] = (now + (900 if kind else 120), kind, frozenset(aliases))

    def _probe(self, username):
        try:
            _, kind, aliases = telegram_public_chat(username)
            self.remember(username, kind, aliases)
        except Exception as exc:
            log.warning("Type verification failed (%s)", type(exc).__name__)
            self.remember(username, "", set())
        finally:
            with self.lock:
                self.pending.pop(username, None)

    def classify(self, items: list[dict], kind: str, blocked: set[str], user_id: int, external_excluded: set[str] | None = None, *, probe: bool = True):
        if kind not in {"all", "channel", "supergroup", "unknown"}:
            raise ValueError("invalid type")
        external_blocklist=blocked | (external_excluded or set())
        def item_blocked(item):
            return external_blocklist if item.get("source")=="external" else blocked
        if probe and self.enabled and kind in {"channel", "supergroup"}:
            futures = []
            with self.lock:
                now = time.monotonic()
                for item in items:
                    if len(futures) >= 8:
                        break
                    username = item["id"]
                    if item.get("chat_type") in {"channel", "supergroup"} or item["link"] in item_blocked(item):
                        continue
                    record = self.cache.get(username)
                    if record and record[0] > now:
                        continue
                    if username in self.pending:
                        futures.append(self.pending[username])
                    elif USER_RE.fullmatch(username) and username not in RESERVED:
                        if not self.user_limit.allow(user_id) or not self.global_limit.allow("types"):
                            break
                        future = self.pool.submit(self._probe, username)
                        self.pending[username] = future
                        futures.append(future)
            if futures:
                # Don't block a search indefinitely; pending lookups populate the cache.
                wait(futures, timeout=8)
        decorated = []
        unknown = 0
        with self.lock:
            now = time.monotonic()
            for item in items:
                excluded=item_blocked(item)
                if item["link"] in excluded:
                    continue
                record = self.cache.get(item["id"])
                confirmed = item.get("chat_type") if item.get("chat_type") in {"channel","supergroup"} else ""
                if record and record[0] > now:
                    if excluded.intersection(record[2]):
                        continue
                    if record[1] in {"channel","supergroup"}:
                        confirmed = record[1]
                if not confirmed:
                    unknown += 1
                view = {**item}
                if confirmed:
                    view["chat_type"] = confirmed
                else:
                    view.pop("chat_type", None)
                if kind == "all" or kind == (confirmed or "unknown"):
                    decorated.append(view)
        return decorated, unknown

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)


REVIEW_SQL = """
SELECT r.id, r.name, r.link, r.description, r.created_at,
       COALESCE(c.name,'未分类') AS category, COALESCE(c.is_active,FALSE) AS active
FROM resources r LEFT JOIN categories c ON c.id=r.category_id
WHERE r.status='pending'
ORDER BY r.created_at ASC, r.id ASC LIMIT %s OFFSET %s
"""


def review_projection(rows: list[dict], page: int) -> dict:
    items = []
    for row in rows[:PAGE_SIZE]:
        created = row.get("created_at")
        items.append({"id":str(row["id"]), "name":str(row.get("name") or "")[:150],
                      "link":str(row.get("link") or "")[:500], "public_link":telegram_link(row.get("link")),
                      "description":str(row.get("description") or "")[:500],
                      "category":str(row.get("category") or "未分类")[:60],
                      "category_active":bool(row.get("active",False)),
                      "created_at":created.isoformat() if hasattr(created,"isoformat") else ""})
    return {"items":items,"page":page,"has_more":len(rows)>PAGE_SIZE}


def pending_review_view(page: int) -> dict:
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                         sslmode=os.getenv("DB_SSLMODE", "require"), row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        rows = conn.execute(REVIEW_SQL, (PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return review_projection(rows,page)


def legacy_links_for_write() -> set[str]:
    """Read the Bot's current directory only to avoid duplicating existing links."""
    try:
        document=json.loads((ROOT/"data.json").read_text(encoding="utf-8-sig"))
        entries=document.get("groups",document.get("组",[]))
        if not isinstance(entries,list):
            raise ValueError("bad directory")
        return {telegram_link(row.get("link") or row.get("链接")) for row in entries if isinstance(row,dict)}-{""}
    except Exception as exc:
        raise workflow.WorkflowError("原机器人目录暂时无法核查，请稍后重试。",503) from exc


def send_workflow_notification(user_id, message: str) -> bool:
    token=os.getenv("BOT_TOKEN","").strip()
    if type(user_id) is not int or not 0 < user_id <= 2**63-1 or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",token):
        return False
    conn=HTTPSConnection("api.telegram.org",timeout=5)
    try:
        conn.request("POST","/bot"+token+"/sendMessage",
                     body=json.dumps({"chat_id":user_id,"text":message[:900],"link_preview_options":{"is_disabled":True}},ensure_ascii=False).encode("utf-8"),
                     headers={"Content-Type":"application/json"})
        response=conn.getresponse()
        return response.status==200 and json.loads(response.read(100_001)).get("ok") is True
    except Exception as exc:
        log.warning("Workflow notification unavailable (%s)",type(exc).__name__)
        return False
    finally:
        conn.close()


def configured_review_admin() -> int | None:
    raw = os.getenv("ADMIN_USER_ID", "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) > 2**63 - 1:
        return None
    return int(raw)


class Catalog:
    def __init__(self, demo: bool = False):
        self.demo = demo
        self.lock = threading.Lock()
        self.cache = None
        self.external_cache = {}
        self.external_inflight = {}
        self.external_failures = {}
        self.provider_cooldown_until = 0.0
        self.search_limit = RateLimit(4, 60)
        self.global_limit = RateLimit(40, 3600)
        self.external_enabled = not demo and os.getenv("MINIAPP_EXTERNAL_SEARCH", "0") == "1"
        self.types = TypeIndex(self.external_enabled)
        self.resource_writes = not demo and os.getenv("MINIAPP_RESOURCE_WRITE","0")=="1"
        self.direct_approval = self.resource_writes and os.getenv("MINIAPP_DIRECT_APPROVAL","0")=="1"
        self.workflow_notify = self.resource_writes and os.getenv("MINIAPP_RESOURCE_NOTIFY","0")=="1"
        stats_path = Path(os.getenv("MINIAPP_STATS_PATH") or
                          str(Path.home() / ".sousou-miniapp" / "trends.sqlite3"))
        self.hot = HotSearch(stats_path, not demo and os.getenv("MINIAPP_HOT_SEARCH", "0") == "1")
        self.clicks = MiniClicks(stats_path, not demo and os.getenv("MINIAPP_CLICK_STATS", "0") == "1")
        self.ops = ops.OperationsMetrics(stats_path, not demo and os.getenv("MINIAPP_OPS_STATS", "0") == "1")

    def read(self) -> tuple[list[dict], set[str]]:
        if self.demo:
            return merge_catalog([
                {"name": "搜搜官方频道", "link": "https://t.me/sou261315", "description": "官方公告及资源推荐入口", "category": "官方频道", "status": "approved"},
                {"name": "搜搜交流群", "link": "https://t.me/sou26131", "description": "交流建议与提交资源", "category": "交流群", "status": "approved"}
            ], [])
        # A DB failure never falls back to stale JSON (could resurrect disabled links).
        with self.lock:
            now = time.monotonic()
            if self.cache and self.cache[0] > now:
                return self.cache[1]
            import psycopg
            from psycopg.rows import dict_row
            with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                                 sslmode=os.getenv("DB_SSLMODE", "require"), row_factory=dict_row) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '5s'")
                rows = conn.execute("""
                    SELECT r.name, r.link, r.description, r.status, r.directory_id,
                           COALESCE(c.name, '未分类') AS category,
                           COALESCE(c.is_active, FALSE) AS active
                      FROM resources r LEFT JOIN categories c ON c.id = r.category_id
                     ORDER BY r.id
                """).fetchall()
            legacy = []
            if os.getenv("MINIAPP_INCLUDE_LEGACY", "0") == "1":
                document = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))
                legacy = document.get("groups", document.get("组", []))
                if not isinstance(legacy, list):
                    raise ValueError("invalid legacy catalog")
            merged = merge_catalog(rows, legacy)
            self.cache = (now + 5, merged)
            return merged

    def trends(self, items: list[dict]) -> dict:
        if self.demo:
            return {"hot": [], "ranking": [], "demo": True,
                    "hot_notice": "演示模式不记录搜索热度。",
                    "ranking_notice": "连接正式目录后显示真实 Bot 点击榜。",
                    "mini_ranking": [], "mini_notice": "演示模式不记录点击。"}
        hot, ranking = [], []
        hot_notice = "热门词统计尚未启用。" if not self.hot.enabled else ""
        ranking_notice = ""
        try:
            hot = self.hot.top(items)
        except Exception as exc:
            log.warning("Hot search read unavailable (%s)", type(exc).__name__)
            hot_notice = "热搜统计暂时不可用。"
        try:
            import psycopg
            from psycopg.rows import dict_row
            with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                                 sslmode=os.getenv("DB_SSLMODE", "require"), row_factory=dict_row) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '5s'")
                rows = conn.execute("""
                    SELECT r.name, r.link, SUM(d.clicks)::bigint AS clicks
                    FROM resources r
                    JOIN categories c ON c.id=r.category_id AND c.is_active
                    JOIN resource_click_daily d ON d.directory_id=r.directory_id::text
                      AND d.name=r.name AND d.category=c.name
                    WHERE r.status='approved'
                      AND d.click_date BETWEEN CURRENT_DATE - 6 AND CURRENT_DATE
                    GROUP BY r.name, r.link, r.directory_id
                    HAVING SUM(d.clicks) > 0
                """).fetchall()
            ranking = rank_resources(items, rows)
        except Exception as exc:
            log.warning("Ranking read unavailable (%s)", type(exc).__name__)
            ranking_notice = "Bot 点击统计暂时不可用。"
        mini_ranking, mini_notice = [], "" if self.clicks.enabled else "Mini App 点击统计尚未启用。"
        try:
            mini_ranking = self.clicks.top(items)
        except Exception as exc:
            log.warning("Mini App ranking read unavailable (%s)", type(exc).__name__)
            mini_notice = "Mini App 点击统计暂时不可用。"
        return {"hot": hot, "ranking": ranking, "demo": False,
                "hot_notice": hot_notice, "ranking_notice": ranking_notice,
                "mini_ranking": mini_ranking, "mini_notice": mini_notice}

    def overview(self, days: int, admin_id: int, admin_only: bool) -> dict:
        ops.validate_days(days)
        database=None
        visible=None
        try:
            database=ops.database_overview(days)
        except Exception as exc:
            log.warning("Operations database overview unavailable (%s)",type(exc).__name__)
        try:
            items,blocked=self.read()
            items,_=self.types.classify(items,"all",blocked,admin_id)
            counts=Counter(item["category"] for item in items)
            visible={"total":len(items),"categories":[{"name":name,"count":count}
                for name,count in sorted(counts.items(),key=lambda pair:(-pair[1],pair[0]))]}
        except Exception as exc:
            log.warning("Operations catalog overview unavailable (%s)",type(exc).__name__)
        return {"days":days,"database":database,"visible":visible,
                "miniapp":self.ops.snapshot(days),
                "mini_clicks":ops.mini_click_snapshot(self.clicks.path,self.clicks.enabled,days),
                "settings":{"admin_only":admin_only,"external_search":self.external_enabled,
                    "hot_search":self.hot.enabled,"click_stats":self.clicks.enabled,
                    "ops_stats":self.ops.enabled,"resource_write":self.resource_writes,
                    "direct_approval":self.direct_approval,"workflow_notify":self.workflow_notify}}

    def external(self, query: str, user_id: int, blocked: set[str]) -> tuple[list[dict], str]:
        if not self.external_enabled:
            return [], "外部搜索未启用。"
        key = normalize_search(query)
        if not key or (looks_like_link(query) and not requested_username(query)) or (not requested_username(query) and not valid_external_keyword(query)):
            return [], "请输入有效关键词或公开 Telegram 链接。"

        target = requested_username(query)
        if target:
            if "https://t.me/"+target in blocked:
                return [], "该资源暂无可展示结果。"
            key = "@" + target
        now = time.monotonic()
        with self.lock:
            cached_record = self.external_cache.get(key)
            cached = cached_record if cached_record and cached_record[0]>now else None
            if cached is None:
                if self.external_failures.get(key,0)>now:
                    return [], "外部搜索暂时不可用，请稍后重试。"
                if not target and self.provider_cooldown_until>now:
                    return [], "外部搜索服务暂时限流，请稍后重试。"
                pending = self.external_inflight.get(key)
                leader = pending is None
                if leader:
                    pending = threading.Event()
                    self.external_inflight[key] = pending
        if cached is not None:
            self.ops.record(cache_hits=1)
            return render_external(cached[1],blocked,query,cached[2],cached[3])
        if not leader:
            if pending.wait(21):
                with self.lock:
                    cached=self.external_cache.get(key)
                    if cached and cached[0]<=time.monotonic():
                        cached=None
                if cached:
                    self.ops.record(cache_hits=1)
                    return render_external(cached[1],blocked,query,cached[2],cached[3])
            return [], "相同关键词正在处理或暂时不可用，请稍后重试。"
        provider_attempted=False
        provider_failed=False
        try:
            if not self.search_limit.allow(user_id) or not self.global_limit.allow("all"):
                return [], "外部搜索达到频率限制，请稍后重试。"
            # Direct exact lookups use the Telegram Bot API before Tavily.
            raw, verified_type, aliases = telegram_public_chat(target) if target else ([], "", set())
            if target and verified_type:
                self.types.remember(target, verified_type, aliases)
            if not raw:
                with self.lock:
                    if self.provider_cooldown_until > time.monotonic():
                        return [], "外部搜索服务暂时限流，请稍后重试。"
                secret = os.getenv("TAVILY_API_KEY", "").strip()
                if not secret:
                    secret = (ROOT / "search_backup_key.txt").read_text(encoding="utf-8").strip()
                if not secret.startswith("tvly-"):
                    raise ValueError("missing Tavily key")
                provider_query = "@" + target + " Telegram" if target else " ".join(unicodedata.normalize("NFKC",query).split())
                request = Request("https://api.tavily.com/search", method="POST",
                                  headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"},
                                  data=json.dumps({"query": provider_query, "include_domains": ["t.me", "telegram.me"],
                                                   "search_depth": "basic", "max_results": 20,
                                                   "include_answer": False}).encode())
                provider_attempted=True
                with urlopen(request, timeout=12 if target else 15) as response:
                    data = json.loads(response.read(2_000_001))
                raw = data.get("results")
                if not isinstance(raw, list):
                    raise ValueError("invalid provider response")
            raw=project_provider_rows(raw)
            # Successful keyword search: 10 min; empty candidate or no
            # relevant match: 90 sec; precise identity: 5 min.
            matched=external_items(raw,set(),query)
            ttl=300 if target and matched else 600 if matched else 90
            with self.lock:
                if len(self.external_cache) >= 256:
                    self.external_cache = {k: v for k, v in self.external_cache.items() if v[0] > now}
                    if len(self.external_cache) >= 256:
                        self.external_cache.pop(next(iter(self.external_cache)))
                self.external_cache[key] = (time.monotonic() + ttl, raw, verified_type, aliases)
                self.external_failures.pop(key,None)
            return render_external(raw, blocked, query, verified_type, aliases)
        except Exception as exc:
            provider_failed=provider_attempted
            log.warning("External search failed (%s)", type(exc).__name__)
            with self.lock:
                at=time.monotonic()
                self.external_failures={k:v for k,v in self.external_failures.items() if v>at}
                if len(self.external_failures)>=256:
                    self.external_failures.pop(next(iter(self.external_failures)))
                self.external_failures[key]=at+30
                if isinstance(exc,HTTPError) and exc.code==429:
                    self.provider_cooldown_until=max(self.provider_cooldown_until,at+60)
            return [], "外部搜索暂时不可用，请稍后重试。"
        finally:
            with self.lock:
                self.external_inflight.pop(key, None)
                pending.set()
            if provider_attempted:
                self.ops.record(provider_requests=1,provider_errors=int(provider_failed))


def configured_admin_only(demo: bool = False) -> int | None:
    """Fail closed on an invalid explicit temporary-test access policy."""
    if demo:
        return None
    flag = os.getenv("MINIAPP_ADMIN_ONLY", "0").strip()
    if flag not in {"0", "1"}:
        raise ValueError("MINIAPP_ADMIN_ONLY must be 0 or 1")
    if flag == "0":
        return None
    raw = os.getenv("ADMIN_USER_ID", "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) > 2**63 - 1:
        raise ValueError("administrator identity missing or invalid")
    return int(raw)


def configured_release_access(demo: bool = False) -> tuple[str, int | None, frozenset[int] | None]:
    """Explicit release policy: no legacy flag alone can enable public access."""
    if demo:
        return "demo", None, None
    mode = os.getenv("MINIAPP_ACCESS_MODE", "admin").strip()
    legacy = os.getenv("MINIAPP_ADMIN_ONLY", "0").strip()
    public = os.getenv("MINIAPP_PUBLIC_RELEASE", "0").strip()
    admin = configured_review_admin()
    if admin is None:
        raise ValueError("administrator identity missing or invalid")
    if mode not in {"admin", "beta", "public"} or legacy not in {"0", "1"} or public not in {"0", "1"}:
        raise ValueError("invalid Mini App access configuration")
    raw = os.getenv("MINIAPP_BETA_USER_IDS", "").strip()
    if mode == "admin":
        if public == "1":
            raise ValueError("public release confirmation conflicts with admin mode")
        return mode, admin, None
    if legacy == "1":
        raise ValueError("release mode conflicts with MINIAPP_ADMIN_ONLY=1")
    if mode == "public":
        if public != "1" or raw:
            raise ValueError("public mode requires explicit confirmation and no beta allowlist")
        return mode, admin, None
    if public != "0":
        raise ValueError("public release confirmation conflicts with beta mode")
    parts = [part.strip() for part in raw.split(",")]
    if not 1 <= len(parts) <= MAX_BETA_USERS or any(
        not re.fullmatch(r"[1-9][0-9]{0,18}", part) or int(part) > 2**63 - 1 for part in parts
    ):
        raise ValueError("beta allowlist must contain 1–20 valid numeric Telegram user IDs")
    ids = frozenset(map(int, parts))
    if len(ids) != len(parts) or admin in ids:
        raise ValueError("beta allowlist must contain distinct non-admin user IDs")
    return mode, admin, ids


def release_readiness(server) -> dict:
    """Admin-only diagnostic: no provider calls, mutations or credentials."""
    catalog = server.catalog
    rows = []
    def add(key, status, detail):
        rows.append({"key":key,"status":status,"detail":detail})
    mode = server.access_mode
    add("access", "ok" if mode in {"admin","beta"} else "warning",
        {"admin":"仅超级管理员可访问数据 API。","beta":"仅管理员和明确许可的内测账号可访问数据 API。",
         "public":"所有通过 Telegram 签名验证的账号均可访问普通数据 API。"}[mode])
    try:
        ops.database_overview(7)
        add("database","ok","PostgreSQL 运营汇总只读查询成功。")
    except Exception as exc:
        log.warning("Release database check unavailable (%s)",type(exc).__name__)
        add("database","unavailable","PostgreSQL 运营汇总查询失败，请检查服务日志。")
    if catalog.resource_writes:
        try:
            result = workflow.schema_preflight()
            good = result["schema_ok"] and result["write_privileges_ok"]
            add("resource_write","ok" if good else "unavailable",
                "资源表及写入权限预检通过（未写入数据）。" if good else "资源表或写入权限预检未通过。")
        except Exception as exc:
            log.warning("Release resource check unavailable (%s)",type(exc).__name__)
            add("resource_write","unavailable","资源权限预检失败。")
    else:
        add("resource_write","warning","在线资源提交与举报写入已关闭。")
    if catalog.direct_approval:
        add("approval","warning","直接批准已启用；需核实 Bot 目录同步后再开放。")
    else:
        add("approval","ok","直接批准关闭，保留现有 Bot 审核流程。")
    try:
        stats = catalog.ops.snapshot(7)["state"]
    except Exception as exc:
        log.warning("Release statistics check unavailable (%s)",type(exc).__name__)
        stats = "unavailable"
    add("statistics", {"ok":"ok","unavailable":"unavailable"}.get(stats,"warning"),
        {"ok":"运营统计库可以读取。","disabled":"运营访问统计未启用。",
         "not_started":"尚无统计记录；请先进行有效访问。",
         "unavailable":"运营统计暂不可用。"}.get(stats,"运营统计状态未知。"))
    add("legacy","warning" if os.getenv("MINIAPP_INCLUDE_LEGACY","0") == "1" else "ok",
        "旧目录回退已启用，需核实目录一致性。" if os.getenv("MINIAPP_INCLUDE_LEGACY","0") == "1" else "旧目录回退未启用。")
    add("https","manual","从手机核验当前 HTTPS 地址、Telegram 菜单和隧道稳定性；临时隧道不作为正式上线地址。")
    add("acceptance","manual","检查真实内测账号、非白名单拒绝、订单隔离、提交与举报、备份及回滚。")
    return {"version":VERSION,"access_mode":mode,"checks":rows,
            "blocking":sum(row["status"]=="unavailable" for row in rows),
            "manual_required":True}


class AppServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, token: str, catalog: Catalog, admin_only_id: int | None = None, *, beta_user_ids: frozenset[int] | None = None):
        super().__init__(addr, Handler)
        self.token, self.catalog = token, catalog
        self.admin_only_id = admin_only_id
        self.beta_user_ids = beta_user_ids
        self.review_admin_id = admin_only_id if admin_only_id is not None else configured_review_admin()
        self.rate = RateLimit(45, 60)
        self.suggestion_rate = RateLimit(15, 60)
        self.api_global = RateLimit(600, 60)
        self.mutation_rate = RateLimit(6, 60)
        self.mutation_global = RateLimit(60, 60)
        self.slots = threading.BoundedSemaphore(16)
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)

    @property
    def access_mode(self):
        if self.catalog.demo:
            return "demo"
        if self.admin_only_id is not None:
            return "admin"
        return "beta" if self.beta_user_ids is not None else "public"

    def allows_user(self, user_id: int):
        if self.admin_only_id is not None:
            return user_id == self.admin_only_id
        if self.beta_user_ids is not None:
            return user_id == self.review_admin_id or user_id in self.beta_user_ids
        return True

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            try:
                request.settimeout(0.1)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        # Avoid dumping request, peer address or potentially sensitive tracebacks.
        log.warning("Connection handler failed")

    def server_close(self):
        self.catalog.types.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "SOUSOU"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *_):
        # No URL, query string, initData, token or user information in request logs.
        pass

    def send_bytes(self, status: int, data: bytes, content_type: str, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self' https://web.telegram.org https://*.telegram.org")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status: int, data: dict):
        self.send_bytes(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_POST(self):
        try:
            path=self.path
            admin_paths={"/api/admin/review","/api/admin/reports/resolve"}
            write_paths={"/api/resources/submit","/api/resources/report"}|admin_paths
            if path not in write_paths|{"/api/click"}:
                self.send_json(404,{"error":"页面不存在"})
                return
            catalog=self.server.catalog
            user={"id":0} if catalog.demo else verify_init_data(
                self.headers.get("X-Telegram-Init-Data",""),self.server.token)
            if not self.server.allows_user(user["id"]):
                self.send_json(403,{"error":"小程序目前仅向管理员开放测试" if self.server.access_mode=="admin" else "小程序仅向已授权内测账号开放"})
                return
            if path in admin_paths and (catalog.demo or self.server.review_admin_id is None or user["id"]!=self.server.review_admin_id):
                self.send_json(403,{"error":"仅超级管理员可以执行审核操作"})
                return
            if path in write_paths and (catalog.demo or not catalog.resource_writes):
                self.send_json(403,{"error":"资源写入尚未启用"})
                return
            if not self.server.rate.allow(user["id"]) or not self.server.api_global.allow("all") or (path in write_paths and (not self.server.mutation_rate.allow(user["id"]) or not self.server.mutation_global.allow("all"))):
                self.send_json(429,{"error":"操作过于频繁，请稍后重试"})
                return
            if self.headers.get_content_type()!="application/json" or self.headers.get("Transfer-Encoding"):
                raise ValueError("invalid body")
            length=int(self.headers.get("Content-Length","0"))
            if not 1 <= length <= (150 if path=="/api/click" else 8192):
                raise ValueError("invalid body length")
            def unique(pairs):
                value=dict(pairs)
                if len(value)!=len(pairs):
                    raise ValueError("duplicate keys")
                return value
            data=json.loads(self.rfile.read(length),object_pairs_hook=unique)
            with self.server.slots:
                if path=="/api/click":
                    if not isinstance(data,dict) or set(data)!={"id"} or not isinstance(data.get("id"),str) or not USER_RE.fullmatch(data["id"]):
                        raise ValueError("invalid resource")
                    if catalog.demo or not catalog.clicks.enabled:
                        self.send_json(200,{"recorded":False})
                        return
                    items,blocked=catalog.read()
                    items,_=catalog.types.classify(items,"all",blocked,user["id"])
                    self.send_json(200,{"recorded":catalog.clicks.record(data["id"].lower(),items,user["id"])})
                    return
                if path=="/api/resources/submit":
                    result=workflow.submit(data,user["id"],telegram_link,legacy_links_for_write())
                elif path=="/api/resources/report":
                    result=workflow.create_report(data,user["id"],telegram_link)
                elif path=="/api/admin/review":
                    decision=data.get("decision") if isinstance(data,dict) else None
                    legacy=legacy_links_for_write() if decision=="approved" and catalog.direct_approval else set()
                    result=workflow.review(data,user["id"],telegram_link,legacy,catalog.direct_approval,telegram_public_chat)
                    with catalog.lock:
                        catalog.cache=None
                else:
                    result=workflow.resolve_report(data,user["id"])
                if path in admin_paths:
                    recipient=result.pop("_notify_user",None)
                    note=result.pop("_note","")
                    result["notification"]="disabled"
                    if catalog.workflow_notify and result["status"]!="in_review":
                        message=("搜搜资源审核" if path=="/api/admin/review" else "搜搜举报处理")+" #"+result["id"]+"："
                        label={"approved":"已通过","rejected":"已拒绝","in_review":"处理中","resolved":"已处理","dismissed":"已驳回"}.get(result["status"],"状态已更新")
                        result["notification"]="sent" if send_workflow_notification(recipient,message+label+"\n说明："+note) else "unavailable"
                self.send_json(200,result)
        except Unauthorized as exc:
            self.send_json(401,{"error":str(exc)})
        except workflow.WorkflowError as exc:
            self.send_json(exc.status,{"error":str(exc)})
        except (ValueError,TypeError):
            self.send_json(400,{"error":"请求参数不正确"})
        except (BrokenPipeError,ConnectionResetError):
            pass
        except Exception as exc:
            log.warning("Workflow request failed (%s)",type(exc).__name__)
            self.send_json(503,{"error":"服务暂时不可用；请刷新记录核实结果后再重试。"})

    def do_GET(self):
        try:
            path = urlsplit(self.path).path
            static = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "application/javascript"), "/style.css": ("style.css", "text/css")}
            if path in static:
                filename, mime = static[path]
                self.send_bytes(200, (STATIC / filename).read_bytes(), mime + "; charset=utf-8")
                return
            if path == "/health":
                self.send_json(200, {"status": "ok", "demo": self.server.catalog.demo, "admin_only": self.server.admin_only_id is not None, "version": VERSION, "access_mode":self.server.access_mode,
                    "resource_write":self.server.catalog.resource_writes,"direct_approval":self.server.catalog.direct_approval,
                    "ops_stats":self.server.catalog.ops.enabled})
                return
            if path not in {"/api/catalog", "/api/search", "/api/suggestions", "/api/saved", "/api/trends", "/api/commerce", "/api/orders", "/api/order", "/api/admin/orders", "/api/admin/overview", "/api/admin/readiness", "/api/admin/inventory", "/api/admin/beta", "/api/admin/review", "/api/resources/options", "/api/resources/mine", "/api/admin/reports", "/api/admin/audit"}:
                self.send_json(404, {"error": "页面不存在"})
                return
            catalog = self.server.catalog
            user = {"id": 0, "name": "预览访客", "username": ""} if catalog.demo else verify_init_data(
                self.headers.get("X-Telegram-Init-Data", ""), self.server.token)
            if not self.server.allows_user(user["id"]):
                self.send_json(403, {"error": "小程序目前仅向管理员开放测试" if self.server.access_mode=="admin" else "小程序仅向已授权内测账号开放"})
                return
            rate=self.server.suggestion_rate if path=="/api/suggestions" else self.server.rate
            if not rate.allow(user["id"]) or not self.server.api_global.allow("all"):
                self.send_json(429, {"error": "操作过于频繁，请稍后重试"})
                return
            can_review = not catalog.demo and self.server.review_admin_id is not None and user["id"] == self.server.review_admin_id
            if path in {"/api/admin/review","/api/admin/reports","/api/admin/audit","/api/admin/orders","/api/admin/overview","/api/admin/readiness","/api/admin/inventory","/api/admin/beta"} and not can_review:
                self.send_json(403, {"error":"仅超级管理员可访问管理数据"})
                return
            with self.server.slots:
                if path=="/api/admin/inventory":
                    pairs=parse_qsl(urlsplit(self.path).query,max_num_fields=3,keep_blank_values=True)
                    params=dict(pairs)
                    if len(pairs)!=len(params) or set(params)-{"page","status","q"}:
                        raise ValueError("unexpected inventory parameters")
                    page=int(params.get("page","1"))
                    status=params.get("status","all")
                    query=params.get("q","").strip()
                    self.send_json(200,workflow.inventory_view(page,status,query,telegram_link))
                    return
                if path=="/api/admin/beta":
                    if urlsplit(self.path).query:
                        raise ValueError("unexpected beta parameters")
                    ids=self.server.beta_user_ids or frozenset()
                    summary=catalog.ops.beta_activity(ids,self.server.token)
                    self.send_json(200,{"access_mode":self.server.access_mode,"allowed_testers":len(ids),"max_testers":MAX_BETA_USERS,"activity":summary})
                    return
                if path=="/api/suggestions":
                    pairs=parse_qsl(urlsplit(self.path).query,max_num_fields=1,keep_blank_values=True)
                    if len(pairs)!=1 or pairs[0][0]!="q" or len(pairs[0][1])>80:
                        raise ValueError("invalid suggestion")
                    query=pairs[0][1]
                    items,blocked=catalog.read()
                    items,_=catalog.types.classify(items,"all",blocked,user["id"],probe=False)
                    self.send_json(200,{"items":catalog_suggestions(items,blocked,query)})
                    return
                if path=="/api/admin/readiness":
                    if urlsplit(self.path).query:
                        raise ValueError("unexpected parameters")
                    self.send_json(200,release_readiness(self.server))
                    return
                if path=="/api/admin/overview":
                    pairs=parse_qsl(urlsplit(self.path).query,max_num_fields=1,keep_blank_values=True)
                    if pairs and (pairs[0][0]!="days" or pairs[0][1] not in {"7","30"}):
                        raise ValueError("invalid overview window")
                    days=int(pairs[0][1]) if pairs else 7
                    result = catalog.overview(days,user["id"],self.server.admin_only_id is not None)
                    if "settings" in result:
                        result["settings"]["access_mode"] = self.server.access_mode
                    self.send_json(200,result)
                    return
                if path=="/api/resources/options":
                    if urlsplit(self.path).query:
                        raise ValueError("unexpected parameters")
                    self.send_json(200,{"categories":[] if catalog.demo else workflow.resource_options(),
                        "write_enabled":catalog.resource_writes,"demo":catalog.demo})
                    return
                if path in {"/api/admin/review","/api/admin/reports","/api/admin/audit","/api/resources/mine"}:
                    params=dict(parse_qsl(urlsplit(self.path).query,max_num_fields=2))
                    if set(params)-{"page"}:
                        raise ValueError("unexpected review parameter")
                    page=int(params.get("page","1"))
                    if not 1<=page<=1000:
                        raise ValueError("invalid page")
                    if path=="/api/admin/review":
                        result=pending_review_view(page)
                    elif path=="/api/admin/reports":
                        result=workflow.reports_view(page)
                    elif path=="/api/admin/audit":
                        result=workflow.audit_view(page)
                    elif catalog.demo:
                        result={"items":[],"page":page,"has_more":False}
                    else:
                        result=workflow.owner_view(user["id"],page)
                    self.send_json(200,result)
                    return
                if path in {"/api/commerce", "/api/orders", "/api/order", "/api/admin/orders"}:
                    pairs = parse_qsl(urlsplit(self.path).query, max_num_fields=3, keep_blank_values=True)
                    params = dict(pairs)
                    allowed = {"page", "status"} if path in {"/api/orders", "/api/admin/orders"} else {"order_id"} if path == "/api/order" else set()
                    if len(pairs) != len(params) or set(params) - allowed:
                        raise ValueError("unexpected commerce parameter")
                    if path == "/api/order":
                        raw_id = params.get("order_id", "")
                        if not re.fullmatch(r"[0-9]{1,19}", raw_id):
                            raise ValueError("invalid order id")
                        order_id = int(raw_id)
                        if not 1 <= order_id <= 9223372036854775807:
                            raise ValueError("invalid order id")
                        item = None if catalog.demo else database_order_detail(user["id"], order_id)
                        if item is None:
                            self.send_json(404, {"error":"没有找到属于你的这笔真实订单。"})
                        else:
                            self.send_json(200, {"item":item, "demo":False})
                        return
                    page = int(params.get("page", "1")) if path != "/api/commerce" else None
                    status = params.get("status", "all")
                    if status not in ("all", *ORDER_STATUSES) or (page is not None and not 1 <= page <= 1000):
                        raise ValueError("invalid order filter")
                    if catalog.demo:
                        result = {"plans": [], "merchant": None, "bot_link": "", "demo": True} if page is None else {
                            "items": [], "page": page, "status":status, "has_more": False, "demo": True}
                    elif path == "/api/admin/orders":
                        result = database_admin_orders(page, status)
                    elif status != "all":
                        result = database_view(user["id"], page, status)
                    else:
                        result = database_view(user["id"], page)
                    self.send_json(200, result)
                    return
                items, blocked = catalog.read()
                items, _ = catalog.types.classify(items,"all",blocked,user["id"])
                if path == "/api/catalog":
                    catalog.ops.record_open(user["id"],self.server.token)
                    visible = items
                    counts = Counter(item["category"] for item in visible)
                    self.send_json(200, {"demo": catalog.demo, "user": user, "total": len(visible),
                        "categories": [{"name": name, "count": count} for name, count in sorted(counts.items(),key=lambda pair:(-pair[1],pair[0]))],
                        "items": visible[:10], "recommendations":recommendations(visible),
                        "external_enabled": catalog.external_enabled, "can_review":can_review, "access_mode":self.server.access_mode,
                        "resource_writes":catalog.resource_writes,"direct_approval":can_review and catalog.direct_approval,"workflow_notify":can_review and catalog.workflow_notify,
                        "bot_link": "" if catalog.demo else configured_bot_link()})
                    return
                if path == "/api/trends":
                    self.send_json(200, catalog.trends(items))
                    return
                pairs=parse_qsl(urlsplit(self.path).query,max_num_fields=8,keep_blank_values=True)
                params=dict(pairs)
                allowed={"ids"} if path=="/api/saved" else {"q","category","page","scope","kind","language"}
                if len(pairs)!=len(params) or set(params)-allowed:
                    raise ValueError("unexpected search parameter")
                if path == "/api/saved":
                    ids = params.get("ids", "").split(",")
                    if len(ids) > 150 or any(len(i) > 32 for i in ids):
                        raise ValueError("invalid saved ids")
                    requested = set(ids)
                    self.send_json(200, {"items": [item for item in items if item["id"] in requested]})
                    return
                query = params.get("q", "").strip()
                category = params.get("category", "").strip()
                page = int(params.get("page", "1"))
                scope = params.get("scope", "auto")
                kind = params.get("kind","all")
                language=params.get("language","all")
                if language not in {"all","han"} or kind not in {"all","channel","supergroup","unknown"} or scope not in {"auto", "catalog", "external","combined"} or len(query) > 200 or len(category) > 60 or not 1 <= page <= 1000:
                    raise ValueError("invalid search")
                if query and page == 1 and not catalog.demo:
                    catalog.hot.record(query, items, user["id"])
                results, notice, resolved, catalog_total = search_scope(
                    catalog, items, blocked, query, category, scope, user["id"],language=language)
                if language=="han":
                    results=[item for item in results if has_han_text(item)]
                results, unknown = catalog.types.classify(results,kind,blocked,user["id"],{item["link"] for item in items},probe=page==1)
                visible_catalog=sum(item["source"]=="catalog" for item in results)
                visible_external=sum(item["source"]=="external" for item in results)
                type_note = ""
                if kind in {"channel","supergroup"} and unknown:
                    type_note = f"另有 {unknown} 条类型待确认；未确认的资源不会归入群组或频道。"
                start = (page - 1) * PAGE_SIZE
                if query and page==1 and not catalog.demo:
                    catalog.ops.record(search_requests=1,zero_results=int(not results))
                self.send_json(200, {"items": results[start:start + PAGE_SIZE], "page": page,
                    "total": len(results), "has_more": start + PAGE_SIZE < len(results), "notice": notice,
                    "scope": scope, "resolved_source": resolved, "catalog_total": catalog_total,
                    "kind":kind,"language":language,"visible_catalog":visible_catalog,"visible_external":visible_external,
                    "page_count":(len(results)+PAGE_SIZE-1)//PAGE_SIZE,"unknown_total":unknown,"type_notice":type_note,
                    "suggestions":catalog_suggestions(items,blocked,query) if page==1 and not results and kind=="all" and language=="all" and not category else []})
        except Unauthorized as exc:
            self.send_json(401, {"error": str(exc)})
        except (ValueError, TypeError):
            self.send_json(400, {"error": "请求参数不正确"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            log.warning("Request failed (%s)", type(exc).__name__)
            self.send_json(503, {"error": "服务暂时不可用，请稍后重试"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="loopback-only preview; no production data")
    parser.add_argument("--port", type=int, default=int(os.getenv("MINIAPP_PORT", "8765")))
    args = parser.parse_args()
    if not args.demo:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not args.demo and (not token or not os.getenv("DATABASE_URL", "").strip()):
        parser.error("production requires BOT_TOKEN and DATABASE_URL; do not paste secrets into chat")
    try:
        mode, admin_id, beta_ids = configured_release_access(args.demo)
    except ValueError as exc:
        parser.error(str(exc))
    logging.basicConfig(level=logging.INFO)
    catalog=Catalog(args.demo)
    if catalog.resource_writes:
        try:
            preflight=workflow.schema_preflight()
            if not preflight["schema_ok"] or not preflight["write_privileges_ok"]:
                raise ValueError("resource schema or privileges unavailable")
        except Exception as exc:
            log.warning("Resource writes disabled by startup preflight (%s)",type(exc).__name__)
            catalog.resource_writes=False
            catalog.direct_approval=False
            catalog.workflow_notify=False
    server = AppServer(("127.0.0.1", args.port), token, catalog, admin_id if mode == "admin" else None, beta_user_ids=beta_ids)
    server.review_admin_id = admin_id
    log.info("Mini App listening at http://127.0.0.1:%d (demo=%s)", args.port, args.demo)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
