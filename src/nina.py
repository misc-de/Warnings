"""The warnings of the Federal Office of Civil Protection (BBK) through the NINA API
(warnung.bund.de, documented at nina.api.bund.dev): what is in force for a district, and one
warning in full. Sources: MoWaS (the authorities), KATWARN, BIWAPP, the DWD's weather warnings,
the flood centers of the states (LHP) and the police.
"""

import html
import re
from datetime import datetime, timezone

import geo

API = "https://warnung.bund.de/api31"

# The levels of the Common Alerting Protocol, lowest first
SEVERITIES = ("Unknown", "Minor", "Moderate", "Severe", "Extreme")


def severity_rank(severity):
    try:
        return SEVERITIES.index(str(severity).capitalize())
    except ValueError:
        return 0


def _title(item, lang):
    titles = item.get("i18nTitle") or {}
    return titles.get(lang) or titles.get("de") or \
        ((item.get("payload") or {}).get("data") or {}).get("headline") or ""


def dashboard(ars, lang="en", now=None):
    """What is in force in a district (12-digit regional key, NINA keeps the warnings by
    district), most severe first, then newest first; expired ones left out. Each warning is a dict
    with id, provider, severity, type, title, sent, onset, expires and hash."""
    data = geo.fetch_json(f"{API}/dashboard/{ars}.json")
    if not isinstance(data, list):
        raise geo.FetchError(f"dashboard {ars}: not a list")
    now = now or datetime.now(timezone.utc)
    warnings = []
    for item in data:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        payload = item.get("payload") or {}
        d = payload.get("data") or {}
        expires = geo.parse_time(item.get("expires"))
        if expires and expires < now:
            continue
        warnings.append({
            "id": str(item["id"]),
            "provider": str(d.get("provider") or ""),
            "severity": str(d.get("severity") or "Unknown"),
            "type": str(d.get("msgType") or payload.get("type") or ""),
            "title": _title(item, lang),
            "sent": item.get("sent"), "onset": item.get("onset") or item.get("effective"),
            "expires": item.get("expires"), "hash": str(payload.get("hash") or ""),
        })
    warnings.sort(key=lambda w: (-severity_rank(w["severity"]),
                                 -(geo.parse_time(w["sent"]) or datetime.min.replace(
                                     tzinfo=timezone.utc)).timestamp()))
    return warnings


def text(value):
    """Text of the API, which carries HTML (<br/>, sometimes links), as plain text."""
    if not value:
        return ""
    value = re.sub(r"(?i)<br\s*/?>", "\n", str(value))
    value = re.sub(r"(?i)</p\s*>", "\n\n", value)
    value = re.sub(r"<[^>]*>", "", value)
    value = html.unescape(value)
    value = re.sub(r"[ \t]+\n", "\n", value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def pick_info(infos, lang):
    """The language block of a warning for the app's language: the same language, else English
    for those NINA has no block in, else German (every warning has it)."""
    def code(info):
        return str(info.get("language") or "").lower()
    for want in (lang, "en", "de"):
        for info in infos:
            if code(info) == want or code(info) == want + "-de" or \
                    (want == "de" and code(info).startswith("de") and code(info) != "de-ls"):
                return info
    return infos[0] if infos else {}


def detail(warning_id, lang="en"):
    """One warning in full: headline, event, severity, sender, sent, onset, expires,
    description, instruction, area, web and contact, as plain text."""
    data = geo.fetch_json(f"{API}/warnings/{warning_id}.json")
    if not isinstance(data, dict):
        raise geo.FetchError(f"warning {warning_id}: not an object")
    infos = [i for i in data.get("info") or [] if isinstance(i, dict)]
    info = pick_info(infos, lang)
    params = {p.get("valueName"): p.get("value") for p in info.get("parameter") or []
              if isinstance(p, dict)}
    areas = [a.get("areaDesc") for a in info.get("area") or [] if isinstance(a, dict)]
    return {
        "id": str(data.get("identifier") or warning_id),
        "headline": text(info.get("headline")),
        "event": text(info.get("event")),
        "severity": str(info.get("severity") or "Unknown"),
        "type": str(data.get("msgType") or ""),
        "sender": text(params.get("sender_langname") or info.get("senderName")
                       or data.get("sender")),
        "sent": data.get("sent"), "onset": info.get("onset") or info.get("effective"),
        "expires": info.get("expires"),
        "description": text(info.get("description")),
        "instruction": text(info.get("instruction")),
        "area": text(", ".join(a for a in areas if a)),
        "web": str(info.get("web") or "") if str(info.get("web") or "").startswith("http") else "",
        "contact": text(info.get("contact")),
    }


def worth_notifying(warning, weather_level):
    """Whether a new warning gets a notification. The DWD's weather warnings come only from
    weather_level on (one of SEVERITIES; Moderate leaves out the many first-level ones such as
    frost); all other sources always, as NINA does. An all-clear (Cancel) never."""
    if warning.get("type", "").lower() == "cancel":
        return False
    if warning.get("provider", "").upper() == "DWD":
        return severity_rank(warning.get("severity")) >= severity_rank(weather_level)
    return True
