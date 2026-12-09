"""The desktop app (desktop/timelog_app.py): what needs no window: when it notifies, its autostart entry, which addresses it keeps"""
import datetime as dt
import json
import os
import sys

import pytest

try:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "desktop"))
    import timelog_app as app
except (ImportError, ValueError):  # no PyGObject, GTK 4, libadwaita or WebKitGTK 6
    pytest.skip("the desktop app needs PyGObject, GTK 4, libadwaita and WebKitGTK 6", allow_module_level=True)

TUESDAY = dt.datetime(2026, 12, 8, 17, 45)
DAY = {"date": "2026-12-08", "questions": [1] * 6, "pushed": False, "worklogs": [{"minutes": 120}, {"minutes": 95}]}
EARLIER = [{"date": "2026-12-07", "label": "Mon 07.12", "logged": 460}]


def said(now=TUESDAY, day=DAY, pending=EARLIER, notified=None, **config):
    out, state = app.due(now, day, pending, notified or {}, {**app.DEFAULTS, **config})
    return [o[0] for o in out], state


def test_it_says_what_is_left_once_for_the_same_state():
    kinds, state = said()
    assert kinds == ["todo", "evening", "pending"]
    assert said(TUESDAY + dt.timedelta(minutes=5), notified=state)[0] == []
    # more stretches, but not 90 minutes after the last time
    assert said(TUESDAY + dt.timedelta(minutes=30), {**DAY, "questions": [1] * 8}, notified=state)[0] == []
    late = TUESDAY + dt.timedelta(minutes=100)  # 19:25: after the hours, so say them wider
    assert said(late, {**DAY, "questions": [1] * 8}, notified=state, hours=["09:00", "23:00"])[0] == ["todo"]


def test_it_is_quiet_out_of_hours_on_weekends_and_when_turned_off():
    assert said(dt.datetime(2026, 12, 12, 17, 45))[0] == []  # a Saturday
    assert said(dt.datetime(2026, 12, 8, 22, 0))[0] == []
    assert said(dt.datetime(2026, 12, 8, 8, 0))[0] == []
    assert said(notify=False)[0] == []


def test_a_sent_day_and_few_stretches_say_nothing():
    assert said(day={**DAY, "pushed": True, "questions": []}, pending=[])[0] == []
    assert said(day={**DAY, "questions": [1] * 4}, pending=[], now=dt.datetime(2026, 12, 8, 11, 0))[0] == []


def test_the_evening_notice_waits_for_the_evening_and_for_worklogs():
    assert "evening" not in said(dt.datetime(2026, 12, 8, 15, 0))[0]
    assert "evening" not in said(day={**DAY, "worklogs": []})[0]
    out, _ = app.due(TUESDAY, DAY, [], {}, app.DEFAULTS)
    assert [o for o in out if o[0] == "evening"][0][2] == "3h35 on 2 cards, to review and send."


def test_a_new_day_starts_with_nothing_said():
    _kinds, state = said()
    assert said(TUESDAY + dt.timedelta(days=1), notified=state)[0] == ["todo", "evening", "pending"]


def test_the_autostart_entry_is_made_and_removed(tmp_path, monkeypatch):
    path = tmp_path / "autostart" / "app.desktop"
    monkeypatch.setattr(app, "AUTOSTART", str(path))
    assert not app.autostart_enabled()
    app.set_autostart(True)
    text = path.read_text()
    assert app.autostart_enabled() and "--background" in text and "X-GNOME-Autostart-enabled=true" in text
    app.set_autostart(False)
    assert not path.exists() and not app.autostart_enabled()
    app.set_autostart(False)  # nothing to remove: no error


def test_a_setting_is_changed_with_the_others_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "STATE_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"hours": ["08:00", "18:00"]}))
    app.set_setting("notify", False)
    assert json.loads((tmp_path / "config.json").read_text()) == {"hours": ["08:00", "18:00"], "notify": False}
    assert app.settings()["hours"] == ["08:00", "18:00"] and app.settings()["notify"] is False
    for key, value in (("nope", True), ("notify", "yes"), ("poll_seconds", True)):
        with pytest.raises(ValueError):
            app.set_setting(key, value)


def test_the_window_keeps_the_servers_pages_and_sends_the_rest_to_the_browser():
    host = app.HOST
    assert app.ours(f"http://{host}/?date=2026-12-08") and app.ours(f"http://localhost:{app.PORT}/")
    assert app.ours("about:blank") and app.ours("data:text/html,x")
    assert not app.ours("https://camptocamp.atlassian.net/browse/ABC-1")
    assert not app.ours(f"http://{host}.evil.example/") and not app.ours("http://127.0.0.1:1/")
    assert not app.ours("file:///etc/passwd")
