# -*- coding: utf-8 -*-
"""搜搜 V5.1：可靠批量结果输出、候选状态查询、已转交资源批量正式审核。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER="# SOUSOU_DISCOVERY_BATCH_REVIEW_V51"
HELPERS=r'''
# SOUSOU_DISCOVERY_BATCH_REVIEW_V51
_SS51_APPROVE_STATE="ss51_approve_preview"


async def ss51_report(update,text,keyboard=None,edit=True):
    # Presentation failure must never imply a failed database operation.
    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(text,reply_markup=keyboard,parse_mode=None,disable_web_page_preview=True)
            return True
        except Exception as exc:
            logger.warning("V5.1 批量结果编辑失败（尝试新消息）：%s",type(exc).__name__)
    if update.effective_message:
        try:
            await update.effective_message.reply_text(text,reply_markup=keyboard,parse_mode=None,disable_web_page_preview=True)
            return True
        except Exception as exc:
            logger.warning("V5.1 批量结果消息发送失败：%s",type(exc).__name__)
    return False


def ss51_ids(args):
    if not 1<=len(args)<=20:
        raise ValueError("请输入1至20个编号，以空格隔开。")
    ids=[]
    for value in args:
        if not value.isascii() or not value.isdigit() or len(value)>12 or int(value)<1:
            raise ValueError("编号必须为正整数。")
        i=int(value)
        if i in ids:
            raise ValueError(f"编号 #{i} 重复。")
        ids.append(i)
    return ids


def ss51_db_rows(ids):
    if not ids:return {}
    with db.connect() as conn:
        rows=conn.execute("""SELECT r.id,r.name,r.link,r.description,r.status,c.name AS category
            FROM resources r JOIN categories c ON c.id=r.category_id
            WHERE r.id = ANY(%s)""",(list(ids),)).fetchall()
    return {int(x["id"]):dict(x) for x in rows}


def ss51_status_read(ids):
    candidates=[ss4_get(i) for i in ids]
    resource_ids=[int(r["resource_id"]) for r in candidates if r and r.get("resource_id")]
    try:
        resources=ss51_db_rows(resource_ids)
    except Exception as exc:
        logger.warning("V5.1 正式申请状态读取失败：%s",type(exc).__name__)
        resources=None
    lines=["📋 候选处理状态（只读）",""]
    labels={"pending":"待处理","transferred":"已转交","duplicate":"重复","ignored":"已忽略"}
    db_labels={"pending":"待正式审核","approved":"已批准","rejected":"已拒绝","disabled":"已下架"}
    for i,r in zip(ids,candidates):
        if not r:
            lines.append(f"#{i} 不存在");continue
        line=f"#{i} {ss2_clean(r['name'],35)} · {labels.get(r['status'],r['status'])}"
        rid=r.get("resource_id")
        if rid:
            resource=resources.get(int(rid)) if resources is not None else None
            stage=db_labels.get(resource["status"],resource["status"]) if resource else "状态暂不可读取"
            line+=f" → 申请 #{rid}（{stage}）"
        lines.append(line)
    return "\n".join(lines)


async def ss51_status_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio
    try:
        ids=ss51_ids(context.args or [])
        output=await asyncio.to_thread(ss51_status_read,ids)
    except ValueError:
        output="用法：/discover_batch_status 3 9 13 （填写候选编号，最多20条）"
    except Exception as exc:
        logger.warning("V5.1 候选状态读取失败：%s",type(exc).__name__)
        output="状态暂不可读取，未修改任何数据。"
    await ss51_report(update,output,ss5_keyboard(),edit=False)


def ss51_candidate_map(ids):
    conn=ss4_conn()
    try:
        q="SELECT id,resource_id,link FROM discovery_candidates WHERE status='transferred' AND resource_id IN ("+",".join("?" for _ in ids)+")"
        records={}
        for row in conn.execute(q,tuple(ids)).fetchall():
            rid=int(row["resource_id"])
            if rid in records:raise ValueError("检测到重复映射，请人工核对。")
            records[rid]=dict(row)
        return records
    finally:
        conn.close()


def ss51_preview(ids):
    records=ss51_db_rows(ids)
    candidates=ss51_candidate_map(ids)
    # Reuse the existing command's pending window; avoid selecting rows it cannot see.
    available={int(x["id"]) for x in db.list_pending_resources(limit=100)}
    items=[];errors=[]
    for rid in ids:
        row=records.get(rid); candidate=candidates.get(rid)
        if not row or row["status"]!="pending" or rid not in available:
            errors.append(f"#{rid} 不在当前正式待审核列表中");continue
        if not candidate or candidate["link"]!=row["link"] or not ss4_username(row["link"]):
            errors.append(f"#{rid} 不是已转交的公开 Telegram 候选");continue
        if row["category"] not in ss4_category_choices():
            errors.append(f"#{rid} 分类不可用");continue
        items.append(dict(row,candidate_id=int(candidate["id"])))
    return items,errors


def ss51_current_matches(row,snapshot):
    return bool(row and row["status"]=="pending" and all(row.get(k)==snapshot.get(k)
        for k in ("id","name","link","description","status","category")))


def ss51_directory_has(snapshot):
    return any(isinstance(g,dict) and str(g.get("link","")).strip().lower()==str(snapshot["link"]).lower()
        for g in DATA.get("groups",[]))


async def ss51_approve_command(update,context):
    if not ss4_allowed(update):
        if update.effective_message:await update.effective_message.reply_text("仅限超级管理员私聊使用。")
        return
    import asyncio,time,secrets
    context.user_data.pop(_SS51_APPROVE_STATE,None)
    if not context.args:
        await ss51_report(update,"📋 批量正式审核\n\n用法：/discover_approve 45 46 47\n填写正式申请编号，不是候选编号。限已转交的公开 Telegram 待审核资源，每批最多20条。\n确认后调用原有审核通过流程并加入目录，不会创建频道发布任务。",ss5_keyboard(),edit=False)
        return
    try:
        ids=ss51_ids(context.args)
        items,errors=await asyncio.to_thread(ss51_preview,ids)
    except ValueError as exc:
        await ss51_report(update,str(exc),ss5_keyboard(),edit=False);return
    except Exception as exc:
        logger.warning("V5.1 正式审核预览失败：%s",type(exc).__name__)
        await ss51_report(update,"暂时无法读取待审核资源；本批未执行。",ss5_keyboard(),edit=False);return
    if errors:
        await ss51_report(update,"本批未执行：\n"+"\n".join(errors),ss5_keyboard(),edit=False);return
    lines=[f"📋 批量正式收录预览 · {len(items)} 条",""]
    for row in items:
        lines.append(f"申请 #{row['id']}（候选 #{row['candidate_id']}） {ss2_clean(row['name'],36)}\n{row['link']}\n分类：{row['category']}")
    lines+=["","请确认已检查实际频道内容。确认后逐条调用原审核流程；不会自动发到官方频道。","确认有效期：10分钟。"]
    preview="\n".join(lines)
    if len(preview.encode("utf-16-le"))//2>3900:
        await ss51_report(update,"预览过长，请减少本批数量。",ss5_keyboard(),edit=False);return
    token=secrets.token_hex(12)
    context.user_data[_SS51_APPROVE_STATE]={"token":token,"items":items,"actor":update.effective_user.id,
                                          "chat":update.effective_chat.id,"expires":time.time()+600}
    keyboard=InlineKeyboardMarkup([[InlineKeyboardButton("确认正式收录",callback_data=f"ss51|confirm|{token}"),
                                    InlineKeyboardButton("取消",callback_data=f"ss51|cancel|{token}")]])
    if not await ss51_report(update,preview,keyboard,edit=False):
        context.user_data.pop(_SS51_APPROVE_STATE,None)


async def ss51_approve_run(update,context,items):
    import asyncio
    results=[]
    for index,snapshot in enumerate(items):
        rid=int(snapshot["id"])
        try:
            current=(await asyncio.to_thread(ss51_db_rows,[rid])).get(rid)
            if not ss51_current_matches(current,snapshot):
                results.append(f"#{rid} 跳过：待审核记录已变化")
                continue
            candidate=(await asyncio.to_thread(ss51_candidate_map,[rid])).get(rid)
            if not candidate or int(candidate["id"])!=snapshot["candidate_id"] or candidate["link"]!=snapshot["link"]:
                results.append(f"#{rid} 跳过：候选映射已变化")
                continue
            if snapshot["category"] not in ss4_category_choices():
                results.append(f"#{rid} 跳过：分类不可用")
                continue
            # Invoke the ORIGINAL handler with the actual authenticated update/context.
            # It performs existing authorization, review_events, DATA changes and save_data.
            old_args=context.args
            try:
                context.args=[str(rid)]
                await approve_resource_command(update,context)
            finally:
                context.args=old_args
            result=(await asyncio.to_thread(ss51_db_rows,[rid])).get(rid)
            if result and result["status"]=="approved" and ss51_directory_has(snapshot):
                results.append(f"#{rid} 已批准（当前目录已包含）")
            elif result and result["status"]=="rejected":
                results.append(f"#{rid} 已拒绝（原审核流程）")
            else:
                results.append(f"#{rid} 状态待核对；停止剩余操作")
                if index+1<len(items):results.append("未继续："+", ".join("#"+str(x["id"]) for x in items[index+1:]))
                break
        except Exception as exc:
            logger.warning("V5.1 正式审核处理或核对失败 #%s：%s",rid,type(exc).__name__)
            results.append(f"#{rid} 结果待核对；停止剩余操作")
            if index+1<len(items):results.append("未继续："+", ".join("#"+str(x["id"]) for x in items[index+1:]))
            break
    return results


async def ss51_callback(update,context,payload):
    if not ss4_allowed(update):
        await update.callback_query.answer("仅限超级管理员私聊使用。",show_alert=True);return
    import time
    query=update.callback_query
    parts=payload.split("|")
    state=context.user_data.get(_SS51_APPROVE_STATE)
    if (len(parts)!=3 or parts[1] not in {"confirm","cancel"} or not state or
        state["token"]!=parts[2] or state["actor"]!=update.effective_user.id or
        state["chat"]!=update.effective_chat.id or state["expires"]<time.time()):
        await query.answer("预览已失效或已经使用。",show_alert=True);return
    context.user_data.pop(_SS51_APPROVE_STATE,None)
    await query.answer()
    if parts[1]=="cancel":
        await ss51_report(update,"已取消，本批没有收录。",ss5_keyboard());return
    await ss51_report(update,"正在逐条执行原有正式审核流程……")
    results=await ss51_approve_run(update,context,state["items"])
    ids=" ".join(str(r["candidate_id"]) for r in state["items"])
    await ss51_report(update,"📋 批量正式审核结果\n\n"+"\n".join(results)+"\n\n状态核对：/discover_batch_status "+ids,ss5_keyboard())
'''

# Replace only worker/result block; keep the authentication and one-use confirmation in V5.
RESULT_BLOCK=r'''    await ss51_report(update,"正在处理已确认的候选，请稍候……",None)
    try:
        lines=await asyncio.to_thread(ss5_worker,mode,state["items"],update.effective_user.id,local_keys,choices)
    except Exception as exc:
        logger.warning("V5.1 批量候选执行异常：%s",type(exc).__name__)
        lines=["执行或状态读取异常，请核对实际状态，勿盲目重试。"]
    ids=" ".join(str(item["id"]) for item in state["items"])
    tail="\n\n状态核对：/discover_batch_status "+ids
    if mode=="transfer":tail+="\n正式收录须使用 /discover_approve 正式申请编号 或 /approveresource 申请编号。"
    await ss51_report(update,"📋 批量处理结果\n\n"+"\n".join(lines)+tail,ss5_keyboard())
'''


def run():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    target=Path.cwd()/"bot.py"
    if not target.is_file():raise SystemExit("请进入机器人项目目录。")
    original=target.read_bytes()
    source=original.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
    if MARKER in source:raise SystemExit("V5.1 已安装。")
    if "# SOUSOU_DISCOVERY_BATCH_V5" not in source:raise SystemExit("预检失败：需要 V5。")
    tree=ast.parse(source)
    funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    required={"ss5_callback","ss5_command","ss5_worker","ss5_help_text","ss5_keyboard","ss4_allowed","ss4_get","ss4_conn","ss4_username","ss4_category_choices","ss2_clean","approve_resource_command","menu_callback","save_data"}
    if required-funcs.keys():raise SystemExit(f"预检失败：缺少 {sorted(required-funcs.keys())}")
    approve=funcs["approve_resource_command"]
    approve_source=ast.get_source_segment(source,approve)
    if not isinstance(approve,ast.AsyncFunctionDef) or not all(x in approve_source for x in ("require_admin(","context.args","db.list_pending_resources(","db.review_resource_submission(","DATA[","save_data()","effective_message")):
        raise SystemExit("预检失败：原正式审核函数行为未匹配。")
    names={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if names&funcs.keys():raise SystemExit("预检失败：函数名冲突。")
    cb=funcs["ss5_callback"]
    lines=source.splitlines(keepends=True)
    start=[n for n in cb.body if isinstance(n,ast.Expr) and isinstance(n.value,ast.Await) and isinstance(n.value.value,ast.Call) and isinstance(n.value.value.func,ast.Name) and n.value.value.func.id=="ss4_output" and any(isinstance(a,ast.Constant) and a.value=="正在处理已确认的候选，请稍候……" for a in n.value.value.args)]
    if len(start)!=1 or "await asyncio.to_thread(ss5_worker," not in ast.get_source_segment(source,cb):
        raise SystemExit("预检失败：V5 执行和结果显示锚点不匹配。")
    changes=[(cb.lineno-1,cb.lineno-1,HELPERS.strip("\n")+"\n\n"),
             (start[0].lineno-1,cb.end_lineno,RESULT_BLOCK)]
    # Add help text by replacing its single return with a concatenation preserving old content.
    helpfn=funcs["ss5_help_text"]
    if len(helpfn.body)!=1 or not isinstance(helpfn.body[0],ast.Return):
        raise SystemExit("预检失败：帮助文本锚点不匹配。")
    ret=helpfn.body[0]
    new_help="    return "+ast.unparse(ret.value)+" + "+repr("\n\n查询候选状态：/discover_batch_status 3 9 13\n批量正式审核：/discover_approve 45 46 47（正式申请编号）")+"\n"
    changes.append((ret.lineno-1,ret.end_lineno,new_help))
    menu=funcs["menu_callback"]
    anchors=[n for n in menu.body if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('ss5|')"]
    if len(anchors)!=1:raise SystemExit("预检失败：V5 菜单回调锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    if payload.startswith("ss51|"):\n        await ss51_callback(update,context,payload)\n        return\n'))
    cmds=[]
    orig_cmd=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call) or not isinstance(n.value.func,ast.Attribute) or n.value.func.attr!="add_handler" or not n.value.args:continue
        inner=n.value.args[0]
        if not (isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=="CommandHandler"):continue
        if any(isinstance(a,ast.Name) and a.id=="ss5_command" for a in inner.args):cmds.append(n)
        if any(isinstance(a,ast.Name) and a.id=="approve_resource_command" for a in inner.args):orig_cmd.append(n)
    if len(cmds)!=1 or len(orig_cmd)!=1:raise SystemExit("预检失败：批量命令或原正式审核注册不匹配。")
    n=cmds[0]
    indent=" "*n.col_offset;receiver=ast.unparse(n.value.func.value)
    changes.append((n.end_lineno,n.end_lineno,indent+receiver+'.add_handler(CommandHandler("discover_batch_status", ss51_status_command))\n'+indent+receiver+'.add_handler(CommandHandler("discover_approve", ss51_approve_command))\n'))
    database=target.parent/"database.py"
    if not database.is_file():raise SystemExit("预检失败：缺少 database.py。")
    dbf={n.name for n in ast.parse(database.read_text(encoding="utf-8-sig")).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if not {"connect","list_pending_resources","review_resource_submission"}<=dbf:raise SystemExit("预检失败：原数据库审核接口不匹配。")
    for lo,hi,body in sorted(changes,key=lambda c:c[0],reverse=True):lines[lo:hi]=[body]
    result="".join(lines)
    compile(result,str(target),"exec")
    print("预检通过：V5.1 批量结果独立发送及回退、候选与正式申请状态查询、人工确认批量正式审核。")
    print("仅超级管理员私聊，每批最多20条，仅处理已转交的公开 Telegram 候选。")
    print("保留原审核函数、审核日志、数据库结构、搜索、订单和频道发布任务。")
    if not args.apply:
        print("当前仅预检，未修改 bot.py，不重启。");return
    if target.read_bytes()!=original:raise SystemExit("文件发生变化，取消写入。")
    stamp=datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backups=target.parent/"backups";backups.mkdir(exist_ok=True)
    backup=backups/f"bot.py.before_sousou_batch_review_{stamp}.bak"
    shutil.copy2(target,backup)
    tmp=target.with_name(f"bot.py.batch_review_{stamp}.tmp")
    encoding="utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        tmp.write_bytes((result.replace("\n","\r\n") if b"\r\n" in original else result).encode(encoding))
        compile(tmp.read_text(encoding="utf-8-sig"),str(target),"exec")
        os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f"V5.1 写入成功。备份：{backup}")
    print("尚未重启机器人，安装过程未修改数据库。")


if __name__=="__main__":
    run()
