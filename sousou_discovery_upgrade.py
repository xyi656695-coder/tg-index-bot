# -*- coding: utf-8 -*-
"""搜搜自动资源发现 V4：独立候选队列、管理员转交原审核系统。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER='# SOUSOU_DISCOVERY_V4'
HELPERS=r'''
# SOUSOU_DISCOVERY_V4
# 只暂存搜索中经 Telegram getChat 确认为群组/频道的公开资源。
# 不记录原搜索词或搜索用户ID，不自动创建 PostgreSQL 正式资源。
_SS4_CACHE={"at":0.0,"known":set()}
_SS4_JOBS=0
_SS4_DB_LOCK=__import__('threading').Lock()
_SS4_TRANSFER_LOCK=__import__('threading').Lock()
_SS4_DAILY_LIMIT=50
_SS4_PENDING_LIMIT=500
_SS4_BLOCKED_CATEGORIES={"官方频道","客服专区","备用入口","黑灰产","博彩赌博","18禁成人内容"}


def ss4_now():
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    return _dt.now(_tz(_td(hours=8)))


def ss4_conn():
    import sqlite3
    folder=Path(__file__).resolve().parent.parent/"tg-index-bot-data"
    folder.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(str(folder/"sousou_discovery_candidates.sqlite3"),timeout=3.0)
    conn.row_factory=sqlite3.Row
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS discovery_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        conn.execute("INSERT OR IGNORE INTO discovery_settings(key,value) VALUES ('enabled','1')")
        conn.execute("""CREATE TABLE IF NOT EXISTS discovery_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            name TEXT NOT NULL,
            link TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL CHECK(kind IN ('群组','频道')),
            members INTEGER,
            category TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','transferred','ignored','duplicate')),
            created_day TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            resource_id INTEGER,
            note TEXT NOT NULL DEFAULT ''
        )""")
        conn.commit()
        return conn
    except Exception:
        conn.close()
        raise


def ss4_enabled(conn):
    row=conn.execute("SELECT value FROM discovery_settings WHERE key='enabled'").fetchone()
    return bool(row and row["value"]=="1")


def ss4_set_enabled(value):
    conn=ss4_conn()
    try:
        with conn:
            conn.execute("UPDATE discovery_settings SET value=? WHERE key='enabled'",("1" if value else "0",))
    finally:
        conn.close()


def ss4_username(link):
    tg=ss2_tg_info(link)
    if not tg:
        return ""
    parts=[p for p in urlsplit(tg["url"]).path.split("/") if p]
    if parts and parts[0].lower()=="s":
        parts=parts[1:]
    return parts[0].casefold() if parts else ""


def ss4_local_keys(context=None):
    keys={ss4_username(item.get("link") or item.get("url")) for item in DATA.get("groups",[]) if isinstance(item,dict)}
    if context is not None:
        for item in get_public_resource_catalog(context):
            if isinstance(item,dict):
                keys.add(ss4_username(item.get("link") or item.get("url") or item.get("telegram_url")))
    return keys-{ "" }


def ss4_db_known(force=False):
    import time
    # 全部状态都检查，包含 pending / approved / disabled / rejected，避免已下架链接重新进入候选。
    with _SS4_DB_LOCK:
        now=time.monotonic()
        if not force and _SS4_CACHE["at"]>0 and now-_SS4_CACHE["at"]<300:
            return set(_SS4_CACHE["known"])
        with db.connect() as conn:
            rows=conn.execute("SELECT link FROM resources WHERE link IS NOT NULL").fetchall()
        known={ss4_username(row["link"]) for row in rows}-{ "" }
        _SS4_CACHE.update({"at":now,"known":known})
        return set(known)


def ss4_category_choices():
    return [name for name in DATA.get("categories",[]) if isinstance(name,str) and name not in _SS4_BLOCKED_CATEGORIES]


def ss4_suggest(title, kind, categories):
    lower=title.casefold()
    rules=[
        (("ai","人工智能","软件","科技","工具","开源","编程","github"),("实用工具","资源专区")),
        (("新闻","资讯","时事","报刊"),("新闻资讯",)),
        (("短剧","影视","电影","剧集"),("短剧","影视音乐","资源专区")),
        (("小说","阅读","网文"),("小说","学习教育")),
        (("游戏","电竞","steam","epic"),("游戏资源分享","游戏娱乐")),
        (("学习","课程","教育","英语"),("学习教育",)),
        (("菲律宾","海外生活","马尼拉","东南亚"),("海外生活","新闻资讯")),
        (("招聘","求职","商务合作","远程工作"),("商务合作",)),
        (("优惠","折扣","购物"),("购物优惠",)),
    ]
    for keywords,options in rules:
        if any(word in lower for word in keywords):
            for category in options:
                if category in categories:
                    return category
    for category in (("交流群","交友社区","资源专区") if kind=="群组" else ("资源专区","新闻资讯","实用工具")):
        if category in categories:
            return category
    return categories[0] if categories else ""


def ss4_verified_records(items):
    result=[];seen=set();choices=ss4_category_choices()
    for item in items:
        if item.get("origin")!="external":
            continue
        username=ss4_username(item.get("url"))
        if not username or username in seen:
            continue
        meta=ss3_cache_get(username)
        if not meta or meta.get("exclude") or meta.get("kind") not in {"群组","频道"}:
            continue
        # Only real getChat metadata, never inferred external titles or raw user queries.
        name=ss2_clean(meta.get("title"),80)
        if len(name)<2:
            continue
        category=ss4_suggest(name,meta["kind"],choices)
        if not category:
            continue
        count=meta.get("members")
        members=count if isinstance(count,int) and not isinstance(count,bool) and count>=0 else None
        seen.add(username)
        result.append({"username":username,"name":name,"link":"https://t.me/"+username,"kind":meta["kind"],"members":members,"category":category})
    return result


def ss4_store_worker(records, local_keys):
    if not records:
        return 0
    conn=ss4_conn()
    try:
        if not ss4_enabled(conn):
            return 0
        # PostgreSQL unavailable -> fail closed, do not resurrect disabled/rejected resources.
        known=ss4_db_known()|set(local_keys)
        day=ss4_now().date().isoformat();stamp=ss4_now().isoformat(timespec="seconds")
        count=0
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not ss4_enabled(conn):return 0
            daily=int(conn.execute("SELECT COUNT(*) FROM discovery_candidates WHERE created_day=?",(day,)).fetchone()[0])
            pending=int(conn.execute("SELECT COUNT(*) FROM discovery_candidates WHERE status='pending'").fetchone()[0])
            for row in records:
                if row["username"] in known:
                    continue
                if daily+count>=_SS4_DAILY_LIMIT or pending+count>=_SS4_PENDING_LIMIT:
                    break
                result=conn.execute("""INSERT OR IGNORE INTO discovery_candidates
                    (username,name,link,kind,members,category,status,created_day,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,'pending',?,?,?)""",(row["username"],row["name"],row["link"],row["kind"],row["members"],row["category"],day,stamp,stamp))
                if result.rowcount==1:
                    count+=1
        return count
    finally:
        conn.close()


async def ss4_store_async(records,local_keys):
    import asyncio
    global _SS4_JOBS
    try:
        count=await asyncio.to_thread(ss4_store_worker,records,local_keys)
        if count:
            logger.info("搜搜自动发现：新增 %s 条待人工核验候选",count)
    except Exception as exc:
        logger.warning("搜搜自动发现候选暂存失败：%s",type(exc).__name__)
    finally:
        _SS4_JOBS=max(0,_SS4_JOBS-1)


def ss4_schedule(context,items):
    global _SS4_JOBS
    # No query string, user ID, or payment data is passed to the worker.
    try:
        records=ss4_verified_records(items)
        if not records or _SS4_JOBS>=3:
            return
        local_keys=ss4_local_keys(context)
        records=[row for row in records if row["username"] not in local_keys]
        if not records:
            return
        _SS4_JOBS+=1
        try:
            coro=ss4_store_async(records,local_keys)
            try:
                context.application.create_task(coro)
            except Exception:
                coro.close()
                raise
        except Exception:
            _SS4_JOBS=max(0,_SS4_JOBS-1)
            raise
    except Exception as exc:
        logger.warning("搜搜自动发现后台任务未启动：%s",type(exc).__name__)


def ss4_get(candidate_id):
    conn=ss4_conn()
    try:
        row=conn.execute("SELECT * FROM discovery_candidates WHERE id=?",(candidate_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def ss4_status(candidate_id,status,note="",resource_id=None):
    conn=ss4_conn()
    try:
        with conn:
            row=conn.execute("UPDATE discovery_candidates SET status=?,note=?,resource_id=?,updated_at=? WHERE id=? AND status='pending'",(status,ss2_clean(note,240),resource_id,ss4_now().isoformat(timespec="seconds"),candidate_id))
            return row.rowcount==1
    finally:
        conn.close()


def ss4_set_category(candidate_id,category):
    if category not in ss4_category_choices():return False
    conn=ss4_conn()
    try:
        with conn:
            row=conn.execute("UPDATE discovery_candidates SET category=?,updated_at=? WHERE id=? AND status='pending'",(category,ss4_now().isoformat(timespec="seconds"),candidate_id))
            return row.rowcount==1
    finally:
        conn.close()


def ss4_page(page=1):
    conn=ss4_conn()
    try:
        counts={row['status']:row['n'] for row in conn.execute("SELECT status,COUNT(*) AS n FROM discovery_candidates GROUP BY status").fetchall()}
        count=counts.get('pending',0);pages=max(1,(count+4)//5);page=max(1,min(page,pages))
        rows=[dict(row) for row in conn.execute("SELECT * FROM discovery_candidates WHERE status='pending' ORDER BY id DESC LIMIT 5 OFFSET ?",((page-1)*5,)).fetchall()]
        today=conn.execute("SELECT COUNT(*) FROM discovery_candidates WHERE created_day=?",(ss4_now().date().isoformat(),)).fetchone()[0]
        return rows,counts,ss4_enabled(conn),page,pages,today
    finally:
        conn.close()


async def ss4_output(update,text,keyboard,edit=True):
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text,reply_markup=keyboard,disable_web_page_preview=True)
    elif update.effective_message:
        await update.effective_message.reply_text(text,reply_markup=keyboard,disable_web_page_preview=True)


def ss4_allowed(update):
    return bool(is_admin(update) and update.effective_chat and update.effective_chat.type=='private')


async def ss4_home(update,page=1,edit=True):
    rows,counts,enabled,page,pages,today=ss4_page(page)
    lines=["🔎 搜搜｜自动发现审核",f"自动发现：{'开启' if enabled else '暂停'}",f"今日新增：{today}/{_SS4_DAILY_LIMIT}",f"待审核 {counts.get('pending',0)} · 已转交 {counts.get('transferred',0)} · 已忽略 {counts.get('ignored',0)} · 重复 {counts.get('duplicate',0)}","", "只暂存经 Telegram 核验类型的公开资源；内容仍须人工审核。", ""]
    buttons=[]
    for item in rows:
        members=f" · {item['members']:,} 人" if item.get('members') is not None else ""
        lines.append(f"#{item['id']} {item['name']} · {item['kind']}{members}")
        buttons.append([InlineKeyboardButton(f"#{item['id']} {ss2_clean(item['name'],35)}",callback_data=f"ss4|detail|{item['id']}")])
    if not rows:lines.append("暂无候选。用户搜索并发现已核验的公开群频道后，会在这里积累。")
    lines.extend(["",f"第 {page}/{pages} 页"])
    nav=[]
    if page>1:nav.append(InlineKeyboardButton("⬅️ 上一页",callback_data=f"ss4|home|{page-1}"))
    if page<pages:nav.append(InlineKeyboardButton("下一页 ➡️",callback_data=f"ss4|home|{page+1}"))
    if nav:buttons.append(nav)
    buttons.append([InlineKeyboardButton("🔄 刷新",callback_data="ss4|home|1"),InlineKeyboardButton("⏸ 暂停发现" if enabled else "▶ 开启发现",callback_data=f"ss4|toggle|{0 if enabled else 1}")])
    buttons.append([InlineKeyboardButton("⬅️ 返回首页",callback_data="home")])
    await ss4_output(update,"\n".join(lines),InlineKeyboardMarkup(buttons),edit)


async def ss4_detail(update,candidate_id):
    item=ss4_get(candidate_id)
    if not item:
        await ss4_output(update,"候选不存在。",InlineKeyboardMarkup([[InlineKeyboardButton("返回候选列表",callback_data="ss4|home|1")]]));return
    members=f"{item['members']:,}" if item.get('members') is not None else "暂不可读取"
    text=(f"📋 自动发现候选 #{item['id']}\n\n名称：{item['name']}\n类型：{item['kind']}\n公开链接：{item['link']}\n发现时人数：{members}\n建议分类：{item['category']}\n发现时间：{item['created_at']}\n状态：{item['status']}\n\n"
          "已通过 Telegram 类型核验，但内容真实性、安全性及适合收录程度仍须人工检查。")
    if item.get('resource_id'):text+=f"\n已转交资源申请 #{item['resource_id']}，使用 /approveresource {item['resource_id']} 审核。"
    if item.get('note'):text+=f"\n结果：{item['note']}"
    rows=[[InlineKeyboardButton("查看公开群频道",url=item['link'])]]
    if item['status']=='pending':
        rows.append([InlineKeyboardButton("📂 调整分类",callback_data=f"ss4|categories|{candidate_id}"),InlineKeyboardButton("忽略候选",callback_data=f"ss4|ignoreask|{candidate_id}")])
        rows.append([InlineKeyboardButton("📥 转交正式待审核",callback_data=f"ss4|transferask|{candidate_id}")])
    rows.append([InlineKeyboardButton("⬅️ 候选列表",callback_data="ss4|home|1")])
    await ss4_output(update,text,InlineKeyboardMarkup(rows))


def ss4_transfer_worker(candidate_id,admin_id,local_keys):
    with _SS4_TRANSFER_LOCK:
        return ss4_transfer_locked(candidate_id,admin_id,local_keys)


def ss4_transfer_locked(candidate_id,admin_id,local_keys):
    item=ss4_get(candidate_id)
    if not item or item['status']!='pending':return '该候选已处理，请刷新列表。'
    # Recheck all live PostgreSQL rows, including rejected/disabled; never restore them via discovery.
    username=ss4_username(item['link'])
    if username in set(local_keys) or username in ss4_db_known(force=True):
        ss4_status(candidate_id,'duplicate','已存在于目录或数据库历史记录')
        return '该 Telegram 用户名已在目录或数据库历史记录中，已标记重复。'
    description=(f"【自动发现候选，管理员转交审核】Telegram公开{item['kind']}；发现时成员人数："
                 f"{item['members'] if item['members'] is not None else '暂不可读取'}。仅完成公开类型核验，内容需人工审核。")
    # We only call submit_resource following an authenticated admin action; created_by is that real actor.
    result=db.submit_resource(category=item['category'],name=item['name'][:80],link=item['link'],description=description[:500],user_id=admin_id)
    rid=int(result['id'])
    ss4_status(candidate_id,'transferred','管理员转交现有资源审核流程',rid)
    with _SS4_DB_LOCK:
        _SS4_CACHE['known'].add(username)
    return f"已转交正式待审核申请 #{rid}。尚未收录或发布，请使用 /approveresource {rid} 或 /pendingresources 继续审核。"


async def ss4_candidates_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员在私聊中使用。")
        return
    try:
        await ss4_home(update,edit=False)
    except Exception as exc:
        logger.warning("自动发现候选列表失败：%s",type(exc).__name__)
        await update.effective_message.reply_text("候选队列暂时无法读取。")


async def ss4_callback(update,context,payload):
    query=update.callback_query
    if not ss4_allowed(update):
        await query.answer("仅限超级管理员私聊使用。",show_alert=True);return
    await query.answer()
    try:
        parts=payload.split('|');action=parts[1];value=int(parts[2]);extra=parts[3] if len(parts)>3 else None
        if action=='home':await ss4_home(update,max(1,value));return
        if action=='toggle':
            if value not in (0,1):return
            ss4_set_enabled(value==1);await ss4_home(update);return
        if action=='detail':await ss4_detail(update,value);return
        item=ss4_get(value)
        if not item or item['status']!='pending':
            await ss4_detail(update,value);return
        if action=='categories':
            categories=ss4_category_choices()
            rows=[]
            # callback indices refer to the current authorized category list; recheck on selection.
            for offset in range(0,len(categories),3):
                rows.append([InlineKeyboardButton(name,callback_data=f"ss4|cat|{value}|{idx}") for idx,name in enumerate(categories[offset:offset+3],start=offset)])
            rows.append([InlineKeyboardButton("⬅️ 返回候选",callback_data=f"ss4|detail|{value}")])
            await ss4_output(update,"请选择资源分类。此操作不正式收录资源。",InlineKeyboardMarkup(rows));return
        if action=='cat':
            choices=ss4_category_choices();idx=int(extra)
            if idx<0 or idx>=len(choices):raise ValueError('category')
            ss4_set_category(value,choices[idx]);await ss4_detail(update,value);return
        if action in {'ignoreask','transferask'}:
            transfer=action=='transferask'
            text=(f"确认将候选 #{value}「{item['name']}」转交正式待审核？不会自动通过或发布。" if transfer else f"确认忽略候选 #{value}「{item['name']}」？它不会被自动重新加入候选队列。")
            rows=[[InlineKeyboardButton("确认转交" if transfer else "确认忽略",callback_data=f"ss4|{'transfer' if transfer else 'ignore'}|{value}"),InlineKeyboardButton("取消",callback_data=f"ss4|detail|{value}")]]
            await ss4_output(update,text,InlineKeyboardMarkup(rows));return
        if action=='ignore':ss4_status(value,'ignored','管理员忽略');await ss4_home(update);return
        if action=='transfer':
            # Prevent accidental double submission from stale/repeated clicks in this process.
            if item['category'] not in ss4_category_choices():
                await ss4_output(update,"分类已变更，请先重新选择分类。",InlineKeyboardMarkup([[InlineKeyboardButton("调整分类",callback_data=f"ss4|categories|{value}")]]));return
            import asyncio
            try:
                message=await asyncio.to_thread(ss4_transfer_worker,value,update.effective_user.id,ss4_local_keys(context))
            except Exception as exc:
                logger.warning("自动发现转交审核失败：%s",type(exc).__name__)
                message="暂时无法转交。候选仍保留，请先用 /pendingresources 检查是否已生成申请，再重试。"
            await ss4_output(update,message,InlineKeyboardMarkup([[InlineKeyboardButton("返回候选",callback_data="ss4|home|1"),InlineKeyboardButton("查看此候选",callback_data=f"ss4|detail|{value}")]]));return
    except Exception as exc:
        if "message is not modified" in str(exc).lower():return
        logger.warning("候选管理操作失败：%s",type(exc).__name__)
        await ss4_output(update,"候选操作暂时失败，请刷新列表。",InlineKeyboardMarkup([[InlineKeyboardButton("返回候选列表",callback_data="ss4|home|1")]]))
'''


def run():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--apply',action='store_true');args=p.parse_args()
    target=Path.cwd()/'bot.py'
    if not target.is_file():raise SystemExit('请先进入 C:\\apps\\tg-index-bot。')
    original=target.read_bytes();source=original.decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    if MARKER in source:raise SystemExit('自动发现 V4 已安装。')
    if '# SOUSOU_TELEGRAM_DEDUP_V31' not in source:raise SystemExit('预检失败：需要 Telegram 搜索 V3.1。')
    tree=ast.parse(source);funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    need={'ss3_render','ss3_cache_get','ss2_tg_info','ss2_clean','get_public_resource_catalog','menu_callback','home_keyboard','pending_resources_command','is_admin'}
    if need-funcs.keys():raise SystemExit(f'预检失败：缺少函数 {sorted(need-funcs.keys())}。')
    if 'db.submit_resource(' not in source:raise SystemExit('预检失败：现有资源提交接口未匹配。')
    database_path=target.parent/'database.py'
    if not database_path.is_file():raise SystemExit('预检失败：缺少 database.py。')
    database_tree=ast.parse(database_path.read_text(encoding='utf-8-sig'))
    dbf={n.name:n for n in database_tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if not {'connect','submit_resource'}<=dbf.keys():raise SystemExit('预检失败：数据库接口不匹配。')
    submit=dbf['submit_resource'];params={a.arg for a in submit.args.posonlyargs+submit.args.args+submit.args.kwonlyargs}
    if not {'category','name','link','description','user_id'}<=params:raise SystemExit('预检失败：资源提交参数不匹配。')
    names={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if names&funcs.keys():raise SystemExit('预检失败：函数命名冲突。')
    changes=[]
    # Add helpers before current Telegram renderer, then hook immediately after metadata verification.
    renderer=funcs['ss3_render'];changes.append((renderer.lineno-1,renderer.lineno-1,HELPERS.strip('\n')+'\n\n'))
    anchor=[n for n in renderer.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='filtered' for t in n.targets) and isinstance(n.value,ast.Call) and isinstance(n.value.func,ast.Name) and n.value.func.id=='ss3_filter']
    if len(anchor)!=1:raise SystemExit('预检失败：Telegram 搜索渲染钩子不匹配。')
    changes.append((anchor[0].lineno-1,anchor[0].lineno-1,'    ss4_schedule(context,items)\n'))
    menu=funcs['menu_callback'];assign=[n for n in menu.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='payload' for t in n.targets) and ast.unparse(n.value)=="query.data or ''"]
    if len(assign)!=1:raise SystemExit('预检失败：菜单回调路由入口不匹配。')
    changes.append((assign[0].end_lineno,assign[0].end_lineno,'    if payload.startswith("ss4|"):\n        await ss4_callback(update,context,payload)\n        return\n'))
    home=funcs['home_keyboard'];admin=[n for n in home.body if isinstance(n,ast.If) and isinstance(n.test,ast.Name) and n.test.id=='admin']
    if len(admin)!=1:raise SystemExit('预检失败：首页管理员按钮入口不匹配。')
    changes.append((admin[0].end_lineno,admin[0].end_lineno,'        rows.append([InlineKeyboardButton("🔎 自动发现审核",callback_data="ss4|home|1")])\n'))
    # Register command by matching the existing pending-resource handler; otherwise menu remains functional.
    cmd_anchor=[]
    for n in ast.walk(tree):
        if isinstance(n,ast.Expr) and isinstance(n.value,ast.Call) and isinstance(n.value.func,ast.Attribute) and n.value.func.attr=='add_handler' and n.value.args:
            inner=n.value.args[0]
            if isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=='CommandHandler' and any(isinstance(a,ast.Name) and a.id=='pending_resources_command' for a in inner.args):
                cmd_anchor.append(n)
    command_added=False
    if len(cmd_anchor)==1:
        n=cmd_anchor[0];indent=' '*n.col_offset;receiver=ast.unparse(n.value.func.value)
        changes.append((n.end_lineno,n.end_lineno,indent+receiver+'.add_handler(CommandHandler("discover_candidates", ss4_candidates_command))\n'));command_added=True
    lines=source.splitlines(keepends=True)
    for start,end,body in sorted(changes,key=lambda c:c[0],reverse=True):lines[start:end]=[body]
    result=''.join(lines);compile(result,str(target),'exec')
    print('预检通过：搜索中自动暂存经 Telegram 核验的公开群频道，用户名去重。')
    print('每日最多新增50条候选、待审核最多500条；管理员可暂停、调整分类、忽略或转交。')
    print('已处于数据库任意状态的链接不会自动进入候选；PostgreSQL 失联时停止采集。')
    print('默认只写独立本地候选队列，不记录搜索者ID或搜索词，不自动审核/发布。')
    print('管理员入口：私聊首页「自动发现审核」'+('，/discover_candidates' if command_added else '；本版本未找到命令注册锚点，使用首页入口。'))
    if not args.apply:print('当前仅预检，未修改 bot.py，也未重启。');return
    if original!=target.read_bytes():raise SystemExit('文件发生变化，取消写入。')
    stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f');folder=target.parent/'backups';folder.mkdir(exist_ok=True);backup=folder/f'bot.py.before_sousou_discovery_{stamp}.bak';shutil.copy2(target,backup)
    tmp=target.with_name(f'bot.py.discovery_{stamp}.tmp');encoding='utf-8-sig' if original.startswith(b'\xef\xbb\xbf') else 'utf-8';content=result.replace('\n','\r\n') if b'\r\n' in original else result
    try:
        tmp.write_bytes(content.encode(encoding));compile(tmp.read_text(encoding='utf-8-sig'),str(target),'exec');os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f'V4 自动发现已写入。备份：{backup}');print('尚未重启机器人；未修改 PostgreSQL。')

if __name__=='__main__':run()
