"use strict";
// the card picker, the answer form, a question and an entry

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
  head.append(el("div", { class: "kind" }, `${q.name ? laneAgent(q.kind) : laneName(q.kind)} · ${q.span}`));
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
  const about = el("span", { class: "dim" }, `#${entry.n} · `);
  if (e) {
    about.append(spanField(e.start, e.end, (start) => `span:entry:${e.lane}:${e.task}:${start}`, () => entriesNumbered([e.n]), `${cardName(e.task)}, ${laneName(e.lane)}`),
                 document.createTextNode(` · ${entry.minutes} min`));
    head.append(cardField(e.task, e.kind, "entry", () => entriesNumbered([e.n]), { label: `${cardName(e.task)} ${hhmm(e.start)}-${hhmm(e.end)}` }), about);
  } else {
    head.append(taskChip(entry.task, undefined), el("span", { class: "dim" }, `#${entry.n} · ${hhmm(entry.start)}-${hhmm(entry.end)} · ${entry.minutes} min`));
  }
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
  const g = groupOf(entry.task);
  if (g) body.append(commentBlock(g));
  const wrap = el("div", { class: "form" });
  wrap.append(el("h3", { class: "sub" }, entry.task === "?" ? "Its card" : "Change its card"));
  wrap.append(editForm([e], entry.scopes, entry.task === "?" ? "" : entry.task).form);
  body.append(wrap);
  if (e && entry.minutes > 1) body.append(withForm(splitForm([e])));
}
