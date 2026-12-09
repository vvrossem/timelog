# timelog desktop app

`timelog serve` in a window of its own: GTK4, libadwaita and WebKitGTK, in plain Python. It shows the page the local
server already gives (nothing of timelog changes), and adds what a browser tab doesn't:

- its own window, icon and entry in the launcher and in Alt+Tab (`io.github.vvrossem.Timelog`);
- one instance: launching it again brings the window back; closing the window keeps the app running (for its notifications),
  Ctrl+Q quits;
- the server started when it doesn't answer (`systemctl --user start timelog-serve` when you have that unit, else `timelog serve`);
- **start at login** with no window (`--background`): the launcher, or a click on a notification, opens it;
- **GNOME notifications** and **a number on the icon**: stretches to answer, the day not sent to Jira, earlier days not sent;
- links out of the page (Jira, GitHub) open in your browser, never in this window;
- the size of the window, its zoom and the page's own settings (theme, panel width) kept;
- Ctrl+R / F5 reload, Ctrl +/-/0 zoom, F12 inspector, Ctrl+Q quit, Ctrl+W close.

Linux only. It uses the system's Python and GTK (Ubuntu 22.04 and 24.04: `python3-gi`, `gir1.2-adw-1`, `gir1.2-webkit-6.0`):
nothing to install with pip. Tried on Ubuntu 24.04 (GNOME 46, Wayland) and Pop!_OS 22.04 (X11); and, in containers under Xvfb
(page loads, window starts, tests pass), on Ubuntu 22.04.5 (libadwaita 1.1.7) and 26.04.1 (GTK 4.22, libadwaita 1.9, WebKitGTK 2.52,
Python 3.14); other desktops not tried. On macOS or Windows, use `timelog serve` in a browser.

## Install
```sh
desktop/install.sh               # ~/.local/bin/timelog-app, the launcher "timelog" and its icon
desktop/install.sh --autostart   # and the start at login
```
`TIMELOG_APP_PORT` and `TIMELOG_APP_UNIT` change the server it uses (5610, `timelog-serve`).

## The number on the icon and the notifications
The app asks the server every 2 minutes (`/api/day` of today, `/api/pending`).
- The icon carries the number of today's stretches to answer (the Unity launcher API, which Ubuntu Dock follows); none when
  there are none. Notifications are alerts only: each is withdrawn after 3 minutes, so they aren't counted as well.
- On weekdays, between 09:00 and 19:00: **N stretches to answer** (from 5, at most every 90 minutes, not again for the same
  number); **the day is not sent to Jira** (once, from 17:30, when it has worklogs); **N earlier days not sent** (once a day).
  Nothing is said while the window is the one you are looking at. A click opens the window.

Settings are in `~/.config/timelog-app/config.json`: `notify`, `badge`, `poll_seconds`, `hours`, `todo_min`,
`todo_every_minutes`, `evening`, `quit_on_close`. In timelog's Settings page, the app also adds an **Application** section
(only inside the app) with the start at login, the notifications, the number on the icon and quit on close. It is a script and
a message handler of a WebKit world of its own, so the page's own scripts can't see or call them.

## Checking it: the control socket and the MCP server
`timelog-app --control` (or `TIMELOG_APP_CONTROL=1`) opens a socket in `$XDG_RUNTIME_DIR` (mode 600, `<name>.sock`) that takes
one JSON line per request: `status`, `eval` (JavaScript in the page), `screenshot`, `goto`, `reload`, `notify`, `badge`, `check`,
`present`, `hide`, `quit`. It can run code in the page, so it is off unless asked for.

`mcp/server.py` is a small MCP server (standard library only) over that socket, for an agent to look at and test the window
as it does a browser: one tool, `timelog_app`, with commands such as `launch` (a test instance with its own id and settings),
`snapshot -i`, `click`, `fill`, `wait --text`, `eval`, `screenshot window`, `notify todo`, `check-notifier <time>`. Register it in
your MCP client: `{"timelog-app": {"command": "python3", "args": ["/path/to/timelog/desktop/mcp/server.py"]}}`. It is development
tooling: the app doesn't need it.

## About the WebKit sandbox
Ubuntu 24.04 restricts the user namespaces that WebKit's sandbox (bubblewrap) needs, for an app without an AppArmor
profile: the web process doesn't start ("bwrap: setting up uid map: Permission denied"). So the app turns the sandbox off
for itself (`WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS`). It only loads the local server's page and sends any other
address to your browser. To keep the sandbox, set `TIMELOG_APP_SANDBOX=1` and give the interpreter an AppArmor profile that
allows `userns` (needs root).

## Tests
`tests/test_desktop.py` covers what doesn't need a window: when the notifier speaks, the autostart entry, which addresses the
window keeps. They are skipped without PyGObject and WebKitGTK. The window itself was tried by hand, and through the control
socket.
