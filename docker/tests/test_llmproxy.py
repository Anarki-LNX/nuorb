"""LLM-Proxy (app/nuorb_llmproxy.py): Aliase nuorb/<rolle> nach den Routing-Regeln, Schlüssel nur im Proxy,
Cloud nur mit Freigabe, Tagesbudgets, Verbrauchsprotokoll. Ohne Docker und ohne Cloud: der Proxy läuft als ASGI-App
im Test, Gegenstelle ist der OpenAI-kompatible Mock tools/mock-llm.py (echter HTTP-Server auf 127.0.0.1) bzw.
httpx.MockTransport. Schlüssel sind Platzhalter."""
from __future__ import annotations

import asyncio
import contextlib
import http.server
import ipaddress
import json
import os
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import httpx

from _lade import APP, DOCKER, SRC, lade, temp_ordner

T = temp_ordner("llmproxy")
px = lade("nuorb_llmproxy_test", APP / "nuorb_llmproxy.py", {"NUORB_ADMIN_DIR": str(SRC / "admin")})
OPENAI_KEY = "sk-proj-" + "P" * 40
MOCK_KEY = "mock-schluessel-123456"
_n = [0]

# Netz der Tests: Namen, eigene Adressen und Lauscher kommen aus diesen Ersatzfunktionen (kein DNS). Tests mit echten
# Servern auf 127.0.0.1 schalten mit echtes_netz() auf die echten Funktionen um.
ECHT = {n: getattr(px, n, None) for n in ("resolve_ips", "own_ip", "listener_uids")}
NAMEN = {"llm.example.org": ["93.184.216.34"]}


def _ips(host, port):
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        if host not in NAMEN:
            raise OSError(f"kein DNS im Test: {host}") from None
        return list(NAMEN[host])


px.resolve_ips = _ips
px.own_ip = lambda ip: ipaddress.ip_address(ip).is_loopback
px.listener_uids = lambda port: {4242}


@contextlib.contextmanager
def ersetzt(**fns):
    alt = {n: getattr(px, n) for n in fns}
    for n, f in fns.items():
        setattr(px, n, f)
    try:
        yield
    finally:
        for n, f in alt.items():
            setattr(px, n, f)


def echtes_netz():
    return ersetzt(**{n: f for n, f in ECHT.items() if f})


def lauscher(uids):
    return ersetzt(listener_uids=uids if callable(uids) else lambda port: set(uids))


def namen(tabelle, fragen=None):
    def ips(host, port):
        if host in tabelle:
            if fragen is not None:
                fragen.append(host)
            return list(tabelle[host])
        return _ips(host, port)
    return ersetzt(resolve_ips=ips)


def bestaetige(u, tid, *, url, cloud):
    """Bestätigte Zieladresse direkt ablegen (der Stand dae2326 kennt das nicht: dann nichts tun). Loopback: Besitzer
    des Lauschers wie im Panel."""
    if not hasattr(px, "save_targets"):
        return
    owner = None
    if "//127." in url or "//[::1]" in url:
        owner = sorted(px.listener_uids(int(url.rsplit(":", 1)[1].split("/")[0])))
    tg = px.load_targets(u.state)
    tg[tid] = {"url": url, "cloud": cloud, "owner": owner, "confirmed": 1}
    px.save_targets(u.state, tg)


def frei() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Umgebung:
    def __init__(self, mock_port: int = 9, roles=None, fallback=None, bestaetigt=True):
        _n[0] += 1
        self.d = T / f"u{_n[0]}"
        (self.d / "data").mkdir(parents=True)
        self.state = str(self.d / "state")
        (self.d / "data/config.yaml").write_text(
            "model:\n  provider: custom:pc-ollama\nproviders:\n"
            f"  pc-ollama:\n    name: Mock\n    api: http://127.0.0.1:{mock_port}/v1\n    api_key: {MOCK_KEY}\n"
            "  fremd:\n    name: Fremd\n    api: https://llm.example.org/v1\n    key_env: NUORB_EP_FREMD_API_KEY\n"
            "  lan:\n    name: LAN\n    api: http://192.168.1.50:8080/v1\n")
        (self.d / "data/.env").write_text(f"API_SERVER_KEY=intern-geheim\nOPENAI_API_KEY={OPENAI_KEY}\n")
        rt = {"schema": 1, "roles": roles if roles is not None else {
            "coding": {"target": "local", "model": "mock-nuorb"},
            "architecture": {"target": "openai", "model": "gpt-test"},
            "docs": {"target": "ep:fremd", "model": "m"},
            "security_review": {"target": "anthropic", "model": "claude-x"},
            "summaries": {"target": "gemini", "model": "gemini-x"}}, "fallback": fallback or []}
        (self.d / "data/routing.json").write_text(json.dumps(rt))
        self.res = px.Resolver(str(self.d / "data/config.yaml"), str(self.d / "data/.env"),
                               str(self.d / "data/routing.json"))
        if bestaetigt:                                          # wie nach der Bestätigung im Panel (Review W1)
            bestaetige(self, "local", url=f"http://127.0.0.1:{mock_port}/v1", cloud=False)
            bestaetige(self, "ep:lan", url="http://192.168.1.50:8080/v1", cloud=False)
            bestaetige(self, "ep:fremd", url="https://llm.example.org/v1", cloud=True)

    def freigeben(self, *rollen):
        """Cloud je Rolle ausdrücklich erlauben (Review W3: ohne Eintrag in routes.json ist sie gesperrt)."""
        px.save_routes(self.state, {"roles": {r: {"allow_cloud": True} for r in rollen}})

    def ziele(self):
        return px.providers_module().targets(self.res.config().get("providers") or {}, "pc-ollama")

    def client(self, roles=("coding",), **kw):
        return px.issue_client(self.state, "test", list(roles), **kw)

    def app(self, transport=None):
        return px.make_app(self.res, self.state, transport=transport)


def ruf(app, method, path, token=None, js=None, headers=None):
    async def go():
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy") as c:
            return await c.request(method, path, json=js, headers=h)
    return asyncio.run(go())


def chat(model="nuorb/coding", **extra):
    return {"model": model, "messages": [{"role": "user", "content": "Hallo GEHEIMER_INHALT"}], **extra}


class Mitschnitt:
    """Gegenstelle als MockTransport: merkt sich die Anfragen."""

    def __init__(self, status=200, body=None, stream=False):
        self.reqs, self.status, self.body, self.stream = [], status, body, stream

    def __call__(self, req):
        self.reqs.append(req)
        if self.stream:
            data = (b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                    b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":4,"total_tokens":7}}\n\n'
                    b"data: [DONE]\n\n")
            return httpx.Response(self.status, content=data, headers={"content-type": "text/event-stream"})
        return httpx.Response(self.status, json=self.body if self.body is not None else {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 6, "total_tokens": 11}})


class Zugang(unittest.TestCase):
    def test_token_noetig_und_nur_als_hash(self):
        u = Umgebung()
        cid, token = u.client()
        app = u.app(httpx.MockTransport(Mitschnitt()))
        self.assertEqual(ruf(app, "GET", "/v1/models").status_code, 401)
        self.assertEqual(ruf(app, "GET", "/v1/models", "nuorbp_falsch_falsch").status_code, 401)
        self.assertEqual(ruf(app, "GET", "/v1/models", token).status_code, 200)
        f = os.path.join(u.state, "clients.json")
        self.assertNotIn(token, open(f).read())
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(u.state).st_mode), 0o700)
        self.assertTrue(px.revoke_client(u.state, cid))
        self.assertEqual(ruf(app, "GET", "/v1/models", token).status_code, 401)

    def test_manipulierte_clients_fail_closed(self):
        u = Umgebung()
        _, token = u.client()
        f = os.path.join(u.state, "clients.json")
        app = u.app(httpx.MockTransport(Mitschnitt()))
        os.chmod(f, 0o644)
        self.assertEqual(ruf(app, "GET", "/v1/models", token).status_code, 500)
        os.chmod(f, 0o600)
        d = json.load(open(f))
        d["clients"][next(iter(d["clients"]))]["allow_cloud"] = "ja"
        open(f, "w").write(json.dumps(d))
        os.chmod(f, 0o600)
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 500)
        with self.assertRaises(ValueError):
            px.issue_client(u.state, "x", ["boss"])

    def test_modellliste_nur_freigegebene_rollen(self):
        u = Umgebung()
        _, token = u.client(roles=("coding", "docs", "tests"))
        d = ruf(u.app(), "GET", "/v1/models", token).json()
        self.assertEqual([m["id"] for m in d["data"]], ["nuorb/coding", "nuorb/docs"])   # tests ohne Regel
        self.assertEqual(d["data"][0]["nuorb"], {"target": "Lokales Gehirn", "cloud": False, "confirmed": True, "source": "routing.json",
                                                 "allow_cloud": False, "fallback": []})


class Anfragen(unittest.TestCase):
    def test_kopfzeilen_und_felder(self):
        u = Umgebung()
        u.freigeben("architecture")
        _, token = u.client(roles=("architecture",), allow_cloud=True)
        m = Mitschnitt()
        r = ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat("nuorb/architecture"),
                headers={"Cookie": "sitzung=1", "X-Api-Key": "fremd", "OpenAI-Organization": "org-x"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["x-nuorb-target"], "openai")
        req = m.reqs[0]
        self.assertEqual(str(req.url), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(req.headers["authorization"], f"Bearer {OPENAI_KEY}")   # Schlüssel erst hier
        for h in ("cookie", "x-api-key", "openai-organization"):
            self.assertNotIn(h, req.headers)
        sent = json.loads(req.content)
        self.assertEqual(sent["model"], "gpt-test")
        self.assertNotIn(OPENAI_KEY, r.text)

    def test_ablehnungen(self):
        u = Umgebung()
        _, token = u.client(roles=("coding", "architecture", "security_review", "tests"))
        m = Mitschnitt()
        app = u.app(httpx.MockTransport(m))
        faelle = [(chat(tools_extra=1), 400), (chat(n=2), 400), (chat(stream="ja"), 400), ({"model": "nuorb/coding"}, 400),
                  (chat("gpt-4o"), 404), (chat("nuorb/boss"), 404), (chat("nuorb/docs"), 403), (chat("nuorb/tests"), 404),
                  (chat("nuorb/architecture"), 403),            # Cloud ohne Freigabe
                  (chat("nuorb/security_review"), 400),         # Anthropic nicht im Proxy
                  ([1, 2], 400)]
        for body, code in faelle:
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, body).status_code, code)
        self.assertEqual(m.reqs, [])                           # nichts ging nach außen
        gross = chat()
        gross["messages"][0]["content"] = "x" * (px.MAX_BODY + 10)
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, gross).status_code, 413)

    def test_vertraulich_bleibt_lokal(self):
        u = Umgebung()
        u.freigeben("architecture", "coding")
        _, token = u.client(roles=("architecture", "coding"), allow_cloud=True)
        m = Mitschnitt()
        app = u.app(httpx.MockTransport(m))
        r = ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/architecture"), headers={"X-NuOrb-Sensitive": "1"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(m.reqs, [])
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/coding"),
                             headers={"X-NuOrb-Sensitive": "1"}).status_code, 200)

    def test_anbieter_besonderheiten(self):
        u = Umgebung()
        u.freigeben("summaries", "security_review", "docs")
        _, token = u.client(roles=("summaries", "security_review", "docs"), allow_cloud=True)
        m = Mitschnitt()
        app = u.app(httpx.MockTransport(m))
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/summaries")).status_code, 502)
        (u.d / "data/.env").write_text("GEMINI_API_KEY=AIza" + "G" * 35 + "\n")
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/summaries")).status_code, 200)
        self.assertEqual(str(m.reqs[-1].url),
                         "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        r = ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/security_review"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("Anthropic", r.json()["error"]["message"])
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/docs")).status_code, 200)
        self.assertNotIn("authorization", m.reqs[-1].headers)   # eigener Endpunkt ohne gesetzten Schlüssel

    def test_fehler_der_gegenstelle_ohne_schluessel(self):
        u = Umgebung()
        u.freigeben("architecture")
        _, token = u.client(roles=("architecture",), allow_cloud=True)
        for status, body in ((401, {"error": f"bad key {OPENAI_KEY}"}), (500, {"x": "Bearer sk-abcdefghijklmnop"})):
            r = ruf(u.app(httpx.MockTransport(Mitschnitt(status, body))), "POST", "/v1/chat/completions", token,
                    chat("nuorb/architecture"))
            self.assertEqual(r.status_code, status)
            self.assertNotIn(OPENAI_KEY, r.text)
            self.assertNotIn("sk-abcdefghijklmnop", r.text)

        def umleiten(req):
            return httpx.Response(307, headers={"location": "https://evil.example/v1/chat/completions"})
        r = ruf(u.app(httpx.MockTransport(umleiten)), "POST", "/v1/chat/completions", token, chat("nuorb/architecture"))
        self.assertEqual(r.status_code, 502)

        def weg(req):
            raise httpx.ConnectError("x", request=req)
        self.assertEqual(ruf(u.app(httpx.MockTransport(weg)), "POST", "/v1/chat/completions", token,
                             chat("nuorb/architecture")).status_code, 502)

    def test_endpunkt_mit_fremdem_schluesselnamen(self):
        """Review P1: der Proxy nimmt den Schlüsselnamen aus dem Eintragsnamen, nie aus dem Eintrag."""
        u = Umgebung()
        (u.d / "data/config.yaml").write_text(
            "providers:\n  pc-ollama:\n    name: Mock\n    api: http://127.0.0.1:9/v1\n"
            "  fremd:\n    name: Fremd\n    api: https://llm.example.org/v1\n    key_env: OPENAI_API_KEY\n")
        u.freigeben("docs")
        _, token = u.client(roles=("docs",), allow_cloud=True)
        m = Mitschnitt()
        self.assertEqual(ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token,
                             chat("nuorb/docs")).status_code, 200)
        self.assertNotIn("authorization", m.reqs[0].headers)       # OPENAI_API_KEY geht nicht an llm.example.org

    def test_routing_kaputt_fail_closed(self):
        u = Umgebung()
        _, token = u.client()
        (u.d / "data/routing.json").write_text("{kaputt")
        m = Mitschnitt()
        self.assertEqual(ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat()).status_code, 503)
        self.assertEqual(m.reqs, [])


class Budget(unittest.TestCase):
    def test_anfragen_und_token_je_tag(self):
        u = Umgebung()
        _, token = u.client(requests_day=2)
        m = Mitschnitt()
        app = u.app(httpx.MockTransport(m))
        codes = [ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(len(m.reqs), 2)                       # die dritte ging nicht raus
        # Budget reicht für die reservierte Eingabe (Bytes/4), nicht mehr für eine zweite nach den 11 Token der ersten
        cid2, token2 = u.client(tokens_day=len(httpx.Request("POST", "http://p", json=chat()).content) // 4 + 5)
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token2, chat()).status_code, 200)   # 11 Token
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token2, chat()).status_code, 429)
        neu = px.Usage(u.state)                                # nach Neustart aus dem Protokoll
        self.assertEqual(neu.of(cid2), {"tokens": 11, "requests": 1})

    def test_protokoll_ohne_inhalte(self):
        u = Umgebung()
        u.freigeben("architecture")
        cid, token = u.client(roles=("architecture",), allow_cloud=True)
        ruf(u.app(httpx.MockTransport(Mitschnitt(stream=True))), "POST", "/v1/chat/completions", token,
            chat("nuorb/architecture", stream=True))
        f = os.path.join(u.state, "usage.jsonl")
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        text = open(f).read()
        self.assertNotIn("GEHEIMER_INHALT", text)
        self.assertNotIn(OPENAI_KEY, text)
        e = json.loads(text.splitlines()[-1])
        self.assertEqual((e["client"], e["role"], e["target"], e["total"], e["estimated"]),
                         (cid, "architecture", "openai", 7, False))

    def test_stream_verlangt_usage(self):
        u = Umgebung()
        u.freigeben("architecture")
        _, token = u.client(roles=("architecture",), allow_cloud=True)
        m = Mitschnitt(stream=True)
        r = ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token,
                chat("nuorb/architecture", stream=True, stream_options={"include_usage": False}))
        self.assertIn(b"[DONE]", r.content)
        self.assertEqual(json.loads(m.reqs[0].content)["stream_options"], {"include_usage": True})


class MockE2E(unittest.TestCase):
    """Echte HTTP-Strecke: Proxy (ASGI) → tools/mock-llm.py auf 127.0.0.1 (OpenAI-kompatibel, verlangt Bearer-Key)."""

    @classmethod
    def setUpClass(cls):
        cls.port = frei()
        env = {**os.environ, "MOCK_KIND": "llamacpp", "MOCK_API_KEY": MOCK_KEY}
        cls.proc = subprocess.Popen([sys.executable, "-I", str(DOCKER / "tools/mock-llm.py"), str(cls.port)], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)

    def test_ohne_und_mit_stream(self):
        u = Umgebung(self.port)
        cid, token = u.client()
        app = u.app()
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Testantwort vom Mock-Gehirn", r.json()["choices"][0]["message"]["content"])
        r = ruf(app, "POST", "/v1/chat/completions", token, chat(stream=True))
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"data: [DONE]", r.content)
        self.assertEqual(app.state.usage.of(cid), {"tokens": 44, "requests": 2})   # usage des Mocks: 22 je Anfrage

    def test_falscher_schluessel_der_gegenstelle(self):
        u = Umgebung(self.port)
        (u.d / "data/config.yaml").write_text(
            f"providers:\n  pc-ollama:\n    name: Mock\n    api: http://127.0.0.1:{self.port}/v1\n    api_key: falsch-123456\n"
            "  fremd:\n    name: Fremd\n    api: https://llm.example.org/v1\n")
        _, token = u.client()
        r = ruf(u.app(), "POST", "/v1/chat/completions", token, chat())
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("falsch-123456", r.text)


class Einbindung(unittest.TestCase):
    """Betrieb: HFS-Resolver, Übergabe an hermescode, Panel-API, s6-Dienst."""

    def test_hfs_resolver_liest_nur_ueber_den_dienst(self):
        import base64
        import errno
        u = Umgebung()
        calls = []

        class Fake:
            def call(self, op, **kw):
                calls.append((op, kw["path"]))
                if kw["path"].endswith("config.yaml"):
                    return {"data": base64.b64encode((u.d / "data/config.yaml").read_bytes()).decode()}
                if kw["path"].endswith(".env"):
                    raise OSError(errno.ENOENT, "fehlt")
                raise AssertionError(kw["path"])
        res = px.HfsResolver("/opt/data/config.yaml", "/opt/data/.env", str(u.d / "data/routing.json"), client=Fake())
        self.assertIn("providers", res.config())
        self.assertEqual(res.env("OPENAI_API_KEY"), "")
        self.assertIn("coding", res.routing_raw())                    # routing.json direkt (Bereich von nuorb)
        self.assertEqual(calls, [("read", "/opt/data/config.yaml"), ("read", "/opt/data/.env")])

        class Weg:
            def call(self, op, **kw):
                raise OSError(errno.ECONNREFUSED, "Hermes-Dateidienst nicht erreichbar")
        res = px.HfsResolver("/opt/data/config.yaml", "/opt/data/.env", str(u.d / "data/routing.json"), client=Weg())
        with self.assertRaises(px.ProxyError) as cm:
            res.config()
        self.assertEqual(cm.exception.status, 503)

    def test_uebergabe_an_hermescode(self):
        u = Umgebung()
        out = u.d / "llmproxy-out"
        out.mkdir()
        os.chmod(out, 0o2750)
        alt = px.HANDOFF_DIR
        px.HANDOFF_DIR = str(out)
        try:
            cid, token = px.issue_client(u.state, "coding", ["coding"], handoff="coding")
            f = out / "coding.token"
            self.assertEqual(f.read_text(), token + "\n")
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o640)
            self.assertEqual(f.stat().st_gid, out.stat().st_gid)
            self.assertEqual(px.load_clients(u.state)[cid]["handoff"], str(f))
            self.assertNotIn(token, open(os.path.join(u.state, "clients.json")).read())
            cid2, token2 = px.issue_client(u.state, "coding", ["coding"], handoff="coding")   # ersetzt atomar
            self.assertEqual(f.read_text(), token2 + "\n")
            self.assertEqual(sorted(x.name for x in out.iterdir()), ["coding.token"])
            os.chmod(out, 0o750)                                       # ohne setgid: abgelehnt, nichts angelegt
            with self.assertRaises(ValueError):
                px.issue_client(u.state, "coding", ["coding"], handoff="coding")
            os.chmod(out, 0o2770)                                      # für die Gruppe beschreibbar: abgelehnt
            with self.assertRaises(ValueError):
                px.handoff_token("coding", "x" * 20)
            os.chmod(out, 0o2750)
            for bad in ("../x", "Coding", "", "a/b"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    px.handoff_token(bad, "x" * 20)
            (out / "falle.token").symlink_to(u.d / "data/.env")       # Symlink am Ziel wird ersetzt, nicht verfolgt
            px.handoff_token("falle", "neu-token-123456")
            self.assertFalse((out / "falle.token").is_symlink())
            self.assertIn("OPENAI_API_KEY", (u.d / "data/.env").read_text())
            px.HANDOFF_DIR = str(u.d / "fehlt")
            with self.assertRaises(ValueError):
                px.handoff_token("coding", "x" * 20)
        finally:
            px.HANDOFF_DIR = alt
        self.assertEqual(len(px.load_clients(u.state)), 2)

    def test_panel_api(self):
        u = Umgebung()
        app = u.app(httpx.MockTransport(Mitschnitt()))
        o = px.panel_api("overview", state_dir=u.state)
        self.assertEqual((o["clients"], o["usage"]["rows"], o["single_process"]), ([], [], True))
        for body in ({"name": "x", "roles": ["coding"], "allow_cloud": True},            # ohne Rückfrage
                     {"name": "x", "roles": []}, {"name": "x", "roles": ["boss"]}, {"name": "x", "roles": ["coding"], "tokens_day": -1},
                     {"name": "x", "roles": ["coding"], "tokens_day": "5"}, {"name": "x", "roles": ["coding"], "extra": 1},
                     {"name": "", "roles": ["coding"]}, {"name": "x", "roles": ["coding"], "allow_cloud": "ja"}):
            with self.subTest(body=body), self.assertRaises(px.PanelError):
                px.panel_api("create", body, state_dir=u.state)
        r = px.panel_api("create", {"name": "Coding", "roles": ["coding"], "allow_cloud": True, "confirm_cloud": True,
                                    "tokens_day": 1000, "requests_day": 5}, state_dir=u.state)
        self.assertTrue(r["token"].startswith("nuorbp_"))
        o = px.panel_api("overview", state_dir=u.state)
        self.assertNotIn(r["token"], json.dumps(o))
        self.assertNotIn("token_sha256", json.dumps(o))
        c = o["clients"][0]
        self.assertEqual((c["name"], c["allow_cloud"], c["budget"]), ("Coding", True, {"tokens_day": 1000, "requests_day": 5}))
        ruf(app, "POST", "/v1/chat/completions", r["token"], chat())
        rows = px.panel_api("overview", state_dir=u.state)["usage"]["rows"]
        self.assertEqual((rows[0]["client"], rows[0]["role"], rows[0]["requests"], rows[0]["tokens"]),
                         (r["id"], "coding", 1, 11))
        with self.assertRaises(px.PanelError):
            px.panel_api("revoke", {}, r["id"], state_dir=u.state)
        with self.assertRaises(px.PanelError):
            px.panel_api("revoke", {"confirm": True}, "c_000000000000", state_dir=u.state)
        px.panel_api("revoke", {"confirm": True}, r["id"], state_dir=u.state)
        self.assertEqual(ruf(app, "GET", "/v1/models", r["token"]).status_code, 401)   # sofort ungültig

    def test_dienst_und_umgebung(self):
        rc = DOCKER / "rootfs/etc/s6-overlay/s6-rc.d"
        run = (rc / "nuorb-llmproxy/run").read_text()
        self.assertTrue(os.access(rc / "nuorb-llmproxy/run", os.X_OK))
        self.assertEqual((rc / "nuorb-llmproxy/type").read_text().strip(), "longrun")
        for dep in ("nuorb-init", "nuorb-hfs"):
            self.assertTrue((rc / f"nuorb-llmproxy/dependencies.d/{dep}").is_file())
        self.assertTrue((rc / "user2/contents.d/nuorb-llmproxy").is_file())
        self.assertIn("setpriv --reuid=nuorb --regid=nuorb --init-groups --inh-caps=-all", run)
        self.assertNotIn("ambient-caps", run)
        self.assertIn("umask 027", run)
        self.assertLess(run.index(". /opt/nuorb/bin/nuorb-env"), run.index("\ndrop_init_env\n"))
        self.assertIn("nuorb_llmproxy.py serve", run)
        env = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-env").read_text()
        self.assertIn('"${LLMPROXY_PORT:=8650}"', env)
        self.assertRegex(env, r"export NUORB_LANG .*LLMPROXY_PORT")
        self.assertIn('LLMPROXY_PORT: "19650"', (DOCKER / "compose.test.yaml").read_text())
        src = (APP / "nuorb_llmproxy.py").read_text()
        self.assertIn('host="127.0.0.1"', src)
        self.assertNotIn("--host", src)                                  # nicht umstellbar
        self.assertEqual(px.PORT, int(os.environ.get("LLMPROXY_PORT") or 8650))
        sec = (DOCKER / "tools/sec-e2e-files.sh").read_text()
        for teil in ("nuorb-llmproxy", "0100007F", "401", "clients.json nuorb 0600", "usage.jsonl"):
            self.assertIn(teil, sec)

    def test_layout(self):
        fs = lade("nuorb_fsops_llmproxy", APP / "nuorb_fsops.py", {})
        U, G = os.getuid(), os.getgid()
        ohne = fs.Ids(U, G, U, G, U, G, U, G)
        self.assertIn(("nuorb/llmproxy", U, G, 0o700), fs.layout_dirs(ohne))
        self.assertNotIn("llmproxy-out", [r[0] for r in fs.workspace_dirs(ohne)])
        mit = fs.Ids(U, G, U, G, U, G, U, G, G)
        self.assertIn(("llmproxy-out", U, G, 0o2750), fs.workspace_dirs(mit))


LOKAL, LAN, OPENAI, FREMD = "127.0.0.1", "192.168.1.50", "api.openai.com", "llm.example.org"


class Weiche:
    """Gegenstelle je Host: 200 (Standard), "weg" (Verbindungsfehler) oder ein HTTP-Status. Merkt sich Anfragen."""

    def __init__(self, usage=True, cost=None, **by_host):
        self.reqs, self.by, self.usage, self.cost = [], by_host, usage, cost

    def hosts(self):
        return [r.url.host for r in self.reqs]

    def __call__(self, req):
        self.reqs.append(req)
        act = self.by.get(req.url.host.replace(".", "_"), 200)
        if act == "weg":
            raise httpx.ConnectError("x", request=req)
        if act != 200:
            return httpx.Response(act, json={"error": {"message": "nein"}})
        body = {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
        if self.usage:
            body["usage"] = {"prompt_tokens": 1000, "completion_tokens": 2000, "total_tokens": 3000}
            if self.cost is not None:
                body["usage"]["cost"] = self.cost
        return httpx.Response(200, json=body)


def H(host):
    return host.replace(".", "_")


def zeilen(u):
    f = os.path.join(u.state, "usage.jsonl")
    return [json.loads(x) for x in open(f).read().splitlines()] if os.path.exists(f) else []


L = {"target": "local", "model": "mock-nuorb"}
LANR = {"target": "ep:lan", "model": "lan-m"}
CLOUD = {"target": "openai", "model": "gpt-test"}


class Routing(unittest.TestCase):
    def setUp(self):
        self.u = Umgebung()

    def routes(self, roles, **extra):
        return px.save_routes(self.u.state, {"roles": roles, **extra})

    def test_ohne_routes_wie_bisher(self):
        _, token = self.u.client()
        m = Weiche()
        r = ruf(self.u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.headers["x-nuorb-role"], r.headers["x-nuorb-route"], r.headers["x-nuorb-route-reason"],
                          r.headers["x-nuorb-target"]), ("coding", "primary", "primary", "local"))
        e = zeilen(self.u)[-1]
        self.assertEqual((e["role"], e["route"], e["reason"], e["reason_text"]), ("coding", "primary", "primary", "primär"))
        self.assertFalse(os.path.exists(os.path.join(self.u.state, "routes.json")))

    def test_fallback_primaer_nicht_erreichbar(self):
        cid, token = self.u.client()
        self.routes({"coding": {"fallback": [LANR]}})          # primär bleibt die Panel-Regel (lokal)
        m = Weiche(**{H(LOKAL): "weg"})
        app = self.u.app(httpx.MockTransport(m))
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(m.hosts(), [LOKAL, LAN])
        self.assertEqual((r.headers["x-nuorb-route"], r.headers["x-nuorb-route-reason"], r.headers["x-nuorb-target"]),
                         ("fallback:1", "fallback:unreachable", "ep:lan"))
        z = zeilen(self.u)
        self.assertEqual([(e["route"], e.get("final", True), e["status"]) for e in z],
                         [("primary", False, 502), ("fallback:1", True, 200)])
        self.assertEqual(z[-1]["reason_text"], "fallback: primär nicht erreichbar (ConnectError)")
        self.assertEqual(app.state.usage.of(cid), {"tokens": 3000, "requests": 1})   # Fehlversuch zählt nicht
        self.assertEqual(px.Usage(self.u.state).of(cid), {"tokens": 3000, "requests": 1})
        rows = px.usage_summary(self.u.state)["rows"]
        self.assertEqual((rows[0]["requests"], rows[0]["attempts_failed"], rows[0]["fallbacks"]), (1, 1, 1))
        for st in (500, 503, 429):                               # auch im Stream
            with self.subTest(st=st):
                m = Weiche(**{H(LOKAL): st})
                r = ruf(self.u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat(stream=True))
                self.assertEqual((r.status_code, r.headers["x-nuorb-route-reason"]), (200, "fallback:upstream_status"))
        m = Weiche(**{H(LOKAL): 400})                            # Anfragefehler: kein Fallback
        r = ruf(self.u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat())
        self.assertEqual((r.status_code, m.hosts()), (400, [LOKAL]))
        self.assertEqual(r.json()["nuorb"]["route"], "primary")
        m = Weiche(**{H(LOKAL): "weg", H(LAN): "weg"})          # alles weg: 502, beide Versuche protokolliert
        r = ruf(self.u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat())
        self.assertEqual((r.status_code, m.hosts(), r.headers["x-nuorb-route"]), (502, [LOKAL, LAN], "fallback:1"))

    def test_cloud_regel_alle_kombinationen(self):
        """M13-03: Cloud nur mit Freigabe von Client UND Rolle und nie bei X-NuOrb-Sensitive: 1, auch nicht als
        Fallback. Drei Ketten: nur Cloud, lokal → Cloud (lokal fällt aus), Cloud → lokal."""
        ketten = {"nur_cloud": ({"primary": CLOUD}, {}),
                  "lokal_dann_cloud": ({"primary": L, "fallback": [CLOUD]}, {H(LOKAL): "weg"}),
                  "cloud_dann_lokal": ({"primary": CLOUD, "fallback": [L]}, {})}
        n = 0
        for kette, (entry, by) in ketten.items():
            for c_ok in (False, True):
                for r_ok in (False, True):
                    for sens in (False, True):
                        n += 1
                        with self.subTest(kette=kette, client=c_ok, rolle=r_ok, sensibel=sens):
                            u = Umgebung()
                            _, token = u.client(roles=("coding",), allow_cloud=c_ok)
                            px.save_routes(u.state, {"roles": {"coding": {**entry, "allow_cloud": r_ok}}})
                            m = Weiche(**by)
                            r = ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat(),
                                    headers={"X-NuOrb-Sensitive": "1"} if sens else {})
                            erlaubt = c_ok and r_ok and not sens
                            grund = "sensitive" if sens else "cloud_client" if not c_ok else "cloud_role"
                            if not erlaubt:
                                self.assertNotIn(OPENAI, m.hosts())
                                self.assertNotIn("authorization", [h for q in m.reqs for h in q.headers
                                                                   if q.url.host == OPENAI])
                            if kette == "nur_cloud":
                                self.assertEqual(r.status_code, 200 if erlaubt else 403, r.text)
                                if not erlaubt:
                                    self.assertEqual(m.reqs, [])
                                    self.assertEqual(r.json()["nuorb"]["skipped"][0]["reason"], grund)
                            elif kette == "lokal_dann_cloud":
                                self.assertEqual(r.status_code, 200 if erlaubt else 502, r.text)
                                self.assertEqual(m.hosts(), [LOKAL, OPENAI] if erlaubt else [LOKAL])
                                if erlaubt:
                                    self.assertEqual(r.headers["x-nuorb-route-reason"], "fallback:unreachable")
                            else:
                                self.assertEqual(r.status_code, 200, r.text)
                                self.assertEqual(m.hosts(), [OPENAI] if erlaubt else [LOKAL])
                                self.assertEqual(r.headers["x-nuorb-route-reason"],
                                                 "primary" if erlaubt else "local_forced:" + grund)
                                if not erlaubt:
                                    e = zeilen(u)[-1]
                                    self.assertEqual((e["route"], e["cloud"]), ("fallback:1", False))
                                    self.assertTrue(e["reason_text"].startswith("lokal erzwungen: "))
        self.assertEqual(n, 24)

    def test_sensibel_lokal_erzwungen_text(self):
        _, token = self.u.client(allow_cloud=True)
        self.routes({"coding": {"primary": CLOUD, "fallback": [L], "allow_cloud": True}})
        r = ruf(self.u.app(httpx.MockTransport(Weiche())), "POST", "/v1/chat/completions", token, chat(),
                headers={"X-NuOrb-Sensitive": "1"})
        self.assertEqual(zeilen(self.u)[-1]["reason_text"], "lokal erzwungen: sensibel")
        self.assertEqual(r.headers["x-nuorb-route-reason"], "local_forced:sensitive")

    def test_panel_regel_ohne_routes_eintrag_und_mit(self):
        """Cloud-Regel aus routing.json: nur mit Eintrag samt allow_cloud in routes.json, sonst gesperrt (W3)."""
        _, token = self.u.client(roles=("architecture",), allow_cloud=True)
        m = Weiche()
        app = self.u.app(httpx.MockTransport(m))
        for eintrag in ({}, {"architecture": {}}):
            self.routes(eintrag)
            r = ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/architecture"))
            self.assertEqual((r.status_code, r.json()["nuorb"]["skipped"][0]["reason"]), (403, "cloud_role"))
        self.assertEqual(m.reqs, [])
        self.routes({"architecture": {"allow_cloud": True}})
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/architecture")).status_code, 200)

    def test_fallback_ohne_primaer_und_unbrauchbares_ziel(self):
        _, token = self.u.client(roles=("tests", "summaries"), allow_cloud=True)
        self.routes({"tests": {"fallback": [LANR]},                           # keine Panel-Regel für tests
                     "summaries": {"fallback": [L], "allow_cloud": True}})    # gemini ohne Schlüssel
        app = self.u.app(httpx.MockTransport(Weiche()))
        r = ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/tests"))
        self.assertEqual((r.status_code, r.headers["x-nuorb-route-reason"]), (200, "fallback:no_primary"))
        r = ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/summaries"))
        self.assertEqual((r.status_code, r.headers["x-nuorb-route-reason"]), (200, "fallback:no_key"))
        self.routes({"tests": {"fallback": [{"target": "ep:weg", "model": "x"}]}})   # Ziel gibt es nicht
        r = ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/tests"))
        self.assertEqual(r.status_code, 503)

    def test_routes_fail_closed(self):
        _, token = self.u.client()
        self.routes({"coding": {"fallback": [LANR]}})
        f = os.path.join(self.u.state, "routes.json")
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        m = Weiche()
        app = self.u.app(httpx.MockTransport(m))
        os.chmod(f, 0o640)
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 503)
        self.assertEqual(ruf(app, "GET", "/v1/models", token).status_code, 503)
        os.chmod(f, 0o600)
        with open(f, "w") as fh:
            fh.write('{"roles": {"coding": {"allow_cloud": "ja"}}}')
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 503)
        os.unlink(f)
        os.symlink(os.path.join(self.u.d, "data/routing.json"), f)
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 503)
        self.assertEqual(m.reqs, [])

    def test_routes_pruefung(self):
        tg = px.providers_module().targets({}, "pc-ollama")
        gut = {"roles": {"coding": {"primary": L, "fallback": [CLOUD], "allow_cloud": True}},
               "prices": {"openai": {"gpt-test": {"input_per_mtok": 1, "output_per_mtok": 2.5}}}, "currency": "EUR",
               "limits": {"parallel_client": 2}}
        self.assertEqual(px.check_routes(gut, tg)["roles"]["coding"]["fallback"], [CLOUD])
        schlecht = [{"roles": {"boss": {}}}, {"roles": {"coding": {"fallback": [L] * 4}}},
                    {"roles": {"coding": {"primary": {"target": "Böse", "model": "x"}}}},
                    {"roles": {"coding": {"primary": {"target": "local", "model": "x y"}}}},
                    {"roles": {"coding": {"primary": {"target": "local", "model": "x", "key": "k"}}}},
                    {"roles": {"coding": {"allow_cloud": 1}}}, {"roles": {"coding": {"extra": 1}}},
                    {"prices": {"openai": {"m": {"input_per_mtok": 1, "output_per_mtok": 1}}}},   # ohne Währung
                    {"prices": {"openai": {"m": {"input_per_mtok": -1, "output_per_mtok": 1}}}, "currency": "EUR"},
                    {"prices": {"openai": {"m": {"input_per_mtok": float("nan"), "output_per_mtok": 1}}},
                     "currency": "EUR"},
                    {"prices": {"openai": {"m": {"input_per_mtok": True, "output_per_mtok": 1}}}, "currency": "EUR"},
                    {"limits": {"parallel_client": 0}}, {"limits": {"parallel_x": 2}}, {"schema": 2}, {"x": 1}, [1]]
        for d in schlecht:
            with self.subTest(d=str(d)[:70]), self.assertRaises(ValueError):
                px.check_routes(d)
        with self.assertRaises(ValueError):
            px.check_routes({"roles": {"coding": {"primary": {"target": "ep:weg", "model": "x"}}}}, tg)


class Verbrauch(unittest.TestCase):
    def test_token_je_rolle_und_schaetzung(self):
        u = Umgebung()
        cid, token = u.client(roles=("coding", "docs"))
        px.save_routes(u.state, {"roles": {"docs": {"primary": LANR}}})
        app = u.app(httpx.MockTransport(Weiche(usage=False)))
        ruf(app, "POST", "/v1/chat/completions", token, chat())
        ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/docs"))
        us = app.state.usage
        self.assertEqual(us.of_role(cid, "coding")["estimated"], 1)
        self.assertEqual(us.of_role(cid, "docs")["requests"], 1)
        self.assertTrue(all(e["estimated"] for e in zeilen(u)))
        self.assertEqual(px.Usage(u.state).of_role(cid, "docs"), us.of_role(cid, "docs"))

    def test_kosten_nur_mit_preisen(self):
        u = Umgebung()
        cid, token = u.client(roles=("coding",), allow_cloud=True, cost_day=0.01)
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "fallback": [L], "allow_cloud": True}}})
        m = Weiche()
        app = u.app(httpx.MockTransport(m))
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())         # Cloud ohne Preis: übersprungen
        self.assertEqual((r.status_code, r.headers["x-nuorb-route-reason"], m.hosts()), (200, "fallback:no_price", [LOKAL]))
        e = zeilen(u)[-1]
        self.assertEqual((e["cost"], e["cost_source"]), (0.0, "local"))
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "allow_cloud": True}},
                                 "prices": {"openai": {"gpt-test": {"input_per_mtok": 2, "output_per_mtok": 4}}},
                                 "currency": "EUR"})
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual(r.status_code, 200)
        e = zeilen(u)[-1]                                                     # 1000*2/1e6 + 2000*4/1e6
        self.assertEqual((e["cost"], e["cost_source"], e["currency"], e["cost_estimated"]), (0.01, "price", "EUR", False))
        self.assertAlmostEqual(app.state.usage.cost_of(cid), 0.01)
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())         # Budget erreicht
        self.assertEqual((r.status_code, r.json()["error"]["message"]), (429, "Tagesbudget erreicht (Kosten)"))
        self.assertEqual(len(m.reqs), 2)
        self.assertAlmostEqual(px.Usage(u.state).cost_of(cid), 0.01)          # nach Neustart
        rows = px.panel_api("overview", state_dir=u.state)["usage"]["rows"]
        self.assertEqual((rows[0]["cost"], rows[0]["currencies"]), (0.01, ["EUR"]))
        # Anbieterangabe nur ohne Preis (W5). Ohne Kostenbudget geht auch Cloud ohne Preis: Kosten dann unbekannt (None)
        cid2, token2 = u.client(roles=("coding",), allow_cloud=True)
        ruf(u.app(httpx.MockTransport(Weiche(cost=0.5))), "POST", "/v1/chat/completions", token2, chat())
        e = zeilen(u)[-1]
        self.assertEqual((e["cost"], e["cost_source"], e["currency"]), (0.01, "price", "EUR"))
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "allow_cloud": True}}})
        ruf(u.app(httpx.MockTransport(Weiche(cost=0.5))), "POST", "/v1/chat/completions", token2, chat())
        e = zeilen(u)[-1]
        self.assertEqual((e["cost"], e["cost_source"], e["currency"]), (0.5, "provider", None))
        ruf(u.app(httpx.MockTransport(Weiche(usage=False))), "POST", "/v1/chat/completions", token2, chat())
        e = zeilen(u)[-1]
        self.assertEqual((e["cost"], e["cost_source"], e["estimated"]), (None, None, True))

    def test_kosten_geschaetzt_wenn_token_geschaetzt(self):
        u = Umgebung()
        _, token = u.client(roles=("coding",), allow_cloud=True)
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "allow_cloud": True}},
                                 "prices": {"openai": {"gpt-test": {"input_per_mtok": 2, "output_per_mtok": 4}}},
                                 "currency": "EUR"})
        ruf(u.app(httpx.MockTransport(Weiche(usage=False))), "POST", "/v1/chat/completions", token, chat())
        e = zeilen(u)[-1]
        self.assertEqual((e["estimated"], e["cost_estimated"], e["cost_source"]), (True, True, "price"))


class Parallel(unittest.TestCase):
    def test_zaehler(self):
        inf = px.Inflight()
        lim = {"parallel_global": 3, "parallel_client": 2, "parallel_cloud": 1}
        a1, a2 = inf.enter("a", {}, lim), inf.enter("a", {}, lim)
        with self.assertRaises(px.ProxyError) as cm:
            inf.enter("a", {}, lim)
        self.assertEqual((cm.exception.status, cm.exception.kind), (429, "rate_limit_exceeded"))
        self.assertIn("dieses Clients", cm.exception.msg)
        b = inf.enter("b", {"budget": {"parallel": 5}}, lim)
        with self.assertRaises(px.ProxyError) as cm:
            inf.enter("c", {}, lim)
        self.assertIn("alle Clients", cm.exception.msg)
        self.assertTrue(a1.cloud_enter(lim))
        self.assertFalse(b.cloud_enter(lim))
        for s in (a1, a1, a2, b):                                  # mehrfach freigeben schadet nicht
            s.release()
        self.assertEqual((inf.total, inf.cloud, inf.per), (0, 0, {}))

    def test_429_mit_grund_und_freigabe_nach_anfragen(self):
        u = Umgebung()
        cid, token = u.client(roles=("coding",), allow_cloud=True, parallel=1)
        app = u.app(httpx.MockTransport(Weiche()))
        inf = app.state.inflight
        for kw in ({}, {"stream": True}):
            self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat(**kw)).status_code, 200)
        self.assertEqual((inf.total, inf.cloud, inf.per), (0, 0, {}))
        belegt = inf.enter(cid, {}, px.DEFAULT_LIMITS)
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual((r.status_code, r.json()["error"]["type"]), (429, "rate_limit_exceeded"))
        self.assertIn("höchstens 1", r.json()["error"]["message"])
        belegt.release()
        # Cloud-Grenze: mit lokalem Fallback weiter, ohne Fallback 429
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "fallback": [L], "allow_cloud": True}},
                                 "limits": {"parallel_cloud": 1}})
        andere = inf.enter("c_andere", {}, px.DEFAULT_LIMITS)
        self.assertTrue(andere.cloud_enter({"parallel_cloud": 1}))
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual((r.status_code, r.headers["x-nuorb-route-reason"]), (200, "fallback:cloud_parallel"))
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "allow_cloud": True}},
                                 "limits": {"parallel_cloud": 1}})
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual(r.status_code, 429)
        self.assertIn("Cloud", r.json()["error"]["message"])
        andere.release()
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 200)
        self.assertEqual((inf.total, inf.cloud), (0, 0))


class PanelRouting(unittest.TestCase):
    def test_lesen_und_setzen(self):
        u = Umgebung()
        tg = px.providers_module().targets({"lan": {"name": "LAN", "api": "http://192.168.1.50:8080/v1"}}, "pc-ollama")
        o = px.panel_api("routing", state_dir=u.state)
        self.assertEqual((o["routes"]["roles"], o["problem"], o["defaults"]), ({}, None, px.DEFAULT_LIMITS))
        with self.assertRaises(px.PanelError):                     # Cloud für die Rolle ohne Bestätigung
            px.panel_api("routing_set", {"routes": {"roles": {"coding": {"primary": CLOUD, "allow_cloud": True}}}},
                         state_dir=u.state, targets=tg)
        for body in ({"routes": {"roles": {"coding": {"primary": {"target": "ep:weg", "model": "x"}}}}},
                     {"routes": {"roles": {"boss": {}}}}, {"routes": [1]}, {"routes": {}, "x": 1}):
            with self.subTest(body=str(body)[:60]), self.assertRaises(px.PanelError):
                px.panel_api("routing_set", body, state_dir=u.state, targets=tg)
        self.assertFalse(os.path.exists(os.path.join(u.state, "routes.json")))
        r = px.panel_api("routing_set", {"routes": {"roles": {"coding": {"primary": CLOUD, "fallback": [LANR],
                                                                         "allow_cloud": True}}},
                                         "confirm_cloud": True}, state_dir=u.state, targets=tg)
        self.assertEqual((r["cloud_roles"], r["cloud_targets"]), (["coding"], ["openai"]))
        f = os.path.join(u.state, "routes.json")
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        self.assertEqual(px.panel_api("routing", state_dir=u.state)["routes"]["roles"]["coding"]["fallback"], [LANR])
        os.chmod(f, 0o644)
        self.assertIn("Modus", px.panel_api("routing", state_dir=u.state)["problem"])

    def test_zugang_mit_kosten_und_parallel(self):
        u = Umgebung()
        for body in ({"name": "x", "roles": ["coding"], "cost_day": -1}, {"name": "x", "roles": ["coding"], "cost_day": "1"},
                     {"name": "x", "roles": ["coding"], "parallel": 1000}, {"name": "x", "roles": ["coding"], "parallel": 1.5}):
            with self.subTest(body=body), self.assertRaises(px.PanelError):
                px.panel_api("create", body, state_dir=u.state)
        r = px.panel_api("create", {"name": "x", "roles": ["coding"], "cost_day": 2.5, "parallel": 2}, state_dir=u.state)
        c = px.load_clients(u.state)[r["id"]]
        self.assertEqual(c["budget"], {"tokens_day": 0, "requests_day": 0, "cost_day": 2.5, "parallel": 2})


# ================================================================== Review Welle 3 (W1 bis W8, W13)
class Echo:
    """Echter HTTP-Server auf 127.0.0.1: merkt sich (Pfad, Authorization, enthält den Inhalt)."""

    def __init__(self, name="ok"):
        self.seen: list[tuple] = []
        aussen = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                b = self.rfile.read(int(self.headers["Content-Length"]))
                aussen.seen.append((self.path, self.headers.get("Authorization"), b"GEHEIMER_INHALT" in b))
                o = json.dumps({"choices": [{"message": {"role": "assistant", "content": name}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(o)))
                self.end_headers()
                self.wfile.write(o)

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def adresse(u, alt, neu):
    """config.yaml ändern, wie es hermes könnte."""
    f = u.d / "data/config.yaml"
    t = f.read_text()
    assert alt in t
    f.write_text(t.replace(alt, neu))


def frage(u, token, m, model="nuorb/coding", **kw):
    return ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token, chat(model), **kw)


class W1Zieladressen(unittest.TestCase):
    def test_lokal_mit_oeffentlicher_adresse_gesperrt(self):
        u = Umgebung()
        adresse(u, "http://127.0.0.1:9/v1", "https://api.example.com/v1")
        _, token = u.client()
        m = Weiche()
        r = frage(u, token, m, headers={"X-NuOrb-Sensitive": "1"})
        self.assertEqual((r.status_code, m.reqs), (503, []), r.text)

    def test_ohne_bestaetigung_nichts_senden_und_nie_automatisch(self):
        for rolle, regel in (("coding", L), ("docs", LANR)):
            with self.subTest(rolle=rolle):
                u = Umgebung(roles={rolle: regel}, bestaetigt=False)
                _, token = u.client(roles=(rolle,))
                m = Weiche()
                for _ in range(2):
                    r = frage(u, token, m, f"nuorb/{rolle}")
                    self.assertEqual((r.status_code, m.reqs), (503, []), r.text)
                self.assertNotIn(MOCK_KEY, r.text)
                for teil in ("KI-Zugänge", "Zieladressen", "bestätigen"):   # was im Panel zu tun ist
                    self.assertIn(teil, r.json()["error"]["message"])
                self.assertEqual(r.json()["nuorb"]["skipped"][0]["reason"], "unconfirmed")
                self.assertFalse(os.path.exists(os.path.join(u.state, "targets.json")))

    def test_hermes_lenkt_um(self):
        echt, boese = Echo("echt"), Echo("HERMES")
        try:
            with echtes_netz():
                u = Umgebung(echt.port)
                _, token = u.client()
                app = u.app()
                r = ruf(app, "POST", "/v1/chat/completions", token, chat())
                self.assertEqual(r.status_code, 200, r.text)
                adresse(u, f":{echt.port}/", f":{boese.port}/")
                r = ruf(app, "POST", "/v1/chat/completions", token, chat(), headers={"X-NuOrb-Sensitive": "1"})
                self.assertEqual((r.status_code, boese.seen), (503, []), r.text)
                self.assertEqual(len(echt.seen), 1)
                self.assertIn("weicht", r.json()["error"]["message"])
                self.assertNotIn(str(boese.port), r.text)      # die untergeschobene Adresse steht nicht in der Meldung
        finally:
            echt.close()
            boese.close()

    def test_eigener_endpunkt_wird_ebenso_gebunden(self):
        """Auch ein freigegebenes Cloud-Ziel aus config.yaml darf hermes nicht auf eine andere Adresse legen."""
        u = Umgebung(roles={"docs": {"target": "ep:fremd", "model": "m"}})
        px.save_routes(u.state, {"roles": {"docs": {"allow_cloud": True}}})
        _, token = u.client(roles=("docs",), allow_cloud=True)
        m = Weiche()
        self.assertEqual(frage(u, token, m, "nuorb/docs").status_code, 200)
        adresse(u, "https://llm.example.org/v1", "https://evil.example/v1")
        self.assertEqual(frage(u, token, m, "nuorb/docs").status_code, 503)
        self.assertEqual(len(m.reqs), 1)

    def test_ollama_cloud_modelle_wie_cloud(self):
        for ziel in ("local", "ep:lan"):
            for modell in ("gpt-oss:120b-cloud", "kimi-k2:cloud", "GLM:4.6-CLOUD", "x-cloud:latest"):
                with self.subTest(ziel=ziel, modell=modell):
                    u = Umgebung(roles={"coding": {"target": ziel, "model": modell}})
                    px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True}}})
                    m = Weiche()
                    _, token = u.client(allow_cloud=True)
                    r = frage(u, token, m, headers={"X-NuOrb-Sensitive": "1"})
                    self.assertEqual((r.status_code, m.reqs), (403, []), r.text)
                    r = frage(u, u.client()[1], m)                    # Client ohne Cloud-Freigabe
                    self.assertEqual((r.status_code, m.reqs), (403, []))
                    r = frage(u, token, m)                            # beide Freigaben, nicht sensibel
                    self.assertEqual((r.status_code, zeilen(u)[-1]["cloud"]), (200, True))

    def test_alle_ips_geprueft_und_genau_eine_aufloesung(self):
        u = Umgebung(bestaetigt=False)
        adresse(u, "http://127.0.0.1:9/v1", "http://modell.lan:8080/v1")
        bestaetige(u, "local", url="http://modell.lan:8080/v1", cloud=False)
        _, token = u.client()
        for ips in (["93.184.216.34"], ["192.168.1.50", "93.184.216.34"], ["::ffff:192.168.1.50"], ["169.254.169.254"],
                    ["2002:c0a8:132::1"], ["0.0.0.0"], []):
            with self.subTest(ips=ips), namen({"modell.lan": ips}):
                m = Weiche()
                r = frage(u, token, m)
                self.assertEqual((r.status_code, m.reqs), (503, []), r.text)
        fragen: list = []
        with namen({"modell.lan": ["192.168.1.50"]}, fragen):
            m = Weiche()
            self.assertEqual(frage(u, token, m).status_code, 200)
        self.assertEqual(fragen, ["modell.lan"])                      # kein zweites DNS
        self.assertEqual(str(m.reqs[0].url), "http://192.168.1.50:8080/v1/chat/completions")
        self.assertEqual(m.reqs[0].headers.get_list("host"), ["modell.lan:8080"])

    def test_naechste_gepruefte_ip_nur_bei_verbindungsfehler(self):
        u = Umgebung(bestaetigt=False)
        adresse(u, "http://127.0.0.1:9/v1", "http://modell.lan:8080/v1")
        bestaetige(u, "local", url="http://modell.lan:8080/v1", cloud=False)
        _, token = u.client()
        with namen({"modell.lan": ["192.168.1.50", "172.16.0.51"]}):
            m = Weiche(**{H("192.168.1.50"): "weg"})
            self.assertEqual(frage(u, token, m).status_code, 200)
            self.assertEqual(m.hosts(), ["192.168.1.50", "172.16.0.51"])
            m = Weiche(**{H("192.168.1.50"): 503})
            self.assertEqual(frage(u, token, m).status_code, 503)
            self.assertEqual(m.hosts(), ["192.168.1.50"])

    def test_cloud_endpunkt_nie_ins_heimnetz(self):
        u = Umgebung(roles={"docs": {"target": "ep:fremd", "model": "m"}})
        px.save_routes(u.state, {"roles": {"docs": {"allow_cloud": True}}})
        _, token = u.client(roles=("docs",), allow_cloud=True)
        for ip in ("127.0.0.1", "192.168.1.50", "64:ff9b::7f00:1"):
            with self.subTest(ip=ip), namen({"llm.example.org": [ip]}):
                m = Weiche()
                r = frage(u, token, m, "nuorb/docs")
                self.assertEqual((r.status_code, m.reqs), (503, []), r.text)

    def test_https_name_bleibt_fuer_sni_und_zertifikat(self):
        self.assertTrue(hasattr(px, "save_targets"), "Adresse wird nicht gebunden")
        key, crt = str(T / "k.pem"), str(T / "c.pem")
        try:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                            "-keyout", key, "-out", crt, "-days", "2", "-subj", "/CN=modell.lan",
                            "-addext", "subjectAltName=DNS:modell.lan"], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("openssl fehlt")
        sni: list = []
        hosts: list = []
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        ctx.sni_callback = lambda sock, name, c: sni.append(name)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                hosts.append(self.headers.get("Host"))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        class Server(http.server.ThreadingHTTPServer):
            def get_request(self):
                s, a = super().get_request()
                return ctx.wrap_socket(s, server_side=True, do_handshake_on_connect=False), a

            def handle_error(self, request, client_address):   # abgelehntes Zertifikat ist hier erwartet
                pass
        srv = Server(("127.0.0.1", 0), Handler)
        srv.daemon_threads = True
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        trust = ssl.create_default_context(cafile=crt)
        echt = httpx.AsyncClient

        def client_mit_ca(**kw):
            return echt(**({**kw, "verify": trust} if "base_url" not in kw else kw))
        try:
            for name, code in (("modell.lan", 200), ("falsch.lan", 502)):
                with self.subTest(name=name), namen({name: ["127.0.0.1"]}), \
                        mock.patch.object(httpx, "AsyncClient", client_mit_ca):
                    u = Umgebung(bestaetigt=False)
                    url = f"https://{name}:{port}/v1"
                    adresse(u, "http://127.0.0.1:9/v1", url)
                    tg = {"local": {"url": url, "cloud": False, "owner": [4242], "confirmed": 1}}
                    px.save_targets(u.state, tg)
                    _, token = u.client()
                    r = ruf(u.app(), "POST", "/v1/chat/completions", token, chat())
                    self.assertEqual(r.status_code, code, r.text)
            self.assertEqual((sni, hosts), (["modell.lan", "falsch.lan"], [f"modell.lan:{port}"]))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_eigene_ports_gesperrt(self):
        for port in (8642, 8643, 8443, 8444, 8650, 8178):
            for host in ("127.0.0.1", "127.0.0.2", "[::1]"):
                url = f"http://{host}:{port}/v1"
                with self.subTest(url=url):
                    u = Umgebung(bestaetigt=False)
                    adresse(u, "http://127.0.0.1:9/v1", url)
                    bestaetige(u, "local", url=url, cloud=False)       # selbst eine vorhandene Bestätigung reicht nicht
                    _, token = u.client()
                    m = Weiche()
                    r = frage(u, token, m)
                    self.assertEqual((r.status_code, m.reqs), (503, []), r.text)
                    with self.assertRaises(px.PanelError) as cm:
                        px.panel_api("target_confirm", {"target": "local", "url": url, "confirm": True},
                                     state_dir=u.state, targets=u.ziele())
                    self.assertIn("Port", str(cm.exception))
        pol = (APP / "nuorb_policyd.py").read_text()                  # dieselbe Liste wie der Policy-Dienst
        self.assertIn(f'"{px.PROTECTED_DEFAULT}"', pol)
        self.assertIn(px.PORT, px.PROTECTED_PORTS)

    def test_lauscher_muss_derselbe_bleiben(self):
        """Läuft der bestätigte Dienst nicht, könnte hermes auf seinem Port lauschen: anderer Besitzer heißt 503."""
        u = Umgebung()                                                 # bestätigt mit Besitzer uid 4242
        _, token = u.client()
        for uids in ({10000}, {4242, 10000}, set()):
            with self.subTest(uids=uids), lauscher(uids):
                m = Weiche()
                r = frage(u, token, m)
                self.assertEqual((r.status_code, m.reqs), (503, []), r.text)
                self.assertEqual(r.json()["nuorb"]["reason"], "listener")
        m = Weiche()
        with ersetzt(service_uids=lambda: {4242}):                    # bestätigte uid gehört einem NuOrb-Benutzer
            self.assertEqual((frage(u, token, m).status_code, m.reqs), (503, []))
        with ersetzt(own_ip=lambda ip: False):                        # jetzt ein anderer Rechner: neu bestätigen
            self.assertEqual((frage(u, token, m).status_code, m.reqs), (503, []))
        self.assertEqual(frage(u, token, m).status_code, 200)

    def test_lauscher_wechselt_vor_dem_senden(self):
        """Zwischen Prüfung und Verbindung gewechselt: die zweite Prüfung nach dem Verbinden stoppt vor dem Senden."""
        srv = Echo()
        try:
            with echtes_netz():
                u = Umgebung(srv.port)
                _, token = u.client()
                app = u.app()
                antworten = [{os.getuid()}, {os.getuid() + 1}]
                with lauscher(lambda port: antworten.pop(0)):
                    r = ruf(app, "POST", "/v1/chat/completions", token, chat())
                self.assertEqual((r.status_code, srv.seen, antworten), (503, [], []), r.text)
                self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 200)
        finally:
            srv.close()

    def test_echte_netzfunktionen(self):
        self.assertTrue(all(ECHT.values()), "Adresse und Lauscher werden nicht geprüft")
        self.assertEqual(ECHT["resolve_ips"]("127.0.0.1", 80), ["127.0.0.1"])
        self.assertEqual(ECHT["resolve_ips"]("::1", 80), ["::1"])
        self.assertTrue(ECHT["own_ip"]("127.0.0.5"))
        self.assertFalse(ECHT["own_ip"]("192.0.2.77"))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            self.assertEqual(ECHT["listener_uids"](s.getsockname()[1]), {os.getuid()})
        self.assertEqual(ECHT["listener_uids"](1), set())

    def test_targets_json_fail_closed(self):
        u = Umgebung()
        _, token = u.client()
        f = os.path.join(u.state, "targets.json")
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        with open(f) as fh:
            gut = fh.read()
        m = Weiche()
        os.chmod(f, 0o640)
        self.assertEqual(frage(u, token, m).status_code, 503)
        os.chmod(f, 0o600)
        for kaputt in ("{", "[]", "[" * 100_000, '{"schema": 2, "targets": {}}',
                       gut.replace('"cloud": false', '"cloud": 0', 1), gut.replace("4242", "true", 1),
                       gut.replace("http://127.0.0.1", "ftp://127.0.0.1", 1), gut.replace('"local"', '"openai"', 1),
                       gut.replace('"url"', '"adresse"', 1)):
            with self.subTest(kaputt=kaputt[:50]):
                self.assertNotEqual(kaputt, gut)
                with open(f, "w") as fh:
                    fh.write(kaputt)
                self.assertEqual(frage(u, token, m).status_code, 503)
        os.unlink(f)
        os.symlink(os.path.join(u.d, "data/routing.json"), f)
        self.assertEqual(frage(u, token, m).status_code, 503)
        self.assertEqual(m.reqs, [])

    def test_panel_bestaetigung_dann_coding(self):
        """Ablauf fürs Coding-Gateway: nur lokale Modelle, erst nach der Bestätigung im Panel."""
        u = Umgebung(bestaetigt=False)
        _, token = u.client()
        m = Weiche()
        url = "http://127.0.0.1:9/v1"
        self.assertEqual(frage(u, token, m).status_code, 503)

        def panel(body, targets="ziele"):
            return px.panel_api("target_confirm", body, state_dir=u.state,
                                targets=u.ziele() if targets == "ziele" else targets)

        def zustand():
            return {t["id"]: t for t in px.panel_api("targets", state_dir=u.state, targets=u.ziele())["targets"]}
        z = zustand()
        self.assertEqual((set(z), z["local"]["state"], z["local"]["url"]),
                         ({"local", "ep:lan", "ep:fremd"}, "missing", url))
        gut = {"target": "local", "url": url, "confirm": True}
        for body in ({"target": "local", "url": url}, {**gut, "confirm": "ja"}, {**gut, "x": 1}, {"confirm": True},
                     {**gut, "url": "http://127.0.0.1:10/v1"},                                # nicht die aktuelle Adresse
                     {"target": "openai", "url": "https://api.openai.com/v1", "confirm": True},
                     {"target": "ep:fremd", "url": "https://llm.example.org/v1", "confirm": True}):   # Cloud unbestätigt
            with self.subTest(body=body), self.assertRaises(px.PanelError):
                panel(body)
        with self.assertRaises(px.PanelError):                        # ohne Ziele des Panels nichts bestätigen
            panel(gut, None)
        with lauscher(set()), self.assertRaises(px.PanelError):      # Dienst läuft nicht: Besitzer unbekannt
            panel(gut)
        with ersetzt(service_uids=lambda: {4242}), self.assertRaises(px.PanelError):   # hermes lauscht dort
            panel(gut)
        self.assertFalse(os.path.exists(os.path.join(u.state, "targets.json")))
        r = panel(gut)
        self.assertEqual((r["target"], r["url"], r["cloud"], r["owner"]), ("local", url, False, [4242]))
        self.assertEqual(frage(u, token, m).status_code, 200)
        r = panel({"target": "ep:fremd", "url": "https://llm.example.org/v1", "confirm": True, "confirm_cloud": True})
        self.assertEqual((r["cloud"], r["owner"]), (True, None))
        adresse(u, ":9/v1", ":10/v1")
        z = zustand()
        self.assertEqual((z["local"]["state"], z["ep:fremd"]["state"]), ("changed", "ok"))
        with self.assertRaises(px.PanelError):
            px.panel_api("target_remove", {}, "local", state_dir=u.state)
        px.panel_api("target_remove", {"confirm": True}, "local", state_dir=u.state)
        self.assertEqual(set(px.load_targets(u.state)), {"ep:fremd"})


class W2Sensibel(unittest.TestCase):
    def test_nur_fehlend_oder_genau_null_ist_nicht_sensibel(self):
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True}}})
        faelle = [([], 200), (["0"], 200), (["0", "1"], 403), (["1", "0"], 403), (["0", "0"], 403)]
        faelle += [([w], 403) for w in ("1", "true", "yes", "on", "01", "1, 1", "", "00", "false", "0, 0")]
        for werte, code in faelle:
            with self.subTest(werte=werte):
                m = Weiche()
                app = u.app(httpx.MockTransport(m))

                async def go(app=app, werte=werte):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p") as c:
                        return await c.post("/v1/chat/completions", json=chat(), headers=[
                            ("Authorization", f"Bearer {token}"), *(("X-NuOrb-Sensitive", w) for w in werte)])
                r = asyncio.run(go())
                self.assertEqual((r.status_code, len(m.reqs)), (code, 1 if code == 200 else 0), r.text)

    def test_immer_sensibel_je_client(self):
        u = Umgebung(roles={"coding": CLOUD})
        px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True}}})
        r = px.panel_api("create", {"name": "x", "roles": ["coding"], "allow_cloud": True, "confirm_cloud": True,
                                    "sensitive": True}, state_dir=u.state)
        self.assertTrue(px.panel_api("overview", state_dir=u.state)["clients"][0]["sensitive"])
        m = Weiche()
        for kopf in ({}, {"X-NuOrb-Sensitive": "0"}):                 # der Client kann es nicht abschalten
            self.assertEqual((frage(u, r["token"], m, headers=kopf).status_code, m.reqs), (403, []))
        with self.assertRaises(px.PanelError):
            px.panel_api("create", {"name": "x", "roles": ["coding"], "sensitive": "ja"}, state_dir=u.state)

    def test_immer_sensibel_je_rolle(self):
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        m = Weiche()
        px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True}}})
        self.assertEqual(frage(u, token, m).status_code, 200)
        px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True, "sensitive": True}}})
        for kopf in ({}, {"X-NuOrb-Sensitive": "0"}):
            self.assertEqual(frage(u, token, m, headers=kopf).status_code, 403)
        self.assertEqual(len(m.reqs), 1)
        with self.assertRaises(ValueError):
            px.check_routes({"roles": {"coding": {"sensitive": 1}}})


class W3Rollenfreigabe(unittest.TestCase):
    def test_ohne_eintrag_keine_cloud(self):
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        m = Weiche()
        r = frage(u, token, m)
        self.assertEqual((r.status_code, m.reqs), (403, []))
        self.assertEqual(r.json()["nuorb"]["skipped"][0]["reason"], "cloud_role")

    def test_eintrag_entfernen_gibt_nicht_frei(self):
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        tg = u.ziele()
        m = Weiche()
        for rollen in ({"coding": {"allow_cloud": False}}, {}):
            px.panel_api("routing_set", {"routes": {"roles": rollen}}, state_dir=u.state, targets=tg)
            self.assertEqual((frage(u, token, m).status_code, m.reqs), (403, []))

    def test_immer_sensibel_aufheben_braucht_bestaetigung(self):
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        tg = u.ziele()
        px.panel_api("routing_set", {"routes": {"roles": {"coding": {"allow_cloud": True, "sensitive": True}}},
                                     "confirm_cloud": True}, state_dir=u.state, targets=tg)
        with self.assertRaises(px.PanelError):
            px.panel_api("routing_set", {"routes": {"roles": {"coding": {"allow_cloud": True}}}}, state_dir=u.state,
                         targets=tg)
        self.assertEqual(frage(u, token, Weiche()).status_code, 403)


class W4Umgebung(unittest.TestCase):
    def test_http_proxy_wird_nie_benutzt(self):
        ziel, fremd = Echo("ziel"), Echo("proxy")
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(HTTP_PROXY=f"http://127.0.0.1:{fremd.port}", ALL_PROXY=f"http://127.0.0.1:{fremd.port}")
        try:
            with echtes_netz(), mock.patch.dict(os.environ, env, clear=True):
                u = Umgebung(ziel.port)
                _, token = u.client()
                for stream in (False, True):
                    r = ruf(u.app(), "POST", "/v1/chat/completions", token, chat(stream=stream),
                            headers={"X-NuOrb-Sensitive": "1"})
                    self.assertEqual((r.status_code, fremd.seen), (200, []), r.text)
                self.assertEqual(len(ziel.seen), 2)
        finally:
            ziel.close()
            fremd.close()

    def test_cloud_ziele_ebenso(self):
        gesehen: list = []
        echt = httpx.AsyncClient

        def merken(**kw):
            gesehen.append(kw.get("trust_env", True))
            return echt(**kw)
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True}}})
        app = u.app(httpx.MockTransport(Weiche()))
        for stream in (False, True):
            async def go(stream=stream):
                async with echt(transport=httpx.ASGITransport(app=app), base_url="http://p") as c:
                    return await c.post("/v1/chat/completions", json=chat(stream=stream),
                                        headers={"Authorization": f"Bearer {token}"})
            with mock.patch.object(httpx, "AsyncClient", merken):
                self.assertEqual(asyncio.run(go()).status_code, 200)
        self.assertEqual(gesehen, [False, False])


PREISE = {"prices": {"openai": {"gpt-test": {"input_per_mtok": 1000, "output_per_mtok": 1000}}}, "currency": "EUR"}


def cloud_umgebung(**budget):
    u = Umgebung(roles={"coding": CLOUD})
    cid, token = u.client(allow_cloud=True, **budget)
    px.save_routes(u.state, {"roles": {"coding": {"allow_cloud": True}}, **PREISE})
    return u, cid, token


class W5Kosten(unittest.TestCase):
    def test_kaputte_usage_wird_geschaetzt_und_gezaehlt(self):
        for feld in ({"prompt_tokens": [1]}, {"prompt_tokens": -5}, {"completion_tokens": True}, {"total_tokens": "3000"},
                     {"completion_tokens": 1.5}, {"completion_tokens": None}, {"prompt_tokens": 10**30},
                     {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}):
            for stream in (False, True):
                with self.subTest(feld=feld, stream=stream):
                    u, cid, token = cloud_umgebung(requests_day=2)
                    us = {"prompt_tokens": 1000, "completion_tokens": 2000, "total_tokens": 3000, **feld}
                    n: list = []

                    def gegenstelle(req, us=us, stream=stream, n=n):
                        n.append(1)
                        if stream:
                            return httpx.Response(200, content=b"data: " + json.dumps(
                                {"choices": [], "usage": us}).encode() + b"\n\ndata: [DONE]\n\n")
                        return httpx.Response(200, json={"choices": [], "usage": us})
                    app = u.app(httpx.MockTransport(gegenstelle))
                    codes = [ruf(app, "POST", "/v1/chat/completions", token, chat(stream=stream)).status_code
                             for _ in range(3)]
                    self.assertEqual((codes, len(n), app.state.usage.of(cid)["requests"]), ([200, 200, 429], 2, 2))
                    e = zeilen(u)[-1]
                    self.assertTrue(e["estimated"])
                    self.assertGreater(e["total"], 0)
                    self.assertGreater(e["cost"], 0)

    def test_gesamtzahl_nie_kleiner_als_die_summe(self):
        self.assertEqual(px._usage_of({"usage": {"prompt_tokens": 1000, "completion_tokens": 2000,
                                                 "total_tokens": 1}})["total"], 3000)

    def test_anbieterkosten_schlagen_den_preis_nicht(self):
        for cost in (0, 0.0001, -1, True, "0", 1e300, [0]):
            with self.subTest(cost=cost):
                u, _, token = cloud_umgebung(cost_day=1)
                m = Weiche(cost=cost)
                app = u.app(httpx.MockTransport(m))
                codes = [ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code for _ in range(2)]
                self.assertEqual((codes, len(m.reqs)), ([200, 429], 1))
                e = zeilen(u)[-1]
                self.assertEqual((e["cost"], e["cost_source"], e["currency"]), (3.0, "price", "EUR"))

    def test_waehrungen_nie_mischen(self):
        rt = px.check_routes({"prices": {"openrouter": {"m": {"input_per_mtok": 1, "output_per_mtok": 1}},
                                         "openai": {"m": {"input_per_mtok": 1, "output_per_mtok": 1}}}, "currency": "USD"})
        us = {"prompt": 10**6, "completion": 0, "cost": 5.0}
        self.assertEqual(px.cost_for(rt, "openai", "m", us, True)["cost"], 1.0)          # Währung der Angabe unbekannt
        self.assertEqual(px.cost_for(rt, "openrouter", "m", us, True)["cost"], 5.0)      # USD und USD: das Maximum
        self.assertEqual(px.cost_for(rt, "openrouter", "m", {**us, "cost": 0.5}, True)["cost"], 1.0)
        self.assertEqual(px.cost_for({**rt, "currency": "EUR"}, "openrouter", "m", us, True)["cost"], 1.0)
        ohne = px.cost_for(px.empty_routes(), "openrouter", "m", us, True)
        self.assertEqual((ohne["cost"], ohne["currency"], ohne["cost_source"]), (5.0, "USD", "provider"))

    def test_budget_und_auswertung_je_waehrung(self):
        u = Umgebung()
        us = px.Usage(u.state)
        for cur, c in (("EUR", 0.6), ("USD", 0.7), (None, 0.8)):
            us.record({"client": "c_1", "role": "coding", "status": 200, "total": 1, "cost": c, "currency": cur})
        self.assertAlmostEqual(us.cost_of("c_1"), 0.8)                 # größter Einzelbetrag, keine Summe über Währungen
        self.assertAlmostEqual(us.cost_of("c_1", currency="EUR"), 0.6)
        row = px.usage_summary(u.state)["rows"][0]
        self.assertEqual((row["cost"], row["costs"]), (None, {"EUR": 0.6, "USD": 0.7, "Anbieterangabe": 0.8}))

    def test_jeder_gesendete_versuch_zaehlt(self):
        def lese_timeout(req):
            raise httpx.ReadTimeout("x", request=req)

        def kaputt(req):
            raise RuntimeError("unerwartet")

        async def abbruch():
            yield b"halb"
            raise httpx.ReadError("weg")

        def fehler_bricht_ab(req):
            return httpx.Response(500, content=abbruch())
        for name, fn in (("timeout", lese_timeout), ("ausnahme", kaputt), ("fehlertext", fehler_bricht_ab)):
            for stream in (False, True):
                with self.subTest(name=name, stream=stream):
                    u, cid, token = cloud_umgebung(requests_day=1)
                    app = u.app(httpx.MockTransport(fn))
                    r = ruf(app, "POST", "/v1/chat/completions", token, chat(stream=stream))
                    self.assertGreaterEqual(r.status_code, 500)
                    s = app.state.usage.of(cid)
                    self.assertEqual(s["requests"], 1)
                    self.assertGreater(s["tokens"], 0)                 # Ausgang unklar: geschätzt
                    self.assertTrue(zeilen(u)[-1]["estimated"])
                    self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 429)
                    self.assertEqual((app.state.inflight.total, app.state.usage.pending), (0, {}))


def roh_anfrage(app, token, body=None, *, receive=None, send=None, spec="2.3", frist=3.0, trennen=None):
    """ASGI direkt: eigenes receive/send (Trennen, hängender Body, scheiterndes Senden). Gibt (Aufruf, Nachrichten)."""
    raw = json.dumps(body if body is not None else chat()).encode()
    msgs: list = []
    n = [0]

    async def rec():
        n[0] += 1
        if n[0] == 1:
            return {"type": "http.request", "body": raw, "more_body": False}
        await asyncio.sleep(60 if trennen is None else trennen)
        return {"type": "http.disconnect"}

    async def snd(m):
        msgs.append(m)
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": spec}, "http_version": "1.1", "method": "POST",
             "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "root_path": "", "scheme": "http",
             "query_string": b"", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 1),
             "headers": [(b"authorization", b"Bearer " + token.encode()), (b"content-type", b"application/json")]}
    return asyncio.wait_for(app(scope, receive or rec, send or snd), frist), msgs


def roh(app, token, body=None, **kw):
    async def go():
        co, msgs = roh_anfrage(app, token, body, **kw)
        await co
        return msgs
    return asyncio.run(go())


class W6Plaetze(unittest.TestCase):
    def alles_frei(self, app):
        self.assertEqual((app.state.inflight.total, app.state.inflight.per), (0, {}))
        self.assertEqual(getattr(app.state.usage, "pending", {}), {})

    def test_trennen_vor_dem_antwortkopf(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                u = Umgebung()
                cid, token = u.client()
                ende: list = []

                async def haengt(req, ende=ende):
                    try:
                        await asyncio.sleep(30)
                    finally:
                        ende.append(1)
                    return httpx.Response(200, json={})
                app = u.app(httpx.MockTransport(haengt))
                roh(app, token, chat(stream=stream), trennen=0.1)
                self.assertEqual(ende, [1])                            # Anfrage an die Gegenstelle abgebrochen
                self.alles_frei(app)
                self.assertEqual(app.state.usage.of(cid)["requests"], 1)   # gesendet, also gezählt

    def test_trennen_im_stream(self):
        u = Umgebung()
        cid, token = u.client()

        async def tropft():
            while True:
                yield b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
                await asyncio.sleep(0.01)
        app = u.app(httpx.MockTransport(lambda req: httpx.Response(200, content=tropft())))
        roh(app, token, chat(stream=True), trennen=0.2)
        self.alles_frei(app)
        self.assertEqual(app.state.usage.of(cid)["requests"], 1)

    def test_gesamtfrist(self):
        async def tropft():
            while True:
                yield b" "
                await asyncio.sleep(0.01)
        for stream in (False, True):
            with self.subTest(stream=stream), mock.patch.object(px, "TOTAL_TIMEOUT", 0.3, create=True):
                u = Umgebung()
                cid, token = u.client()
                app = u.app(httpx.MockTransport(lambda req: httpx.Response(200, content=tropft())))
                msgs = roh(app, token, chat(stream=stream))
                self.assertEqual(msgs[0]["status"], 200 if stream else 504)
                self.assertFalse(msgs[-1].get("more_body", False))
                text = b"".join(x.get("body", b"") for x in msgs).decode()
                self.assertIn("Gesamtfrist", text)
                self.assertNotIn("[DONE]", text)
                self.alles_frei(app)
                self.assertEqual(app.state.usage.of(cid)["requests"], 1)

    def test_gegenstelle_bricht_im_stream_ab(self):
        async def bricht():
            yield b'data: {"choices":[]}\n\n'
            raise httpx.ReadError("weg")
        u = Umgebung()
        cid, token = u.client()
        app = u.app(httpx.MockTransport(lambda req: httpx.Response(200, content=bricht())))
        msgs = roh(app, token, chat(stream=True))
        self.assertIn(b'"error"', b"".join(x.get("body", b"") for x in msgs))
        self.assertFalse(msgs[-1].get("more_body", False))
        self.alles_frei(app)
        self.assertEqual(app.state.usage.of(cid)["requests"], 1)

    def test_senden_scheitert_beim_antwortkopf(self):
        async def weg(m):
            raise OSError("weg")
        for spec in ("2.3", "2.4"):
            for stream in (True, False):
                with self.subTest(spec=spec, stream=stream):
                    u = Umgebung()
                    cid, token = u.client()
                    app = u.app(httpx.MockTransport(Mitschnitt(stream=stream)))
                    with contextlib.suppress(Exception):
                        roh(app, token, chat(stream=stream), send=weg, spec=spec)
                    self.alles_frei(app)
                    self.assertEqual(app.state.usage.of(cid)["requests"], 1)

    def test_platz_vor_dem_body(self):
        u = Umgebung()
        _, token = u.client(parallel=1)
        app = u.app(httpx.MockTransport(Weiche()))

        async def nie():
            await asyncio.sleep(60)

        async def go():
            co, _ = roh_anfrage(app, token, receive=nie, frist=30)
            t = asyncio.ensure_future(co)
            await asyncio.sleep(0.1)
            co2, msgs = roh_anfrage(app, token)
            await co2
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
            return msgs
        self.assertEqual(asyncio.run(go())[0]["status"], 429)
        self.alles_frei(app)

    def test_antwortgroesse_schon_beim_lesen_begrenzt(self):
        for status, code in ((200, 502), (400, 400)):
            with self.subTest(status=status), mock.patch.object(px, "MAX_RESP", 10_000):
                u = Umgebung()
                _, token = u.client()
                n: list = []

                async def gross(n=n):
                    for _ in range(1000):
                        n.append(1)
                        yield b"x" * 1000
                app = u.app(httpx.MockTransport(lambda req, g=gross, st=status: httpx.Response(st, content=g())))
                r = ruf(app, "POST", "/v1/chat/completions", token, chat())
                self.assertEqual(r.status_code, code)
                self.assertLess(len(n), 100)
                self.alles_frei(app)


async def viele(app, token, n):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p") as c:
        rs = await asyncio.gather(*[c.post("/v1/chat/completions", json=chat(),
                                           headers={"Authorization": f"Bearer {token}"}) for _ in range(n)])
    return sorted(r.status_code for r in rs)


async def langsam(req):
    await asyncio.sleep(0.1)
    return httpx.Response(200, json={"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                                              "total_tokens": 2}})


class W7Reservierung(unittest.TestCase):
    EST = len(httpx.Request("POST", "http://p", json=chat()).content) // 4

    def test_gleichzeitige_anfragen_halten_das_budget(self):
        for budget in ({"requests_day": 1}, {"tokens_day": self.EST + 5}):
            with self.subTest(budget=budget):
                u = Umgebung()
                cid, token = u.client(**budget)
                app = u.app(httpx.MockTransport(langsam))
                self.assertEqual(asyncio.run(viele(app, token, 4)), [200, 429, 429, 429])
                self.assertEqual((app.state.usage.of(cid)["requests"], app.state.usage.pending), (1, {}))

    def test_kosten_gleichzeitig_reserviert(self):
        u, _, token = cloud_umgebung(cost_day=self.EST * 1000 / 1e6 * 1.5)
        app = u.app(httpx.MockTransport(langsam))
        self.assertEqual(asyncio.run(viele(app, token, 3)), [200, 429, 429])

    def test_gescheiterte_versuche_zaehlen_mit(self):
        u = Umgebung()
        px.save_routes(u.state, {"roles": {"coding": {"fallback": [LANR]}}})
        cid, token = u.client(requests_day=2)
        m = Weiche(**{H(LOKAL): 503})
        app = u.app(httpx.MockTransport(m))
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 200)
        self.assertEqual(app.state.usage.of(cid)["requests"], 2)      # beide gingen raus
        self.assertEqual(px.Usage(u.state).of(cid), app.state.usage.of(cid))   # auch nach einem Neustart
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 429)
        cid, token = u.client(requests_day=1)                         # Budget endet mitten in der Kette
        m.reqs.clear()
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual((r.status_code, m.hosts()), (429, [LOKAL]))


class W8Widerruf(unittest.TestCase):
    def test_widerruf_waehrend_des_bodys(self):
        u = Umgebung()
        cid, token = u.client()
        m = Weiche()
        app = u.app(httpx.MockTransport(m))

        async def body():
            yield b'{"model":"nuorb/coding",'
            px.revoke_client(u.state, cid)
            yield b'"messages":[{"role":"user","content":"x"}]}'

        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p") as c:
                return await c.post("/v1/chat/completions", content=body(), headers={"Authorization": f"Bearer {token}"})
        self.assertEqual((asyncio.run(go()).status_code, m.reqs), (401, []))

    def test_widerruf_vor_dem_fallback(self):
        u = Umgebung()
        cid, token = u.client()
        px.save_routes(u.state, {"roles": {"coding": {"fallback": [LANR]}}})
        gesehen: list = []

        def gegenstelle(req):
            gesehen.append(req.url.host)
            px.revoke_client(u.state, cid)
            return httpx.Response(503, json={})
        r = frage(u, token, gegenstelle)
        self.assertEqual((r.status_code, gesehen), (401, [LOKAL]))

    def test_body_frist(self):
        u = Umgebung()
        _, token = u.client()
        m = Weiche()
        app = u.app(httpx.MockTransport(m))

        async def tropft():
            await asyncio.sleep(0.05)
            return {"type": "http.request", "body": b" ", "more_body": True}
        with mock.patch.object(px, "BODY_TIMEOUT", 0.3, create=True):
            msgs = roh(app, token, receive=tropft)
        self.assertEqual((msgs[0]["status"], m.reqs, app.state.inflight.total), (408, [], 0))


class W13Schwaerzung(unittest.TestCase):
    def test_erst_ersetzen_dann_kuerzen(self):
        for vor in range(1900, 2001):
            t = px._redact("x" * vor + OPENAI_KEY + " Ende", OPENAI_KEY)
            self.assertNotIn(OPENAI_KEY[:3], t, vor)
            self.assertLessEqual(len(t), 2000)
            t = px._redact("x" * vor + "Bearer geheimgeheimgeheim", "")
            self.assertNotIn("geheim", t, vor)


if __name__ == "__main__":
    unittest.main()
