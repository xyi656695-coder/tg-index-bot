"use strict";
const $ = id => document.getElementById(id);
const tg = window.Telegram?.WebApp;
tg?.ready(); tg?.expand();
const state = {user:null, demo:false, page:1, query:"", category:"", hasMore:false, seq:0, saved:new Map(), items:[]};
const categoryIcon = name => ({官方频道:"官", 交流群:"群", 新闻资讯:"闻", 科技工具:"科", 实用工具:"工", 学习教育:"学", 游戏娱乐:"游", 海外生活:"海", 影视音乐:"影", 资源专区:"集"}[name] || name.slice(0,1) || "搜");
const canonical = url => /^https:\/\/t\.me\/[a-zA-Z][a-zA-Z0-9_]{3,31}$/.test(url);
function notice(message){$("alert").hidden=!message;$("alert").textContent=message||"";}
function empty(container, message){container.replaceChildren();const el=document.createElement("div");el.className="empty";el.textContent=message;container.append(el);}
async function api(path, params={}) {
  const response=await fetch(path+"?"+new URLSearchParams(params), {headers:{"X-Telegram-Init-Data":tg?.initData||""},cache:"no-store"});
  const data=await response.json();
  if(!response.ok)throw new Error(data.error||"连接失败，请稍后重试");
  return data;
}
function openLink(link){if(!canonical(link))return;if(tg?.initData && tg.openTelegramLink){tg.openTelegramLink(link);}else{window.open(link,"_blank","noopener,noreferrer");}}
function savedKey(){return "sousou-miniapp-favorites:"+String(state.user?.id??"guest");}
function readSaved(){try{state.saved=new Map(JSON.parse(localStorage.getItem(savedKey())||"[]").filter(([k,v])=>v && k===v.link && canonical(k)).slice(0,150));}catch{state.saved=new Map();}}
function save(){try{localStorage.setItem(savedKey(),JSON.stringify([...state.saved]));}catch{notice("设备存储不可用，本次收藏仅在当前会话保留。");}}
function setFavorite(btn,item){const active=state.saved.has(item.link);btn.textContent=active?"♥":"♡";btn.setAttribute("aria-pressed",String(active));btn.setAttribute("aria-label",active?"取消收藏":"收藏");}
function renderItems(container, items, message="暂无匹配资源"){
  container.replaceChildren();
  if(!items.length){empty(container,message);return;}
  for(const item of items){if(!canonical(item.link))continue;
    const node=$("item-template").content.cloneNode(true), icon=node.querySelector(".resource-icon"),
      meta=node.querySelector(".resource-meta"), title=node.querySelector("h3"), desc=node.querySelector("p"),
      open=node.querySelector(".open-link"), fav=node.querySelector(".favorite");
    icon.textContent=categoryIcon(item.category);meta.textContent=item.source==="external"?"外部搜索 · 未经搜搜审核":item.category;
    title.textContent=item.name;desc.textContent=item.description||"暂无介绍";open.addEventListener("click",()=>openLink(item.link));
    fav.hidden=item.source==="external";setFavorite(fav,item);fav.addEventListener("click",()=>{
      if(state.saved.has(item.link))state.saved.delete(item.link);
      else{if(state.saved.size>=150){notice("收藏已达150条，请先移除部分资源。");return;}state.saved.set(item.link,item);}
      save();document.querySelectorAll(".favorite[data-link]").forEach(b=>{if(b.dataset.link===item.link)setFavorite(b,item);});
      if(!$("saved-view").hidden)renderSaved();
    });fav.dataset.link=item.link;container.append(node);
  }
}
async function renderSaved(){
  if(!state.user || !state.saved.size){empty($("saved-items"),"暂无收藏。点击目录资源旁的爱心保存。");return;}
  empty($("saved-items"),"正在核对收藏资源…");
  try{
    const ids=[...state.saved.keys()].map(link=>link.split("/").pop()).join(",");
    const data=await api("/api/saved",{ids});
    const valid=new Map(data.items.map(item=>[item.link,item]));
    for(const key of [...state.saved.keys()])if(!valid.has(key))state.saved.delete(key);
    save();renderItems($("saved-items"),[...valid.values()],"收藏资源已下架或不可用。");
  }catch(e){empty($("saved-items"),e.message);}
}
function categoryCards(container, categories){
  container.replaceChildren();
  if(!categories.length){empty(container,"当前没有已上架的分类");return;}
  for(const c of categories){const btn=document.createElement("button");btn.className="category";
    const icon=document.createElement("span"),detail=document.createElement("span"),title=document.createElement("strong"),count=document.createElement("small");
    icon.className="category-icon";icon.textContent=categoryIcon(c.name);title.textContent=c.name;count.textContent=c.count+" 条资源";
    detail.append(title,count);btn.append(icon,detail);btn.addEventListener("click",()=>{showTab("search");$("query").value="";runSearch("",c.name,1);});container.append(btn);
  }
}
let trendSeq=0;
async function renderTrends(){
  if(!state.user){empty($("hot-list"),"请先从 Telegram 打开小程序。");empty($("rank-list"),"请先从 Telegram 打开小程序。");return;}
  const seq=++trendSeq;
  empty($("hot-list"),"正在加载热搜…");empty($("rank-list"),"正在加载榜单…");
  try{
    const data=await api("/api/trends");
    if(seq!==trendSeq)return;
    const hot=$("hot-list"), rank=$("rank-list");
    hot.replaceChildren();rank.replaceChildren();
    if(!data.hot.length)empty(hot,data.hot_notice||"暂无达到展示门槛的热搜，请稍后查看。");
    for(const item of data.hot){
      const row=document.createElement("button"), text=document.createElement("span"), count=document.createElement("span");
      row.className="trend-row";text.textContent=item.term;count.className="trend-count";count.textContent=item.count+" 次搜索";
      row.append(text,count);row.addEventListener("click",()=>{showTab("search");$("query").value=item.term;runSearch(item.term);});hot.append(row);
    }
    if(!data.ranking.length)empty(rank,data.ranking_notice||"暂无符合条件的近7日点击记录。");
    for(const [index,item] of data.ranking.entries()){
      if(!canonical(item.link))continue;
      const row=document.createElement("button"), position=document.createElement("span"), detail=document.createElement("span"), title=document.createElement("strong"), category=document.createElement("small"), count=document.createElement("span");
      row.className="trend-row ranked";position.className="rank-position";position.textContent=String(index+1);
      detail.className="rank-detail";title.textContent=item.name;category.textContent=item.category;detail.append(title,category);
      count.className="trend-count";count.textContent=item.clicks+" 次点击 ↗";
      row.append(position,detail,count);row.addEventListener("click",()=>openLink(item.link));rank.append(row);
    }
  }catch(e){if(seq!==trendSeq)return;empty($("hot-list"),e.message);empty($("rank-list"),e.message);}
}
$("refresh-trends").addEventListener("click",renderTrends);
function showTab(tab){
  for(const t of ["search","discover","saved","profile"]){$(t+"-view").hidden=t!==tab;}
  document.querySelectorAll(".tab").forEach(btn=>{const on=btn.dataset.tab===tab;btn.classList.toggle("active",on);if(on)btn.setAttribute("aria-current","page");else btn.removeAttribute("aria-current");});
  if(tab==="saved")renderSaved();if(tab==="discover")renderTrends();window.scrollTo({top:0,behavior:"auto"});
}
async function runSearch(query,category="",page=1){
  if(!state.user){notice("请先从 Telegram 机器人打开小程序。");return;}
  const seq=++state.seq;
  Object.assign(state,{query,category,page});
  $("home-content").hidden=true;$("search-output").hidden=false;$("result-title").textContent=category||"搜索结果";
  $("result-info").textContent="正在查找…";empty($("results"),"加载中");$("pagination").hidden=true;
  try{
    const data=await api("/api/search",{q:query,category,page});
    if(seq!==state.seq)return;
    state.hasMore=data.has_more;$("result-info").textContent=(query?"「"+query+"」 · ":"")+data.total+" 条结果"+(data.notice?" · "+data.notice:"");
    renderItems($("results"),data.items,"未找到相关 Telegram 资源，试试其他关键词。");
    $("pagination").hidden=!(page>1||data.has_more);$("previous").disabled=page<=1;$("next").disabled=!data.has_more;$("page-number").textContent="第 "+page+" 页";
  }catch(e){if(seq!==state.seq)return;$("result-info").textContent="";empty($("results"),e.message);}
}
$("search-form").addEventListener("submit",event=>{event.preventDefault();const q=$("query").value.trim();runSearch(q);});
$("clear-search").addEventListener("click",()=>{state.seq++;$("query").value="";$("search-output").hidden=true;$("home-content").hidden=false;});
$("previous").addEventListener("click",()=>runSearch(state.query,state.category,state.page-1));
$("next").addEventListener("click",()=>runSearch(state.query,state.category,state.page+1));
document.querySelectorAll("[data-tab]").forEach(b=>b.addEventListener("click",()=>showTab(b.dataset.tab)));
document.querySelectorAll("[data-open]").forEach(b=>b.addEventListener("click",()=>openLink(b.dataset.open)));
async function init(){
  try{
    const d=await api("/api/catalog");state.user=d.user;state.demo=d.demo;state.items=d.items;
    $("auth-label").textContent=d.demo?"本地预览":"已验证";$("profile-name").textContent=d.user.name||"Telegram 用户";
    $("profile-username").textContent=d.user.username?"@"+d.user.username:d.demo?"演示数据，非生产目录":"Telegram 身份已验证";
    $("profile-avatar").textContent=(d.user.name||"搜").slice(0,1);
    readSaved();$("catalog-count").textContent=d.total+" 条已收录";
    categoryCards($("categories"),d.categories);categoryCards($("category-preview"),d.categories.slice(0,6));
    renderItems($("featured"),d.items,"目录暂无已上架资源");
    for(const c of d.categories.slice(0,4)){const b=document.createElement("button");b.textContent=c.name;b.addEventListener("click",()=>{$("query").value=c.name;runSearch(c.name);});$("quick-search").append(b);}
    if(d.demo)notice("本地预览模式：仅使用示例目录，不连接生产数据库。");
  }catch(e){$("auth-label").textContent="未连接";notice(e.message);empty($("featured"),"无法载入目录");empty($("category-preview"),"目录不可用");empty($("categories"),"目录不可用");$("search-form").querySelector("button").disabled=true;}
}
init();
