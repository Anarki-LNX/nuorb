"""Getrennte Benutzer (v0.7.4, v0.7.8): Zuordnung der Pfade und Rechte-Erwartungen. Ab v0.7.8 liegt der NuOrb-Bereich im
eigenen Volume (nicht mehr unter /opt/data), nuorb schreibt nie mehr im Bereich von hermes und chownt nichts.
Das Verhalten im Image prüft docker/tools/sec-e2e-files.sh, hier laufen die Tests ohne Rechte."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from _lade import APP, DOCKER, lade, temp_ordner

T = temp_ordner("users")
jc = lade("nuorb_common_users_test", APP / "nuorb_common.py", {"HERMES_HOME": str(T), "NUORB_MODELS": str(T / "models")})
fs = lade("nuorb_fsops_users_test", APP / "nuorb_fsops.py", {})


class Bereiche(unittest.TestCase):
    def test_nuorb_bereich_nicht_unter_hermes(self):
        self.assertNotIn(jc.DATA, jc.J.parents)
        self.assertNotIn(jc.DATA, jc.HERMES_AREA.parents)
        self.assertNotIn(jc.DATA, jc.POLICY_RULES.parents)

    def test_geheimnisse_gehoeren_zum_nuorb_bereich(self):
        for rel in ("admin/auth.json", "admin/sessions.json", "certs/nuorb-ca.key", "certs/server.key", "config/devices.json",
                    "config/internal.token", "config/mcp.token", "config/weather.env", "logs/admin/current", "config"):
            self.assertTrue(jc.in_nuorb_area(jc.J / rel), rel)

    def test_von_hermes_geschriebenes_ausserhalb_des_nuorb_bereichs(self):
        self.assertEqual(jc.MODELS_STATUS.parent, jc.HERMES_AREA)
        for p in (jc.MODELS_STATUS, jc.HERMES_AREA / "logs/stt/current", jc.POLICY_LOG):
            self.assertFalse(jc.in_nuorb_area(p), p)

    def test_bereich_von_hermes_ausserhalb(self):
        for p in (T / "config.yaml", T / ".env", T / "SOUL.md", T / "memories/MEMORY.md", T / "skills/x/SKILL.md",
                  T / "smarthome.env", Path("/etc/passwd")):
            self.assertFalse(jc.in_nuorb_area(p), p)

    def test_nicht_auf_umwegen_hinein(self):
        self.assertFalse(jc.in_nuorb_area(jc.J / ".." / "hermes" / "x"))
        self.assertTrue(jc.in_nuorb_area(jc.J / "logs" / ".." / "admin" / "auth.json"))

    def test_lesedateien_fuer_hermes(self):
        self.assertEqual(set(jc.HERMES_READS), {"mcp.token", "weather.json", "weather.env", "ui.json", "tools.json"})
        self.assertEqual(set(jc.HERMES_READS), set(fs.HERMES_READS))


class Layout(unittest.TestCase):
    """Erwartete Besitzer und Rechte im Zustands-Volume (nuorb_fsops.layout_dirs)."""

    def setUp(self):
        self.ids = fs.Ids(0, 0, 10010, 10010, 10000, 10000, 10011, 10011)
        self.d = {rel: (uid, gid, mode) for rel, uid, gid, mode in fs.layout_dirs(self.ids)}

    def test_hermes_kann_nichts_umbenennen(self):
        # Ordner direkt unter dem Volume (root 0755): keiner gehört hermes außer seinem eigenen Bereich
        for rel, (uid, gid, mode) in self.d.items():
            if rel == "hermes":
                continue
            self.assertNotEqual(uid, self.ids.hermes, rel)
            writable_for_group = mode & 0o020 and gid == self.ids.hermes_g
            self.assertFalse(writable_for_group, rel)
            self.assertFalse(mode & 0o002, rel)

    def test_geheimnis_ordner_nur_nuorb(self):
        for rel in ("nuorb/admin", "nuorb/certs", "nuorb/ctl", "nuorb/legacy"):
            self.assertEqual(self.d[rel], (self.ids.nuorb, self.ids.nuorb_g, 0o700), rel)

    def test_config_setgid_fuer_lesedateien(self):
        self.assertEqual(self.d["nuorb/config"], (self.ids.nuorb, self.ids.hermes_g, 0o2750))
        self.assertEqual(self.d["nuorb"][2], 0o710)   # hermes darf nur hindurch, nicht auflisten

    def test_policy_fuer_hermes_nicht_schreibbar(self):
        uid, gid, mode = self.d["policy"]
        self.assertEqual(uid, self.ids.nuorb)
        self.assertFalse(mode & 0o022)
        self.assertEqual(self.d["policy/state"], (self.ids.pol, self.ids.nuorb_g, 0o2750))

    def test_policy_benutzer_getrennt(self):
        self.assertNotIn(self.ids.pol, (self.ids.nuorb, self.ids.hermes))
        df = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("useradd --system --uid 10011 --gid nuorbpol", df)
        self.assertNotIn("--groups hermes", df)   # v0.7.8: nuorb nicht mehr in der Gruppe hermes


class OhneTrennung(unittest.TestCase):
    """In Tests und alten Images (kein Benutzer nuorb bzw. nicht als nuorb) ändern die Helfer nichts."""

    def test_nichts_passiert(self):
        self.assertFalse(jc.separated())
        f = T / "x.yaml"
        f.write_text("a: 1\n")
        before = os.stat(f)
        jc.fix_owner(f)
        self.assertEqual(jc.reclaim_hermes_files(T), 0)
        after = os.stat(f)
        self.assertEqual((before.st_uid, before.st_mode), (after.st_uid, after.st_mode))

    def test_fix_owner_ignoriert_pfade_von_hermes(self):
        class Fremd:   # wie nuorb_hfs.HPath: kein pathlib.Path, darf nie angefasst werden
            pass
        jc.fix_owner(Fremd())   # wirft nicht


class ModellZustand(unittest.TestCase):
    """v0.7.4-Fix: ein nicht schreibbarer Zustand darf den Modell-Download nicht abbrechen, und es bleiben keine Reste."""

    def test_schreibfehler_bricht_nicht_ab(self):
        alt = jc.MODELS_STATUS
        sperre = T / "gesperrt"
        sperre.mkdir(exist_ok=True)
        (sperre / "models-status.json").mkdir(exist_ok=True)   # os.replace auf einen Ordner schlägt fehl
        jc.MODELS_STATUS = sperre / "models-status.json"
        try:
            jc.set_models_status(state="loading", item="x")      # darf nicht werfen
        finally:
            jc.MODELS_STATUS = alt
        self.assertEqual([p.name for p in sperre.iterdir()], ["models-status.json"])   # kein .models-status.json.* übrig

    def test_normal_geschrieben(self):
        jc.set_models_status(state="ready", item=None)
        self.assertEqual(jc.models_status()["state"], "ready")


if __name__ == "__main__":
    unittest.main()
