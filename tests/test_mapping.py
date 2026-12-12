"""Tests de la lecture des capteurs (sans Home Assistant) : python3 -m unittest tests/test_mapping.py"""
import importlib.util
import pathlib
import sys
import time
import unittest

base = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "zelolar_hub"


def load(name):
    spec = importlib.util.spec_from_file_location(name, base / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


mapping = load("mapping")
profiles = load("profiles")

NOW = 1_800_000_000.0
STATES = {
    "sensor.srv_cpu": ("16.94", {}),
    "sensor.srv_ram_pct": ("78.4", {}),
    "sensor.srv_ram_used": ("12.3", {}),
    "sensor.srv_ram_free": ("3.5", {}),
    "sensor.srv_vms": ("1", {"vms": [{"etat": "Running"}]}),
    "sensor.vm_start": ("2027-01-15T05:20:00+00:00", {}),
    "sensor.wan_state": ("connected", {}),
    "binary_sensor.router_online": ("on", {}),
    "binary_sensor.ap1_online": ("on", {}),
    "binary_sensor.ap2_online": ("off", {}),
    "binary_sensor.ap3_online": ("unavailable", {}),
    "sensor.wan_ip": ("203.0.113.10", {}),
    "sensor.vm_ram_gb": ("6.0", {}),
    "sensor.wan_kbps": ("15000", {}),
}
_AP = ["binary_sensor.router_online", "binary_sensor.ap1_online", "binary_sensor.ap2_online", "binary_sensor.ap3_online"]
EXAMPLE = {
    "host": {"n": {"const": "Serveur"}, "cpu": "sensor.srv_cpu", "ram": {"entity": "sensor.srv_ram_pct", "round": 0},
             "ram_tot_gb": {"sum": ["sensor.srv_ram_used", "sensor.srv_ram_free"]}, "temp": "sensor.srv_temp"},
    "vm": {"st": {"entity": "sensor.srv_vms", "attr": "vms", "path": [0, "etat"], "as": "str"},
           "up_h": {"since": "sensor.vm_start"}, "ram_mb": {"entity": "sensor.vm_ram_gb", "scale": 1024, "round": 0}},
    "net": {"wan": {"entity": "sensor.wan_state", "as": "bool", "true": ["connected"]},
            "gw": {"entity": "binary_sensor.router_online", "as": "bool"}, "ip": {"entity": "sensor.wan_ip", "as": "str"},
            "down": {"entity": "sensor.wan_kbps", "scale": 0.008192, "round": 2},
            "dev_on": {"count_on": _AP}, "dev_tot": {"count": _AP}},
}


def get(eid):
    return STATES.get(eid, (None, {}))


class MappingTest(unittest.TestCase):
    def test_numbers_and_rounding(self):
        r = mapping.resolve_block(EXAMPLE["host"], get, NOW)
        self.assertEqual(r["cpu"], 16.9)
        self.assertEqual(r["ram"], 78)
        self.assertEqual(r["ram_tot_gb"], 15.8)
        self.assertNotIn("temp", r)            # capteur absent : champ retiré
        self.assertEqual(r["n"], "Serveur")

    def test_vm_nested_attr_and_since(self):
        r = mapping.resolve_block(EXAMPLE["vm"], get, 1_768_454_400.0 + 3600 * 5)
        self.assertEqual(r["st"], "Running")
        self.assertIn("up_h", r)

    def test_net_bool_and_counts(self):
        r = mapping.resolve_block(EXAMPLE["net"], get, NOW)
        self.assertEqual(r["wan"], 1)
        self.assertEqual(r["gw"], 1)
        self.assertEqual(r["dev_on"], 2)
        self.assertEqual(r["dev_tot"], 4)
        self.assertEqual(r["ip"], "203.0.113.10")

    def test_scale(self):
        r = mapping.resolve_block(EXAMPLE["net"], get, NOW)
        self.assertEqual(r["down"], 122.88)    # 15000 x 0,008192
        r = mapping.resolve_block(EXAMPLE["vm"], get, NOW)
        self.assertEqual(r["ram_mb"], 6144)

    def test_bad_states_give_none(self):
        self.assertIsNone(mapping.resolve("sensor.inconnu", get, NOW))
        self.assertIsNone(mapping.resolve({"entity": "binary_sensor.ap3_online", "as": "bool"}, get, NOW))
        self.assertIsNone(mapping.resolve({"sum": ["sensor.srv_ram_used", "sensor.absent"]}, get, NOW))

    def test_merge(self):
        m = mapping.merge_mapping(EXAMPLE, {"host": {"cpu": "sensor.autre", "temp": None, "ram": None}, "extra": {"a": "sensor.b"}})
        self.assertEqual(m["host"]["cpu"], "sensor.autre")
        self.assertNotIn("ram", m["host"])
        self.assertIn("extra", m)
        self.assertEqual(EXAMPLE["host"]["cpu"], "sensor.srv_cpu")   # la table d'origine n'est pas modifiée

    def test_no_house_specific_profile(self):
        self.assertEqual(set(profiles.PROFILES), {"none"})

    def test_allowed_fields_match_hub_whitelist(self):
        allowed = {
            "host": {"n", "st", "cpu", "ram", "ram_gb", "ram_tot_gb", "disk", "temp", "ct", "up_h", "upd"},
            "vm": {"n", "st", "cpu", "ram_mb", "ram_tot_mb", "disk_gb", "up_h"},
            "net": {"ip", "dev_n", "wan", "gw", "down", "up", "lat", "loss", "dev_on", "dev_tot", "drops", "sp_down", "sp_up"},
        }
        for block, fields in EXAMPLE.items():
            self.assertLessEqual(set(fields), allowed[block], block)

    def test_pointer_default_map(self):
        st = {"input_text.entity_cpu": ("sensor.srv_cpu", {}), "input_text.entity_ram": ("", {}),
              "input_text.entity_router": ("binary_sensor.router_online", {}), "input_text.entity_wan_ip_publico": ("sensor.wan_ip", {})}
        g = lambda e: st.get(e) or STATES.get(e, (None, {}))
        h = mapping.resolve_block(profiles.DEFAULT_MAP["host"], g, NOW)
        self.assertEqual(h, {"n": "Serveur", "cpu": 17})          # pointeur vide : champ absent
        n = mapping.resolve_block(profiles.DEFAULT_MAP["net"], g, NOW)
        self.assertEqual(n, {"gw": 1, "ip": "203.0.113.10"})

    def test_vm_from_host(self):
        vm, rest = mapping.vm_from_host({"n": "Serveur", "cpu": 12, "ram": 25, "disk": 19, "temp": 55}, 4096)
        self.assertEqual(vm, {"n": "Home Assistant", "st": "running", "cpu": 12, "ram_tot_mb": 4096, "ram_mb": 1024})
        self.assertEqual(rest, {"temp": 55, "n": "Serveur"})
        vm, rest = mapping.vm_from_host({"n": "Serveur", "cpu": 3, "ram": 40}, None)
        self.assertEqual(vm, {"n": "Home Assistant", "st": "running", "cpu": 3})
        self.assertEqual(rest, {})


if __name__ == "__main__":
    unittest.main()

