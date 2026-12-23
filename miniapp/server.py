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
from collections import Counter, defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request, urlopen

if __package__:
    from .commerce import database_view
else:
    from commerce import database_view

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent
USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
RESERVED = {"joinchat", "share", "addstickers", "addemoji", "setlanguage", "proxy",
            "socks", "login", "confirmphone", "iv", "c", "s", "boost", "invoice",
            "giftcode", "contact", "addlist", "m", "nft"}
PAGE_SIZE = 10
AUTH_MAX_AGE = 3600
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
        if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0:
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
            "source": source}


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


def search_catalog(items: list[dict], query: str, category: str = "") -> list[dict]:
    query = query.strip().casefold()
    tokens = query.split()
    matches = []
    for item in items:
        if category and item["category"] != category:
            continue
        title, desc, cat, link = (item[key].casefold() for key in ("name", "description", "category", "link"))
        if tokens and not all(token in f"{title} {desc} {cat} {link}" for token in tokens):
            continue
        score = 0 if not query else 100 * (query == title) + 30 * title.startswith(query) + 15 * (query in title) + 5 * (query in link) + 3 * (query in cat)
        matches.append((score, item))
    return [item for _, item in sorted(matches, key=lambda entry: (-entry[0], entry[1]["name"].casefold()))]


def external_items(raw: list, blocked: set[str]) -> list[dict]:
    results = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        item = as_item({**row, "category": "外部搜索"}, "external")
        if item and item["link"] not in blocked:
            results.setdefault(item["link"], item)
    return list(results.values())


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


class Catalog:
    def __init__(self, demo: bool = False):
        self.demo = demo
        self.lock = threading.Lock()
        self.cache = None
        self.external_cache = {}
        self.search_limit = RateLimit(4, 60)
        self.global_limit = RateLimit(40, 3600)
        self.external_enabled = not demo and os.getenv("MINIAPP_EXTERNAL_SEARCH", "0") == "1"
        stats_path = Path(os.getenv("MINIAPP_STATS_PATH") or
                          str(Path.home() / ".sousou-miniapp" / "trends.sqlite3"))
        self.hot = HotSearch(stats_path, not demo and os.getenv("MINIAPP_HOT_SEARCH", "0") == "1")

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
                    "ranking_notice": "连接正式目录后显示真实 Bot 点击榜。"}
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
        return {"hot": hot, "ranking": ranking, "demo": False,
                "hot_notice": hot_notice, "ranking_notice": ranking_notice}

    def external(self, query: str, user_id: int, blocked: set[str]) -> tuple[list[dict], str]:
        if not self.external_enabled:
            return [], "目录暂无匹配；外部搜索未启用。"
        key = query.casefold()
        now = time.monotonic()
        with self.lock:
            cached = self.external_cache.get(key)
            if cached and cached[0] > now:
                return external_items(cached[1], blocked), ""
        if not self.search_limit.allow(user_id) or not self.global_limit.allow("all"):
            return [], "外部搜索达到频率限制，请稍后重试。"
        try:
            secret = os.getenv("TAVILY_API_KEY", "").strip()
            if not secret:
                secret = (ROOT / "search_backup_key.txt").read_text(encoding="utf-8").strip()
            if not secret.startswith("tvly-"):
                raise ValueError("missing Tavily key")
            request = Request("https://api.tavily.com/search", method="POST",
                              headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"},
                              data=json.dumps({"query": query, "include_domains": ["t.me", "telegram.me"],
                                               "search_depth": "basic", "max_results": 20,
                                               "include_answer": False}).encode())
            with urlopen(request, timeout=15) as response:
                data = json.loads(response.read(2_000_001))
            raw = data.get("results")
            if not isinstance(raw, list):
                raise ValueError("invalid provider response")
            with self.lock:
                if len(self.external_cache) >= 256:
                    self.external_cache = {k: v for k, v in self.external_cache.items() if v[0] > now}
                    if len(self.external_cache) >= 256:
                        self.external_cache.pop(next(iter(self.external_cache)))
                self.external_cache[key] = (now + 300, raw)
            return external_items(raw, blocked), ""
        except Exception as exc:
            log.warning("External search failed (%s)", type(exc).__name__)
            return [], "外部搜索暂时不可用，请稍后重试。"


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


class AppServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, token: str, catalog: Catalog, admin_only_id: int | None = None):
        super().__init__(addr, Handler)
        self.token, self.catalog = token, catalog
        self.admin_only_id = admin_only_id
        self.rate = RateLimit(45, 60)
        self.slots = threading.BoundedSemaphore(16)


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

    def do_GET(self):
        try:
            path = urlsplit(self.path).path
            static = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "application/javascript"), "/style.css": ("style.css", "text/css")}
            if path in static:
                filename, mime = static[path]
                self.send_bytes(200, (STATIC / filename).read_bytes(), mime + "; charset=utf-8")
                return
            if path == "/health":
                self.send_json(200, {"status": "ok", "demo": self.server.catalog.demo, "admin_only": self.server.admin_only_id is not None})
                return
            if path not in {"/api/catalog", "/api/search", "/api/saved", "/api/trends", "/api/commerce", "/api/orders"}:
                self.send_json(404, {"error": "页面不存在"})
                return
            catalog = self.server.catalog
            user = {"id": 0, "name": "预览访客", "username": ""} if catalog.demo else verify_init_data(
                self.headers.get("X-Telegram-Init-Data", ""), self.server.token)
            if self.server.admin_only_id is not None and user["id"] != self.server.admin_only_id:
                self.send_json(403, {"error": "小程序目前仅向管理员开放测试"})
                return
            if not self.server.rate.allow(user["id"]):
                self.send_json(429, {"error": "操作过于频繁，请稍后重试"})
                return
            with self.server.slots:
                if path in {"/api/commerce", "/api/orders"}:
                    params = dict(parse_qsl(urlsplit(self.path).query, max_num_fields=3))
                    allowed = {"page"} if path == "/api/orders" else set()
                    if set(params) - allowed:
                        raise ValueError("unexpected commerce parameter")
                    page = int(params.get("page", "1")) if path == "/api/orders" else None
                    if page is not None and not 1 <= page <= 1000:
                        raise ValueError("invalid order page")
                    if catalog.demo:
                        result = {"plans": [], "merchant": None, "bot_link": "", "demo": True} if page is None else {
                            "items": [], "page": page, "has_more": False, "demo": True}
                    else:
                        result = database_view(user["id"], page)
                    self.send_json(200, result)
                    return
                items, blocked = catalog.read()
                if path == "/api/catalog":
                    counts = Counter(item["category"] for item in items)
                    self.send_json(200, {"demo": catalog.demo, "user": user, "total": len(items),
                        "categories": [{"name": name, "count": count} for name, count in sorted(counts.items())],
                        "items": items[:10]})
                    return
                if path == "/api/trends":
                    self.send_json(200, catalog.trends(items))
                    return
                params = dict(parse_qsl(urlsplit(self.path).query, max_num_fields=8))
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
                if len(query) > 200 or len(category) > 60 or not 1 <= page <= 1000:
                    raise ValueError("invalid search")
                if query and page == 1 and not catalog.demo:
                    catalog.hot.record(query, items, user["id"])
                results = search_catalog(items, query, category)
                notice = ""
                if query and not category and not results:
                    results, notice = catalog.external(query, user["id"], blocked)
                start = (page - 1) * PAGE_SIZE
                self.send_json(200, {"items": results[start:start + PAGE_SIZE], "page": page,
                    "total": len(results), "has_more": start + PAGE_SIZE < len(results), "notice": notice})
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
        admin_only_id = configured_admin_only(args.demo)
    except ValueError as exc:
        parser.error(str(exc))
    logging.basicConfig(level=logging.INFO)
    server = AppServer(("127.0.0.1", args.port), token, Catalog(args.demo), admin_only_id)
    log.info("Mini App listening at http://127.0.0.1:%d (demo=%s)", args.port, args.demo)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
