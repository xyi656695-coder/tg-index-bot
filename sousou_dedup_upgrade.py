# -*- coding: utf-8 -*-
"""搜搜 Telegram 搜索 V3.1：同一公开群频道只保留一个入口。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER = '# SOUSOU_TELEGRAM_DEDUP_V31'
CANDIDATE = r'''
# SOUSOU_TELEGRAM_DEDUP_V31

def ss3_candidate(item, origin):
    import re
    tg = ss2_tg_info(item.get("url"))
    if not tg:
        return None
    parts = [p for p in urlsplit(tg["url"]).path.split("/") if p]
    if parts[0].lower() == "s":
        parts = parts[1:]
    username = parts[0]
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
    # 不再把同一频道的每条帖子都当作独立资源。统一跳转至公开群频道首页。
    title = ss2_clean(item.get("title") or username, 120)
    title = re.sub(r"\s*[-–—|·]\s*Telegram(?:\s+Messenger)?\s*$", "", title, flags=re.IGNORECASE).strip() or username
    return {"title": title, "url": "https://t.me/"+username, "key": "tg:"+username.casefold(), "username": username, "post": False, "kind": kind, "media": bool(media), "origin": origin, "members": None}
'''


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    target=Path.cwd()/'bot.py'
    if not target.is_file():raise SystemExit('请先进入 C:\\apps\\tg-index-bot。')
    original=target.read_bytes();source=original.decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
    if MARKER in source:raise SystemExit('V3.1 已安装，无需重复。')
    if '# SOUSOU_TELEGRAM_SEARCH_V3' not in source:raise SystemExit('预检失败：缺少 Telegram 搜索 V3。')
    tree=ast.parse(source);funcs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    need={'ss3_candidate','ss3_merge','ss3_apply_metadata','ss2_tg_info'}
    if need-funcs.keys():raise SystemExit('预检失败：缺少预期搜索函数。')
    merge=ast.get_source_segment(source,funcs['ss3_merge']) or ''
    if 'candidate["key"]' not in merge:raise SystemExit('预检失败：去重入口不一致。')
    n=funcs['ss3_candidate'];lines=source.splitlines(keepends=True);lines[n.lineno-1:n.end_lineno]=[CANDIDATE.strip('\n')+'\n'];result=''.join(lines)
    compile(result,str(target),'exec')
    print('预检通过：按 Telegram 用户名去重；频道首页、频道预览及同频道帖子统一合并。')
    print('保留站内资源优先、来源筛选、影视主题和已识别群频道类型；不改数据库。')
    print('搜索结果统一直达群频道主页，不再显示同一频道的重复帖子链接。')
    if not args.apply:print('当前仅预检，不修改 bot.py。');return
    if target.read_bytes()!=original:raise SystemExit('文件已变化，取消写入。')
    stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f');backups=target.parent/'backups';backups.mkdir(exist_ok=True);backup=backups/f'bot.py.before_sousou_dedup_{stamp}.bak';shutil.copy2(target,backup)
    encoding='utf-8-sig' if original.startswith(b'\xef\xbb\xbf') else 'utf-8';output=result.replace('\n','\r\n') if b'\r\n' in original else result;tmp=target.with_name(f'bot.py.dedup_{stamp}.tmp')
    try:
        tmp.write_bytes(output.encode(encoding));compile(tmp.read_text(encoding='utf-8-sig'),str(target),'exec');os.replace(tmp,target)
    finally:
        if tmp.exists():tmp.unlink()
    print(f'V3.1 去重修复已写入。备份：{backup}');print('尚未重启机器人。')

if __name__=='__main__':main()
