"""The day in a browser: `timelog serve` shows the lanes, entries and totals of a day, and asks
about what has no card as the terminal review does, on a page served from this machine only"""
import argparse
import contextlib
import datetime as dt
import glob
import http.server
import importlib.resources
import io
import json
import os
import re
import threading
import time
import urllib.parse
import webbrowser

from . import cli
from . import config
from . import daily
from . import jira
from . import jira_rest
from . import model
from . import questions
from . import reviewing
from . import settings
from . import sources
from . import store
from . import strip
from . import style
from . import sync
from . import timeline


def build(date):
    """the day rebuilt from ActivityWatch with your corrections, as the review builds it, and not
    saved: {day, events, gaps, notes, asked}, `asked` the review's (row, question) pairs"""
    with style.working("reading ActivityWatch"):
        events = sources.day_events(date, model.card_regex())
    with style.working("counting the day"):
        day, gaps, notes = daily.build_day(date, events)
    fetched, jira_note = ask_jira(date, day)
    if fetched:  # the suggested comments take the summaries Jira gave
        daily.fill_comments(day, events, date)
    with style.working("preparing the questions"):
        named = reviewing.named_rows(day, gaps, events)
        rows, labels = reviewing.labelled(day, named)
        asked = reviewing.questions_of(date, day, rows, labels, events)
    return {"day": day, "events": events, "gaps": gaps, "notes": notes, "asked": asked, "named": named,
            "jira": jira_note}


ASKED = set()  # (date, cards) Jira was asked about: a card it doesn't know isn't asked about at each read


def ask_jira(date, day):
    """asks Jira for the day's cards and candidates, as the review does at its start, unless it was
    asked about them already: (whether it was asked, None or why it couldn't be)"""
    if not jira_rest.available():
        return False, jira_rest.unavailable() if jira_rest.FAILED else None  # not set up: the page does without
    cards = model.card_regex()
    keys = tuple(sorted({jira.card_of_task(e.task, cards) for e in day["entries"]
                         if not model.is_unattributed(e.task) and e.task != config.DROP}))
    if (date, keys) in ASKED or jira.unknown(set(keys), date, cards) == []:
        return False, None
    try:
        with style.working("asking Jira for the day's cards"):
            answer = jira_rest.fetch(jira_rest.Client(), date, keys, config.TRACKER["review_jql"])
    except SystemExit as e:
        return False, str(e.code).removeprefix("# ")
    ASKED.add((date, keys))
    jira.save(date, answer)
    return True, None


def offered_cards(date, day):
    """the cards to pick from, each with its summary and why it's offered: the day's, the ones to
    review, admin and tooling, then those of the days before, the latest first"""
    answer, cards = jira.load(date) or {"known": {}, "candidates": {}}, model.card_regex()
    recent = reviewing.recent_cards(date)
    out = {}

    def offer(task, why, summary=None):
        if task and task not in out:
            known = answer["known"].get(jira.card_of_task(task, cards), {}).get("summary")
            out[task] = {"task": task, "summary": summary or known or recent.get(task, ("", ""))[1], "why": why}
    for e in day["entries"]:
        if not model.is_unattributed(e.task) and e.task != config.DROP:
            offer(e.task, "this day")
    for key, summary in answer["candidates"].items():
        offer(key, "to review", summary)
    offer(config.TRACKER.get("admin_card"), "admin")
    offer(config.TRACKER.get("tooling_card"), "tooling")
    for task, (when, _summary) in recent.items():
        offer(task, daily.short_date(when))
    return list(out.values())


def kind_of(entry):
    if model.is_unattributed(entry.task):
        return "todo"
    if model.lane_of(entry.streams) != "you":
        return "agent"
    return "call" if "call" in entry.streams else "work"


def span(start, end):
    return {"start": start.isoformat(), "end": end.isoformat()}


def question_view(i, row, q):
    """a question of the review, numbered as `asked` orders them"""
    return {**span(*q.mark), "id": i, "kind": q.kind, "span": q.span, "gap": q.gap, "name": q.name,
            "entries": [] if q.gap else list(row.indices or (row.index,)),
            "sections": [{"label": label, "lines": lines} for label, lines in q.sections if lines],
            "options": [{"task": task, "summary": summary, "why": why} for task, summary, why in q.options],
            "scopes": [what for what, _rule in q.scopes]}


def rows_view(day, named, asked):
    """the review's rows but the gaps, as the editor lists them: a line per agent session and card,
    your entries of a card joined while close; a row without a card points to its question"""
    entries, out = day["entries"], []
    for i, (row, name) in enumerate(named):
        if row.kind == "gap" or row.task == config.DROP:
            continue
        numbers = list(row.indices or (row.index,))
        line = [entries[n - 1] for n in numbers]
        longest = max(line, key=daily.minutes)
        if not name and all(e.source == "manual" for e in line):  # nothing recorded in it to name it after
            name = "added by you"
        out.append({**span(min(e.start for e in line), max(e.end for e in line)), "id": i, "task": row.task,
                    "lane": model.lane_of(longest.streams), "kind": kind_of(longest), "name": name,
                    "minutes": sum(daily.minutes(e) for e in line), "entries": numbers,
                    "question": next((j for j, (r, _q) in enumerate(asked) if r == row), None)})
    return sorted(out, key=lambda r: (r["start"], r["id"]))


def cards_view(date, day, rows):
    """the day per card, in order of its first row: its Jira summary, the time logged and what Jira
    gets, its comment and its rows"""
    known = (jira.load(date) or {"known": {}})["known"]
    tasks = list(dict.fromkeys(r["task"] for r in rows if not model.is_unattributed(r["task"])))
    out = []
    for task in tasks:
        mine = [r for r in rows if r["task"] == task]
        lines = sync.day_worklogs(day, [e for e in day["entries"] if e.task == task], model.card_regex())
        out.append({"task": task, "summary": known.get(jira.card_of_task(task, model.card_regex()), {}).get("summary", ""),
                    "minutes": sum(r["minutes"] for r in mine), "jira": sum(w.minutes for w in lines),
                    "comment": daily.comment_of(day, task) or "", "default": task not in day["comments"],
                    "suggested": day.get("defaults", {}).get(task, ""),
                    "rows": [r["id"] for r in mine]})
    return out


def answers_of(day):
    """what you answered that day, from the day file: the breaks, the entries without a card you
    gave one or dropped, and the entries you added"""
    out = [{"kind": "break", "start": b0, "end": b1} for b0, b1 in day.get("breaks", [])]
    for o in day.get("overrides", []):
        if o["to"] == config.DROP:
            out.append({"kind": "dropped", "start": o["start"], "end": o["end"], "lane": o.get("lane"), "task": o["task"]})
        elif model.is_unattributed(o["task"]) and not model.is_unattributed(o["to"]):  # not a merge of stretches
            out.append({"kind": "card", "start": o["start"], "end": o["end"], "lane": o.get("lane"), "task": o["to"]})
    out += [{"kind": "added", **span(e.start, e.end), "lane": "you", "task": e.task}
            for e in day["entries"] if e.source == "manual"]
    return sorted(out, key=lambda a: a["start"])


def day_view(date, built):
    """the day as the page draws it: entries numbered as `show` numbers them, per lane, and the
    questions"""
    day, events, gaps, notes = built["day"], built["events"], built["gaps"], built["notes"]
    entries = day["entries"]
    shown = [(n, e) for n, e in enumerate(entries, 1) if e.task != config.DROP]
    first_start = {}
    for _n, e in shown:
        lane = model.lane_of(e.streams)
        first_start[lane] = min(first_start.get(lane, e.start), e.start)
    agents = sorted((lane for lane in first_start if lane != "you"), key=lambda lane: (first_start[lane], lane))
    bounds = strip.bounds([e for _n, e in shown], gaps)
    lines = sync.day_worklogs(day, [e for _n, e in shown if not model.is_unattributed(e.task)], model.card_regex())
    worklogs = [{"card": w.card, "start": w.started.isoformat(), "minutes": w.minutes, "comment": w.comment}
                for w in lines]
    sent = dt.timedelta(minutes=sum(w.minutes for w in lines))  # the list's total: no `?` worklog
    rows = rows_view(day, built["named"], built["asked"])
    return {
        "date": date,
        "label": daily.short_date(date),
        "today": dt.date.today().isoformat(),
        "bounds": span(*bounds) if bounds else None,
        "lanes": ["you", *agents],
        "entries": [{**span(e.start, e.end), "n": n, "task": e.task, "minutes": daily.minutes(e),
                     "lane": model.lane_of(e.streams), "kind": kind_of(e), "source": e.source,
                     "sources": cli.sources_of(e),
                     "comment": daily.comment_of(day, e.task) or "", "default": e.task not in day["comments"]}
                    for n, e in shown],
        "gaps": [{**span(a, b), "question": next((i for i, (_row, q) in enumerate(built["asked"])
                                                  if q.gap and f"{q.mark[0]:%H:%M}" == f"{a:%H:%M}"), None)}
                 for a, b in gaps],  # the review asks from the minute
        "away": [span(a, b) for a, b in strip.away_spans(entries, events)],
        "totals": [{"what": what, "time": time, "about": about}
                   for what, time, about in daily.logged_rows([e for _n, e in shown], sent)],
        "worklogs": worklogs,
        "notes": list(notes),
        "pushed": daily.handed_over(day),
        "questions": [question_view(i, row, q) for i, (row, q) in enumerate(built["asked"])],
        "rows": rows,
        "groups": cards_view(date, day, rows),
        "answers": answers_of(day),
        "cards": offered_cards(date, day),
        "jira": built["jira"],
    }


def entry_view(day, events, n):
    """what entry N is made of, as `show N` prints it"""
    entry = day["entries"][n - 1]
    held, prompts = daily.entry_pieces(entry, day["entries"], events)
    glances = [(key, spent) for key, spent in held if spent < timeline.GLANCE]
    return {
        **span(entry.start, entry.end), "n": n, "task": entry.task, "minutes": daily.minutes(entry),
        "pieces": [{"stream": stream, "label": label, "seconds": round(spent.total_seconds())}
                   for (stream, label), spent in held if spent >= timeline.GLANCE],
        "glances": [{"stream": stream, "label": label, "seconds": round(spent.total_seconds())}
                    for (stream, label), spent in glances],
        "prompts": [{"when": p.when.isoformat(), "text": p.text} for p in prompts],
        "scopes": [what for what, _rule in reviewing.piece_scopes([entry], events)[1]],
    }


def row_view(day, events, numbers):
    """what a row's entries hold, as a question shows it, and the rules a card given to them can become"""
    line = [day["entries"][n - 1] for n in numbers]
    _name, scopes = reviewing.piece_scopes(line, events)
    return {"sections": [{"label": label, "lines": lines}
                         for label, lines in reviewing.what_it_holds(line, day["entries"], events) if lines],
            "scopes": [what for what, _rule in scopes]}


def card_view(day, events, task):
    """what to write a card's comment from, as `timelog notes` lists it: its PRs and its prompts"""
    prs, prompts = daily.card_refs(events, task, model.card_regex())
    said = list(dict.fromkeys(filter(None, (reviewing.gist(p) for p in prompts))))
    return {"prs": [{"ref": ref, "title": title} for ref, title in prs.items()], "prompts": said[:20]}


PENDING = {}  # {"for": (today, the day files' last change), "days": [...]}: building two weeks takes seconds
PENDING_LOCK = threading.Lock()


def pending_view(today=None):
    """the days before today not handed over, or with work after their push, the oldest first, as
    `timelog` offers them first; found again once a day file changed, from the page or the terminal"""
    today = today or dt.date.today()
    changed = max((os.path.getmtime(p) for p in glob.glob(f"{config.DAY_DIR}/*.json")), default=0)
    with PENDING_LOCK:
        if PENDING.get("for") != (today.isoformat(), changed):
            days = reviewing.pending_days(today)
            PENDING.update({"for": (today.isoformat(), changed), "days": [
                {"date": date, "label": daily.short_date(date), "logged": daily.logged(day) // dt.timedelta(minutes=1),
                 "late": sum((b - a for a, b in late), dt.timedelta()) // dt.timedelta(minutes=1) if late else None}
                for date, day, late in days]})
        return PENDING["days"]


class Invalid(ValueError):
    pass


class Stale(ValueError):
    """the page shows another build of the day than the server holds"""


def comment_of(body):
    """the worklog comment given along with an answer, on one line: empty when none"""
    text = body.get("comment")
    if text is None or text == "":
        return ""
    if not isinstance(text, str) or len(text) > 2000:
        raise Invalid("a comment of 2000 characters at most")
    return " ".join(text.split())


def give_comment(date, built, task, text):
    """the card's worklog comment for the day, as /api/comment sets it, once its answer is applied"""
    if text and task != config.DROP:
        daily.correct(built["day"], {}, set(), comments={task: text})
        reviewing.saved_then_fetched(argparse.Namespace(date=date), built["day"], built["events"])


def answer(date, built, body):
    """applies an answer to question `question`: a card, or `-` (a break for a stretch with nothing
    active, else dropped), with `scope`, the rule it becomes from now on, or none. The questions about
    the same page or window take it too, as in the terminal. Returns how many questions it answered"""
    asked = built["asked"]
    i = body.get("question")
    if not isinstance(i, int) or not 0 <= i < len(asked) or asked[i][1].mark[0].isoformat() != body.get("start"):
        raise Stale("the day changed since the page read it: refresh")
    row, q = asked[i]
    task = card_of(body)
    text = comment_of(body)
    scope = body.get("scope")
    if scope is not None and (not isinstance(scope, int) or not 0 <= scope < len(q.scopes)
                              or (q.gap and task == config.DROP)):
        raise Invalid("no such scope for this question")
    answered = [(row, task)] + [(r, task) for j, (r, other) in enumerate(asked)
                                if j != i and not other.gap and questions.same_piece(q.name, other.name)]
    reviewing.apply_answers(argparse.Namespace(date=date), built["day"], built["events"], answered)
    give_comment(date, built, task, text)
    if scope is not None:
        daily.add_rule({**q.scopes[scope][1], "card": task})
    return len(answered)


TIME = re.compile(r"^([01]?[0-9]|2[0-3]):([0-5][0-9])$")


def time_of(date, body, key):
    """the minute `key` of the body is, `HH:MM` on the day: refused when it isn't one"""
    text = body.get(key)
    match = TIME.match(text.strip()) if isinstance(text, str) else None
    if not match:
        raise Invalid(f"{key} as HH:MM")
    return model.round_minute(model.at(date, f"{int(match[1]):02d}:{match[2]}"))


def add_time(date, built, body):
    """time you add by hand to a card, as `timelog add` does: from `start` to `end` (HH:MM) of the
    day, with an optional `comment` for the card. With `replace`, the lines of yours without a card that
    lie within it go, since it stands for them. Returns how many lines it replaced"""
    task = card_of(body)
    if task == config.DROP:
        raise Invalid("a card like ABC-1")
    start, end = time_of(date, body, "start"), time_of(date, body, "end")
    if end <= start:
        raise Invalid("an end after the start")
    text = comment_of(body)
    day = built["day"]
    replaced = set()
    if body.get("replace"):
        replaced = {n for n, e in enumerate(day["entries"], 1)
                    if model.is_unattributed(e.task) and model.lane_of(e.streams) == "you"
                    and start <= e.start and e.end <= end}
    daily.correct(day, {}, replaced, comments={task: text} if text else None,
                  added=[model.Entry(task, start, end, "manual", ("manual",))])
    reviewing.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    return len(replaced)


def answer_many(date, built, body):
    """gives one card, or `-` (a break for a stretch with nothing active, else dropped), to several
    questions at once: `questions` lists their `question` number and `start`, as /api/answer reads them.
    No rule is made of it. Returns how many questions it answered"""
    asked = built["asked"]
    items = body.get("questions")
    if not isinstance(items, list) or not items:
        raise Invalid("no question")
    task = card_of(body)
    text = comment_of(body)
    seen, answered = set(), []
    for item in items:
        i = item.get("question") if isinstance(item, dict) else None
        if not isinstance(i, int) or not 0 <= i < len(asked) or asked[i][1].mark[0].isoformat() != item.get("start"):
            raise Stale("the day changed since the page read it: refresh")
        if i not in seen:
            seen.add(i)
            answered.append((asked[i][0], task))
    reviewing.apply_answers(argparse.Namespace(date=date), built["day"], built["events"], answered)
    give_comment(date, built, task, text)
    return len(answered)


def stretch_rows(built, body):
    """the rows of the stretches to answer that `questions` lists (their `question` number and `start`, as /api/answer
    reads them), each once: Stale when the day changed, Invalid for one that is not yours (a gap, an agent's)"""
    asked = built["asked"]
    items = body.get("questions")
    if not isinstance(items, list) or not items:
        raise Invalid("no stretch")
    seen, rows = set(), []
    for item in items:
        i = item.get("question") if isinstance(item, dict) else None
        if not isinstance(i, int) or not 0 <= i < len(asked) or asked[i][1].mark[0].isoformat() != item.get("start"):
            raise Stale("the day changed since the page read it: refresh")
        if i in seen:
            continue
        seen.add(i)
        row, q = asked[i]
        if q.gap or row.kind == "agent":
            raise Invalid("only your own stretches can be merged, not a stretch with nothing active nor an agent's")
        rows.append(row)
    return rows


def merge_stretches(date, built, body):
    """gathers stretches to answer into one, to be answered once: the entries of each take the task `? merged HH:MM`
    (of the earliest), which the review groups however far apart they are. Kept as renames, so that it holds when the
    day is built again. Returns how many stretches it gathered"""
    rows = stretch_rows(built, body)
    day = built["day"]
    if body.get("entries"):  # with a row that has its card: the stretches' time goes to it
        return merge_into_row(date, built, body, rows)
    if len(rows) < 2:
        raise Invalid("two stretches at least")
    numbers = [n for row in rows for n in (row.indices or (row.index,))]
    start = min(day["entries"][n - 1].start for n in numbers)
    task = f"{config.MERGED} {start:%H:%M}"
    renames = {n: task for n in numbers if day["entries"][n - 1].task != task}
    if renames:
        daily.correct(day, renames, set())
        reviewing.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    return len(rows)


def merge_into_row(date, built, body, rows):
    """adds stretches to answer to the card of the rows (`entries`, as /api/set reads them) picked with them: the
    rows must all have the same card. Returns how many stretches it gave it"""
    day = built["day"]
    tasks = set()
    for item in body["entries"]:
        n = item.get("n") if isinstance(item, dict) else None
        if not isinstance(n, int) or not 1 <= n <= len(day["entries"]) \
                or day["entries"][n - 1].start.isoformat() != item.get("start"):
            raise Stale("the day changed since the page read it: refresh")
        tasks.add(day["entries"][n - 1].task)
    if len(tasks) != 1 or model.is_unattributed(next(iter(tasks))):
        raise Invalid("pick rows of one card to add the stretches to")
    task = next(iter(tasks))
    reviewing.apply_answers(argparse.Namespace(date=date), day, built["events"], [(row, task) for row in rows])
    return len(rows)


def unmerge_stretch(date, built, body):
    """takes a merged stretch back to the stretches it was made of, as they were: the renames that made it go"""
    rows = stretch_rows(built, body)
    day = built["day"]
    if daily.handed_over(day):
        raise Invalid("this day was handed over: its entries stay as sent, `timelog day --rebuild` builds it again")
    tasks = {day["entries"][n - 1].task for row in rows for n in (row.indices or (row.index,))}
    if len(rows) != 1 or len(tasks) != 1 or not next(iter(tasks)).startswith(config.MERGED):
        raise Invalid("not a merged stretch")
    task = next(iter(tasks))
    day["overrides"] = [o for o in day.get("overrides", []) if o["to"] != task]
    store.save_day(date, day, quiet=True)
    return 1


def card_of(body):
    task = questions.task_of(str(body.get("task", "")).strip())
    if task is None:
        raise Invalid("a card like ABC-1, or -")
    return task


def set_entries(date, built, body):
    """gives entries a card, or drops them (`-`), as `set --entry N=CARD` does; with `scope`, the
    rule it becomes from now on, for the piece holding most of them. Returns how many it changed"""
    day, events = built["day"], built["events"]
    wanted = body.get("entries")
    if not isinstance(wanted, list) or not wanted:
        raise Invalid("no entry")
    numbers = []
    for item in wanted:
        n = item.get("n") if isinstance(item, dict) else None
        if not isinstance(n, int) or not 1 <= n <= len(day["entries"]) \
                or day["entries"][n - 1].start.isoformat() != item.get("start"):
            raise Stale("the day changed since the page read it: refresh")
        numbers.append(n)
    task = card_of(body)
    text = comment_of(body)
    line = [day["entries"][n - 1] for n in numbers]
    scope, scopes = body.get("scope"), reviewing.piece_scopes(line, events)[1]
    if scope is not None and (not isinstance(scope, int) or not 0 <= scope < len(scopes) or task == config.DROP):
        raise Invalid("no such scope for these entries")
    if task == config.DROP:
        daily.correct(day, {}, set(numbers))
    else:
        daily.correct(day, {n: task for n in numbers}, set())
    reviewing.saved_then_fetched(argparse.Namespace(date=date), day, events)
    give_comment(date, built, task, text)
    if scope is not None:
        daily.add_rule({**scopes[scope][1], "card": task})
    return len(numbers)


def split_entry(date, built, body):
    """gives a card to the time from `start` to `end` (HH:MM) within entries, as `entries` lists them
    like /api/set does: a card like ABC-1, `?` to have that time asked about again, or `-` to drop it.
    What they have outside that time keeps its card. Returns how many entries it cut"""
    day = built["day"]
    wanted = body.get("entries")
    if not isinstance(wanted, list) or not wanted:
        raise Invalid("no entry")
    numbers = []
    for item in wanted:
        n = item.get("n") if isinstance(item, dict) else None
        if not isinstance(n, int) or not 1 <= n <= len(day["entries"]) \
                or day["entries"][n - 1].start.isoformat() != item.get("start"):
            raise Stale("the day changed since the page read it: refresh")
        numbers.append(n)
    task = card_or_open(body)
    text = comment_of(body)
    start, end = time_of(date, body, "start"), time_of(date, body, "end")
    # the card that time has already, with a comment: a task of its own, to keep its comment apart
    cards = model.card_regex()
    if text and task not in (config.UNATTRIBUTED, config.DROP) and any(
            jira.card_of_task(e.task, cards) == task and min(end, e.end) > max(start, e.start)
            for e in (day["entries"][n - 1] for n in numbers)):
        task = f"{task}: {text}"
    try:
        cut = daily.split(day, numbers, start, end, task)
    except ValueError as e:
        raise Invalid(str(e))
    reviewing.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    give_comment(date, built, task, text if task != config.UNATTRIBUTED else "")
    return cut


def card_or_open(body):
    """the card of an answer, as card_of reads it, or `?`: no card yet"""
    if str(body.get("task", "")).strip() == config.UNATTRIBUTED:
        return config.UNATTRIBUTED
    return card_of(body)


def comment(date, built, body):
    """the worklog comment of a task, as `set --comment` sets it: one line; empty, the suggested one
    comes back"""
    day = built["day"]
    task, text = body.get("task"), body.get("comment")
    if not isinstance(text, str) or len(text) > 2000:
        raise Invalid("a comment of 2000 characters at most")
    if task not in {e.task for e in day["entries"]}:
        raise Stale("the day changed since the page read it: refresh")
    daily.correct(day, {}, set(), comments={task: " ".join(text.split())})
    reviewing.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    return 1


def blocker(date, day):
    """why the day can't be sent, as `push` would refuse it: entries without a card, cards Jira
    doesn't know or retired; None when it can"""
    try:
        with contextlib.redirect_stderr(io.StringIO()):  # "Jira not asked": the plan reads Jira anyway
            sync.worklog_lines(argparse.Namespace(date=date), day)
    except SystemExit as e:
        return str(e.code).removeprefix("# ")
    return None


def plan_lines(actions):
    """the plan as the page shows it and sends it back: what changed since is found by comparing"""
    return [{"action": x.action, "card": x.card, "start": x.started.isoformat(), "minutes": x.minutes,
             "comment": x.comment, "id": x.worklog_id} for x in actions]


def tempo_plan(lines):
    """the worklogs to enter in Tempo, as the page shows them and sends them back"""
    return [{"action": "enter", "card": w.card, "start": w.started.isoformat(), "minutes": w.minutes,
             "comment": w.comment, "id": None} for w in lines]


def plan_view(date, built):
    """what a push would do, as `push -n` shows it, from Jira's worklogs as they are now; without
    Jira, the worklogs to enter in Tempo"""
    day, a = built["day"], argparse.Namespace(date=date)
    blocked = blocker(date, day)
    if blocked:
        return {"blocked": blocked}
    if not jira_rest.available():
        lines = sync.worklog_lines(a, day)
        return {"tempo": jira_rest.unavailable(), "entered": bool(day.get("entered")),
                "plan": tempo_plan(lines)}
    return {"plan": plan_lines(sync.push_plan(a, day, jira_rest.Client()))}


def push_day(date, built, body):
    """sends the plan the page showed, as `push` does, once it's still the plan: Jira or the day
    may have changed since. Returns how many worklogs it added, updated or deleted"""
    day, a = built["day"], argparse.Namespace(date=date)
    if not jira_rest.available():
        raise Invalid(jira_rest.unavailable())
    blocked = blocker(date, day)
    if blocked:
        raise Invalid(blocked)
    client = jira_rest.Client()
    actions = sync.push_plan(a, day, client)
    if plan_lines(actions) != body.get("plan"):
        raise Stale("Jira or the day changed since the plan was shown: look at it again")
    todo = [x for x in actions if x.action in ("add", "update", "delete")]
    before = {p["id"]: p for p in day["pushed"]}
    try:
        sync.send(date, day, client, actions)
    except SystemExit as e:  # what Jira accepted is kept: the next plan has the rest
        done = sum(1 for p in day["pushed"] if before.get(p["id"]) != p) + len(set(before) - {p["id"] for p in day["pushed"]})
        raise SystemExit(f"{str(e.code).removeprefix('# ')}. {done} of {len(todo)} sent: look at the plan again "
                         "to send the rest")
    return len(todo)


def entered(date, built, body):
    """the worklogs you entered in Tempo by hand, without Jira: the day is handed over"""
    day, a = built["day"], argparse.Namespace(date=date)
    blocked = blocker(date, day)
    if blocked:
        raise Invalid(blocked)
    lines = sync.worklog_lines(a, day)
    if tempo_plan(lines) != body.get("plan"):
        raise Stale("the day changed since the plan was shown: look at it again")
    day["entered"] = sync.snapshot(lines)
    store.save_day(date, day, quiet=True)
    return len(lines)


def undo(date, built, body):
    """takes back a break, so that its stretch is asked about again, or a drop, so that its entry
    comes back as it was"""
    day = built["day"]
    if daily.handed_over(day):
        raise Invalid("this day was handed over: its entries stay as sent, `timelog day --rebuild` builds it again")
    kind, start, end = body.get("kind"), body.get("start"), body.get("end")
    if kind == "break" and [start, end] in day.get("breaks", []):
        day["breaks"].remove([start, end])
    elif kind == "dropped":
        found = next((o for o in day.get("overrides", []) if o["to"] == config.DROP and o["start"] == start
                      and o["end"] == end and o.get("lane") == body.get("lane")), None)
        if found is None:
            raise Stale("the day changed since the page read it: refresh")
        day["overrides"].remove(found)
    else:
        raise Stale("the day changed since the page read it: refresh")
    store.save_day(date, day, quiet=True)
    return 1


def date_of(query):
    """the day asked for, as YYYY-MM-DD: today when left out, never after today"""
    value = query.get("date", [""])[0] or dt.date.today().isoformat()
    try:
        date = dt.date.fromisoformat(value)
    except ValueError:
        raise Invalid(f"{value!r} isn't a date (YYYY-MM-DD)")
    if date > dt.date.today():
        raise Invalid(f"{value} is still to come")
    return date.isoformat()


PAGE_ASSETS = {
    "/assets/app.js": ("app.js", "text/javascript"),
    "/assets/style.css": ("style.css", "text/css"),
}


class Handler(http.server.BaseHTTPRequestHandler):
    built = {}  # the last day built, by date: entry N and question I are the ones the page shows
    lock = threading.Lock()  # one build or change at a time; /api/progress answers meanwhile
    started = None  # when the build or change running now started
    worker = None  # the thread running it, whose step /api/progress tells

    @contextlib.contextmanager
    def busy(self):
        """one build or change at a time, timed for /api/progress"""
        with self.lock:
            Handler.started, Handler.worker = time.monotonic(), threading.get_ident()
            try:
                yield
            finally:
                Handler.started = Handler.worker = None

    def log_message(self, *args):
        pass

    def send(self, status, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def ours(self):
        """the Host is this server's, against DNS rebinding"""
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def day(self, date):
        if date not in self.built:
            self.built.clear()
            self.built[date] = build(date)
        return self.built[date]

    def do_GET(self):
        if not self.ours():
            return self.send(403, {"error": "this page answers on 127.0.0.1 only"})
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        try:
            if url.path == "/":
                return self.send(200, importlib.resources.files("timelog").joinpath("page/index.html").read_bytes(),
                                 "text/html")
            if url.path in PAGE_ASSETS:
                filename, kind = PAGE_ASSETS[url.path]
                asset = importlib.resources.files("timelog").joinpath("page", filename).read_bytes()
                return self.send(200, asset, kind)
            if url.path == "/api/pending":  # not under busy(): the day can be read meanwhile
                return self.send(200, {"days": pending_view()})
            if url.path == "/api/progress":
                started = Handler.started
                return self.send(200, {"busy": started is not None, "doing": style.doing(Handler.worker),
                                       "seconds": round(time.monotonic() - started) if started is not None else 0})
            if url.path == "/api/day":
                date = date_of(query)
                with self.busy():
                    self.built.clear()  # read ActivityWatch again
                    return self.send(200, day_view(date, self.day(date)))
            if url.path == "/api/entry":
                date = date_of(query)
                with self.busy():
                    day, events = self.day(date)["day"], self.day(date)["events"]
                    n = query.get("n", [""])[0]
                    if not n.isdigit() or not 1 <= int(n) <= len(day["entries"]):
                        raise Invalid(f"no entry {n} on {date}")
                    return self.send(200, entry_view(day, events, int(n)))
            if url.path == "/api/search":
                text = query.get("q", [""])[0].strip()
                if not 2 <= len(text) <= 100:
                    raise Invalid("2 to 100 characters to search")
                if not jira_rest.available():
                    return self.send(503, {"error": jira_rest.unavailable()})
                found = jira_rest.find(jira_rest.Client(), text)  # not under busy(): Jira alone, nothing of the day
                return self.send(200, {"cards": [{"task": k, "summary": s, "why": "Jira"} for k, s in found.items()]})
            if url.path == "/api/plan":
                date = date_of(query)
                with self.busy():
                    return self.send(200, plan_view(date, self.day(date)))
            if url.path == "/api/card":
                date = date_of(query)
                with self.busy():
                    day, events = self.day(date)["day"], self.day(date)["events"]
                    task = query.get("task", [""])[0]
                    if task not in {e.task for e in day["entries"]}:
                        raise Invalid(f"no {task!r} on {date}")
                    return self.send(200, card_view(day, events, task))
            if url.path == "/api/settings":
                with self.busy():
                    return self.send(200, settings_view())
            if url.path == "/api/rule-test":
                date = date_of(query)
                with self.busy():
                    index = query.get("index", [""])[0]
                    try:
                        return self.send(200, settings.rule_test(self.day(date)["events"], query.get("regex", [""])[0],
                                                                 int(index) if index.isdigit() else None))
                    except settings.Invalid as e:
                        raise Invalid(str(e))
            if url.path == "/api/row":
                date = date_of(query)
                with self.busy():
                    day, events = self.day(date)["day"], self.day(date)["events"]
                    numbers = query.get("n", [""])[0].split(",")
                    if not all(n.isdigit() and 1 <= int(n) <= len(day["entries"]) for n in numbers):
                        raise Invalid(f"no entries {','.join(numbers)} on {date}")
                    return self.send(200, row_view(day, events, [int(n) for n in numbers]))
            return self.send(404, {"error": f"no {url.path}"})
        except Invalid as e:
            return self.send(400, {"error": str(e)})
        except SystemExit as e:  # ActivityWatch doesn't answer, the config can't be read
            return self.send(503, {"error": str(e.code).removeprefix("# ")})

    def do_POST(self):
        """an answer, from the page itself: another site can make your browser post here, but not
        with its Origin, nor as JSON without asking first"""
        port = self.server.server_address[1]
        if not self.ours() or self.headers.get("Origin") not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            return self.send(403, {"error": "answers come from the page only"})
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.send(415, {"error": "JSON only"})
        path = urllib.parse.urlsplit(self.path).path
        if path not in ACTIONS:
            return self.send(404, {"error": f"no {path}"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            if length > 65536:
                raise Invalid("too long")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise Invalid("a JSON object")
            date = date_of({"date": [str(body.get("date", ""))]})
            with self.busy():
                if date not in self.built:
                    raise Stale("the day changed since the page read it: refresh")
                with style.working("saving"):
                    count = ACTIONS[path](date, self.built[date], body)
                self.built.clear()  # rebuilt with the answer on the next read
            return self.send(200, {"changed": count})
        except Stale as e:
            return self.send(409, {"error": str(e)})
        except (Invalid, json.JSONDecodeError) as e:
            return self.send(400, {"error": str(e)})
        except SystemExit as e:
            return self.send(503, {"error": str(e.code).removeprefix("# ")})

    def refuse(self):
        self.send(405, {"error": "not here"})

    do_PUT = do_PATCH = do_DELETE = refuse


def settings_view():
    try:
        return settings.view()
    except settings.Invalid as e:
        raise Invalid(str(e))


def settings_action(change):
    """a change of the config, as the page asks for it: refused as the other answers are, and the day
    built again with it"""
    def act(date, built, body):
        try:
            return change(body)
        except settings.Invalid as e:
            raise Invalid(str(e))
        except settings.Stale as e:
            raise Stale(str(e))
    return act


ACTIONS = {"/api/settings/cards": settings_action(settings.set_cards),
           "/api/settings/keywords": settings_action(settings.set_keywords),
           "/api/settings/folder": settings_action(settings.set_folder),
           "/api/settings/rule": settings_action(settings.set_rule),
           "/api/settings/default": settings_action(settings.set_default),
           "/api/merge": merge_stretches, "/api/unmerge": unmerge_stretch, "/api/add": add_time, "/api/answer": answer, "/api/answer-many": answer_many, "/api/set": set_entries, "/api/split": split_entry, "/api/undo": undo, "/api/comment": comment,
           "/api/push": push_day, "/api/entered": entered}


def server(port):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    return httpd


def cmd_serve(a):
    try:
        httpd = server(a.port)
    except OSError as e:
        raise SystemExit(f"# port {a.port} is taken ({e.strerror}): try --port")
    url = f"http://127.0.0.1:{httpd.server_address[1]}/" + (f"?date={a.date}" if a.date_given else "")
    print(f"# timelog on {url}, Ctrl+C to stop")
    if not a.no_open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
