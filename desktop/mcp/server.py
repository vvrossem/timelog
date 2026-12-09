#!/usr/bin/python3
"""MCP server to look at and test timelog-app (the GTK/WebKit shell), as browsermcp does for Chrome.

It talks to the app's control socket (the app must run with `--control`: this server can start such a test
instance, with its own id and settings, on the real server's page). One tool, `timelog_app`, takes commands, one
per line, and stops at the first error; screenshots come back as an image and a file. Standard library only."""
import base64
import json
import os
import shlex
import socket
import subprocess
import sys
import time

NAME = os.environ.get("TIMELOG_APP_NAME", "timelog-app-dev")  # the instance driven; the real app has no socket
RUNTIME = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
# started by a gateway, this process may not have the session's environment: systemctl --user and the window need it
os.environ.setdefault("XDG_RUNTIME_DIR", RUNTIME)
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={RUNTIME}/bus")
if os.path.exists(os.path.join(RUNTIME, "wayland-0")):
    os.environ.setdefault("WAYLAND_DISPLAY", "wayland-0")
SHOTS = os.environ.get("TIMELOG_APP_SHOTS", os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "timelog-app"))
HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "timelog_app.py")

HELPERS = r"""
if (!window.__tl || window.__tl.v !== 3) window.__tl = (() => {
  const visible = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const name = (e) => (e.getAttribute('aria-label') || (e.labels && e.labels[0] && e.labels[0].textContent)
    || e.innerText || e.value || e.placeholder || e.title || e.alt || '').replace(/\s+/g, ' ').trim().slice(0, 90);
  const role = (e) => e.getAttribute('role') || ({A: 'link', BUTTON: 'button', SELECT: 'combobox', TEXTAREA: 'textbox', SUMMARY: 'summary',
    H1: 'heading', H2: 'heading', H3: 'heading', INPUT: ({checkbox: 'checkbox', radio: 'radio', time: 'time', date: 'date'})[e.type] || 'textbox'})[e.tagName] || e.tagName.toLowerCase();
  const INTERACTIVE = 'a[href],button,input,select,textarea,summary,[role=button],[role=tab],[role=option],[role=checkbox],[role=combobox],[tabindex]:not([tabindex="-1"])';
  const state = (e) => [e.checked ? 'checked' : '', e.disabled ? 'disabled' : '', e.getAttribute('aria-pressed') === 'true' ? 'pressed' : '',
    e.getAttribute('aria-expanded') === 'true' ? 'expanded' : '', e.tagName === 'DETAILS' && e.open ? 'open' : '',
    ('value' in e && e.tagName !== 'BUTTON' && e.type !== 'checkbox' && e.value) ? 'value=' + JSON.stringify(e.value.slice(0, 60)) : ''].filter(Boolean).join(' ');
  const line = (e, ref) => '- ' + role(e) + ' "' + name(e) + '" ' + state(e) + (ref ? ' [ref=' + ref + ']' : '');
  const api = {
    v: 3,
    snapshot(interactive, root) {
      document.querySelectorAll('[data-tlref]').forEach((e) => e.removeAttribute('data-tlref'));
      const scope = root ? document.querySelector(root) : document.body;
      if (!scope) return 'no element matches ' + root;
      const out = []; let n = 0;
      const want = interactive ? INTERACTIVE : INTERACTIVE + ',h1,h2,h3,[role=status],[role=alert],.error,.saved,details,p.dim';
      for (const e of scope.querySelectorAll(want)) {
        if (!visible(e)) continue;
        e.setAttribute('data-tlref', 'e' + (++n));
        out.push(line(e, 'e' + n));
      }
      return out.join('\n') || '(nothing)';
    },
    pick(target) {
      if (/^e\d+$/.test(target)) { const e = document.querySelector('[data-tlref="' + target + '"]'); if (e) return e; }
      try { const e = document.querySelector(target); if (e && !/^[a-z]+ /i.test(target)) return e; } catch (x) { /* a text */ }
      const low = target.toLowerCase();
      const all = [...document.querySelectorAll(INTERACTIVE + ',label')].filter(visible);
      return all.find((e) => name(e).toLowerCase() === low) || all.find((e) => name(e).toLowerCase().includes(low)) || null;
    },
    click(target) {
      const e = api.pick(target); if (!e) return 'no element for ' + target;
      e.scrollIntoView({block: 'center'}); e.click(); return 'clicked ' + line(e);
    },
    fill(target, text) {
      const e = api.pick(target); if (!e) return 'no element for ' + target;
      e.focus();
      const proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, text);
      e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true}));
      return 'filled ' + line(e);
    },
    set(target, on) {
      const e = api.pick(target); if (!e) return 'no element for ' + target;
      if (e.checked !== on) e.click(); return line(e);
    },
    select(target, value) {
      const e = api.pick(target); if (!e) return 'no element for ' + target;
      const o = [...e.options].find((x) => x.value === value || x.textContent.trim() === value);
      if (!o) return 'no option ' + value + ' in ' + [...e.options].map((x) => x.textContent.trim()).join(' | ');
      e.value = o.value; e.dispatchEvent(new Event('change', {bubbles: true})); return line(e);
    },
    press(key) {
      const e = document.activeElement || document.body;
      for (const type of ['keydown', 'keyup']) e.dispatchEvent(new KeyboardEvent(type, {key, bubbles: true, cancelable: true}));
      return 'pressed ' + key + ' on ' + line(e);
    },
    find(text) {
      const low = text.toLowerCase(), out = [];
      for (const e of document.querySelectorAll('body *')) {
        if (!visible(e) || e.children.length > 3) continue;
        const own = [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ') + ' ' + (e.getAttribute('aria-label') || '') + ' ' + (e.value || '');
        if (own.toLowerCase().includes(low)) out.push(line(e) + ' <' + e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + '>');
        if (out.length >= 25) break;
      }
      return out.join('\n') || 'No match for "' + text + '"';
    },
    text(selector) { const e = selector ? document.querySelector(selector) : document.body; return e ? e.innerText : 'no element matches ' + selector; },
    has(text) { return document.body.innerText.toLowerCase().includes(text.toLowerCase()); },
  };
  return api;
})();
"""


def ask(request, timeout=40):
    path = os.path.join(RUNTIME, f"{NAME}.sock")
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except OSError as e:
        raise RuntimeError(f"the app isn't running with --control ({path}: {e.strerror}): use the command `launch`") from e
    with sock:
        sock.sendall(json.dumps(request).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(1 << 20)
            if not chunk:
                break
            data += chunk
    reply = json.loads(data)
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error", "failed"))
    return reply


def js(call, *args):
    """a helper of the page called with these arguments (JSON), its string result"""
    code = HELPERS + f"\n__tl.{call}(" + ", ".join(json.dumps(a) for a in args) + ")"
    return ask({"cmd": "eval", "js": code})["value"]


def launch(rest):
    port = rest[rest.index("--port") + 1] if "--port" in rest else "5610"
    subprocess.run(["systemctl", "--user", "stop", f"{NAME}"], capture_output=True)
    env = [f"--setenv={k}={v}" for k, v in (("WAYLAND_DISPLAY", os.environ.get("WAYLAND_DISPLAY", "wayland-0")),
           ("XDG_RUNTIME_DIR", RUNTIME), ("TIMELOG_APP_ID", "io.github.vvrossem.Timelog.Dev"), ("TIMELOG_APP_NAME", NAME),
           ("TIMELOG_APP_CONTROL", "1"), ("TIMELOG_APP_PORT", port))]
    done = subprocess.run(["systemd-run", "--user", "--collect", f"--unit={NAME}", *env, "python3", APP],
                          capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "systemd-run failed")
    for _ in range(60):
        if os.path.exists(os.path.join(RUNTIME, f"{NAME}.sock")):
            time.sleep(0.5)
            return f"started the test instance {NAME} (port {port})"
        time.sleep(0.25)
    raise RuntimeError("the test instance didn't open its socket")


def screenshot(rest):
    scope = "window" if "window" in rest else "page"
    paths = [r for r in rest if r.endswith(".png")]
    path = paths[0] if paths else os.path.join(SHOTS, f"{NAME}-{scope}.png")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    reply = ask({"cmd": "screenshot", "scope": scope, "path": path})
    return f"saved {path} ({reply['width']}x{reply['height']}, {scope})", path


def wait(rest):
    if rest and rest[0] == "--text":
        text, until = rest[1], time.time() + float(rest[2] if len(rest) > 2 else 10)
        while time.time() < until:
            if js("has", text):
                return f"found \"{text}\""
            time.sleep(0.3)
        raise RuntimeError(f"\"{text}\" didn't show")
    time.sleep(min(float(rest[0]) / 1000, 20))
    return f"waited {rest[0]} ms"


def run_line(line, images):
    words = shlex.split(line)
    if not words:
        return None
    cmd, rest = words[0], words[1:]
    if cmd == "status":
        return json.dumps({k: v for k, v in ask({"cmd": "status"}).items() if k != "ok"})
    if cmd == "launch":
        return launch(rest)
    if cmd in ("quit", "present", "hide", "reload"):
        ask({"cmd": cmd})
        return f"{cmd} ✓"
    if cmd == "goto":
        return "went to " + ask({"cmd": "goto", "path": rest[0]})["uri"]
    if cmd == "zoom":
        ask({"cmd": "zoom", "level": rest[0]})
        return f"zoom {rest[0]}"
    if cmd == "snapshot":
        interactive = "-i" in rest
        root = next((r for r in rest if r != "-i"), None)
        return js("snapshot", interactive, root)
    if cmd == "find":
        return js("find", rest[0])
    if cmd == "click":
        return js("click", rest[0])
    if cmd == "fill":
        return js("fill", rest[0], rest[1])
    if cmd in ("check", "uncheck"):
        return js("set", rest[0], cmd == "check")
    if cmd == "select":
        return js("select", rest[0], rest[1])
    if cmd == "press":
        return js("press", rest[0])
    if cmd == "text":
        return js("text", rest[0] if rest else None)
    if cmd == "wait":
        return wait(rest)
    if cmd == "eval":
        value = ask({"cmd": "eval", "js": " ".join(rest)})["value"]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if cmd == "screenshot":
        text, path = screenshot(rest)
        with open(path, "rb") as f:
            images.append(base64.b64encode(f.read()).decode())
        return text
    if cmd == "notify":
        ask({"cmd": "notify", "kind": rest[0] if rest else "test"})
        return "notification sent"
    if cmd == "check-notifier":
        reply = ask({"cmd": "check", **({"now": rest[0]} if rest else {})})
        return json.dumps(reply["sent"], ensure_ascii=False)
    raise RuntimeError(f"unknown command {cmd}")


DOC = """Drives timelog-app, the GTK/WebKit window of timelog, through its control socket. One command per line, stops at the first error:
launch [--port N] (start the test instance with its control socket; the real app has none) | quit | status | reload | present | hide
goto <path> | zoom <level> | snapshot [-i] [<css root>] (elements with refs) | find "<text>" | text [<css>]
click <ref|css|"name"> | fill <ref|css|"name"> "<text>" | check|uncheck <target> | select <target> "<option>" | press <key>
wait <ms> | wait --text "<text>" [seconds] | eval <javascript> | screenshot [window|page] [file.png] (also returned as an image)
notify todo|evening|pending|test (show a notification now) | check-notifier [<ISO time>] (what the notifier would say)"""

TOOLS = [{"name": "timelog_app", "description": DOC,
          "inputSchema": {"type": "object", "properties": {"commands": {"type": "string", "description": "Command lines, one per line"}},
                          "required": ["commands"]}}]


def call(arguments):
    lines, out, images = str(arguments.get("commands", "")).splitlines(), [], []
    error = False
    for line in lines:
        try:
            text = run_line(line, images)
        except Exception as e:  # noqa: BLE001: told to the caller
            out.append(f"✗ {line.strip()} — {e}")
            error = True
            break
        if text is not None:
            out.append(f"✓ {line.strip()}" + (f"\n{text}" if text and "\n" in text or len(text or "") > 60 else f" — {text}" if text else ""))
    content = [{"type": "text", "text": "\n".join(out)}] + [{"type": "image", "data": d, "mimeType": "image/png"} for d in images]
    return {"content": content, "isError": error}


def handle(message):
    method, ident = message.get("method"), message.get("id")
    if method == "initialize":
        return {"protocolVersion": message["params"].get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "timelog-app", "version": "0.1.0"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        params = message["params"]
        if params.get("name") != "timelog_app":
            raise ValueError("unknown tool")
        return call(params.get("arguments") or {})
    if method == "ping":
        return {}
    if ident is None:
        return None  # a notification
    raise ValueError(f"unknown method {method}")


def main():
    for raw in sys.stdin:
        if not raw.strip():
            continue
        message = json.loads(raw)
        try:
            result = handle(message)
        except Exception as e:  # noqa: BLE001
            if message.get("id") is not None:
                print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32603, "message": str(e)}}), flush=True)
            continue
        if message.get("id") is not None:
            print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)


if __name__ == "__main__":
    main()
