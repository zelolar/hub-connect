"""Extraction sûre du package d'installation (sans Home Assistant)."""
import importlib.util
import io
import sys
import types
import zipfile
from pathlib import Path

import pytest

_a = types.ModuleType("aiohttp"); _a.ClientSession = object; _a.ClientError = Exception; _a.ClientTimeout = lambda **k: None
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
