"""Accès externe : jeton du tunnel et installation de l'add-on Cloudflared (Supervisor simulé, sans Home Assistant)."""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

_a = types.ModuleType("aiohttp"); _a.ClientSession = object; _a.ClientError = type("ClientError", (Exception,), {}); _a.ClientTimeout = lambda **k: None
sys.modules.setdefault("aiohttp", _a)
_spec = importlib.util.spec_from_file_location("tunnel", Path(__file__).parent.parent / "custom_components/zelolar_hub/tunnel.py")
tn = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(tn)

SECRET = "TUNNEL-SECRET-TOKEN"


class Rep:
    def __init__(self, status, data): self.status, self._d = status, data
    async def json(self, content_type=None): return self._d
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False


class Session:
    def __init__(self, status, data): self.rep = Rep(status, data); self.seen = []
    def get(self, url, headers=None, timeout=None): self.seen.append((url, headers)); return self.rep
    def post(self, url, json=None, headers=None, timeout=None): self.seen.append((url, headers, json)); return self.rep


def test_url_du_hub():
    assert tn.tunnel_url("https://hub.zelolar.app/api/heartbeat.php") == "https://hub.zelolar.app/api/tunnel.php"


def test_jeton_du_tunnel_recu_et_authentifie():
    s = Session(200, {"ok": True, "host": "maresol-i003.zelolar.app", "url": "https://maresol-i003.zelolar.app", "token": SECRET})
    r = asyncio.run(tn.async_fetch_tunnel(s, "https://hub.zelolar.app/api/heartbeat.php", "jeton-install"))
    assert r["token"] == SECRET and r["host"].startswith("maresol-i003") and s.seen[0][1]["Authorization"] == "Bearer jeton-install"


def test_pas_de_tunnel_cote_hub():
    s = Session(404, {"ok": False, "none": True, "error": "aucun accès externe pour cette installation"})
    with pytest.raises(tn.TunnelError) as e:
        asyncio.run(tn.async_fetch_tunnel(s, "https://h/api/heartbeat.php", "t"))
    assert e.value.etape == "hub" and "aucun accès externe" in str(e.value)


def _supervisor(monkeypatch, script):
    calls = []
    async def fake(session, tok, method, path, payload=None, timeout=60):
        calls.append((method, path, payload)); return script(method, path, payload)
    async def fake_text(session, tok, path):
        return f"INF Connection registered {SECRET}\nINF Starting tunnel\n\nINF Registered tunnel connection"
    monkeypatch.setattr(tn, "_sup", fake)
    monkeypatch.setattr(tn, "_sup_text", fake_text)
    monkeypatch.setattr(tn, "SETTLE", 0)
    return calls


def test_installation_complete_de_l_addon(monkeypatch):
    def script(m, p, pl):
        if (m, p) == ("GET", "/addons"): return 200, {"data": {"addons": [{"slug": "core_ssh", "name": "SSH"}]}}
        if (m, p) == ("GET", "/store/addons"): return 200, {"data": {"addons": [{"slug": "9074a8a4_cloudflared", "name": "Cloudflared"}]}}
        return 200, {"result": "ok"}
    calls = _supervisor(monkeypatch, script)
    r = asyncio.run(tn.async_install_addon(None, "sup", SECRET))
    assert r["addon"] == "9074a8a4_cloudflared"
    chemins = [c[:2] for c in calls]
    assert ("POST", "/store/repositories") in chemins and ("POST", "/store/addons/9074a8a4_cloudflared/install") in chemins
    opt = [c for c in calls if c[1].endswith("/options")][0]
    assert opt[2] == {"options": {"additional_hosts": [], "tunnel_token": SECRET}, "boot": "auto"} and [c for c in calls if c[1].endswith("/restart")]


def test_addon_deja_installe_pas_de_reinstallation(monkeypatch):
    def script(m, p, pl):
        if (m, p) == ("GET", "/addons"): return 200, {"data": {"addons": [{"slug": "9074a8a4_cloudflared", "name": "Cloudflared", "version": "2024.1"}]}}
        return 200, {"result": "ok"}
    calls = _supervisor(monkeypatch, script)
    asyncio.run(tn.async_install_addon(None, "sup", SECRET))
    assert not any("/install" in c[1] or "/store" in c[1] for c in calls)


def test_erreur_de_demarrage_signalee_sans_jeton(monkeypatch):
    def script(m, p, pl):
        if (m, p) == ("GET", "/addons"): return 200, {"data": {"addons": [{"slug": "x_cloudflared", "name": "Cloudflared", "version": "1"}]}}
        if p.endswith("/restart") or p.endswith("/start"): return 400, {"message": "Add-on failed to start"}
        return 200, {"result": "ok"}
    _supervisor(monkeypatch, script)
    with pytest.raises(tn.TunnelError) as e:
        asyncio.run(tn.async_install_addon(None, "sup", SECRET))
    assert e.value.etape == "demarrage" and SECRET not in str(e.value)


def test_docker_sans_supervisor():
    with pytest.raises(tn.TunnelError) as e:
        asyncio.run(tn.async_install_addon(None, "", SECRET))
    assert e.value.etape == "supervisor" and SECRET not in str(e.value)
    assert SECRET in tn.docker_command(SECRET) and "--restart unless-stopped" in tn.docker_command(SECRET)


def test_trace_et_journal_de_l_addon_sans_secret(monkeypatch):
    def script(m, p, pl):
        if (m, p) == ("GET", "/addons"): return 200, {"data": {"addons": [{"slug": "x_cloudflared", "name": "Cloudflared", "version": "1"}]}}
        if p.endswith("/info"): return 200, {"data": {"state": "started", "version": "2026.1.0", "boot": "auto"}}
        return 200, {"result": "ok"}
    _supervisor(monkeypatch, script)
    trace = []
    r = asyncio.run(tn.async_install_addon(None, "sup", SECRET, trace))
    assert r["addon_etat"] == "started" and r["addon_version"] == "2026.1.0" and r["addon_demarrage"] == "auto"
    assert r["addon_journal"][-1] == "INF Registered tunnel connection" and len(r["addon_journal"]) == 3
    texte = "\n".join(trace) + "\n".join(r["addon_journal"])
    assert SECRET not in texte and "[masqué]" in texte
    assert any("POST /addons/x_cloudflared/options" in l and "HTTP 200" in l for l in trace)


def test_trace_d_une_erreur_donne_le_message_du_supervisor(monkeypatch):
    def script(m, p, pl):
        if (m, p) == ("GET", "/addons"): return 200, {"data": {"addons": [{"slug": "x_cloudflared", "version": "1"}]}}
        if p.endswith("/restart") or p.endswith("/start"): return 400, {"message": "Add-on failed to start"}
        return 200, {}
    _supervisor(monkeypatch, script)
    trace = []
    with pytest.raises(tn.TunnelError):
        asyncio.run(tn.async_install_addon(None, "sup", SECRET, trace))
    assert any("ERR" in l and "Add-on failed to start" in l for l in trace) and SECRET not in "\n".join(trace)


def test_trace_du_hub_et_masquage():
    s = Session(404, {"ok": False, "error": "aucun accès externe pour cette installation"})
    trace = []
    with pytest.raises(tn.TunnelError):
        asyncio.run(tn.async_fetch_tunnel(s, "https://h/api/heartbeat.php", "t", trace))
    assert "HTTP 404" in trace[0] and "api/tunnel.php" in trace[0]
    assert tn.redact("x eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9abcdef Bearer abc") == "x [masqué] Bearer [masqué]"


def test_port_annonce_au_hub():
    s = Session(200, {"ok": True, "service": "http://homeassistant:80"})
    trace = []
    r = asyncio.run(tn.async_report_port(s, "https://hub.zelolar.app/api/heartbeat.php", "jeton-install", 80, trace))
    assert r == "http://homeassistant:80" and s.seen[0][0].endswith("/api/tunnel.php") and s.seen[0][2] == {"port": 80}
    assert s.seen[0][1]["Authorization"] == "Bearer jeton-install" and "HTTP 200" in trace[0] and "jeton-install" not in trace[0]


def test_port_refuse_par_le_hub_n_interrompt_pas():
    s = Session(400, {"ok": False})
    trace = []
    assert asyncio.run(tn.async_report_port(s, "https://h/api/heartbeat.php", "t", 80, trace)) == "" and "ERR" in trace[0]


def test_supervisor_present_par_socket_sinon_jeton(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False); monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert tn.supervisor_token() == ""                      # HA Container
    monkeypatch.setenv("SUPERVISOR_TOKEN", "abc")
    assert tn.supervisor_token() == "abc"                   # anciennes versions de HA
    monkeypatch.setenv("SUPERVISOR_SOCKET", "/run/supervisor.sock")
    assert tn.supervisor_token() == "socket"                # HA récente : socket Unix, plus de jeton


def test_options_gardent_les_options_actuelles_et_ne_fuitent_pas_le_jeton(monkeypatch):
    def script(m, p, pl):
        if (m, p) == ("GET", "/addons"): return 200, {"data": {"addons": [{"slug": "x_cloudflared", "name": "Cloudflared", "installed": True}]}}
        if (m, p) == ("GET", "/addons/x_cloudflared/info"): return 200, {"data": {"options": {"additional_hosts": [{"hostname": "a", "service": "b"}], "log_level": "info"}}}
        return 200, {"result": "ok"}
    calls = _supervisor(monkeypatch, script)
    asyncio.run(tn.async_install_addon(None, "sup", SECRET))
    opt = [c for c in calls if c[1].endswith("/options")][0][2]["options"]
    assert opt["additional_hosts"] == [{"hostname": "a", "service": "b"}] and opt["log_level"] == "info" and opt["tunnel_token"] == SECRET
    assert "SECRET" not in tn._msg({"message": "Got {'tunnel_token': 'SECRET-123'}"}, 400)
