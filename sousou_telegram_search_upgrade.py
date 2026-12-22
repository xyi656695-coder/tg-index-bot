# -*- coding: utf-8 -*-
"""搜搜 Telegram 专用搜索 V3；默认预检，--apply 才写入 bot.py。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER = '# SOUSOU_TELEGRAM_SEARCH_V3'
HELPERS = r'''
# SOUSOU_TELEGRAM_SEARCH_V3
# 搜索只返回有效的公开 Telegram 地址。保留现有资源目录与订单系统。
_SS3_PAGE_SIZE = 10
_SS3_META = {}
_SS3_META_PAUSE = 0.0
_SS3_TYPES = {"all", "groups", "channels", "media", "unknown"}
_SS3_SOURCES = {"all", "local", "external"}
_SS3_LOOKUP_TIMES = []


def ss3_candidate(item, origin):
    tg = ss2_tg_info(item.get("url"))
    if not tg:
        return None
    parts = [p for p in urlsplit(tg["url"]).path.split("/") if p]
    if parts[0].lower() == "s":
        parts = parts[1:]
    username = parts[0]
    post = len(parts) == 2
    # 类型仅依据已有资源元数据或 Telegram 公开频道预览；不从任意网站猜测。
    kind = item.get("kind")
    if kind in {"频道", "频道预览"} or tg.get("kind") == "频道预览":
        kind = "频道"
    elif kind == "群组":
        kind = "群组"
    else:
        kind = "待核实"
    text = " ".join(str(item.get(k) or "") for k in ("title", "category", "snippet"))
    media = item.get("kind") == "影视资源" or item.get("category") in {"短剧", "影视音乐", "影视娱乐", "视频", "影视资源"}
    if origin == "external" and any(term in text for term in ("短剧", "影视", "电影", "视频", "剧集", "纪录片")):
        media = True
    return {"title": ss2_clean(item.get("title") or username, 120), "url": "https://t.me/"+username+("/"+parts[1] if post else ""), "key": tg["key"], "username": username, "post": post, "kind": kind, "media": bool(media), "origin": origin, "members": None}


def ss3_merge(local, external):
    unique = {}
    for origin, items in (("local", local), ("external", external)):
        for item in items:
            candidate = ss3_candidate(item, origin)
            if candidate:
                key = candidate["key"]
                if key not in unique:
                    unique[key] = candidate
                else:
                    prior = unique[key]
                    prior["media"] = prior["media"] or candidate["media"]
                    if prior["kind"] == "待核实" and candidate["kind"] in {"群组", "频道"}:
                        prior["kind"] = candidate["kind"]
    return list(unique.values())


def ss3_cache_get(username):
    import time
    key = username.casefold()
    record = _SS3_META.get(key)
    if record and time.monotonic() - record[0] < record[1]:
        return record[2]
    if record:
        _SS3_META.pop(key, None)
    return None


def ss3_cache_put(username, data, ttl):
    import time
    if len(_SS3_META) >= 500 and username.casefold() not in _SS3_META:
        _SS3_META.pop(min(_SS3_META, key=lambda k: _SS3_META[k][0]), None)
    _SS3_META[username.casefold()] = (time.monotonic(), ttl, data)


async def ss3_enrich(context, items, max_lookups=10):
    import asyncio
    import time
    global _SS3_META_PAUSE
    now = time.monotonic()
    _SS3_LOOKUP_TIMES[:] = [t for t in _SS3_LOOKUP_TIMES if now-t < 60]
    budget = min(max_lookups, max(0, 30-len(_SS3_LOOKUP_TIMES)))
    if now < _SS3_META_PAUSE:
        budget = 0
    requests = []
    seen = set()
    for item in items:
        username = item["username"]
        if username.casefold() in seen or ss3_cache_get(username) is not None:
            continue
        seen.add(username.casefold())
        if len(requests) < budget:
            requests.append(username)
    if requests:
        semaphore = asyncio.Semaphore(3)
        async def one(username):
            global _SS3_META_PAUSE
            async with semaphore:
                if time.monotonic() < _SS3_META_PAUSE:
                    return
                _SS3_LOOKUP_TIMES.append(time.monotonic())
                try:
                    chat = await asyncio.wait_for(context.bot.get_chat(chat_id="@"+username), timeout=3.0)
                    raw_type = getattr(chat, "type", "")
                    chat_type = str(getattr(raw_type, "value", raw_type))
                    if chat_type in {"group", "supergroup", "channel"}:
                        info = {"kind": "频道" if chat_type == "channel" else "群组", "title": ss2_clean(getattr(chat, "title", ""), 120), "members": None, "exclude": False}
                        ss3_cache_put(username, info, 1800)
                        try:
                            count = await asyncio.wait_for(context.bot.get_chat_member_count(chat_id=chat.id), timeout=2.5)
                            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                                info["members"] = count
                        except Exception as exc:
                            if type(exc).__name__ == "RetryAfter":
                                _SS3_META_PAUSE = time.monotonic()+60
                        ss3_cache_put(username, info, 1800)
                    elif chat_type == "private":
                        # 确认是个人/机器人会话，不当作群频道结果展示。
                        ss3_cache_put(username, {"exclude": True}, 1800)
                    else:
                        ss3_cache_put(username, {}, 300)
                except Exception as exc:
                    if type(exc).__name__ == "RetryAfter":
                        _SS3_META_PAUSE = time.monotonic()+60
                    ss3_cache_put(username, {}, 300)
        # 控制整体等待时间；慢接口或无权限不阻断搜索。
        tasks = [asyncio.create_task(one(name)) for name in requests]
        done, pending = await asyncio.wait(tasks, timeout=5.5)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return ss3_apply_metadata(items)


def ss3_apply_metadata(items):
    result = []
    for raw in items:
        item = dict(raw)
        data = ss3_cache_get(item["username"])
        if data and data.get("exclude"):
            continue
        if data:
            if data.get("kind") in {"群组", "频道"}:
                item["kind"] = data["kind"]
            if not item["post"] and data.get("title"):
                item["title"] = data["title"]
            if data.get("members") is not None:
                item["members"] = data["members"]
        result.append(item)
    return result


def ss3_filter(items, scope, source):
    if source != "all":
        items = [item for item in items if item["origin"] == source]
    if scope == "groups":
        return [item for item in items if item["kind"] == "群组"]
    if scope == "channels":
        return [item for item in items if item["kind"] == "频道"]
    if scope == "media":
        return [item for item in items if item["media"]]
    if scope == "unknown":
        return [item for item in items if item["kind"] == "待核实"]
    return items


def ss3_make_state(context, query):
    import secrets
    state = {"token": secrets.token_hex(4), "query": query, "local": [], "external": [], "remote_status": "not_requested", "provider": "", "scope": "all", "source": "all", "page": 1, "filter_open": False}
    context.user_data["ss3_search"] = state
    return state


async def ss3_extend(update, context, state):
    # 永远只调用 Telegram 域名搜索，不再执行全网范围。
    rows, provider, status = await ss2_fetch_remote(update, state["query"], "telegram")
    if status in {"ok", "cache"}:
        state["external"] = rows
        state["provider"] = provider
    state["remote_status"] = status


def ss3_cb(state, action, scope=None, source=None, page=None):
    return f"ss3|{state['token']}|{action}|{scope or state['scope']}|{source or state['source']}|{page if page is not None else state['page']}"


def ss3_source_name(source):
    return {"all":"全部来源", "local":"仅站内目录", "external":"公开发现"}[source]


def ss3_list_markup(state, pages):
    scope=state["scope"];source=state["source"];page=state["page"]
    def filt(label,value):
        return InlineKeyboardButton(("• " if scope==value else "")+label, callback_data=ss3_cb(state,"show",value,source,1))
    rows = [[filt("👥 群组","groups"),filt("📢 频道","channels"),filt("🎬 影视/视频","media"),InlineKeyboardButton("⋯ 更多筛选",callback_data=ss3_cb(state,"filters"))]]
    navigation=[]
    if page>1:
        navigation.append(InlineKeyboardButton("⬅️ 上一页",callback_data=ss3_cb(state,"show",scope,source,page-1)))
    navigation.append(InlineKeyboardButton("全部结果",callback_data=ss3_cb(state,"show","all","all",1)))
    if page<pages:
        navigation.append(InlineKeyboardButton("下一页 ➡️",callback_data=ss3_cb(state,"show",scope,source,page+1)))
    rows.append(navigation)
    if state.get("remote_status") in {"not_requested","error","limited"}:
        rows.append([InlineKeyboardButton("🔍 补查公开 Telegram 资源", callback_data=ss3_cb(state,"extend","all","all",1))])
    rows.append([InlineKeyboardButton("🧭 发现资源",callback_data="ss|discover"),InlineKeyboardButton("⬅️ 返回首页",callback_data="home")])
    return InlineKeyboardMarkup(rows)


async def ss3_render(update, context, state, scope="all", source="all", page=1, edit=False, enrich=True):
    from html import escape
    items = ss3_merge(state.get("local",[]),state.get("external",[]))
    if enrich:
        # 首次最多核实10个公开名；筛选与翻页可渐进补充，受全局限流约束。
        if scope in {"groups","channels","unknown"}:
            items = await ss3_enrich(context, items, 10)
        else:
            if source!="all":
                target=[item for item in items if item["origin"]==source]
            else:
                target=items
            start=max(0,(int(page)-1)*_SS3_PAGE_SIZE)
            await ss3_enrich(context,target[start:start+_SS3_PAGE_SIZE],10)
            items=ss3_apply_metadata(items)
    else:
        items=ss3_apply_metadata(items)
    filtered=ss3_filter(items,scope,source)
    pages=max(1,(len(filtered)+_SS3_PAGE_SIZE-1)//_SS3_PAGE_SIZE)
    page=max(1,min(int(page),pages))
    state.update({"scope":scope,"source":source,"page":page,"filter_open":False})
    titles={"all":"综合搜索","groups":"群组","channels":"频道","media":"影视相关资源","unknown":"类型待核实"}
    local_count=sum(item["origin"]=="local" for item in items)
    external_count=sum(item["origin"]=="external" for item in items)
    lines=[f"🔎 <b>搜搜 · {titles[scope]}</b>",f"关键词：{escape(ss2_clean(state['query'],200))}",""]
    icons={"群组":"👥","频道":"📢","待核实":"🔗"}
    for item in filtered[(page-1)*_SS3_PAGE_SIZE:page*_SS3_PAGE_SIZE]:
        icon="🎬" if item["media"] and scope=="media" else icons.get(item["kind"],"🔗")
        title=escape(ss2_clean(item["title"],60) or item["username"])
        link=escape(item["url"],quote=True)
        count=f" · {item['members']:,} 人" if item["members"] is not None else ""
        lines.append(f'{icon} <a href="{link}">{title}</a>{count}')
    if not filtered:
        lines.append("暂未找到符合当前筛选的 Telegram 资源。")
    lines += ["",f"匹配 <b>{len(filtered)}</b> 条 · 第 {page}/{pages} 页",f"{ss3_source_name(source)} · 站内 {local_count} / 公开发现 {external_count}"]
    if state.get("remote_status")=="limited":
        lines.append("公开搜索达到限流，请稍后补查。")
    elif state.get("remote_status")=="error":
        lines.append("公开搜索暂不可用，不影响站内结果。")
    elif state.get("remote_status")=="not_requested":
        lines.append("当前仅站内结果，可选择补查公开资源。")
    elif external_count:
        lines.append("公开发现结果未经审核；人数仅在接口可读取时展示。")
    if scope=="media":
        lines.append("影视相关链接，不代表每条都是已确认的视频文件。")
    try:
        hot=ss_read_hot(7)[:3]
        if hot:
            lines.append("🔥 热门主题："+" · ".join(escape(str(name)) for name,_ in hot))
    except Exception:
        pass
    output="\n".join(lines)
    keyboard=ss3_list_markup(state,pages)
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(output,reply_markup=keyboard,parse_mode="HTML",disable_web_page_preview=True)
    elif update.effective_message:
        await update.effective_message.reply_text(output,reply_markup=keyboard,parse_mode="HTML",disable_web_page_preview=True)


async def ss3_begin(update, context, keyword, force_remote=False, edit=False):
    state=ss3_make_state(context,keyword)
    state["local"]=ss2_local_results(keyword,context)
    private=bool(update.effective_chat and update.effective_chat.type=="private")
    local_tg=ss3_merge(state["local"],[])
    # 本地已命中足够一页时不自动消耗外部额度，用户可在更多筛选补查。
    if force_remote or (private and len(local_tg)<_SS3_PAGE_SIZE and ss2_can_auto_external(keyword)):
        await ss3_extend(update,context,state)
    await ss3_render(update,context,state,edit=edit,enrich=private or force_remote)


async def ss3_filters(update, state):
    from html import escape
    state["filter_open"]=True
    source=state["source"];scope=state["scope"]
    def btn(label,action,kind,src,page=1):
        return InlineKeyboardButton(label,callback_data=ss3_cb(state,action,kind,src,page))
    rows=[
        [btn("全部来源","show",scope,"all"),btn("仅站内","show",scope,"local"),btn("公开发现","show",scope,"external")],
        [btn("全部类型","show","all",source),btn("类型待核实","show","unknown",source)],
        [btn("🔍 补查公开 Telegram","extend","all","all")],
        [btn("⬅️ 返回结果","show",scope,source,state["page"])],
    ]
    await update.callback_query.edit_message_text(f"⚙️ <b>搜索筛选</b>\n关键词：{escape(ss2_clean(state['query'],200))}\n\n选择来源或资源类型。公开链接不是已审核资源，群频道类型与人数以可读取的 Telegram 信息为准。",reply_markup=InlineKeyboardMarkup(rows),parse_mode="HTML",disable_web_page_preview=True)


async def ss3_callback(update,context,payload):
    query=update.callback_query
    state=context.user_data.get("ss3_search") or {}
    try:
        _,token,action,scope,source,value=payload.split("|")
        page=int(value)
        if token!=state.get("token") or action not in {"show","filters","extend"} or scope not in _SS3_TYPES or source not in _SS3_SOURCES or not 1<=page<=1000:
            raise ValueError
    except (TypeError,ValueError):
        await query.answer("该搜索已过期，请重新发送关键词。",show_alert=True)
        return
    await query.answer()
    context.user_data.pop("websearch_query_pending",None)
    try:
        if action=="filters":
            await ss3_filters(update,state)
            return
        if action=="extend":
            await ss3_extend(update,context,state)
        await ss3_render(update,context,state,scope,source,page,edit=True)
    except Exception as exc:
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("搜搜Telegram结果切换失败：%s",type(exc).__name__)
        if update.effective_message:
            await update.effective_message.reply_text("暂时无法更新结果，请重新发送关键词。")


async def ss3_prompt(update, context):
    context.user_data["websearch_query_pending"]=True
    text="🔍 Telegram 公开资源搜索\n\n请发送群组、频道或影视相关关键词。搜索不再包含普通网页。"
    keyboard=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回首页",callback_data="home")]])
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text,reply_markup=keyboard)
    elif update.effective_message:
        await update.effective_message.reply_text(text,reply_markup=keyboard)
'''

SEARCH = r'''async def search_keyword(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message=update.effective_message
    if not message:
        return
    keyword=" ".join(context.args or []).strip()
    if not keyword and message.text:
        keyword=message.text.strip()
        if keyword and keyword.split(maxsplit=1)[0].split("@",1)[0].lower()=="/search":
            keyword=""
    if not keyword or len(keyword)>200:
        await message.reply_text("请发送1～200个字符的搜索关键词。")
        return
    ss_track_topic(update,context,keyword)
    try:
        await ss3_begin(update,context,keyword)
    except Exception as exc:
        logger.warning("搜搜Telegram搜索失败：%s",type(exc).__name__)
        await message.reply_text("搜索暂时不可用，请稍后重试。")
'''
WEB = r'''async def perform_websearch(update: Update, context: ContextTypes.DEFAULT_TYPE, keyword: str, page: int = 1, edit_message: bool = False) -> None:
    # 旧版 /websearch 及旧回调兼容入口：现在统一为 Telegram 公开资源搜索。
    message=update.effective_message
    if not message:
        return
    keyword=str(keyword or "").strip()
    if not keyword or len(keyword)>200:
        await message.reply_text("请发送1～200个字符的搜索关键词。")
        return
    ss_track_topic(update,context,keyword)
    try:
        await ss3_begin(update,context,keyword,force_remote=True,edit=edit_message)
    except Exception as exc:
        logger.warning("搜搜Telegram兼容搜索失败：%s",type(exc).__name__)
        await message.reply_text("搜索暂时不可用，请稍后重试。")
'''
WEB_CMD = r'''async def websearch_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    keyword=" ".join(context.args or []).strip()
    if not keyword:
        await ss3_prompt(update,context)
        return
    await perform_websearch(update,context,keyword,page=1)
'''


def run():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    target=Path.cwd()/'bot.py'
    if not target.is_file():raise SystemExit('请先进入 C:\\apps\\tg-index-bot。')
    original=target.read_bytes(); source=original.decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    if MARKER in source:raise SystemExit('Telegram 专用搜索 V3 已安装。')
    tree=ast.parse(source);funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    need={'search_keyword','perform_websearch','websearch_command','menu_callback','home_keyboard','show_home','ss_help_text','ss_menu_callback','ss_track_topic','ss2_local_results','ss2_tg_info','ss2_fetch_remote','ss2_can_auto_external','ss2_clean'}
    if need-funcs.keys():raise SystemExit(f'预检失败：缺少函数 {sorted(need-funcs.keys())}；未修改文件。')
    new_names={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if new_names&funcs.keys():raise SystemExit('预检失败：函数名称冲突。')
    if '# SOUSOU_SMART_SEARCH_V2' not in source:raise SystemExit('预检失败：请先安装智能搜索 V2。')
    menu=funcs['menu_callback'];anchors=[n for n in menu.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='payload' for t in n.targets) and ast.unparse(n.value)=="query.data or ''"]
    if len(anchors)!=1:raise SystemExit('预检失败：菜单回调入口不一致。')
    changes=[(anchors[0].end_lineno,anchors[0].end_lineno,'    if payload.startswith("ss3|"):\n        await ss3_callback(update, context, payload)\n        return\n    if payload in {"websearch_start", "searchhelp"}:\n        await ss3_prompt(update, context)\n        return\n    if payload.startswith(("ss2|", "websearch_page|")):\n        await query.answer("搜索页面已升级，请重新发送关键词。", show_alert=True)\n        return\n')]
    for name,body in [('search_keyword',HELPERS+'\n\n'+SEARCH),('perform_websearch',WEB),('websearch_command',WEB_CMD)]:
        n=funcs[name]
        if n.decorator_list:raise SystemExit(f'预检失败：{name} 包含未知装饰器。')
        changes.append((n.lineno-1,n.end_lineno,body.strip('\n')+'\n'))
    lines=source.splitlines(keepends=True)
    for name,replacements in {
        'home_keyboard': [('🌐 全网搜索','🔍 Telegram搜索')],
        'show_home': [('寻找感兴趣的群组、频道及公开资源。','寻找 Telegram 公开群组、频道及影视相关资源。')],
        'ss_help_text': [('站内搜索、全网搜索、分类发现。','搜索 Telegram 群组、频道及影视相关资源。')],
        'ss_menu_callback': [('直接发送关键词或 /search 关键词，站内优先，私聊暂无匹配时补查 Telegram 公开网页。\\n选择搜索范围切换站内、Telegram 或全网；/websearch 可直接搜索公开网页。','直接发送关键词或 /search 关键词，查找 Telegram 公开群组、频道及影视资源。\\n群组、频道与更多筛选可切换结果类型；普通网页不再出现在搜索结果中。'),('直接发送关键词或使用 /search 关键词，可查找站内已收录资源。\\n要搜索公开网页，可点击全网搜索，或使用 /websearch 关键词。','直接发送关键词或 /search 关键词，查找 Telegram 公开群组、频道及影视资源。普通网页不再出现在搜索结果中。'),('🌐 全网搜索','🔍 Telegram搜索'),('/websearch 关键词：全网搜索','/websearch 关键词：Telegram公开资源搜索（兼容旧命令）')],
    }.items():
        n=funcs[name];old=''.join(lines[n.lineno-1:n.end_lineno]);new=old
        for old_text,new_text in replacements:new=new.replace(old_text,new_text)
        changes.append((n.lineno-1,n.end_lineno,new))
    for start,end,body in sorted(changes,key=lambda c:c[0],reverse=True):lines[start:end]=[body]
    result=''.join(lines)
    # 如项目注册了旧 /websearch 命令描述，将其改为实际的 Telegram 搜索用途。
    import re
    result=re.sub(r"(BotCommand\(\s*(?:command\s*=\s*)?[\"']websearch[\"']\s*,\s*(?:description\s*=\s*)?)[\"'][^\"'\n]+[\"']", lambda m: m.group(1)+'"Telegram公开资源搜索"', result)
    compile(result,str(target),'exec')
    check=ast.parse(result);functions={n.name:n for n in check.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    home=ast.get_source_segment(result,functions['home_keyboard']) or ''
    if '全网搜索' in home or 'Telegram搜索' not in home:raise SystemExit('预检失败：首页搜索按钮替换未完成。')
    print('预检通过：Telegram 专用搜索、紧凑可点链接列表、真实人数（可读取时）、10条分页和类型/来源筛选。')
    print('普通网页从搜索中排除；原有目录网站资源及数据库保持不变。')
    print('原 /websearch 命令改为 Telegram 兼容入口，旧网页搜索按钮不再执行普通网页搜索。')
    print('直接链接不再经过站内点击统计回调；原目录点击统计仍保留。')
    if not args.apply:print('当前仅预检，不修改 bot.py，不重启。');return
    if target.read_bytes()!=original:raise SystemExit('文件在预检期间变化，取消写入。')
    stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f');backup_dir=target.parent/'backups';backup_dir.mkdir(exist_ok=True);backup=backup_dir/f'bot.py.before_sousou_tg_only_{stamp}.bak';shutil.copy2(target,backup)
    encoding='utf-8-sig' if original.startswith(b'\xef\xbb\xbf') else 'utf-8';output=result.replace('\n','\r\n') if b'\r\n' in original else result;tmp=target.with_name(f'bot.py.tgonly_{stamp}.tmp')
    try:
        tmp.write_bytes(output.encode(encoding));compile(tmp.read_text(encoding='utf-8-sig'),str(target),'exec');os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f'Telegram 专用搜索 V3 写入成功。备份：{backup}');print('尚未重启机器人。')

if __name__=='__main__':run()
