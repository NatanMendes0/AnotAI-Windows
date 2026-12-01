"use strict";
window.addEventListener("pywebviewready",async()=>{
  const $=id=>document.getElementById(id), notes=$("quick");let key, saved="", edits=Promise.resolve(), dirty=0;
  async function api(name,args={}){
    const r=await window.pywebview.api.call(name,args);
    if(!r.ok)throw Error(r.error);
    return r.value;
  }
  function error(e){$("state").textContent=e.message;}
  async function tick(){
    try{
      const s=await api("status");
      if(!s.meeting || s.finalizing)return;
      key=s.meeting;
      const doc=await api("get",{id:key});
      if(!dirty && (notes.disabled || notes.value===saved)){saved=doc.notesMD;notes.value=saved;}
      notes.disabled=false;
      const sec=Math.floor(s.seconds);$("time").textContent=Math.floor(sec/60)+":"+String(sec%60).padStart(2,"0");
      $("pause").textContent=s.paused?"Retomar":"Pausar";$("state").textContent=s.paused?"Em pausa":"Gravando";
    }catch(e){error(e);}
    setTimeout(tick,700);
  }
  notes.oninput=()=>{
    const value=notes.value,id=key;dirty++;
    edits=edits.catch(error).then(async()=>{try{await api("edit",{id,field:"notesMD",value});saved=value;}finally{dirty--;}});
    edits.catch(error);
  };
  $("pause").onclick=()=>api("pause").catch(error);
  $("stop").onclick=()=>edits.then(()=>api("stop")).catch(error);
  $("open").onclick=()=>api("show").catch(error);
  try{
    const d=await api("overview"),s=d.settings;
    document.documentElement.dataset.theme=s.theme==="auto"?(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"):s.theme;
    document.documentElement.style.setProperty("--scale",s.zoom/100);
  }catch(e){error(e);}
  await tick();
},{once:true});
