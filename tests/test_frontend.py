"""Modules d'affichage : somme de contrôle, dépôt, ressources du tableau de bord."""
import asyncio
import hashlib
import importlib.util
import sys
import types
from pathlib import Path

for n in ("aiohttp",):
    if n not in sys.modules:
        m = types.ModuleType(n)
        m.ClientSession = object
        m.ClientError = type("ClientError", (Exception,), {})
        m.ClientTimeout = lambda **k: None
        sys.modules[n] = m
spec = importlib.util.spec_from_file_location("frontend", Path(__file__).parent.parent / "custom_components" / "zelolar_hub" / "frontend.py")
fe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fe)


def _mod(data=b"export default 1;"):
    return {"nom": "x", "dossier": "dx", "fichier": "x.js", "version": "1.0", "url": "https://e/x.js", "sha256": hashlib.sha256(data).hexdigest()}


def test_liste_figee():
    assert {m["nom"] for m in fe.MODULES} == {"card-mod", "button-card", "weather-chart-card"}
    for m in fe.MODULES:
        assert len(m["sha256"]) == 64 and m["url"].startswith("https://") and m["version"] in m["url"].replace("V", "").replace("v", "")


def test_ecriture_et_presence(tmp_path):
    m = _mod()
    assert not fe.module_present(tmp_path, m)
    fe.write_module(tmp_path, m, b"export default 1;")
    assert fe.module_present(tmp_path, m)
    assert (tmp_path / "www/community/dx/x.js").is_file()
    (tmp_path / "www/community/dx/x.js").write_bytes(b"corrompu")
    assert not fe.module_present(tmp_path, m)


def test_somme_incorrecte_refusee(tmp_path):
    try:
        fe.write_module(tmp_path, _mod(), b"autre chose")
    except ValueError as e:
        assert "somme" in str(e)
    else:
        raise AssertionError("fichier non vérifié accepté")
    assert not (tmp_path / "www").exists()


def test_url_ressource():
    assert fe.module_url(_mod()) == "/local/community/dx/x.js?v=1.0"


class Res:
    loaded = True

    def __init__(self, items=()):
        self.items = list(items)

    def async_items(self):
        return self.items

    async def async_create_item(self, d):
        self.items.append(d)

    async def async_update_item(self, i, d):
        for it in self.items:
            if it.get("id") == i:
                it.update(d)


def _hass(res):
    fake = types.ModuleType("homeassistant.components.lovelace")
    fake.LOVELACE_DATA = "lovelace"
    sys.modules.setdefault("homeassistant", types.ModuleType("homeassistant"))
    comp = sys.modules.setdefault("homeassistant.components", types.ModuleType("homeassistant.components"))
    comp.lovelace = fake
    sys.modules["homeassistant.components.lovelace"] = fake
    h = types.SimpleNamespace(data={"lovelace": types.SimpleNamespace(resources=res)})
    return h


def test_declaration_ressource_une_seule_fois():
    r = Res()
    h = _hass(r)
    assert asyncio.run(fe.async_register_resource(h, _mod())) == "déclaré"
    assert r.items == [{"res_type": "module", "url": "/local/community/dx/x.js?v=1.0"}]
    assert asyncio.run(fe.async_register_resource(h, _mod())) == "déjà déclaré"
    assert len(r.items) == 1


def test_deja_installe_par_le_marketplace():
    r = Res([{"url": "/hacsfiles/lovelace-card-mod/x.js"}])
    assert asyncio.run(fe.async_register_resource(_hass(r), _mod())) == "déjà déclaré"


def test_ressources_yaml():
    h = _hass(types.SimpleNamespace())          # pas de async_create_item : mode YAML
    assert "à la main" in asyncio.run(fe.async_register_resource(h, _mod()))


def test_frontend_ok():
    assert fe.frontend_ok({"a": "téléchargé, déclaré"})
    assert not fe.frontend_ok({"a": "erreur : x"})
    assert not fe.frontend_ok({})


def test_nouvelle_version_met_a_jour_la_ressource():
    r = Res([{"id": "a1", "url": "/local/community/dx/x.js?v=0.9"}])
    assert asyncio.run(fe.async_register_resource(_hass(r), _mod())) == "mis à jour"
    assert r.items[0]["url"] == "/local/community/dx/x.js?v=1.0"
