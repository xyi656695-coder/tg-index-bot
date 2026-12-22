# -*- coding: utf-8 -*-
"""搜搜 V10.1：本地 Mini App 预览，只读目录 API，监听本机。"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT=Path(__file__).resolve().parent
DATA_FILE=ROOT/"data.json"
PRIVATE_DATA=ROOT.parent/"tg-index-bot-data"
TZ=dt.timezone(dt.timedelta(hours=8))
TOPICS={"Telegram工具","AI工具","菲律宾生活","海外资讯","新闻资讯","游戏资源","免费软件","科技工具","编程开发","学习教育","短剧影视","小说阅读","购物优惠","华人交流","商务合作"}
BLOCKED={"黑灰产","博彩赌博","18禁成人内容"}
RESERVED={"joinchat","share","addstickers","addemoji","proxy","socks","login","setlanguage","confirmphone","iv","invoice","boost","giftcode","contact","addlist","bg","c","s"}
CACHE={"at":0.0,"value":None}
LOCK=threading.Lock()
PAGE_SIZE=12

HTML=r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>搜搜 · Telegram 资源索引</title>
<link rel="stylesheet" href="/app.css">
<script async src="https://telegram.org/js/telegram-web-app.js"></script>
<script defer src="/app.js"></script>
</head><body>
<div class="shell">
<header class="header"><button class="brand" type="button" id="brand" aria-label="返回首页"><span class="brand-mark">搜</span><span><strong>搜搜</strong><small>Telegram 资源索引</small></span></button><button type="button" class="open-bot" id="top-bot">打开机器人 ↗</button></header>
<main id="main">
<section id="home" class="view active">
<div class="search-panel"><div class="headline"><h1>发现你的兴趣社区</h1><span class="status" id="catalog-status">正在读取目录</span></div>
<form id="search-form" class="search-form"><span class="search-icon" aria-hidden="true"></span><input id="search-input" maxlength="100" autocomplete="off" placeholder="搜索群组、频道、关键词" aria-label="搜索资源"><button type="submit">搜索</button></form>
<div class="pill-row" id="kind-filter"><button type="button" class="pill selected" data-kind="all">全部</button><button type="button" class="pill" data-kind="groups">群组</button><button type="button" class="pill" data-kind="channels">频道</button></div></div>
<div id="home-default">
<section class="section"><div class="section-heading"><h2>近7日热门主题</h2><button class="subtle" id="hot-more">查看趋势 →</button></div><div class="topic-grid" id="hot-topics"></div></section>
<section class="section"><div class="section-heading"><h2>分类发现</h2><button class="subtle" id="category-more">全部分类 →</button></div><div class="category-grid" id="quick-cats"></div></section>
<section class="section"><div class="section-heading"><h2>最新收录</h2><button class="subtle" id="latest-more">查看更多 →</button></div><div class="list" id="latest-list"></div></section>
</div>
<section id="search-results" class="section hidden" aria-live="polite"><div class="section-heading"><h2 id="result-title">搜索结果</h2><button class="subtle" id="clear-search">清除筛选</button></div>
<div class="meta" id="result-count"></div><div class="list" id="results-list"></div><div class="pagination" id="result-pages"></div>
<div class="bot-help"><span>站内暂未找到？</span><button type="button" id="bot-search" class="subtle">到机器人补查公开 Telegram →</button></div></section>
</section>
<section id="discover" class="view"><div class="page-title"><h1>分类发现</h1><p>浏览正式收录的公开 Telegram 资源。</p></div><div class="category-grid big" id="all-cats"></div></section>
<section id="rank" class="view"><div class="page-title"><h1>资源排行榜</h1><p>依据搜搜真实目录访问记录。</p></div>
<div class="pill-row wrap" id="rank-kind"><button class="pill selected" data-rank="all">访问榜</button><button class="pill" data-rank="groups">群组</button><button class="pill" data-rank="channels">频道</button><button class="pill" data-rank="latest">最新收录</button><button class="pill" data-rank="hot">热搜趋势</button></div>
<div id="rank-days" class="pill-row"><button class="pill" data-days="1">今日</button><button class="pill selected" data-days="7">近7日</button></div><div id="rank-list" class="list"></div><div id="rank-pages" class="pagination"></div><p class="fine" id="rank-note"></p></section>
<section id="my" class="view"><div class="page-title"><h1>运营与服务</h1><p>需要验证身份、审核或付款的操作，继续在原机器人完成。</p></div>
<div class="action-list">
<button class="action" data-command="/owner"><span class="action-icon">▣</span><span><strong>群主运营中心</strong><small>认领、免费收录、资源统计</small></span><span class="arrow">›</span></button>
<button class="action" data-command="/promo_center"><span class="action-icon">↗</span><span><strong>商业推广</strong><small>推广套餐、我的订单、效果统计</small></span><span class="arrow">›</span></button>
<button class="action" data-command="/submitresource"><span class="action-icon">＋</span><span><strong>提交资源</strong><small>人工审核后进入正式目录</small></span><span class="arrow">›</span></button>
<button class="action" data-command="/help"><span class="action-icon">?</span><span><strong>使用帮助</strong><small>机器人指令及使用指南</small></span><span class="arrow">›</span></button>
</div><div class="handoff" id="handoff" hidden><p>请在机器人私聊中发送下列命令：</p><code id="handoff-command"></code><button type="button" id="handoff-copy">复制命令</button><button type="button" class="primary" id="handoff-open">打开 @bqyc_bot</button></div>
<div class="official"><a href="https://t.me/sou261315" data-tg>官方频道 ↗</a><a href="https://t.me/sou26131" data-tg>官方交流群 ↗</a></div></section>
</main><div id="toast" class="toast" role="status" hidden></div></div>
<nav class="dock" aria-label="主要导航"><div class="dock-inner"><button type="button" class="tab selected" data-view="home" aria-current="page"><span>⌕</span><small>搜索</small></button><button type="button" class="tab" data-view="discover"><span>▦</span><small>发现</small></button><button type="button" class="tab" data-view="rank"><span>▥</span><small>榜单</small></button><button type="button" class="tab" data-view="my"><span>◉</span><small>我的</small></button></div></nav>
</body></html>'''

CSS=r'''
:root{color-scheme:light;--bg:#f4f7f5;--paper:#fff;--ink:#132c28;--muted:#667e77;--line:#e0e8e4;--accent:#087c6a;--accent-ink:#fff;--soft:#e8f3ef}
*{box-sizing:border-box}html,body{margin:0;min-height:100%;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}body{padding-bottom:calc(86px + env(safe-area-inset-bottom))}button,input{font:inherit}button{cursor:pointer;border:0;background:none;color:inherit}a{color:var(--accent);text-decoration:none}button:focus-visible,a:focus-visible,input:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.shell{max-width:720px;margin:0 auto;padding:0 24px}.header{height:80px;display:flex;align-items:center;justify-content:space-between;gap:14px}.brand{display:flex;align-items:center;gap:10px;padding:0;text-align:left}.brand-mark{display:grid;place-items:center;width:42px;height:42px;border-radius:14px;background:var(--accent);color:var(--accent-ink);font-weight:800;font-size:22px}.brand strong{font-size:21px;display:block;letter-spacing:.08em}.brand small{font-size:11px;color:var(--muted);display:block;margin-top:1px}.open-bot{font-size:12px;color:var(--accent);padding:9px 11px;border:1px solid var(--line);background:var(--paper);border-radius:10px;white-space:nowrap}
.search-panel{background:var(--paper);border:1px solid var(--line);border-radius:24px;padding:24px 20px 18px;box-shadow:0 8px 30px rgba(13,65,48,.045)}.headline{display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:20px;flex-wrap:wrap}h1,h2,p{margin:0}h1{font-size:25px;line-height:1.35;letter-spacing:-.04em;font-weight:750}h2{font-size:17px;letter-spacing:-.025em}.status{color:var(--accent);font-size:11px;background:var(--soft);border-radius:8px;padding:5px 8px;margin-top:3px;max-width:100%}
.search-form{display:flex;align-items:center;gap:10px;border:1px solid var(--line);background:var(--bg);border-radius:13px;padding:5px 5px 5px 14px;min-height:52px}.search-icon{display:inline-block;width:15px;height:15px;border:1.8px solid var(--muted);border-radius:50%;position:relative;flex-shrink:0;margin-right:2px}.search-icon:after{content:"";position:absolute;right:-5px;bottom:-3px;width:6px;height:2px;background:var(--muted);transform:rotate(48deg)}.search-form input{min-width:0;flex:1;padding:10px 2px;outline:none;border:0;background:none;color:var(--ink);font-size:14px}.search-form input::placeholder{color:var(--muted)}.search-form button,.primary{min-height:41px;background:var(--accent);color:var(--accent-ink);border-radius:10px;font-weight:650;padding:9px 18px;font-size:14px}
.pill-row{display:flex;gap:8px;margin-top:16px;overflow-x:auto;scrollbar-width:none}.pill-row.wrap{flex-wrap:wrap}.pill{padding:8px 14px;border:1px solid var(--line);border-radius:20px;font-size:13px;white-space:nowrap;background:var(--paper);color:var(--muted)}.pill.selected{background:var(--soft);color:var(--accent);border-color:transparent;font-weight:650}
.section{margin-top:25px}.section-heading{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:13px}.subtle{font-size:12px;color:var(--accent);padding:5px 0;font-weight:550;white-space:nowrap}.topic-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}.topic{background:var(--paper);border:1px solid var(--line);border-radius:13px;display:flex;align-items:center;text-align:left;justify-content:space-between;padding:12px 11px;gap:8px;min-width:0}.topic>span:first-child{font-size:13px;font-weight:620;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.topic small{font-size:11px;color:var(--muted);white-space:nowrap}
.category-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.cat{min-width:0;display:flex;flex-direction:column;align-items:flex-start;text-align:left;gap:5px;padding:12px 10px 11px;border:1px solid var(--line);background:var(--paper);border-radius:14px}.cat-icon{background:var(--soft);color:var(--accent);display:grid;place-items:center;width:33px;height:33px;border-radius:11px;font-size:17px;line-height:1}.cat strong{font-size:13px;line-height:1.25;overflow-wrap:anywhere}.cat small{color:var(--muted);font-size:11px}.category-grid.big{gap:10px}.category-grid.big .cat{padding:15px 12px}
.list{border:1px solid var(--line);background:var(--paper);border-radius:18px;overflow:hidden}.list:empty{display:none}.resource{display:flex;align-items:center;gap:11px;padding:14px 13px;border-bottom:1px solid var(--line);text-align:left;width:100%;background:var(--paper);color:var(--ink)}.resource:last-child{border-bottom:0}.resource-icon{width:40px;height:40px;flex:none;border-radius:13px;background:var(--soft);color:var(--accent);font-weight:750;display:grid;place-items:center;font-size:18px}.resource-text{flex:1;min-width:0}.resource-name{font-size:14px;font-weight:650;line-height:1.4;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}.resource-meta{font-size:11px;color:var(--muted);line-height:1.45;margin-top:5px;display:flex;gap:7px;flex-wrap:wrap}.resource-desc{font-size:12px;margin-top:5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block}.resource-stat{font-size:12px;color:var(--accent);white-space:nowrap;font-weight:650}.arrow{color:var(--muted);font-size:20px}
.meta,.fine{color:var(--muted);font-size:12px;line-height:1.6}.meta{margin-bottom:10px}.fine{margin:12px 2px}.page-title{margin:12px 0 21px}.page-title p{font-size:13px;color:var(--muted);margin-top:7px;line-height:1.6}#rank-list{margin-top:14px}.empty{min-height:90px;color:var(--muted);font-size:13px;text-align:center;display:grid;place-items:center;padding:20px;line-height:1.6;border:1px dashed var(--line);border-radius:14px;background:var(--paper);grid-column:1/-1}.list .empty{border:0}.pagination{display:flex;align-items:center;justify-content:center;gap:12px;margin:16px 0;color:var(--muted);font-size:12px}.pagination button{padding:10px 14px;border:1px solid var(--line);border-radius:10px;background:var(--paper)}.pagination button:disabled{opacity:.38;cursor:default}.bot-help{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:center;color:var(--muted);font-size:12px;margin:16px 0;text-align:center}
.action-list,.handoff{background:var(--paper);border:1px solid var(--line);border-radius:18px;overflow:hidden}.action{display:flex;width:100%;text-align:left;align-items:center;gap:13px;padding:17px 14px;border-bottom:1px solid var(--line)}.action:last-child{border-bottom:0}.action-icon{display:grid;place-items:center;width:39px;height:39px;border-radius:12px;font-size:20px;background:var(--soft);color:var(--accent);flex:none}.action>span:nth-child(2){flex:1;min-width:0}.action strong{font-size:15px;display:block}.action small{display:block;color:var(--muted);font-size:12px;margin-top:5px}.handoff{margin-top:14px;padding:16px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}.handoff p{width:100%;font-size:13px;color:var(--muted)}.handoff code{font-size:14px;padding:10px;background:var(--bg);border-radius:9px;user-select:all;overflow-wrap:anywhere;max-width:100%}.handoff button:not(.primary){font-size:13px;color:var(--accent);padding:9px}.official{display:flex;gap:20px;justify-content:center;margin:25px 0;font-size:13px}
.dock{position:fixed;bottom:0;left:0;right:0;z-index:5;border-top:1px solid var(--line);background:var(--paper);padding-bottom:env(safe-area-inset-bottom)}.dock-inner{display:grid;grid-template-columns:repeat(4,1fr);max-width:720px;margin:0 auto;padding:6px 17px}.tab{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;color:var(--muted);height:57px;min-width:0;font-size:13px}.tab span{font-size:25px;line-height:25px;width:48px;border-radius:12px}.tab.selected{color:var(--accent);font-weight:700}.tab.selected span{background:var(--soft)}.tab small{font-size:11px}.view{display:none}.view.active{display:block}.hidden,[hidden]{display:none!important}.toast{position:fixed;bottom:90px;left:50%;transform:translateX(-50%);border-radius:10px;padding:12px 16px;background:var(--ink);color:var(--paper);max-width:90%;font-size:13px;z-index:10;text-align:center}
@media(max-width:440px){.shell{padding:0 15px}.header{height:70px}.search-panel{padding:19px 14px 15px}h1{font-size:22px}.headline{margin-bottom:15px}.section{margin-top:23px}.cat strong{font-size:12px}.category-grid{gap:7px}.resource{gap:9px;padding:13px 10px}.resource-icon{width:36px;height:36px}.resource-name{font-size:14px}.brand strong{font-size:19px}}
@media(max-width:330px){.category-grid,.category-grid.big{grid-template-columns:repeat(2,minmax(0,1fr))}.brand small{display:none}.status{font-size:10px}}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#101a19;--paper:#182725;--ink:#e7f1ef;--muted:#a7bbb5;--line:#2b3d39;--accent:#6ad1b8;--accent-ink:#10332a;--soft:#233e36}}
html.tg-dark{color-scheme:dark;--bg:#101a19;--paper:#182725;--ink:#e7f1ef;--muted:#a7bbb5;--line:#2b3d39;--accent:#6ad1b8;--accent-ink:#10332a;--soft:#233e36}html.tg-light{color-scheme:light;--bg:#f4f7f5;--paper:#fff;--ink:#132c28;--muted:#667e77;--line:#e0e8e4;--accent:#087c6a;--accent-ink:#fff;--soft:#e8f3ef}
'''
JS=r'''
"use strict";
const $=id=>document.getElementById(id);
const S={view:"home",home:null,q:"",category:"",kind:"all",page:1,rank:"all",days:7,rankPage:1,seq:0,rankSeq:0,cmd:""};
const BOT="https://t.me/bqyc_bot";
const iconMap={"官方频道":"◉","交流群":"◎","新闻资讯":"▤","实用工具":"⚙","学习教育":"▧","游戏资源分享":"♟","游戏娱乐":"♟","短剧":"▸","影视音乐":"♫","小说":"▤","海外生活":"◇","商务合作":"↗","购物优惠":"◈","资源专区":"▦","交友社区":"◎"};
function node(tag,cls,text){const x=document.createElement(tag);if(cls)x.className=cls;if(text!==undefined)x.textContent=text;return x}
function toast(msg){const x=$("toast");x.textContent=msg;x.hidden=false;clearTimeout(toast.id);toast.id=setTimeout(()=>x.hidden=true,2600)}
function safeLink(url){return /^https:\/\/t\.me\/[a-zA-Z][a-zA-Z0-9_]{3,31}$/.test(url)}
function openTelegram(url){if(!safeLink(url)){toast("链接暂不可用");return}const tg=window.Telegram?.WebApp;try{if(tg?.openTelegramLink&&tg.platform!=="unknown"){tg.openTelegramLink(url);return}}catch(e){}window.location.href=url}
function setupTelegram(){const tg=window.Telegram?.WebApp;if(!tg)return;try{tg.ready();tg.expand();const mode=tg.colorScheme;if(tg.platform!=="unknown"){document.documentElement.classList.toggle("tg-dark",mode==="dark");document.documentElement.classList.toggle("tg-light",mode==="light")}}catch(e){}}
function empty(root,msg){root.replaceChildren(node("div","empty",msg))}
async function api(path,payload){const opt={cache:"no-store"};if(payload!==undefined){opt.method="POST";opt.headers={"Content-Type":"application/json"};opt.body=JSON.stringify(payload)}const res=await fetch(path,opt);const data=await res.json();if(!res.ok)throw Error(data.error||"暂时无法读取");return data}
function go(view){S.view=view;for(const section of document.querySelectorAll(".view"))section.classList.toggle("active",section.id===view);for(const tab of document.querySelectorAll(".tab")){const selected=tab.dataset.view===view;tab.classList.toggle("selected",selected);if(selected)tab.setAttribute("aria-current","page");else tab.removeAttribute("aria-current")}window.scrollTo({top:0,behavior:"auto"});if(view==="rank")loadRank();if(view==="discover"&&!S.home)loadHome()}
function categoryCard(root,c){const b=node("button","cat");b.type="button";b.append(node("span","cat-icon",iconMap[c.name]||"▦"),node("strong","",c.name),node("small","",c.count+" 条资源"));b.onclick=()=>{S.category=c.name;S.q="";S.kind="all";S.page=1;$("search-input").value="";kindButtons();go("home");loadSearch()};root.append(b)}
function resourceRow(root,r,rank=false){const a=node("button","resource");a.type="button";const icon=node("span","resource-icon",r.kind==="群组"?"◎":r.kind==="频道"?"▤":"↗");const t=node("span","resource-text");t.append(node("span","resource-name",r.name));const meta=node("span","resource-meta");meta.append(node("span","",r.kind||"待核验"),node("span","",r.category));if(r.approved_label&&((S.rank==="latest"&&rank)||(!rank&&!S.q)))meta.append(node("span","","收录 "+r.approved_label));t.append(meta);if(r.description&&!rank)t.append(node("span","resource-desc",r.description));a.append(icon,t);if(rank&&typeof r.clicks==="number"&&S.rank!=="latest")a.append(node("span","resource-stat",r.clicks+" 次"));a.append(node("span","arrow","›"));a.onclick=()=>openTelegram(r.url);root.append(a)}
function topicButtons(items){const root=$("hot-topics");root.replaceChildren();if(!items.length){empty(root,"暂无热搜记录");return}for(const item of items.slice(0,6)){const b=node("button","topic");b.type="button";b.append(node("span","",item.name),node("small","",item.count+" 次"));b.onclick=()=>{S.q=item.name;S.category="";S.kind="all";S.page=1;$("search-input").value=item.name;kindButtons();go("home");loadSearch()};root.append(b)}}
async function loadHome(){try{const d=await api("/api/home");S.home=d;$("catalog-status").textContent=d.total+" 条正式资源";topicButtons(d.hot||[]);const quick=$("quick-cats"),all=$("all-cats");quick.replaceChildren();all.replaceChildren();for(const c of d.categories.slice(0,6))categoryCard(quick,c);for(const c of d.categories)categoryCard(all,c);if(!d.categories.length){empty(quick,"目录暂无分类");empty(all,"目录暂无分类")}const latest=$("latest-list");latest.replaceChildren();for(const r of d.latest)resourceRow(latest,r);if(!d.latest.length)empty(latest,"暂无可确认审核时间的资源")}catch(e){$("catalog-status").textContent="目录暂不可读取";for(const id of ["hot-topics","quick-cats","all-cats","latest-list"])empty($(id),"读取失败，请刷新重试");toast("目录数据暂时不可用")}}
function kindButtons(){for(const b of $("kind-filter").querySelectorAll("button"))b.classList.toggle("selected",b.dataset.kind===S.kind)}
function pageControls(root,page,pages,onClick){root.replaceChildren();if(pages<=1)return;const prev=node("button","","上一页"),next=node("button","","下一页");prev.disabled=page<=1;next.disabled=page>=pages;prev.onclick=()=>onClick(page-1);next.onclick=()=>onClick(page+1);root.append(prev,node("span","",page+" / "+pages),next)}
async function loadSearch(){const seq=++S.seq;$("home-default").classList.add("hidden");$("search-results").classList.remove("hidden");$("result-title").textContent=S.category?S.category+" · 搜索结果":"搜索结果";$("result-count").textContent="正在搜索…";empty($("results-list"),"正在读取目录…");$("result-pages").replaceChildren();try{const d=await api("/api/search",{q:S.q,category:S.category,kind:S.kind,page:S.page});if(seq!==S.seq)return;S.page=d.page;$("result-count").textContent="匹配 "+d.total+" 条 · 仅正式索引";const root=$("results-list");root.replaceChildren();for(const r of d.items)resourceRow(root,r);if(!d.items.length)empty(root,"暂无匹配的正式资源，试试其他关键词");pageControls($("result-pages"),d.page,d.pages,p=>{S.page=p;loadSearch()})}catch(e){if(seq===S.seq){$("result-count").textContent="暂时不可读取";empty($("results-list"),e.message)}}}
function clearSearch(){++S.seq;S.q="";S.category="";S.kind="all";S.page=1;$("search-input").value="";kindButtons();$("home-default").classList.remove("hidden");$("search-results").classList.add("hidden")}
function rankButtons(){for(const b of $("rank-kind").querySelectorAll("button"))b.classList.toggle("selected",b.dataset.rank===S.rank);for(const b of $("rank-days").querySelectorAll("button"))b.classList.toggle("selected",Number(b.dataset.days)===S.days);$("rank-days").classList.toggle("hidden",S.rank==="latest"||S.rank==="hot")}
async function loadRank(){const seq=++S.rankSeq;rankButtons();empty($("rank-list"),"正在读取榜单…");$("rank-pages").replaceChildren();$("rank-note").textContent="";try{if(S.rank==="hot"){const d=await api("/api/trend");if(seq!==S.rankSeq)return;const root=$("rank-list");root.replaceChildren();for(const day of d.days){const row=node("div","resource");row.append(node("span","resource-icon","⌁"),node("span","resource-text",day.day),node("span","resource-stat",day.count+" 次"));root.append(row)}$("rank-note").textContent="预设主题搜索记录，不代表独立用户数。";return}const d=await api("/api/rank?kind="+encodeURIComponent(S.rank)+"&days="+S.days+"&page="+S.rankPage);if(seq!==S.rankSeq)return;const root=$("rank-list");root.replaceChildren();for(const r of d.items)resourceRow(root,r,true);if(!d.items.length)empty(root,"暂无榜单记录，数据随实际访问积累。");pageControls($("rank-pages"),d.page,d.pages,p=>{S.rankPage=p;loadRank()});$("rank-note").textContent=S.rank==="latest"?"按真实审核时间排序。":"仅统计原目录打开请求，直接链接访问不计入；类型待核验资源不进入群/频道分榜。"}catch(e){if(seq===S.rankSeq)empty($("rank-list"),e.message)}}
async function copyCommand(command){try{await navigator.clipboard.writeText(command);toast("命令已复制，请到机器人粘贴发送")}catch(e){toast("请长按选择命令并复制")}}
document.querySelectorAll(".tab").forEach(b=>b.onclick=()=>go(b.dataset.view));
$("brand").onclick=()=>{clearSearch();go("home");loadHome()};$("top-bot").onclick=()=>openTelegram(BOT);
$("search-form").onsubmit=e=>{e.preventDefault();S.q=$("search-input").value.trim();S.category="";S.page=1;loadSearch()};
$("kind-filter").addEventListener("click",e=>{const b=e.target.closest("button[data-kind]");if(!b)return;S.kind=b.dataset.kind;S.q=$("search-input").value.trim();S.page=1;kindButtons();loadSearch()});
$("clear-search").onclick=clearSearch;$("category-more").onclick=()=>go("discover");
$("hot-more").onclick=()=>{S.rank="hot";S.rankPage=1;go("rank")};$("latest-more").onclick=()=>{S.rank="latest";S.rankPage=1;go("rank")};
$("rank-kind").addEventListener("click",e=>{const b=e.target.closest("button[data-rank]");if(b){S.rank=b.dataset.rank;S.rankPage=1;loadRank()}});
$("rank-days").addEventListener("click",e=>{const b=e.target.closest("button[data-days]");if(b){S.days=Number(b.dataset.days);S.rankPage=1;loadRank()}});
$("bot-search").onclick=()=>{S.cmd=S.q?"/websearch "+S.q:"/websearch";go("my");$("handoff-command").textContent=S.cmd;$("handoff").hidden=false};
document.querySelectorAll("[data-command]").forEach(b=>b.onclick=()=>{S.cmd=b.dataset.command;$("handoff-command").textContent=S.cmd;$("handoff").hidden=false});
$("handoff-copy").onclick=()=>copyCommand(S.cmd);$("handoff-open").onclick=()=>openTelegram(BOT);
document.querySelectorAll("[data-tg]").forEach(a=>a.onclick=e=>{e.preventDefault();openTelegram(a.href)});
setupTelegram();window.addEventListener("load",setupTelegram);loadHome();
'''


def clean(value,limit=100):
    return " ".join(str(value or "").split())[:limit]


def tg_username(link):
    try:
        p=urlsplit(str(link or "").strip())
        if p.scheme not in {"http","https"} or p.netloc.lower() not in {"t.me","telegram.me","www.t.me","www.telegram.me"}:return ""
        parts=[x for x in p.path.split("/") if x]
        if parts and parts[0].lower()=="s":parts=parts[1:]
        if not parts or len(parts)>2 or (len(parts)==2 and not parts[1].isdigit()):return ""
        u=parts[0].lower()
        return u if re.fullmatch(r"[a-z][a-z0-9_]{3,31}",u) and u not in RESERVED else ""
    except Exception:return ""


def read_sqlite(path,sql,params=()):
    if not path.is_file():return []
    try:
        c=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)
        c.row_factory=sqlite3.Row
        try:return [dict(r) for r in c.execute(sql,params).fetchall()]
        finally:c.close()
    except (sqlite3.Error,OSError):return []


def public_approval_time(value):
    if value is None:return (0,"")
    try:
        if value.tzinfo is None:value=value.replace(tzinfo=dt.timezone.utc)
        return value.timestamp(),value.astimezone(TZ).strftime("%m-%d %H:%M")
    except (AttributeError,ValueError,TypeError,OverflowError):return (0,"")


def read_db():
    # Read existing project environment and database connector; never import or start bot.py.
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=ROOT/".env",override=False)
    import database
    today=dt.datetime.now(TZ).date()
    with database.connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        managed=conn.execute("SELECT id,link,status,reviewed_at,directory_id FROM resources WHERE link IS NOT NULL").fetchall()
        clicks=conn.execute("""SELECT directory_id,name,category,click_date,clicks FROM resource_click_daily
                                WHERE click_date BETWEEN %s AND %s""",(today-dt.timedelta(days=6),today)).fetchall()
    return [dict(r) for r in managed],[dict(r) for r in clicks]


def build_snapshot():
    raw=json.loads(DATA_FILE.read_text(encoding="utf-8-sig"))
    if not isinstance(raw,dict) or not isinstance(raw.get("groups",raw.get("组")),list):raise ValueError("目录格式不匹配")
    groups=raw.get("groups",raw.get("组"))
    managed,clicks=read_db()
    today=dt.datetime.now(TZ).date()
    histories={}
    for r in managed:
        u=tg_username(r.get("link"))
        if u:histories.setdefault(u,[]).append(r)
    counts={}
    for r in clicks:
        key=(str(r["directory_id"]),str(r["name"]),str(r["category"]))
        a,b=counts.get(key,(0,0));n=max(0,int(r["clicks"] or 0))
        counts[key]=(a+(n if str(r["click_date"])==today.isoformat() else 0),b+n)
    types={str(r["username"]).casefold():r["kind"] for r in read_sqlite(PRIVATE_DATA/"sousou_discovery_candidates.sqlite3",
        "SELECT username,kind FROM discovery_candidates WHERE kind IN ('群组','频道')")}
    unique={}
    for index,g in enumerate(groups,1):
        if not isinstance(g,dict):continue
        u=tg_username(g.get("link") or g.get("链接"))
        if not u:continue
        category=clean(g.get("category") or "交流群",50)
        if category in BLOCKED:continue
        rid=str(g.get("id") or g.get("directory_id") or index)
        h=histories.get(u,[]);approved=[x for x in h if x["status"]=="approved"]
        if h and not approved:continue
        linked=[r for r in h if r.get("directory_id") is not None and str(r["directory_id"])==rid]
        if linked and not any(r["status"]=="approved" for r in linked):continue
        name=str(g.get("name") or g.get("名称") or u)
        desc=clean(g.get("description") or g.get("介绍"),180)
        key=(rid,name[:200],str(g.get("category") or "未分类")[:100])
        one,week=counts.get(key,(0,0))
        latest=max((public_approval_time(r.get("reviewed_at")) for r in approved),default=(0,""))
        if u in unique:
            prior=unique[u]
            if rid not in prior["_ids"]:
                prior["_ids"].add(rid);prior["daily"]+=one;prior["weekly"]+=week
            if latest[0]>prior["_reviewed"][0]:prior["_reviewed"]=latest;prior["approved_label"]=latest[1]
            continue
        unique[u]={"username":u,"url":"https://t.me/"+u,"name":clean(name,80) or u,"description":desc,
                   "category":category,"kind":types.get(u,""),"daily":one,"weekly":week,
                   "_ids":{rid},"_reviewed":latest,"approved_label":latest[1]}
    topics=read_sqlite(PRIVATE_DATA/"sousou_search_topics.sqlite3",
        "SELECT day,topic,searches FROM topic_counts WHERE day BETWEEN ? AND ?",
        ((today-dt.timedelta(days=6)).isoformat(),today.isoformat()))
    bytopic={};byday={}
    for r in topics:
        if r["topic"] not in TOPICS:continue
        n=max(0,int(r["searches"] or 0));bytopic[r["topic"]]=bytopic.get(r["topic"],0)+n;byday[r["day"]]=byday.get(r["day"],0)+n
    items=list(unique.values());cat_count={}
    for item in items:cat_count[item["category"]]=cat_count.get(item["category"],0)+1
    order=raw.get("categories") if isinstance(raw.get("categories"),list) else []
    ordered=list(dict.fromkeys([x for x in order if isinstance(x,str) and x in cat_count]+sorted(cat_count)))
    return {"items":items,"categories":[{"name":c,"count":cat_count[c]} for c in ordered],
        "hot":[{"name":k,"count":n} for k,n in sorted(bytopic.items(),key=lambda x:(-x[1],x[0])) if n>0],
        "trend":[{"day":(today-dt.timedelta(days=i)).isoformat()[5:],"count":byday.get((today-dt.timedelta(days=i)).isoformat(),0)} for i in range(6,-1,-1)]}


def snapshot(force=False):
    with LOCK:
        now=time.monotonic()
        if not force and CACHE["value"] is not None and now-CACHE["at"]<20:return CACHE["value"]
        data=build_snapshot()
        CACHE.update(at=time.monotonic(),value=data)
        return data


def public_item(item,clicks=None):
    result={k:item[k] for k in ("name","url","category","kind","description","approved_label")}
    if clicks is not None:result["clicks"]=clicks
    return result


def latest_items(data):
    return sorted([r for r in data["items"] if r["_reviewed"][0]>0],key=lambda r:(-r["_reviewed"][0],r["name"]))


def integer(value,default=1,lo=1,hi=2000):
    if isinstance(value,bool):return default
    try:return max(lo,min(hi,int(value)))
    except (ValueError,TypeError,OverflowError):return default


def page_result(items,page,metric=None):
    total=len(items);pages=max(1,(total+PAGE_SIZE-1)//PAGE_SIZE);page=min(integer(page),pages)
    return {"items":[public_item(r,r[metric] if metric else None) for r in items[(page-1)*PAGE_SIZE:page*PAGE_SIZE]],"total":total,"page":page,"pages":pages}


def search_data(data,payload):
    q=clean(payload.get("q"),100).casefold()
    category=clean(payload.get("category"),50)
    kind=payload.get("kind","all")
    if kind not in ("all","groups","channels"):kind="all"
    kind_label={"groups":"群组","channels":"频道"}.get(kind)
    words=q.split();results=[]
    for item in data["items"]:
        if category and item["category"]!=category:continue
        if kind_label and item["kind"]!=kind_label:continue
        name=item["name"].casefold();haystack=" ".join((name,item["username"],item["category"].casefold(),item["description"].casefold()))
        if words and not all(word in haystack for word in words):continue
        score=(100 if q and name==q else 0)+(40 if q and q in name else 0)+sum(10 for word in words if word in name)
        results.append((score,item))
    results.sort(key=lambda pair:(-pair[0],-pair[1]["weekly"],pair[1]["name"].casefold()))
    return page_result([r for _,r in results],payload.get("page",1))


def rank_data(data,params):
    kind=params.get("kind",["all"])[0]
    if kind=="latest":return page_result(latest_items(data)[:100],params.get("page",[1])[0])
    label={"groups":"群组","channels":"频道"}.get(kind)
    metric="daily" if params.get("days",["7"])[0]=="1" else "weekly"
    rows=[r for r in data["items"] if r[metric]>0 and (not label or r["kind"]==label)]
    rows.sort(key=lambda r:(-r[metric],r["name"].casefold()))
    return page_result(rows[:100],params.get("page",[1])[0],metric)


def home_data(data):
    return {"total":len(data["items"]),"categories":data["categories"],"hot":data["hot"],
            "latest":[public_item(x) for x in latest_items(data)[:6]]}


STATIC={"/":("text/html; charset=utf-8",HTML),"/app.css":("text/css; charset=utf-8",CSS),"/app.js":("application/javascript; charset=utf-8",JS)}
CSP="default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'self' https://web.telegram.org; form-action 'self'"


def json_response(code,value):
    return code,"application/json; charset=utf-8",json.dumps(value,ensure_ascii=False,separators=(",",":")).encode("utf-8")


def dispatch(method,path,payload=None):
    p=urlsplit(path)
    if method=="GET" and p.path in STATIC:
        mime,text=STATIC[p.path];return 200,mime,text.encode("utf-8")
    if method=="GET" and p.path=="/health":return 200,"application/json; charset=utf-8",b'{"ok":true}'
    if (method,p.path) not in {("GET","/api/home"),("POST","/api/search"),("GET","/api/rank"),("GET","/api/trend")}:
        return json_response(404,{"error":"入口不存在"})
    try:
        data=snapshot()
        if p.path=="/api/home":value=home_data(data)
        elif p.path=="/api/search":value=search_data(data,payload or {})
        elif p.path=="/api/rank":value=rank_data(data,parse_qs(p.query))
        else:value={"days":data["trend"]}
        return json_response(200,value)
    except Exception as exc:
        # Never return credentials, raw query values, database errors or user data.
        print("目录读取暂不可用："+type(exc).__name__,flush=True)
        return json_response(503,{"error":"正式目录暂不可用，请稍后重试。"})


class Handler(BaseHTTPRequestHandler):
    def log_message(self,format,*args):pass
    def send_result(self,result):
        code,mime,body=result
        try:
            self.send_response(code);self.send_header("Content-Type",mime);self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store");self.send_header("Content-Security-Policy",CSP)
            self.send_header("X-Content-Type-Options","nosniff");self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Permissions-Policy","camera=(), microphone=(), geolocation=()")
            self.end_headers();self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    def do_GET(self):self.send_result(dispatch("GET",self.path))
    def do_POST(self):
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=4096 or "application/json" not in self.headers.get("Content-Type","").lower():raise ValueError
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict):raise ValueError
        except (ValueError,UnicodeError,TypeError):
            self.send_result(json_response(400,{"error":"请求格式无效"}));return
        self.send_result(dispatch("POST",self.path,data))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true",help="仅检查真实目录及只读数据库连接")
    parser.add_argument("--port",type=int,default=8765,help="本地预览端口")
    args=parser.parse_args()
    if not 1024<=args.port<=65535:raise SystemExit("端口不正确。")
    if args.check:
        try:data=snapshot(force=True)
        except Exception as exc:
            raise SystemExit("预检未通过：目录或只读数据库不可用（"+type(exc).__name__+"）。未写入任何数据。") from None
        print("V10.1 本地 Mini App 预检通过。")
        print(f"当前正式 Telegram 目录：{len(data['items'])} 条；分类：{len(data['categories'])} 个。")
        print(f"有实际审核时间的资源：{len(latest_items(data))} 条；有7日点击记录：{sum(r['weekly']>0 for r in data['items'])} 条。")
        print("仅只读；未修改 bot.py、data.json、PostgreSQL 或 SQLite，未启动服务器。")
        return
    server=ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
    print(f"搜搜 V10.1 本地预览已启动：http://127.0.0.1:{args.port}",flush=True)
    print("仅监听本机；请在 VPS 浏览器打开。不要将调试端口开放至公网。按 Ctrl+C 停止预览。",flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()


if __name__=="__main__":main()
