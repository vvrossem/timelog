"""What a day's review shows and asks, in the terminal and on the page alike: its rows (a line per
agent session and task, your entries grouped, the stretches with nothing active), what each holds,
the questions for those without a card and the cards likely for them, and the answers applied"""
import datetime as dt
import os
import re
from collections import defaultdict

from . import config
from . import daily
from . import jira
from . import jira_rest
from . import model
from . import questions
from . import review
from . import rules
from . import store
from . import style
from . import sync
from . import timeline


ONE_OFF = re.compile(r"pull request \d+|/pull/\d+|#\d+\b", re.I)  # a PR: a rule for it would never match again


def overlaps(start, end, spans):
    return any(start < b and end > a for a, b in spans)


def apply_answers(a, day, events, answered):
    """the cards you gave to the review's rows: an entry or agent line takes it, a gap becomes a
    manual entry"""
    renames, added, breaks = {}, [], []
    for row, task in answered:
        if row.kind == "gap":
            span = (model.at(a.date, row.start), model.at(a.date, row.end))
            if task == config.DROP:
                breaks.append(span)
            else:
                added.append(model.Entry(task, *span, "manual", ("manual",)))
        else:
            renames.update({i: task for i in row.indices or (row.index,)})
    daily.correct(day, renames, set(), added=added, breaks=breaks)
    saved_then_fetched(a, day, events)  # the cards you gave


def saved_then_fetched(a, day, events):
    """the day saved, then Jira asked about its cards it doesn't know yet: the fetch reads the file"""
    daily.fill_comments(day, events, a.date)
    store.save_day(a.date, day, quiet=True)
    if jira_rest.available() and jira.unknown({e.task for e in day["entries"]}, a.date, model.card_regex()):
        sync.cmd_fetch(a)
        daily.fill_comments(day, events, a.date)
        store.save_day(a.date, day, quiet=True)


def questions_of(date, day, rows, labels, events, late=None):
    """(row, question) for each row to answer, in order of time: your lines and agent sessions
    without a card, and the stretches with nothing active; with `late`, only those within it"""
    entries, out = day["entries"], []
    known = (jira.load(date) or {"known": {}})["known"]
    names = daily.whole_names(events)
    apps = apps_of(events)
    for row, label in zip(rows, labels):
        if row.kind != "gap" and not model.is_unattributed(row.task):
            continue
        line = [entries[i - 1] for i in row.indices or (row.index,)] if row.kind != "gap" else []
        if row.kind == "gap":
            start, end = model.at(date, row.start), model.at(date, row.end)
            spent = end - start
        else:
            start, end = min(e.start for e in line), max(e.end for e in line)
            spent = sum((e.end - e.start for e in line), dt.timedelta())
        if late and not overlaps(start, end, late):
            continue
        if row.kind == "gap":
            kind, sections = "nothing active", what_the_gap_holds(start, end, events, apps)
        else:
            kind = (f"agent {row.session}" if row.kind == "agent"
                    else "call" if any("call" in e.streams for e in line) else "your windows")
            sections = what_it_holds(line, entries, events, apps)
            if row.kind != "agent":
                sections[1:1] = [("cards shown", cards_shown([(e.start, e.end) for e in line], events)),
                                 ("around it", around(start, end, events, apps))]
        name, scopes = piece_scopes(line, events, names)
        out.append((start, row, questions.Question(
            kind, f"{start:%H:%M}-{end:%H:%M} · {daily.fmt(spent)}", sections,
            likely_cards(entries, start, end, known), scopes, row.kind == "gap", name, (start, end))))
    return [(row, q) for _start, row, q in sorted(out, key=lambda x: x[0])]


def piece_scopes(line, events, names=None):
    """(the name of the piece holding most of the line's entries, the rules an answer can become):
    none for a PR, which a rule would never match again"""
    piece = daily.dominant(line, events) if line else None
    names = daily.whole_names(events) if names is None else names
    name = daily.full_name(piece.keys[0], names) if piece and piece.keys else ""
    return name, rules.scopes(piece) if piece and not ONE_OFF.search(f"{piece.text} {name}") else []


def largest_pieces(line, entries, events):
    """(label, time) of the three largest pages, windows and sessions of a line's entries, glances
    left out unless that's all there is, and its prompts"""
    spans, prompts = defaultdict(list), []
    for entry in line:
        pieces, said = daily.entry_spans(entry, entries, events)
        for (_stream, label), held in pieces.items():
            spans[label] += held
        prompts += said
    held = {label: daily.spent(s) for label, s in spans.items()}
    ranked = sorted(((k, v) for k, v in held.items() if v >= dt.timedelta(seconds=1)), key=lambda kv: -kv[1])
    return ([kv for kv in ranked if kv[1] >= timeline.GLANCE] or ranked)[:3], prompts


def spent_of(spent):
    """4 characters: minutes, or seconds under a minute"""
    seconds = round(spent.total_seconds())
    return f"{round(seconds / 60):3}m" if seconds >= 60 else f"{seconds:3}s"


# what an IDE or an agent adds to a prompt (a subagent's report comes as one): not what you wrote
WRAPPED = re.compile(r"<(ide_[a-z_]+|system-reminder|agent-message)\b[^>]*>.*?(?:</\1>|\Z)", re.S)
OPENED = re.compile(r"<ide_opened_file>The user opened the file (\S+)")


def gist(text):
    """a prompt's first line with words in it, without what the IDE or an agent added; else the file
    the IDE says was open"""
    said = re.sub(r"<[^>]+>", " ", WRAPPED.sub(" ", text))
    line = next((line.strip() for line in said.splitlines() if re.search(r"\w", line)), "")
    opened = OPENED.search(text)
    return line or (f"(in {opened.group(1).replace(os.path.expanduser('~'), '~', 1)})" if opened else "")


def prompt_lines(prompts):
    said = [g for g in (gist(p.text) for p in prompts) if g]
    return [style.clip(repr(g), 160) for g in said[:2]]


def apps_of(events):
    """{piece's name: the app it was in longest}, cut-short names made whole too"""
    held = defaultdict(lambda: defaultdict(dt.timedelta))
    for e in events:
        if e.app and e.keys and e.until:
            held[e.keys[0]][model.app_name(e.app)] += e.until - e.when
    names = daily.whole_names(events)
    out = {name: max(apps, key=apps.get) for name, apps in held.items()}
    return out | {daily.full_name(name, names): app for name, app in out.items()}


def names_card(name, card):
    """the name says the card, as a word: ABC-1 isn't in "ABC-12 follow-up" """
    return bool(re.search(rf"\b{re.escape(card)}\b", name))


def app_columns(rows):
    """rows of (head, app, name) as lines, the apps in a column of their own when any has one"""
    width = max((len(app) for _head, app, _name in rows), default=0)
    return [f"{head}  {app:<{width}}  {model.without_app(name, app)}" if width else f"{head}  {name}"
            for head, app, name in rows]


def what_it_holds(line, entries, events, apps=None):
    """[(what was open, its largest pieces, each with its app), (prompts, the first two)]"""
    apps = apps_of(events) if apps is None else apps
    largest, prompts = largest_pieces(line, entries, events)
    return [("what was open", app_columns([(spent_of(spent), apps.get(label, ""), label) for label, spent in largest])),
            ("prompts", prompt_lines(prompts))]


def cards_shown(spans, events, most=4):
    """the cards your windows and tabs showed within the spans, glances too, which give no time: a
    line per page or window that showed them, the longest first, as a mailbox shows many in passing"""
    shown = defaultdict(lambda: defaultdict(dt.timedelta))  # where -> card -> time
    for e in events:
        if not (e.stream.startswith("me ") and e.card and e.until):
            continue
        for a, b in spans:
            overlap = min(e.until, b) - max(e.when, a)
            if overlap > dt.timedelta(0):
                shown[e.keys[0] if e.keys else ""][e.card] += overlap
    shown = {w: {c: t for c, t in cards.items() if t >= dt.timedelta(seconds=1)} for w, cards in shown.items()}
    shown = {w: cards for w, cards in shown.items() if cards}  # not a flash under a second
    places = sorted(shown, key=lambda w: -sum(shown[w].values(), dt.timedelta()))
    width = min(max((len(w) for w in places), default=0), 40)
    out = []
    for where in places:
        cards = sorted(shown[where], key=lambda c: -shown[where][c])
        text = " · ".join((f"{c} " if not names_card(where, c) else "") + spent_of(shown[where][c]).strip()
                          for c in cards[:most])
        more = f" · {len(cards) - most} more" if len(cards) > most else ""
        out.append(f"{style.clip(where, width):<{width}}  {text}{more}")
    return out


def around(start, end, events, apps=None):
    """what you had open just before and just after: once when it's the same, without its card
    when its name says it"""
    apps = apps_of(events) if apps is None else apps
    yours = [e for e in events if e.until and e.until > e.when and (e.stream.startswith("me ") or e.kind == "call")
             and e.kind not in ("presence", "away")]
    slack = dt.timedelta(seconds=30)  # the span's ends are rounded to the minute
    before = max((e for e in yours if e.when < start and e.until <= start + slack), key=lambda e: e.until, default=None)
    after = min((e for e in yours if e.until > end and e.when >= end - slack), key=lambda e: e.when, default=None)
    names = daily.whole_names(events)

    def named(e):
        name = daily.full_name(e.keys[0], names) if e.keys else e.text.split("|")[0]
        app = "call" if e.kind == "call" else model.app_name(e.app) or apps.get(name, "")
        return app, name + (f" ({e.card})" if e.card and not names_card(name, e.card) else "")
    if before and after and named(before)[1] == named(after)[1]:  # the same page, as a tab then a call too
        return app_columns([(f"until {before.until:%H:%M} and from {after.when:%H:%M}", *named(before))])
    return app_columns([(f"{what} {e.until if e is before else e.when:%H:%M}", *named(e))
                    for e, what in ((before, "until"), (after, "from ")) if e])


def what_the_gap_holds(start, end, events, apps=None):
    """[(while it lasted, when you were away from the keyboard), (around it, what you had open just
    before and after), (prompts, those you wrote then)]"""
    away = timeline.merge([(max(e.when, start), min(e.until, end), set()) for e in events
                           if e.kind == "away" and e.until and e.when < end and e.until > start])
    held = sum((b - a for a, b, _ in away), dt.timedelta())
    if held >= end - start - dt.timedelta(minutes=1):
        lasted = ["away from the keyboard the whole time"]
    else:
        lasted = [f"away from the keyboard {a:%H:%M}-{b:%H:%M}" for a, b, _ in away]
        lasted.append(f"{daily.fmt(end - start - held)} with nothing recorded: the computer off, asleep or locked?"
                      if away else "nothing recorded: the computer off, asleep or locked?")
    return [("while it lasted", lasted), ("around it", around(start, end, events, apps)),
            ("prompts", prompt_lines([e for e in events if e.kind == "claude" and start <= e.when < end]))]


def where_of(day, task, events):
    """when a task's time was, and its largest pages, windows and sessions: what its comment is about"""
    line = [e for e in day["entries"] if e.task == task]
    spans = timeline.merge([(e.start, e.end, set()) for e in line], config.JOIN_GAP)
    when = ", ".join(f"{a:%H:%M}-{b:%H:%M}" for a, b, _streams in spans[:3]) + (
        f" and {len(spans) - 3} more" if len(spans) > 3 else "")
    largest, _prompts = largest_pieces(line, day["entries"], events)
    return " · ".join(part for part in (when, ", ".join(style.clip(label, 40) for label, _spent in largest)) if part)


def likely_cards(entries, start, end, known):
    """(task, its Jira summary, why) of the cards you were probably on: the agents working then, the cards just before
    and after, then admin and tooling"""
    found = []
    attributed = [e for e in entries if not model.is_unattributed(e.task) and e.task != config.DROP]
    for e in attributed:
        lane = model.lane_of(e.streams)
        if lane != "you" and e.start < end and e.end > start:
            found.append((e.task, f"{lane} working then"))
    before = max((e for e in attributed if e.end <= start + dt.timedelta(minutes=1)), key=lambda e: e.end, default=None)
    after = min((e for e in attributed if e.start >= end - dt.timedelta(minutes=1)), key=lambda e: e.start,
                default=None)
    found += [(e.task, why) for e, why in ((before, "just before"), (after, "just after")) if e]
    found += [(config.TRACKER.get(k), k.split("_")[0]) for k in ("admin_card", "tooling_card") if config.TRACKER.get(k)]
    out, seen = [], set()
    for task, why in found:
        if task not in seen:
            seen.add(task)
            out.append((task, summary_of(task, known), why))
    return out[:6]


def summary_of(task, known):
    """a task's card's Jira summary, as wide as `summary_width` allows; "" when Jira wasn't asked"""
    summary = known.get(jira.card_of_task(task, model.card_regex()), {}).get("summary", "")
    return style.clip(summary, config.SUMMARY_WIDTH)


def cards_to_offer(date, day):
    """the day's cards, the ones Jira knows and the candidates, admin and tooling, then those of the
    days before"""
    answer = jira.load(date) or {"known": {}, "candidates": {}}
    return ([e.task for e in day["entries"] if not model.is_unattributed(e.task)]
            + list(answer["known"]) + list(answer["candidates"])
            + [config.TRACKER.get(k) for k in ("admin_card", "tooling_card") if config.TRACKER.get(k)]
            + list(recent_cards(date)))


RECENT_DAYS = 14


def recent_cards(date):
    """{card: (the last day before `date` it was logged on, the summary Jira gave it then)} over
    RECENT_DAYS, the latest first; retired cards left out, and the label of a task (`ABC-1: PR
    review`), which named that day's work"""
    cards, out = model.card_regex(), {}
    for back in range(1, RECENT_DAYS + 1):
        when = (dt.date.fromisoformat(date) - dt.timedelta(days=back)).isoformat()
        saved = store.load_day(when)
        if not saved:
            continue
        known = (jira.load(when) or {"known": {}})["known"]
        for e in saved["entries"]:
            card = jira.card_of_task(e.task, cards)
            if model.is_unattributed(e.task) or e.task == config.DROP or card in out or card in config.RETIRED_CARDS:
                continue
            out[card] = (when, known.get(card, {}).get("summary", ""))
    return out


def review_rows(day, gaps, events):
    """the review's rows and what each is made of: a line per agent session and task, then your
    entries grouped per task while less than JOIN_GAP apart (per window for those to answer, per
    call for calls), and the gaps"""
    return labelled(day, named_rows(day, gaps, events))


def labelled(day, named):
    """the rows of named_rows, and their labels: an agent's or a group's own time, then its name"""
    entries, rows, labels = day["entries"], [], []
    for row, name in named:
        indices = row.indices or (row.index,)
        if row.kind == "gap":
            name = review.GAP
        elif row.kind == "agent" or len(indices) > 1:  # its span holds other lines: its own time is its minutes
            name = f"{daily.fmt(dt.timedelta(minutes=sum(daily.minutes(entries[i - 1]) for i in indices)))} {name}".rstrip()
        rows.append(row)
        labels.append(name)
    return rows, labels


def named_rows(day, gaps, events):
    """(row, the name of what most of it is) for the review's rows, as review_rows groups them"""
    entries = day["entries"]

    def name(e):  # what an entry is mostly made of
        held, _prompts = daily.entry_pieces(e, entries, events)
        return "" if e.task.startswith(f"{config.UNATTRIBUTED} ") else held[0][0][1] if held else ""

    sessions = defaultdict(list)  # the agents' entries, per session and task, in order of their first
    groups, open_ = [], {}  # yours: [task, source, [entry numbers], name]
    for i, e in sorted(enumerate(entries, 1), key=lambda ie: ie[1].start):
        lane = model.lane_of(e.streams)
        if lane != "you":
            sessions[(lane.removeprefix("agent "), e.task)].append(i)
            continue
        label = name(e)
        # a call is a row of its own, joined only to the rest of the same call: among your other
        # entries, its time would read as the whole row's
        call = "call" in e.streams and not e.task.startswith(config.MERGED)  # gathered by hand: one row
        key = (e.task, e.source, label if model.is_unattributed(e.task) or call else "", call)
        group = open_.get(key)
        # stretches gathered by hand make one row however far apart they are
        if group and e.source == "auto" and (e.start - entries[group[2][-1] - 1].end <= config.JOIN_GAP
                                             or e.task.startswith(config.MERGED)):
            group[2].append(i)
            if daily.minutes(e) > max(daily.minutes(entries[j - 1]) for j in group[2][:-1]):
                group[3] = label  # named after its largest entry
            continue
        open_[key] = [e.task, e.source, [i], label]
        groups.append(open_[key])
    out = [(review.Row("", "", task, "agent", 0, tuple(indices), session), name(entries[indices[0] - 1]))
           for (session, task), indices in sessions.items()]
    yours = []
    for task, _source, indices, label in groups:
        first, last = entries[indices[0] - 1], entries[indices[-1] - 1]
        yours.append((review.Row(f"{first.start:%H:%M}", f"{last.end:%H:%M}", task, "entry", indices[0],
                                 tuple(indices)), label))
    yours += [(review.Row(f"{g0:%H:%M}", f"{g1:%H:%M}", config.UNATTRIBUTED, "gap", 0), "") for g0, g1 in gaps]
    return out + sorted(yours, key=lambda rl: (rl[0].start, rl[0].index))
