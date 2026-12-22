"use strict";
// forms on entries, a row, a card and its comment, what was answered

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
    tick.append(box, document.createTextNode(` ${hhmm(e.start)}-${hhmm(e.end)} `), el("span", { class: "what" }, `${name(e)} · ${laneName(e.lane)}`), el("span", { class: "m" }, e.minutes + "m"));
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
  const entries = () => entriesNumbered(r.entries);
  const about = el("span", { class: "dim" }, `${laneName(r.lane)} · `);
  about.append(spanField(r.start, r.end, (start) => `span:panel:${r.lane}:${r.task}:${start}`, entries, `${cardName(r.task)}, ${laneName(r.lane)}`),
               document.createTextNode(` · ${fmt(r.minutes)}`));
  head.append(cardField(r.task, r.kind, "panel", entries, { label: `${cardName(r.task)} ${hhmm(r.start)}-${hhmm(r.end)}` }), about);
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
  const g = groupOf(r.task);
  if (g) body.append(commentBlock(g));
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, "Change its card"));
  wrap.append(editForm(entries, got.scopes, r.task, reopenRow, "Drop it").form);
  body.append(wrap);
  if (entries.some((e) => e.minutes > 1)) body.append(withForm(splitForm(entries, reopenRow)));
}

// a card's comment where it shows: click it to change it there (one field open at a time, see edit.js).
// `g` is a task's group, or a card's worklog ({card, tasks}) whose own comment stands for its tasks';
// `where` tells apart the places it shows
function commentLine(g, where = "group") {
  const title = g.card ? (g.default ? `Its ${g.tasks} tasks' comments, joined: click to write the card's own`
                                    : "The card's own comment, whatever its tasks say: click to change it")
    : g.replaced ? "What Jira gets has the card's own comment: changing this one replaces it"
    : g.default ? "Suggested: click to write your own" : "Click to change it";
  const line = el("button", { class: "comment" + (g.default ? " default" : "") + (g.comment ? "" : " none")
                                + (g.replaced ? " replaced" : "") + (g.card ? " joined" : ""), type: "button", title },
                  g.comment || "add a comment");
  const key = `comment:${where}:${g.card ? "card " : ""}${g.task}`;
  return editable(line, key, () => commentEditor(g, key));
}

// the comment of the card an entry or row has, in its panel
function commentBlock(g) {
  const box = el("div", { class: "form panel-comment" });
  box.append(el("h3", { class: "sub" }, "Worklog comment"), commentLine(g, "panel"));
  return box;
}

// the editor of the comment Jira gets for a card, one line; saved empty, the suggestion comes back.
// Saved, the page stays as it was, the focus on the comment (`key`)
function commentEditor(g, key) {
  const box = el("div", { class: "comment-edit" });
  const input = el("textarea", { rows: 2, "aria-label": `Comment of ${g.task}`, placeholder: "what you did, as Jira gets it",
                                 spellcheck: "true" });
  input.value = g.comment;
  const error = el("div", { class: "error", role: "alert" });
  const actions = el("div", { class: "actions" });
  const save = el("button", { class: "primary", type: "button" }, "Save comment");
  const buttons = [save];
  let text = null, button = save;  // what a button asked to save instead of the field's text
  const send = async () => {
    const value = text ?? input.value;
    const label = button.textContent;
    buttons.forEach((b) => { b.disabled = true; });
    button.textContent = "Saving…";
    error.textContent = "";
    const done = await post("/api/comment", g.card ? { card: g.card, comment: value } : { task: g.task, comment: value });
    if (done.error) {
      error.textContent = done.error;
      buttons.forEach((b) => { b.disabled = false; });
      button.textContent = label;
      text = null;
      button = save;
      return done.error;
    }
    if (done.stale) return null;
    saved = { text: `${g.task}: ${value.trim() ? "comment saved" : g.card ? "its tasks' comments back" : "the suggested comment back"}`, locate: null };
    if (await refresh(key)) status("Saved: " + saved.text);
    return null;
  };
  save.addEventListener("click", () => saveField());
  actions.append(save);
  if (!g.default) {
    const back = g.card ? el("button", { type: "button", title: "The card's own comment goes: Jira gets its tasks' again" }, "Use its tasks' comments")
      : el("button", { type: "button", title: "Your comment goes, timelog's suggestion comes back" }, "Use the suggestion");
    back.addEventListener("click", () => {
      text = "";
      button = back;
      saveField();
    });
    buttons.push(back);
    actions.append(back);
  }
  const no = el("button", { type: "button", title: "Escape" }, "Cancel");
  no.addEventListener("click", () => fieldOpen?.close(true));
  actions.append(no);
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      saveField();
    }
  });
  const notes = el("div", { class: "card-notes" });
  box.append(input, actions, error, notes);
  cardNotes(g, notes);
  return { node: box, input, dirty: () => input.value.trim() !== g.comment.trim(), save: send };
}

// what to write a card's comment from, under its editor: its PRs and prompts that day
async function cardNotes(g, box) {
  let got;
  try {
    got = await getJSON(`/api/card?date=${encodeURIComponent(view.date)}&task=${encodeURIComponent(g.task)}`);
  } catch (e) {
    return;  // the comment can be written without them
  }
  if (!box.isConnected || (!got.prs.length && !got.prompts.length)) return;  // closed meanwhile, or nothing
  const details = el("details", { class: "glances" });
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
  head.append(cardField(g.task, "work", "panel", () => entriesNumbered(entriesOfGroup(g))),
              el("span", { class: "dim" }, `${fmt(g.minutes)} logged · Jira gets ${fmt(g.jira)}`));
  body.append(head);
  if (g.summary) body.append(el("p", {}, g.summary));
  const list = el("ul", { class: "rows" });
  list.append(...g.rows.map(rowOf).map((r) => rowButton(r, "panel")));
  body.append(list);
  const comment = commentBlock(g);
  if (g.replaced) comment.append(el("p", { class: "dim" }, "Jira gets the card's own comment, written in What Jira gets: saving this one replaces it."));
  body.append(comment);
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
  head.append(el("div", { class: "kind" }, `${hhmm(a.start)}-${hhmm(a.end)}${a.lane && a.lane !== "you" ? " · " + laneName(a.lane) : ""}`));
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
