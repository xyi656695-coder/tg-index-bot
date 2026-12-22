# -*- coding: utf-8 -*-
"""搜搜 V6：预算可控的定时发现；只进入 V4 候选队列。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER="# SOUSOU_SCHEDULED_DISCOVERY_V6"
HELPERS=r'''
# SOUSOU_SCHEDULED_DISCOVERY_V6
_SS6_KEY="ss6_schedule_v1"
_SS6_DAILY_QUERIES=8
_SS6_PER_CYCLE=2
_SS6_INTERVAL=6*60*60
_SS6_MIN_MANUAL=15*60
_SS6_BUSY=False
# Only preset public-interest topics; never send private search text or personal data.
_SS6_TOPICS=(
    "AI 工具 中文 Telegram 频道", "开源项目 编程开发 Telegram 中文",
    "科技资讯 软件工具 Telegram 中文", "学习教育 英语 学习 Telegram 中文",
    "游戏资讯 电竞 游戏攻略 Telegram 中文", "电影影评 影视资讯 Telegram 中文",
    "海外生活 菲律宾 华人 Telegram 群组", "东南亚 华人 新闻资讯 Telegram 中文",
    "效率工具 Python 开发 Telegram 中文", "网络安全 科普 防诈骗 Telegram 中文",
    "阅读 书评 科学科普 Telegram 中文", "数字生活 Linux 开源 Telegram 中文",
    "摄影 设计 创作 Telegram 中文", "求职 招聘 远程工作 Telegram 中文",
    "音乐资讯 播客 Telegram 中文", "旅行攻略 海外生活 Telegram 中文",
)


def ss6_background_limit():
    import time
    now=time.monotonic()
    _SS2_GLOBAL[:]=[x for x in _SS2_GLOBAL if now-x<60]
    # Share the global user-search throttle and leave room for ordinary searches.
    if len(_SS2_GLOBAL)>=35:return False
    _SS2_GLOBAL.append(now)
    return True


def ss6_state(conn):
    import json
    default={"enabled":False,"day":"","used":0,"index":0,"last_run":0,"next_due":0,
             "last_status":"尚未执行","last_added":0,"last_found":0,"last_verified":0,"total_added":0}
    row=conn.execute("SELECT value FROM discovery_settings WHERE key=?",(_SS6_KEY,)).fetchone()
    if row:
        value=json.loads(row["value"])
        if not isinstance(value,dict):raise ValueError("invalid schedule state")
        default.update(value)
    if default["day"]!=ss4_now().date().isoformat():
        default.update(day=ss4_now().date().isoformat(),used=0)
    if not 0<=int(default["used"])<=_SS6_DAILY_QUERIES:raise ValueError("invalid daily budget")
    return default


def ss6_save(conn,state):
    import json
    conn.execute("INSERT INTO discovery_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (_SS6_KEY,json.dumps(state,ensure_ascii=False,separators=(",",":"))))


def ss6_counts(conn):
    today=conn.execute("SELECT COUNT(*) FROM discovery_candidates WHERE created_day=?",(ss4_now().date().isoformat(),)).fetchone()[0]
    pending=conn.execute("SELECT COUNT(*) FROM discovery_candidates WHERE status='pending'").fetchone()[0]
    return int(today),int(pending)


def ss6_set_enabled(enabled):
    conn=ss4_conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            state=ss6_state(conn)
            state["enabled"]=bool(enabled)
            # Enabling does not bypass an existing due time or reserved daily budget.
            ss6_save(conn,state)
    finally:conn.close()


def ss6_reason(conn,state,manual=False):
    import time
    now=time.time()
    if not state["enabled"]:return "定时发现已暂停"
    if not ss4_enabled(conn):return "V4 自动发现总开关已暂停"
    if int(state["used"])>=_SS6_DAILY_QUERIES:return "今日搜索预算已用完"
    today,pending=ss6_counts(conn)
    if today>=_SS4_DAILY_LIMIT:return "今日候选新增已达总上限"
    if pending>=_SS4_PENDING_LIMIT:return "候选待审核已达上限"
    if manual:
        if now-float(state["last_run"])<_SS6_MIN_MANUAL:return "距上次运行不足15分钟"
    elif now<float(state["next_due"]):return "尚未到下次执行时间"
    return ""


def ss6_check(manual=False):
    conn=ss4_conn()
    try:return ss6_reason(conn,ss6_state(conn),manual)
    finally:conn.close()


def ss6_is_active():
    conn=ss4_conn()
    try:return bool(ss6_state(conn)["enabled"] and ss4_enabled(conn))
    finally:conn.close()


def ss6_reserve(manual=False):
    import time
    conn=ss4_conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            state=ss6_state(conn)
            reason=ss6_reason(conn,state,manual)
            if reason:return [],reason,""
            n=min(_SS6_PER_CYCLE,_SS6_DAILY_QUERIES-int(state["used"]))
            start=int(state["index"])%len(_SS6_TOPICS)
            queries=[_SS6_TOPICS[(start+i)%len(_SS6_TOPICS)] for i in range(n)]
            now=time.time()
            # Persist reservation before any external API call, including across crashes/restarts.
            state.update(used=int(state["used"])+n,index=(start+n)%len(_SS6_TOPICS),
                         last_run=now,next_due=now+_SS6_INTERVAL,last_status="已预约运行，结果待记录",
                         last_added=0,last_found=0,last_verified=0)
            ss6_save(conn,state)
            return queries,"",state["day"]
    finally:conn.close()


def ss6_finish(status,found,verified,added):
    conn=ss4_conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            state=ss6_state(conn)
            state.update(last_status=status,last_added=int(added),last_found=int(found),
                         last_verified=int(verified),total_added=int(state["total_added"])+int(added))
            ss6_save(conn,state)
    finally:conn.close()


def ss6_known_local():
    conn=ss4_conn()
    try:
        return {str(r["username"]).casefold() for r in conn.execute("SELECT username FROM discovery_candidates").fetchall()}
    finally:conn.close()


def ss6_status_text():
    import datetime as _dt
    conn=ss4_conn()
    try:
        state=ss6_state(conn)
        today,pending=ss6_counts(conn)
        def fmt(timestamp):
            if not timestamp:return "尚未执行"
            return _dt.datetime.fromtimestamp(float(timestamp),ss4_now().tzinfo).strftime("%m-%d %H:%M")
        return "\n".join([
            "🕒 搜搜｜定时发现",
            "独立定时开关："+("开启" if state["enabled"] else "暂停"),
            "V4 自动发现总开关："+("开启" if ss4_enabled(conn) else "暂停"),
            f"今日预留搜索次数：{state['used']}/{_SS6_DAILY_QUERIES}",
            f"今日全部候选新增：{today}/{_SS4_DAILY_LIMIT} · 待审核：{pending}/{_SS4_PENDING_LIMIT}",
            "周期：约每6小时；每轮最多2次搜索",
            "最近运行："+fmt(state["last_run"]),
            "计划下次："+(fmt(state["next_due"]) if state["next_due"] else "开启后等待调度"),
            "最近结果："+str(state["last_status"]),
            f"最近发现 {state['last_found']} · 核验 {state['last_verified']} · 新增 {state['last_added']}",
            f"定时累计新增：{state['total_added']}",
            "运行中" if _SS6_BUSY else "","",
            "仅搜索预设公开主题；每次搜索最多尝试主、备用两个接口。候选仍需人工审核，不会自动发布。"])
    finally:conn.close()


def ss6_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("开启定时",callback_data="ss6|on"),InlineKeyboardButton("暂停定时",callback_data="ss6|off")],
        [InlineKeyboardButton("立即执行一轮",callback_data="ss6|run"),InlineKeyboardButton("刷新状态",callback_data="ss6|status")],
        [InlineKeyboardButton("返回自动发现审核",callback_data="ss4|home|1")]])


async def ss6_run(context,manual=False,notify_chat=None):
    import asyncio
    global _SS6_BUSY
    if _SS6_BUSY:
        if notify_chat is not None:
            try:await context.bot.send_message(chat_id=notify_chat,text="已有定时发现任务运行中。",parse_mode=None)
            except Exception:pass
        return
    _SS6_BUSY=True
    found=verified=added=0
    reserved=False
    message=""
    try:
        reason=await asyncio.to_thread(ss6_check,manual)
        if reason:
            message=reason
            return
        # Fail closed before consuming external search credits if PostgreSQL is unavailable.
        keys=ss4_local_keys(context)
        known=await asyncio.to_thread(ss4_db_known,True)
        queued=await asyncio.to_thread(ss6_known_local)
        queries,reason,reserved_day=await asyncio.to_thread(ss6_reserve,manual)
        if not queries:
            message=reason
            return
        reserved=True
        for keyword in queries:
            if not await asyncio.to_thread(ss6_is_active):
                message="管理员暂停，剩余搜索已停止"
                break
            if ss4_now().date().isoformat()!=reserved_day:
                message="已跨日，未使用的预算不补跑";break
            if await asyncio.to_thread(ss6_capacity_full):
                message="候选容量已达上限，提前结束";break
            rows,provider,status=await ss2_fetch_remote(None,keyword,"telegram",background=True)
            if status not in {"ok","cache"}:
                # A provider/rate-limit failure stops this cycle instead of escalating retries.
                message="搜索接口暂不可用或限流，提前结束"
                break
            items=ss3_merge([],rows)
            items=[i for i in items if i["username"].casefold() not in known|keys|queued]
            found+=len(items)
            # Reuse the shared Telegram API throttle; never store unverified previews.
            checked=await ss3_enrich(context,items,max_lookups=8) if items else []
            records=ss4_verified_records(checked)
            verified+=len(records)
            if records and await asyncio.to_thread(ss6_is_active):
                # Recheck live DB before persisting; do not rely on V4's cached history
                # if connectivity was lost while the external lookup was running.
                known=await asyncio.to_thread(ss4_db_known,True)
                keys=ss4_local_keys(context)
                records=[r for r in records if r["username"] not in known|keys]
                count=await asyncio.to_thread(ss4_store_worker,records,keys)
                added+=count
                queued=await asyncio.to_thread(ss6_known_local)
            if not await asyncio.to_thread(ss6_is_active):
                message="管理员暂停，剩余搜索已停止";break
            if await asyncio.to_thread(ss6_capacity_full):
                message="候选容量已达上限，提前结束";break
            if keyword!=queries[-1]:await asyncio.sleep(2)
        if not message:message="本轮完成"
    except Exception as exc:
        logger.warning("V6 定时发现停止：%s",type(exc).__name__)
        message="运行失败或数据库不可用，已停止本轮"
    finally:
        if reserved:
            try:await asyncio.to_thread(ss6_finish,message or "任务中断",found,verified,added)
            except Exception as exc:logger.warning("V6 定时结果暂存失败：%s",type(exc).__name__)
        _SS6_BUSY=False
        if reserved:logger.info("V6 定时发现：%s；发现=%s，核验=%s，新增=%s",message,found,verified,added)
        if notify_chat is not None:
            try:
                await context.bot.send_message(chat_id=notify_chat,
                    text=f"🕒 定时发现：{message or '任务中断'}\n发现 {found} · 核验 {verified} · 新增 {added}\n/discover_schedule 查看状态。",parse_mode=None)
            except Exception as exc:logger.warning("V6 手动执行结果发送失败：%s",type(exc).__name__)


def ss6_capacity_full():
    conn=ss4_conn()
    try:
        a,b=ss6_counts(conn)
        return a>=_SS4_DAILY_LIMIT or b>=_SS4_PENDING_LIMIT
    finally:conn.close()


async def ss6_tick(context):
    await ss6_run(context)


async def ss6_admin_action(update,context,action,edit=False):
    import asyncio
    try:
        if action in {"on","off"}:
            await asyncio.to_thread(ss6_set_enabled,action=="on")
        if action=="run":
            if _SS6_BUSY:
                await ss51_report(update,"已有定时发现任务运行中。",ss6_keyboard(),edit=edit);return
            reason=await asyncio.to_thread(ss6_check,True)
            if reason:
                await ss51_report(update,reason,ss6_keyboard(),edit=edit);return
            # Real authenticated admin requested the run; no user identity is sent to search APIs.
            task=ss6_run(context,manual=True,notify_chat=update.effective_chat.id)
            try:context.application.create_task(task)
            except Exception:
                task.close();raise
            await ss51_report(update,"已请求启动一轮定时发现，结束后将发送结果。",ss6_keyboard(),edit=edit)
            return
        report=await asyncio.to_thread(ss6_status_text)
        if context.application.job_queue is None:
            report+="\n注意：当前 JobQueue 不可用，自动定时未注册；手动执行仍可用。"
        await ss51_report(update,report,ss6_keyboard(),edit=edit)
    except Exception as exc:
        logger.warning("V6 管理操作失败：%s",type(exc).__name__)
        await ss51_report(update,"定时发现状态暂时不可读取。",ss6_keyboard(),edit=edit)


async def ss6_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    args=context.args or []
    if len(args)>1 or (args and args[0] not in {"status","on","off","run"}):
        await ss51_report(update,"用法：/discover_schedule [status|on|off|run]",ss6_keyboard(),edit=False);return
    await ss6_admin_action(update,context,args[0] if args else "status",edit=False)


async def ss6_callback(update,context,payload):
    if not ss4_allowed(update):
        await update.callback_query.answer("仅限超级管理员私聊使用。",show_alert=True);return
    parts=payload.split("|")
    if len(parts)!=2 or parts[1] not in {"status","on","off","run"}:
        await update.callback_query.answer("无效操作。",show_alert=True);return
    await update.callback_query.answer()
    await ss6_admin_action(update,context,parts[1],edit=True)
'''


def run():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    target=Path.cwd()/"bot.py"
    if not target.is_file():raise SystemExit("请先进入机器人项目目录。")
    original=target.read_bytes()
    source=original.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
    if MARKER in source:raise SystemExit("V6 已安装，无需重复。")
    if "# SOUSOU_DISCOVERY_BATCH_REVIEW_V51" not in source:raise SystemExit("预检失败：需要 V5.1。")
    tree=ast.parse(source)
    funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    required={"ss2_fetch_remote","ss2_remote_limit","ss3_merge","ss3_enrich","ss4_verified_records","ss4_store_worker",
              "ss4_conn","ss4_now","ss4_enabled","ss4_local_keys","ss4_db_known","ss4_allowed","ss4_home",
              "ss51_report","ss51_status_command","menu_callback"}
    if required-funcs.keys():raise SystemExit(f"预检失败：缺少 {sorted(required-funcs.keys())}")
    names={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if names&funcs.keys():raise SystemExit("预检失败：函数名冲突。")
    for symbol in ("_SS2_GLOBAL","_SS4_DAILY_LIMIT","_SS4_PENDING_LIMIT"):
        if symbol not in source:raise SystemExit("预检失败：现有预算符号缺失。")
    changes=[]
    fetch=funcs["ss2_fetch_remote"]
    if ast.unparse(fetch.args)!="update, query, scope" or not isinstance(fetch,ast.AsyncFunctionDef):
        raise SystemExit("预检失败：搜索接口签名不匹配。")
    if source.splitlines()[fetch.lineno-1].strip()!="async def ss2_fetch_remote(update, query, scope):":
        raise SystemExit("预检失败：搜索接口定义格式不匹配。")
    checks=[n for n in fetch.body if isinstance(n,ast.If) and ast.unparse(n.test)=="not ss2_remote_limit(update)"]
    if len(checks)!=1:raise SystemExit("预检失败：搜索限流锚点不匹配。")
    segment=ast.get_source_segment(source,fetch)
    if "include_domains" not in segment or "ss2_normalize_remote" not in segment:
        raise SystemExit("预检失败：搜索域名限制不匹配。")
    changes.append((fetch.lineno-1,fetch.lineno,'async def ss2_fetch_remote(update, query, scope, *, background=False):\n    if background and scope!="telegram":\n        return [], "", "error"\n'))
    check=checks[0]
    if check.col_offset!=4:raise SystemExit("预检失败：搜索限流缩进异常。")
    changes.append((check.lineno-1,check.lineno,'    if not (ss6_background_limit() if background else ss2_remote_limit(update)):\n'))
    home=funcs["ss4_home"]
    changes.append((home.lineno-1,home.lineno-1,HELPERS.strip("\n")+"\n\n"))
    anchors=[n for n in home.body if isinstance(n,ast.Expr) and isinstance(n.value,ast.Await) and isinstance(n.value.value,ast.Call) and isinstance(n.value.value.func,ast.Name) and n.value.value.func.id=="ss4_output"]
    if len(anchors)!=1:raise SystemExit("预检失败：自动发现菜单按钮锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    buttons.insert(len(buttons)-1,[InlineKeyboardButton("🕒 定时发现",callback_data="ss6|status")])\n'))
    menu=funcs["menu_callback"]
    anchors=[n for n in menu.body if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('ss51|')"]
    if len(anchors)!=1:raise SystemExit("预检失败：V5.1 菜单路由锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    if payload.startswith("ss6|"):\n        await ss6_callback(update,context,payload)\n        return\n'))
    cmds=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call) or not isinstance(n.value.func,ast.Attribute) or n.value.func.attr!="add_handler" or not n.value.args:continue
        inner=n.value.args[0]
        if isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=="CommandHandler" and any(isinstance(a,ast.Name) and a.id=="ss51_status_command" for a in inner.args):cmds.append(n)
    if len(cmds)!=1:raise SystemExit("预检失败：命令注册锚点不匹配。")
    n=cmds[0];indent=" "*n.col_offset;receiver=ast.unparse(n.value.func.value)
    registration=(indent+receiver+'.add_handler(CommandHandler("discover_schedule", ss6_command))\n'
                  +indent+f'if {receiver}.job_queue is not None:\n'
                  +indent+f'    {receiver}.job_queue.run_repeating(ss6_tick,interval=900,first=60,name="sousou_discovery_v6")\n'
                  +indent+'else:\n'+indent+'    logger.warning("V6 定时发现：JobQueue 不可用，未注册定时器")\n')
    changes.append((n.end_lineno,n.end_lineno,registration))
    lines=source.splitlines(keepends=True)
    for lo,hi,body in sorted(changes,key=lambda c:c[0],reverse=True):lines[lo:hi]=[body]
    result="".join(lines)
    compile(result,str(target),"exec")
    print("预检通过：V6 定时主动发现、预设关键词轮换、每日预算、手动运行及管理员开关。")
    print("默认暂停；开启后约每6小时最多2次搜索，每日最多8次（含手动；主/备用最多16次接口请求）。")
    print("沿用 V4 Telegram 核验、每日50条、待审核500条、历史去重及 PostgreSQL 失联停止保护。")
    print("不自动审核、发布或修改 PostgreSQL；原搜索限流仍保留，不使用虚构用户ID。")
    if not args.apply:
        print("当前仅预检，不修改 bot.py，不重启。");return
    if target.read_bytes()!=original:raise SystemExit("文件发生变化，取消写入。")
    stamp=datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backups=target.parent/"backups";backups.mkdir(exist_ok=True)
    backup=backups/f"bot.py.before_sousou_schedule_{stamp}.bak"
    shutil.copy2(target,backup)
    tmp=target.with_name(f"bot.py.schedule_{stamp}.tmp")
    encoding="utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        tmp.write_bytes((result.replace("\n","\r\n") if b"\r\n" in original else result).encode(encoding))
        compile(tmp.read_text(encoding="utf-8-sig"),str(target),"exec")
        os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f"V6 定时发现写入成功。备份：{backup}")
    print("尚未重启机器人，定时发现默认暂停。")


if __name__=="__main__":
    run()
