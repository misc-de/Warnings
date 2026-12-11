# The window of Warnings with real GTK 4 widgets. Not collected by the test run itself:
# test_ui.py runs this file in a pytest of its own on a private broadway
# display, with HOME and the XDG folders in its tmp_path.
#
# What is faked: the services (geo.fetch answers as in test_warnings.py), the location
# (geo.locate) and the map's tiles (a closed port). Everything else is real: the pages, rows,
# dialogs and buttons, the saved files, the threads the windows hand their work to.

import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

if os.environ.get("GDK_BACKEND") != "broadway" or "WARNINGS_UI" not in os.environ:
    pytest.skip("runs inside test_ui.py's broadway display", allow_module_level=True)

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402
from test_warnings import Web, dash_item  # noqa: E402

import geo  # noqa: E402
import nina  # noqa: E402
import ui  # noqa: E402
import warnings_app  # noqa: E402
import warnings_watch  # noqa: E402

UTC = timezone.utc
Adw.init()


def spin(until, timeout=10):
    """Run the main context until until() is true."""
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while not until():
        assert time.monotonic() < end, "timed out"
        if not ctx.iteration(False):
            time.sleep(0.002)


def wait(seconds):
    end = time.monotonic() + seconds
    spin(lambda: time.monotonic() >= end)


def close(win):
    """Closing as the window's close button does: close-request, then gone."""
    assert win.emit("close-request") is False
    win.destroy()


def rows(widget, kind=Adw.PreferencesRow):
    """The rows below widget, in order."""
    found = []

    def walk(w):
        if isinstance(w, kind):
            found.append(w)
        child = w.get_first_child()
        while child:
            walk(child)
            child = child.get_next_sibling()

    walk(widget)
    return found


def titles(widget, kind=Adw.PreferencesRow):
    return [r.get_title() for r in rows(widget, kind)]


def find(widget, kind, test=lambda w: True):
    return next(w for w in rows(widget, kind) if test(w))


@pytest.fixture
def web(monkeypatch, tmp_path):
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    w = Web(monkeypatch)
    w.located = []
    w.position = (49.31, 6.75)

    def locate(app_id, timeout=30):
        w.located.append(app_id)
        time.sleep(0.05)
        return w.position

    monkeypatch.setattr(geo, "locate", locate)
    monkeypatch.setattr(geo, "notify", lambda *a, **k: True)
    return w


@pytest.fixture
def app():
    application = Adw.Application(application_id="de.cais.uitest",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert application.register(None)
    yield application
    for win in application.get_windows():
        win.destroy()
    spin(lambda: not application.get_windows())


def ago(**delta):
    """A time relative to now, as the services write it."""
    return (datetime.now(UTC) - timedelta(**delta)).isoformat()


def live_dashboard():
    """NINA's dashboard of a district, in force now: one KATWARN, two of the DWD, one MoWaS."""
    return [
        dash_item("dwd.1", "DWD", "Moderate", "Amtliche WARNUNG vor SCHNEEFALL", ago(days=1),
                  ago(days=-1)),
        dash_item("dwd.2", "DWD", "Severe", "Amtliche UNWETTERWARNUNG vor STARKEM SCHNEEFALL",
                  ago(days=1), ago(days=-1)),
        dash_item("mow.1", "MOWAS", "Minor", "Trinkwasser", ago(hours=2)),
        dash_item("kat.x", "KATWARN", "Extreme", "Großbrand & Rauch", ago(hours=1)),
        dash_item("dwd.old", "DWD", "Extreme", "Vorbei", ago(days=3), ago(days=1)),
    ]


# ===== Warnings ==================================================================================

SAARLOUIS = {"location": {"warn_cell_id": 810044115, "name": "Stadt Saarlouis",
                          "district": "Saarlouis"}}


def places(*names):
    return [{"name": n, "detail": "", "district": "Berchtesgadener Land" if n != "Saarlouis"
             else "Saarlouis", "ars": "100440000000" if n == "Saarlouis" else "091720000000",
             "lat": 47.6, "lon": 12.98} for n in names]


def test_warnings_empty_then_the_location(web, app):
    web.routes[geo.BRIGHTSKY_ALERTS] = SAARLOUIS
    web.routes[nina.API + "/dashboard/"] = []
    win = warnings_app.Window(app)
    assert win.stack.get_visible_child_name() == "empty"
    win.activate_action("win.use-location", None)
    win.refresh()  # while it is looking: not a second time
    assert win.stack.get_visible_child_name() == "list"
    assert titles(win.groups)[0] == "Locating…"
    spin(lambda: "No Warnings" in titles(win.groups))
    group = rows(win.groups, Adw.PreferencesGroup)[0]
    assert group.get_title() == "Current Location" and group.get_description() == "Stadt Saarlouis"
    assert web.located == ["de.cais.Warnings"]
    assert warnings_watch.load_config()["location"] is True
    assert warnings_watch.load_state()["here"]["ars"] == "100440000000"
    # What the window showed counts as known for the check in the background
    assert warnings_watch.load_state()["seen"] == {"100440000000": []}
    # A fresh location is used again without looking it up
    win.refresh()
    assert web.located == ["de.cais.Warnings"]
    win.set_location(True)  # unchanged
    win.set_location(False)
    assert win.stack.get_visible_child_name() == "empty" and win.here is None
    close(win)


def test_warnings_location_not_available(web, app):
    warnings_watch.save_config(dict(warnings_watch.DEFAULTS, location=True))
    web.position = None
    win = warnings_app.Window(app)
    spin(lambda: "Location not available" in titles(win.groups))
    # The last known one stands in while a new one is looked up
    warnings_watch.save_state({"seen": {}, "here": {"name": "Alt", "ars": "100440000000",
                                                    "time": 0}})
    win.state = warnings_watch.load_state()
    web.routes[nina.API + "/dashboard/"] = []
    win.refresh()
    assert win.here["name"] == "Alt"
    spin(lambda: not win.locating and "No Warnings" in titles(win.groups))
    close(win)


def test_warnings_places_and_their_rows(web, app):
    warnings_watch.save_config(dict(warnings_watch.DEFAULTS, places=places("Schönau", "Saarlouis")))
    feed = live_dashboard()
    web.routes[nina.API + "/dashboard/091720000000"] = feed
    web.routes[nina.API + "/dashboard/100440000000"] = geo.FetchError("offline")
    win = warnings_app.Window(app)
    assert titles(win.groups) == ["Loading…", "Loading…"]
    spin(lambda: "Could not load the warnings" in titles(win.groups)
         and "Loading…" not in titles(win.groups))
    t = titles(win.groups)
    assert t == ["Großbrand &amp; Rauch",  # markup escaped
                 "Amtliche UNWETTERWARNUNG vor STARKEM SCHNEEFALL",
                 "Amtliche WARNUNG vor SCHNEEFALL", "Trinkwasser", "Could not load the warnings"]
    subtitles = [r.get_subtitle() for r in rows(win.groups)]
    assert subtitles[0] == "KATWARN · " + warnings_app.format_time(feed[3]["sent"])
    assert subtitles[1] == "Weather Service · " + warnings_app.format_time(feed[1]["sent"])
    assert subtitles[3].startswith("Civil Protection · ")
    groups = rows(win.groups, Adw.PreferencesGroup)
    assert [g.get_title() for g in groups] == ["Schönau", "Saarlouis"]
    assert groups[0].get_description() == "Berchtesgadener Land"
    # The hint to use the location below the places
    assert find(win.groups, Gtk.Button, lambda b: b.get_label() == "Use Current Location")
    # What the window showed counts as known
    assert warnings_watch.load_state()["seen"] == {
        "091720000000": ["kat.x", "dwd.2", "dwd.1", "mow.1"]}
    # The timer and the refresh button look again
    n = len(web.calls)
    assert win.on_timer() is True
    spin(lambda: not win.loading)
    win.refresh_button.emit("clicked")
    spin(lambda: len(web.calls) >= n + 4 and not win.loading)
    close(win)


def test_warnings_remove_and_undo(web, app):
    warnings_watch.save_config(dict(warnings_watch.DEFAULTS, places=places("A", "B")))
    web.routes[nina.API + "/dashboard/"] = []
    win = warnings_app.Window(app)
    remove = [b for b in rows(win.groups, Gtk.Button) if b.get_tooltip_text() == "Remove Place"]
    remove[0].emit("clicked")
    assert [p["name"] for p in warnings_watch.load_config()["places"]] == ["B"]
    win.undo_remove(0, places("A")[0])
    assert [p["name"] for p in warnings_watch.load_config()["places"]] == ["A", "B"]
    close(win)


def test_warnings_add_place(web, app):
    web.routes[geo.GEOCODING] = {"results": [
        {"name": "Saarlouis", "latitude": 49.31366, "longitude": 6.75154, "admin1": "Saarland",
         "admin3": "Landkreis Saarlouis"},
        {"name": "Saarlouis-Düren", "latitude": 49.31, "longitude": 6.67}]}
    web.routes[geo.BRIGHTSKY_ALERTS] = SAARLOUIS
    web.routes[nina.API + "/dashboard/"] = []
    win = warnings_app.Window(app)
    dialog = win.add_place()
    assert dialog.get_title() == "Add Place"
    dialog.entry.set_text("S")
    dialog.search(dialog.serial)  # one letter: no search
    assert not web.calls
    assert not dialog.results.get_visible() and dialog.status.get_label() == "Places in Germany"
    dialog.entry.set_text("Saar")
    dialog.on_search_changed(dialog.entry)
    dialog.entry.set_text("Saarl")  # a second change before the first search ran
    dialog.on_search_changed(dialog.entry)
    spin(lambda: dialog.results.get_visible())
    assert titles(dialog.results) == ["Saarlouis", "Saarlouis-Düren"]
    assert [c[1]["name"] for c in web.calls if c[0] == geo.GEOCODING] == ["Saarl"]
    rows(dialog.results)[0].emit("activated")
    assert dialog.status.get_label() == "Adding…"
    spin(lambda: warnings_watch.load_config()["places"])
    assert warnings_watch.load_config()["places"] == [{
        "name": "Saarlouis", "detail": "Landkreis Saarlouis, Saarland", "district": "Saarlouis",
        "ars": "100440000000", "lat": 49.31, "lon": 6.75}]
    spin(lambda: "No Warnings" in titles(win.groups))
    # The same place again is not added twice
    win.place_added(dict(warnings_watch.load_config()["places"][0]))
    assert len(warnings_watch.load_config()["places"]) == 1

    # Outside Germany, offline, nothing found
    dialog = win.add_place()
    dialog.entry.set_text("Saarl")
    spin(lambda: dialog.results.get_visible())
    web.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("outside", 404)
    rows(dialog.results)[1].emit("activated")
    spin(lambda: dialog.status.get_label() == "Warnings are only available for places in Germany")
    web.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("offline")
    rows(dialog.results)[1].emit("activated")
    spin(lambda: dialog.status.get_label() == "The place could not be added. Is the phone "
                                              "online?")
    assert dialog.results.get_sensitive()
    web.routes[geo.GEOCODING] = {}
    dialog.entry.set_text("Xyzzy")
    spin(lambda: dialog.status.get_label() == "No place found")
    web.routes[geo.GEOCODING] = geo.FetchError("offline")
    dialog.entry.set_text("Xyzz")
    spin(lambda: dialog.status.get_label() == "The search is not available. Is the phone "
                                              "online?")
    # An answer to a text changed since is dropped
    dialog.show_results([{"name": "Old", "detail": "", "lat": 1, "lon": 1}], None, -1)
    assert dialog.status.get_label().startswith("The search")
    dialog.close()
    close(win)


def detail(**changes):
    d = {"identifier": "kat.x", "sent": "2026-12-11T06:28:48+01:00", "info": [{
        "language": "en", "event": "Fire", "severity": "Extreme",
        "headline": "Smoke over the town", "description": "Smoke<br/>everywhere",
        "instruction": "Close windows", "web": "https://example.org", "contact": "Office",
        "onset": "2026-12-11T06:29:00+01:00", "expires": "2026-12-12T06:29:00+01:00",
        "area": [{"areaDesc": "Town"}]}]}
    d["info"][0].update(changes)
    return d


def test_warnings_one_warning(web, app):
    warnings_watch.save_config(dict(warnings_watch.DEFAULTS, places=places("Schönau")))
    web.routes[nina.API + "/dashboard/"] = live_dashboard()[:1]
    web.routes[nina.API + "/warnings/"] = geo.FetchError("offline")
    win = warnings_app.Window(app)
    spin(lambda: titles(win.groups) == ["Amtliche WARNUNG vor SCHNEEFALL"])
    rows(win.groups)[0].emit("activated")
    page = win.nav.get_visible_page()
    assert isinstance(page, warnings_app.WarningPage) and page.get_title() == "Weather Service"
    spin(lambda: page.stack.get_visible_child_name() == "failed")
    d = detail()
    web.routes[nina.API + "/warnings/"] = d
    find(page, Gtk.Button, lambda b: b.get_label() == "Try Again").emit("clicked")
    spin(lambda: page.stack.get_visible_child_name() == "warning")
    labels = [lbl.get_label() for lbl in rows(page, Gtk.Label)]
    for text in ("Extreme", "Fire", "Smoke over the town", "Description", "Smoke\neverywhere",
                 "What to Do", "Close windows", "Contact", "Office"):
        assert text in labels, text
    facts = {r.get_title(): r.get_subtitle() for r in rows(page)}
    info = d["info"][0]
    assert facts["Area"] == "Town"
    assert facts["Issued"] == warnings_app.format_time(d["sent"])
    assert facts["Valid"] == (warnings_app.format_time(info["onset"]) + " until "
                              + warnings_app.format_time(info["expires"]))
    assert find(page, Gtk.Button, lambda b: b.get_label() == "More Information")
    # The event left out where the headline says it; no link without one; no time, no validity
    web.routes[nina.API + "/warnings/"] = detail(headline="Fire in town", web="", expires=None,
                                                 onset=None, severity="Odd", contact="")
    page2 = win.show_warning(dict(win.results["091720000000"][0], provider="MOWAS"))
    assert page2.get_title() == "Civil Protection"
    spin(lambda: page2.stack.get_visible_child_name() == "warning")
    labels = [lbl.get_label() for lbl in rows(page2, Gtk.Label)]
    assert "Fire" not in labels and "Notice" in labels and "Fire in town" in labels
    assert not [b for b in rows(page2, Gtk.Button) if b.get_label() == "More Information"]
    assert "Contact" not in labels
    assert {r.get_title() for r in rows(page2)} >= {"Issued", "Area"}
    assert "Valid" not in {r.get_title() for r in rows(page2)}
    # Only an end: valid from when it was sent
    web.routes[nina.API + "/warnings/"] = detail(onset=None)
    page3 = win.show_warning(win.results["091720000000"][0])
    spin(lambda: page3.stack.get_visible_child_name() == "warning")
    facts = {r.get_title(): r.get_subtitle() for r in rows(page3)}
    assert facts["Valid"].startswith(warnings_app.format_time(d["sent"]) + " until ")
    close(win)


def test_warnings_settings_and_about(web, app):
    warnings_watch.save_config(dict(warnings_watch.DEFAULTS, places=places("A")))
    web.routes[nina.API + "/dashboard/"] = []
    web.routes[geo.BRIGHTSKY_ALERTS] = SAARLOUIS
    win = warnings_app.Window(app)
    dialog = win.show_settings()
    here, notify = rows(dialog, Adw.SwitchRow)
    level = find(dialog, Adw.ComboRow)
    assert level.get_selected() == 1 and level.get_sensitive()
    level.set_selected(2)
    assert warnings_watch.load_config()["weather_level"] == "Severe"
    notify.set_active(False)
    assert not level.get_sensitive() and warnings_watch.load_config()["notify"] is False
    here.set_active(True)
    assert warnings_watch.load_config()["location"] is True
    spin(lambda: not win.locating)
    dialog.close()
    about = win.show_about()
    assert about.get_application_name() == "Warnings"
    about.close()
    close(win)


def test_warnings_helpers():
    assert warnings_app.severity_class("Severe") == "severe"
    assert warnings_app.severity_class("Odd") == "unknown"
    assert warnings_app.severity_name("minor") == "Minor"
    assert warnings_app.format_time(None) == ""
    now = datetime.now().astimezone()
    assert ui.format_time(now) == now.strftime("%H:%M")
    # Another day: with the date, without the padding of %e
    t = ui.format_time(datetime(2026, 1, 5, 12, 3, tzinfo=UTC), now=datetime(2026, 2, 1,
                                                                              tzinfo=UTC))
    assert t.startswith("Jan 5, ")


def test_warnings_application(web, monkeypatch):
    application = warnings_app.App()
    application.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    assert application.register(None)
    application.activate()
    win, = application.get_windows()
    application.activate()
    assert application.get_windows() == [win]
    win.destroy()
    checked = []
    monkeypatch.setattr(warnings_watch, "main", lambda: checked.append(1) or 0)
    assert warnings_app.main(["warnings-de", "--watch"]) == 0 and checked == [1]
    monkeypatch.setattr(warnings_app.App, "run", lambda self, argv: len(argv))
    assert warnings_app.main(["warnings-de", "x"]) == 1
    monkeypatch.setattr(sys, "argv", ["warnings-de"])
    assert warnings_app.main() == 1
