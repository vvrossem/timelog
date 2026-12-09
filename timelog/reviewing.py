"""The review `timelog` runs: the days not pushed yet, then the day, as questions in the terminal or
in your editor, then the push"""
import argparse
import datetime as dt
import os
import shlex
import subprocess
import sys
import tempfile

from . import answering
from . import config
from . import daily
from . import jira
from . import jira_rest
from . import model
from . import questions
from . import review
from . import sources
from . import store
from . import strip
from . import style
from . import sync


def cmd_review(a):
    """the day as questions in the terminal (or in your editor), then sent to Jira if you answer y;
    without a date, the days of the last two weeks not pushed yet are offered first, the oldest first, since an answer only helps the days
    after it"""
    for problem in config.PROBLEMS:
        style.note(f"config: {problem}", "yellow")
    jira_rest.available()  # unlocks the token: a password manager asks now, not in the middle of a day
    if not a.date_given:
        with style.working("checking the last two weeks for days not pushed"):
            days = sync.pending_days(dt.date.fromisoformat(a.date))
        if days:
            fresh = [f"{daily.short_date(date)} ({daily.fmt(daily.logged(day))})" for date, day, late in days if not late]
            since = [f"{daily.short_date(date)} ({daily.fmt(sum((b - e for e, b in late), dt.timedelta()))} since)"
                     for date, _day, late in days if late]
            if fresh:
                style.note(f"not pushed yet: {', '.join(fresh)}", "yellow", "bold")
            if since:
                style.note(f"pushed, with work after the push: {', '.join(since)}", "yellow", "bold")
            if ask(f"Review {'it' if len(days) == 1 else 'them'} first? [Y/n] ", default=True):
                for date, _day, late in days:
                    after = ", only the work after the push" if late else ""
                    print(style.paint(f"\n── {daily.short_date(date)}{after} ──", "bold"))
                    if not review_day(argparse.Namespace(**{**vars(a), "date": date, "late": late})):
                        return
                print(style.paint(f"\n── {daily.short_date(a.date)}, today ──", "bold"))
    review_day(a)


def ask(question, default=False):
    try:
        answer = input(question).strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes") or (default and not answer)


def interactive(a):
    """questions in the terminal, unless --edit or no terminal to ask in"""
    return not getattr(a, "edit", False) and sys.stdin.isatty()


def review_day(a):
    """one day as questions in the terminal, or in your editor, then sent to Jira if you answer y;
    False when you cancelled or stopped"""
    with style.working(f"reading ActivityWatch for {daily.short_date(a.date)}"):
        events = sources.day_events(a.date, model.card_regex())
        day, gaps, _notes = daily.build_day(a.date, events)
    store.save_day(a.date, day, quiet=True)
    if jira_rest.available():  # the cards of the day just built, for their comments and the candidates
        sync.cmd_fetch(a)
        with style.working("looking up the day's PRs on GitHub"):
            daily.fill_comments(day, events, a.date)
    stop = None
    if interactive(a):
        late = getattr(a, "late", None)
        with style.working("preparing the questions"):
            rows, labels = answering.review_rows(day, gaps, events)
            asked = answering.questions_of(a.date, day, rows, labels, events, late)
        completing_cards(a.date, day)
        when = daily.short_date(a.date)

        def day_strip(mark=None, answers=None):
            return strip.lines(when, answered(day["entries"], asked, answers or {}), events, gaps, mark)
        if asked:
            print()
            for line in day_strip():
                print(f"  {line}")
            print(style.paint(f"  {' ' * strip.LABEL}{strip.LEGEND}", "dim"))
        try:
            known = (jira.load(a.date) or {"known": {}})["known"]
            answers, new_rules = questions.ask([q for _row, q in asked], day_strip, lambda t: answering.summary_of(t, known))
        except questions.Stop as s:
            answers, new_rules, stop = s.answers, s.rules, s.reason
        if asked and stop is None:  # the day as you answered it
            print("\n" + style.paint("─── the day as answered " + "─" * (questions.width() - 24), "dim"))
            for line in day_strip(None, answers):
                print(f"  {line}")
        answering.apply_answers(a, day, events, [(row, answers[n]) for n, (row, _q) in enumerate(asked) if n in answers])
        for rule in new_rules:
            daily.add_rule(rule)
        if stop == "quit":
            print("# stopped: your answers are kept, nothing sent")
            return False
        if stop is None and not settled(a, day):
            return True
        if stop is None:
            tasks = {e.task for e in day["entries"] if not late or answering.overlaps(e.start, e.end, late)}
            first = {t: min(e.start for e in day["entries"] if e.task == t) for t in tasks}
            lines = [(t, f"{first[t]:%H:%M}", worklog_time(day, t), daily.comment_of(day, t) or "",
                      answering.where_of(day, t, events))
                     for t in sorted(tasks, key=lambda t: (first[t], t)) if not model.is_unattributed(t)]
            if lines:
                daily.correct(day, {}, set(), comments=questions.ask_comments(
                    lines, sync.worklogs_time(day, {t for t, *_rest in lines})))
            with style.working("looking up the day's PRs on GitHub"):
                daily.fill_comments(day, events, a.date)
            store.save_day(a.date, day, quiet=True)
        else:  # the editor, on the day rebuilt with your answers
            day, gaps, _notes = daily.build_day(a.date, events)
    if stop == "edit" or not interactive(a):
        if not edit_day(a, day, gaps, events):
            return False
    todo = [e for e in day["entries"] if model.is_unattributed(e.task)]
    if todo:
        for e in todo:
            print(f"{e.start:%H:%M}-{e.end:%H:%M} {daily.minutes(e):4}m  {style.task(e.task)}")
        style.note(f"{len(todo)} entries still without a card: run `timelog {daily.short_date(a.date).split()[1]}` "
                   "again once you know", "yellow")
        return True
    print()
    daily.print_logged(day["entries"], sync.worklogs_time(day))
    finish_review(a, day)
    return True


def answered(entries, asked, answers):
    """the entries as the answers so far make them, for the strip: an entry takes its card or is
    dropped, a stretch with nothing active given a card is one"""
    tasks = {}
    added = []
    for n, task in answers.items():
        row, q = asked[n]
        if row.kind == "gap":
            if task != config.DROP:
                added.append(model.Entry(task, *q.mark, "manual", ("manual",)))
            continue
        tasks |= {i: task for i in row.indices or (row.index,)}
    return [e._replace(task=tasks.get(i, e.task)) for i, e in enumerate(entries, 1)
            if tasks.get(i) != config.DROP] + added


def settled(a, day):
    """False when lines are left without a card and you keep them for later: nothing else is asked
    then, since the day can't be pushed; or they're dropped, as when it was something personal"""
    todo = [i for i, e in enumerate(day["entries"], 1) if model.is_unattributed(e.task)]
    if not todo:
        return True
    entries = [day["entries"][i - 1] for i in todo]
    for e in entries:
        print(f"{e.start:%H:%M}-{e.end:%H:%M} {daily.minutes(e):4}m  {style.task(e.task)}")
    spent = daily.fmt(sum((e.end - e.start for e in entries), dt.timedelta()))
    if ask(f"Still without a card, so the day can't be pushed. Drop {'it' if len(todo) == 1 else 'them'} "
           f"({spent}) and go on? [y/N] "):
        daily.correct(day, {}, set(todo))
        store.save_day(a.date, day, quiet=True)
        return True
    style.note(f"run `timelog {daily.short_date(a.date).split()[1]}` again once you know", "yellow")
    return False


def worklog_time(day, task):
    """what Jira gets for a task: its parallel lanes once, rounded"""
    lines = sync.day_worklogs(day, [e for e in day["entries"] if e.task == task], model.card_regex())
    return daily.fmt(dt.timedelta(minutes=sum(w.minutes for w in lines)))


def edit_day(a, day, gaps, events):
    """the day in your editor, its changes applied; False when you cancelled"""
    rows, text = review_file(a.date, day, gaps, events)
    while True:
        edited = edit(text)
        try:
            changes = review.parse(edited, rows)
            break
        except review.Invalid as e:  # back to the editor if you want, with what went wrong on top
            style.note(f"ERROR {e}", "red", "bold")
            if not ask("Back to the editor to fix it? [Y/n] ", default=True):
                changes = None
                break
            text = f"# ERROR {e}\n" + "".join(l + "\n" for l in edited.splitlines() if not l.startswith("# ERROR"))
    if changes is None:
        print("# cancelled: nothing changed")
        return False
    renames, drops, added, comments, keep = changes
    kept = [(tuple(day["entries"][i - 1] for i in indices), task) for indices, task in keep]
    breaks = [(model.at(a.date, s), model.at(a.date, e)) for s, e, task in added if task == config.DROP]
    added = [model.Entry(task, model.at(a.date, s), model.at(a.date, e), "manual", ("manual",))
             for s, e, task in added if task != config.DROP]
    comments = {t: c for t, c in comments.items() if c != daily.comment_of(day, t)}
    daily.correct(day, renames, drops, comments=comments, added=added, breaks=breaks)
    answering.saved_then_fetched(a, day, events)  # cards you gave in the editor
    daily.remember(a.date, kept)
    return True


def completing_cards(date, day):
    """Tab completes cards_to_offer"""
    questions.completing(answering.cards_to_offer(date, day))


def review_file(date, day, gaps, events):
    """the rows of the review file, and its text"""
    entries = day["entries"]
    rows, labels = answering.review_rows(day, gaps, events)
    comments = {t: daily.comment_of(day, t) or "" for t in {e.task for e in entries} if not model.is_unattributed(t)}
    candidates = []
    if any(model.is_unattributed(e.task) for e in entries):
        candidates = sorted((jira.load(date) or {"candidates": {}})["candidates"].items())[:10]
    logged = sum((e.end - e.start for e in entries), dt.timedelta())
    return rows, review.render(date, rows, labels, comments, candidates, daily.fmt(logged), daily.fmt(daily.wall_clock(entries)))


def edit(text):
    """the text once you've edited it in $VISUAL or $EDITOR"""
    with tempfile.NamedTemporaryFile("w", suffix=".timelog", delete=False) as f:
        f.write(text)
    try:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        if subprocess.run([*shlex.split(editor), f.name]).returncode != 0:
            raise SystemExit("# the editor failed: nothing changed")
        with open(f.name) as f2:
            return f2.read()
    finally:
        os.remove(f.name)


def finish_review(a, day):
    """the push plan, sent to Jira once you agree; without Jira, the lines to enter by hand"""
    if jira_rest.unavailable() and jira_rest.FAILED:  # set up, but the token didn't come: try again later
        style.note(f"{jira_rest.unavailable()}. Nothing sent: run `timelog` again once it works", "yellow")
        return
    if not jira_rest.available():
        print("# Jira isn't set up: enter these worklogs in Tempo")
        lines = sync.worklog_lines(a, day)
        sync.print_worklogs(lines)
        if ask("Entered them in Tempo? [y/N] "):  # the day is done: not offered again
            day["entered"] = sync.snapshot(lines)
            store.save_day(a.date, day, quiet=True)
        return
    client = jira_rest.Client()  # one client and one read of Jira: the plan shown is the one sent
    actions = sync.push_plan(a, day, client)
    if not any(x.action in ("add", "update", "delete") for x in actions):
        print("# Jira already has these worklogs")
        return
    print()
    sync.print_plan(actions, a.date)
    if ask("Send them to Jira? [y/N] "):
        sync.send(a.date, day, client, actions)
