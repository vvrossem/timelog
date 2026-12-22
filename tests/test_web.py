"""`timelog serve`: the day as the page gets it, its answers, and the server around it"""
import datetime as dt
import http.client
import json
import os
import re
import threading

import pytest

from timelog import config, jira, jira_rest, model, sources, store, style, sync, views, web
from helpers import DATE, FakeJira, at, ev, jira_worklog, mine, prompt, written_rules


def window(hhmm, minutes, title):
    return model.Event(at(hhmm), None, False, "me focus", "focus", "activitywatch window", title,
                       until=at(hhmm) + dt.timedelta(minutes=minutes), keys=(title,), app="libreoffice")


def day_events():
    """an agent on ABC-1, a spreadsheet twice without a card, DEF-2, away, and two stretches with
    nothing active"""
    return sorted([ev("09:00", "ABC-1", minutes=30), window("10:00", 20, "Q4 planning.ods"),
                   mine("10:30", "DEF-2", minutes=20), window("11:30", 15, "Q4 planning.ods"),
                   model.Event(at("10:50"), None, False, "me away", "away", "afk", "", until=at("11:10"))],
                  key=lambda e: e.when)


@pytest.fixture
def built(days, monkeypatch):
    """the server builds the day from day_events, with nothing kept from another test"""
    monkeypatch.setattr(sources, "day_events", lambda date, cards: day_events())
    monkeypatch.setattr(web.Handler, "built", {})
    monkeypatch.setattr(config, "CACHE_DIR", str(days))
    monkeypatch.setattr(views, "ASKED", set())


def test_an_agent_lane_is_named_after_its_agent_and_its_sessions_title(built, monkeypatch):
    titled = [e._replace(title="Invoice export") if e.stream == "claude s1" else e for e in day_events()]
    monkeypatch.setattr(sources, "day_events", lambda date, cards: titled + [ev("12:00", "ABC-1", stream="copilot s2")])
    assert views.day_view(DATE, views.build(DATE))["agents"] == {
        "agent s1": {"agent": "Claude", "logo": "claude", "title": "Invoice export"},
        "agent s2": {"agent": "Copilot", "logo": "copilot", "title": ""}}


def test_the_day_has_a_lane_per_agent_session_and_flags_what_to_answer(built, days):
    view = views.day_view(DATE, views.build(DATE))
    assert view["lanes"] == ["you", "agent s1"]
    assert view["agents"] == {"agent s1": {"agent": "Claude", "logo": "claude", "title": ""}}
    assert [(e["n"], e["task"], e["lane"], e["kind"]) for e in view["entries"]] == [
        (1, "ABC-1", "agent s1", "agent"), (2, "?", "you", "todo"), (3, "DEF-2", "you", "work"), (4, "?", "you", "todo")]
    assert [e["source"] for e in view["entries"]] == ["auto"] * 4
    assert view["away"] == [{"start": at("10:50").isoformat(), "end": at("11:10").isoformat()}]
    assert [g["question"] for g in view["gaps"]] == [0, 2]  # the stretches with nothing active, to answer
    # the worklogs total is the list's: the `?` entries have none
    assert [(w["card"], w["minutes"]) for w in view["worklogs"]] == [("ABC-1", 30), ("DEF-2", 20)]
    assert [(t["what"], t["time"]) for t in view["totals"]] == [("worklogs", "0h50"), ("logged", "1h25")]
    assert not os.path.exists(days)  # reading saves nothing


def test_the_questions_are_the_reviews(built):
    asked = views.day_view(DATE, views.build(DATE))["questions"]
    assert [(q["kind"], q["span"], q["entries"]) for q in asked] == [
        ("nothing active", "09:30-10:00 · 0h30", []), ("your windows", "10:00-10:20 · 0h20", [2]),
        ("nothing active", "10:50-11:30 · 0h40", []), ("your windows", "11:30-11:45 · 0h15", [4])]
    spreadsheet = asked[1]
    assert [(o["task"], o["why"]) for o in spreadsheet["options"]] == [("ABC-1", "just before"), ("DEF-2", "just after")]
    assert spreadsheet["scopes"] == ['the libreoffice window "Q4 planning.ods"']
    assert {"label": "what was open", "lines": [" 20m  libreoffice  Q4 planning.ods"]} in spreadsheet["sections"]


def test_the_day_is_listed_per_card_in_the_reviews_rows(built):
    view = views.day_view(DATE, views.build(DATE))
    assert [(r["task"], r["lane"], r["kind"], r["entries"], r["question"]) for r in view["rows"]] == [
        ("ABC-1", "agent s1", "agent", [1], None), ("?", "you", "todo", [2], 1),
        ("DEF-2", "you", "work", [3], None), ("?", "you", "todo", [4], 3)]
    rows = {r["id"]: r for r in view["rows"]}
    assert [(g["task"], g["minutes"], g["jira"], [rows[i]["entries"] for i in g["rows"]]) for g in view["groups"]] == [
        ("ABC-1", 30, 30, [[1]]), ("DEF-2", 20, 20, [[3]])]


def test_your_entries_of_a_card_close_together_are_one_row(days, monkeypatch):
    events = [mine("10:00", "DEF-2", minutes=10), mine("10:10", "XYZ-9", minutes=15), mine("10:25", "DEF-2", minutes=10)]
    monkeypatch.setattr(sources, "day_events", lambda date, cards: events)
    monkeypatch.setattr(web.Handler, "built", {})
    view = views.day_view(DATE, views.build(DATE))
    assert [(r["task"], r["entries"], r["minutes"]) for r in view["rows"]] == [("DEF-2", [1, 3], 20), ("XYZ-9", [2], 15)]
    assert [(g["task"], g["minutes"]) for g in view["groups"]] == [("DEF-2", 20), ("XYZ-9", 15)]


def test_a_call_is_a_row_of_its_own_not_joined_to_your_other_entries(days, monkeypatch):
    def call(hhmm, minutes, title):
        return ev(hhmm, "DEF-2", "call", kind="call")._replace(until=at(hhmm) + dt.timedelta(minutes=minutes), keys=(title,))
    # your windows 26 min apart join around the Daily; the Weekly, 17 min after it, is another call
    events = [mine("10:00", "DEF-2", minutes=5), call("10:08", 20, "Meet - Daily"), mine("10:31", "DEF-2", minutes=10),
              call("10:45", 10, "Meet - Weekly")]
    monkeypatch.setattr(sources, "day_events", lambda date, cards: events)
    monkeypatch.setattr(web.Handler, "built", {})
    view = views.day_view(DATE, views.build(DATE))
    assert [(r["name"], r["start"][11:16], r["end"][11:16], r["minutes"]) for r in view["rows"]] == [
        ("", "10:00", "10:41", 15), ("Meet - Daily", "10:08", "10:28", 20), ("Meet - Weekly", "10:45", "10:55", 10)]


def test_a_call_your_windows_run_up_to_keeps_its_own_time(days, monkeypatch):
    # joining a Meet: windows up to the minute it starts, and from the minute it ends
    call = ev("10:08", "DEF-2", "call", kind="call")._replace(until=at("10:28"), keys=("Meet - Daily",))
    events = [mine("10:00", "DEF-2", minutes=8), call, mine("10:28", "DEF-2", minutes=10)]
    monkeypatch.setattr(sources, "day_events", lambda date, cards: events)
    monkeypatch.setattr(web.Handler, "built", {})
    view = views.day_view(DATE, views.build(DATE))
    assert [(r["name"], r["start"][11:16], r["end"][11:16], r["minutes"], r["kind"]) for r in view["rows"]] == [
        ("", "10:00", "10:38", 18, "work"), ("Meet - Daily", "10:08", "10:28", 20, "call")]
    assert [(w["card"], w["minutes"]) for w in view["worklogs"]] == [("DEF-2", 40)]  # the card's time stays whole


def meet(hhmm, minutes, title, card="DEF-2", seconds=0):
    """a call of `minutes` (and `seconds`) on `card`, under its title"""
    return ev(hhmm, card, "call", kind="call")._replace(until=at(hhmm) + dt.timedelta(minutes=minutes, seconds=seconds),
                                                       keys=(title,), text=f"{title}|https://meet.google.com/abc")


def test_calls_back_to_back_are_a_row_each(days, monkeypatch):
    monkeypatch.setattr(sources, "day_events", lambda date, cards: [meet("10:00", 30, "Meet - Daily"),
                                                                    meet("10:30", 15, "Meet - Weekly")])
    monkeypatch.setattr(web.Handler, "built", {})
    view = views.day_view(DATE, views.build(DATE))
    assert [(r["name"], r["start"][11:16], r["end"][11:16], r["minutes"]) for r in view["rows"]] == [
        ("Meet - Daily", "10:00", "10:30", 30), ("Meet - Weekly", "10:30", "10:45", 15)]


def test_the_minute_between_your_window_and_a_call_counts(days, monkeypatch):
    # as it does between two windows: the window ends 35 s before the call
    window_ = mine("10:00", "DEF-2", minutes=7)._replace(until=at("10:07") + dt.timedelta(seconds=25))
    monkeypatch.setattr(sources, "day_events", lambda date, cards: [window_, meet("10:08", 20, "Meet - Daily"),
                                                                    mine("10:28", "DEF-2", minutes=10)])
    monkeypatch.setattr(web.Handler, "built", {})
    view = views.day_view(DATE, views.build(DATE))
    assert [(e["start"][11:16], e["end"][11:16]) for e in view["entries"]] == [
        ("10:00", "10:08"), ("10:08", "10:28"), ("10:28", "10:38")]
    assert [(w["card"], w["minutes"]) for w in view["worklogs"]] == [("DEF-2", 40)]


def test_a_call_merged_with_a_window_is_one_stretch(days, monkeypatch):
    notes = model.Event(at("10:30"), None, False, "me focus", "focus", "activitywatch window", "Notes.txt",
                        until=at("10:40"), keys=("Notes.txt",), app="gedit")
    monkeypatch.setattr(sources, "day_events", lambda date, cards: [meet("10:00", 20, "Meet - Sync", card=None), notes])
    monkeypatch.setattr(web.Handler, "built", {})
    monkeypatch.setattr(config, "CACHE_DIR", str(days))
    monkeypatch.setattr(views, "ASKED", set())
    asked = [q for q in views.day_view(DATE, views.build(DATE))["questions"] if not q["gap"]]
    assert web.merge_stretches(DATE, views.build(DATE), {"questions": [{"question": q["id"], "start": q["start"]}
                                                                       for q in asked]}) == 2
    web.Handler.built.clear()
    assert [(q["start"][11:16], q["end"][11:16]) for q in views.day_view(DATE, views.build(DATE))["questions"]
            if not q["gap"]] == [("10:00", "10:40")]


def test_a_row_you_added_says_so(built):
    answer("09:30", "ABC-1")  # the stretch with nothing active becomes an entry you added
    view = views.day_view(DATE, views.build(DATE))
    rows = view["rows"]
    assert [(r["start"][11:16], r["task"], r["name"]) for r in rows if r["lane"] == "you"][:1] == [
        ("09:30", "ABC-1", "added by you")]
    added = next(e for e in view["entries"] if e["start"][11:16] == "09:30")
    assert added["source"] == "manual"


def test_a_row_shows_what_it_holds_and_the_rules_it_can_become(built):
    b = views.build(DATE)
    row = views.row_view(b["day"], b["events"], [2])
    assert row == {"sections": [{"label": "what was open", "lines": [" 20m  libreoffice  Q4 planning.ods"]}],
                   "scopes": ['the libreoffice window "Q4 planning.ods"']}


def logged_on(date, task, summary):
    """a day saved with an hour on `task`, and the summary Jira gave it then"""
    start = model.at(date, "09:00")
    store.save_day(date, {"entries": [model.Entry(task, start, start + dt.timedelta(hours=1), "auto", ("me focus",))],
                          "comments": {}}, quiet=True)
    jira.save(date, {"known": {task.split(":")[0]: {"summary": summary, "status": "Open"}}, "candidates": {}})


def test_the_cards_offered_say_what_they_are_and_why(built, monkeypatch):
    monkeypatch.setitem(config.TRACKER, "admin_card", "ADM-1")
    monkeypatch.setattr(config, "RETIRED_CARDS", {"OLD-1"})
    logged_on("2026-10-19", "XYZ-9: Mon 19.10", "Invoice export")
    logged_on("2026-10-18", "XYZ-9", "Invoice export")
    logged_on("2026-10-16", "ADM-1", "Admin")
    logged_on("2026-10-15", "OLD-1", "Retired")
    logged_on("2026-10-05", "FAR-1", "Too long ago")
    jira.save(DATE, {"known": {"ABC-1": {"summary": "Discount on invoice lines"}}, "candidates": {"GHI-3": "Refund rounding"}})
    offered = views.day_view(DATE, views.build(DATE))["cards"]
    assert [(c["task"], c["summary"], c["why"]) for c in offered] == [
        ("ABC-1", "Discount on invoice lines", "this day"), ("DEF-2", "", "this day"),
        ("GHI-3", "Refund rounding", "to review"), ("ADM-1", "Admin", "admin"), ("XYZ-9", "Invoice export", "Mon 19.10")]


def test_reading_the_day_asks_jira_about_its_cards_once(built, monkeypatch):
    fake = FakeJira({"ABC-1": {"summary": "Discount on invoice lines", "status": {"name": "Open"}}}, [])
    monkeypatch.setattr(jira_rest, "available", lambda: True)
    monkeypatch.setattr(jira_rest, "Client", lambda: fake)
    view = views.day_view(DATE, views.build(DATE))
    assert [g["summary"] for g in view["groups"]] == ["Discount on invoice lines", ""]  # DEF-2: Jira doesn't know it
    assert view["groups"][0]["comment"] == ""  # not suggested: Jira shows the worklog on the card
    assert view["jira"] is None
    asked = len(fake.calls)
    views.build(DATE)
    assert len(fake.calls) == asked  # not again for a card Jira doesn't know


def test_jira_down_is_said_and_the_day_still_shown(built, monkeypatch):
    def down():
        raise SystemExit("# Jira can't be reached (timed out) for POST /search/jql")
    monkeypatch.setattr(jira_rest, "available", lambda: True)
    monkeypatch.setattr(jira_rest, "Client", down)
    view = views.day_view(DATE, views.build(DATE))
    assert view["jira"] == "Jira can't be reached (timed out) for POST /search/jql" and len(view["groups"]) == 2


@pytest.mark.parametrize("text, jql", [
    ("abc-12", "key = ABC-12"),
    ('invoice "exp', 'summary ~ "invoice*" AND summary ~ "exp*" ORDER BY updated DESC'),
])
def test_a_search_asks_jira_for_the_key_or_the_words(text, jql):
    fake = FakeJira({}, [])
    assert jira_rest.find(fake, text) == {"GHI-1": "to review"}
    assert fake.calls[0][2] == {"jql": jql, "fields": ["summary"], "maxResults": 20}
    assert jira_rest.find(fake, '"*') == {} and len(fake.calls) == 1


def test_a_comment_is_saved_and_empty_brings_the_suggestion_back(built, monkeypatch):
    monkeypatch.setattr(web.daily, "default_comment", lambda task, *rest: f"worked on {task}")
    group = views.day_view(DATE, views.build(DATE))["groups"][0]
    assert (group["task"], group["comment"], group["default"]) == ("ABC-1", "worked on ABC-1", True)
    web.comment(DATE, views.build(DATE), {"task": "ABC-1", "comment": "  Discount\non invoice lines "})
    group = views.day_view(DATE, views.build(DATE))["groups"][0]
    assert (group["comment"], group["default"]) == ("Discount on invoice lines", False)
    assert store.load_day(DATE)["comments"] == {"ABC-1": "Discount on invoice lines"}
    web.comment(DATE, views.build(DATE), {"task": "ABC-1", "comment": ""})
    group = views.day_view(DATE, views.build(DATE))["groups"][0]
    assert (group["comment"], group["default"]) == ("worked on ABC-1", True)
    with pytest.raises(web.Stale):
        web.comment(DATE, views.build(DATE), {"task": "XYZ-9", "comment": "elsewhere"})
    with pytest.raises(web.Invalid):
        web.comment(DATE, views.build(DATE), {"task": "ABC-1", "comment": None})


def test_a_card_shows_its_prs_and_prompts_to_write_the_comment_from(built, monkeypatch):
    monkeypatch.setattr(web.model, "pr_info", lambda repo, number: {"title": "Discount rounding"})
    events = day_events() + [prompt("09:01", "ABC-1", text="<ide_selection>x</ide_selection>\nfix the discount rounding"),
                             prompt("09:10", "ABC-1", text="open https://github.com/acme/shop/pull/12 for ABC-1")]
    b = views.build(DATE)
    assert views.card_view(b["day"], events, "ABC-1") == {
        "prs": [{"ref": "acme/shop#12", "title": "Discount rounding"}],
        "prompts": ["fix the discount rounding", "open https://github.com/acme/shop/pull/12 for ABC-1"]}


def test_an_entry_shows_what_it_is_made_of(built):
    b = views.build(DATE)
    entry = views.entry_view(b["day"], b["events"], 3)
    assert (entry["task"], entry["minutes"]) == ("DEF-2", 20)
    assert entry["pieces"] == [{"stream": "me focus", "label": "", "seconds": 1200}] and entry["glances"] == []


def answer(hhmm, task, scope=None):
    """answers the question starting at hhmm, as the page does: on the day it just read"""
    b = views.build(DATE)
    q = next(q for q in views.day_view(DATE, b)["questions"] if q["start"] == at(hhmm).isoformat())
    return web.answer(DATE, b, {"question": q["id"], "start": q["start"], "task": task, "scope": scope})


def test_a_card_goes_to_the_window_everywhere_that_day_and_is_saved(built):
    assert answer("10:00", "def-2") == 2  # the same spreadsheet at 11:30 takes it too
    view = views.day_view(DATE, views.build(DATE))
    assert [(e["task"], e["start"][11:16]) for e in view["entries"] if e["lane"] == "you"] == [
        ("DEF-2", "10:00"), ("DEF-2", "10:30"), ("DEF-2", "11:30")]
    assert [q["kind"] for q in view["questions"]] == ["nothing active", "nothing active"]
    assert written_rules() == []  # for that day only


def test_a_break_and_a_rule(built):
    answer("09:30", "-")  # a break
    answer("10:00", "TOOL-1", scope=0)
    saved = store.load_day(DATE)
    assert saved["breaks"] == [[at("09:30").isoformat(), at("10:00").isoformat()]]
    assert [q["span"] for q in views.day_view(DATE, views.build(DATE))["questions"]] == ["10:50-11:30 · 0h40"]
    assert [(r["regex"], r["card"]) for r in written_rules()] == [(r"^Q4\ planning\.ods$", "TOOL-1")]


def test_a_dropped_window_leaves_the_day_everywhere_that_day(built):
    assert answer("11:30", "-") == 2
    view = views.day_view(DATE, views.build(DATE))
    assert [e["task"] for e in view["entries"]] == ["ABC-1", "DEF-2"]


def test_an_answer_to_a_day_the_page_read_before_it_changed_is_refused(built):
    b = views.build(DATE)
    with pytest.raises(web.Stale):
        web.answer(DATE, b, {"question": 1, "start": at("08:00").isoformat(), "task": "ABC-1"})
    with pytest.raises(web.Invalid, match="a card like ABC-1"):
        web.answer(DATE, b, {"question": 1, "start": at("10:00").isoformat(), "task": "planning"})
    with pytest.raises(web.Invalid, match="no such scope"):
        web.answer(DATE, b, {"question": 0, "start": at("09:30").isoformat(), "task": "-", "scope": 0})


def answer_many(hhmms, task, **extra):
    """answers the questions starting at these times with one card, as the page does"""
    b = views.build(DATE)
    wanted = [{"question": q["id"], "start": q["start"]} for q in views.day_view(DATE, b)["questions"]
              if q["start"][11:16] in hhmms]
    return web.answer_many(DATE, b, {"questions": wanted, "task": task, **extra})


def test_several_questions_get_one_card_at_once(built):
    assert answer_many(("09:30", "10:50"), "xyz-9") == 2  # the two stretches with nothing active
    view = views.day_view(DATE, views.build(DATE))
    assert [(e["task"], e["start"][11:16]) for e in view["entries"] if e["lane"] == "you"] == [
        ("XYZ-9", "09:30"), ("?", "10:00"), ("DEF-2", "10:30"), ("XYZ-9", "10:50"), ("?", "11:30")]
    assert [q["kind"] for q in view["questions"]] == ["your windows", "your windows"]
    assert written_rules() == []  # no rule comes of it
    assert answer_many(("10:00", "11:30"), "-") == 2  # dropped together
    assert views.day_view(DATE, views.build(DATE))["questions"] == []


def test_several_questions_can_take_the_comment_of_their_card(built):
    assert answer_many(("10:00", "11:30"), "DEF-2", comment="  Planning\nsessions ") == 2
    assert store.load_day(DATE)["comments"] == {"DEF-2": "Planning sessions"}
    answer_many(("09:30",), "XYZ-9", comment="")  # empty: the card's comment isn't touched
    assert store.load_day(DATE)["comments"] == {"DEF-2": "Planning sessions"}


def test_a_question_answered_alone_can_take_a_comment_too(built):
    b = views.build(DATE)
    q = next(q for q in views.day_view(DATE, b)["questions"] if q["start"] == at("10:00").isoformat())
    web.answer(DATE, b, {"question": q["id"], "start": q["start"], "task": "DEF-2", "comment": "Planning"})
    assert store.load_day(DATE)["comments"] == {"DEF-2": "Planning"}
    answer("10:50", "-", scope=None)  # dropped: there is no card to comment


def test_several_answers_are_refused_when_the_day_changed_or_a_comment_is_too_long(built):
    b = views.build(DATE)
    good = {"question": 1, "start": at("10:00").isoformat()}
    with pytest.raises(web.Stale):
        web.answer_many(DATE, b, {"questions": [good, {"question": 3, "start": at("08:00").isoformat()}], "task": "ABC-1"})
    with pytest.raises(web.Invalid, match="no question"):
        web.answer_many(DATE, b, {"questions": [], "task": "ABC-1"})
    with pytest.raises(web.Invalid, match="a card like ABC-1"):
        web.answer_many(DATE, b, {"questions": [good], "task": "planning"})
    with pytest.raises(web.Invalid, match="2000 characters"):
        web.answer_many(DATE, b, {"questions": [good], "task": "ABC-1", "comment": "x" * 2001})
    assert not os.path.exists(config.DAY_DIR) or store.load_day(DATE) is None  # nothing was saved


def add(task, start, end, **extra):
    """adds time by hand as the page does, on the day it just read"""
    return web.add_time(DATE, views.build(DATE), {"task": task, "start": start, "end": end, **extra})


def test_time_added_by_hand_goes_to_the_card_and_takes_a_comment(built):
    assert add("xyz-9", "09:30", "10:00", comment="  Talk with\nthe customer ") == 0
    view = views.day_view(DATE, views.build(DATE))
    assert ("XYZ-9", "09:30", "10:00") in [(e["task"], e["start"][11:16], e["end"][11:16]) for e in view["entries"]]
    assert store.load_day(DATE)["comments"]["XYZ-9"] == "Talk with the customer"
    assert [q["span"] for q in view["questions"]][0] == "10:00-10:20 · 0h20"  # the stretch it covered is no more to answer


def test_time_added_can_replace_the_lines_of_yours_it_stands_for(built):
    assert add("DEF-2", "10:00", "10:25", replace=True) == 1  # the spreadsheet of 10:00-10:20
    view = views.day_view(DATE, views.build(DATE))
    assert [(e["task"], e["start"][11:16]) for e in view["entries"] if e["lane"] == "you"] == [
        ("DEF-2", "10:00"), ("DEF-2", "10:30"), ("?", "11:30")]  # 11:30's is out of it: it stays to answer
    assert [q["kind"] for q in view["questions"]] == ["nothing active", "nothing active", "your windows"]


def test_time_added_is_refused_when_it_is_not_a_card_or_a_time(built):
    for extra, match in [({"task": "planning"}, "a card like ABC-1"), ({"task": "-"}, "a card like ABC-1"),
                         ({"start": "9h"}, "start as HH:MM"), ({"end": "25:00"}, "end as HH:MM"),
                         ({"start": "10:00", "end": "10:00"}, "an end after the start"),
                         ({"end": "08:00"}, "an end after the start"),
                         ({"comment": "x" * 2001}, "2000 characters")]:
        with pytest.raises(web.Invalid, match=match):
            web.add_time(DATE, views.build(DATE), {"task": "ABC-1", "start": "09:00", "end": "09:30", **extra})
    assert not os.path.exists(config.DAY_DIR) or store.load_day(DATE) is None  # nothing was saved


def entries_now():
    return [(e["n"], e["task"], e["start"][11:16]) for e in views.day_view(DATE, views.build(DATE))["entries"]]


def edit(task, *numbers, scope=None):
    """sets entries as the page does: on the day it just read"""
    b = views.build(DATE)
    wanted = [{"n": n, "start": b["day"]["entries"][n - 1].start.isoformat()} for n in numbers]
    return web.set_entries(DATE, b, {"entries": wanted, "task": task, "scope": scope})


def test_an_entry_with_a_card_takes_another_one_or_is_dropped(built):
    assert views.entry_view(views.build(DATE)["day"], day_events(), 2)["scopes"] == ['the libreoffice window "Q4 planning.ods"']
    edit("XYZ-9", 3)  # DEF-2 at 10:30
    assert (3, "XYZ-9", "10:30") in entries_now()
    edit("-", 1)  # the agent's ABC-1
    assert [task for _n, task, _start in entries_now()] == ["?", "XYZ-9", "?"]
    with pytest.raises(web.Stale):
        web.set_entries(DATE, views.build(DATE), {"entries": [{"n": 1, "start": at("08:00").isoformat()}], "task": "A-1"})


def test_a_card_given_to_an_entry_can_become_a_rule(built):
    edit("TOOL-1", 2, scope=0)
    assert [(r["regex"], r["card"]) for r in written_rules()] == [(r"^Q4\ planning\.ods$", "TOOL-1")]
    assert [task for _n, task, _start in entries_now()] == ["ABC-1", "TOOL-1", "DEF-2", "?"]  # the rule applies
    # when ActivityWatch is read, which day_events stands for here


def test_what_was_answered_is_listed_and_can_be_taken_back(built):
    answer("09:30", "-")
    answer("10:50", "XYZ-9")
    edit("-", 1)
    b = views.build(DATE)
    answers = views.day_view(DATE, b)["answers"]
    assert [(a["kind"], a["start"][11:16], a.get("task")) for a in answers] == [
        ("dropped", "09:00", "ABC-1"), ("break", "09:30", None), ("added", "10:50", "XYZ-9")]
    for a in answers[:2]:
        web.undo(DATE, views.build(DATE), a)
    view = views.day_view(DATE, views.build(DATE))
    assert [a["kind"] for a in view["answers"]] == ["added"]
    assert view["entries"][0]["task"] == "ABC-1"  # back as it was
    assert [q["span"] for q in view["questions"]][:1] == ["09:30-10:00 · 0h30"]  # asked again


def test_a_handed_over_day_keeps_what_was_sent(built):
    answer("09:30", "-")
    day = store.load_day(DATE)
    day["pushed"] = [{"id": "1", "card": "ABC-1", "started": at("09:00").isoformat(), "minutes": 30, "comment": ""}]
    store.save_day(DATE, day, quiet=True)
    b = views.build(DATE)
    with pytest.raises(web.Invalid, match="handed over"):
        web.undo(DATE, b, views.day_view(DATE, b)["answers"][0])


def test_a_day_sent_to_jira_shows_what_changed_since(built):
    view = views.day_view(DATE, views.build(DATE))
    assert [w["sent"] for w in view["worklogs"]] == [None, None] and view["unsent"] == 0  # never sent
    day = store.load_day(DATE) or views.build(DATE)["day"]
    day["pushed"] = [{"id": str(i), "card": w["card"], "started": w["start"], "minutes": w["minutes"], "comment": w["comment"]}
                     for i, w in enumerate(view["worklogs"])]
    store.save_day(DATE, day, quiet=True)
    view = views.day_view(DATE, views.build(DATE))
    assert [w["sent"] for w in view["worklogs"]] == ["keep", "keep"] and view["unsent"] == 0
    web.comment(DATE, views.build(DATE), {"task": "DEF-2", "comment": "written after the push"})
    view = views.day_view(DATE, views.build(DATE))
    assert [(w["card"], w["sent"]) for w in view["worklogs"]] == [("ABC-1", "keep"), ("DEF-2", "update")]
    assert view["unsent"] == 1 and view["pushed"]


@pytest.fixture
def server(built):
    httpd = web.server(0)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def call(port, path, method="GET", host=None, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": host or f"127.0.0.1:{port}"}
    if method == "POST":
        sent |= {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=sent | (headers or {}))
    res = conn.getresponse()
    data = res.read()
    conn.close()
    return res.status, res.getheader("Content-Type"), data


def test_the_server_gives_the_page_and_the_day_and_takes_answers(server):
    status, kind, body = call(server, "/")
    assert status == 200 and kind.startswith("text/html") and b"<title>timelog</title>" in body
    scripts = re.findall(r'src="(/assets/[a-z]+\.js)"', body.decode())
    assert b'href="/assets/style.css"' in body and scripts == [f"/assets/{name}.js" for name in web.SCRIPTS]
    assert b'<table aria-labelledby="worklogs-heading">' in body
    assert b'aria-controls="detail"' in body
    for path, content_type, marker in [
        ("/assets/style.css", "text/css", b":root"),
        *((path, "text/javascript", b'"use strict";') for path in scripts),
    ]:
        status, kind, body = call(server, path)
        assert status == 200 and kind.startswith(content_type) and marker in body
    status, kind, body = call(server, f"/api/day?date={DATE}")
    assert status == 200 and kind.startswith("application/json")
    question = json.loads(body)["questions"][1]
    status, _kind, body = call(server, f"/api/entry?date={DATE}&n=3")
    assert status == 200 and json.loads(body)["task"] == "DEF-2"
    status, _kind, body = call(server, f"/api/row?date={DATE}&n=2,4")
    assert status == 200 and json.loads(body)["scopes"] == ['the libreoffice window "Q4 planning.ods"']
    status, _kind, body = call(server, "/api/answer", "POST", body={
        "date": DATE, "question": 1, "start": question["start"], "task": "ABC-1", "scope": None})
    assert (status, json.loads(body)) == (200, {"changed": 2})
    assert [e.task for e in store.load_day(DATE)["entries"]].count("ABC-1") == 3


@pytest.mark.parametrize("path, method, host, headers, status", [
    ("/api/day?date=2026-02-30", "GET", None, None, 400),
    ("/api/day?date=2999-01-01", "GET", None, None, 400),
    (f"/api/entry?date={DATE}&n=9", "GET", None, None, 400),
    (f"/api/row?date={DATE}&n=1,9", "GET", None, None, 400),
    (f"/api/row?date={DATE}&n=", "GET", None, None, 400),
    (f"/api/card?date={DATE}&task=XYZ-9", "GET", None, None, 400),
    ("/api/search?q=a", "GET", None, None, 400),
    ("/api/search?q=invoice", "GET", None, None, 503),  # Jira isn't set up
    ("/nope", "GET", None, None, 404),
    ("/assets/missing.js", "GET", None, None, 404),
    ("/api/day", "GET", "evil.example:5610", None, 403),
    ("/api/answer", "POST", None, {"Origin": "https://evil.example"}, 403),
    ("/api/answer", "POST", None, {"Origin": ""}, 403),
    ("/api/answer", "POST", None, {"Content-Type": "text/plain"}, 415),
    ("/api/answer", "POST", None, None, 409),  # the page never read that day
    ("/api/day", "DELETE", None, None, 405),
])
def test_the_server_refuses_what_it_shouldnt_answer(server, path, method, host, headers, status):
    body = {"date": DATE, "question": 0, "start": "", "task": "ABC-1"} if method == "POST" else None
    assert call(server, path, method, host, body, headers)[0] == status
    assert not os.path.exists(store.day_path(DATE))


def test_the_page_can_ask_what_a_slow_read_is_doing(built, monkeypatch):
    reading, done = threading.Event(), threading.Event()
    real = views.build

    def slow(date):
        with style.working("asking GitHub"):
            reading.set()
            done.wait(5)
        return real(date)
    monkeypatch.setattr(views, "build", slow)
    httpd = web.server(0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    try:
        assert json.loads(call(port, "/api/progress")[2])["busy"] is False
        answer = threading.Thread(target=call, args=(port, f"/api/day?date={DATE}"))
        answer.start()
        assert reading.wait(5)
        pending = threading.Event()

        def find_pending():  # as /api/pending does, outside the lock
            with style.working("reading ActivityWatch"):
                pending.set()
                done.wait(5)
        threading.Thread(target=find_pending, daemon=True).start()
        assert pending.wait(5)
        progress = json.loads(call(port, "/api/progress")[2])
        done.set()
        answer.join(5)
    finally:
        done.set()
        httpd.shutdown()
        httpd.server_close()
    assert (progress["busy"], progress["doing"]) == (True, "asking GitHub")


def test_activitywatch_down_is_said_on_the_page(days, monkeypatch):
    def down(date):
        raise SystemExit("# ActivityWatch doesn't answer at http://localhost:5600: start it first")
    monkeypatch.setattr(views, "build", down)
    monkeypatch.setattr(web.Handler, "built", {})
    httpd = web.server(0)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    try:
        status, _kind, body = call(httpd.server_address[1], f"/api/day?date={DATE}")
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert status == 503 and json.loads(body)["error"].startswith("ActivityWatch doesn't answer")


def test_the_server_searches_jira(server, monkeypatch):
    monkeypatch.setattr(jira_rest, "available", lambda: True)
    monkeypatch.setattr(jira_rest, "Client", lambda: FakeJira({}, []))
    status, _kind, body = call(server, "/api/search?q=refund")
    assert (status, json.loads(body)) == (200, {"cards": [{"task": "GHI-1", "summary": "to review", "why": "Jira"}]})


@pytest.fixture
def attributed(days, monkeypatch):
    """a day with every entry on a card, ABC-1 and DEF-2, both known to a fake Jira holding a
    worklog made by hand in Tempo"""
    monkeypatch.setattr(sources, "day_events", lambda date, cards: [ev("09:00", "ABC-1", minutes=30),
                                                                    mine("10:30", "DEF-2", minutes=20)])
    monkeypatch.setattr(web.Handler, "built", {})
    monkeypatch.setattr(config, "CACHE_DIR", str(days))
    monkeypatch.setattr(views, "ASKED", set())
    fake = FakeJira({"ABC-1": {"summary": "Discount"}, "DEF-2": {"summary": "Refund"}},
                    [jira_worklog("77", "ABC-1", "14:00", 15)])
    monkeypatch.setattr(jira_rest, "available", lambda: True)
    monkeypatch.setattr(jira_rest, "Client", lambda: fake)
    return fake


def test_the_plan_is_the_pushs_and_sending_it_records_what_jira_took(attributed):
    plan = views.plan_view(DATE, views.build(DATE))["plan"]
    assert [(p["action"], p["card"], p["start"][11:16], p["minutes"]) for p in plan] == [
        ("add", "ABC-1", "09:00", 30), ("add", "DEF-2", "10:30", 20), ("foreign", "ABC-1", "14:00", 15)]
    assert web.push_day(DATE, views.build(DATE), {"plan": plan}) == 2
    assert [c[:2] for c in attributed.calls if c[0] == "POST" and "worklog" in c[1]] == [
        ("POST", "/issue/ABC-1/worklog"), ("POST", "/issue/DEF-2/worklog")]
    assert [(p["card"], p["minutes"]) for p in store.load_day(DATE)["pushed"]] == [("ABC-1", 30), ("DEF-2", 20)]
    assert views.day_view(DATE, views.build(DATE))["pushed"]


def test_a_plan_that_changed_since_it_was_shown_isnt_sent(attributed):
    plan = views.plan_view(DATE, views.build(DATE))["plan"]
    web.comment(DATE, views.build(DATE), {"task": "ABC-1", "comment": "Discount on invoice lines"})
    with pytest.raises(web.Stale, match="look at it again"):
        web.push_day(DATE, views.build(DATE), {"plan": plan})
    assert not [c for c in attributed.calls if c[0] == "POST" and "worklog" in c[1]]


def test_jira_failing_midway_keeps_what_it_took(attributed, monkeypatch):
    real = attributed.call

    def call(method, path, body=None, params=None):
        if method == "POST" and path == "/issue/DEF-2/worklog":
            raise SystemExit("# Jira answered 400 to POST /issue/DEF-2/worklog: closed")
        return real(method, path, body, params)
    monkeypatch.setattr(attributed, "call", call)
    plan = views.plan_view(DATE, views.build(DATE))["plan"]
    with pytest.raises(SystemExit, match="closed. 1 of 2 sent"):
        web.push_day(DATE, views.build(DATE), {"plan": plan})
    assert [p["card"] for p in store.load_day(DATE)["pushed"]] == ["ABC-1"]
    assert [p["action"] for p in views.plan_view(DATE, views.build(DATE))["plan"]][:2] == ["add", "add"]  # DEF-2 still to send


def test_a_day_with_entries_without_a_card_cant_be_sent(built, monkeypatch):
    assert views.plan_view(DATE, views.build(DATE)) == {"blocked": "2 unattributed entries: set their card first"}
    monkeypatch.setattr(jira_rest, "available", lambda: True)
    with pytest.raises(web.Invalid, match="unattributed"):
        web.push_day(DATE, views.build(DATE), {"plan": []})


def test_without_jira_the_plan_is_for_tempo_and_the_day_can_be_marked_entered(attributed, monkeypatch):
    monkeypatch.setattr(jira_rest, "available", lambda: False)
    view = views.plan_view(DATE, views.build(DATE))
    assert [(p["action"], p["card"], p["minutes"]) for p in view["plan"]] == [("enter", "ABC-1", 30), ("enter", "DEF-2", 20)]
    assert view["entered"] is False
    assert web.entered(DATE, views.build(DATE), {"plan": view["plan"]}) == 2
    assert views.day_view(DATE, views.build(DATE))["pushed"]  # handed over


def test_worklogs_changed_since_shown_arent_marked_entered(attributed, monkeypatch):
    monkeypatch.setattr(jira_rest, "available", lambda: False)
    shown = views.plan_view(DATE, views.build(DATE))["plan"]
    web.comment(DATE, views.build(DATE), {"task": "ABC-1", "comment": "Discount on invoice lines"})  # another tab
    with pytest.raises(web.Stale, match="look at it again"):
        web.entered(DATE, views.build(DATE), {"plan": shown})


def test_the_days_not_pushed_are_listed_and_checked_again_after_a_change(built, monkeypatch, server):
    calls = []

    def pending(today):
        calls.append(today)
        day = {"entries": [model.Entry("ABC-1", at("09:00"), at("10:30"), "auto", ("me focus",))]}
        return [("2026-10-19", day, None), ("2026-10-16", day, [(at("17:00"), at("17:20"))])]
    monkeypatch.setattr(web.sync, "pending_days", pending)
    monkeypatch.setattr(views, "PENDING", {})
    days = json.loads(call(server, "/api/pending")[2])["days"]
    assert days == [{"date": "2026-10-19", "label": "Mon 19.10", "logged": 90, "late": None},
                    {"date": "2026-10-16", "label": "Fri 16.10", "logged": 90, "late": 20}]
    call(server, "/api/pending")
    assert len(calls) == 1  # kept
    call(server, f"/api/day?date={DATE}")
    question = json.loads(call(server, f"/api/day?date={DATE}")[2])["questions"][0]
    call(server, "/api/answer", "POST", body={"date": DATE, "question": 0, "start": question["start"], "task": "-"})
    call(server, "/api/pending")
    assert len(calls) == 2  # checked again once the day changed
    os.utime(store.day_path(DATE), (1, 2_000_000_000))  # the terminal pushed it meanwhile
    call(server, "/api/pending")
    assert len(calls) == 3


def cut(numbers, start, end, task, comment=""):
    """splits entries as the page does: on the day it just read"""
    b = views.build(DATE)
    wanted = [{"n": n, "start": b["day"]["entries"][n - 1].start.isoformat()} for n in ([numbers] if isinstance(numbers, int) else numbers)]
    return web.split_entry(DATE, b, {"entries": wanted, "start": start, "end": end, "task": task, "comment": comment})


def spans_now():
    return [(e["task"], e["start"][11:16], e["end"][11:16]) for e in views.day_view(DATE, views.build(DATE))["entries"]]


def test_a_part_of_an_entry_takes_another_card_and_stays_so_when_the_day_is_built_again(built):
    cut(3, "10:35", "10:40", "XYZ-9")  # DEF-2 from 10:30 to 10:50
    expected = [("DEF-2", "10:30", "10:35"), ("XYZ-9", "10:35", "10:40"), ("DEF-2", "10:40", "10:50")]
    assert [s for s in spans_now() if s[1] >= "10:30" and s[2] <= "10:50"] == expected
    web.Handler.built.clear()  # ActivityWatch read again: the part is replayed, however short next to its entry
    assert [s for s in spans_now() if s[1] >= "10:30" and s[2] <= "10:50"] == expected
    cut(3, "10:30", "10:35", "XYZ-9")  # its edge: the part joins the one next to it
    assert [s for s in spans_now() if s[1] >= "10:30" and s[2] <= "10:50"] == [
        ("XYZ-9", "10:30", "10:40"), ("DEF-2", "10:40", "10:50")]
    assert day_minutes("DEF-2") == 10 and day_minutes("XYZ-9") == 10


def day_minutes(task):
    return sum(e["minutes"] for e in views.day_view(DATE, views.build(DATE))["entries"] if e["task"] == task)


def test_a_part_goes_back_to_the_questions_or_is_dropped(built):
    cut(3, "10:35", "10:40", "?")
    assert ("?", "10:35", "10:40") in spans_now()
    assert any(q["span"].startswith("10:35-10:40") for q in views.day_view(DATE, views.build(DATE))["questions"])
    cut(1, "09:10", "09:20", "-")  # the agent's ABC-1
    assert [s for s in spans_now() if s[0] == "ABC-1"] == [("ABC-1", "09:00", "09:10"), ("ABC-1", "09:20", "09:30")]
    dropped = [a for a in views.day_view(DATE, views.build(DATE))["answers"] if a["kind"] == "dropped"]
    assert [(a["start"][11:16], a["end"][11:16]) for a in dropped] == [("09:10", "09:20")]
    web.undo(DATE, views.build(DATE), dropped[0])  # taken back: the entry comes back whole
    assert [s for s in spans_now() if s[0] == "ABC-1"] == [("ABC-1", "09:00", "09:30")]


def test_a_part_of_an_entry_you_added_is_cut_from_it(built):
    web.add_time(DATE, views.build(DATE), {"task": "MAN-1", "start": "14:00", "end": "15:00"})
    n = [e["n"] for e in views.day_view(DATE, views.build(DATE))["entries"] if e["task"] == "MAN-1"][0]
    cut(n, "14:20", "14:40", "XYZ-9")
    assert [s for s in spans_now() if s[1] >= "14:00"] == [
        ("MAN-1", "14:00", "14:20"), ("XYZ-9", "14:20", "14:40"), ("MAN-1", "14:40", "15:00")]
    assert [e.source for e in store.load_day(DATE)["entries"] if e.start.hour == 14] == ["manual"] * 3


def test_the_part_gets_the_comment_given_with_it(built):
    cut(3, "10:35", "10:40", "XYZ-9", comment="  the   call  ")
    assert store.load_day(DATE)["comments"]["XYZ-9"] == "the call"


def test_a_part_keeps_its_card_with_a_comment_of_its_own_in_the_cards_worklog(built):
    web.comment(DATE, views.build(DATE), {"task": "DEF-2", "comment": "Daily"})
    cut(3, "10:40", "10:50", "DEF-2", comment="1:1 w/ TL")
    assert [s for s in spans_now() if s[0].startswith("DEF-2")] == [("DEF-2", "10:30", "10:40"), ("DEF-2: 1:1 w/ TL", "10:40", "10:50")]
    web.Handler.built.clear()  # replayed when the day is built again
    day = views.build(DATE)["day"]
    assert [(w.card, w.comment) for w in sync.day_worklogs(day, day["entries"], model.card_regex()) if w.card == "DEF-2"] == [
        ("DEF-2", "Daily; 1:1 w/ TL")]
    n = [e["n"] for e in views.day_view(DATE, views.build(DATE))["entries"] if e["task"] == "DEF-2: 1:1 w/ TL"][0]
    cut(n, "10:40", "10:50", "DEF-2", comment="1:1 with TL")  # its comment changed: the card's own stays
    day = views.build(DATE)["day"]
    assert [(w.card, w.comment) for w in sync.day_worklogs(day, day["entries"], model.card_regex()) if w.card == "DEF-2"] == [
        ("DEF-2", "Daily; 1:1 with TL")]


def test_a_card_of_several_tasks_takes_a_comment_of_its_own_until_a_task_says_another(built):
    web.comment(DATE, views.build(DATE), {"task": "DEF-2", "comment": "Daily"})
    cut(3, "10:40", "10:50", "DEF-2", comment="1:1 w/ TL")
    web.comment(DATE, views.build(DATE), {"card": "DEF-2", "comment": "  Daily and  1:1 "})
    web.Handler.built.clear()  # kept when the day is built again
    view = views.day_view(DATE, views.build(DATE))
    assert [(w["comment"], w["own"]) for w in view["worklogs"] if w["card"] == "DEF-2"] == [("Daily and 1:1", True)]
    assert [g["replaced"] for g in view["groups"] if g["task"].startswith("DEF-2")] == [True, True]
    assert [g["replaced"] for g in view["groups"] if g["task"] == "ABC-1"] == [False]
    web.comment(DATE, views.build(DATE), {"task": "DEF-2: 1:1 w/ TL", "comment": "1:1 with TL"})  # the last written wins
    view = views.day_view(DATE, views.build(DATE))
    assert [(w["comment"], w["own"]) for w in view["worklogs"] if w["card"] == "DEF-2"] == [("Daily; 1:1 with TL", False)]
    web.comment(DATE, views.build(DATE), {"card": "DEF-2", "comment": "both"})
    web.comment(DATE, views.build(DATE), {"card": "DEF-2", "comment": ""})  # its tasks' comments back
    assert store.load_day(DATE)["worklog_comments"] == {}
    with pytest.raises(web.Stale):
        web.comment(DATE, views.build(DATE), {"card": "XYZ-9", "comment": "not that day"})


def test_what_jira_gets_lists_a_cards_tasks_as_its_worklog_gathers_them(built):
    cut(3, "10:40", "10:50", "DEF-2 fix")  # no colon: still DEF-2's worklog
    cut(1, "09:00", "09:10", "ABC-1: PR review")
    view = views.day_view(DATE, views.build(DATE))
    assert [(w["card"], w["tasks"]) for w in view["worklogs"]] == [
        ("ABC-1", ["ABC-1: PR review", "ABC-1"]), ("DEF-2", ["DEF-2", "DEF-2 fix"])]
    # a task without a comment shows what Jira gets from it
    assert [g["comment"] for g in view["groups"] if g["task"] == "ABC-1: PR review"] == ["PR review"]


def test_a_time_over_several_entries_is_cut_from_each_of_them(built):
    # ABC-1 (agent) 09:00-09:30, the spreadsheet 10:00-10:20 and 11:30-11:45 with no card, DEF-2 10:30-10:50
    assert cut([2, 3], "10:10", "10:40", "XYZ-9") == 2
    assert [s for s in spans_now() if s[1] >= "10:00" and s[2] <= "10:50"] == [
        ("?", "10:00", "10:10"), ("XYZ-9", "10:10", "10:20"), ("XYZ-9", "10:30", "10:40"), ("DEF-2", "10:40", "10:50")]
    web.Handler.built.clear()  # replayed when the day is built again
    assert [s for s in spans_now() if s[0] == "XYZ-9"] == [("XYZ-9", "10:10", "10:20"), ("XYZ-9", "10:30", "10:40")]
    # an entry the time doesn't reach is left alone, and an entry already on the card too
    numbers = {(e["task"], e["start"][11:16]): e["n"] for e in views.day_view(DATE, views.build(DATE))["entries"]}
    agent, left, taken = numbers["ABC-1", "09:00"], numbers["?", "10:00"], numbers["XYZ-9", "10:10"]
    assert cut([agent, left, taken], "10:00", "10:15", "XYZ-9") == 1  # only the first minutes of the spreadsheet
    assert ("XYZ-9", "10:00", "10:20") in spans_now()
    with pytest.raises(web.Invalid, match="a time within the entries"):
        cut([agent], "11:00", "11:10", "XYZ-9")


@pytest.mark.parametrize("extra, error", [
    ({"start": "10:50", "end": "10:55"}, "a time within the entries, 10:30-10:50"),
    ({"start": "10:40", "end": "10:40"}, "an end after the start"), ({"end": "10:31x"}, "end as HH:MM"),
    ({"task": "DEF-2"}, "a card other than DEF-2"), ({"task": "nope"}, "a card like ABC-1"),
    ({"entries": []}, "no entry"), ({"comment": "x" * 2001}, "2000 characters")])
def test_a_split_that_makes_no_sense_changes_nothing(built, extra, error):
    with pytest.raises(web.Invalid, match=error):
        b = views.build(DATE)
        web.split_entry(DATE, b, {"entries": [{"n": 3, "start": b["day"]["entries"][2].start.isoformat()}],
                                  "start": "10:35", "end": "10:40", "task": "XYZ-9", **extra})
    assert not os.path.exists(config.DAY_DIR) or store.load_day(DATE) is None


def test_a_split_on_a_day_that_changed_is_refused(built):
    for entries in ([{"n": 3, "start": at("08:00").isoformat()}], [{"n": 99, "start": at("10:30").isoformat()}], [{"n": "3"}]):
        with pytest.raises(web.Stale):
            web.split_entry(DATE, views.build(DATE), {"entries": entries, "start": "10:35", "end": "10:40", "task": "XYZ-9"})


def posted(port, path, body):
    status, _kind, data = call(port, path, "POST", body=body)
    return status, json.loads(data)


def test_undo_puts_the_day_back_as_it_was_before_each_change_the_page_made(server, monkeypatch):
    monkeypatch.setattr(web, "UNDO", {})
    day = lambda: json.loads(call(server, f"/api/day?date={DATE}")[2])
    assert day()["undo"] == 0
    assert call(server, "/api/comment", "POST", body={"date": DATE, "task": "DEF-2", "comment": "Daily"})[0] == 200
    first = day()["entries"][2]  # DEF-2 10:30-10:50, read again as the page does after a change
    assert call(server, "/api/resize", "POST", body={"date": DATE, "entries": [{"n": first["n"], "start": first["start"]}],
                                                     "start": "10:35", "end": "10:50"})[0] == 200
    view = day()
    assert view["undo"] == 2 and [g["comment"] for g in view["groups"] if g["task"] == "DEF-2"] == ["Daily"]
    status, body = posted(server, "/api/revert", {"date": DATE})
    assert (status, body["changed"]) == (200, {"what": "resize", "rule": False})
    view = day()
    assert ("DEF-2", "10:30", "10:50") in [(e["task"], e["start"][11:16], e["end"][11:16]) for e in view["entries"]]
    assert view["undo"] == 1 and store.load_day(DATE)["comments"] == {"DEF-2": "Daily"}
    call(server, "/api/revert", "POST", body={"date": DATE})  # the first change: there was no day file
    assert store.load_day(DATE) is None and day()["undo"] == 0
    status, body = posted(server, "/api/revert", {"date": DATE})
    assert (status, body["error"]) == (400, "nothing to undo on this day")


def test_undo_says_when_the_change_it_takes_back_added_a_rule(server, monkeypatch):
    monkeypatch.setattr(web, "UNDO", {})
    q = next(q for q in json.loads(call(server, f"/api/day?date={DATE}")[2])["questions"] if q["start"][11:16] == "10:00")
    assert call(server, "/api/answer", "POST", body={"date": DATE, "question": q["id"], "start": q["start"],
                                                     "task": "TOOL-1", "scope": 0})[0] == 200
    call(server, f"/api/day?date={DATE}")
    status, body = posted(server, "/api/revert", {"date": DATE})
    assert (status, body["changed"]) == (200, {"what": "answer", "rule": True})


def test_undo_leaves_a_day_changed_elsewhere_since_as_it_is(server, monkeypatch):
    monkeypatch.setattr(web, "UNDO", {})
    call(server, f"/api/day?date={DATE}")
    call(server, "/api/comment", "POST", body={"date": DATE, "task": "DEF-2", "comment": "Daily"})
    day = store.load_day(DATE)
    day["comments"]["DEF-2"] = "from the terminal"
    store.save_day(DATE, day, quiet=True)
    call(server, f"/api/day?date={DATE}")
    status, body = posted(server, "/api/revert", {"date": DATE})
    assert (status, body["error"]) == (400, "the day changed elsewhere since: nothing undone")
    assert store.load_day(DATE)["comments"] == {"DEF-2": "from the terminal"}


def resize(numbers, start, end):
    """makes entries run from start to end, as the page does: on the day it just read"""
    b = views.build(DATE)
    wanted = [{"n": n, "start": b["day"]["entries"][n - 1].start.isoformat()} for n in ([numbers] if isinstance(numbers, int) else numbers)]
    return web.resize_entries(DATE, b, {"entries": wanted, "start": start, "end": end})


def test_a_row_shortened_drops_its_ends_and_stays_so_when_the_day_is_built_again(built):
    assert resize(3, "10:35", "10:45") == 10  # DEF-2 from 10:30 to 10:50
    assert [s for s in spans_now() if s[0] == "DEF-2"] == [("DEF-2", "10:35", "10:45")]
    web.Handler.built.clear()  # ActivityWatch read again
    assert [s for s in spans_now() if s[0] == "DEF-2"] == [("DEF-2", "10:35", "10:45")]
    answers = views.day_view(DATE, views.build(DATE))["answers"]
    assert [(a["kind"], a["start"][11:16], a["end"][11:16], a["task"]) for a in answers] == [
        ("dropped", "10:30", "10:35", "DEF-2"), ("dropped", "10:45", "10:50", "DEF-2")]  # each can be brought back


def test_your_row_lengthened_takes_your_time_there_and_adds_the_rest_by_hand(built):
    # the spreadsheet without a card 10:00-10:20, nothing 10:20-10:30, DEF-2 10:30-10:50
    assert resize(3, "10:15", "10:50") == 15
    assert [s for s in spans_now() if "10:00" <= s[1] < "10:50"] == [
        ("?", "10:00", "10:15"), ("DEF-2", "10:15", "10:20"), ("DEF-2", "10:20", "10:30"), ("DEF-2", "10:30", "10:50")]
    assert [(e.task, e.source) for e in store.load_day(DATE)["entries"] if e.start == at("10:20")] == [("DEF-2", "manual")]
    web.Handler.built.clear()
    assert ("DEF-2", "10:15", "10:20") in spans_now()  # the spreadsheet's part is replayed
    row = [r for r in views.day_view(DATE, views.build(DATE))["rows"] if r["task"] == "DEF-2"]
    # what you added has its row: the page tells it apart from what was recorded
    assert [(r["start"][11:16], r["end"][11:16], r["minutes"], r["name"]) for r in row] == [
        ("10:15", "10:50", 25, ""), ("10:20", "10:30", 10, "added by you")]


def test_an_agents_row_can_only_be_shortened(built):
    with pytest.raises(web.Invalid, match="an agent's time within 09:00-09:30: it can only be shortened"):
        resize(1, "08:50", "09:30")
    assert resize(1, "09:00", "09:20") == 10
    assert [s for s in spans_now() if s[0] == "ABC-1"] == [("ABC-1", "09:00", "09:20")]


def test_time_without_a_card_can_only_be_shortened_not_take_the_cards_around_it(built):
    with pytest.raises(web.Invalid, match="time without a card within 10:00-10:20: it can only be shortened"):
        resize(2, "10:00", "10:40")  # over DEF-2's 10:30-10:40
    assert [s for s in spans_now() if s[0] == "DEF-2"] == [("DEF-2", "10:30", "10:50")]
    resize(2, "10:05", "10:20")
    assert [s for s in spans_now() if "10:00" <= s[1] < "10:30"] == [("?", "10:05", "10:20")]


def test_time_you_added_is_shortened_or_lengthened_as_it_is(built):
    web.add_time(DATE, views.build(DATE), {"task": "MAN-1", "start": "14:00", "end": "15:00"})
    n = [e["n"] for e in views.day_view(DATE, views.build(DATE))["entries"] if e["task"] == "MAN-1"][0]
    resize(n, "14:30", "15:30")
    assert [s for s in spans_now() if s[0] == "MAN-1"] == [("MAN-1", "14:30", "15:30")]
    assert store.load_day(DATE)["overrides"] == []  # nothing to replay: it isn't ActivityWatch's


def test_the_page_tells_the_time_you_changed_from_what_was_recorded(built):
    resize(3, "10:15", "10:45")  # DEF-2 10:30-10:50: the spreadsheet's 10:15-10:20, 10:20-10:30 added, 10:45-10:50 dropped
    view = views.day_view(DATE, views.build(DATE))
    assert [(e["task"], e["start"][11:16], e["source"], e["given"]) for e in view["entries"] if e["task"] == "DEF-2"] == [
        ("DEF-2", "10:15", "auto", True), ("DEF-2", "10:20", "manual", False), ("DEF-2", "10:30", "auto", False)]
    assert [(a["kind"], a["start"][11:16], a["end"][11:16], a["lane"]) for a in view["answers"]] == [
        ("card", "10:15", "10:20", "you"), ("added", "10:20", "10:30", "you"), ("dropped", "10:45", "10:50", "you")]


@pytest.mark.parametrize("numbers, start, end, error", [
    (3, "10:45", "10:40", "an end after the start"), ([1, 3], "09:00", "10:50", "entries of one card and lane"),
    (3, "10:3", "10:40", "start as HH:MM")])
def test_a_resize_that_makes_no_sense_changes_nothing(built, numbers, start, end, error):
    with pytest.raises(web.Invalid, match=error):
        resize(numbers, start, end)
    assert not os.path.exists(config.DAY_DIR) or store.load_day(DATE) is None


def merge_events():
    """three of your windows without a card, in different windows and far apart, and an agent on ABC-1"""
    return sorted([ev("09:00", "ABC-1", minutes=30), window("10:00", 20, "Q4 planning.ods"), window("10:50", 10, "Notes.txt"),
                   window("13:00", 15, "Budget.ods")], key=lambda e: e.when)


@pytest.fixture
def merged(days, monkeypatch):
    monkeypatch.setattr(sources, "day_events", lambda date, cards: merge_events())
    monkeypatch.setattr(web.Handler, "built", {})
    monkeypatch.setattr(config, "CACHE_DIR", str(days))
    monkeypatch.setattr(views, "ASKED", set())


def stretches():
    """(start, end, time) of the stretches of yours to answer: not those with nothing active"""
    return [(q["start"][11:16], q["end"][11:16], q["span"].split(" · ")[1])
            for q in views.day_view(DATE, views.build(DATE))["questions"] if not q["gap"]]


def asking(*starts):
    """the `questions` of a request for the stretches that start at these times, on the day just read"""
    b = views.build(DATE)
    questions = {q["start"][11:16]: q for q in views.day_view(DATE, b)["questions"]}
    return b, [{"question": questions[s]["id"], "start": questions[s]["start"]} for s in starts]


def gather(*starts):
    """merges stretches to answer as the page does, on the day it just read"""
    b, ask = asking(*starts)
    return web.merge_stretches(DATE, b, {"questions": ask})


def test_stretches_to_answer_merge_into_one_that_is_answered_once(merged):
    assert stretches() == [("10:00", "10:20", "0h20"), ("10:50", "11:00", "0h10"), ("13:00", "13:15", "0h15")]
    assert gather("10:00", "13:00") == 2  # far apart, another window between
    assert stretches() == [("10:00", "13:15", "0h35"), ("10:50", "11:00", "0h10")]
    web.Handler.built.clear()  # ActivityWatch read again: the merge is replayed
    assert stretches() == [("10:00", "13:15", "0h35"), ("10:50", "11:00", "0h10")]
    assert [a["kind"] for a in views.day_view(DATE, views.build(DATE))["answers"] if a["kind"] != "break"] == []  # not an answer
    b, ask = asking("10:00")
    web.answer(DATE, b, {**ask[0], "task": "XYZ-9"})
    mine = lambda: [(e["task"], e["start"][11:16]) for e in views.day_view(DATE, views.build(DATE))["entries"] if e["lane"] == "you"]
    assert mine() == [("XYZ-9", "10:00"), ("?", "10:50"), ("XYZ-9", "13:00")]
    web.Handler.built.clear()
    assert mine() == [("XYZ-9", "10:00"), ("?", "10:50"), ("XYZ-9", "13:00")]


def test_a_merged_stretch_can_take_more(merged):
    assert gather("10:00", "10:50") == 2
    assert stretches() == [("10:00", "11:00", "0h30"), ("13:00", "13:15", "0h15")]
    assert gather("10:00", "13:00") == 2  # the merged one and the last: their entries take the earliest's name
    assert stretches() == [("10:00", "13:15", "0h45")]


def test_a_merge_is_taken_back_to_the_stretches_it_was_made_of(merged):
    gather("10:00", "13:00")
    b, ask = asking("10:00")
    assert web.unmerge_stretch(DATE, b, {"questions": ask}) == 1
    assert stretches() == [("10:00", "10:20", "0h20"), ("10:50", "11:00", "0h10"), ("13:00", "13:15", "0h15")]
    b, ask = asking("10:00")
    with pytest.raises(web.Invalid, match="not a merged stretch"):
        web.unmerge_stretch(DATE, b, {"questions": ask})


def test_a_merge_refuses_what_makes_no_sense(merged):
    b, ask = asking("10:00", "10:50")
    with pytest.raises(web.Invalid, match="two stretches at least"):
        web.merge_stretches(DATE, b, {"questions": ask[:1]})
    with pytest.raises(web.Invalid, match="two stretches at least"):
        web.merge_stretches(DATE, b, {"questions": [ask[0], ask[0]]})  # the same one twice
    with pytest.raises(web.Invalid, match="no stretch"):
        web.merge_stretches(DATE, b, {"questions": []})
    with pytest.raises(web.Stale):
        web.merge_stretches(DATE, b, {"questions": [ask[0], {"question": ask[1]["question"], "start": at("08:00").isoformat()}]})
    with pytest.raises(web.Stale):
        web.merge_stretches(DATE, b, {"questions": [ask[0], {"question": 99, "start": ask[1]["start"]}]})
    assert not os.path.exists(config.DAY_DIR) or store.load_day(DATE) is None  # nothing was saved


def test_a_stretch_with_nothing_active_cannot_be_merged(built):
    b = views.build(DATE)
    questions = views.day_view(DATE, b)["questions"]
    gap = next(q for q in questions if q["gap"])
    window_q = next(q for q in questions if not q["gap"])
    with pytest.raises(web.Invalid, match="only your own stretches"):
        web.merge_stretches(DATE, b, {"questions": [{"question": gap["id"], "start": gap["start"]},
                                                    {"question": window_q["id"], "start": window_q["start"]}]})


def row_entries(task):
    """the `entries` of a request for the entries of a card, on the day just read"""
    b = views.build(DATE)
    return b, [{"n": n, "start": e.start.isoformat()} for n, e in enumerate(b["day"]["entries"], 1) if e.task == task]


def test_stretches_are_added_to_the_card_of_a_row_picked_with_them(merged):
    b, ask = asking("10:00", "13:00")
    web.set_entries(DATE, b, {"entries": [{"n": 1, "start": b["day"]["entries"][0].start.isoformat()}], "task": "ABC-1"})  # the agent's
    web.Handler.built.clear()
    web.answer(DATE, *asking("10:50")[:1], {**asking("10:50")[1][0], "task": "DEF-2"})  # a row of DEF-2 to add to
    b, ask = asking("10:00", "13:00")
    _b, rows = row_entries("DEF-2")
    assert web.merge_stretches(DATE, b, {"questions": ask, "entries": rows}) == 2
    assert [(e["task"], e["start"][11:16]) for e in views.day_view(DATE, views.build(DATE))["entries"] if e["lane"] == "you"] == [
        ("DEF-2", "10:00"), ("DEF-2", "10:50"), ("DEF-2", "13:00")]
    assert stretches() == []
    web.Handler.built.clear()  # the answers hold when the day is built again
    assert [e["task"] for e in views.day_view(DATE, views.build(DATE))["entries"] if e["lane"] == "you"] == ["DEF-2"] * 3


def test_one_stretch_is_enough_to_add_to_a_row(merged):
    b, ask = asking("10:50")
    web.answer(DATE, b, {**ask[0], "task": "DEF-2"})
    b, ask = asking("13:00")
    _b, rows = row_entries("DEF-2")
    assert web.merge_stretches(DATE, b, {"questions": ask, "entries": rows}) == 1


def test_stretches_are_not_added_to_rows_of_several_cards_or_none(merged):
    b, ask = asking("10:50")
    web.answer(DATE, b, {**ask[0], "task": "DEF-2"})
    b, ask = asking("13:00")
    _b, def_rows = row_entries("DEF-2")
    _b, agent = row_entries("?")  # a stretch still to answer: no card
    with pytest.raises(web.Invalid, match="rows of one card"):
        web.merge_stretches(DATE, b, {"questions": ask, "entries": agent})
    other = [{"n": 1, "start": b["day"]["entries"][0].start.isoformat()}]  # the agent's, on ABC-1 or none
    with pytest.raises(web.Invalid, match="rows of one card"):
        web.merge_stretches(DATE, b, {"questions": ask, "entries": def_rows + [{"n": 2, "start": b["day"]["entries"][1].start.isoformat()}]})
    with pytest.raises(web.Stale):
        web.merge_stretches(DATE, b, {"questions": ask, "entries": [{"n": 1, "start": at("08:00").isoformat()}]})
    assert other


@pytest.fixture
def conf(built, monkeypatch):
    """a config file of its own for the server to change, read again; the real one back afterwards"""
    config.apply({})
    yield
    monkeypatch.undo()
    config.reload()


def test_the_page_reads_and_changes_the_settings(server, conf):
    status, _kind, body = call(server, "/api/settings")
    assert status == 200 and json.loads(body)["rules"] == []
    day = f"/api/day?date={DATE}"
    assert call(server, day)[0] == 200  # the day the answers are for
    status, _kind, body = call(server, "/api/settings/rule", "POST", body={
        "date": DATE, "op": "add", "rule": {"regex": "^Q4 planning", "card": "xyz-9", "name": "Q4"}})
    assert (status, json.loads(body)) == (200, {"changed": 1})
    assert json.loads(call(server, "/api/settings")[2])["rules"][0]["card"] == "XYZ-9"
    assert web.Handler.built == {}  # the day is built again, with the rule, when the page asks for it
    assert call(server, day)[0] == 200
    status, _kind, body = call(server, "/api/settings/rule", "POST", body={"date": DATE, "op": "delete", "index": 0, "was": "^other"})
    assert status == 409 and "refresh" in json.loads(body)["error"]
    status, _kind, body = call(server, "/api/settings/rule", "POST", body={"date": DATE, "op": "add", "rule": {"regex": "("}})
    assert status == 400 and json.loads(body)["error"].startswith("regex:")
    status, _kind, body = call(server, "/api/settings/cards", "POST", body={"date": DATE, "admin_card": "abfr-5"})
    assert (status, json.loads(body)) == (200, {"changed": 1}) and config.TRACKER["admin_card"] == "ABFR-5"


def test_a_rule_is_tried_on_the_day_before_it_is_saved(server, conf):
    status, _kind, body = call(server, f"/api/rule-test?date={DATE}&regex={'Q4'}")
    got = json.loads(body)
    assert status == 200 and (got["pieces"], got["minutes"], got["handled"]) == (1, 35, 0)
    assert got["samples"][0]["text"] == "Q4 planning.ods"
    assert call(server, f"/api/rule-test?date={DATE}&regex=%28")[0] == 400
    assert call(server, "/api/settings/rule", "POST", host="evil.example", body={})[0] == 403
