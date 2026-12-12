"""Lecture des capteurs d'une installation selon une table de correspondance (sans dépendance à Home Assistant).

Une « spec » décrit comment obtenir une valeur :
  {"const": "Mini PC"}                         texte fixe
  {"entity": "sensor.x"}                       nombre (état du capteur)
  {"entity": "sensor.x", "scale": 1024}        nombre multiplié
  {"entity": "sensor.x", "attr": "a"}          nombre pris dans un attribut
  {"entity": "sensor.x", "as": "str"}          texte
  {"entity": "sensor.x", "as": "bool", "true": ["ligado"]}   1 / 0 (par défaut : on, ligado, connected, true)
  {"entity": "sensor.x", "attr": "vms", "path": [0, "etat"], "as": "str"}   valeur dans un attribut imbriqué
  {"ptr": "input_text.entity_x"}               comme "entity", l'identifiant du capteur étant lu dans cet input_text (pointeur ZeloLar)
  {"sum": ["sensor.a", "sensor.b"]}            somme
  {"count": [...]} / {"count_on": [...]}       nombre d'entités / nombre d'entités à « on »
  {"since": "sensor.debut"}                    heures écoulées depuis une date
Une valeur introuvable donne None : le champ n'est alors pas envoyé.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

# get(entity_id) -> (état ou None, attributs)
StateGetter = Callable[[str], "tuple[str | None, dict[str, Any]]"]

BAD = {None, "", "unknown", "unavailable", "none"}
TRUE_DEFAULT = ["on", "ligado", "connected", "true", "home", "running"]


def _to_num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _read(spec: dict, get: StateGetter) -> Any:
    state, attrs = get(spec["entity"])
    if state in BAD:
        return None
    value: Any = state
    if spec.get("attr"):
        value = attrs.get(spec["attr"])
        for key in spec.get("path", []):
            try:
                value = value[key]
            except (KeyError, IndexError, TypeError):
                return None
    return None if value in BAD else value


def _parse_time(value: Any) -> float | None:
    num = _to_num(value)
    if num is not None and num > 1e9:
        return num
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def resolve(spec: Any, get: StateGetter, now_ts: float) -> Any:
    """Valeur d'une spec, ou None."""
    if isinstance(spec, str):          # raccourci : un identifiant d'entité = nombre
        spec = {"entity": spec}
    if not isinstance(spec, dict):
        return None
    if "const" in spec:
        return spec["const"]
    if "ptr" in spec:                  # pointeur : l'input_text contient l'identifiant du vrai capteur
        target = get(spec["ptr"])[0]
        if target in BAD or "." not in str(target):
            return None
        spec = {**{k: v for k, v in spec.items() if k != "ptr"}, "entity": str(target)}
    if "sum" in spec:
        parts = [_to_num(_read({"entity": e}, get)) for e in spec["sum"]]
        return None if any(p is None for p in parts) else round(sum(parts), spec.get("round", 1))
    if "count" in spec:
        return len(spec["count"])
    if "count_on" in spec:
        return sum(1 for e in spec["count_on"] if get(e)[0] == "on")
    if "since" in spec:
        ts = _parse_time(_read({"entity": spec["since"]}, get))
        return None if ts is None or ts <= 0 else round(max(now_ts - ts, 0) / 3600, 1)
    if "entity" not in spec:
        return None

    value = _read(spec, get)
    if value is None:
        return None
    kind = spec.get("as", "num")
    if kind == "str":
        return str(value)
    if kind == "bool":
        return 1 if str(value).lower() in [str(t).lower() for t in spec.get("true", TRUE_DEFAULT)] else 0
    num = _to_num(value)
    if num is None:
        return None
    num *= spec.get("scale", 1)
    return round(num, spec.get("round", 1)) if spec.get("round", 1) > 0 else int(round(num))


def resolve_block(block: dict, get: StateGetter, now_ts: float) -> dict:
    """Résout tous les champs d'un bloc (host, vm, net ou pwr) et retire les valeurs absentes."""
    out = {}
    for field, spec in block.items():
        value = resolve(spec, get, now_ts)
        if value is not None:
            out[field] = value
    return out


def merge_mapping(base: dict, override: dict | None) -> dict:
    """Profil de base, surchargé champ par champ par la table personnalisée (valeur null = retirer le champ)."""
    merged = {k: dict(v) for k, v in base.items()}
    for block, fields in (override or {}).items():
        if not isinstance(fields, dict):
            continue
        merged.setdefault(block, {})
        for field, spec in fields.items():
            if spec is None:
                merged[block].pop(field, None)
            else:
                merged[block][field] = spec
    return merged


def vm_from_host(host: dict, ram_tot_mb: float | None) -> tuple[dict, dict]:
    """Installation dans une VM (HA OS sous Hyper-V, Proxmox…) : les mesures lues par Home Assistant (CPU, RAM) sont celles de la VM, pas de la machine hôte.
    Renvoie (bloc vm, bloc host restant). Seule la température du processeur (capteur de l'hôte physique, s'il existe) reste dans « host »."""
    vm: dict[str, Any] = {"n": "Home Assistant", "st": "running"}
    if "cpu" in host:
        vm["cpu"] = host["cpu"]
    if ram_tot_mb and ram_tot_mb > 0:
        vm["ram_tot_mb"] = round(ram_tot_mb)
        if "ram" in host:
            vm["ram_mb"] = round(host["ram"] / 100 * ram_tot_mb)
    rest = {k: v for k, v in host.items() if k in ("temp",)}
    if rest:
        rest["n"] = host.get("n", "Serveur")
    return vm, rest
