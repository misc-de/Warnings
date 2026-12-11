# Warnings

Warnings of civil protection, the weather service, the flood centers and the police for where you
are and for the places you care about, such as where your parents live. A GTK 4 and libadwaita
app for phones and desktops, for places in Germany.

- **Sources:** the NINA service of the Federal Office of Civil Protection and Disaster Assistance
  (warnung.bund.de): MoWaS, KATWARN, BIWAPP, the German Weather Service (DWD), the flood centers
  (LHP) and the police. Each warning opens in full, in the app's language where NINA has it
  (else English, else German).
- **Places:** found by name (Open-Meteo's geocoding of GeoNames) or the current location
  (GeoClue). A place's district comes from its DWD warn cell (Bright Sky).
- **Notifications:** a systemd user timer checks every 10 minutes and notifies of new warnings,
  also while the app is closed. Weather warnings only from the level you choose (Moderate by
  default); an all-clear never. The first look at a district stays silent.
- **Location in the background:** at most once an hour, and only when the app was given
  "Always Allow" in the desktop's permission store, so no question ever pops up from the
  background.
- **Privacy:** no account, no key, no tracking. A position leaves the device rounded to two
  decimal places (about a kilometer).

## Building

Needs Python 3, PyGObject, GTK 4, libadwaita and GeoClue at run time, Meson and gettext to build.

```
meson setup _build --prefix=/usr
meson compile -C _build
meson install -C _build
```

This installs `warnings-de`, its launcher `de.cais.Warnings.desktop`, the AppStream data, the
translations and the user timer `warnings-de-watch.timer` (on in every session; its service does
nothing until the app saved a place or the location).

`warnings-de --watch` runs one check by hand.

## Tests

```
pytest tests
```

The tests reach neither the network nor the buses or display of the host: the services are fakes
of the test, D-Bus services run on a private dbus-daemon, and the window runs on a private
Broadway display (`gtk4-broadwayd`).

## Translations

German, Spanish, French, Italian, Dutch, Polish, Portuguese and Russian, in `po/`.

## License

MIT, see `LICENSE`. The warnings are © BBK and the issuing authorities; districts from Bright Sky
(© Deutscher Wetterdienst); place search by Open-Meteo (GeoNames, CC BY 4.0).
