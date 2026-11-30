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

import os
import py_compile
import re
import shutil
import unittest
from pathlib import Path
from typing import Any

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


class SteuerungDerDienste(unittest.TestCase):
    """Review Welle 3 W10: hermes bekommt die s6-Steuerung der NuOrb-Dienste nie, auch nicht kurz. Ein vorher
    geöffneter FIFO-Deskriptor bliebe nach chmod/chown beschreibbar, spätes Zurücknehmen reicht also nicht."""
    INIT = DOCKER / "rootfs/opt/nuorb/bin/nuorb-init"
    PERMS = DOCKER / "rootfs/etc/cont-init.d/015-supervise-perms"

    def baum(self):
        import tempfile
        d = Path(tempfile.mkdtemp(prefix="nuorb-w10-"))
        self.addCleanup(shutil.rmtree, d)
        for name in ("nuorb-llmproxy", "nuorb-kuenftig", "main-hermes", "s6rc-oneshot-runner", "s6-linux-init"):
            sup = d / "svc" / name / "supervise"
            sup.mkdir(parents=True, mode=0o700)
            os.mkfifo(sup / "control", 0o600)
            (sup / "status").write_text("")
            (sup / "status").chmod(0o600)
        (d / "bin").mkdir()
        (d / "bin/chown").write_text(f'#!/bin/sh\necho "$@" >> {d}/chown.log\n')
        (d / "bin/chown").chmod(0o755)
        return d

    def lauf(self, d, text):
        import subprocess
        env = {"PATH": f"{d}/bin:{os.environ['PATH']}"}
        subprocess.run(["sh", "-c", text.replace("/run/s6-rc/servicedirs", str(d / "svc"))], env=env, check=True,
                       capture_output=True)
        return (d / "chown.log").read_text().replace(str(d / "svc") + "/", "").splitlines()

    def modus(self, d, rel):
        return (d / "svc" / rel).stat().st_mode & 0o777

    def test_015_gibt_nuorb_dienste_nie_an_hermes(self):
        self.assertTrue(self.PERMS.is_file(), "ersetzt Hermes' Skript gleichen Namens im Image")
        self.assertTrue(self.PERMS.stat().st_mode & 0o111)
        d = self.baum()
        log = self.lauf(d, self.PERMS.read_text())
        self.assertEqual({z.split()[1].split("/")[0] for z in log}, {"main-hermes"})
        self.assertTrue(all(z.startswith("root:hermes ") for z in log), log)
        self.assertEqual((self.modus(d, "main-hermes/supervise"), self.modus(d, "main-hermes/supervise/control"),
                          self.modus(d, "main-hermes/supervise/status")), (0o750, 0o660, 0o640))
        for n in ("nuorb-llmproxy", "nuorb-kuenftig", "s6rc-oneshot-runner", "s6-linux-init"):
            self.assertEqual((self.modus(d, f"{n}/supervise"), self.modus(d, f"{n}/supervise/control")), (0o700, 0o600), n)

    def test_init_setzt_nuorb_zuerst_und_spaeter_noch_einmal(self):
        t = self.INIT.read_text(encoding="utf-8")
        code = "\n".join(z for z in t.splitlines() if not z.lstrip().startswith("#"))
        self.assertEqual(code.count("for d in /run/s6-rc/servicedirs/nuorb-*; do"), 1)
        aufrufe = [i for i, z in enumerate(code.splitlines()) if z == "supervise_perms"]
        erster = next(i for i, z in enumerate(code.splitlines()) if "$PY" in z or "setpriv" in z)
        letzter = next(i for i, z in enumerate(code.splitlines()) if "first_run.py nuorb-finish" in z)
        self.assertEqual(len(aufrufe), 2)
        self.assertLess(aufrufe[0], erster, "vor jedem Prozess als hermes")
        self.assertGreater(aufrufe[1], letzter, "zweite Sicherung an der bisherigen Stelle")
        d = self.baum()
        fn = code[code.index("supervise_perms() {"):]
        log = self.lauf(d, "set -e\nNU=nuorb\n" + fn[:fn.index("\n}\n") + 3] + "supervise_perms\n")
        self.assertEqual({z.split()[1].split("/")[0] for z in log}, {"nuorb-llmproxy", "nuorb-kuenftig"})
        self.assertTrue(all(z.startswith("root:nuorb ") for z in log), log)
        self.assertEqual((self.modus(d, "nuorb-kuenftig/supervise"), self.modus(d, "nuorb-kuenftig/supervise/control")),
                         (0o750, 0o660))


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
        self.assertIn("MIG_PROJECT=nuorb-mig-$MIG_LAUF\n", lib)     # je Lauf eigene Namen (Z2, test_ci_volumes.py)
        self.assertIn("MIG_VOL=$MIG_VOL-$MIG_LAUF\n", lib)
        self.assertIn("MIG_MODELS=${NUORB_MIG_MODELS:-${MIG_VOL}_models}\n", lib)
        self.assertRegex(lib, r'case "\$MIG_VOL" in nuorb-mig\*\) ;; \*\)[^\n]*exit 2')   # Schutz gegen andere Werte
        for name in ("mig-e2e.sh", "mig-fake-e2e.sh"):
            vols = re.findall(r"^MIG_VOL=(\S+)$", self.text(name), re.M)
            self.assertEqual(len(vols), 1, name)
            self.assertTrue(vols[0].startswith("nuorb-mig"), name)
        for name in self.SKRIPTE:
            src = self.text(name)
            for p in re.findall(r"docker compose -p (\S+)", src):
                self.assertEqual(p, '"$MIG_PROJECT"', f"{name}: Projekt {p}")
            self.assertEqual(re.findall(r"^\s*docker volume rm.*$", src, re.M), [])   # nur ci-volumes.sh, mit Label
            self.assertNotRegex(src, r"down\s+(-\w*v|--volumes)", name)
            self.assertNotRegex(src, r"\bprune\b|docker (rm|rmi|volume rm) [^\"$]", name)
            self.assertNotRegex(src, r"\bnuorb_(data|state|models|ollama)\b", name)
        # Volume-Namen in den erzeugten compose-Dateien: nur Testvolumes
        namen = re.findall(r'^  \w+: \{name: "([^"]+)", external: true\}$', lib, re.M)
        self.assertEqual(len(namen), 7)                        # 0.7.7: data, models, ollama, dazu 0.7.8: state
        for n in namen:
            self.assertTrue(n.startswith("${MIG_VOL}_") or n == "$MIG_MODELS", n)
        self.assertEqual(re.findall(r"^\s+name: ", lib, re.M), [])

    def test_keine_privaten_muster(self):
        for name in (*self.SKRIPTE, "mig-e2e.py"):
            src = self.text(name)
            for muster in PRIVAT:
                self.assertIsNone(re.search(muster, src, re.I), f"{name}: {muster}")
            self.assertNotIn("/home/", src, name)
            self.assertNotIn(".work/v078", src, name)


class StimmDateien(unittest.TestCase):
    """v0.7.8 (Nebenfund B): Die Oberfläche (nuorb) öffnet Piper-Stimmen im Modell-Volume (gehört hermes) nur über
    src/ui/voice_files.py: Name statt Pfad, Ordner und Dateien mit O_NOFOLLOW, nur reguläre Dateien, Größenlimit,
    Übergabe an Piper über /proc/self/fd. Logik hier ohne fastapi/piper, der Server im Image in test_ui."""

    T: Path
    vf: Any   # Modul aus lade(), kein statischer Typ
    os: Any

    @classmethod
    def setUpClass(cls):
        import os
        from _lade import lade, temp_ordner
        cls.os = os
        cls.vf = lade("voice_files_test", SRC / "ui/voice_files.py", {})
        cls.T = temp_ordner("voices")

    def ordner(self, name: str):
        d = self.T / name / "voices"
        d.mkdir(parents=True)
        return d

    def stimme(self, d, name="de_DE-thorsten-medium", model=b"ONNX", config=b'{"audio": {}}'):
        (d / f"{name}.onnx").write_bytes(model)
        (d / f"{name}.onnx.json").write_bytes(config)

    def test_namen(self):
        n = self.vf.voice_name
        for ok, want in (("de_DE-thorsten-medium", "de_DE-thorsten-medium"), ("x.onnx", "x"),
                         ("/opt/models/voices/a_b-c.onnx", "a_b-c"), ("v1.2", "v1.2")):
            self.assertEqual(n(ok), want, ok)
        for bad in ("", ".", "..", "../x", "a..b", ".versteckt", "a b", "a/../b/", "x.onnx.json", "ä", "a" * 81, None, 3, "/"):
            self.assertIsNone(n(bad), bad)

    def test_echte_stimme(self):
        d = self.ordner("echt")
        self.stimme(d)
        self.assertTrue(self.vf.voice_ready(str(d), "de_DE-thorsten-medium"))
        with self.vf.voice_paths(str(d), "de_DE-thorsten-medium") as (m, c):
            self.assertRegex(m, r"^/proc/self/fd/\d+$")
            with open(m, "rb") as f:
                self.assertEqual(f.read(), b"ONNX")
            with open(c, "rb") as f:
                self.assertEqual(f.read(), b'{"audio": {}}')
        self.assertFalse(self.vf.voice_ready(str(d), "fehlt"))

    def test_symlink_als_stimmdatei(self):
        d = self.ordner("link")
        geheim = self.T / "link" / "internal.token"
        geheim.write_text("GEHEIM")
        (d / "falle.onnx").write_bytes(b"ONNX")
        (d / "falle.onnx.json").symlink_to(geheim)
        (d / "falle2.onnx").symlink_to(geheim)
        (d / "falle2.onnx.json").write_text("{}")
        (d / "shadow.onnx").write_bytes(b"x")
        (d / "shadow.onnx.json").symlink_to("/etc/shadow")
        for name in ("falle", "falle2", "shadow"):
            self.assertFalse(self.vf.voice_ready(str(d), name), name)
            with self.assertRaises(self.vf.UnsafeVoice):
                with self.vf.voice_paths(str(d), name):
                    pass

    def test_stimmen_ordner_als_symlink(self):
        d = self.ordner("ordnerlink")
        echt = self.T / "ordnerlink" / "nuorb-certs"
        echt.mkdir()
        self.stimme(echt)
        d.rmdir()
        d.symlink_to(echt)
        self.assertFalse(self.vf.voice_ready(str(d), "de_DE-thorsten-medium"))
        with self.assertRaises(self.vf.UnsafeVoice):
            self.vf.open_voice(str(d), "de_DE-thorsten-medium")

    def test_fifo_und_ordner_blockieren_nicht(self):
        d = self.ordner("fifo")
        (d / "f.onnx").write_bytes(b"x")
        self.os.mkfifo(d / "f.onnx.json")
        (d / "o.onnx").mkdir()
        (d / "o.onnx.json").write_text("{}")
        self.assertFalse(self.vf.voice_ready(str(d), "f"))     # kehrt sofort zurück (O_NONBLOCK, fstat)
        self.assertFalse(self.vf.voice_ready(str(d), "o"))

    def test_groessenlimit(self):
        d = self.ordner("gross")
        self.stimme(d, "g", config=b" " * (self.vf.MAX_CONFIG + 1))
        self.assertFalse(self.vf.voice_ready(str(d), "g"))
        with open(d / "m.onnx", "wb") as f:
            f.truncate(self.vf.MAX_MODEL + 1)                     # dünn besetzt, belegt keinen Platz
        (d / "m.onnx.json").write_text("{}")
        self.assertFalse(self.vf.voice_ready(str(d), "m"))

    def test_deskriptoren_werden_geschlossen(self):
        d = self.ordner("fds")
        self.stimme(d)
        vorher = len(self.os.listdir("/proc/self/fd"))
        for _ in range(20):
            self.vf.voice_ready(str(d), "de_DE-thorsten-medium")
            self.vf.voice_ready(str(d), "fehlt")
            with self.vf.voice_paths(str(d), "de_DE-thorsten-medium"):
                pass
        self.assertEqual(len(self.os.listdir("/proc/self/fd")), vorher)

    def test_server_nutzt_nur_voice_files(self):
        src = (SRC / "ui/server.py").read_text(encoding="utf-8")
        code = "\n".join(l.split("#", 1)[0] for l in src.splitlines())
        self.assertIn("import voice_files", code)
        self.assertEqual(code.count("PiperVoice.load("), 1)                 # nur in _load_piper
        load = code[code.index("def _load_piper"):code.index("class PiperTTS")]
        self.assertIn("voice_files.voice_paths(VOICE_DIR, name)", load)
        self.assertIn("config_path=config", load)
        self.assertNotIn(".is_file()", code[code.index("def cur_voice"):code.index("def cur_length_scale")])
        self.assertNotIn('piper-voices" /', code)                           # kein Pfad mehr aus dem Stimmnamen
        tts = code[code.index("async def tts("):code.index('@app.get("/nuorb-ca.crt")')]
        self.assertIn("voice_files.voice_name(v) != v", tts)
        start = (DOCKER / "rootfs/opt/nuorb/bin/start-ui").read_text(encoding="utf-8")
        self.assertIn("export NUORB_VOICE_DIR=/opt/models/voices", start)
        self.assertIn('"voice_files.py"', (DOCKER / "tools/prepare-src.py").read_text(encoding="utf-8"))


class CodingBereich(unittest.TestCase):
    """Coding-Bereich Phase 1 (Masterauftrag Abschnitt 20): Seite im Panel, Hash mit Unterpfad, Weiterleitung der Oberfläche."""
    PAGES = APP / "pages"

    def test_js_syntax(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node fehlt")
        for p in (self.PAGES / "coding.js", self.PAGES / "admin-extra.js", SRC / "admin/static/admin.js"):
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f"{p.name}: {r.stderr}")

    def test_nur_textcontent_und_keine_gedankenstriche(self):
        js = (self.PAGES / "coding.js").read_text(encoding="utf-8")
        html = (self.PAGES / "parts/coding.html").read_text(encoding="utf-8")
        for verboten in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", "document.write", "onclick="):
            self.assertNotIn(verboten, js)
            self.assertNotIn(verboten, html)
        self.assertNotRegex(html, r"<script|\son[a-z]+=")
        for name, text in (("coding.js", js), ("coding.html", html)):
            self.assertNotRegex(text, "[\u2013\u2014]", f"{name}: Gedankenstrich")

    def test_ids_der_seite_passen(self):
        js = (self.PAGES / "coding.js").read_text(encoding="utf-8")
        html = (self.PAGES / "parts/coding.html").read_text(encoding="utf-8")
        ids = set(re.findall(r'id="([^"]+)"', html))
        benutzt = set(re.findall(r'\$\("(cd[A-Za-z]+)"\)', js))
        self.assertTrue(benutzt)
        self.assertEqual(benutzt - ids, set(), "coding.js greift auf Elemente zu, die das Fragment nicht hat")
        en = re.search(r"const EN = \{(.*?)\n  \};", js, re.S).group(1)
        de = re.search(r"const DE = \{(.*?)\n  \};", js, re.S).group(1)
        keys = lambda t: set(re.findall(r"(\w+):", t))
        self.assertEqual(keys(en), keys(de), "EN und DE vollständig")
        self.assertEqual(set(re.findall(r'data-t="([^"]+)"', html)) - keys(en), set())

    def test_freigabe_trifft_genau_die_angezeigte(self):
        js = (self.PAGES / "coding.js").read_text(encoding="utf-8")
        self.assertIn("const body = { decision, request_id: pa.request_id };", js)
        self.assertNotIn("choice:", js)
        self.assertNotRegex(js, r"[{,]\s*key:")

    def test_navigation_und_fragment(self):
        extra = (self.PAGES / "admin-extra.js").read_text(encoding="utf-8")
        self.assertRegex(extra, r'(?s)id: "coding", group: "Coding".*?render: page\("coding"\)')
        self.assertRegex((APP / "admin_main.py").read_text(encoding="utf-8"), r'PARTS = .*"coding"')

    def test_hash_mit_unterpfad_rueckwaertskompatibel(self):
        t = (SRC / "admin/static/admin.js").read_text(encoding="utf-8")
        self.assertIn('const hashView = () => location.hash.slice(1).split("/")[0];', t)
        self.assertIn('window.addEventListener("hashchange", () => show(hashView()));', t)
        self.assertIn('await show(hashView() || "uebersicht");', t)
        self.assertNotIn("show(location.hash.slice(1)", t)
        self.assertIn("sub: () =>", t)

    def test_oberflaeche_leitet_nur_weiter(self):
        ui = (APP / "ui_main.py").read_text(encoding="utf-8")
        self.assertIn("*ui_tasks.install(ui, jc, _adevice)", ui)
        self.assertIn("return await ui.aside(_device, request)", ui)   # _adevice: dieselbe Prüfung in einem Thread (B4)
        fwd = (APP / "ui_tasks.py").read_text(encoding="utf-8")
        self.assertNotIn("nuorb_tasks", fwd, "die Oberfläche hat keinen eigenen Aufgabenspeicher")
        self.assertNotIn("quarantine", re.search(r"ACTIONS = \(([^)]*)\)", fwd).group(1))
        self.assertIn('"/internal/tasks"', fwd)
        self.assertIn('"X-NuOrb-Device": device', fwd)


if __name__ == "__main__":
    unittest.main()
