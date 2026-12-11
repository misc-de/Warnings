"""Warnings: the warnings of civil protection, the weather service, the flood centers and the
police for the phone's location and for saved places (for instance where the parents live),
from the NINA API of the BBK. Cell broadcast (DE-Alert) warns where the phone is; this adds
other places and the warnings that do not go out by cell broadcast.

    warnings-de            the window
    warnings-de --watch    one check for new warnings with notifications (the user timer)
"""

import gettext
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import geo  # noqa: E402
import nina  # noqa: E402
import ui  # noqa: E402
import warnings_watch as watch  # noqa: E402
from ui import run_async, wrap_row  # noqa: E402

APP_ID = watch.APP_ID
VERSION = "0.1"
REFRESH = 300  # seconds between two looks while the window is open
HERE_FRESH = 600  # a location younger than this is used without looking again

gettext.textdomain(watch.APP)
_ = gettext.gettext

CSS = """
.severity-extreme { color: #9141ac; }
.severity-severe { color: #e01b24; }
.severity-moderate { color: #e66100; }
.severity-minor { color: #c88800; }
.severity-pill { border-radius: 999px; padding: 2px 10px; font-weight: bold; color: white; }
.severity-pill.extreme { background: #9141ac; }
.severity-pill.severe { background: #e01b24; }
.severity-pill.moderate { background: #e66100; }
.severity-pill.minor { background: #c88800; }
.severity-pill.unknown { background: #77767b; }
"""

LEVEL_CHOICES = [("Minor", lambda: _("All Levels")), ("Moderate", lambda: _("Moderate and Up")),
                 ("Severe", lambda: _("Severe and Up")), ("Extreme", lambda: _("Extreme Only"))]


def severity_name(severity):
    return {"Extreme": _("Extreme"), "Severe": _("Severe"), "Moderate": _("Moderate"),
            "Minor": _("Minor")}.get(str(severity).capitalize(), _("Notice"))


def severity_class(severity):
    s = str(severity).lower()
    return s if s in ("extreme", "severe", "moderate", "minor") else "unknown"


def format_time(text):
    return ui.format_time(geo.parse_time(text))


def resolve_place(place):
    """A place from the search with the district its warnings are kept by; None outside
    Germany."""
    cell = geo.warn_cell(place["lat"], place["lon"])
    ars = geo.district_ars(cell["cell"]) if cell else None
    if not ars:
        return None
    return {"name": place["name"], "detail": place["detail"], "district": cell["district"],
            "ars": ars, "lat": round(place["lat"], 2), "lon": round(place["lon"], 2)}


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=_("Warnings"), default_width=360,
                         default_height=720)
        self.cfg = watch.load_config()
        self.state = watch.load_state()
        self.here = None
        self.here_error = False
        self.locating = False
        self.results = {}  # ars -> list of warnings, or an exception
        self.loading = set()
        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()
        self.toasts.set_child(self.nav)
        self.set_content(self.toasts)
        self.nav.add(self.main_page())
        self.update_view()
        self.refresh()
        self.timer = GLib.timeout_add_seconds(REFRESH, self.on_timer)
        self.connect("close-request", self.on_close)

    # --- the main page ---

    def main_page(self):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.refresh_button = Gtk.Button(icon_name="view-refresh-symbolic",
                                         tooltip_text=_("Refresh"))
        self.refresh_button.connect("clicked", lambda _b: self.refresh(force=True))
        header.pack_start(self.refresh_button)
        menu = Gio.Menu()
        menu.append(_("Settings"), "win.settings")
        menu.append(_("About Warnings"), "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text=_("Main Menu")))
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text=_("Add Place"))
        add.connect("clicked", lambda _b: self.add_place())
        header.pack_end(add)
        view.add_top_bar(header)
        for name, func in (("settings", self.show_settings), ("about", self.show_about),
                           ("add-place", self.add_place), ("use-location", self.use_location)):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda _a, _p, f=func: f())
            self.add_action(action)

        self.stack = Gtk.Stack()
        empty = Adw.StatusPage(icon_name="de.cais.Warnings-symbolic", title=_("No Places"),
                               description=_("Get warnings for where you are and for places "
                                             "you care about, such as your parents' town"))
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          halign=Gtk.Align.CENTER)
        for label, action, classes in ((_("Use Current Location"), "win.use-location",
                                        ["suggested-action", "pill"]),
                                       (_("Add Place"), "win.add-place", ["pill"])):
            buttons.append(Gtk.Button(label=label, action_name=action, css_classes=classes))
        empty.set_child(buttons)
        self.stack.add_named(empty, "empty")
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=600)
        self.groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=12,
                              margin_bottom=24, margin_start=12, margin_end=12)
        clamp.set_child(self.groups)
        scroll.set_child(clamp)
        self.stack.add_named(scroll, "list")
        view.set_content(self.stack)
        return Adw.NavigationPage(title=_("Warnings"), child=view, tag="main")

    def places(self):
        """(key, title, description, place or None for the location) in the order shown."""
        shown = []
        if self.cfg["location"]:
            name = self.here["name"] if self.here else ""
            shown.append(("here", _("Current Location"), name, None))
        for i, p in enumerate(self.cfg["places"]):
            desc = p.get("district") if p.get("district") and p.get("district") != p["name"] \
                else p.get("detail", "")
            shown.append((f"place{i}", p["name"], desc, p))
        return shown

    def update_view(self):
        shown = self.places()
        self.stack.set_visible_child_name("list" if shown else "empty")
        child = self.groups.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.groups.remove(child)
            child = nxt
        for key, title, desc, place in shown:
            group = Adw.PreferencesGroup(title=GLib.markup_escape_text(title),
                                         description=GLib.markup_escape_text(desc or ""))
            if place is None:
                group.set_header_suffix(Gtk.Image(icon_name="find-location-symbolic"))
            else:
                remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text=_("Remove Place"), css_classes=["flat"])
                remove.connect("clicked", lambda _b, p=place: self.remove_place(p))
                group.set_header_suffix(remove)
            for row in self.rows_for(place):
                group.add(row)
            self.groups.append(group)
        if self.cfg["places"] and not self.cfg["location"]:
            hint = Gtk.Button(label=_("Use Current Location"), action_name="win.use-location",
                              css_classes=["pill"], halign=Gtk.Align.CENTER)
            self.groups.append(hint)

    def status_row(self, title, icon, subtitle=""):
        row = wrap_row(Adw.ActionRow(title=title, subtitle=subtitle))
        row.add_prefix(Gtk.Image(icon_name=icon))
        return row

    def rows_for(self, place):
        if place is None:
            if self.locating and not self.here:
                return [self.spinner_row(_("Locating…"))]
            if not self.here:
                return [self.status_row(_("Location not available"), "location-services-"
                                        "disabled-symbolic", _("Allow the location for Warnings "
                                                               "or try again outside"))]
            ars = self.here["ars"]
        else:
            ars = place["ars"]
        result = self.results.get(ars)
        if result is None:
            return [self.spinner_row(_("Loading…"))]
        if isinstance(result, Exception):
            return [self.status_row(_("Could not load the warnings"), "network-offline-symbolic",
                                    _("Is the phone online?"))]
        if not result:
            return [self.status_row(_("No Warnings"), "object-select-symbolic")]
        return [self.warning_row(w) for w in result]

    def spinner_row(self, title):
        row = Adw.ActionRow(title=title)
        row.add_prefix(Adw.Spinner())
        return row

    def warning_row(self, w):
        when = format_time(w["sent"] or w["onset"])
        subtitle = watch.provider_name(w["provider"]) + (" · " + when if when else "")
        row = wrap_row(Adw.ActionRow(title=GLib.markup_escape_text(w["title"]),
                                     subtitle=GLib.markup_escape_text(subtitle),
                                     activatable=True))
        icon = Gtk.Image(icon_name="dialog-warning-symbolic",
                         css_classes=["severity-" + severity_class(w["severity"])],
                         tooltip_text=severity_name(w["severity"]))
        row.add_prefix(icon)
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        row.connect("activated", lambda _r: self.show_warning(w))
        return row

    # --- looking up ---

    def refresh(self, force=False):
        if self.cfg["location"]:
            fresh = self.state.get("here")
            if fresh and time.time() - fresh.get("time", 0) < HERE_FRESH and not force:
                self.here = fresh
            elif not self.locating:
                self.locating = True
                if not self.here and fresh:
                    self.here = fresh  # the last one until the new one is there
                run_async(self.locate_here, self.located)
        for ars in self.districts():
            self.load(ars)
        self.update_view()

    def locate_here(self):
        pos = geo.locate(APP_ID, timeout=60)
        return watch.here_place(*pos) if pos else None

    def located(self, here, error):
        self.locating = False
        if here:
            self.here = self.state["here"] = here
            watch.save_state(self.state)
            self.load(here["ars"])
        self.update_view()

    def districts(self):
        ars = [p["ars"] for p in self.cfg["places"]]
        if self.cfg["location"] and self.here:
            ars.append(self.here["ars"])
        return list(dict.fromkeys(ars))

    def load(self, ars):
        if ars in self.loading:
            return
        self.loading.add(ars)
        run_async(nina.dashboard, lambda r, e: self.loaded(ars, r, e), ars, geo.ui_lang())

    def loaded(self, ars, warnings, error):
        self.loading.discard(ars)
        self.results[ars] = error if error else warnings
        if not error:
            # Shown here, so the check in the background does not notify of it again
            self.state = watch.load_state()
            watch.mark_seen(self.state, ars, warnings)
            watch.save_state(self.state)
        self.update_view()

    def on_timer(self):
        self.refresh()
        return True

    def on_close(self, _window):
        GLib.source_remove(self.timer)
        return False

    # --- places and settings ---

    def save(self):
        watch.save_config(self.cfg)

    def add_place(self):
        dialog = ui.PlaceDialog(self.place_added, resolve_place,
                                _("Warnings are only available for places in Germany"))
        dialog.present(self)
        return dialog

    def place_added(self, place):
        if any(p["ars"] == place["ars"] and p["name"] == place["name"]
               for p in self.cfg["places"]):
            return
        self.cfg["places"].append(place)
        self.save()
        self.load(place["ars"])
        self.update_view()

    def remove_place(self, place):
        index = self.cfg["places"].index(place)
        self.cfg["places"].remove(place)
        self.save()
        self.update_view()
        toast = Adw.Toast(title=_("%s removed") % place["name"], button_label=_("Undo"))
        toast.connect("button-clicked", lambda _t: self.undo_remove(index, place))
        self.toasts.add_toast(toast)

    def undo_remove(self, index, place):
        self.cfg["places"].insert(index, place)
        self.save()
        self.update_view()

    def use_location(self):
        self.set_location(True)

    def set_location(self, on):
        if self.cfg["location"] == on:
            return
        self.cfg["location"] = on
        self.save()
        if not on:
            self.here = None
        self.refresh(force=on)

    def show_settings(self):
        dialog = Adw.PreferencesDialog(title=_("Settings"))
        page = Adw.PreferencesPage()
        places = Adw.PreferencesGroup(title=_("Places"))
        here = Adw.SwitchRow(title=_("Current Location"),
                             subtitle=_("Warnings for where the phone is"),
                             active=self.cfg["location"])
        here.connect("notify::active", lambda r, _p: self.set_location(r.get_active()))
        places.add(here)
        page.add(places)
        notes = Adw.PreferencesGroup(title=_("Notifications"),
                                     description=_("Checked every 10 minutes"))
        notify = Adw.SwitchRow(title=_("Notify of New Warnings"), active=self.cfg["notify"])
        notes.add(notify)
        level = Adw.ComboRow(title=_("Weather Warnings"),
                             subtitle=_("Warnings of the other sources always come"),
                             model=Gtk.StringList.new([f() for _k, f in LEVEL_CHOICES]))
        keys = [k for k, _f in LEVEL_CHOICES]
        level.set_selected(keys.index(self.cfg["weather_level"]))
        level.set_sensitive(self.cfg["notify"])

        def notify_changed(row, _p):
            self.cfg["notify"] = row.get_active()
            level.set_sensitive(row.get_active())
            self.save()

        def level_changed(row, _p):
            self.cfg["weather_level"] = keys[row.get_selected()]
            self.save()

        notify.connect("notify::active", notify_changed)
        level.connect("notify::selected", level_changed)
        notes.add(level)
        page.add(notes)
        dialog.add(page)
        dialog.present(self)
        return dialog

    def show_about(self):
        about = Adw.AboutDialog(application_name=_("Warnings"), application_icon=APP_ID,
                                version=VERSION, developer_name="misc-de",
                                license_type=Gtk.License.MIT_X11,
                                website="https://github.com/misc-de/Warnings",
                                comments=_("Warnings of civil protection, the weather service, "
                                           "the flood centers and the police"))
        about.add_legal_section(_("Warnings"), "© Bundesamt für Bevölkerungsschutz und "
                                "Katastrophenhilfe (BBK), NINA", Gtk.License.UNKNOWN,
                                _("From warnung.bund.de, the source of the NINA app"))
        about.add_legal_section(_("Districts"), "Bright Sky, © Deutscher Wetterdienst",
                                Gtk.License.UNKNOWN, None)
        about.add_legal_section(_("Place Search"), "Open-Meteo, GeoNames",
                                Gtk.License.CUSTOM, "CC BY 4.0")
        about.present(self)
        return about

    # --- one warning ---

    def show_warning(self, w):
        page = WarningPage(w)
        self.nav.push(page)
        return page


class WarningPage(Adw.NavigationPage):
    def __init__(self, w):
        super().__init__(title=watch.provider_name(w["provider"]), tag="warning")
        self.warning = w
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.stack = Gtk.Stack()
        self.stack.add_named(Adw.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                         width_request=32, height_request=32), "loading")
        failed = Adw.StatusPage(icon_name="network-offline-symbolic",
                                title=_("Could not load the warning"),
                                description=_("Is the phone online?"))
        retry = Gtk.Button(label=_("Try Again"), css_classes=["pill"], halign=Gtk.Align.CENTER)
        retry.connect("clicked", lambda _b: self.load())
        failed.set_child(retry)
        self.stack.add_named(failed, "failed")
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.stack.add_named(self.scroll, "warning")
        view.set_content(self.stack)
        self.set_child(view)
        self.load()

    def load(self):
        self.stack.set_visible_child_name("loading")
        run_async(nina.detail, self.loaded, self.warning["id"], geo.ui_lang())

    def loaded(self, d, error):
        if error:
            self.stack.set_visible_child_name("failed")
            return
        self.scroll.set_child(self.build(d))
        self.stack.set_visible_child_name("warning")

    def build(self, d):
        clamp = Adw.Clamp(maximum_size=600)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12,
                      margin_bottom=24, margin_start=12, margin_end=12)
        top = Gtk.Box(spacing=8)
        cls = severity_class(d["severity"])
        top.append(Gtk.Label(label=severity_name(d["severity"]),
                             css_classes=["severity-pill", cls, "caption"]))
        if d["event"] and d["event"].lower() not in d["headline"].lower():
            top.append(Gtk.Label(label=d["event"], css_classes=["dim-label", "caption"],
                                 wrap=True, xalign=0))
        box.append(top)
        box.append(Gtk.Label(label=d["headline"] or self.warning["title"], wrap=True, xalign=0,
                             css_classes=["title-2"], selectable=True))
        facts = Adw.PreferencesGroup()
        valid = format_time(d["onset"])
        if d["expires"]:
            valid = _("%(from)s until %(until)s") % {"from": valid or format_time(d["sent"]),
                                                     "until": format_time(d["expires"])}
        for title, value in ((_("Issued by"), d["sender"]), (_("Issued"), format_time(d["sent"])),
                             (_("Valid"), valid), (_("Area"), d["area"])):
            if value:
                row = wrap_row(Adw.ActionRow(title=title, subtitle=GLib.markup_escape_text(value),
                                             css_classes=["property"]))
                row.set_subtitle_selectable(True)
                facts.add(row)
        box.append(facts)
        for title, value in ((_("Description"), d["description"]),
                             (_("What to Do"), d["instruction"]),
                             (_("Contact"), d["contact"])):
            if value:
                box.append(Gtk.Label(label=title, xalign=0, css_classes=["heading"]))
                box.append(Gtk.Label(label=value, wrap=True, xalign=0, selectable=True,
                                     natural_wrap_mode=Gtk.NaturalWrapMode.WORD))
        if d["web"]:
            link = Gtk.Button(label=_("More Information"), css_classes=["pill"],
                              halign=Gtk.Align.CENTER)
            link.connect("clicked", lambda _b: Gtk.UriLauncher(uri=d["web"]).launch(
                self.get_root(), None, None))
            box.append(link)
        clamp.set_child(box)
        return clamp


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        GLib.set_application_name(_("Warnings"))

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        win = self.get_active_window() or Window(self)
        win.present()


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if "--watch" in argv[1:]:
        return watch.main()
    return App().run(argv[:1])
