"use strict";
// fields changed where they show: a click (or Enter) opens one in place, Enter saves, leaving it saves
// what you changed, Escape gives up. One is open at a time: opening another first saves or closes the
// one open, so nothing typed is lost when the day is drawn again

let fieldOpen = null;  // the field open: {key, node, dirty(), save(), close()}
let fieldSaving = null;  // the key of the field whose save is under way
let fieldNext = null;  // a field opened while another saved: opened once the day is drawn again

// `display` shows the value; `build()` makes its editor: {node, input, dirty(), save()}, save resolving to
// an error to show, or null once saved (the day read again, the page drawn anew)
function editable(display, key, build) {
  display.dataset.edit = key;
  display.classList.add("editable");
  display.edit = build;
  // pressed while another is open: that one saves first, and the page is dimmed until it's drawn again,
  // so the click may never come. Opened once the save is done
  display.addEventListener("pointerdown", () => { if (fieldOpen) fieldNext = key; });
  display.addEventListener("click", (ev) => {
    ev.stopPropagation();
    openField(key);
  });
  return display;
}

function fieldNode(key) {
  return [...document.querySelectorAll("[data-edit]")].find((node) => node.dataset.edit === key);
}

async function openField(key) {
  if (fieldOpen?.key === key) return;
  if (fieldSaving) {
    fieldNext = key;
    return;
  }
  if (fieldOpen && !(await leaveField())) return;  // its save failed: it stays open, with why
  if (fieldNext === key) fieldNext = null;
  const display = fieldNode(key);
  if (!display) return;
  const editor = display.edit();
  const field = {
    key, node: editor.node, dirty: editor.dirty, save: editor.save,
    close: (back = false) => {
      if (fieldOpen === field) fieldOpen = null;
      if (editor.node.isConnected) editor.node.replaceWith(display);
      if (back) display.focus();
    },
  };
  fieldOpen = field;
  display.replaceWith(editor.node);
  editor.input.focus();
  editor.input.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.preventDefault();
      ev.stopPropagation();
      field.close(true);
    }
  });
  // leaving it, but not for its own buttons or for another window
  editor.node.addEventListener("focusout", () => setTimeout(() => {
    if (fieldOpen === field && document.hasFocus() && !editor.node.contains(document.activeElement)) leaveField();
  }));
}

// the field open closed: saved when changed. False when its save failed
async function leaveField() {
  const field = fieldOpen;
  if (!field) return true;
  if (!field.dirty()) {
    field.close();
    const next = fieldNext;
    fieldNext = null;
    if (next) openField(next);
    return true;
  }
  return commitField(field);
}

async function commitField(field) {
  if (fieldSaving) return false;
  fieldSaving = field.key;
  let failed;
  try {
    failed = await field.save();
  } finally {
    fieldSaving = null;
  }
  if (failed) return false;
  if (fieldOpen === field) fieldOpen = null;
  const next = fieldNext;
  fieldNext = null;
  if (next && next !== field.key) openField(next);
  return true;
}

// the one open, saved as it is (Enter, its Save button)
function saveField() {
  return fieldOpen ? commitField(fieldOpen) : Promise.resolve(true);
}

// --- the fields --------------------------------------------------------------------------------------

// a card where it shows, for the entries `entries()` gives: another card, or - to drop them. `where` tells
// apart the places it shows; `moved(task)` the key of the field once it has that card
function cardField(task, kind, where, entries, { label = task, title = "Click to give it another card, or - to drop it" } = {}) {
  const display = el("button", { type: "button", class: "card-field", title });
  display.append(taskChip(task, kind));
  const key = (t) => `card:${where}:${t}`;
  return editable(display, key(task), () => {
    const box = el("div", { class: "field-edit card-edit" });
    const input = el("input", { type: "text", "aria-label": `Card of ${label}`, placeholder: "a card, or words of its summary",
                                autocomplete: "off", spellcheck: "false" });
    input.value = task;
    const picks = cardPicker(input);
    const error = el("div", { class: "error", role: "alert" });
    input.addEventListener("keydown", (ev) => {  // after the list's: Enter on a card of the list picks it first
      if (ev.key === "Enter") {
        ev.preventDefault();
        saveField();
      }
    });
    input.addEventListener("picked", () => saveField());
    box.append(input, picks, error);
    const value = () => input.value.trim();
    return {
      node: box, input,
      dirty: () => Boolean(value()) && value().toUpperCase() !== task.toUpperCase(),
      save: async () => {
        if (!value()) return (error.textContent = "Pick a card, or type one.");
        const now = entries();
        const done = await post("/api/set", { entries: now.map((e) => ({ n: e.n, start: e.start })), task: value() });
        if (done.error) return (error.textContent = done.error);
        if (done.stale) return null;
        const to = taskOf(value());
        saved = { text: `${label}: ${to === "-" ? "dropped" : to}`, locate: null };
        if (await refresh(key(to), { from: task, to })) status("Saved: " + saved.text);
        return null;
      },
    };
  });
}

// the task a typed card gives, as the server makes it (questions.task_of): its key in capitals, the rest
// as typed
function taskOf(typed) {
  return typed.replace(/^[A-Za-z][A-Za-z0-9]*-\d+\b/, (key) => key.toUpperCase());
}

// from when to when entries run, where it shows: shortened, what they have outside goes; lengthened, your
// time there takes their card (an agent's can only be shortened). `key(start)` names the field once it
// starts then
function spanField(start, end, key, entries, label) {
  const display = el("button", { type: "button", class: "when span-field", title: "Click to change from when to when" },
                     `${hhmm(start)}-${hhmm(end)}`);
  return editable(display, key(hhmm(start)), () => {
    const box = el("div", { class: "field-edit span-edit" });
    const from = el("input", { type: "time", "aria-label": `${label} from`, required: "true" });
    const to = el("input", { type: "time", "aria-label": `${label} to`, required: "true" });
    from.value = hhmm(start);
    to.value = hhmm(end);
    const error = el("div", { class: "error", role: "alert" });
    for (const input of [from, to]) {
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          saveField();
        } else if (ev.key === "Escape") {
          ev.preventDefault();
          fieldOpen?.close(true);
        }
      });
    }
    const pair = el("span", { class: "span-pair" });
    pair.append(from, el("span", { class: "dim" }, "-"), to);
    box.append(pair, error);
    return {
      node: box, input: from,
      dirty: () => from.value !== hhmm(start) || to.value !== hhmm(end),
      save: async () => {
        if (!from.value || !to.value) return (error.textContent = "Say from when to when.");
        if (to.value <= from.value) return (error.textContent = "An end after the start.");
        const now = entries();
        const done = await post("/api/resize", { entries: now.map((e) => ({ n: e.n, start: e.start })), start: from.value, end: to.value });
        if (done.error) return (error.textContent = done.error);
        if (done.stale) return null;
        saved = { text: `${label}: ${from.value}-${to.value}`, locate: () => answeredAt(start, end, ["dropped", "card", "added"]) };
        if (await refresh(key(from.value))) status("Saved: " + saved.text);
        return null;
      },
    };
  });
}
