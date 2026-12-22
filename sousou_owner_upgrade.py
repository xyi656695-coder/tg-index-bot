# -*- coding: utf-8 -*-
"""搜搜 V8：公开群频道创建者认证、认领、自助收录及信息更新申请。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER="# SOUSOU_OWNER_CENTER_V8"
HELPERS=r'''
# SOUSOU_OWNER_CENTER_V8
_SS8_USERS={}
_SS8_GLOBAL=[]


def ss8_private(update):
    return bool(update.effective_user and update.effective_chat and update.effective_chat.type=="private")


def ss8_username(value):
    import re
    raw=str(value or "").strip()
    m=re.fullmatch(r"@([A-Za-z][A-Za-z0-9_]{3,31})",raw)
    if not m:m=re.fullmatch(r"https://(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,31})/?",raw,re.I)
    if not m:raise ValueError("请发送公开群频道的 @用户名 或 https://t.me/用户名，不支持邀请链接、帖子链接和私有群。")
    return m.group(1).casefold()


def ss8_allow_verify(actor):
    import time
    now=time.monotonic()
    _SS8_GLOBAL[:]=[x for x in _SS8_GLOBAL if now-x<60]
    for uid,recent in list(_SS8_USERS.items()):
        remain=[x for x in recent if now-x<60]
        if remain:_SS8_USERS[uid]=remain
        else:_SS8_USERS.pop(uid,None)
    if len(_SS8_GLOBAL)>=12 or len(_SS8_USERS.get(actor,[]))>=4:
        raise ValueError("身份验证请求达到限流，请稍后再试。")
    _SS8_GLOBAL.append(now);_SS8_USERS.setdefault(actor,[]).append(now)


def ss8_member_status(member):
    return str(getattr(getattr(member,"status",""),"value",getattr(member,"status","")))


async def ss8_verify(context,username,owner_id,actor_id,expected_chat_id=None):
    import asyncio
    ss8_allow_verify(actor_id)
    try:
        chat=await asyncio.wait_for(context.bot.get_chat(chat_id="@"+username),timeout=8)
        kind=str(getattr(getattr(chat,"type",""),"value",getattr(chat,"type","")))
        chat_id=int(chat.id)
        actual=str(getattr(chat,"username","") or "").casefold()
        if kind not in {"supergroup","channel"} or actual!=username or chat_id>=0:
            raise ValueError("无法确认该公开群频道的用户名与类型。")
        if expected_chat_id is not None and chat_id!=int(expected_chat_id):
            raise ValueError("用户名对应的群频道已变化，请联系管理员核查。")
        bot_id=int(context.bot.id)
        bot_member=await asyncio.wait_for(context.bot.get_chat_member(chat_id=chat_id,user_id=bot_id),timeout=8)
        if ss8_member_status(bot_member)!="administrator":
            raise ValueError("请先将 @bqyc_bot 添加为该群频道管理员，再重新验证。")
        member=await asyncio.wait_for(context.bot.get_chat_member(chat_id=chat_id,user_id=int(owner_id)),timeout=8)
        if ss8_member_status(member)!="creator" or int(getattr(getattr(member,"user",None),"id",0))!=int(owner_id):
            raise ValueError("仅 Telegram 当前群主或频道创建者可认领；普通管理员暂不支持。")
        title=str(getattr(chat,"title","") or "").strip()[:80]
        description=str(getattr(chat,"description","") or "").strip()[:500]
        if len(title)<2:raise ValueError("群频道标题太短，请完善资料。")
        return {"chat_id":chat_id,"username":username,"name":title,
                "description":description,"kind":"频道" if kind=="channel" else "群组","link":"https://t.me/"+username}
    except ValueError:raise
    except Exception as exc:
        logger.warning("V8 Telegram 身份核验失败：%s",type(exc).__name__)
        raise ValueError("Telegram 身份验证暂时无法完成。请确认机器人已成为管理员、链接有效，稍后重试。") from None


def ss8_conn():
    import sqlite3
    folder=Path(__file__).resolve().parent.parent/"tg-index-bot-data"
    folder.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(str(folder/"sousou_owner_center.sqlite3"),timeout=3)
    c.row_factory=sqlite3.Row
    try:
        c.execute("""CREATE TABLE IF NOT EXISTS owner_claims (
          chat_id INTEGER PRIMARY KEY,username TEXT NOT NULL UNIQUE COLLATE NOCASE,
          owner_id INTEGER NOT NULL,name TEXT NOT NULL,kind TEXT NOT NULL,
          resource_id INTEGER,verified_at TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS owner_submit_budget (
          day TEXT NOT NULL,owner_id INTEGER NOT NULL,used INTEGER NOT NULL,
          PRIMARY KEY(day,owner_id))""")
        c.execute("""CREATE TABLE IF NOT EXISTS owner_updates (
          id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER NOT NULL,username TEXT NOT NULL,
          owner_id INTEGER NOT NULL,name TEXT NOT NULL,description TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processed','rejected')),
          created_at TEXT NOT NULL,processed_at TEXT,reviewer_id INTEGER)""")
        c.commit();return c
    except Exception:
        c.close();raise


def ss8_claim_by_chat(chat_id):
    c=ss8_conn()
    try:
        r=c.execute("SELECT * FROM owner_claims WHERE chat_id=?",(chat_id,)).fetchone()
        return dict(r) if r else None
    finally:c.close()


def ss8_assert_username(c,profile):
    row=c.execute("SELECT chat_id FROM owner_claims WHERE username=?",(profile["username"],)).fetchone()
    if row and int(row["chat_id"])!=profile["chat_id"]:
        raise ValueError("该用户名曾绑定另一个群频道，请联系官方管理员核查。")


def ss8_save_claim(profile,owner_id,resource_id):
    c=ss8_conn()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            ss8_assert_username(c,profile)
            c.execute("""INSERT INTO owner_claims(chat_id,username,owner_id,name,kind,resource_id,verified_at)
              VALUES(?,?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET username=excluded.username,
              owner_id=excluded.owner_id,name=excluded.name,kind=excluded.kind,
              resource_id=excluded.resource_id,verified_at=excluded.verified_at""",
              (profile["chat_id"],profile["username"],owner_id,profile["name"],profile["kind"],resource_id,ss4_now().isoformat(timespec="seconds")))
    finally:c.close()


def ss8_my_rows(owner_id,page):
    c=ss8_conn()
    try:
        total=int(c.execute("SELECT COUNT(*) FROM owner_claims WHERE owner_id=?",(owner_id,)).fetchone()[0])
        pages=max(1,(total+7)//8);page=max(1,min(page,pages))
        rows=c.execute("SELECT * FROM owner_claims WHERE owner_id=? ORDER BY verified_at DESC LIMIT 8 OFFSET ?",
                       (owner_id,(page-1)*8)).fetchall()
        return [dict(r) for r in rows],page,pages,total
    finally:c.close()


def ss8_directory(username):
    return [dict(g) for g in DATA.get("groups",[]) if isinstance(g,dict) and ss4_username(g.get("link"))==username]


def ss8_resource_history(username):
    with db.connect() as c:
        rows=c.execute("SELECT id,link,status,directory_id FROM resources WHERE link IS NOT NULL").fetchall()
    return [dict(r) for r in rows if ss4_username(r["link"])==username]


def ss8_active(directory,history):
    if len(directory)!=1:return False
    if not history:return True
    approved=[r for r in history if r["status"]=="approved"]
    if not approved:return False
    rid=str(directory[0].get("id") or directory[0].get("directory_id") or "")
    linked=[r for r in history if r.get("directory_id") is not None and str(r["directory_id"])==rid]
    return not linked or any(r["status"]=="approved" for r in linked)


def ss8_registered_resource(history):
    approved=[int(r["id"]) for r in history if r["status"]=="approved"]
    return approved[0] if len(approved)==1 else None


def ss8_reserve_submit(owner_id,profile):
    day=ss4_now().date().isoformat();c=ss8_conn()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            ss8_assert_username(c,profile)
            n=int(c.execute("SELECT COALESCE(SUM(used),0) FROM owner_submit_budget WHERE day=? AND owner_id=?",(day,owner_id)).fetchone()[0])
            total=int(c.execute("SELECT COALESCE(SUM(used),0) FROM owner_submit_budget WHERE day=?",(day,)).fetchone()[0])
            if n>=3 or total>=30:raise ValueError("自助收录今日额度已用完，请稍后再试。")
            c.execute("""INSERT INTO owner_submit_budget(day,owner_id,used) VALUES(?,?,1)
                ON CONFLICT(day,owner_id) DO UPDATE SET used=used+1""",(day,owner_id))
            c.execute("DELETE FROM owner_submit_budget WHERE day<?",((ss4_now().date()-__import__("datetime").timedelta(days=35)).isoformat(),))
    finally:c.close()


def ss8_submit_worker(profile,category,owner_id,local_keys):
    with _SS4_TRANSFER_LOCK:
        if category not in ss4_category_choices():raise ValueError("分类不可用。")
        if profile["username"] in local_keys or profile["username"] in ss4_db_known(force=True):
            raise ValueError("链接已经收录、提交或存在历史审核记录；已收录资源请使用认领入口。")
        ss8_reserve_submit(owner_id,profile)
        result=db.submit_resource(category=category,name=profile["name"],link=profile["link"],
                                  description=profile["description"],user_id=owner_id)
        rid=int(result["id"])
        saved=True
        try:ss8_save_claim(profile,owner_id,rid)
        except Exception as exc:
            logger.warning("V8 已提交但本地认领登记失败 #%s：%s",rid,type(exc).__name__)
            saved=False
        return rid,saved


def ss8_click_stats(directory):
    item=directory[0]
    rid=str(item.get("id") or item.get("directory_id") or "")
    key=(rid,str(record_name(item,0))[:200],str(item.get("category") or "未分类")[:100])
    return [ss7_db_snapshot(days)[0].get(key,0) for days in (1,7)]


def ss8_update_save(owner_id,profile):
    c=ss8_conn()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            ss8_assert_username(c,profile)
            claim=c.execute("SELECT owner_id FROM owner_claims WHERE chat_id=?",(profile["chat_id"],)).fetchone()
            if not claim or int(claim["owner_id"])!=owner_id:raise ValueError("请先认领该资源。")
            existing=c.execute("SELECT id FROM owner_updates WHERE chat_id=? AND status='pending'",(profile["chat_id"],)).fetchone()
            if existing:raise ValueError(f"该群频道已有待处理更新申请 #{existing['id']}。")
            if int(c.execute("SELECT COUNT(*) FROM owner_updates WHERE owner_id=? AND status='pending'",(owner_id,)).fetchone()[0])>=5:
                raise ValueError("待处理更新申请已达上限。")
            row=c.execute("""INSERT INTO owner_updates(chat_id,username,owner_id,name,description,created_at)
                             VALUES(?,?,?,?,?,?)""",(profile["chat_id"],profile["username"],owner_id,profile["name"],
                                                       profile["description"],ss4_now().isoformat(timespec="seconds")))
            return int(row.lastrowid)
    finally:c.close()


def ss8_update_rows():
    c=ss8_conn()
    try:
        rows=c.execute("SELECT * FROM owner_updates WHERE status='pending' ORDER BY id LIMIT 10").fetchall()
        return [dict(r) for r in rows]
    finally:c.close()


def ss8_update_get(request_id):
    c=ss8_conn()
    try:
        r=c.execute("SELECT * FROM owner_updates WHERE id=?",(request_id,)).fetchone()
        return dict(r) if r else None
    finally:c.close()


def ss8_update_close(request_id,status,reviewer):
    c=ss8_conn()
    try:
        with c:
            return c.execute("""UPDATE owner_updates SET status=?,processed_at=?,reviewer_id=?
                WHERE id=? AND status='pending'""",(status,ss4_now().isoformat(timespec="seconds"),reviewer,request_id)).rowcount==1
    finally:c.close()


def ss8_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("我的群频道",callback_data="ss8|my|1"),InlineKeyboardButton("免费收录",callback_data="ss8|submit")],
        [InlineKeyboardButton("认领已收录资源",callback_data="ss8|claim"),InlineKeyboardButton("资料更新申请",callback_data="ss8|update")],
        [InlineKeyboardButton("📣 推广服务",callback_data="advertise_start"),InlineKeyboardButton("返回首页",callback_data="home")]])


def ss8_help():
    return ("🛠 搜搜｜群主运营中心\n\n"
            "请先把 @bqyc_bot 添加为公开群频道管理员，再用当前创建者本人进行验证。"
            "无需为了认领授权发帖或删除消息。仅本地登记公开群频道与创建者 Telegram ID 的绑定，不向其他普通用户公开该ID。\n\n"
            "• 免费收录：核验后进入原有人工审核\n"
            "• 认领：绑定已收录群频道（仅当前创建者）\n"
            "• 我的群频道：身份复核及目录访问统计\n"
            "• 资料更新：提交名称/简介同步申请")


def ss8_instruction(action):
    if action=="claim":
        return "认领已收录资源\n\n在私聊发送：/owner_claim @公开用户名\n机器人必须已在对应群频道中成为管理员，申请人必须是当前创建者。"
    if action=="submit":
        return ("免费收录\n\n在私聊发送：/owner_submit @公开用户名 分类\n例如：/owner_submit @yourchannel 实用工具\n"
                "将核验当前创建者身份并预览 Telegram 名称、简介。提交后仅进入待审核。\n\n可选分类："+ "、".join(ss4_category_choices()))
    return "同步资料申请\n\n先认领已收录资源，再发送：/owner_update @公开用户名\n系统读取 Telegram 当前公开名称和简介，提交人工审核；不会自动修改目录。"


async def ss8_block(update):
    if ss8_private(update):return False
    if update.callback_query:
        await update.callback_query.answer("请在机器人私聊中使用。",show_alert=True)
    elif update.effective_message:await update.effective_message.reply_text("请在机器人私聊中使用群主运营中心。")
    return True


async def ss8_owner_command(update,context):
    if await ss8_block(update):return
    await ss51_report(update,ss8_help(),ss8_keyboard(),edit=False)


async def ss8_claim_command(update,context):
    if await ss8_block(update):return
    import asyncio
    try:
        if len(context.args or [])!=1:raise ValueError(ss8_instruction("claim"))
        username=ss8_username(context.args[0])
        owner=int(update.effective_user.id)
        profile=await ss8_verify(context,username,owner,owner)
        directory=ss8_directory(username)
        history=await asyncio.to_thread(ss8_resource_history,username)
        if not ss8_active(directory,history):
            raise ValueError("当前不是可认领的正式目录资源。未收录资源请使用 /owner_submit；历史或重复记录请联系管理员。")
        await asyncio.to_thread(ss8_save_claim,profile,owner,ss8_registered_resource(history))
        text="✅ 当前创建者认证成功，已登记："+profile["name"]+"\n"+profile["link"]
    except ValueError as exc:text=str(exc)
    except Exception as exc:
        logger.warning("V8 资源认领失败：%s",type(exc).__name__);text="认领暂时失败，未确认登记结果，请先查看我的群频道。"
    await ss51_report(update,text,ss8_keyboard(),edit=False)


async def ss8_submit_command(update,context):
    if await ss8_block(update):return
    import asyncio,secrets,time
    context.user_data.pop("ss8_submit_preview",None)
    try:
        args=context.args or []
        if len(args)<2:raise ValueError(ss8_instruction("submit"))
        username=ss8_username(args[0]);category=" ".join(args[1:])
        if category not in ss4_category_choices():raise ValueError(ss8_instruction("submit"))
        owner=int(update.effective_user.id)
        profile=await ss8_verify(context,username,owner,owner)
        keys=ss4_local_keys(context)
        known=await asyncio.to_thread(ss4_db_known,True)
        if username in keys|known:raise ValueError("此链接已在目录或历史审核记录中；已收录请使用 /owner_claim。")
        token=secrets.token_hex(12)
        context.user_data["ss8_submit_preview"]={"token":token,"expires":time.time()+600,
            "owner":owner,"chat":update.effective_chat.id,"profile":profile,"category":category}
        preview=("📥 免费收录预览\n\n创建者认证：通过\n名称："+profile["name"]+"\n类型："+profile["kind"]+
                 "\n分类："+category+"\n链接："+profile["link"]+"\n简介："+(profile["description"] or "（无）")+
                 "\n\n确认后进入原有人工审核；不会立即发布。有效期10分钟。")
        keyboard=InlineKeyboardMarkup([[InlineKeyboardButton("确认提交待审核",callback_data=f"ss8|confirm|{token}"),
                                       InlineKeyboardButton("取消",callback_data=f"ss8|cancel|{token}")]])
        if not await ss51_report(update,preview,keyboard,edit=False):context.user_data.pop("ss8_submit_preview",None)
    except ValueError as exc:await ss51_report(update,str(exc),ss8_keyboard(),edit=False)
    except Exception as exc:
        logger.warning("V8 收录预览失败：%s",type(exc).__name__)
        await ss51_report(update,"收录预览暂时不可用，未提交申请。",ss8_keyboard(),edit=False)


async def ss8_my(update,page=1,edit=True):
    import asyncio
    try:
        items,page,pages,total=await asyncio.to_thread(ss8_my_rows,int(update.effective_user.id),page)
        lines=[f"👤 我的群频道 · {total} 条",""]
        rows=[]
        for item in items:
            lines.append(f"{item['kind']} · {ss2_clean(item['name'],55)}\n@{item['username']}")
            rows.append([InlineKeyboardButton(ss2_clean(item["name"],42),callback_data=f"ss8|detail|{item['chat_id']}")])
        if not items:lines.append("暂无登记记录，先免费收录或认领。")
        nav=[]
        if page>1:nav.append(InlineKeyboardButton("上一页",callback_data=f"ss8|my|{page-1}"))
        if page<pages:nav.append(InlineKeyboardButton("下一页",callback_data=f"ss8|my|{page+1}"))
        if nav:rows.append(nav)
        rows.append([InlineKeyboardButton("返回运营中心",callback_data="ss8|home")])
        lines+=["",f"第 {page}/{pages} 页","仅显示登记记录；打开详情时重新核验当前创建者身份。"]
        await ss51_report(update,"\n".join(lines),InlineKeyboardMarkup(rows),edit)
    except Exception as exc:
        logger.warning("V8 我的资源读取失败：%s",type(exc).__name__)
        await ss51_report(update,"登记记录暂时不可读取。",ss8_keyboard(),edit)


async def ss8_detail(update,context,chat_id):
    import asyncio
    try:
        owner=int(update.effective_user.id)
        claim=await asyncio.to_thread(ss8_claim_by_chat,chat_id)
        if not claim or int(claim["owner_id"])!=owner:raise ValueError("未找到你的登记记录。")
        profile=await ss8_verify(context,claim["username"],owner,owner,chat_id)
        directory=ss8_directory(profile["username"])
        history=await asyncio.to_thread(ss8_resource_history,profile["username"])
        lines=["📊 我的群频道",profile["name"],profile["link"],"当前创建者身份：已复核"]
        if ss8_active(directory,history):
            today,week=await asyncio.to_thread(ss8_click_stats,directory)
            lines+=["收录状态：已收录",f"今日目录访问：{today}",f"近7日目录访问：{week}",
                    "仅统计原有目录打开按钮；直接链接访问不计入。"]
        elif any(r["status"]=="pending" for r in history):lines.append("收录状态：待人工审核")
        else:lines.append("收录状态：当前不可用或未同步，请联系管理员。")
        await ss51_report(update,"\n".join(lines),InlineKeyboardMarkup([
            [InlineKeyboardButton("查看公开群频道",url=profile["link"])],
            [InlineKeyboardButton("资料更新申请",callback_data="ss8|update"),
             InlineKeyboardButton("推广服务",callback_data="advertise_start")],
            [InlineKeyboardButton("返回我的群频道",callback_data="ss8|my|1")]]))
    except ValueError as exc:await ss51_report(update,str(exc),ss8_keyboard())
    except Exception as exc:
        logger.warning("V8 资源详情读取失败：%s",type(exc).__name__)
        await ss51_report(update,"详情暂时无法读取，未修改资源。",ss8_keyboard())


async def ss8_update_command(update,context):
    if await ss8_block(update):return
    import asyncio
    try:
        if len(context.args or [])!=1:raise ValueError(ss8_instruction("update"))
        username=ss8_username(context.args[0]);owner=int(update.effective_user.id)
        profile=await ss8_verify(context,username,owner,owner)
        claim=await asyncio.to_thread(ss8_claim_by_chat,profile["chat_id"])
        if not claim or claim["username"]!=username or int(claim["owner_id"])!=owner:raise ValueError("请先认领该群频道。")
        history=await asyncio.to_thread(ss8_resource_history,username)
        if not ss8_active(ss8_directory(username),history):raise ValueError("当前不是已收录资源。")
        request_id=await asyncio.to_thread(ss8_update_save,owner,profile)
        text=f"✅ 资料同步申请 #{request_id} 已提交人工处理。目录尚未修改。"
    except ValueError as exc:text=str(exc)
    except Exception as exc:
        logger.warning("V8 更新申请提交失败：%s",type(exc).__name__);text="申请结果暂时无法确认，请联系管理员核对。"
    await ss51_report(update,text,ss8_keyboard(),edit=False)


async def ss8_updates_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    try:
        rows=await asyncio.to_thread(ss8_update_rows)
        lines=["📋 群主资料更新申请（最多10条）",""]
        for row in rows:
            lines.extend([f"#{row['id']} @{row['username']} · {ss2_clean(row['name'],50)}",
                          f"核验查看：/owner_update_check {row['id']}",""])
        if not rows:lines.append("暂无待处理申请。")
        lines.append("核验后请使用原有 /editresource 流程人工更新，再标记处理；不会自动改目录。")
        await ss51_report(update,"\n".join(lines),None,edit=False)
    except Exception as exc:
        logger.warning("V8 更新列表读取失败：%s",type(exc).__name__)
        await ss51_report(update,"更新队列暂不可读取。",None,edit=False)


async def ss8_update_check_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    try:
        if len(context.args or [])!=1 or not context.args[0].isdigit():raise ValueError("用法：/owner_update_check 申请编号")
        rid=int(context.args[0]);row=await asyncio.to_thread(ss8_update_get,rid)
        if not row or row["status"]!="pending":raise ValueError("未找到待处理申请。")
        profile=await ss8_verify(context,row["username"],int(row["owner_id"]),int(update.effective_user.id),row["chat_id"])
        if profile["name"]!=row["name"] or profile["description"]!=row["description"]:raise ValueError("当前 Telegram 资料已变化，请拒绝旧申请后让创建者重新提交。")
        text=(f"申请 #{rid}：当前创建者及公开资料复核通过\n链接：{profile['link']}\n名称：{row['name']}\n简介：{row['description'] or '（无）'}"
              f"\n\n使用原 /editresource 手动更新后发送 /owner_update_close {rid} processed\n拒绝：/owner_update_close {rid} rejected")
    except ValueError as exc:text=str(exc)
    except Exception as exc:
        logger.warning("V8 更新复核失败：%s",type(exc).__name__);text="更新复核暂不可用。"
    await ss51_report(update,text,None,edit=False)


async def ss8_update_close_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    try:
        args=context.args or []
        if len(args)!=2 or not args[0].isdigit() or args[1] not in {"processed","rejected"}:
            raise ValueError("用法：/owner_update_close 申请编号 processed 或 rejected")
        rid=int(args[0]);row=await asyncio.to_thread(ss8_update_get,rid)
        if not row or row["status"]!="pending":raise ValueError("未找到待处理申请。")
        if args[1]=="processed":
            directory=ss8_directory(row["username"])
            if len(directory)!=1 or str(directory[0].get("name","")).strip()!=row["name"] or str(directory[0].get("description","") or "").strip()!=row["description"]:
                raise ValueError("当前目录与申请资料尚不一致，请先按原审核流程处理。")
        ok=await asyncio.to_thread(ss8_update_close,rid,args[1],int(update.effective_user.id))
        text=f"申请 #{rid} 已标记{('人工处理完成' if args[1]=='processed' else '拒绝')}。" if ok else "申请已被处理。"
    except ValueError as exc:text=str(exc)
    except Exception as exc:
        logger.warning("V8 更新处理状态失败：%s",type(exc).__name__);text="状态暂无法确认，请核对列表。"
    await ss51_report(update,text,None,edit=False)


async def ss8_callback(update,context,payload):
    if await ss8_block(update):return
    import time,asyncio
    q=update.callback_query
    parts=payload.split("|")
    action=parts[1] if len(parts)>1 else ""
    if action in {"confirm","cancel"}:
        state=context.user_data.get("ss8_submit_preview")
        if (len(parts)!=3 or not state or state["token"]!=parts[2] or state["expires"]<time.time()
            or state["owner"]!=update.effective_user.id or state["chat"]!=update.effective_chat.id):
            await q.answer("预览已失效或已处理。",show_alert=True);return
        context.user_data.pop("ss8_submit_preview",None)
        await q.answer()
        if action=="cancel":
            await ss51_report(update,"已取消，未提交。",ss8_keyboard());return
        try:
            old=state["profile"];owner=int(update.effective_user.id)
            profile=await ss8_verify(context,old["username"],owner,owner,old["chat_id"])
            if profile!=old:raise ValueError("Telegram 资料已变化，请重新预览。")
            rid,saved=await asyncio.to_thread(ss8_submit_worker,profile,state["category"],owner,ss4_local_keys(context))
            text=f"✅ 申请 #{rid} 已提交正式待审核。尚未公开收录。"
            if not saved:text+="\n本地登记未确认，请审核通过后重新认领。"
        except ValueError as exc:text=str(exc)
        except Exception as exc:
            logger.warning("V8 自助收录写入结果未确认：%s",type(exc).__name__)
            text="申请结果暂时无法确认，请联系管理员核对待审核队列，不要盲目重复提交。"
        await ss51_report(update,text,ss8_keyboard());return
    await q.answer()
    if action=="home":await ss51_report(update,ss8_help(),ss8_keyboard());return
    if action in {"claim","submit","update"}:await ss51_report(update,ss8_instruction(action),ss8_keyboard());return
    if action=="my" and len(parts)==3 and parts[2].isdigit():
        await ss8_my(update,max(1,min(int(parts[2]),100)));return
    if action=="detail" and len(parts)==3 and parts[2].startswith("-") and parts[2][1:].isdigit() and len(parts[2])<=18:
        await ss8_detail(update,context,int(parts[2]));return
    await ss51_report(update,"入口无效，请返回群主运营中心。",ss8_keyboard())
'''


def run():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    target=Path.cwd()/"bot.py"
    if not target.is_file():raise SystemExit("请先进入机器人项目目录。")
    original=target.read_bytes()
    source=original.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
    if MARKER in source:raise SystemExit("V8 已安装。")
    if "# SOUSOU_REAL_RANK_V7" not in source:raise SystemExit("预检失败：需要 V7。")
    tree=ast.parse(source)
    funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    required={"ss51_report","ss4_allowed","ss4_username","ss4_db_known","ss4_category_choices","ss4_local_keys","ss4_now",
               "ss7_db_snapshot","ss7_rank_command","ss2_clean","record_name","ss_menu_callback","home_keyboard","menu_callback","edit_resource_command"}
    if required-funcs.keys():raise SystemExit(f"预检失败：缺少 {sorted(required-funcs.keys())}")
    if "_SS4_TRANSFER_LOCK" not in source:raise SystemExit("预检失败：缺少原转交锁。")
    if 'str(r["name"])' not in ast.get_source_segment(source,funcs["ss7_db_snapshot"]):
        raise SystemExit("预检失败：V7 访问统计字段不匹配。")
    newnames={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if newnames&funcs.keys():raise SystemExit("预检失败：函数名冲突。")
    dbpath=target.parent/"database.py"
    if not dbpath.is_file():raise SystemExit("预检失败：缺少 database.py。")
    dbf={n.name:n for n in ast.parse(dbpath.read_text(encoding="utf-8-sig")).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if not {"connect","submit_resource","review_resource_submission"}<=dbf.keys():raise SystemExit("预检失败：原审核库接口不匹配。")
    params={a.arg for a in dbf["submit_resource"].args.kwonlyargs+dbf["submit_resource"].args.args}
    if not {"category","name","link","description","user_id"}<=params:raise SystemExit("预检失败：提交参数不匹配。")
    changes=[]
    home=funcs["home_keyboard"]
    changes.append((home.lineno-1,home.lineno-1,HELPERS.strip("\n")+"\n\n"))
    # Add a distinct public owner-center entry, preserving all other homepage buttons.
    admin=[n for n in home.body if isinstance(n,ast.If) and isinstance(n.test,ast.Name) and n.test.id=="admin"]
    if len(admin)!=1:raise SystemExit("预检失败：首页管理员区锚点不匹配。")
    changes.append((admin[0].lineno-1,admin[0].lineno-1,'    rows.append([InlineKeyboardButton("🛠 群主运营中心",callback_data="ss8|home")])\n'))
    # Insert the same entry inside existing personal center, without rewriting it.
    m=funcs["ss_menu_callback"]
    node=[n for n in ast.walk(m) if isinstance(n,ast.If) and ast.unparse(n.test)=="payload == 'ss|mine'"]
    if not node:raise SystemExit("预检失败：个人中心入口不匹配。")
    segment=ast.get_source_segment(source,node[0].body[0])
    # Exact original V1 '我的推广订单' button is an independent line.
    lines=source.splitlines(keepends=True)
    indexes=[i for i in range(node[0].lineno-1,node[0].body[0].end_lineno) if 'callback_data="my_orders"' in lines[i] and "我的推广订单" in lines[i]]
    if len(indexes)!=1:raise SystemExit("预检失败：个人中心按钮锚点不匹配。")
    i=indexes[0];indent=lines[i][0:len(lines[i])-len(lines[i].lstrip())]
    changes.append((i,i,indent+'[InlineKeyboardButton("🛠 群主运营中心",callback_data="ss8|home")],\n'))
    menu=funcs["menu_callback"]
    anchors=[n for n in menu.body if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('ss7|')"]
    if len(anchors)!=1:raise SystemExit("预检失败：V7 回调路由锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    if payload.startswith("ss8|"):\n        await ss8_callback(update,context,payload)\n        return\n'))
    commands={"owner":"ss8_owner_command","owner_claim":"ss8_claim_command","owner_submit":"ss8_submit_command",
              "owner_update":"ss8_update_command","owner_updates":"ss8_updates_command",
              "owner_update_check":"ss8_update_check_command","owner_update_close":"ss8_update_close_command"}
    cmds=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call) or not isinstance(n.value.func,ast.Attribute) or n.value.func.attr!="add_handler" or not n.value.args:continue
        inner=n.value.args[0]
        if isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=="CommandHandler":
            if any(isinstance(a,ast.Name) and a.id=="ss7_rank_command" for a in inner.args):cmds.append(n)
            if any(isinstance(a,ast.Constant) and a.value in commands for a in inner.args):raise SystemExit("预检失败：新命令已存在。")
    if len(cmds)!=1:raise SystemExit("预检失败：V7 命令注册锚点不匹配。")
    n=cmds[0];indent=" "*n.col_offset;receiver=ast.unparse(n.value.func.value)
    changes.append((n.end_lineno,n.end_lineno,"".join(indent+receiver+f'.add_handler(CommandHandler("{k}", {v}))\n' for k,v in commands.items())))
    for lo,hi,b in sorted(changes,key=lambda c:(c[0],c[1]),reverse=True):lines[lo:hi]=[b]
    result="".join(lines);compile(result,str(target),"exec")
    print("预检通过：V8 群主运营中心、当前创建者验证、免费收录预览、资源认领、访问统计和资料更新申请。")
    print("仅公开群频道；机器人必须为管理员，私聊实时核验创建者；确认时再次核验。")
    print("新增独立本地 SQLite 认领/申请队列；不自动修改、审核或发布正式资源。")
    print("保留原 PostgreSQL 表、原审核日志、收费、订单、搜索、排行榜及 V6 定时任务。")
    if not args.apply:print("当前仅预检，不修改 bot.py，不重启。");return
    if target.read_bytes()!=original:raise SystemExit("文件发生变化，取消写入。")
    stamp=datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backups=target.parent/"backups";backups.mkdir(exist_ok=True)
    backup=backups/f"bot.py.before_sousou_owner_{stamp}.bak";shutil.copy2(target,backup)
    tmp=target.with_name(f"bot.py.owner_{stamp}.tmp")
    encoding="utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        tmp.write_bytes((result.replace("\n","\r\n") if b"\r\n" in original else result).encode(encoding));compile(tmp.read_text(encoding="utf-8-sig"),str(target),"exec");os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f"V8 群主运营中心写入成功。备份：{backup}")
    print("尚未重启机器人；安装过程未修改数据库。")


if __name__=="__main__":
    run()
