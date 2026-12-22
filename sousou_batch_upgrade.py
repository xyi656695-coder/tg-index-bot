# -*- coding: utf-8 -*-
"""搜搜 V5：候选编号批量转交/忽略，保留现有正式审核流程。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER = "# SOUSOU_DISCOVERY_BATCH_V5"
HELPERS = r'''
# SOUSOU_DISCOVERY_BATCH_V5
_SS5_MAX = 20
_SS5_STATE = "ss5_discovery_batch"
_SS5_TTL = 600


def ss5_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("返回自动发现审核", callback_data="ss4|home|1")]])


def ss5_help_text():
    return ("📋 搜搜｜批量处理候选\n\n"
            "转交待审核：/discover_batch transfer 3 9 13\n"
            "同时指定分类：/discover_batch transfer 3:实用工具 9:实用工具\n"
            "忽略候选：/discover_batch ignore 1 4 8\n\n"
            "以上数字为自动发现候选编号，不是正式资源申请编号。"
            "每批最多20条，先显示预览，确认后执行。"
            "转交仅创建待审核申请，不会自动收录或发布。")


def ss5_parse(args):
    if len(args) < 2 or args[0] not in {"transfer", "ignore"}:
        raise ValueError("用法不正确。")
    if len(args) - 1 > _SS5_MAX:
        raise ValueError("每次最多20条候选。")
    mode = args[0]
    selected = []
    seen = set()
    choices = set(ss4_category_choices())
    for token in args[1:]:
        parts = str(token).split(":", 1)
        raw = parts[0]
        if not raw.isascii() or not raw.isdigit() or len(raw)>12 or int(raw)<1:
            raise ValueError("候选编号必须是正整数，以空格隔开。")
        candidate_id = int(raw)
        category = parts[1] if len(parts)>1 else None
        if category is not None and (mode != "transfer" or category not in choices):
            raise ValueError("指定分类不存在或不允许；忽略操作不能指定分类。")
        if candidate_id in seen:
            raise ValueError(f"候选 #{candidate_id} 重复，请修改后重试。")
        seen.add(candidate_id)
        selected.append((candidate_id, category))
    return mode, selected


def ss5_preview_items(mode, selected):
    choices = set(ss4_category_choices())
    items = []
    errors = []
    for candidate_id, requested_category in selected:
        item = ss4_get(candidate_id)
        if not item or item["status"] != "pending":
            errors.append(f"#{candidate_id} 不存在或已处理")
            continue
        category = requested_category if requested_category is not None else item["category"]
        if mode == "transfer" and category not in choices:
            errors.append(f"#{candidate_id} 分类不可用")
            continue
        snap = {k: item.get(k) for k in ("id","name","link","kind","category","status","updated_at")}
        snap["target_category"] = category
        items.append(snap)
    return items, errors


def ss5_matches(item, snap):
    return bool(item and all(item.get(k)==snap[k] for k in
        ("id","name","link","kind","category","status","updated_at")) and item["status"]=="pending")


def ss5_worker(mode, items, admin_id, local_keys, choices):
    # Same lock as V4 individual transfers. Each completed item remains committed.
    lines = []
    for pos, snap in enumerate(items):
        candidate_id = snap["id"]
        try:
            with _SS4_TRANSFER_LOCK:
                item = ss4_get(candidate_id)
                if not ss5_matches(item, snap):
                    lines.append(f"#{candidate_id} 跳过：候选状态或内容已变更")
                    continue
                if mode == "ignore":
                    ok = ss4_status(candidate_id, "ignored", "管理员批量忽略")
                    lines.append(f"#{candidate_id} {'已忽略' if ok else '跳过：已处理'}")
                    continue
                category = snap["target_category"]
                if category not in choices:
                    lines.append(f"#{candidate_id} 跳过：分类不可用")
                    continue
                if category != item["category"]:
                    if not ss4_set_category(candidate_id, category):
                        lines.append(f"#{candidate_id} 跳过：分类更新失败")
                        continue
                # Reuse V4 duplicate checks, actual admin identity, and pending-only database write.
                ss4_transfer_locked(candidate_id, admin_id, local_keys)
                current = ss4_get(candidate_id)
                if current and current["status"]=="transferred" and current.get("resource_id"):
                    lines.append(f"#{candidate_id} → 待审核 #{current['resource_id']}")
                elif current and current["status"]=="duplicate":
                    lines.append(f"#{candidate_id} 已标记重复")
                else:
                    lines.append(f"#{candidate_id} 结果未确认，请核对 /pendingresources")
                    if pos+1 < len(items):
                        lines.append("未继续处理："+", ".join("#"+str(x["id"]) for x in items[pos+1:]))
                    break
        except Exception as exc:
            logger.warning("批量候选处理失败 #%s：%s", candidate_id, type(exc).__name__)
            lines.append(f"#{candidate_id} 处理未完成，请核对候选状态和 /pendingresources")
            if pos+1 < len(items):
                lines.append("未继续处理："+", ".join("#"+str(x["id"]) for x in items[pos+1:]))
            break
    return lines


async def ss5_command(update, context):
    if not ss4_allowed(update):
        if update.effective_message:
            await update.effective_message.reply_text("仅限超级管理员在私聊中使用。")
        return
    import asyncio
    import secrets
    import time
    # A new command invalidates any previous preview.
    context.user_data.pop(_SS5_STATE, None)
    if not context.args:
        await ss4_output(update, ss5_help_text(), ss5_keyboard(), edit=False)
        return
    try:
        mode, selected = ss5_parse(context.args)
        items, errors = await asyncio.to_thread(ss5_preview_items, mode, selected)
    except ValueError as exc:
        await ss4_output(update, str(exc)+"\n\n"+ss5_help_text(), ss5_keyboard(), edit=False)
        return
    except Exception as exc:
        logger.warning("批量候选预览失败：%s", type(exc).__name__)
        await ss4_output(update, "候选预览暂时失败，未执行任何操作。", ss5_keyboard(), edit=False)
        return
    if errors:
        await ss4_output(update, "以下候选无法预览，本批未执行：\n"+"\n".join(errors)+"\n请修正编号或分类后重试。", ss5_keyboard(), edit=False)
        return
    action = "转交正式待审核" if mode=="transfer" else "忽略"
    lines = [f"📋 批量{action} · {len(items)} 条", ""]
    for item in items:
        name = ss2_clean(item["name"], 36)
        link = item["link"]
        line = f"#{item['id']} {name}\n{link}"
        if mode=="transfer":
            category = item["target_category"]
            line += "\n分类："+(f"{item['category']} → {category}" if category!=item["category"] else category)
        lines.append(line)
    lines.extend(["", "确认后仅转交待审核，不会直接发布。" if mode=="transfer" else "确认后这些候选不会自动重新进入队列。", "确认有效期：10分钟。"])
    # 4096-character message limit; reduce batch size rather than omit selected resources.
    preview = "\n".join(lines)
    if len(preview.encode("utf-16-le"))//2 > 3900:
        await ss4_output(update, "预览过长，请减少本批候选数量。", ss5_keyboard(), edit=False)
        return
    token=secrets.token_hex(12)
    context.user_data[_SS5_STATE]={"token":token,"mode":mode,"items":items,
        "actor":update.effective_user.id,"chat":update.effective_chat.id,"expires":time.time()+_SS5_TTL}
    buttons=InlineKeyboardMarkup([[InlineKeyboardButton(f"确认{action}",callback_data=f"ss5|confirm|{token}"),
                                  InlineKeyboardButton("取消",callback_data=f"ss5|cancel|{token}")]])
    await ss4_output(update, preview, buttons, edit=False)


async def ss5_callback(update, context, payload):
    if not ss4_allowed(update):
        await update.callback_query.answer("仅限超级管理员私聊使用。",show_alert=True)
        return
    import asyncio
    import time
    query=update.callback_query
    parts=payload.split("|")
    if parts==["ss5","help"]:
        await query.answer()
        await ss4_output(update, ss5_help_text(), ss5_keyboard())
        return
    state=context.user_data.get(_SS5_STATE)
    if (len(parts)!=3 or parts[1] not in {"cancel","confirm"} or not state or
        state.get("token")!=parts[2] or state.get("actor")!=update.effective_user.id or
        state.get("chat")!=update.effective_chat.id or state.get("expires",0)<time.time()):
        await query.answer("预览已失效或已处理，请重新发送批量命令。",show_alert=True)
        return
    # Consume before any await so repeated confirmation cannot replay the batch.
    context.user_data.pop(_SS5_STATE,None)
    await query.answer()
    if parts[1]=="cancel":
        await ss4_output(update,"已取消，本批未执行。",ss5_keyboard())
        return
    mode=state["mode"]
    try:
        local_keys=ss4_local_keys(context) if mode=="transfer" else set()
        choices=set(ss4_category_choices())
    except Exception as exc:
        logger.warning("批量候选执行准备失败：%s",type(exc).__name__)
        await ss4_output(update,"准备失败，本批未执行，请重试。",ss5_keyboard())
        return
    await ss4_output(update,"正在处理已确认的候选，请稍候……",None)
    try:
        lines=await asyncio.to_thread(ss5_worker,mode,state["items"],update.effective_user.id,local_keys,choices)
        tail="\n\n请用 /pendingresources 核对新申请，正式收录仍须 /approveresource 申请编号。" if mode=="transfer" else ""
        await ss4_output(update,"📋 批量处理结果\n\n"+"\n".join(lines)+tail,ss5_keyboard())
    except Exception as exc:
        logger.warning("批量候选结果读取失败：%s",type(exc).__name__)
        await ss4_output(update,"操作结果暂时无法确认，请核对候选队列和 /pendingresources，勿盲目重试。",ss5_keyboard())
'''


def run():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    target=Path.cwd()/"bot.py"
    if not target.is_file():
        raise SystemExit("请先进入 C:\\apps\\tg-index-bot。")
    original=target.read_bytes()
    source=original.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
    if MARKER in source: raise SystemExit("批量审核 V5 已安装。")
    if "# SOUSOU_DISCOVERY_V4" not in source: raise SystemExit("预检失败：需要自动发现 V4。")
    tree=ast.parse(source)
    funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    required={"ss4_home","ss4_allowed","ss4_get","ss4_status","ss4_set_category","ss4_category_choices",
              "ss4_transfer_locked","ss4_local_keys","ss4_output","ss4_candidates_command","menu_callback","ss2_clean"}
    if required-funcs.keys(): raise SystemExit(f"预检失败：缺少 {sorted(required-funcs.keys())}")
    if "_SS4_TRANSFER_LOCK" not in source: raise SystemExit("预检失败：缺少 V4 转交锁。")
    new_names={n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if new_names&funcs.keys(): raise SystemExit("预检失败：函数冲突。")
    changes=[]
    home=funcs["ss4_home"]
    changes.append((home.lineno-1,home.lineno-1,HELPERS.strip("\n")+"\n\n"))
    anchor=[n for n in home.body if isinstance(n,ast.Expr) and isinstance(n.value,ast.Await)
            and isinstance(n.value.value,ast.Call) and isinstance(n.value.value.func,ast.Name) and n.value.value.func.id=="ss4_output"]
    if len(anchor)!=1: raise SystemExit("预检失败：发现列表按钮锚点不匹配。")
    changes.append((anchor[0].lineno-1,anchor[0].lineno-1,'    buttons.insert(len(buttons)-1,[InlineKeyboardButton("📋 批量处理",callback_data="ss5|help")])\n'))
    menu=funcs["menu_callback"]
    anchors=[n for n in menu.body if isinstance(n,ast.If) and ast.unparse(n.test)=="payload.startswith('ss4|')"]
    if len(anchors)!=1: raise SystemExit("预检失败：现有菜单路由锚点不匹配。")
    changes.append((anchors[0].lineno-1,anchors[0].lineno-1,'    if payload.startswith("ss5|"):\n        await ss5_callback(update,context,payload)\n        return\n'))
    cmds=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Expr) or not isinstance(n.value,ast.Call) or not isinstance(n.value.func,ast.Attribute) or n.value.func.attr!="add_handler" or not n.value.args:continue
        inner=n.value.args[0]
        if isinstance(inner,ast.Call) and isinstance(inner.func,ast.Name) and inner.func.id=="CommandHandler" and any(isinstance(a,ast.Name) and a.id=="ss4_candidates_command" for a in inner.args):
            cmds.append(n)
    if len(cmds)!=1: raise SystemExit("预检失败：V4 命令注册锚点不匹配。")
    n=cmds[0]
    receiver=ast.unparse(n.value.func.value)
    changes.append((n.end_lineno,n.end_lineno," "*n.col_offset+receiver+'.add_handler(CommandHandler("discover_batch", ss5_command))\n'))
    lines=source.splitlines(keepends=True)
    for start,end,body in sorted(changes,key=lambda x:x[0],reverse=True):lines[start:end]=[body]
    result="".join(lines)
    compile(result,str(target),"exec")
    print("预检通过：V5 批量转交、批量忽略、指定分类、逐条预览及10分钟确认。")
    print("仅超级管理员私聊，每批最多20条；重新核对候选快照和原 V4 去重检查。")
    print("保留原有人工正式审核、订单、搜索、数据库结构与定时任务。")
    if not args.apply:
        print("当前仅预检，未修改 bot.py，不重启。")
        return
    if target.read_bytes()!=original: raise SystemExit("文件发生变化，取消写入。")
    stamp=datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_dir=target.parent/"backups"
    backup_dir.mkdir(exist_ok=True)
    backup=backup_dir/f"bot.py.before_sousou_batch_{stamp}.bak"
    shutil.copy2(target,backup)
    tmp=target.with_name(f"bot.py.batch_{stamp}.tmp")
    encoding="utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        tmp.write_bytes((result.replace("\n","\r\n") if b"\r\n" in original else result).encode(encoding))
        compile(tmp.read_text(encoding="utf-8-sig"),str(target),"exec")
        os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f"V5 批量审核写入成功。备份：{backup}")
    print("尚未重启机器人；安装过程未修改数据库。")


if __name__=="__main__":
    run()
