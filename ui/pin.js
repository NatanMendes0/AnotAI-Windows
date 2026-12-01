"use strict";

window.addEventListener("pywebviewready", async () => {
  const $ = id => document.getElementById(id), notes = $("quick");
  let key, saved = "", edits = Promise.resolve(), dirty = 0, lastRead = 0;
  renderIcons();

  async function api(name, args = {}) {
    const result = await window.pywebview.api.call(name, args);
    if (!result.ok) throw Error(result.error);
    return result.value;
  }
  function error(value) { $("pin-state").textContent = value.message; }

  async function tick() {
    try {
      const status = await api("pinStatus");
      if (!status.meeting || status.finalizing) return;
      key = status.meeting;
      setMeter($("pin-mic"),status.paused?[]:status.meters?.me,status.sources?.includes("me"));
      setMeter($("pin-system"),status.paused?[]:status.meters?.them,status.sources?.includes("them"));
      const elapsed = Math.floor(status.seconds);
      $("time").textContent = Math.floor(elapsed/60)+":"+String(elapsed%60).padStart(2,"0");
      const pause = status.paused ? "Retomar" : "Pausar";
      if ($("pause").title !== pause) {
        $("pause").title = pause;
        $("pause").setAttribute("aria-label", pause);
        setIcon($("pause"), status.paused ? "resume" : "pause");
      }
      if (!$("quick-panel").hidden && Date.now() - lastRead >= 550) {
        lastRead = Date.now();
        const entry = await api("get", {id:key});
        if (!dirty && (notes.disabled || notes.value === saved)) {
          saved = entry.notesMD;
          notes.value = saved;
        }
        if (notes.disabled) {
          notes.disabled = false;
          notes.focus();
        }
      }
    } catch (failure) { error(failure); }
    setTimeout(tick, 100);
  }
  notes.oninput = () => {
    const value = notes.value, id = key;
    dirty++;
    edits = edits.catch(error).then(async () => {
      try { await api("edit", {id, field:"notesMD", value}); saved = value; }
      finally { dirty--; }
    });
    edits.catch(error);
  };

  $("quick-toggle").onclick = async () => {
    const next = $("quick-panel").hidden;
    try {
      await api("pinNotes", {open:next});
      $("quick-panel").hidden = !next;
      $("quick-toggle").setAttribute("aria-expanded",String(next));
      if (next) { lastRead = 0; notes.focus(); }
    } catch (failure) { error(failure); }
  };
  $("pause").onclick = () => api("pause").catch(error);
  $("stop").onclick = () => edits.then(() => api("stop")).catch(error);
  $("open").onclick = () => api("show").catch(error);
  try {
    const {settings} = await api("pinStyle");
    document.documentElement.dataset.theme = settings.theme === "auto"
      ? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light") : settings.theme;
    document.documentElement.style.setProperty("--scale", settings.zoom/100);
  } catch (failure) { error(failure); }
  await tick();
}, {once:true});
