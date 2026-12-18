"""Installation explicite du package : jamais d'écrasement du client, sauvegarde, retour arrière (sans Home Assistant)."""
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

_a = types.ModuleType("aiohttp"); _a.ClientSession = object; _a.ClientError = type("ClientError", (Exception,), {}); _a.ClientTimeout = lambda **k: None
sys.modules.setdefault("aiohttp", _a)
_base = Path(__file__).parent.parent / "custom_components/zelolar_hub"
_root = types.ModuleType("zh_test"); _root.__path__ = [str(_base)]; sys.modules["zh_test"] = _root
for _n in ("package", "install"):
    _s = importlib.util.spec_from_file_location(f"zh_test.{_n}", _base / f"{_n}.py")
    _m = importlib.util.module_from_spec(_s); sys.modules[f"zh_test.{_n}"] = _m; _s.loader.exec_module(_m)
inst = sys.modules["zh_test.install"]
PackageError = sys.modules["zh_test.package"].PackageError


def _deposer(cfg: Path, files: dict, name="BR__socle"):
    pkg = cfg / "zelolar_package" / name
    for rel, txt in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")
    return name


FILES = {"config/packages/a.yaml": "x: !secret lhm_url\ny: !secret admin_pin\n", "config/pyscript/m.py": "# m\n",
         "config/maison.yaml": "base: 1\n", "config/dashboard_zelolar.yaml": "title: ZeloLar\n"}
DEP = {}  # dépendances déjà présentes dans ces tests


def test_installation_neuve_puis_retour_arriere(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    name = _deposer(tmp_path, FILES)
    r = inst.prepare_install(tmp_path, name, DEP)
    assert (tmp_path / "packages/a.yaml").is_file() and (tmp_path / "pyscript/m.py").is_file() and (tmp_path / "pyscript/maison.yaml").is_file()
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert "include_dir_named packages" in cfg and "pyscript:" in cfg and "dashboard_zelolar.yaml" in cfg
    sec = (tmp_path / "secrets.yaml").read_text()
    assert "lhm_url" in sec and "127.0.0.1:9" in sec and "admin_pin" in sec
    assert sorted(r["secrets_ajoutes"]) == ["admin_pin", "lhm_url"]
    inst.rollback(tmp_path, Path(r["sauvegarde"]))
    assert not (tmp_path / "packages/a.yaml").exists() and not (tmp_path / "secrets.yaml").exists() and not (tmp_path / "dashboard_zelolar.yaml").exists()
    assert (tmp_path / "configuration.yaml").read_text() == "default_config:\n"


def test_jamais_d_ecrasement_du_client(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\nhomeassistant:\n  packages: !include_dir_named packages\npyscript:\n", encoding="utf-8")
    (tmp_path / "packages").mkdir(); (tmp_path / "pyscript").mkdir()
    (tmp_path / "packages/a.yaml").write_text("A DU CLIENT\n", encoding="utf-8")
    (tmp_path / "pyscript/maison.yaml").write_text("client: 1\n", encoding="utf-8")
    name = _deposer(tmp_path, FILES)
    r = inst.prepare_install(tmp_path, name, DEP)
    assert (tmp_path / "packages/a.yaml").read_text() == "A DU CLIENT\n" and r["conflits"] == ["packages/a.yaml"]
    assert (tmp_path / "pyscript/maison.yaml").read_text() == "client: 1\n" and "pyscript/maison.yaml" in r["ignores_client"]
    assert (tmp_path / "pyscript/m.py").is_file()


def test_mise_a_jour_seulement_si_non_modifie(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    name = _deposer(tmp_path, FILES)
    inst.prepare_install(tmp_path, name, DEP)
    _deposer(tmp_path, {"config/packages/a.yaml": "nouvelle\n", "config/pyscript/m.py": "# v2\n"})
    (tmp_path / "pyscript/m.py").write_text("# modifie par le client\n", encoding="utf-8")
    r = inst.prepare_install(tmp_path, name, DEP)
    assert (tmp_path / "packages/a.yaml").read_text() == "nouvelle\n" and r["mis_a_jour"] == ["packages/a.yaml"]
    assert (tmp_path / "pyscript/m.py").read_text() == "# modifie par le client\n" and r["conflits"] == ["pyscript/m.py"]
    assert (Path(r["sauvegarde"]) / "files/packages/a.yaml").is_file()


def test_arret_avant_copie_si_config_ambigue(tmp_path):
    (tmp_path / "configuration.yaml").write_text("homeassistant:\n  name: Maison\n", encoding="utf-8")
    name = _deposer(tmp_path, FILES)
    with pytest.raises(PackageError):
        inst.prepare_install(tmp_path, name, DEP)
    assert not (tmp_path / "packages").exists()


def test_sans_package_refus(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    with pytest.raises(PackageError):
        inst.prepare_install(tmp_path, "BR__socle", DEP)
    with pytest.raises(PackageError):
        inst.prepare_install(tmp_path, "", DEP)


def test_bloc_http_proxy_ajoute_ou_laisse(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    r = inst.prepare_install(tmp_path, _deposer(tmp_path, FILES), DEP)
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert "use_x_forwarded_for: true" in cfg and "172.16.0.0/12" in cfg and "http" in r["configuration"]
    inst.rollback(tmp_path, Path(r["sauvegarde"]))
    assert (tmp_path / "configuration.yaml").read_text() == "default_config:\n"


def test_bloc_http_existant_jamais_modifie(tmp_path):
    texte = "default_config:\nhttp:\n  server_port: 8123\n"
    (tmp_path / "configuration.yaml").write_text(texte, encoding="utf-8")
    r = inst.prepare_install(tmp_path, _deposer(tmp_path, FILES), DEP)
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert "server_port: 8123" in cfg and "use_x_forwarded_for" not in cfg and "à compléter" in r["http"]


def test_retrait_bloc_http_importe(tmp_path):
    cfg = tmp_path / "configuration.yaml"
    cfg.write_text("default_config:\n" + inst.HTTP_PROXY_BLOCK, encoding="utf-8")
    assert inst.remove_imported_http_block(tmp_path) is True
    assert "http:" not in cfg.read_text() and "default_config:" in cfg.read_text()
    assert list((tmp_path / "zelolar_backup").glob("configuration.yaml.avant-retrait-http.*"))
    assert inst.remove_imported_http_block(tmp_path) is False   # rien à retirer la seconde fois


def test_retrait_bloc_http_jamais_celui_du_client(tmp_path):
    cfg = tmp_path / "configuration.yaml"
    txt = "http:\n  use_x_forwarded_for: true\n  trusted_proxies:\n    - 10.0.0.1\n"
    cfg.write_text(txt, encoding="utf-8")
    assert inst.remove_imported_http_block(tmp_path) is False
    assert cfg.read_text() == txt


def test_bloc_frontend_icones_ajoute_ou_laisse(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    r = inst.prepare_install(tmp_path, _deposer(tmp_path, FILES), DEP)
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert "extra_module_url:" in cfg and "/local/community/zelolar-icons/zelolar-icons.js" in cfg and "frontend" in r["configuration"]
    inst.rollback(tmp_path, Path(r["sauvegarde"]))
    assert (tmp_path / "configuration.yaml").read_text() == "default_config:\n"


def test_bloc_frontend_haos_complete_sous_les_themes(tmp_path):
    """HAOS fournit déjà « frontend: themes: … » : seules deux lignes sont insérées, dans l'indentation du bloc."""
    texte = "default_config:\n\n# themes\nfrontend:\n  themes: !include_dir_merge_named themes\n\nautomation: !include automations.yaml\n"
    (tmp_path / "configuration.yaml").write_text(texte, encoding="utf-8")
    r = inst.prepare_install(tmp_path, _deposer(tmp_path, FILES), DEP)
    cfg = (tmp_path / "configuration.yaml").read_text()
    assert "themes: !include_dir_merge_named themes" in cfg and "automation: !include automations.yaml" in cfg
    ligne = [l for l in cfg.splitlines() if "extra_module_url" in l][0]
    assert ligne.startswith("  extra_module_url:") and "  - /local/community/zelolar-icons/zelolar-icons.js" in cfg
    assert cfg.index("frontend:") < cfg.index("extra_module_url") < cfg.index("automation:")
    assert "frontend" in r["configuration"]
    import yaml
    class L(yaml.SafeLoader): pass
    for tag in ("!include_dir_merge_named", "!include_dir_named", "!include", "!secret"): L.add_constructor(tag, lambda l, n: None)
    d = yaml.load(cfg, Loader=L)
    assert d["frontend"]["extra_module_url"] == ["/local/community/zelolar-icons/zelolar-icons.js"]
    r2 = inst.add_frontend_icons(cfg)
    assert r2 == (cfg, "déjà présent")   # idempotent
    inst.rollback(tmp_path, Path(r["sauvegarde"]))
    assert (tmp_path / "configuration.yaml").read_text() == texte


def test_bloc_frontend_indentation_quatre_espaces(tmp_path):
    t, res = inst.add_frontend_icons("frontend:\n    themes: x\nhttp:\n  a: 1\n")
    assert res == "ajouté" and "    extra_module_url:\n      - /local/community/zelolar-icons/zelolar-icons.js" in t and t.endswith("http:\n  a: 1\n")


def test_bloc_frontend_extra_module_deja_utilise(tmp_path):
    texte = "frontend:\n  extra_module_url:\n    - /local/x.js\n"
    t, res = inst.add_frontend_icons(texte)
    assert t == texte and "à la main" in res


def test_pack_retire_fichiers_poses_par_nous_enleves(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    deux = dict(FILES, **{"config/packages/musica.yaml": "m: 1\n", "config/pyscript/musica.py": "# mus\n", "config/packages/piscina.yaml": "p: 1\n"})
    inst.prepare_install(tmp_path, _deposer(tmp_path, deux, "CH__confort"), DEP)
    assert (tmp_path / "packages/musica.yaml").is_file()
    (tmp_path / "packages/piscina.yaml").write_text("modifie par le client\n", encoding="utf-8")   # touché par le client : conservé
    r = inst.prepare_install(tmp_path, _deposer(tmp_path, FILES, "CH__socle"), DEP)
    assert sorted(r["retires"]) == ["packages/musica.yaml", "pyscript/musica.py"]
    assert not (tmp_path / "packages/musica.yaml").exists() and not (tmp_path / "pyscript/musica.py").exists()
    assert (tmp_path / "packages/piscina.yaml").read_text() == "modifie par le client\n" and "packages/piscina.yaml" in r["conflits"]
    assert (tmp_path / "packages/a.yaml").is_file()
    assert (Path(r["sauvegarde"]) / "files/packages/musica.yaml").is_file()      # récupérable
    inst.rollback(tmp_path, Path(r["sauvegarde"]))
    assert (tmp_path / "packages/musica.yaml").is_file() and (tmp_path / "pyscript/musica.py").is_file()   # annulation : tout revient


LANG_FILES = {**FILES, "config/packages/b.yaml": "msg: Filtro\n", "config/langues/defaut.txt": "pt\n",
              "config/langues/fr/packages/b.yaml": "msg: Filtre\n", "config/langues/fr/packages/noms_traduits.yaml": "homeassistant: {}\n",
              "config/langues/pt/packages/b.yaml": "msg: Filtro\n", "config/langues/pt/packages/noms_traduits.yaml": "homeassistant:\n  customize: {}\n"}


def test_langue_variantes_remplacent_et_ajoutent(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    name = _deposer(tmp_path, LANG_FILES)
    pkg = tmp_path / "zelolar_package" / name
    assert inst.langue_defaut(pkg) == "pt" and inst.choisir_langue(tmp_path, name, "fr") == "fr" and inst.choisir_langue(tmp_path, name, "en") == "pt"
    inst.prepare_install(tmp_path, name, DEP, "pt")
    assert (tmp_path / "packages/b.yaml").read_text() == "msg: Filtro\n"
    r = inst.prepare_install(tmp_path, name, DEP, "fr")      # changement de langue : fichiers posés par nous, donc mis à jour
    assert (tmp_path / "packages/b.yaml").read_text() == "msg: Filtre\n" and "packages/b.yaml" in r["mis_a_jour"] and not r["conflits"]
    assert "customize" not in (tmp_path / "packages/noms_traduits.yaml").read_text()
    inst.prepare_install(tmp_path, name, DEP, "pt")           # retour : aucun conflit
    assert (tmp_path / "packages/b.yaml").read_text() == "msg: Filtro\n"


def test_langue_fichier_du_client_jamais_ecrase(tmp_path):
    (tmp_path / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
    name = _deposer(tmp_path, LANG_FILES)
    inst.prepare_install(tmp_path, name, DEP, "pt")
    (tmp_path / "packages/b.yaml").write_text("msg: a moi\n", encoding="utf-8")
    r = inst.prepare_install(tmp_path, name, DEP, "fr")
    assert (tmp_path / "packages/b.yaml").read_text() == "msg: a moi\n" and "packages/b.yaml" in r["conflits"]
