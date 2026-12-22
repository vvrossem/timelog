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

// after a change made where it shows: the day read again, the panel showing what it showed (a card
// `moved` to another, that one), and the focus back on the field changed (`key`, see edit.js), unless
// another was opened meanwhile
async function refresh(key, moved = null) {
  const before = panel;
  const row = before.mode === "row" ? rowOf(before.id) : null;
  const entry = before.mode === "entry" ? view.entries.find((e) => e.n === before.n) : null;
  const question = before.mode === "question" ? current() : null;
  if (!(await load(view.date, true))) return false;
  const task = before.mode === "group" && moved?.from === before.task ? moved.to : before.task;
  if (before.mode === "group" && groupOf(task)) showGroup(task);
  else if (row) {
    const there = view.rows.filter((r) => r.lane === row.lane && overlaps(r, row));
    const again = there.find((r) => r.task === row.task) || there[0];
    if (again && again.question === null) await showRow(again.id);
    else if (again) showQuestion(again.question);
  } else if (entry) {
    const again = view.entries.find((e) => e.lane === entry.lane && overlaps(e, entry));
    if (again) await showEntry(again.n);
  } else if (question) {
    const again = view.questions.find((q) => overlaps(q, question));
    if (again) showQuestion(again.id);
  }
  if (key && !fieldNext && (!fieldOpen || fieldOpen.key === fieldSaving)) fieldNode(key)?.focus();
  return true;
}

function render() {
  $("day-label").textContent = view.label;
  document.title = "timelog · " + view.label;
  $("pushed").hidden = !view.pushed;
  $("undo-change").hidden = !view.undo;
  $("undo-change").title = `Take back the last change made here (Ctrl+Z): ${view.undo} can be`;
  // sent, then changed: Jira has the worklogs as they were
  $("pushed").textContent = view.unsent ? `handed over · ${view.unsent} change${view.unsent > 1 ? "s" : ""} not sent` : "handed over";
  $("pushed").classList.toggle("unsent", view.unsent > 0);
  $("pushed").title = view.unsent ? "Changed since it was sent: Send to Jira updates it" : "";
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

// the entries numbered so, as the day has them now
function entriesNumbered(numbers) {
  return numbers.map((n) => view.entries.find((e) => e.n === n)).filter(Boolean);
}

// an agent's lane (`agent <session>`) as the page names it: its agent, then its session's title
function laneName(lane) {
  const a = view.agents[lane];
  return a ? `${a.agent} · ${a.title || lane.slice("agent ".length)}` : lane;
}

function laneAgent(lane) {
  return view.agents[lane]?.agent ?? lane;
}

// the agents' logos, from Simple Icons 16.41.0 (CC0-1.0, simpleicons.org), on a 24 by 24 box
const LOGOS = {
  claude: { color: "#D97757", d: "m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z" },
  copilot: { color: "currentColor", d: "M23.922 16.997C23.061 18.492 18.063 22.02 12 22.02 5.937 22.02.939 18.492.078 16.997A.641.641 0 0 1 0 16.741v-2.869a.883.883 0 0 1 .053-.22c.372-.935 1.347-2.292 2.605-2.656.167-.429.414-1.055.644-1.517a10.098 10.098 0 0 1-.052-1.086c0-1.331.282-2.499 1.132-3.368.397-.406.89-.717 1.474-.952C7.255 2.937 9.248 1.98 11.978 1.98c2.731 0 4.767.957 6.166 2.093.584.235 1.077.546 1.474.952.85.869 1.132 2.037 1.132 3.368 0 .368-.014.733-.052 1.086.23.462.477 1.088.644 1.517 1.258.364 2.233 1.721 2.605 2.656a.841.841 0 0 1 .053.22v2.869a.641.641 0 0 1-.078.256Zm-11.75-5.992h-.344a4.359 4.359 0 0 1-.355.508c-.77.947-1.918 1.492-3.508 1.492-1.725 0-2.989-.359-3.782-1.259a2.137 2.137 0 0 1-.085-.104L4 11.746v6.585c1.435.779 4.514 2.179 8 2.179 3.486 0 6.565-1.4 8-2.179v-6.585l-.098-.104s-.033.045-.085.104c-.793.9-2.057 1.259-3.782 1.259-1.59 0-2.738-.545-3.508-1.492a4.359 4.359 0 0 1-.355-.508Zm2.328 3.25c.549 0 1 .451 1 1v2c0 .549-.451 1-1 1-.549 0-1-.451-1-1v-2c0-.549.451-1 1-1Zm-5 0c.549 0 1 .451 1 1v2c0 .549-.451 1-1 1-.549 0-1-.451-1-1v-2c0-.549.451-1 1-1Zm3.313-6.185c.136 1.057.403 1.913.878 2.497.442.544 1.134.938 2.344.938 1.573 0 2.292-.337 2.657-.751.384-.435.558-1.15.558-2.361 0-1.14-.243-1.847-.705-2.319-.477-.488-1.319-.862-2.824-1.025-1.487-.161-2.192.138-2.533.529-.269.307-.437.808-.438 1.578v.021c0 .265.021.562.063.893Zm-1.626 0c.042-.331.063-.628.063-.894v-.02c-.001-.77-.169-1.271-.438-1.578-.341-.391-1.046-.69-2.533-.529-1.505.163-2.347.537-2.824 1.025-.462.472-.705 1.179-.705 2.319 0 1.211.175 1.926.558 2.361.365.414 1.084.751 2.657.751 1.21 0 1.902-.394 2.344-.938.475-.584.742-1.44.878-2.497Z" },
};

// an agent lane's logo at `size` pixels, named after its agent; none for `you` or another agent
function laneLogo(lane, size, attrs = {}) {
  const logo = LOGOS[view.agents[lane]?.logo];
  if (!logo) return null;
  const svg = el("svg:svg", { viewBox: "0 0 24 24", width: size, height: size, role: "img", "aria-label": laneAgent(lane),
                              class: "logo", style: `color: var(--text); fill: ${logo.color}`, ...attrs });
  svg.append(el("svg:title", {}, laneAgent(lane)), el("svg:path", { d: logo.d }));
  return svg;
}

// a question's or a row's kind with its name: the agent alone when the name follows
function kindName(kind, name) {
  return name ? `${laneAgent(kind)} · ${name}` : laneName(kind);
}

function cardName(task) {
  return task === "?" || task.startsWith("? ") ? "no card" : task;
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
