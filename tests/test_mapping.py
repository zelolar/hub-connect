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
    "sensor.mini_pc_uso_cpu": ("16.94", {}),
    "sensor.mini_pc_uso_ram": ("78.4", {}),
    "sensor.mini_pc_ram_usada": ("12.3", {}),
    "sensor.mini_pc_ram_disponivel": ("3.5", {}),
    "sensor.minipc_vms": ("1", {"vms": [{"etat": "Running"}]}),
    "sensor.minipc_vm_home_assistant_inicio": ("2027-01-15T05:20:00+00:00", {}),
    "sensor.rede_wan": ("ligado", {}),
    "binary_sensor.rede_udr7_online": ("on", {}),
    "binary_sensor.rede_ap_casa2_online": ("on", {}),
    "binary_sensor.rede_ap_jardim_online": ("off", {}),
    "binary_sensor.rede_ap_piscina_online": ("unavailable", {}),
    "sensor.zte_wan_ip": ("168.196.107.200", {}),
    "sensor.1_node_pve_utilisation_cpu": ("3.2", {}),
    "sensor.4_vm_home_assistant_101_ram_utilisee": ("6.0", {}),
    "sensor.ax7501_b1_vitesse_de_telechargement": ("15000", {}),
}


def get(eid):
    return STATES.get(eid, (None, {}))


class MappingTest(unittest.TestCase):
    def test_numbers_and_rounding(self):
        r = mapping.resolve_block(profiles.PROFILES["minipc_hyperv"]["map"]["host"], get, NOW)
        self.assertEqual(r["cpu"], 16.9)
        self.assertEqual(r["ram"], 78)
        self.assertEqual(r["ram_tot_gb"], 15.8)
        self.assertNotIn("temp", r)            # capteur absent : champ retiré
        self.assertEqual(r["n"], "Mini PC")

    def test_vm_nested_attr_and_since(self):
        spec = profiles.PROFILES["minipc_hyperv"]["map"]["vm"]
        r = mapping.resolve_block(spec, get, 1_768_454_400.0 + 3600 * 5)   # 2027-01-15T05:20 + ... heures
        self.assertEqual(r["st"], "Running")
        self.assertIn("up_h", r)

    def test_net_bool_and_counts(self):
        r = mapping.resolve_block(profiles.PROFILES["minipc_hyperv"]["map"]["net"], get, NOW)
        self.assertEqual(r["wan"], 1)
        self.assertEqual(r["gw"], 1)
        self.assertEqual(r["dev_on"], 2)
        self.assertEqual(r["dev_tot"], 4)
        self.assertEqual(r["ip"], "168.196.107.200")

    def test_scale(self):
        r = mapping.resolve_block(profiles.PROFILES["proxmox"]["map"]["net"], get, NOW)
        self.assertEqual(r["down"], 122.88)    # 15000 x 0,008192
        r = mapping.resolve_block(profiles.PROFILES["proxmox"]["map"]["vm"], get, NOW)
        self.assertEqual(r["ram_mb"], 6144)

    def test_bad_states_give_none(self):
        self.assertIsNone(mapping.resolve("sensor.inconnu", get, NOW))
        self.assertIsNone(mapping.resolve({"entity": "binary_sensor.rede_ap_piscina_online", "as": "bool"}, get, NOW))
        self.assertIsNone(mapping.resolve({"sum": ["sensor.mini_pc_ram_usada", "sensor.absent"]}, get, NOW))

    def test_merge(self):
        base_map = profiles.PROFILES["minipc_hyperv"]["map"]
        m = mapping.merge_mapping(base_map, {"host": {"cpu": "sensor.autre", "temp": None, "ct": None}, "extra": {"a": "sensor.b"}})
        self.assertEqual(m["host"]["cpu"], "sensor.autre")
        self.assertNotIn("ct", m["host"])
        self.assertIn("extra", m)
        self.assertEqual(base_map["host"]["cpu"], "sensor.mini_pc_uso_cpu")   # le profil d'origine n'est pas modifié

    def test_allowed_fields_match_hub_whitelist(self):
        allowed = {
            "host": {"n", "st", "cpu", "ram", "ram_gb", "ram_tot_gb", "disk", "temp", "ct", "up_h", "upd"},
            "vm": {"n", "st", "cpu", "ram_mb", "ram_tot_mb", "disk_gb", "up_h"},
            "net": {"ip", "dev_n", "wan", "gw", "down", "up", "lat", "loss", "dev_on", "dev_tot", "drops", "sp_down", "sp_up"},
        }
        for name, prof in profiles.PROFILES.items():
            for block, fields in prof["map"].items():
                self.assertLessEqual(set(fields), allowed[block], f"{name}/{block}")


if __name__ == "__main__":
    unittest.main()
