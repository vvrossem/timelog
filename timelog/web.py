"""The day in a browser: `timelog serve` shows the lanes, entries and totals of a day, and asks
about what has no card as the terminal review does, on a page served from this machine only"""
import argparse
import contextlib
import datetime as dt
import http.server
import importlib.resources
import json
import os
import re
import threading
import time
import urllib.parse
import webbrowser

from . import answering
from . import config
from . import daily
from . import jira
from . import jira_rest
from . import model
from . import questions
from . import settings
from . import store
from . import style
from . import sync
from . import views


class Invalid(ValueError):
    pass


class Stale(ValueError):
    """the page shows another build of the day than the server holds"""


class Unavailable(Exception):
    """what the page asks for needs Jira, which isn't set up or doesn't answer"""


CHANGED = "the day changed since the page read it: refresh"


def picked_question(asked, item):
    """the number of the question `item` names by its `question` number and `start`: Stale when the
    day changed since the page read it"""
    i = item.get("question") if isinstance(item, dict) else None
    if not isinstance(i, int) or not 0 <= i < len(asked) or asked[i][1].mark[0].isoformat() != item.get("start"):
        raise Stale(CHANGED)
    return i


def picked_entry(day, item):
    """the number of the entry `item` names by its `n` and `start`: Stale when the day changed since
    the page read it"""
    n = item.get("n") if isinstance(item, dict) else None
    if not isinstance(n, int) or not 1 <= n <= len(day["entries"]) \
            or day["entries"][n - 1].start.isoformat() != item.get("start"):
        raise Stale(CHANGED)
    return n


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
        answering.saved_then_fetched(argparse.Namespace(date=date), built["day"], built["events"])


def answer(date, built, body):
    """applies an answer to question `question`: a card, or `-` (a break for a stretch with nothing
    active, else dropped), with `scope`, the rule it becomes from now on, or none. The questions about
    the same page or window take it too, as in the terminal. Returns how many questions it answered"""
    asked = built["asked"]
    i = picked_question(asked, body)
    row, q = asked[i]
    task = card_of(body)
    text = comment_of(body)
    scope = body.get("scope")
    if scope is not None and (not isinstance(scope, int) or not 0 <= scope < len(q.scopes)
                              or (q.gap and task == config.DROP)):
        raise Invalid("no such scope for this question")
    answered = [(row, task)] + [(r, task) for j, (r, other) in enumerate(asked)
                                if j != i and not other.gap and questions.same_piece(q.name, other.name)]
    answering.apply_answers(argparse.Namespace(date=date), built["day"], built["events"], answered)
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
    answering.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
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
        i = picked_question(asked, item)
        if i not in seen:
            seen.add(i)
            answered.append((asked[i][0], task))
    answering.apply_answers(argparse.Namespace(date=date), built["day"], built["events"], answered)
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
        i = picked_question(asked, item)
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
        answering.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    return len(rows)


def merge_into_row(date, built, body, rows):
    """adds stretches to answer to the card of the rows (`entries`, as /api/set reads them) picked with them: the
    rows must all have the same card. Returns how many stretches it gave it"""
    day = built["day"]
    tasks = set()
    for item in body["entries"]:
        tasks.add(day["entries"][picked_entry(day, item) - 1].task)
    if len(tasks) != 1 or model.is_unattributed(next(iter(tasks))):
        raise Invalid("pick rows of one card to add the stretches to")
    task = next(iter(tasks))
    answering.apply_answers(argparse.Namespace(date=date), day, built["events"], [(row, task) for row in rows])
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
        numbers.append(picked_entry(day, item))
    task = card_of(body)
    text = comment_of(body)
    line = [day["entries"][n - 1] for n in numbers]
    scope, scopes = body.get("scope"), answering.piece_scopes(line, events)[1]
    if scope is not None and (not isinstance(scope, int) or not 0 <= scope < len(scopes) or task == config.DROP):
        raise Invalid("no such scope for these entries")
    if task == config.DROP:
        daily.correct(day, {}, set(numbers))
    else:
        daily.correct(day, {n: task for n in numbers}, set())
    answering.saved_then_fetched(argparse.Namespace(date=date), day, events)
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
        numbers.append(picked_entry(day, item))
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
    answering.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    give_comment(date, built, task, text if task != config.UNATTRIBUTED else "")
    return cut


def resize_entries(date, built, body):
    """makes entries, as `entries` lists them like /api/set does, run from `start` to `end` (HH:MM), as
    daily.resize does. Returns how many minutes it dropped and added"""
    day = built["day"]
    wanted = body.get("entries")
    if not isinstance(wanted, list) or not wanted:
        raise Invalid("no entry")
    numbers = [picked_entry(day, item) for item in wanted]
    start, end = time_of(date, body, "start"), time_of(date, body, "end")
    try:
        dropped, added = daily.resize(day, numbers, start, end)
    except ValueError as e:
        raise Invalid(str(e))
    answering.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    return dropped + added


def card_or_open(body):
    """the card of an answer, as card_of reads it, or `?`: no card yet"""
    if str(body.get("task", "")).strip() == config.UNATTRIBUTED:
        return config.UNATTRIBUTED
    return card_of(body)


def comment(date, built, body):
    """the worklog comment of a task, as `set --comment` sets it: one line; empty, the suggested one
    comes back. With `card` instead of `task`, the card's own: its worklog's whatever its tasks say;
    empty, its tasks' again"""
    day = built["day"]
    task, card, text = body.get("task"), body.get("card"), body.get("comment")
    if not isinstance(text, str) or len(text) > 2000:
        raise Invalid("a comment of 2000 characters at most")
    text = " ".join(text.split())
    if card is not None:
        cards = model.card_regex()
        if card not in {jira.card_of_task(e.task, cards) for e in day["entries"] if not model.is_unattributed(e.task)}:
            raise Stale(CHANGED)
        daily.correct(day, {}, set(), worklog_comments={card: text})
        answering.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
        return 1
    if task not in {e.task for e in day["entries"]}:
        raise Stale(CHANGED)
    daily.correct(day, {}, set(), comments={task: text})
    answering.saved_then_fetched(argparse.Namespace(date=date), day, built["events"])
    return 1


def push_day(date, built, body):
    """sends the plan the page showed, as `push` does, once it's still the plan: Jira or the day
    may have changed since. Returns how many worklogs it added, updated or deleted"""
    day, a = built["day"], argparse.Namespace(date=date)
    if not jira_rest.available():
        raise Invalid(jira_rest.unavailable())
    blocked = views.blocker(date, day)
    if blocked:
        raise Invalid(blocked)
    client = jira_rest.Client()
    actions = sync.push_plan(a, day, client)
    if views.plan_lines(actions) != body.get("plan"):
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
    blocked = views.blocker(date, day)
    if blocked:
        raise Invalid(blocked)
    lines = sync.worklog_lines(a, day)
    if views.tempo_plan(lines) != body.get("plan"):
        raise Stale("the day changed since the plan was shown: look at it again")
    day["entered"] = sync.snapshot(lines)
    store.save_day(date, day, quiet=True)
    return len(lines)


# the day file as it was before each change the page made, per day, the last one last: (before, after,
# what), the file's bytes or None when there was none. Kept while the server runs; a push forgets them,
# since what Jira got can't be taken back
UNDO = {}
NOT_UNDONE = ("/api/settings/", "/api/push", "/api/entered", "/api/revert")


def day_bytes(date):
    try:
        with open(store.day_path(date), "rb") as f:
            return f.read()
    except OSError:
        return None


def revert(date, built, body):
    """puts the day file back as it was before the last change the page made, once it's still as that
    change left it: a change made elsewhere since (the terminal) isn't overwritten. A rule it added stays.
    Returns what it took back, and whether it added a rule, which gives the card again"""
    done = UNDO.get(date)
    if not done:
        raise Invalid("nothing to undo on this day")
    before, after, what, rule = done[-1]
    if day_bytes(date) != after:
        UNDO.pop(date)
        raise Invalid("the day changed elsewhere since: nothing undone")
    store.backup_day(date)
    if before is None:
        os.remove(store.day_path(date))
    else:
        with open(store.day_path(date), "wb") as f:
            f.write(before)
    done.pop()
    return {"what": what, "rule": rule}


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
            raise Stale(CHANGED)
        day["overrides"].remove(found)
    else:
        raise Stale(CHANGED)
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


SCRIPTS = ("core", "chart", "lists", "settings", "panel", "answer", "edit", "details", "main")  # in index.html's order
PAGE_ASSETS = {
    **{f"/assets/{name}.js": (f"{name}.js", "text/javascript") for name in SCRIPTS},
    "/assets/style.css": ("style.css", "text/css"),
}


def progress(query):
    started = Handler.started
    return {"busy": started is not None, "doing": style.doing(Handler.worker),
            "seconds": round(time.monotonic() - started) if started is not None else 0}


def search(query):
    """Jira's cards with the words typed: Jira alone, nothing of the day"""
    text = query.get("q", [""])[0].strip()
    if not 2 <= len(text) <= 100:
        raise Invalid("2 to 100 characters to search")
    if not jira_rest.available():
        raise Unavailable(jira_rest.unavailable())
    found = jira_rest.find(jira_rest.Client(), text)
    return {"cards": [{"task": k, "summary": s, "why": "Jira"} for k, s in found.items()]}


ANSWERED_MEANWHILE = {  # not under busy(): while the day is built or changed
    "/api/pending": lambda query: {"days": views.pending_view()},
    "/api/progress": progress,
    "/api/search": search,
}


def entry_asked(date, built, query):
    day = built["day"]
    n = query.get("n", [""])[0]
    if not n.isdigit() or not 1 <= int(n) <= len(day["entries"]):
        raise Invalid(f"no entry {n} on {date}")
    return views.entry_view(day, built["events"], int(n))


def card_asked(date, built, query):
    day = built["day"]
    task = query.get("task", [""])[0]
    if task not in {e.task for e in day["entries"]}:
        raise Invalid(f"no {task!r} on {date}")
    return views.card_view(day, built["events"], task)


def rule_test(date, built, query):
    index = query.get("index", [""])[0]
    try:
        return settings.rule_test(built["events"], query.get("regex", [""])[0],
                                  int(index) if index.isdigit() else None)
    except settings.Invalid as e:
        raise Invalid(str(e))


def row_asked(date, built, query):
    day = built["day"]
    numbers = query.get("n", [""])[0].split(",")
    if not all(n.isdigit() and 1 <= int(n) <= len(day["entries"]) for n in numbers):
        raise Invalid(f"no entries {','.join(numbers)} on {date}")
    return views.row_view(day, built["events"], [int(n) for n in numbers])


DAY_VIEWS = {  # view(date, the day built, query), under busy()
    "/api/day": lambda date, built, query: {**views.day_view(date, built), "undo": len(UNDO.get(date, []))},
    "/api/entry": entry_asked,
    "/api/plan": lambda date, built, query: views.plan_view(date, built),
    "/api/card": card_asked,
    "/api/rule-test": rule_test,
    "/api/row": row_asked,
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
            self.built[date] = views.build(date)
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
            if url.path in ANSWERED_MEANWHILE:
                return self.send(200, ANSWERED_MEANWHILE[url.path](query))
            if url.path == "/api/settings":
                with self.busy():
                    return self.send(200, settings_view())
            if url.path in DAY_VIEWS:
                date = date_of(query)
                with self.busy():
                    if url.path == "/api/day":
                        self.built.clear()  # read ActivityWatch again
                    return self.send(200, DAY_VIEWS[url.path](date, self.day(date), query))
            return self.send(404, {"error": f"no {url.path}"})
        except Invalid as e:
            return self.send(400, {"error": str(e)})
        except Unavailable as e:
            return self.send(503, {"error": str(e)})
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
                    raise Stale(CHANGED)
                undoable = not path.startswith(NOT_UNDONE)
                before = day_bytes(date)
                with style.working("saving"):
                    count = ACTIONS[path](date, self.built[date], body)
                after = day_bytes(date)
                if path in ("/api/push", "/api/entered"):
                    UNDO.pop(date, None)
                elif undoable and after != before:
                    UNDO.setdefault(date, []).append((before, after, path.removeprefix("/api/"),
                                                      body.get("scope") is not None))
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
           "/api/merge": merge_stretches, "/api/unmerge": unmerge_stretch, "/api/add": add_time, "/api/answer": answer, "/api/answer-many": answer_many, "/api/set": set_entries, "/api/split": split_entry, "/api/resize": resize_entries, "/api/revert": revert, "/api/undo": undo, "/api/comment": comment,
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
