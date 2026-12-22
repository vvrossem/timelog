"use strict";
// the controls, and the day loaded

// --- controls ------------------------------------------------------------------------------------

function drawFilters() {
  for (const button of document.querySelectorAll(".filter")) button.setAttribute("aria-pressed", String(focus.has(button.dataset.kind)));
  $("filters").classList.toggle("focusing", focus.size > 0);
  $("show-all").hidden = focus.size === 0;
  if (view && view.bounds) {
    drawChart();
    drawGroups();
  }
}

for (const button of document.querySelectorAll(".filter")) {
  button.addEventListener("click", () => {
    const kind = button.dataset.kind;
    if (focus.has(kind)) focus.delete(kind);
    else focus.add(kind);
    drawFilters();
  });
}
$("show-all").addEventListener("click", () => { focus.clear(); drawFilters(); });
// the theme: auto follows the system, else light or dark, kept in this browser
{
  const theme = $("theme");
  let saved = "auto";
  try { saved = localStorage.getItem("timelog-theme") || "auto"; } catch (e) { /* the system's */ }
  theme.value = ["light", "dark"].includes(saved) ? saved : "auto";
  theme.addEventListener("change", () => {
    if (theme.value === "auto") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.dataset.theme = theme.value;
    try { localStorage.setItem("timelog-theme", theme.value); } catch (e) { /* not kept */ }
  });
}

// the panel's width: dragged at its handle, by arrows, or wide/narrow at a click; kept in this browser
{
  const cols = document.querySelector(".cols"), handle = $("handle"), wide = $("detail-wide"), detail = $("detail");
  const limits = () => ({ min: 320, max: Math.max(320, Math.round(cols.getBoundingClientRect().width * 0.75)) });
  const currentWidth = () => Math.round(detail.getBoundingClientRect().width);
  const keep = (px) => { try { localStorage.setItem("timelog-detail-w", String(px)); } catch (e) { /* not kept */ } };
  const show = () => {
    const w = currentWidth(), isWide = w >= cols.getBoundingClientRect().width * 0.58;
    detail.classList.toggle("wide", isWide);
    wide.setAttribute("aria-pressed", String(isWide));
    wide.textContent = isWide ? "Narrower" : "Wider";
    const { min, max } = limits();
    handle.setAttribute("aria-valuemin", String(min));
    handle.setAttribute("aria-valuemax", String(max));
    handle.setAttribute("aria-valuenow", String(w));
  };
  const set = (px, remember = true) => {
    const { min, max } = limits();
    const w = Math.min(max, Math.max(min, Math.round(px)));
    cols.style.setProperty("--detail-w", w + "px");
    if (remember) keep(w);
    show();
  };
  const toggle = () => {
    if (wide.getAttribute("aria-pressed") === "true") {
      cols.style.removeProperty("--detail-w");
      try { localStorage.removeItem("timelog-detail-w"); } catch (e) { /* not kept */ }
      show();
    } else {
      set(cols.getBoundingClientRect().width * 0.62);
    }
  };
  let saved = null;
  try { saved = Number(localStorage.getItem("timelog-detail-w")); } catch (e) { /* default */ }
  if (saved) cols.style.setProperty("--detail-w", saved + "px");
  handle.addEventListener("pointerdown", (ev) => {
    handle.setPointerCapture(ev.pointerId);
    handle.classList.add("dragging");
    cols.classList.add("dragging");
  });
  handle.addEventListener("pointermove", (ev) => {
    if (!handle.hasPointerCapture(ev.pointerId)) return;
    set(cols.getBoundingClientRect().right - ev.clientX - 8, false);
  });
  const stop = (ev) => {
    if (!handle.hasPointerCapture(ev.pointerId)) return;
    handle.releasePointerCapture(ev.pointerId);
    handle.classList.remove("dragging");
    cols.classList.remove("dragging");
    keep(currentWidth());
  };
  handle.addEventListener("pointerup", stop);
  handle.addEventListener("pointercancel", stop);
  handle.addEventListener("dblclick", toggle);
  handle.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") set(currentWidth() + 40);
    else if (ev.key === "ArrowRight") set(currentWidth() - 40);
    else if (ev.key === "Enter") toggle();
    else return;
    ev.preventDefault();
  });
  wide.addEventListener("click", toggle);
  window.addEventListener("resize", show);
  show();
}

$("add-time").addEventListener("click", () => view && showAddTime());
$("undo-change").addEventListener("click", () => view && undoChange());
// pressed, it doesn't take the focus: leaving the field open would save it
$("undo-change").addEventListener("mousedown", (ev) => ev.preventDefault());
// Ctrl+Z outside a field: the last change made here taken back; in a field, the field's own undo
document.addEventListener("keydown", (ev) => {
  if (!(ev.ctrlKey || ev.metaKey) || ev.shiftKey || ev.key.toLowerCase() !== "z" || !view?.undo) return;
  if (ev.target instanceof Element && ev.target.closest("input, textarea, select, [contenteditable]")) return;
  ev.preventDefault();
  undoChange();
});
$("prev").addEventListener("click", () => view && load(shiftDate(view.date, -1)));
$("next").addEventListener("click", () => view && load(shiftDate(view.date, 1)));
$("today").addEventListener("click", () => load(isoDate(new Date())));
$("reload").addEventListener("click", () => load($("date").value, true));
$("settings-open").addEventListener("click", () => { if (settingsOpen) closeSettings(); else if (view) showSettings(); });
$("settings-back").addEventListener("click", closeSettings);
$("date").addEventListener("change", () => $("date").value && load($("date").value));
$("zoom-out").addEventListener("click", () => setZoom(null));
$("push-open").addEventListener("click", () => view && showPlan());
$("push-open-2").addEventListener("click", () => view && showPlan());
$("todo-badge").addEventListener("click", () => view && view.questions.length && showQuestion(view.questions[0].id));
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || ev.defaultPrevented) return;
  const target = ev.target;
  if (target instanceof Element && target.closest('input:not([type="checkbox"]), textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
  if (!clearPicks()) return;
  ev.preventDefault();
  markPicks();
  hideChartTooltip();
  showNothing();
});
let resizing;
window.addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(() => view && drawChart(), 100); });

const openSettings = location.hash === "#settings";
load(new URLSearchParams(location.search).get("date") || isoDate(new Date())).then((ok) => {
  if (ok && openSettings) showSettings();
  return loadPending();
});
