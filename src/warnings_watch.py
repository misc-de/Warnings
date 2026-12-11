"""Warnings: the check in the background, started by a user timer every 10 minutes. It looks up
what is in force at the saved places and, if switched on, where the phone is, and notifies of
what is new since the last look (of the app or of this check).

The phone's location is looked up at most once an hour (GeoClue starts the GPS) and only when
the user has answered "Always Allow" for the app: a question must never pop up from the
background. Without a fix the last known district stays.
"""

import gettext
import time

import geo
import nina

APP = "warnings-de"
APP_ID = "de.cais.Warnings"
HERE_MAX_AGE = 3600  # seconds between two lookups of the location in the background
MAX_NOTIFICATIONS = 5  # per check; more are summed up in one

def _(text):
    return gettext.dgettext(APP, text)


def ngettext(one, many, n):
    return gettext.dngettext(APP, one, many, n)

DEFAULTS = {"location": False, "places": [], "notify": True, "weather_level": "Moderate"}


def config_path():
    return geo.config_dir(APP) / "config.json"


def state_path():
    return geo.state_dir(APP) / "state.json"


def load_config():
    cfg = dict(DEFAULTS)
    cfg.update(geo.load(config_path(), {}))
    if not isinstance(cfg.get("places"), list):
        cfg["places"] = []
    cfg["places"] = [p for p in cfg["places"] if isinstance(p, dict) and p.get("ars")]
    if cfg.get("weather_level") not in nina.SEVERITIES[1:]:
        cfg["weather_level"] = DEFAULTS["weather_level"]
    return cfg


def save_config(cfg):
    geo.save(config_path(), cfg)


def load_state():
    state = geo.load(state_path(), {})
    if not isinstance(state.get("seen"), dict):
        state["seen"] = {}
    return state


def save_state(state):
    geo.save(state_path(), state)


def here_place(lat, lon):
    """The location as a place to look up: its district's key, its municipality as the name;
    None outside the DWD's area."""
    cell = geo.warn_cell(lat, lon)
    ars = geo.district_ars(cell["cell"]) if cell else None
    if not ars:
        return None
    return {"name": cell["name"], "district": cell["district"], "ars": ars,
            "lat": round(lat, 2), "lon": round(lon, 2), "time": time.time()}


def mark_seen(state, ars, warnings):
    """Remembers what is in force in a district now; returns what was not known before (all of
    it for a district looked at the first time, where nothing counts as new)."""
    before = state["seen"].get(ars)
    state["seen"][ars] = [w["id"] for w in warnings]
    if before is None:
        return []
    return [w for w in warnings if w["id"] not in before]


def places_by_district(cfg, here):
    """The districts to look up, each with the names of the places in it."""
    areas = {}
    places = list(cfg["places"]) + ([here] if here else [])
    for p in places:
        areas.setdefault(p["ars"], []).append(p.get("name") or p.get("district") or p["ars"])
    return areas


def refresh_here(cfg, state, now, allowed=geo.location_allowed, locate=geo.locate):
    """The location as a place, looked up again when the last one is older than an hour."""
    if not cfg["location"]:
        return None
    here = state.get("here") if isinstance(state.get("here"), dict) else None
    if (not here or now - here.get("time", 0) > HERE_MAX_AGE) and allowed(APP_ID):
        pos = locate(APP_ID, timeout=30)
        if pos:
            try:
                new = here_place(*pos)
            except geo.FetchError:
                new = None
            if new:
                here = state["here"] = new
    return here if here and here.get("ars") else None


def provider_name(provider):
    return {"MOWAS": _("Civil Protection"), "KATWARN": "KATWARN", "BIWAPP": "BIWAPP",
            "DWD": _("Weather Service"), "LHP": _("Flood Warning"),
            "POLICE": _("Police")}.get(provider.upper(), provider)


def check(now=None, notify=geo.notify, **locating):
    """One check; returns the number of notifications sent."""
    cfg = load_config()
    if not cfg["notify"]:
        return 0
    now = now or time.time()
    state = load_state()
    here = refresh_here(cfg, state, now, **locating)
    lang = geo.ui_lang()
    news = []
    areas = places_by_district(cfg, here)
    for ars, names in areas.items():
        try:
            warnings = nina.dashboard(ars, lang)
        except geo.FetchError:
            continue  # offline or the service is down: next time
        for w in mark_seen(state, ars, warnings):
            if nina.worth_notifying(w, cfg["weather_level"]):
                news.append((w, names))
    for ars in list(state["seen"]):
        if ars not in areas:
            del state["seen"][ars]
    save_state(state)
    sent = 0
    for w, names in news[:MAX_NOTIFICATIONS]:
        urgency = 2 if nina.severity_rank(w["severity"]) >= nina.severity_rank("Severe") else 1
        body = ", ".join(names) + " · " + provider_name(w["provider"])
        sent += bool(notify(APP_ID, _("Warnings"), w["title"], body, urgency))
    rest = len(news) - MAX_NOTIFICATIONS
    if rest > 0:
        sent += bool(notify(APP_ID, _("Warnings"),
                            ngettext("%d more warning", "%d more warnings", rest) % rest,
                            _("Open the app to see them"), 1))
    return sent


def main():
    check()
    return 0
