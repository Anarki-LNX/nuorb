"""Review 3d Z1: _ersatz.py. „Das echte docker“ ist hier immer ein harmloses Lockprogramm, das nur eine Datei anlegt."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import _ersatz
from _lade import HIER, temp_ordner

T = temp_ordner("ersatz")
TEXT = '#!/bin/sh\necho ECHTER-ERSATZ "$@"\n'


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class Abschottung(unittest.TestCase):
    def setUp(self):
        self.d = T / self._testMethodName
        self.bin, self.lock = self.d / "bin", self.d / "lock"
        for n in (self.bin, self.lock):
            n.mkdir(parents=True)
        self.spur = self.d / "lockprogramm-lief"
        for name in ("docker", "podman", "sudo"):
            (self.lock / name).write_text(f"#!/bin/sh\necho lief >> '{self.spur}'\n")
            (self.lock / name).chmod(0o755)
        (self.lock / "harmlos").symlink_to(self.lock / "docker")      # anderer Name, gleiches Programm
        self.docker = self.bin / "docker"
        _ersatz.schreibe(self.docker, TEXT)
        self.addCleanup(lambda: self.assertFalse(self.spur.exists(), "das Lockprogramm darf nie starten"))

    def test_ersatz_startet(self):
        env = _ersatz.umgebung(self.bin, _ersatz.werkzeuge("bash", "sh"))
        _ersatz.pruefe(env, self.docker)
        r = subprocess.run(["bash", "-c", "docker inspect x"], env=env, capture_output=True, text=True)
        self.assertEqual(r.stdout, "ECHTER-ERSATZ inspect x\n")

    def test_umgebung_ohne_wege_zum_echten_docker(self):
        boese = {"DOCKER_CONTEXT": "entfernt", "DOCKER_HOST": "tcp://127.0.0.1:1", "DOCKER_TLS_VERIFY": "1", "BASH_ENV": "/x",
                 "BASH_FUNC_docker%%": "() { echo FUNKTION; }", "CONTAINER_HOST": "x", "PATH": f"{self.lock}:/usr/bin:/bin"}
        with mock.patch.dict(os.environ, boese):
            env = _ersatz.umgebung(self.bin, _ersatz.werkzeuge("bash", "sh"), DOCKER_CONTEXT_FREI="ja")
        self.assertEqual({k for k in env if k.startswith(("DOCKER_", "CONTAINER_", "BASH_"))},
                         {"DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT_FREI"})
        self.assertFalse(os.path.lexists(env["DOCKER_HOST"].removeprefix("unix://")))
        self.assertEqual(os.listdir(env["DOCKER_CONFIG"]), [])
        _ersatz.pruefe(env, self.docker)

    def test_werkzeuge_ohne_container_und_rechtewechsel(self):
        with mock.patch.dict(os.environ, {"PATH": f"{self.lock}:{os.environ['PATH']}"}), \
                mock.patch.object(_ersatz, "_ordner", {}):
            alle = _ersatz.werkzeuge()
            with self.assertRaises(AssertionError):
                _ersatz.werkzeuge("docker")
        namen = os.listdir(alle)
        self.assertIn("bash", namen)
        self.assertEqual([n for n in namen if _ersatz.VERBOTEN.fullmatch(n)], [])
        self.assertNotIn("harmlos", namen)
        for n in ("docker", "docker-compose", "dockerd", "podman", "sudo", "ssh", "su", "nerdctl"):
            self.assertIsNone(shutil.which(n, path=str(alle)), n)
        for n in ("sum", "sha256sum", "stat", "sort", "sh"):
            self.assertIsNone(_ersatz.VERBOTEN.fullmatch(n), n)

    def test_startfehler_wie_auf_noexec_ist_ein_fehler(self):
        # Nachgestellt: Ohne Ausführungsrecht überspringen bash und Python das Programm genau wie auf noexec (EACCES)
        env = _ersatz.umgebung(self.bin, _ersatz.werkzeuge("bash", "sh"))
        self.docker.chmod(0o644)
        with self.assertRaisesRegex(AssertionError, "startet"):
            _ersatz.pruefe(env, self.docker)
        # Auch ohne die Prüfung führt kein Weg zu einem anderen docker, obwohl es im PATH des Tests steht
        with mock.patch.dict(os.environ, {"PATH": f"{self.lock}:{os.environ['PATH']}"}):
            env = _ersatz.umgebung(self.bin, _ersatz.werkzeuge("bash", "sh"))
            r = subprocess.run(["bash", "-c", "docker inspect x"], env=env, capture_output=True, text=True)
            self.assertIn(r.returncode, (126, 127))
            with self.assertRaises(OSError):
                subprocess.run(["docker", "inspect", "x"], env=env, capture_output=True)

    def test_jeder_falsche_aufbau_ist_ein_fehler(self):
        gut = _ersatz.umgebung(self.bin, _ersatz.werkzeuge("bash", "sh"))
        for falsch in ({"PATH": f"{self.lock}:{gut['PATH']}"}, {"PATH": f"{gut['PATH']}:{self.lock}"}, {"PATH": f"{gut['PATH']}:"},
                       {"PATH": f".:{gut['PATH']}"}, {"DOCKER_HOST": "unix:///var/run/docker.sock"}, {"DOCKER_HOST": ""},
                       {"DOCKER_CONTEXT": "x"}, {"DOCKER_CONFIG": str(self.bin)}):
            with self.subTest(falsch), self.assertRaises(AssertionError):
                _ersatz.pruefe({**gut, **falsch}, self.docker)
        self.docker.write_text(TEXT)                        # meldet sich nicht mit der Kennung
        with self.assertRaisesRegex(AssertionError, "nicht das Ersatzprogramm"):
            _ersatz.pruefe(gut, self.docker)

    def test_mit_festem_pfad(self):
        env = _ersatz.umgebung(_ersatz.werkzeuge("bash", "sh"))
        _ersatz.pruefe(env, self.docker, im_pfad=False)
        self.docker.chmod(0o644)
        with self.assertRaises(AssertionError):
            _ersatz.pruefe(env, self.docker, im_pfad=False)

    def test_echtes_noexec(self):
        """tmpfs mit noexec in einem eigenen Namensraum, die Mounts des Rechners bleiben unberührt. Geht das hier nicht
        (z. B. im Container), bleibt der nachgestellte Startfehler oben."""
        ziel = self.d / "noexec"
        ziel.mkdir()
        probe = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                 "from pathlib import Path\nimport subprocess, _ersatz\n"
                 "b = Path(sys.argv[2]) / 'bin'; b.mkdir()\n"
                 "_ersatz.schreibe(b / 'docker', '#!/bin/sh\\necho ERSATZ\\n')\n"
                 "env = _ersatz.umgebung(b, _ersatz.werkzeuge('bash', 'sh'))\n"
                 "r = subprocess.run(['bash', '-c', 'docker x'], env=env, capture_output=True)\n"
                 "try: _ersatz.pruefe(env, b / 'docker')\n"
                 "except AssertionError as e: print('ABGELEHNT', r.returncode, e)\n"
                 "else: print('GESTARTET')\n")
        if not shutil.which("unshare"):
            self.skipTest("unshare fehlt, geprüft ist nur der nachgestellte Startfehler")
        r = subprocess.run(["unshare", "-rm", "sh", "-c", 'mount -t tmpfs -o noexec,size=1m tmpfs "$1" || exit 77; shift; exec "$@"',
                            "sh", str(ziel), sys.executable, "-c", probe, str(HIER), str(ziel)],
                           env={**os.environ, "PATH": f"{self.lock}:{os.environ['PATH']}"}, capture_output=True, text=True, timeout=60)
        if not r.stdout and (r.returncode == 77 or "unshare" in r.stderr):
            self.skipTest("kein eigener Namensraum möglich, geprüft ist nur der nachgestellte Startfehler")
        self.assertRegex(r.stdout, r"^ABGELEHNT 12[67] .*startet", r.stderr)
        self.assertEqual(os.listdir(ziel), [], "außerhalb des Namensraums ist nichts eingehängt")


class AlleTestsNutzenDieAbschottung(unittest.TestCase):
    def test_kein_ersatz_docker_ohne_abschottung(self):
        fehlt = []
        for p in sorted(Path(HIER).glob("test_*.py")):
            t = p.read_text(encoding="utf-8")
            if p.name != "test_ersatz.py" and re.search(r"/ \"docker\"\)\.write_text|fake = self\.d / \"docker\"|"
                                                        r"for n in \(\"apt-get\", \"getent\", \"docker\"", t):
                fehlt.append(p.name)
        self.assertEqual(fehlt, [], "Ersatz-docker nur mit _ersatz.schreibe, umgebung und pruefe")


if __name__ == "__main__":
    unittest.main()
