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


def test_somme_densemble_comme_le_hub():
    m = [{"nom": "b", "sha256": "2" * 64}, {"nom": "a", "sha256": "1" * 64}]
    assert fe.modules_sha(m) == fe.modules_sha(list(reversed(m)))
    assert fe.modules_sha(m) == hashlib.sha256(("a:" + "1" * 64 + "\n" + "b:" + "2" * 64).encode()).hexdigest()
    assert fe.modules_sha(m) != fe.modules_sha(m[:1])


def test_modules_annonces_valides():
    ok = {"nom": "x", "dossier": "dx", "fichier": "x.js", "version": "1.0.0", "sha256": "a" * 64}
    assert fe._valide(ok)
    for k, v in (("dossier", "../etc"), ("fichier", "x.php"), ("nom", "X;rm"), ("sha256", "abc"), ("fichier", "../x.js")):
        assert not fe._valide({**ok, k: v})
    assert not fe._valide("x")


def test_adresse_modules():
    assert fe.modules_url("https://hub.zelolar.app/api/heartbeat.php") == "https://hub.zelolar.app/api/modules.php"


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


class Sess:
    def __init__(self, routes): self.routes = routes
    def get(self, url, headers=None, timeout=None):
        key = url.split("modules.php")[1]
        return Rep(*self.routes[key])


class Rep:
    def __init__(self, status, body): self.status, self.body = status, body
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None): return self.body

    @property
    def content(self):
        b = self.body
        class C:
            async def iter_chunked(self, n):
                for i in range(0, len(b), 5):
                    yield b[i:i + 5]
        return C()


def test_installation_complete_depuis_le_hub(tmp_path):
    data = b"export default 1;"
    mod = {"nom": "x", "dossier": "dx", "fichier": "x.js", "version": "1.0", "sha256": hashlib.sha256(data).hexdigest()}
    sess = Sess({"?info=1": (200, {"ok": True, "modules": [mod, {"nom": "../mal", "dossier": "d", "fichier": "a.js", "version": "1", "sha256": "0" * 64}]}), "?f=x": (200, data)})

    class H:
        config = types.SimpleNamespace(config_dir=str(tmp_path))
        data = {"lovelace": types.SimpleNamespace(resources=Res())}
        async def async_add_executor_job(self, f, *a): return f(*a)
    _hass(H.data["lovelace"].resources)
    h = H()
    r = asyncio.run(fe.async_install_frontend(h, sess, "https://h/api/heartbeat.php", "tok"))
    assert r["modules"] == {"x": "téléchargé, déclaré"} and r["sha"] == fe.modules_sha([mod])
    assert (tmp_path / "www/community/dx/x.js").read_bytes() == data
    r2 = asyncio.run(fe.async_install_frontend(h, sess, "https://h/api/heartbeat.php", "tok"))
    assert r2["modules"] == {"x": "présent, déjà déclaré"}


def test_hub_sans_module_ou_fichier_corrompu(tmp_path):
    class H:
        config = types.SimpleNamespace(config_dir=str(tmp_path))
        data = {"lovelace": types.SimpleNamespace(resources=Res())}
        async def async_add_executor_job(self, f, *a): return f(*a)
    _hass(H.data["lovelace"].resources)
    assert asyncio.run(fe.async_install_frontend(H(), Sess({"?info=1": (404, {})}), "https://h/api/heartbeat.php", "t")) == {"modules": {}, "sha": ""}
    mod = {"nom": "x", "dossier": "dx", "fichier": "x.js", "version": "1.0", "sha256": hashlib.sha256(b"ok").hexdigest()}
    r = asyncio.run(fe.async_install_frontend(H(), Sess({"?info=1": (200, {"modules": [mod]}), "?f=x": (200, b"pas ok")}), "https://h/api/heartbeat.php", "t"))
    assert r["sha"] == "" and r["modules"]["x"].startswith("erreur")


def test_frontend_ok():
    assert fe.frontend_ok({"a": "téléchargé, déclaré"})
    assert not fe.frontend_ok({"a": "erreur : x"})
    assert not fe.frontend_ok({})


def test_nouvelle_version_met_a_jour_la_ressource():
    r = Res([{"id": "a1", "url": "/local/community/dx/x.js?v=0.9"}])
    assert asyncio.run(fe.async_register_resource(_hass(r), _mod())) == "mis à jour"
    assert r.items[0]["url"] == "/local/community/dx/x.js?v=1.0"


def test_telechargement_module_en_plusieurs_morceaux():
    """Un gros module arrive en plusieurs morceaux : il doit être lu en entier (sinon somme de contrôle fausse)."""
    data = b"x" * 300000

    class Content:
        async def iter_chunked(self, n):
            for i in range(0, len(data), 8192):
                yield data[i:i + 8192]

    class Resp:
        status = 200
        content = Content()
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class Sess:
        def get(self, *a, **k): return Resp()

    got = asyncio.run(fe.async_fetch_module(Sess(), "https://h/api/heartbeat.php", "t", _mod(data)))
    assert got == data


def test_module_trop_volumineux_refuse():
    class Content:
        async def iter_chunked(self, n):
            for _ in range(40):
                yield b"x" * 65536

    class Resp:
        status = 200
        content = Content()
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class Sess:
        def get(self, *a, **k): return Resp()

    try:
        asyncio.run(fe.async_fetch_module(Sess(), "https://h/api/heartbeat.php", "t", _mod()))
        assert False
    except ValueError as err:
        assert "volumineux" in str(err)


def test_version_du_connecteur_identique_au_manifeste():
    import json
    base = Path(__file__).parent.parent / "custom_components" / "zelolar_hub"
    ver = json.loads((base / "manifest.json").read_text())["version"]
    assert f'CONNECTOR_VERSION = "{ver}"' in (base / "const.py").read_text()
