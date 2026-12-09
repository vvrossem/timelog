"use strict";
// the settings: default cards, rules and folders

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
