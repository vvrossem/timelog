"""The settings of `timelog serve`: what its page shows of the config file, and the changes it makes to it
(a copy of the file before each, the rest of it kept). Nothing here reads or writes the tracker's token, email or
token command: only what is listed below"""
import re

from . import config
from . import questions
from . import rules


class Invalid(ValueError):
    pass


class Stale(ValueError):
    """the page shows a config that the file doesn't hold any more"""


CARD_KEYS = ("admin_card", "tooling_card", "fallback_card")  # tracker.*: the cards put by default
RULE_FIELDS = ("regex", "card", "name", "always_active", "side_activity", "comment")
FLAGS = ("always_active", "side_activity")
CARD = re.compile(r"^[A-Za-z][A-Za-z0-9]*-\d+$")
LIMITS = {"regex": 500, "card": 100, "name": 200, "comment": 500}


def available_cards():
    """the default cards this version of timelog knows"""
    return [k for k in CARD_KEYS if k in config.DEFAULTS["tracker"]]


def current():
    """the config file's content, merged with the defaults; Invalid when the file can't be read"""
    user, error = config.load_config()
    if error:
        raise Invalid(error)
    return user, config.merged(user)


def rule_view(rule):
    return {"regex": rule.get("regex", ""), "card": rule.get("card") or "", "name": rule.get("name") or "",
            "always_active": bool(rule.get("always_active")), "side_activity": bool(rule.get("side_activity")),
            "comment": rule.get("comment") or "", "admin": bool(rule.get("admin"))}


def view():
    """what the settings page shows"""
    _user, settings = current()
    tracker = settings["tracker"]
    return {
        "cards": {k: tracker.get(k) or "" for k in available_cards()},
        "retired_cards": list(tracker["retired_cards"]),
        "tooling_keywords": list(settings["tooling_keywords"]),
        "folder_cards": [{"folder": k, "card": v} for k, v in settings["folder_cards"].items()],
        "rules": [rule_view(r) for r in settings["rules"]],
        "defaults": [{**rule_view(r), "disabled": r["regex"] in settings["disabled_default_rules"]}
                     for r in rules.DEFAULT_RULES],
        "admin_card": tracker.get("admin_card") or "",
        "problems": list(config.problems(_user)),
    }


def key_of(value, what="card"):
    """a card key like abc-12, as ABC-12; Invalid when it isn't one"""
    text = value.strip() if isinstance(value, str) else ""
    if not CARD.match(text):
        raise Invalid(f"{what}: a card like ABC-12")
    return text.upper()


def optional_key(value, what):
    """a card key, or none for an empty answer"""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    return key_of(value, what)


def set_cards(body):
    """the default cards (tracker.admin_card, tooling_card, fallback_card) and the retired ones: the
    ones the body names, `` for none. Returns how many it changed"""
    user, settings = current()
    tracker = settings["tracker"]
    wanted = {}
    for key in available_cards():
        if key in body:
            wanted[key] = optional_key(body[key], key)
    retired = None
    if "retired_cards" in body:
        if not isinstance(body["retired_cards"], list) or len(body["retired_cards"]) > 200:
            raise Invalid("retired_cards: a list of cards")
        retired = list(dict.fromkeys(key_of(c, "retired_cards") for c in body["retired_cards"]))
    kept = set(retired if retired is not None else tracker["retired_cards"])
    for key, card in {**{k: tracker.get(k) for k in available_cards()}, **wanted}.items():
        if card and card in kept:
            raise Invalid(f"{key}: {card} is retired, so it is never offered: take it off the retired cards first")
    changed = [k for k, v in wanted.items() if (tracker.get(k) or None) != v]
    if retired is not None and retired != list(tracker["retired_cards"]):
        changed.append("retired_cards")
    if not changed:
        return 0

    def put(user):
        section = user.setdefault("tracker", {})
        for key in changed:
            section[key] = retired if key == "retired_cards" else wanted[key]
    config.edit_user(put)
    return len(changed)


def set_keywords(body):
    """the words that send an agent prompt to the tooling card (tooling_keywords): the whole list"""
    words = body.get("keywords")
    if not isinstance(words, list) or len(words) > 200 or not all(isinstance(w, str) for w in words):
        raise Invalid("a list of words")
    words = list(dict.fromkeys(" ".join(w.split()) for w in words if w.strip()))
    if any(len(w) > 60 for w in words):
        raise Invalid("words of 60 characters at most")
    _user, settings = current()
    if words == list(settings["tooling_keywords"]):
        return 0
    config.edit_user(lambda user: user.__setitem__("tooling_keywords", words))
    return 1


def folder_of(body, key):
    text = body.get(key)
    if not isinstance(text, str) or not text.strip() or len(text) > 300 or "\n" in text:
        raise Invalid("a folder, or the name of one")
    return text.strip()


def set_folder(body):
    """a folder's card (folder_cards): `op` is add, update (`was`: the folder as it was) or delete"""
    op = body.get("op")
    user, settings = current()
    folders = dict(settings["folder_cards"])
    if op == "delete":
        folder = folder_of(body, "folder")
        if folder not in folders:
            raise Stale("that folder is not in the config any more: refresh")
        del folders[folder]
    elif op in ("add", "update"):
        folder = folder_of(body, "folder")
        card = key_of(body.get("card"), "card")
        if op == "update":
            was = folder_of(body, "was")
            if was not in folders:
                raise Stale("that folder is not in the config any more: refresh")
            folders = {(folder if k == was else k): v for k, v in folders.items()}
        elif folder in folders:
            raise Invalid(f"{folder} has a card already: change it")
        folders[folder] = card
    else:
        raise Invalid("add, update or delete")
    config.edit_user(lambda user: user.__setitem__("folder_cards", folders))
    return 1


def rule_card(value):
    """the card of a rule: a card key (ABC-1, ABC-1: PR review), `-` to drop the time, a group of its
    regex (`DEF-$1`), or none"""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return None
    if "$" in text:
        return text
    task = questions.task_of(text)
    if task is None:
        raise Invalid("card: a card like ABC-1, `-` to drop the time, or empty")
    return task


def clean_rule(rule, old=None):
    """the rule the page sent, checked: its regex compiles, its fields have their limits. The fields of
    `old` the page doesn't know stay"""
    if not isinstance(rule, dict):
        raise Invalid("a rule")
    for key, limit in LIMITS.items():
        if rule.get(key) is not None and (not isinstance(rule[key], str) or len(rule[key]) > limit):
            raise Invalid(f"{key}: {limit} characters at most")
    regex = (rule.get("regex") or "").strip()
    if not regex:
        raise Invalid("regex: what the title holds")
    try:
        re.compile(regex)
    except re.error as e:
        raise Invalid(f"regex: {e}")
    out = {"regex": regex}
    card = rule_card(rule.get("card"))
    if card:
        out["card"] = card
    for key in ("name", "comment"):
        text = " ".join((rule.get(key) or "").split())
        if text:
            out[key] = text
    for key in FLAGS:
        if rule.get(key):
            out[key] = True
    kept = {k: v for k, v in (old or {}).items() if k not in RULE_FIELDS}
    return {**kept, **out}


def at_index(items, body):
    """the rule asked for by `index`, as long as it is still the one with the `was` regex"""
    index = body.get("index")
    if not isinstance(index, int) or not 0 <= index < len(items) or items[index].get("regex") != body.get("was"):
        raise Stale("the rules changed since the page read them: refresh")
    return index


def set_rule(body):
    """a rule of the config's `rules`: `op` is add (at `to`, first by default), update (`index`, `was`, `rule`),
    delete or move (`to`). The first rule that matches wins"""
    op = body.get("op")
    user, _settings = current()
    items = list(user.get("rules", []))
    if op == "add":
        rule = clean_rule(body.get("rule"))
        if any(r.get("regex") == rule["regex"] for r in items):
            raise Invalid("a rule with that regex exists: change it")
        to = body.get("to")
        items.insert(min(max(to, 0), len(items)) if isinstance(to, int) else 0, rule)
    elif op in ("update", "delete", "move"):
        index = at_index(items, body)
        if op == "delete":
            del items[index]
        elif op == "move":
            to = body.get("to")
            if not isinstance(to, int) or not 0 <= to < len(items):
                raise Invalid("a place in the list")
            items.insert(to, items.pop(index))
        else:
            rule = clean_rule(body.get("rule"), items[index])
            if any(r.get("regex") == rule["regex"] for i, r in enumerate(items) if i != index):
                raise Invalid("a rule with that regex exists: change it")
            items[index] = rule
    else:
        raise Invalid("add, update, delete or move")
    config.edit_user(lambda user: user.__setitem__("rules", items))
    return 1


def set_default(body):
    """a default rule of rules.py left out, or back: its `regex`, `disabled` true or false"""
    regex, disabled = body.get("regex"), body.get("disabled")
    if regex not in {r["regex"] for r in rules.DEFAULT_RULES} or not isinstance(disabled, bool):
        raise Stale("that rule is not one of the defaults: refresh")
    _user, settings = current()
    left_out = [r for r in settings["disabled_default_rules"] if r != regex] + [regex] * disabled
    if sorted(left_out) == sorted(settings["disabled_default_rules"]):
        return 0
    config.edit_user(lambda user: user.__setitem__("disabled_default_rules", left_out))
    return 1


TESTED = 15  # the pieces listed by a test


def rule_test(events, regex, index=None):
    """what a rule would catch in a day's events: your windows, tabs and calls whose match string it
    matches, and the rule that has each now (the config's rules but the one at `index`, then the defaults)"""
    try:
        pattern = re.compile((regex or "").strip() or "(?!)")
    except re.error as e:
        raise Invalid(f"regex: {e}")
    if len(regex or "") > LIMITS["regex"]:
        raise Invalid(f"regex: {LIMITS['regex']} characters at most")
    others = [r for i, r in enumerate(config.RULES) if i != index]
    held = {}
    for e in events:
        if not (e.stream.startswith("me ") or e.kind == "call") or e.kind in ("presence", "away") or not e.until:
            continue
        if not pattern.search(e.text):
            continue
        minutes = (e.until - e.when).total_seconds() / 60
        rule, name, card = rules.match(e.text, others, e.kind)
        found = held.setdefault(e.text, {"text": e.text[:200], "minutes": 0, "now": None})
        found["minutes"] += minutes
        if rule is not None and found["now"] is None:
            mine = any(rule is r for r in others)
            found["now"] = {"by": rule.get("name") or rule["regex"], "card": card or "", "yours": mine,
                            "call": bool(rule.get("always_active"))}
    pieces = sorted(held.values(), key=lambda p: -p["minutes"])
    # a piece a rule makes a call now: the rule you write goes first, so it must be one too or the call stops being one
    return {"pieces": len(pieces), "minutes": round(sum(p["minutes"] for p in pieces)),
            "calls": sum(1 for p in pieces if p["now"] and p["now"]["call"]),
            "handled": round(sum(p["minutes"] for p in pieces if p["now"])),
            "samples": [{**p, "minutes": round(p["minutes"], 1)} for p in pieces[:TESTED]]}
