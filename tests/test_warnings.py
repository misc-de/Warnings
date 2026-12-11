# What Warnings does without its window: geo.py (fetching, the place search, warn cells, the
# location through GeoClue, the permission store, the saved files, notifications), nina.py (the
# NINA API) and the check in the background (warnings_watch.py).
#
# Nothing reaches the network or the buses of the host: fetch() is tried against an HTTP server
# of the test on 127.0.0.1, everything above it gets the answers of a fake fetch shaped like the
# services' real ones; the services on the bus are fakes on a private dbus-daemon; the XDG
# folders lie in tmp_path. The window is in test_ui.py.

import http.server
import json
import threading
import warnings
from datetime import datetime, timezone

import pytest
from dbus_helper import PrivateBus

import geo  # noqa: E402
import nina  # noqa: E402
import warnings_watch  # noqa: E402

UTC = timezone.utc


@pytest.fixture(autouse=True)
def xdg(tmp_path, monkeypatch):
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    return tmp_path


class Web:
    """The services as a fake fetch: url prefix -> answer (bytes, a JSON-able value, an
    exception, or a function of the params); records the calls."""

    def __init__(self, monkeypatch):
        self.routes = {}
        self.calls = []
        monkeypatch.setattr(geo, "fetch", self.fetch)

    def fetch(self, url, params=None, timeout=geo.TIMEOUT):
        self.calls.append((url, dict(params or {})))
        for prefix in sorted(self.routes, key=len, reverse=True):
            if url.startswith(prefix):
                answer = self.routes[prefix]
                if callable(answer):
                    answer = answer(params or {})
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        raise geo.FetchError(f"{url}: no route", 404)


@pytest.fixture
def web(monkeypatch):
    return Web(monkeypatch)


# ----- geo: fetching ---------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/missing"):
            self.send_error(404)
            return
        body = (b"not json" if self.path.startswith("/text") else
                json.dumps({"path": self.path, "agent": self.headers["User-Agent"]}).encode())
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_fetch_sends_params_and_its_agent(server):
    data = geo.fetch_json(server + "/x", {"lat": 48.14, "name": "a b"})
    assert data["path"] == "/x?lat=48.14&name=a+b"
    assert data["agent"] == geo.USER_AGENT
    assert geo.fetch(server + "/y").startswith(b"{")


def test_fetch_errors_carry_the_status(server):
    with pytest.raises(geo.FetchError) as e:
        geo.fetch(server + "/missing")
    assert e.value.status == 404
    with pytest.raises(geo.FetchError) as e:
        geo.fetch_json(server + "/text")
    assert e.value.status is None
    with pytest.raises(geo.FetchError) as e:
        geo.fetch("http://127.0.0.1:9/refused", timeout=5)
    assert e.value.status is None
    with pytest.raises(geo.FetchError):
        geo.fetch("no-scheme")


def test_ui_lang_from_the_locale(monkeypatch):
    assert geo.ui_lang() == "en"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    assert geo.ui_lang() == "de"
    monkeypatch.setenv("LANGUAGE", "fr:de")
    assert geo.ui_lang() == "fr"
    monkeypatch.setenv("LANGUAGE", "")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    assert geo.ui_lang() == "de"  # C says nothing, LANG does
    for var in ("LC_ALL", "LANG"):
        monkeypatch.setenv(var, "POSIX")
    assert geo.ui_lang() == "en"


def test_parse_time_and_rounding():
    assert geo.parse_time("2026-12-11T08:24:00Z") == datetime(2026, 12, 11, 8, 24, tzinfo=UTC)
    t = geo.parse_time("2026-12-11T09:24:00+01:00")
    assert t == datetime(2026, 12, 11, 8, 24, tzinfo=UTC)
    assert geo.parse_time("2026-12-11T08:24:00").tzinfo == UTC
    assert geo.parse_time("") is None and geo.parse_time("soon") is None
    assert geo.rounded(48.13743, 11.57549) == (48.14, 11.58)


# ----- geo: places and warn cells ---------------------------------------------------------------

def test_search_places(web):
    web.routes[geo.GEOCODING] = {"results": [
        {"name": "Saarlouis", "latitude": 49.31366, "longitude": 6.75154,
         "admin1": "Saarland", "admin3": "Landkreis Saarlouis", "admin4": "Saarlouis"},
        {"name": "Berlin", "latitude": 52.52, "longitude": 13.41, "admin1": "Berlin"},
        {"name": "Broken", "latitude": "north"},
        {"name": "No position"}]}
    places = geo.search_places(" Saar ", "de")
    assert places == [
        {"name": "Saarlouis", "detail": "Landkreis Saarlouis, Saarland", "lat": 49.31366,
         "lon": 6.75154},
        {"name": "Berlin", "detail": "", "lat": 52.52, "lon": 13.41}]
    assert web.calls[0][1] == {"name": "Saar", "count": 10, "language": "de", "format": "json",
                               "countryCode": "DE"}
    assert geo.search_places("S") == [] and len(web.calls) == 1
    web.routes[geo.GEOCODING] = {"generationtime_ms": 0.1}  # nothing found: no "results"
    assert geo.search_places("Xyzzy") == []


def test_warn_cell_and_district(web):
    web.routes[geo.BRIGHTSKY_ALERTS] = {"alerts": [], "location": {
        "warn_cell_id": 810044115, "name": "Stadt Saarlouis", "district": "Saarlouis",
        "state": "Saarland"}}
    cell = geo.warn_cell(49.31366, 6.75154)
    assert cell == {"cell": 810044115, "name": "Stadt Saarlouis", "district": "Saarlouis",
                    "state": "Saarland"}
    assert web.calls[0][1] == {"lat": 49.31, "lon": 6.75}  # rounded before it leaves
    assert geo.district_ars(cell["cell"]) == "100440000000"
    assert geo.district_ars(711000101) == "110000000000"  # Berlin
    assert geo.district_ars(709162001) == "091620000000"  # München
    assert geo.district_ars(12345) is None and geo.district_ars("8x0044115") is None

    web.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("outside", 404)
    assert geo.warn_cell(48.85, 2.35) is None
    web.routes[geo.BRIGHTSKY_ALERTS] = {"alerts": []}
    assert geo.warn_cell(48.85, 2.35) is None
    web.routes[geo.BRIGHTSKY_ALERTS] = [1, 2]
    assert geo.warn_cell(48.85, 2.35) is None
    web.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("down", 503)
    with pytest.raises(geo.FetchError):
        geo.warn_cell(48.0, 11.0)


# ----- geo: services on a private bus -------------------------------------------------------

class Services:
    """Objects of fake services on the private bus, all on one connection in a thread of its own:
    serve(name, path, xml, handler) where handler(method, args) returns a GLib.Variant, None, or
    raises GLib.Error (sent back as a D-Bus error)."""

    def __init__(self, bus):
        from gi.repository import GLib
        self.bus = bus
        self.calls = []
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        ready = threading.Event()

        def run():
            self.ctx.push_thread_default()
            self.conn = bus.connect()
            ready.set()
            self.loop.run()
            self.ctx.pop_thread_default()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def invoke(self, func):
        done = threading.Event()
        result = []

        def call():
            result.append(func())
            done.set()
            return False

        self.ctx.invoke_full(0, call)
        assert done.wait(10)
        return result[0]

    def register(self, path, xml, handler):
        """Every interface of xml at path, answered by handler(path, method, args)."""
        from gi.repository import Gio, GLib

        def on_call(conn, sender, obj, iface, method, params, invocation):
            self.calls.append((obj, method, params.unpack()))
            try:
                reply = handler(obj, method, params.unpack())
            except GLib.Error as e:
                invocation.return_gerror(e)
                return
            invocation.return_value(reply)

        def register():
            with warnings.catch_warnings():
                # PyGObject prefers register_object_with_closures2, which older ones lack
                warnings.simplefilter("ignore", DeprecationWarning)
                for info in Gio.DBusNodeInfo.new_for_xml(xml).interfaces:
                    self.conn.register_object(path, info, on_call, None, None)

        self.invoke(register)

    def serve(self, name, path, xml, handler):
        """register(), and the bus name."""
        from gi.repository import Gio, GLib
        self.register(path, xml, handler)
        self.invoke(lambda: self.conn.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "RequestName", GLib.Variant("(su)", (name, 0)), GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE, 5000, None))

    def close(self):
        self.invoke(lambda: self.conn.close_sync(None))
        self.loop.quit()
        self.thread.join(10)


@pytest.fixture
def bus(tmp_path):
    b = PrivateBus(tmp_path)
    s = Services(b)
    s.client = b.connect()
    yield s
    s.client.close_sync(None)
    s.close()
    b.close()


PROPS = """<interface name='org.freedesktop.DBus.Properties'>
  <method name='Get'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='out' type='v'/></method>
  <method name='Set'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='in' type='v'/></method></interface>"""


def node(*ifaces):
    return "<node>" + "".join(ifaces) + "</node>"


def dbus_error(text):
    from gi.repository import Gio, GLib
    return GLib.Error.new_literal(Gio.dbus_error_quark(), text, Gio.DBusError.ACCESS_DENIED)


class FakeGeoclue:
    """GeoClue's manager, one client and its location: the location comes after `polls` reads
    of the client's Location; `refuse` makes Start fail (Don't Allow)."""

    def __init__(self, services, polls=2, refuse=False, stop_fails=False):
        from gi.repository import GLib
        self.reads = 0
        self.props = {}
        self.started = self.stopped = False
        G = "org.freedesktop.GeoClue2"
        client = "/org/freedesktop/GeoClue2/Client/1"
        loc = "/org/freedesktop/GeoClue2/Location/1"

        def manager(obj, method, args):
            return GLib.Variant("(o)", (client,))

        def on_client(obj, method, args):
            if method == "Set":
                self.props[args[1]] = args[2]
                return None
            if method == "Start":
                if refuse:
                    raise dbus_error("refused")
                self.started = True
                return None
            if method == "Stop":
                self.stopped = True
                if stop_fails:
                    raise dbus_error("gone")
                return None
            self.reads += 1  # Get Location
            path = loc if self.reads > polls else "/"
            return GLib.Variant("(v)", (GLib.Variant("o", path),))

        def on_location(obj, method, args):
            value = {"Latitude": 48.137, "Longitude": 11.575}[args[1]]
            return GLib.Variant("(v)", (GLib.Variant("d", value),))

        services.serve(G, "/org/freedesktop/GeoClue2/Manager", node(
            f"<interface name='{G}.Manager'><method name='GetClient'>"
            "<arg direction='out' type='o'/></method></interface>"), manager)
        services.register(client, node(PROPS, f"<interface name='{G}.Client'>"
                                              "<method name='Start'/><method name='Stop'/>"
                                              "</interface>"), on_client)
        services.register(loc, node(PROPS), on_location)


def test_locate_waits_for_the_fix(bus):
    fake = FakeGeoclue(bus, polls=2)
    assert geo.locate("de.cais.Test", timeout=5, bus=bus.client, poll=0.01) == (48.137, 11.575)
    assert fake.props["DesktopId"] == "de.cais.Test"
    assert fake.props["RequestedAccuracyLevel"] == geo.CITY
    assert fake.started and fake.stopped and fake.reads == 3


def test_locate_gives_up(bus):
    fake = FakeGeoclue(bus, polls=10 ** 6, stop_fails=True)
    assert geo.locate("de.cais.Test", timeout=0.1, bus=bus.client, poll=0.01) is None
    assert fake.stopped  # also when Stop itself fails


def test_locate_refused_or_without_geoclue(bus):
    assert geo.locate("de.cais.Test", timeout=1, bus=bus.client) is None  # no GeoClue
    fake = FakeGeoclue(bus, refuse=True)
    assert geo.locate("de.cais.Test", timeout=1, bus=bus.client) is None
    assert not fake.started and fake.stopped


def test_locate_without_a_system_bus():
    # conftest points the system bus nowhere
    assert geo.locate("de.cais.Test", timeout=1) is None


def store(bus, entries):
    from gi.repository import GLib

    def lookup(obj, method, args):
        assert args == ("location", "location")
        return GLib.Variant("(a{sas}v)", (entries, GLib.Variant("s", "")))

    bus.serve("org.freedesktop.impl.portal.PermissionStore",
              "/org/freedesktop/impl/portal/PermissionStore", node(
                  "<interface name='org.freedesktop.impl.portal.PermissionStore'>"
                  "<method name='Lookup'><arg direction='in' type='s'/><arg direction='in' "
                  "type='s'/><arg direction='out' type='a{sas}'/><arg direction='out' "
                  "type='v'/></method></interface>"), lookup)


def test_location_allowed_only_with_always_allow(bus):
    assert not geo.location_allowed("de.cais.Warnings", bus=bus.client)  # no store
    store(bus, {"de.cais.Warnings": ["CITY", "0"], "de.cais.Exact": ["EXACT", "0"],
                "de.cais.Denied": ["NONE", "0"], "de.cais.Coarse": ["COUNTRY", "0"],
                "de.cais.Odd": ["SOMEWHERE", "0"], "de.cais.Empty": []})
    assert geo.location_allowed("de.cais.Warnings", bus=bus.client)
    assert geo.location_allowed("de.cais.Exact", bus=bus.client)
    for app in ("de.cais.Denied", "de.cais.Coarse", "de.cais.Odd",
                "de.cais.Empty", "de.cais.Unknown"):
        assert not geo.location_allowed(app, bus=bus.client), app
    assert not geo.location_allowed("de.cais.Warnings")  # session bus points nowhere


def test_notify(bus):
    from gi.repository import GLib
    assert not geo.notify("de.cais.Test", "Test", "T", "B", bus=bus.client)
    bus.serve("org.freedesktop.Notifications", "/org/freedesktop/Notifications", node(
        "<interface name='org.freedesktop.Notifications'><method name='Notify'>"
        + "".join(f"<arg direction='in' type='{t}'/>" for t in
                  ("s", "u", "s", "s", "s", "as", "a{sv}", "i"))
        + "<arg direction='out' type='u'/></method></interface>"),
        lambda obj, method, args: GLib.Variant("(u)", (7,)))
    assert geo.notify("de.cais.Test", "Test", "Title", "Body", 2, bus=bus.client)
    _obj, method, args = bus.calls[-1]
    assert method == "Notify"
    assert args[:6] == ("Test", 0, "de.cais.Test", "Title", "Body", ["default", ""])
    assert args[6] == {"desktop-entry": "de.cais.Test", "urgency": 2}
    assert not geo.notify("de.cais.Test", "Test", "T", "B")  # session bus nowhere


# ----- geo: files -----------------------------------------------------------------------------

def test_files(tmp_path, monkeypatch):
    assert geo.config_dir("app") == tmp_path / "xdg_config_home/app"
    assert geo.state_dir("app") == tmp_path / "xdg_state_home/app"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert geo.config_dir("app") == tmp_path / "home/.config/app"
    assert geo.state_dir("app") == tmp_path / "home/.local/state/app"

    f = tmp_path / "deep/er/file.json"
    assert geo.load(f, {"a": 1}) == {"a": 1}
    geo.save(f, {"ö": [1, 2]})
    assert geo.load(f, {}) == {"ö": [1, 2]}
    assert "ö" in f.read_text()  # readable, not escaped
    assert geo.load(f, []) == []  # of another type than wanted
    f.write_text("{broken")
    assert geo.load(f, {}) == {}
    with pytest.raises(TypeError):
        geo.save(f, {"x": object()})
    assert [p.name for p in f.parent.iterdir()] == ["file.json"]  # no temporary file left


# ----- NINA -----------------------------------------------------------------------------------

def dash_item(id, provider, severity, title, sent, expires=None, msg="Alert", titles=None):
    item = {"id": id, "payload": {"version": 1, "type": "ALERT", "id": id, "hash": "h-" + id,
                                  "data": {"headline": title[:20], "provider": provider,
                                           "severity": severity, "msgType": msg}},
            "i18nTitle": titles if titles is not None else {"de": title},
            "sent": sent, "effective": sent}
    if expires:
        item["expires"] = expires
    return item


NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
DASHBOARD = [
    dash_item("dwdmap.1", "DWD", "Moderate", "Amtliche WARNUNG vor SCHNEEFALL",
              "2026-12-09T00:07:05+01:00", "2026-12-11T18:00:00+01:00",
              titles={"de": "Amtliche WARNUNG vor SCHNEEFALL", "en": "Official WARNING of SNOWFALL"}),
    dash_item("dwdmap.2", "DWD", "Severe", "Amtliche UNWETTERWARNUNG vor STARKEM SCHNEEFALL",
              "2026-12-09T00:07:05+01:00", "2026-12-11T18:00:00+01:00"),
    dash_item("mow.1", "MOWAS", "Minor", "Trinkwasser", "2026-12-10T14:00:00+01:00"),
    dash_item("dwdmap.old", "DWD", "Extreme", "Vorbei", "2026-12-08T00:00:00+01:00",
              "2026-12-10T00:00:00+01:00"),
    {"payload": {}},  # no id
    "junk",
    dash_item("kat.1", "KATWARN", "Severe", "Großbrand", "2026-12-11T06:28:48+01:00",
              titles={}),
]


def test_dashboard_order_and_filter(web):
    web.routes[nina.API + "/dashboard/"] = DASHBOARD
    ws = nina.dashboard("091720000000", "en", now=NOW)
    assert web.calls[0][0] == nina.API + "/dashboard/091720000000.json"
    assert [w["id"] for w in ws] == ["kat.1", "dwdmap.2", "dwdmap.1", "mow.1"]
    assert ws[2]["title"] == "Official WARNING of SNOWFALL"  # in the app's language
    assert ws[1]["title"] == "Amtliche UNWETTERWARNUNG vor STARKEM SCHNEEFALL"  # German else
    assert ws[0]["title"] == "Großbrand"[:20]  # no titles: the headline
    assert ws[0] == {"id": "kat.1", "provider": "KATWARN", "severity": "Severe", "type": "Alert",
                     "title": "Großbrand", "sent": "2026-12-11T06:28:48+01:00",
                     "onset": "2026-12-11T06:28:48+01:00", "expires": None, "hash": "h-kat.1"}
    assert nina.dashboard("091720000000", now=datetime(2026, 12, 12, tzinfo=UTC))[0]["id"] \
        == "kat.1"
    web.routes[nina.API + "/dashboard/"] = {"error": "x"}
    with pytest.raises(geo.FetchError):
        nina.dashboard("091720000000")


def test_severity_rank():
    assert nina.severity_rank("extreme") == 4 and nina.severity_rank("Minor") == 1
    assert nina.severity_rank("whatever") == 0 and nina.severity_rank(None) == 0


def test_text_from_html():
    assert nina.text("A<br/>B<br>C<BR />D") == "A\nB\nC\nD"
    assert nina.text("<p>One</p><p>Two &amp; <b>three</b></p>") == "One\n\nTwo & three"
    assert nina.text("x  \t\n\n\n\n\ny") == "x\n\ny"
    assert nina.text(None) == "" and nina.text("") == ""


INFOS = [{"language": "de-DE", "headline": "Deutsch"}, {"language": "de-LS", "headline": "Leicht"},
         {"language": "en", "headline": "English"}, {"language": "fr", "headline": "Français"}]


def test_pick_info():
    assert nina.pick_info(INFOS, "fr")["headline"] == "Français"
    assert nina.pick_info(INFOS, "it")["headline"] == "English"
    assert nina.pick_info(INFOS, "de")["headline"] == "Deutsch"  # not the easy language
    assert nina.pick_info(INFOS[:2], "it")["headline"] == "Deutsch"
    assert nina.pick_info([{"language": "de"}], "ru") == {"language": "de"}
    assert nina.pick_info([{"language": "xx", "a": 1}], "ru") == {"language": "xx", "a": 1}
    assert nina.pick_info([], "de") == {}


def test_detail(web):
    web.routes[nina.API + "/warnings/"] = {
        "identifier": "mow.1", "sender": "DE-SL", "sent": "2026-09-04T13:05:28+02:00",
        "msgType": "Update", "info": [
            {"language": "de", "event": "Gefahreninformation", "severity": "Minor",
             "headline": "Trinkwasser", "description": "Zeile 1<br/>Zeile 2",
             "instruction": "Abkochen", "web": "https://example.org/info",
             "contact": "Werke<br/>0000", "onset": "2026-09-04T13:05:28+02:00",
             "parameter": [{"valueName": "sender_langname", "value": "Kreis &amp; Stadt"},
                           "junk"],
             "area": [{"areaDesc": "Ort A"}, {"areaDesc": "Ort B"}, "junk"]},
            "junk"]}
    d = nina.detail("mow.1", "en")
    assert web.calls[0][0] == nina.API + "/warnings/mow.1.json"
    assert d == {"id": "mow.1", "headline": "Trinkwasser", "event": "Gefahreninformation",
                 "severity": "Minor", "type": "Update", "sender": "Kreis & Stadt",
                 "sent": "2026-09-04T13:05:28+02:00", "onset": "2026-09-04T13:05:28+02:00",
                 "expires": None, "description": "Zeile 1\nZeile 2", "instruction": "Abkochen",
                 "area": "Ort A, Ort B", "web": "https://example.org/info",
                 "contact": "Werke\n0000"}
    web.routes[nina.API + "/warnings/"] = {"info": [{"language": "de", "web": "javascript:x",
                                                     "senderName": "Deutscher Wetterdienst"}]}
    d = nina.detail("dwd.2")
    assert d["id"] == "dwd.2" and d["web"] == "" and d["sender"] == "Deutscher Wetterdienst"
    assert d["severity"] == "Unknown"
    web.routes[nina.API + "/warnings/"] = ["no"]
    with pytest.raises(geo.FetchError):
        nina.detail("x")


def test_worth_notifying():
    dwd_moderate = {"provider": "DWD", "severity": "Moderate", "type": "Alert"}
    assert nina.worth_notifying(dwd_moderate, "Moderate")
    assert not nina.worth_notifying(dwd_moderate, "Severe")
    assert nina.worth_notifying({"provider": "DWD", "severity": "Minor"}, "Minor")
    assert nina.worth_notifying({"provider": "MOWAS", "severity": "Minor"}, "Extreme")
    assert not nina.worth_notifying({"provider": "MOWAS", "severity": "Severe",
                                     "type": "Cancel"}, "Minor")


# ----- Warnings: the check in the background ----------------------------------------------------

def warnings_config(**cfg):
    full = {"location": False, "notify": True, "weather_level": "Moderate", "places": [
        {"name": "Schönau", "district": "Berchtesgadener Land", "ars": "091720000000"},
        {"name": "Bischofswiesen", "ars": "091720000000"},
        {"name": "Saarlouis", "ars": "100440000000"}]}
    full.update(cfg)
    warnings_watch.save_config(full)
    return full


def test_warnings_config_defaults_and_repair():
    assert warnings_watch.load_config() == warnings_watch.DEFAULTS
    geo.save(warnings_watch.config_path(), {"places": "x", "weather_level": "Loud"})
    cfg = warnings_watch.load_config()
    assert cfg["places"] == [] and cfg["weather_level"] == "Moderate"
    geo.save(warnings_watch.config_path(), {"places": [{"name": "no key"}, "x", {"ars": "1"}],
                                            "weather_level": "Severe"})
    cfg = warnings_watch.load_config()
    assert cfg["places"] == [{"ars": "1"}] and cfg["weather_level"] == "Severe"
    geo.save(warnings_watch.state_path(), {"seen": "x"})
    assert warnings_watch.load_state() == {"seen": {}}


def test_mark_seen_and_districts():
    state = {"seen": {}}
    a, b = {"id": "a"}, {"id": "b"}
    assert warnings_watch.mark_seen(state, "1", [a]) == []  # the first look: all known
    assert warnings_watch.mark_seen(state, "1", [a, b]) == [b]
    assert state["seen"]["1"] == ["a", "b"]
    cfg = warnings_config()
    here = {"name": "", "district": "Saarlouis", "ars": "100440000000"}
    assert warnings_watch.places_by_district(cfg, here) == {
        "091720000000": ["Schönau", "Bischofswiesen"], "100440000000": ["Saarlouis", "Saarlouis"]}
    assert warnings_watch.places_by_district({"places": [{"ars": "9"}]}, None) == {"9": ["9"]}


def test_here_place(web):
    web.routes[geo.BRIGHTSKY_ALERTS] = {"location": {"warn_cell_id": 810044115,
                                                     "name": "Stadt Saarlouis",
                                                     "district": "Saarlouis"}}
    here = warnings_watch.here_place(49.31366, 6.75154)
    assert here["ars"] == "100440000000" and here["name"] == "Stadt Saarlouis"
    assert (here["lat"], here["lon"]) == (49.31, 6.75) and here["time"] > 0
    web.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("outside", 404)
    assert warnings_watch.here_place(48.85, 2.35) is None


def test_refresh_here(web):
    web.routes[geo.BRIGHTSKY_ALERTS] = {"location": {"warn_cell_id": 810044115, "name": "S"}}
    asked = []

    def locate(app, timeout):
        asked.append((app, timeout))
        return (49.3, 6.7)

    cfg = {"location": False}
    state = {"seen": {}}
    assert warnings_watch.refresh_here(cfg, state, 1000, lambda a: True, locate) is None
    cfg = {"location": True}
    # Not allowed for good: no question from the background, no position
    assert warnings_watch.refresh_here(cfg, state, 1000, lambda a: False, locate) is None
    assert asked == []
    here = warnings_watch.refresh_here(cfg, state, 1000, lambda a: True, locate)
    assert here["ars"] == "100440000000" and state["here"] is here
    assert asked == [(warnings_watch.APP_ID, 30)]
    # Within the hour the last one stays
    state["here"]["time"] = 1000
    assert warnings_watch.refresh_here(cfg, state, 1000 + 3599, lambda a: True, locate) is here
    assert len(asked) == 1
    # Older: looked up again; no fix or no cell keeps the last one
    assert warnings_watch.refresh_here(cfg, state, 1000 + 3601, lambda a: True,
                                       lambda a, timeout: None) is here
    web.routes[geo.BRIGHTSKY_ALERTS] = geo.FetchError("down", 503)
    assert warnings_watch.refresh_here(cfg, state, 1000 + 3601, lambda a: True, locate) is here
    state["here"] = "broken"
    assert warnings_watch.refresh_here(cfg, state, 0, lambda a: False, locate) is None


def test_provider_names():
    assert warnings_watch.provider_name("MOWAS") == "Civil Protection"
    assert warnings_watch.provider_name("dwd") == "Weather Service"
    assert warnings_watch.provider_name("LHP") == "Flood Warning"
    assert warnings_watch.provider_name("POLICE") == "Police"
    assert warnings_watch.provider_name("BIWAPP") == "BIWAPP"
    assert warnings_watch.provider_name("Other") == "Other"


class Notes:
    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    def __call__(self, app_id, app_name, title, body, urgency=1):
        self.sent.append((app_id, app_name, title, body, urgency))
        return self.ok


def test_check_notifies_only_of_what_is_new(web):
    warnings_config()
    feeds = {"091720000000": DASHBOARD[:3], "100440000000": []}
    web.routes[nina.API + "/dashboard/"] = lambda p: feeds[web.calls[-1][0].split("/")[-1][:12]]
    notes = Notes()
    assert warnings_watch.check(notify=notes) == 0  # the first look: nothing is new
    state = warnings_watch.load_state()
    assert set(state["seen"]) == {"091720000000", "100440000000"}
    feeds["091720000000"] = DASHBOARD[:3] + [
        dash_item("dwdmap.minor", "DWD", "Minor", "Frost", "2026-12-11T05:00:00+01:00"),
        dash_item("kat.new", "KATWARN", "Extreme", "Großbrand", "2026-12-11T06:00:00+01:00"),
        dash_item("mow.cancel", "MOWAS", "Minor", "Entwarnung", "2026-12-11T06:00:00+01:00",
                  msg="Cancel")]
    feeds["100440000000"] = [dash_item("lhp.1", "LHP", "Unknown", "Hochwasser",
                                       "2026-12-11T05:00:00+01:00")]
    assert warnings_watch.check(notify=notes) == 2
    assert notes.sent == [
        ("de.cais.Warnings", "Warnings", "Großbrand", "Schönau, Bischofswiesen · KATWARN", 2),
        ("de.cais.Warnings", "Warnings", "Hochwasser", "Saarlouis · Flood Warning", 1)]
    assert warnings_watch.check(notify=notes) == 0  # known now


def test_check_without_notifications_or_network(web):
    warnings_config(notify=False)
    notes = Notes()
    assert warnings_watch.check(notify=notes) == 0
    assert web.calls == []
    cfg = warnings_config(places=[{"name": "A", "ars": "1"}])
    warnings_watch.save_state({"seen": {"1": [], "gone": ["x"]}})
    web.routes[nina.API + "/dashboard/"] = geo.FetchError("offline")
    assert warnings_watch.check(notify=notes) == 0
    assert warnings_watch.load_state()["seen"] == {"1": []}  # kept; gone places dropped
    assert cfg["places"]


def test_check_sums_up_many(web):
    warnings_config(places=[{"name": "A", "ars": "1"}])
    warnings_watch.save_state({"seen": {"1": []}})
    web.routes[nina.API + "/dashboard/"] = [
        dash_item(f"mow.{i}", "MOWAS", "Minor", f"W{i}", f"2026-12-11T0{i}:00:00+01:00")
        for i in range(8)]
    notes = Notes(ok=False)
    assert warnings_watch.check(notify=notes) == 0  # the server took none
    assert len(notes.sent) == 6
    assert notes.sent[-1][2:] == ("3 more warnings", "Open the app to see them", 1)
    notes.ok = True
    warnings_watch.save_state({"seen": {"1": []}})
    assert warnings_watch.check(notify=notes) == 6


def test_check_with_the_location(web, monkeypatch):
    warnings_config(location=True, places=[])
    monkeypatch.setattr(geo, "location_allowed", lambda app: True)
    monkeypatch.setattr(geo, "locate", lambda app, timeout: (49.3, 6.7))
    monkeypatch.setattr(warnings_watch, "refresh_here", warnings_watch.refresh_here)
    web.routes[geo.BRIGHTSKY_ALERTS] = {"location": {"warn_cell_id": 810044115, "name": "S"}}
    web.routes[nina.API + "/dashboard/"] = []
    assert warnings_watch.check(now=5000, allowed=lambda a: True,
                                locate=lambda a, timeout: (49.3, 6.7)) == 0
    assert warnings_watch.load_state()["here"]["ars"] == "100440000000"
    assert web.calls[-1][0].endswith("/dashboard/100440000000.json")


def test_watch_main(web, monkeypatch):
    sent = []
    monkeypatch.setattr(warnings_watch, "check", lambda: sent.append(1))
    assert warnings_watch.main() == 0 and sent == [1]


