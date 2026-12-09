"use strict";
// the page's state, helpers, loading the day and what is shown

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

// a time field as plain text, HH:MM: WebKitGTK (the desktop app) draws <input type="time"> as a box that can't be edited, and
// a text field behaves the same in every browser. "9:30", "930" and "9h30" are read as 09:30 when you leave it
function normalTime(text) {
  const m = String(text).trim().match(/^(\d{1,2})(?:[:h.]?(\d{2}))?$/);
  if (!m || +m[1] > 23 || +(m[2] || 0) > 59) return "";
  return String(+m[1]).padStart(2, "0") + ":" + (m[2] || "00");
}

function timeValue(input) {
  return normalTime(input.value);
}

function timeInput(label) {
  const input = el("input", { type: "text", class: "time-text", inputmode: "numeric", maxlength: "5", placeholder: "HH:MM",
                              "aria-label": label, autocomplete: "off", spellcheck: "false" });
  input.addEventListener("blur", () => {
    const t = normalTime(input.value);
    if (t && t !== input.value) { input.value = t; input.dispatchEvent(new Event("input")); }
  });
  return input;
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
