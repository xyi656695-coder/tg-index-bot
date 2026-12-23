"use strict";
const $ = id => document.getElementById(id);
const tg = window.Telegram?.WebApp;
tg?.ready(); tg?.expand();
const state = {user:null, demo:false, page:1, query:"", category:"", scope:"auto", kind:"all", language:"all", externalEnabled:false, canReview:false, resourceWrites:false, directApproval:false, hasMore:false, seq:0, saved:new Map(), history:[], items:[], categories:[]};
const categoryIcon = name => ({官方频道:"官", 交流群:"群", 新闻资讯:"闻", 科技工具:"科", 实用工具:"工", 学习教育:"学", 游戏娱乐:"游", 海外生活:"海", 影视音乐:"影", 资源专区:"集"}[name] || name.slice(0,1) || "搜");
const canonical = url => /^https:\/\/t\.me\/[a-zA-Z][a-zA-Z0-9_]{3,31}$/.test(url);
function notice(message){$("alert").hidden=!message;$("alert").textContent=message||"";}
function empty(container, message){container.replaceChildren();const el=document.createElement("div");el.className="empty";el.textContent=message;container.append(el);}
async function api(path, params={}, signal) {
  const controller=new AbortController();
  let timedOut=false;
  const abort=()=>controller.abort();
  if(signal?.aborted) abort(); else signal?.addEventListener("abort",abort,{once:true});
  const timer=setTimeout(()=>{timedOut=true;controller.abort();},25000);
  try{
    const response=await fetch(path+"?"+new URLSearchParams(params), {headers:{"X-Telegram-Init-Data":tg?.initData||""},cache:"no-store",signal:controller.signal});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||"连接失败，请稍后重试");
    return data;
  }catch(e){
    if(timedOut)throw new Error("请求超时，请稍后重试。");
    if(e instanceof TypeError || e instanceof SyntaxError)throw new Error("连接暂时不可用，请稍后重试。");
    throw e;
  }finally{clearTimeout(timer);signal?.removeEventListener("abort",abort);}
}
async function postApi(path,data){
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),25000);
  try{
    const response=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Telegram-Init-Data":tg?.initData||""},body:JSON.stringify(data),signal:controller.signal,cache:"no-store"});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error||"操作未完成，请刷新记录核实。");
    return result;
  }catch(e){
    if(e.name==="AbortError"||e instanceof TypeError||e instanceof SyntaxError)throw new Error("未收到确认结果，请先刷新记录核实，不要立即重复提交。");
    throw e;
  }finally{clearTimeout(timer);}
}
function confirmAction(message){
  return new Promise(resolve=>{
    try{if(tg?.initData&&tg.showConfirm){tg.showConfirm(message,resolve);return;}}catch{}
    resolve(window.confirm(message));
  });
}
function notificationLabel(result){
  return result.notification==="sent"?" · 已发送结果通知":result.notification==="unavailable"?" · 通知未确认送达":result.notification==="disabled"?" · 通知未启用":"";
}
function openLink(link){if(!canonical(link))return;if(tg?.initData && tg.openTelegramLink){tg.openTelegramLink(link);}else{window.open(link,"_blank","noopener,noreferrer");}}
function savedKey(){return "sousou-miniapp-favorites:"+String(state.user?.id??"guest");}
function readSaved(){try{state.saved=new Map(JSON.parse(localStorage.getItem(savedKey())||"[]").filter(([k,v])=>v && k===v.link && canonical(k)).slice(0,150));}catch{state.saved=new Map();}}
function save(){try{localStorage.setItem(savedKey(),JSON.stringify([...state.saved]));}catch{notice("设备存储不可用，本次收藏仅在当前会话保留。");}}
function historyKey(){return "sousou-miniapp-history:"+String(state.user?.id??"guest");}
function historyAllowed(q){
  return typeof q==="string"&&q.length>0&&q.length<=80&&!/@|https?:|t\.me\/|telegram\.me\//i.test(q);
}
function readHistory(){
  try{const value=JSON.parse(localStorage.getItem(historyKey())||"[]");state.history=Array.isArray(value)?value.filter(historyAllowed).slice(0,10):[];}
  catch{state.history=[];}
}
function rememberSearch(q){
  if(!historyAllowed(q)||state.demo)return;
  const normalized=q.normalize("NFKC").toLowerCase();
  state.history=[q,...state.history.filter(x=>x.normalize("NFKC").toLowerCase()!==normalized)].slice(0,10);
  try{localStorage.setItem(historyKey(),JSON.stringify(state.history));}catch{}
  renderHistory();
}
function renderHistory(){
  $("history-list").replaceChildren();$("recent-searches").hidden=!state.history.length;
  for(const term of state.history){
    const b=document.createElement("button");b.className="history-chip";b.textContent=term;
    b.addEventListener("click",()=>runSearch(term));$("history-list").append(b);
  }
}
let suggestionTimer,suggestionController,suggestionSeq=0;
function cancelSuggestions(){
  clearTimeout(suggestionTimer);suggestionController?.abort();suggestionSeq++;
  $("suggestions").hidden=true;
}
function appendCatalogSuggestion(out,item){
  if(!/^[a-zA-Z][a-zA-Z0-9_]{3,31}$/.test(item.id))return;
  const button=document.createElement("button"),name=document.createElement("strong"),meta=document.createElement("small");
  button.className="suggestion";name.textContent=item.name;
  meta.textContent=(item.match==="spelling"?"可能的拼写匹配":"已收录")+" · "+item.category+" · @"+item.id;
  button.append(name,meta);
  button.addEventListener("click",()=>{$("query").blur();runSearch("@"+item.id,"",1,"catalog");});
  out.append(button);
}
function renderSuggestions(){
  cancelSuggestions();
  const query=$("query").value.trim(),out=$("suggestions");
  out.replaceChildren();
  if(!state.user||!historyAllowed(query)||query.length<2||$("search-view").hidden)return;
  const norm=x=>x.normalize("NFKC").toLowerCase(),needle=norm(query);
  const picked=state.history.filter(x=>norm(x)!==needle&&norm(x).includes(needle)).slice(0,3);
  for(const name of picked){
    const b=document.createElement("button");b.className="suggestion";b.textContent=name;
    b.addEventListener("click",()=>{$("query").blur();runSearch(name);});out.append(b);
  }
  out.hidden=!picked.length;
  const seq=suggestionSeq;
  suggestionTimer=setTimeout(async()=>{
    suggestionController=new AbortController();
    try{
      const data=await api("/api/suggestions",{q:query},suggestionController.signal);
      if(seq!==suggestionSeq||$("query").value.trim()!==query||$("search-view").hidden)return;
      for(const item of data.items)appendCatalogSuggestion(out,item);
      out.hidden=!out.childElementCount;
    }catch{} // Suggestions never interrupt ordinary searches.
  },500);
}
function renderResultSuggestions(items){
  const out=$("result-suggestions");out.replaceChildren();out.hidden=true;
  if(!items?.length)return;
  const label=document.createElement("p");label.className="hint suggest-title";label.textContent="你可能在找（已收录）";out.append(label);
  for(const item of items)appendCatalogSuggestion(out,item);
  out.hidden=out.childElementCount<=1;
}
let composingQuery=false;
$("query").addEventListener("compositionstart",()=>{composingQuery=true;cancelSuggestions();});
$("query").addEventListener("compositionend",()=>{composingQuery=false;renderSuggestions();});
$("query").addEventListener("input",()=>{if(!composingQuery)renderSuggestions();});
$("query").addEventListener("keydown",event=>{
  if(event.key==="Enter"&&(event.isComposing||composingQuery||event.keyCode===229))event.preventDefault();
});
/* Visual viewport shrinks on mobile keyboards; avoid covering suggestions/forms. */
let fullViewport=window.visualViewport?.height||window.innerHeight;
function updateKeyboard(){
  const height=window.visualViewport?.height||window.innerHeight;
  const editing=document.activeElement?.matches("input,textarea,select");
  if(!editing)fullViewport=height;
  document.body.classList.toggle("keyboard-open",!!editing&&fullViewport-height>120);
}
document.addEventListener("focusin",updateKeyboard);
document.addEventListener("focusout",()=>setTimeout(updateKeyboard,100));
window.visualViewport?.addEventListener("resize",updateKeyboard);
window.addEventListener("resize",updateKeyboard);
$("query").addEventListener("focus",renderSuggestions);
$("clear-history").addEventListener("click",()=>{
  state.history=[];try{localStorage.removeItem(historyKey());}catch{}renderHistory();renderSuggestions();
});
function itemLabel(item){
  if(item.source!=="external")return item.category+" · 已收录"+(item.chat_type?" · "+(item.chat_type==="channel"?"频道":"群组"):"");
  if(item.lookup==="telegram")return "Telegram 精确查询 · "+(item.chat_type==="channel"?"频道":"超级群组")+" · 未审核";
  return "外部搜索 · 未经审核"+(item.chat_type?" · "+(item.chat_type==="channel"?"频道":"群组"):"");
}
let detailItem=null, detailBack="search";
function showDetails(item){
  detailBack=$("saved-view").hidden?"search":"saved";
  detailItem=item;
  $("detail-name").textContent=item.name;
  $("detail-meta").textContent=itemLabel(item)+" · @"+item.id;
  $("detail-description").textContent=item.description||"暂无介绍";
  $("detail-link").textContent=item.link;
  $("detail-feedback").textContent="";
  $("detail-warning").hidden=item.source!=="external";
  $("detail-submit").hidden=!(item.source==="external"&&state.resourceWrites);
  $("report-form").hidden=!(state.resourceWrites&&item.source==="catalog"&&item.reportable);$("report-form").reset();$("report-result").textContent="";
  showTab("detail");
}
$("detail-back").addEventListener("click",()=>showTab(detailBack));
$("detail-open").addEventListener("click",()=>{if(detailItem)openResource(detailItem);});
$("detail-submit").addEventListener("click",async()=>{
  const item=detailItem;
  if(!item||item.source!=="external"||!state.resourceWrites||!canonical(item.link)||$("submission-send").disabled)return;
  if(["submission-name","submission-link","submission-description"].some(id=>$(id).value.trim())&&
     !await confirmAction("替换尚未提交的资源草稿？"))return;
  if(detailItem!==item||$("detail-view").hidden)return;
  $("submission-name").value=item.name.slice(0,80);
  $("submission-link").value=item.link;
  $("submission-description").value=(item.description||"").slice(0,500);
  $("submission-result").textContent="";
  $("submission-prefill").hidden=false;submissionNeedsCategory=true;
  showTab("submit");
});
$("detail-copy").addEventListener("click",async()=>{
  if(!detailItem)return;
  try{await navigator.clipboard.writeText(detailItem.link);$("detail-feedback").textContent="链接已复制。";}
  catch{$("detail-feedback").textContent=detailItem.link;}
});
$("detail-report").addEventListener("click",async()=>{
  if(!detailItem)return;
  const feedback="资源反馈："+detailItem.link+"\n问题说明：";
  try{await navigator.clipboard.writeText(feedback);$("detail-feedback").textContent="反馈模板已复制，请到反馈群粘贴并补充情况。";}
  catch{$("detail-feedback").textContent="请复制链接，到反馈群说明问题："+detailItem.link;}
});
$("report-form").addEventListener("submit",async event=>{
  event.preventDefault();
  if(!detailItem||!state.resourceWrites||!detailItem.reportable)return;
  const item=detailItem,button=$("report-send");
  if(button.disabled)return;button.disabled=true;
  try{
    const result=await postApi("/api/resources/report",{id:item.id,reason:$("report-reason").value,details:$("report-details").value.trim()});
    if(detailItem===item){$("report-result").textContent=result.duplicate?"已有待处理举报 #"+result.id:"举报 #"+result.id+" 已提交，等待处理。";$("report-form").reset();}
  }catch(e){if(detailItem===item)$("report-result").textContent=e.message;}
  finally{button.disabled=false;}
});
function openResource(item){
  if(!canonical(item.link))return;
  if(state.user&&!state.demo&&item.source==="catalog"){
    // A tap is not a confirmed visit; the app counts only submitted catalog taps.
    fetch("/api/click",{method:"POST",headers:{"Content-Type":"application/json","X-Telegram-Init-Data":tg?.initData||""},body:JSON.stringify({id:item.id}),keepalive:true}).catch(()=>{});
  }
  openLink(item.link);
}
function setFavorite(btn,item){const active=state.saved.has(item.link);btn.textContent=active?"♥":"♡";btn.setAttribute("aria-pressed",String(active));btn.setAttribute("aria-label",active?"取消收藏":"收藏");}
function renderItems(container, items, message="暂无匹配资源"){
  container.replaceChildren();
  if(!items.length){empty(container,message);return;}
  for(const item of items){if(!canonical(item.link))continue;
    const node=$("item-template").content.cloneNode(true), icon=node.querySelector(".resource-icon"),
      meta=node.querySelector(".resource-meta"), title=node.querySelector("h3"), desc=node.querySelector("p"),
      open=node.querySelector(".open-link"), fav=node.querySelector(".favorite");
    icon.textContent=categoryIcon(item.category);meta.textContent=itemLabel(item)+" · @"+item.link.split("/").pop();
    title.textContent=item.name;desc.textContent=item.description||"暂无介绍";open.addEventListener("click",()=>openResource(item));node.querySelector(".detail-link").addEventListener("click",()=>showDetails(item));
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
  if(!state.user){empty($("hot-list"),"请先从 Telegram 打开小程序。");empty($("rank-list"),"请先从 Telegram 打开小程序。");empty($("mini-rank-list"),"请先从 Telegram 打开小程序。");return;}
  const seq=++trendSeq;
  empty($("hot-list"),"正在加载热搜…");empty($("rank-list"),"正在加载榜单…");empty($("mini-rank-list"),"正在加载榜单…");
  try{
    const data=await api("/api/trends");
    if(seq!==trendSeq)return;
    const hot=$("hot-list"), rank=$("rank-list"), mini=$("mini-rank-list");
    hot.replaceChildren();rank.replaceChildren();mini.replaceChildren();
    if(!data.hot.length)empty(hot,data.hot_notice||"暂无达到展示门槛的热搜，请稍后查看。");
    for(const item of data.hot){
      const row=document.createElement("button"), text=document.createElement("span"), count=document.createElement("span");
      row.className="trend-row";text.textContent=item.term;count.className="trend-count";count.textContent=item.count+" 次搜索";
      row.append(text,count);row.addEventListener("click",()=>{showTab("search");$("query").value=item.term;runSearch(item.term);});hot.append(row);
    }
    function renderRank(container,items,note,isMini){
      if(!items.length)empty(container,note||"暂无符合条件的近7日点击记录。");
      for(const [index,item] of items.entries()){
        if(!canonical(item.link))continue;
        const row=document.createElement("button"),position=document.createElement("span"),detail=document.createElement("span"),title=document.createElement("strong"),category=document.createElement("small"),count=document.createElement("span");
        row.className="trend-row ranked";position.className="rank-position";position.textContent=String(index+1);
        detail.className="rank-detail";title.textContent=item.name;category.textContent=item.category;detail.append(title,category);
        count.className="trend-count";count.textContent=item.clicks+" 次点击 ↗";
        row.append(position,detail,count);row.addEventListener("click",()=>openResource(item));container.append(row);
      }
    }
    renderRank(rank,data.ranking,data.ranking_notice,false);
    renderRank(mini,data.mini_ranking||[],data.mini_notice,true);
  }catch(e){if(seq!==trendSeq)return;empty($("hot-list"),e.message);empty($("rank-list"),e.message);empty($("mini-rank-list"),e.message);}
}
$("refresh-trends").addEventListener("click",renderTrends);
let commerceSeq=0, ordersSeq=0, orderPage=1, botLink="", commercePlans=[], selectedPlan=null, detailOrder=null, orderDetailSeq=0, adminOrderSeq=0, adminOrderPage=1;
const orderStatus={awaiting_payment:"待付款",pending_review:"待审核",approved:"已批准",rejected:"已拒绝",expired:"已到期",cancelled:"已取消"};
const adStatus={scheduled:"待发布",published:"已发布",expired:"已到期",removed:"已下架",failed:"发布失败"};
function dateLabel(date){if(!date)return "—";const value=new Date(date);return Number.isNaN(value.getTime())?"—":value.toLocaleString("zh-CN",{year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"});}
function connectBot(link){
  botLink=canonical(link)?link:"";
  for(const id of ["open-advertise","open-orders","open-submit","open-review","open-reports","draft-open-bot","order-detail-open-bot","admin-orders-open-bot"])$(id).hidden=!botLink;
}
function renderPlan(plan){
  const article=document.createElement("article");article.className="commerce-card";
  const title=document.createElement("h3");title.textContent=plan.name;
  const price=document.createElement("strong");price.className="plan-price";price.textContent=plan.amount_usdt+" USDT";
  const duration=document.createElement("span");duration.className="hint";duration.textContent=plan.duration_days>0?"有效期 "+plan.duration_days+" 天":"有效期以套餐说明为准";
  const desc=document.createElement("p");desc.className="hint plan-description";desc.textContent=plan.description||"详细规则请在机器人内查看。";
  const picker=document.createElement("div");picker.className="plan-picker";
  const choose=document.createElement("button");choose.className="secondary";choose.dataset.planCode=plan.code;
  choose.textContent=selectedPlan?.code===plan.code?"已选择":"选择套餐 →";choose.setAttribute("aria-pressed",String(selectedPlan?.code===plan.code));
  choose.addEventListener("click",()=>selectPlan(plan.code,true));picker.append(choose);
  article.append(title,price,duration,desc,picker);return article;
}
function selectPlan(code,scroll=false){
  selectedPlan=commercePlans.find(plan=>plan.code===code)||null;
  $("promotion-draft").hidden=!selectedPlan;
  for(const btn of $("plans").querySelectorAll("[data-plan-code]")){
    const on=btn.dataset.planCode===selectedPlan?.code;
    btn.textContent=on?"已选择":"选择套餐 →";btn.setAttribute("aria-pressed",String(on));
  }
  if(!selectedPlan)return;
  $("draft-plan-name").textContent=selectedPlan.name;
  $("draft-plan-price").textContent=selectedPlan.amount_usdt+" USDT";
  $("draft-feedback").textContent="套餐与价格以机器人最终确认订单为准。";
  if(scroll)$("promotion-draft").scrollIntoView({behavior:"smooth",block:"start"});
}
async function copyDraftField(id,isLink=false){
  const input=$(id);let value=input.value.trim();
  if(!value){$("draft-feedback").textContent="请先填写该项资料。";input.focus();return;}
  if(isLink){
    const username=value.match(/^@([A-Za-z][A-Za-z0-9_]{3,31})$/);
    if(username)value="https://t.me/"+username[1].toLowerCase();
    if(!canonical(value)){$("draft-feedback").textContent="请填写公开 Telegram 用户名或 https://t.me/用户名。";input.focus();return;}
    input.value=value;
  }
  try{if(!navigator.clipboard?.writeText)throw Error();await navigator.clipboard.writeText(value);$("draft-feedback").textContent="资料已复制，请按机器人当前步骤粘贴。";}
  catch{$("draft-feedback").textContent="复制不可用，请长按输入框手动选择复制。";input.focus();input.select();}
}
$("draft-copy-name").addEventListener("click",()=>copyDraftField("draft-name"));
$("draft-copy-link").addEventListener("click",()=>copyDraftField("draft-link",true));
$("draft-copy-description").addEventListener("click",()=>copyDraftField("draft-description"));
$("draft-copy-command").addEventListener("click",()=>copyCommand("/advertise","draft-feedback"));
$("draft-open-bot").addEventListener("click",()=>openLink(botLink));
$("draft-clear").addEventListener("click",()=>{for(const id of ["draft-name","draft-link","draft-description"])$(id).value="";$("draft-feedback").textContent="本次草稿资料已清空。";});
async function renderCommerce(){
  if(!state.user){empty($("plans"),"请从 Telegram 机器人打开小程序。");return;}
  const seq=++commerceSeq,previousPlan=selectedPlan?.code;commercePlans=[];selectedPlan=null;$("promotion-draft").hidden=true;empty($("plans"),"正在读取套餐…");$("merchant-name").textContent="正在读取…";$("merchant-status").textContent="";
  try{
    const data=await api("/api/commerce");
    if(seq!==commerceSeq)return;
    connectBot(data.bot_link);
    $("merchant-name").textContent=data.demo?"演示预览":data.merchant?data.merchant.display_name||"已登记商家":"尚未登记商家";
    $("merchant-status").textContent=data.demo?"预览不读取真实商家或价格。":data.merchant?"已登记 · 如需修改资料，请通过机器人":"请通过机器人提交商家资料及推广申请。";
    $("plans").replaceChildren();
    if(!data.plans.length)empty($("plans"),data.demo?"正式模式将展示真实套餐与价格。":"暂无启用的套餐。");
    commercePlans=data.plans;
    for(const plan of commercePlans)$("plans").append(renderPlan(plan));
    if(data.merchant?.display_name&&!$("draft-name").value)$("draft-name").value=data.merchant.display_name.slice(0,100);
    if(previousPlan)selectPlan(previousPlan);
  }catch(e){if(seq!==commerceSeq)return;$("merchant-name").textContent="暂时无法读取";empty($("plans"),e.message);}
}
function orderCard(item,admin=false,details=true){
  const article=document.createElement("article");article.className="commerce-card";
  const head=document.createElement("div");head.className="order-head";
  const id=document.createElement("span");id.className="hint";id.textContent="订单 #"+item.id;
  const status=document.createElement("span");status.className="order-status";status.textContent=orderStatus[item.status]||"其他状态";
  head.append(id,status);
  const name=document.createElement("h3");name.textContent=item.merchant_name;
  const plan=document.createElement("p");plan.className="hint";plan.textContent=item.plan_name;
  const price=document.createElement("strong");price.className="plan-price";price.textContent=item.amount_usdt+" USDT";
  const created=document.createElement("p");created.className="hint";created.textContent="创建于 "+dateLabel(item.created_at);
  article.append(head,name,plan,price,created);
  if(item.ad_status){const ad=document.createElement("p");ad.className="hint";ad.textContent="广告状态："+(adStatus[item.ad_status]||"其他状态");article.append(ad);}
  if(item.starts_at||item.expires_at){const period=document.createElement("p");period.className="hint";period.textContent="有效期："+dateLabel(item.starts_at)+" 至 "+dateLabel(item.expires_at);article.append(period);}
  if(!admin&&details){const button=document.createElement("button");button.className="text-button";button.textContent="订单详情 →";button.addEventListener("click",()=>openOrderDetail(item.id));article.append(button);}
  return article;
}
async function renderOrders(page=1){
  if(!state.user){empty($("orders"),"请从 Telegram 机器人打开小程序。");return;}
  const seq=++ordersSeq;orderPage=page;empty($("orders"),"正在读取本人订单…");$("orders-pages").hidden=true;
  try{
    // Read commerce independently only when link hasn't loaded: a failure must not hide orders.
    if(!botLink)api("/api/commerce").then(d=>connectBot(d.bot_link)).catch(()=>{});
    const data=await api("/api/orders",{page,status:$("order-filter").value});
    if(seq!==ordersSeq)return;
    $("orders").replaceChildren();
    if(!data.items.length)empty($("orders"),data.demo?"演示模式不显示真实订单。":$("order-filter").value==="all"?"暂无真实推广订单。":"该状态暂无订单。");
    for(const item of data.items)$("orders").append(orderCard(item));
    $("orders-pages").hidden=page===1&&!data.has_more;$("orders-previous").disabled=page<=1;$("orders-next").disabled=!data.has_more;$("orders-page").textContent="第 "+page+" 页";
  }catch(e){if(seq!==ordersSeq)return;empty($("orders"),e.message);}
}
function detailLine(label,value){
  const row=document.createElement("div"),hint=document.createElement("span"),text=document.createElement("div");
  row.className="order-details-line";hint.className="hint";hint.textContent=label;text.textContent=value||"—";row.append(hint,text);return row;
}
async function openOrderDetail(id){
  if(!/^[0-9]{1,19}$/.test(id))return;
  const seq=++orderDetailSeq;detailOrder=null;$("order-detail-actions").hidden=true;$("order-detail-feedback").textContent="";
  empty($("order-detail-content"),"正在读取本人订单…");showTab("order-detail");
  try{
    const data=await api("/api/order",{order_id:id});if(seq!==orderDetailSeq)return;
    detailOrder=data.item;const card=orderCard(detailOrder,false,false);card.classList.add("order-detail-card");
    card.append(detailLine("推广链接",detailOrder.resource_link),detailLine("推广介绍",detailOrder.description),
      detailLine("付款凭证",detailOrder.proof_present?"已有上传记录（不代表付款确认）":"尚无上传记录"),
      detailLine("交易参考",detailOrder.reference_present?"已有填写记录（不代表到账）":"尚无填写记录"));
    $("order-detail-content").replaceChildren(card);$("order-detail-actions").hidden=false;
    $("order-renew-command").hidden=detailOrder.status!=="expired";
    $("order-detail-command").textContent="复制 /order "+detailOrder.id;
  }catch(e){if(seq===orderDetailSeq)empty($("order-detail-content"),e.message);}
}
$("order-detail-back").addEventListener("click",()=>{++orderDetailSeq;detailOrder=null;showTab("orders");});
$("order-detail-command").addEventListener("click",()=>{if(detailOrder)copyCommand("/order "+detailOrder.id,"order-detail-feedback");});
$("order-renew-command").addEventListener("click",()=>{if(detailOrder?.status==="expired")copyCommand("/renew "+detailOrder.id,"order-detail-feedback");});
$("order-detail-open-bot").addEventListener("click",()=>openLink(botLink));
$("order-filter").addEventListener("change",()=>renderOrders(1));
$("orders-refresh").addEventListener("click",()=>renderOrders(orderPage));
function renderAdminCounts(data){
  const out=$("admin-order-counts");out.replaceChildren();
  const entries=[["all","全部订单",data.total],...Object.entries(orderStatus).map(([status,label])=>[status,label,data.counts[status]||0])];
  if(data.counts.other)entries.push(["other","其他状态",data.counts.other]);
  for(const [status,label,count] of entries){
    const btn=document.createElement("button"),number=document.createElement("strong"),caption=document.createElement("span");
    number.textContent=String(count);caption.textContent=label;btn.append(number,caption);
    btn.setAttribute("aria-pressed",String($("admin-order-filter").value===status));
    if(status==="other"){btn.disabled=true;}else btn.addEventListener("click",()=>{$("admin-order-filter").value=status;renderAdminOrders(1);});
    out.append(btn);
  }
}
async function renderAdminOrders(page=1){
  if(!state.canReview)return;
  const seq=++adminOrderSeq;adminOrderPage=page;
  $("admin-order-counts").replaceChildren();empty($("admin-orders-list"),"正在读取订单总览…");$("admin-orders-pages").hidden=true;
  try{
    const data=await api("/api/admin/orders",{page,status:$("admin-order-filter").value});if(seq!==adminOrderSeq)return;
    renderAdminCounts(data);$("admin-orders-list").replaceChildren();
    if(!data.items.length)empty($("admin-orders-list"),"暂无符合条件的真实订单。");
    for(const item of data.items)$("admin-orders-list").append(orderCard(item,true,false));
    $("admin-orders-pages").hidden=page===1&&!data.has_more;$("admin-orders-previous").disabled=page<=1;$("admin-orders-next").disabled=!data.has_more;$("admin-orders-page").textContent="第 "+page+" 页";
  }catch(e){if(seq===adminOrderSeq)empty($("admin-orders-list"),e.message);}
}
$("admin-order-filter").addEventListener("change",()=>renderAdminOrders(1));
$("admin-orders-refresh").addEventListener("click",()=>renderAdminOrders(adminOrderPage));
$("admin-orders-previous").addEventListener("click",()=>renderAdminOrders(Math.max(1,adminOrderPage-1)));
$("admin-orders-next").addEventListener("click",()=>renderAdminOrders(adminOrderPage+1));
$("admin-copy-orders").addEventListener("click",()=>copyCommand("/orders","admin-orders-feedback"));
$("admin-copy-allorders").addEventListener("click",()=>copyCommand("/allorders","admin-orders-feedback"));
$("admin-orders-open-bot").addEventListener("click",()=>openLink(botLink));
let opsDays=7,opsSeq=0;
function opsNumber(value){return typeof value==="number"&&Number.isFinite(value)?value.toLocaleString("zh-CN"):"—";}
function opsTile(label,value,sub=""){
  const tile=document.createElement("div"),title=document.createElement("span"),number=document.createElement("strong");
  tile.className="ops-tile";title.className="hint";title.textContent=label;number.textContent=opsNumber(value);tile.append(title,number);
  if(sub){const note=document.createElement("span");note.className="hint";note.textContent=sub;tile.append(note);}
  return tile;
}
function opsGrid(parent,tiles){
  const grid=document.createElement("div");grid.className="ops-grid";grid.append(...tiles);parent.append(grid);
}
function opsNote(parent,message){const el=document.createElement("p");el.className="hint ops-note";el.textContent=message;parent.append(el);}
function opsHeading(parent,label){const el=document.createElement("h2");el.textContent=label;parent.append(el);}
function opsStatusRows(parent,title,counts,labels){
  const section=document.createElement("div");section.className="ops-status-section";opsHeading(section,title);
  const result=document.createElement("div");result.className="ops-status-list";
  for(const [key,label] of Object.entries(labels)){
    const row=document.createElement("div"),name=document.createElement("span"),value=document.createElement("strong");
    row.className="ops-status-row";name.textContent=label;value.textContent=opsNumber(counts[key]??0);row.append(name,value);result.append(row);
  }
  if(counts.other){const row=document.createElement("div");row.className="ops-status-row";row.textContent="其他状态："+opsNumber(counts.other);result.append(row);}
  section.append(result);parent.append(section);
}
function opsTable(parent,headers,rows){
  const wrap=document.createElement("div");wrap.className="ops-table-wrap";const table=document.createElement("table");table.className="ops-table";
  const head=document.createElement("thead"),tr=document.createElement("tr");for(const name of headers){const th=document.createElement("th");th.scope="col";th.textContent=name;tr.append(th);}head.append(tr);
  const body=document.createElement("tbody");for(const row of rows){const line=document.createElement("tr");for(const value of row){const cell=document.createElement("td");cell.textContent=typeof value==="number"?opsNumber(value):value;line.append(cell);}body.append(line);}
  table.append(head,body);wrap.append(table);parent.append(wrap);
}
function opsRenderSummary(data){
  const out=$("ops-summary");out.replaceChildren();opsHeading(out,"平台总览");
  const db=data.database,visible=data.visible;
  opsGrid(out,[opsTile("当前可见资源",visible?.total),opsTile("有资源分类",visible?.categories?.length),
    opsTile("Bot 已记录账号",db?.bot_accounts?.total),opsTile("Bot 近7日有记录",db?.bot_accounts?.seen_7d),
    opsTile("待审核资源",db?.resources?.counts.pending),opsTile("待处理举报",db?db.reports.counts.pending+db.reports.counts.in_review:null),
    opsTile("真实推广订单",db?.orders?.total),opsTile("启用套餐",db?.active_plans)]);
  if(!visible)opsNote(out,"实时可见目录暂不可用。");
  if(visible?.categories.length){
    opsHeading(out,"已收录分类");opsTable(out,["分类","可见资源"],visible.categories.map(x=>[x.name,x.count]));
  }
  opsNote(out,"Bot账号为历史已记录账号，近7日为 last_seen_at 有记录的账号，不代表全部用户或实际访问。");
  if(!db){opsNote(out,"PostgreSQL 汇总暂不可用，缺失数据以 — 显示。");return;}
  opsStatusRows(out,"数据库资源状态（含旧目录）",db.resources.counts,{approved:"已批准",pending:"待审核",rejected:"已拒绝",disabled:"已下架"});
  opsStatusRows(out,"举报状态",db.reports.counts,{pending:"待处理",in_review:"处理中",resolved:"已处理",dismissed:"已驳回"});
  opsStatusRows(out,"真实订单状态",db.orders.counts,orderStatus);
  opsStatusRows(out,"广告记录状态",db.ads.counts,adStatus);
  opsNote(out,"订单和广告排除测试订单；状态及数量不等于到账金额、收入或实时广告曝光。");
}
const opsStateLabels={disabled:"统计未开启。",not_started:"暂无记录，等待首次有效访问。",unavailable:"统计暂时不可用。"};
function opsRenderTraffic(data){
  const out=$("ops-traffic");out.replaceChildren();const m=data.miniapp;
  if(m.state!=="ok"){empty(out,opsStateLabels[m.state]||"暂无统计数据。");return;}
  const t=m.totals,today=m.days[m.days.length-1];
  opsGrid(out,[opsTile("今日打开账号",today?.accounts,"UTC 日内去重"),opsTile("打开请求",t.catalog_loads),
    opsTile("搜索请求",t.search_requests),opsTile("0条结果请求",t.zero_results),
    opsTile("Tavily 请求尝试",t.provider_requests),opsTile("Tavily 请求异常",t.provider_errors),
    opsTile("外部缓存命中",t.cache_hits),opsTile("账号-日次数",t.account_days,"跨日可能重复")]);
  opsNote(out,"自 "+m.started_on+" 起记录（UTC）。搜索只计有关键词的第一页返回，切换筛选可能产生新请求；0条结果也包括服务异常或筛选后的空结果。缓存命中含并发复用，不等于实际节省的付费额度。");
  opsHeading(out,"每日记录");opsTable(out,["UTC 日期","打开账号","搜索","0结果"],[...m.days].reverse().map(r=>[r.day.slice(5),r.accounts,r.search_requests,r.zero_results]));
  opsNote(out,"开启前日期不计入，无记录的日期显示0；0并不证明当日服务一直在线。");
}
function opsRenderClicks(data){
  const out=$("ops-clicks");out.replaceChildren();const bot=data.database?.bot_clicks,mini=data.mini_clicks;
  opsGrid(out,[opsTile("Bot 目录点击记录",bot?.total,"数据库日期"),opsTile("Mini App 目录点击",mini.total,"UTC 日期")]);
  if(mini.state!=="ok")opsNote(out,"Mini App："+(opsStateLabels[mini.state]||"暂无数据。"));
  if(bot){opsHeading(out,"Bot 每日点击");opsTable(out,["日期","记录次数"],[...bot.days].reverse().map(r=>[r.day.slice(5),r.count]));}
  if(mini.state==="ok"){opsHeading(out,"Mini App 每日点击");opsTable(out,["UTC 日期","记录次数"],[...mini.days].reverse().map(r=>[r.day.slice(5),r.count]));}
  opsNote(out,"点击为历史记录次数，含已有与旧目录记录，不代表实际加入人数；两个来源可能重复，不相加为访客数。");
}
function opsRenderSettings(settings){
  const out=$("ops-settings");out.replaceChildren();
  const labels={admin_only:"管理员专用测试",external_search:"外部搜索",hot_search:"热搜",click_stats:"Mini App 点击统计",ops_stats:"运营访问统计",resource_write:"资源写入",direct_approval:"直接批准资源",workflow_notify:"审核通知"};
  for(const [key,label] of Object.entries(labels)){
    const row=document.createElement("div"),name=document.createElement("span"),value=document.createElement("strong");
    row.className="ops-setting";name.textContent=label;value.textContent=settings[key]?"已开启":"已关闭";value.className=settings[key]?"ops-on":"ops-off";row.append(name,value);out.append(row);
  }
}
async function renderOps(){
  if(!state.canReview)return;
  const seq=++opsSeq;
  for(const btn of document.querySelectorAll("[data-ops-days]"))btn.setAttribute("aria-pressed",String(Number(btn.dataset.opsDays)===opsDays));
  $("ops-access").textContent="正在读取运营数据…";
  for(const id of ["ops-summary","ops-traffic","ops-clicks"])empty($(id),"加载中…");
  $("ops-settings").replaceChildren();
  try{
    const d=await api("/api/admin/overview",{days:opsDays});if(seq!==opsSeq)return;
    $("ops-access").textContent=({admin:"管理员测试",beta:"白名单内测",public:"公开访问"})[d.settings.access_mode] ? ({admin:"管理员测试",beta:"白名单内测",public:"公开访问"})[d.settings.access_mode]+" · 非公开运营数据" : "仅超级管理员 · 非公开运营数据";
    opsRenderSummary(d);opsRenderTraffic(d);opsRenderClicks(d);opsRenderSettings(d.settings);
  }catch(e){if(seq!==opsSeq)return;$("ops-access").textContent=e.message;for(const id of ["ops-summary","ops-traffic","ops-clicks"])empty($(id),"统计暂时无法读取。");}
}
$("ops-refresh").addEventListener("click",renderOps);
for(const btn of document.querySelectorAll("[data-ops-days]"))btn.addEventListener("click",()=>{const days=Number(btn.dataset.opsDays);if(days!==opsDays){opsDays=days;renderOps();}});
const releaseModes={admin:"管理员专用",beta:"白名单内测",public:"公开访问"};
const readinessLabels={access:"访问权限",database:"数据库读取",resource_write:"资源写入权限",approval:"资源批准策略",statistics:"运营统计",legacy:"旧目录兼容",https:"HTTPS 与 Telegram 入口",acceptance:"正式上线验收"};
const readinessStatus={ok:"通过",warning:"需注意",unavailable:"未通过",manual:"待人工确认"};
let readinessSeq=0;
async function renderReadiness(){
  if(!state.canReview)return;
  const seq=++readinessSeq;
  $("readiness-access").textContent="正在检查…";
  const out=$("readiness-checks");empty(out,"正在读取服务状态…");
  $("readiness-refresh").disabled=true;
  try{
    const data=await api("/api/admin/readiness");if(seq!==readinessSeq)return;
    $("readiness-access").textContent="V"+data.version+" · "+(releaseModes[data.access_mode]||"未知")+" · "+(data.blocking?"存在未通过项":"未发现自动检查失败")+"，仍须人工验收";
    out.replaceChildren();
    for(const item of data.checks){
      const card=document.createElement("article"),header=document.createElement("div"),title=document.createElement("h3"),badge=document.createElement("strong"),description=document.createElement("p");
      card.className="commerce-card";
      header.className="ops-heading";title.textContent=readinessLabels[item.key]||"检查项";
      badge.className=item.status==="ok"?"ops-on":"ops-off";badge.textContent=readinessStatus[item.status]||"未知";
      description.className="hint";description.textContent=item.detail;
      header.append(title,badge);card.append(header,description);out.append(card);
    }
  }catch(e){if(seq===readinessSeq){$("readiness-access").textContent="检查失败";empty(out,e.message);}}
  finally{if(seq===readinessSeq)$("readiness-refresh").disabled=false;}
}
$("readiness-refresh").addEventListener("click",renderReadiness);
let inventorySeq=0,inventoryPage=1,inventoryQuery="",inventoryStatus="all";
async function renderInventory(page=1){
  if(!state.canReview)return;
  const seq=++inventorySeq;inventoryPage=page;
  $("inventory-pages").hidden=true;empty($("inventory-items"),"正在读取资源库…");
  try{
    const d=await api("/api/admin/inventory",{page,status:inventoryStatus,q:inventoryQuery});if(seq!==inventorySeq)return;
    const out=$("inventory-items");out.replaceChildren();
    if(!d.items.length)empty(out,"没有符合条件的资源记录。");
    for(const item of d.items){
      const card=document.createElement("article"),head=document.createElement("div"),id=document.createElement("span"),status=document.createElement("span"),name=document.createElement("h3"),link=document.createElement("p"),date=document.createElement("p");
      card.className="commerce-card";head.className="order-head";id.className="hint";id.textContent="资源 #"+item.id+" · "+item.category;
      status.className="order-status";status.textContent=({approved:"已批准",pending:"待审核",disabled:"已下架",rejected:"已拒绝"})[item.status]||"其他状态";
      head.append(id,status);name.textContent=item.name;link.className="hint";link.textContent=item.link||"非公开 Telegram 入口";
      date.className="hint";date.textContent=(item.category_active?"分类启用":"分类未启用")+" · 创建 "+dateLabel(item.created_at);
      card.append(head,name,link,date);
      if(item.status==="pending"){const button=document.createElement("button");button.className="secondary";button.textContent="进入资源审核 →";button.addEventListener("click",()=>showTab("review"));card.append(button);}
      out.append(card);
    }
    $("inventory-pages").hidden=page===1&&!d.has_more;
    $("inventory-previous").disabled=page<=1;$("inventory-next").disabled=!d.has_more;$("inventory-page").textContent="第 "+page+" 页";
  }catch(e){if(seq===inventorySeq)empty($("inventory-items"),e.message);}
}
$("inventory-form").addEventListener("submit",event=>{event.preventDefault();inventoryQuery=$("inventory-query").value.trim();inventoryStatus=$("inventory-status").value;renderInventory(1);});
$("inventory-refresh").addEventListener("click",()=>renderInventory(inventoryPage));
$("inventory-previous").addEventListener("click",()=>renderInventory(Math.max(1,inventoryPage-1)));
$("inventory-next").addEventListener("click",()=>renderInventory(inventoryPage+1));
let betaSeq=0;
async function renderBeta(){
  if(!state.canReview)return;
  const seq=++betaSeq,out=$("beta-metrics");$("beta-access").textContent="正在读取内测状态…";empty(out,"加载中…");
  try{
    const d=await api("/api/admin/beta");if(seq!==betaSeq)return;
    $("beta-access").textContent=releaseModes[d.access_mode]||"未知访问模式";
    out.replaceChildren();opsGrid(out,[opsTile("已授权内测账号",d.allowed_testers,"不含管理员，上限 "+d.max_testers),opsTile("近7日有打开记录",d.activity.opened_7d,"UTC 去重，仅当前名单")]);
    opsNote(out,d.access_mode==="admin"?"当前尚未开放白名单内测。请在 VPS 配置真实测试账号，重启 Mini App 后再验证。":"内测统计包含记录期内历史打开，不证明每个账号已完成验收。");
    if(d.activity.state!=="ok"&&d.activity.state!=="not_configured")opsNote(out,"内测访问统计尚未记录或不可用；缺失不等于 0。");
  }catch(e){if(seq===betaSeq){$("beta-access").textContent="读取失败";empty(out,e.message);}}
}
$("beta-refresh").addEventListener("click",renderBeta);
async function copyCommand(command,feedback){
  try{if(!navigator.clipboard?.writeText)throw Error();await navigator.clipboard.writeText(command);$(feedback).textContent="命令已复制，请粘贴到机器人私聊。";}
  catch{$(feedback).textContent="请手动复制命令："+command;}
}
$("refresh-commerce").addEventListener("click",renderCommerce);
$("copy-advertise").addEventListener("click",()=>copyCommand("/advertise","commerce-feedback"));
$("copy-orders").addEventListener("click",()=>copyCommand("/myorders","orders-feedback"));
$("open-advertise").addEventListener("click",()=>openLink(botLink));
$("open-orders").addEventListener("click",()=>openLink(botLink));
$("copy-submit").addEventListener("click",()=>copyCommand("/submitresource","submit-feedback"));
$("open-submit").addEventListener("click",()=>openLink(botLink));
$("orders-previous").addEventListener("click",()=>renderOrders(Math.max(1,orderPage-1)));
$("orders-next").addEventListener("click",()=>renderOrders(orderPage+1));
let submissionSeq=0,mineSeq=0,minePage=1,submissionNeedsCategory=false;
const resourceStatuses={pending:"待审核",approved:"已通过",rejected:"未通过",disabled:"已下架",in_review:"处理中",resolved:"已处理",dismissed:"已驳回"};
async function loadSubmissionOptions(){
  const seq=++submissionSeq;$("submission-form").hidden=true;
  $("submission-status").textContent="正在读取可用分类…";
  try{
    const d=await api("/api/resources/options");
    if(seq!==submissionSeq)return;
    state.resourceWrites=d.write_enabled===true;
    const previousCategory=$("submission-category").value;
    $("submission-category").replaceChildren();
    for(const name of d.categories){const option=document.createElement("option");option.value=name;option.textContent=name;$("submission-category").append(option);}
    if(d.categories.includes(previousCategory))$("submission-category").value=previousCategory;
    if(submissionNeedsCategory){
      const placeholder=document.createElement("option");
      placeholder.value="";placeholder.textContent="请选择资源分类";placeholder.disabled=true;
      $("submission-category").prepend(placeholder);$("submission-category").value="";submissionNeedsCategory=false;
    }
    $("submission-form").hidden=!(state.resourceWrites&&d.categories.length);
    $("submission-status").textContent=state.resourceWrites?(d.categories.length?"":"暂无可用分类，请联系管理员。"):"在线提交尚未启用，可继续通过机器人提交。";
  }catch(e){if(seq===submissionSeq)$("submission-status").textContent=e.message;}
}
$("submission-form").addEventListener("submit",async event=>{
  event.preventDefault();const button=$("submission-send");if(button.disabled||!state.resourceWrites)return;
  button.disabled=true;$("submission-result").textContent="提交中…";
  try{
    const d=await postApi("/api/resources/submit",{category:$("submission-category").value,name:$("submission-name").value.trim(),link:$("submission-link").value.trim(),description:$("submission-description").value.trim()});
    $("submission-result").textContent="申请 #"+d.id+" 已提交，等待管理员审核。";
    $("submission-form").reset();$("submission-prefill").hidden=true;
  }catch(e){$("submission-result").textContent=e.message;}
  finally{button.disabled=false;}
});
async function renderMine(page=1){
  if(!state.user)return;
  const seq=++mineSeq;minePage=page;$("mine-pages").hidden=true;empty($("mine-items"),"正在读取本人申请…");
  try{
    const d=await api("/api/resources/mine",{page});if(seq!==mineSeq)return;
    $("mine-items").replaceChildren();if(!d.items.length)empty($("mine-items"),"暂无资源提交记录。");
    for(const item of d.items){
      const card=document.createElement("article");card.className="commerce-card";
      const head=document.createElement("div");head.className="order-head";
      const id=document.createElement("span");id.className="hint";id.textContent="申请 #"+item.id+" · "+item.category;
      const status=document.createElement("span");status.className="order-status";status.textContent=resourceStatuses[item.status]||"其他状态";head.append(id,status);
      const name=document.createElement("h3");name.textContent=item.name;
      const link=document.createElement("p");link.className="hint";link.textContent=item.link;
      const date=document.createElement("p");date.className="hint";date.textContent="提交 "+dateLabel(item.created_at)+(item.reviewed_at?" · 更新 "+dateLabel(item.reviewed_at):"");
      card.append(head,name,link,date);$("mine-items").append(card);
    }
    $("mine-pages").hidden=page===1&&!d.has_more;$("mine-previous").disabled=page<=1;$("mine-next").disabled=!d.has_more;$("mine-page").textContent="第 "+page+" 页";
  }catch(e){if(seq===mineSeq)empty($("mine-items"),e.message);}
}
$("mine-refresh").addEventListener("click",()=>renderMine(1));
$("mine-previous").addEventListener("click",()=>renderMine(Math.max(1,minePage-1)));
$("mine-next").addEventListener("click",()=>renderMine(minePage+1));
let reviewSeq=0,reviewPage=1;
async function copyReview(command,feedback){
  try{await navigator.clipboard.writeText(command);feedback.textContent="命令已复制，请打开机器人私聊确认并发送。";}
  catch{feedback.textContent="请手动复制："+command;}
}
function reviewCard(item){
  const article=document.createElement("article");article.className="commerce-card review-card";
  const header=document.createElement("span");header.className="hint";header.textContent="申请 #"+item.id+" · "+item.category+(item.category_active?"":" · 分类停用");
  const name=document.createElement("h3");name.textContent=item.name||"未填写名称";
  const description=document.createElement("p");description.textContent=item.description||"暂无介绍";
  const link=document.createElement("p");link.className="hint";link.textContent=item.link||"无链接";
  const date=document.createElement("span");date.className="hint";date.textContent="提交 "+dateLabel(item.created_at);
  article.append(header,name,description,link,date);
  const actions=document.createElement("div");actions.className="commerce-actions";
  const feedback=document.createElement("p");feedback.className="hint";feedback.setAttribute("role","status");
  if(canonical(item.public_link)){
    const open=document.createElement("button");open.className="secondary";open.textContent="核查链接 ↗";
    open.addEventListener("click",()=>openLink(item.public_link));actions.append(open);
  }
  const approve=document.createElement("button");approve.className="primary-action";approve.textContent="复制通过命令";
  approve.disabled=!item.category_active||!canonical(item.public_link)||!/^\d{1,19}$/.test(item.id);
  approve.addEventListener("click",()=>copyReview("/approveresource "+item.id,feedback));
  actions.append(approve);
  if(state.directApproval){
    const direct=document.createElement("button");direct.className="primary-action";direct.textContent="直接通过";
    direct.disabled=approve.disabled;
    direct.addEventListener("click",async()=>{
      if(direct.disabled)return;
      direct.disabled=true;
      try{
        if(!await confirmAction("确认通过申请 #"+item.id+"？小程序将先上架，原机器人需要同步目录。"))return;
        const result=await postApi("/api/admin/review",{id:item.id,decision:"approved",note:""});
        direct.textContent="已通过";feedback.textContent="已通过"+notificationLabel(result)+"，请刷新审核列表。";approve.disabled=true;reject.disabled=true;
      }catch(e){feedback.textContent=e.message;direct.disabled=false;}
      finally{if(direct.textContent!=="已通过")direct.disabled=false;}
    });
    actions.append(direct);
  }
  article.append(actions);
  if(approve.disabled){
    const warning=document.createElement("p");warning.className="hint";warning.textContent="分类未启用或链接不是公开 Telegram 入口，请在机器人内核查。";article.append(warning);
  }
  const reason=document.createElement("input");reason.className="review-reason";reason.type="text";reason.placeholder="拒绝原因（如链接失效）";reason.maxLength=200;reason.setAttribute("aria-label","拒绝原因");
  const reject=document.createElement("button");reject.className="secondary";reject.textContent="复制拒绝命令";
  reject.disabled=!/^\d{1,19}$/.test(item.id);reject.addEventListener("click",()=>{
    const text=reason.value.trim();
    if(!text){feedback.textContent="请先填写拒绝原因。";reason.focus();return;}
    copyReview("/rejectresource "+item.id+" "+text,feedback);
  });
  const rejection=document.createElement("div");rejection.className="review-reject";rejection.append(reason,reject);
  if(state.resourceWrites){
    const directReject=document.createElement("button");directReject.className="danger-action";directReject.textContent="直接拒绝";
    directReject.addEventListener("click",async()=>{
      if(directReject.disabled)return;
      const note=reason.value.trim();if(!note){feedback.textContent="请先填写拒绝原因。";reason.focus();return;}
      directReject.disabled=true;
      try{
        if(!await confirmAction("确认拒绝申请 #"+item.id+"？该操作会写入审核记录。"))return;
        const result=await postApi("/api/admin/review",{id:item.id,decision:"rejected",note});
        feedback.textContent="已拒绝"+notificationLabel(result)+"，请刷新审核列表。";directReject.textContent="已拒绝";approve.disabled=true;reject.disabled=true;
      }catch(e){feedback.textContent=e.message;}
      finally{if(directReject.textContent!=="已拒绝")directReject.disabled=false;}
    });
    rejection.append(directReject);
  }
  article.append(rejection,feedback);
  return article;
}
async function renderReview(page=1){
  if(!state.canReview)return;
  const seq=++reviewSeq;reviewPage=page;$("review-pages").hidden=true;
  empty($("review-items"),"正在读取待审核申请…");
  try{
    const data=await api("/api/admin/review",{page});
    if(seq!==reviewSeq)return;
    $("review-items").replaceChildren();
    if(!data.items.length)empty($("review-items"),"当前没有待审核申请。");
    for(const item of data.items)$("review-items").append(reviewCard(item));
    $("review-pages").hidden=page===1&&!data.has_more;
    $("review-previous").disabled=page<=1;$("review-next").disabled=!data.has_more;$("review-page").textContent="第 "+page+" 页";
  }catch(e){if(seq===reviewSeq)empty($("review-items"),e.message);}
}
$("review-refresh").addEventListener("click",()=>renderReview(1));
$("open-review").addEventListener("click",()=>openLink(botLink));
$("review-previous").addEventListener("click",()=>renderReview(Math.max(1,reviewPage-1)));
$("review-next").addEventListener("click",()=>renderReview(reviewPage+1));
let reportsSeq=0,reportsPage=1,auditSeq=0,auditPage=1;
const reportReasons={broken_link:"链接失效",scam:"诈骗或诱导转账",fake:"虚假信息或冒充",spam:"垃圾广告",illegal:"违规内容",other:"其他"};
function reportCard(item){
  const card=document.createElement("article");card.className="commerce-card review-card";
  const head=document.createElement("span");head.className="hint";head.textContent="举报 #"+item.id+" · "+(resourceStatuses[item.status]||"待处理");
  const name=document.createElement("h3");name.textContent=item.name||"目录编号 "+item.directory_id;
  const reason=document.createElement("p");reason.textContent=reportReasons[item.reason]||"其他";
  const link=document.createElement("p");link.className="hint";link.textContent=item.link;
  const details=document.createElement("p");details.textContent=item.details||"暂无补充说明";
  const date=document.createElement("span");date.className="hint";date.textContent=dateLabel(item.created_at);
  const decision=document.createElement("select");decision.className="workflow-input";decision.setAttribute("aria-label","处理状态");
  for(const k of ["in_review","resolved","dismissed"]){const option=document.createElement("option");option.value=k;option.textContent=resourceStatuses[k];decision.append(option);}
  const note=document.createElement("input");note.className="workflow-input";note.placeholder="处理说明";note.maxLength=500;note.setAttribute("aria-label","处理说明");
  const button=document.createElement("button");button.className="primary-action";button.textContent=state.resourceWrites?"确认处理":"复制处理命令";
  const feedback=document.createElement("p");feedback.className="hint";feedback.setAttribute("role","status");
  button.addEventListener("click",async()=>{
    if(button.disabled)return;
    const value=note.value.trim();if(!value){feedback.textContent="请填写处理说明。";return;}
    if(!state.resourceWrites){await copyReview("/reportresolve "+item.id+" "+decision.value+" "+value,feedback);return;}
    button.disabled=true;
    try{
      if(!await confirmAction("确认将举报 #"+item.id+" 更新为「"+resourceStatuses[decision.value]+"」？"))return;
      const d=await postApi("/api/admin/reports/resolve",{id:item.id,decision:decision.value,note:value});
      feedback.textContent="处理状态已更新"+notificationLabel(d)+"，请刷新列表。";button.textContent="已更新";
    }catch(e){feedback.textContent=e.message;}
    finally{if(button.textContent!=="已更新")button.disabled=false;}
  });
  card.append(head,name,reason,link,details,date,decision,note,button,feedback);return card;
}
async function renderReports(page=1){
  if(!state.canReview)return;
  const seq=++reportsSeq;reportsPage=page;empty($("reports-items"),"正在读取举报…");$("reports-pages").hidden=true;
  try{const d=await api("/api/admin/reports",{page});if(seq!==reportsSeq)return;
    $("reports-items").replaceChildren();if(!d.items.length)empty($("reports-items"),"暂无待处理举报。");
    for(const item of d.items)$("reports-items").append(reportCard(item));
    $("reports-pages").hidden=page===1&&!d.has_more;$("reports-previous").disabled=page<=1;$("reports-next").disabled=!d.has_more;$("reports-page").textContent="第 "+page+" 页";
  }catch(e){if(seq===reportsSeq)empty($("reports-items"),e.message);}
}
const auditLabels={submit_resource:"提交资源",approve_resource:"通过资源",reject_resource:"拒绝资源",submit_resource_report:"提交举报",review_resource_report:"处理举报"};
async function renderAudit(page=1){
  if(!state.canReview)return;
  const seq=++auditSeq;auditPage=page;empty($("audit-items"),"正在读取操作记录…");$("audit-pages").hidden=true;
  try{const d=await api("/api/admin/audit",{page});if(seq!==auditSeq)return;
    $("audit-items").replaceChildren();if(!d.items.length)empty($("audit-items"),"暂无资源管理记录。");
    for(const item of d.items){const card=document.createElement("article");card.className="commerce-card";const name=document.createElement("strong");name.textContent=(auditLabels[item.action]||item.action)+" · "+(item.target_type==="resource_report"?"举报":"资源")+" #"+item.target_id;const date=document.createElement("span");date.className="hint";date.textContent=dateLabel(item.created_at);card.append(name,date);$("audit-items").append(card);}
    $("audit-pages").hidden=page===1&&!d.has_more;$("audit-previous").disabled=page<=1;$("audit-next").disabled=!d.has_more;$("audit-page").textContent="第 "+page+" 页";
  }catch(e){if(seq===auditSeq)empty($("audit-items"),e.message);}
}
$("reports-refresh").addEventListener("click",()=>renderReports(1));
$("reports-previous").addEventListener("click",()=>renderReports(Math.max(1,reportsPage-1)));
$("reports-next").addEventListener("click",()=>renderReports(reportsPage+1));
$("open-reports").addEventListener("click",()=>openLink(botLink));
$("audit-refresh").addEventListener("click",()=>renderAudit(1));
$("audit-previous").addEventListener("click",()=>renderAudit(Math.max(1,auditPage-1)));
$("audit-next").addEventListener("click",()=>renderAudit(auditPage+1));
function showTab(tab){
  if(["review","reports","audit","commerce-admin","ops","readiness","inventory","beta"].includes(tab)&&!state.canReview)return;
  for(const t of ["search","discover","saved","profile","promotion","orders","order-detail","commerce-admin","ops","readiness","inventory","beta","submit","detail","review","mine","reports","audit"]){$(t+"-view").hidden=t!==tab;}
  document.querySelectorAll(".tab").forEach(btn=>{const on=btn.dataset.tab===(tab==="detail"?detailBack:["orders","order-detail","commerce-admin","ops","readiness","inventory","beta","submit","review","mine","reports","audit"].includes(tab)?"profile":tab);btn.classList.toggle("active",on);if(on)btn.setAttribute("aria-current","page");else btn.removeAttribute("aria-current");});
  if(tab==="saved")renderSaved();if(tab==="discover")renderTrends();if(tab==="promotion")renderCommerce();if(tab==="orders")renderOrders();if(tab==="review")renderReview();if(tab==="submit")loadSubmissionOptions();if(tab==="mine")renderMine();if(tab==="reports")renderReports();if(tab==="audit")renderAudit();if(tab==="commerce-admin")renderAdminOrders();if(tab==="ops")renderOps();if(tab==="readiness")renderReadiness();if(tab==="inventory")renderInventory();if(tab==="beta")renderBeta();if(tab!=="search")cancelSuggestions();window.scrollTo({top:0,behavior:"auto"});
}
let searchController;
function syncScope(){
  $("search-scopes").hidden=!!state.category||!state.query;
  document.querySelectorAll("[data-scope]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.scope===state.scope)));
  document.querySelectorAll("[data-kind]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.kind===state.kind)));
  document.querySelectorAll("[data-language]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.language===state.language)));
}
function resetSearch(){
  searchController?.abort();state.seq++;cancelSuggestions();renderResultSuggestions([]);
  Object.assign(state,{query:"",category:"",scope:"auto",kind:"all",language:"all",page:1,hasMore:false});
  $("query").value="";$("suggestions").hidden=true;$("search-output").hidden=true;$("home-content").hidden=false;
  $("search-view").classList.remove("is-searching");
  window.scrollTo({top:0,behavior:"auto"});
}
async function runSearch(query,category="",page=1,scope=category?"catalog":"auto",kind="all",language="all"){
  if(!state.user){notice("请先从 Telegram 机器人打开小程序。");return;}
  if(!query&&!category&&scope!=="catalog"){resetSearch();return;}
  searchController?.abort();cancelSuggestions();renderResultSuggestions([]);searchController=new AbortController();
  const seq=++state.seq;
  Object.assign(state,{query,category,page,scope,kind,language,hasMore:false});
  $("query").value=query;
  $("suggestions").hidden=true;if(query&&page===1&&scope==="auto")rememberSearch(query);
  $("home-content").hidden=true;$("search-output").hidden=false;$("result-title").textContent=category||(query?"搜索结果":"全部资源");
  $("search-view").classList.add("is-searching");syncScope();
  $("result-info").textContent=["channel","supergroup"].includes(kind)?"正在核验已匹配资源的类型…":["external","combined"].includes(scope)?"正在搜索公开 Telegram 资源…":"正在查找…";
  empty($("results"),"加载中…");$("pagination").hidden=true;$("search-retry").hidden=true;$("search-more").hidden=true;
  window.scrollTo({top:0,behavior:"auto"});
  try{
    const data=await api("/api/search",{q:query,category,page,scope,kind,language},searchController.signal);
    if(seq!==state.seq)return;
    state.hasMore=data.has_more;
    const source=data.resolved_source==="combined"?"已收录 "+data.visible_catalog+" 条 · 外部未审核 "+data.visible_external+" 条":data.resolved_source==="external"?(data.items.some(x=>x.lookup==="telegram")?"Telegram 精确查询 · 未经审核":"外部搜索 · 未经审核"):"已收录目录";
    $("result-info").textContent=source+" · 共 "+data.total+" 条"+(language==="han"?" · 标题或简介含汉字":"")+(data.notice?" · "+data.notice:"")+(data.type_notice?" · "+data.type_notice:"");
    renderItems($("results"),data.items,page>1&&!data.items.length?"当前结果已变化，请返回上一页或重新搜索。":kind!=="all"?"暂无符合此类型的资源。":language==="han"?"暂无同时匹配关键词且标题或简介含汉字的资源。":scope==="catalog"&&query?"目录暂无匹配资源，可切换外部搜索。":"未找到相关 Telegram 资源。");
    renderResultSuggestions(data.suggestions);
    $("search-more").hidden=!(state.externalEnabled&&query&&!category&&["auto","catalog"].includes(scope)&&data.resolved_source==="catalog"&&!/^(@|https?:|t\.me\/|telegram\.me\/)/i.test(query.normalize("NFKC")));
    $("search-retry").hidden=!(data.type_notice||(data.notice&&/暂时不可用|稍后重试|正在处理/.test(data.notice)));$("search-retry").textContent=data.type_notice?"继续核验类型":"重新搜索";
    $("pagination").hidden=!(page>1||data.has_more);$("previous").disabled=page<=1;$("next").disabled=!data.has_more;$("page-number").textContent=page<=(data.page_count||1)?"第 "+page+" / "+(data.page_count||1)+" 页":"第 "+page+" 页 · 共 "+data.page_count+" 页";
  }catch(e){if(seq!==state.seq)return;$("result-info").textContent="";empty($("results"),e.message);$("search-retry").hidden=false;}
}
$("search-form").addEventListener("submit",event=>{event.preventDefault();if(composingQuery)return;const q=$("query").value.trim();$("query").blur();runSearch(q);});
$("clear-search").addEventListener("click",resetSearch);
$("search-retry").addEventListener("click",()=>runSearch(state.query,state.category,1,state.scope,state.kind,state.language));
$("search-more").addEventListener("click",()=>runSearch(state.query,state.category,1,"combined",state.kind,state.language));
document.querySelectorAll("[data-scope]").forEach(b=>b.addEventListener("click",()=>{if(b.dataset.scope!==state.scope)runSearch(state.query,state.category,1,b.dataset.scope,state.kind,state.language);}));
$("previous").addEventListener("click",()=>runSearch(state.query,state.category,state.page-1,state.scope,state.kind,state.language));
$("next").addEventListener("click",()=>runSearch(state.query,state.category,state.page+1,state.scope,state.kind,state.language));
document.querySelectorAll("[data-kind]").forEach(b=>b.addEventListener("click",()=>{if(b.dataset.kind!==state.kind)runSearch(state.query,state.category,1,state.scope,b.dataset.kind,state.language);}));
document.querySelectorAll("[data-language]").forEach(b=>b.addEventListener("click",()=>{if(b.dataset.language!==state.language)runSearch(state.query,state.category,1,state.scope,state.kind,b.dataset.language);}));
document.querySelectorAll("[data-browse]").forEach(b=>b.addEventListener("click",()=>{showTab("search");runSearch("","",1,"catalog",b.dataset.browse);}));
document.querySelectorAll("[data-tab]").forEach(b=>b.addEventListener("click",()=>showTab(b.dataset.tab)));
document.querySelectorAll("[data-open]").forEach(b=>b.addEventListener("click",()=>openLink(b.dataset.open)));
async function init(){
  $("retry-connect").hidden=true;
  try{
    const d=await api("/api/catalog");state.user=d.user;state.demo=d.demo;notice("");$("search-form").querySelector("button").disabled=false;state.items=d.items;state.categories=d.categories;state.externalEnabled=d.external_enabled===true;state.canReview=d.can_review===true;state.resourceWrites=d.resource_writes===true;state.directApproval=d.direct_approval===true;connectBot(d.bot_link);$("review-entry").hidden=!state.canReview;$("commerce-admin-entry").hidden=!state.canReview;$("ops-entry").hidden=!state.canReview;
    $("auth-label").textContent=d.demo?"本地预览":d.access_mode==="beta"?"内测已验证":"已验证";$("profile-name").textContent=d.user.name||"Telegram 用户";
    $("profile-username").textContent=d.user.username?"@"+d.user.username:d.demo?"演示数据，非生产目录":"Telegram 身份已验证";
    $("profile-avatar").textContent=(d.user.name||"搜").slice(0,1);
    readSaved();readHistory();renderHistory();$("catalog-count").textContent=d.total+" 条已收录";
    categoryCards($("categories"),d.categories);categoryCards($("category-preview"),d.categories.slice(0,6));
    renderItems($("featured"),d.recommendations||d.items,"目录暂无已上架资源");
    $("quick-search").replaceChildren();
    for(const c of d.categories.slice(0,4)){const b=document.createElement("button");b.textContent=c.name;b.addEventListener("click",()=>{$("query").value=c.name;runSearch("",c.name,1);});$("quick-search").append(b);}
    if(d.demo)notice("本地预览模式：仅使用示例目录，不连接生产数据库。");
  }catch(e){$("auth-label").textContent="未连接";notice(e.message);empty($("featured"),"无法载入目录");empty($("category-preview"),"目录不可用");empty($("categories"),"目录不可用");$("search-form").querySelector("button").disabled=true;$("retry-connect").hidden=false;}
}
$("retry-connect").addEventListener("click",init);
init();
