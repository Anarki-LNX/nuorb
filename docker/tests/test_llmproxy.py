"""LLM-Proxy (app/nuorb_llmproxy.py): Aliase nuorb/<rolle> nach den Routing-Regeln, Schlüssel nur im Proxy,
Cloud nur mit Freigabe, Tagesbudgets, Verbrauchsprotokoll. Ohne Docker und ohne Cloud: der Proxy läuft als ASGI-App
im Test, Gegenstelle ist der OpenAI-kompatible Mock tools/mock-llm.py (echter HTTP-Server auf 127.0.0.1) bzw.
httpx.MockTransport. Schlüssel sind Platzhalter."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import subprocess
import sys
import time
import unittest

import httpx

from _lade import APP, DOCKER, SRC, lade, temp_ordner

T = temp_ordner("llmproxy")
px = lade("nuorb_llmproxy_test", APP / "nuorb_llmproxy.py", {"NUORB_ADMIN_DIR": str(SRC / "admin")})
OPENAI_KEY = "sk-proj-" + "P" * 40
MOCK_KEY = "mock-schluessel-123456"
_n = [0]


def frei() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Umgebung:
    def __init__(self, mock_port: int = 9, roles=None, fallback=None):
        _n[0] += 1
        self.d = T / f"u{_n[0]}"
        (self.d / "data").mkdir(parents=True)
        self.state = str(self.d / "state")
        (self.d / "data/config.yaml").write_text(
            "model:\n  provider: custom:pc-ollama\nproviders:\n"
            f"  pc-ollama:\n    name: Mock\n    api: http://127.0.0.1:{mock_port}/v1\n    api_key: {MOCK_KEY}\n"
            "  fremd:\n    name: Fremd\n    api: https://llm.example.org/v1\n    key_env: NUORB_EP_FREMD_API_KEY\n")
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
        self.assertEqual(d["data"][0]["nuorb"], {"target": "Lokales Gehirn", "cloud": False})


class Anfragen(unittest.TestCase):
    def test_kopfzeilen_und_felder(self):
        u = Umgebung()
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
        cid2, token2 = u.client(tokens_day=10)
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token2, chat()).status_code, 200)   # 11 Token
        self.assertEqual(ruf(app, "POST", "/v1/chat/completions", token2, chat()).status_code, 429)
        neu = px.Usage(u.state)                                # nach Neustart aus dem Protokoll
        self.assertEqual(neu.of(cid2), {"tokens": 11, "requests": 1})

    def test_protokoll_ohne_inhalte(self):
        u = Umgebung()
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


if __name__ == "__main__":
    unittest.main()
