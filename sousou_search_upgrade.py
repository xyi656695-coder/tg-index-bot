# -*- coding: utf-8 -*-
"""搜搜智能搜索 V2；默认预检，--apply 才修改 bot.py，不重启。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER = '# SOUSOU_SMART_SEARCH_V2'
HELPERS = r'''
# SOUSOU_SMART_SEARCH_V2
# 站内优先；仅私聊在零站内结果时自动补查 Telegram 公开网页。
# 外部网页结果未审核，不写入资源库；缓存和限流仅在进程内存。
_SS2_CACHE = {}
_SS2_USERS = {}
_SS2_GLOBAL = []
_SS2_PRIMARY_PAUSE_UNTIL = 0.0
_SS2_PAGE_SIZE = 5
_SS2_SCOPES = {"local", "groups", "channels", "media", "sites", "telegram", "web"}


def ss2_clean(value, limit=220):
    return " ".join(str(value or "").split())[:limit]


def ss2_safe_url(value):
    import ipaddress
    try:
        link = str(value or "").strip()
        if not link or len(link) > 1500 or any(c.isspace() or ord(c) < 32 for c in link):
            return None
        parsed = urlsplit(link)
        host = (parsed.hostname or "").rstrip(".").lower()
        if parsed.scheme.lower() not in {"http", "https"} or not host or parsed.username or parsed.password:
            return None
        if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal", ".lan")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if "." not in host:
                return None
        _ = parsed.port  # reject invalid port values
        return link
    except (TypeError, ValueError):
        return None


def ss2_tg_info(value):
    import re
    link = ss2_safe_url(value)
    if not link:
        return None
    parsed = urlsplit(link)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in {"t.me", "telegram.me", "www.t.me", "www.telegram.me"}:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    preview = bool(parts and parts[0].lower() == "s")
    if preview:
        parts = parts[1:]
    if len(parts) not in (1, 2):
        return None
    username = parts[0]
    reserved = {"joinchat", "share", "proxy", "socks", "login", "addstickers", "addemoji", "setlanguage", "confirmphone", "iv", "c", "s", "m", "bg", "boost", "contact", "invoice", "giftcode", "nft", "addlist", "stars", "premium", "passport"}
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{2,31}", username) or username.lower() in reserved:
        return None
    post = parts[1] if len(parts) == 2 else ""
    if post and not re.fullmatch(r"[0-9]{1,12}", post):
        return None
    # 统一公开链接，去掉 start/ref 等查询参数；不接受私人邀请、代理或分享链接。
    canonical = "https://t.me/" + ("s/" if preview else "") + username + ("/" + post if post else "")
    return {"url": canonical, "key": "tg:" + username.lower() + (":" + post if post else ""), "kind": "频道预览" if preview else "Telegram公开链接", "telegram": True}


def ss2_url_key(link):
    tg = ss2_tg_info(link)
    if tg:
        return tg["key"]
    p = urlsplit(link)
    return (p.hostname or "").lower().rstrip(".") + (":" + str(p.port) if p.port else "") + (p.path.rstrip("/") or "/") + ("?" + p.query if p.query else "")


def ss2_kind(item, category, link):
    explicit = str(item.get("type") or item.get("kind") or item.get("resource_type") or "").casefold().strip()
    tg = ss2_tg_info(link)
    if explicit in {"group", "supergroup", "telegram_group", "群组", "群聊"} or (tg and category == "交流群"):
        return "群组"
    if explicit in {"channel", "telegram_channel", "频道"} or (tg and category == "官方频道") or (tg and tg["kind"] == "频道预览"):
        return "频道"
    if explicit in {"video", "movie", "视频"} or category in {"短剧", "影视音乐", "影视娱乐", "视频", "影视资源"}:
        return "影视资源"
    if tg:
        return "Telegram公开链接"
    if (urlsplit(link).hostname or "").lower() in {"t.me", "telegram.me", "www.t.me", "www.telegram.me"}:
        return "Telegram已收录链接"
    return "网站"


def ss2_match(query, title, cat, description, link):
    import re
    q = " ".join(str(query).casefold().split())
    name, category, detail, url = [str(v or "").casefold() for v in (title, cat, description, link)]
    text = " ".join((name, category, detail, url))
    if not q:
        return 0
    words = [p for p in re.split(r"[\s,，、;；|]+", q) if p]
    if q not in text and not (words and all(word in text for word in words)):
        return 0
    score = 1
    if q == name:
        score += 120
    if q in name:
        score += 75
    if q in category:
        score += 35
    if q in detail:
        score += 20
    if q in url:
        score += 10
    score += min(40, sum(8 for word in words if word in name) + sum(3 for word in words if word in category))
    return score


def ss2_local_results(query, context):
    candidates = []
    for pos, item in enumerate(DATA.get("groups", []), start=1):
        if not isinstance(item, dict):
            continue
        link = ss2_safe_url(item.get("link") or item.get("url"))
        if not link:
            continue
        title = str(record_name(item, pos) or "未命名资源")
        category = str(item.get("category") or "未分类")
        details = str(item.get("description") or record_text(item) or "")
        score = ss2_match(query, title, category, details, link)
        if score:
            candidates.append({"title": title, "category": category, "snippet": details, "url": link, "kind": ss2_kind(item, category, link), "id": str(item.get("id") or ""), "score": score, "source": "已收录"})
    for item in get_public_resource_catalog(context):
        if not isinstance(item, dict):
            continue
        link = ss2_safe_url(item.get("url") or item.get("link") or item.get("telegram_url"))
        if not link:
            continue
        title = str(item.get("title") or item.get("name") or "未命名资源")
        category = str(public_resource_home_category(item) or item.get("category") or "未分类")
        details = str(item.get("description") or item.get("summary") or item.get("intro") or "")
        score = ss2_match(query, title, category, details, link)
        if score:
            candidates.append({"title": title, "category": category, "snippet": details, "url": link, "kind": ss2_kind(item, category, link), "id": "", "score": score, "source": "公开目录"})
    # 优先保留已收录资源的点击统计入口，按相关度稳定排序。
    unique = {}
    for item in sorted(candidates, key=lambda x: (x["source"] != "已收录", -x["score"], x["title"].casefold())):
        unique.setdefault(ss2_url_key(item["url"]), item)
    return sorted(unique.values(), key=lambda x: (-x["score"], x["title"].casefold()))


def ss2_filter_local(items, scope):
    if scope == "groups":
        return [r for r in items if r["kind"] == "群组"]
    if scope == "channels":
        return [r for r in items if r["kind"] == "频道"]
    if scope == "media":
        return [r for r in items if r["kind"] == "影视资源" or r["category"] in {"短剧", "影视音乐", "影视娱乐", "视频", "影视资源"}]
    if scope == "sites":
        return [r for r in items if r["kind"] == "网站"]
    return items


def ss2_normalize_remote(raw, scope):
    seen = set()
    results = []
    if not isinstance(raw, list):
        return results
    for item in raw:
        if not isinstance(item, dict):
            continue
        link = ss2_safe_url(item.get("url"))
        if not link:
            continue
        tg = ss2_tg_info(link)
        host = (urlsplit(link).hostname or "").lower().rstrip(".")
        if scope == "telegram" and not tg:
            continue
        if host in {"t.me", "telegram.me", "www.t.me", "www.telegram.me"} and not tg:
            continue
        if tg:
            link = tg["url"]
        key = ss2_url_key(link)
        if key in seen:
            continue
        seen.add(key)
        results.append({"title": ss2_clean(item.get("title") or "未命名结果", 140), "snippet": ss2_clean(item.get("snippet") or item.get("content"), 220), "url": link, "kind": tg["kind"] if tg else "网站", "category": host, "id": "", "source": "外部搜索（未审核）"})
        if len(results) >= 20:
            break
    return results


def ss2_remote_limit(update):
    import time
    now = time.monotonic()
    uid = getattr(update.effective_user, "id", None)
    if uid is None:
        return False
    _SS2_GLOBAL[:] = [v for v in _SS2_GLOBAL if now-v < 60]
    for key in list(_SS2_USERS):
        _SS2_USERS[key] = [v for v in _SS2_USERS[key] if now-v < 60]
        if not _SS2_USERS[key]:
            del _SS2_USERS[key]
    recent = _SS2_USERS.setdefault(uid, [])
    if len(recent) >= 4 or len(_SS2_GLOBAL) >= 40:
        return False
    recent.append(now)
    _SS2_GLOBAL.append(now)
    return True


async def ss2_fetch_remote(update, query, scope):
    import time
    global _SS2_PRIMARY_PAUSE_UNTIL
    now = time.monotonic()
    key = (scope, " ".join(query.casefold().split()))
    for k, item in list(_SS2_CACHE.items()):
        if now-item[0] > 600:
            del _SS2_CACHE[k]
    cached = _SS2_CACHE.get(key)
    if cached:
        return cached[1], cached[2], "cache"
    if not ss2_remote_limit(update):
        return [], "", "limited"
    def cache(rows, provider):
        if len(_SS2_CACHE) >= 120:
            del _SS2_CACHE[min(_SS2_CACHE, key=lambda k: _SS2_CACHE[k][0])]
        _SS2_CACHE[key] = (time.monotonic(), rows, provider)
        return rows, provider, "ok"
    base = Path(__file__).resolve().parent
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            if now >= _SS2_PRIMARY_PAUSE_UNTIL:
                try:
                    primary_key = (base / "search_key.txt").read_text(encoding="utf-8-sig").strip()
                    if not primary_key:
                        raise RuntimeError("missing primary key")
                    # 主接口官方支持一次获取20条和 include_domains；统一缓存后本地分页。
                    body = {"q": query, "page": 1, "num": 20, "safe": "moderate"}
                    if any("\u4e00" <= ch <= "\u9fff" for ch in query):
                        body["language"] = "zh-CN"
                    if scope == "telegram":
                        body["include_domains"] = ["t.me", "telegram.me"]
                    response = await client.post("https://api.websearch.fast/v1/web/search", headers={"Authorization": f"Bearer {primary_key}"}, json=body)
                    response.raise_for_status()
                    rows = ss2_normalize_remote(response.json().get("results"), scope)
                    if rows:
                        return cache(rows, "主搜索接口")
                except Exception as exc:
                    # 遇到服务不可用时短暂退避，避免每次搜索都等待同一个故障接口。
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    if status is None or status in {429, 500, 502, 503, 504}:
                        _SS2_PRIMARY_PAUSE_UNTIL = time.monotonic() + 60
                    logger.warning("搜搜主搜索服务不可用：%s", type(exc).__name__)
            try:
                backup_key = (base / "search_backup_key.txt").read_text(encoding="utf-8-sig").strip()
                if not backup_key:
                    raise RuntimeError("missing backup key")
                body = {"query": query, "search_depth": "basic", "max_results": 20, "safe_search": True}
                if any("\u4e00" <= ch <= "\u9fff" for ch in query):
                    body["language"] = "zh-cn"
                if scope == "telegram":
                    body["include_domains"] = ["t.me", "telegram.me"]
                response = await client.post("https://api.tavily.com/search", headers={"Authorization": f"Bearer {backup_key}"}, json=body)
                response.raise_for_status()
                return cache(ss2_normalize_remote(response.json().get("results"), scope), "Tavily备用接口")
            except Exception as exc:
                logger.warning("搜搜备用搜索服务不可用：%s", type(exc).__name__)
                return [], "", "error"
    except Exception as exc:
        logger.warning("搜搜搜索客户端不可用：%s", type(exc).__name__)
        return [], "", "error"


def ss2_can_auto_external(keyword):
    import re
    # 明显的联系方式、长数字、链接或很长文本不自动交给远程搜索服务。
    return bool(keyword and len(keyword) <= 80 and "@" not in keyword and not re.search(r"(?:https?://|www\.|\d[\d\s+()\-]{7,}\d)", keyword, re.IGNORECASE))


def ss2_new_session(context, query):
    import secrets
    state = {"query": query, "token": secrets.token_hex(4), "scope": None, "page": 0}
    context.user_data["ss2_search"] = state
    return state


def ss2_button(state, label, scope, page=1):
    current = state.get("scope") == scope
    if current and page == 1:
        return InlineKeyboardButton("• " + label, callback_data=f"ss2|{state['token']}|{scope}|1")
    return InlineKeyboardButton(label, callback_data=f"ss2|{state['token']}|{scope}|{page}")


async def ss2_show(update, context, state, scope, page=1, edit=False):
    query = state["query"]
    if scope not in _SS2_SCOPES:
        scope = "local"
    external = scope in {"web", "telegram"}
    if external:
        results, provider, status = await ss2_fetch_remote(update, query, scope)
    else:
        results = ss2_filter_local(ss2_local_results(query, context), scope)
        provider, status = "站内资源库", "ok"
    pages = max(1, (len(results)+_SS2_PAGE_SIZE-1)//_SS2_PAGE_SIZE)
    page = max(1, min(int(page), pages))
    start = (page-1)*_SS2_PAGE_SIZE
    labels = {"local":"站内综合", "groups":"已识别群组", "channels":"已识别频道", "media":"影视资源", "sites":"站内网站", "telegram":"Telegram公开网页", "web":"全网网页"}
    lines = [f"🔍 搜搜｜{labels[scope]}", f"关键词：{ss2_clean(query, 200)}"]
    if status == "limited":
        lines += ["搜索请求较多，请稍后再试。站内搜索不受此限制。", ""]
    elif status == "error":
        lines += ["外部搜索暂时不可用，请稍后重试或切换站内搜索。", ""]
    else:
        lines += [f"{'本次找到' if external else '匹配'} {len(results)} 条 · 第 {page}/{pages} 页", ""]
        if external:
            lines += ["外部结果未经搜搜审核；公开网页索引不代表 Telegram 全量搜索。", ""]
    rows = []
    state.update({"scope": scope, "page": page, "last_status": status})
    for index, item in enumerate(results[start:start+_SS2_PAGE_SIZE], start=start+1):
        lines.append(f"{index}. {ss2_clean(item['title'], 110)}")
        lines.append(f"{item['kind']} · {ss2_clean(item.get('category'), 70)} · {item['source']}")
        desc = ss2_clean(item.get("snippet"), 180)
        if desc:
            lines.append(desc)
        lines.append("")
        if not external and item.get("id") and len(f"open|{item['id']}".encode("utf-8")) <= 64:
            button = InlineKeyboardButton(f"🔗 {index}. {ss2_clean(item['title'], 32)}", callback_data=f"open|{item['id']}")
        else:
            button = InlineKeyboardButton(f"🔗 {index}. {ss2_clean(item['title'], 32)}", url=item["url"])
        rows.append([button])
    if not results and status in {"ok", "cache"}:
        lines.append("暂无匹配结果，请切换搜索范围或尝试更具体的关键词。")
    pagination = []
    if page > 1:
        pagination.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"ss2|{state['token']}|{scope}|{page-1}"))
    if page < pages:
        pagination.append(InlineKeyboardButton("下一页 ➡️", callback_data=f"ss2|{state['token']}|{scope}|{page+1}"))
    if pagination:
        rows.append(pagination)
    rows += [
        [ss2_button(state, "站内综合", "local"), ss2_button(state, "Telegram", "telegram"), ss2_button(state, "全网", "web")],
        [ss2_button(state, "群组", "groups"), ss2_button(state, "频道", "channels"), ss2_button(state, "影视", "media"), ss2_button(state, "网站", "sites")],
        [InlineKeyboardButton("🧭 发现资源", callback_data="ss|discover"), InlineKeyboardButton("⬅️ 返回首页", callback_data="home")],
    ]
    if external and results:
        lines += ["", f"来源：{provider} · 本次最多20条{' · 缓存' if status == 'cache' else ''}"]
    if scope in {"groups", "channels"}:
        lines += ["", "仅展示可从现有资源分类、类型或公开预览识别的结果。"]
    if scope == "web":
        context.user_data["websearch"] = {"query": query, "page": page}
    keyboard = InlineKeyboardMarkup(rows)
    if edit and update.callback_query:
        await update.callback_query.edit_message_text("\n".join(lines).strip(), reply_markup=keyboard)
    elif update.effective_message:
        await update.effective_message.reply_text("\n".join(lines).strip(), reply_markup=keyboard)


async def ss2_callback(update, context, payload):
    query = update.callback_query
    state = context.user_data.get("ss2_search") or {}
    try:
        _, token, scope, str_page = payload.split("|")
        page = int(str_page)
        if token != state.get("token") or scope not in _SS2_SCOPES or page < 1 or page > 100:
            raise ValueError
    except (ValueError, TypeError):
        await query.answer("搜索已过期，请重新发送关键词。", show_alert=True)
        return
    if state.get("scope") == scope and state.get("page") == page and scope not in {"web", "telegram"}:
        await query.answer("已在当前页面")
        return
    if state.get("scope") == scope and state.get("page") == page and scope in {"web", "telegram"}:
        # 外部服务失败或限流时允许再次点击；成功时尽量避免 Telegram 重复编辑。
        if state.get("last_status") in {"ok", "cache"}:
            await query.answer("已在当前页面")
            return
    await query.answer()
    context.user_data.pop("websearch_query_pending", None)
    try:
        await ss2_show(update, context, state, scope, page, edit=True)
    except Exception as exc:
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("搜搜搜索页面切换失败：%s", type(exc).__name__)
        if update.effective_message:
            await update.effective_message.reply_text("页面暂时无法更新，请重新发送关键词。")

'''
SEARCH = r'''async def search_keyword(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    keyword = " ".join(context.args or []).strip()
    if not keyword and message.text:
        keyword = message.text.strip()
        if keyword and keyword.split(maxsplit=1)[0].split("@", 1)[0].lower() == "/search":
            keyword = ""
    if not keyword:
        await message.reply_text("请发送要搜索的关键词，或使用 /search 关键词。")
        return
    if len(keyword) > 200:
        await message.reply_text("搜索关键词不能超过200个字符。")
        return
    ss_track_topic(update, context, keyword)
    state = ss2_new_session(context, keyword)
    # 普通群消息只使用站内搜索，避免把日常聊天发送给第三方接口。
    chat = update.effective_chat
    try:
        local = ss2_local_results(keyword, context)
        scope = "telegram" if not local and chat and chat.type == "private" and ss2_can_auto_external(keyword) else "local"
        await ss2_show(update, context, state, scope)
    except Exception as exc:
        logger.warning("搜搜智能搜索发送失败：%s", type(exc).__name__)
        await message.reply_text("搜索暂时不可用，请稍后重试。")
'''
WEB = r'''async def perform_websearch(update: Update, context: ContextTypes.DEFAULT_TYPE, keyword: str, page: int = 1, edit_message: bool = False) -> None:
    message = update.effective_message
    if not message:
        return
    keyword = str(keyword or "").strip()
    if not keyword or len(keyword) > 200:
        await message.reply_text("请输入1～200个字符的搜索关键词。")
        return
    page = max(1, min(int(page), 100))
    if page == 1:
        ss_track_topic(update, context, keyword)
    state = context.user_data.get("ss2_search") or {}
    if not edit_message or state.get("query") != keyword or not state.get("token"):
        state = ss2_new_session(context, keyword)
    try:
        await ss2_show(update, context, state, "web", page, edit=edit_message)
    except Exception as exc:
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("搜搜全网搜索发送失败：%s", type(exc).__name__)
        await message.reply_text("全网搜索暂时不可用，请稍后重试。")
'''


def run():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true')
    args = p.parse_args()
    target = Path.cwd()/'bot.py'
    if not target.is_file():
        raise SystemExit('请先进入 C:\\apps\\tg-index-bot。')
    original = target.read_bytes()
    source = original.decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    if MARKER in source:
        raise SystemExit('智能搜索 V2 已安装，无需重复执行。')
    tree = ast.parse(source)
    funcs = {n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    need = {'search_keyword','perform_websearch','menu_callback','commerce_text_handler','ss_track_topic','ss_menu_callback','get_public_resource_catalog','public_resource_home_category'}
    if need-funcs.keys():
        raise SystemExit(f'预检失败：缺少函数 {sorted(need-funcs.keys())}；未修改文件。')
    helper_names={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if helper_names&funcs.keys():
        raise SystemExit('预检失败：新搜索函数名称冲突。')
    if 'websearch_page|' not in source or 'websearch_query_pending' not in source:
        raise SystemExit('预检失败：原有全网搜索路由与预期不一致。')
    menu=funcs['menu_callback']
    anchors=[n for n in menu.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='payload' for t in n.targets) and ast.unparse(n.value)=="query.data or ''"]
    if len(anchors)!=1:
        raise SystemExit('预检失败：菜单回调路由入口不匹配。')
    changes=[(anchors[0].end_lineno,anchors[0].end_lineno,'    if payload.startswith("ss2|"):\n        await ss2_callback(update, context, payload)\n        return\n')]
    for name,body in [('search_keyword',HELPERS+'\n\n'+SEARCH),('perform_websearch',WEB)]:
        n=funcs[name]
        if n.decorator_list:
            raise SystemExit(f'预检失败：{name} 包含未知装饰器。')
        changes.append((n.lineno-1,n.end_lineno,body.strip('\n')+'\n'))
    # 修正搜索教学文案：这是已验证的 V1 字符串；如果不存在则跳过，不影响旧导航。
    lines=source.splitlines(keepends=True)
    for start,end,body in sorted(changes,key=lambda c:c[0],reverse=True):
        lines[start:end]=[body]
    result=''.join(lines)
    result=result.replace('直接发送关键词或使用 /search 关键词，可查找站内已收录资源。\\n要搜索公开网页，可点击全网搜索，或使用 /websearch 关键词。','直接发送关键词或 /search 关键词，站内优先，私聊暂无匹配时补查 Telegram 公开网页。\\n选择搜索范围切换站内、Telegram 或全网；/websearch 可直接搜索公开网页。')
    compile(result,str(target),'exec')
    print('预检通过：智能搜索、Telegram 域名筛选、相关度排名、五条分页、缓存与限流。')
    print('保留原有订单路由、资源审核、管理员功能、主搜索和 Tavily 密钥文件。')
    print('站内优先；私聊暂无站内匹配时自动补查 Telegram；群组日常聊天不会自动发给外部接口。')
    print('外部搜索结果不自动入库；未修改 PostgreSQL。')
    if not args.apply:
        print('当前仅预检，未修改 bot.py，也未重启。')
        return
    if target.read_bytes()!=original:
        raise SystemExit('预检时文件发生变化，取消写入。')
    stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    backup_dir=target.parent/'backups';backup_dir.mkdir(exist_ok=True)
    backup=backup_dir/f'bot.py.before_sousou_search_{stamp}.bak'
    shutil.copy2(target,backup)
    encoding='utf-8-sig' if original.startswith(b'\xef\xbb\xbf') else 'utf-8'
    output=result.replace('\n','\r\n') if b'\r\n' in original else result
    tmp=target.with_name(f'bot.py.search_{stamp}.tmp')
    try:
        tmp.write_bytes(output.encode(encoding))
        compile(tmp.read_text(encoding='utf-8-sig'),str(target),'exec')
        os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f'智能搜索 V2 已写入。备份：{backup}')
    print('尚未重启机器人。')

if __name__=='__main__':
    run()
