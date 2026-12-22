"use strict";
// the panel: time added by hand, what is picked, the push plan and the days not pushed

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

// the work recorded after the day was pushed to Jira: for each late span, the entries of your lane in
// it, with a split form scoped to that span, so dropping or giving a card touches only that time
function showLateWork() {
  const body = panelStart("After the push", { mode: "late" });
  const spans = (view.late || []).slice().sort((a, b) => a.start.localeCompare(b.start));
  if (!spans.length) {
    body.append(el("p", { class: "dim" }, "No work after the push on this day."));
    return;
  }
  const total = spans.reduce((sum, l) => sum + Math.round((Date.parse(l.end) - Date.parse(l.start)) / 60000), 0);
  const head = el("div", { class: "detail-head" });
  head.append(el("strong", {}, spans.length === 1 ? "1 stretch" : spans.length + " stretches"),
              el("span", { class: "dim" }, fmt(total) + " after the push"));
  body.append(head);
  body.append(el("p", { class: "dim" }, "Work recorded after this day was sent to Jira. Give it a card or drop it below: only that time is touched, the rest of the day stays as sent. Then use Send to Jira to add it."));
  for (const l of spans) {
    const entries = view.entries.filter((e) => e.lane === "you" && overlaps(e, l))
      .sort((a, b) => a.start.localeCompare(b.start));
    const section = el("div", { class: "form" });
    section.append(el("h3", { class: "sub" }, hhmm(l.start) + "-" + hhmm(l.end)));
    if (!entries.length) {
      section.append(el("p", { class: "dim" }, "Nothing of yours recorded in it."));
      body.append(section);
      continue;
    }
    const form = splitForm(entries, () => false);
    // pre-fill the split's time range to the late span, overriding the entries' own span
    form.open = true;
    const times = form.querySelectorAll("input[type=time]");
    if (times.length === 2) {
      times[0].value = hhmm(l.start);
      times[1].value = hhmm(l.end);
      times[1].dispatchEvent(new Event("input", { bubbles: true }));  // marks it set, refreshes the held note
    }
    section.append(form);
    body.append(section);
  }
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
