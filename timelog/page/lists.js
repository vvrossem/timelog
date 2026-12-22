"use strict";
// the lists: the rows, the stretches to answer, picking them, and the cards' blocks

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
                  el("span", { class: "name" }, kindName(q.kind, q.name)),
                  el("span", { class: "dim" }, q.span.split(" · ")[1] || ""));
    button.classList.toggle("picked", pickedQ.has(q.id));
    button.addEventListener("click", (ev) => pickOr(ev, "q", q.id, () => showQuestion(q.id)));
    const pick = el("input", {
      type: "checkbox", class: "pick", "data-pick-question": q.id,
      "aria-label": `Select stretch ${kindName(q.kind, q.name)}, ${hhmm(q.start)}-${hhmm(q.end)}`,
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
                  el("span", { class: "dim" }, a.lane && a.lane !== "you" ? laneName(a.lane) : ""));
    button.addEventListener("click", () => showAnswered(i));
    const li = el("li");
    li.append(button);
    return li;
  }));
}

const LANE_KINDS = { agent: "agent", call: "call", todo: "todo", work: "work" };

// a row: its time to change in place, then what opens it. `where` tells apart the places it shows
function rowButton(r, where = "list") {
  const pick = el("input", {
    type: "checkbox", class: "pick", "data-pick-row": r.id,
    "aria-label": `Select ${laneName(r.lane)} row for ${r.task} at ${hhmm(r.start)}-${hhmm(r.end)}`,
  });
  pick.checked = picked.has(r.id);
  pick.addEventListener("change", () => {
    anchor = { kind: "row", id: r.id };
    togglePick(r.id);
  });
  const button = el("button", { class: "row", type: "button", "data-row": r.id,
                                title: `${r.task} · ${hhmm(r.start)}-${hhmm(r.end)} · ${r.minutes} min` });
  const when = spanField(r.start, r.end, (start) => `span:${where}:${r.lane}:${r.task}:${start}`, () => entriesNumbered(r.entries),
                         `${cardName(r.task)}, ${laneName(r.lane)}`);
  const lane = el("span", { class: "lane", style: `--c: var(${COLORS[LANE_KINDS[r.kind]]})`, title: laneName(r.lane) });
  const logo = laneLogo(r.lane, 13, { "aria-hidden": "true" });  // its agent follows in words
  lane.append(...(logo ? [logo, laneAgent(r.lane)] : [r.lane]));
  button.append(lane,
                el("span", { class: "name" }, r.name || view.agents[r.lane]?.title || (r.kind === "call" ? "call" : "")),
                el("span", { class: "m" }, fmt(r.minutes)));
  button.classList.toggle("picked", picked.has(r.id));
  button.addEventListener("click", (ev) => pickOr(ev, "row", r.id, () => openRow(r)));
  const li = el("li", { class: "row-item" });
  li.append(pick, when, button);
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
    list.append(...todo.map((r) => rowButton(r)));
    block.append(head, list);
    box.append(block);
  }
  const groups = view.groups.filter((g) => g.rows.some((id) => shown.has(id)));
  for (const g of groups) {
    const block = el("div", { class: "group" });
    const top = el("div", { class: "group-top" });
    const head = el("button", { class: "group-head rest", type: "button", "data-g": g.task, title: "See this card, move or drop all of it" });
    const time = el("span", { class: "time" }, fmt(g.minutes));
    if (g.jira !== g.minutes) time.append(el("span", { class: "dim" }, `Jira ${fmt(g.jira)}`));
    const kinds = g.rows.map((id) => rowOf(id).kind);
    head.append(el("span", { class: "sum" }, g.summary), time);
    head.addEventListener("click", () => showGroup(g.task));
    top.append(cardField(g.task, kinds.every((k) => k === "agent") ? "agent" : "work", "group", () => entriesNumbered(entriesOfGroup(g))), head);
    block.append(top);
    block.append(commentLine(g));
    const list = el("ul", { class: "rows" });
    list.append(...g.rows.map(rowOf).filter((r) => shown.has(r.id)).map((r) => rowButton(r)));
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
    // the card's worklog: all its tasks' entries
    card.append(cardField(w.card, "work", "table", () => view.entries.filter((e) => w.tasks.includes(e.task))));
    const tr = el("tr");
    if (w.sent === "add" || w.sent === "update") {  // a day sent: this one changed since, or is new
      tr.classList.add("unsent");
      card.append(el("span", { class: "unsent-tag", title: "Jira has it as it was sent: Send to Jira updates it" },
                     w.sent === "add" ? "not in Jira" : "changed since sent"));
    }
    // the comment Jira gets: a card of one task, that task's; of several, or with a comment of its own
    // still, the card's own, which stands for what its tasks' comments join into
    const tasks = view.groups.filter((g) => w.tasks.includes(g.task));
    const comment = el("td", { class: "worklog-comment" });
    if (tasks.length === 1 && !w.own) comment.append(commentLine(tasks[0], "table"));
    else comment.append(commentLine({ task: w.card, card: w.card, comment: w.comment, default: !w.own, tasks: tasks.length }, "table"));
    tr.append(card, el("td", { class: "time" }, hhmm(w.start)), el("td", { class: "time" }, fmt(w.minutes)), comment);
    return tr;
  }));
  $("totals").replaceChildren(...view.totals.flatMap((t) => [
    el("span", {}, t.what), el("span", { class: "t" }, t.time), el("span", { class: "dim" }, t.about)]));
}
