"""The settings of `timelog serve`: the config file changed from the page, and read again"""
import datetime as dt
import json
import os

import pytest

from timelog import config, model, rules, settings
from helpers import at


@pytest.fixture
def conf(days, monkeypatch):
    """a config file of its own, read again; the real one back afterwards"""
    config.apply({})
    yield config.CONFIG
    monkeypatch.undo()
    config.reload()


def written():
    with open(config.CONFIG) as f:
        return json.load(f)


def put(user):
    with open(config.CONFIG, "w") as f:
        json.dump(user, f)
    config.reload()


def test_a_change_is_saved_with_the_rest_of_the_file_and_a_copy_of_it(conf):
    put({"card_prefixes": ["ABC"], "tracker": {"token_command": "pass jira", "admin_card": "ABFR-5"}, "other": 1})
    tracker = config.TRACKER  # held by the modules that read it
    settings.set_cards({"admin_card": "abfr-9"})
    assert written() == {"card_prefixes": ["ABC"], "tracker": {"token_command": "pass jira", "admin_card": "ABFR-9"}, "other": 1}
    assert config.TRACKER is tracker and tracker["admin_card"] == "ABFR-9"  # read again, in place
    copies = [f for f in os.listdir(os.path.dirname(config.CONFIG)) if ".bak-" in f]
    assert len(copies) == 1
    with open(os.path.join(os.path.dirname(config.CONFIG), copies[0])) as f:
        assert json.load(f)["tracker"]["admin_card"] == "ABFR-5"


def test_only_the_last_copies_are_kept(conf, monkeypatch):
    monkeypatch.setattr(config, "BACKUPS_KEPT", 3)
    put({})
    for n in range(6):
        settings.set_keywords({"keywords": [f"word{n}"]})
    assert len([f for f in os.listdir(os.path.dirname(config.CONFIG)) if ".bak-" in f]) == 3


def test_a_config_that_isnt_json_is_left_alone(conf):
    with open(config.CONFIG, "w") as f:
        f.write("{ nope")
    with pytest.raises(settings.Invalid, match="isn't valid JSON"):
        settings.set_cards({"admin_card": "ABC-1"})
    with pytest.raises(SystemExit):
        config.reload()
    with open(config.CONFIG) as f:
        assert f.read() == "{ nope"


def test_the_default_cards_are_set_checked_and_read_again(conf):
    put({"tracker": {"tooling_card": "OLD-1"}})
    assert settings.set_cards({"tooling_card": "bsmbmnt-155", "admin_card": "ABFR-5"}) == 2
    assert config.TOOLING_CARD == "BSMBMNT-155" and config.TRACKER["admin_card"] == "ABFR-5"
    assert settings.set_cards({"tooling_card": "BSMBMNT-155"}) == 0  # nothing to change, nothing written
    assert settings.set_cards({"tooling_card": ""}) == 1  # none
    assert config.TOOLING_CARD is None and written()["tracker"]["tooling_card"] is None
    for body, match in [({"admin_card": "nope"}, "a card like ABC-12"), ({"retired_cards": "ABC-1"}, "a list of cards"),
                        ({"retired_cards": ["x"]}, "a card like ABC-12"), ({"admin_card": 5}, "a card like")]:
        with pytest.raises(settings.Invalid, match=match):
            settings.set_cards(body)


def test_a_retired_card_cannot_be_a_default_one(conf):
    put({"tracker": {"retired_cards": ["OLD-1"]}})
    with pytest.raises(settings.Invalid, match="retired"):
        settings.set_cards({"admin_card": "OLD-1"})
    assert settings.set_cards({"admin_card": "NEW-1", "retired_cards": ["OLD-1", "old-2"]}) == 2
    assert config.RETIRED_CARDS == {"OLD-1", "OLD-2"}
    with pytest.raises(settings.Invalid, match="retired"):
        settings.set_cards({"retired_cards": ["NEW-1"]})


def test_the_tooling_keywords_are_the_whole_list(conf):
    put({"tooling_keywords": ["timelog"]})
    assert settings.set_keywords({"keywords": [" aw-watcher ", "timelog", "timelog", "", "  "]}) == 1
    assert written()["tooling_keywords"] == ["aw-watcher", "timelog"]
    assert config.TOOLING.search("fix the AW-Watcher") and not config.TOOLING.search("odoo")
    assert settings.set_keywords({"keywords": ["aw-watcher", "timelog"]}) == 0
    for body in ({"keywords": "a"}, {"keywords": [1]}, {"keywords": ["x" * 61]}):
        with pytest.raises(settings.Invalid):
            settings.set_keywords(body)


def test_a_folder_gets_a_card_changed_renamed_and_dropped(conf):
    put({})
    settings.set_folder({"op": "add", "folder": "~/project/pop_odoo", "card": "bspop-1"})
    assert written()["folder_cards"] == {"~/project/pop_odoo": "BSPOP-1"}
    assert config.folder_card(os.path.expanduser("~/project/pop_odoo/addons")) == "BSPOP-1"
    with pytest.raises(settings.Invalid, match="has a card already"):
        settings.set_folder({"op": "add", "folder": "~/project/pop_odoo", "card": "BSPOP-2"})
    settings.set_folder({"op": "update", "was": "~/project/pop_odoo", "folder": "pop_odoo", "card": "BSPOP-2"})
    assert written()["folder_cards"] == {"pop_odoo": "BSPOP-2"} and config.folder_card("/x/pop_odoo/y") == "BSPOP-2"
    with pytest.raises(settings.Stale):
        settings.set_folder({"op": "update", "was": "gone", "folder": "x", "card": "ABC-1"})
    settings.set_folder({"op": "delete", "folder": "pop_odoo"})
    assert written()["folder_cards"] == {} and config.folder_card("/x/pop_odoo/y") is None
    for body in ({"op": "add", "folder": "", "card": "ABC-1"}, {"op": "add", "folder": "x", "card": "-"}, {"op": "?"}):
        with pytest.raises(settings.Invalid):
            settings.set_folder(body)


def rule(regex="^Q4 planning", **kw):
    return {"regex": regex, "card": "ABC-1", **kw}


def regexes():
    return [r["regex"] for r in written()["rules"]]


def test_rules_are_added_first_changed_moved_and_deleted(conf):
    put({"rules": [{"regex": "^old", "card": "OLD-1", "future": True}]})
    settings.set_rule({"op": "add", "rule": rule("^new", name=" Q4   plan ", comment="x", side_activity=True)})
    assert written()["rules"][0] == {"regex": "^new", "card": "ABC-1", "name": "Q4 plan", "comment": "x", "side_activity": True}
    assert config.RULES[0]["regex"] == "^new"  # read again
    settings.set_rule({"op": "add", "rule": rule("^last"), "to": 99})
    assert regexes() == ["^new", "^old", "^last"]
    settings.set_rule({"op": "update", "index": 1, "was": "^old", "rule": {"regex": "^older", "card": "def-2"}})
    assert written()["rules"][1] == {"regex": "^older", "card": "DEF-2", "future": True}  # what the page doesn't know stays
    settings.set_rule({"op": "move", "index": 2, "was": "^last", "to": 0})
    assert regexes() == ["^last", "^new", "^older"]
    settings.set_rule({"op": "delete", "index": 1, "was": "^new"})
    assert regexes() == ["^last", "^older"]
    for body in ({"op": "update", "index": 1, "was": "^other"}, {"op": "delete", "index": 9, "was": "x"},
                 {"op": "move", "index": "0", "was": "^last", "to": 1}):
        with pytest.raises(settings.Stale):
            settings.set_rule(body)


@pytest.mark.parametrize("rule_, error", [
    ({"regex": "(", "card": "ABC-1"}, "regex:"), ({"regex": "  "}, "regex: what"), ({"regex": "a" * 501}, "500 characters"),
    ({"regex": "a", "card": "nope"}, "card: a card like"), ({"regex": "a", "name": "x" * 201}, "200 characters"),
    ({"regex": "a", "comment": 5}, "comment: 500"), ("a", "a rule")])
def test_a_rule_that_makes_no_sense_changes_nothing(conf, rule_, error):
    put({"rules": [{"regex": "^old"}]})
    with pytest.raises(settings.Invalid, match=error):
        settings.set_rule({"op": "add", "rule": rule_})
    assert regexes() == ["^old"]


def test_two_rules_cannot_have_the_same_regex(conf):
    put({"rules": [{"regex": "^a"}, {"regex": "^b"}]})
    with pytest.raises(settings.Invalid, match="exists"):
        settings.set_rule({"op": "add", "rule": {"regex": "^a"}})
    with pytest.raises(settings.Invalid, match="exists"):
        settings.set_rule({"op": "update", "index": 1, "was": "^b", "rule": {"regex": "^a"}})
    settings.set_rule({"op": "update", "index": 1, "was": "^b", "rule": {"regex": "^b", "card": "-"}})  # its own
    assert written()["rules"][1] == {"regex": "^b", "card": "-"}


def test_a_rule_can_fill_its_card_from_a_group_or_be_without_one(conf):
    put({})
    settings.set_rule({"op": "add", "rule": {"regex": r"\[([A-Z]+-\d+)\]", "card": "$1"}})
    settings.set_rule({"op": "add", "rule": {"regex": "^Standup", "name": "Standup", "always_active": True}})
    assert written()["rules"] == [{"regex": "^Standup", "name": "Standup", "always_active": True},
                                  {"regex": r"\[([A-Z]+-\d+)\]", "card": "$1"}]


def test_a_default_rule_can_be_left_out_and_put_back(conf):
    put({})
    slack = "Slack - general"
    assert rules.match(slack)[1] == "Slack - general"
    regex = next(r["regex"] for r in rules.DEFAULT_RULES if r.get("name") == "Slack - $1" and r["regex"].startswith("^Slack"))
    assert settings.set_default({"regex": regex, "disabled": True}) == 1
    assert written()["disabled_default_rules"] == [regex] and rules.match(slack)[0] is None
    assert settings.set_default({"regex": regex, "disabled": True}) == 0
    assert [d["disabled"] for d in settings.view()["defaults"]].count(True) == 1
    assert settings.set_default({"regex": regex, "disabled": False}) == 1
    assert rules.match(slack)[1] == "Slack - general" and written()["disabled_default_rules"] == []
    for body in ({"regex": "nope", "disabled": True}, {"regex": regex, "disabled": "yes"}):
        with pytest.raises(settings.Stale):
            settings.set_default(body)


def test_the_view_has_what_the_page_shows_and_no_secret(conf):
    put({"tracker": {"admin_card": "ABFR-5", "email": "me@x.org", "token_command": "pass jira", "retired_cards": ["OLD-1"]},
         "tooling_keywords": ["timelog"], "folder_cards": {"pop": "ABC-1"},
         "rules": [{"regex": "^a", "card": "ABC-1", "admin": True}], "bogus": 1})
    shown = settings.view()
    assert shown["cards"]["admin_card"] == "ABFR-5" and shown["retired_cards"] == ["OLD-1"]
    assert shown["tooling_keywords"] == ["timelog"] and shown["folder_cards"] == [{"folder": "pop", "card": "ABC-1"}]
    assert shown["rules"][0]["admin"] is True and len(shown["defaults"]) == len(rules.DEFAULT_RULES)
    assert shown["problems"] == ["unknown key: bogus"]
    assert "me@x.org" not in json.dumps(shown) and "pass jira" not in json.dumps(shown)


def window(hhmm, minutes, title, kind="focus"):
    return model.Event(at(hhmm), None, False, "me " + kind, kind, "activitywatch window", title,
                       until=at(hhmm) + dt.timedelta(minutes=minutes), keys=(title,), app="")


def test_a_test_tells_what_a_rule_would_catch_and_who_has_it_now(conf):
    put({"rules": [{"regex": "^Q4", "card": "ABC-1", "name": "Q4"}]})
    events = [window("09:00", 20, "Q4 planning.ods"), window("09:30", 10, "Q4 planning.ods"),
              window("10:00", 5, "Q5 budget.ods"), window("10:10", 15, "Slack - general - Camptocamp"),
              model.Event(at("11:00"), None, False, "claude s1", "claude", "x", "Q4 prompt"),  # no duration: not yours
              model.Event(at("11:30"), None, False, "me away", "away", "afk", "Q4", until=at("11:40"))]
    got = settings.rule_test(events, "planning|budget")
    assert (got["pieces"], got["minutes"], got["handled"]) == (2, 35, 30)
    assert [(s["text"], s["minutes"], (s["now"] or {}).get("by")) for s in got["samples"]] == [
        ("Q4 planning.ods", 30, "Q4"), ("Q5 budget.ods", 5, None)]
    # a rule being changed isn't counted among those that have the time now
    assert settings.rule_test(events, "planning", index=0)["handled"] == 0
    assert settings.rule_test(events, "Slack")["samples"][0]["now"] == {"by": "Slack - $1", "card": "", "yours": False, "call": False}
    assert settings.rule_test(events, "Slack")["calls"] == 0
    meet = [window("09:00", 30, "Meet - Weekly Mont-blanc|https://meet.google.com/abc-defg-hij", kind="call")]
    got = settings.rule_test(meet, "(?i)weekly mont")  # a call now: the rule written must be one too
    assert got["calls"] == 1 and got["samples"][0]["now"]["call"] is True
    assert settings.rule_test(events, "")["pieces"] == 0
    with pytest.raises(settings.Invalid, match="regex:"):
        settings.rule_test(events, "(")
