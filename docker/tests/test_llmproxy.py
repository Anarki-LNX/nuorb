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
from _netz import nur_loopback

T = temp_ordner("llmproxy")
px = lade("nuorb_llmproxy_test", APP / "nuorb_llmproxy.py", {"NUORB_ADMIN_DIR": str(SRC / "admin")})
OPENAI_KEY = "sk-proj-" + "P" * 40
MOCK_KEY = "mock-schluessel-123456"
_n = [0]

# Netz der Tests: Namen, eigene Adressen und Lauscher kommen aus diesen Ersatzfunktionen (kein DNS). Tests mit echten
# Servern auf 127.0.0.1 schalten mit echtes_netz() auf die echten Funktionen um.
ECHT = {n: getattr(px, n, None) for n in ("resolve_ips", "own_ip", "listener_uids", "accept_uids", "peer_problem")}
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
px.accept_uids = lambda ips, port: [4242]
px.peer_problem = lambda sock, uids: None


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


def bestaetige(u, tid, *, url, cloud, owner=None):
    """Bestätigte Zieladresse direkt ablegen (der Stand dae2326 kennt das nicht: dann nichts tun). Loopback: Besitzer
    des Lauschers wie im Panel."""
    if not hasattr(px, "save_targets"):
        return
    if owner is None and ("//127." in url or "//[::1]" in url):
        owner = sorted(px.listener_uids(int(url.rsplit(":", 1)[1].split("/")[0])))
    tg = px.load_targets(u.state)
    tg[tid] = {"url": url, "cloud": cloud, "owner": owner, "confirmed": 1}
    if hasattr(px, "key_fingerprint"):                          # X3, X7
        key = px.target_key(u.res, u.res.config(), u.ziele()[tid])
        tg[tid].update(peer=owner, key=px.key_fingerprint(px.fingerprint_secret(u.state, create=True), tid, url, key))
    px.save_targets(u.state, tg)


def routing_setzen(u, routes, *, targets=None, **kw):
    """routing_set mit aktuellem Stand. Lockerungen bestätigen wie nach der Rückfrage (Review 3d Z8)."""
    body = {"routes": routes, "rev": px.panel_api("routing", state_dir=u.state)["rev"], **kw}
    try:
        return px.panel_api("routing_set", body, state_dir=u.state, targets=targets)
    except getattr(px, "NeedsLoosen", ()) as exc:
        return px.panel_api("routing_set", {**body, "confirm_loosen": exc.loosens}, state_dir=u.state, targets=targets)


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
        if hasattr(px, "init_gate"):                            # wie nuorb-init beim ersten Start (Bündel B3)
            assert px.init_gate(self.state)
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
            if hasattr(px, "key_fingerprint"):
                bestaetige(self, "openai", url="https://api.openai.com/v1", cloud=True)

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
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat("nuorb/summaries")).status_code, 503)
        bestaetige(u, "gemini", url="https://generativelanguage.googleapis.com/v1beta", cloud=True)   # X7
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
        bestaetige(u, "local", url=f"http://127.0.0.1:{self.port}/v1", cloud=False)    # neuer Schlüssel (X7)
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
        r = routing_setzen(u, {"roles": {"coding": {"primary": CLOUD, "fallback": [LANR], "allow_cloud": True}}},
                           confirm_cloud=True, targets=tg)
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
                with self.subTest(name=name), echtes_netz(), namen({name: ["127.0.0.1"]}), \
                        mock.patch.object(httpx, "AsyncClient", client_mit_ca):
                    u = Umgebung(bestaetigt=False)
                    url = f"https://{name}:{port}/v1"
                    adresse(u, "http://127.0.0.1:9/v1", url)
                    bestaetige(u, "local", url=url, cloud=False, owner=[os.getuid()])   # echte Prüfungen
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
                                     state_dir=u.state, targets=u.ziele(), resolver=u.res)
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
            return px.panel_api("target_confirm", body, state_dir=u.state, resolver=u.res,
                                targets=u.ziele() if targets == "ziele" else targets)

        def zustand():
            return {t["id"]: t for t in px.panel_api("targets", state_dir=u.state, targets=u.ziele(),
                                                          resolver=u.res)["targets"]}
        z = zustand()
        self.assertEqual((set(z), z["local"]["state"], z["local"]["url"]),
                         ({"local", "ep:lan", "ep:fremd", "openai"}, "missing", url))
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
            routing_setzen(u, {"roles": rollen}, targets=tg)
            self.assertEqual((frage(u, token, m).status_code, m.reqs), (403, []))

    def test_immer_sensibel_aufheben_braucht_bestaetigung(self):
        u = Umgebung(roles={"coding": CLOUD})
        _, token = u.client(allow_cloud=True)
        tg = u.ziele()
        routing_setzen(u, {"roles": {"coding": {"allow_cloud": True, "sensitive": True}}}, confirm_cloud=True, targets=tg)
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


# ================================================================== Review Welle 3b (X3 bis X8)
def frage_oft(app, token, n):
    return [ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code for _ in range(n)]


class X3Gegenstelle(unittest.TestCase):
    def test_gegenstelle_der_verbindung_entscheidet(self):
        """exp8_c.py 3: Am Port lauscht vor und nach dem Verbinden der bestätigte Benutzer, angenommen hat ein anderer."""
        srv = Echo()
        try:
            with echtes_netz(), lauscher({4242}):
                u = Umgebung(srv.port)                          # bestätigt: Lauscher und Gegenstelle uid 4242
                _, token = u.client()
                for stream in (False, True):
                    r = ruf(u.app(), "POST", "/v1/chat/completions", token, chat(stream=stream))
                    self.assertEqual((r.status_code, srv.seen), (503, []), r.text)
                    self.assertEqual(r.json()["nuorb"]["reason"], "listener")
        finally:
            srv.close()

    def test_echter_ablauf_mit_bestaetigung(self):
        srv = Echo()
        try:
            with echtes_netz():
                u = Umgebung(srv.port, bestaetigt=False)
                _, token = u.client()
                r = px.panel_api("target_confirm", {"target": "local", "url": f"http://127.0.0.1:{srv.port}/v1",
                                                    "confirm": True}, state_dir=u.state, targets=u.ziele(), resolver=u.res)
                self.assertEqual((r["owner"], r["peer"]), ([os.getuid()], [os.getuid()]))
                self.assertEqual(srv.seen, [])                  # beim Bestätigen nur verbunden, nichts gesendet
                r = ruf(u.app(), "POST", "/v1/chat/completions", token, chat())
                self.assertEqual((r.status_code, len(srv.seen)), (200, 1), r.text)
        finally:
            srv.close()

    def test_annehmender_dienst_mit_anderem_benutzer(self):
        """nginx und Socket-Aktivierung: Der Lauscher gehört root, angenommen wird als anderer Benutzer."""
        u = Umgebung(bestaetigt=False)
        gut = {"target": "local", "url": "http://127.0.0.1:9/v1", "confirm": True}

        def panel():
            return px.panel_api("target_confirm", gut, state_dir=u.state, targets=u.ziele(), resolver=u.res)
        with lauscher({0}), ersetzt(accept_uids=lambda ips, port: [33]):
            r = panel()
        self.assertEqual((r["owner"], r["peer"]), ([0], [33]))
        with lauscher({0}), ersetzt(accept_uids=lambda ips, port: [10000], service_uids=lambda: {10000}), \
                self.assertRaises(px.PanelError):
            panel()

        def niemand(ips, port):
            raise ValueError("nimmt keine Verbindung an")
        with ersetzt(accept_uids=niemand), self.assertRaises(px.PanelError):
            panel()

    def test_warten_auf_die_gegenstelle_blockiert_die_schleife_nicht(self):
        srv = Echo()
        pausen: list = []

        def langsam_pruefen(sock, uids):
            time.sleep(0.6)
            return None
        try:
            with echtes_netz(), ersetzt(peer_problem=langsam_pruefen):
                u = Umgebung(srv.port)
                _, token = u.client()
                app = u.app()

                async def go():
                    t = asyncio.ensure_future(takt(pausen))
                    r = await viele(app, token, 2)
                    t.cancel()
                    return r
                self.assertEqual(asyncio.run(go()), [200, 200])
            self.assertLess(max(pausen), 0.4)
        finally:
            srv.close()


async def takt(pausen):
    vor = time.monotonic()
    while True:
        await asyncio.sleep(0.02)
        jetzt = time.monotonic()
        pausen.append(jetzt - vor)
        vor = jetzt


class X5Bremsen(unittest.TestCase):
    def test_haengender_dateidienst_haelt_die_schleife_nicht_an(self):
        u = Umgebung()
        _, token = u.client()
        app = u.app(httpx.MockTransport(Weiche()))
        echt = u.res.config

        def traege():
            time.sleep(0.6)
            return echt()
        u.res.config = traege
        pausen: list = []

        async def go():
            t = asyncio.ensure_future(takt(pausen))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p") as c:
                h = {"Authorization": f"Bearer {token}"}
                rs = await asyncio.gather(c.post("/v1/chat/completions", json=chat(), headers=h),
                                          c.get("/v1/models", headers=h))
            t.cancel()
            return [r.status_code for r in rs]
        self.assertEqual(asyncio.run(go()), [200, 200])
        self.assertLess(max(pausen), 0.4)

    def test_eigene_frist_fuer_den_dateidienst(self):
        u = Umgebung()
        _, token = u.client()
        m = Weiche()
        app = u.app(httpx.MockTransport(m))
        u.res.config = lambda: time.sleep(1) or {}
        with mock.patch.object(px, "PLAN_TIMEOUT", 0.2, create=True):
            for art, pfad, js in (("POST", "/v1/chat/completions", chat()), ("GET", "/v1/models", None)):
                self.assertEqual(ruf(app, art, pfad, token, js).status_code, 503)
        self.assertEqual((m.reqs, app.state.inflight.total), ([], 0))

    def test_yaml_wachstum(self):
        import importlib.util
        spec = importlib.util.find_spec("yaml")
        if spec is None or not spec.origin:
            self.skipTest("PyYAML fehlt")
        yaml_dir = os.path.dirname(os.path.dirname(spec.origin))

        def bombe(anfang, glied, ende):
            return anfang + "".join(glied.format(i=i, v=",".join([f"*a{i - 1}"] * 10)) for i in range(1, 9)) + ende
        for text in (bombe("a0: &a0 [x,x,x,x,x,x,x,x,x,x]\n", "a{i}: &a{i} [{v}]\n",
                           "providers:\n  pc-ollama:\n    api: *a8\n    api_key: *a8\n  nas: {name: *a8, api: 'http://10.0.0.1'}\n"),
                     bombe("a0: &a0 {x: y}\n", "a{i}: &a{i} {{<<: [{v}]}}\n", "providers:\n  pc-ollama:\n    <<: *a8\n"),
                     "providers: " + "[" * 5000, "a: &a\n  b: *a\nproviders: *a\n", "x: 1\n---\ny: 2\n"):
            with self.subTest(text=text[:30]):
                u = Umgebung()
                _, token = u.client()
                f = u.d / "data/config.yaml"
                f.write_text(text)
                # eigener Prozess mit Speicher- und Zeitgrenze, damit ein Rückfall die Testmaschine nicht lahmlegt
                code = ("import resource, sys; resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30)); "
                        "resource.setrlimit(resource.RLIMIT_CPU, (10, 10)); "
                        "sys.path[:0] = [sys.argv[1]]; import nuorb_llmproxy as p; r = p.Resolver(sys.argv[2], '', '')\n"
                        "try:\n t = p.providers_module().targets(p._providers_cfg(r.config()), 'pc-ollama')\n"
                        " print(max(len(str(x['url'])) + len(x['label']) for x in t.values()) < 200)\n"
                        "except p.ProxyError: print(True)")
                # PyYAML kann unter ~/.local liegen, andere Testmodule (test_ui) ändern HOME: Ordner mitgeben
                r = subprocess.run([sys.executable, "-c", code, str(APP), str(f)], capture_output=True, text=True,
                                   timeout=60, env={**os.environ, "NUORB_ADMIN_DIR": str(SRC / "admin"),
                                                    "PYTHONPATH": yaml_dir})
                self.assertEqual(r.stdout.strip(), "True", r.stderr[-300:])

    def test_haengende_namensaufloesungen_sind_begrenzt(self):
        u = Umgebung(bestaetigt=False)
        adresse(u, "http://127.0.0.1:9/v1", "http://modell.lan:8080/v1")
        bestaetige(u, "local", url="http://modell.lan:8080/v1", cloud=False)
        _, token = u.client(parallel=12)
        laufend, hoechstens = [0], [0]
        sperre = threading.Lock()

        def haengt(host, port):
            with sperre:
                laufend[0] += 1
                hoechstens[0] = max(hoechstens[0], laufend[0])
            time.sleep(0.5)
            with sperre:
                laufend[0] -= 1
            raise OSError("weg")
        app = u.app(httpx.MockTransport(Weiche()))
        with ersetzt(resolve_ips=haengt), mock.patch.object(px, "RESOLVE_TIMEOUT", 0.1):
            self.assertEqual(asyncio.run(viele(app, token, 12)), [503] * 12)
            time.sleep(0.6)
        self.assertLessEqual(hoechstens[0], 4)


class X6NichtGesendet(unittest.TestCase):
    def test_nicht_gesendet_verbraucht_kein_budget(self):
        """exp8_g.py: Der PC ist aus. Danach ist das Tagesbudget noch da, auch nach einem Neustart."""
        u = Umgebung()
        cid, token = u.client(requests_day=3)
        app = u.app(httpx.MockTransport(Weiche(**{H(LOKAL): "weg"})))
        self.assertEqual(frage_oft(app, token, 5), [502] * 5)
        with lauscher(set()):                                   # 503 erst beim Verbinden: ebenso
            self.assertEqual(frage_oft(app, token, 2), [503] * 2)
        self.assertEqual(app.state.usage.of(cid)["requests"], 0)
        m = Weiche()
        self.assertEqual(frage_oft(u.app(httpx.MockTransport(m)), token, 4), [200, 200, 200, 429])
        self.assertEqual(len(m.reqs), 3)
        row = px.usage_summary(u.state)["rows"][0]
        self.assertEqual((row["requests"], row["attempts_failed"], row["errors"]), (3, 7, 7))

    def test_wiederholungsschleife_wird_gebremst(self):
        u = Umgebung()
        _, token = u.client()
        _, andere = u.client()
        app = u.app(httpx.MockTransport(Weiche(**{H(LOKAL): "weg"})))
        with mock.patch.object(px, "MAX_UNSENT", 3, create=True):
            self.assertEqual(frage_oft(app, token, 5), [502, 502, 502, 429, 429])
            self.assertEqual(len(zeilen(u)), 3)                 # gebremste Anfragen füllen auch die Datei nicht
            self.assertEqual(frage_oft(app, andere, 1), [502])
            with mock.patch.object(px, "UNSENT_WINDOW", 0.0, create=True):
                self.assertEqual(frage_oft(app, token, 1), [502])   # nach Ablauf des Fensters wieder frei


class X7Schluessel(unittest.TestCase):
    def test_schluessel_an_die_bestaetigung_gebunden(self):
        faelle = (("coding", L, f"api_key: {MOCK_KEY}", "api_key: anderer-schluessel", "config.yaml"),
                  ("docs", {"target": "ep:fremd", "model": "m"}, "NUORB_EP_FREMD_API_KEY=alt-12345678",
                   "NUORB_EP_FREMD_API_KEY=neu-12345678", ".env"),
                  ("architecture", CLOUD, OPENAI_KEY, "sk-proj-" + "Z" * 40, ".env"))
        for rolle, regel, alt, neu, datei in faelle:
            with self.subTest(ziel=regel["target"]):
                u = Umgebung(roles={rolle: regel}, bestaetigt=False)
                with open(u.d / "data/.env", "a") as fh:
                    fh.write("NUORB_EP_FREMD_API_KEY=alt-12345678\n")
                u.freigeben(rolle)
                _, token = u.client(roles=(rolle,), allow_cloud=True)
                url = {"local": "http://127.0.0.1:9/v1", "ep:fremd": "https://llm.example.org/v1",
                       "openai": "https://api.openai.com/v1"}[regel["target"]]
                m = Weiche()
                self.assertEqual((frage(u, token, m, f"nuorb/{rolle}").status_code, m.reqs), (503, []))

                def bestaetigen(u=u, ziel=regel["target"], url=url):
                    return px.panel_api("target_confirm", {"target": ziel, "url": url, "confirm": True,
                                                           "confirm_cloud": True}, state_dir=u.state, targets=u.ziele(),
                                        resolver=u.res)

                def zustand(u=u, ziel=regel["target"]):
                    d = px.panel_api("targets", state_dir=u.state, targets=u.ziele(), resolver=u.res)
                    return {t["id"]: t for t in d["targets"]}[ziel]
                bestaetigen()
                self.assertEqual((frage(u, token, m, f"nuorb/{rolle}").status_code, zustand()["state"]), (200, "ok"))
                f = u.d / "data" / datei
                f.write_text(f.read_text().replace(alt, neu))
                m.reqs.clear()
                r = frage(u, token, m, f"nuorb/{rolle}")
                self.assertEqual((r.status_code, m.reqs), (503, []), r.text)
                self.assertEqual(r.json()["nuorb"]["skipped"][0]["reason"], "key_changed")
                self.assertEqual(zustand()["state"], "key_changed")
                self.assertNotIn(neu.split("=")[-1], r.text + json.dumps(zustand()))
                bestaetigen()
                self.assertEqual(frage(u, token, m, f"nuorb/{rolle}").status_code, 200)

    def test_fingerabdruck_verraet_den_schluessel_nicht(self):
        import hashlib
        u, v = Umgebung(), Umgebung()
        a, b = (px.load_targets(x.state)["local"]["key"] for x in (u, v))
        self.assertNotEqual(a, b)                               # gleicher Schlüssel, anderer geheimer Wert
        self.assertNotIn(hashlib.sha256(MOCK_KEY.encode()).hexdigest()[:16], a)
        f = os.path.join(u.state, "fingerprint.key")
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        self.assertNotIn("key", json.dumps([t["confirmed"] for t in px.panel_api(
            "targets", state_dir=u.state, targets=u.ziele(), resolver=u.res)["targets"]]))
        _, token = u.client()
        m = Weiche()
        os.chmod(f, 0o644)
        self.assertEqual(frage(u, token, m).status_code, 503)
        os.unlink(f)                                            # geheimer Wert weg: alles neu bestätigen
        self.assertEqual((frage(u, token, m).status_code, m.reqs), (503, []))
        self.assertFalse(os.path.exists(f))                     # der Proxy legt ihn nie selbst an

    def test_alte_bestaetigung_ohne_bindung_gilt_nicht(self):
        for weg in ("key", "peer"):
            u = Umgebung()
            tg = px.load_targets(u.state)
            del tg["local"][weg]
            px.save_targets(u.state, tg)
            m = Weiche()
            r = frage(u, u.client()[1], m)
            self.assertEqual((r.status_code, m.reqs), (503, []))
            self.assertEqual(r.json()["nuorb"]["skipped"][0]["reason"], "unconfirmed")


class X8Robustheit(unittest.TestCase):
    def test_own_ip_ohne_ipv6(self):
        import errno
        echt = socket.socket

        def ohne6(*a, **k):
            if a and a[0] == socket.AF_INET6:
                raise OSError(errno.EAFNOSUPPORT, "kein IPv6")
            return echt(*a, **k)
        with ersetzt(own_ip=ECHT["own_ip"]), mock.patch.object(px.socket, "socket", ohne6):
            self.assertEqual(px.check_ips(11434, ["10.255.255.9", "fd00::9"]), (False, False))

        def kaputt(*a, **k):
            raise OSError(errno.EMFILE, "zu viele Dateien")
        with mock.patch.object(px.socket, "socket", kaputt):
            self.assertTrue(ECHT["own_ip"]("10.255.255.9"))     # unklar: wie die eigene Adresse behandeln

    def test_schluessel_mit_zeilenumbruch(self):
        for wert in ('"geheim-wert\\nX-Boese: 1"', "geheim-wert-mit-ä", "'geheim wert'", "[geheim-wert]"):
            with self.subTest(wert=wert):
                u = Umgebung(bestaetigt=False)
                adresse(u, f"api_key: {MOCK_KEY}", f"api_key: {wert}")
                gut = {"target": "local", "url": "http://127.0.0.1:9/v1", "confirm": True}
                if not wert.startswith("["):                    # eine Liste zählt als fehlender Schlüssel
                    with self.assertRaises(px.PanelError) as cm:
                        px.panel_api("target_confirm", gut, state_dir=u.state, targets=u.ziele(), resolver=u.res)
                    self.assertNotIn("geheim", str(cm.exception))
                m = Weiche()
                r = frage(u, u.client()[1], m)
                self.assertEqual((r.status_code, m.reqs), (503, []))
                self.assertNotIn("geheim", r.text)

    def test_kaputte_targets_json_wiederherstellen(self):
        for art in ("inhalt", "rechte", "symlink", "geheimnis"):
            with self.subTest(art=art):
                u = Umgebung()
                _, token = u.client()
                f = os.path.join(u.state, "fingerprint.key" if art == "geheimnis" else "targets.json")
                with open(f, "rb") as fh:
                    vorher = fh.read()
                with self.assertRaises(px.PanelError):          # nur, wenn wirklich etwas kaputt ist
                    px.panel_api("targets_reset", {"confirm": True}, state_dir=u.state)
                if art in ("rechte", "geheimnis"):
                    os.chmod(f, 0o644)
                elif art == "symlink":
                    os.rename(f, f + ".echt")
                    os.symlink(f + ".echt", f)
                else:
                    vorher = b"{kaputt"
                    with open(f, "wb") as fh:
                        fh.write(vorher)
                m = Weiche()
                self.assertEqual(frage(u, token, m).status_code, 503)
                d = px.panel_api("targets", state_dir=u.state, targets=u.ziele(), resolver=u.res)
                self.assertTrue(d["problem"])
                with self.assertRaises((px.PanelError, px.ProxyError)):    # Bestätigen überschreibt nie still
                    px.panel_api("target_confirm", {"target": "local", "url": "http://127.0.0.1:9/v1", "confirm": True},
                                 state_dir=u.state, targets=u.ziele(), resolver=u.res)
                with self.assertRaises(px.PanelError):
                    px.panel_api("targets_reset", {}, state_dir=u.state)
                r = px.panel_api("targets_reset", {"confirm": True}, state_dir=u.state)
                self.assertEqual(len(r["moved"]), 1)
                weg = os.path.join(u.state, r["moved"][0])
                self.assertTrue(os.path.lexists(weg))           # beiseitegelegt, nicht gelöscht
                if art != "symlink":
                    with open(weg, "rb") as fh:
                        self.assertEqual(fh.read(), vorher)
                self.assertEqual((frage(u, token, m).status_code, m.reqs), (503, []))   # nichts gilt als bestätigt
                px.panel_api("target_confirm", {"target": "local", "url": "http://127.0.0.1:9/v1", "confirm": True},
                             state_dir=u.state, targets=u.ziele(), resolver=u.res)
                self.assertEqual(frage(u, token, m).status_code, 200)

    def test_seite_ki_zugaenge(self):
        js = (APP / "pages/ki-zugaenge.js").read_text(encoding="utf-8")
        html = (APP / "pages/parts/ki-zugaenge.html").read_text(encoding="utf-8")
        import re
        self.assertEqual(set(re.findall(r'\$\("([A-Za-z]+)"\)', js)) - set(re.findall(r'id="([^"]+)"', html)), set())
        en, de = (re.search(r"const %s = \{(.*?)\n  \};" % x, js, re.S).group(1) for x in ("EN", "DE"))
        ks = [set(re.findall(r"(?:^|[\s,])(\w+): \"", t)) for t in (en, de)]
        self.assertEqual(ks[0], ks[1])
        self.assertEqual(set(re.findall(r'data-t="([^"]+)"', html)) - ks[0], set())
        for teil in ("/api/llm-clients/lock-repair", "d.lock.problem", "sureTarget(t.id, t.url, t)", "check: t.check", "e.data.confirm_cloud", "/api/llm-clients/targets/reset",
                     "/api/llm-clients/roles", "e.data.loosens", "confirm_loosen: e.data.loosens", "confirm_cloud: true"):
            self.assertIn(teil, js)
        self.assertEqual(len(re.findall(r"sureTarget: \(id, u, t\) => `\$\{u\}", js)), 2)   # X4: zuerst die Adresse
        self.assertNotRegex(js + html, "[\u2013\u2014]")
        self.assertNotIn("innerHTML", js)


# ================================================================== Review Welle 3c (Y1 bis Y7)
URLS = {"local": "http://127.0.0.1:9/v1", "ep:lan": "http://192.168.1.50:8080/v1"}


def ziel_bestaetigen(u, tid, res=None):
    return px.panel_api("target_confirm", {"target": tid, "url": URLS[tid], "confirm": True, "confirm_cloud": True},
                        state_dir=u.state, targets=u.ziele(), resolver=res or u.res)


def waehrend_der_bestaetigung(u, tid, tun):
    """tid bestätigen und, während die Prüfung noch liest, tun() ausführen (exp10_a.py 1). Gibt den Fehler zurück."""
    drin, weiter, fehler = threading.Event(), threading.Event(), []

    class Langsam(px.Resolver):
        def config(self):
            drin.set()
            weiter.wait(10)
            return super().config()

    def lauf():
        try:
            ziel_bestaetigen(u, tid, Langsam(u.res.config_yaml, u.res.env_file, u.res.routing_json))
        except ValueError as exc:
            fehler.append(exc)
    t = threading.Thread(target=lauf)
    t.start()
    try:
        assert drin.wait(5)
        tun()
    finally:
        weiter.set()
        t.join(10)
    return fehler[0] if fehler else None


class Y1Sperre(unittest.TestCase):
    def test_entfernen_gewinnt_immer(self):
        for entfernt in ("ep:lan", "local"):
            with self.subTest(entfernt=entfernt):
                u = Umgebung()
                vorher = px.load_targets(u.state)

                def tun(u=u, entfernt=entfernt):
                    px.panel_api("target_remove", {"confirm": True}, entfernt, state_dir=u.state)
                fehler = waehrend_der_bestaetigung(u, "local", tun)
                del vorher[entfernt]
                self.assertEqual(px.load_targets(u.state), vorher)
                self.assertIsInstance(fehler, px.Conflict)

    def test_entfernen_gewinnt_auch_nach_hin_und_zurueck(self):
        u = Umgebung()
        vorher = px.load_targets(u.state)

        def tun():                                  # entfernt, wiederhergestellt, wieder entfernt
            px.panel_api("target_remove", {"confirm": True}, "local", state_dir=u.state)
            px.save_targets(u.state, vorher)
        self.assertIsInstance(waehrend_der_bestaetigung(u, "local", tun), px.Conflict)
        self.assertEqual(px.load_targets(u.state), vorher)

    def test_zuruecksetzen_gewinnt(self):
        for datei in ("targets.json", "fingerprint.key"):
            with self.subTest(datei=datei):
                u = Umgebung()

                def tun(u=u, datei=datei):
                    os.chmod(os.path.join(u.state, datei), 0o644)
                    px.panel_api("targets_reset", {"confirm": True}, state_dir=u.state)
                self.assertIsInstance(waehrend_der_bestaetigung(u, "local", tun), px.Conflict)
                z = {t["id"]: t["state"] for t in px.panel_api("targets", state_dir=u.state, targets=u.ziele(),
                                                               resolver=u.res)["targets"]}
                self.assertNotEqual(z["local"], "ok")

    def test_zwei_erste_bestaetigungen_ein_geheimer_wert(self):
        u = Umgebung(bestaetigt=False)
        werte, start = [], threading.Barrier(8)

        def lauf():
            start.wait()
            werte.append(px.fingerprint_secret(u.state, create=True))
        ts = [threading.Thread(target=lauf) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual((len(werte), len(set(werte))), (8, 1))
        self.assertEqual(sorted(os.listdir(u.state)), [".lock", "fingerprint.key", "send.gate"])
        u = Umgebung(bestaetigt=False)
        fehler = waehrend_der_bestaetigung(u, "local", lambda: ziel_bestaetigen(u, "ep:lan"))
        self.assertIsInstance(fehler, px.Conflict)
        ziel_bestaetigen(u, "local")
        z = {t["id"]: t["state"] for t in px.panel_api("targets", state_dir=u.state, targets=u.ziele(),
                                                       resolver=u.res)["targets"]}
        self.assertEqual((z["local"], z["ep:lan"]), ("ok", "ok"))

    def test_zugaenge_aus_mehreren_prozessen(self):
        """Echter Wettlauf: vier Prozesse legen an und widerrufen zugleich, nichts geht verloren."""
        u = Umgebung(bestaetigt=False)
        alte = [u.client()[0] for _ in range(20)]
        code = ("import sys, nuorb_llmproxy as p\n"
                "st, n, *alte = sys.argv[1:]\n"
                "for i in range(10):\n"
                "    p.issue_client(st, f'neu{n}x{i}', ['coding'])\n"
                "    if alte: assert p.revoke_client(st, alte.pop())\n")
        env = {**os.environ, "NUORB_ADMIN_DIR": str(SRC / "admin"), "PYTHONPATH": str(APP)}
        ps = [subprocess.Popen([sys.executable, "-c", code, u.state, str(i), *(alte[i * 10:i * 10 + 10] if i < 2 else [])],
                               env=env, stderr=subprocess.PIPE, text=True) for i in range(4)]
        for p_ in ps:
            _, err = p_.communicate(timeout=60)
            self.assertEqual(p_.returncode, 0, err[-300:])
        self.assertEqual(sorted(c["name"] for c in px.load_clients(u.state).values()),
                         sorted(f"neu{n}x{i}" for n in range(4) for i in range(10)))

    def test_sperre_mit_frist_und_sicherer_datei(self):
        u = Umgebung()
        f = os.path.join(u.state, ".lock")
        with px.state_lock(u.state):
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
            t0 = time.monotonic()
            with mock.patch.object(px, "LOCK_TIMEOUT", 0.2), self.assertRaisesRegex(px.RevokeFailed, "Busy"):
                px.revoke_client(u.state, "c_000000000000")
            self.assertLess(time.monotonic() - t0, 3)
            with mock.patch.object(px, "LOCK_TIMEOUT", 0.0), self.assertRaises(px.Conflict):
                px.panel_api("create", {"name": "x", "roles": ["coding"]}, state_dir=u.state)
            with open(f) as fh:
                self.assertFalse(os.get_inheritable(fh.fileno()))
        self.assertFalse(px.revoke_client(u.state, "c_000000000000"))   # danach wieder frei
        # ein abgestürzter Prozess gibt die Sperre frei
        code = ("import os, sys, nuorb_llmproxy as p\n"
                "with p.state_lock(sys.argv[1]): os._exit(3)")
        r = subprocess.run([sys.executable, "-c", code, u.state], timeout=30,
                           env={**os.environ, "PYTHONPATH": str(APP)})
        self.assertEqual(r.returncode, 3)
        self.assertFalse(px.revoke_client(u.state, "c_000000000000"))
        fremd = u.d / "fremd"
        fremd.write_text("x")
        os.unlink(f)
        os.symlink(fremd, f)
        with self.assertRaisesRegex(px.RevokeFailed, "ProxyError lock"):
            px.revoke_client(u.state, "c_000000000000")
        os.unlink(f)
        os.mkfifo(f, 0o600)
        with self.assertRaisesRegex(px.RevokeFailed, "ProxyError lock"):
            px.revoke_client(u.state, "c_000000000000")


class Dateidienst:
    """Ersatz für nuorb-hfs auf einem echten Unix-Socket: normal oder tröpfelnd (exp10_b.py). Merkt sich die Pfade."""

    def __init__(self, dateien):
        self.dateien, self.troepfelt, self.gelesen = dateien, False, []
        self.ende = threading.Event()
        self.pfad = str(T / f"hfs{time.monotonic_ns()}")
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(self.pfad)
        self.srv.listen(32)
        threading.Thread(target=self.annehmen, daemon=True).start()

    def annehmen(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.bedienen, args=(c,), daemon=True).start()

    def bedienen(self, c):
        import base64
        with c, contextlib.suppress(OSError):
            req = b""
            while not req.endswith(b"\n"):
                req += c.recv(65536)
            pfad = json.loads(req)["path"]
            self.gelesen.append(os.path.basename(pfad))
            while self.troepfelt and not self.ende.is_set():
                c.sendall(b" ")
                time.sleep(0.05)
            if not self.ende.is_set():
                c.sendall(json.dumps({"ok": True, "data": base64.b64encode(
                    self.dateien[os.path.basename(pfad)]()).decode()}).encode() + b"\n")

    def close(self):
        self.ende.set()
        self.srv.close()


class Y2Fristen(unittest.TestCase):
    def dienst(self, u):
        import nuorb_hfs
        d = Dateidienst({n: (u.d / "data" / n).read_bytes for n in ("config.yaml", ".env")})
        self.addCleanup(d.close)
        return d, px.HfsResolver(u.res.config_yaml, u.res.env_file, u.res.routing_json, nuorb_hfs.Client(d.pfad))

    def test_feste_frist_und_groesse_je_aufruf(self):
        import nuorb_hfs
        u = Umgebung()
        d, res = self.dienst(u)
        d.troepfelt = True
        t0 = time.monotonic()
        with self.assertRaises(OSError):
            nuorb_hfs.Client(d.pfad).call("read", path=u.res.config_yaml, timeout=0.4)
        self.assertLess(time.monotonic() - t0, 2)
        d.troepfelt = False
        with self.assertRaises(OSError):
            nuorb_hfs.Client(d.pfad).call("read", path=u.res.config_yaml, timeout=5, max_answer=50)
        self.assertIn("pc-ollama", res.config()["providers"])

    def test_troepfelnder_dienst_danach_gesund(self):
        u = Umgebung()
        _, token = u.client(parallel=16)
        d, res = self.dienst(u)
        app = px.make_app(res, u.state, transport=httpx.MockTransport(Weiche()))
        with mock.patch.object(px, "PLAN_TIMEOUT", 0.4):
            d.troepfelt = True
            for _ in range(2):
                self.assertEqual(asyncio.run(viele(app, token, 4)), [503] * 4)
            d.troepfelt = False
            time.sleep(0.5)                                     # die Threads sind nach der Frist wirklich frei
            vorher = len(d.gelesen)
            self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 200)
            self.assertGreater(len(d.gelesen), vorher)

    def test_frist_gilt_fuer_den_ganzen_plan_und_env_nur_einmal(self):
        u = Umgebung()
        _, token = u.client(allow_cloud=True)
        px.save_routes(u.state, {"roles": {"coding": {"primary": CLOUD, "allow_cloud": True, "fallback": [
            {"target": "ep:fremd", "model": "m"}, CLOUD, L]}}})
        d, res = self.dienst(u)
        app = px.make_app(res, u.state, transport=httpx.MockTransport(Weiche()))
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 200)
        self.assertEqual(sorted(d.gelesen), [".env", "config.yaml"])
        echt = dict(d.dateien)
        for n, f in echt.items():                               # jede Datei für sich bliebe in der Frist
            d.dateien[n] = lambda f=f: time.sleep(0.4) or f()
        t0 = time.monotonic()
        with mock.patch.object(px, "PLAN_TIMEOUT", 0.6), res.bounded(time.monotonic() + 0.6), \
                self.assertRaises(px.ProxyError):
            res.config()
            res.env("OPENAI_API_KEY")
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_yaml_nur_einmal_zugleich_und_begrenzt(self):
        u = Umgebung()
        zugleich, zahl, hoechstens, sperre = [0], [0], [0], threading.Lock()
        echt = px.read_providers

        def langsam_lesen(raw):
            with sperre:
                zugleich[0] += 1
                zahl[0] += 1
                hoechstens[0] = max(hoechstens[0], zugleich[0])
            time.sleep(0.1)
            with sperre:
                zugleich[0] -= 1
            return echt(raw)
        u.res._cache.clear()                                    # die Umgebung hat schon einmal gelesen
        with ersetzt(read_providers=langsam_lesen):
            ts = [threading.Thread(target=u.res.config) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual((zahl[0], hoechstens[0]), (1, 1))
            f = u.d / "data/config.yaml"
            gut = f.read_text()
            f.write_text("a: [")                                # auch ein Fehler wird nur einmal berechnet
            for _ in range(3):
                with self.assertRaises(px.ProxyError):
                    u.res.config()
            self.assertEqual(zahl[0], 2)
        # Die Vorlage von Hermes v0.23.4 hat 133735 Bytes, fast nur Kommentare: muss passen
        f.write_text("# Kommentar aus der Vorlage von Hermes\n" * 4000 + gut)
        self.assertGreater(f.stat().st_size, 140_000)
        self.assertIn("pc-ollama", u.res.config()["providers"])
        f.write_text("# x\n" * 70_000 + gut)
        with self.assertRaises(px.ProxyError):
            u.res.config()
        (u.d / "data/.env").write_text("# x\n" * 70_000)
        with self.assertRaises(px.ProxyError):
            u.res.env("OPENAI_API_KEY")

    def test_unsinnige_antworten_des_dienstes(self):
        u = Umgebung()
        for antwort in ({}, {"data": 5}, {"data": "kein base64!"}, {"data": None}):
            class Falsch:
                def call(self, op, antwort=antwort, **kw):
                    return antwort
            with self.subTest(antwort=antwort), self.assertRaises(px.ProxyError):
                px.HfsResolver(u.res.config_yaml, u.res.env_file, u.res.routing_json, Falsch()).config()


class Y4Entzug(unittest.TestCase):
    def waehrend_des_plans(self, u, token, tun):
        m = Weiche()
        app = u.app(httpx.MockTransport(m))
        echt = u.res.config

        def config():
            tun()
            return echt()
        u.res.config = config
        r = ruf(app, "POST", "/v1/chat/completions", token, chat())
        self.assertEqual((r.status_code, m.reqs), (503, []), r.text)
        self.assertEqual(r.json()["nuorb"]["reason"], "revoked")
        self.assertEqual(app.state.inflight.total, 0)

    def test_bestaetigung_waehrend_des_plans_entfernt(self):
        for regel, ziel in ((L, "local"), (CLOUD, "openai")):
            with self.subTest(ziel=ziel):
                u = Umgebung(roles={"coding": regel})
                u.freigeben("coding")
                self.waehrend_des_plans(u, u.client(allow_cloud=True)[1], lambda u=u, ziel=ziel: px.panel_api(
                    "target_remove", {"confirm": True}, ziel, state_dir=u.state))

    def test_cloud_der_rolle_waehrend_des_plans_entzogen(self):
        for neu in ({}, {"coding": {"allow_cloud": True, "sensitive": True}}):
            with self.subTest(neu=neu):
                u = Umgebung(roles={"coding": CLOUD})
                u.freigeben("coding")
                self.waehrend_des_plans(u, u.client(allow_cloud=True)[1],
                                        lambda u=u, neu=neu: px.save_routes(u.state, {"roles": neu}))

    def test_entzug_vor_dem_fallback_und_waehrend_der_aufloesung(self):
        u = Umgebung()
        px.save_routes(u.state, {"roles": {"coding": {"fallback": [LANR]}}})
        _, token = u.client()
        gesehen: list = []

        def gegenstelle(req):
            gesehen.append(req.url.host)
            px.panel_api("target_remove", {"confirm": True}, "ep:lan", state_dir=u.state)
            return httpx.Response(503, json={})
        r = frage(u, token, gegenstelle)
        self.assertEqual((r.status_code, gesehen), (503, [LOKAL]))
        u = Umgebung(roles={"docs": {"target": "ep:fremd", "model": "m"}})
        u.freigeben("docs")
        _, token = u.client(roles=("docs",), allow_cloud=True)

        def aufloesen(host, port):
            px.panel_api("target_remove", {"confirm": True}, "ep:fremd", state_dir=u.state)
            return ["93.184.216.34"]
        m = Weiche()
        with ersetzt(resolve_ips=aufloesen):
            self.assertEqual((frage(u, token, m, "nuorb/docs").status_code, m.reqs), (503, []))


class Y5Rollen(unittest.TestCase):
    def setUp(self):
        self.u = Umgebung()
        px.save_routes(self.u.state, {"roles": {
            "coding": {"primary": {"target": "ep:weg", "model": "m"}, "fallback": [L]},   # Ziel gibt es nicht mehr
            "docs": {"allow_cloud": True}, "tests": {"sensitive": True}}, **PREISE, "limits": {"parallel_cloud": 2}})

    def ruf(self, changes, **kw):
        return px.panel_api("role_flags", {"changes": changes, **kw}, state_dir=self.u.state)

    def rollen(self):
        return px.load_routes(self.u.state)["roles"]

    def rev(self):
        return px.panel_api("routing", state_dir=self.u.state)["rev"]

    def test_einschraenken_geht_immer(self):
        vorher = px.load_routes(self.u.state)
        r = self.ruf({"docs": {"allow_cloud": False}, "coding": {"sensitive": True}}, rev="veraltet")
        self.assertEqual(r["loosened"], [])
        n = px.load_routes(self.u.state)
        self.assertNotIn("docs", n["roles"])
        self.assertEqual(n["roles"]["coding"], {**vorher["roles"]["coding"], "sensitive": True})
        self.assertEqual({k: v for k, v in n.items() if k != "roles"}, {k: v for k, v in vorher.items() if k != "roles"})
        self.assertEqual(n["roles"]["tests"], vorher["roles"]["tests"])

    def test_jede_lockerung_wird_genannt_und_einzeln_bestaetigt(self):
        aend = {"tests": {"sensitive": False}, "coding": {"allow_cloud": True}, "docs": {"allow_cloud": True}}
        alle = ["coding:allow_cloud", "tests:sensitive"]
        vorher, rev = self.rollen(), self.rev()
        for kw in ({}, {"confirm_loosen": []}, {"confirm_loosen": alle[:1]}, {"confirm_loosen": [*alle, "x:y"]},
                   {"confirm_loosen": True}):
            with self.subTest(kw=kw), self.assertRaises(px.NeedsLoosen) as cm:
                self.ruf(aend, rev=rev, **kw)
            self.assertEqual(cm.exception.loosens, alle)
        for alt in ("", "veraltet", None):
            with self.subTest(rev=alt), self.assertRaises(px.Conflict):
                self.ruf(aend, rev=alt, confirm_loosen=alle)
        self.assertEqual(self.rollen(), vorher)
        self.assertEqual(self.ruf(aend, rev=rev, confirm_loosen=alle)["loosened"], alle)
        self.assertEqual((self.rollen()["coding"]["allow_cloud"], "tests" in self.rollen()), (True, False))
        with self.assertRaises(px.Conflict):                     # derselbe Stand gilt kein zweites Mal
            self.ruf({"tests": {"allow_cloud": True}}, rev=rev, confirm_loosen=["tests:allow_cloud"])

    def test_zweites_fenster_bleibt_erhalten(self):
        rev = self.rev()
        self.ruf({"docs": {"allow_cloud": False}})                # Fenster 2 entzieht
        self.ruf({"coding": {"sensitive": True}}, rev=rev)         # Fenster 1 sendet nur seine eigene Änderung
        self.assertNotIn("docs", self.rollen())

    def test_ungueltige_angaben(self):
        for ch in ({}, [], {"boss": {"allow_cloud": True}}, {"docs": {}}, {"docs": {"allow_cloud": 1}},
                   {"docs": {"primary": None}}, {"docs": True}):
            with self.subTest(ch=ch), self.assertRaises(px.PanelError):
                self.ruf(ch)
        with self.assertRaises(px.PanelError):
            px.panel_api("role_flags", {"changes": {"docs": {"allow_cloud": False}}, "x": 1}, state_dir=self.u.state)


class Y3Anzeige(unittest.TestCase):
    def zeile(self, u, tid="openai"):
        d = px.panel_api("targets", state_dir=u.state, targets=u.ziele(), resolver=u.res)
        return {t["id"]: t for t in d["targets"]}[tid]

    def bestaetigen(self, u, check, tid="openai", url="https://api.openai.com/v1"):
        return px.panel_api("target_confirm", {"target": tid, "url": url, "confirm": True, "confirm_cloud": True,
                                               "check": check}, state_dir=u.state, targets=u.ziele(), resolver=u.res)

    def test_schluessel_seit_der_anzeige_getauscht(self):
        """exp10_a.py 2"""
        u = Umgebung()
        check = self.zeile(u)["check"]
        f = u.d / "data/.env"
        alt = f.read_text()
        f.write_text(alt.replace(OPENAI_KEY, "sk-proj-" + "F" * 40))
        with self.assertRaises(px.Conflict):
            self.bestaetigen(u, check)
        self.assertEqual(self.zeile(u)["state"], "key_changed")
        f.write_text(alt)
        self.bestaetigen(u, check)

    def test_kennung_gilt_nur_fuer_diese_zeile_und_kurz(self):
        u = Umgebung()
        check = self.zeile(u)["check"]
        teile = check.split(".")
        for falsch in ("", "x", check + "0", None, 5, f"{int(teile[0]) + 1}.{teile[1]}", "9" * 5000 + ".x",
                       self.zeile(u, "local")["check"]):
            with self.subTest(falsch=str(falsch)[:20]), self.assertRaises(px.Conflict):
                self.bestaetigen(u, falsch)
        with mock.patch.object(px.time, "time", lambda jetzt=time.time(): jetzt + px.CHECK_TTL + 1), \
                self.assertRaises(px.Conflict):
            self.bestaetigen(u, check)
        with mock.patch.object(px, "CHECK_SECRET", b"x" * 32), self.assertRaises(px.Conflict):   # Panel neu gestartet
            self.bestaetigen(u, check)
        self.bestaetigen(u, check)

    def test_nur_lange_schluessel_mit_vier_zeichen(self):
        u = Umgebung()
        z = self.zeile(u)
        self.assertEqual((z["key_set"], z["key_hint"]), (True, OPENAI_KEY[-4:]))
        self.assertNotIn(OPENAI_KEY[-8:], json.dumps(z))
        adresse(u, f"api_key: {MOCK_KEY}", "api_key: kurz-1234")
        z = self.zeile(u, "local")
        self.assertEqual((z["key_set"], z["key_hint"]), (True, ""))
        self.assertNotIn("1234", json.dumps(z))
        self.assertEqual([self.zeile(u, "ep:lan")[k] for k in ("key_set", "key_hint")], [False, ""])


class Y7Katalog(unittest.TestCase):
    def test_neue_anbieteradresse_sperrt_nur_dieses_ziel(self):
        """exp10_a.py 6"""
        u = Umgebung()
        u.freigeben("architecture")
        _, token = u.client(roles=("coding", "architecture"), allow_cloud=True)
        with mock.patch.dict(px.providers_module().CATALOG["openai"], base_url="https://api.openai.com/v2"):
            m = Weiche()
            self.assertEqual(frage(u, token, m).status_code, 200)
            r = frage(u, token, m, "nuorb/architecture")
            self.assertEqual((r.status_code, r.json()["nuorb"]["skipped"][0]["reason"]), (503, "address_changed"))
            self.assertEqual(m.hosts(), [LOKAL])
            d = px.panel_api("targets", state_dir=u.state, targets=u.ziele(), resolver=u.res)
            z = {t["id"]: t["state"] for t in d["targets"]}
            self.assertEqual((d["problem"], z["local"], z["openai"]), (None, "ok", "changed"))


# ================================================================== Review Welle 3d (Z7, Z8, Z11)
class TlsServer:
    """https auf 127.0.0.1 für „localhost“. beim_tls() läuft im TLS-Aufbau: TCP steht, gesendet hat der Client noch
    nichts von der Anfrage. seen: Pfade der Anfragen, die wirklich ankamen."""

    def __init__(self):
        key, self.crt = str(T / "z7.key"), str(T / "z7.crt")
        if not os.path.exists(self.crt):
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                            "-keyout", key, "-out", self.crt, "-days", "2", "-subj", "/CN=localhost",
                            "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        self.seen: list = []
        self.beim_tls = lambda: None
        aussen = self
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.crt, key)
        ctx.sni_callback = lambda sock, name, c: aussen.beim_tls()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                aussen.seen.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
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

            def handle_error(self, request, client_address):   # abgebrochene Verbindung ist hier erwartet
                pass
        self.srv = Server(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        self.url = f"https://localhost:{self.srv.server_address[1]}/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Z7Entzug(unittest.TestCase):
    def test_zugang_vor_dem_senden_widerrufen(self):
        """exp11_a Z7: Widerruf während der Namensauflösung. Danach geht nichts mehr hinaus."""
        u = Umgebung(roles={"docs": {"target": "ep:fremd", "model": "m"}})
        u.freigeben("docs")
        cid, token = u.client(roles=("docs",), allow_cloud=True)

        def aufloesen(host, port):
            px.revoke_client(u.state, cid)
            return ["93.184.216.34"]
        m = Weiche()
        with nur_loopback(), ersetzt(resolve_ips=aufloesen):
            r = frage(u, token, m, "nuorb/docs")
        self.assertEqual((r.status_code, m.reqs), (401, []), r.text)

    def test_entzug_nach_tcp_waehrend_tls(self):
        """Letzte Prüfung nach TCP und TLS, direkt vor den Kopfzeilen: für Ziele auf diesem Server, entfernte und feste."""
        try:
            srv = TlsServer()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("openssl fehlt")
        self.addCleanup(srv.close)
        trust, echt = ssl.create_default_context(cafile=srv.crt), httpx.AsyncClient

        def mit_ca(**kw):
            return echt(**({**kw, "verify": trust} if "base_url" not in kw else kw))

        def entziehen(u, cid, ziel, was):
            if was == "zugang":
                px.revoke_client(u.state, cid)
            elif was == "ziel":
                px.panel_api("target_remove", {"confirm": True}, ziel, state_dir=u.state)
            elif was == "rolle":
                px.panel_api("role_flags", {"changes": {"coding": {"sensitive": True}}}, state_dir=u.state)
        for art in ("eigener Server", "entfernt", "fest"):
            for was, code in (("nichts", 200), ("zugang", 401), ("ziel", 503), ("rolle", 503)):
                for stream in (False, True):
                    with self.subTest(art=art, was=was, stream=stream), nur_loopback(), echtes_netz(), \
                            ersetzt(own_ip=ECHT["own_ip"] if art == "eigener Server" else lambda ip: False), \
                            mock.patch.dict(px.providers_module().CATALOG["openai"], base_url=srv.url), \
                            mock.patch.object(httpx, "AsyncClient", mit_ca):
                        ziel = "openai" if art == "fest" else "local"
                        u = Umgebung(bestaetigt=False, roles={"coding": {"target": ziel, "model": "m"}})
                        adresse(u, "http://127.0.0.1:9/v1", srv.url)
                        u.freigeben("coding")
                        bestaetige(u, ziel, url=srv.url, cloud=art == "fest",
                                   owner=[os.getuid()] if art == "eigener Server" else None)
                        cid, token = u.client(allow_cloud=True)
                        app = u.app()
                        srv.seen.clear()
                        einmal: list = []

                        def beim_tls(u=u, cid=cid, ziel=ziel, was=was, einmal=einmal):
                            if not einmal:
                                einmal.append(1)
                                entziehen(u, cid, ziel, was)
                        srv.beim_tls = beim_tls
                        r = ruf(app, "POST", "/v1/chat/completions", token, chat(stream=stream))
                        self.assertEqual((r.status_code, len(srv.seen), einmal), (code, int(code == 200), [1]), r.text)
                        self.assertEqual(app.state.usage.of(cid)["requests"], int(code == 200))
                        self.assertEqual((app.state.inflight.total, app.state.usage.pending), (0, {}))


class Z8Routing(unittest.TestCase):
    def setUp(self):
        self.u = Umgebung()
        self.basis = {"roles": {"coding": {"allow_cloud": True, "primary": CLOUD}, "docs": {"sensitive": True},
                                "tests": {"primary": L}}, **PREISE, "limits": {"parallel_cloud": 2}}
        px.save_routes(self.u.state, self.basis)

    def stand(self):
        return px.panel_api("routing", state_dir=self.u.state)

    def setzen(self, routes, **kw):
        return px.panel_api("routing_set", {"routes": routes, "confirm_cloud": True, **kw}, state_dir=self.u.state)

    def test_aelterer_inhalt_hebt_nichts_auf(self):
        """exp11_a Z8: Ein alter Inhalt brachte die entfernte Einschränkung still zurück."""
        alt = self.stand()
        px.panel_api("role_flags", {"changes": {"tests": {"sensitive": True}}}, state_dir=self.u.state)
        vorher = px.load_routes(self.u.state)
        for kw in ({}, {"rev": None}, {"rev": "leer"}, {"rev": alt["rev"]},
                   {"rev": alt["rev"], "confirm_loosen": ["tests:sensitive"]}):
            with self.subTest(kw=kw), self.assertRaises(px.Conflict):
                self.setzen(alt["routes"], **kw)
        with self.assertRaises(px.NeedsLoosen) as cm:
            self.setzen(alt["routes"], rev=self.stand()["rev"])
        self.assertEqual(cm.exception.loosens, ["tests:sensitive"])
        self.assertEqual(px.load_routes(self.u.state), vorher)

    def test_jede_lockerung_wird_genannt(self):
        rollen = self.basis["roles"]
        teuer = {"openai": {"gpt-test": {"input_per_mtok": 1, "output_per_mtok": 1}}}
        faelle = {
            "neue cloud-rolle": ({"roles": {**rollen, "tests": {"primary": L, "allow_cloud": True}}}, ["tests:allow_cloud"]),
            "vertraulich weg": ({"roles": {k: v for k, v in rollen.items() if k != "docs"}}, ["docs:sensitive"]),
            "anderes ziel in cloud-rolle": ({"roles": {**rollen, "coding": {"allow_cloud": True, "primary": {
                "target": "mistral", "model": "m"}}}}, ["coding:primary"]),
            "ziel entfernt, routing.json gilt": ({"roles": {**rollen, "coding": {"allow_cloud": True}}}, ["coding:primary"]),
            "neues fallback": ({"roles": {**rollen, "coding": {"allow_cloud": True, "primary": CLOUD, "fallback": [CLOUD]}}},
                               ["coding:fallback"]),
            "preis": ({"prices": teuer}, ["prices"]), "waehrung": ({"currency": "USD"}, ["prices"]),
            "grenze hoch": ({"limits": {"parallel_cloud": 3}}, ["limits:parallel_cloud"]),
            "grenze weg": ({"limits": {}}, ["limits:parallel_cloud"]),
            "mehrere": ({"limits": {"parallel_cloud": 2, "parallel_client": 99}, "currency": "USD"},
                        ["limits:parallel_client", "prices"])}
        for name, (aend, soll) in faelle.items():
            with self.subTest(fall=name):
                px.save_routes(self.u.state, self.basis)
                neu, rev = {**self.basis, **aend}, self.stand()["rev"]
                vorher = px.load_routes(self.u.state)
                for best in (None, [], True, [*soll, "x"], soll[:-1]):
                    with self.assertRaises(px.NeedsLoosen) as cm:
                        self.setzen(neu, rev=rev, confirm_loosen=best)
                    self.assertEqual(cm.exception.loosens, soll)
                self.assertEqual(px.load_routes(self.u.state), vorher)
                self.assertTrue(self.setzen(neu, rev=rev, confirm_loosen=soll)["saved"])
                with self.assertRaises(px.Conflict):
                    self.setzen(neu, rev=rev, confirm_loosen=soll)

    def test_einschraenken_ohne_liste_aber_mit_stand(self):
        neu = {**self.basis, "limits": {"parallel_cloud": 1}, "roles": {
            "coding": {"primary": CLOUD}, "docs": {"sensitive": True}, "tests": {"primary": L, "sensitive": True}}}
        with self.assertRaises(px.Conflict):
            self.setzen(neu)
        self.assertTrue(self.setzen(neu, rev=self.stand()["rev"])["saved"])

    def test_kaputte_routes_json_wird_nie_ueberschrieben(self):
        f = os.path.join(self.u.state, "routes.json")
        with open(f, "w") as fh:
            fh.write("{kaputt")
        with self.assertRaises(px.ProxyError):
            self.setzen(self.basis, rev="")
        with open(f) as fh:
            self.assertEqual(fh.read(), "{kaputt")
        r = px.panel_api("targets_reset", {"confirm": True}, state_dir=self.u.state)
        self.assertTrue(r["moved"][0].startswith("routes.json.defekt-"))
        self.assertEqual(px.load_routes(self.u.state), px.empty_routes())      # keine Rolle hat Cloud
        self.assertIn("local", px.load_targets(self.u.state))                  # heile Bestätigungen bleiben


class Z8Sperrdatei(unittest.TestCase):
    def kaputt(self, f, art):
        if art == "rechte":
            os.chmod(f, 0o644)
            return
        os.unlink(f)
        if art == "symlink":
            ziel = f + ".ziel"
            with open(ziel, "w"):
                pass
            os.chmod(ziel, 0o600)
            os.symlink(ziel, f)
        elif art == "fifo":
            os.mkfifo(f, 0o600)
        else:
            os.mkdir(f, 0o700)

    def test_proxy_sendet_bei_unsicherer_sperrdatei_nichts(self):
        for art in ("rechte", "symlink", "fifo", "ordner"):
            with self.subTest(art=art):
                u = Umgebung()
                cid, token = u.client()
                f = os.path.join(u.state, ".lock")
                m = Weiche()
                app = u.app(httpx.MockTransport(m))
                self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 200)
                m.reqs.clear()
                self.kaputt(f, art)
                with self.assertRaises(px.ProxyError):          # schon die Sperrdatei allein stoppt, ohne Sendesperre
                    px.check_lock(u.state)
                self.assertTrue(px.gate_status(u.state)["open"])
                self.assertEqual(ruf(app, "GET", "/v1/models", token).status_code, 503)
                with self.assertRaisesRegex(px.RevokeFailed, "ProxyError lock"):
                    px.revoke_client(u.state, cid)
                for methode, pfad, js in (("POST", "/v1/chat/completions", chat()), ("GET", "/v1/models", None)):
                    self.assertEqual(ruf(app, methode, pfad, token, js).status_code, 503)
                self.assertEqual((m.reqs, app.state.inflight.total), ([], 0))
                self.assertTrue(px.panel_api("overview", state_dir=u.state)["lock"]["problem"])

    def test_sperrdatei_wird_waehrend_der_anfrage_unsicher(self):
        u = Umgebung()
        _, token = u.client()
        m = Weiche()
        app = u.app(httpx.MockTransport(m))
        echt = u.res.config

        def config():
            os.chmod(os.path.join(u.state, ".lock"), 0o666)
            return echt()
        u.res.config = config
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 503)
        self.assertEqual(m.reqs, [])

    def test_reparatur_aendert_nur_die_rechte_derselben_datei(self):
        u = Umgebung()
        cid, token = u.client()
        f = os.path.join(u.state, ".lock")

        def reparieren(**body):
            return px.panel_api("lock_repair", body, state_dir=u.state)
        with self.assertRaises(px.PanelError):                  # nichts kaputt
            reparieren(confirm=True)
        vorher, dateien = os.stat(f).st_ino, sorted(os.listdir(u.state))
        with px.state_lock(u.state):                            # jemand hält die Sperre schon
            os.chmod(f, 0o644)
            with self.assertRaises(px.PanelError):
                reparieren()
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o644)
            self.assertTrue(reparieren(confirm=True)["repaired"])
            with mock.patch.object(px, "LOCK_TIMEOUT", 0.1), self.assertRaises(px.Conflict), px.state_lock(u.state):
                pass                                            # dieselbe Datei: Die Sperre gilt weiter
        self.assertEqual((os.stat(f).st_ino, stat.S_IMODE(os.stat(f).st_mode)), (vorher, 0o600))
        self.assertEqual(sorted(os.listdir(u.state)), dateien)
        self.assertEqual(frage(u, token, Weiche()).status_code, 200)
        self.assertTrue(px.revoke_client(u.state, cid))

    def test_andere_schaeden_nur_mit_hinweis_fuer_root(self):
        for art in ("symlink", "fifo", "ordner"):
            with self.subTest(art=art):
                u = Umgebung()
                f = os.path.join(u.state, ".lock")
                self.kaputt(f, art)
                vorher = os.lstat(f)
                d = px.panel_api("overview", state_dir=u.state)["lock"]
                self.assertEqual((bool(d["problem"]), d["fixable"]), (True, False))
                with self.assertRaises(px.PanelError) as cm:
                    px.panel_api("lock_repair", {"confirm": True}, state_dir=u.state)
                self.assertIn("root", str(cm.exception))
                nachher = os.lstat(f)
                self.assertEqual((vorher.st_ino, vorher.st_mode), (nachher.st_ino, nachher.st_mode))

    def test_geheimer_wert_ohne_harte_links(self):
        import errno
        for code in (errno.EPERM, errno.EOPNOTSUPP):
            with self.subTest(code=code):
                u = Umgebung(bestaetigt=False)
                with mock.patch.object(px.os, "link", mock.Mock(side_effect=OSError(code, "keine harten Links"))):
                    a = px.fingerprint_secret(u.state, create=True)
                    self.assertEqual(px.fingerprint_secret(u.state, create=True), a)
                self.assertEqual(sorted(os.listdir(u.state)), [".lock", "fingerprint.key", "send.gate"])
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(u.state, "fingerprint.key")).st_mode), 0o600)


class B3Sendesperre(unittest.TestCase):
    """Gescheiterter Widerruf: Danach darf nichts mehr gesendet werden. Platte voll und hängende Zugriffe sind ersetzt."""

    def setUp(self):
        self.u = Umgebung()
        self.cid, self.token = self.u.client()
        self.gate = os.path.join(self.u.state, "send.gate")
        for name, wert in (("LOCK_TIMEOUT", 0.2), ("REVOKE_TIMEOUT", 1.0), ("GATE_TIMEOUT", 0.5)):
            if hasattr(px, name):
                p = mock.patch.object(px, name, wert)
                p.start()
                self.addCleanup(p.stop)

    def sendet(self, token=None, u=None):
        """Immer eine neue App, also wie nach einem Neustart des Proxys."""
        u, m = u or self.u, Weiche()
        r = ruf(u.app(httpx.MockTransport(m)), "POST", "/v1/chat/completions", token or self.token, chat())
        self.assertEqual(bool(m.reqs), r.status_code == 200)
        return r.status_code

    def widerruf(self, cid=None):
        try:
            return px.panel_api("revoke", {"confirm": True}, cid or self.cid, self.u.state)
        except Exception as exc:   # noqa: BLE001  welcher Fehler, hängt vom Stand ab
            return exc

    def voll(self):
        import errno
        return mock.patch.object(px.fs, "write_at", side_effect=OSError(errno.ENOSPC, "voll"))

    def scheitern(self, art):
        if art == "voll":
            with self.voll():
                return self.widerruf()
        if art == "belegt":
            with px.state_lock(self.u.state):
                return self.widerruf()
        if art == "flock":
            import errno
            with mock.patch.object(px.fcntl, "flock", side_effect=OSError(errno.ENOLCK, "flock")):
                return self.widerruf()
        if art == "sperrdatei":
            os.chmod(os.path.join(self.u.state, ".lock"), 0o644)
            return self.widerruf()
        frei_ = threading.Event()
        self.addCleanup(frei_.set)
        with mock.patch.object(px.fs, "write_at", side_effect=lambda *a, **k: frei_.wait(20) and 1 / 0):
            return self.widerruf()

    def test_gescheiterter_widerruf_stoppt_alles(self):
        for art in ("voll", "belegt", "flock", "sperrdatei"):
            with self.subTest(art):
                self.setUp()
                self.assertEqual(self.sendet(), 200)
                exc = self.scheitern(art)
                self.assertIn(self.cid, px.load_clients(self.u.state))
                self.assertIsInstance(exc, Exception)
                if art == "sperrdatei":                        # lock_repair gibt den Zugang nicht wieder frei
                    px.panel_api("lock_repair", {"confirm": True}, state_dir=self.u.state)
                self.assertEqual(self.sendet(), 503)
                self.assertEqual(ruf(self.u.app(), "GET", "/v1/models", self.token).status_code, 503)
                self.assertTrue(exc.closed)
                self.assertEqual(stat.S_IMODE(os.stat(self.gate).st_mode), 0o400)

    def test_haengender_zugriff_hat_eine_frist(self):
        t0 = time.monotonic()
        exc = self.scheitern("haengt")
        self.assertLess(time.monotonic() - t0, 5)
        self.assertIn("TimeoutError", str(exc))
        self.assertEqual(self.sendet(), 503)

    def test_waehrend_der_anfrage_gesperrt(self):
        echt = self.u.res.config

        def config():
            self.assertTrue(px.close_gate(self.u.state))
            return echt()
        self.u.res.config = config
        self.assertEqual(self.sendet(), 503)

    def test_direkt_vor_dem_senden_gesperrt(self):
        echt, n = px.still_allowed, []

        def erlaubt(*a):
            n.append(1)
            px.close_gate(self.u.state)
            return echt(*a)
        with ersetzt(still_allowed=erlaubt):
            self.assertEqual(self.sendet(), 503)
        self.assertTrue(n)

    def test_nichts_oeffnet_nebenbei(self):
        self.scheitern("voll")
        zweiter = "c_" + "0" * 12
        with self.assertRaisesRegex(px.PanelError, "Sendesperre"):
            self.u.client()
        self.assertTrue(px.init_gate(self.u.state), "vorhandene Datei bleibt")
        self.assertIn("unbekannt", str(self.widerruf(zweiter)))
        routing_setzen(self.u, {"roles": {}})
        px.save_targets(self.u.state, px.load_targets(self.u.state))
        self.assertEqual(self.sendet(), 503)
        self.assertEqual(self.widerruf(), {"revoked": self.cid})   # auch ein gelungener Widerruf öffnet nicht
        self.assertFalse(px.gate_status(self.u.state)["open"])
        with self.assertRaises(px.PanelError):
            px.panel_api("gate_open", {}, state_dir=self.u.state)
        self.assertFalse(px.panel_api("overview", state_dir=self.u.state)["gate"]["open"])

    def test_freigabe_nur_nach_widerruf_aller_zugaenge(self):
        _, zweites = self.u.client()
        with self.assertRaisesRegex(px.PanelError, "nicht gesetzt"):
            px.panel_api("gate_open", {"confirm": True}, state_dir=self.u.state)
        self.scheitern("belegt")
        with self.voll(), self.assertRaises(px.NotSaved):      # Widerruf scheitert wieder: bleibt gesperrt
            px.panel_api("gate_open", {"confirm": True}, state_dir=self.u.state)
        with px.state_lock(self.u.state), self.assertRaises(px.NotSaved):
            px.panel_api("gate_open", {"confirm": True}, state_dir=self.u.state)
        self.assertEqual((self.sendet(), self.sendet(zweites)), (503, 503))
        r = px.panel_api("gate_open", {"confirm": True}, state_dir=self.u.state)
        self.assertEqual((len(r["revoked"]), px.load_clients(self.u.state)), (2, {}))
        self.assertEqual((self.sendet(), self.sendet(zweites)), (401, 401))
        self.assertEqual(self.sendet(self.u.client()[1]), 200)

    def test_fehler_beim_oeffnen_bleibt_gesperrt(self):
        self.scheitern("voll")
        echt, fehler = px._sync, OSError(5, "EIO")

        def sync(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode) and stat.S_IMODE(os.fstat(fd).st_mode) == 0o600:
                raise fehler
            return echt(fd)
        with ersetzt(_sync=sync), self.assertRaises(px.NotSaved):
            px.panel_api("gate_open", {"confirm": True}, state_dir=self.u.state)
        self.assertFalse(px.gate_status(self.u.state)["open"])

    def test_falsche_dateien_sperren(self):
        ziel = str(self.u.d / "ziel")
        for art in ("fehlt", "0400", "0640", "0000", "04600", "symlink", "hardlink", "fifo", "ordner"):
            with self.subTest(art):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.gate)
                with open(ziel, "w"):
                    pass
                os.chmod(ziel, 0o600)
                if art.isdigit():
                    with open(self.gate, "w"):
                        pass
                    os.chmod(self.gate, int(art, 8))
                elif art == "symlink":
                    os.symlink(ziel, self.gate)
                elif art == "hardlink":
                    os.link(ziel, self.gate)
                elif art == "fifo":
                    os.mkfifo(self.gate, 0o600)
                elif art == "ordner":
                    os.mkdir(self.gate, 0o600)
                self.assertEqual(self.sendet(), 503)
                self.assertTrue(px.close_gate(self.u.state))
                self.assertTrue(os.path.lexists(self.gate), "auch eine fehlende Datei ist danach dauerhaft gesperrt")
                self.assertEqual(self.sendet(), 503)
                if art == "symlink":
                    self.assertEqual(stat.S_IMODE(os.stat(ziel).st_mode), 0o600, "Ziel unverändert")
                    with self.assertRaisesRegex(px.PanelError, "root"):
                        px.open_gate(self.u.state)
                    _, self.token = self.neuer_zugang()
                os.unlink(ziel)
                if art == "ordner":
                    os.rmdir(self.gate)
        with open(self.gate, "w"):
            pass
        os.chmod(self.gate, 0o600)
        with mock.patch.object(px.os, "geteuid", lambda: os.getuid() + 1):
            self.assertFalse(px.gate_status(self.u.state)["open"], "fremder Besitzer")

    def neuer_zugang(self):
        """Zugang direkt ablegen, während die Sperre gesetzt ist (issue_client lehnt das ab)."""
        with mock.patch.object(px, "gate_status", lambda s: {"open": True}):
            return self.u.client()

    def test_auch_die_sperre_scheitert(self):
        for art, ersatz in (("fchmod", OSError(30, "EROFS")), ("fsync", OSError(28, "ENOSPC"))):
            with self.subTest(art):
                self.setUp()
                with self.voll(), mock.patch.object(px.os, art, side_effect=ersatz):
                    exc = self.widerruf()
                self.assertFalse(exc.closed)
                self.assertIn(px.STOP_COMMAND, exc.de)
                self.assertIn(px.STOP_COMMAND, exc.en)
                self.assertIn("NICHT WIDERRUFEN", exc.de)
                self.assertIn("NOT REVOKED", exc.en)
                self.assertNotRegex(exc.de + exc.en, "[–—]")
        dienst = DOCKER / "rootfs/etc/s6-overlay/s6-rc.d/nuorb-llmproxy/type"
        self.assertEqual(dienst.read_text().strip(), "longrun", "Name des Dienstes im Stoppbefehl")
        self.assertTrue(px.STOP_COMMAND.endswith("/run/service/nuorb-llmproxy"))

    def test_andere_einschraenkungen_sagen_was_gilt(self):
        px.save_routes(self.u.state, {"roles": {"coding": {"allow_cloud": True}}})
        rev = px.panel_api("routing", state_dir=self.u.state)["rev"]
        faelle = (("role_flags", {"changes": {"coding": {"allow_cloud": False}}}, None),
                  ("routing_set", {"routes": {"roles": {}}, "rev": rev}, None),
                  ("target_remove", {"confirm": True}, "local"))
        for op, body, ref in faelle:
            for art in ("voll", "belegt"):
                with self.subTest(op=op, art=art):
                    sperre = self.voll() if art == "voll" else px.state_lock(self.u.state)
                    with sperre, self.assertRaises(px.NotSaved) as cm:
                        px.panel_api(op, body, ref, self.u.state)
                    self.assertIn("bisherige Erlaubnis", cm.exception.de)
                    self.assertIn(px.STOP_COMMAND, cm.exception.en)
        self.assertTrue(px.load_routes(self.u.state)["roles"]["coding"]["allow_cloud"])
        self.assertIn("local", px.load_targets(self.u.state))
        self.assertTrue(px.gate_status(self.u.state)["open"])

    def test_kommandozeile(self):
        env = {**os.environ, "NUORB_ADMIN_DIR": str(SRC / "admin"), "NUORB_LLMPROXY_DIR": self.u.state,
               "PYTHONDONTWRITEBYTECODE": "1"}
        with px.state_lock(self.u.state):
            r = subprocess.run([sys.executable, str(APP / "nuorb_llmproxy.py"), "revoke", self.cid], env=env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Sendesperre ist gesetzt", r.stderr)
        self.assertEqual(self.sendet(), 503)


class B3Start(unittest.TestCase):
    """Schritt 1a aus nuorb-init, wie er im Image steht. Nur setpriv ist ersetzt (kein Benutzerwechsel im Test)."""

    def setUp(self):
        _n[0] += 1
        self.root = T / f"start{_n[0]}"
        self.state = self.root / "nuorb/llmproxy"
        self.state.mkdir(parents=True, mode=0o700)
        self.state.chmod(0o700)
        self.gate, self.marke = self.state / "send.gate", self.root / ".send-gate"
        text = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-init").read_text(encoding="utf-8")
        schritt = text[text.index("GATE_MARK=$NUORB_STATE_ROOT"):text.index("# 1b. Coding-Profil")]
        self.assertIn("nuorb_llmproxy.py gate-init", schritt)
        self.assertLess(text.index("gate-init; then"), text.index("nuorb_llmproxy.py issue coding"))
        self.assertLess(text.index("nuorb_fsops.py init"), text.index("gate-init; then"))
        self.skript = "set -e\numask 022\nsetpriv() { shift 4; \"$@\"; }\n" + \
            schritt.replace("/opt/nuorb/app/nuorb_llmproxy.py", str(APP / "nuorb_llmproxy.py"))

    def start(self):
        env = {"PATH": os.environ["PATH"], "PY": sys.executable, "NU": "nuorb", "NUORB_STATE_ROOT": str(self.root),
               "NUORB_ADMIN_DIR": str(SRC / "admin"), "PYTHONDONTWRITEBYTECODE": "1"}
        r = subprocess.run(["sh", "-c", self.skript], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def offen(self):
        return px.gate_status(str(self.state))["open"]

    def test_erststart_und_update_ohne_handarbeit(self):
        self.start()
        self.assertTrue(self.offen() and self.marke.is_file())
        ino = self.gate.stat().st_ino
        self.start()
        self.assertEqual((self.offen(), self.gate.stat().st_ino), (True, ino))

    def test_update_mit_vorhandenen_zugaengen(self):
        (self.state / "clients.json").write_text('{"schema": 1, "clients": {}}')
        (self.state / "clients.json").chmod(0o600)
        (self.state / ".lock").touch(0o600)
        self.start()
        self.assertTrue(self.offen())

    def test_gesperrt_bleibt_nach_neustart_gesperrt(self):
        self.start()
        self.assertTrue(px.close_gate(str(self.state)))
        self.start()
        self.assertFalse(self.offen())
        self.marke.unlink()                                        # selbst ohne Marke wird eine vorhandene nie geöffnet
        self.start()
        self.assertFalse(self.offen())

    def test_verloren_ist_nicht_noch_nie_angelegt(self):
        self.start()
        self.gate.unlink()
        self.start()
        self.assertFalse(self.gate.exists() or self.offen())
        with mock.patch.object(px, "GATE_MARK", str(self.marke)):  # auch von Hand nicht
            self.assertFalse(px.init_gate(str(self.state)))
        self.assertEqual(px.open_gate(str(self.state)), [])        # nur über die Freigabe
        self.assertTrue(self.offen())

    def test_anlegen_scheitert_spaeter_klappt_es(self):
        self.state.chmod(0o755)                                    # unsicherer Ordner: nichts anlegen
        self.assertIn("send gate not created", self.start())
        self.assertFalse(self.gate.exists() or self.marke.exists())
        self.state.chmod(0o700)
        self.start()
        self.assertTrue(self.offen() and self.marke.exists())

    def test_gescheiterter_widerruf_ohne_datei_bleibt_gesperrt(self):
        self.assertTrue(px.close_gate(str(self.state)))            # noch nie angelegt
        self.start()
        self.assertFalse(self.offen())


class Z11Antworten(unittest.TestCase):
    """Der Dateidienst läuft als hermes: Jedes Feld seiner Antwort wird geprüft, bevor es jemand benutzt."""

    def ruf(self, antwort: bytes, fn):
        import nuorb_hfs
        pfad = str(T / f"z{time.monotonic_ns()}")
        srv = socket.socket(socket.AF_UNIX)
        self.addCleanup(srv.close)
        srv.bind(pfad)
        srv.listen(1)

        def bedienen():
            with contextlib.suppress(OSError):
                c, _ = srv.accept()
                with c:
                    while not c.recv(65536).endswith(b"\n"):
                        pass
                    c.sendall(antwort + b"\n")
        threading.Thread(target=bedienen, daemon=True).start()
        with mock.patch.object(nuorb_hfs.HPath, "client", nuorb_hfs.Client(pfad)):
            return fn(nuorb_hfs.HPath("/opt/data/x"), nuorb_hfs.HPath.client)

    def test_fehlernummer_und_text(self):
        import errno
        for nummer in ("Infinity", "-Infinity", "NaN", "1e400", "2.5", "true", "-2", "0", "99999999", '"2"', "[2]", "{}",
                       "null"):
            with self.subTest(errno=nummer), self.assertRaises(OSError) as cm:
                self.ruf(f'{{"ok": false, "errno": {nummer}, "error": "x"}}'.encode(), lambda p, c: p.read_bytes())
            self.assertEqual(cm.exception.errno, errno.EIO)
        with self.assertRaises(FileNotFoundError):               # gültige Nummern bleiben, wie sie sind
            self.ruf(b'{"ok": false, "errno": 2, "error": "x"}', lambda p, c: p.read_bytes())
        for text in ("[1]", '"' + "x" * 5000 + '"', "5"):
            with self.subTest(text=text[:10]), self.assertRaises(OSError) as cm:
                self.ruf(f'{{"ok": false, "errno": 13, "error": {text}}}'.encode(), lambda p, c: p.read_bytes())
            self.assertIsInstance(cm.exception, PermissionError)
            self.assertLessEqual(len(cm.exception.strerror), 300)

    def test_felder_je_operation(self):
        stat_ok = {"exists": True, "type": "file", "link": False, "size": 5, "mtime": 1.5, "mode": 33152}
        faelle = [(dict(stat_ok, **{k: v}), lambda p, c: p.stat()) for k, v in (
            ("size", -1), ("size", True), ("size", "5"), ("size", 1.5), ("size", 10**30), ("mtime", "x"), ("mtime", True),
            ("mtime", 1e300), ("mode", -1), ("mode", 1 << 40), ("mode", None), ("type", 5), ("exists", 1), ("link", "ja"))]
        faelle += [({k: v for k, v in stat_ok.items() if k != weg}, lambda p, c: p.stat())
                   for weg in ("exists", "type", "size", "mtime", "mode")]
        faelle += [({"data": v}, lambda p, c: p.read_bytes()) for v in (None, 5, ["YQ=="], "kein base64!", "YQ=")]
        faelle += [({}, lambda p, c: p.read_bytes())]
        faelle += [({"entries": v}, lambda p, c: list(p.iterdir())) for v in (
            None, {}, "ab", [5], [{}], [{"name": 5}], [{"name": ""}], [{"name": "."}], [{"name": ".."}], [{"name": "a/b"}],
            [{"name": "/etc/passwd"}], [{"name": "a\0b"}], [{"name": "a"}] * 10001)]
        faelle += [({"paths": v}, lambda p, c: p.glob("*")) for v in (
            None, "ab", [5], ["relativ"], ["/etc/passwd"], ["/opt/data/xy"], ["/opt/data/x/../y"], ["/opt/data/x/a\0"],
            ["/opt/data/x/a"] * 10001)]
        faelle += [({"lines": v}, lambda p, c: c.call("tail", path="/opt/data/x", lines=5)) for v in (
            None, "ab", [5], [None], ["x"] * 20001)]
        faelle += [(v, lambda p, c, op=op: c.call(op)) for op in ("hermes", "smarthome_probe") for v in (
            {"output": ""}, {"code": "0", "output": ""}, {"code": False, "output": ""}, {"code": 0.0, "output": ""},
            {"code": 10**9, "output": ""}, {"code": None, "output": ""}, {"code": 0, "output": ["x"]}, {"code": 0})]
        faelle += [(v, lambda p, c: c.call("gateway", action="status")) for v in (
            {"slot": 5, "status": ""}, {"slot": "../x", "status": ""}, {"slot": None, "status": 5}, {"slot": None})]
        faelle += [(v, lambda p, c: c.call("narrow_reset")) for v in (
            {}, {"notes": "x"}, {"notes": [5]}, {"notes": [], "kill": "ja"})]
        for antwort, fn in faelle:
            with self.subTest(antwort=str(antwort)[:70]), self.assertRaises(OSError):
                self.ruf(json.dumps({"ok": True, **antwort}).encode(), fn)
        for falsch in (b'{"ok": 1, "data": "YQ=="}', b'{"ok": "ja", "data": "YQ=="}', b'{"data": "YQ=="}', b"[]", b"",
                       b'{"ok": true, "size": ' + b"9" * 5000 + b"}"):
            with self.subTest(falsch=falsch[:30]), self.assertRaises(OSError):
                self.ruf(falsch, lambda p, c: p.read_bytes())

    def test_gueltige_antworten_bleiben(self):
        gut = [({"exists": False}, lambda p, c: p.exists(), False),
               ({"exists": True, "type": "file", "link": False, "size": 5, "mtime": 1.5, "mode": 33152},
                lambda p, c: p.stat().st_size, 5),
               ({"data": "YQ=="}, lambda p, c: p.read_bytes(), b"a"), ({"data": ""}, lambda p, c: p.read_bytes(), b""),
               ({"entries": [{"name": "ä b", "dir": True}]}, lambda p, c: [str(x) for x in p.iterdir()], ["/opt/data/x/ä b"]),
               ({"paths": ["/opt/data/x/a/b"]}, lambda p, c: [str(x) for x in p.glob("*")], ["/opt/data/x/a/b"]),
               ({"lines": ["a"]}, lambda p, c: c.call("tail")["lines"], ["a"]),
               ({"code": -9, "output": "x"}, lambda p, c: c.call("hermes")["code"], -9),
               ({"slot": "gateway-default", "status": "true 5"}, lambda p, c: c.call("gateway", action="status")["slot"],
                "gateway-default"),
               ({"output": ""}, lambda p, c: c.call("gateway", action="restart")["output"], ""),
               ({"notes": ["a"], "kill": True}, lambda p, c: c.call("narrow_reset")["kill"], True),
               ({}, lambda p, c: p.unlink(), None)]
        for antwort, fn, soll in gut:
            with self.subTest(antwort=str(antwort)[:60]):
                self.assertEqual(self.ruf(json.dumps({"ok": True, **antwort}).encode(), fn), soll)

    def test_proxy_antwortet_mit_503(self):
        import nuorb_hfs

        class Dienst(Dateidienst):
            def bedienen(self, c):
                with c, contextlib.suppress(OSError):
                    while not c.recv(65536).endswith(b"\n"):
                        pass
                    c.sendall(b'{"ok": false, "errno": Infinity}\n')
        u = Umgebung()
        _, token = u.client()
        d = Dienst({})
        self.addCleanup(d.close)
        res = px.HfsResolver(u.res.config_yaml, u.res.env_file, u.res.routing_json, nuorb_hfs.Client(d.pfad))
        m = Weiche()
        app = px.make_app(res, u.state, transport=httpx.MockTransport(m))
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token, chat()).status_code, 503)
        self.assertEqual((m.reqs, app.state.inflight.total), ([], 0))


if __name__ == "__main__":
    unittest.main()
