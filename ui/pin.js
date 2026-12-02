"use strict";

window.addEventListener("pywebviewready", async () => {
  const $ = id => document.getElementById(id), notes = $("quick");
  const notesMode = location.hash === "#notes";
  let key, saved = "", edits = Promise.resolve(), dirty = 0, lastRead = 0, closing = false, unsaved = false;
  renderIcons();

  if (notesMode) {
    document.body.classList.add("notes-mode");
    document.title = "Anotações rápidas — anotAI";
    $("pin-bar").hidden = true;
    $("quick-panel").hidden = false;
  }

  async function api(name, args = {}) {
    const result = await window.pywebview.api.call(name, args);
    if (!result.ok) throw Error(result.error);
    return result.value;
  }
  function error(value) {
    const text = value?.message || String(value);
    $("pin-state").textContent = text;
    if (!notesMode) $("pin-bar").title = text;
  }

  async function tick() {
    try {
      const status = await api("pinStatus");
      if (!status.meeting || status.finalizing) return;
      key = status.meeting;
      if (notesMode) {
        if (Date.now() - lastRead >= 550) {
          lastRead = Date.now();
          const entry = await api("get", {id: key});
          if (!closing && !dirty && !unsaved) {
            saved = entry.notesMD || "";
            notes.value = saved;
          }
          if (!closing && notes.disabled) {
            notes.disabled = false;
            notes.focus();
          }
        }
      } else {
        setMeter($("pin-mic"), status.paused ? [] : status.meters?.me, status.sources?.includes("me"), true);
        setMeter($("pin-system"), status.paused ? [] : status.meters?.them, status.sources?.includes("them"), true);
        const elapsed = Math.floor(status.seconds || 0);
        $("time").textContent = Math.floor(elapsed / 60) + ":" + String(elapsed % 60).padStart(2, "0");
        const pause = status.paused ? "Retomar" : "Pausar";
        if ($("pause").title !== pause) {
          $("pause").title = pause;
          $("pause").setAttribute("aria-label", pause);
          setIcon($("pause"), status.paused ? "resume" : "pause");
        }
        const open = Boolean(status.quickNotes);
        $("quick-toggle").classList.toggle("selected", open);
        $("quick-toggle").setAttribute("aria-expanded", String(open));
      }
    } catch (failure) { error(failure); }
    setTimeout(tick, notesMode ? 200 : 100);
  }

  if (notesMode) {
    notes.oninput = () => {
      const value = notes.value, id = key;
      if (!id) return;
      dirty++;
      unsaved = true;
      edits = edits.catch(error).then(async () => {
        try {
          await api("edit", {id, field: "notesMD", value});
          saved = value;
          unsaved = notes.value !== saved;
        }
        finally { dirty--; }
      });
      edits.catch(error);
    };
    window.closeQuickNotes = async () => {
      if (closing) return;
      closing = true;
      notes.disabled = true;
      try {
        await edits.catch(error);
        if (key && unsaved) await api("edit", {id: key, field: "notesMD", value: notes.value});
        await api("pinNotes", {open: false});
      } catch (failure) {
        error(failure);
        closing = false;
        notes.disabled = false;
        await api("pinNotesSaveFailed").catch(error);
      }
    };
    $("close-quick").onclick = () => window.closeQuickNotes();
    $("open").onclick = () => edits.catch(error).then(() => api("show")).catch(error);
    window.addEventListener("keydown", event => {
      if (event.key === "Escape") window.closeQuickNotes();
    });
  } else {
    $("quick-toggle").onclick = () => api("pinNotes", {open: true}).catch(error);
    $("pause").onclick = () => api("pause").catch(error);
    $("stop").onclick = () => api("stop").catch(error);
  }

  try {
    const {settings} = await api("pinStyle");
    document.documentElement.dataset.theme = settings.theme === "auto"
      ? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light") : settings.theme;
    if (notesMode) document.documentElement.style.setProperty("--scale", settings.zoom / 100);
  } catch (failure) { error(failure); }
  await tick();
  window.anotaiPinReady = true;
}, {once: true});
