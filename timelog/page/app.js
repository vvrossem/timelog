"use strict";
const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
const COLORS = { work: "--work", call: "--call", agent: "--agent", todo: "--todo" };
const MIN_ZOOM = 10 * 60000;
let view = null;
let zoom = null;  // {start, end} in ms, or the whole day
const focus = new Set();  // the categories highlighted; none: all of them
let panel = { mode: "none" };  // what the panel shows: none, entry {n}, row {id}, group {task}, question {id}, answered {i}, selection
const picked = new Set();  // the ids of the rows picked
const pickedQ = new Set();  // the ids of the questions picked: never along with rows
let anchor = null;  // {kind: "row" or "q", id}: the last one picked, where a Shift+click range starts
let saved = null;  // {text, locate}: the last change, shown on top of the panel

// --- helpers -------------------------------------------------------------------------------------

function el(tag, attrs = {}, text) {
  const node = tag.startsWith("svg:") ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

function hhmm(iso) {
  const d = new Date(iso);
  return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
}

function hm(ms) {
  return hhmm(new Date(ms).toISOString());
}

function fmt(minutes) {
  return Math.floor(minutes / 60) + "h" + String(minutes % 60).padStart(2, "0");
}

function isoDate(d) {
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}

function shiftDate(date, days) {
  const d = new Date(date + "T12:00:00");
  d.setDate(d.getDate() + days);
  return isoDate(d);
}

function overlaps(a, b) {
  return Date.parse(a.start) < Date.parse(b.end) && Date.parse(a.end) > Date.parse(b.start);
}

function status(text, error = false) {
  $("status").textContent = text;
  $("status").className = "status" + (error ? " error" : "");
}

function taskChip(task, kind) {
  return el("span", { class: "task", style: `--c: var(${COLORS[kind] || "--work"})` }, task);
}

async function getJSON(url) {
  const res = await fetch(url);
  const body = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok) throw new Error(body.error || res.statusText);
  return body;
}

// --- loading -------------------------------------------------------------------------------------

// while the server reads ActivityWatch, asks GitHub or Jira, or saves: a bar saying which, the rest dimmed
let busyCount = 0, poller = null;

function startBusy(label) {
  busyCount += 1;
  $("busy-text").textContent = label + "…";
  $("busy-secs").textContent = "";
  $("busy").hidden = false;
  document.querySelector("main").classList.add("loading");
  if (!poller) poller = setInterval(progress, 400);
}

function stopBusy() {
  busyCount = Math.max(busyCount - 1, 0);
  if (busyCount) return;
  clearInterval(poller);
  poller = null;
  $("busy").hidden = true;
  document.querySelector("main").classList.remove("loading");
}

async function progress() {
  try {
    const now = await (await fetch("/api/progress")).json();
    if (!poller) return;
    if (now.busy && now.doing) $("busy-text").textContent = now.doing[0].toUpperCase() + now.doing.slice(1) + "…";
    $("busy-secs").textContent = now.busy && now.seconds >= 1 ? `${now.seconds} s` : "";
  } catch (e) {
    // the bar keeps its last text
  }
}

let loading = 0;  // the latest day asked for: an earlier answer arriving late isn't shown

async function load(date, keep = false) {
  const asked = ++loading;
  $("date").value = date;
  history.replaceState(null, "", "?date=" + date);
  startBusy("Reading the day");
  let got;
  try {
    got = await getJSON("/api/day?date=" + encodeURIComponent(date));
  } catch (e) {
    if (asked === loading) {
      view = null;
      status(e.message, true);
    }
    return false;
  } finally {
    stopBusy();
  }
  if (asked !== loading) return false;
  view = got;
  status("");
  if (!keep) {
    zoom = null;
    saved = null;
  }
  panel = { mode: "none" };
  picked.clear();
  pickedQ.clear();
  if (settingsOpen) dayStale = true;  // its boxes have no width: drawn when the settings close
  else render();
  return true;
}

function render() {
  $("day-label").textContent = view.label;
  document.title = "timelog · " + view.label;
  $("pushed").hidden = !view.pushed;
  $("next").disabled = view.date >= view.today;
  $("date").max = view.today;
  drawPending();
  if (view.jira) status("Jira wasn't asked about the day's cards: " + view.jira, true);
  drawChart();
  drawAsked();
  drawGroups();
  drawNotes();
  drawWorklogs();
  showNothing();
}

// --- what is shown -------------------------------------------------------------------------------

function range() {
  return zoom || { start: Date.parse(view.bounds.start), end: Date.parse(view.bounds.end) };
}

function inRange(item) {
  return !zoom || (Date.parse(item.start) < zoom.end && Date.parse(item.end) > zoom.start);
}

function faded(kind) {
  return focus.size > 0 && !focus.has(kind);
}

function listed(e) {
  return inRange(e) && !faded(e.kind);
}

function current() {
  if (panel.mode === "question") return view.questions.find((q) => q.id === panel.id);
  if (panel.mode === "answered") return view.answers[panel.i];
  return null;
}

// the entries an answer gave a card: those of its lane and time that still have it, else all of them
// there, as when the card was changed since
function entriesOf(answer) {
  const there = view.entries.filter((e) => overlaps(e, answer) && (!answer.lane || e.lane === answer.lane));
  const kept = there.filter((e) => e.task === answer.task);
  return kept.length || answer.kind === "added" ? kept : there;
}

function rowOf(id) {
  return view.rows.find((r) => r.id === id);
}

function groupOf(task) {
  return view.groups.find((g) => g.task === task);
}

function entriesOfGroup(g) {
  return g.rows.flatMap((id) => rowOf(id).entries);
}

function isSelected(n) {
  if ([...picked].some((id) => rowOf(id)?.entries.includes(n))
    || [...pickedQ].some((id) => view.questions.find((q) => q.id === id)?.entries.includes(n))) return true;
  if (panel.mode === "entry") return panel.n === n;
  if (panel.mode === "row") return Boolean(rowOf(panel.id)?.entries.includes(n));
  if (panel.mode === "group") return Boolean(groupOf(panel.task) && entriesOfGroup(groupOf(panel.task)).includes(n));
  if (panel.mode === "question") return Boolean(current()?.entries.includes(n));
  if (panel.mode === "answered") return entriesOf(current()).some((e) => e.n === n);
  return false;
}

function mark() {
  for (const node of document.querySelectorAll("[data-n]")) node.classList.toggle("selected", isSelected(Number(node.dataset.n)));
  for (const node of document.querySelectorAll("[data-q]")) {
    node.classList.toggle("selected", (panel.mode === "question" && Number(node.dataset.q) === panel.id)
      || pickedQ.has(Number(node.dataset.q)));
  }
  for (const node of document.querySelectorAll("[data-row]")) {
    const row = rowOf(Number(node.dataset.row));
    node.classList.toggle("selected", (panel.mode === "row" && row.id === panel.id)
      || (panel.mode === "question" && row.question === panel.id) || (panel.mode === "entry" && row.entries.includes(panel.n)));
  }
  for (const node of document.querySelectorAll("[data-g]")) {
    node.classList.toggle("selected", panel.mode === "group" && node.dataset.g === panel.task);
  }
  for (const node of document.querySelectorAll("[data-a]")) {
    node.classList.toggle("selected", panel.mode === "answered" && Number(node.dataset.a) === panel.i);
  }
}

// --- the chart -----------------------------------------------------------------------------------

function ticks(start, end, inner) {
  const steps = [5, 10, 15, 30, 60, 120];
  const step = steps.find((m) => (inner * m * 60000) / (end - start) >= 48) || 120;
  const first = new Date(start);
  first.setMinutes(0, 0, 0);
  const out = [];
  for (let t = first.getTime(); t <= end; t += step * 60000) if (t >= start) out.push(t);
  return { out, label: (t) => (step < 60 ? hm(t) : String(new Date(t).getHours()).padStart(2, "0")) };
}

function setZoom(next) {
  hideChartTooltip();
  zoom = next;
  drawChart();
  drawGroups();
}

function hideChartTooltip() {
  $("chart-tooltip").hidden = true;
}

function positionChartTooltip(x, y) {
  const tooltip = $("chart-tooltip");
  const margin = 8;
  const rect = tooltip.getBoundingClientRect();
  tooltip.style.left = `${Math.max(margin, Math.min(x + 12, window.innerWidth - rect.width - margin))}px`;
  tooltip.style.top = `${Math.max(margin, Math.min(y + 12, window.innerHeight - rect.height - margin))}px`;
}

function sourceLabel(entry) {
  return entry.source === "manual" ? "manually added" : "no activity sources";
}

function showChartTooltip(entry, event, target) {
  const tooltip = $("chart-tooltip");
  const source = entry.sources || sourceLabel(entry);
  let label = `${entry.task}, ${entry.lane}, ${hhmm(entry.start)}-${hhmm(entry.end)}, ${entry.minutes} min, ${source}`;
  tooltip.replaceChildren(
    el("strong", {}, entry.task),
    el("span", { class: "dim" }, `${hhmm(entry.start)}-${hhmm(entry.end)} · ${entry.minutes} min`),
    el("span", { class: "dim" }, `${entry.lane} · ${source}`),
  );
  if (entry.comment) {
    tooltip.append(el("span", { class: "dim" }, `Comment: ${entry.comment}`));
    label += `, comment: ${entry.comment}`;
  }
  target.setAttribute("aria-label", label);
  tooltip.hidden = false;
  if (event) positionChartTooltip(event.clientX, event.clientY);
  else {
    const rect = target.getBoundingClientRect();
    positionChartTooltip(rect.left + rect.width / 2, rect.top + rect.height / 2);
  }
}

function drawChart() {
  hideChartTooltip();
  const box = $("chart");
  box.replaceChildren();
  if (!view.bounds) {
    box.append(el("div", { class: "empty" }, "Nothing recorded that day."));
    return;
  }
  const { start, end } = range();
  $("range").textContent = zoom ? `${hm(start)}-${hm(end)}` : "whole day";
  $("zoom-out").disabled = !zoom;
  const labelW = 120, rowH = 26, rowGap = 8, top = 22;
  const width = Math.max(box.clientWidth, 640);
  const inner = width - labelW - 8;
  const x = (iso) => labelW + Math.min(Math.max((Date.parse(iso) - start) / (end - start), 0), 1) * inner;
  const timeAt = (px) => start + (Math.min(Math.max(px - labelW, 0), inner) / inner) * (end - start);
  const rows = view.lanes.filter((lane) => lane === "you" || view.entries.some((e) => e.lane === lane && inRange(e)));
  const height = top + rows.length * (rowH + rowGap);
  const svg = el("svg:svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "The day's lanes" });
  svg.append(el("svg:rect", { x: labelW, y: 0, width: inner, height, class: "plot", style: "fill: transparent" }));
  const { out, label } = ticks(start, end, inner);
  for (const t of out) {
    const px = labelW + ((t - start) / (end - start)) * inner;
    svg.append(el("svg:line", { x1: px, x2: px, y1: top - 4, y2: height, class: "grid", "pointer-events": "none" }));
    svg.append(el("svg:text", { x: px, y: 12, "text-anchor": "middle" }, label(t)));
  }
  let from = null, brush = null, dragged = false;
  rows.forEach((lane, i) => {
    const y = top + i * (rowH + rowGap);
    svg.append(el("svg:text", { x: 0, y: y + rowH / 2 + 4, class: "lane-label" }, lane));
    if (lane === "you") {
      for (const a of view.away.filter(inRange)) {
        const r = el("svg:rect", { x: x(a.start), y: y + rowH / 2 - 3, width: Math.max(x(a.end) - x(a.start), 1),
                                   height: 6, rx: 2, style: "fill: var(--away)", class: faded("away") ? "faded" : "" });
        r.append(el("svg:title", {}, `away ${hhmm(a.start)}-${hhmm(a.end)}`));
        svg.append(r);
      }
      for (const g of view.gaps.filter(inRange)) {
        const r = el("svg:rect", { x: x(g.start) + 0.75, y: y + 0.75, width: Math.max(x(g.end) - x(g.start) - 1.5, 1),
                                   height: rowH - 1.5, rx: 3, class: "gapmark" + (faded("gap") ? " faded" : ""),
                                   style: "fill: transparent; stroke: var(--todo); stroke-width: 1.5; stroke-dasharray: 4 3" });
        if (g.question !== null) {
          r.setAttribute("role", "button");
          r.setAttribute("tabindex", "0");
          r.setAttribute("aria-label", `Nothing active ${hhmm(g.start)}-${hhmm(g.end)}`);
          r.setAttribute("data-q", g.question);
          r.addEventListener("click", (ev) => { if (!dragged) pickOr(ev, "q", g.question, () => showQuestion(g.question)); });
          r.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              pickOr(ev, "q", g.question, () => showQuestion(g.question));
            }
          });
        } else {
          r.setAttribute("aria-hidden", "true");
        }
        r.append(el("svg:title", {}, `nothing active ${hhmm(g.start)}-${hhmm(g.end)}`));
        svg.append(r);
      }
    }
    for (const e of view.entries.filter((e) => e.lane === lane && inRange(e))) {
      const r = el("svg:rect", { x: x(e.start), y: y + 2, width: Math.max(x(e.end) - x(e.start), 2), height: rowH - 4, rx: 3,
                                 class: "bar" + (faded(e.kind) ? " faded" : ""), role: "button", tabindex: 0,
                                 style: `fill: var(${COLORS[e.kind]})`, "data-n": e.n,
                                 "aria-label": `${e.task}, ${e.lane}, ${hhmm(e.start)}-${hhmm(e.end)}, ${e.minutes} min, ${e.sources || sourceLabel(e)}` });
      r.addEventListener("pointerenter", (ev) => showChartTooltip(e, ev, r));
      r.addEventListener("pointermove", (ev) => positionChartTooltip(ev.clientX, ev.clientY));
      r.addEventListener("pointerleave", hideChartTooltip);
      r.addEventListener("focus", () => showChartTooltip(e, null, r));
      r.addEventListener("blur", hideChartTooltip);
      r.addEventListener("click", (ev) => { hideChartTooltip(); if (!dragged) pickEntry(ev, e.n); });
      r.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          hideChartTooltip();
          pickEntry(ev, e.n);
        }
      });
      svg.append(r);
    }
  });
  const pointX = (ev) => ev.clientX - svg.getBoundingClientRect().left;
  svg.addEventListener("wheel", (ev) => {
    const px = pointX(ev);
    if (ev.deltaY === 0 || px < labelW) return;
    ev.preventDefault();
    const boundsStart = Date.parse(view.bounds.start), boundsEnd = Date.parse(view.bounds.end);
    const boundsWidth = boundsEnd - boundsStart;
    const minWidth = Math.min(MIN_ZOOM, boundsWidth);
    const currentRange = range();
    const width = Math.min(boundsWidth, Math.max(minWidth,
      (currentRange.end - currentRange.start) * (ev.deltaY < 0 ? 0.8 : 1.25)));
    if (width >= boundsWidth) return setZoom(null);
    const anchor = timeAt(px);
    const fraction = (anchor - currentRange.start) / (currentRange.end - currentRange.start);
    const start = Math.max(boundsStart, Math.min(anchor - width * fraction, boundsEnd - width));
    setZoom({ start, end: start + width });
  }, { passive: false });
  svg.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 || pointX(ev) < labelW) return;
    from = pointX(ev);
    dragged = false;
  });
  svg.addEventListener("pointermove", (ev) => {
    if (from === null) return;
    const px = Math.min(Math.max(pointX(ev), labelW), labelW + inner);
    if (!dragged && Math.abs(px - from) < 6) return;
    if (!dragged) {
      dragged = true;
      svg.setPointerCapture(ev.pointerId);
      brush = el("svg:rect", { y: 0, height, class: "brush", "pointer-events": "none" });
      svg.append(brush);
    }
    brush.setAttribute("x", Math.min(from, px));
    brush.setAttribute("width", Math.abs(px - from));
  });
  svg.addEventListener("pointerup", (ev) => {
    if (from === null) return;
    const a = timeAt(Math.min(from, pointX(ev))), b = timeAt(Math.max(from, pointX(ev)));
    from = null;
    if (!dragged) return;
    const mid = (a + b) / 2;
    setZoom(b - a >= MIN_ZOOM ? { start: a, end: b } : { start: mid - MIN_ZOOM / 2, end: mid + MIN_ZOOM / 2 });
  });
  svg.addEventListener("dblclick", () => setZoom(null));
  box.append(svg);
  mark();
}

// --- the lists -----------------------------------------------------------------------------------

function answerLabel(a) {
  if (a.kind === "break") return el("span", {}, "a break");
  if (a.kind === "dropped") return el("span", {}, `dropped${a.task && a.task !== "?" ? ` (was ${a.task})` : ""}`);
  const now = [...new Set(entriesOf(a).map((e) => e.task))];
  const span = el("span");
  span.append(taskChip(now.length ? now.join(", ") : a.task, "work"));
  if (a.kind === "added") span.append(document.createTextNode(" added"));
  return span;
}

function drawAsked() {
  const n = view.questions.length, done = view.answers.length;
  $("asked-card").hidden = n === 0 && done === 0;
  $("asked-count").textContent = String(n);
  $("todo-badge").hidden = n === 0;
  for (const id of ["push-open", "push-open-2"]) $(id).hidden = !view.worklogs.length;
  $("todo-badge").textContent = `${n} to answer`;
  $("asked").replaceChildren(...view.questions.map((q) => {
    const button = el("button", { "data-q": q.id });
    button.append(el("span", { class: "when" }, `${hhmm(q.start)}-${hhmm(q.end)}`),
                  el("span", { class: "name" }, q.name ? `${q.kind} · ${q.name}` : q.kind),
                  el("span", { class: "dim" }, q.span.split(" · ")[1] || ""));
    button.classList.toggle("picked", pickedQ.has(q.id));
    button.addEventListener("click", (ev) => pickOr(ev, "q", q.id, () => showQuestion(q.id)));
    const pick = el("input", {
      type: "checkbox", class: "pick", "data-pick-question": q.id,
      "aria-label": `Select stretch ${q.kind}${q.name ? `, ${q.name}` : ""}, ${hhmm(q.start)}-${hhmm(q.end)}`,
    });
    pick.checked = pickedQ.has(q.id);
    pick.addEventListener("change", () => {
      anchor = { kind: "q", id: q.id };
      togglePickQ(q.id);
    });
    const li = el("li", { class: "asked-pick" });
    li.append(pick, button);
    return li;
  }));
  if (n === 0) $("asked").replaceChildren(el("li", { class: "dim" }, "Nothing left to answer."));
  $("answered-wrap").hidden = done === 0;
  $("answered-count").textContent = String(done);
  $("answered").replaceChildren(...view.answers.map((a, i) => {
    const button = el("button", { "data-a": i });
    const name = el("span", { class: "name" });
    name.append(answerLabel(a));
    button.append(el("span", { class: "when" }, `${hhmm(a.start)}-${hhmm(a.end)}`), name,
                  el("span", { class: "dim" }, a.lane && a.lane !== "you" ? a.lane : ""));
    button.addEventListener("click", () => showAnswered(i));
    const li = el("li");
    li.append(button);
    return li;
  }));
}

const LANE_KINDS = { agent: "agent", call: "call", todo: "todo", work: "work" };

function rowButton(r) {
  const pick = el("input", {
    type: "checkbox", class: "pick", "data-pick-row": r.id,
    "aria-label": `Select ${r.lane} row for ${r.task} at ${hhmm(r.start)}-${hhmm(r.end)}`,
  });
  pick.checked = picked.has(r.id);
  pick.addEventListener("change", () => {
    anchor = { kind: "row", id: r.id };
    togglePick(r.id);
  });
  const button = el("button", { class: "row", type: "button", "data-row": r.id,
                                title: `${r.task} · ${hhmm(r.start)}-${hhmm(r.end)} · ${r.minutes} min` });
  button.append(el("span", { class: "when" }, `${hhmm(r.start)}-${hhmm(r.end)}`),
                el("span", { class: "lane", style: `--c: var(${COLORS[LANE_KINDS[r.kind]]})` }, r.lane),
                el("span", { class: "name" }, r.name || (r.kind === "call" ? "call" : "")),
                el("span", { class: "m" }, fmt(r.minutes)));
  button.classList.toggle("picked", picked.has(r.id));
  button.addEventListener("click", (ev) => pickOr(ev, "row", r.id, () => openRow(r)));
  const li = el("li", { class: "row-item" });
  li.append(pick, button);
  return li;
}

// Ctrl/Cmd/Shift+click picks; Shift+click in a list picks the range from the last one picked.
// Otherwise the click opens the entry.
function pickOr(ev, kind, id, open) {
  const mod = ev.ctrlKey || ev.metaKey || ev.shiftKey;
  if (!mod) return open();
  const range = ev.shiftKey && anchor?.kind === kind && ev.currentTarget.closest?.("ul") ? between(kind, anchor.id, id) : null;
  if (range) {
    (kind === "q" ? picked : pickedQ).clear();
    for (const one of range) (kind === "q" ? pickedQ : picked).add(one);
    anchor = { kind, id };
    return showSelection();
  }
  anchor = { kind, id };
  return kind === "q" ? togglePickQ(id) : togglePick(id);
}

// the ids from `a` to `b` in the order the lists show them
function between(kind, a, b) {
  const ids = kind === "q" ? view.questions.map((q) => q.id)
    : [...document.querySelectorAll("#groups [data-row]")].map((node) => Number(node.dataset.row));
  const i = ids.indexOf(a), j = ids.indexOf(b);
  return i < 0 || j < 0 ? null : ids.slice(Math.min(i, j), Math.max(i, j) + 1);
}

// an event of the chart: its row picked or opened
function pickEntry(ev, n) {
  const row = view.rows.find((r) => r.entries.includes(n));
  if (row && (ev.ctrlKey || ev.metaKey || ev.shiftKey)) return pickOr(ev, "row", row.id, null);
  return open(n);
}

// the rows picked, to give them one card whatever they hold
function togglePick(id) {
  if (picked.has(id)) picked.delete(id);
  else picked.add(id);
  showSelection();
}

function togglePickQ(id) {
  if (pickedQ.has(id)) pickedQ.delete(id);
  else pickedQ.add(id);
  showSelection();
}

// what is picked, shown as such on the rows and the questions
function markPicks() {
  for (const node of document.querySelectorAll("[data-pick-row]")) {
    node.checked = picked.has(Number(node.dataset.pickRow));
  }
  for (const node of document.querySelectorAll("[data-pick-question]")) {
    node.checked = pickedQ.has(Number(node.dataset.pickQuestion));
  }
  for (const node of document.querySelectorAll("[data-row]")) {
    const on = picked.has(Number(node.dataset.row));
    node.classList.toggle("picked", on);
  }
  for (const node of document.querySelectorAll("[data-q]")) {
    const on = pickedQ.has(Number(node.dataset.q));
    node.classList.toggle("picked", on);
  }
}

function clearPicks() {
  const hadPicks = picked.size > 0 || pickedQ.size > 0;
  picked.clear();
  pickedQ.clear();
  anchor = null;
  return hadPicks;
}

// --- settings: the default cards, the rules that give a card to a title, the folders' cards -------------

const escapeRegex = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
let editing = null;  // the rule or folder being written in the settings: {what, index, rule}
let settingsOpen = false;  // the settings fill the page: no timeline, no lines of time
let dayStale = false;  // the day was read again while the settings were shown: drawn when they close
let yoursOpen = false;  // your rules listed, kept open like the built-in ones
let builtinOpen = false;  // the built-in rules listed, kept open when the settings are drawn again

// a change of the config file, then the day read again with it, and the settings shown as they are
async function changeSettings(path, payload, text) {
  const done = await post(path, payload);
  if (done.error) return done.error;
  if (done.stale) { showSettings(); return null; }
  editing = null;
  saved = { text, locate: () => null };
  if (!(await load(view.date, true))) return null;
  status("Saved: " + text);
  showSettings();
  return null;
}

// a button that asks again before it does what it says
function sure(button, action) {
  const label = button.textContent;
  let timer = null;
  button.addEventListener("click", () => {
    if (button.dataset.sure) { clearTimeout(timer); delete button.dataset.sure; button.textContent = label; action(); return; }
    button.dataset.sure = "1";
    button.textContent = "Sure?";
    timer = setTimeout(() => { delete button.dataset.sure; button.textContent = label; }, 4000);
  });
  return button;
}

function textButton(label, onClick, title) {
  const b = el("button", { type: "button", ...(title ? { title } : {}) }, label);
  b.addEventListener("click", onClick);
  return b;
}

function cardInput(label, value) {
  const input = el("input", { type: "text", placeholder: "a card, or words of its summary", "aria-label": label,
                              autocomplete: "off", spellcheck: "false" });
  input.value = value || "";
  const row = el("div", { class: "answer-row" });
  row.append(input, cardPicker(input));
  return { input, row };
}

function settingsErrorLine() {
  return el("div", { class: "error", role: "alert" });
}

async function saveWith(button, error, work) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Saving…";
  error.textContent = "";
  const failed = await work();
  if (failed) { error.textContent = failed; button.disabled = false; button.textContent = label; }
}

function defaultCardsSection(s) {
  const section = el("details", { class: "settings-section" });
  section.open = true;
  section.append(el("summary", {}, "Default cards"));
  section.append(el("p", { class: "dim" }, "Cards timelog puts on time that names none. Change them when the card changes (a new year, a new tooling card); the days not sent yet are built again with them."));
  const about = {
    admin_card: ["Admin", "timesheeting and catch-up: Tempo, and the file timelog opens"],
    tooling_card: ["Tooling", "training and tooling: prompts with a tooling word, sessions run in the agent's own folder"],
    fallback_card: ["Without a card", "an agent session whose prompts name no card"],
  };
  const fields = {};
  for (const key of Object.keys(s.cards)) {
    const wrap = el("div", { class: "setting" });
    const [name, hint] = about[key];
    fields[key] = cardInput(name.endsWith("card") ? name : name + " card", s.cards[key]);
    wrap.append(el("span", { class: "setting-name" }, name), el("span", { class: "dim" }, hint), fields[key].row);
    section.append(wrap);
  }
  const retired = el("input", { type: "text", "aria-label": "Retired cards", placeholder: "OLD-1, OLD-2", spellcheck: "false" });
  retired.value = s.retired_cards.join(", ");
  const wrap = el("div", { class: "setting" });
  wrap.append(el("span", { class: "setting-name" }, "Retired cards"), el("span", { class: "dim" }, "never offered, refused when you send the day"), retired);
  section.append(wrap);
  const error = settingsErrorLine();
  const save = el("button", { class: "primary", type: "button" }, "Save the default cards");
  save.addEventListener("click", () => saveWith(save, error, () => changeSettings("/api/settings/cards", {
    ...Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.input.value.trim()])),
    retired_cards: retired.value.split(",").map((c) => c.trim()).filter(Boolean),
  }, "default cards")));
  const actions = el("div", { class: "actions" });
  actions.append(save);
  section.append(actions, error);

  return section;
}

function flagTags(r) {
  const tags = el("span", { class: "tags" });
  if (r.always_active) tags.append(el("span", { class: "tag", title: "counts while its tab is open, as a call does" }, "call"));
  if (r.side_activity) tags.append(el("span", { class: "tag", title: "follows what you are on, as chat and mail do" }, "follows"));
  if (r.admin) tags.append(el("span", { class: "tag", title: "goes to the admin card" }, "admin"));
  return tags;
}

function cardOf(r) {
  return r.card === "-" ? "dropped" : r.card || (r.admin ? "the admin card" : "no card");
}

function ruleLine(s, r, i, last) {
  const li = el("li", { class: "rule" });
  const head = el("div", { class: "rule-head" });
  head.append(el("code", {}, r.regex));
  li.append(head);
  const what = el("div", { class: "dim" });
  what.append(document.createTextNode("→ " + cardOf(r) + (r.name ? " · " + r.name : "") + (r.comment ? " · “" + r.comment + "”" : "") + " "), flagTags(r));
  li.append(what);
  const actions = el("div", { class: "rule-actions" });
  actions.append(
    textButton("Edit", () => { editing = { what: "rule", index: i, rule: r }; showSettings(); }),
    textButton("↑", () => changeSettings("/api/settings/rule", { op: "move", index: i, was: r.regex, to: i - 1 }, "rule moved"), "Tried earlier"),
    textButton("↓", () => changeSettings("/api/settings/rule", { op: "move", index: i, was: r.regex, to: i + 1 }, "rule moved"), "Tried later"),
    sure(el("button", { type: "button" }, "Delete"), () => changeSettings("/api/settings/rule", { op: "delete", index: i, was: r.regex }, "rule deleted")),
  );
  actions.children[1].disabled = i === 0;
  actions.children[2].disabled = last;
  li.append(actions);
  return li;
}

function defaultLine(d) {
  const li = el("li", { class: "rule" + (d.disabled ? " left-out" : "") });
  li.append(el("code", {}, d.regex));
  const what = el("div", { class: "dim" });
  what.append(document.createTextNode("→ " + cardOf(d) + (d.name ? " · " + d.name : "") + (d.comment ? " · “" + d.comment + "”" : "") + (d.disabled ? " · left out " : " ")), flagTags(d));
  li.append(what);
  const actions = el("div", { class: "rule-actions" });
  actions.append(
    textButton(d.disabled ? "Put back" : "Leave out", () => changeSettings("/api/settings/default", { regex: d.regex, disabled: !d.disabled }, d.disabled ? "rule put back" : "rule left out")),
    textButton("Copy to change", () => { editing = { what: "rule", index: null, rule: { ...d, admin: false } }; showSettings(); }, "A rule of yours with the same fields, tried first"),
  );
  li.append(actions);
  return li;
}

// the words and the way of saying it that a regex came from, when the page wrote it: a rule written as
// "contains Weekly Mont" is shown again that way, not as (?i)Weekly Mont
function plainRule(regex) {
  const unescape = (t) => t.replace(/\\([.*+?^${}()|[\]\\])/g, "$1");
  const words = (t, mode) => (escapeRegex(unescape(t)) === t ? { mode, text: unescape(t) } : null);
  let m = regex.match(/^\(\?i\)\^(.+)$/);
  if (m) return words(m[1], "starts");
  m = regex.match(/^\(\?i\)\\\|https\?:\/\/(.+)\(\?:\[\/\?#\]\|\$\)$/);
  if (m) return words(m[1], "site");
  m = regex.match(/^\(\?i\)(.+)$/);
  return m ? words(m[1], "contains") : null;
}

// a rule being written: what it matches (in words or as a regex), its card, and what it would catch that day
function ruleEditor(s, edit) {
  const old = edit.rule;
  const form = el("div", { class: "rule-form" });
  form.append(el("h3", { class: "sub" }, edit.index === null ? "New rule" : "Change the rule"));
  const mode = el("select", { "aria-label": "What it matches" });
  for (const [value, text] of [["contains", "the title or address contains (any case)"], ["starts", "the title starts with (any case)"],
                               ["site", "the tab is on the site"], ["regex", "a regex"]]) mode.append(el("option", { value }, text));
  const text = el("input", { type: "text", "aria-label": "Text to match", spellcheck: "false" });
  const plain = old.regex ? plainRule(old.regex) : null;
  mode.value = plain ? plain.mode : old.regex ? "regex" : "contains";
  text.value = plain ? plain.text : old.regex || "";
  const shown = el("div", { class: "dim" });
  const regexOf = () => {
    const t = text.value.trim();
    if (!t) return "";
    if (mode.value === "contains") return "(?i)" + escapeRegex(t);
    if (mode.value === "starts") return "(?i)^" + escapeRegex(t);
    if (mode.value === "site") return "(?i)\\|https?://" + escapeRegex(t.replace(/^https?:\/\//, "").replace(/\/.*$/, "")) + "(?:[/?#]|$)";
    return t;
  };
  const fields = el("div", { class: "time-fields" });
  fields.append(mode, text);
  form.append(fields, shown);
  const card = cardInput("Card of the rule", old.card || "");
  const cardBox = el("div", { class: "setting" });
  cardBox.append(el("span", { class: "setting-name" }, "Card"), el("span", { class: "dim" }, "a card; - to drop the time; empty to only name it, or to say what it is (a call)"), card.row);
  const name = el("input", { type: "text", "aria-label": "Name", placeholder: "its name in the review, e.g. Meet - $1", spellcheck: "false" });
  name.value = old.name || "";
  const comment = el("input", { type: "text", "aria-label": "Worklog comment", placeholder: "worklog comment of its card, optional", spellcheck: "true" });
  comment.value = old.comment || "";
  const flag = (label, on, title) => {
    const l = el("label", { title });
    const box = el("input", { type: "checkbox" });
    box.checked = Boolean(on);
    l.append(box, document.createTextNode(" " + label));
    return { l, box };
  };
  const always = flag("A video call: counts as a meeting while its tab is open (Meet, Zoom, Teams) or plays sound", old.always_active, "always_active: a call has its own line, whatever you do in front. Without it, a rule written for a call stops it counting as a meeting");
  const side = flag("An interruption: it stays on the card I was on (chat, mail)", old.side_activity, "side_activity: a glance at Slack or Gmail does not change your current card");
  const flags = el("div", { class: "flags" });
  flags.append(always.l, side.l);
  form.append(cardBox, name, comment, flags);
  const result = el("div", { class: "rule-test", "aria-live": "polite" });
  form.append(result);
  let timer = null, asked = 0, ticked = Boolean(old.always_active);
  always.box.addEventListener("change", () => { ticked = true; });
  const test = () => {
    clearTimeout(timer);
    const regex = regexOf();
    shown.textContent = mode.value !== "regex" && regex ? "Regex: " + regex : "";
    if (!regex) { result.replaceChildren(); return; }
    timer = setTimeout(async () => {
      const mine = ++asked;
      let got;
      try {
        got = await getJSON(`/api/rule-test?date=${encodeURIComponent(view.date)}&regex=${encodeURIComponent(regex)}${edit.index === null ? "" : "&index=" + edit.index}`);
      } catch (err) {
        if (mine === asked) result.replaceChildren(el("p", { class: "error" }, err.message));
        return;
      }
      if (mine !== asked) return;
      const line = el("p", {}, got.pieces
        ? `On ${view.label} it catches ${got.pieces} window${got.pieces > 1 ? "s" : ""} or tab${got.pieces > 1 ? "s" : ""}, ${got.minutes} min${got.handled ? `; ${got.handled} min of it have a rule already, this one is tried first` : ""}.`
        : `On ${view.label} it catches nothing.`);
      const list = el("ul", { class: "pieces" });
      for (const p of got.samples) {
        const li = el("li");
        li.append(el("span", { class: "m" }, Math.round(p.minutes) + "m"),
                  el("span", { class: "what" }, p.text + (p.now ? `  — now: ${p.now.by}${p.now.card ? " → " + p.now.card : ""}${p.now.yours ? "" : " (built in)"}` : "")));
        list.append(li);
      }
      const calls = [];
      if (got.calls) {  // the rule goes first: what it catches of a call must stay one
        if (!ticked && edit.index === null) { always.box.checked = true; ticked = true; }
        if (!always.box.checked) calls.push(el("p", { class: "error" }, "This catches a video call. Tick “A video call”, or it stops counting as a meeting."));
        else calls.push(el("p", { class: "dim" }, "This catches a video call: “A video call” is ticked so it stays one."));
      }
      result.replaceChildren(line, ...calls, list);
    }, 400);
  };
  for (const node of [mode, text]) node.addEventListener("input", test);
  always.box.addEventListener("change", test);
  test();
  const error = settingsErrorLine();
  const actions = el("div", { class: "actions" });
  const save = el("button", { class: "primary", type: "button" }, "Save the rule");
  save.addEventListener("click", () => saveWith(save, error, () => {
    const rule = { regex: regexOf(), card: card.input.value.trim(), name: name.value, comment: comment.value,
                   always_active: always.box.checked, side_activity: side.box.checked };
    if (!rule.regex) return "Say what the title holds.";
    return changeSettings("/api/settings/rule", edit.index === null ? { op: "add", rule } : { op: "update", index: edit.index, was: old.regex, rule }, "rule saved");
  }));
  actions.append(save, textButton("Cancel", () => { editing = null; showSettings(); }));
  form.append(actions, error, el("p", { class: "dim" }, "A new rule is tried before the others: the first that matches gives the card."));
  return form;
}

function rulesSection(s) {
  const section = el("details", { class: "settings-section" });
  section.open = true;
  section.append(el("summary", {}, "Titles and cards"));
  section.append(el("p", { class: "dim" }, "A rule gives a card to YOUR windows, tabs and calls by their title (title|address for a tab), when the title names no card. The first rule that matches wins: yours come before the built-in ones."));
  if (editing?.what === "rule") section.append(ruleEditor(s, editing));
  else section.append(textButton("Add a rule", () => { editing = { what: "rule", index: null, rule: {} }; showSettings(); }));
  const mine = el("details", { class: "glances" });
  mine.open = yoursOpen;
  mine.addEventListener("toggle", () => { yoursOpen = mine.open; });
  mine.append(el("summary", {}, `Your rules (${s.rules.length})`));
  const list = el("ul", { class: "rules" });
  s.rules.forEach((r, i) => list.append(ruleLine(s, r, i, i === s.rules.length - 1)));
  mine.append(s.rules.length ? list : el("p", { class: "dim" }, "No rule of yours yet: Add a rule, or answer “From now on too” in the day."));
  section.append(mine);
  const builtin = el("details", { class: "glances" });
  builtin.open = builtinOpen;
  builtin.addEventListener("toggle", () => { builtinOpen = builtin.open; });
  builtin.append(el("summary", {}, `Built-in rules (${s.defaults.length}${s.defaults.some((d) => d.disabled) ? ", some left out" : ""})`));
  const defaults = el("ul", { class: "rules" });
  for (const d of s.defaults) defaults.append(defaultLine(d));
  builtin.append(defaults);
  section.append(builtin);
  return section;
}

function folderEditor(edit) {
  const old = edit.rule;
  const form = el("div", { class: "rule-form" });
  form.append(el("h3", { class: "sub" }, edit.index === null ? "New folder" : "Change the folder"));
  const folder = el("input", { type: "text", "aria-label": "Folder", placeholder: "~/project/pop_odoo, or a name like pop_odoo", spellcheck: "false" });
  folder.value = old.folder || "";
  const card = cardInput("Card of the folder", old.card || "");
  form.append(folder, card.row);
  const error = settingsErrorLine();
  const actions = el("div", { class: "actions" });
  const save = el("button", { class: "primary", type: "button" }, "Save the folder");
  save.addEventListener("click", () => saveWith(save, error, () => changeSettings("/api/settings/folder", edit.index === null
    ? { op: "add", folder: folder.value, card: card.input.value } : { op: "update", was: old.folder, folder: folder.value, card: card.input.value }, "folder saved")));
  actions.append(save, textButton("Cancel", () => { editing = null; showSettings(); }));
  form.append(actions, error);
  return form;
}

function foldersSection(s) {
  const section = el("details", { class: "settings-section" });
  section.open = true;
  section.append(el("summary", {}, "Folders and cards"));
  section.append(el("p", { class: "dim" }, "Only for agent sessions run in this folder (or below it): they go to its card, whatever their prompts name. Your own time in windows and terminals is not covered: use a title rule for it. Editor time counts too if an editor watcher is installed. A bare name is any folder of that name."));
  if (editing?.what === "folder") section.append(folderEditor(editing));
  else section.append(textButton("Add a folder", () => { editing = { what: "folder", index: null, rule: {} }; showSettings(); }));
  const list = el("ul", { class: "rules" });
  s.folder_cards.forEach((f, i) => {
    const li = el("li", { class: "rule" });
    li.append(el("code", {}, f.folder), el("div", { class: "dim" }, "→ " + f.card));
    const actions = el("div", { class: "rule-actions" });
    actions.append(textButton("Edit", () => { editing = { what: "folder", index: i, rule: f }; showSettings(); }),
                   sure(el("button", { type: "button" }, "Delete"), () => changeSettings("/api/settings/folder", { op: "delete", folder: f.folder }, "folder deleted")));
    li.append(actions);
    list.append(li);
  });
  section.append(s.folder_cards.length ? list : el("p", { class: "dim" }, "No folder yet."));
  return section;
}

function closeSettings() {
  settingsOpen = false;
  editing = null;
  document.body.classList.remove("settings-mode");
  $("settings-page").hidden = true;
  $("settings-open").setAttribute("aria-pressed", "false");
  if (view) {
    history.replaceState(null, "", "?date=" + view.date);
    if (dayStale) render();
    else drawChart();  // it was drawn in a box with no width
  }
  dayStale = false;
}

// the settings as a page of their own: the day's header and nothing of its time
async function showSettings() {
  settingsOpen = true;
  document.body.classList.add("settings-mode");
  $("settings-page").hidden = false;
  $("settings-open").setAttribute("aria-pressed", "true");
  hideChartTooltip();
  if (view) history.replaceState(null, "", "?date=" + view.date + "#settings");
  const body = $("settings-body");
  const loading = el("p", { class: "dim" }, "Loading…");
  body.replaceChildren(loading);
  let s;
  try {
    s = await getJSON("/api/settings");
  } catch (err) {
    loading.textContent = err.message;
    return;
  }
  if (!settingsOpen) return;
  const content = [];
  if (saved) {
    const banner = el("div", { class: "saved", role: "status" });
    banner.append(el("span", {}, "✓ " + saved.text));
    content.push(banner);
  }
  if (s.problems.length) content.push(el("p", { class: "error" }, "The config file has: " + s.problems.join("; ")));
  content.push(defaultCardsSection(s), rulesSection(s), foldersSection(s));
  content.push(el("p", { class: "dim" }, "Each change is written to the config file, a copy of it kept beside it, and read again at once. The days not sent yet are built again with it."));
  body.replaceChildren(...content);
}

// time added by hand: a card, from when to when, and a comment
function showAddTime() {
  const body = panelStart("Add time", { mode: "add" });
  body.append(el("p", { class: "dim" }, "Time with no activity to record, such as a talk with a customer: it goes to the card you pick, from when to when."));
  const start = el("input", { type: "time", "aria-label": "From", required: "true" });
  const end = el("input", { type: "time", "aria-label": "To", required: "true" });
  const replace = el("input", { type: "checkbox" });  // off: nothing already there is touched
  const fields = el("div", { class: "time-fields" });
  const label = (text, input) => { const l = el("label"); l.append(document.createTextNode(text), input); return l; };
  fields.append(label("From", start), label("to", end));
  const same = el("div", { class: "time-fields" });
  const sameLabel = el("label");
  sameLabel.append(replace, document.createTextNode("Also drop my lines without a card within that time"));
  same.append(sameLabel);
  // what the time falls on, as it stays: other cards keep theirs, the same card's time counts once
  const overlap = el("p", { class: "dim", "aria-live": "polite" });
  const showOverlap = () => {
    overlap.textContent = "";
    if (!start.value || !end.value || end.value <= start.value) return;
    const a = new Date(view.date + "T" + start.value).getTime(), b = new Date(view.date + "T" + end.value).getTime();
    const held = new Map();
    for (const e of view.entries) {
      const from = Math.max(a, Date.parse(e.start)), to = Math.min(b, Date.parse(e.end));
      if (to > from) held.set(e.task, (held.get(e.task) || 0) + Math.round((to - from) / 60000));
    }
    const lines = [...held].map(([task, minutes]) => `${task === "?" ? "without a card" : task} ${minutes} min`);
    // the lines of yours without a card within that time go when the box is ticked: the filter of add_time
    const gone = replace.checked ? view.entries.filter((e) => (e.task === "?" || e.task.startsWith("? ")) && e.lane === "you"
      && Date.parse(e.start) >= a && Date.parse(e.end) <= b).reduce((sum, e) => sum + e.minutes, 0) : 0;
    overlap.textContent = !lines.length ? "Nothing recorded within that time."
      : "Already within that time: " + lines.join(", ") + (gone
        ? `. ${gone} min of yours without a card go, the rest stays.`
        : ". It all stays: another card keeps its time, the same card's counts once.");
  };
  start.addEventListener("input", showOverlap);
  end.addEventListener("input", showOverlap);
  replace.addEventListener("change", showOverlap);
  const { form, input } = answerForm({
    give: "Add this time", withComment: true, before: [fields, overlap, same],
    send: async (task, _scope, comment) => {
      if (!start.value || !end.value) return "Say from when to when.";
      const done = await post("/api/add", { task, start: start.value, end: end.value, comment, replace: replace.checked });
      if (done.error) return done.error;
      if (done.stale) return null;
      const n = done.body.changed;
      saved = { text: `${start.value}-${end.value}: ${task.toUpperCase()} added${n ? ", replacing " + n + " line" + (n > 1 ? "s" : "") : ""}`, locate: () => null };
      if (!(await load(view.date, true))) return null;
      status("Saved: " + saved.text);
      showNothing();
      return null;
    },
  });
  body.append(form);
  input.focus();
}

// the stretches of the To answer list picked, one card for all of them
function showQuestionSelection() {
  const asked = [...pickedQ].map((id) => view.questions.find((q) => q.id === id)).filter(Boolean)
    .sort((a, b) => a.start.localeCompare(b.start));
  const body = panelStart("Selection", { mode: "selection" });
  markPicks();
  const head = el("div", { class: "detail-head" });
  head.append(el("strong", {}, asked.length === 1 ? "1 stretch" : asked.length + " stretches"),
              el("span", { class: "dim" }, "to answer"));
  const tools = el("div", { class: "selection-tools" });
  const all = el("button", { type: "button" }, "Pick all to answer");
  all.addEventListener("click", () => {
    for (const q of view.questions) pickedQ.add(q.id);
    showSelection();
  });
  const clear = el("button", { type: "button" }, "Clear");
  clear.addEventListener("click", () => { clearPicks(); showSelection(); });
  tools.append(all, clear);
  // rows picked along with the stretches: the stretches' time is added to their card, when they all have the same
  const rows = [...picked].map(rowOf).filter(Boolean).sort((a, b) => a.start.localeCompare(b.start));
  const cards = [...new Set(rows.map((r) => r.task))];
  const target = rows.length && cards.length === 1 && cards[0] !== "?" && !cards[0].startsWith("? ") ? cards[0] : null;
  const rowEntries = rows.flatMap((r) => r.entries).map((n) => view.entries.find((e) => e.n === n)).filter(Boolean);
  const ownStretches = asked.every((q) => !q.gap && !q.kind.startsWith("agent"));
  const mergeable = rows.length ? Boolean(target) && ownStretches && asked.length >= 1 : asked.length >= 2 && ownStretches;
  const merge = el("button", { type: "button", class: "primary",
                               title: target ? "The time of these stretches goes to " + target : "One stretch to answer instead of these: your own stretches" },
                   target ? "Merge into " + target : "Merge");
  merge.disabled = !mergeable;
  merge.addEventListener("click", async () => {
    merge.disabled = true;
    const payload = { questions: asked.map((q) => ({ question: q.id, start: q.start })) };
    if (rows.length) payload.entries = rowEntries.map((e) => ({ n: e.n, start: e.start }));
    const done = await post("/api/merge", payload);
    if (done.error) { status(done.error, true); merge.disabled = false; return; }
    if (done.stale) return;
    const n = done.body.changed;
    saved = { text: rows.length ? `${n} stretch${n > 1 ? "es" : ""} added to ${target}` : `${n} stretches merged into one`, locate: () => null };
    clearPicks();
    if (!(await load(view.date, true))) return;
    status("Saved: " + saved.text);
    if (rows.length) return showNothing();
    const first = asked[0].start;
    const merged = view.questions.find((q) => q.start <= first && q.end >= first) || view.questions.find((q) => q.start >= first);
    if (merged) showQuestion(merged.id); else showNothing();
  });
  tools.append(merge);
  if (rows.length && !target) tools.append(el("span", { class: "dim" }, "Pick rows of one card to add the stretches to it."));
  else if (!rows.length && asked.length >= 2 && !mergeable) tools.append(el("span", { class: "dim" }, "Only your own stretches can be merged."));
  body.append(head, tools);
  const list = el("ul", { class: "pieces" });
  for (const q of asked) {
    const li = el("li");
    li.append(el("span", { class: "m" }, q.span.split(" · ")[1] || ""),
              el("span", { class: "what" }, `${hhmm(q.start)}-${hhmm(q.end)} ${q.name ? q.kind + " · " + q.name : q.kind}`));
    list.append(li);
  }
  body.append(list);
  if (rows.length) {  // a row of a card picked along: the card is that row's, no other to give
    body.append(el("h3", { class: "sub" }, rows.length === 1 ? "With this row" : "With these rows"));
    const held = el("ul", { class: "pieces" });
    for (const r of rows) {
      const li = el("li");
      li.append(el("span", { class: "m" }, fmt(r.minutes)), el("span", { class: "what" }, `${hhmm(r.start)}-${hhmm(r.end)} ${r.task === "?" ? "no card" : r.task}`));
      held.append(li);
    }
    body.append(held);
    return;
  }
  const options = [];
  for (const q of asked) for (const o of q.options) if (!options.some((x) => x.task === o.task)) options.push(o);
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, "One card for all of them"));
  wrap.append(answerForm({
    options: options.slice(0, 6), give: "Give them this card", withComment: true,
    drop: { label: "Drop them", title: "No card: a break for the stretches with nothing active, no worklog for the others" },
    send: async (task, _scope, comment) => {
      const done = await post("/api/answer-many", { questions: asked.map((q) => ({ question: q.id, start: q.start })), task, comment });
      if (done.error) return done.error;
      if (done.stale) return null;
      const what = task === "-" ? "dropped" : task.toUpperCase();
      saved = { text: `${done.body.changed} stretches: ${what}`, locate: () => null };
      if (!(await load(view.date, true))) return null;
      status("Saved: " + saved.text);
      showNothing();
      return null;
    },
  }).form);
  body.append(wrap);
}

function showSelection() {
  if (pickedQ.size) return showQuestionSelection();
  const rows = [...picked].map(rowOf).filter(Boolean).sort((a, b) => a.start.localeCompare(b.start));
  const body = panelStart("Selection", { mode: "selection" });
  markPicks();
  const tools = el("div", { class: "selection-tools" });
  const without = el("button", { type: "button", title: "Every row of this stretch that has no card" }, "Pick all without a card");
  without.addEventListener("click", () => {
    for (const r of view.rows.filter(listed).filter((r) => r.kind === "todo")) picked.add(r.id);
    showSelection();
  });
  tools.append(without);
  if (rows.length) {
    const clear = el("button", { type: "button" }, "Clear");
    clear.addEventListener("click", () => { clearPicks(); showSelection(); });
    tools.append(clear);
  }
  if (!rows.length) {
    body.append(el("p", { class: "dim" }, "Ctrl/Cmd+click rows of the cards, stretches to answer or events of the chart to add or remove them; Shift+click a range in a list. Then give them all one card."), tools);
    return;
  }
  const head = el("div", { class: "detail-head" });
  head.append(el("strong", {}, rows.length === 1 ? "1 row" : rows.length + " rows"),
              el("span", { class: "dim" }, fmt(rows.reduce((sum, r) => sum + r.minutes, 0))));
  body.append(head, tools);
  const list = el("ul", { class: "rows" });
  list.append(...rows.map(rowButton));
  body.append(list);
  const numbers = new Set(rows.flatMap((r) => r.entries));
  const entries = view.entries.filter((e) => numbers.has(e.n)).sort((a, b) => a.start.localeCompare(b.start));
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, "One card for all of them"));
  const options = [];
  for (const r of rows) {
    for (const o of view.questions.find((q) => q.id === r.question)?.options || []) {
      if (!options.some((x) => x.task === o.task)) options.push(o);
    }
  }
  wrap.append(editForm(entries, [], "", () => false, "Drop them", { options: options.slice(0, 6), withComment: true }).form);
  body.append(wrap);
  body.append(withForm(splitForm(entries, () => false)));
}

// a card's block: its key, Jira summary, time and comment, then its rows; the rows without a card first
function drawGroups() {
  const box = $("groups");
  box.replaceChildren();
  const listedRows = view.rows.filter(listed);
  const shown = new Set(listedRows.map((r) => r.id));
  const todo = listedRows.filter((r) => r.kind === "todo");
  if (todo.length) {
    const block = el("div", { class: "group todo" });
    const head = el("div", { class: "group-head" });
    head.append(taskChip("Without a card", "todo"), el("span", { class: "sum" }, "answer them above, or click one"),
                el("span", { class: "time" }, fmt(todo.reduce((sum, r) => sum + r.minutes, 0))));
    const list = el("ul", { class: "rows" });
    list.append(...todo.map(rowButton));
    block.append(head, list);
    box.append(block);
  }
  const groups = view.groups.filter((g) => g.rows.some((id) => shown.has(id)));
  for (const g of groups) {
    const block = el("div", { class: "group" });
    const head = el("button", { class: "group-head", type: "button", "data-g": g.task, title: "See this card, move or drop all of it" });
    const time = el("span", { class: "time" }, fmt(g.minutes));
    if (g.jira !== g.minutes) time.append(el("span", { class: "dim" }, `Jira ${fmt(g.jira)}`));
    const kinds = g.rows.map((id) => rowOf(id).kind);
    head.append(taskChip(g.task, kinds.every((k) => k === "agent") ? "agent" : "work"), el("span", { class: "sum" }, g.summary), time);
    head.addEventListener("click", () => showGroup(g.task));
    block.append(head);
    block.append(commentLine(g));
    const list = el("ul", { class: "rows" });
    list.append(...g.rows.map(rowOf).filter((r) => shown.has(r.id)).map(rowButton));
    block.append(list);
    box.append(block);
  }
  const filtered = listedRows.length !== view.rows.length;
  $("groups-count").textContent = `${groups.length}${filtered ? ` shown${zoom ? `, ${hm(zoom.start)}-${hm(zoom.end)}` : ""}` : ""}`;
  $("no-groups").hidden = listedRows.length > 0;
  $("no-groups").textContent = view.rows.length ? "Nothing in this stretch or these categories." : "Nothing recorded that day.";
  mark();
}

function drawNotes() {
  $("notes").replaceChildren(...view.notes.map((note) => el("li", {}, note)));
  $("notes-card").hidden = view.notes.length === 0;
}

function drawWorklogs() {
  $("worklogs").replaceChildren(...view.worklogs.map((w) => {
    const card = el("td");
    card.append(taskChip(w.card, "work"));
    const tr = el("tr");
    tr.append(card, el("td", { class: "time" }, hhmm(w.start)), el("td", { class: "time" }, fmt(w.minutes)), el("td", {}, w.comment));
    return tr;
  }));
  $("totals").replaceChildren(...view.totals.flatMap((t) => [
    el("span", {}, t.what), el("span", { class: "t" }, t.time), el("span", { class: "dim" }, t.about)]));
}

// --- the panel -----------------------------------------------------------------------------------

function panelStart(title, mode) {
  panel = mode;
  mark();
  $("detail-title").textContent = title;
  const body = $("detail-body");
  body.className = "";
  body.replaceChildren();
  if (saved) {
    const banner = el("div", { class: "saved", role: "status" });
    banner.append(el("span", {}, "✓ " + saved.text));
    const where = saved.locate && saved.locate();
    if (where !== null && where !== undefined) {
      const change = el("button", { class: "link", type: "button" }, "Change");
      change.addEventListener("click", () => showAnswered(where));
      banner.append(change);
    }
    body.append(banner);
  }
  return body;
}

const SIGNS = { add: "+", update: "~", delete: "−", keep: "=", foreign: "!", enter: "+" };
const VERBS = { add: "add", update: "update", delete: "delete", keep: "as is", foreign: "not timelog's", enter: "enter" };

function planLine(p) {
  const li = el("li", { class: p.action });
  const end = new Date(Date.parse(p.start) + p.minutes * 60000).toISOString();
  const what = el("span", { class: "what" });
  what.append(taskChip(p.card, "work"), el("span", { class: "dim" }, p.comment ? " " + p.comment : " (no comment)"));
  li.append(el("span", { class: "sign", title: VERBS[p.action] }, SIGNS[p.action]),
            el("span", { class: "verb" }, VERBS[p.action]), el("span", { class: "when" }, `${hhmm(p.start)}-${hhmm(end)}`),
            el("span", { class: "m" }, fmt(p.minutes)), what);
  return li;
}

// what a push would do, read from Jira as it is now, and one button to do it; without Jira, what
// to enter in Tempo
async function showPlan() {
  const body = panelStart("Jira", { mode: "plan" });
  const loading = el("p", { class: "dim" }, "Reading Jira's worklogs of the day…");
  body.append(loading);
  let got;
  startBusy("Reading Jira's worklogs");
  try {
    got = await getJSON(`/api/plan?date=${encodeURIComponent(view.date)}`);
  } catch (e) {
    loading.textContent = e.message;
    loading.className = "error";
    return;
  } finally {
    stopBusy();
  }
  if (panel.mode !== "plan") return;
  loading.remove();
  if (got.blocked) {
    body.append(el("p", {}, "Nothing can be sent yet: " + got.blocked + "."));
    if (view.questions.length) {
      const go = el("button", { class: "primary", type: "button" }, `Answer the ${view.questions.length} left`);
      go.addEventListener("click", () => showQuestion(view.questions[0].id));
      body.append(go);
    }
    return;
  }
  const plan = got.plan;
  const changes = plan.filter((p) => ["add", "update", "delete"].includes(p.action));
  const held = plan.filter((p) => ["add", "update", "keep", "enter"].includes(p.action)).reduce((sum, p) => sum + p.minutes, 0);
  const counts = Object.keys(VERBS).map((a) => [a, plan.filter((p) => p.action === a).length]).filter(([, n]) => n);
  body.append(el("p", { class: "plan-head" }, `${counts.map(([a, n]) => `${VERBS[a]} ${n}`).join(" · ")} → ${fmt(held)} in Jira`));
  const list = el("ul", { class: "plan" });
  list.append(...plan.map(planLine));
  body.append(list);
  if (plan.some((p) => p.action === "foreign")) {
    body.append(el("p", { class: "dim" }, "! worklogs of yours that day timelog didn't make: left as they are."));
  }
  const error = el("div", { class: "error", role: "alert" });
  const actions = el("div", { class: "actions" });
  if (got.tempo !== undefined) {
    body.append(el("p", { class: "dim" }, `Jira can't be reached from here (${got.tempo}): enter these worklogs in Tempo.`));
    if (got.entered) {
      body.append(el("p", {}, "✓ You said you entered them."));
      return;
    }
    const done = el("button", { class: "primary", type: "button" }, "I entered them in Tempo");
    done.addEventListener("click", async () => {
      done.disabled = true;
      const res = await post("/api/entered", { plan });
      if (res.stale) return showPlan();
      if (res.error) {
        error.textContent = res.error;
        done.disabled = false;
        return;
      }
      saved = { text: "entered in Tempo: the day is handed over", locate: null };
      loadPending();
      if (await load(view.date, true)) showPlan();
    });
    actions.append(done);
    body.append(actions, error);
    return;
  }
  if (!changes.length) {
    body.append(el("p", {}, "✓ Jira already has these worklogs."));
    return;
  }
  const send = el("button", { class: "primary", type: "button" },
                  `Send ${changes.length} change${changes.length > 1 ? "s" : ""} to Jira`);
  const again = el("button", { type: "button" }, "Read Jira again");
  again.addEventListener("click", () => showPlan());
  send.addEventListener("click", async () => {
    send.disabled = again.disabled = true;
    send.textContent = "Sending…";
    error.textContent = "";
    const res = await post("/api/push", { plan });
    if (res.stale) return showPlan();
    if (res.error) {
      error.textContent = res.error;
      again.disabled = false;
      send.textContent = "Sent in part";
      return;
    }
    loadPending();
    saved = { text: `sent to Jira: ${res.body.changed} worklog${res.body.changed > 1 ? "s" : ""} added, updated or deleted`, locate: null };
    if (!(await load(view.date, true))) return;
    status("Saved: " + saved.text);
    showPlan();
  });
  actions.append(send, again);
  body.append(actions, error);
}

// the days before today not sent to Jira, or with work after their push, the oldest first: an
// answer helps the days after it. The server takes seconds to find them: the page doesn't wait
let pendingDays = [];

async function loadPending() {
  try {
    pendingDays = (await getJSON("/api/pending")).days;
  } catch (e) {
    pendingDays = [];  // the day still works without the list
  }
  drawPending();
}

function drawPending() {
  const late = view && pendingDays.some((d) => d.date === view.date && d.late !== null);  // sent, then more work
  for (const id of ["push-open", "push-open-2"]) $(id).textContent = view?.pushed && !late ? "Jira…" : "Send to Jira…";
  const bar = $("pending");
  bar.hidden = !pendingDays.length;
  if (!pendingDays.length) return;
  const n = pendingDays.length;
  bar.replaceChildren(el("span", { class: "lead" }, `${n} day${n > 1 ? "s" : ""} not in Jira yet:`));
  for (const d of pendingDays) {
    const button = el("button", { type: "button", title: d.late !== null ? "Sent, then you worked more that day: only that work is new"
                                                                         : "Not sent to Jira yet" },
                      `${d.label} · ${fmt(d.late !== null ? d.late : d.logged)}${d.late !== null ? " after the push" : ""}`);
    if (view && view.date === d.date) button.setAttribute("aria-current", "date");
    button.addEventListener("click", () => load(d.date));
    bar.append(button);
  }
  bar.append(el("span", { class: "dim" }, "oldest first: an answer helps the days after it"));
}

function showNothing() {
  const body = panelStart("Entry", { mode: "none" });
  const text = view.questions.length
    ? "Click a stretch to answer in the list or on the chart, or a card or one of its rows to change its card."
    : view.entries.length ? "Nothing left to answer that day. Click a card or one of its rows to see it and change its card." : "";
  body.append(el("p", { class: "dim" }, text));
}

// a bar of the chart: the row holding it, or its question
function open(n) {
  const row = view.rows.find((r) => r.entries.includes(n));
  if (row) openRow(row);
  else showEntry(n);
}

function openRow(r) {
  if (r.question !== null) showQuestion(r.question);
  else showRow(r.id);
}

const KEY = /^[A-Z][A-Z0-9]*-\d+$/i;
let pickers = 0;

// the card field's list: the cards offered that have each word typed in their key or summary, then
// Jira's when it finds more; arrows and Enter pick one, a key typed whole is taken as it is
function cardPicker(input) {
  const list = el("ul", { class: "picks", role: "listbox", id: `picks-${++pickers}`, "aria-label": "Cards" });
  list.hidden = true;
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-controls", list.id);
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  let shown = [], active = -1, found = [], asked = "", timer = null;
  const matches = (c, words) => words.every((w) => `${c.task} ${c.summary}`.toLowerCase().includes(w));
  const draw = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    const offered = view.cards.filter((c) => matches(c, words)).slice(0, 8);
    shown = [...offered, ...found.filter((c) => !offered.some((o) => o.task === c.task)).slice(0, 8)];
    active = Math.min(active, shown.length - 1);
    list.replaceChildren(...shown.map((c, i) => {
      const li = el("li", { role: "option", id: `${list.id}-${i}`, "aria-selected": String(i === active) });
      li.append(el("strong", {}, c.task), el("span", { class: "sum" }, c.summary), el("span", { class: "why" }, c.why));
      li.addEventListener("mousedown", (ev) => ev.preventDefault());  // the field keeps the focus
      li.addEventListener("click", () => pick(c));
      return li;
    }));
    list.hidden = !shown.length || document.activeElement !== input;
    input.setAttribute("aria-expanded", String(!list.hidden));
    if (active >= 0 && !list.hidden) input.setAttribute("aria-activedescendant", `${list.id}-${active}`);
    else input.removeAttribute("aria-activedescendant");
    list.children[active]?.scrollIntoView({ block: "nearest" });
  };
  const pick = (c) => {
    input.value = c.task;
    found = [];
    active = -1;
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.dispatchEvent(new Event("picked"));
  };
  const search = () => {
    clearTimeout(timer);
    const text = input.value.trim();
    if (text.length < 3 || text === asked) return;
    timer = setTimeout(async () => {
      asked = text;
      try {
        const got = await getJSON("/api/search?q=" + encodeURIComponent(text));
        if (input.value.trim() !== text) return;
        found = got.cards;
        draw();
      } catch (e) {
        found = [];  // no Jira, or it failed: the cards offered are enough
      }
    }, 300);
  };
  input.addEventListener("input", () => {
    found = found.filter((c) => matches(c, input.value.toLowerCase().split(/\s+/).filter(Boolean)));
    active = input.value.trim() && !KEY.test(input.value.trim()) ? 0 : -1;
    draw();
    search();
  });
  input.addEventListener("click", draw);  // not on focus: a question focuses it, the list would cover its buttons
  input.addEventListener("blur", () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); });
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      if (!shown.length) return;
      active = ev.key === "ArrowDown" ? (active + 1) % shown.length : (active <= 0 ? shown.length : active) - 1;
      list.hidden = false;
      draw();
    } else if (ev.key === "Enter" && !list.hidden && active >= 0) {
      ev.preventDefault();
      ev.stopImmediatePropagation();  // picks it: the next Enter saves
      pick(shown[active]);
    } else if (ev.key === "Escape" && !list.hidden) {
      ev.stopPropagation();
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
    }
  });
  return list;
}

// a card field with suggestions, the scopes of a rule, and the buttons: send(task, scope, button)
function answerForm({ options = [], scopes = [], drop, initial = "", give = "Give it this card", send, more = [], withComment = false, before = [] }) {
  const form = el("div");
  const input = el("input", { type: "text", placeholder: "a card, or words of its summary", "aria-label": "Card",
                              autocomplete: "off", spellcheck: "false" });
  const picks = cardPicker(input);
  input.value = initial;
  let note = null, touched = false, follow = () => {};
  // the comment the card has that day, if any: what the field starts from, unless you wrote in it
  const existingComment = () => {
    const key = input.value.trim().toUpperCase();
    return view.groups.find((g) => g.task.toUpperCase() === key)?.comment || "";
  };
  if (options.length) {
    const box = el("div", { class: "options" });
    for (const o of options) {
      const button = el("button", { class: "option", type: "button", "aria-pressed": "false" });
      const summary = o.summary || view.cards.find((c) => c.task === o.task)?.summary || "";  // Jira not asked that day
      button.append(el("strong", {}, o.task), el("span", { class: "sum" }, summary), el("span", { class: "why" }, o.why));
      button.addEventListener("click", () => {
        input.value = o.task;
        for (const other of box.children) other.setAttribute("aria-pressed", String(other === button));
        follow();
        input.focus();
      });
      box.append(button);
    }
    input.addEventListener("input", () => { for (const other of box.children) other.setAttribute("aria-pressed", "false"); });
    form.append(box);
  }
  const row = el("div", { class: "answer-row" });
  row.append(input, picks);  // over what follows: the buttons don't move when it closes
  form.append(row);
  if (before.length) form.append(...before);
  if (withComment) {
    note = el("textarea", { rows: 2, "aria-label": "Worklog comment", spellcheck: "true",
                            placeholder: "worklog comment for this card, as Jira gets it (optional)" });
    note.addEventListener("input", () => { touched = true; });
    follow = () => { if (!touched) note.value = existingComment(); };
    input.addEventListener("input", follow);
    const wrapNote = el("div", { class: "answer-comment" });
    wrapNote.append(note);
    form.append(wrapNote);
    follow();
  }
  let group = null;
  if (scopes.length) {
    group = el("div", { class: "scopes", role: "radiogroup", "aria-label": "From now on" });
    [["This day only", ""], ...scopes.map((what, i) => [`From now on too, for ${what}`, String(i)])].forEach(([text, value]) => {
      const label = el("label");
      const radio = el("input", { type: "radio", name: "scope", value });
      radio.checked = value === "";
      label.append(radio, document.createTextNode(text));
      group.append(label);
    });
    form.append(group);
  }
  const scope = () => {
    const value = group?.querySelector("input:checked")?.value ?? "";
    return value === "" ? null : Number(value);
  };
  const error = el("div", { class: "error", role: "alert" });
  const actions = el("div", { class: "actions" });
  const busy = async (button, task, chosen) => {
    if (!task.trim()) {
      error.textContent = "Pick a card, or type one.";
      return;
    }
    const buttons = form.querySelectorAll("button");
    const label = button.textContent;
    buttons.forEach((b) => { b.disabled = true; });
    button.textContent = "Saving…";
    error.textContent = "";
    const text = note && task !== "-" ? note.value.trim() : "";
    const failed = await send(task.trim(), chosen, text && text !== existingComment() ? text : "");
    if (failed) {
      error.textContent = failed;
      buttons.forEach((b) => { b.disabled = false; });
      button.textContent = label;
    }
  };
  const giveButton = el("button", { class: "primary", type: "button" }, give);
  giveButton.addEventListener("click", () => busy(giveButton, input.value, scope()));
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") busy(giveButton, input.value, scope()); });
  actions.append(giveButton);
  if (drop) {
    const dropButton = el("button", { type: "button", title: drop.title }, drop.label);
    dropButton.addEventListener("click", () => busy(dropButton, "-", null));
    actions.append(dropButton);
  }
  if (more.length) actions.append(el("span", { class: "spacer" }), ...more);
  form.append(actions, error);
  return { form, input };
}

async function post(path, payload) {
  let res, body;
  startBusy("Saving");
  try {
    res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ date: view.date, ...payload }) });
    body = await res.json().catch(() => ({ error: res.statusText }));
  } catch (e) {
    return { error: e.message };
  } finally {
    stopBusy();
  }
  if (res.status === 409) {
    await load(view.date, true);
    status(body.error, true);
    return { stale: true };
  }
  return res.ok ? { body } : { error: body.error };
}

function answeredAt(start, end, kinds) {
  const i = view.answers.findIndex((a) => kinds.includes(a.kind) && overlaps(a, { start, end }));
  return i < 0 ? null : i;
}

function showQuestion(id) {
  const q = view.questions.find((q) => q.id === id);
  if (!q) return showNothing();
  const body = panelStart("To answer", { mode: "question", id });
  const head = el("div", { class: "q-head" });
  head.append(el("div", { class: "kind" }, `${q.kind} · ${q.span}`));
  if (q.name) head.append(el("div", { class: "dim" }, q.name));
  body.append(head);
  for (const section of q.sections) {
    const div = el("div", { class: "q-section" });
    div.append(el("h3", {}, section.label), el("pre", {}, section.lines.join("\n")));
    body.append(div);
  }
  const mine = view.entries.filter((e) => q.entries.includes(e.n));
  if (mine.length && mine.every((e) => e.task.startsWith("? merged"))) {
    const merged = el("div", { class: "q-section" });
    const unmerge = el("button", { type: "button", title: "Back to the stretches it was made of" }, "Unmerge");
    unmerge.addEventListener("click", async () => {
      unmerge.disabled = true;
      const done = await post("/api/unmerge", { questions: [{ question: q.id, start: q.start }] });
      if (done.error) { status(done.error, true); unmerge.disabled = false; return; }
      if (done.stale) return;
      saved = { text: "stretches separate again", locate: () => null };
      if (!(await load(view.date, true))) return;
      status("Saved: " + saved.text);
      showNothing();
    });
    merged.append(el("h3", {}, "Merged"), el("p", { class: "dim" }, "Stretches gathered by hand: answer them once."), unmerge);
    body.append(merged);
  }
  const before = [...view.questions].reverse().find((o) => o.start < q.start);
  const after = view.questions.find((o) => o.start > q.start);
  const previous = el("button", { type: "button" }, "‹ Previous");
  previous.disabled = !before;
  previous.addEventListener("click", () => showQuestion(before.id));
  const later = el("button", { type: "button" }, "Later ›");
  later.disabled = !after;
  later.addEventListener("click", () => showQuestion(after.id));
  const { form, input } = answerForm({
    options: q.options, scopes: q.scopes, withComment: true,
    drop: q.gap ? { label: "A break", title: "No card: you weren't working" } : { label: "Drop it", title: "No card: it goes to no worklog" },
    more: [previous, later],
    send: async (task, scope, comment) => {
      const done = await post("/api/answer", { question: q.id, start: q.start, task, comment,
                                               scope: task === "-" && q.gap ? null : scope });
      if (done.error) return done.error;
      if (done.stale) return null;
      const what = task === "-" ? (q.gap ? "a break" : "dropped") : task.toUpperCase();
      const more = done.body.changed > 1 ? ` and ${done.body.changed - 1} more of "${q.name}"` : "";
      await settle(`${hhmm(q.start)}-${hhmm(q.end)}: ${what}${more}${scope !== null ? ", from now on too" : ""}`,
                   () => answeredAt(q.start, q.end, q.gap ? ["break", "added"] : ["card", "dropped"]), q.start);
      return null;
    },
  });
  body.append(form);
  input.focus();
}

// after a change: the day read again, the change on top of the panel, the next question if any
async function settle(text, locate, after) {
  saved = { text, locate };
  if (!(await load(view.date, true))) return;
  status("Saved: " + text);
  const next = view.questions.find((q) => q.start > after) || view.questions[0];
  if (next) showQuestion(next.id);
  else showNothing();
}

async function showEntry(n) {
  const e = view.entries.find((e) => e.n === n);
  const body = panelStart("Entry", { mode: "entry", n });
  body.append(el("p", { class: "dim" }, "Loading…"));
  let entry;
  startBusy("Reading the entry");
  try {
    entry = await getJSON(`/api/entry?date=${encodeURIComponent(view.date)}&n=${n}`);
  } catch (err) {
    body.lastChild.textContent = err.message;
    return;
  } finally {
    stopBusy();
  }
  if (panel.mode !== "entry" || panel.n !== n) return;
  body.lastChild.remove();
  const head = el("div", { class: "detail-head" });
  head.append(taskChip(entry.task, e?.kind), el("span", { class: "dim" }, `#${entry.n} · ${hhmm(entry.start)}-${hhmm(entry.end)} · ${entry.minutes} min`));
  body.append(head);
  const list = el("ul", { class: "pieces" });
  for (const p of entry.pieces) {
    const li = el("li");
    li.append(el("span", { class: "m" }, Math.round(p.seconds / 60) + "m"), el("span", { class: "what" }, p.label), el("span", { class: "stream" }, p.stream));
    list.append(li);
  }
  body.append(list);
  if (!entry.pieces.length && !entry.glances.length) body.append(el("p", { class: "dim" }, "Nothing recorded in it: an entry you added."));
  if (entry.glances.length) {
    const seconds = entry.glances.reduce((sum, g) => sum + g.seconds, 0);
    const details = el("details", { class: "glances" });
    details.open = !entry.pieces.length;
    details.append(el("summary", {}, `${entry.pieces.length ? "and " : ""}${entry.glances.length} glances of under 30 s, ${seconds} s in all`));
    const glances = el("ul", { class: "pieces" });
    for (const g of entry.glances) {
      const li = el("li");
      li.append(el("span", { class: "m" }, g.seconds + "s"), el("span", { class: "what" }, g.label || "(no title)"), el("span", { class: "stream" }, g.stream));
      glances.append(li);
    }
    details.append(glances);
    body.append(details);
  }
  if (entry.prompts.length) {
    body.append(el("h3", { class: "sub" }, "Prompts"));
    for (const p of entry.prompts) {
      const div = el("div", { class: "prompt" });
      div.append(el("time", {}, hhmm(p.when)), document.createTextNode(p.text.slice(0, 300)));
      body.append(div);
    }
  }
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, entry.task === "?" ? "Its card" : "Change its card"));
  wrap.append(editForm([e], entry.scopes, entry.task === "?" ? "" : entry.task).form);
  body.append(wrap);
  if (e && entry.minutes > 1) body.append(withForm(splitForm([e])));
}

// a node in a block of the panel, as its forms are
function withForm(node) {
  const box = el("div", { class: "form" });
  box.append(node);
  return box;
}

// time merged by mistake into entries: from when to when, within the entries you tick, takes another card
function splitForm(entries, reopen = reopenEntry) {
  const wrap = el("details", { class: "split" });
  wrap.append(el("summary", {}, "Give part of this time another card or comment"));
  wrap.append(el("p", { class: "dim" }, "Tick the entries, say from when to when: within them, that time takes the card you pick and the rest of each keeps its card. With the card it has already and a comment, that time keeps its card with that comment, added to the card's worklog."));
  const name = (e) => (e.task === "?" || e.task.startsWith("? ") ? "no card" : e.task);
  const ticks = entries.map((e) => {
    const box = el("input", { type: "checkbox", "aria-label": `Entry ${hhmm(e.start)}-${hhmm(e.end)} ${name(e)}` });
    box.checked = true;
    return { e, box };
  });
  const list = el("ul", { class: "pieces split-entries" });
  for (const { e, box } of ticks) {
    const li = el("li");
    const tick = el("label");
    tick.append(box, document.createTextNode(` ${hhmm(e.start)}-${hhmm(e.end)} `), el("span", { class: "what" }, `${name(e)} · ${e.lane}`), el("span", { class: "m" }, e.minutes + "m"));
    li.append(tick);
    list.append(li);
  }
  if (entries.length > 1) wrap.append(list);
  const start = el("input", { type: "time", "aria-label": "From", required: "true" });
  const end = el("input", { type: "time", "aria-label": "To", required: "true" });
  const fields = el("div", { class: "time-fields" });
  const label = (text, input) => { const l = el("label"); l.append(document.createTextNode(text), input); return l; };
  fields.append(label("From", start), label("to", end));
  const chosen = () => ticks.filter((t) => t.box.checked).map((t) => t.e);
  let touched = false;
  const fill = () => {  // what the chosen entries span, until you write your own
    const picked = chosen();
    if (touched || !picked.length) return;
    start.value = hhmm(picked.reduce((m, e) => (Date.parse(e.start) < Date.parse(m) ? e.start : m), picked[0].start));
    end.value = hhmm(picked.reduce((m, e) => (Date.parse(e.end) > Date.parse(m) ? e.end : m), picked[0].end));
  };
  const held = el("p", { class: "dim", "aria-live": "polite" });
  const showHeld = () => {
    held.textContent = "";
    const picked = chosen();
    if (!picked.length) { held.textContent = "Tick at least one entry."; return; }
    if (!start.value || !end.value) return;
    if (end.value <= start.value) { held.textContent = "An end after the start."; return; }
    const a = Date.parse(view.date + "T" + start.value), z = Date.parse(view.date + "T" + end.value);
    let part = 0, all = 0;
    for (const e of picked) {
      all += e.minutes;
      part += Math.max(0, Math.round((Math.min(z, Date.parse(e.end)) - Math.max(a, Date.parse(e.start))) / 60000));
    }
    held.textContent = part ? `${part} min of the ${all} go to the card you pick; ${all - part} stay.` : "That time is outside the entries ticked.";
  };
  for (const { box } of ticks) box.addEventListener("change", () => { fill(); showHeld(); });
  for (const input of [start, end]) input.addEventListener("input", () => { touched = true; showHeld(); });
  fill();
  showHeld();
  const send = async (task, comment) => {
    const picked = chosen();
    if (!picked.length) return "Tick at least one entry.";
    if (!start.value || !end.value) return "Say from when to when.";
    if (end.value <= start.value) return "An end after the start.";
    const done = await post("/api/split", { entries: picked.map((e) => ({ n: e.n, start: e.start })), start: start.value, end: end.value, task, comment });
    if (done.error) return done.error;
    if (done.stale) return null;
    const what = task === "-" ? "dropped" : task === "?" ? "asked about again" : task.toUpperCase();
    saved = { text: `${start.value}-${end.value}: ${what}`, locate: () => answeredAt(view.date + "T" + start.value, view.date + "T" + end.value, ["dropped"]) };
    if (!(await load(view.date, true))) return null;
    status("Saved: " + saved.text);
    const part = { lane: picked[0].lane, start: new Date(view.date + "T" + start.value).toISOString(), end: new Date(view.date + "T" + end.value).toISOString() };
    if (task === "-" || task === "?" || !reopen(part, task.toUpperCase())) showNothing();
    return null;
  };
  const ask = el("button", { type: "button", title: "It goes back to the To answer list" }, "Ask again");
  const { form, input } = answerForm({
    give: "Give that time this card", withComment: true, before: [fields, held],
    drop: { label: "Drop that time", title: "No card: it goes to no worklog" },
    more: [ask], send: (task, _scope, comment) => send(task, comment),
  });
  ask.addEventListener("click", async () => {
    const failed = await send("?", "");
    if (failed) form.querySelector(".error").textContent = failed;
  });
  wrap.append(form);
  wrap.addEventListener("toggle", () => { if (wrap.open) input.focus(); });
  return wrap;
}

// after a change, `reopen(first)` shows what now holds the first entry's time
function editForm(entries, scopes, initial, reopen = reopenEntry, dropLabel = entries.length > 1 ? "Drop them" : "Drop it",
                  { options = [], withComment = false } = {}) {
  const first = entries[0];
  return answerForm({
    scopes, initial, options, withComment, give: "Save",
    drop: { label: dropLabel, title: "No card: it goes to no worklog" },
    send: async (task, scope, comment) => {
      const done = await post("/api/set", { entries: entries.map((e) => ({ n: e.n, start: e.start })), task, scope, comment });
      if (done.error) return done.error;
      if (done.stale) return null;
      const what = task === "-" ? "dropped" : task.toUpperCase();
      const span = `${hhmm(first.start)}-${hhmm(entries[entries.length - 1].end)}`;
      saved = { text: `${span}: ${what}${scope !== null ? ", from now on too" : ""}`,
                locate: () => answeredAt(first.start, entries[entries.length - 1].end, ["dropped"]) };
      if (!(await load(view.date, true))) return null;
      status("Saved: " + saved.text);
      if (task === "-" || !reopen(first, task.toUpperCase())) showNothing();
      return null;
    },
  });
}

function reopenEntry(first) {
  const again = view.entries.find((x) => x.lane === first.lane && overlaps(x, first));
  if (again) showEntry(again.n);
  return Boolean(again);
}

function reopenRow(first, task) {
  const there = view.rows.filter((r) => r.lane === first.lane && overlaps(r, first));
  const again = there.find((r) => r.task.toUpperCase() === task) || there[0];
  if (again) openRow(again);
  return Boolean(again);
}

function reopenGroup(_first, task) {
  const g = view.groups.find((g) => g.task.toUpperCase() === task || g.task.toUpperCase().startsWith(task + ":"));
  if (g) showGroup(g.task);
  return Boolean(g);
}

function rowHead(r) {
  const head = el("div", { class: "detail-head" });
  head.append(taskChip(r.task, r.kind), el("span", { class: "dim" }, `${r.lane} · ${hhmm(r.start)}-${hhmm(r.end)} · ${fmt(r.minutes)}`));
  return head;
}

// a row: what it holds, its entries, and a card for all of them
async function showRow(id) {
  const r = rowOf(id);
  if (!r) return showNothing();
  const body = panelStart("Row", { mode: "row", id });
  body.append(rowHead(r));
  if (r.name) body.append(el("p", { class: "dim" }, r.name));
  const loading = el("p", { class: "dim" }, "Loading…");
  body.append(loading);
  let got;
  try {
    got = await getJSON(`/api/row?date=${encodeURIComponent(view.date)}&n=${r.entries.join(",")}`);
  } catch (err) {
    loading.textContent = err.message;
    return;
  }
  if (panel.mode !== "row" || panel.id !== id) return;
  loading.remove();
  for (const section of got.sections) {
    const div = el("div", { class: "q-section" });
    div.append(el("h3", {}, section.label), el("pre", {}, section.lines.join("\n")));
    body.append(div);
  }
  const entries = r.entries.map((n) => view.entries.find((e) => e.n === n)).filter(Boolean);
  if (entries.length > 1) {
    const details = el("details", { class: "glances" });
    details.append(el("summary", {}, `${entries.length} entries`));
    const list = el("ul", { class: "pieces" });
    for (const e of entries) {
      const li = el("li");
      const what = el("button", { class: "link", type: "button" }, `${hhmm(e.start)}-${hhmm(e.end)}`);
      what.addEventListener("click", () => showEntry(e.n));
      li.append(el("span", { class: "m" }, e.minutes + "m"), what);
      list.append(li);
    }
    details.append(list);
    body.append(details);
  }
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, "Change its card"));
  wrap.append(editForm(entries, got.scopes, r.task, reopenRow, "Drop it").form);
  body.append(wrap);
  if (entries.some((e) => e.minutes > 1)) body.append(withForm(splitForm(entries, reopenRow)));
}

// a card's comment on its block: click it to change it there
function commentLine(g) {
  const line = el("button", { class: "comment" + (g.default ? " default" : "") + (g.comment ? "" : " none"), type: "button",
                              title: g.default ? "Suggested: click to write your own" : "Click to change it" },
                  g.comment || "add a comment");
  line.addEventListener("click", () => {
    const editor = commentEditor(g, () => editor.replaceWith(commentLine(g)));
    line.replaceWith(editor);
    editor.querySelector("textarea").focus();
  });
  return line;
}

// the comment Jira gets for a card, one line: Enter saves, Escape gives up (`cancel`, when there's
// somewhere to go back to); saved empty, the suggestion comes back
function commentEditor(g, cancel) {
  const box = el("div", { class: "comment-edit" });
  const input = el("textarea", { rows: 2, "aria-label": `Comment of ${g.task}`, placeholder: "what you did, as Jira gets it",
                                 spellcheck: "true" });
  input.value = g.comment;
  const error = el("div", { class: "error", role: "alert" });
  const actions = el("div", { class: "actions" });
  const save = el("button", { class: "primary", type: "button" }, "Save comment");
  const buttons = [save];
  const send = async (text, button) => {
    const label = button.textContent;
    buttons.forEach((b) => { b.disabled = true; });
    button.textContent = "Saving…";
    error.textContent = "";
    const done = await post("/api/comment", { task: g.task, comment: text });
    if (done.error) {
      error.textContent = done.error;
      buttons.forEach((b) => { b.disabled = false; });
      button.textContent = label;
      return;
    }
    if (done.stale) return;
    saved = { text: `${g.task}: ${text.trim() ? "comment saved" : "the suggested comment back"}`, locate: null };
    if (!(await load(view.date, true))) return;
    status("Saved: " + saved.text);
    showGroup(g.task);
  };
  save.addEventListener("click", () => send(input.value, save));
  actions.append(save);
  if (!g.default) {
    const back = el("button", { type: "button", title: "Your comment goes, timelog's suggestion comes back" }, "Use the suggestion");
    back.addEventListener("click", () => send("", back));
    buttons.push(back);
    actions.append(back);
  }
  if (cancel) {
    const no = el("button", { type: "button" }, "Cancel");
    no.addEventListener("click", cancel);
    actions.append(no);
  }
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      send(input.value, save);
    } else if (ev.key === "Escape" && cancel) {
      cancel();
    }
  });
  box.append(input, actions, error);
  return box;
}

// what to write a card's comment from: its PRs and prompts that day
async function cardNotes(g, box) {
  let got;
  try {
    got = await getJSON(`/api/card?date=${encodeURIComponent(view.date)}&task=${encodeURIComponent(g.task)}`);
  } catch (e) {
    return;  // the comment can be written without them
  }
  if (panel.mode !== "group" || panel.task !== g.task || (!got.prs.length && !got.prompts.length)) return;
  const details = el("details", { class: "glances" });
  details.open = g.default;
  details.append(el("summary", {}, [got.prs.length && `${got.prs.length} PR${got.prs.length > 1 ? "s" : ""}`,
                                     got.prompts.length && `${got.prompts.length} prompt${got.prompts.length > 1 ? "s" : ""}`]
    .filter(Boolean).join(" and ") + " to write it from"));
  const list = el("ul", { class: "pieces" });
  for (const pr of got.prs) {
    const li = el("li");
    li.append(el("span", { class: "m" }, "PR"), el("span", { class: "what" }, `${pr.ref} ${pr.title}`));
    list.append(li);
  }
  for (const text of got.prompts) {
    const li = el("li");
    li.append(el("span", { class: "m" }, "›"), el("span", { class: "what" }, text));
    list.append(li);
  }
  details.append(list);
  box.append(details);
}

// a card: its rows, and another card for all of it
function showGroup(task) {
  const g = groupOf(task);
  if (!g) return showNothing();
  const body = panelStart("Card", { mode: "group", task });
  const head = el("div", { class: "detail-head" });
  head.append(taskChip(g.task, "work"), el("span", { class: "dim" }, `${fmt(g.minutes)} logged · Jira gets ${fmt(g.jira)}`));
  body.append(head);
  if (g.summary) body.append(el("p", {}, g.summary));
  const list = el("ul", { class: "rows" });
  list.append(...g.rows.map(rowOf).map(rowButton));
  body.append(list);
  const comment = el("div", { class: "form" });
  comment.append(el("h3", { class: "sub" }, "Worklog comment"), commentEditor(g, null));
  const notes = el("div", { class: "card-notes" });
  comment.append(notes);
  body.append(comment);
  cardNotes(g, notes);
  const entries = entriesOfGroup(g).map((n) => view.entries.find((e) => e.n === n)).filter(Boolean)
    .sort((a, b) => a.start.localeCompare(b.start));
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, "Move all of it to another card"));
  wrap.append(editForm(entries, [], g.task, reopenGroup, "Drop all of it").form);
  body.append(wrap);
  mark();
}

function showAnswered(i) {
  const a = view.answers[i];
  if (!a) return showNothing();
  const body = panelStart("Answered", { mode: "answered", i });
  const head = el("div", { class: "q-head" });
  head.append(el("div", { class: "kind" }, `${hhmm(a.start)}-${hhmm(a.end)}${a.lane && a.lane !== "you" ? " · " + a.lane : ""}`));
  const label = el("div");
  label.append(answerLabel(a));
  head.append(label);
  body.append(head);
  if (a.kind === "break" || a.kind === "dropped") {
    body.append(el("p", { class: "dim" }, a.kind === "break"
      ? "You said you weren't working then. Taking it back asks about this stretch again."
      : "It goes to no worklog. Bringing it back gives it the card it had."));
    const undo = el("button", { class: "primary", type: "button" }, a.kind === "break" ? "Not a break: ask again" : "Bring it back");
    const error = el("div", { class: "error", role: "alert" });
    undo.disabled = view.pushed;
    if (view.pushed) error.textContent = "This day was handed over: its entries stay as sent.";
    undo.addEventListener("click", async () => {
      undo.disabled = true;
      undo.textContent = "Saving…";
      const done = await post("/api/undo", { kind: a.kind, start: a.start, end: a.end, lane: a.lane ?? null });
      if (done.error) {
        error.textContent = done.error;
        undo.disabled = false;
        return;
      }
      if (done.stale) return;
      saved = { text: `${hhmm(a.start)}-${hhmm(a.end)}: ${a.kind === "break" ? "not a break" : "back"}`, locate: null };
      if (!(await load(view.date, true))) return;
      status("Saved: " + saved.text);
      const q = view.questions.find((q) => overlaps(q, a));
      const e = view.entries.find((e) => overlaps(e, a) && (!a.lane || e.lane === a.lane));
      if (q) showQuestion(q.id);
      else if (e) showEntry(e.n);
      else showNothing();
    });
    const actions = el("div", { class: "actions" });
    actions.append(undo);
    body.append(actions, error);
    return;
  }
  const entries = entriesOf(a);
  if (!entries.length) {
    body.append(el("p", { class: "dim" }, "Its entries aren't in the day any more."));
    return;
  }
  const list = el("ul", { class: "pieces" });
  for (const e of entries) {
    const li = el("li");
    const what = el("span", { class: "what" });
    what.append(taskChip(e.task, e.kind));
    li.append(el("span", { class: "m" }, e.minutes + "m"), what, el("span", { class: "stream" }, `#${e.n} · ${hhmm(e.start)}-${hhmm(e.end)} · ${e.sources}`));
    list.append(li);
  }
  body.append(list);
  const tasks = [...new Set(entries.map((e) => e.task))];
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, "Change its card"));
  wrap.append(editForm(entries, [], tasks.length === 1 ? tasks[0] : "").form);
  body.append(wrap);
}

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
