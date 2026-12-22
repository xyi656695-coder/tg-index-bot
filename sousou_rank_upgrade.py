# -*- coding: utf-8 -*-
"""搜搜 V7：真实主题热搜、近7日趋势、Telegram 资源点击榜及最新收录榜。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER="# SOUSOU_REAL_RANK_V7"
HELPERS=r'''
# SOUSOU_REAL_RANK_V7
_SS7_PAGE=8
_SS7_CACHE={}
_SS7_CACHE_LOCK=__import__("threading").Lock()


def ss7_topic_rows(days):
    from datetime import timedelta
    allowed={name for name,_ in _SS_PUBLIC_TOPICS}
    end=ss_today();start=end-timedelta(days=days-1)
    conn=ss_topic_connect()
    try:
        rows=conn.execute("SELECT day,topic,searches FROM topic_counts WHERE day BETWEEN ? AND ?",
                          (start.isoformat(),end.isoformat())).fetchall()
        return [(day,topic,int(count)) for day,topic,count in rows if topic in allowed and int(count)>0]
    finally:conn.close()


def ss7_topic_names():
    return [name for name,_ in _SS_PUBLIC_TOPICS]


def ss7_nav(action,days,page,pages,kind="all",category=-1):
    def cb(p):
        return f"ss7|hot|{days}|{p}" if action=="hot" else f"ss7|rank|{days}|{kind}|{category}|{p}"
    row=[]
    if page>1:row.append(InlineKeyboardButton("⬅️ 上一页",callback_data=cb(page-1)))
    if page<pages:row.append(InlineKeyboardButton("下一页 ➡️",callback_data=cb(page+1)))
    return [row] if row else []


async def ss7_hot(update,days=1,page=1,edit=True):
    import asyncio
    rows=[];lines=[f"🔥 搜搜｜{'今日' if days==1 else '近7日'}热门搜索",""]
    try:
        stats=await asyncio.to_thread(ss7_topic_rows,days)
        totals={}
        for _,topic,count in stats:totals[topic]=totals.get(topic,0)+count
        hot=sorted(totals.items(),key=lambda pair:(-pair[1],pair[0]))
    except Exception as exc:
        logger.warning("V7 热搜读取失败：%s",type(exc).__name__)
        hot=[];lines.append("统计暂时不可读取。")
    pages=max(1,(len(hot)+_SS7_PAGE-1)//_SS7_PAGE);page=max(1,min(page,pages))
    buttons=[]
    topics=ss7_topic_names()
    for index,(topic,count) in enumerate(hot[(page-1)*_SS7_PAGE:page*_SS7_PAGE],start=(page-1)*_SS7_PAGE+1):
        lines.append(f"{index}. {topic} · {count} 次")
        buttons.append(InlineKeyboardButton("🔍 "+topic,callback_data=f"ss7|find|{topics.index(topic)}"))
    if not hot and len(lines)==2:lines.append("暂无记录，待实际搜索积累。")
    for i in range(0,len(buttons),2):rows.append(buttons[i:i+2])
    rows+=ss7_nav("hot",days,page,pages)
    rows+=[[InlineKeyboardButton("今日",callback_data="ss7|hot|1|1"),InlineKeyboardButton("近7日",callback_data="ss7|hot|7|1"),
            InlineKeyboardButton("7日趋势",callback_data="ss7|trend")],
           [InlineKeyboardButton("🏆 资源榜",callback_data="ss7|rank|7|all|-1|1"),
            InlineKeyboardButton("⬅️ 首页",callback_data="home")]]
    lines+=["",f"第 {page}/{pages} 页","统计：私聊预设主题搜索记录，按UTC+8汇总；同用户同日同主题内存去重（重启后可能重新计数），不代表独立用户数。"]
    await ss51_report(update,"\n".join(lines),InlineKeyboardMarkup(rows),edit)


async def ss7_trend(update,edit=True):
    import asyncio
    from datetime import timedelta
    lines=["📈 搜搜｜近7日搜索趋势",""]
    try:
        stats=await asyncio.to_thread(ss7_topic_rows,7)
        daily={}
        for day,topic,count in stats:
            topics=daily.setdefault(day,{})
            topics[topic]=topics.get(topic,0)+count
        total=0
        for offset in range(6,-1,-1):
            day=(ss_today()-timedelta(days=offset)).isoformat()
            topics=daily.get(day,{})
            n=sum(topics.values());total+=n
            top=max(topics,key=lambda name:(topics[name],name)) if topics else ""
            lines.append(f"{day[5:]} · {n} 次"+(f" · {top}" if top else ""))
        lines+=["",f"七日合计：{total} 次主题记录"]
    except Exception as exc:
        logger.warning("V7 趋势读取失败：%s",type(exc).__name__)
        lines.append("趋势暂时不可读取。")
    lines.append("按UTC+8自然日汇总；没有记录的日期显示0，不代表没人搜索。")
    await ss51_report(update,"\n".join(lines),InlineKeyboardMarkup([
        [InlineKeyboardButton("今日热搜",callback_data="ss7|hot|1|1"),
         InlineKeyboardButton("近7日热搜",callback_data="ss7|hot|7|1")],
        [InlineKeyboardButton("返回首页",callback_data="home")]]),edit)


def ss7_directory_snapshot():
    # Only currently published directory entries. No unreviewed external search results.
    result=[]
    for g in DATA.get("groups",[]):
        if not isinstance(g,dict):continue
        link=str(g.get("link") or "").strip()
        username=ss4_username(link)
        rid=str(g.get("id") or g.get("directory_id") or "")
        if not username or not rid.isascii() or not rid.isdigit() or len(rid)>18:continue
        category=str(g.get("category") or "未分类")
        if category in {"黑灰产","博彩赌博","18禁成人内容"}:continue
        meta=ss3_cache_get(username)
        if meta and meta.get("exclude"):continue
        kind=meta.get("kind") if meta and meta.get("kind") in {"群组","频道"} else ""
        result.append({"id":rid,"username":username,"category":category,
                       "click_name":str(record_name(g,0))[:200],
                       "name":ss2_clean(g.get("name") or username,55),"kind":kind})
    return result


def ss7_db_snapshot(days):
    import time
    from datetime import timedelta
    day=ss_today()
    key=(day.isoformat(),days)
    with _SS7_CACHE_LOCK:
        now=time.monotonic()
        cached=_SS7_CACHE.get(key)
        if cached and now-cached[0]<30:return cached[1]
        with db.connect() as conn:
            clicks=conn.execute("""SELECT directory_id,name,category,SUM(clicks) AS total FROM resource_click_daily
                WHERE click_date BETWEEN %s AND %s GROUP BY directory_id,name,category""",
                (day-timedelta(days=days-1),day)).fetchall()
            managed=conn.execute("""SELECT id,link,status,reviewed_at,directory_id FROM resources
                WHERE link IS NOT NULL""").fetchall()
        data=({(str(r["directory_id"]),str(r["name"]),str(r["category"])):max(0,int(r["total"] or 0)) for r in clicks},
              [dict(r) for r in managed])
        _SS7_CACHE.clear()
        _SS7_CACHE[key]=(time.monotonic(),data)
        return data


def ss7_verified_types():
    conn=ss4_conn()
    try:
        return {str(r["username"]).casefold():str(r["kind"]) for r in conn.execute(
            "SELECT username,kind FROM discovery_candidates WHERE kind IN ('群组','频道')").fetchall()}
    finally:conn.close()


def ss7_review_time(value):
    if value is None:return (0,"")
    try:
        # PostgreSQL reviewed_at is a timestamp. Display in the same UTC+8 date basis.
        if value.tzinfo is None:value=value.replace(tzinfo=__import__("datetime").timezone.utc)
        return (value.timestamp(),value.astimezone(ss4_now().tzinfo).strftime("%m-%d %H:%M"))
    except (AttributeError,TypeError,ValueError,OverflowError):
        return (0,"")


def ss7_rank_data(snapshot,days,kind,category=None):
    clicks,managed=ss7_db_snapshot(days)
    try:
        verified=ss7_verified_types()
    except Exception as exc:
        logger.warning("V7 历史类型核验不可读取：%s",type(exc).__name__)
        verified={}
    histories={}
    for item in managed:
        key=ss4_username(item["link"])
        if key:histories.setdefault(key,[]).append(item)
    unique={}
    for item in snapshot:
        key=item["username"]
        history=histories.get(key,[])
        approved=[r for r in history if r["status"]=="approved"]
        # DB-managed resources in non-approved states are not eligible, even if an old JSON copy remains.
        if history and not approved:continue
        # If the exact directory ID is DB-managed and inactive, never give it a ranked opening button.
        linked=[r for r in history if r.get("directory_id") is not None and str(r["directory_id"])==item["id"]]
        if linked and not any(r["status"]=="approved" for r in linked):continue
        typed=item["kind"] or verified.get(key,"")
        if typed not in {"群组","频道"}:typed=""
        if kind=="groups" and typed!="群组":continue
        if kind=="channels" and typed!="频道":continue
        if kind=="cat" and item["category"]!=category:continue
        latest=max((ss7_review_time(r.get("reviewed_at")) for r in approved),default=(0,""))
        count=clicks.get((item["id"],item["click_name"],item["category"][:100]),0)
        record=unique.get(key)
        if record:
            if item["id"] not in record["seen_ids"]:
                record["clicks"]+=count;record["seen_ids"].add(item["id"])
            if latest[0]>record["reviewed"][0]:record["reviewed"]=latest
            if not record["kind"] and typed:record["kind"]=typed
        else:
            unique[key]=dict(item,kind=typed,clicks=count,seen_ids={item["id"]},reviewed=latest)
    results=list(unique.values())
    if kind=="latest":
        return sorted((r for r in results if r["reviewed"][0]>0),key=lambda r:(-r["reviewed"][0],r["name"]))[:100]
    return sorted((r for r in results if r["clicks"]>0),key=lambda r:(-r["clicks"],r["name"],r["username"]))[:100]


def ss7_categories():
    blocked={"黑灰产","博彩赌博","18禁成人内容","备用入口","客服专区"}
    return list(dict.fromkeys(str(c) for c in DATA.get("categories",[]) if isinstance(c,str) and c not in blocked))[:100]


async def ss7_rank(update,days=7,kind="all",category_index=-1,page=1,edit=True):
    import asyncio
    categories=ss7_categories()
    if kind=="cat":
        if not 0<=category_index<len(categories):kind="all";category_index=-1
    category=categories[category_index] if kind=="cat" else None
    titles={"all":"资源访问榜","groups":"群组访问榜","channels":"频道访问榜","latest":"最新收录榜","cat":(category or "")+" 访问榜"}
    rows=[];lines=[f"🏆 搜搜｜{titles[kind]}",""]
    if kind!="latest":lines.append(("今日" if days==1 else "近7日")+"目录访问记录")
    try:
        snapshot=ss7_directory_snapshot()
        results=await asyncio.to_thread(ss7_rank_data,snapshot,days,kind,category)
    except Exception as exc:
        logger.warning("V7 资源榜读取失败：%s",type(exc).__name__)
        results=[];lines.append("排行暂时不可读取。")
    pages=max(1,(len(results)+_SS7_PAGE-1)//_SS7_PAGE);page=max(1,min(page,pages))
    for index,item in enumerate(results[(page-1)*_SS7_PAGE:page*_SS7_PAGE],start=(page-1)*_SS7_PAGE+1):
        icon={"群组":"👥","频道":"📢"}.get(item["kind"],"🔗")
        info=f"审核时间 {item['reviewed'][1]}" if kind=="latest" else f"{item['clicks']} 次"
        lines.append(f"{index}. {icon} {item['name']} · {info}")
        rows.append([InlineKeyboardButton(f"{index}. {ss2_clean(item['name'],40)}",callback_data=f"open|{item['id']}")])
    if not results:lines.append("暂无符合条件的榜单记录。可浏览最新收录或其他分类。")
    rows+=ss7_nav("rank",days,page,pages,kind,category_index)
    rows+=[[InlineKeyboardButton("全部",callback_data=f"ss7|rank|{days}|all|-1|1"),
            InlineKeyboardButton("群组",callback_data=f"ss7|rank|{days}|groups|-1|1"),
            InlineKeyboardButton("频道",callback_data=f"ss7|rank|{days}|channels|-1|1")],
           [InlineKeyboardButton("今日",callback_data=f"ss7|rank|1|{'all' if kind=='latest' else kind}|{category_index}|1"),
            InlineKeyboardButton("近7日",callback_data=f"ss7|rank|7|{'all' if kind=='latest' else kind}|{category_index}|1"),
            InlineKeyboardButton("分类排行",callback_data=f"ss7|cats|{days}")],
           [InlineKeyboardButton("🆕 最新收录",callback_data="ss7|rank|7|latest|-1|1"),
            InlineKeyboardButton("🔥 热搜",callback_data="ss7|hot|1|1")],
           [InlineKeyboardButton("⬅️ 返回首页",callback_data="home")]]
    lines+=["",f"第 {page}/{pages} 页"]
    if kind=="latest":
        lines.append("按 PostgreSQL 实际审核时间倒序（UTC+8），最多100条；仅当前目录内已批准 Telegram。")
    else:
        lines.append("仅统计匹配当前名称/分类的目录打开记录（原10分钟去重规则，最多100条，约30秒缓存）；直接链接点击无法统计。")
        if kind in {"groups","channels"}:lines.append("群/频道分类基于 Telegram 当前缓存或历史核验，未知类型不进入分榜。")
    await ss51_report(update,"\n".join(lines),InlineKeyboardMarkup(rows),edit)


async def ss7_category_menu(update,days):
    categories=ss7_categories()
    rows=[]
    for offset in range(0,len(categories),3):
        rows.append([InlineKeyboardButton(ss2_clean(name,20),callback_data=f"ss7|rank|{days}|cat|{i}|1")
                     for i,name in enumerate(categories[offset:offset+3],start=offset)])
    rows.append([InlineKeyboardButton("返回资源榜",callback_data=f"ss7|rank|{days}|all|-1|1")])
    await ss51_report(update,"📂 选择 Telegram 资源分类",InlineKeyboardMarkup(rows))


async def ss7_callback(update,context,payload):
    query=update.callback_query
    parts=payload.split("|")
    try:
        action=parts[1]
        if action=="hot" and len(parts)==4:
            days,page=int(parts[2]),int(parts[3])
            if days not in {1,7} or not 1<=page<=100:raise ValueError
        elif action=="rank" and len(parts)==6:
            days,kind,idx,page=int(parts[2]),parts[3],int(parts[4]),int(parts[5])
            if days not in {1,7} or kind not in {"all","groups","channels","cat","latest"} or not 1<=page<=100:raise ValueError
        elif action=="cats" and len(parts)==3:
            days=int(parts[2])
            if days not in {1,7}:raise ValueError
        elif action=="find" and len(parts)==3:
            idx=int(parts[2])
            if not 0<=idx<len(ss7_topic_names()):raise ValueError
        elif action=="trend" and len(parts)==2:pass
        else:raise ValueError
    except (IndexError,ValueError,TypeError):
        await query.answer("榜单入口无效，请返回首页。",show_alert=True);return
    await query.answer()
    if action=="hot":await ss7_hot(update,days,page);return
    if action=="trend":await ss7_trend(update);return
    if action=="rank":await ss7_rank(update,days,kind,idx,page);return
    if action=="cats":await ss7_category_menu(update,days);return
    if action=="find":
        keyword=ss7_topic_names()[idx]
        ss_track_topic(update,context,keyword)
        try:await ss3_begin(update,context,keyword,edit=True)
        except Exception as exc:
            logger.warning("V7 热搜搜索失败：%s",type(exc).__name__)
            await ss51_report(update,"搜索暂不可用。",InlineKeyboardMarkup([[InlineKeyboardButton("返回热搜",callback_data="ss7|hot|1|1")]]))


async def ss7_hot_command(update,context):
    await ss7_hot(update,edit=False)


async def ss7_rank_command(update,context):
    await ss7_rank(update,edit=False)
'''


def run():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    target=Path.cwd()/"bot.py"
    if not target.is_file():raise SystemExit("请先进入机器人项目目录。")
    original=target.read_bytes()
    source=original.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
    if MARKER in source:raise SystemExit("V7 已安装，无需重复。")
    if "# SOUSOU_SCHEDULED_DISCOVERY_V6" not in source:raise SystemExit("预检失败：需要 V6。")
    tree=ast.parse(source)
    funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    need={"ss_topic_connect","ss_today","ss_track_topic","ss51_report","ss4_username","ss4_conn","ss3_cache_get","ss3_begin",
          "home_keyboard","ss_discover_keyboard","menu_callback","ss6_command","ss2_clean","record_name"}
    if need-funcs.keys():raise SystemExit(f"预检失败：缺少 {sorted(need-funcs.keys())}")
    if "_SS_PUBLIC_TOPICS" not in source or '"open|"' not in source:raise SystemExit("预检失败：现有主题或点击入口未匹配。")
    dbpath=target.parent/"database.py"
    if not dbpath.is_file():raise SystemExit("预检失败：缺少 database.py。")
    dbsource=dbpath.read_text(encoding="utf-8-sig")
    dbtree=ast.parse(dbsource)
    dbfunc={n.name:n for n in dbtree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if not {"connect","list_daily_popular_resources","review_resource_submission","list_directory_resources"}<=dbfunc.keys():
        raise SystemExit("预检失败：现有数据库读取接口不匹配。")
    snippet=ast.get_source_segment(dbsource,dbfunc["list_daily_popular_resources"])
    if not all(s in snippet for s in ("resource_click_daily","directory_id","click_date","clicks","name","category")):
        raise SystemExit("预检失败：原有每日点击统计表字段未匹配。")
    if not all(s in dbsource for s in ("reviewed_at","directory_id","resources")):
        raise SystemExit("预检失败：资源审核时间字段不匹配。")
    newnames={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if newnames&funcs.keys():raise SystemExit("预检失败：函数名冲突。")
    changes=[]
    h=funcs["home_keyboard"];d=funcs["ss_discover_keyboard"]
    changes.append((h.lineno-1,h.lineno-1,HELPERS.strip("\n")+"\n\n"))
    for node in (h,d):
        # Change only the four visible V1 hot/rank buttons. Preserve existing old callbacks for older messages.
        body=ast.get_source_segment(source,node)
        if body.count('callback_data="ss|hot|7|1"')!=1 or body.count('callback_data="popular_list"')!=1:
            raise SystemExit("预检失败：首页或发现按钮锚点不匹配。")
        changes.append((node.lineno-1,node.end_lineno,body.replace('callback_data="ss|hot|7|1"','callback_data="ss7|hot|1|1"').replace('callback_data="popular_list"','callback_data="ss7|rank|7|all|-1|1"')+"\n"))
    menu=funcs["menu_callback"]
    anchors=[n for n in menu.body if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('ss6|')"]
    if len(anchors)!=1:raise SystemExit("预检失败：V6 回调路由锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    if payload.startswith("ss7|"):\n        await ss7_callback(update,context,payload)\n        return\n'))
    cmds=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call) or not isinstance(n.value.func,ast.Attribute) or n.value.func.attr!="add_handler" or not n.value.args:continue
        inner=n.value.args[0]
        if isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=="CommandHandler":
            if any(isinstance(a,ast.Name) and a.id=="ss6_command" for a in inner.args):cmds.append(n)
            if any(isinstance(a,ast.Constant) and a.value in {"hot_topics","resource_rank"} for a in inner.args):raise SystemExit("预检失败：新命令已存在。")
    if len(cmds)!=1:raise SystemExit("预检失败：命令注册锚点不匹配。")
    n=cmds[0];indent=" "*n.col_offset;receiver=ast.unparse(n.value.func.value)
    changes.append((n.end_lineno,n.end_lineno,indent+receiver+'.add_handler(CommandHandler("hot_topics", ss7_hot_command))\n'+indent+receiver+'.add_handler(CommandHandler("resource_rank", ss7_rank_command))\n'))
    lines=source.splitlines(keepends=True)
    for lo,hi,b in sorted(changes,key=lambda c:(c[0],c[1]),reverse=True):lines[lo:hi]=[b]
    result="".join(lines)
    compile(result,str(target),"exec")
    print("预检通过：V7 今日热搜、近7日热搜和趋势、真实目录访问榜、群组榜、频道榜、分类榜、最新收录榜。")
    print("复用已有主题统计及 PostgreSQL 每日点击统计；仅当前目录有效 Telegram 资源，未知类型不进入群/频道分榜。")
    print("直达搜索链接保持不变；榜单打开按钮复用原统计/评价/举报流程，不虚构热度或用户人数。")
    print("不修改数据库结构，不采集用户原始查询，不改变收费、订单、审核和 V6 定时任务。")
    if not args.apply:print("当前仅预检，不修改 bot.py，不重启。");return
    if target.read_bytes()!=original:raise SystemExit("文件发生变化，取消写入。")
    stamp=datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backups=target.parent/"backups";backups.mkdir(exist_ok=True)
    backup=backups/f"bot.py.before_sousou_rank_{stamp}.bak";shutil.copy2(target,backup)
    tmp=target.with_name(f"bot.py.rank_{stamp}.tmp")
    encoding="utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        tmp.write_bytes((result.replace("\n","\r\n") if b"\r\n" in original else result).encode(encoding))
        compile(tmp.read_text(encoding="utf-8-sig"),str(target),"exec");os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f"V7 热搜与排行写入成功。备份：{backup}")
    print("尚未重启机器人，未修改数据库。")


if __name__=="__main__":
    run()
