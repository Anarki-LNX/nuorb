"""Build-Patch docker/patches/hermes_no_context_references.py: Hermes löst @-Verweise nie auf.

Zwei Stufen: am kurzen Ausschnitt unten (läuft immer, auch in der CI) und an der echten Datei von Hermes v0.23.4, wenn
sie lokal liegt (docker/.work oder NUORB_HERMES_SRC), sonst übersprungen. Maßgeblich bleibt der Abbruch beim Bauen."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _lade import DOCKER, temp_ordner

T = temp_ordner("context-references")
PATCH = DOCKER / "patches/hermes_no_context_references.py"
HERMES = Path(os.environ.get("NUORB_HERMES_SRC", DOCKER / ".work/hermes023-src/hermes")) / "agent/context_references.py"
MARKE = "Markierung-Heidelbeere-4711"

# Anfang der Funktion aus Hermes Agent v0.23.4 (Nous Research, MIT), agent/context_references.py:229-235
AUSSCHNITT = '''async def preprocess_context_references_async(
    message: str, *, cwd: str | Path, context_length: int, url_fetcher: UrlFetcher = None,
    allowed_root: str | Path | None = None, plugins: bool = True,
) -> ContextReferenceResult:
    refs = parse_context_references(message, plugins=plugins)
    if not refs:
        return ContextReferenceResult(message=message, original_message=message)
'''
VOR = '''from __future__ import annotations
import asyncio
from types import SimpleNamespace as ContextReferenceResult
def parse_context_references(message, *, plugins=True):
    return [message] if "@" in message else []
'''
NACH = '''    raise AssertionError("Auflösung erreicht")
'''

# Ersatz für die Importe der echten Datei. Nur was sie braucht, ohne Zugriff auf etwas anderes.
ERSATZ = {
    "agent/__init__.py": "", "tools/__init__.py": "", "hermes_cli/__init__.py": "",
    "agent/file_safety.py": "HOME_CREDENTIAL_DIRS = ()\ndef deny_key(p): return str(p)\ndef deny_path_under(p, d): return False\n"
                            "def is_nt_namespace_path(p): return False\ndef get_read_block_error(p): return None\n"
                            "def _hermes_dirs(): return []\n",
    "agent/model_metadata.py": "CHARS_PER_TOKEN = 4\ndef estimate_tokens_rough(t): return len(t) // 4\n",
    "hermes_cli/_subprocess_compat.py": "FILTER_DISCOVERY_FAILED = None\nIS_WINDOWS = False\ndef harden_git_argv(a, *x, **k): return a\n"
                                        "def noninteractive_repo_git_env(*a, **k): return {}\ndef windows_hide_flags(): return 0\n",
    "hermes_cli/sqlite_safe_read.py": "import contextlib\nclass LiveConnectionError(Exception): pass\n"
                                      "def offline_file_access(p, what=''): return contextlib.nullcontext()\n",
    "hermes_cli/sizefmt.py": "def format_bytes(n, *a, **k): return str(n)\n",
    "hermes_constants.py": "from pathlib import Path\ndef get_hermes_home(): return Path('/nonexistent')\n",
    "tools/hosted_tool_policy.py": "def host_feature_refusal(*a): return None\n",
    "tools/credential_files.py": "def get_cache_directory_mounts(): return []\n",
}

# Argumente: Ordner der Module, Arbeitsordner, „offen“ (nur @file, ungepatcht) oder „zu“ (alles, jeder Zugriff schlägt fehl)
LAUF = '''
import asyncio, builtins, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agent import context_references as cr
wurzel, art = Path(sys.argv[2]), sys.argv[3]
def rufe(text, **k):
    return cr.preprocess_context_references(text, cwd=wurzel, context_length=100000, allowed_root=wurzel, **k)
class Anbieter(cr.ContextReferenceProvider):
    prefix = "issue"
    async def expand(self, target): raise AssertionError("Plugin gerufen")
    def complete(self, *a, **k): raise AssertionError("Plugin gerufen")
Anbieter.__abstractmethods__ = frozenset()
cr._context_reference_providers["issue"] = Anbieter()
if art == "offen":
    r = rufe("Lies @file:geheim.txt bitte")
    print(r.message); print("expanded", r.expanded)
    raise SystemExit
gerufen = []
def verboten(name):
    def f(*a, **k):
        gerufen.append(name)
        raise AssertionError(name)
    return f
def netz(url): gerufen.append("url"); return "Inhalt"
for n in ("parse_context_references", "_expand_reference", "_expand_path_reference", "_expand_git_reference",
          "_fetch_url_content", "_resolve_path"):
    assert hasattr(cr, n), n
    setattr(cr, n, verboten(n))
cr.subprocess.run = cr.subprocess.Popen = verboten("subprocess")
builtins.open = Path.read_text = Path.read_bytes = Path.open = Path.resolve = verboten("Datei")
texte = ["@file:geheim.txt", '@file:"geheim.txt":1-1', f"@file:{wurzel}/geheim.txt", "@folder:.", "@git:3", "@diff",
         "@staged", "@url:http://192.168.1.50/x", "@issue:7", "  ohne Verweis ", "", "@file:fehlt " * 50]
texte.append(" und ".join(texte))
for t in texte:
    for r in (rufe(t, url_fetcher=netz),
              asyncio.run(cr.preprocess_context_references_async(t, cwd=wurzel, context_length=1, url_fetcher=netz, plugins=False))):
        assert (r.message, r.original_message) == (t, t), t
        assert not (r.references or r.warnings or r.injected_tokens or r.expanded or r.blocked), t
async def in_schleife():          # wie das Gateway: synchrone Fassung bei laufender Schleife
    return rufe(texte[0], url_fetcher=netz).message
assert asyncio.run(in_schleife()) == texte[0]
assert not gerufen, gerufen
print("unaufgeloest")
'''


def patche(datei: Path):
    return subprocess.run([sys.executable, "-I", "-B", str(PATCH), str(datei)], capture_output=True, text=True, timeout=30)


class Basis(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="p-", dir=T))


class Stelle(Basis):
    def datei(self, text):
        p = self.dir / "context_references.py"
        p.write_text(text, encoding="utf-8")
        return p

    def laufen(self, p, text):
        raum: dict = {}
        exec(compile(p.read_text(encoding="utf-8"), str(p), "exec"), raum)
        return raum["asyncio"].run(raum["preprocess_context_references_async"](text, cwd="/", context_length=1))

    def test_genau_einmal(self):
        p = self.datei(VOR + AUSSCHNITT + NACH)
        with self.assertRaisesRegex(AssertionError, "Auflösung erreicht"):   # ohne Patch
            self.laufen(p, "@file:x")
        r = patche(p)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(p.read_text(encoding="utf-8").count("NuOrb-Patch"), 1)
        self.assertEqual(vars(self.laufen(p, "@file:x")), {"message": "@file:x", "original_message": "@file:x"})
        self.assertNotEqual(patche(p).returncode, 0)                         # nie doppelt

    def test_abbruch_ohne_aenderung(self):
        andere = AUSSCHNITT.replace("preprocess_context_references_async", "andere")
        faelle = {"keine Stelle": VOR, "zwei Stellen": VOR + AUSSCHNITT + NACH + AUSSCHNITT + NACH,
                  "zweite Stelle in anderer Funktion": VOR + AUSSCHNITT + NACH + andere + NACH,
                  "Stelle nur in anderer Funktion": VOR + andere + NACH,
                  "Funktion geändert, Stelle in anderer Funktion": VOR + AUSSCHNITT.replace("if not refs", "if refs == []")
                  + NACH + andere + NACH,
                  "geänderte Zeile": VOR + AUSSCHNITT.replace("plugins=plugins", "plugins=True") + NACH,
                  "danach kein gültiges Python": VOR + AUSSCHNITT + "  kaputt(\n"}
        for name, text in faelle.items():
            with self.subTest(name):
                p = self.datei(text)
                r = patche(p)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(p.read_text(encoding="utf-8"), text)
                if "Python" not in name:
                    self.assertIn("refusing to build", r.stderr)

    def test_dockerfile_wendet_ihn_an(self):
        d = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        ziel = "/opt/hermes/agent/context_references.py"
        for teil in ("COPY patches/hermes_no_context_references.py /tmp/hermes_no_context_references.py",
                     f"RUN /opt/hermes/.venv/bin/python /tmp/hermes_no_context_references.py {ziel}", f"-m py_compile {ziel}",
                     "/opt/hermes/agent/__pycache__/context_references.*.pyc"):
            self.assertEqual(d.count(teil), 1, teil)
        label = next(z for z in d.splitlines() if "org.nuorb.hermes.modified=" in z)
        for text in (label, (DOCKER / "licenses/THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")):
            self.assertIn("agent/context_references.py", text)
            self.assertIn("/usr/share/doc/nuorb/patches/hermes_no_context_references.py", text)


@unittest.skipUnless(HERMES.is_file(), "Hermes-Quelltext liegt hier nicht (nur lokal)")
class EchteDatei(Basis):
    def setUp(self):
        super().setUp()
        self.mod, self.arbeit = self.dir / "mod", self.dir / "arbeit"
        self.arbeit.mkdir()
        (self.arbeit / "geheim.txt").write_text(MARKE + "\n", encoding="utf-8")
        for name, text in ERSATZ.items():
            p = self.mod / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        self.ziel = self.mod / "agent/context_references.py"
        self.ziel.write_bytes(HERMES.read_bytes())

    def lauf(self, art):
        return subprocess.run([sys.executable, "-I", "-B", "-c", LAUF, str(self.mod), str(self.arbeit), art],
                              capture_output=True, text=True, timeout=60)

    def test_vorher_liest_nachher_nichts(self):
        r = self.lauf("offen")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(MARKE, r.stdout)                # ungepatcht: Inhalt der Datei im Text
        self.assertIn("expanded True", r.stdout)
        self.assertNotEqual(self.lauf("zu").returncode, 0)
        p = patche(self.ziel)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = self.lauf("offen")
        self.assertEqual((r.returncode, r.stdout), (0, "Lies @file:geheim.txt bitte\nexpanded False\n"), r.stderr)
        r = self.lauf("zu")
        self.assertEqual((r.returncode, r.stdout), (0, "unaufgeloest\n"), r.stderr)

    def test_ausschnitt_stammt_aus_der_datei(self):
        self.assertEqual(HERMES.read_text(encoding="utf-8").count(AUSSCHNITT), 1)


if __name__ == "__main__":
    unittest.main()
