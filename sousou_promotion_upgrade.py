# -*- coding: utf-8 -*-
"""搜搜 V9：基于现有真实订单的人工配置推广位与实际展示/打开请求统计。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER="# SOUSOU_ORDER_PROMOTIONS_V9"
HELPERS=r'''
# SOUSOU_ORDER_PROMOTIONS_V9
_SS9_PLANS={
    "category_7d":{"category"}, "pin_7d":{"category"}, "home_30d":{"home"},
    "merchant_30d":{"category"}, "pro_30d":{"home","category","search"},
    "brand_30d":{"home","category","search"},
}
_SS9_NAMES={"home":"首页","category":"分类","search":"搜索"}
_SS9_RENDER_JOBS=0
_SS9_SEEN={}


def ss9_conn():
    import sqlite3
    path=Path(__file__).resolve().parent.parent/"tg-index-bot-data"
    path.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(str(path/"sousou_promotions.sqlite3"),timeout=2.0)
    c.row_factory=sqlite3.Row
    try:
        c.execute("CREATE TABLE IF NOT EXISTS promotion_settings (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        c.execute("INSERT OR IGNORE INTO promotion_settings(key,value) VALUES('enabled','0')")
        c.execute("""CREATE TABLE IF NOT EXISTS promotion_campaigns (
          id INTEGER PRIMARY KEY AUTOINCREMENT,order_id INTEGER NOT NULL,placement TEXT NOT NULL
          CHECK(placement IN ('home','category','search')),username TEXT NOT NULL,directory_id TEXT NOT NULL,
          category TEXT NOT NULL,topics TEXT NOT NULL,enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
          actor_id INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(order_id,placement))""")
        c.execute("""CREATE TABLE IF NOT EXISTS promotion_daily (
          campaign_id INTEGER NOT NULL,day TEXT NOT NULL,impressions INTEGER NOT NULL DEFAULT 0,
          opens INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(campaign_id,day))""")
        c.commit();return c
    except Exception:c.close();raise


def ss9_enabled(c):
    row=c.execute("SELECT value FROM promotion_settings WHERE key='enabled'").fetchone()
    return bool(row and row["value"]=="1")


def ss9_switch(value):
    c=ss9_conn()
    try:
        with c:c.execute("UPDATE promotion_settings SET value=? WHERE key='enabled'",("1" if value else "0",))
    finally:c.close()


def ss9_campaigns(placement=None,only_enabled=False):
    c=ss9_conn()
    try:
        if only_enabled and not ss9_enabled(c):return []
        sql="SELECT * FROM promotion_campaigns WHERE 1=1";params=[]
        if placement is not None:sql+=" AND placement=?";params.append(placement)
        if only_enabled:sql+=" AND enabled=1"
        sql+=" ORDER BY id DESC LIMIT 300"
        return [dict(r) for r in c.execute(sql,tuple(params)).fetchall()]
    finally:c.close()


def ss9_get_campaign(cid,live=False):
    c=ss9_conn()
    try:
        if live and not ss9_enabled(c):return None
        row=c.execute("SELECT * FROM promotion_campaigns WHERE id=?",(cid,)).fetchone()
        if not row or (live and not row["enabled"]):return None
        return dict(row)
    finally:c.close()


def ss9_orders(ids=None,owner=None,eligible_only=False):
    # Only public creative metadata and order validity are selected, never TXID/payment proof values.
    condition="""o.status='approved' AND NOT o.is_test_order AND o.amount_usdt>0
        AND o.reviewed_by IS NOT NULL AND o.reviewed_at IS NOT NULL
        AND o.payment_txid IS NOT NULL AND BTRIM(o.payment_txid)<>''
        AND o.payment_proof_file_id IS NOT NULL
        AND o.payment_network IS NOT NULL AND BTRIM(o.payment_network)<>''
        AND a.status='published' AND a.channel_message_id IS NOT NULL
        AND o.channel_message_id=a.channel_message_id
        AND o.starts_at IS NOT NULL AND o.starts_at<=NOW()
        AND o.expires_at IS NOT NULL AND o.expires_at>NOW()
        AND a.starts_at IS NOT NULL AND a.starts_at<=NOW()
        AND a.expires_at IS NOT NULL AND a.expires_at>NOW()"""
    sql="""SELECT o.id,o.user_id,o.plan_code,o.plan_name,o.resource_link,o.status,
        o.is_test_order,o.expires_at,a.expires_at AS ad_expires_at,
        ("""+condition+""") AS eligible FROM orders o
        LEFT JOIN advertisements a ON a.order_id=o.id WHERE 1=1"""
    params=[]
    if ids is not None:
        if not ids:return {}
        sql+=" AND o.id=ANY(%s)";params.append(list(ids))
    if owner is not None:sql+=" AND o.user_id=%s";params.append(int(owner))
    if eligible_only:sql+=" AND ("+condition+")"
    sql+=" ORDER BY o.id DESC"
    if ids is None:sql+=" LIMIT 30"
    with db.connect() as c:rows=c.execute(sql,tuple(params)).fetchall()
    return {int(r["id"]):dict(r) for r in rows}


def ss9_histories():
    with db.connect() as c:
        rows=c.execute("SELECT id,link,status,directory_id FROM resources WHERE link IS NOT NULL").fetchall()
    result={}
    for row in rows:
        username=ss4_username(row["link"])
        if username:result.setdefault(username,[]).append(dict(row))
    return result


def ss9_directory_map():
    # Make a snapshot on the application's event loop before entering a worker.
    result={}
    for group in DATA.get("groups",[]):
        if not isinstance(group,dict):continue
        try:username=ss8_username(group.get("link"))
        except ValueError:continue
        if not str(group.get("id") or group.get("directory_id") or "").isdigit():continue
        category=str(group.get("category") or "未分类")
        if category in {"黑灰产","博彩赌博","18禁成人内容","备用入口","客服专区"}:continue
        result.setdefault(username,[]).append(dict(group))
    return result


def ss9_effective_expiry(order):
    import datetime
    try:
        end=min(order["expires_at"],order["ad_expires_at"])
        if end.tzinfo is None:return None
        if end<=datetime.datetime.now(datetime.timezone.utc):return None
        return end
    except (KeyError,TypeError,AttributeError):return None


def ss9_target(order,placement,directory,history):
    if not order or not order.get("eligible") or order.get("is_test_order") is not False:
        raise ValueError("仅允许真实、已审核、已发布且仍在有效期内的付费订单。")
    if placement not in _SS9_PLANS.get(order["plan_code"],set()):
        raise ValueError("该套餐暂未开放此推广位置；不改变原套餐收费及频道广告权益。")
    expiry=ss9_effective_expiry(order)
    if not expiry:raise ValueError("订单或原广告已经到期。")
    username=ss8_username(order["resource_link"])
    items=directory.get(username,[])
    if not ss8_active(items,history.get(username,[])):
        raise ValueError("订单链接必须对应当前唯一、已收录的公开 Telegram 资源。")
    item=items[0]
    rid=str(item.get("id") or item.get("directory_id") or "")
    category=str(item.get("category") or "未分类")
    if placement=="category" and category not in ss4_category_choices():
        raise ValueError("当前资源分类不适合配置分类推广。")
    return {"order_id":int(order["id"]),"username":username,"directory_id":rid,
            "category":category,"name":ss2_clean(item.get("name") or username,65),"expiry":expiry,
            "plan":str(order["plan_code"]),"plan_name":str(order["plan_name"]),"link":"https://t.me/"+username}


def ss9_topic_matches(keyword):
    normalized=" ".join(str(keyword or "").casefold().split())
    if not normalized or len(normalized)>80 or "@" in normalized or "http" in normalized:return set()
    return {name for name,aliases in _SS_PUBLIC_TOPICS if any(str(a).casefold() in normalized for a in aliases)}


def ss9_topics(args,placement):
    if placement!="search":
        if args:raise ValueError("首页/分类推广无需指定关键词。")
        return []
    names={name for name,_ in _SS_PUBLIC_TOPICS}
    if not 1<=len(args)<=3 or len(set(args))!=len(args) or any(x not in names for x in args):
        raise ValueError("搜索推广需指定1～3个不同的预设主题："+ "、".join(name for name,_ in _SS_PUBLIC_TOPICS))
    return list(args)


def ss9_binding_matches(campaign,target):
    if target["username"]!=campaign["username"] or target["directory_id"]!=campaign["directory_id"]:return False
    if campaign["placement"]=="category" and target["category"]!=campaign["category"]:return False
    return True


def ss9_candidates(placement,category,topics,directory):
    import json
    campaigns=ss9_campaigns(placement,only_enabled=True)
    matches=[]
    for campaign in campaigns:
        if placement=="category" and campaign["category"]!=category:continue
        if placement=="search" and not (set(json.loads(campaign["topics"]))&topics):continue
        matches.append(campaign)
    if not matches:return []
    orders=ss9_orders({r["order_id"] for r in matches})
    history=ss9_histories()
    results=[]
    for campaign in matches:
        try:
            target=ss9_target(orders.get(campaign["order_id"]),placement,directory,history)
        except ValueError:continue
        if ss9_binding_matches(campaign,target):
            # Re-read local pause state after DB checks, and again on public open request.
            if ss9_get_campaign(campaign["id"],live=True)==campaign:
                results.append(dict(target,campaign_id=campaign["id"],placement=placement))
    return results


async def ss9_prepare(update,placement,category=None,keyword=None):
    import asyncio,secrets
    global _SS9_RENDER_JOBS
    if not ss8_private(update) or not update.effective_message or _SS9_RENDER_JOBS>=2:return None
    topics=ss9_topic_matches(keyword) if placement=="search" else set()
    if placement=="search" and not topics:return None
    directory=ss9_directory_map()
    _SS9_RENDER_JOBS+=1
    def finished(task):
        global _SS9_RENDER_JOBS
        _SS9_RENDER_JOBS=max(0,_SS9_RENDER_JOBS-1)
        if not task.cancelled():task.exception()
    task=asyncio.create_task(asyncio.to_thread(ss9_candidates,placement,category,topics,directory))
    task.add_done_callback(finished)
    try:
        results=await asyncio.wait_for(asyncio.shield(task),timeout=2.5)
        return secrets.choice(results) if results else None
    except Exception as exc:
        logger.warning("V9 推广位读取失败（继续自然页面）：%s",type(exc).__name__)
        return None


def ss9_decorate(text,keyboard,ad,html=False):
    if not ad:return text,keyboard,None
    from html import escape
    name=ss2_clean(ad["name"],55)
    label=escape(name) if html else name
    new=text+"\n\n📣 广告 · "+label+"\n（付费推广，与自然排序无关）"
    if len(new.encode("utf-16-le"))//2>3900:return text,keyboard,None
    try:
        rows=[list(row) for row in keyboard.inline_keyboard]
        if len(rows)>=90:return text,keyboard,None
        rows.insert(0,[InlineKeyboardButton("📣 广告 · "+name,callback_data=f"ss9|open|{ad['campaign_id']}")])
        return new,InlineKeyboardMarkup(rows),ad
    except Exception:return text,keyboard,None


def ss9_metric_increment(cid,kind):
    if kind not in {"impressions","opens"}:raise ValueError("metric")
    c=ss9_conn()
    try:
        with c:
            # kind comes from fixed whitelist, not user strings.
            c.execute(f"""INSERT INTO promotion_daily(campaign_id,day,{kind}) VALUES(?,?,1)
                     ON CONFLICT(campaign_id,day) DO UPDATE SET {kind}={kind}+1""",
                     (cid,ss4_now().date().isoformat()))
    finally:c.close()


async def ss9_record(update,ad,kind):
    if not ad or not ss8_private(update):return
    import asyncio,time
    now=time.monotonic()
    key=(int(update.effective_user.id),int(ad["campaign_id"]),kind)
    if len(_SS9_SEEN)>=10000:
        for k,t in list(_SS9_SEEN.items()):
            if now-t>=600:_SS9_SEEN.pop(k,None)
        if len(_SS9_SEEN)>=10000:return
    if key in _SS9_SEEN and now-_SS9_SEEN[key]<600:return
    _SS9_SEEN[key]=now
    try:await asyncio.to_thread(ss9_metric_increment,ad["campaign_id"],kind)
    except Exception as exc:
        _SS9_SEEN.pop(key,None)
        logger.warning("V9 推广指标记录失败：%s",type(exc).__name__)


def ss9_stats(cid):
    c=ss9_conn()
    try:
        r=c.execute("SELECT COALESCE(SUM(impressions),0) AS impressions,COALESCE(SUM(opens),0) AS opens FROM promotion_daily WHERE campaign_id=?",(cid,)).fetchone()
        return int(r["impressions"]),int(r["opens"])
    finally:c.close()


def ss9_assign(target,placement,topics,actor):
    import json
    c=ss9_conn()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            old=c.execute("SELECT id,enabled FROM promotion_campaigns WHERE order_id=? AND placement=?",(target["order_id"],placement)).fetchone()
            if (not old or not old["enabled"]) and int(c.execute("SELECT COUNT(*) FROM promotion_campaigns WHERE enabled=1").fetchone()[0])>=100:
                raise ValueError("已启用推广配置已达上限，请先暂停旧配置。")
            stamp=ss4_now().isoformat(timespec="seconds")
            c.execute("""INSERT INTO promotion_campaigns(order_id,placement,username,directory_id,category,topics,enabled,actor_id,created_at,updated_at)
             VALUES(?,?,?,?,?,?,1,?,?,?) ON CONFLICT(order_id,placement) DO UPDATE SET username=excluded.username,
             directory_id=excluded.directory_id,category=excluded.category,topics=excluded.topics,enabled=1,
             actor_id=excluded.actor_id,updated_at=excluded.updated_at""",
             (target["order_id"],placement,target["username"],target["directory_id"],target["category"],json.dumps(topics,ensure_ascii=False),actor,stamp,stamp))
            return int(c.execute("SELECT id FROM promotion_campaigns WHERE order_id=? AND placement=?",(target["order_id"],placement)).fetchone()["id"])
    finally:c.close()


def ss9_pause(cid,actor):
    c=ss9_conn()
    try:
        with c:return c.execute("UPDATE promotion_campaigns SET enabled=0,actor_id=?,updated_at=? WHERE id=?",(actor,ss4_now().isoformat(timespec="seconds"),cid)).rowcount==1
    finally:c.close()


def ss9_get_target(oid,placement,directory):
    orders=ss9_orders([oid]);history=ss9_histories()
    return ss9_target(orders.get(oid),placement,directory,history)


def ss9_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("申请推广 / 购买套餐",callback_data="advertise_start")],
        [InlineKeyboardButton("我的推广统计",callback_data="ss9|my"),InlineKeyboardButton("我的推广订单",callback_data="my_orders")],
        [InlineKeyboardButton("返回首页",callback_data="home")]])


def ss9_home_text():
    return ("📣 搜搜｜商业推广中心\n\n"
            "原有套餐、人工付款核验和频道广告流程保持不变。\n"
            "首页、分类及搜索推广均使用单独标记的广告位，正式订单由管理员配置；不影响自然排序。\n"
            "仅统计广告展示发送和打开请求，不保证实际阅读、入群或订阅。")


async def ss9_home_command(update,context):
    if await ss8_block(update):return
    await ss51_report(update,ss9_home_text(),ss9_menu(),edit=False)


def ss9_my_rows(owner_id,directory):
    campaigns=ss9_campaigns();orders=ss9_orders({r["order_id"] for r in campaigns},owner=owner_id)
    history=ss9_histories() if orders else {}
    c=ss9_conn()
    try:master=ss9_enabled(c)
    finally:c.close()
    result=[]
    for row in campaigns:
        order=orders.get(row["order_id"])
        if not order:continue
        active=False
        try:active=ss9_binding_matches(row,ss9_target(order,row["placement"],directory,history))
        except ValueError:pass
        status="投放可用" if active and master and row["enabled"] else "未生效/暂停/已到期"
        expiry=ss9_effective_expiry(order)
        shown,opened=ss9_stats(row["id"])
        result.append((row,status,expiry,shown,opened))
        if len(result)>=10:break
    return result


async def ss9_my(update,edit=True):
    import asyncio
    try:
        rows=await asyncio.to_thread(ss9_my_rows,int(update.effective_user.id),ss9_directory_map())
        lines=["📊 我的推广统计（最近10条配置）",""]
        for row,status,expiry,shown,opened in rows:
            lines.append(f"订单 #{row['order_id']} · {_SS9_NAMES[row['placement']]} · @{row['username']}\n{status} · 展示 {shown} · 打开请求 {opened}")
            if expiry:lines.append("有效至："+expiry.astimezone(ss4_now().tzinfo).strftime("%m-%d %H:%M")+" (UTC+8)")
        if not rows:lines.append("暂无为你配置的推广位。已有订单仍可在我的订单查看。")
        lines+=["","统计为成功发送的展示/打开请求（同用户同位置10分钟内存去重，重启可能重计），非实际链接点击或订阅。"]
        await ss51_report(update,"\n".join(lines),ss9_menu(),edit)
    except Exception as exc:
        logger.warning("V9 我的推广读取失败：%s",type(exc).__name__)
        await ss51_report(update,"暂无可确认的推广统计，请稍后重试。",ss9_menu(),edit)


async def ss9_my_command(update,context):
    if await ss8_block(update):return
    await ss9_my(update,edit=False)


async def ss9_manage_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    try:
        campaigns=await asyncio.to_thread(ss9_campaigns)
        def enabled():
            c=ss9_conn()
            try:return ss9_enabled(c)
            finally:c.close()
        master=await asyncio.to_thread(enabled)
        orders=await asyncio.to_thread(ss9_orders,None,None,True)
        lines=["📋 V9 推广管理",f"总开关：{'开启' if master else '暂停'}（仅控制V9新推广位）",f"本地配置：{len(campaigns)} 条","",
               "可供配置的真实有效订单（最新30条）"]
        eligible=[(oid,row) for oid,row in orders.items() if _SS9_PLANS.get(row["plan_code"])]
        for oid,row in eligible[:10]:
            options=_SS9_PLANS[row["plan_code"]]
            lines.append(f"#{oid} · {row['plan_name']} · "+"/".join(_SS9_NAMES[k] for k in sorted(options)))
        if not eligible:lines.append("暂无符合付款/批准/发布/有效期及套餐条件的订单。")
        lines+=["","已有配置（最近10条）"]
        for row in campaigns[:10]:lines.append(f"#{row['id']} · 订单 #{row['order_id']} · {_SS9_NAMES[row['placement']]} · {'已配置' if row['enabled'] else '暂停'}")
        lines+=["","/promo_assign 订单号 home|category|search [主题]","/promo_pause 推广配置编号",
                "/promo_switch on 或 off","/promo_preview home（仅管理员预览，无统计，无真实投放）"]
        await ss51_report(update,"\n".join(lines),None,edit=False)
    except Exception as exc:
        logger.warning("V9 管理读取失败：%s",type(exc).__name__)
        await ss51_report(update,"推广管理暂不可读取。",None,edit=False)


async def ss9_switch_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    args=context.args or []
    if len(args)!=1 or args[0] not in {"on","off"}:text="用法：/promo_switch on 或 off"
    else:
        try:
            await asyncio.to_thread(ss9_switch,args[0]=="on")
            text="V9 新推广位已"+("开启（仅有效且已配置的真实订单可展示）。" if args[0]=="on" else "暂停。原频道广告不受影响。")
        except Exception as exc:
            logger.warning("V9 开关写入失败：%s",type(exc).__name__);text="开关状态暂无法确认。"
    await ss51_report(update,text,None,edit=False)


async def ss9_pause_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    try:
        args=context.args or []
        if len(args)!=1 or not args[0].isdigit() or len(args[0])>12:raise ValueError("用法：/promo_pause 推广配置编号")
        ok=await asyncio.to_thread(ss9_pause,int(args[0]),int(update.effective_user.id))
        text="已暂停该推广位；原订单及频道广告不受影响。" if ok else "未找到配置。"
    except ValueError as exc:text=str(exc)
    except Exception as exc:
        logger.warning("V9 配置暂停失败：%s",type(exc).__name__);text="暂停结果暂无法确认。"
    await ss51_report(update,text,None,edit=False)


async def ss9_assign_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio,secrets,time
    context.user_data.pop("ss9_promo_preview",None)
    try:
        args=context.args or []
        if len(args)<2 or not args[0].isdigit() or len(args[0])>12 or args[1] not in _SS9_NAMES:
            raise ValueError("用法：/promo_assign 订单号 home|category|search [搜索主题]")
        oid=int(args[0]);placement=args[1];topics=ss9_topics(args[2:],placement)
        target=await asyncio.to_thread(ss9_get_target,oid,placement,ss9_directory_map())
        token=secrets.token_hex(12)
        context.user_data["ss9_promo_preview"]={"token":token,"expires":time.time()+600,"actor":update.effective_user.id,
            "chat":update.effective_chat.id,"placement":placement,"topics":topics,"target":target}
        text=(f"📣 推广配置预览\n订单 #{oid} · {target['plan_name']}\n位置：{_SS9_NAMES[placement]}\n"
              f"资源：{target['name']}\n{target['link']}\n分类：{target['category']}\n"
              +"搜索主题："+("、".join(topics) if topics else "不适用")+"\n"
              +"有效至："+target["expiry"].astimezone(ss4_now().tzinfo).strftime("%Y-%m-%d %H:%M")+" (UTC+8)\n\n"
              +"确认只启用V9该推广配置；不增加收费，不改订单日期或原频道广告。总开关开启时才展示。")
        keyboard=InlineKeyboardMarkup([[InlineKeyboardButton("确认配置",callback_data=f"ss9|confirm|{token}"),
                                        InlineKeyboardButton("取消",callback_data=f"ss9|cancel|{token}")]])
        if not await ss51_report(update,text,keyboard,edit=False):context.user_data.pop("ss9_promo_preview",None)
    except ValueError as exc:await ss51_report(update,str(exc),None,edit=False)
    except Exception as exc:
        logger.warning("V9 配置预览失败：%s",type(exc).__name__)
        await ss51_report(update,"订单或资源状态暂无法确认，本次未配置。",None,edit=False)


async def ss9_preview_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    args=context.args or []
    placement=args[0] if len(args)==1 else ""
    if placement not in _SS9_NAMES:
        await ss51_report(update,"用法：/promo_preview home|category|search",None,edit=False);return
    await ss51_report(update,"🧪 管理员专用广告样式预览（不投放、不计数）\n\n位置："+_SS9_NAMES[placement]+
        "\n📣 广告 · 搜搜官方频道\n（付费推广，与自然排序无关）",
        InlineKeyboardMarkup([[InlineKeyboardButton("预览：查看官方频道",url="https://t.me/sou261315")]]),edit=False)


async def ss9_callback(update,context,payload):
    if await ss8_block(update):return
    import asyncio,time
    q=update.callback_query;parts=payload.split("|")
    action=parts[1] if len(parts)>1 else ""
    if action in {"confirm","cancel"}:
        if not ss4_allowed(update):
            await q.answer("仅超级管理员可配置。",show_alert=True);return
        state=context.user_data.get("ss9_promo_preview")
        if (len(parts)!=3 or not state or state["token"]!=parts[2] or state["actor"]!=update.effective_user.id
            or state["chat"]!=update.effective_chat.id or state["expires"]<time.time()):
            await q.answer("预览已失效或已使用。",show_alert=True);return
        context.user_data.pop("ss9_promo_preview",None);await q.answer()
        if action=="cancel":await ss51_report(update,"已取消，未配置。",None);return
        try:
            original=state["target"]
            current=await asyncio.to_thread(ss9_get_target,original["order_id"],state["placement"],ss9_directory_map())
            if current!=original:raise ValueError("订单或资源信息发生变化，请重新预览。")
            cid=await asyncio.to_thread(ss9_assign,current,state["placement"],state["topics"],int(update.effective_user.id))
            text=f"✅ 推广配置 #{cid} 已保存。仅在V9总开关开启及原订单有效期内展示。"
        except ValueError as exc:text=str(exc)
        except Exception as exc:
            logger.warning("V9 配置确认异常：%s",type(exc).__name__);text="配置结果暂无法确认，请使用 /promo_manage 核对。"
        await ss51_report(update,text,None);return
    await q.answer()
    if action=="home":await ss51_report(update,ss9_home_text(),ss9_menu());return
    if action=="my":await ss9_my(update);return
    if action=="open" and len(parts)==3 and parts[2].isdigit() and len(parts[2])<=12:
        try:
            cid=int(parts[2])
            row=await asyncio.to_thread(ss9_get_campaign,cid,True)
            if not row:raise ValueError("该推广已暂停或不可用。")
            target=await asyncio.to_thread(ss9_get_target,row["order_id"],row["placement"],ss9_directory_map())
            if not ss9_binding_matches(row,target) or await asyncio.to_thread(ss9_get_campaign,cid,True)!=row:
                raise ValueError("该推广已变更或停止。")
            keyboard=InlineKeyboardMarkup([[InlineKeyboardButton("查看公开群频道",url=target["link"])]])
            if await ss51_report(update,"📣 广告 · "+target["name"]+"\n付费推广，请自行判断内容。",keyboard,edit=False):
                await ss9_record(update,dict(target,campaign_id=cid),"opens")
        except ValueError as exc:await ss51_report(update,str(exc),ss9_menu(),edit=False)
        except Exception as exc:
            logger.warning("V9 广告打开校验失败：%s",type(exc).__name__)
            await ss51_report(update,"推广当前不可用，请稍后再试。",ss9_menu(),edit=False)
        return
    await ss51_report(update,"推广入口无效。",ss9_menu())
'''


def run():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--apply",action="store_true");args=p.parse_args()
    target=Path.cwd()/"bot.py"
    if not target.is_file():raise SystemExit("请先进入机器人项目目录。")
    original=target.read_bytes();source=original.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
    if MARKER in source:raise SystemExit("V9 已安装。")
    if "# SOUSOU_OWNER_CENTER_V8" not in source:raise SystemExit("预检失败：需要 V8。")
    tree=ast.parse(source);funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    required={"ss8_private","ss8_block","ss8_username","ss8_active","ss8_owner_command","ss4_category_choices",
        "ss4_username","ss4_allowed","ss4_now","ss51_report","ss2_clean","show_home","home_keyboard",
        "ss3_render","category_keyboard","menu_callback"}
    if required-funcs.keys():raise SystemExit(f"预检失败：缺少 {sorted(required-funcs.keys())}")
    if "_SS_PUBLIC_TOPICS" not in source:raise SystemExit("预检失败：缺少热搜主题。")
    dbpath=target.parent/"database.py"
    if not dbpath.is_file():raise SystemExit("预检失败：缺少 database.py。")
    dbsource=dbpath.read_text(encoding="utf-8-sig")
    dbf={n.name for n in ast.parse(dbsource).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if not {"connect","review_order","record_published_ad","mark_ad_expired","get_order","list_user_orders"}<=dbf:
        raise SystemExit("预检失败：订单审核/发布接口不匹配。")
    if not all(x in dbsource for x in ("advertisements","is_test_order","payment_txid","payment_proof_file_id","payment_network","reviewed_by","starts_at","expires_at","channel_message_id")):
        raise SystemExit("预检失败：订单状态保护字段不匹配。")
    newnames={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if newnames&funcs.keys():raise SystemExit("预检失败：函数名冲突。")
    changes=[];lines=source.splitlines(keepends=True)
    home=funcs["home_keyboard"]
    changes.append((home.lineno-1,home.lineno-1,HELPERS.strip("\n")+"\n\n"))
    row=[i for i in range(home.lineno-1,home.end_lineno) if 'rows.append([InlineKeyboardButton("🛠 群主运营中心",callback_data="ss8|home")])' in lines[i]]
    if len(row)!=1:raise SystemExit("预检失败：V8 首页按钮锚点不匹配。")
    changes.append((row[0],row[0]+1,'    rows.append([InlineKeyboardButton("🛠 群主运营中心",callback_data="ss8|home"),InlineKeyboardButton("📣 推广中心",callback_data="ss9|home")])\n'))
    show=funcs["show_home"]
    assigns=[n for n in show.body if isinstance(n,ast.Assign) and any(isinstance(k,ast.Name) and k.id=="keyboard" for k in n.targets)]
    if len(assigns)!=1 or not isinstance(show.body[-1],ast.If):raise SystemExit("预检失败：首页发送锚点不匹配。")
    changes.append((assigns[0].end_lineno,assigns[0].end_lineno,'    ss9_ad=await ss9_prepare(update,"home")\n    text,keyboard,ss9_ad=ss9_decorate(text,keyboard,ss9_ad)\n'))
    changes.append((show.end_lineno,show.end_lineno,'    await ss9_record(update,ss9_ad,"impressions")\n'))
    renderer=funcs["ss3_render"]
    assigns=[n for n in renderer.body if isinstance(n,ast.Assign) and any(isinstance(k,ast.Name) and k.id=="keyboard" for k in n.targets)]
    if len(assigns)!=1 or not isinstance(renderer.body[-1],ast.If):raise SystemExit("预检失败：搜索结果发送锚点不匹配。")
    changes.append((assigns[0].end_lineno,assigns[0].end_lineno,'    ss9_ad=await ss9_prepare(update,"search",keyword=state["query"]) if page==1 else None\n    output,keyboard,ss9_ad=ss9_decorate(output,keyboard,ss9_ad,html=True)\n'))
    changes.append((renderer.end_lineno,renderer.end_lineno,'    await ss9_record(update,ss9_ad,"impressions")\n'))
    menu=funcs["menu_callback"]
    anchors=[n for n in menu.body if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('ss8|')"]
    if len(anchors)!=1:raise SystemExit("预检失败：V8 回调锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    if payload.startswith("ss9|"):\n        await ss9_callback(update,context,payload)\n        return\n'))
    cats=[n for n in ast.walk(menu) if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('cat|')"]
    if len(cats)!=1:raise SystemExit("预检失败：分类入口不匹配。")
    sends=[n for n in cats[0].body if isinstance(n,ast.Expr) and isinstance(n.value,ast.Await)
           and ast.unparse(n.value.value)=="query.edit_message_text(body, reply_markup=category_keyboard(category, public_catalog))"]
    if len(sends)!=1:raise SystemExit("预检失败：分类发送锚点不匹配。")
    n=sends[0];ind=" "*n.col_offset
    changes.append((n.lineno-1,n.end_lineno,ind+'ss9_ad=await ss9_prepare(update,"category",category=category)\n'+ind+
        'ss9_body,ss9_key,ss9_ad=ss9_decorate(body,category_keyboard(category, public_catalog),ss9_ad)\n'+ind+
        'await query.edit_message_text(ss9_body,reply_markup=ss9_key)\n'+ind+'await ss9_record(update,ss9_ad,"impressions")\n'))
    commands={"promo_center":"ss9_home_command","promo_my":"ss9_my_command","promo_manage":"ss9_manage_command",
              "promo_switch":"ss9_switch_command","promo_pause":"ss9_pause_command","promo_assign":"ss9_assign_command",
              "promo_preview":"ss9_preview_command"}
    anchors=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call) or not isinstance(n.value.func,ast.Attribute) or n.value.func.attr!="add_handler" or not n.value.args:continue
        inner=n.value.args[0]
        if isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=="CommandHandler":
            if any(isinstance(a,ast.Name) and a.id=="ss8_owner_command" for a in inner.args):anchors.append(n)
            if any(isinstance(a,ast.Constant) and a.value in commands for a in inner.args):raise SystemExit("预检失败：推广命令已存在。")
    if len(anchors)!=1:raise SystemExit("预检失败：V8 命令注册锚点不匹配。")
    n=anchors[0];ind=" "*n.col_offset;receiver=ast.unparse(n.value.func.value)
    changes.append((n.end_lineno,n.end_lineno,"".join(ind+receiver+f'.add_handler(CommandHandler("{k}",{v}))\n' for k,v in commands.items())))
    for lo,hi,b in sorted(changes,key=lambda c:(c[0],c[1]),reverse=True):lines[lo:hi]=[b]
    result="".join(lines);compile(result,str(target),"exec")
    print("预检通过：V9 首页/分类/搜索独立推广位、真实有效订单配置、推广效果统计、到期/暂停保护。")
    print("默认暂停，且无自动生效配置；只有真实已付款、已批准、原广告已发布且有效的订单可绑定，排除测试订单。")
    print("搜索位置暂限高级月卡/品牌合作人工配置；自然排序、价格、支付审核、原频道广告与数据库结构均不修改。")
    print("统计实际成功发送的展示和打开请求，非真实网页点击或订阅；管理员可进行不计数的私聊预览。")
    if not args.apply:print("当前仅预检，不修改 bot.py，不重启。");return
    if target.read_bytes()!=original:raise SystemExit("文件发生变化，取消写入。")
    stamp=datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backups=target.parent/"backups";backups.mkdir(exist_ok=True)
    backup=backups/f"bot.py.before_sousou_promotion_{stamp}.bak";shutil.copy2(target,backup)
    tmp=target.with_name(f"bot.py.promotion_{stamp}.tmp")
    encoding="utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        tmp.write_bytes((result.replace("\n","\r\n") if b"\r\n" in original else result).encode(encoding));compile(tmp.read_text(encoding="utf-8-sig"),str(target),"exec");os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f"V9 商业推广中心写入成功。备份：{backup}")
    print("尚未重启机器人；新推广位默认暂停，安装过程未修改数据库。")


if __name__=="__main__":run()
