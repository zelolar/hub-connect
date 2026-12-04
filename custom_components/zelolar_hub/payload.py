"""Construction du message envoyé au hub (équivalent du gabarit Jinja de l'ancien paquet YAML)."""
from __future__ import annotations

import re
import time
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .const import CONNECTOR_VERSION, IGNORED_PLATFORMS
from .mapping import merge_mapping, resolve_block
from .profiles import DEFAULT_NAME_IGNORE, PROFILES


def effective_config(options: dict[str, Any]) -> dict[str, Any]:
    """Profil choisi + table personnalisée -> table de correspondance, capteurs de sauvegarde, filtre de noms."""
    profile = PROFILES.get(options.get("profile", "none"), PROFILES["none"])
    mapping = merge_mapping(profile["map"], options.get("mapping_dict"))
    backup = options.get("backup_list") or profile["backup"]
    return {"map": mapping, "backup": backup, "name_ignore": options.get("name_ignore") or DEFAULT_NAME_IGNORE}


def _getter(hass: HomeAssistant):
    def get(entity_id: str):
        st = hass.states.get(entity_id)
        return (st.state, dict(st.attributes)) if st else (None, {})
    return get


def _offline_devices(hass: HomeAssistant, name_ignore: str) -> list[str]:
    """Appareils dont toutes les entités sont indisponibles (les entités isolées sont ignorées)."""
    ent_reg, dev_reg = er.async_get(hass), dr.async_get(hass)
    try:
        ignore = re.compile(name_ignore)
    except re.error:
        ignore = re.compile(DEFAULT_NAME_IGNORE)
    seen: set[str] = set()
    names: list[str] = []
    for st in hass.states.async_all():
        if st.state != STATE_UNAVAILABLE:
            continue
        eid = st.entity_id
        if any(x in eid for x in ("nokia_streaming", "iphone_", "browser_mod")):
            continue
        ent = ent_reg.async_get(eid)
        if ent is None or ent.device_id is None or ent.platform in IGNORED_PLATFORMS:
            continue
        if ent.device_id in seen:
            continue
        seen.add(ent.device_id)
        dev = dev_reg.async_get(ent.device_id)
        if dev is None or any(ident[0] in IGNORED_PLATFORMS for ident in dev.identifiers):
            continue
        name = dev.name_by_user or dev.name or ent.device_id
        if ignore.search(name.lower()):
            continue
        siblings = er.async_entries_for_device(ent_reg, ent.device_id)
        alive = any(
            (s := hass.states.get(e.entity_id)) is not None and s.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            for e in siblings
        )
        if not alive:
            names.append(name)
    return names


def _backup_age_h(hass: HomeAssistant, entities: list[str], boot_ts: float | None, now: float) -> float | None:
    """Âge de la dernière sauvegarde, en heures. Après un démarrage, un capteur encore indisponible ne déclenche pas d'alerte."""
    best = 0.0
    missing = False
    for eid in entities:
        st = hass.states.get(eid)
        ts = None
        if st is not None and st.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            parsed = dt_util.parse_datetime(st.state)
            ts = parsed.timestamp() if parsed else None
        if ts is None:
            missing = True
        else:
            best = max(best, ts)
    if best <= 0:
        return None
    if missing and boot_ts and now - boot_ts < 1800:
        return None
    return round((now - best) / 3600, 1)


def build_payload(hass: HomeAssistant, options: dict[str, Any], boot_ts: float | None, results: list[dict]) -> dict[str, Any]:
    """Message complet. Les valeurs absentes sont retirées : le hub n'affiche que ce qu'il reçoit."""
    cfg = effective_config(options)
    now = time.time()
    get = _getter(hass)

    updates: list[str] = []
    upd: list[dict[str, Any]] = []
    for st in hass.states.async_all("update"):
        if st.state != "on":
            continue
        a = st.attributes
        title = a.get("title") or a.get("friendly_name") or st.entity_id
        updates.append(f"{title} -> {a.get('latest_version') or ''}")
        item = {"e": st.entity_id, "t": title, "v": a.get("latest_version"), "i": a.get("installed_version")}
        if isinstance(a.get("release_url"), str):
            item["u"] = a["release_url"]
        upd.append(item)

    def attr(entity_id: str, name: str):
        st = hass.states.get(entity_id)
        return st.attributes.get(name) if st else None

    offline = _offline_devices(hass, cfg["name_ignore"])
    zone = hass.states.get("zone.home")
    payload: dict[str, Any] = {
        "connector": CONNECTOR_VERSION,
        "ha_name": zone.attributes.get("friendly_name") if zone else hass.config.location_name,
        "latitude": round(hass.config.latitude, 4),
        "longitude": round(hass.config.longitude, 4),
        "timezone": str(hass.config.time_zone),
        "ha_version": attr("update.home_assistant_core_update", "installed_version"),
        "core_latest": attr("update.home_assistant_core_update", "latest_version"),
        "os_version": attr("update.home_assistant_operating_system_update", "installed_version"),
        "supervisor_version": attr("update.home_assistant_supervisor_update", "installed_version"),
        "updates": updates[:10],
        "upd": upd[:12],
        "res": results[-3:],
        "unavailable": len(offline),
        "offline": offline[:12],
        "backup_age_h": _backup_age_h(hass, cfg["backup"], boot_ts, now),
    }
    if boot_ts:
        payload["boot_ts"] = int(boot_ts)
    for block in ("host", "vm", "net", "pwr"):
        spec = cfg["map"].get(block)
        if spec:
            data = resolve_block(spec, get, now)
            if data:
                payload[block] = data
    return {k: v for k, v in payload.items() if v is not None}
