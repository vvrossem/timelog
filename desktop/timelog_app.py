#!/usr/bin/python3
"""timelog-app: `timelog serve` in a window of its own (GTK4, libadwaita, WebKitGTK).

It shows the page the local server already gives and adds what a browser tab doesn't: its own window and
icon, one instance, the server started when it isn't running, links opened in your browser, the size of the
window and the zoom kept, GNOME notifications (stretches to answer, the day not sent), a start at login
(`--background`: no window until you ask for it), and, for checking it, a control socket (`--control`).
It uses the system's Python and GTK: no dependency to install."""
import base64
import datetime as dt
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

# Ubuntu 24.04 forbids the user namespaces WebKit's sandbox (bubblewrap) needs for an app that has no AppArmor
# profile: its web process would not start. The page is the local server's alone and any other address opens in
# your browser, so the sandbox is left off here, and only here. An AppArmor profile (see README) makes it unneeded.
if not os.environ.get("TIMELOG_APP_SANDBOX"):
    os.environ.setdefault("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS", "1")

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
gi.require_version("JavaScriptCore", "6.0")
from gi.repository import Adw, Gio, GLib, Gtk, WebKit  # noqa: E402
from gi.repository import JavaScriptCore as JSC  # noqa: E402

APP_ID = os.environ.get("TIMELOG_APP_ID", "io.github.vvrossem.Timelog")
PORT = int(os.environ.get("TIMELOG_APP_PORT", "5610"))
HOST = f"127.0.0.1:{PORT}"
URL = f"http://{HOST}/"
UNIT = os.environ.get("TIMELOG_APP_UNIT", "timelog-serve")
NAME = os.environ.get("TIMELOG_APP_NAME", "timelog-app")  # the directories and the socket of this instance
STATE_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), NAME)
DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")), NAME)
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), NAME)
SOCKET = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), f"{NAME}.sock")
ZOOM_STEPS = (0.5, 0.67, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0)

# what notifies, in ~/.config/<name>/config.json
DEFAULTS = {
    "notify": True,
    "badge": True,  # the number of stretches to answer on the app's icon
    "poll_seconds": 120,  # how often the server is asked
    "hours": ["09:00", "19:00"],  # weekdays only, between these times
    "todo_min": 5,  # stretches to answer from which to notify...
    "todo_every_minutes": 90,  # ...at most this often
    "evening": "17:30",  # from then, the day not sent to Jira is notified, once
    "quit_on_close": False,  # closing the window keeps the app (and its notifications) running
}


def listening():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            return True
    except OSError:
        return False


def start_server():
    """True once the server answers: its systemd unit started, else `timelog serve` itself"""
    if listening():
        return True
    subprocess.run(["systemctl", "--user", "start", UNIT], capture_output=True)
    for _ in range(40):
        if listening():
            return True
        time.sleep(0.25)
    try:
        subprocess.Popen(["timelog", "serve", "--no-open", "--port", str(PORT)], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    for _ in range(40):
        if listening():
            return True
        time.sleep(0.25)
    return False


def load_json(name):
    try:
        with open(os.path.join(STATE_DIR, name)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_json(name, data):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, name), "w") as f:
        json.dump(data, f)


def settings():
    return {**DEFAULTS, **load_json("config.json")}


def set_setting(key, value):
    """one setting of config.json changed, the others kept"""
    kind = type(DEFAULTS.get(key))
    if key not in DEFAULTS or not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):  # True is an int
        raise ValueError(f"no such setting: {key}")
    config = load_json("config.json")
    config[key] = value
    save_json("config.json", config)


AUTOSTART = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "autostart", f"{APP_ID}.desktop")
LAUNCHER = os.path.expanduser("~/.local/bin/timelog-app")


def autostart_enabled():
    try:
        with open(AUTOSTART) as f:
            text = f.read()
    except OSError:
        return False
    return "X-GNOME-Autostart-enabled=false" not in text and "Hidden=true" not in text


def set_autostart(on):
    """the start at login: an autostart entry that opens the app with no window (the notifications), or none"""
    if not on:
        try:
            os.unlink(AUTOSTART)
        except OSError:
            pass
        return
    os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
    with open(AUTOSTART, "w") as f:
        f.write(f"[Desktop Entry]\nType=Application\nName=timelog (notifications)\nGenericName=Time tracking\n"
                f"Comment=Review the day and send worklogs to Jira\nExec={LAUNCHER} --background\nIcon={APP_ID}\n"
                f"Terminal=false\nStartupWMClass={APP_ID}\nX-GNOME-Autostart-enabled=true\n"
                f"X-GNOME-Autostart-Delay=10\nNoDisplay=true\n")


def preferences():
    """what the settings section of the page shows"""
    config = settings()
    return {"autostart": autostart_enabled(), "notify": config["notify"], "quit_on_close": config["quit_on_close"]}


def ours(uri):
    parts = urllib.parse.urlsplit(uri or "")
    return parts.scheme in ("http", "about", "data", "blob") and (parts.scheme != "http" or parts.netloc in (HOST, f"localhost:{PORT}"))


def fetch(path):
    with urllib.request.urlopen(URL.rstrip("/") + path, timeout=15) as res:
        return json.load(res)


def hhmm(text):
    hour, minute = text.split(":")
    return dt.time(int(hour), int(minute))


def fmt(minutes):
    return f"{minutes // 60}h{minutes % 60:02d}"


def due(now, day, pending, notified, config):
    """[(id, title, body)] to notify now, and the notified state to keep: `day` is the server's view of today
    (/api/day), `pending` its list of earlier days not sent (/api/pending). A weekday, in hours; stretches to
    answer at most every todo_every_minutes, the day not sent once from the evening, earlier days not sent once a
    day. Nothing is said twice for the same state"""
    state = dict(notified) if notified.get("date") == now.date().isoformat() else {"date": now.date().isoformat()}
    out = []
    start, end = hhmm(config["hours"][0]), hhmm(config["hours"][1])
    if not config["notify"] or now.weekday() > 4 or not start <= now.time() <= end:
        return out, state
    n = len(day.get("questions", []))
    last = dt.datetime.fromisoformat(state["todo_at"]) if state.get("todo_at") else None
    if n >= config["todo_min"] and n != state.get("todo_n") \
            and (last is None or now - last >= dt.timedelta(minutes=config["todo_every_minutes"])):
        out.append(("todo", f"{n} stretches to answer", "Open timelog to give them a card."))
        state.update(todo_at=now.isoformat(), todo_n=n)
    minutes = sum(w["minutes"] for w in day.get("worklogs", []))
    if now.time() >= hhmm(config["evening"]) and not day.get("pushed") and minutes and not state.get("evening"):
        out.append(("evening", "The day is not sent to Jira",
                    f"{fmt(minutes)} on {len(day['worklogs'])} cards, to review and send."))
        state["evening"] = True
    old = [d for d in pending if d.get("date") != day.get("date")]
    if old and not state.get("pending"):
        out.append(("pending", f"{len(old)} earlier day{'s' if len(old) > 1 else ''} not sent",
                    ", ".join(f"{d['label']} {fmt(d['logged'])}" for d in old[:5])))
        state["pending"] = True
    return out, state


class Notifier:
    """asks the server now and then, and notifies what `due` says, in a thread of its own"""

    def __init__(self, app):
        self.app = app
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stop.is_set():
            self.check()
            self.stop.wait(max(30, settings()["poll_seconds"]))

    def check(self, now=None, force=False):
        config = settings()
        try:
            day = fetch("/api/day?date=" + (now or dt.datetime.now()).date().isoformat())
            pending = fetch("/api/pending")["days"]
        except (OSError, ValueError, KeyError):
            return []  # the server isn't there: nothing to say
        GLib.idle_add(self.app.set_badge, len(day.get("questions", [])) if config["badge"] else 0)
        window = self.app.window
        if window is not None and window.is_active() and not force:
            return []  # you are looking at it
        notified = load_json("notified.json")
        sent, state = due(now or dt.datetime.now(), day, pending, notified, config)
        if state != notified:
            save_json("notified.json", state)
        for ident, title, body in sent:
            GLib.idle_add(self.app.notify, ident, title, body)
        return sent


class Control:
    """a socket for checking the app (`--control`): one JSON line in, one out. It can run JavaScript in the page,
    so it is off unless asked for, and only you can reach it (the socket is in your runtime directory, mode 600)"""

    def __init__(self, app):
        self.app = app

    def start(self):
        try:
            os.unlink(SOCKET)
        except OSError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(SOCKET)
        os.chmod(SOCKET, 0o600)
        self.sock.listen(4)
        threading.Thread(target=self.accept, daemon=True).start()

    def stop(self):
        try:
            os.unlink(SOCKET)
        except OSError:
            pass

    def accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        with conn:
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            done, box = threading.Event(), {}

            def reply(result):
                box["result"] = result
                done.set()

            def run():
                try:
                    handler = getattr(self, "c_" + str(json.loads(data).get("cmd", "")).replace("-", "_"), None)
                    if handler is None:
                        reply({"ok": False, "error": "unknown command"})
                    else:
                        handler(json.loads(data), reply)
                except Exception as e:  # noqa: BLE001: told to the caller
                    reply({"ok": False, "error": f"{type(e).__name__}: {e}"})
                return False

            GLib.idle_add(run)
            if not done.wait(30):
                box["result"] = {"ok": False, "error": "no answer in 30 s"}
            conn.sendall(json.dumps(box["result"]).encode() + b"\n")

    def window(self):
        if self.app.window is None:
            self.app.make_window()
        return self.app.window

    def c_status(self, req, reply):
        window = self.app.window
        reply({"ok": True, "app_id": APP_ID, "window": window is not None,
               **({"title": window.get_title(), "visible": window.is_visible(), "active": window.is_active(),
                   "size": list(window.get_default_size()), "maximized": window.is_maximized(),
                   "uri": window.web.get_uri(), "zoom": window.web.get_zoom_level(),
                   "loading": window.web.is_loading()} if window else {})})

    def c_present(self, req, reply):
        self.window().present()
        reply({"ok": True})

    def c_hide(self, req, reply):
        if self.app.window:
            self.app.window.set_visible(False)
        reply({"ok": True})

    def c_quit(self, req, reply):
        reply({"ok": True})
        GLib.timeout_add(200, lambda: self.app.quit() or False)

    def c_reload(self, req, reply):
        self.window().reload()
        reply({"ok": True})

    def c_goto(self, req, reply):
        path = str(req.get("path", ""))
        uri = path if path.startswith("http") else URL.rstrip("/") + "/" + path.lstrip("/")
        self.window().web.load_uri(uri)
        reply({"ok": True, "uri": uri})

    def c_zoom(self, req, reply):
        window = self.window()
        window.web.set_zoom_level(float(req.get("level", 1.0)))
        reply({"ok": True})

    def c_eval(self, req, reply):
        web = self.window().web

        def done(_web, result):
            try:
                value = web.evaluate_javascript_finish(result)
                text = None if value is None or value.is_undefined() else value.to_json(0)
                reply({"ok": True, "value": json.loads(text) if text else None})
            except GLib.Error as e:
                reply({"ok": False, "error": e.message})
        web.evaluate_javascript(str(req.get("js", "")), -1, None, None, None, done)

    def c_screenshot(self, req, reply):
        """`scope` page (the web view) or window (the header bar too); the PNG as base64, or saved to `path`"""
        window = self.window()
        path = req.get("path")

        def finish(texture):
            if path:
                texture.save_to_png(path)
                reply({"ok": True, "path": path, "width": texture.get_width(), "height": texture.get_height()})
            else:
                data = texture.save_to_png_bytes().get_data()
                reply({"ok": True, "png": base64.b64encode(data).decode()})

        if req.get("scope") == "window":
            paintable = Gtk.WidgetPaintable.new(window)
            snapshot = Gtk.Snapshot()
            paintable.snapshot(snapshot, window.get_width(), window.get_height())
            node = snapshot.to_node()
            if node is not None:
                finish(window.get_native().get_renderer().render_texture(node, None))
                return

        def done(web, result):
            try:
                finish(web.get_snapshot_finish(result))
            except GLib.Error as e:
                reply({"ok": False, "error": e.message})
        window.web.get_snapshot(WebKit.SnapshotRegion.VISIBLE, WebKit.SnapshotOptions.NONE, None, done)

    def c_notify(self, req, reply):
        """a notification now, to see it: `kind` todo, evening, pending or test"""
        kind = req.get("kind", "test")
        texts = {"todo": ("6 stretches to answer", "Open timelog to give them a card."),
                 "evening": ("The day is not sent to Jira", "5h35 on 7 cards, to review and send."),
                 "pending": ("2 earlier days not sent", "Mon 07.12 7h40, Fri 04.12 6h15"),
                 "test": ("timelog", "A notification from timelog-app.")}
        if kind not in texts:
            return reply({"ok": False, "error": "todo, evening, pending or test"})
        self.app.notify("test-" + kind, *texts[kind])
        reply({"ok": True})

    def c_badge(self, req, reply):
        """the number on the icon, to see it: `count`"""
        self.app.badge = None
        self.app.set_badge(int(req.get("count", 0)))
        reply({"ok": True})

    def c_check(self, req, reply):
        """what the notifier says now, notifying it: `now` an ISO time to pretend it is. It keeps what it said in
        this instance's own settings directory, as it does for real"""
        sent = self.app.notifier.check(dt.datetime.fromisoformat(req["now"]) if req.get("now") else None, force=True)
        reply({"ok": True, "sent": [list(s) for s in sent]})


class Window(Adw.ApplicationWindow):
    def __init__(self, app, snapshot=None):
        super().__init__(application=app)
        self.state = load_json("state.json")
        self.snapshot = snapshot
        self.set_title("timelog")
        self.set_default_size(self.state.get("width", 1280), self.state.get("height", 860))
        if self.state.get("maximized"):
            self.maximize()
        self.set_hide_on_close(not settings()["quit_on_close"])  # closed, it keeps running for its notifications
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(CACHE_DIR, exist_ok=True)
        session = WebKit.NetworkSession.new(DATA_DIR, CACHE_DIR)  # the page keeps its theme and widths
        # the page's Settings gets an "Application" section from this app: a script and a message handler of a world of
        # their own, so the page's own scripts can neither see nor call them
        self.content = WebKit.UserContentManager()
        self.content.register_script_message_handler_with_reply("timelogApp", WORLD)
        self.content.connect("script-message-with-reply-received::timelogApp", self.on_message)
        self.content.add_script(WebKit.UserScript.new_for_world(
            SETTINGS_JS, WebKit.UserContentInjectedFrames.TOP_FRAME, WebKit.UserScriptInjectionTime.END, WORLD, None, None))
        self.web = WebKit.WebView(network_session=session, user_content_manager=self.content)
        self.web.set_hexpand(True)
        self.web.set_vexpand(True)
        self.web.get_settings().set_enable_developer_extras(True)  # F12
        self.web.set_zoom_level(self.state.get("zoom", 1.0))
        self.web.connect("notify::title", self.on_title)
        self.web.connect("decide-policy", self.on_policy)
        self.web.connect("create", self.on_new_window)
        self.web.connect("load-failed", self.on_failed)
        self.web.connect("load-changed", self.on_loaded)
        bar = Adw.HeaderBar()
        bar.add_css_class("flat")
        reload = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Reload (Ctrl+R)")
        reload.connect("clicked", lambda *_: self.reload())
        bar.pack_start(reload)
        # a vertical box rather than Adw.ToolbarView (libadwaita 1.4): the same, and it runs on libadwaita 1.1 (Ubuntu 22.04)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(bar)
        self.web.set_vexpand(True)
        box.append(self.web)
        self.set_content(box)
        self.connect("close-request", self.on_close)
        self.connect("notify::is-active", lambda *_: self.is_active() and app.withdraw_all())
        keys = Gtk.ShortcutController()
        keys.set_scope(Gtk.ShortcutScope.GLOBAL)
        for trigger, action in (("<Control>r", self.reload), ("F5", self.reload), ("<Control>plus", lambda: self.zoom(1)),
                                ("<Control>equal", lambda: self.zoom(1)), ("<Control>minus", lambda: self.zoom(-1)),
                                ("<Control>0", lambda: self.zoom(0)), ("<Control>q", app.quit), ("<Control>w", self.close),
                                ("F12", self.inspect)):
            keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(trigger),
                                               Gtk.CallbackAction.new(lambda *_a, f=action: f() or True)))
        self.add_controller(keys)
        self.go()

    def go(self):
        """the page, once the server answers: it is started first when it doesn't"""
        self.web.load_html(WAITING, URL)
        threading.Thread(target=self.wait_for_server, daemon=True).start()

    def wait_for_server(self):
        ok = start_server()
        GLib.idle_add(lambda: self.web.load_uri(URL) if ok else self.web.load_html(unavailable(), URL))

    def reload(self):
        if listening():
            self.web.reload()
        else:
            self.go()

    def zoom(self, step):
        now = self.web.get_zoom_level()
        if step == 0:
            level = 1.0
        else:
            nearest = min(range(len(ZOOM_STEPS)), key=lambda i: abs(ZOOM_STEPS[i] - now))
            level = ZOOM_STEPS[max(0, min(len(ZOOM_STEPS) - 1, nearest + step))]
        self.web.set_zoom_level(level)
        self.state["zoom"] = level

    def inspect(self):
        self.web.get_inspector().show()

    def on_message(self, _content, value, reply):
        """the Application section asks for or sets a preference: {"cmd": "get"} or {"cmd": "set", "key", "value"}"""
        try:
            message = json.loads(value.to_json(0))
            if message.get("cmd") == "set":
                if message.get("key") == "autostart":
                    set_autostart(bool(message.get("value")))
                else:
                    set_setting(message.get("key"), message.get("value"))
                    self.set_hide_on_close(not settings()["quit_on_close"])
            answer = {"ok": True, **preferences()}
        except (ValueError, OSError, TypeError) as e:
            answer = {"ok": False, "error": str(e), **preferences()}
        reply.return_value(JSC.Value.new_string(value.get_context(), json.dumps(answer)))
        return True

    def on_title(self, *_):
        self.set_title(self.web.get_title() or "timelog")

    def on_policy(self, _web, decision, kind):
        """a link out of the server's page opens in your browser, not in this window"""
        if kind != WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            return False
        uri = decision.get_navigation_action().get_request().get_uri()
        if ours(uri):
            return False
        decision.ignore()
        self.open_outside(uri)
        return True

    def on_new_window(self, _web, action):
        self.open_outside(action.get_request().get_uri())
        return None

    def open_outside(self, uri):
        if urllib.parse.urlsplit(uri or "").scheme in ("http", "https", "mailto"):
            Gio.AppInfo.launch_default_for_uri(uri, None)

    def on_failed(self, _web, _event, uri, error):
        if ours(uri):
            self.web.load_html(unavailable(), URL)
            return True
        return False

    def on_loaded(self, _web, event):
        # the page's own title: the waiting page has none, and its address gets a ?date= once drawn
        if event == WebKit.LoadEvent.FINISHED and self.snapshot and (self.web.get_title() or "").startswith("timelog"):
            GLib.timeout_add(2500, self.take_snapshot)

    def take_snapshot(self):
        def done(web, result):
            try:
                web.get_snapshot_finish(result).save_to_png(self.snapshot)
            except GLib.Error as e:
                print("snapshot failed:", e.message, file=sys.stderr, flush=True)
            self.get_application().quit()
        self.web.get_snapshot(WebKit.SnapshotRegion.VISIBLE, WebKit.SnapshotOptions.NONE, None, done)
        return False

    def on_close(self, *_):
        width, height = self.get_default_size()
        self.state.update(maximized=self.is_maximized())
        if not self.is_maximized():
            self.state.update(width=width, height=height)
        try:
            save_json("state.json", self.state)
        except OSError:
            pass
        return False


WORLD = "timelog-app"

# added to the page's Settings (its own classes, so it looks like the rest): the app's preferences, which the page
# can't know, in a section that exists only here
SETTINGS_JS = r"""
(() => {
  const ask = (message) => window.webkit.messageHandlers.timelogApp.postMessage(message).then(JSON.parse);
  const ROWS = [
    ["autostart", "Start timelog at login", "No window: only the notifications. The menu or a notification opens it."],
    ["notify", "Notifications", "Stretches to answer, the day not sent to Jira, earlier days not sent."],
    ["badge", "Number on the icon", "The stretches to answer of today, until they are all answered."],
    ["quit_on_close", "Quit when the window is closed", "Off: it keeps running in the background for its notifications."],
  ];
  let building = false;
  const build = async () => {
    const body = document.getElementById("settings-body");
    if (building || !body || document.getElementById("app-settings") || !body.querySelector(".settings-section")) return;
    building = true;
    try {
      let prefs = await ask({cmd: "get"});
      if (document.getElementById("app-settings") || !document.getElementById("settings-body")) return;
      const section = document.createElement("details");
      section.id = "app-settings";
      section.className = "settings-section";
      section.open = true;
      const summary = document.createElement("summary");
      summary.textContent = "Application";
      const intro = document.createElement("p");
      intro.className = "dim";
      intro.textContent = "These belong to the timelog app, not to timelog.";
      section.append(summary, intro);
      const note = document.createElement("div");
      note.className = "error";
      note.setAttribute("role", "alert");
      for (const [key, label, hint] of ROWS) {
        const wrap = document.createElement("div");
        wrap.className = "setting";
        const line = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = key === "quit_on_close" ? prefs[key] : prefs[key];
        box.addEventListener("change", async () => {
          prefs = await ask({cmd: "set", key, value: box.checked});
          box.checked = prefs[key];
          note.textContent = prefs.ok ? "" : prefs.error;
          note.className = prefs.ok ? "dim" : "error";
          if (prefs.ok) note.textContent = "Saved.";
        });
        line.append(box, document.createTextNode(" " + label));
        const hintNode = document.createElement("span");
        hintNode.className = "dim";
        hintNode.textContent = hint;
        wrap.append(line, hintNode);
        section.append(wrap);
      }
      section.append(note);
      body.insertBefore(section, body.firstChild && body.firstChild.className === "saved" ? body.firstChild.nextSibling : body.firstChild);
    } finally {
      building = false;
    }
  };
  new MutationObserver(build).observe(document.documentElement, {childList: true, subtree: true});
})();
"""

STYLE = "body{font:16px system-ui;display:grid;place-items:center;height:100vh;margin:0;color:#555;background:#fafafa}" \
        "@media(prefers-color-scheme:dark){body{background:#222;color:#bbb}}code{background:#8882;padding:2px 6px;border-radius:4px}"
WAITING = f"<!doctype html><meta charset=utf-8><style>{STYLE}</style><p>Starting timelog…</p>"


def unavailable():
    return (f"<!doctype html><meta charset=utf-8><style>{STYLE}</style><div><h2>timelog doesn't answer on {HOST}</h2>"
            f"<p>Try <code>systemctl --user start {UNIT}</code> or <code>timelog serve</code>, then Ctrl+R.</p></div>")


class App(Adw.Application):
    def __init__(self, snapshot=None, background=False, control=False):
        super().__init__(application_id=APP_ID)  # no flags: ApplicationFlags.DEFAULT_FLAGS needs GLib 2.74, Ubuntu 22.04 has 2.72
        self.snapshot = snapshot
        self.background = background  # the first activation: no window, only the notifications
        self.control = Control(self) if control else None
        self.window = None
        self.badge = None
        self.notifier = Notifier(self)

    def do_startup(self):
        Adw.Application.do_startup(self)
        show = Gio.SimpleAction.new("show", None)
        show.connect("activate", lambda *_: self.show())
        self.add_action(show)
        self.hold()  # alive without a window: the notifications
        if self.control:
            self.control.start()
        self.withdraw_all()  # a notification of an earlier run isn't current any more
        if not self.snapshot:
            self.notifier.start()

    def do_shutdown(self):
        self.set_badge(0)
        self.notifier.stop.set()
        if self.control:
            self.control.stop()
        Adw.Application.do_shutdown(self)

    def make_window(self):
        self.window = Window(self, self.snapshot)
        return self.window

    def show(self):
        (self.window or self.make_window()).present()
        self.withdraw_all()

    def set_badge(self, count):
        """the number on the app's icon (Ubuntu Dock and others follow the Unity launcher API), the stretches to
        answer; none when there are none"""
        connection = self.get_dbus_connection()
        if connection is not None and count != self.badge:
            self.badge = count
            connection.emit_signal(
                None, "/com/canonical/unity/launcherentry/1", "com.canonical.Unity.LauncherEntry", "Update",
                GLib.Variant("(sa{sv})", (f"application://{APP_ID}.desktop",
                                          {"count": GLib.Variant("x", count), "count-visible": GLib.Variant("b", count > 0)})))
        return False

    def withdraw_all(self):
        """you are looking at it: its notifications are read, so the badge on the icon goes"""
        for ident in ("todo", "evening", "pending"):
            self.withdraw_notification(ident)

    def do_activate(self):
        if self.background:  # at login: a launch from the menu, or a notification, brings the window
            self.background = False
            return
        self.show()

    def notify(self, ident, title, body):
        note = Gio.Notification.new(title)
        note.set_body(body)
        note.set_icon(Gio.ThemedIcon.new(APP_ID))
        note.set_default_action("app.show")
        self.send_notification(ident, note)
        # an alert, not a list: the number on the icon says what is left to answer, so the notification doesn't stay
        # to be counted as well
        GLib.timeout_add_seconds(180, lambda: self.withdraw_notification(ident) or False)
        return False


def main():
    argv = sys.argv[1:]
    snapshot = argv[argv.index("--snapshot") + 1] if "--snapshot" in argv else None  # a picture of the page, then quit
    control = "--control" in argv or bool(os.environ.get("TIMELOG_APP_CONTROL"))
    Gtk.Window.set_default_icon_name(APP_ID)
    return App(snapshot, background="--background" in argv, control=control).run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
