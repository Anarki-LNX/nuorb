"""PK6: Projektregister (nuorb_projects.py). Läuft ohne Rechte und ohne Docker: Traversal, Symlinks, Austausch
zwischen Prüfung und Nutzung, Mount-Grenze (st_dev per Mock), manipulierte Registerdatei, Entfernen ohne Löschen,
Remote-Workspaces nur mit Host-Schlüssel."""
from __future__ import annotations

import base64
import json
import os
import re
import stat
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _lade import APP, lade, temp_ordner

T = temp_ordner("projects")
pj = lade("nuorb_projects_test", APP / "nuorb_projects.py", {})

ED = base64.b64encode(b"\0\0\0\x0bssh-ed25519" + b"\0\0\0\x20" + bytes(range(32))).decode()
HOSTKEY = f"nas.example ssh-ed25519 {ED} kommentar"
FP = pj.host_key_fingerprint(f"ssh-ed25519 {ED}")
_n = [0]


def umgebung() -> tuple[Any, Path, Path]:   # Any: pj kommt aus lade(), kein statischer Typ
    """Frischer Zustandsordner und Workspace-Wurzel je Test."""
    _n[0] += 1
    d = T / f"t{_n[0]}"
    (d / "state").mkdir(parents=True, mode=0o700)
    (d / "ws").mkdir()
    (d / "draussen").mkdir()
    (d / "draussen" / "geheim.txt").write_text("NICHT ANFASSEN")
    return pj.Registry(d / "state", local_root=str(d / "ws"), sandbox_root=""), d / "ws", d


def regdatei(d: Path) -> Path:
    return d / "state" / "projects" / "registry.json"


class Lexikalisch(unittest.TestCase):
    def test_traversal_und_absolute_pfade(self):
        for p in ("../x", "a/../b", "..", ".", "./a", "/etc", "/", "~/x", "", "a//b", "a/", "a\\b", "a\x00b",
                  "a\nb", "/".join(["d"] * 17), "x" * 256):
            with self.subTest(p=p), self.assertRaises(pj.ProjectError):
                pj.check_relpath(p)
        self.assertEqual(pj.check_relpath("a/b-c/d.e"), "a/b-c/d.e")

    def test_create_lehnt_traversal_ab_ohne_dateien_anzulegen(self):
        reg, ws, d = umgebung()
        for p in ("../draussen", "/etc", str(d / "draussen"), "a/../../draussen"):
            with self.subTest(p=p), self.assertRaises(pj.ProjectError):
                reg.create("X", "local", p)
        self.assertEqual(list(ws.iterdir()), [])
        self.assertEqual(reg.list(), [])

    def test_git_remote(self):
        for ok in ("https://github.com/a/b.git", "ssh://git@github.com/a/b", "git@github.com:a/b.git",
                   "ssh://git@[2001:db8::1]:2222/x", "https://git.example:8443/x"):
            self.assertEqual(pj.check_git_remote(ok), ok)
        for bad in ("-uhack", "ext::sh -c x", "file:///etc", "https://user:pw@github.com/x", "https://tok@github.com/x",
                    "git@-oProxy=x:y", "ftp://x/y", "https://github.com:99999/x", "/srv/repo", "a b"):
            with self.subTest(bad=bad), self.assertRaises(pj.ProjectError):
                pj.check_git_remote(bad)


class Dateisystem(unittest.TestCase):
    def test_leer_anlegen_und_aus_vorhandenem(self):
        reg, ws, _ = umgebung()
        p = reg.create("Neu", "local", "neu")
        self.assertTrue((ws / "neu").is_dir())
        self.assertEqual(p["ino"], (ws / "neu").stat().st_ino)
        with self.assertRaises(pj.ProjectError):      # vorhandener Ordner wird nicht still übernommen
            reg.create("Neu2", "local", "neu2x/../neu")
        (ws / "alt" / "sub").mkdir(parents=True)
        q = reg.create("Alt", "local", "alt/sub", existing=True)
        self.assertEqual(q["path"], "alt/sub")
        (ws / "da").mkdir()
        with self.assertRaises(pj.ProjectError):
            reg.create("Da", "local", "da")            # leer anlegen, gibt es schon
        with self.assertRaises(pj.ProjectError):
            reg.create("Fehlt", "local", "fehlt", existing=True)
        with self.assertRaises(pj.ProjectError):
            reg.create("Eltern fehlt", "local", "x/y")
        self.assertFalse((ws / "x").exists())

    def test_symlink_in_elternkomponente(self):
        reg, ws, d = umgebung()
        (ws / "echt" / "p").mkdir(parents=True)
        (ws / "link").symlink_to(ws / "echt")
        (ws / "raus").symlink_to(d / "draussen")
        for p in ("link/p", "raus", "link/neu"):
            with self.subTest(p=p), self.assertRaises(pj.UnsafeWorkspace):
                reg.create(p.replace("/", "-"), "local", p, existing=p != "link/neu")
        self.assertFalse((ws / "echt" / "neu").exists())
        self.assertEqual(reg.list(), [])

    def test_symlink_als_wurzel(self):
        _, ws, d = umgebung()
        (d / "wslink").symlink_to(ws)
        (ws / "p").mkdir()
        reg = pj.Registry(d / "state", local_root=str(d / "wslink"))
        with self.assertRaises(OSError):
            reg.create("P", "local", "p", existing=True)

    def test_datei_fifo_geraet(self):
        reg, ws, _ = umgebung()
        (ws / "datei").write_text("x")
        os.mkfifo(ws / "fifo")
        for p in ("datei", "fifo", "datei/x"):
            with self.subTest(p=p), self.assertRaises(pj.UnsafeWorkspace):
                reg.create(p.replace("/", "-"), "local", p, existing=True)
        if os.path.exists("/dev/null") and not os.path.islink("/dev") and os.path.isdir("/dev"):
            dev = pj.Registry(reg.state_dir, local_root="/dev")
            with self.assertRaises(pj.UnsafeWorkspace):
                dev.create("Gerät", "local", "null", existing=True)

    def test_symlink_tausch_zwischen_pruefung_und_nutzung(self):
        reg, ws, d = umgebung()
        p = reg.create("P", "local", "proj")
        fd = reg.open_project(p["id"])               # geprüft, Deskriptor gehalten
        try:
            os.rename(ws / "proj", ws / "weg")       # Angreifer tauscht den Namen gegen einen Symlink nach draußen
            (ws / "proj").symlink_to(d / "draussen")
            # Nutzung über den Deskriptor trifft weiter den geprüften Ordner, nicht das Ziel des Symlinks
            wfd = os.open("neu.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            os.close(wfd)
        finally:
            os.close(fd)
        self.assertTrue((ws / "weg" / "neu.txt").exists())
        self.assertFalse((d / "draussen" / "neu.txt").exists())
        with self.assertRaises(pj.UnsafeWorkspace):  # erneutes Öffnen: Symlink erkannt
            reg.open_project(p["id"])
        det = reg.details(p["id"])
        self.assertFalse(det["verified"])
        self.assertIn("Symlink", det["error"])

    def test_ordner_tausch_wird_erkannt(self):
        reg, ws, _ = umgebung()
        p = reg.create("P", "local", "proj")
        os.rename(ws / "proj", ws / "alt")
        (ws / "proj").mkdir()                        # anderer echter Ordner unter dem Namen
        with self.assertRaises(pj.ProjectMoved):
            reg.open_project(p["id"])
        reg.rebind(p["id"])                          # nur bewusst
        os.close(reg.open_project(p["id"]))

    def test_mount_grenze_st_dev(self):
        reg, ws, _ = umgebung()
        (ws / "mnt" / "p").mkdir(parents=True)
        ziel = (ws / "mnt").stat().st_ino
        echt = os.fstat

        def falsch(fd):
            st = echt(fd)
            if st.st_ino == ziel:
                t = list(st[:10])
                t[stat.ST_DEV] = st.st_dev + 1
                return os.stat_result(t)
            return st
        with mock.patch.object(pj, "_fstat", falsch):
            for p in ("mnt", "mnt/p"):
                with self.subTest(p=p), self.assertRaises(pj.UnsafeWorkspace) as cm:
                    reg.create(p.replace("/", "-"), "local", p, existing=True)
                self.assertIn("Mount", str(cm.exception))
        self.assertEqual(reg.list(), [])

    def test_mount_grenze_mnt_id(self):
        reg, ws, _ = umgebung()
        (ws / "bind").mkdir()
        ziel = (ws / "bind").stat().st_ino
        echt = pj._mnt_id
        with mock.patch.object(pj, "_mnt_id", lambda fd: 4242 if os.fstat(fd).st_ino == ziel else echt(fd) or 1):
            with self.assertRaises(pj.UnsafeWorkspace):
                reg.create("B", "local", "bind", existing=True)

    def test_details_begrenzt_ohne_symlinks(self):
        reg, ws, d = umgebung()
        (ws / "p" / "a" / "b").mkdir(parents=True)
        (ws / "p" / "f1").write_bytes(b"12345")
        (ws / "p" / "a" / "f2").write_bytes(b"123")
        (ws / "p" / "a" / "b" / "f3").write_bytes(b"1")
        (ws / "p" / "raus").symlink_to(d / "draussen")
        (ws / "p" / "rausdatei").symlink_to(d / "draussen" / "geheim.txt")
        p = reg.create("P", "local", "p", existing=True)
        s = reg.details(p["id"])["stats"]
        self.assertEqual((s["files"], s["dirs"], s["bytes"], s["symlinks"], s["truncated"]), (3, 2, 9, 2, False))
        self.assertTrue(reg.details(p["id"], max_entries=2)["stats"]["truncated"])
        self.assertTrue(reg.details(p["id"], max_depth=0)["stats"]["truncated"])
        ziel = (ws / "p" / "a").stat().st_ino
        echt = os.fstat

        def falsch(fd):
            st = echt(fd)
            if st.st_ino == ziel:
                t = list(st[:10])
                t[stat.ST_DEV] = st.st_dev + 1
                return os.stat_result(t)
            return st
        with mock.patch.object(pj, "_fstat", falsch):
            s = reg.details(p["id"])["stats"]
        self.assertEqual((s["mounts"], s["files"]), (1, 1))


class Register(unittest.TestCase):
    def test_umbenennen_archivieren_liste(self):
        reg, ws, _ = umgebung()
        a = reg.create("Alpha", "local", "a", git_remote="git@github.com:x/a.git", model="ollama/qwen3:8b",
                       profile="coding")
        b = reg.create("Beta", "local", "b")
        with self.assertRaises(pj.ProjectError):
            reg.create("alpha", "local", "c")        # Name doppelt (ohne Groß/klein)
        with self.assertRaises(pj.ProjectError):
            reg.create("Gamma", "local", "a/innen")   # Überschneidung mit a
        with self.assertRaises(pj.ProjectError):
            reg.rename(b["id"], "ALPHA")
        reg.rename(a["id"], "Alpha 2")
        self.assertTrue((ws / "a").is_dir())         # Umbenennen ändert den Ordner nicht
        reg.archive(b["id"])
        self.assertEqual([p["name"] for p in reg.list()], ["Alpha 2", "Beta"])
        self.assertEqual([p["name"] for p in reg.list(include_archived=False)], ["Alpha 2"])
        reg.update(a["id"], model=None, description="Testprojekt")
        with self.assertRaises(pj.ProjectError):
            reg.update(a["id"], path="../x")
        self.assertEqual(reg.get(a["id"])["description"], "Testprojekt")

    def test_registerdatei_rechte(self):
        reg, _, d = umgebung()
        reg.create("P", "local", "p")
        self.assertEqual(stat.S_IMODE(regdatei(d).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(regdatei(d).parent.stat().st_mode), 0o700)
        data = json.loads(regdatei(d).read_text())
        self.assertEqual(data["schema"], pj.SCHEMA)
        self.assertEqual([x.name for x in regdatei(d).parent.iterdir()], ["registry.json"])  # keine Zwischendatei

    def test_entfernen_loescht_keine_dateien(self):
        reg, ws, _ = umgebung()
        p = reg.create("P", "local", "p")
        (ws / "p" / ".git").mkdir()
        (ws / "p" / "code.py").write_text("print(1)")
        r = reg.remove(p["id"])
        self.assertTrue(r["files_kept"])
        self.assertEqual(reg.list(), [])
        self.assertEqual((ws / "p" / "code.py").read_text(), "print(1)")
        self.assertTrue((ws / "p" / ".git").is_dir())
        q = reg.create("P neu", "local", "p", existing=True)   # wieder aufnehmbar
        self.assertEqual(q["path"], "p")

    def test_quelltext_ohne_loeschbefehle(self):
        """Kein Lösch- oder Umbenennungsaufruf im Modul (AST, Kommentare zählen nicht)."""
        import ast
        baum = ast.parse((APP / "nuorb_projects.py").read_text())
        # Aufrufe auf os/fs/shutil/Path (Registry.remove/rename sind eigene Methoden und tragen nur aus)
        modul = {f"{n.value.id}.{n.attr}" for n in ast.walk(baum)
                 if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        namen = {n.id for n in ast.walk(baum) if isinstance(n, ast.Name)}
        for verboten in ("unlink", "rmdir", "remove", "removedirs", "rename", "renames", "replace", "rmtree",
                         "remove_tree_at", "truncate", "ftruncate"):
            for m in ("os", "fs", "shutil", "Path"):
                self.assertNotIn(f"{m}.{verboten}", modul, verboten)
        self.assertNotIn("shutil", namen)
        # Methoden auf Pfadobjekten (x.unlink(), x.rmdir()) kommen gar nicht vor
        attrs = {n.attr for n in ast.walk(baum) if isinstance(n, ast.Attribute)}
        for verboten in ("unlink", "rmdir", "rmtree", "remove_tree_at", "removedirs", "truncate", "ftruncate"):
            self.assertNotIn(verboten, attrs, verboten)

    def manipuliert(self, inhalt: bytes | str, modus: int = 0o600) -> None:
        reg, ws, d = umgebung()
        reg.create("Echt", "local", "echt")
        f = regdatei(d)
        if isinstance(inhalt, str):
            inhalt = inhalt.encode()
        f.write_bytes(inhalt)
        os.chmod(f, modus)
        vorher = f.read_bytes()
        for op in (reg.list, lambda: reg.create("Neu", "local", "neu"), reg.remotes,
                   lambda: reg.add_remote("R", "nas.example", "dev", "/srv", HOSTKEY, confirm_fingerprint=FP)):
            with self.assertRaises(pj.RegistryError):
                op()
        self.assertEqual(f.read_bytes(), vorher)     # fail closed: nichts überschrieben
        self.assertFalse((ws / "neu").exists())

    def test_manipuliertes_register(self):
        gut = {"schema": 1, "workspaces": {}, "projects": {}}
        pid = "p_" + "0" * 16
        proj = {"id": pid, "name": "X", "kind": "local", "workspace": "local", "path": "x", "git_remote": None,
                "model": None, "profile": None, "description": "", "created": 1, "archived": False,
                "archived_at": None, "ino": None}
        faelle = {
            "kein JSON": "{kaputt",
            "Liste": "[]",
            "Schema 2": json.dumps(dict(gut, schema=2)),
            "Schema als Text": json.dumps(dict(gut, schema="1")),
            "Schema true": json.dumps(dict(gut, schema=True)),
            "fremder Schlüssel": json.dumps(dict(gut, extra=1)),
            "doppelter Schlüssel": '{"schema": 1, "schema": 1, "workspaces": {}, "projects": {}}',
            "Traversal im Pfad": json.dumps(dict(gut, projects={pid: dict(proj, path="../draussen")})),
            "absoluter Pfad": json.dumps(dict(gut, projects={pid: dict(proj, path="/etc")})),
            "falsche ID": json.dumps(dict(gut, projects={pid: dict(proj, id="p_" + "1" * 16)})),
            "fremdes Feld": json.dumps(dict(gut, projects={pid: dict(proj, cmd="rm -rf /")})),
            "Typ unbekannt": json.dumps(dict(gut, projects={pid: dict(proj, kind="host")})),
            "Workspace falsch": json.dumps(dict(gut, projects={pid: dict(proj, workspace="sandbox")})),
            "Remote fehlt": json.dumps(dict(gut, projects={pid: dict(proj, kind="remote", workspace="r_" + "0" * 16)})),
            "Git-Remote ext": json.dumps(dict(gut, projects={pid: dict(proj, git_remote="ext::sh")})),
            "Überschneidung": json.dumps(dict(gut, projects={pid: proj, "p_" + "2" * 16: dict(
                proj, id="p_" + "2" * 16, name="Y", path="x/y")})),
            "Remote ohne Schlüssel": json.dumps(dict(gut, workspaces={"r_" + "0" * 16: {
                "id": "r_" + "0" * 16, "name": "R", "host": "nas", "port": 22, "user": "dev", "root": "/srv",
                "host_key": "", "created": 1}})),
            "zu groß": json.dumps(dict(gut)) + " " * (pj.MAX_REG + 1),
            "UTF-8 kaputt": b"\xff\xfe",
        }
        for name, inhalt in faelle.items():
            with self.subTest(fall=name):
                self.manipuliert(inhalt)

    def test_register_modus_und_symlink(self):
        with self.subTest("0644"):
            self.manipuliert(json.dumps({"schema": 1, "workspaces": {}, "projects": {}}), 0o644)
        reg, _, d = umgebung()
        reg.create("P", "local", "p")
        f = regdatei(d)
        fremd = d / "draussen" / "fremd.json"
        fremd.write_text(json.dumps({"schema": 1, "workspaces": {}, "projects": {}}))
        os.chmod(fremd, 0o600)
        f.unlink()
        f.symlink_to(fremd)
        with self.assertRaises(pj.RegistryError):
            reg.list()
        with self.subTest("Hardlink"):
            f.unlink()
            os.link(fremd, f)
            with self.assertRaises(pj.RegistryError):
                reg.list()

    def test_registerordner_symlink_oder_offen(self):
        reg, _, d = umgebung()
        (d / "draussen" / "projects").mkdir(mode=0o700)
        (d / "state" / "projects").symlink_to(d / "draussen" / "projects")
        with self.assertRaises(pj.RegistryError):
            reg.create("P", "local", "p")
        with self.assertRaises(pj.RegistryError):
            reg.list()
        reg2, _, d2 = umgebung()
        reg2.create("P", "local", "p")
        os.chmod(d2 / "state" / "projects", 0o755)
        with self.assertRaises(pj.RegistryError):
            reg2.list()
        with self.assertRaises(pj.RegistryError):       # Schreiben repariert den Modus nicht still
            reg2.create("Q", "local", "q")
        self.assertEqual(stat.S_IMODE((d2 / "state" / "projects").stat().st_mode), 0o755)


class Remote(unittest.TestCase):
    def test_ohne_host_schluessel_abgelehnt(self):
        reg, _, d = umgebung()
        for key in ("", None, "   ", "ssh-ed25519", "ssh-ed25519 !!!kaputt", "ssh-dss " + ED,
                    "@cert-authority *.example " + HOSTKEY.split(" ", 1)[1], "ssh-rsa " + ED,
                    "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0").decode(),
                    HOSTKEY + "\nzweite " + HOSTKEY):
            with self.subTest(key=key), self.assertRaises(pj.ProjectError):
                reg.add_remote("NAS", "nas.example", "dev", "/srv/code", key, confirm_fingerprint=FP)
        self.assertEqual(reg.remotes(), [])
        self.assertFalse(regdatei(d).exists() and json.loads(regdatei(d).read_text())["workspaces"])

    def test_remote_datenmodell(self):
        reg, _, _ = umgebung()
        for bad in ({"host": "-oProxyCommand=x"}, {"host": "a b"}, {"user": "Root;id"}, {"root": "srv"},
                    {"root": "/srv/../etc"}, {"root": "/"}, {"port": 0}, {"port": "22"}):
            args = dict(name="NAS", host="nas.example", user="dev", root="/srv/code", host_key=HOSTKEY)
            args.update(bad)
            with self.subTest(bad=bad), self.assertRaises(pj.ProjectError):
                reg.add_remote(**args, confirm_fingerprint=FP)
        w = reg.add_remote("NAS", "192.168.1.50", "dev", "/srv/code", HOSTKEY, port=2222, confirm_fingerprint=FP)
        self.assertEqual(w["host_key"], f"ssh-ed25519 {ED}")      # Hosts und Kommentar entfernt
        self.assertTrue(re.match(r"^SHA256:[A-Za-z0-9+/]{43}$", w["fingerprint"]))
        self.assertEqual(pj.known_hosts_line(w), f"[192.168.1.50]:2222 ssh-ed25519 {ED}")
        with self.assertRaises(pj.ProjectError):
            reg.create("R", "remote", "app")                    # ohne Workspace
        with self.assertRaises(pj.ProjectError):
            reg.create("R", "remote", "app", workspace="r_" + "f" * 16)
        p = reg.create("R", "remote", "app", workspace=w["id"])
        self.assertIsNone(p["ino"])
        det = reg.details(p["id"])
        self.assertEqual(det["remote"]["fingerprint"], w["fingerprint"])
        self.assertIsNone(det["stats"])
        with self.assertRaises(pj.ProjectError):
            reg.create("R2", "remote", "../x", workspace=w["id"])
        with self.assertRaises(pj.ProjectError):
            reg.remove_remote(w["id"])                         # noch genutzt
        reg.remove(p["id"])
        reg.remove_remote(w["id"])
        self.assertEqual(reg.remotes(), [])

    def test_sandbox_ohne_wurzel_nur_lexikalisch(self):
        reg, _, _ = umgebung()
        p = reg.create("S", "sandbox", "proj")
        self.assertIsNone(p["ino"])
        self.assertFalse(reg.details(p["id"])["verified"])
        with self.assertRaises(pj.ProjectError):
            reg.create("S2", "sandbox", "../x")


def mit_sandbox() -> tuple[Any, Path, Path]:
    """Wie umgebung(), dazu eine Sandbox-Wurzel (im Image nur lesend eingehängt: hier 0555)."""
    reg, ws, d = umgebung()
    sb = d / "sandbox-work"
    sb.mkdir()
    return pj.Registry(d / "state", local_root=str(ws), sandbox_root=str(sb)), sb, d


class SandboxLesend(unittest.TestCase):
    def test_standard_ist_sandbox_und_pending(self):
        reg, sb, _ = mit_sandbox()
        os.chmod(sb, 0o555)
        try:
            p = pj.api(reg, "create", {"name": "S", "path": "app"})["project"]
            self.assertEqual(p["kind"], "sandbox")
            self.assertTrue(p["pending"])
            self.assertEqual(p["coding"], f"#coding/{p['id']}")
            self.assertFalse((sb / "app").exists())          # NuOrb legt in der Sandbox nichts an
            det = reg.details(p["id"])
            self.assertEqual(det["hint"], "wird beim ersten Lauf angelegt")
            self.assertFalse(det["verified"])
        finally:
            os.chmod(sb, 0o755)
        (sb / "app").mkdir()                                  # legt später der Coding-Agent als coder an
        (sb / "app" / "main.py").write_text("x = 1\n")
        det = reg.details(p["id"])
        self.assertTrue(det["verified"])
        self.assertFalse(det["pending"])
        self.assertEqual(det["stats"]["files"], 1)
        self.assertEqual(reg.get(p["id"])["ino"], (sb / "app").stat().st_ino)   # ab jetzt festgehalten
        os.rename(sb / "app", sb / "alt")
        (sb / "app").mkdir()
        with self.assertRaises(pj.ProjectMoved):
            reg.open_project(p["id"])

    def test_sandbox_vorhanden_und_doppelt(self):
        reg, sb, d = mit_sandbox()
        (sb / "da").mkdir()
        (sb / "link").symlink_to(d / "draussen")
        p = reg.create("Da", "sandbox", "da", existing=True)
        self.assertFalse(p["pending"])
        with self.assertRaises(pj.ProjectError):
            reg.create("Neu", "sandbox", "da/x2/../y")
        reg2, sb2, _ = mit_sandbox()
        (sb2 / "da").mkdir()
        with self.assertRaises(pj.ProjectError):              # leer anlegen, gibt es aber schon
            reg2.create("Da", "sandbox", "da")
        with self.assertRaises(pj.ProjectError):              # vorhanden verlangt, fehlt
            reg2.create("Fehlt", "sandbox", "fehlt", existing=True)
        with self.assertRaises(pj.UnsafeWorkspace):
            reg.create("Link", "sandbox", "link", existing=True)

    def test_sandbox_nicht_eingehaengt(self):
        _, _, d = umgebung()
        reg = pj.Registry(d / "state", local_root=str(d / "ws"), sandbox_root=str(d / "fehlt"))
        self.assertEqual(reg.root_state(), {"local": {"available": True}, "sandbox": {"available": False}})
        p = reg.create("S", "sandbox", "x")
        self.assertTrue(p["pending"])
        with self.assertRaises(pj.ProjectError):
            reg.create("S2", "sandbox", "y", existing=True)


class RemoteEingaben(unittest.TestCase):
    """Fund aus M24: $ passt auch vor einem Zeilenumbruch am Ende, so kam er bis in die known_hosts-Zeile."""

    def test_host_umbruch_zone_und_zahlen_abgelehnt(self):
        for h in ("nas\n", "192.168.1.50\n", "fe80::1%eth0", "fe80::1%x\nboese ssh-ed25519 AAAA", "fe80::1% ", "2130706433",
                  "0x7f000001", "0X7F.1", "127.1", "nas.0x1"):
            with self.subTest(host=h), self.assertRaises(pj.ProjectError):
                pj.check_host(h)
        for h, soll in (("NAS.lan", "nas.lan"), ("192.168.1.50", "192.168.1.50"), ("fd00::1", "fd00::1"), ("host1", "host1"), ("nas.4u", "nas.4u")):
            self.assertEqual(pj.check_host(h), soll)

    def test_muster_passen_nur_auf_den_ganzen_text(self):
        src = (APP / "nuorb_projects.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"_(TOKEN|USER|HOST|ID_R|ID_P|SCP)\.match\(")
        self.assertIsNone(pj._USER.fullmatch("diag\n"))

    def test_ecdsa_ohne_oder_mit_falschen_schluesseldaten(self):
        def s(b):
            return len(b).to_bytes(4, "big") + b

        def zeile(typ, *teile):
            return f"{typ} {base64.b64encode(s(typ.encode()) + b''.join(teile)).decode()}"
        for kurve, n in (("nistp256", 65), ("nistp384", 97), ("nistp521", 133)):
            typ, k = f"ecdsa-sha2-{kurve}", kurve.encode()
            self.assertEqual(pj.parse_host_key(zeile(typ, s(k), s(b"\x04" + b"x" * (n - 1))))[0], typ)
            for teile in ((), (s(k),), (s(k), s(b"")), (s(b"nistp999"), s(b"\x04" + b"x" * (n - 1))),
                          (s(k), s(b"\x02" + b"x" * (n - 1))), (s(k), s(b"\x04" + b"x" * n)), (s(k), s(b"\x04" + b"x" * (n - 1)), b"!")):
                with self.subTest(kurve=kurve, teile=[len(t) for t in teile]), self.assertRaises(pj.ProjectError):
                    pj.parse_host_key(zeile(typ, *teile))


class RemoteZweistufig(unittest.TestCase):
    def test_vorschau_dann_bestaetigen(self):
        reg, _, d = umgebung()
        b = {"name": "NAS", "host": "nas.example", "user": "dev", "root": "/srv/code", "host_key": HOSTKEY}
        pv = pj.api(reg, "remote_preview", dict(b))["preview"]
        self.assertEqual(pv["fingerprint"], FP)
        self.assertEqual(pv["known_hosts"], f"nas.example ssh-ed25519 {ED}")
        self.assertEqual(reg.remotes(), [])                   # Vorschau speichert nichts
        for falsch in (None, "", "SHA256:falsch", FP.lower()):
            with self.subTest(falsch=falsch), self.assertRaises(pj.ProjectError):
                pj.api(reg, "remote_add", dict(b, confirm_fingerprint=falsch))
        self.assertEqual(reg.remotes(), [])
        w = pj.api(reg, "remote_add", dict(b, confirm_fingerprint=FP))["remote"]
        kh = Path(reg.known_hosts_path(w["id"]))
        self.assertEqual(kh.read_text(), f"nas.example ssh-ed25519 {ED}\n")
        self.assertEqual(stat.S_IMODE(kh.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(kh.parent.stat().st_mode), 0o700)
        self.assertTrue(str(kh).startswith(str(d / "state")))   # im eigenen Zustand, nicht unter /opt/data
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "remote_remove", {}, w["id"])         # ohne confirm
        pj.api(reg, "remote_remove", {"confirm": True}, w["id"])
        self.assertEqual(reg.remotes(), [])
        self.assertTrue(kh.exists())                          # nichts gelöscht
        with self.assertRaises(pj.ProjectError):
            reg.known_hosts_path("../x")

    def test_known_hosts_ordner_symlink(self):
        reg, _, d = umgebung()
        reg.list()
        (d / "state" / "projects").mkdir(mode=0o700)
        (d / "state" / "projects" / "known_hosts").symlink_to(d / "draussen")
        with self.assertRaises(pj.RegistryError):
            reg.add_remote("NAS", "nas.example", "dev", "/srv", HOSTKEY, confirm_fingerprint=FP)
        self.assertEqual(reg.remotes(), [])
        self.assertEqual(sorted(x.name for x in (d / "draussen").iterdir()), ["geheim.txt"])


class PanelApi(unittest.TestCase):
    def test_bestaetigung_fuer_remove_und_rebind(self):
        reg, ws, _ = umgebung()
        p = pj.api(reg, "create", {"name": "L", "kind": "local", "path": "l"})["project"]
        for op in ("remove", "rebind"):
            for body in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
                with self.subTest(op=op, body=body), self.assertRaises(pj.ProjectError):
                    pj.api(reg, op, body, p["id"])
        self.assertEqual(len(reg.list()), 1)
        pj.api(reg, "rebind", {"confirm": True}, p["id"])
        r = pj.api(reg, "remove", {"confirm": True}, p["id"])
        self.assertTrue(r["files_kept"])
        self.assertTrue((ws / "l").is_dir())

    def test_felder_und_ids(self):
        reg, _, _ = umgebung()
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "create", {"name": "X", "kind": "local", "path": "x", "ino": 1})   # unbekanntes Feld
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "create", {"name": "X", "kind": "local", "path": "x", "existing": "ja"})
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "create", ["kein", "objekt"])
        for ref in (None, "../x", "p_123", "r_" + "0" * 16):
            with self.subTest(ref=ref), self.assertRaises(pj.ProjectError):
                pj.api(reg, "get", {}, ref)
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "remote_remove", {"confirm": True}, "p_" + "0" * 16)
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "gibtsnicht", {}, "p_" + "0" * 16)
        p = pj.api(reg, "create", {"name": "X", "kind": "local", "path": "x"})["project"]
        with self.assertRaises(pj.ProjectError):
            pj.api(reg, "update", {"path": "../y"}, p["id"])
        self.assertEqual(pj.api(reg, "rename", {"name": "Y"}, p["id"])["project"]["name"], "Y")
        self.assertTrue(pj.api(reg, "archive", {"archived": True}, p["id"])["project"]["archived"])
        o = pj.api(reg, "overview")
        self.assertEqual(o["default_kind"], "sandbox")
        self.assertEqual([x["name"] for x in o["projects"]], ["Y"])
        self.assertTrue(pj.api(reg, "get", {}, p["id"])["project"]["verified"])


class Layout(unittest.TestCase):
    """nuorb_fsops legt projects/, projects/known_hosts/ und die lokale Workspace-Wurzel an (nuorb 0700)."""

    def test_layout_enthaelt_projektordner(self):
        fs = lade("nuorb_fsops_pk6", APP / "nuorb_fsops.py", {})
        U, G = os.getuid(), os.getgid()
        ids = fs.Ids(U, G, U, G, U, G, U, G)
        rows = {r[0]: r[1:] for r in fs.layout_dirs(ids) + fs.workspace_dirs(ids)}
        for rel in ("nuorb/projects", "nuorb/projects/known_hosts", "workspace"):
            self.assertIn(rel, rows)
            self.assertEqual(rows[rel][2], 0o700)
        _, _, d = umgebung()
        st = d / "zustand"
        st.mkdir()
        base = os.open(str(st), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fs.ensure_layout(base, ids)
        finally:
            os.close(base)
        for rel in ("nuorb/projects", "nuorb/projects/known_hosts", "workspace"):
            self.assertEqual(stat.S_IMODE((st / rel).stat().st_mode), 0o700, rel)
        reg = pj.Registry(st / "nuorb", local_root=str(st / "workspace"), sandbox_root="")
        p = reg.create("L", "local", "l")
        self.assertTrue((st / "workspace" / "l").is_dir())
        self.assertFalse(p["pending"])
        self.assertTrue(pj.LOCAL_ROOT.endswith("/workspace"))
        self.assertEqual(pj.SANDBOX_ROOT, os.environ.get("NUORB_SANDBOX_WORKSPACE", "/opt/nuorb-sbx/work"))


if __name__ == "__main__":
    unittest.main()
