"""Konsistenz der Quelle im öffentlichen Repo (v0.7.2, Phase 1).

docker/src ist für alle außer dem Maintainer die Quelle (SOURCES.md). Diese Tests prüfen, dass docker/src und
docker/app vollständig und in sich stimmig sind, ohne die private Arbeitskopie zu brauchen:
- jede Datei, die Startskripte und Docker-Einstieg unter /opt/nuorb erwarten, ist da,
- jede Datei, die die Seiten von Oberfläche und Admin-Panel laden, ist da,
- jede Original-Route, die docker/app umhüllt, gibt es in docker/src,
- jede Python-Datei lässt sich übersetzen,
- keine privaten Muster (gleiche generische Liste wie docker/tools/prepare-src.py).
Ob docker/src genau aus der privaten Quelle erzeugt ist, prüft der Maintainer vorher mit `prepare-src.py --check`.
"""
from __future__ import annotations

import py_compile
import re
import unittest

from _lade import APP, DOCKER, SRC

# Pfade im Image -> Ordner im Repo (Dockerfile, COPY-Zeilen)
IMAGE = {"/opt/nuorb/ui/": SRC / "ui", "/opt/nuorb/admin/": SRC / "admin", "/opt/nuorb/stt/": SRC / "stt",
         "/opt/nuorb/smarthome/": SRC / "smarthome", "/opt/nuorb/app/": APP}
PRIVAT = [r"\b192\.168\.(?!1\.50\b)\d+\.\d+\b(?!/)", r"\b10\.\d+\.\d+\.\d+\b(?!/)", r"sk-ant-[A-Za-z0-9]", r"id_ed25519\w*",
          r"-----BEGIN [A-Z ]*PRIVATE KEY"]


def text_files(*roots):
    for root in roots:
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".woff2", ".png", ".ico", ".tflite", ".onnx"):
                yield p


class Quelle(unittest.TestCase):
    def test_dockerfile_kopiert_nur_vorhandenes(self):
        df = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        for src in re.findall(r"^COPY\s+(?!--)(\S+)\s", df, re.M):
            self.assertTrue((DOCKER / src).exists(), f"Dockerfile kopiert {src}, gibt es nicht")

    def test_startskripte_finden_ihre_dateien(self):
        roots = [DOCKER / "rootfs", APP]
        fehlt = []
        for p in text_files(*roots):
            for ref in set(re.findall(r"/opt/nuorb/(?:ui|admin|stt|smarthome|app)/[\w./-]+\.(?:py|md|json)", p.read_text(errors="ignore"))):
                pre = next(k for k in IMAGE if ref.startswith(k))
                if not (IMAGE[pre] / ref[len(pre):]).exists():
                    fehlt.append(f"{p.relative_to(DOCKER)} -> {ref}")
        self.assertEqual(fehlt, [])

    def test_seiten_laden_nur_vorhandene_dateien(self):
        fehlt = []
        ui_static, adm_static = SRC / "ui/static", SRC / "admin/static"
        for page, base in ((ui_static / "index.html", ui_static), (adm_static / "index.html", adm_static),
                           *((p, APP / "pages") for p in sorted((APP / "pages").glob("*.html"))),
                           *((p, APP / "pages") for p in sorted((APP / "pages/parts").glob("*.html")))):
            for ref in re.findall(r'(?:src|href)="([^"#?]+)', page.read_text(encoding="utf-8")):
                if re.match(r"^(https?:|mailto:|data:)", ref) or ref == "/":
                    continue
                if ref.startswith("/ui/"):
                    target = ui_static / ref[4:]
                elif ref.startswith("/static/docker/"):
                    target = APP / "pages" / ref[15:]
                elif ref.startswith("/static/"):
                    target = adm_static / ref[8:]
                elif ref.startswith("/"):
                    continue   # Server-Routen (z. B. /favicon.ico) prüft die e2e
                else:
                    target = base / ref
                if not target.exists():
                    fehlt.append(f"{page.relative_to(DOCKER)} -> {ref}")
        self.assertEqual(fehlt, [])

    def test_umhuellte_routen_gibt_es_in_der_quelle(self):
        for entry, server in (("ui_main.py", SRC / "ui/server.py"), ("admin_main.py", SRC / "admin/server.py")):
            code = (APP / entry).read_text(encoding="utf-8")
            src = server.read_text(encoding="utf-8")
            for path, method in re.findall(r'original_endpoint\(app, "([^"]+)"(?:, "([A-Z]+)")?\)', code):
                method = (method or "GET").lower()
                self.assertRegex(src, rf'@app\.{method}\("{re.escape(path)}"', f"{entry}: {method.upper()} {path} fehlt in {server.name}")

    def test_python_uebersetzt(self):
        for p in [*SRC.rglob("*.py"), *APP.glob("*.py")]:
            py_compile.compile(str(p), doraise=True, cfile=str(DOCKER / ".pytest_cache" / "pyc" / (p.name + "c")))

    def test_keine_privaten_muster(self):
        funde = []
        for p in text_files(SRC, APP):
            text = p.read_text(encoding="utf-8", errors="ignore")
            for muster in PRIVAT:
                for m in re.finditer(muster, text, re.I):
                    funde.append(f"{p.relative_to(DOCKER)}: {m.group(0)}")
        self.assertEqual(funde, [])


class GetrennteBenutzerInit(unittest.TestCase):
    """v0.7.8: nuorb-init fasst als root nur fd-basiert an (nuorb_fsops.py init), danach läuft alles ohne Fähigkeiten:
    NuOrb-Teil als nuorb, Hermes-Teil als hermes. Kein chown/chmod über Pfadnamen unter /opt/data mehr (H2)."""

    def setUp(self):
        self.init = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-init").read_text(encoding="utf-8")
        self.code = "\n".join(l for l in self.init.splitlines() if not l.lstrip().startswith("#"))

    def test_root_teil_nur_ueber_fsops(self):
        self.assertIn("$PY -I /opt/nuorb/app/nuorb_fsops.py init", self.code)
        self.assertLess(self.code.index("nuorb_fsops.py init"), self.code.index("first_run.py"))

    def test_first_run_ohne_faehigkeiten(self):
        self.assertNotIn("ambient-caps", self.code)
        self.assertNotIn("dac_override", self.code.lower())
        for teil, user in (("nuorb", "NU"), ("hermes", "HE"), ("nuorb-finish", "NU")):
            self.assertRegex(self.code, rf'setpriv --reuid="\${user}" --regid="\${user}" --init-groups --inh-caps=-all \$PY -I '
                                        rf'/opt/nuorb/app/first_run.py {teil}\b')

    def test_kein_pfad_chown_unter_opt_data(self):
        for line in self.code.splitlines():
            if "chown" in line or "chmod" in line or "find " in line:
                self.assertNotIn("/opt/data", line, line)
                self.assertNotIn("$J", line, line)

    def test_dienste_ohne_faehigkeiten(self):
        for svc in ("nuorb-admin", "nuorb-ui", "nuorb-hfs", "nuorb-policyd"):
            run = (DOCKER / f"rootfs/etc/s6-overlay/s6-rc.d/{svc}/run").read_text(encoding="utf-8")
            self.assertIn("--inh-caps=-all", run, svc)
            self.assertNotIn("ambient-caps", run, svc)

    def test_policy_dienst_vor_dem_gateway_bereit(self):
        d = DOCKER / "rootfs/etc/s6-overlay/s6-rc.d/nuorb-policyd"
        self.assertEqual((d / "notification-fd").read_text().strip(), "3")
        self.assertTrue((d / "dependencies.d/nuorb-init").exists())
        self.assertTrue((DOCKER / "rootfs/etc/s6-overlay/s6-rc.d/user2/contents.d/nuorb-policyd").exists())
        run = (d / "run").read_text(encoding="utf-8")
        self.assertIn("--reuid=nuorbpol", run)
        self.assertIn("env -i", run)          # keine Schlüssel aus der .env im Dienst
        self.assertIn("nuorb_policyd.py serve", run)


class NeuePfade(unittest.TestCase):
    """v0.7.8: NuOrbs Zustand liegt in /opt/nuorb-state. Werkzeuge, Installation und Vorgaben im Code lesen den neuen
    Ort; /opt/data/nuorb darf nur noch als Rückfall in derselben Zeile (ältere Images) oder in Kommentaren stehen."""

    def test_kein_alter_pfad_ohne_neuen(self):
        dateien = [next(p for p in (DOCKER / "install.sh", DOCKER.parent / "install.sh") if p.is_file()), DOCKER / "nuorb-update-run", *sorted((DOCKER / "tools").glob("*.sh")),
                   *sorted((DOCKER / "tools").glob("*.py")), *sorted(APP.glob("*.py"))]
        alt = []
        for p in dateien:
            if p.name == "nuorb_fsops.py" or p.name.startswith("mig-"):   # Migration und ihr Test (alter Ort in 0.7.7)
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]   # Kommentare (Shell und Python) zählen nicht
                if "/opt/data/nuorb" in code and "/opt/nuorb-state" not in code and '"""' not in code:
                    alt.append(f"{p.name}:{n}: {line.strip()[:100]}")
        self.assertEqual(alt, [])

    def test_e2e_first_run_wie_nuorb_init(self):
        sh = (DOCKER / "tools/smarthome-e2e.py").read_text(encoding="utf-8")
        for teil in ("nuorb", "hermes", "nuorb-finish"):
            self.assertIn(f"first_run.py {teil}", sh)
        self.assertNotIn("ambient-caps", sh)


class ComposeHaertung(unittest.TestCase):
    """Phase 2: Härtung des Containers in compose.yaml bleibt erhalten (gemessen und getestet im e2e-Lauf)."""

    def setUp(self):
        from ruamel.yaml import YAML
        self.svc = YAML(typ="safe").load((DOCKER / "compose.yaml").read_text(encoding="utf-8"))["services"]["nuorb"]

    def test_rechte(self):
        self.assertIn("no-new-privileges:true", self.svc["security_opt"])
        self.assertEqual(self.svc["cap_drop"], ["ALL"])
        self.assertEqual(sorted(self.svc["cap_add"]), ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "SETGID", "SETUID"])
        self.assertNotIn("privileged", self.svc)

    def test_schreibschutz_und_grenzen(self):
        self.assertIs(self.svc["read_only"], True)
        self.assertEqual(sorted(t.split(":")[0] for t in self.svc["tmpfs"]), ["/run", "/tmp", "/var/tmp"])
        self.assertLessEqual(self.svc["pids_limit"], 4096)
        self.assertIn("mem_limit", self.svc)

    def test_zustands_volume(self):
        # v0.7.8: eigener Zustand nicht im Volume von hermes (H2), fester Name wie die anderen Volumes
        self.assertIn("state:/opt/nuorb-state", [str(v) for v in self.svc["volumes"]])
        from ruamel.yaml import YAML
        vols = YAML(typ="safe").load((DOCKER / "compose.yaml").read_text(encoding="utf-8"))["volumes"]
        self.assertEqual(vols["state"]["name"], "nuorb_state")

    def test_keine_host_mounts_und_kein_docker_socket(self):
        for v in self.svc.get("volumes", []):
            src = str(v).split(":")[0]
            if src == "./control":   # einziger Host-Ordner: Austausch mit der Update-Hilfe (v0.7.3)
                self.assertEqual(str(v), "./control:/opt/nuorb/control")
                continue
            self.assertIn(src, ("data", "models", "state"), f"Host-Mount {v}")
            self.assertNotIn("docker.sock", str(v))
        self.assertNotIn("network_mode", self.svc)


class EinrichtungswerteUndKontext(unittest.TestCase):
    """A10: NUORB_INIT_* verlassen container_environment vor profile-gateways. Kontextgrenze 64000."""
    RC = DOCKER / "rootfs/etc/s6-overlay/s6-rc.d"

    def test_profile_gateways_startet_nach_nuorb_init(self):
        self.assertTrue((self.RC / "profile-gateways/dependencies.d/nuorb-init").is_file())
        # kein Zyklus: nuorb-init hängt nur von base ab
        self.assertEqual([p.name for p in (self.RC / "nuorb-init/dependencies.d").iterdir()], ["base"])

    def test_nuorb_init_verschiebt_vor_dem_aufraeumen_der_dienste(self):
        t = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-init").read_text(encoding="utf-8")
        a, b, c = t.index("first_run.py nuorb-finish"), t.index("/run/s6/container_environment/NUORB_INIT_"), t.index("# 5.")
        self.assertTrue(a < b < c)
        self.assertIn("/run/nuorb-init-env", t)
        self.assertIn('chmod 0750 "$IE"', t)
        self.assertIn('rm -f "$f"', t)

    def test_nuorb_env_liest_nur_unkritische_werte(self):
        t = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-env").read_text(encoding="utf-8")
        self.assertIn("for _n in OLLAMA_URL OLLAMA_MODEL", t)
        self.assertNotIn("API_KEY", t.split("for _n in")[1].split("unset _n")[0])

    def test_panel_antwort_ehrlich_beim_zurueckschalten(self):
        t = (APP / "admin_main.py").read_text(encoding="utf-8")
        self.assertIn('"restarted": restart and not restarting', t)
        self.assertIn("/run/nuorb-guard/blocked", t)
        self.assertIn('"guard": guard_state()', t)
        js = (APP / "pages/werkzeuge.js").read_text(encoding="utf-8")
        self.assertIn("showGuard(d.guard", js)
        self.assertIn("state.restarting", js)

    def test_mcp_seite_zeigt_freigabe(self):
        t = (APP / "admin_main.py").read_text(encoding="utf-8")
        self.assertIn('APIRoute("/api/mcp", mcp_get_plus', t)
        self.assertIn('jc.mcp_allowed(it["name"], e, check_files=False)', t)
        for js in (SRC / "admin/static/admin.js", DOCKER.parent / "nuorb-admin/static/admin.js"):
            if not js.exists():
                continue
            code = js.read_text(encoding="utf-8")
            self.assertIn("mcpApproval(s, d.mode)", code, js)
            en = (js.parent / "i18n-en.js").read_text(encoding="utf-8")
            for de in ("Nicht freigegeben, wird beim nächsten Start abgeschaltet", "Freigegeben, läuft im engen Modus"):
                self.assertIn(de, code)
                self.assertIn(f'"{de}"', en)
            self.assertNotRegex(code.split("function mcpApproval")[1].split("async function viewMcp")[0], "[–—]")

    def test_first_run_hebt_kontext_auf_64000(self):
        t = (APP / "first_run.py").read_text(encoding="utf-8")
        self.assertIn("if ctx < 64000:", t)
        self.assertLess(t.index("if ctx < 64000:"), t.index('adm.cfg_set(data, f"providers.{prov}.models"'))

    def test_parse_context_length_beider_kopien(self):
        import ast
        for p in (DOCKER.parent / "nuorb-admin/server.py", SRC / "admin/server.py"):
            if not p.exists():
                continue
            tree = ast.parse(p.read_text(encoding="utf-8"))
            fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "parse_context_length")
            ns = {"CTX_MIN": 64000, "CTX_MAX": 1048576}
            exec(compile(ast.Module([fn], []), str(p), "exec"), ns)
            f = ns["parse_context_length"]
            for leer in (None, "", 0, "0", False):
                self.assertIsNone(f(leer), (p, leer))
            self.assertEqual(f("65536"), 65536)
            self.assertEqual(f(64000), 64000)
            for schlecht in (4096, "63999", 2000000, "abc", True):
                with self.assertRaises(ValueError, msg=(p, schlecht)):
                    f(schlecht)
            src = p.read_text(encoding="utf-8")
            self.assertNotIn('int(d["context_length"]) if d["context_length"] else None', src)


class MigrationsTests(unittest.TestCase):
    """tools/mig-e2e.sh und tools/mig-fake-e2e.sh (Laufzeittest 0.7.7 -> 0.7.8) fassen nur Testobjekte an: Projekt
    nuorb-mig, Volumes mit Präfix nuorb-mig (dazu das Modell-Volume der Tests), nie die echten nuorb_*, nie down -v."""

    T = DOCKER / "tools"
    SKRIPTE = ("mig-e2e.sh", "mig-fake-e2e.sh", "mig-e2e-lib.sh")

    def text(self, name: str) -> str:
        return (self.T / name).read_text(encoding="utf-8")

    def test_nur_testprojekt_und_testvolumes(self):
        lib = self.text("mig-e2e-lib.sh")
        self.assertIn("MIG_PROJECT=nuorb-mig\n", lib)
        self.assertIn("MIG_MODELS=nuorb-test_models\n", lib)
        self.assertRegex(lib, r'case "\$MIG_VOL" in nuorb-mig\*\) ;; \*\)[^\n]*exit 2')   # Schutz gegen andere Werte
        for name in ("mig-e2e.sh", "mig-fake-e2e.sh"):
            vols = re.findall(r"^MIG_VOL=(\S+)$", self.text(name), re.M)
            self.assertEqual(len(vols), 1, name)
            self.assertTrue(vols[0].startswith("nuorb-mig"), name)
        for name in self.SKRIPTE:
            src = self.text(name)
            for p in re.findall(r"docker compose -p (\S+)", src):
                self.assertEqual(p, '"$MIG_PROJECT"', f"{name}: Projekt {p}")
            for line in re.findall(r"^\s*docker volume rm.*$", src, re.M):
                self.assertEqual(re.findall(r'"\$\{MIG_VOL\}_\w+"', line), re.findall(r'"[^"]*"', line), line)
            self.assertNotRegex(src, r"down\s+(-\w*v|--volumes)", name)
            self.assertNotRegex(src, r"\bprune\b|docker (rm|rmi|volume rm) [^\"$]", name)
            self.assertNotRegex(src, r"\bnuorb_(data|state|models|ollama)\b", name)
        # Volume-Namen in den erzeugten compose-Dateien: nur Testvolumes
        for n in re.findall(r"^\s+name: (\S+)$", lib, re.M):
            self.assertTrue(n.startswith("${MIG_VOL}_") or n == "$MIG_MODELS", n)

    def test_keine_privaten_muster(self):
        for name in (*self.SKRIPTE, "mig-e2e.py"):
            src = self.text(name)
            for muster in PRIVAT:
                self.assertIsNone(re.search(muster, src, re.I), f"{name}: {muster}")
            self.assertNotIn("/home/", src, name)
            self.assertNotIn(".work/v078", src, name)


if __name__ == "__main__":
    unittest.main()
