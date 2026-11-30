"""Review Welle 3 W4: interne Schlüssel gehen weder an einen Proxy-Server aus der Umgebung (HTTP_PROXY und Verwandte)
noch an das Ziel einer Weiterleitung. Echte Server, nur auf 127.0.0.1. Der Transport der Aufgabenverwaltung steht in
test_tasks.py. LLM-Proxy und Panel (nuorb_llmproxy.py, admin_main.py, nuorb-admin/) haben eigene Tests."""
from __future__ import annotations

import ast
import asyncio
import http.server
import os
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from _lade import APP, lade, temp_ordner

T = temp_ordner("interne-schluessel")
PROXY_VARS = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")


class Basis(unittest.TestCase):
    def server(self, umleiten: str | None = None):
        seen: list = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append(self.headers.get("X-NuOrb-Internal") or self.headers.get("Authorization"))
                self.send_response(302 if umleiten else 200)
                if umleiten:
                    self.send_header("Location", umleiten)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
            do_POST = do_GET

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}", seen

    def pruefe(self, aufruf, schluessel: str) -> None:
        """aufruf(url) sendet den Schlüssel direkt, trotz Proxy-Umgebung, und folgt keiner Weiterleitung."""
        ziel, z = self.server()
        proxy, p = self.server()
        env = dict.fromkeys(PROXY_VARS, proxy) | {"no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(urllib.request, "_opener", None):
            aufruf(ziel)
        self.assertEqual(p, [], "Schlüssel ging an den Proxy-Server")
        self.assertEqual(set(z), {schluessel})
        z.clear()
        um, u = self.server(ziel + "/x")
        with mock.patch.object(urllib.request, "_opener", None):
            aufruf(um)
        self.assertEqual(set(u), {schluessel})
        self.assertEqual(z, [], "Schlüssel ging an das Ziel der Weiterleitung")


class InterneSchluessel(Basis):
    def test_mcp_server(self):
        mcp = lade("nuorb_mcp_w4", APP / "nuorb_mcp.py", {})
        (T / "mcp.token").write_text("geheim-mcp\n")
        mcp.TOKEN_FILE = str(T / "mcp.token")

        def aufruf(url):
            mcp.ADMIN_URL = url
            mcp.admin({"onboarded": True})
        self.pruefe(aufruf, "geheim-mcp")

    def test_weiterleitung_der_oberflaeche_an_das_panel(self):
        ut = lade("ui_tasks_w4", APP / "ui_tasks.py", {})
        (T / "internal.token").write_text("geheim-intern\n")
        self.pruefe(lambda url: asyncio.run(ut.Forwarder(url, T / "internal.token", allow_plain=True)
                                            .call("GET", "/internal/tasks", "d_0123456789ab")), "geheim-intern")

    def test_erkennung_des_lokalen_gehirns(self):
        jc = lade("nuorb_common_w4", APP / "nuorb_common.py", {})
        self.pruefe(lambda url: jc.llm_detect(url, "geheim-llm"), "Bearer geheim-llm")

    def test_httpx_clients_der_oberflaeche_ohne_umgebung(self):
        # Alle Aufrufe gehen an Hermes, Panel, STT und das lokale Gehirn, mit API_SERVER_KEY oder internem Token
        for pfad in (APP / "ui_main.py", APP / "ui_tasks.py", APP.parent / "src/ui/server.py"):
            clients = [n for n in ast.walk(ast.parse(Path(pfad).read_text(encoding="utf-8")))
                       if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                       and n.func.attr in ("AsyncClient", "Client")]
            self.assertTrue(clients, pfad)
            for c in clients:
                kw = {k.arg: getattr(k.value, "value", None) for k in c.keywords}
                self.assertIs(kw.get("trust_env"), False, f"{pfad}:{c.lineno}")
                self.assertFalse(kw.get("follow_redirects"), f"{pfad}:{c.lineno}")


if __name__ == "__main__":
    unittest.main()
