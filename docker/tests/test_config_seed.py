"""Regression aus e2e-i (Image 6f82302): Nach first_run (enger Modus) war /opt/data/config.yaml kein gültiges YAML mehr
(„could not find expected ':'“), Hermes und Guard lasen die Datei nicht, das Gateway startete nicht.

Ursache: PK4 nahm delegation und auxiliary als Abschnitte in CONFIG_ALLOW auf. Hermes' Seed (cli-config.yaml.example,
H:docker/stage2-hook.sh:447) hat einen delegation-Block nur mit Schlüsseln, die nicht auf der Liste stehen, und mit
langen Kommentaren. Der Rückschnitt leerte die ruamel-Abbildung, statt sie zu entfernen; ruamel schreibt eine leere
Abbildung hinter Kommentaren als „{}“ in Spalte 0. Zweiter Fehler dabei: apply_exec_limits hielt plugins von VOR dem
Rückschnitt fest; wurde der Abschnitt entfernt, landete plugins.enabled: [] im Nichts (erst der zweite Start schrieb
es, ohne den Schlüssel nimmt Hermes installierte Plugins auf).

Geprüft mit ruamel genau wie das Panel (yaml_rt), erst mit einem eingebauten Auszug (läuft überall, wo ruamel da ist),
dann mit dem echten Seed, wenn er da ist (/opt/hermes im Image, NUORB_HERMES_SRC oder docker/.work/hermes023-src)."""
from __future__ import annotations

import io
import os
import unittest
from pathlib import Path

from _lade import APP, DOCKER, lade, temp_ordner

T = temp_ordner("seed")
jc = lade("nuorb_common_seed", APP / "nuorb_common.py", {"HERMES_HOME": str(T / "hermes")})
jc.POLICY_MODE = T / "policy" / "mode.json"

try:
    from ruamel.yaml import YAML
    import yaml  # type: ignore[import-untyped]  # types-PyYAML nicht in der CI
except ImportError:   # lokal ohne ruamel (CI und Image haben es)
    YAML = None

# Auszug in der Form des Seeds: Abschnitt nur mit Schlüsseln außerhalb der Liste, lange Kommentare, danach weiter
AUSZUG = """\
model:
  default: x
plugins:
  # Deadline for each Git clone
  clone_timeout_seconds: 300

delegation:
  # Subagents
  max_iterations: 50
  # child_timeout_seconds: 600
  backend: default
  #   profile_routes:
  #     profiles:
  #       - name: coder
display:
  # Use compact banner mode
  compact: false
security:
  allow_lazy_installs: true
"""


def seed_pfad() -> Path | None:
    for p in (os.environ.get("NUORB_HERMES_SRC", "") + "/cli-config.yaml.example", "/opt/hermes/cli-config.yaml.example",
              str(DOCKER / ".work/hermes023-src/hermes/cli-config.yaml.example")):
        if p and Path(p).is_file():
            return Path(p)
    return None


@unittest.skipIf(YAML is None, "ruamel.yaml fehlt")
class SeedDurchFirstRun(unittest.TestCase):
    def rt(self):
        y = YAML()            # wie nuorb-admin/server.py yaml_rt
        y.preserve_quotes = True
        y.width = 4096
        y.indent(mapping=2, sequence=4, offset=2)
        return y

    def runden(self, text: str, n: int = 3) -> list[str]:
        out = []
        y = self.rt()
        for _ in range(n):
            data = y.load(text)
            jc.apply_tools_policy(data, "narrow", [])
            buf = io.StringIO()
            y.dump(data, buf)
            text = buf.getvalue()
            out.append(text)
        return out

    def pruefe(self, texte: list[str]) -> None:
        for i, t in enumerate(texte, 1):
            with self.subTest(runde=i):
                plain = yaml.safe_load(t)                      # vorher: ScannerError „could not find expected ':'“
                self.assertEqual(jc.config_exec_problems(plain, True), [])   # Guard startet
                self.assertEqual(plain["plugins"]["enabled"], [])            # schon beim ERSTEN Lauf
                self.assertIs(plain["security"]["allow_lazy_installs"], False)
        self.assertEqual(texte[1], texte[0], "zweiter Start ändert nichts mehr (idempotent)")
        self.assertEqual(texte[2], texte[1])

    def test_auszug(self):
        texte = self.runden(AUSZUG)
        self.pruefe(texte)
        self.assertNotIn("\n{}", texte[0])
        self.assertNotIn("delegation", yaml.safe_load(texte[0]))   # ganz entfernt, steht unter nuorb_removed
        self.assertIn("delegation.max_iterations", yaml.safe_load(texte[0])["nuorb_removed"])

    def test_echter_seed(self):
        p = seed_pfad()
        if p is None:
            self.skipTest("Hermes-Seed nicht vorhanden")
        self.pruefe(self.runden(p.read_text(encoding="utf-8")))

    def test_routing_werte_bleiben(self):
        texte = self.runden(AUSZUG.replace("  backend: default\n", "  backend: default\n  provider: deepseek\n"
                                                                     "  model: deepseek-chat\n"))
        self.pruefe(texte)
        self.assertEqual(yaml.safe_load(texte[0])["delegation"], {"provider": "deepseek", "model": "deepseek-chat"})


class LeereAbschnitte(unittest.TestCase):
    """Ohne ruamel: der Rückschnitt entfernt einen Abschnitt ganz, wenn alles darin wegfällt."""

    def test_geleerter_abschnitt_faellt_weg(self):
        cfg = {"delegation": {"max_iterations": 5, "backend": "default"}, "display": {}, "model": {"default": "x"}}
        removed = jc.prune_config(cfg)
        self.assertNotIn("delegation", cfg)
        self.assertIn("display", cfg)                   # war schon leer: bleibt, wie es war
        self.assertEqual(set(removed), {"delegation.max_iterations", "delegation.backend"})


if __name__ == "__main__":
    unittest.main()
