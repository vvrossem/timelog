"""What the page shows, as JSON: the day with its lanes, rows, cards and questions, what an entry,
a row or a card holds, the days not handed over, and what a push would do"""
import argparse
import contextlib
import datetime as dt
import glob
import io
import os
import threading
from collections import defaultdict

from . import answering
from . import cli
from . import config
from . import daily
from . import jira
from . import jira_rest
from . import model
from . import push
from . import sources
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
        named = answering.named_rows(day, gaps, events)
        rows, labels = answering.labelled(day, named)
        asked = answering.questions_of(date, day, rows, labels, events)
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
    recent = answering.recent_cards(date)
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
                    "comment": sync.task_comment(day, task), "default": task not in day["comments"],
                    "suggested": day.get("defaults", {}).get(task, ""),
                    "replaced": jira.card_of_task(task, model.card_regex()) in day.get("worklog_comments", {}),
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


def given_by_you(day, entry):
    """whether you gave a recorded entry its card: an answer, a card changed or a row lengthened over it"""
    lane = model.lane_of(entry.streams)
    return entry.source == "auto" and any(
        o["to"] == entry.task and o.get("lane", lane) == lane
        and dt.datetime.fromisoformat(o["start"]) < entry.end and entry.start < dt.datetime.fromisoformat(o["end"])
        for o in day.get("overrides", []))


def agents_view(events):
    """per agent lane, the agent, its logo's name and its session's title, which the page shows for
    `agent <session>`"""
    out = {}
    for e in events:
        if model.is_agent_stream(e.stream):
            got = out.setdefault(model.lane_of(e.stream), {"agent": model.agent_name(e.stream),
                                                             "logo": model.agent_provider(e.stream), "title": ""})
            got["title"] = e.title or got["title"]
    return out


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
    own = day.get("worklog_comments", {})
    # a day sent to Jira: what changed since, as the push would see it from what it sent
    plan = push.plan(lines, day["pushed"], None) if day.get("pushed") else []
    sent = {(x.card, x.started): x.action for x in plan}
    tasks = defaultdict(dict)  # a card's tasks, as its worklog gathers them
    for _n, e in shown:
        tasks[jira.card_of_task(e.task, model.card_regex())][e.task] = None
    worklogs = [{"card": w.card, "start": w.started.isoformat(), "minutes": w.minutes, "comment": w.comment,
                 "own": w.card in own, "sent": sent.get((w.card, w.started)), "tasks": list(tasks[w.card])}
                for w in lines]
    total = dt.timedelta(minutes=sum(w.minutes for w in lines))  # the list's total: no `?` worklog
    rows = rows_view(day, built["named"], built["asked"])
    return {
        "date": date,
        "label": daily.short_date(date),
        "today": dt.date.today().isoformat(),
        "bounds": span(*bounds) if bounds else None,
        "lanes": ["you", *agents],
        "agents": agents_view(events),
        "entries": [{**span(e.start, e.end), "n": n, "task": e.task, "minutes": daily.minutes(e),
                     "lane": model.lane_of(e.streams), "kind": kind_of(e), "source": e.source,
                     "given": given_by_you(day, e),
                     "sources": cli.sources_of(e),
                     "comment": daily.comment_of(day, e.task) or "", "default": e.task not in day["comments"]}
                    for n, e in shown],
        "gaps": [{**span(a, b), "question": next((i for i, (_row, q) in enumerate(built["asked"])
                                                  if q.gap and f"{q.mark[0]:%H:%M}" == f"{a:%H:%M}"), None)}
                 for a, b in gaps],  # the review asks from the minute
        "away": [span(a, b) for a, b in strip.away_spans(entries, events)],
        "totals": [{"what": what, "time": time, "about": about}
                   for what, time, about in daily.logged_rows([e for _n, e in shown], total)],
        "worklogs": worklogs,
        "notes": list(notes),
        "pushed": daily.handed_over(day),
        "unsent": sum(1 for x in plan if x.action in ("add", "update", "delete")),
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
        "scopes": [what for what, _rule in answering.piece_scopes([entry], events)[1]],
    }


def row_view(day, events, numbers):
    """what a row's entries hold, as a question shows it, and the rules a card given to them can become"""
    line = [day["entries"][n - 1] for n in numbers]
    _name, scopes = answering.piece_scopes(line, events)
    return {"sections": [{"label": label, "lines": lines}
                         for label, lines in answering.what_it_holds(line, day["entries"], events) if lines],
            "scopes": [what for what, _rule in scopes]}


def card_view(day, events, task):
    """what to write a card's comment from, as `timelog notes` lists it: its PRs and its prompts"""
    prs, prompts = daily.card_refs(events, task, model.card_regex())
    said = list(dict.fromkeys(filter(None, (answering.gist(p) for p in prompts))))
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
            days = sync.pending_days(today)
            PENDING.update({"for": (today.isoformat(), changed), "days": [
                {"date": date, "label": daily.short_date(date), "logged": daily.logged(day) // dt.timedelta(minutes=1),
                 "late": sum((b - a for a, b in late), dt.timedelta()) // dt.timedelta(minutes=1) if late else None}
                for date, day, late in days]})
        return PENDING["days"]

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
