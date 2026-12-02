"use strict";

const $ = id => document.getElementById(id);
const state = {data:null, page:"home", id:null, doc:null, note:"notes", side:"transcript",
  section:"Geral", folded:new Set(), archive:null, busy:new Set(), pendingAsk:new Map(), revision:-1, inspector:true,
  recording:null, finalizing:null, openWidth:null, dismissNotice:"", lastChatId:null, update:null, liveStatus:null};
const drafts = new Map();
let writes = Promise.resolve(), refreshSerial = 0, searchTimer, toastTimer, repeatPoll;
const fmt = n => {
  const s = Math.round(Math.max(0,n || 0)), m = Math.floor(s / 60);
  return (m >= 60 ? Math.floor(m/60) + ":" + String(m%60).padStart(2,"0") : m) + ":" + String(s%60).padStart(2,"0");
};
const timeLabel = s => new Date(s).toLocaleTimeString("pt-BR", {hour:"2-digit",minute:"2-digit"});
const dateLabel = s => new Date(s).toLocaleDateString("pt-BR", {day:"2-digit", month:"short"}) + ", " + timeLabel(s);
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
function toast(text) {
  const t=$("toast");
  (Array.from(document.querySelectorAll("dialog[open]")).at(-1) || document.body).append(t);
  t.textContent=text; t.hidden=false; clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>{t.hidden=true; document.body.append(t);},6500);
}
async function api(name,args={}) {
  const r=await window.pywebview.api.call(name,args);
  if (!r.ok) throw new Error(r.error);
  return r.value;
}
function run(fn) { return Promise.resolve().then(fn).catch(e=>toast(e.message || String(e))); }
function click(id,fn) { $(id).onclick=()=>run(fn); }
function action(text,fn,cls="",glyph="") {
  const b=el("button",text,cls); b.type="button"; b.onclick=()=>run(fn);
  if(glyph)setIcon(b,glyph);
  return b;
}
function iconAction(label,fn,glyph,cls="icon subtle"){
  const button=action("",fn,cls,glyph);
  button.title=label;
  button.setAttribute("aria-label", label);
  return button;
}
function choices(select, items, current) {
  select.replaceChildren();
  for (const [value, label] of items) select.add(new Option(label, value));
  select.value=current ?? "";
}
function theme() {
  const {theme,zoom}=state.data.settings;
  document.documentElement.dataset.theme=theme==="auto" ? (matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light") : theme;
  document.documentElement.style.setProperty("--scale",zoom/100);
  const icon=$("brand").querySelector("img"), iconSize=`${28 * zoom / 100}px`;
  if(icon.sizes!==iconSize)icon.sizes=iconSize;
  setIcon($("theme-toggle"),document.documentElement.dataset.theme==="dark"?"sun":"moon");
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change",()=>{if(state.data) theme();});
function menu(title,items) {
  $("menu-title").textContent=title;
  $("menu-items").replaceChildren(...items.map(([label,fn])=>action(label,()=>{$("menu").close();return fn();})));
  $("menu").showModal();
}
function enter(title,label,value="") {
  return new Promise(resolve=>{
    const dialog=$("entry");
    $("entry-title").textContent=title; $("entry-label").textContent=label;
    $("entry-label").htmlFor="entry-value"; $("entry-value").value=value;
    dialog.returnValue=""; dialog.showModal(); $("entry-value").focus();
    $("entry-form").onsubmit=e=>{e.preventDefault();dialog.close("save");};
    dialog.addEventListener("close",()=>resolve(dialog.returnValue==="save"?$("entry-value").value:null),{once:true});
  });
}
function clearDraft(id) {
  const item=drafts.get(id);
  if(item){ clearTimeout(item.timer); drafts.delete(id); }
}
function draft(name,key,field,value) {
  const id=name+":"+key+":"+field;
  const old=drafts.get(id); if(old) clearTimeout(old.timer);
  const args=name==="edit"?{id:key,field,value}:{action:"draft",id:key,text:value};
  const item={name,args,timer:setTimeout(()=>run(flush),250)};
  drafts.set(id,item);
}
function flush() {
  const items=Array.from(drafts.entries());
  for(const [,item] of items) clearTimeout(item.timer);
  const commit=async()=>{
    for(const [id,item] of items) {
      if(drafts.get(id)!==item) continue;
      await api(item.name,item.args);
      if(drafts.get(id)===item) drafts.delete(id);
    }
  };
  writes=writes.catch(()=>{}).then(commit);
  return writes;
}
async function refresh() {
  const serial=++refreshSerial;
  const data=await api("overview",{query:$("search").value});
  if(serial!==refreshSerial) return;
  const changedLibrary=state.data && state.data.root!==data.root;
  state.data=data; state.revision=data.status.revision;
  state.folded=new Set(data.settings.collapsedCategories?.split(",").filter(Boolean) || []);
  if(changedLibrary){
    state.id=state.doc=state.archive=null;
    page("home");
  }
  theme(); sidebar(); home(); status(data.status);
}
function sidebar() {
  const d=state.data, nav=$("library");nav.replaceChildren();
  if(!d.meetings.length) nav.append(el("p",$("search").value?"Sem resultados.":"Nenhuma reunião ainda.","small library-empty"));
  for(const c of [{id:null,name:"Sem categoria"},...d.categories]){
    const categoryId=c.id || "uncategorized";
    const rows=d.meetings.filter(m=>m.categoryID===c.id || (!c.id&&!d.categories.some(cat=>cat.id===m.categoryID)));
    if(!rows.length && $("search").value) continue;
    const row=el("div",null,"category-row"), folded=state.folded.has(categoryId) && !$("search").value;
    const toggle=action("",async()=>{
      if(state.folded.has(categoryId)) state.folded.delete(categoryId); else state.folded.add(categoryId);
      sidebar();
      await saveSetting({collapsedCategories:[...state.folded].sort().join(",")});
    },"","chevron");
    toggle.append(el("span",c.name,"category-name"));
    if(rows.some(m=>m.id===state.recording))toggle.append(el("i",null,"record-dot"));
    toggle.setAttribute("aria-expanded",String(!folded));row.append(toggle);
    const items=[["Gravar aqui",()=>record(c.id)]];
    if(c.id)items.push(["Renomear categoria",()=>categoryEdit(c)],
      ["Excluir categoria",async()=>{if(confirm("Excluir a categoria e mover suas reuniões para Sem categoria?")){
        await api("category",{id:c.id,name:""});await refresh();if(state.id) await loadMeeting();}}]);
    row.append(iconAction("Opções de "+c.name,()=>menu(c.name,items),"more","icon compact category-option"));
    nav.append(row);
    if(!folded) for(const m of rows){
      const b=action("",()=>openMeeting(m.id),"meeting-item"+(state.page==="meeting"&&m.id===state.id?" selected":""));
      const meta=el("small",timeLabel(m.createdAt)+(m.durationSeconds>1?" · "+fmt(m.durationSeconds):""));
      if(m.hasSummary)meta.append(icon("sparkles"));
      if(m.id===state.recording)meta.append(el("i",null,"record-dot"));
      b.append(el("b",m.title),meta);
      nav.append(b);
    }
  }
  $("version").textContent="anotAI v"+d.version;
  $("assistant-link").classList.toggle("selected",state.page==="assistant");
}
function providerLabel(){
  const settings=state.data.settings;
  const provider=settings.provider==="auto"
    ? ["groq","gemini","anthropic","openai","ollama"].find(p=>settings.keyCounts[p] || (p==="ollama" && settings.ollamaModel))
    : settings.provider;
  return provider ? providerLabels[provider] : "Sem chave de IA (Extrativo)";
}
function hasAI() {
  const s=state.data.settings;
  return s.provider==="auto"
    ? providerLabel()!=="Sem chave de IA (Extrativo)"
    : Boolean(s.provider==="ollama" ? s.ollamaModel : s.keyCounts[s.provider] ||
      (s.provider==="openai" && /^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(s.openaiURL)));
}
function home(){
  const d=state.data, s=d.settings;
  $("home-audio").textContent=s.systemAudio?"Microfone e áudio do sistema":"Somente microfone";
  $("home-stt").textContent=s.engine==="local"?(d.sttReady?"Local · Whisper":"Local · modelo pendente") :
    "Na nuvem · "+engineLabels[s.engine]+(s.fallback?", com reserva local":"");
  $("home-path").textContent=d.meetingsPath || d.root;
  $("library-recovery").hidden=!d.libraryProblem;
  $("library-error").textContent=d.libraryProblem || "";
  $("add-category").disabled=Boolean(d.libraryProblem);
  $("assistant-link").disabled=Boolean(d.libraryProblem);
  $("home-config").hidden=Boolean(d.libraryProblem);
  const connection=engineLabels[s.engine]+" · "+providerLabel();
  $("connection").querySelector("span").textContent=connection;
  $("connection").querySelector("i").classList.toggle("ready",hasAI() || d.sttReady);
  $("connection").title=connection;
  $("assistant-provider").textContent=providerLabel();
  $("assistant-config").hidden=hasAI();
  renderAskOptions();
}
function page(name){
  state.page=name;
  for(const id of ["home","meeting","assistant"]) $(id).hidden=id!==name;
  if(state.data) sidebar();
}
async function categoryEdit(c){
  const name=await enter(c?"Renomear categoria":"Nova categoria","Nome",c?.name || "");
  if(name?.trim()){await api("category",{id:c?.id,name});await refresh();if(state.page==="meeting")await loadMeeting();}
}
async function record(category=null,systemAudio=null,id=null){
  if(state.busy.has("iniciar"))return;
  state.busy.add("iniciar");
  updateRecordingActions();
  try{
    await flush();
    const recorded=await api(id?"resumeRecording":"record",{id,category,systemAudio});
    await refresh();
    if(state.page==="meeting" && state.id===recorded)await loadMeeting();
    else await openMeeting(recorded);
  }finally{state.busy.delete("iniciar");updateRecordingActions();}
}
async function openMeeting(id){
  await flush();state.id=id;state.doc=null;state.note="notes";state.side="transcript";page("meeting");await loadMeeting();
}
async function loadMeeting(){
  const id=state.id;if(!id || state.page!=="meeting")return;
  const doc=await api("get",{id});if(id!==state.id||state.page!=="meeting")return;
  const previous=state.doc;state.doc=doc;
  const summaryArrived=Boolean(doc.enhancedMD && previous && previous.id===doc.id && previous.enhancedMD!==doc.enhancedMD);
  if(doc.enhancedMD && (!previous || summaryArrived) && (state.recording!==id || state.finalizing===id))state.note="summary";
  if(document.activeElement!==$("title") || !previous)$("title").value=doc.title;
  if(!previous || (!drafts.has("edit:"+id+":notesMD") && $("notes").value===previous.notesMD))$("notes").value=doc.notesMD;
  if(!previous || (!drafts.has("edit:"+id+":chatDraft") && document.activeElement!==$("question")))$("question").value=doc.chatDraft||"";
  $("meeting-date").textContent=dateLabel(doc.createdAt)+(doc.durationSeconds>1?" · "+fmt(doc.durationSeconds):"")+
    (doc.transcript.length?" · "+doc.transcript.length+" trechos":"");
  choices($("category"),[["","Sem categoria"],...state.data.categories.map(c=>[c.id,c.name])],doc.categoryID);
  choices($("template"),state.data.templates.map(t=>[t.id,t.name]),doc.templateID);
  $("summarize").querySelector("span").textContent=state.busy.has("summarize:"+id)?"Aprimorando…":doc.enhancedMD?"Reaprimorar":"Aprimorar com IA";
  $("summarize").disabled=state.busy.has("summarize:"+id) || !(doc.notesMD.trim() || doc.transcript.length);
  renderSummary(doc,summaryArrived);
  const seg=$("segments"),stick=seg.scrollHeight-seg.scrollTop-seg.clientHeight<55;
  seg.replaceChildren(...speechGroups(doc.transcript).map(s=>{
    const row=el("div",null,"seg"), label=el("div",null,"speech-head");
    label.append(el("span",s.speaker==="me"?"Eu":"Outros","speaker "+s.speaker),el("time",fmt(s.start)));
    row.append(label,el("p",s.text));return row;
  }));
  if(!doc.transcript.length)seg.append(el("p",state.recording===id?"A transcrição aparecerá conforme o áudio for processado.":"Sem transcrição","pane-empty"));
  if(stick)seg.scrollTop=seg.scrollHeight;
  renderMeetingChat(doc);
  updateComposers();
  updateRecordingActions();
  showTabs();if(state.note==="prompt")await loadPrompt();
}
function renderSummary(doc,animate=false){
  const box=$("summary");
  const summarizing=state.busy.has("summarize:"+doc.id) ||
    (state.finalizing===doc.id && !doc.enhancedMD && state.data?.settings?.autoEnhance && hasAI());
  $("summary-actions").hidden=summarizing || !doc.enhancedMD;
  const summaryState=JSON.stringify([doc.id,summarizing,doc.enhancedMD||""]);
  if(box.dataset.summaryState===summaryState)return;
  box.dataset.summaryState=summaryState;
  if(summarizing){
    box.classList.remove("summary-reveal");
    const loadingBox=el("div",null,"summary-empty summary-loading");
    loadingBox.append(thinkingIndicator("Gerando resumo por IA…"),el("p","O resumo aparecerá aqui automaticamente.","small muted"));
    box.replaceChildren(loadingBox);
  }else if(doc.enhancedMD){
    renderMarkdown(box,doc.enhancedMD);
    box.classList.remove("summary-reveal");
    if(animate){void box.offsetWidth;box.classList.add("summary-reveal");}
  }else{
    box.classList.remove("summary-reveal");
    const emptyBox=el("div",null,"summary-empty");
    emptyBox.append(el("p","Nenhum resumo por IA ainda.","pane-empty"),
      action("Aprimorar com IA",()=>meetingJob("summarize","summarize",{},()=>{state.note="summary";}),"primary main-action","sparkles"));
    box.replaceChildren(emptyBox);
  }
}
function thinkingIndicator(label="Pensando…"){
  const row=el("div",null,"chat-thinking"), dots=el("span",null,"thinking-dots");
  dots.setAttribute("aria-hidden","true");
  dots.append(el("i"),el("i"),el("i"));
  row.setAttribute("role","status");
  row.append(dots,el("span",label));
  return row;
}
function renderMeetingChat(doc){
  const box=$("messages"), pending=state.pendingAsk.get(doc.id);
  const list=[...(doc.chat||[]), ...(pending?[{role:"user",...pending}]:[])];
  const chatState=JSON.stringify([doc.id,list,Boolean(pending)]);
  if(box.dataset.chatState===chatState)return;
  box.dataset.chatState=chatState;
  renderMessages(box,list,"Pergunte sobre decisões, pendências ou próximos passos.");
  if(pending){
    box.append(thinkingIndicator("Pensando…"));
    box.scrollTop=box.scrollHeight;
  }
}
function renderMessages(box,messages,empty){
  const hadMessages=box.querySelector(".chat-message")!==null;
  box.replaceChildren(...messages.map(m=>{
    const user=m.role==="user", row=el("article",null,"chat-message "+(user?"user":"response"));
    if(box.id==="assistant-messages"){
      const label=el("div",null,"message-label"); label.append(el("strong",user?"Você":"anotAI"),el("time",timeLabel(m.date)));row.append(label);
    }
    if(user)row.append(el("p",m.text));
    else{
      const body=el("div",null,"reading");
      renderMarkdown(body,m.text);row.append(body);
      if(box.id==="assistant-messages"){
        const controls=el("div",null,"chat-actions");
        controls.append(action("Copiar",()=>copyText(m.text),"link","copy"));
        if(m.toolsUsed?.length){
          const detail=el("details"), list=el("ul");
          detail.append(el("summary",m.toolsUsed.length+" "+(m.toolsUsed.length===1?"ferramenta utilizada":"ferramentas utilizadas")));
          list.append(...m.toolsUsed.map(tool=>el("li",tool)));
          detail.append(list);controls.append(detail);
        }
        row.append(controls);
      }
    }
    return row;
  }));
  if(!messages.length)box.append(el("p",empty,"pane-empty"));
  else if(hadMessages && messages.at(-1).role==="assistant" && box.id==="assistant-messages")box.lastElementChild.scrollIntoView({block:"start",behavior:"instant"});
  else if(box.id==="messages")box.scrollTop=box.scrollHeight;
}
function showTabs(){
  for(const [bar,tab] of [["note-tabs",state.note],["side-tabs",state.side]]){
    for(const b of $(bar).querySelectorAll("button")){const active=b.dataset.tab===tab;b.classList.toggle("selected",active);b.setAttribute("aria-pressed",String(active));}
  }
  $("notes").hidden=state.note!=="notes";$("summary-pane").hidden=state.note!=="summary";$("prompt-pane").hidden=state.note!=="prompt";
  $("transcript-pane").hidden=state.side!=="transcript";$("chat-pane").hidden=state.side!=="chat";
  $("split").classList.toggle("inspector-closed",!state.inspector);
  $("inspector").hidden=$("divider").hidden=!state.inspector;
  const caption=state.inspector?"Recolher painel lateral":"Abrir painel lateral";
  $("toggle-inspector").setAttribute("aria-label",caption);
  $("toggle-inspector").title=caption;
  $("toggle-inspector").setAttribute("aria-pressed",String(state.inspector));
  $("retranscribe").hidden=state.side!=="transcript";
}
async function loadPrompt(){const id=state.id;await flush();const value=await api("prompt",{id});if(state.id===id)$("prompt").textContent=value;}
async function copyText(text){
  if(navigator.clipboard?.writeText){try{await navigator.clipboard.writeText(text);toast("Copiado.");return;}catch{}}
  const area=el("textarea");area.value=text;(document.querySelector("dialog[open]")||document.body).append(area);area.select();
  const ok=document.execCommand("copy");area.remove();if(!ok)throw Error("Não foi possível copiar.");toast("Copiado.");
}
async function meetingJob(name,btn,args={},after){
  const id=state.id, b=$(btn), busy=name+":"+id;
  if(state.busy.has(busy))return;
  state.busy.add(busy);
  b.disabled=true;
  if(name==="summarize"){
    b.querySelector("span").textContent="Aprimorando…";
    state.note="summary";showTabs();
    if(state.doc?.id===id)renderSummary(state.doc,false);
  }
  if(name==="retranscribe"){b.classList.add("spinning");toast("Retranscrição iniciada…");}
  try{await flush();await api(name,{id,...args});await refresh();if(state.page==="meeting"&&state.id===id&&after)after();}
  finally{
    state.busy.delete(busy);b.disabled=false;b.classList.remove("spinning");
    if(state.page==="meeting"&&state.id===id)await loadMeeting();
  }
}
function updateRecordingActions(){
  const s=state.liveStatus || {}, id=state.id;
  const transcribing=Boolean(s.jobs?.includes("transcrição:"+id) || state.busy.has("retranscribe:"+id));
  $("resume-recording").disabled=Boolean(!state.doc || state.doc.id!==id || s.meeting || transcribing ||
    state.busy.has("iniciar") || state.data?.libraryProblem);
  $("resume-recording").hidden=Boolean(id && s.meeting===id);
  $("retranscribe").disabled=Boolean(s.meeting===id || transcribing || state.data?.libraryProblem);
}
function status(s){
  state.liveStatus=s;
  const recording=Boolean(s.meeting),live=recording&&!s.finalizing;
  const finalizingId=s.finalizing?s.meeting:null, enteredFinalizing=Boolean(finalizingId && state.finalizing!==finalizingId);
  const leftFinalizing=Boolean(state.finalizing && !finalizingId);
  state.finalizing=finalizingId;
  if(state.recording!==(s.meeting||null)){state.recording=s.meeting||null;sidebar();}
  if(enteredFinalizing && state.page==="meeting" && state.id===finalizingId){
    state.note="summary";showTabs();
    if(state.doc?.id===finalizingId)renderSummary(state.doc,false);
  }
  if(leftFinalizing && state.doc?.id===state.id)renderSummary(state.doc,false);
  $("record-bar").hidden=!recording;$("record").disabled=Boolean(s.finalizing || state.data.libraryProblem);$("record-menu").hidden=recording;
  $("record-menu").disabled=Boolean(state.data.libraryProblem);
  $("record").classList.toggle("is-recording",recording);
  const text=recording?"Parar gravação":"Nova reunião";
  if($("record").querySelector("span").textContent!==text){
    $("record").querySelector("span").textContent=text;setIcon($("record"),recording?"stop":"plus");
  }
  $("record-state").textContent=s.finalizing?"Finalizando":s.paused?"Em pausa":"Gravando";
  $("record-pill").classList.toggle("paused",Boolean(s.paused));
  $("elapsed").textContent=fmt(s.seconds);
  if(recording){
    setMeter($("mic-level"),s.paused?[]:s.meters?.me,s.sources?.includes("me") ?? true);
    setMeter($("system-level"),s.paused?[]:s.meters?.them,s.sources?.includes("them") ?? false);
  }
  const pause=s.paused?"Retomar":"Pausar";
  if($("pause").querySelector("span").textContent!==pause){
    $("pause").querySelector("span").textContent=pause;setIcon($("pause"),s.paused?"resume":"pause");
  }
  $("pause").disabled=$("stop").disabled=!live;
  updateRecordingActions();
  $("record-processing").textContent=s.pending?"Transcrevendo ("+s.pending+")":"";
  $("record-consent").hidden=!(recording&&s.captureNotice);
  $("record-consent").querySelector("span").textContent=s.captureNotice||"";
  const notices=[...(s.warnings || []),s.notice,...(state.data?.warnings||[])].filter(Boolean);
  $("record-notice-text").textContent=notices.join(" · ");
  $("record-notice").hidden=!notices.length||state.dismissNotice===$("record-notice-text").textContent;
  if($("download-status"))$("download-status").textContent=s.progress;
  if($("download-cancel"))$("download-cancel").hidden=!s.progress;
}
async function poll(){
  try{
    const s=await api("status"), justStarted=s.meeting && !s.finalizing && s.meeting!==state.recording;
    status(s);
    if(s.revision!==state.revision){
      await refresh();await loadMeeting();
      if(state.page==="assistant")await assistant();
    }
    if(justStarted && state.id!==s.meeting && !state.busy.has("iniciar"))await openMeeting(s.meeting);
  }catch(e){toast(e.message);}
  finally{repeatPoll=setTimeout(poll,state.recording?100:(state.busy.size?300:750));}
}

async function assistant(actionName="list",id="",text=""){
  const data=await api("conversation",{action:actionName,id,text});
  state.archive=data;
  if(state.page==="assistant")drawChats();
}

function conversationMenu(item){
  menu("Conversa",[
    ["Renomear",async()=>{
      const title=await enter("Renomear conversa","Título",item.title);
      if(title?.trim())await assistant("rename",item.id,title);
    }],
    ["Excluir conversa",async()=>{
      if(!confirm("Excluir esta conversa?"))return;
      await flush();await assistant("delete",item.id);
      if(!state.archive.selectedID)await assistant("new");
    }]
  ]);
}

function drawChats(){
  if(!state.archive)return;
  const {conversations, selectedID}=state.archive;
  const c=conversations.find(item=>item.id===selectedID), query=$("chat-search").value.toLocaleLowerCase("pt-BR");
  const nav=$("conversations"), messages=$("assistant-messages");
  nav.replaceChildren();
  for(const row of [...conversations].sort((a,b)=>b.updatedAt.localeCompare(a.updatedAt))){
    if(query && ![row.title,row.draft,...row.messages.map(m=>m.text)].join(" ").toLocaleLowerCase("pt-BR").includes(query))continue;
    const entry=el("div",null,"conversation-row"+(row===c?" selected":""));
    const button=action("",async()=>{
      await flush();await assistant("select",row.id);$("assistant").classList.remove("history-open");
    },"chat-item");
    const preview=row.messages.at(-1)?.text.replace(/[#*]/g,"").trim().split("\n").find(line=>line.trim()) ||
      "Comece uma conversa sobre suas reuniões";
    button.append(el("b",row.title),el("small",preview),el("small",dateLabel(row.updatedAt)));
    if(row===c)button.setAttribute("aria-current","true");
    entry.append(button,iconAction("Opções de "+row.title,()=>conversationMenu(row),"more"));
    nav.append(entry);
  }
  if(!nav.childElementCount)nav.append(el("p",query?"Nenhuma conversa encontrada.":"Suas conversas ficam salvas aqui.","small"));
  $("chat-title").textContent=c?.title || "Suas reuniões, em uma conversa";
  if(state.lastChatId!==selectedID || !drafts.has("conversation:"+selectedID+":draft") && document.activeElement!==$("assistant-input")){
    $("assistant-input").value=c?.draft || "";
  }
  const responseState=JSON.stringify([selectedID,c?.messages,c?.awaitingResponse,c?.responseError,c?.workingTool]);
  if(messages.dataset.responseState!==responseState){
    messages.dataset.responseState=responseState;
    state.lastChatId=selectedID;
    renderMessages(messages,c?.messages || [],"Pergunte sobre suas reuniões.");
    if(c?.awaitingResponse){
      const status=thinkingIndicator(c.workingTool?"Consultando "+c.workingTool+"…":"Pensando…");
      messages.append(status);
      status.scrollIntoView({block:"end",behavior:"instant"});
    }else if(c?.responseError){
      const failure=el("div",null,"chat-error");
      failure.append(el("p",c.responseError),action("Tentar novamente",()=>sendAssistant(true),"","refresh"));
      messages.append(failure);
    }
  }
  updateComposers();
}

async function openAssistant(create=false){
  await flush();
  page("assistant");await assistant();
  if(create || !state.archive.conversations.length)await assistant("new");
  if(!$("assistant-input").disabled)$("assistant-input").focus();
}

function updateComposers(){
  if(!state.data)return;
  const configured=hasAI(), conversation=state.archive?.conversations.find(c=>c.id===state.archive.selectedID);
  const replying=state.busy.has("assistant:"+conversation?.id) || conversation?.awaitingResponse;
  $("question").disabled=!configured;
  $("ask-send").disabled=!configured || !$("question").value.trim() || state.busy.has("ask:"+state.id);
  for(const button of $("ask-options").querySelectorAll("[data-quick-prompt]")){
    button.disabled=state.busy.has("ask:"+state.id);
  }
  $("assistant-input").disabled=!configured || !conversation;
  const send=$("assistant-send");
  send.disabled=!replying && (!configured || !conversation || !$("assistant-input").value.trim());
  send.setAttribute("aria-label",replying?"Interromper resposta":"Enviar mensagem");
  send.title=replying?"Interromper resposta":"Enviar (Ctrl+Enter)";
  if(send.dataset.icon!==(replying?"stop":"send")){
    send.dataset.icon=replying?"stop":"send";setIcon(send,send.dataset.icon);
  }
}

function renderAskOptions(){
  const options=$("ask-options"), configured=hasAI(), prompts=state.data.settings.quickPrompts;
  const fingerprint=JSON.stringify([configured,prompts]);
  if(options.dataset.prompts===fingerprint)return;
  options.dataset.prompts=fingerprint;
  const buttons=[];
  if(configured && prompts.length){
    const list=el("div",null,"quick-prompt-list");
    for(const prompt of prompts){
      const button=action(prompt.title,()=>sendMeetingQuestion(prompt));
      button.dataset.quickPrompt=prompt.id;
      list.append(button);
    }
    buttons.push(list);
  }else if(!configured){
    buttons.push(action("Configurar IA…",()=>showSettings("Modelos de IA"),"link"));
  }
  buttons.push(action("Editar prompts rápidos",()=>showSettings("Prompts rápidos"),"link","settings"));
  options.replaceChildren(...buttons);
}

async function sendMeetingQuestion(shortcut=null){
  const id=state.id, field=$("question"), text=shortcut?.prompt || field.value.trim(), busy="ask:"+id;
  if(!text||!hasAI()||!id||state.busy.has(busy))return;
  if(!shortcut){
    clearDraft("edit:"+id+":chatDraft");
    field.value="";
  }
  state.pendingAsk.set(id,{text,date:new Date().toISOString()});
  state.busy.add(busy);
  updateComposers();
  if(state.doc?.id===id)renderMeetingChat(state.doc);
  try{
    await flush();
    await api("ask",{id,text,quickPrompt:shortcut?.id});
    await refresh();
  }catch(error){
    if(!shortcut && state.id===id && !field.value.trim()){
      field.value=text;
      field.dispatchEvent(new Event("input"));
    }
    throw error;
  }finally{
    state.pendingAsk.delete(id);
    state.busy.delete(busy);
    if(state.page==="meeting" && state.id===id)await loadMeeting();
    else updateComposers();
  }
}

async function sendAssistant(retry=false){
  const id=state.archive?.selectedID;
  if(!id)return;
  if(state.busy.has("assistant:"+id)){
    await api("assistantCancel",{id});return;
  }
  const text=$("assistant-input").value.trim();
  if((!retry && !text)||!hasAI())return;
  clearDraft("conversation:"+id+":draft");
  if(!retry) $("assistant-input").value="";
  const conv=state.archive?.conversations.find(c=>c.id===id);
  if(conv){
    if(!retry){
      conv.messages.push({role:"user",text,date:new Date().toISOString()});
      conv.draft="";
      if(conv.messages.length===1 && conv.title==="Nova conversa") conv.title=text.split("\n")[0].slice(0,55);
    }
    conv.awaitingResponse=true; conv.responseError=null; conv.workingTool=null; conv.updatedAt=new Date().toISOString();
  }
  state.busy.add("assistant:"+id);
  drawChats();
  try{
    await flush();
    await api("assistant",{id,text,retry});
    await flush();
  }catch(e){
    if(!retry && id===state.archive?.selectedID && !$("assistant-input").value.trim()){
      $("assistant-input").value=text;
    }
    throw e;
  }finally{
    state.busy.delete("assistant:"+id);
    await assistant();
  }
}

async function zoom(direction){
  const current=state.data.settings.zoom;
  const next=direction===0?100:direction>0?(zoomSteps.find(v=>v>current)||200):([...zoomSteps].reverse().find(v=>v<current)||85);
  await saveSetting({zoom:next});
}

function renderUpdateBanner(){
  $("update-banner").hidden=!state.update;
  $("update-message").textContent=state.update?"Nova versão: "+state.update+" · Instalada: v"+state.data.version:"";
}
async function installUpdate(){
  if(state.recording)throw Error("Finalize a gravação antes de atualizar.");
  await flush();
  const button=$("update-install");
  button.disabled=true;button.textContent="Baixando…";
  try{await api("update",{tag:state.update});await api("restart");}
  finally{button.disabled=false;button.textContent="Atualizar";}
}
async function stopRecording(){
  const stoppedId=state.recording;
  await flush();await api("stop");
  if(stoppedId && state.page==="meeting" && state.id===stoppedId){
    state.finalizing=stoppedId;state.note="summary";showTabs();
    if(state.doc?.id===stoppedId)renderSummary(state.doc,false);
  }
  await refresh();await loadMeeting();
}
function setupDivider(){
  const divider=$("divider"),split=$("split");
  function setWidth(preference){
    const available=split.clientWidth-12;
    if(available<=0)return;
    const minNotes=available>=618?345:Math.floor(available*.48);
    const minInspector=available>=618?273:Math.floor(available*.38);
    const cap=Math.max(560,Math.min(760,635*state.data.settings.zoom/100));
    const width=Math.round(Math.min(cap,available-minNotes,Math.max(minInspector,preference ?? available/2)));
    split.style.setProperty("--detail",width+"px");
    divider.setAttribute("aria-valuemin",String(minInspector));
    divider.setAttribute("aria-valuemax",String(Math.min(cap,available-minNotes)));
    divider.setAttribute("aria-valuenow",String(width));
  }
  new ResizeObserver(()=>setWidth(state.openWidth)).observe(split);
  divider.onpointerdown=e=>{divider.setPointerCapture(e.pointerId);};
  divider.onpointermove=e=>{
    if(!divider.hasPointerCapture(e.pointerId))return;
    state.openWidth=split.getBoundingClientRect().right-e.clientX-6;
    setWidth(state.openWidth);
  };
  divider.onkeydown=e=>{
    if(!["ArrowLeft","ArrowRight"].includes(e.key))return;
    e.preventDefault();state.openWidth=$("inspector").clientWidth+(e.key==="ArrowLeft"?24:-24);setWidth(state.openWidth);
  };
}
async function init(){
  renderIcons();
  if(location.hash.startsWith("#settings=")){
    document.documentElement.classList.add("settings-window");
    for(const b of document.querySelectorAll("[data-close]")){
      b.onclick=()=>b.dataset.close==="settings"?run(()=>api("closeSettings")):$(b.dataset.close).close();
    }
    window.openAppSettings=section=>run(()=>showSettings(section));
    window.requestQuit=()=>run(()=>api("requestMainQuit"));
    await showSettings(decodeURIComponent(location.hash.slice(10)));
    setInterval(async()=>{
      if(!$("download-status"))return;
      try{
        const {progress}=await api("pinStatus");
        $("download-status").textContent=progress;
        $("download-cancel").hidden=!progress;
      }catch{}
    },500);
    window.anotaiReady=true;
    return;
  }
  for(const b of document.querySelectorAll("[data-close]"))b.onclick=()=>$(b.dataset.close).close();
  click("brand",async()=>{await flush();state.id=null;state.doc=null;$("search").value="";page("home");await refresh();});
  click("record",()=>state.recording?stopRecording():record());
  click("record-menu",()=>menu("Gravar em categoria",[
    ["Sem categoria",()=>record()],...state.data.categories.map(c=>[c.name,()=>record(c.id)]),
    ["Gravar somente microfone",()=>record(null,false)],["Verificar permissões…",showSetup]
  ]));
  click("add-category",()=>categoryEdit(null));
  click("settings-link",()=>showSettings());click("home-config",showSetup);
  click("finish-setup",()=>$("setup").close());
  click("finish-library-setup",async()=>{
    const welcome=await api("finishSetup");
    $("library-setup").close();await refresh();
    if(welcome)await openMeeting(welcome);
    await showSetup();
  });
  click("retry-library",()=>selectLibrary("retry"));
  click("choose-library",()=>selectLibrary("open"));
  click("theme-toggle",async()=>{
    const mode=state.data.settings.theme==="dark"?"light":"dark";
    await saveSetting({theme:mode});toast(mode==="dark"?"Tema escuro ativado":"Tema claro ativado");
  });
  click("quit",()=>window.requestQuit());
  click("assistant-link",()=>openAssistant());click("new-chat",()=>openAssistant(true));
  click("history-toggle",()=>$("assistant").classList.toggle("history-open"));
  click("assistant-config",()=>showSettings("Modelos de IA"));
  $("search").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>run(refresh),150);};
  $("chat-search").oninput=drawChats;
  $("notes").oninput=()=>{
    draft("edit",state.id,"notesMD",$("notes").value);
    $("summarize").disabled=state.busy.has("summarize:"+state.id)||!($("notes").value.trim()||state.doc?.transcript.length);
  };
  $("question").oninput=()=>{draft("edit",state.id,"chatDraft",$("question").value);updateComposers();};
  $("assistant-input").oninput=()=>{
    if(state.archive?.selectedID)draft("conversation",state.archive.selectedID,"draft",$("assistant-input").value);
    updateComposers();
  };
  for(const [id,field] of [["title","title"],["category","categoryID"],["template","templateID"]]){
    $(id).onchange=()=>run(async()=>{
      await api("edit",{id:state.id,field,value:$(id).value});await refresh();await loadMeeting();
    });
  }
  $("title").onkeydown=e=>{if(e.key==="Enter")e.target.blur();};
  $("note-tabs").onclick=e=>run(async()=>{
    if(e.target.dataset.tab){state.note=e.target.dataset.tab;showTabs();if(state.note==="prompt")await loadPrompt();}
  });
  $("side-tabs").onclick=e=>{if(e.target.dataset.tab){state.side=e.target.dataset.tab;showTabs();}};
  click("toggle-inspector",()=>{state.inspector=!state.inspector;showTabs();});
  click("copy-summary",()=>copyText(state.doc.enhancedMD));
  click("copy-prompt",async()=>{
    const id=state.id;
    await flush();await copyText(await api("prompt",{id}));
  });
  click("pause",async()=>status(await api("pause")));click("stop",stopRecording);
  click("dismiss-notice",()=>{state.dismissNotice=$("record-notice-text").textContent;$("record-notice").hidden=true;});
  click("summarize",()=>meetingJob("summarize","summarize",{},()=>{state.note="summary";}));
  click("resume-recording",()=>record(null,null,state.id));
  click("retranscribe",()=>meetingJob("retranscribe","retranscribe"));
  click("export",async()=>{
    const id=state.id;
    await flush();
    if(await api("export",{id}))toast("Reunião exportada.");
  });
  click("more",()=>menu("Ações da reunião",[
    ["Abrir pasta no Explorador",()=>api("open",{id:state.id})],
    ["Excluir reunião",async()=>{if(confirm("Excluir “"+state.doc.title+"” e mover para a Lixeira?")){
      await flush();await api("delete",{id:state.id});state.id=state.doc=null;page("home");await refresh();
      toast("Reunião movida para a Lixeira");
    }}]
  ]));
  click("update-notes",()=>showSettings("Atualizações"));
  click("update-install",installUpdate);
  click("update-dismiss",()=>{$("update-banner").hidden=true;});
  $("ask-form").onsubmit=e=>{
    e.preventDefault();
    run(sendMeetingQuestion);
  };
  $("assistant-form").onsubmit=e=>{e.preventDefault();run(sendAssistant);};
  for(const id of ["question","assistant-input"]){
    $(id).onkeydown=e=>{
      if(e.key==="Enter" && !e.shiftKey && !e.isComposing){e.preventDefault();e.target.form.requestSubmit();}
    };
  }
  document.addEventListener("keydown",e=>{
    if(!e.ctrlKey || e.altKey)return;
    const key=e.key.toLowerCase();let fn;
    const modal=document.querySelector("dialog[open]");
    if(key==="n"&&!modal)fn=e.shiftKey?()=>openAssistant(true):()=>record();
    if(key==="."&&state.recording&&!modal)fn=stopRecording;
    if(key===",")fn=()=>showSettings();
    if(["+","=","-","0"].includes(key))fn=()=>zoom(key==="0"?0:key==="-"?-1:1);
    if(fn){e.preventDefault();run(fn);}
  });
  window.requestQuit=()=>run(async()=>{await flush();await api("quit");});
  window.anotAIControl={start:()=>run(record),pause:()=>run(async()=>status(await api("pause"))),
    stop:()=>run(stopRecording),settings:()=>run(showSettings)};
  await refresh();
  setupDivider();
  if(!state.data.settings.setupComplete && !state.data.meetings.length && !state.data.libraryProblem)await showLibrarySetup();
  window.anotaiReady=true;repeatPoll=setTimeout(poll,700);
  if(state.data.updateCheck)api("checkUpdate").then(tag=>{state.update=tag;renderUpdateBanner();}).catch(()=>{});
}
window.addEventListener("pywebviewready",()=>run(init),{once:true});
