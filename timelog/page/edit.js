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
