# -*- coding: utf-8 -*-
"""搜搜 VPS 导航升级补丁：默认预检；--apply 才写入 bot.py。"""
from __future__ import annotations
import argparse
import ast
import datetime
import os
import shutil
from pathlib import Path

MARKER = '# SOUSOU_NAV_UPGRADE_V1'

HELPERS = r'''
# SOUSOU_NAV_UPGRADE_V1
# 新导航独立于原有分类、订单、举报和管理员处理流程。
_SS_PUBLIC_TOPICS = (
    ("Telegram工具", ("telegram工具", "tg工具", "电报工具", "电报机器人", "telegram bot")),
    ("AI工具", ("ai工具", "人工智能", "chatgpt", "ai软件")),
    ("菲律宾生活", ("菲律宾生活", "马尼拉", "帕赛", "菲律宾")),
    ("海外资讯", ("海外资讯", "东南亚资讯", "海外新闻", "东南亚新闻")),
    ("新闻资讯", ("新闻资讯", "新闻", "时事")),
    ("游戏资源", ("游戏资源", "游戏", "电竞")),
    ("免费软件", ("免费软件", "限免软件", "实用软件", "开源软件")),
    ("科技工具", ("科技工具", "实用工具", "效率工具", "工具网站")),
    ("编程开发", ("编程", "开发教程", "python", "github", "代码学习")),
    ("学习教育", ("学习资料", "学习教育", "学习教程", "英语学习")),
    ("短剧影视", ("短剧", "影视", "电影", "电视剧")),
    ("小说阅读", ("小说", "阅读资源")),
    ("购物优惠", ("购物优惠", "优惠券", "折扣")),
    ("华人交流", ("华人交流", "华人社区", "华人群")),
    ("商务合作", ("商务合作", "商务营销", "商业合作")),
)


def ss_topic_db_path():
    # VPS 项目外的数据目录，不会因覆盖 bot.py 而丢失。
    folder = Path(__file__).resolve().parent.parent / "tg-index-bot-data"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "sousou_search_topics.sqlite3"


def ss_today():
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    return _dt.now(_tz(_td(hours=8))).date()


def ss_topic_connect():
    import sqlite3
    conn = sqlite3.connect(str(ss_topic_db_path()), timeout=2.0)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS topic_counts (day TEXT NOT NULL, topic TEXT NOT NULL, searches INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, topic))")
        return conn
    except Exception:
        conn.close()
        raise


def ss_track_topic(update, context, keyword):
    # 仅记录发布前定义好的公开主题；不持久化用户名、用户ID、原始查询或聊天内容。
    # 仅私聊计数；同一个会话用户当天每个主题最多一次（进程重启后内存去重重置）。
    try:
        chat = update.effective_chat
        if not chat or chat.type != "private" or not update.effective_user:
            return
        norm = " ".join(str(keyword or "").casefold().split())
        if not norm or len(norm) > 80 or "@" in norm or "http" in norm:
            return
        topic = next((name for name, aliases in _SS_PUBLIC_TOPICS if any(a in norm for a in aliases)), None)
        if not topic:
            return
        day = ss_today().isoformat()
        state = context.user_data.get("ss_topic_seen") or {}
        if state.get("day") != day:
            state = {"day": day, "topics": []}
        if topic in state["topics"]:
            return
        conn = ss_topic_connect()
        try:
            with conn:
                conn.execute("INSERT INTO topic_counts(day, topic, searches) VALUES (?, ?, 1) ON CONFLICT(day, topic) DO UPDATE SET searches = searches + 1", (day, topic))
                conn.execute("DELETE FROM topic_counts WHERE day < ?", ((ss_today() - __import__('datetime').timedelta(days=35)).isoformat(),))
        finally:
            conn.close()
        state["topics"].append(topic)
        context.user_data["ss_topic_seen"] = state
    except Exception:
        logger.exception("搜搜搜索主题计数失败；不影响搜索功能")


def ss_read_hot(days=7):
    from datetime import timedelta as _td
    conn = ss_topic_connect()
    try:
        rows = conn.execute("SELECT topic, SUM(searches) AS total FROM topic_counts WHERE day >= ? AND day <= ? GROUP BY topic ORDER BY total DESC, topic ASC", ((ss_today()-_td(days=days-1)).isoformat(), ss_today().isoformat())).fetchall()
        allowed = {name for name, _ in _SS_PUBLIC_TOPICS}
        return [(topic, int(total)) for topic, total in rows if topic in allowed]
    finally:
        conn.close()


def ss_markup(rows, back="home", back_text="⬅️ 返回首页"):
    return InlineKeyboardMarkup(rows + [[InlineKeyboardButton(back_text, callback_data=back)]])


def ss_help_menu():
    return ss_markup([
        [InlineKeyboardButton("🔍 搜索教程", callback_data="ss|guide|search"), InlineKeyboardButton("📥 收录教程", callback_data="ss|guide|submit")],
        [InlineKeyboardButton("🛡 群主管理", callback_data="ss|guide|manage"), InlineKeyboardButton("📈 增长曝光", callback_data="ss|guide|growth")],
        [InlineKeyboardButton("📣 营销中心", callback_data="advertise_start"), InlineKeyboardButton("💰 赚钱", callback_data="ss|money")],
        [InlineKeyboardButton("📋 常用命令", callback_data="ss|guide|commands"), InlineKeyboardButton("💬 联系官方", url="https://t.me/sou26131")],
        [InlineKeyboardButton("📢 官方公告", url="https://t.me/sou261315")],
    ])


def ss_help_text():
    return ("📖 搜搜｜使用帮助\n\n"
            "最快的用法：直接发送一个关键词，查找已收录的群组、频道及公开资源。\n\n"
            "🔍 找资源：站内搜索、全网搜索、分类发现。\n"
            "📥 资源收录：提交公开链接，审核通过后进入目录。\n"
            "🛡 群组运营：按实际授权使用欢迎、规则及管理功能。\n"
            "📈 增长曝光：查看热门资源、提交推广申请。\n"
            "💰 营销推广：商家可选择推广套餐、查看订单。\n\n"
            "认准官方机器人 @bqyc_bot")


def ss_discover_keyboard(context):
    categories = DATA.get("categories", [])
    preferred = ["官方频道", "交流群", "新闻资讯", "实用工具", "学习教育", "游戏资源分享", "短剧", "小说", "海外生活", "商务合作", "购物优惠", "资源专区", "交友社区", "活动专区", "客服专区"]
    icons = {"官方频道":"📢", "交流群":"💬", "新闻资讯":"📰", "实用工具":"🛠", "学习教育":"📚", "游戏资源分享":"🎮", "短剧":"🎬", "小说":"📖", "海外生活":"🌏", "商务合作":"🤝", "购物优惠":"🛍", "资源专区":"📁", "交友社区":"👥", "活动专区":"🎁", "客服专区":"🎧"}
    order = list(dict.fromkeys([name for name in preferred if name in categories] + list(categories)))
    catalog = get_public_resource_catalog(context)
    rows = [
        [InlineKeyboardButton("💎 搜搜精选", callback_data="featured_list"), InlineKeyboardButton("🏆 资源榜", callback_data="popular_list"), InlineKeyboardButton("🔥 热搜词", callback_data="ss|hot|7|1")],
        [InlineKeyboardButton("🌏 场景/地区", callback_data="dir|home"), InlineKeyboardButton("🆕 提交收录", callback_data="resource_submit"), InlineKeyboardButton("📡 每日情报", url="https://t.me/sou261315")],
    ]
    for offset in range(0, len(order), 3):
        buttons = []
        for name in order[offset:offset + 3]:
            n = sum(1 for g in DATA.get("groups", []) if g.get("category") == name and is_valid_link(str(g.get("link") or "").strip()))
            n += sum(1 for item in catalog if public_resource_home_category(item) == name)
            buttons.append(InlineKeyboardButton(f"{icons.get(name, '📁')} {name} ({n})", callback_data=f"cat|{categories.index(name)}"))
        if buttons:
            rows.append(buttons)
    return ss_markup(rows)


async def ss_menu_callback(update, context, payload):
    query = update.callback_query
    if not query:
        return
    await query.answer()
    context.user_data.pop("websearch_query_pending", None)
    if payload == "ss|discover":
        total = len({str(g.get("link") or "").strip() for g in DATA.get("groups", []) if is_valid_link(str(g.get("link") or "").strip())})
        await query.edit_message_text(
            f"🧭 搜搜｜资源发现\n\n目录内当前有效链接：{total} 个\n\n选择分类，发现公开群组、频道和实用资源。\n分类数字含当前可用的额外公开目录。",
            reply_markup=ss_discover_keyboard(context))
    elif payload in ("help", "ss|help"):
        await query.edit_message_text(ss_help_text(), reply_markup=ss_help_menu())
    elif payload == "ss|mine":
        await query.edit_message_text("👤 我的搜搜\n\n管理推广订单，提交新的资源收录，或查阅使用教程。", reply_markup=ss_markup([
            [InlineKeyboardButton("📦 我的推广订单", callback_data="my_orders")],
            [InlineKeyboardButton("📥 提交我的群/频道", callback_data="resource_submit")],
            [InlineKeyboardButton("📣 商家推广", callback_data="advertise_start"), InlineKeyboardButton("📖 使用帮助", callback_data="ss|help")],
        ]))
    elif payload == "ss|money":
        await query.edit_message_text("💰 搜搜｜营销与曝光\n\n群主、频道主和商家可以申请收录或购买推广服务，增加资源曝光。\n\n推广套餐、收费和审核以实际订单页面为准。暂未开放推广分成或收益结算。", reply_markup=ss_markup([
            [InlineKeyboardButton("📣 商家入驻 / 广告推广", callback_data="advertise_start")],
            [InlineKeyboardButton("📥 免费提交资源", callback_data="resource_submit"), InlineKeyboardButton("📦 我的订单", callback_data="my_orders")],
            [InlineKeyboardButton("💬 联系官方", url="https://t.me/sou26131")],
        ]))
    elif payload.startswith("ss|hot|"):
        try:
            parts = payload.split("|")
            days = int(parts[2]); page = int(parts[3])
            if days not in (1, 7) or page < 1:
                raise ValueError
        except (IndexError, ValueError):
            days, page = 7, 1
        rows = []
        lines = [f"🔥 搜搜｜{'今日' if days == 1 else '近7日'}搜索热度", "", "发送关键词，搜索你感兴趣的内容。", ""]
        try:
            hot = ss_read_hot(days)
        except Exception:
            logger.exception("搜搜热搜读取失败")
            hot = []
            lines.append("搜索统计暂时不可用，请稍后重试。")
        per_page = 10
        pages = max(1, (len(hot)+per_page-1)//per_page)
        page = min(page, pages)
        if hot:
            for index, (topic, total) in enumerate(hot[(page-1)*per_page:page*per_page], start=(page-1)*per_page+1):
                lines.append(f"{index}. {topic} · {total} 次")
        else:
            lines.append("暂无搜索热度记录，数据将随实际搜索积累。")
        lines += ["", f"第 {page}/{pages} 页", "", "统计口径：预设公开主题的实际搜索计数（UTC+8），不公开原始查询词。"]
        pagination = []
        if page > 1:
            pagination.append(InlineKeyboardButton("⬅️ 上一页", callback_data=f"ss|hot|{days}|{page-1}"))
        if page < pages:
            pagination.append(InlineKeyboardButton("下一页 ➡️", callback_data=f"ss|hot|{days}|{page+1}"))
        if pagination:
            rows.append(pagination)
        if days != 1:
            rows.append([InlineKeyboardButton("查看今日热搜", callback_data="ss|hot|1|1")])
        if days != 7:
            rows.append([InlineKeyboardButton("查看近7日热搜", callback_data="ss|hot|7|1")])
        rows += [[InlineKeyboardButton("🏆 今日资源点击榜", callback_data="popular_list")], [InlineKeyboardButton("🧭 发现资源", callback_data="ss|discover")]]
        await query.edit_message_text("\n".join(lines), reply_markup=ss_markup(rows))
    elif payload.startswith("ss|guide|"):
        key = payload.split("|", 2)[2]
        guides = {
            "search": ("🔍 搜索教程\n\n直接发送关键词或使用 /search 关键词，可查找站内已收录资源。\n要搜索公开网页，可点击全网搜索，或使用 /websearch 关键词。", [[InlineKeyboardButton("🌐 全网搜索", callback_data="websearch_start"), InlineKeyboardButton("🧭 浏览分类", callback_data="ss|discover")]]),
            "submit": ("📥 收录教程\n\n点击提交资源，按提示填写名称、公开链接、简介与分类。管理员审核通过后才会正式收录。", [[InlineKeyboardButton("立即提交资源", callback_data="resource_submit")]]),
            "manage": ("🛡 群主管理\n\n先将机器人加入群组，并按需要设置权限。当前管理指令受机器人实际权限与管理员身份限制。", [[InlineKeyboardButton("＋ 添加到群组", url="https://t.me/bqyc_bot?startgroup")], [InlineKeyboardButton("＋ 添加到频道", url="https://t.me/bqyc_bot?startchannel&admin=manage_chat")]]),
            "growth": ("📈 增长曝光\n\n提交公开群组、频道或资源，经过审核进入目录；如需额外曝光，可查看商家推广套餐。", [[InlineKeyboardButton("📥 申请收录", callback_data="resource_submit"), InlineKeyboardButton("📣 商家推广", callback_data="advertise_start")]]),
            "commands": ("📋 常用命令\n\n/start、/index：打开首页\n/list：查看资源\n/search 关键词：站内搜索\n/websearch 关键词：全网搜索\n/submitresource：提交资源\n/help：帮助中心\n/cancel：取消当前操作", []),
        }
        body, buttons = guides.get(key, ("该帮助页面暂不可用。", []))
        await query.edit_message_text(body, reply_markup=ss_markup(buttons, back="ss|help", back_text="⬅️ 返回帮助"))
    else:
        await query.edit_message_text("该入口已更新，请返回首页。", reply_markup=ss_markup([]))

'''

HOME = r'''def home_keyboard(admin: bool = False, public_catalog: list[dict[str, Any]] | None = None) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🔥 热搜", callback_data="ss|hot|7|1"), InlineKeyboardButton("🧭 发现", callback_data="ss|discover")],
        [InlineKeyboardButton("🏆 群频道榜", callback_data="popular_list"), InlineKeyboardButton("👤 我的", callback_data="ss|mine")],
        [InlineKeyboardButton("📖 帮助", callback_data="ss|help"), InlineKeyboardButton("💰 赚钱", callback_data="ss|money")],
        [InlineKeyboardButton("🌐 全网搜索", callback_data="websearch_start"), InlineKeyboardButton("📥 申请收录", callback_data="resource_submit")],
        [InlineKeyboardButton("📢 官方频道", url="https://t.me/sou261315"), InlineKeyboardButton("💬 官方交流群", url="https://t.me/sou26131")],
        [InlineKeyboardButton("＋ 添加到群组", url="https://t.me/bqyc_bot?startgroup"), InlineKeyboardButton("＋ 添加到频道", url="https://t.me/bqyc_bot?startchannel&admin=manage_chat")],
    ]
    if admin:
        rows.append([InlineKeyboardButton("🛠 管理员快捷指令", callback_data="admin_tools")])
    return InlineKeyboardMarkup(rows)
'''

SHOW_HOME = r'''async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False) -> None:
    text = ("🔍 搜搜｜中文综合搜索\n\n"
            "直接发送关键词，寻找感兴趣的群组、频道及公开资源。\n\n"
            "群组 · 频道 · 影视 · 资讯 · 工具\n\n"
            "发现优质资源，连接全球华人。")
    keyboard = home_keyboard(admin=is_admin(update))
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    elif update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=keyboard)
'''

HELP_COMMAND = r'''async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(ss_help_text(), reply_markup=ss_help_menu())
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='写入修改并自动备份；不自动重启')
    args = parser.parse_args()
    target = Path.cwd() / 'bot.py'
    if not target.is_file():
        raise SystemExit('错误：请先进入 C:\\apps\\tg-index-bot。')
    raw = target.read_bytes()
    original = raw.decode('utf-8-sig')
    if MARKER in original:
        raise SystemExit('本版本补丁已存在，无需重复执行。')
    # normalise for AST line positions; write with original line ending convention
    source = original.replace('\r\n', '\n').replace('\r', '\n')
    tree = ast.parse(source)
    funcs = {n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    need = {'home_keyboard','show_home','help_command','menu_callback','search_keyword','perform_websearch'}
    missing = need-funcs.keys()
    if missing:
        raise SystemExit(f'预检失败：缺少函数 {sorted(missing)}，未修改任何文件。')
    helpers = {n.name for n in ast.parse(HELPERS).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    if helpers & funcs.keys():
        raise SystemExit('预检失败：新导航函数名冲突；未修改任何文件。')
    changes = []
    def replace(name, body):
        n = funcs[name]
        if n.decorator_list:
            raise SystemExit(f'预检失败：{name} 出现未知装饰器。')
        changes.append((n.lineno-1, n.end_lineno, body.strip('\n')+'\n'))
    replace('home_keyboard', HELPERS+'\n\n'+HOME)
    replace('show_home', SHOW_HOME)
    replace('help_command', HELP_COMMAND)
    menu = funcs['menu_callback']
    anchors = [n for n in menu.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='payload' for t in n.targets) and ast.unparse(n.value) in ("query.data or ''", 'query.data or ""')]
    if len(anchors)!=1:
        raise SystemExit('预检失败：菜单回调入口与预期不同。')
    changes.append((anchors[0].end_lineno, anchors[0].end_lineno, '    if payload == "help" or payload.startswith("ss|"):\n        await ss_menu_callback(update, context, payload)\n        return\n'))
    search = funcs['search_keyword']
    guards = [n for n in search.body if isinstance(n,ast.If) and isinstance(n.test,ast.UnaryOp) and isinstance(n.test.op,ast.Not) and isinstance(n.test.operand,ast.Name) and n.test.operand.id=='keyword' and any(isinstance(x,ast.Return) for x in n.body)]
    if len(guards)!=1:
        raise SystemExit('预检失败：站内搜索关键词入口与预期不同。')
    changes.append((guards[0].end_lineno, guards[0].end_lineno, '    ss_track_topic(update, context, keyword)\n'))
    web = funcs['perform_websearch']
    args_names = {a.arg for a in web.args.posonlyargs+web.args.args+web.args.kwonlyargs}
    if not {'update','context','keyword','page'} <= args_names:
        raise SystemExit('预检失败：全网搜索参数与预期不同。')
    first = web.body[0]
    index = first.end_lineno if isinstance(first,ast.Expr) and isinstance(first.value,ast.Constant) and isinstance(first.value.value,str) else first.lineno-1
    changes.append((index,index,'    if page == 1:\n        ss_track_topic(update, context, keyword)\n'))
    lines = source.splitlines(keepends=True)
    for start,end,body in sorted(changes, key=lambda c:c[0], reverse=True):
        lines[start:end] = [body]
    result = ''.join(lines)
    compile(result, str(target),'exec')
    result_tree = ast.parse(result)
    if len([n for n in result_tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name=='menu_callback']) != 1:
        raise SystemExit('验证失败：回调函数数量异常。')
    print('预检成功：原有业务回调保留，已通过 Python 编译检查。')
    print('升级范围：首页、发现、热搜、群频道榜入口、我的、帮助、赚钱及添加机器人入口。')
    print('未改动 PostgreSQL、搜索 API 密钥、订单、资源审核、启动任务。')
    if not args.apply:
        print('当前为预检模式：未修改 bot.py，也未重启机器人。使用 --apply 才实际写入。')
        return
    if target.read_bytes() != raw:
        raise SystemExit('文件在预检期间发生变化，已取消写入。')
    backups=target.parent/'backups';backups.mkdir(exist_ok=True)
    stamp=datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    backup=backups/f'bot.py.before_sousou_ui_{stamp}.bak'
    shutil.copy2(target,backup)
    encoded=result.replace('\n','\r\n') if b'\r\n' in raw else result
    encoding='utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'
    tmp=target.with_name(f'bot.py.sousou_{stamp}.tmp')
    try:
        tmp.write_bytes(encoded.encode(encoding))
        compile(tmp.read_text(encoding='utf-8-sig'), str(target), 'exec')
        os.replace(tmp,target)
    finally:
        if tmp.exists(): tmp.unlink()
    print(f'升级补丁写入成功。原文件备份：{backup}')
    print('尚未重启机器人。请先检查输出，再安排 VPS 计划任务重启。')


if __name__ == '__main__':
    main()
