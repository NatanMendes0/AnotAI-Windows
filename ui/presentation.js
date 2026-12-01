"use strict";

function icon(name) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  svg.classList.add("glyph");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("viewBox", "0 0 24 24");
  const use = document.createElementNS(namespace, "use");
  use.setAttribute("href", "icons.svg#" + name);
  svg.append(use);
  return svg;
}

function setIcon(element, name) {
  const old = element.querySelector(":scope > .glyph");
  if (old) old.replaceWith(icon(name));
  else element.prepend(icon(name));
}

function renderIcons(root = document) {
  for (const element of root.querySelectorAll("[data-icon]")) setIcon(element, element.dataset.icon);
}

function renderMarkdown(container, source) {
  const tags = new Set(["A", "BLOCKQUOTE", "BR", "CODE", "DEL", "EM", "H1", "H2", "H3", "H4", "H5",
    "H6", "HR", "LI", "OL", "P", "PRE", "STRONG", "TABLE", "TBODY", "TD", "TH", "THEAD", "TR", "UL", "INPUT"]);
  const template = document.createElement("template");
  template.innerHTML = marked.parse(source || "", {gfm: true});
  function safe(node) {
    if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.textContent);
    if (!(node.nodeType === Node.ELEMENT_NODE && tags.has(node.tagName))) return document.createTextNode("");
    if (node.tagName === "INPUT" && node.type !== "checkbox") return document.createTextNode("");
    const output = document.createElement(node.tagName);
    if (node.tagName === "INPUT") {
      output.type = "checkbox";
      output.disabled = true;
      output.checked = node.checked;
    }
    if (node.tagName === "A") {
      const href = node.getAttribute("href") || "";
      try {
        const url = new URL(href);
        if (url.protocol === "https:" || url.protocol === "http:") {
          output.href = url.href;
          output.target = "_blank";
          output.rel = "noopener noreferrer";
        }
      } catch {}
    }
    if (node.tagName === "OL" && node.hasAttribute("start")) output.start = node.start;
    output.append(...Array.from(node.childNodes, safe));
    if (node.tagName === "TABLE") {
      const area = document.createElement("div");
      area.className = "table-scroll";
      area.append(output);
      return area;
    }
    return output;
  }
  container.replaceChildren(...Array.from(template.content.childNodes, safe));
}

function speechGroups(segments, gap = 6, span = 45) {
  const groups = [];
  for (const segment of [...segments].sort((a, b) => a.start - b.start)) {
    const text = segment.text.trim();
    if (!text) continue;
    const previous = groups.at(-1);
    if (previous && previous.speaker === segment.speaker && segment.start - previous.end <= gap &&
        segment.end - previous.start <= span) {
      previous.text += " " + text;
      previous.end = Math.max(previous.end, segment.end);
    } else groups.push({...segment, text});
  }
  return groups;
}

function clamp01(value) {
  return Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0;
}

function equalizerBarLevels(values = [], count = 16) {
  if (count <= 0) return [];
  const current = clamp01(values.at(-1) ?? 0);
  if (current <= 0.002) return Array(count).fill(0);

  const prev1 = clamp01(values.at(-2) ?? current);
  const prev2 = clamp01(values.at(-3) ?? prev1);
  const boosted = Math.sqrt(current);
  const flux = Math.abs(current - prev1) * 0.65 + Math.abs(prev1 - prev2) * 0.35;
  const mid = (count - 1) / 2;

  return Array.from({length: count}, (_, index) => {
    const normDist = mid > 0 ? Math.abs(index - mid) / mid : 0;
    const bell = 1 - 0.45 * normDist * normDist;
    const phase = current * 14 + flux * 19;
    const bandWave = 0.72 + 0.28 * Math.sin(index * 1.45 + phase);
    return Math.min(1, Math.max(0.08, boosted * bell * bandWave));
  });
}

function setMeter(element, values = [], available = true, compact = false) {
  const count = compact ? 9 : 16;
  if (element.childElementCount !== count) {
    element.replaceChildren(...Array.from({length: count}, () => document.createElement("i")));
  }
  const levels = available ? equalizerBarLevels(values, count) : Array(count).fill(0);
  element.closest(".source-meter")?.classList.toggle("inactive", !available);
  element.setAttribute("role", "meter");
  element.setAttribute("aria-valuemin", "0");
  element.setAttribute("aria-valuemax", "100");
  element.setAttribute("aria-valuenow", String(Math.round(clamp01(values.at(-1) ?? 0) * 100)));
  Array.from(element.children).forEach((bar, index) => {
    const level = levels[index] || 0;
    bar.style.setProperty("--level", String(level));
    bar.classList.toggle("active", level > 0.002);
  });
}
