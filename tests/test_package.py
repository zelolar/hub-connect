"""Extraction sûre du package d'installation (sans Home Assistant)."""
import importlib.util
import io
import sys
import types
import zipfile
from pathlib import Path

import pytest

_a = types.ModuleType("aiohttp"); _a.ClientSession = object; _a.ClientError = type("ClientError", (Exception,), {}); _a.ClientTimeout = lambda **k: None
sys.modules.setdefault("aiohttp", _a)
_spec = importlib.util.spec_from_file_location("package", Path(__file__).parent.parent / "custom_components/zelolar_hub/package.py")
pkg = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(pkg)


def _zip(*names):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n in names:
            z.writestr(n, "x")
    return b.getvalue()


def test_depot_et_remplacement(tmp_path):
    d = _zip("CHECKLIST.md", "config/packages/a.yaml")
    final, n = pkg.install_files(d, tmp_path, "CH__energie+seguranca.zip")
    assert n == 2 and (final / "config/packages/a.yaml").exists()
    final, n = pkg.install_files(d, tmp_path, "CH__energie+seguranca.zip")
    assert n == 2


@pytest.mark.parametrize("bad", ["../x", "/abs", "a/../../b"])
def test_chemins_refuses(tmp_path, bad):
    with pytest.raises(pkg.PackageError):
        pkg.safe_extract(_zip(bad), tmp_path / "z")


def test_nom_invalide(tmp_path):
    with pytest.raises(pkg.PackageError):
        pkg.install_files(_zip("a"), tmp_path, "../evil.zip")


def test_url():
    assert pkg.package_url("https://hub.zelolar.app/api/heartbeat.php") == "https://hub.zelolar.app/api/package.php"


def test_telechargement_en_plusieurs_morceaux(tmp_path):
    """Le corps arrive en plusieurs morceaux : tout doit être lu avant de vérifier la somme."""
    import asyncio, hashlib, json
    data = _zip("a.txt", "b/c.txt")
    sha = hashlib.sha256(data).hexdigest()

    class Content:
        async def iter_chunked(self, n):
            for i in range(0, len(data), 7):
                yield data[i:i + 7]

    class Resp:
        def __init__(self, info):
            self.info = info; self.status = 200; self.content = Content()
        async def json(self, content_type=None):
            return {"ok": True, "name": "BR__socle.zip", "sha256": sha, "size": len(data), "modules": []}
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class Session:
        def get(self, url, params=None, headers=None, timeout=None): return Resp(bool(params))

    class Hass:
        class config:
            @staticmethod
            def path(x): return str(tmp_path / x)
        async def async_add_executor_job(self, f, *a): return f(*a)

    res = asyncio.run(pkg.async_fetch_package(Hass(), Session(), "https://h/api/heartbeat.php", "t"))
    assert res["sha256"] == sha and res["files"] == 2


def _depose(tmp_path):
    d = tmp_path / "zelolar_package" / "BR__socle" / "config"
    d.mkdir(parents=True)
    (d / "dashboard_zelolar.yaml").write_text("title: ZeloLar\nviews: []\n")


def test_dashboard_declare(tmp_path):
    _depose(tmp_path)
    (tmp_path / "configuration.yaml").write_text("default_config:\n")
    r = pkg.activate_dashboard(tmp_path, "BR__socle.zip")
    assert r["declare"] and r["redemarrage"]
    assert (tmp_path / "dashboard_zelolar.yaml").is_file()
    assert "dashboard_zelolar.yaml" in (tmp_path / "configuration.yaml").read_text()
    assert (tmp_path / "configuration.yaml.zelolar.bak").read_text() == "default_config:\n"
    r2 = pkg.activate_dashboard(tmp_path, "BR__socle.zip")        # 2e appel : rien n'est ajouté deux fois
    assert r2["declare"] and not r2["redemarrage"]
    assert (tmp_path / "configuration.yaml").read_text().count("zelolar-app:") == 1


def test_dashboard_lovelace_existant_non_touche(tmp_path):
    _depose(tmp_path)
    (tmp_path / "configuration.yaml").write_text("lovelace:\n  mode: storage\n")
    r = pkg.activate_dashboard(tmp_path, "BR__socle.zip")
    assert r["copie"] and not r["declare"]
    assert (tmp_path / "configuration.yaml").read_text() == "lovelace:\n  mode: storage\n"


def test_dashboard_sans_package(tmp_path):
    with pytest.raises(pkg.PackageError):
        pkg.activate_dashboard(tmp_path, "BR__socle.zip")


def _fake(status, body, data=b""):
    class Content:
        async def iter_chunked(self, n):
            yield data

    class Resp:
        def __init__(self, info):
            self.status = status; self.content = Content()
        async def json(self, content_type=None): return body
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class Session:
        def get(self, url, params=None, headers=None, timeout=None): return Resp(bool(params))
    return Session()


def test_aucun_package_est_un_cas_normal(tmp_path):
    import asyncio
    s = _fake(404, {"ok": False, "none": True, "error": "aucun package pour cette installation"})
    with pytest.raises(pkg.PackageNone):
        asyncio.run(pkg.async_fetch_package(None, s, "https://h/api/heartbeat.php", "t"))


def test_package_deja_depose_rien_a_faire(tmp_path):
    import asyncio
    s = _fake(200, {"ok": True, "name": "BR__socle.zip", "sha256": "abc", "size": 1, "modules": []})
    assert asyncio.run(pkg.async_fetch_package(None, s, "https://h/api/heartbeat.php", "t", known_sha="ABC")) is None


def test_declaration_cle_avec_tiret():
    """HA refuse une clé de tableau de bord sans tiret : « Url path needs to contain a hyphen (-) »."""
    import yaml
    cle = list(yaml.safe_load(pkg.DECLARATION)["lovelace"]["dashboards"])[0]
    assert "-" in cle


# --- tableau de bord servi par le hub ---
import hashlib

OK_DASH = b"title: ZeloLar\nviews:\n- title: Bienvenue\n  sections: []\n"


def test_dashboard_url():
    assert pkg.dashboard_url("https://hub.zelolar.app/api/heartbeat.php") == "https://hub.zelolar.app/api/dashboard.php"


def test_somme_locale(tmp_path):
    assert pkg.local_dashboard_sha(tmp_path) == ""                      # pas activé
    (tmp_path / "dashboard_zelolar.yaml").write_bytes(OK_DASH)
    assert pkg.local_dashboard_sha(tmp_path) == hashlib.sha256(OK_DASH).hexdigest()


def test_mise_a_jour_remplace_et_garde_une_copie(tmp_path):
    (tmp_path / "dashboard_zelolar.yaml").write_bytes(b"views:\n- title: Ancien\n")
    r = pkg.apply_dashboard(tmp_path, OK_DASH, hashlib.sha256(OK_DASH).hexdigest())
    assert r["ok"] and (tmp_path / "dashboard_zelolar.yaml").read_bytes() == OK_DASH
    assert b"Ancien" in (tmp_path / "dashboard_zelolar.yaml.bak").read_bytes()
    assert not list(tmp_path.glob("*.tmp"))


def test_mise_a_jour_refusee_somme_fausse_ou_fichier_invalide_ou_non_active(tmp_path):
    f = tmp_path / "dashboard_zelolar.yaml"; f.write_bytes(b"views:\n- title: Ancien\n")
    with pytest.raises(pkg.PackageError):
        pkg.apply_dashboard(tmp_path, OK_DASH, "0" * 64)               # somme différente
    for bad in (b"", b"views: []\n", b"title: x\n", b"views: [\n", b"- a\n- b\n"):
        with pytest.raises(pkg.PackageError):
            pkg.apply_dashboard(tmp_path, bad, hashlib.sha256(bad).hexdigest())
    assert b"Ancien" in f.read_bytes()                                  # jamais écrasé par un fichier invalide
    f.unlink()
    with pytest.raises(pkg.PackageError):
        pkg.apply_dashboard(tmp_path, OK_DASH, hashlib.sha256(OK_DASH).hexdigest())   # tableau de bord non activé : rien n'est créé
    assert not f.exists()


def test_refresh_package_depose_la_derniere_version_ou_garde_l_existant():
    import asyncio
    """Le bouton d'installation récupère d'abord la dernière version ; hub muet ou package inchangé : on garde l'existant, sans échec."""
    cur = {"name": "I-003", "sha256": "aaa"}
    async def run(fetch):
        orig = pkg.async_fetch_package
        pkg.async_fetch_package = fetch
        try:
            return await pkg.async_refresh_package(None, None, "https://h/api/heartbeat.php", "t", cur)
        finally:
            pkg.async_fetch_package = orig
    async def neuf(*a, **k): return {"name": "I-003", "sha256": "bbb"}
    async def inchange(*a, **k): return None
    async def muet(*a, **k): raise pkg.PackageError("hub injoignable (TimeoutError)")
    async def aucun(*a, **k): raise pkg.PackageNone("aucun package")
    assert asyncio.run(run(neuf))[0]["sha256"] == "bbb"
    assert asyncio.run(run(inchange))[0] is cur
    r = asyncio.run(run(muet)); assert r[0] is cur and "injoignable" in r[1]
    r = asyncio.run(run(aucun)); assert r[0] is cur and "aucun package" in r[1]


def test_fetch_dashboard_lit_tout_le_corps_en_plusieurs_morceaux():
    """Un tableau de bord reçu en plusieurs morceaux doit être lu en entier (sinon la somme de contrôle ne correspond jamais)."""
    import asyncio
    corps = b"views:\n" + b"- title: x\n" * 20000

    class Contenu:
        async def iter_chunked(self, n):
            for i in range(0, len(corps), 4096):
                yield corps[i:i + 4096]

        async def read(self, n=-1):          # comportement d'aiohttp : ne rend que ce qui est déjà arrivé
            return corps[:4096]

    class Rep:
        status = 200
        headers = {"X-Dashboard-Sha256": "abc"}
        content = Contenu()

        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class Sess:
        def get(self, *a, **k): return Rep()

    data, sha = asyncio.run(pkg.async_fetch_dashboard(Sess(), "https://h/api/heartbeat.php", "t"))
    assert data == corps and sha == "abc"


DASH = "title: ZeloLar\nviews:\n- {title: Bienvenue, path: bienvenue}\n- {title: Pack, path: pack-confort}\n- {title: Paramétrage, path: parametrage}\n- {title: À finaliser, path: reste-a-faire}\n"


def _depose_dash(tmp_path, texte=DASH):
    d = tmp_path / "zelolar_package/CH__socle/config"
    d.mkdir(parents=True)
    (d / "dashboard_zelolar.yaml").write_text(texte, encoding="utf-8")


def test_tableau_admin_separe_du_client(tmp_path):
    import yaml
    _depose_dash(tmp_path)
    (tmp_path / "configuration.yaml").write_text("default_config:\n")
    r = pkg.activate_dashboard(tmp_path, "CH__socle.zip")
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert r["declare"] and "zelolar-admin:" in cfg and "require_admin: true" in cfg
    cli = yaml.safe_load((tmp_path / "dashboard_zelolar.yaml").read_text(encoding="utf-8"))
    adm = yaml.safe_load((tmp_path / "dashboard_zelolar_admin.yaml").read_text(encoding="utf-8"))
    assert [v["path"] for v in cli["views"]] == ["bienvenue", "pack-confort"]       # rien d'administration chez le client
    assert [v["path"] for v in adm["views"]] == ["parametrage", "reste-a-faire"]
    full = pkg.hashlib.sha256(DASH.encode()).hexdigest()
    assert pkg.local_dashboard_sha(tmp_path) == full                                 # somme du YAML complet du hub, pas du fichier client


def test_mise_a_jour_automatique_garde_la_separation(tmp_path):
    import yaml
    _depose_dash(tmp_path)
    (tmp_path / "configuration.yaml").write_text("default_config:\n")
    pkg.activate_dashboard(tmp_path, "CH__socle.zip")
    nv = (DASH + "- {title: Autre, path: pack-energie}\n").encode()
    sha = pkg.hashlib.sha256(nv).hexdigest()
    pkg.apply_dashboard(tmp_path, nv, sha)
    cli = yaml.safe_load((tmp_path / "dashboard_zelolar.yaml").read_text(encoding="utf-8"))
    assert "parametrage" not in [v["path"] for v in cli["views"]] and "pack-energie" in [v["path"] for v in cli["views"]]
    assert pkg.local_dashboard_sha(tmp_path) == sha


def test_ancienne_declaration_completee(tmp_path):
    _depose_dash(tmp_path)
    (tmp_path / "configuration.yaml").write_text("default_config:\n\n# --- ZeloLar ---\nlovelace:\n  dashboards:\n    zelolar-app:\n      mode: yaml\n      title: ZeloLar\n      icon: zelolar:logo\n      show_in_sidebar: true\n      filename: dashboard_zelolar.yaml\n")
    r = pkg.activate_dashboard(tmp_path, "CH__socle.zip")
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert r["redemarrage"] and cfg.count("zelolar-admin:") == 1 and cfg.index("zelolar-admin:") > cfg.index("zelolar-app:")
    assert (tmp_path / "dashboard_zelolar_admin.yaml").is_file()


def test_sans_declaration_admin_le_client_garde_tout(tmp_path):
    """Config à la main sans bloc admin : on n'enlève jamais les vues d'administration sans pouvoir les servir ailleurs."""
    import yaml
    _depose_dash(tmp_path)
    (tmp_path / "configuration.yaml").write_text("lovelace:\n  dashboards:\n    zelolar-app:\n      filename: dashboard_zelolar.yaml  # perso\n")
    pkg.activate_dashboard(tmp_path, "CH__socle.zip")
    cli = yaml.safe_load((tmp_path / "dashboard_zelolar.yaml").read_text(encoding="utf-8"))
    assert len(cli["views"]) == 4 and not (tmp_path / "dashboard_zelolar_admin.yaml").exists()


def test_libelle_package_numero_lisible():
    assert pkg.libelle_package("00c5934b", 5) == "n°5 · 00c5934b"
    assert pkg.libelle_package("00c5934b", 0) == "00c5934b"
    assert pkg.libelle_package("", 3) == ""
    assert pkg.empreinte_differente("n°6 · 1850e034", "n°5 · 00c5934b")
    assert not pkg.empreinte_differente("n°5 · 00c5934b", "00c5934b")
    assert not pkg.empreinte_differente("n°5 · 00c5934b", "n°5 · 00c5934b")


def test_copies_locales_des_styles(tmp_path):
    import hashlib
    g = b"title: G\nviews:\n- title: a\n  path: bienvenue\n"
    v = b"title: V\nviews:\n- title: a\n  path: bienvenue\n"
    (tmp_path / "dashboard_zelolar.yaml").write_bytes(g)
    sg, sv = hashlib.sha256(g).hexdigest(), hashlib.sha256(v).hexdigest()
    idx = pkg.write_styles_cache(tmp_path, {"glass": (g, sg), "vintage": (v, sv), "nature": (v, "0" * 64), "inconnu": (v, sv)})
    assert idx == {"glass": sg, "vintage": sv}            # somme fausse et style inconnu écartés
    assert pkg.read_styles_index(tmp_path) == idx
    res = pkg.apply_style_cache(tmp_path, "vintage")
    assert res["ok"] and (tmp_path / "dashboard_zelolar.yaml").read_bytes() == v
    assert pkg.local_dashboard_sha(tmp_path) == sv
    with pytest.raises(pkg.PackageNone):
        pkg.apply_style_cache(tmp_path, "nature")        # pas de copie
    (tmp_path / "dashboard_zelolar.yaml").unlink()
    with pytest.raises(pkg.PackageError):
        pkg.apply_style_cache(tmp_path, "glass")         # tableau de bord non activé : rien n'est écrit


def test_smoke_survit_a_un_nouveau_package():
    """Le résultat du test après installation fait partie de l'état « installé » conservé quand un nouveau package est déposé."""
    assert "smoke" in pkg.CLES_INSTALLATION


def test_precedent_survit_a_un_nouveau_package():
    """La version précédente (pour le retour arrière) n'est pas perdue quand un nouveau package est déposé."""
    assert "precedent" in pkg.CLES_INSTALLATION
