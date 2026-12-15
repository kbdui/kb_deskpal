"use strict";

const root = document.querySelector("#deskpal-studio");
const main = root.querySelector("#ds-main");
const overlay = root.querySelector("#ds-overlay");
const toastBox = root.querySelector("#ds-toast");
const paths = {
    orbit:'<circle cx="12" cy="12" r="3"/><ellipse cx="12" cy="12" rx="11" ry="5" transform="rotate(-42 12 12)"/>',
    "messages-square":'<path d="M14 3H4a1 1 0 0 0-1 1v10l4-3h7a1 1 0 0 0 1-1V4a1 1 0 0 0-1-1ZM9 15v2h9l3 3V9h-3"/>',
    "calendar-days":'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18M8 15h2m4 0h2"/>',
    "book-open":'<path d="M12 6c-3-3-7-3-10-2v15c4-1 7-1 10 1 3-2 6-2 10-1V4c-3-1-7-1-10 2v14"/>',
    blocks:'<path d="M4 4h7v7H4zM4 14h7v7H4zM14 14h7v7h-7zM14 6l4-4 4 4-4 4z"/>',
    "settings-2":'<path d="M3 6h9m4 0h5M3 12h3m4 0h11M3 18h11m4 0h3"/><circle cx="14" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="16" cy="18" r="2"/>',
    "chevron-down":'<path d="m6 9 6 6 6-6"/>', "chevron-right":'<path d="m9 6 6 6-6 6"/>',
    "chevron-left":'<path d="m15 18-6-6 6-6"/>',
    archive:'<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9m-9 4h4"/>',
    ellipsis:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
    "arrow-up":'<path d="M12 19V5m-6 6 6-6 6 6"/>', "arrow-down":'<path d="M12 5v14m-6-6 6 6 6-6"/>',
    "arrow-up-right":'<path d="M7 17 17 7M7 7h10v10"/>',
    "panel-right":'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
    "folder-open":'<path d="M3 19V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v2H7l-4 8h15l3-8"/>',
    "scan-line":'<path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5m0-3h16"/>',
    sparkles:'<path d="m12 2 2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5Z"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
    search:'<circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/>',
    check:'<path d="m5 12 4 4L19 6"/>', plus:'<path d="M12 5v14M5 12h14"/>',
    x:'<path d="m6 6 12 12M18 6 6 18"/>', download:'<path d="M12 3v12m-5-5 5 5 5-5M4 17v3h16v-3"/>',
    cat:'<path d="M4 14V5l5 3h6l5-3v9c0 5-4 7-8 7s-8-2-8-7Zm4 0h.1m7.9 0h.1M10 17l2 1 2-1"/>',
    dog:'<path d="M7 6C3 6 2 12 4 15l3-1m10-8c4 0 5 6 3 9l-3-1M7 6q5-4 10 0v10q0 5-5 5t-5-5Zm2 6h.1m5.9 0h.1M10 16l2 1 2-1"/>'
};
const icon = name => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (paths[name] || paths.blocks) + '</svg>';
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const attr = esc;
const settings = {role:"角色",model:"模型连接",appearance:"桌宠与外观",notifications:"通知",proactive:"主动行为",mobile:"手机访问",data:"数据与隐私"};
const statusNames = {
    Created:"排队中", Planning:"正在规划", Running:"进行中", Waiting:"待确认",
    NeedsReview:"待复核", AwaitingInput:"待补充", Paused:"已暂停", Completed:"已完成",
    Failed:"未完成", Cancelled:"已取消", Uncertain:"结果待核实", Succeeded:"已完成",
    Started:"执行中", Prepared:"待执行", archived:"已归档", deleted:"已遗忘",
    due:"已到期", upcoming:"即将到来", pending:"等待中", scheduled:"已安排",
    accepted:"已采用", candidate:"待确认", disputed:"待确认"
};
const origins = {user_message:"来自聊天", tool_result:"来自执行结果", manual:"手动保存", conversation:"来自聊天", character_reflection:"角色自主思考", plugin_experience:"插件分享的角色经历"};
const pageSizes = {plans:12, activity:12, memory:12, tools:50};
const pageRequests = {};
const pageErrors = {};
const state = {
    mode:"main", page:"chat", setting:"role", planTab:"upcoming", activityTab:"pending", memoryTab:"facts", pluginTab:"catalog",
    planIndex:0, activityId:"", activityCategory:"all", memoryIndex:0, pluginIndex:0, group:"all",
    offsets:{plans:0,activity:0,memory:0,tools:0},
    query:"", openGroups:new Set(), execution:false, task:"", menu:false, chat:{},
    prefs:{}, images:{}, data:{}, draftCard:null, lifecycle:"Initializing",
    executionWidth:420, executionExpanded:false, executionDetails:new Map()
};
const $ = selector => root.querySelector(selector);
const btn = (text, action, primary=false, symbol="", disabled=false) =>
    '<button type="button" class="ds-btn '+(primary?"ds-primary":"")+'" data-action="'+attr(action)+'"'+(disabled?' disabled':'')+'>'+(symbol?icon(symbol):"")+esc(text)+'</button>';
const tag = (label, tone="accent") => '<span class="ds-pill ds-'+tone+'">'+esc(label)+'</span>';
const pair = (name,value) => '<div class="ds-meta-pair"><span>'+esc(name)+'</span><span>'+esc(value)+'</span></div>';
const empty = text => '<div class="ds-empty">'+esc(text)+'</div>';
const header = (title,sub="") => '<header class="ds-header"><div><h1>'+esc(title)+'</h1>'+
    (sub?'<p class="ds-muted">'+esc(sub)+'</p>':"")+'</div></header>';
const tabs = (values, field) => '<div class="ds-tabs" role="tablist">'+values.map(([key,name]) =>
    '<button type="button" role="tab" aria-selected="'+(state[field]===key)+'" class="'+(state[field]===key?"active":"")+
    '" data-tab="'+field+'" data-value="'+key+'">'+esc(name)+'</button>').join("")+'</div>';
const buttonRow = content => '<div class="ds-detail-footer">'+content+'</div>';
const option = (value,label,active) => '<option value="'+attr(value)+'"'+(active?" selected":"")+'>'+esc(label)+'</option>';
const friendly = value => {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.valueOf())) return String(value);
    return new Intl.DateTimeFormat("zh-CN", {month:"long",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false}).format(date);
};
const longTime = value => {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.valueOf()) ? String(value) : date.toLocaleString("zh-CN",{hour12:false});
};
const safeImage = value => /^data:image\/png;base64,[a-zA-Z0-9+/=]+$/.test(value || "") ? value : "";
const image = (key,fallback) => safeImage(state.images[key]) ?
    '<img src="'+attr(state.images[key])+'" alt="">' : icon(fallback);
const avatar = (key="role",large=false) => '<span class="ds-avatar '+(key==="user"?"ds-user ":"")+(large?"ds-large":"")+'">'+image(key,key==="user"?"dog":"cat")+'</span>';
const sender = who => who==="user" ? state.prefs.user_display_name || "你" : state.prefs.character_display_name || "Deskpal";
const statusText = value => statusNames[value] || value || "待更新";
let port;
let toastTimer;
let searchTimer;
let composing=false;
let queuedRender=null;
let executionDrag=null;
let modalReturnFocus=null;
let managedSession=null;
const replyTargets = new Map();

function replyTarget() {
    const choices=state.chat.awaitingInput || [];
    let selection=replyTargets.get(state.chat.id);
    if(!selection){selection={target:null,handled:""};replyTargets.set(state.chat.id,selection);}
    const available=choices.filter(row=>row.task_id+":"+row.revision!==selection.handled);
    if(selection.target && !choices.some(row=>row.task_id===selection.target.task_id && row.revision===selection.target.revision)) selection.stale=true;
    if(selection.target===null && available.length===1) selection.target={...available[0]};
    return {selection,choices,available};
}

function selectReplyTarget(id) {
    const {selection,choices}=replyTarget();
    if(id && !choices.some(row=>row.task_id===id)){toast('当前任务状态尚未更新，请稍后重新选择。');return;}
    selection.target=id?{...choices.find(row=>row.task_id===id)}:"";
    selection.stale=false;
    render();
    $('[data-form="message"] textarea')?.focus();
}

function send(name, args={}) {
    if (port) port.send(name, JSON.stringify(args));
}

function toast(text) {
    toastBox.textContent = text;
    toastBox.hidden = !text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastBox.hidden = true; }, 4200);
}

function setSessionMenu(open) {
    state.menu = open;
    const menu = $("#ds-session-menu");
    if (menu) menu.hidden = !open;
    $(".ds-session-button")?.setAttribute("aria-expanded", String(open));
}

function modal(title,body,variant="") {
    const active = document.activeElement;
    if (overlay.hidden) modalReturnFocus = active?.closest("#ds-session-menu") ? $(".ds-session-button") : active;
    setSessionMenu(false);
    overlay.innerHTML = '<section class="ds-modal '+variant+'" role="dialog" aria-modal="true" aria-label="'+attr(title)+'">'+
        '<div class="ds-modal-header"><h2>'+esc(title)+'</h2><button type="button" class="ds-icon" data-action="close-modal" aria-label="关闭">'+icon("x")+'</button></div>'+body+'</section>';
    overlay.hidden = false;
    $(".ds-layout").inert = true;
    (overlay.querySelector("[data-modal-focus]") || overlay.querySelector("button"))?.focus();
}

function closeModal() {
    if(overlay.querySelector(".ds-preview-image")) send("asset-discard");
    overlay.hidden = true;
    overlay.replaceChildren();
    $(".ds-layout").inert = false;
    if (modalReturnFocus?.isConnected) modalReturnFocus.focus({preventScroll:true});
    else if (modalReturnFocus && state.page==="chat") $(".ds-session-button")?.focus({preventScroll:true});
    modalReturnFocus = null;
    managedSession = null;
}

function field(name,label,value="",type="text",extra="") {
    return '<label class="ds-field">'+esc(label)+'<input class="ds-input" name="'+attr(name)+'" type="'+type+
        '" value="'+attr(value)+'" '+extra+'></label>';
}

function form(name, body, submit) {
    return '<form data-form="'+name+'">'+body+'<div class="ds-detail-footer"><button type="submit" class="ds-btn ds-primary">'+esc(submit)+'</button></div></form>';
}

function structured(value,depth=0) {
    if (value === undefined || value === null) return "";
    if (typeof value !== "object") return esc(value);
    if (depth > 8) return '<pre class="ds-technical">'+esc(JSON.stringify(value,null,2))+'</pre>';
    const labels = {path:"文件",destination:"目标位置",source:"来源",title:"名称",content:"内容",start_at:"开始时间",
        end_at:"结束时间",duration_seconds:"时长（秒）",due_at:"到期时间",id:"标识",success:"是否成功",error:"错误"};
    return Object.entries(value).map(([key,data]) => {
        if (data === null) return "";
        return '<div class="ds-meta-pair"><span>'+esc(labels[key] || key)+'</span><span>'+
            (/_at$/.test(key)&&typeof data==="string"?esc(longTime(data)):structured(data,depth+1))+'</span></div>';
    }).join("");
}

function message(who,text,extra="",taskId="") {
    const mine = who==="user";
    const head = mine ? esc(sender(who)) + avatar("user") : avatar() + esc(sender(who));
    return '<div class="ds-message '+(mine?"ds-me":"")+'"'+(taskId?' data-message-task="'+attr(taskId)+'"':"")+'><div class="ds-message-head">'+head+
        '</div><div class="ds-message-text">'+(mine?esc(text):DeskpalRichText.render(text))+extra+'</div></div>';
}

function fileAttachments(item) {
    if (!item.attachments?.length) return "";
    return '<div class="chat-attachments">'+item.attachments.map(file=>{
        const data = ' data-item="'+attr(item.id)+'" data-attachment="'+attr(file.id)+'"';
        return '<div class="chat-attachment"><span class="chat-attachment-name" title="'+attr(file.path)+'">'+esc(file.name)+'</span>'+
            (file.openable?'<button type="button" class="ds-link" data-action="attachment-open"'+data+'>打开文件</button>':"")+
            '<button type="button" class="ds-link" data-action="attachment-reveal"'+data+'>在文件夹中定位</button></div>';
    }).join("")+'</div>';
}

function sessionMenu() {
    const chat = state.chat;
    const archived = !!chat.archived;
    const rows = (chat.sessions || []).filter(row => !!row.archived===archived);
    const ordered = [...rows.filter(row=>row.id===chat.default), ...rows.filter(row=>row.id!==chat.default)];
    const items = ordered.map(row =>
        '<button type="button" class="ds-session-option" data-session="'+attr(row.id)+'"'+(row.id===chat.id?' aria-current="true"':'')+'>'+
        '<span class="ds-session-label" title="'+attr(row.title)+'">'+esc(row.title)+'</span>'+
        (row.id===chat.default?tag("固定"):"")+(row.id===chat.id?icon("check"):"")+'</button>').join("");
    return '<div class="ds-session-heading"><div class="ds-session-wrap">'+
        '<button type="button" class="ds-session-button" data-action="session-menu" aria-controls="ds-session-menu" aria-expanded="'+state.menu+'">'+
        '<span class="ds-session-label" title="'+attr(chat.title || "日常聊天")+'">'+esc(chat.title || "日常聊天")+'</span>'+icon("chevron-down")+'</button>'+
        '<div class="ds-menu" id="ds-session-menu" '+(state.menu?"":"hidden")+'>'+
        '<div class="ds-session-menu-header"><span>'+(archived?"已归档会话":"会话")+'</span>'+
        (archived?"":'<button type="button" class="ds-session-new" data-action="new-session" aria-label="新建专项会话">'+icon("plus")+'新建</button>')+'</div>'+
        '<div class="ds-session-options">'+(items || (archived?'<p class="ds-session-empty">暂无已归档会话</p>':""))+
        (chat.moreSessions?'<button type="button" class="ds-session-more" data-action="more-sessions">加载更多会话</button>':"")+'</div>'+
        '<div class="ds-session-menu-footer"><button type="button" data-action="archived-sessions">'+
        (archived?icon("chevron-left")+'<span>返回会话列表</span>':icon("archive")+'<span>查看已归档会话</span>'+icon("chevron-right"))+
        '</button></div></div></div>'+(chat.id && chat.id!==chat.default?
        '<button type="button" class="ds-icon ds-session-manage" data-action="manage-session" aria-label="管理当前会话" title="管理当前会话">'+icon("ellipsis")+'</button>':"")+'</div>';
}

function sessionNameForm(rename) {
    const name = rename ? "rename" : "new-session";
    return '<form data-form="'+name+'" class="ds-session-form">'+
        field("title","会话名称",rename?managedSession.title:"","text",'required maxlength="120" data-modal-focus')+
        '<div class="ds-session-dialog-actions">'+(rename?"":btn("取消","close-modal"))+
        '<button type="submit" class="ds-btn ds-primary" disabled>'+(rename?"保存名称":"开始聊天")+'</button></div></form>';
}

function showSessionManagement() {
    modal("管理专项会话",sessionNameForm(true)+
        '<div class="ds-session-management"><div class="ds-session-management-row"><p class="ds-muted">'+
        (managedSession.archived?"恢复后可在会话列表继续聊天。":"归档后保留聊天记录。")+'</p>'+
        btn(managedSession.archived?"恢复会话":"归档会话","archive-session")+'</div>'+
        '<div class="ds-session-management-row"><p class="ds-muted">删除后无法恢复聊天记录。</p>'+
        '<button type="button" class="ds-session-danger-link" data-action="delete-session">删除会话</button></div></div>',
        "ds-session-dialog");
}

function composer() {
    const chat = state.chat;
    const {selection,choices,available}=replyTarget(), target=selection.target;
    const targetBar=target?'<span class="ds-grow">'+esc(selection.stale?'原任务状态已变化，请重新选择发送目标。':'正在回答：'+(target.question || target.title))+'</span>':
        '<span class="ds-grow">'+(selection.target===""?'新话题':available.length>1?'有多项待补充任务，请选择回答哪一项。':'')+'</span>';
    const picker=choices.length&&(choices.length>1||!target||selection.stale)?'<select id="ds-reply-target" aria-label="选择补充任务">'+(target===null?'<option value="__choose" selected disabled>选择发送目标</option>':'')+'<option value=""'+(target===''?' selected':'')+'>新话题</option>'+choices.map(row=>option(row.task_id,row.title,row.task_id===target?.task_id)).join('')+'</select>':'';
    const banner=(choices.length || target)?'<div class="ds-reply-target">'+targetBar+picker+'<button type="button" class="ds-link" data-action="new-topic">× 新话题</button></div>':'';
    return '<div class="ds-compose-wrap">'+banner+'<form class="ds-compose" data-form="message"><textarea rows="2" maxlength="20000" name="text" aria-label="聊天消息" placeholder="'+
        (target?'补充你的回答，继续原任务。':"想到什么，就说给我听。")+'" '+(chat.available?"":"disabled")+'>'+esc(chat.draft)+
        '</textarea><div class="ds-compose-meta"><span>Enter 发送 · Shift + Enter 换行</span><button class="ds-send" type="submit" aria-label="发送消息" '+
        (chat.canSend&&!selection.stale&&!(target===null&&available.length>1)?"":"disabled")+'>'+icon("arrow-up")+'</button></div></form></div>';
}

const actions = {confirm:"确认并继续",reject_tools:"拒绝该操作并继续",cancel:"终止整个请求",task_pause:"暂停",task_continue:"继续",resume:"继续执行",
    review_uncertain:"核实结果",task_append_requirement:"追加要求"};
const reviewOptions = {unknown:"尚无法判断",occurred:"已发生",not_occurred:"未发生"};
function reviewedStatus(review) {
    const verdict = review.review_verdict;
    return review.status==="Uncertain" && (verdict==="occurred" || verdict==="not_occurred") ?
        "已核实 · "+reviewOptions[verdict] : statusText(review.status);
}
function taskCard(id) {
    const item = (state.chat.reviews || {})[id];
    if (!item) return '<div class="ds-task"><p class="ds-muted">正在读取任务状态…</p></div>';
    const {review:r,grants,pending} = item;
    const buttons = (r.available_actions || []).filter(action => actions[action]);
    if(["Paused","Created","Planning","Running","Waiting"].includes(r.status)) buttons.push("task_append_requirement");
    const high = r.missing_permissions?.high_risk_tools || [];
    const steps = r.steps || [];
    const completed = r.execution_progress?.completed || [];
    const rejected = r.rejected_operations || [];
    const rejectedHtml = rejected.length ? '<p class="ds-muted">此前拒绝的提议（当时未执行）：'+
        rejected.map(step=>esc(step.summary || step.display_name || step.tool_name)).join("、")+'。</p>' : "";
    const completedHtml = completed.length ? '<div class="ds-task-completed"><strong>已经完成</strong><ul>'+
        completed.map(step=>'<li>'+esc(step.display_name || step.tool_name)+
            (step.status==="unchanged"?' · 内容相同，无需修改':' · 已完成')+'</li>').join("")+'</ul></div>' : "";
    const confirming = buttons.includes("confirm");
    const detail = confirming ? (r.workspace?'<details><summary>执行位置</summary><p class="ds-technical">'+esc(r.workspace)+'</p></details>':"")+
        '<p class="ds-muted">以下操作尚未执行，确认后才会继续。</p>'+
        (steps.some(step=>step.tool_name==="role_update")?'<p class="ds-error">本次将替换角色卡正文，请核对内容；相处习惯不属于角色卡。</p>':"")+
        '<ol>'+steps.map(step => '<li><strong>'+esc(step.display_name || step.tool_name)+'</strong>'+
        structured(step.arguments)+'</li>').join("")+'</ol>' : "";
    const grantHtml = confirming ? high.map(key => '<label><input type="checkbox" data-grant="'+attr(key)+'" data-task="'+attr(id)+'" '+
        (grants.includes(key)?"checked":"")+(pending?" disabled":"")+'> 允许 '+esc(steps.find(step=>step.tool_name===key)?.display_name || key)+'</label>').join("") : "";
    const operationButtons = buttons.map(action => '<button type="button" class="ds-btn '+(action==="confirm"?"ds-primary":"")+
        '" data-task="'+attr(id)+'" data-task-action="'+action+'" '+(pending || action==="confirm"&&high.some(key=>!grants.includes(key))?"disabled":"")+
        '>'+(action==="cancel"&&completed.length?"取消后续步骤":actions[action])+'</button>').join("");
    const statusLabel = r.continuing_after_rejection && r.confirmation_state==="accepted" ? "正在重新判断" : reviewedStatus(r);
    return '<div class="ds-task" data-task-card="'+attr(id)+'"><div class="ds-row ds-between"><h3>'+esc(r.title || "任务")+'</h3>'+tag(statusLabel,confirming?"warn":"accent")+
        '</div>'+completedHtml+rejectedHtml+
        (r.continuing_after_rejection && r.confirmation_state==="accepted"?'<p class="ds-muted">已拒绝本轮操作，正在重新判断下一步。</p>':"")+
        (r.blocked_reason?'<p class="ds-error">'+esc(r.blocked_reason)+'</p>':"")+detail+grantHtml+
        (buttons.includes("reject_tools")?'<p class="ds-muted">拒绝仅跳过本轮待授权操作，当前请求将继续处理；已完成操作保留。</p>':"")+
        (buttons.includes("cancel") || r.status==="Cancelled" || r.task?.cancel_requested ?
            '<p class="ds-muted ds-task-cancellation">'+esc(r.cancellation_notice || "取消只停止后续步骤，不会撤销已经完成的操作。")+'</p>':"")+
        (operationButtons || state.mode!=="pet"&&steps.length ? buttonRow(operationButtons+(state.mode==="pet"||!steps.length?"":'<button type="button" class="ds-btn" data-record="'+attr(id)+'">执行记录</button>')):"")+'</div>';
}

function executionFold(key,title,body,opened=false,classes="") {
    const identity=state.task+":"+key;
    const active=state.executionDetails.has(identity)?state.executionDetails.get(identity):opened;
    return '<details class="'+attr(classes)+'" data-execution-key="'+attr(identity)+'"'+(active?' open':'')+'><summary>'+title+'</summary>'+body+'</details>';
}

function executionMemory(output,key) {
    const rows=Array.isArray(output?.items)?output.items:[];
    return '<p class="ds-execution-note">'+(rows.length?'找到 '+rows.length+' 条相关记忆。':'本次检索没有找到相关记忆。')+'</p>'+
        rows.slice(0,20).map((row,index)=>{
            let item=row;
            if(typeof row?.content==="string" && row.content.length<=100000) {
                try {const parsed=JSON.parse(row.content);if(parsed?.type==="memory_evidence" && typeof parsed.content==="string")item=parsed;} catch (_) {}
            }
            const text=typeof item?.content==="string"?item.content:"这条记录没有可展示的正文。";
            const meta=[item?.status?statusText(item.status):"",origins[item?.source_origin],friendly(item?.source_time)].filter(Boolean).join(" · ");
            const excerpt=text.length>140?text.slice(0,140)+"…":text;
            return executionFold(key+":memory:"+(row?.id || index),'<span class="ds-memory-excerpt">'+esc(excerpt)+'</span>'+
                (meta?'<span class="ds-execution-note">'+esc(meta)+'</span>':""),
                '<div class="ds-execution-prose">'+esc(text)+'</div>'+
                (item?.reason?'<p class="ds-execution-note">依据：'+esc(item.reason)+'</p>':"")+
                (item?.uncertainty?'<p class="ds-execution-note">不确定之处：'+esc(item.uncertainty)+'</p>':""),false,'ds-execution-memory');
        }).join("")+(rows.length>20?'<p class="ds-execution-note">其余内容见技术详情。</p>':"");
}

function executionOutput(name,result,key,summary) {
    const output=result?.output;
    if(output==null)return "";
    if((name==="deepseek_web_search" || name==="web_search") && Array.isArray(output.sources))return '<p class="ds-execution-note">'+
        (output.sources.length?'找到 '+output.sources.length+' 条来源。':'本次搜索未找到可引用的来源。')+'</p>'+
        '<ol>'+output.sources.map(source=>'<li><strong>'+esc(source.title || source.url)+'</strong>'+
            '<p class="ds-execution-note">'+esc([source.site_name,source.published_at,source.url].filter(Boolean).join(' · '))+'</p>'+
            (source.snippet?'<div class="ds-execution-prose">'+esc(source.snippet)+'</div>':"")+'</li>').join("")+'</ol>';
    if(name==="memory_search" && result.success===true && Array.isArray(output.items))return executionMemory(output,key);
    if(name==="reflection_record" && result.success===true && typeof output?.content==="string")return '<h3>'+esc(output.topic || '思考成果')+'</h3>'+
        '<div class="ds-execution-prose">'+esc(output.content)+'</div>'+
        (output.reason?'<p class="ds-execution-note">依据与不确定性：'+esc(output.reason)+'</p>':"");
    return '<div class="ds-execution-prose">'+esc(summary || (typeof output==="string"?output:'结果已记录，可在技术详情中查看。'))+'</div>';
}

function execution() {
    if (!state.execution || state.mode==="pet") return "";
    const r = state.chat.reviews?.[state.task]?.review;
    const records = state.chat.reviews?.[state.task]?.records || [];
    const reflected=records.some(row=>row.result?.success===true && row.result?.tool_name==="reflection_record");
    const steps = records.map(({step,result,attempt,display_name,summary},index) => {
        const tool=step?.tool_name || result?.tool_name || attempt?.tool_name || "";
        const proposed=display_name || step?.display_name || ({memory_search:'检索记忆',reflection_record:'记录自主思考'})[tool];
        const name=proposed && (proposed!==tool || !/^[a-z0-9_]+$/i.test(tool))?proposed:'工具执行';
        const outcome = result?.outcome==="unknown"?'结果待核实':result ? (result.success ? "已完成" : "未完成") :
            attempt ? statusText(attempt.status) : "尚无执行结果";
        const key='step:'+(step?.call_id || result?.call_id || index);
        const brief=tool==="memory_search" && result?.success===true && Array.isArray(result.output?.items)?
            '找到 '+result.output.items.length+' 条相关记忆':tool==="reflection_record" && result?.success===true?'思考成果已保存':"";
        return executionFold(key,'<span class="ds-step-heading"><strong>'+esc(name)+'</strong>'+tag(outcome,result?.success && result.outcome!=='unknown'?'success':'warn')+'</span>'+
            (brief?'<span class="ds-execution-note">'+esc(brief)+'</span>':""),
            (result?.error?'<p class="ds-error">'+esc(result.error)+'</p>':"")+
            executionOutput(tool,result,key,summary)+executionFold(key+':raw','原始参数与结果',
                '<pre class="ds-execution-raw">'+esc(JSON.stringify({parameters:step?.arguments,result,attempt},null,2))+'</pre>'),
            result?.success===false || tool==='reflection_record','ds-execution-step');
    }).join("");
    const title=String(r?.title || '当前任务');
    return '<button type="button" class="ds-execution-scrim" data-action="execution" aria-label="关闭执行记录"></button>'+
        '<aside class="ds-execution" aria-label="执行记录"><div id="ds-execution-resize" class="ds-execution-resize" data-execution-resize role="separator" tabindex="0" aria-label="调整执行记录宽度" aria-orientation="vertical" aria-valuemin="340" aria-valuemax="720" aria-valuenow="'+state.executionWidth+'"></div>'+
        '<div class="ds-execution-header"><h3>执行记录</h3><div class="ds-row">'+
        '<button type="button" class="ds-btn" data-action="execution-expand">'+(state.executionExpanded?'还原侧栏':'展开查看')+'</button>'+
        '<button type="button" class="ds-icon" data-action="execution" aria-label="关闭执行记录">'+icon("x")+'</button></div></div><div class="ds-execution-body">'+
        (r ? tag(r.status==='Failed' && reflected?'思考已保存 · 收尾未完成':reviewedStatus(r),r.status==="Completed"?"success":"accent")+
            '<h3 class="ds-execution-task-title">'+esc(title.length>60?title.slice(0,60)+'…':title)+'</h3>'+
            (title.length>60?executionFold('title','查看完整任务','<div class="ds-execution-prose">'+esc(title)+'</div>'):"")+
            (r.status==='Failed' && reflected?'<p class="ds-execution-notice">思考成果已保存；后续处理未正常完成，不代表已整理进长期记忆。</p>':"")+
            (steps || empty("这项任务没有工具步骤。"))+
            executionFold('technical','任务技术详情','<pre class="ds-execution-raw">'+esc(JSON.stringify({error:r.task?.error,result:r.task?.result},null,2))+'</pre>') :
            empty(state.task?"正在读取执行记录…":"这段会话还没有执行记录。"))+'</div></aside>';
}

function scheduleCard(event) {
    const time = event.start_at || event.due_at;
    const date = time && new Date(time);
    const valid = date && !Number.isNaN(date.valueOf());
    return '<button type="button" class="ds-inline-event" data-event="'+attr(event.id)+'"><span class="ds-event-date">'+
        (valid?date.getMonth()+1+" 月<strong>"+date.getDate()+"</strong>":icon("calendar-days"))+
        '</span><span class="ds-grow"><strong>'+esc(event.title)+'</strong><span class="ds-muted" style="display:block">'+esc(friendly(time))+
        '</span></span>'+icon("chevron-right")+'</button>';
}

function chatPage() {
    const chat = state.chat;
    let lastDay = "";
    const rows = (chat.items || []).map(item => {
        if (item.visible===false) return "";
        if (item.kind==="task_card") return taskCard(item.task_id);
        if (item.redacted_at || item.redacted || item.scrubbed) return '<p class="ds-muted">这条记录已清理。</p>';
        if (!item.body) return "";
        const stamp = item.created_at || item.recorded_at;
        const day = stamp ? new Date(stamp).toLocaleDateString("zh-CN") : "";
        const separator = day && day!==lastDay ? '<div class="ds-date">'+esc(day)+'</div>' : "";
        if (day) lastDay = day;
        if (item.kind==="system_notice") {
            const record = item.has_execution_record && state.mode!=="pet" ?
                buttonRow('<button type="button" class="ds-btn" data-record="'+attr(item.task_id)+'">查看执行记录</button>') : "";
            const petHint = item.has_execution_record && state.mode==="pet" ?
                '<p class="ds-muted">执行记录可在主窗口查看。</p>' : "";
            return separator+'<aside class="ds-task ds-chat-notice" data-task-card="'+attr(item.task_id)+'">'+
                '<h3>系统提示</h3><p>'+esc(item.body)+'</p>'+fileAttachments(item)+petHint+record+'</aside>';
        }
        const extra = (state.mode==="pet"?[]:chat.events?.[item.task_id] || []).map(scheduleCard).join("");
        const more = item.body_truncated?'<button type="button" class="ds-link" data-message="'+attr(item.id)+'" data-offset="'+attr(item.body_offset || item.body.length)+'">继续阅读</button>':"";
        return separator+message(item.kind==="user_message" || item.kind==="user"?"user":"assistant",item.body,fileAttachments(item)+extra+more,item.task_id);
    }).join("");
    const pending = (chat.submissions || []).map(item=>message("user",item.request,
        '<div class="ds-muted">'+esc(item.state)+' <button type="button" class="ds-link" data-retry="'+attr(item.command_id)+'">'+(item.retryable?"使用原命令重试":"核查受理结果")+'</button></div>')).join("");
    const detailButton = state.mode==="pet" ? btn("","expand-chat",false,"arrow-up-right") : btn("执行记录","execution",false,"panel-right");
    return '<header class="ds-header"><div class="ds-row">'+
        (state.mode==="pet"?avatar(): '<button type="button" class="ds-icon" data-action="pet" aria-label="打开桌宠小窗">'+avatar("role",true)+'</button>')+
        '<div class="ds-session-caption">'+sessionMenu()+(state.mode==="pet"?"":'<div class="ds-muted">'+(chat.id===chat.default?"长期会话":"专项会话")+" · 与 "+esc(sender("assistant"))+'</div>')+
        '</div></div><div class="ds-header-actions">'+detailButton+'</div></header>'+
        (state.lifecycle!=="Ready"||!chat.modelReady?'<div class="ds-status">'+esc(state.status || (state.lifecycle==="Ready"?"可浏览本地记录，请在设置中配置聊天模型。":"正在准备工作室…"))+'</div>':"")+
        '<div class="ds-chat-layout"><div class="ds-chat-center"><div class="ds-thread" id="ds-thread">'+
        (chat.more?btn("加载更早记录","older"):"")+
        (rows || pending ? rows+pending : empty(chat.available?"从一句话开始吧。":"正在读取会话…"))+'</div>'+
        '<button type="button" class="ds-bottom" data-action="bottom" aria-label="回到最新消息" hidden>'+icon("arrow-down")+'</button>'+
        composer()+'</div>'+execution()+'</div>';
}

function listButton(kind,index,selected,title,sub,marker="",symbol="") {
    return '<button type="button" class="ds-list-item '+(selected?"active":"")+'" data-'+kind+'="'+index+'" aria-pressed="'+selected+'">'+
        (symbol?icon(symbol):"")+'<span class="ds-grow"><h3>'+esc(title)+'</h3>'+(sub?'<p>'+esc(sub)+'</p>':"")+'</span>'+
        (marker||icon("chevron-right"))+'</button>';
}

function pagination(key,result) {
    const offset = state.offsets[key];
    const pending = pageRequests[key];
    const failed = pageErrors[key];
    const count = result.items?.length || 0;
    if (!count && !offset && !pending && failed===undefined) return "";
    const page = position => Math.floor(position/pageSizes[key])+1;
    const status = pending ? '正在加载第 '+page(pending.offset)+' 页…' : failed!==undefined ? '第 '+page(failed)+' 页加载失败' : '本页 '+count+' 条';
    return '<nav class="ds-pagination" aria-label="列表分页" aria-busy="'+Boolean(pending)+'">'+
        '<div class="ds-page-status" aria-live="polite"><span>第 '+page(offset)+' 页</span><small>'+esc(status)+'</small></div>'+
        '<div class="ds-page-actions">'+(failed!==undefined&&!pending?btn("重试","retry-page-"+key)+
            (failed>0?btn("回到第一页","first-page-"+key):""):"")+
        btn("上一页","prev-"+key,false,"",!offset||Boolean(pending))+
        btn("下一页","next-"+key,false,"",!result.has_more||Boolean(pending))+'</div></nav>';
}

function plansPage() {
    const result = state.data.plans || {};
    const rows = result.items || [];
    const selected = rows[state.planIndex] || rows[0];
    const isSchedule = state.planTab==="upcoming";
    const caption = {upcoming:"接下来的安排",ongoing:"需要继续处理",completed:"最近完成的委托"}[state.planTab];
    const noItems = {upcoming:"近期没有日程或计时器。",ongoing:"没有需要继续处理的任务。",completed:"还没有已完成的委托。"}[state.planTab];
    const title = row => row.title || row.request || row.label || "未命名事项";
    const time = row => friendly(row.start_at || row.due_at || row.updated_at || row.created_at);
    const kind = row => isSchedule ? (row.source==="timer"?"计时器":"日程") : statusText(row.status);
    const tools = state.planTab==="completed" && selected?.tool_summary?.length ?
        '<section class="ds-plan-tools"><h3>调用的工具</h3>'+selected.tool_summary.map(tool=>pair(tool.name,tool.calls+" 次")).join("")+'</section>' : "";
    const detail = selected ? tag(kind(selected),state.planTab==="ongoing"?"warn":"accent")+
        '<h2>'+esc(title(selected))+'</h2><p>'+esc(selected.description || selected.note || selected.result?.final_response || "")+'</p>'+
        pair(isSchedule?"时间":"状态",isSchedule?time(selected):statusText(selected.status))+
        (isSchedule&&selected.reminder_at?pair("提醒时间",friendly(selected.reminder_at)):"")+
        (selected.end_at?pair("结束",friendly(selected.end_at)):"")+
        tools+
        buttonRow(btn(isSchedule?"前往聊天处理":state.planTab==="completed"?"查看来源会话":"前往聊天处理","plan-chat",false,"messages-square")) :
        empty(pageRequests.plans?"正在读取安排…":pageErrors.plans!==undefined?"读取安排失败。":noItems);
    return header("安排","查看日程和任务进度。需要新增、改期或取消时，在聊天中提出。")+
        '<div class="ds-page-body">'+tabs([["upcoming","即将到来"],["ongoing","进行中的任务"],["completed","已完成"]],"planTab")+
        '<div class="ds-split"><section><div class="ds-section-label">'+caption+'</div><div class="ds-list">'+
        rows.map((row,i)=>listButton("plan",i,row===selected,title(row),time(row),tag(kind(row)),isSchedule?"calendar-days":"check")).join("")+
        '</div>'+pagination("plans",result)+'</section><aside class="ds-detail">'+detail+'</aside></div></div>';
}

const activityTypes = {chat:"主动联系", reflection:"自主思考", review:"后台复查"};
const activityStates = {blocked:"等待核实或审查", pending:"待检查", running:"进行中", paused:"已暂停", done:"检查完成", message:"已发消息",
    quiet:"保持安静", no_message:"已检查 · 未发消息", failed:"未完成", needs_review:"结果待核实", expired:"已过期",
    invalidated:"来源已失效", ended:"已结束", cancelled:"已取消"};
const activityConditions = {ready:"可运行", disabled:"已停用", paused:"已暂停", quiet:"免打扰中", model_unavailable:"等待模型就绪"};
const activityIntents = {chat:"结合近期情况，判断是否值得主动联系你。",
    reflection:"探索这个主题，之后由角色决定是否分享。",review:"核对相关理解，必要时更新记忆。"};

function activitySelected() {
    const items=state.data.activity?.items || [];
    return items.find(item=>item.id===state.activityId) || items[0];
}

function activityPage() {
    const result=state.data.activity || {};
    const items=result.items || [];
    const selected=activitySelected();
    const pending=state.activityTab==="pending";
    const status = item => item.memory_updated ? "已更新记忆" : activityStates[item.status] || "状态待核对";
    const marker = item => tag(status(item),["failed","needs_review","paused"].includes(item.status)?"warn":"accent");
    const subtitle = item => [activityTypes[item.category],pending ?
        item.due_at ? "预计 "+friendly(item.due_at) : item.status==="pending" ? "等待合适时机" : "" :
        friendly(item.updated_at || item.created_at)].filter(Boolean).join(" · ");
    const conditions=Object.entries(result.conditions || {}).map(([kind,value]) =>
        tag(activityTypes[kind]+" · "+(activityConditions[value] || "状态待核对"),value==="ready"?"accent":"warn")).join("");
    const filters=Object.entries({all:"全部",...activityTypes}).map(([key,label]) =>
        '<button type="button" class="ds-btn" aria-pressed="'+(key===state.activityCategory)+'" data-activity-category="'+key+'">'+esc(label)+'</button>').join("");
    const list=items.map((item,index) => listButton("activity",index,item===selected,item.title,subtitle(item),marker(item),
        ({chat:"messages-square",reflection:"sparkles",review:"book-open"})[item.category])).join("");
    const detail=selected ? marker(selected)+'<h2>'+esc(selected.title)+'</h2>'+pair("类型",activityTypes[selected.category])+
        (pending && selected.due_at ? pair("预计检查",longTime(selected.due_at)) : "")+
        (selected.repeat_hours?pair("周期","每隔 "+selected.repeat_hours+" 小时") : "")+
        (!pending && selected.updated_at ? pair("最近更新",longTime(selected.updated_at)) : "")+
        (!pending && !selected.updated_at && selected.created_at ? pair("登记于",longTime(selected.created_at)) : "")+
        (selected.reason?'<section class="ds-activity-text"><h3>为什么关注</h3><p>'+esc(selected.reason)+'</p></section>':"")+
        (selected.failure_reason?'<section class="ds-activity-text"><h3>未完成原因</h3><p>'+esc(selected.failure_reason)+'</p></section>':"")+
        (pending?'<section class="ds-activity-text"><h3>准备做什么</h3><p>'+esc(activityIntents[selected.category])+'</p></section>':"")+
        (selected.reflection?'<section class="ds-activity-text"><h3>已保存的思考摘要</h3><p>'+esc(selected.reflection)+'</p></section>':"")+
        (selected.message?.text?'<section class="ds-activity-text"><h3>已发送的消息</h3><p>'+esc(selected.message.text)+'</p></section>':"")+
        (selected.memory_updated===false?'<p>这次复查没有更新记忆条目。</p>':"")+
        buttonRow((selected.source?btn("查看来源聊天","activity-source",false,"messages-square"):"")+
            (selected.message?btn("查看已发消息","activity-message",false,"messages-square"):"")+
            (selected.stop_status?btn("停止周期跟进","activity-stop"):"")+
            (selected.adjustable?btn("在聊天中调整","activity-adjust"):"")) : "";
    const emptyText=pageRequests.activity?"正在读取主动行为…":pageErrors.activity!==undefined?"读取主动行为失败。":
        pending?"没有符合条件的待处理事项。":"还没有符合条件的近期记录。";
    return header("主动行为","查看 "+sender("assistant")+" 正在关注的事、下次检查和近期结果。")+
        '<div class="ds-page-body"><div class="ds-activity-toolbar"><div class="ds-activity-conditions">'+conditions+'</div>'+
        btn("刷新","refresh-activity",false,"",Boolean(pageRequests.activity))+'</div>'+
        tabs([["pending","待处理"],["recent","最近记录"]],"activityTab")+
        '<div class="ds-activity-filters" role="group" aria-label="行为类型">'+filters+'</div>'+
        '<div class="ds-split"><section><div class="ds-list">'+(list || empty(emptyText))+'</div>'+pagination("activity",result)+
        '</section>'+(selected?'<aside class="ds-detail ds-activity-detail">'+detail+'</aside>':"")+'</div></div>';
}

function memoryPage() {
    const result = state.data.memory || {};
    const rows = result.items || [];
    const selected = rows[state.memoryIndex] || rows[0];
    const body = row => row?.draft?.content || row?.content || "";
    const title = row => body(row).length>52?body(row).slice(0,52)+"…":body(row) || "记忆";
    const kind = {facts:"事实与偏好",episodes:"共同经历",buffer:"待确认的理解"}[state.memoryTab];
    const detail = selected ? tag(kind,state.memoryTab==="buffer"?"warn":"accent")+'<h2>'+esc(title(selected))+'</h2><p>'+
        esc(body(selected))+'</p>'+(selected.draft?.reason?'<blockquote>'+esc(selected.draft.reason)+'</blockquote>':"")+
        (selected.draft?.uncertainty?pair("尚待确认",selected.draft.uncertainty):"")+
        pair("来源",origins[selected.source?.origin] || "学习记录")+pair("最近更新",friendly(selected.recorded_at))+
        (state.memoryTab==="buffer" && selected.draft?.archive_after?pair("最晚归档",longTime(selected.draft.archive_after)):"")+
        buttonRow(selected.source?.session_id || selected.draft?.quote || selected.source?.content ? btn("查看交流来源","memory-source",false,"messages-square"):"") :
        empty(pageRequests.memory?"正在查找…":pageErrors.memory!==undefined?"读取记忆失败。":state.query?"没有匹配的记忆。":"这里还没有记忆。");
    return header("记忆","浏览事实、偏好和共同经历。需要补充、更正或遗忘时，在聊天中提出。")+
        '<div class="ds-page-body">'+tabs([["facts","事实与偏好"],["episodes","共同经历"],["buffer","待确认的理解"]],"memoryTab")+
        '<div class="ds-split"><section><label class="ds-search">'+icon("search")+'<input id="ds-memory-search" aria-label="查找记忆" placeholder="查找记忆" value="'+attr(state.query)+'"></label>'+
        '<div class="ds-list">'+rows.map((row,i)=>listButton("memory",i,row===selected,title(row),kind+" · "+friendly(row.recorded_at))).join("")+
        '</div>'+pagination("memory",result)+'</section><aside class="ds-detail">'+detail+'</aside></div>'+
        '<div class="ds-subtle-note">'+(state.memoryTab==="buffer"?"这些理解仍有不确定之处，会随着后续交流继续核对。":"角色的相处方式与成长，可在设置中的「角色」查看。")+'</div></div>';
}
function workspacePluginDetails(id) {
    if (id!=="workspace" && id!=="screen") return "";
    const workspace = state.data.workspace || {};
    if (id==="screen") return '<h3>截图保存位置</h3>'+
        (workspace.active_path?'<p class="ds-workspace-path">'+esc(workspace.active_path)+'</p>':"")+
        buttonRow(btn("管理工作区","plugin-workspace",false,"folder-open"));
    if (!workspace.active_path) return '<h3>工作区目录</h3><p class="ds-muted">'+
        (workspace._error?"暂时无法读取工作区目录。":"正在读取工作区目录…")+'</p>';
    const change = workspace.saving?'<button type="button" class="ds-btn" disabled>正在保存…</button>':
        workspace.environment_override?"":btn("更改目录","workspace-pick",true);
    return '<h3>工作区目录</h3><p class="ds-workspace-path">'+esc(workspace.active_path)+'</p>'+
        '<p class="ds-muted">各角色共用。文件工具在这里读写文件，截图也保存在这里。</p>'+
        row("允许自动编辑文件","桌面任务和后台主动任务可以免确认新增、覆盖、移动或删除工作区文件。删除会直接移除文件。",
            toggle("workspace_auto_edit","允许自动编辑文件",workspace.auto_edit_enabled,
                workspace.saving || workspace.restart_required || !Number.isInteger(workspace.auto_edit_revision)))+
        (workspace.restart_required?'<div class="ds-subtle-note">重启 Deskpal 后使用新目录，原文件留在原目录。'+
            '<p class="ds-workspace-path">'+esc(workspace.configured_path)+'</p></div>':"")+
        (workspace.environment_override?'<p class="ds-muted">目录由环境设置指定，请在相应配置中更改。</p>':"")+
        buttonRow(btn("打开文件夹","workspace-open",false,"folder-open")+change);
}

function pluginPage() {
    const providers = state.data.plugins?.items || [];
    const catalog = state.data.tools?.items || [];
    const selected = providers[state.pluginIndex] || providers[0];
    const pluginIcon = id => ({schedule:"calendar-days",workspace:"folder-open",screen:"scan-line",agent:"sparkles",general:"clock"}[id] || "blocks");
    const top = header("工具与插件","查看聊天可用的工具、各插件提供的能力与页面。")+
        '<div class="ds-page-body">'+tabs([["catalog","能力目录"],["providers","插件"]],"pluginTab");
    if (state.pluginTab==="providers") {
        const detail = selected ? tag("内置")+'<h2>'+esc(selected.name)+'</h2><p>'+esc(selected.description)+'</p>'+
            workspacePluginDetails(selected.id)+
            pair("工具",(selected.tool_ids || []).length+" 项")+
            ((selected.event_sources || []).length?pair("事件源",selected.event_sources.map(event=>typeof event==="string"?event:event.name || event.id).join("、")):"")+
            (selected.page_title?pair("独立页面",selected.page_title):"")+
            buttonRow((selected.page_title?btn("打开插件页面","plugin-page",true,"arrow-up-right"):"")+btn("查看工具","plugin-tools")) : empty("尚无插件。");
        return top+'<div class="ds-split"><section class="ds-list">'+providers.map((row,i)=>listButton(
            "provider",i,row===selected,row.name,(row.tool_ids || []).length+" 项工具"+(row.page_title?" · 提供页面":""),"",pluginIcon(row.id))).join("")+
            '</section><aside class="ds-detail">'+detail+'</aside></div></div>';
    }
    const grouped = new Map();
    for (const tool of catalog) {
        const id = tool.plugin_id || "other";
        if (!grouped.has(id)) grouped.set(id,[]);
        grouped.get(id).push(tool);
    }
    const groups = [...grouped.entries()].map(([id,tools]) => {
        const name = providers.find(row=>row.id===id)?.name || "其他能力";
        return '<details data-group="'+attr(id)+'" '+(state.openGroups.has(id)?"open":"")+
            '><summary>'+esc(name)+' <span class="ds-muted">'+tools.length+' 项</span></summary>'+
            tools.map(tool=>'<button type="button" class="ds-tool-line" data-tool="'+attr(tool.id)+'"><span>'+esc(tool.display_name || tool.name)+'</span>'+icon("chevron-right")+'</button>').join("")+'</details>';
    }).join("");
    return top+'<label class="ds-filter">按插件筛选 <select id="ds-plugin-filter" aria-label="按插件筛选">'+option("all","全部插件",state.group==="all")+
        providers.map(row=>option(row.id,row.name,row.id===state.group)).join("")+'</select></label>'+
        '<div class="ds-tool-list">'+(groups || empty(pageRequests.tools?"正在读取工具…":pageErrors.tools!==undefined?"读取工具失败。":"没有符合条件的工具。"))+
        '</div>'+pagination("tools",state.data.tools || {})+'</div>';
}

const row = (title,desc,control) => '<div class="ds-setting-row"><div class="ds-setting-label">'+esc(title)+
    (desc?'<small>'+esc(desc)+'</small>':"")+'</div>'+control+'</div>';
const group = content => '<div class="ds-settings-group">'+content+'</div>';
function mobileAddresses(access) {
    // 保留上次 FRP 配置，但局域网模式不把它展示为当前手机入口。
    const addresses=[...new Set(access.addresses || [])].filter(address=>
        access.configuration?.bind!=="0.0.0.0" || address!==access.configuration?.public_origin);
    const local=addresses.find(address=>address.startsWith("http://127.0.0.1:"));
    const publicAddress=addresses.find(address=>address===access.configuration?.public_origin);
    const networks=addresses.filter(address=>address!==local && address!==publicAddress);
    const url=address=>'<code class="ds-access-url">'+esc(address)+'</code>';
    let primary="", content="";
    if(publicAddress) {
        primary=publicAddress;
        content=row("手机访问地址","公网 HTTPS · 需保持 FRP 转发运行",url(primary));
    } else if(networks.length===1) {
        primary=networks[0];
        content=row("局域网候选地址","手机与电脑需连接同一网络；VPN 或虚拟网卡地址可能无法直连",url(primary));
    } else if(networks.length>1) {
        content=row("局域网连接","展开地址列表，选择电脑 Wi-Fi 或网线网卡对应的 IPv4 地址",tag(networks.length+" 个候选地址"));
    } else {
        primary=local;
        content=row("仅本机访问","手机无法通过此地址连接电脑；请开启局域网访问，或配置 FRP 公网 HTTPS 地址",local?url(local):"");
    }
    const others=addresses.filter(address=>address!==primary);
    if(others.length) content+='<details class="ds-access-addresses"><summary>查看'+(primary?"其他":"可选")+'地址（'+others.length+'）</summary>'+
        '<p>电脑可能有 VPN、代理或虚拟机网卡，这些地址不一定能被手机访问。可运行 ipconfig 查看 Wi-Fi 或以太网的 IPv4 地址。</p>'+
        others.map(address=>row(address===local?"仅本机访问":"局域网候选地址",address===local?"仅这台电脑可用，手机请勿使用":"需与手机处于相通的网络",url(address))).join("")+'</details>';
    return content;
}
const note = (title,text,marker="") => '<div class="ds-observation"><div class="ds-row ds-between"><h3>'+esc(title)+'</h3>'+
    (marker?tag(marker):"")+'</div><p>'+esc(text)+'</p></div>';
const toggle = (key,label,checked,disabled=false) => '<input type="checkbox" class="ds-switch" data-preference="'+key+'" aria-label="'+esc(label)+'"'+(checked?" checked":"")+(disabled?" disabled":"")+'>';
const control = (key,value,label,type="text") => '<input class="ds-input" data-preference="'+key+'" type="'+type+'" value="'+attr(value)+'" aria-label="'+esc(label)+'">';
const select = (key,value,choices,label) => '<select data-preference="'+key+'" aria-label="'+esc(label)+'">'+choices.map(([id,title])=>option(id,title,id===value)).join("")+'</select>';
function imageRow(key,title,description) {
    const preview = key.startsWith("pet")?'<span class="ds-asset-pet">'+image(key,"cat")+'</span>':avatar(key,true);
    return '<div class="ds-setting-row ds-asset-row"><div class="ds-row ds-grow">'+preview+
        '<div class="ds-setting-label">'+esc(title)+'<small>'+esc(description)+'</small></div></div>'+
        '<div class="ds-asset-actions"><button type="button" class="ds-btn" data-image="'+key+'">选择图片</button>'+
        (state.data.appearance?.[key]?.asset_id?'<button type="button" class="ds-link" data-reset-image="'+key+'">恢复默认</button>':"")+'</div></div>';
}

function modelConnectionForm() {
    const model = state.data.model_connection;
    if (!model || model._error) return empty(model?"无法读取模型连接。":"正在读取模型连接…")+
        (model?buttonRow(btn("重试","reload-model-connection")):"");
    const draft = state.connectionDraft || {};
    const address = '<input class="ds-input ds-model-input" name="base_url" type="url" required maxlength="4096" aria-label="连接地址" value="'+
        attr(draft.base_url ?? model.base_url)+'"'+(model.address_locked?' readonly':'')+'>';
    const credential = '<input class="ds-input ds-model-input" name="secret" type="password" autocomplete="new-password" maxlength="1280" aria-label="API 密钥"'+
        (model.credential_locked?' disabled':model.credential_present?' placeholder="留空保留现有密钥"':'')+'>';
    const modelName = model.model?"当前模型为 "+model.model:"请填写服务提供的模型名称";
    const requiresName = model.model?"":row("模型名称",model.model_locked?"由环境配置管理":"首次配置所需",
        '<input class="ds-input ds-model-input" name="model" aria-label="模型名称" required maxlength="200" value="'+
        attr(draft.model || "")+'"'+(model.model_locked?' readonly':'')+'>');
    return '<form data-form="inline-connection"><fieldset class="ds-service-fields"'+
        (state.lifecycle!=="Ready" || state.settingsFeedback?.busy?' disabled':'')+'>'+group(
        row("连接地址",model.address_locked?"由环境配置管理":model.model?modelName:"",address)+
        row("API 密钥",model.credential_locked?"由环境配置管理":model.credential_present?"已配置，换服务地址时请填写新密钥":"保存在本机凭据库",credential)+requiresName)+
        '<div class="ds-setting-submit"><button class="ds-btn ds-primary" type="submit">保存并应用</button></div></fieldset></form>';
}

function profileControls() {
    const profiles = state.data.role_profiles;
    if (!profiles || profiles._error) return row("当前角色",profiles?"无法读取角色档案。":"正在读取角色档案…",
        profiles?btn("重试","reload-role-profiles"):"");
    const choices = (profiles.profiles || []).map(item=>option(item.id,item.name,item.id===profiles.selected_id)).join("");
    const disabled = state.lifecycle!=="Ready" || state.settingsFeedback?.busy;
    return row("当前角色","各角色使用独立的聊天和数据",
        '<div class="ds-profile-controls"><select id="ds-active-role" aria-label="切换角色"'+(disabled?' disabled':'')+'>'+choices+'</select>'+
        btn("管理角色","role-manage",false,"",disabled)+'</div>');
}

function roleManager() {
    const profiles = state.data.role_profiles;
    if (!profiles?.profiles) return;
    const selected = profiles.profiles.find(item=>item.id===profiles.selected_id) || profiles.profiles[0];
    modal("管理角色",(selected?'<label class="ds-field">角色档案<select id="ds-role-manage-target" data-modal-focus>'+profiles.profiles.map(item=>
        option(item.id,item.name+(item.id===profiles.selected_id?"（当前）":""),item.id===selected.id)).join("")+'</select></label>':"")+
        buttonRow(btn("新建角色","role-create-form",true,"plus")+(selected?btn("重命名","role-rename-form")+
        '<button type="button" class="ds-btn" data-action="role-delete-form"'+(selected.id===profiles.selected_id?' disabled title="请先切换到其他角色"':'')+'>删除角色</button>':"")),"ds-session-dialog");
}

function roleForm(action) {
    const choices = state.data.role_profiles?.profiles || [];
    const selected = choices.find(item=>item.id===$("#ds-role-manage-target")?.value);
    if(action!=="role-create" && !selected) return;
    const title = {"role-create":"新建角色","role-rename":"重命名角色","role-delete":"删除角色"}[action];
    const id = '<input type="hidden" name="id" value="'+attr(selected?.id)+'">';
    const body = action==="role-delete"?'<p class="ds-session-delete-prompt">删除「<strong>'+esc(selected.name)+
        '</strong>」及其档案数据？</p><label><input type="checkbox" name="confirmed" required data-modal-focus> 确认删除</label>':
        field("name","角色名称",action==="role-rename"?selected.name:"","text",'required maxlength="120" data-modal-focus');
    modal(title,form(action,id+body,action==="role-delete"?"删除角色":"保存"),"ds-session-dialog");
}

function settingsContent() {
    const p = state.prefs;
    const policy = state.data.policy || {};
    const quiet = policy.quiet || {};
    const role = state.data.role || {};
    const card = role.character_card;
    const roleName = sender("assistant");
    switch (state.setting) {
    case "proactive": {
        const reflection = state.data.reflection;
        if (!reflection || reflection._error) return '<h2>主动行为</h2>'+empty(reflection?"读取自主思考设置失败。":"正在读取自主思考设置…")+
            (reflection?buttonRow(btn("重试","reload-reflection")):"");
        const prefs = state.reflectionDraft || reflection;
        const number = (key, label, max) => '<input class="ds-input" type="number" min="1" max="'+max+
            '" step="1" required name="'+key+'" aria-label="'+esc(label)+'" value="'+attr(prefs[key])+'">';
        return '<h2>主动行为</h2><form data-form="reflection-settings-save">'+group(
            row("开启自由思考","空闲时由角色自主选择主题",'<input class="ds-switch" type="checkbox" name="free_enabled" aria-label="开启自由思考"'+(prefs.free_enabled?" checked":"")+'>')+
            row("自由思考间隔（小时）","从上一次自主思考起算，更改间隔后重新计时",number("interval_hours","自由思考间隔（小时）",168))+
            row("24 小时内自主思考次数上限","自由思考和已安排的继续思考共用此上限",number("daily_limit","24 小时内自主思考次数上限",24)))+
            '<div class="ds-detail-footer"><button type="submit" class="ds-btn ds-primary">保存</button></div></form>';
    }
    case "mobile": {
        const access=state.data.mobile || {}, config=state.mobileDraft || access.configuration || {};
        return '<h2>手机访问</h2>'+group(
            row("访问状态","手机与桌面共用当前角色和后台",tag(access.enabled?"已开启":"已关闭"))+
            '<form data-form="mobile-config">'+
            row("连接范围","FRP 转发选仅本机；同一 Wi-Fi 直连选局域网",'<select name="bind" aria-label="手机连接范围">'+
                option("127.0.0.1","仅本机 / FRP",config.bind!=="0.0.0.0")+option("0.0.0.0","局域网",config.bind==="0.0.0.0")+'</select>')+
            row("监听端口",config.bind==="0.0.0.0"?"手机访问局域网地址时使用此端口":"保持与 FRP 的本地端口一致",'<input class="ds-input" aria-label="手机访问端口" name="port" inputmode="numeric" pattern="[0-9]{4,5}" required value="'+attr(config.port || 8765)+'">')+
            (config.bind==="0.0.0.0"?'<input type="hidden" name="public_origin" value="'+attr(config.public_origin || "")+'">':
                row("公网 HTTPS 地址","填写 FRP 实际提供的完整域名及外部端口",'<input class="ds-input" aria-label="公网 HTTPS 地址" name="public_origin" type="url" placeholder="https://你的地址" value="'+attr(config.public_origin || "")+'">'))+
            '<div class="ds-editor-foot"><button class="ds-btn ds-primary" type="submit">开启 / 应用配置</button>'+btn("关闭访问","mobile-disable")+'</div></form>')+
            (access.error?note("访问状态",access.error):"")+
            (access.enabled?group(mobileAddresses(access)+row("连接新设备","配对码五分钟内有效，只能使用一次",btn("生成配对码","mobile-pair")))+
                (access.pairing?note("一次性配对码",access.pairing.code+"\n请在五分钟内输入到手机页面。", "仅向自己的设备提供"):""):"")+
            '<h3>已授权设备</h3>'+group((access.devices || []).map(device=>row(device.name,"授权有效至 "+friendly(new Date(device.expires*1000).toISOString()),
                '<button class="ds-btn" data-revoke-device="'+attr(device.id)+'">撤销访问</button>')).join("") || empty("还没有配对设备。"))+
            '<div class="ds-observation ds-access-guide"><h3>使用说明</h3>'+
            '<p>电脑上的 Deskpal 需要保持运行。公网访问请配置 HTTPS；局域网 HTTP 仅用于可信网络。手机具有你的聊天与任务操作权限，工具仍按原规则请求确认。</p>'+
            '<details><summary>Sakura FRP 配置步骤</summary><ol>'+
            '<li>本页连接范围选“仅本机 / FRP”，监听端口例如 <code>8765</code>。</li>'+
            '<li>Sakura 创建 TCP 隧道，本地地址填 <code>127.0.0.1</code>，本地端口填 <code>8765</code>（与本页一致）。</li>'+
            '<li>开启 Sakura 的“自动 HTTPS”，然后重启隧道。需要有效证书；只在网址前加 https:// 不会自动启用 HTTPS。</li>'+
            '<li>将 Sakura 提供的完整域名和外部端口填到本页“公网 HTTPS 地址”，格式为 <code>https://完整域名:40333</code>，点击“开启 / 应用配置”。地址需使用你实际获得的域名和端口，不能带路径。</li>'+
            '<li>手机浏览器打开同一个 HTTPS 地址，在电脑点击“生成配对码”，输入手机页面完成连接。</li></ol>'+
            '<p>本地端口（如 8765）与外部端口（如 40333）可以不同。“公网 HTTPS 地址”用于允许实际访问地址，不会申请域名或开启 HTTPS。代理需保留原始 Host，Deskpal 与 FRP 均需持续运行。</p>'+
            '<p>若出现 Sakura 的“501 Not Implemented #83”，表示 HTTP 访问被拦截。请检查自动 HTTPS 是否开启并已重启隧道，再使用 https:// 地址访问。</p></details></div>';
    }
    case "role":
        return '<h2>角色</h2>'+group(profileControls()+
            row("角色的名字","聊天中显示的称呼",control("character_display_name",roleName,"角色的名字"))+
            row("如何称呼你","你的消息旁显示的名字",control("user_display_name",sender("user"),"如何称呼你")))+
            '<h3>聊天头像</h3>'+group(imageRow("role","角色头像","显示在角色消息和聊天标题旁")+imageRow("user","我的头像","显示在我发送的消息旁"))+
            group('<div class="ds-editor"><label for="ds-character">角色卡</label><textarea id="ds-character" '+(card?"":"disabled")+'>'+
                esc(state.draftCard ?? card?.text ?? "")+'</textarea><div class="ds-editor-foot">'+btn("重新读取","reset-card")+btn("保存角色卡","save-card",true)+'</div></div>')+
            '<h3>在交流中慢慢形成</h3>'+
            note("相处方式",(role.habits || []).map(item=>item.content).filter(Boolean).join("\n") || "还没有形成长期相处习惯。","自动学习")+
            note("当前情绪",role.current_emotion?.description_intensity || "目前没有需要保留的情绪状态。");
    case "model":
        return '<h2>模型连接</h2>'+modelConnectionForm();
    case "appearance": {
        const petSlots=[["pet","普通"],["pet_thinking","思考"],["pet_focused","专注"],["pet_pleased","愉悦"],["pet_alert","提示"]];
        const petKey=state.petSlot || "pet";
        const startup=state.data.startup;
        const startupNote=!startup?"正在读取 Windows 启动设置…":startup._error?"暂时无法读取 Windows 启动设置":
            startup.supported?"登录 Windows 后在后台启动，可从系统托盘打开主窗口":"仅在 Windows 桌面应用中可用";
        return '<h2>桌宠与外观</h2>'+group(row("显示桌宠","在桌面显示当前桌宠形象",toggle("pet_visible","显示桌宠",p.pet_visible))+
            row("表情槽位","每次为当前槽位选择一张图片，预览后点击保存应用",'<select id="ds-pet-slot" aria-label="桌宠表情槽位">'+petSlots.map(([id,title])=>option(id,title,id===petKey)).join("")+'</select>')+
            imageRow(petKey,"桌宠形象 · "+petSlots.find(([id])=>id===petKey)[1],"只修改当前角色的这个槽位，与聊天头像独立")+
            row("桌宠大小","调整桌宠的显示比例",'<div class="ds-row"><input type="range" min="60" max="160" value="'+
                Math.round((p.pet_scale || 1)*100)+'" aria-label="桌宠大小" data-preference="pet_scale"><span id="ds-size-label">'+Math.round((p.pet_scale || 1)*100)+'%</span></div>')+
            row("桌宠对话小窗","单击桌宠即可开始聊天",btn("预览小窗","pet",false,"panel-right")))+
            group(row("开机自启动",startupNote,toggle("start_at_login","开机自启动",startup?.enabled,!startup?.supported))+
            row("界面主题","默认使用清透浅色",select("theme",p.theme,[["light","清透浅色"],["auto","跟随系统"],["dark","深色"]],"界面主题"))+
            row("内容间距","调整阅读的疏密程度",select("density",p.density,[["comfortable","舒适"],["compact","紧凑"]],"内容间距"))+
            row("桌宠置顶","保持在其他窗口上方",toggle("pet_on_top","桌宠置顶",p.pet_on_top)))+
            '<div class="ds-observation ds-pet-guide"><h3>图片建议与要求</h3>'+
            '<p>建议使用透明背景 PNG、1:1 正方形画布，尺寸 512 × 512 或 1024 × 1024 像素。角色完整居中，四周留白；各张保持相同画布尺寸、角色大小、位置与脚底基线，只改变表情，切换时更稳定。图片按比例完整显示，非正方形也可使用。</p>'+
            '<p><strong>普通</strong>：日常默认；<strong>思考</strong>：正在思考；<strong>专注</strong>：专注处理；<strong>愉悦</strong>：轻松开心；<strong>提示</strong>：需要留意。</p>'+
            '<p>可以先只设置“普通”，其余四张按需分别选择。未配置的表情会使用自定义普通形象；没有可用自定义图片时使用内置小机器人。每个槽位单独保存或恢复默认，不会一次上传五张。</p>'+
            '<p>支持静态 PNG / JPEG，不支持 GIF、动画或精灵图切帧；每张不超过 5 MiB、宽高均不超过 2048 像素，不能全透明。五个自定义槽位合计不超过 800 万像素、20 MiB；建议一套五张均使用 1024 × 1024 或更小尺寸。JPEG 不支持透明背景，通常会显示背景色。</p>'+
            '<p>图片只在本机导入并托管，不会通过本操作发送给模型。桌宠形象和表情按角色档案独立保存，切换角色不会共用你的自定义图片；新角色默认使用内置小机器人。</p></div>';
    }
    case "notifications": {
        const asTime = n => String(Math.floor((n||0)/60)).padStart(2,"0")+":"+String((n||0)%60).padStart(2,"0");
        return '<h2>通知</h2>'+group(row("桌面通知","提醒到达时显示桌面通知",toggle("notifications_enabled","桌面通知",p.notifications_enabled))+
            row("安静时段","在指定时间减少打扰",toggle("quiet_enabled","安静时段",quiet.quiet_start!==quiet.quiet_end))+
            row("开始时间","每天",control("quiet_start",asTime(quiet.quiet_start),"安静时段开始","time"))+
            row("结束时间","次日或当天",control("quiet_end",asTime(quiet.quiet_end),"安静时段结束","time"))+
            row("定时提醒可突破免打扰","关闭时，到期提醒留在安排中",toggle("reminder_bypass","定时提醒可突破免打扰",quiet.reminder_bypass))+
            row("关闭主窗口后留在托盘","保持桌宠和后台可用",toggle("close_to_tray","关闭主窗口后留在托盘",p.close_to_tray)))+
            note("临时的需要，可以直接聊","“我想专心一会儿，晚点再聊。”\n一次性的要求会在交流中处理。");
    }
    case "data":
        if (state.lifecycle==="CleanupBlocked") return '<h2>数据与隐私</h2>'+group(
            row("隐私清理待完成","等待清理完成后可以继续使用应用。",btn("重试清理","cleanup",true)));
        return '<h2>数据与隐私</h2>'+group(
            row("当前角色的数据","聊天、记忆、人格和安排",btn("导出备份","backup",false,"download",!state.data.role_profiles?.selected_id))+
            row("恢复备份","从已有备份恢复角色数据",btn("选择备份","restore"))+
            row("聊天记录","按会话选择要清理的记录",btn("管理记录","clear-history")))+
            note("聊天记录与记忆分别管理","清空某个会话时，清除该会话的聊天记录和工作上下文。已经形成的长期记忆，可在记忆页查看，需要遗忘时在聊天中提出。");
    }
}

function settingsPage() {
    const nav = Object.entries(settings).map(([key,label])=>'<button type="button" class="'+(state.setting===key?"active":"")+
        '" data-setting="'+key+'">'+esc(label)+'</button>').join("");
    const feedback = state.settingsFeedback;
    const status = feedback?.setting===state.setting && feedback.text?
        '<p class="ds-settings-feedback '+(feedback.error?"ds-error":"ds-muted")+'" role="status">'+esc(feedback.text)+'</p>':"";
    return header("设置")+'<div class="ds-settings-body"><nav class="ds-setting-nav" aria-label="设置分类">'+
        nav+'</nav><section class="ds-setting-content">'+status+settingsContent()+'</section></div>';
}

function render(options={}) {
    if(executionDrag && !options.reset){queuedRender=options;return;}
    if(executionDrag){executionDrag=null;queuedRender=null;root.classList.remove('ds-execution-dragging');}
    if(composing && state.page==="chat" && !options.reset) {queuedRender=options;return;}
    const thread = $("#ds-thread");
    const executionScroll=$(".ds-execution-body")?.scrollTop || 0;
    const view = {top:thread?.scrollTop || 0, height:thread?.scrollHeight || 0, scroll:main.scrollTop,
        stick:!thread || thread.scrollHeight-thread.clientHeight-thread.scrollTop<96};
    const active = document.activeElement;
    const secret = state.page==="settings" && state.setting==="model" && state.lifecycle==="Ready" && !state.settingsFeedback?.busy
        ? main.querySelector('[data-form="inline-connection"] [name="secret"]')?.value : undefined;
    const editable = active && main.contains(active) && active.matches("input, textarea, [data-execution-resize]");
    const focus = editable ? {id:active.id,name:active.name,key:active.dataset.preference,start:active.selectionStart,end:active.selectionEnd,
        scrollTop:active.scrollTop} : null;
    main.classList.toggle("ds-chat-page",state.page==="chat" && ["main","pet"].includes(state.mode));
    root.dataset.mode = state.mode;
    root.dataset.theme = state.prefs.theme==="dark" || state.prefs.theme==="auto" && matchMedia("(prefers-color-scheme: dark)").matches ? "dark":"light";
    root.dataset.density = state.prefs.density || "comfortable";
    root.querySelectorAll(".ds-nav [data-page]").forEach(button=>{
        button.classList.toggle("active",button.dataset.page===state.page);
        if (button.dataset.page===state.page) button.setAttribute("aria-current","page");
        else button.removeAttribute("aria-current");
    });
    main.innerHTML = ["maintenance","profiles"].includes(state.mode) ? servicePage() :
        ({chat:chatPage,plans:plansPage,activity:activityPage,memory:memoryPage,plugins:pluginPage,settings:settingsPage})[state.page]();
    const credential = main.querySelector('[data-form="inline-connection"] [name="secret"]');
    if (secret && credential && !credential.disabled) credential.value=secret;
    if (!options.reset && !options.locate) main.scrollTop=view.scroll;
    if (focus && !options.reset) {
        const next = focus.id ? document.getElementById(focus.id) : [...main.querySelectorAll("input, textarea")].find(el=>focus.key?el.dataset.preference===focus.key:focus.name && el.name===focus.name);
        if (next && !next.disabled) {
            next.focus({preventScroll:true});
            if (focus.start!==null && focus.start!==undefined) next.setSelectionRange(focus.start,focus.end);
            next.scrollTop=focus.scrollTop;
        }
    }
    const updated = $("#ds-thread");
    if (updated) {
        const bottom = () => $(".ds-bottom").hidden=updated.scrollHeight-updated.clientHeight-updated.scrollTop<120;
        if (options.prepend) updated.scrollTop=view.top+updated.scrollHeight-view.height;
        else if (view.stick || options.reset) updated.scrollTop=updated.scrollHeight;
        else updated.scrollTop=view.top;
        updated.addEventListener("scroll",bottom);
        bottom();
        if (options.locate) {
            const card=[...updated.querySelectorAll("[data-task-card]")].find(row=>row.dataset.taskCard===options.locate);
            const message=card || [...updated.querySelectorAll("[data-message-task]")].find(row=>row.dataset.messageTask===options.locate);
            message?.scrollIntoView({block:"nearest"});
        }
    }
    resizeComposer($( '[data-form="message"] textarea' ));
    const executionBody=$(".ds-execution-body");
    if(executionBody && !options.reset && !options.executionReset)executionBody.scrollTop=executionScroll;
    applyExecutionLayout();
}

function executionLimits() {
    const available=$(".ds-chat-layout")?.clientWidth || main.clientWidth;
    const drawer=available<820;
    return {available,drawer,max:drawer?720:Math.max(340,Math.min(720,available-480))};
}

function applyExecutionLayout() {
    const {available,drawer,max}=executionLimits();
    root.dataset.executionOverlay=String(drawer);
    root.dataset.executionExpanded=String(state.executionExpanded);
    const width=drawer?Math.min(available,Math.max(420,state.executionWidth)):Math.min(state.executionWidth,max);
    root.style.setProperty('--ds-execution-width',Math.max(0,Math.round(width))+'px');
    const handle=$('[data-execution-resize]');
    if(handle){handle.setAttribute('aria-valuenow',String(Math.min(state.executionWidth,max)));handle.setAttribute('aria-valuemax',String(max));}
}

function saveExecutionWidth(value) {
    const width=Math.round(Math.max(340,Math.min(720,value)));
    state.executionWidth=width;
    state.prefs.execution_width=width;
    applyExecutionLayout();
    send('preference',{key:'execution_width',value:width});
}

root.addEventListener('pointerdown',event=>{
    const handle=event.target.closest('[data-execution-resize]');
    if(!handle || event.button!==0 || executionLimits().drawer || state.executionExpanded)return;
    event.preventDefault();
    handle.focus({preventScroll:true});
    executionDrag={pointer:event.pointerId,start:event.clientX,width:$('.ds-execution').getBoundingClientRect().width,original:state.executionWidth};
    handle.setPointerCapture(event.pointerId);
    root.classList.add('ds-execution-dragging');
});
root.addEventListener('pointermove',event=>{
    if(!executionDrag || event.pointerId!==executionDrag.pointer)return;
    const {max}=executionLimits();
    state.executionWidth=Math.round(Math.max(340,Math.min(max,executionDrag.width+executionDrag.start-event.clientX)));
    applyExecutionLayout();
});
function endExecutionDrag(event) {
    if(!executionDrag || event.pointerId!==executionDrag.pointer)return;
    const value=event.type==='pointercancel'?executionDrag.original:state.executionWidth;
    executionDrag=null;
    root.classList.remove('ds-execution-dragging');
    if(event.type==='pointercancel'){state.executionWidth=value;applyExecutionLayout();}
    else saveExecutionWidth(value);
    if(queuedRender){const pending=queuedRender;queuedRender=null;render(pending);}
}
root.addEventListener('pointerup',endExecutionDrag);
root.addEventListener('pointercancel',endExecutionDrag);
root.addEventListener('lostpointercapture',event=>{
    if(executionDrag && event.pointerId===executionDrag.pointer)endExecutionDrag({pointerId:event.pointerId,type:'pointercancel'});
});
root.addEventListener('dblclick',event=>{if(event.target.closest('[data-execution-resize]'))saveExecutionWidth(420);});
new ResizeObserver(applyExecutionLayout).observe(main);

function resizeComposer(input) {
    if(!input) return;
    const compact=state.mode==="pet";
    const maximum=compact?150:240;
    input.style.height="auto";
    input.style.height=Math.min(input.scrollHeight,maximum)+"px";
    input.style.overflowY=input.scrollHeight>maximum?"auto":"hidden";
}

function readPage() {
    switch(state.page) {
    case "plans": readList("plans"); break;
    case "activity": readList("activity"); break;
    case "memory": readList("memory"); break;
    case "plugins":
        send("load",{key:"plugins"});
        if(state.pluginTab==="catalog") readList("tools");
        else send("load",{key:"workspace"});
        break;
    case "settings":
        if(state.lifecycle!=="Ready") break;
        if(state.setting==="role") send("load",{key:"role"});
        if(["role","data"].includes(state.setting)) send("load",{key:"role_profiles"});
        if(state.setting==="model") send("load",{key:"model_connection"});
        if(state.setting==="appearance") send("load",{key:"startup"});
        if(state.setting==="notifications") send("load",{key:"policy"});
        if(state.setting==="proactive") send("load",{key:"reflection"});
        if(state.setting==="mobile") send("load",{key:"mobile"});
        break;
    }
}

let serial = 0;
function resetList(key) {
    delete pageRequests[key];
    delete pageErrors[key];
    state.offsets[key]=0;
    delete state.data[key];
    if(key==="plans") state.planIndex=0;
    if(key==="activity") state.activityId="";
    if(key==="memory") state.memoryIndex=0;
}

function readList(key, offset=state.offsets[key]) {
    const request = {key, offset, limit:pageSizes[key], request:++serial};
    if (key==="plans") request.tab=state.planTab;
    if (key==="activity") {request.tab=state.activityTab; request.category=state.activityCategory;}
    if (key==="memory") { request.tab=state.memoryTab; request.query=state.query; }
    if (key==="tools") request.group=state.group;
    pageRequests[key]=request;
    delete pageErrors[key];
    render();
    send("load",request);
}

function navigate(page,setting) {
    if (state.mode==="pet" || !(["chat","plans","activity","memory","plugins","settings"].includes(page))) return;
    state.page=page;
    if (settings[setting]) state.setting=setting;
    state.menu=false;
    if (page!=="chat") {state.execution=false;state.executionExpanded=false;}
    closeModal();
    send("route",{page,setting:state.setting});
    render({reset:true});
    readPage();
}

function planSelected() {
    const rows=state.data.plans?.items || [];
    return rows[state.planIndex] || rows[0];
}
function memorySelected() {
    const rows=state.data.memory?.items || [];
    return rows[state.memoryIndex] || rows[0];
}
function providerSelected() {
    const rows=state.data.plugins?.items || [];
    return rows[state.pluginIndex] || rows[0];
}
function pluginModal(data) {
    if(data.content?.kind==="qq_chat") return qqPluginModal(data);
    modal(data.title || providerSelected()?.page_title || "插件页面",'<div class="ds-section-label">最近到期记录</div>'+
        (data.switches || []).map(control=>'<label class="ds-setting-row ds-plugin-filter"><span>'+esc(control.label)+
            '</span><input type="checkbox" class="ds-switch" data-option="'+attr(control.key)+'" data-plugin="'+attr(data.plugin_id)+
            '" data-revision="'+attr(control.revision)+'" '+(control.value?"checked":"")+'></label>').join("")+
        '<div class="ds-list">'+((data.rows || []).map(item=>row(item.title,item.text || "",'<span class="ds-muted">'+esc(friendly(item.occurred_at))+'</span>')).join("") ||
        empty("还没有符合条件的记录。"))+'</div>');
}

function qqPluginModal(data) {
    const page=data.content, c=page.config;
    state.qqRevision=page.revision; state.qqPaused=c.paused;
    const check=(name,label,value)=>'<label class="ds-setting-row"><span>'+esc(label)+'</span><input class="ds-switch" type="checkbox" name="'+name+'" '+(value?'checked':'')+'></label>';
    const fields='<input type="hidden" name="expected_revision" value="'+attr(page.revision)+'">'+
        check("enabled","启用 QQ 私聊与群聊",c.enabled)+
        check("allow_proactive","允许角色主动跟进已授权会话（不添加好友或群）",c.allow_proactive)+
        check('direct_call_cooldown','同群被 @ / 引用回复时，至少间隔10秒再启动新任务',c.direct_call_cooldown !== false)+
        field("endpoint","NapCat HTTP API",c.endpoint,"url",'required')+
        field("account_id","绑定 QQ 号码（首次可留空，连接后显示实际账号）",c.account_id)+
        field("token","OneBot Token（留空保留）","","password",'autocomplete="new-password"')+
        field("event_port","本机事件回调端口（1024–65535）",c.event_port,"text",'inputmode="numeric" pattern="[0-9]{4,5}" maxlength="5" required')+
        field("event_secret","事件签名密钥（填入 NapCat HTTP 客户端 Token；至少16字符，留空保留）","","password",'autocomplete="new-password"')+
        field("private_ids","允许私聊的 QQ 号，逗号分隔；* 明确允许全部来信",c.private_ids.join(","))+
        field("group_ids","允许群聊的群号，逗号分隔；* 明确允许全部群",c.group_ids.join(","))+
        '<label class="ds-field">群聊何时交给模型<select name="group_mode" class="ds-input"><option value="mention" '+(c.group_mode==="mention"?'selected':'')+'>被 @ 或引用回复角色时</option><option value="all" '+(c.group_mode==="all"?'selected':'')+'>全部文字消息（会增加模型调用）</option></select></label>'+
        '<label class="ds-field">普通群聊思考间隔<select name="group_interval_seconds" class="ds-input">'+[[30,'30 秒'],[60,'1 分钟'],[180,'3 分钟']].map(([seconds,label])=>option(seconds,label,seconds===(c.group_interval_seconds || 60))).join('')+'</select></label>'+
        '<p class="ds-muted">普通消息先合并10秒，再遵守群聊间隔；被 @ 或引用回复先合并2秒，可突破普通冷却。关闭直接呼叫限频后仍保留2秒合并。无新消息不调用模型，是否发言由模型决定。间隔限制任务启动，不限制任务内的工具和整理调用。</p>';
    const status=!c.enabled?'未启用':!page.connected?'未连接':c.paused?'已暂停':'事件接收已开启（账号已核对）';
    const controls=buttonRow(btn(c.paused?'恢复 QQ':'暂停 QQ','qq-toggle')+btn('刷新记录','qq-refresh'));
    const records=(page.records || []).map(item=>row((item.direction==='out'?'已发送 · ':'收到 · ')+item.speaker_name+
        (String(item.speaker_id || '').startsWith('qq:anonymous:')?'':'（'+String(item.speaker_id || '').replace(/^qq:/,'')+'）'),
        item.content,'<span class="ds-muted">'+esc(item.thread)+' · '+esc(friendly(item.created_at))+'</span>')).join('');
    const blocked=(page.blocked || []).map(item=>row(item.state==='unknown'?'发送结果未知，已停止重发':'发送未完成',
        item.content+' · '+item.error,'')).join('');
    const work=(page.work || []).map(item=>row(({queued:'排队中',running:'处理中',completed:'已处理',blocked:'未继续执行'})[item.state] || '状态待核对',
        item.error || '', '<span class="ds-muted">'+esc(friendly(item.created_at))+'</span>')).join('');
    const memories=(page.memories || []).map(item=>row(({fact:'人物信息',impression:'角色印象',episode:'共同经历',agreement:'相处约定'})[item.kind] || '社交记忆',
        item.content+' · '+(item.status==='pending'?'待确认':'已采用'),
        '<span class="ds-muted">'+esc(item.uncertainty || item.reason || '')+'</span>')).join('');
    const experiences=(page.experiences || []).map(item=>row(item.state==='received'?'角色经历已交给主体':'角色经历等待交给主体',
        item.state==='received'?'接收成功；是否形成长期记忆由主体后续学习决定。':item.error || '材料已保存，后台将继续投递。','')).join('');
    const followups=(page.followups || []).map(item=>row(item.mode==='chat'?'后续聊天':'内部复查',item.goal,
        '<span class="ds-muted">'+esc(friendly(item.due_at))+' · '+(item.state==='running'?'处理中':'等待检查')+'</span>')).join('');
    modal('QQ 聊天', '<p><strong>'+esc(status)+'</strong> '+esc(c.nickname || '')+' '+esc(c.account_id || '')+'</p>'+
        (data.command_error || page.error?'<p class="ds-notice">'+esc(data.command_error || page.error)+'</p>':'')+
        controls+'<details '+(!c.enabled || !page.connected?'open':'')+'><summary>连接与授权范围</summary>'+form('qq-config',fields,'保存并应用')+'</details>'+
        (!page.model_ready?'<p class="ds-notice">当前真实模型尚未就绪，来信会保留，但暂不触发模型处理。请先在设置中配置模型。</p>':'')+
        '<div class="ds-section-label">NapCat 配置说明</div><p class="ds-muted">'+esc(page.instructions)+'</p>'+row('事件上报 URL',page.callback,'')+
        '<p class="ds-muted">角色可以读取主体相关记忆和人格，是否适合对当前联系人透露由模型判断。人物约定保留在插件，重要经历以角色视角交给主体学习。主动聊天需要上方单独许可，不处理好友/入群申请。凭据不进入聊天备份。</p>'+
        (memories?'<div class="ds-section-label">人物认知与相处约定</div><div class="ds-list">'+memories+'</div>':'')+
        (experiences?'<div class="ds-section-label">分享给主体的角色经历</div><div class="ds-list">'+experiences+'</div>':'')+
        (followups?'<div class="ds-section-label">后续跟进</div><div class="ds-list">'+followups+'</div>':'')+
        (blocked?'<div class="ds-section-label">需要核对的发送</div><div class="ds-list">'+blocked+'</div>':'')+
        (work?'<div class="ds-section-label">最近处理</div><div class="ds-list">'+work+'</div>':'')+
        '<div class="ds-section-label">最近文字记录</div><div class="ds-list">'+(records || empty('还没有已授权会话的记录。'))+'</div>');
}

function dispatchAction(action) {
    switch(action) {
    case 'new-topic': selectReplyTarget('');return;
    case "qq-refresh": send('plugin-page',{id:'qq'}); return;
    case "qq-toggle": send('plugin-command',{id:'qq',operation:'pause',parameters:{paused:!state.qqPaused,expected_revision:state.qqRevision}}); return;
    case "mobile-pair": send("mobile",{operation:"mobile_pair"}); return;
    case "mobile-disable": send("mobile",{operation:"mobile_disable"}); return;
    case "close-modal": closeModal(); return;
    case "session-menu":
        setSessionMenu(!state.menu);
        return;
    case "new-session": modal("新建专项会话",sessionNameForm(false),"ds-session-dialog"); return;
    case "manage-session":
        if (state.chat.id && state.chat.id!==state.chat.default && state.chat.title) {
            managedSession={id:state.chat.id,title:state.chat.title,archived:!!state.chat.sessionArchived};
            showSessionManagement();
        }
        return;
    case "back-to-session-management": if(managedSession) showSessionManagement(); return;
    case "delete-session":
        if(managedSession) modal("删除专项会话",'<p class="ds-session-delete-prompt">删除「<strong>'+esc(managedSession.title)+
            '</strong>」及其中的聊天记录？</p><div class="ds-session-dialog-actions">'+
            '<button type="button" class="ds-btn" data-action="back-to-session-management" data-modal-focus>取消</button>'+
            '<button type="button" class="ds-btn ds-session-danger" data-action="confirm-delete">确认删除</button></div>',"ds-session-dialog");
        return;
    case "archive-session":
        if(managedSession) send("archive-session",{id:managedSession.id,archived:!managedSession.archived});
        closeModal(); return;
    case "confirm-delete":
        if(managedSession) send("delete-session",{id:managedSession.id});
        closeModal(); return;
    case "more-sessions": case "archived-sessions": case "older": case "expand-chat": case "pet":
        send(action); return;
    case "bottom":
        if (state.chat.history) send("latest");
        else $("#ds-thread").scrollTop=$("#ds-thread").scrollHeight;
        return;
    case "execution":
        state.execution=!state.execution;
        if (state.execution) send("records");
        else { executionDrag=null;queuedRender=null;root.classList.remove('ds-execution-dragging');state.task="";state.executionExpanded=false;state.executionDetails.clear();send("close-records"); }
        render(); return;
    case "execution-expand": state.executionExpanded=!state.executionExpanded;render();return;
    case "plan-chat": {
        const row=planSelected();
        if(row) send("plan-chat",{id:row.id, tab:state.planTab});
        return;
    }
    case "activity-source": case "activity-message": case "activity-adjust": case "activity-stop": {
        const item=activitySelected();
        if(action==="activity-stop") {
            if(item?.stop_status) modal("停止周期跟进",'<p>停止安排后续周期，保留已有记录。</p>'+buttonRow(btn("确认停止","activity-confirm-stop",true)));
            return;
        }
        if(item) send(action,{id:item.id});
        return;
    }
    case "activity-confirm-stop": {
        const item=activitySelected();
        if(item?.stop_status) {
            send("activity-stop",{id:item.id});
        }
        closeModal();return;
    }
    case "refresh-activity":
        if(!pageRequests.activity) readList("activity");
        return;
    case "memory-source": {
        const item=memorySelected();
        if(item) modal("交流来源",'<div class="ds-muted">'+esc(friendly(item.source?.created_at || item.recorded_at))+'</div>'+
            '<div style="margin-top:22px">'+message(item.source?.speaker_kind==='character'?'assistant':'user',item.draft?.quote || item.source?.content || "没有保留原文摘录。")+'</div>'+
            (item.source?.origin==='plugin_experience' && item.source?.channel==='qq'?'<p class="ds-muted">这是角色在 QQ 中的经历概括，不是桌面聊天原文。</p>':
             item.source?.session_id && !String(item.source.session_id).startsWith('plugin:')?buttonRow(btn("前往会话","memory-chat",true)):""));
        return;
    }
    case "memory-chat": {
        const item=memorySelected();
        if(item) send("memory-chat",{id:item.id});
        return;
    }
    case "plugin-page": {const plugin=providerSelected(); if(plugin) send("plugin-page",{id:plugin.id}); return;}
    case "workspace-open": case "workspace-pick": send(action); return;
    case "reload-reflection": send("load",{key:"reflection"}); return;
    case "plugin-workspace": {
        const index=(state.data.plugins?.items || []).findIndex(item=>item.id==="workspace");
        if(index>=0){state.pluginIndex=index;render();}
        return;
    }
    case "plugin-tools": {
        const plugin=providerSelected();
        if (plugin) {
            state.group=plugin.id; state.pluginTab="catalog"; resetList("tools"); state.openGroups.clear(); readList("tools");
        }
        return;
    }
    case "save-card": {
        const text=$("#ds-character")?.value || "";
        if(text.trim()) send("save-card",{text});
        return;
    }
    case "reset-card":
        state.draftCard=null; send("role-reverted"); send("load",{key:"role"}); render(); return;
    case "reload-model-connection": send("load",{key:"model_connection"}); return;
    case "reload-role-profiles": send("load",{key:"role_profiles"}); return;
    case "role-manage": roleManager(); return;
    case "role-create-form": case "role-rename-form": case "role-delete-form":
        roleForm(action.replace("-form",""));return;
    case "restore": modal("恢复角色备份",form("restore",
        field("name","恢复后的角色名称","","text",'required maxlength="120" data-modal-focus'),"选择备份"),"ds-session-dialog");return;
    case "backup": case "cleanup":
        send(action); return;
    case "asset-save": case "asset-discard":
        overlay.querySelector(".ds-preview-image")?.remove();
        send(action); closeModal(); return;
    case "clear-history":
        modal("管理聊天记录",'<p class="ds-muted">清理记录后保留会话入口，长期记忆可在记忆页查看。</p>'+
            form("clear-history",'<label class="ds-field">选择会话<select name="id">'+
                (state.chat.sessions || []).map(item=>option(item.id,item.title,item.id===state.chat.id)).join("")+
                '</select></label><label><input required type="checkbox"> 确认清空所选会话的聊天记录</label>',"清空聊天记录"));
        return;
    default: {
        const match=/^(prev|next|retry-page|first-page)-(plans|activity|memory|tools)$/.exec(action);
        if (match) {
            const [,direction,key]=match;
            if(pageRequests[key]) return;
            const offset=state.offsets[key];
            if(direction==="next" && state.data[key]?.has_more) readList(key,offset+pageSizes[key]);
            if(direction==="prev" && offset>0) readList(key,Math.max(0,offset-pageSizes[key]));
            if(direction==="retry-page" && pageErrors[key]!==undefined) readList(key,pageErrors[key]);
            if(direction==="first-page") readList(key,0);
        } else serviceAction(action);
    }
    }
}

root.addEventListener("click",event=>{
    if (event.target===overlay) { closeModal(); return; }
    const link = event.target.closest(".chat-rich a");
    if (link) {
        event.preventDefault();
        send("open-web-link",{url:link.getAttribute("href")});
        return;
    }
    if (state.menu && !event.target.closest(".ds-session-wrap")) setSessionMenu(false);
    const el=event.target.closest("button");
    if (!el) return;
    const d=el.dataset;
    if(d.chatCopyCode!==undefined) return send("copy-chat-code",{text:el.closest(".chat-code").querySelector("code").textContent});
    if(["attachment-open","attachment-reveal"].includes(d.action)) return send(d.action,{item_id:d.item,attachment_id:d.attachment});
    if(d.revokeDevice) return send("mobile",{operation:"mobile_revoke",parameters:{id:d.revokeDevice}});
    if(d.page) return navigate(d.page);
    if(d.setting) return navigate("settings",d.setting);
    if(d.tab) {
        state[d.tab]=d.value;
        const key={planTab:"plans",activityTab:"activity",memoryTab:"memory",pluginTab:"tools"}[d.tab];
        if (key==="memory") clearTimeout(searchTimer);
        resetList(key);
        render({reset:true}); readPage(); return;
    }
    if(d.session) {setSessionMenu(false); send("session",{id:d.session}); return;}
    if(d.plan!==undefined) {state.planIndex=Number(d.plan); render(); return;}
    if(d.activity!==undefined) {state.activityId=state.data.activity?.items?.[Number(d.activity)]?.id || ""; render(); return;}
    if(d.activityCategory && state.activityCategory!==d.activityCategory) {
        state.activityCategory=d.activityCategory; resetList("activity"); readList("activity"); return;
    }
    if(d.memory!==undefined) {state.memoryIndex=Number(d.memory); render(); return;}
    if(d.provider!==undefined) {state.pluginIndex=Number(d.provider); render(); return;}
    if(d.tool) return send("tool",{id:d.tool});
    if(d.event) return send("event",{id:d.event});
    if(d.record) {state.execution=true; send("records",{id:d.record}); return;}
    if(d.retry) return send("retry",{id:d.retry});
    if(d.message) return send("message-part",{id:d.message,offset:Number(d.offset)});
    if(d.image) return send("asset-pick",{key:d.image});
    if(d.resetImage) return send("asset-reset",{key:d.resetImage});
    if(d.taskAction) {
        if(["review_uncertain","task_append_requirement"].includes(d.taskAction)) {
            const review=state.chat.reviews?.[d.task]?.review;
            const reviewing=d.taskAction==="review_uncertain";
            const current=review?.review_verdict || "unknown";
            modal(actions[d.taskAction],form("task-input",'<input name="id" type="hidden" value="'+attr(d.task)+'">'+
                '<input name="action" type="hidden" value="'+attr(d.taskAction)+'">'+
                '<input name="revision" type="hidden" value="'+attr(review?.task_revision)+'">'+
                (reviewing?'<p class="ds-muted">保存判断后，原任务不会自动重跑。</p><label class="ds-field">判断<select name="verdict">'+
                    Object.entries(reviewOptions).map(([value,label])=>'<option value="'+value+'" '+(value===current?'selected':'')+'>'+label+'</option>').join("")+
                    '</select></label>'+field("text","备注（选填）"):field("text","补充内容","","text","required")),reviewing?"保存核实结果":"提交"));
        } else {
            const revision=state.chat.reviews?.[d.task]?.review?.task_revision;
            send("task-action",{id:d.task, action:d.taskAction, revision});
        }
        return;
    }
    if(d.action) dispatchAction(d.action);
});

root.addEventListener("submit",event=>{
    const form=event.target.closest("form[data-form]");
    if(!form) return;
    event.preventDefault();
    const data=Object.fromEntries(new FormData(form));
    const name=form.dataset.form;
    if(name==='qq-config') {
        data.enabled=!!form.querySelector('[name="enabled"]')?.checked;
        data.allow_proactive=!!form.querySelector('[name="allow_proactive"]')?.checked;
        data.direct_call_cooldown=!!form.querySelector('[name="direct_call_cooldown"]')?.checked;
        data.group_interval_seconds=Number(data.group_interval_seconds);
        data.expected_revision=Number(data.expected_revision); data.event_port=Number(data.event_port);
        send('plugin-command',{id:'qq',operation:'configure',parameters:data});
        form.querySelector('[name="token"]').value=''; form.querySelector('[name="event_secret"]').value='';
        return;
    }
    if(name==="mobile-config") {
        send("mobile",{operation:"mobile_enable",parameters:{bind:data.bind,port:Number(data.port),public_origin:data.public_origin.trim()}});
        return;
    }
    if(name==="reflection-settings-save") {
        send(name,{free_enabled:data.free_enabled==="on",interval_hours:Number(data.interval_hours),daily_limit:Number(data.daily_limit)});
        return;
    }
    if(name==="inline-connection") {
        form.querySelector('[name="secret"]').value="";
        send("inline-connection-save",data);
        return;
    }
    if(["role-create","role-rename","role-delete","restore"].includes(name)) {
        send(name,data);
        closeModal();
        return;
    }
    if(name==="new-session" || name==="rename") {
        const title=data.title?.trim();
        if (!title || (name==="rename" && (!managedSession || title===managedSession.title))) return;
        send(name,name==="rename"?{title,id:managedSession.id}:{title});
        closeModal();
        return;
    }
    if(name==="message") {
        const {selection,available}=replyTarget();
        if(selection.stale || selection.target===null&&available.length>1) {toast('请先选择要回答的任务，或选择新话题。');return;}
        if(data.text?.trim()) send("submit",{text:data.text,id:state.chat.id,target:selection.target?.task_id || '',revision:selection.target?.revision});
    } else {
        if(name==="task-input") data.revision=Number(data.revision);
        send(name,data);
        if (["clear-history","task-input"].includes(name)) closeModal();
        if(name==="save-connection") form.querySelector("[name=secret]").value="";
    }
});
root.addEventListener('wheel',event=>{
    const control=event.target;
    if(control instanceof HTMLSelectElement && control.closest('[data-form="qq-config"]')) control.blur();
},{passive:true});
root.addEventListener("compositionstart",event=>{
    if(event.target.matches('[data-form="message"] textarea')) composing=true;
});
root.addEventListener("compositionend",()=>{
    composing=false;
    if(queuedRender){const pending=queuedRender;queuedRender=null;requestAnimationFrame(()=>render(pending));}
});
root.addEventListener("keydown",event=>{
    if(event.target.matches('[data-execution-resize]') && ['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) {
        event.preventDefault();
        const {max,drawer}=executionLimits();
        const current=$('.ds-execution')?.getBoundingClientRect().width || state.executionWidth;
        if(!drawer && !state.executionExpanded)saveExecutionWidth(event.key==='Home'?340:event.key==='End'?max:
            Math.min(max,current+(event.key==='ArrowLeft'?20:-20)));
        return;
    }
    if(event.key==="Escape"&&!event.isComposing&&event.keyCode!==229) {
        if(!overlay.hidden) {event.preventDefault(); closeModal();}
        else if(state.menu) {setSessionMenu(false); $(".ds-session-button")?.focus();}
        else if(state.execution){dispatchAction('execution');}
        else if(state.mode==="pet") send("hide");
    }
    if(event.target.matches('[data-form="message"] textarea')&&event.key==="Enter"&&!event.shiftKey&&!event.isComposing&&event.keyCode!==229) {
        event.preventDefault();
        if(state.chat.canSend&&!event.repeat) event.target.form.requestSubmit();
    }
});
root.addEventListener("input",event=>{
    const el=event.target;
    if (el.matches('[data-form="inline-connection"] [name="base_url"], [data-form="inline-connection"] [name="model"]')) {
        state.connectionDraft={...state.connectionDraft,[el.name]:el.value};
        return;
    }
    const sessionForm=el.closest(".ds-session-form");
    if (sessionForm && el.name==="title") {
        const title=el.value.trim();
        sessionForm.querySelector('[type="submit"]').disabled=!title || title===managedSession?.title;
        return;
    }
    const reflectionForm=el.closest('form[data-form="reflection-settings-save"]');
    if(reflectionForm) {
        const values=Object.fromEntries(new FormData(reflectionForm));
        state.reflectionDraft={...values,free_enabled:values.free_enabled==="on"};
        return;
    }
    const mobileForm=el.closest('form[data-form="mobile-config"]');
    if(mobileForm) state.mobileDraft=Object.fromEntries(new FormData(mobileForm));
    if(el.matches('[data-form="message"] textarea')) {
        resizeComposer(el);
        state.chat.draft=el.value;
        send("draft",{id:state.chat.id,text:el.value});
    } else if(el.id==="ds-memory-search") {
        state.query=el.value.slice(0,200); resetList("memory");
        clearTimeout(searchTimer); searchTimer=setTimeout(()=>{if(state.page==="memory") readList("memory");},220);
    } else if(el.id==="ds-character") {
        state.draftCard=el.value; send("role-dirty",{value:true});
    } else if(el.dataset.preference==="pet_scale") {
        $("#ds-size-label").textContent=el.value+"%";
    }
});
root.addEventListener("change",event=>{
    const el=event.target;
    if(el.id==="ds-active-role") {
        const selected=state.data.role_profiles?.selected_id;
        const id=el.value;
        el.value=selected || "";
        if(id && id!==selected) send("role-switch",{id});
        return;
    }
    if(el.id==="ds-role-manage-target") {
        const remove=overlay.querySelector('[data-action="role-delete-form"]');
        remove.disabled=el.value===state.data.role_profiles?.selected_id;
        remove.title=remove.disabled?"请先切换到其他角色":"";
        return;
    }
    if(el.id==='ds-reply-target'){selectReplyTarget(el.value);return;}
    if(el.id==="ds-pet-slot") {
        state.petSlot=el.value;
        send("pet-slot",{key:el.value});
        render();
        return;
    }
    const mobileForm=el.closest('form[data-form="mobile-config"]');
    if(mobileForm) {
        state.mobileDraft=Object.fromEntries(new FormData(mobileForm));
        if(el.name==="bind") {render();return;}
    }
    if(el.dataset.grant) send("grant",{id:el.dataset.task, tool:el.dataset.grant, enabled:el.checked,
        revision:state.chat.reviews?.[el.dataset.task]?.review?.task_revision});
    if(el.dataset.preference==="workspace_auto_edit") send("workspace-edit-save",{enabled:el.checked});
    else if(el.dataset.preference) send("preference",{key:el.dataset.preference,value:el.type==="checkbox"?el.checked:el.value});
    if(el.dataset.option) send("plugin-option",{id:el.dataset.plugin,key:el.dataset.option,value:el.checked,revision:Number(el.dataset.revision)});
    if(el.id==="ds-plugin-filter") {
        state.group=el.value; resetList("tools"); state.openGroups.clear(); readList("tools");
    }
});
root.addEventListener("toggle",event=>{
    if(event.target.isConnected && event.target.dataset.executionKey) {
        state.executionDetails.set(event.target.dataset.executionKey,event.target.open);
    }
    if(event.target.isConnected && event.target.dataset.group) {
        if(event.target.open) state.openGroups.add(event.target.dataset.group);
        else state.openGroups.delete(event.target.dataset.group);
    }
},true);

function receive(kind,data) {
    switch(kind) {
    case "init":
        state.mode=data.mode;
        state.lifecycle=data.lifecycle || "Ready";
        if (data.mode==="maintenance" || data.mode==="profiles") {state.page="settings"; state.setting=data.mode==="maintenance"?"model":"data";}
        state.prefs=data.prefs || {};
        state.executionWidth=Number.isInteger(state.prefs.execution_width)?Math.max(340,Math.min(720,state.prefs.execution_width)):420;
        render({reset:true}); readPage(); return;
    case "route": navigate(data.page,data.setting); return;
    case "state": {
        const ready = state.lifecycle!=="Ready" && data.state==="Ready";
        state.lifecycle=data.state; state.status=data.text;
        render();
        if(ready && state.page==="settings") readPage();
        return;
    }
    case "clear":
        replyTargets.clear();
        clearTimeout(searchTimer);
        Object.keys(pageSizes).forEach(resetList);
        state.chat={};state.images={};state.data={};state.query="";state.draftCard=null;state.reflectionDraft=null;state.connectionDraft=null;
        state.execution=false;state.task="";state.executionExpanded=false;state.executionDetails.clear();
        setSessionMenu(false);closeModal();render({reset:true});return;
    case "chat": {
        const changed=state.chat.id!==data.id;
        state.chat=data;
        if(changed) {state.execution=false;state.task="";state.executionExpanded=false;state.executionDetails.clear();}
        if(data.locate || changed) setSessionMenu(false);
        render({reset:changed,prepend:data.prepend,locate:data.locate});
        return;
    }
    case "draft":
        if(state.chat.id===data.id) {
            state.chat.draft=data.text;
            const input=$('[data-form="message"] textarea');
            if(input && !composing && input.value!==data.text) {input.value=data.text;resizeComposer(input);}
        }
        return;
    case 'message-accepted': {
        const selection=replyTargets.get(data.id);
        if(selection && data.task && selection.target?.task_id===data.task && selection.target.revision===data.revision) {
            selection.handled=data.task+':'+data.revision;selection.target=null;selection.stale=false;
        }
        if(state.chat.id===data.id) render();
        return;
    }
    case "data": {
        const pending=pageRequests[data.key];
        let pageChanged=false;
        if(data.request) {
            if(pending?.request!==data.request) return;
            delete pageRequests[data.key];
            if(data.value._error) {
                pageErrors[data.key]=pending.offset;
            } else {
                if(pending.offset>0 && !data.value.items?.length && !data.value.has_more) {
                    readList(data.key,0);return;
                }
                pageChanged=state.offsets[data.key]!==pending.offset;
                state.offsets[data.key]=pending.offset;
                if(pageChanged && data.key==="plans") state.planIndex=0;
                if(pageChanged && data.key==="activity") state.activityId="";
                if(pageChanged && data.key==="memory") state.memoryIndex=0;
                state.data[data.key]=data.value;
            }
        } else state.data[data.key]=data.value;
        if(data.key==="mobile"&&data.mobileOperation==="mobile_enable"&&!data.value?._error)state.mobileDraft=null;
        if(data.key==="role" && data.saved) state.draftCard=null;
        if(data.key==="reflection" && data.saved) state.reflectionDraft=null;
        if(state.page==="settings" || state.page==="plans"&&data.key==="plans" || state.page==="activity"&&data.key==="activity" ||
            state.page==="memory"&&data.key==="memory" || state.page==="plugins"&&["plugins","tools","workspace"].includes(data.key)) {
            render({reset:pageChanged});
            if(pageChanged && state.page!=="settings") main.scrollTop=0;
        }
        return;
    }
    case "prefs":
        state.prefs=data;
        if(!executionDrag && Number.isInteger(data.execution_width))state.executionWidth=Math.max(340,Math.min(720,data.execution_width));
        render();return;
    case "image": state.images[data.key]=data.url; render(); return;
    case "asset-preview":
        modal("预览图片",'<img class="ds-preview-image" src="'+attr(safeImage(data.url))+'" alt="图片预览">'+
            buttonRow(btn("取消预览","asset-discard")+btn("保存应用","asset-save",true)));
        return;
    case "record": {
        const changed=state.task!==data.id;
        if(changed)state.executionDetails.clear();
        state.task=data.id;render({executionReset:changed});return;
    }
    case "schedule-detail":
        modal(data.title || "安排",pair("时间",friendly(data.start_at || data.due_at))+
            (data.end_at?pair("结束时间",friendly(data.end_at)):"")+
            (data.reminder_at?pair("提醒时间",friendly(data.reminder_at)):""));
        return;
    case "plugin":
        if(data._error) toast("插件页面读取失败。");
        else if(data.command_error) toast(data.command_error);
        else pluginModal(data);
        return;
    case "tool":
        modal(data.display_name || data.name || "工具详情",'<p>'+esc(data.summary || data.description || "")+'</p>'+
            pair("执行权限",({0:"按需使用",1:"需要授权",2:"需要额外确认"})[data.permission_level] || "由工具配置决定")+
            (data.parameter_fields?.length?'<details><summary>输入参数</summary>'+data.parameter_fields.map(item=>pair(item.label || item.name,item.required?"必填":"可选")).join("")+'</details>':""));
        return;
    case "service":
        serviceState=data; render();
        if(data.initialAction==="restore" && !restorePrompted) {
            restorePrompted=true;
            serviceAction("restore-profile");
        }
        return;
    case "activity-changed": if(state.page==="activity") readList("activity"); return;
    case "settings-feedback": state.settingsFeedback=data; if(state.page==="settings") render(); return;
    case "toast": toast(String(data)); return;
    }
}

root.querySelectorAll("i[data-lucide]").forEach(el=>{el.outerHTML=icon(el.dataset.lucide);});
if (typeof qt !== "undefined") {
    new QWebChannel(qt.webChannelTransport,channel=>{
        port=channel.objects.studio;
        port.message.connect(raw=>{const message=JSON.parse(raw); receive(message.kind,message.data);});
        port.attach();
    });
}
let serviceState={};
let serviceProfile="";
let restorePrompted=false;
let maintenanceTab="model";
function servicePage() {
    const snapshot=serviceState.snapshot || {};
    const badge=serviceState.message ? '<p class="ds-section-note">'+esc(serviceState.message)+'</p>' : "";
    const disabled=serviceState.busy ? " disabled" : "";
    const nav=state.mode==="maintenance" ? [["model","模型连接"],["cache","模型缓存"],["backups","备份与检查"]] : [["data","角色档案"]];
    const sidebar=nav.map(([id,name])=>'<button type="button" class="'+((state.mode==="profiles"||id===maintenanceTab)?"active":"")+
        '" data-action="maintenance-'+id+'">'+esc(name)+'</button>').join("");
    let body="";
    if(state.mode==="profiles") {
        const items=snapshot.profiles || [];
        const selected=items.find(item=>item.id===serviceProfile) || items.find(item=>item.id===snapshot.selected_id) || items[0];
        body='<h2>角色档案</h2>'+badge+'<div class="ds-list">'+items.map(item=>
            '<button type="button" class="ds-list-item '+(item===selected?"active":"")+'" data-profile="'+attr(item.id)+'"'+disabled+'>'+
            avatar()+'<span class="ds-grow"><h3>'+esc(item.name)+'</h3></span>'+(item.id===snapshot.selected_id?tag("当前选择"):"")+'</button>').join("")+'</div>'+
            buttonRow((selected?btn("重命名","rename-profile")+btn("导出备份","backup-profile")+btn("删除档案","delete-profile"):"")+
            btn("新建角色","create-profile",false,"plus")+btn("选择备份","restore-profile",false,"download"))+
            buttonRow((snapshot.selected_id?btn("返回工作室","resume-profile",true):selected?btn("启用档案","activate-profile",true):"")+
                btn("模型连接与维护","service-maintenance")+btn("退出","service-close"));
    } else if(maintenanceTab==="model") {
        const v=snapshot.values || {};
        const stored=(key,fallback="")=>v[key] ?? fallback;
        const dropdown=(name,choices,def)=>'<select name="'+name+'">'+choices.map(([id,label])=>option(id,label,String(stored(name,def))===id)).join("")+'</select>';
        const edit=(key,def="",type="text")=>'<input name="'+key+'" class="ds-input" type="'+type+'" value="'+attr(stored(key,def))+'" maxlength="4096">';
        const connection='<form data-form="save-connection"><fieldset class="ds-service-fields"'+disabled+'>'+
            group(row("模型运行位置","用于理解、回答和学习",dropdown("execution_location",[["cloud","云端服务"],["local","本地模型"]],"cloud"))+
            row("服务商","兼容 Responses 接口的服务",dropdown("provider",[["openai","兼容服务"],["offline","离线演示"]],"openai"))+
            row("模型","当前连接使用的模型",edit("model"))+
            row("API 密钥","保存在本机凭据存储",'<input type="password" class="ds-input" name="secret" maxlength="8192" autocomplete="off" placeholder="留空保留现有密钥">'))+
            '<details><summary>高级连接选项</summary>'+
            row("服务地址","",edit("base_url","https://api.openai.com/v1"))+
            row("连接协议","",dropdown("protocol",[["responses","Responses"]],"responses"))+
            row("凭据来源","",dropdown("credential_mode",[["system_vault","系统凭据库"],["environment","环境变量"],["none","无需凭据"]],"system_vault"))+
            row("凭据操作","填写密钥时自动选择替换",'<select name="credential_action"><option value="keep">保留</option><option value="replace">替换</option><option value="remove">移除</option></select>')+
            row("密钥环境变量名","",edit("api_key_env","OPENAI_API_KEY"))+
            row("超时秒数","",edit("timeout_seconds",30,"number"))+
            row("表达格式","仅用于记忆操作的回执答复",dropdown("expression_output_format",[["prompt","自然语言正文"],["json_object","原生 JSON"]],"prompt"))+
            row("允许新聊天输入由云服务处理","",dropdown("request_use_default",[["true","允许"],["false","关闭"]],"true"))+
            row("数据目录","",edit("data_dir"))+
            row("记忆写入","",dropdown("memory_mode",[["automatic","自动学习"],["paused","暂停"]],"automatic"))+
            row("语义检索","",dropdown("embedding_provider",[["disabled","关键词检索"],["fastembed","本地语义检索"]],"disabled"))+
            row("模型缓存目录","",edit("model_cache_dir"))+'</details>'+
            (snapshot.config_exists && snapshot.config_valid===false?'<label><input type="checkbox" name="confirm_repair" required> 确认重建损坏配置</label>':"")+
            '<div class="ds-detail-footer">'+btn("重新读取","service-reload")+btn("测试连接","ask-connection-test")+
            '<button class="ds-btn ds-primary" type="submit"'+(!serviceState.snapshot?" disabled":"")+'>保存连接</button></div></fieldset></form>';
        body='<h2>模型连接</h2>'+badge+(snapshot.issues || []).map(issue=>'<p class="ds-section-note">'+esc(issue.message)+'</p>').join("")+connection+
            buttonRow(btn(snapshot.llm_ready?"打开工作室":"打开工作室（聊天待配置）","service-start",true));
    } else if(maintenanceTab==="cache") {
        body='<h2>模型缓存</h2>'+badge+note("本机语义检索","管理当前配置使用的语义检索模型缓存。")+
            buttonRow(btn("读取缓存状态","cache-status")+btn("校验缓存","cache-verify")+btn("准备模型","ask-cache-prepare")+btn("清理缓存","ask-cache-clear"));
    } else {
        body='<h2>备份与检查</h2>'+badge+group(row("角色档案","导出和恢复档案","<button type='button' class='ds-btn' data-action='service-profiles'>打开角色档案</button>")+
            row("检查归档","核对备份完整性",btn("选择备份","backup-inspect")));
    }
    if(Object.keys(serviceState.receipt || {}).length) body+='<details><summary>操作回执</summary>'+structured(serviceState.receipt)+'</details>';
    return header("设置")+'<div class="ds-settings-body"><nav class="ds-setting-nav">'+sidebar+
        '</nav><section class="ds-setting-content">'+body+'</section></div>';
}
function serviceAction(action) {
    if(serviceState.busy) return;
    if(state.mode==="maintenance" && action.startsWith("maintenance-")) {
        maintenanceTab=action.slice(12); render(); return;
    }
    const items=serviceState.snapshot?.profiles || [];
    const profile=items.find(row=>row.id===serviceProfile)||items.find(row=>row.id===serviceState.snapshot?.selected_id)||items[0];
    if(action==="activate-profile"||action==="backup-profile") {
        if(profile) send(action==="activate-profile"?"profile-select":"profile-backup",{id:profile.id});
        return;
    }
    const forms={"create-profile":["新建角色","profile-create"],"rename-profile":["重命名角色","profile-rename"],"restore-profile":["导入角色备份","profile-restore"]};
    if(forms[action]) {
        const [title,name]=forms[action];
        modal(title,form(name,field("name","角色名称",action==="rename-profile"?profile?.name:"","text",'required maxlength="120"')+
            '<input type="hidden" name="id" value="'+attr(profile?.id)+'">',action==="restore-profile"?"选择备份":"保存"));
        return;
    }
    if(action==="delete-profile" && profile) {
        modal("删除角色",form("profile-delete",'<input type="hidden" name="id" value="'+attr(profile.id)+'">'+
            '<label><input type="checkbox" name="confirmed" required> 删除该角色档案及其中的数据</label>',"删除"));
        return;
    }
    const confirms={
        "ask-connection-test":["测试连接","test-connection","使用已保存的连接发送一条固定测试消息，可能产生少量费用。"],
        "ask-cache-prepare":["准备模型","cache-prepare","允许本次从配置的源下载语义检索模型。"],
        "ask-cache-clear":["清理缓存","cache-clear","确认清理已读取的本机模型缓存。"]
    };
    if(confirms[action]) {
        const [title,name,text]=confirms[action];
        modal(title,form(name,'<label><input type="checkbox" name="confirmed" required> '+esc(text)+'</label>',"确认"));
    } else send(action);
}
root.addEventListener("click",event=>{
    const profile=event.target.closest("[data-profile]");
    if(profile){serviceProfile=profile.dataset.profile;render();}
});
root.addEventListener("input",event=>{
    if(event.target.matches('[data-form="save-connection"] [name="secret"]') && event.target.value)
        event.target.form.querySelector("[name=credential_action]").value="replace";
});
