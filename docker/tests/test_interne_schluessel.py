"""Review Welle 3 W4: interne Schlüssel gehen weder an einen Proxy-Server aus der Umgebung (HTTP_PROXY und Verwandte)
noch an das Ziel einer Weiterleitung. Echte Server, nur auf 127.0.0.1. Der Transport der Aufgabenverwaltung steht in
test_tasks.py. LLM-Proxy und Panel (nuorb_llmproxy.py, admin_main.py, nuorb-admin/) haben eigene Tests."""
from __future__ import annotations

import ast
import asyncio
import contextlib
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from _lade import APP, DOCKER, SRC, lade, temp_ordner
from _netz import nur_loopback

QUELLE = DOCKER.parent   # private Quellen (nuorb-ui, nuorb-admin, scripts), im öffentlichen Repo nicht vorhanden

T = temp_ordner("interne-schluessel")
PROXY_VARS = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")


class Basis(unittest.TestCase):
    def setUp(self):
        sperre = nur_loopback()
        sperre.__enter__()
        self.addCleanup(sperre.__exit__, None, None, None)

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

    def fehlt(self, pfad: Path) -> bool:
        """True nur für private Quellen, die es im öffentlichen Repo nicht gibt. Fehlt eine Datei aus SRC oder APP, ist
        das ein Fehler: Sonst prüft der Test still nichts (Review 3c)."""
        if pfad.exists():
            return False
        self.assertFalse(pfad.is_relative_to(SRC) or pfad.is_relative_to(APP), f"fehlt: {pfad}")
        return True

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

    def test_smart_home(self):
        """Review 3b X1: Zugangsschlüssel des Smart-Home-Systems."""
        for pfad in (SRC / "smarthome/smarthome_mcp.py", QUELLE / "scripts/backend-smarthome-mcp.py"):
            if self.fehlt(pfad):
                continue
            with self.subTest(pfad=pfad.name):
                sh = lade("smarthome_mcp_x1", pfad, {})

                def aufruf(url, sh=sh):
                    with contextlib.suppress(urllib.error.HTTPError):   # Weiterleitung ist ein Fehler
                        sh.http("GET", url, kopf={"Authorization": "Bearer geheim-smart"})
                self.pruefe(aufruf, "Bearer geheim-smart")

    def test_stt_router_sendet_audio_nie_an_einen_proxy(self):
        for pfad in (SRC / "stt/stt_router.py", QUELLE / "scripts/sprache-stt-router.py"):
            if self.fehlt(pfad):
                continue
            with self.subTest(pfad=pfad.name):
                with mock.patch.dict(sys.modules, {"numpy": mock.MagicMock(), "sherpa_onnx": mock.MagicMock()}):
                    stt = lade("stt_router_x1", pfad, {})
                ziel, z = self.server()
                proxy, p = self.server()
                env = dict.fromkeys(PROXY_VARS, proxy) | {"no_proxy": "", "NO_PROXY": ""}
                stt.PC_STT_URL = ziel
                with mock.patch.dict(os.environ, env), mock.patch.object(urllib.request, "_opener", None):
                    stt.pc_erkennen(b"audio", "audio/wav")
                self.assertEqual((len(z), len(p)), (1, 0))

    def test_urllib_aufrufe_ohne_umgebung(self):
        for pfad in (SRC / "smarthome/smarthome_mcp.py", SRC / "stt/stt_router.py", APP / "nuorb_weather.py",
                     APP / "nuorb_mcp.py", APP / "nuorb_common.py", QUELLE / "scripts/backend-smarthome-mcp.py", QUELLE / "scripts/sprache-stt-router.py"):
            if self.fehlt(pfad):
                continue
            calls = [n for n in ast.walk(ast.parse(pfad.read_text(encoding="utf-8")))
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
            self.assertEqual([n.lineno for n in calls if n.func.attr in ("urlopen", "urlretrieve")], [], pfad)
            opener = [n for n in calls if n.func.attr == "build_opener"]
            if pfad.name == "nuorb_weather.py":
                # Abrufe ohne Schlüssel dürfen die Umgebung nutzen (Produktentscheidung), aber nur über _OPENER
                ohne = [o for o in opener if ast.unparse(o) == "urllib.request.build_opener(_NoRedirect)"]
                self.assertEqual(len(ohne), 1)
                opener.remove(ohne[0])
            self.assertTrue(opener, pfad)
            for o in opener:
                self.assertIn("urllib.request.ProxyHandler({})", [ast.unparse(a) for a in o.args], f"{pfad}:{o.lineno}")

    def test_httpx_clients_ohne_umgebung(self):
        # Oberfläche, Panel und Proxy: Hermes, Panel, STT, lokales Gehirn und Anbieter, oft mit Schlüssel (X1)
        for pfad in (APP / "ui_main.py", APP / "ui_tasks.py", SRC / "ui/server.py", APP / "admin_main.py",
                     APP / "nuorb_llmproxy.py", SRC / "admin/server.py", SRC / "admin/providers.py",
                     QUELLE / "nuorb-ui/server.py", QUELLE / "nuorb-admin/server.py", QUELLE / "nuorb-admin/providers.py"):
            if self.fehlt(pfad):
                continue
            # auch httpx.get(…) und Verwandte, die keinen eigenen Client anlegen
            self.assertEqual([n.lineno for n in ast.walk(ast.parse(Path(pfad).read_text(encoding="utf-8")))
                              if isinstance(n, ast.Call) and ast.unparse(n.func) in
                              {f"httpx.{m}" for m in ("get", "post", "put", "patch", "delete", "request", "stream")}],
                             [], pfad)
            clients = [n for n in ast.walk(ast.parse(Path(pfad).read_text(encoding="utf-8")))
                       if isinstance(n, ast.Call) and ast.unparse(n.func) in ("httpx.AsyncClient", "httpx.Client")]
            self.assertTrue(clients, pfad)
            for c in clients:
                kw = {k.arg: getattr(k.value, "value", None) for k in c.keywords}
                self.assertIs(kw.get("trust_env"), False, f"{pfad}:{c.lineno}")
                self.assertFalse(kw.get("follow_redirects"), f"{pfad}:{c.lineno}")


class Wetter(Basis):
    """Review 3c Y8 (exp10_f.py): Wetter-Schlüssel nie über die Umgebung, auch nicht mit fremder CA."""

    def test_abruf_mit_schluessel(self):
        w = lade("nuorb_weather_y8", APP / "nuorb_weather.py", {"HERMES_HOME": str(T / "wetter")})
        crt, key = str(T / "w.crt"), str(T / "w.key")
        if not shutil.which("openssl"):
            self.skipTest("openssl fehlt")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                        "-keyout", key, "-out", crt, "-days", "2", "-subj", "/CN=127.0.0.1",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
        pfade: list = []
        umleiten = [False]

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                pfade.append(self.path)
                self.send_response(302 if umleiten[0] else 200)
                if umleiten[0]:
                    self.send_header("Location", "/ziel")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):   # abgelehntes Zertifikat ist hier erwartet
                pass
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        srv = Server(("127.0.0.1", 0), H)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        proxy, p = self.server()
        base = f"https://127.0.0.1:{srv.server_address[1]}/v1"
        env = dict.fromkeys(PROXY_VARS, proxy) | {"no_proxy": "", "NO_PROXY": "", "SSL_CERT_FILE": crt,
                                                  "SSLKEYLOGFILE": str(T / "keylog")}
        with mock.patch.dict(os.environ, env):
            leer = T / "leer.pem"                              # feste CA-Datei ohne passende CA: SSL_CERT_FILE zählt nicht
            leer.write_text("")
            for ca in (str(leer), str(T / "fehlt.pem")):
                with mock.patch.object(w, "CA_FILE", ca, create=True), self.assertRaises(w.WeatherError):
                    w._get(base, {"apikey": "TESTSCHLUESSEL"})
            self.assertEqual(pfade, [])
            with mock.patch.object(w, "CA_FILE", crt, create=True):
                self.assertEqual(w._get(base, {"apikey": "TESTSCHLUESSEL"}), {})
                self.assertEqual(pfade, ["/v1?apikey=TESTSCHLUESSEL"])
                umleiten[0] = True
                with self.assertRaises(w.WeatherError):
                    w._get(base, {"apikey": "TESTSCHLUESSEL"})
        self.assertNotIn("/ziel", pfade)
        self.assertEqual(p, [])
        self.assertFalse((T / "keylog").exists())
        self.assertEqual(w.CA_FILE, "/etc/ssl/certs/ca-certificates.crt")


INSTALL = next((p for p in (DOCKER / "install.sh", DOCKER.parent / "install.sh") if p.is_file()), None)


class InstallSkript(Basis):
    """Review 3c Y8: llm_probe in install.sh. Schlüssel nie an einen Proxy, nie nach ~/.curlrc, nie in die Argumente."""
    KEY = 'ge"heim\\\\x $(id) `id`'

    def skript(self, rest, env, *args):
        self.assertIsNotNone(INSTALL, "install.sh fehlt")
        t = INSTALL.read_text(encoding="utf-8")
        teil = t[t.index("json_ids()"):t.index("local_llms()")]
        return subprocess.run(["bash", "-c", "set -Eeuo pipefail\n" + teil + rest, "bash", *args],
                              env={**os.environ, **env}, capture_output=True, text=True, timeout=60)

    def test_ersatz_curl_sieht_keinen_schluessel_in_den_argumenten(self):
        d = T / "curl"
        d.mkdir()
        (d / "curl").write_text("#!/bin/bash\n{ printf 'ARG %s\\n' \"$@\"; case \" $* \" in *' -K - '*) "
                                "sed 's/^/STDIN /';; esac; } >> \"$LOG\"\n"
                                "case \"$*\" in *-w*) printf '{\"data\":[]}\\n200';; *) exit 22;; esac\n")
        (d / "curl").chmod(0o755)
        log = d / "log"
        r = self.skript('llm_probe "$1" "$2"', {"PATH": f"{d}:{os.environ['PATH']}", "LOG": str(log)},
                        "http://172.16.0.9:1", self.KEY)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "openai|OpenAI-kompatibel|200"), r.stderr)
        zeilen = log.read_text().splitlines()
        args = [z for z in zeilen if z.startswith("ARG ")]
        self.assertNotIn("heim", "\n".join(args))
        self.assertGreater(sum("heim" in z for z in zeilen if z.startswith("STDIN ")), 2)
        self.assertEqual(args[0], "ARG -q")
        self.assertEqual(args.count("ARG -q"), args.count("ARG --noproxy"))
        self.assertNotIn("Authorization: Bearer", INSTALL.read_text(encoding="utf-8").replace(
            'header = "Authorization: Bearer', ""))

    @unittest.skipUnless(shutil.which("curl"), "curl fehlt")
    def test_echtes_curl_ohne_umgebung(self):
        ziel, z = self.server()
        proxy, p = self.server()
        home = T / "home"
        home.mkdir()
        (home / ".curlrc").write_text(f'proxy = "{proxy}"\nlocation\n')
        env = {**dict.fromkeys(PROXY_VARS, proxy), "no_proxy": "", "NO_PROXY": "", "HOME": str(home),
               "CURL_HOME": str(home)}
        # der Testserver antwortet auf alles mit {} und 200: Das ist kein Sprachmodell-Server
        r = self.skript('llm_probe "$1" "$2"', env, ziel, self.KEY)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "||nojson"), r.stderr)
        self.assertEqual(p, [])
        self.assertIn(f"Bearer {self.KEY}", z)
        um, u = self.server(ziel + "/x")
        z.clear()
        r = self.skript('llm_probe "$1" "$2"', env, um, self.KEY)
        self.assertEqual((r.returncode, r.stdout.strip(), z, p), (0, "||302", [], []))

    def test_ergebnisse_und_abbruch_wie_bisher(self):
        # nicht erreichbar: kein Abbruch unter set -e und pipefail, mit und ohne Schlüssel
        for key in ("", self.KEY):
            r = self.skript('x=$(llm_probe "$1" "$2"); echo "weiter $x"', {}, "http://127.0.0.1:1", key)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "weiter ||000"), r.stderr)
        r = self.skript('x=$(llm_probe "$1" "$2"); echo "weiter $x"', {}, "http://127.0.0.1:1", "a\nX-Boese: 1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "weiter ||000"), r.stderr)
        modelle = json.dumps({"data": [{"id": "m1", "owned_by": "vllm"}]}).encode()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                ok = self.headers.get("Authorization") == "Bearer geheim" and self.path == "/v1/models"
                self.send_response(200 if ok else 401)
                self.end_headers()
                self.wfile.write(modelle.replace(b" ", b"") if ok else b"{}")

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        for key, soll in (("geheim", "openai|vLLM|200"), ("", "openai|OpenAI-kompatibel|401")):
            self.assertEqual(self.skript('llm_probe "$1" "$2"', {}, url, key).stdout.strip(), soll)


class SetEnv(unittest.TestCase):
    """Review 3d Z10: set_env in install.sh. Schlüssel nie in der Prozessliste, Wert wörtlich, atomar."""
    KEY = r'GEHEIM-12345\nNEUE=ja\t\x41\\ $(id) `id` "x" \'y\' &/|= ä%s%d'
    ENV = "# Kopf\nA=1\nNUORB_INIT_LLM_API_KEY=\n\nB=x=y z\n  C = 3\nNUORB_INIT_LLM_API_KEY_2=bleibt\n#NUORB_INIT_LLM_API_KEY=k\n"

    def setUp(self):
        self.d = T / self.id().rsplit(".", 1)[1]
        (self.d / "bin").mkdir(parents=True)
        self.env = self.d / ".env"
        self.env.write_text(self.ENV)
        self.env.chmod(0o640)
        self.log = self.d / "argv"
        self.log.write_text("")
        for name in ("awk", "sed", "grep", "cat", "cp", "mv", "rm", "stat", "readlink", "mktemp", "chmod", "chown", "tr",
                     "env", "head", "tail", "python3"):
            echt = shutil.which(name)
            if echt:
                f = self.d / "bin" / name
                f.write_text(f"#!/bin/sh\ntr '\\0' ' ' < /proc/$$/cmdline >> '{self.log}'\necho >> '{self.log}'\n"
                             f"exec '{echt}' \"$@\"\n".replace("tr '", f"'{shutil.which('tr')}' '"))
                f.chmod(0o755)

    def bash(self, skript, *args, env=None):
        self.assertIsNotNone(INSTALL, "install.sh fehlt")
        return subprocess.run(["bash", "-c", f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; DIR="{self.d}"; '
                               'PATH="$DIR/bin:$PATH"; hash -r; v=$(<"$DIR/wert"); ' + skript, "bash"],
                              env={**os.environ, **(env or {})}, capture_output=True, text=True, timeout=60)

    def setzen(self, name, wert, danach=""):
        (self.d / "wert").write_text(wert)                     # nicht über die Argumente dieses Tests
        return self.bash(f'set_env {name} "$v"; {danach}')

    def test_schluessel_woertlich_und_nie_in_der_prozessliste(self):
        vorher = os.stat(self.env)
        r = self.setzen("NUORB_INIT_LLM_API_KEY", self.KEY, 'printf "%s" "$(get_env NUORB_INIT_LLM_API_KEY)" > "$DIR/gelesen"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.env.read_text(), self.ENV.replace("NUORB_INIT_LLM_API_KEY=\n",
                                                                f"NUORB_INIT_LLM_API_KEY={self.KEY}\n", 1))
        self.assertEqual((self.d / "gelesen").read_text(), self.KEY)
        self.assertTrue(self.log.read_text())                   # Gegenprobe: Die Ersatzprogramme liefen wirklich
        self.assertNotIn("GEHEIM", self.log.read_text())
        n = os.stat(self.env)
        self.assertEqual((n.st_mode, n.st_uid, n.st_gid), (vorher.st_mode, vorher.st_uid, vorher.st_gid))
        self.assertNotEqual(n.st_ino, vorher.st_ino)            # ersetzt, nicht an Ort und Stelle überschrieben
        self.assertEqual([p.name for p in self.d.glob(".env*")], [".env"])

    def test_neue_und_doppelte_zeilen(self):
        self.env.write_text("A=1\nX=alt\nX=alt2\nXY=3\nohne_ende=1")
        for name, wert in (("X", "neu"), ("NEU", r"a\nb"), ("LEER", "")):
            self.assertEqual(self.setzen(name, wert).returncode, 0)
        self.assertEqual(self.env.read_text(), "A=1\nX=neu\nX=neu\nXY=3\nohne_ende=1\nNEU=a\\nb\nLEER=\n")

    def test_zeilenumbrueche_werden_abgelehnt(self):
        for wert in ("GEHEIM\nB=boese", "GEHEIM\rB=boese"):
            with self.subTest(wert=wert):
                r = self.setzen("NUORB_INIT_LLM_API_KEY", wert, "echo WEITER")
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("WEITER", r.stdout)
                self.assertNotIn("GEHEIM", r.stdout + r.stderr)
                self.assertEqual(self.env.read_text(), self.ENV)
        self.assertEqual([p.name for p in self.d.glob(".env*")], [".env"])

    def test_fehler_laesst_die_alte_datei_unberuehrt(self):
        for name in ("mv", "cp"):
            with self.subTest(fehler=name):
                f = self.d / "bin" / name
                alt = f.read_text()
                f.write_text("#!/bin/sh\nexit 1\n")
                r = self.setzen("NUORB_INIT_LLM_API_KEY", self.KEY, "echo WEITER")
                f.write_text(alt)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("WEITER", r.stdout)
                self.assertEqual(self.env.read_text(), self.ENV)
                self.assertEqual([p.name for p in self.d.glob(".env*")], [".env"])

    def test_symlink_bleibt_erhalten(self):
        ziel = self.d / "echt"
        ziel.mkdir()
        os.rename(self.env, ziel / "env")
        self.env.symlink_to(ziel / "env")
        self.assertEqual(self.setzen("A", "2").returncode, 0)
        self.assertTrue(self.env.is_symlink())
        self.assertIn("\nA=2\n", (ziel / "env").read_text())
        self.assertEqual(os.listdir(ziel), ["env"])

    def test_schluessel_aus_datei_und_neustart_ohne_argument(self):
        """bootstrap startet das install.sh des Releases neu: Der Schlüssel steht nicht in dessen Befehlszeile."""
        (self.d / "wert").write_text(self.KEY)
        kennt = ('#!/bin/bash\n# --llm-key-file\ntr "\\0" "\\n" < /proc/$$/cmdline > "$OUT.args"\n'
                 'while [ $# -gt 0 ]; do [ "$1" = --llm-key-file ] && { IFS= read -r k < "$2"; printf "%s" "$k" > "$OUT.key"; }; '
                 "shift; done\n")
        alt = '#!/bin/bash\ntr "\\0" "\\n" < /proc/$$/cmdline > "$OUT.args"\n'
        for name, release in (("neu", kennt), ("alt", alt)):
            with self.subTest(release=name):
                (self.d / "release.sh").write_text(release)
                out = self.d / name
                r = self.bash('NUORB_RELEASE=; SOURCE=; NUORB_NO_BOOTSTRAP=; LLM_KEY="$v"; '
                              'ORIG_ARGS=(--yes --llm-key "$v" --lang de); resolve_release() { RELEASE=v0.0.0; }; '
                              'release_file() { cp "$DIR/release.sh" "$2"; }; cd "$DIR"; bootstrap', env={"OUT": str(out)})
                self.assertEqual(r.returncode, 0, r.stderr)
                args = (self.d / f"{name}.args").read_text()
                self.assertTrue("--yes\n" in args and "--lang\nde\n" in args, args)
                if name == "neu":
                    self.assertNotIn("GEHEIM", args)
                    self.assertEqual((self.d / "neu.key").read_text(), self.KEY)
                else:                                           # ein älteres Release kennt nur --llm-key
                    self.assertIn("--llm-key\n" + self.KEY, args)
        text = INSTALL.read_text(encoding="utf-8")
        self.assertIn("--llm-key-file FILE", text)
        r = subprocess.run(["bash", "-c", f'NUORB_LIB_ONLY=1; . "{INSTALL}" --llm-key-file "{self.d / "wert"}"; '
                            f'printf "%s" "$LLM_KEY" > "{self.d / "aus-datei"}"', "bash"], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual((r.returncode, (self.d / "aus-datei").read_text()), (0, self.KEY), r.stderr)


if __name__ == "__main__":
    unittest.main()
