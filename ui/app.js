"use strict";

const $ = id => document.getElementById(id);
const state = {data:null, page:"home", id:null, doc:null, note:"notes", side:"transcript",
  section:"Geral", folded:new Set(), archive:null, busy:new Set(), revision:-1};
const drafts = new Map();
let writes = Promise.resolve(), refreshSerial = 0, searchTimer, toastTimer, repeatPoll;
const fmt = n => {
  const s = Math.floor(Math.max(0,n || 0)), m = Math.floor(s / 60);
  return (m >= 60 ? Math.floor(m/60) + ":" + String(m%60).padStart(2,"0") : m) + ":" + String(s%60).padStart(2,"0");
};
const dateLabel = s => new Date(s).toLocaleString("pt-BR", {dateStyle:"short",timeStyle:"short"});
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
function action(text,fn,cls="") {
  const b=el("button",text,cls); b.type="button"; b.onclick=()=>run(fn); return b;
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
  state.data=data; state.revision=data.status.revision;
  theme(); sidebar(); home(); status(data.status);
}
function sidebar() {
  const d=state.data, nav=$("library");nav.replaceChildren();
  for(const c of [...d.categories,{id:null,name:"Sem categoria"}]){
    const rows=d.meetings.filter(m=>(m.categoryID || null)===c.id);
    if(!rows.length && !c.id && d.categories.length) continue;
    const row=el("div",null,"category-row"), folded=state.folded.has(c.id) && !$("search").value;
    const toggle=action((folded?"▸ ":"▾ ")+c.name+" ("+rows.length+")",()=>{
      if(state.folded.has(c.id)) state.folded.delete(c.id); else state.folded.add(c.id); sidebar();
    });
    toggle.setAttribute("aria-expanded",String(!folded));row.append(toggle);
    if(c.id) row.append(action("⋯",()=>menu(c.name,[
      ["Gravar nesta categoria",()=>record(c.id)],["Renomear",()=>categoryEdit(c)],
      ["Excluir categoria",async()=>{if(confirm("Excluir a categoria e manter suas reuniões em Sem categoria?")){
        await api("category",{id:c.id,name:""});await refresh();if(state.id) await loadMeeting();}}]
    ]),"icon"));
    nav.append(row);
    if(!folded) for(const m of rows){
      const b=action("",()=>openMeeting(m.id),"meeting-item"+(state.page==="meeting"&&m.id===state.id?" selected":""));
      b.append(el("span",m.title),el("small",dateLabel(m.createdAt)+" · "+fmt(m.durationSeconds)+(m.hasSummary?" · Resumo":"")));
      nav.append(b);
    }
  }
  if(!d.meetings.length) nav.append(el("p",$("search").value?"Nenhuma reunião encontrada.":"Suas reuniões aparecerão aqui.","small"));
  $("version").textContent="AnotAI para Windows · "+d.version;
  $("assistant-link").classList.toggle("selected",state.page==="assistant");
}
function home(){
  const d=state.data, s=d.settings;
  $("home-audio").textContent=s.systemAudio?"Microfone (Eu) e áudio do computador (Outros).":"Somente microfone (Eu).";
  $("home-stt").textContent=s.engine==="local"?(d.models.includes(s.model)?"Whisper local · "+s.model:"Áudio salvo neste PC. Baixe o modelo "+s.model+" para transcrever.") :
    "Áudio enviado para "+s.engine+(s.fallback?" · reserva local, se instalada.":".");
  $("home-ai").textContent=s.autoEnhance?"Resumo automático ao parar · "+s.provider+".":"Geração manual, depois da reunião.";
  $("home-path").textContent=d.root;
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
async function record(category=null){
  if(state.busy.has("iniciar"))return;
  state.busy.add("iniciar");
  try{await flush();const id=await api("record",{category});await refresh();await openMeeting(id);}
  finally{state.busy.delete("iniciar");}
}
async function newNote(){
  await flush();const id=await api("new");await refresh();await openMeeting(id);$("notes").focus();
}
async function openMeeting(id){
  await flush();state.id=id;state.doc=null;state.note="notes";state.side="transcript";page("meeting");await loadMeeting();
}
async function loadMeeting(){
  const id=state.id;if(!id || state.page!=="meeting")return;
  const doc=await api("get",{id});if(id!==state.id||state.page!=="meeting")return;
  const previous=state.doc;state.doc=doc;
  if(document.activeElement!==$("title") || !previous)$("title").value=doc.title;
  if(!previous || (!drafts.has("edit:"+id+":notesMD") && $("notes").value===previous.notesMD))$("notes").value=doc.notesMD;
  if(!previous || (!drafts.has("edit:"+id+":chatDraft") && document.activeElement!==$("question")))$("question").value=doc.chatDraft||"";
  $("meeting-date").textContent=dateLabel(doc.createdAt)+" · "+fmt(doc.durationSeconds);
  choices($("category"),[["","Sem categoria"],...state.data.categories.map(c=>[c.id,c.name])],doc.categoryID);
  choices($("template"),state.data.templates.map(t=>[t.id,t.name]),doc.templateID);
  markdown($("summary"),doc.enhancedMD || "O resumo aparecerá aqui depois de selecionar Gerar resumo.");
  const seg=$("segments"),stick=seg.scrollHeight-seg.scrollTop-seg.clientHeight<55;
  seg.replaceChildren(...doc.transcript.map(s=>{
    const row=el("div",null,"seg"), label=el("small",s.speaker==="me"?"Eu":"Outros");label.append(el("time",fmt(s.start)));
    row.append(label,document.createTextNode(s.text));return row;
  }));
  if(!doc.transcript.length)seg.append(el("p","Os trechos reconhecidos aparecerão aqui.","muted"));
  if(stick)seg.scrollTop=seg.scrollHeight;
  bubbles($("messages"),doc.chat,"Pergunte sobre decisões, pendências ou próximos passos.");
  showTabs();if(state.note==="prompt")await loadPrompt();
}
function markdown(container,text){
  container.replaceChildren();let list=null;
  for(const line of (text || "").split("\n")){
    if(!line.trim()){list=null;continue;}
    if(/^[-*] /.test(line)){if(!list){list=el("ul");container.append(list);}list.append(el("li",line.slice(2)));continue;}
    list=null;const m=/^(#{1,6})\s+(.*)/.exec(line);
    container.append(el(m?(m[1].length===1?"h2":"h3"):"p",m?m[2]:line));
  }
}
function bubbles(box,messages,empty){
  const bottom=box.scrollHeight-box.scrollTop-box.clientHeight<60;
  box.replaceChildren(...messages.map(m=>{
    const row=el("div",null,"bubble");row.append(el("strong",m.role==="user"?"Você":"AnotAI"),document.createTextNode(m.text));return row;
  }));
  if(!messages.length)box.append(el("p",empty,"muted"));if(bottom)box.scrollTop=box.scrollHeight;
}
function showTabs(){
  for(const [bar,tab] of [["note-tabs",state.note],["side-tabs",state.side]]){
    for(const b of $(bar).querySelectorAll("button")){const active=b.dataset.tab===tab;b.classList.toggle("selected",active);b.setAttribute("aria-pressed",String(active));}
  }
  $("notes").hidden=state.note!=="notes";$("summary").hidden=state.note!=="summary";$("prompt-pane").hidden=state.note!=="prompt";
  $("transcript-pane").hidden=state.side!=="transcript";$("chat-pane").hidden=state.side!=="chat";
}
async function loadPrompt(){const id=state.id;await flush();const value=await api("prompt",{id});if(state.id===id)$("prompt").textContent=value;}
async function copyText(text){
  if(navigator.clipboard?.writeText){try{await navigator.clipboard.writeText(text);toast("Copiado.");return;}catch{}}
  const area=el("textarea");area.value=text;(document.querySelector("dialog[open]")||document.body).append(area);area.select();
  const ok=document.execCommand("copy");area.remove();if(!ok)throw Error("Não foi possível copiar.");toast("Copiado.");
}
async function meetingJob(name,btn,args={},after){
  const id=state.id,b=$(btn);if(b.disabled)return;const original=b.textContent;
  b.disabled=true;b.textContent="Processando…";
  try{await flush();await api(name,{id,...args});await refresh();if(state.page==="meeting"&&state.id===id){if(after)after();await loadMeeting();}}
  finally{b.disabled=false;b.textContent=original;}
}
function status(s){
  const recording=Boolean(s.meeting),live=recording&&!s.finalizing;
  $("record-bar").hidden=!recording;$("record").disabled=$("home-record").disabled=recording;$("record-menu").disabled=recording;
  $("record-state").textContent=s.finalizing?"Finalizando":s.paused?"Em pausa":"● Gravando";
  $("elapsed").textContent=fmt(s.seconds);$("mic-level").value=s.levels?.me || 0;$("system-level").value=s.levels?.them || 0;
  $("pause").textContent=s.paused?"Retomar":"Pausar";$("pause").disabled=$("stop").disabled=!live;
  const notices=[...(s.warnings || []),s.notice,...(state.data?.warnings||[])].filter(Boolean);
  $("record-notice").hidden=!notices.length;$("record-notice").textContent=notices.join(" · ");
  if($("download-status"))$("download-status").textContent=s.progress;
}
async function poll(){
  try{
    const s=await api("status");status(s);
    if(s.revision!==state.revision){await refresh();await loadMeeting();}
  }catch(e){toast(e.message);}
  finally{repeatPoll=setTimeout(poll,900);}
}

async function assistant(actionName="list",id="",text=""){
  const data=await api("conversation",{action:actionName,id,text});state.archive=data;
  if(state.page==="assistant")drawChats();
}
function drawChats(){
  const ar=state.archive, c=ar.conversations.find(x=>x.id===ar.selectedID), q=$("chat-search").value.toLowerCase();
  const nav=$("conversations");nav.replaceChildren();
  for(const row of ar.conversations){
    if(q && !(row.title+" "+row.messages.map(m=>m.text).join(" ")).toLowerCase().includes(q))continue;
    nav.append(action(row.title,async()=>{await flush();await assistant("select",row.id);},"chat-item"+(row===c?" selected":"")));
  }
  $("chat-title").textContent=c?.title || "Conversas";$("chat-more").disabled=!c;
  $("assistant-input").value=c?.draft || "";
  bubbles($("assistant-messages"),c?.messages || [],"Consulte suas reuniões e retome conversas anteriores.");
}
async function openAssistant(create=false){
  await flush();page("assistant");await assistant();
  if(create || !state.archive.conversations.length)await assistant("new");
  $("assistant-input").focus();
}
async function saveSetting(patch,keys) {
  state.data.settings=await api("settings",{patch,keys});theme();home();
}
const sections=["Geral","Gravação","Transcrição","Modelos de IA","Modelos de notas","Servidor MCP","Atualizações"];
const providers=[["auto","Automático"],["groq","Groq"],["gemini","Google Gemini"],["anthropic","Anthropic Claude"],["openai","OpenAI e compatíveis"],["ollama","Ollama local"]];
const engines=[["local","Whisper local"],["groq","Groq"],["openai","OpenAI"],["openrouter","OpenRouter"]];
const modelList=[["tiny","Tiny · 75 MiB"],["base","Base · 142 MiB"],["small","Small · 466 MiB"],["large-v3-turbo","Large v3 Turbo · 1,5 GiB"]];
function settingField(container,label,control){
  const field=el("label",null,"setting");field.append(el("span",label),control);container.append(field);return control;
}
function selectField(container,label,items,value,change) {
  const field=el("select");choices(field,items,value);field.onchange=()=>run(()=>change(field.value));return settingField(container,label,field);
}
function textField(container,label,value,save){
  const field=el("input");field.value=value;field.onchange=()=>run(()=>save(field.value.trim()));return settingField(container,label,field);
}
function checkField(container,label,key){
  const field=el("input");field.type="checkbox";field.checked=state.data.settings[key];
  const line=el("label",null,"check");line.append(field,document.createTextNode(label));container.append(line);
  field.onchange=()=>run(async()=>{await saveSetting({[key]:field.checked});await settingsSection(state.section);});
}
function buttonRow(container,...buttons){const row=el("div",null,"settings-actions");row.append(...buttons);container.append(row);}
function keysField(container,key,label){
  const area=el("textarea");area.rows=2;area.placeholder="Uma chave por linha";
  const count=state.data.settings.keyCounts[key] || 0;
  settingField(container,label+" · "+count+" salva(s)",area);
  buttonRow(container,action("Salvar chaves",async()=>{
    if(!area.value.trim() && count && !confirm("Remover as chaves salvas deste provedor?"))return;
    await saveSetting({}, {[key]:area.value});area.value="";await settingsSection(state.section);toast("Chaves atualizadas.");
  }));
}
async function showSettings(section="Geral"){
  await flush();await refresh();
  if(!$("settings").open)$("settings").showModal();
  await settingsSection(section);
}
async function settingsSection(section){
  state.section=section;
  const nav=$("settings-nav"), box=$("settings-content"),s=state.data.settings;
  nav.replaceChildren(...sections.map(x=>action(x,()=>settingsSection(x),x===section?"selected":"")));
  box.replaceChildren(el("h3",section));box.scrollTop=0;
  const select=(label,key,items,transform=v=>v)=>selectField(box,label,items,s[key],async value=>{
    await saveSetting({[key]:transform(value)});await settingsSection(section);
  });
  const text=(label,key)=>textField(box,label,s[key],v=>saveSetting({[key]:v}));
  if(section==="Geral"){
    select("Aparência","theme",[["light","Claro"],["dark","Escuro"],["auto","Seguir o Windows"]]);
    select("Zoom da interface","zoom",[85,100,115,130,150,175,200].map(n=>[n,n+"%"]),Number);
    checkField(box,"Gerar resumo automaticamente ao encerrar a gravação","autoEnhance");
    box.append(el("h3","Pasta da biblioteca"),el("p",state.data.root));
    const change=async copy=>{await flush();const d=await api("library",{copy});if(d){
      state.id=null;state.doc=null;state.data=d;page("home");await refresh();await settingsSection("Geral");}};
    buttonRow(box,action("Abrir outra biblioteca",()=>change(false)),action("Copiar para pasta vazia",()=>change(true)),
      action("Mostrar no Explorador",()=>api("open")));
  }else if(section==="Gravação"){
    checkField(box,"Capturar o áudio do computador (Outros)","systemAudio");checkField(box,"Mostrar controle flutuante","floating");
    text("Lembrete de gravação para copiar","consent");
    buttonRow(box,action("Copiar lembrete",()=>copyText(state.data.settings.consent)),action("Permissão de microfone do Windows",()=>api("privacy")));
    try{const d=await api("devices");if(state.section!==section)return;
      for(const [key,label,items] of [["micDevice","Microfone (Eu)",d.mics],["systemDevice","Saída de áudio (Outros)",d.loops]]){
        select(label,key,[["","Padrão do Windows"],...items.map(i=>[i.id,i.name])],v=>v===""?null:Number(v));
      }
    }catch(e){if(state.section===section)box.append(el("p","Dispositivos indisponíveis. "+e.message));}
  }else if(section==="Transcrição"){
    select("Mecanismo","engine",engines);select("Idioma","language",[["pt","Português"],["en","Inglês"],["es","Espanhol"],["auto","Detectar idioma"]]);
    select("Duração dos trechos","interval",[12,20,60,300,480].map(v=>[v,v+" segundos"]),Number);
    if(s.engine!=="local"){
      text("Modelo de transcrição","stt_"+s.engine+"Model");keysField(box,"stt_"+s.engine,"Chaves de "+s.engine);
      checkField(box,"Usar Whisper local se a nuvem falhar","fallback");
    }
    select("Modelo Whisper local","model",modelList);
    if(state.data.models.includes(s.model))box.append(el("p","Modelo disponível neste computador."));
    else buttonRow(box,action("Baixar modelo "+s.model,async()=>{
      await api("model",{model:s.model});await refresh();if(state.section==="Transcrição")await settingsSection("Transcrição");toast("Modelo instalado.");
    }));
    const progress=el("span",null,"small");progress.id="download-status";box.append(progress);
  }else if(section==="Modelos de IA"){
    select("Provedor para resumos e conversas","provider",providers);
    const showProvider=p=>{
      area.replaceChildren();const title=providers.find(x=>x[0]===p)[1];area.append(el("h3",title));
      if(p==="ollama"||p==="openai")textField(area,"URL base",s[p+"URL"],v=>saveSetting({[p+"URL"]:v}));
      textField(area,"Modelo",s[p+"Model"],v=>saveSetting({[p+"Model"]:v}));
      if(p!=="ollama")keysField(area,p,"Chaves de API");
    };
    const area=el("div");if(s.provider==="auto"){
      box.append(el("p","A ordem automática é Groq, Gemini, Claude, OpenAI e Ollama. Sem um provedor, o resumo reúne notas e trechos localmente."));
      selectField(box,"Configurar provedor",providers.slice(1),"groq",showProvider);
    }
    box.append(area);showProvider(s.provider==="auto"?"groq":s.provider);
  }else if(section==="Modelos de notas"){
    const editTemplate=async t=>{
      const name=await enter("Modelo de resumo","Nome",t?.name||"");if(!name?.trim())return;
      const headings=await enter("Seções do resumo","Uma seção por linha",t?.sections.map(x=>x.title).join("\n")||"");
      if(headings===null)return;
      await api("template",{id:t?.id,name,headings});await refresh();await settingsSection(section);
    };
    buttonRow(box,action("Criar modelo",()=>editTemplate(null)));
    for(const t of state.data.templates){
      box.append(el("h3",t.name),el("p",t.sections.map(x=>x.title).join(" · ")));
      if(!t.isBuiltin)buttonRow(box,action("Editar",()=>editTemplate(t)),action("Excluir",async()=>{
        if(confirm("Excluir este modelo personalizado?")){await api("template",{id:t.id,name:"",headings:""});await refresh();await settingsSection(section);}
      }));
    }
  }else if(section==="Servidor MCP"){
    checkField(box,"Ativar servidor local e conexão com a janela aberta","mcpEnabled");
    textField(box,"Porta HTTP",s.mcpPort,v=>saveSetting({mcpPort:Number(v)}));
    box.append(el("p","Clientes stdio podem iniciar AnotAI-cli.exe com o argumento --mcp."));
    if(s.mcpEnabled){box.append(el("p","http://127.0.0.1:"+s.mcpPort+"/mcp"));buttonRow(box,action("Copiar token Bearer",async()=>copyText(await api("mcpToken"))));}
  }else{
    box.append(el("p","Versão instalada · "+state.data.version));
    buttonRow(box,action("Verificar atualizações",async()=>{
      const tag=await api("checkUpdate");
      if(!tag){toast("Você está na versão mais recente disponível.");return;}
      buttonRow(box,action("Baixar "+tag,async()=>{await api("update",{tag});
        buttonRow(box,action("Instalar e reiniciar",async()=>{await flush();await api("restart");}));}));
    }));
  }
}
async function zoom(direction){
  const steps=[85,100,115,130,150,175,200], current=state.data.settings.zoom;
  const next=direction===0?100:direction>0?(steps.find(v=>v>current)||200):([...steps].reverse().find(v=>v<current)||85);
  await saveSetting({zoom:next});
}
async function init(){
  for(const b of document.querySelectorAll("[data-close]"))b.onclick=()=>$(b.dataset.close).close();
  click("brand",async()=>{await flush();state.id=null;state.doc=null;$("search").value="";page("home");await refresh();});
  click("new-note",newNote);click("record",()=>record());click("home-record",()=>record());
  click("record-menu",()=>menu("Gravar em categoria",[["Sem categoria",()=>record()],...state.data.categories.map(c=>[c.name,()=>record(c.id)])]));
  click("add-category",()=>categoryEdit(null));click("settings-link",()=>showSettings());click("home-config",()=>showSettings("Gravação"));
  click("assistant-link",()=>openAssistant());click("new-chat",()=>openAssistant(true));
  $("search").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>run(refresh),150);};$("chat-search").oninput=drawChats;
  $("notes").oninput=()=>draft("edit",state.id,"notesMD",$("notes").value);
  $("question").oninput=()=>draft("edit",state.id,"chatDraft",$("question").value);
  $("assistant-input").oninput=()=>draft("conversation",state.archive.selectedID,"draft",$("assistant-input").value);
  for(const [id,field] of [["title","title"],["category","categoryID"],["template","templateID"]]){
    $(id).onchange=()=>run(async()=>{await api("edit",{id:state.id,field,value:$(id).value});await refresh();await loadMeeting();});
  }
  $("note-tabs").onclick=e=>run(async()=>{if(e.target.dataset.tab){state.note=e.target.dataset.tab;showTabs();if(state.note==="prompt")await loadPrompt();}});
  $("side-tabs").onclick=e=>{if(e.target.dataset.tab){state.side=e.target.dataset.tab;showTabs();}};
  click("copy-prompt",()=>copyText($("prompt").textContent));click("pause",async()=>status(await api("pause")));
  click("stop",async()=>{await flush();await api("stop");await refresh();await loadMeeting();});
  click("summarize",()=>meetingJob("summarize","summarize",{},()=>{state.note="summary";}));
  click("retranscribe",()=>meetingJob("retranscribe","retranscribe"));
  click("more",()=>menu("Ações da reunião",[
    ["Exportar notas, resumo e transcrição",async()=>{await flush();await api("export",{id:state.id,part:"all"});}],
    ["Exportar resumo",()=>api("export",{id:state.id,part:"summary"})],["Abrir pasta da reunião",()=>api("open",{id:state.id})],
    ["Mover para Lixeira",async()=>{if(confirm("Mover esta reunião para a Lixeira da biblioteca?")){
      await flush();await api("delete",{id:state.id});state.id=null;state.doc=null;page("home");await refresh();}}]
  ]));
  $("ask-form").onsubmit=e=>{e.preventDefault();const text=$("question").value.trim(),id=state.id;
    run(async()=>{if(!text)return;await meetingJob("ask","ask-send",{text});if(state.id===id && $("question").value.trim()===text)$("question").value="";});};
  $("ask-form").querySelector("button").id="ask-send";
  $("assistant-form").onsubmit=e=>{e.preventDefault();run(async()=>{
    const id=state.archive.selectedID,text=$("assistant-input").value.trim();if(!text || !id || state.busy.has(id))return;
    state.busy.add(id);try{await flush();await api("assistant",{id,text});await flush();await assistant();}finally{state.busy.delete(id);}
  });};
  click("chat-more",()=>{const id=state.archive.selectedID,c=state.archive.conversations.find(x=>x.id===id);
    menu("Conversa",[["Renomear",async()=>{const text=await enter("Renomear conversa","Título",c.title);if(text?.trim())await assistant("rename",id,text);}],
      ["Excluir",async()=>{if(confirm("Excluir esta conversa?")){await flush();await assistant("delete",id);if(!state.archive.selectedID)await assistant("new");}}]]);});
  const divider=$("divider"),split=$("split");let detail=37;
  function splitAt(v){detail=Math.min(65,Math.max(25,v));split.style.setProperty("--detail",detail+"%");}
  divider.onpointerdown=e=>{divider.setPointerCapture(e.pointerId);};
  divider.onpointermove=e=>{if(divider.hasPointerCapture(e.pointerId)){const rect=split.getBoundingClientRect();splitAt((rect.right-e.clientX)*100/rect.width);}};
  divider.onkeydown=e=>{if(["ArrowLeft","ArrowRight"].includes(e.key)){e.preventDefault();splitAt(detail+(e.key==="ArrowLeft"?2:-2));}};
  document.addEventListener("keydown",e=>{
    if(!e.ctrlKey || e.altKey)return;
    const key=e.key.toLowerCase();let fn;
    if(key==="n")fn=e.shiftKey?()=>openAssistant(true):newNote;
    if(key===",")fn=()=>showSettings();
    if(["+","=","-","0"].includes(key))fn=()=>zoom(key==="0"?0:key==="-"?-1:1);
    if(fn){e.preventDefault();run(fn);}
  });
  window.requestQuit=()=>run(async()=>{await flush();await api("quit");});
  await refresh();window.anotaiReady=true;repeatPoll=setTimeout(poll,700);
}
window.addEventListener("pywebviewready",()=>run(init),{once:true});
