#!/usr/bin/env python3
"""NuOrb-Server (Docker): Projektregister für den Coding-Bereich (PK6, ab v0.7.9, noch nicht im Panel).

Was es ist: eine Liste der Coding-Projekte (Name, Typ, Arbeitsordner, Git-Remote, Standard-Modell und -Profil) und
der entfernten Workspaces (nur Datenmodell, keine Verbindung). Gespeichert in NuOrbs Zustandsbereich
(`/opt/nuorb-state/nuorb/projects/registry.json`, Ordner 0700, Datei 0600, nur nuorb), atomar über fsops.write_at.

Regeln (verbindlich, siehe Masterauftrag §15/§16 und docs/ngen/p1/coding-sandbox.md):

  * **Entfernen löscht nie Dateien.** `remove` trägt nur aus dem Register aus. Dieses Modul enthält keinen Aufruf von
    unlink/rmdir/rename auf Projektordnern; das prüft ein Test am Quelltext.
  * **Arbeitsordner nur unter der Workspace-Wurzel.** Im Register steht der Pfad relativ zur Wurzel. Lexikalisch
    abgelehnt: leer, absolut, `.`/`..`, leere Komponenten, Steuerzeichen, Rückstrich, zu lang/zu tief.
    Am Dateisystem (fd-basiert, TOCTOU-sicher): die Wurzel wird mit fsops.open_dir geöffnet (keine Symlinks auf dem
    Weg), danach jede Komponente einzeln mit O_NOFOLLOW|O_DIRECTORY relativ zum Deskriptor der vorigen. Geprüft wird
    am Deskriptor (fstat): Ordner, gleiche Platte wie die Wurzel (st_dev) und gleicher Einhängepunkt (mnt_id aus
    /proc/self/fdinfo, wenn lesbar). Symlinks, Gerätedateien, FIFOs, Dateien und Mount-Grenzen sind Fehler.
    Wer den Ordner nutzt, bekommt den Deskriptor (`open_project`), nicht den Namen; ein späterer Austausch des Namens
    ändert nichts am geöffneten Ordner.
  * **Austausch erkennen.** Beim Anlegen merkt sich das Register die Inode-Nummer des Ordners. Liegt beim Öffnen ein
    anderer Ordner unter dem Namen (umbenannt und ersetzt), ist das ein Fehler (ProjectMoved); `rebind` übernimmt den
    neuen Ordner nur auf ausdrücklichen Aufruf.
  * **Register fail closed.** Datei muss regulär, nicht verlinkt, im Besitz des laufenden Benutzers und 0600 sein,
    höchstens 1 MiB, gültiges JSON ohne doppelte Schlüssel, Schema-Version genau SCHEMA, jeder Eintrag wird mit
    denselben Prüfungen wie beim Anlegen validiert. Jede Abweichung: RegistryError, nichts wird gelesen oder
    überschrieben (kein stilles Zurücksetzen). Schreiben unter flock auf dem Registerordner.
  * **Remote-Workspaces** brauchen einen festen Host-Schlüssel (known_hosts-Eintrag, geprüft: Typ, Base64, Typ im
    Schlüssel gleich dem angegebenen Typ). Ohne Schlüssel kein Eintrag. Keine Verbindung, kein ssh-Aufruf hier.
    Pfade auf dem entfernten Rechner prüft dieses Modul nur lexikalisch.
  * **Sandbox-Workspaces:** Ist die Wurzel im NuOrb-Container eingehängt (NUORB_SANDBOX_WORKSPACE), gelten dieselben
    Prüfungen wie lokal. Sonst nur lexikalisch, im Ergebnis `verified: false` (Prüfung dann in der Sandbox).

Entscheidungen des Leads (PK6-Folge, 2026-11-29):
  Panel
  1. API in admin_main.py unter /api/projects/* (Admin-Anmeldung und CSRF-Kopf X-NuOrb wie alle /api-Routen).
     remove und rebind (und das Austragen eines Remote-Workspaces) verlangen zusätzlich `confirm: true` im Körper.
     Die Logik dazu steht hier in `api()` (lokal testbar), admin_main ruft sie nur auf.
  2. Remote-Workspace zweistufig: `POST /api/projects/remotes/preview` liefert den SHA256-Fingerabdruck, gespeichert
     wird nur mit `confirm_fingerprint` gleich diesem Wert (Registry.add_remote prüft das selbst noch einmal).
  3. Die spätere Coding-Ansicht trägt die Projekt-ID im Hash: #coding/<id> (CODING_HASH). Die Verwaltungsseite
     „Projekte“ (pages/projekte.js) hat den Hash #projekte.
  Sandbox
  1. Phase 1: Sandbox-Projekte sind der Standard (DEFAULT_KIND). „local“ bleibt im Modell. Die lokale Wurzel legt
     nuorb_fsops.init an (nuorb 0700), ebenso projects/ und projects/known_hosts/ (Layout). Abweichung vom Vorschlag
     /opt/nuorb-workspace: das Dateisystem des Images ist schreibgeschützt (compose.yaml read_only), darum liegt die
     Wurzel im Zustands-Volume unter /opt/nuorb-state/workspace (gleiche Platte, eigener Ordner, nuorb 0700).
  2. Das Volume *_sandbox_work ist im NuOrb-Container NUR lesend unter /opt/nuorb-sbx/work eingehängt
     (sandbox/compose.sandbox.yaml; Elternordner im Image root:nuorb 0750, Review Gate D G5). Prüfung und Details gehen damit am Deskriptor (verified: true). Ordner in der
     Sandbox legt später der Coding-Agent über ssh als coder an (PK2); hier entsteht nur der Registereintrag mit dem
     Hinweis „wird beim ersten Lauf angelegt“ (pending). Sobald der Ordner da ist, merkt sich das Register seine Inode.
  3. Rechte für coder auf neu angelegten Ordnern: entfällt vorerst (NuOrb legt in der Sandbox nichts an).
  4. known_hosts je Remote-Workspace schreibt NuOrb in den eigenen Zustand (projects/known_hosts/<id>, nuorb 0600),
     nie unter /opt/data. Nur Datenablage, keine Verbindung. Beim Austragen bleibt die Datei liegen (nichts löschen;
     ungenutzt, die ID wird nicht wiederverwendet).
  5. rebind nach einer Wiederherstellung ist so gewollt; das Panel zeigt dazu einen Hinweis.
"""
from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path
from typing import Any

import nuorb_fsops as fs

SCHEMA = 1
STATE = Path(os.environ["NUORB_STATE"]) if os.environ.get("NUORB_STATE") else \
    Path(os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state")) / "nuorb"
REG_DIR = "projects"
REG_FILE = "registry.json"
KH_DIR = "known_hosts"
_STATE_ROOT = os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state")
LOCAL_ROOT = os.environ.get("NUORB_WORKSPACE_ROOT", _STATE_ROOT + "/workspace")
SANDBOX_ROOT = os.environ.get("NUORB_SANDBOX_WORKSPACE", "/opt/nuorb-sbx/work")
DEFAULT_KIND = "sandbox"
CODING_HASH = "#coding/{id}"

KINDS = ("local", "sandbox", "remote")
MAX_REG = 1 << 20
MAX_PROJECTS = 500
MAX_REMOTES = 50
MAX_PATH = 1024
MAX_COMPONENT = 255
MAX_DEPTH = 16
SCAN_ENTRIES = 50_000          # Details: höchstens so viele Einträge zählen
SCAN_DEPTH = 32
SCAN_SECONDS = 5.0

HOSTKEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa",
                 "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")
PROJECT_KEYS = {"id", "name", "kind", "workspace", "path", "git_remote", "model", "profile", "description",
                "created", "archived", "archived_at", "ino"}
REMOTE_KEYS = {"id", "name", "host", "port", "user", "root", "host_key", "created"}

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_ID_P = re.compile(r"^p_[0-9a-f]{16}$")
_ID_R = re.compile(r"^r_[0-9a-f]{16}$")
_TOKEN = re.compile(r"^[A-Za-z0-9._:/@+-]{1,128}$")
_USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*$")
_SCP = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9.-]+:[A-Za-z0-9_./~-][^\s]*$")

_fstat = os.fstat              # eigener Name, damit Tests die Mount-Grenze simulieren können


class ProjectError(ValueError):
    """Eingabe abgelehnt (Name, Pfad, Remote …). Meldung ist für das Panel gedacht."""


class UnsafeWorkspace(fs.UnsafePath):
    """Projektordner verlässt die Workspace-Wurzel (Symlink, Mount-Grenze, kein Ordner …)."""


class ProjectMoved(UnsafeWorkspace):
    """Unter dem Namen liegt ein anderer Ordner als beim Anlegen (Austausch)."""


class RegistryError(RuntimeError):
    """Registerdatei unlesbar oder manipuliert. Fail closed: keine Operation, nichts überschrieben."""


# ------------------------------------------------------------------ Eingaben prüfen (lexikalisch)
def check_name(name) -> str:
    if not isinstance(name, str):
        raise ProjectError("Name muss Text sein")
    n = " ".join(name.split())
    if not 1 <= len(n) <= 80 or _CTRL.search(n) or "/" in n:
        raise ProjectError("Name: 1 bis 80 Zeichen, keine Steuerzeichen, kein /")
    return n


def check_relpath(path) -> str:
    """Arbeitsordner relativ zur Workspace-Wurzel. Gibt die Komponenten-Form 'a/b/c' zurück."""
    if not isinstance(path, str) or not path:
        raise ProjectError("Arbeitsordner fehlt")
    try:
        size = len(path.encode("utf-8"))
    except UnicodeEncodeError:   # einzelne Surrogate ließen sich im Register nicht speichern
        raise ProjectError("Arbeitsordner: ungültige Zeichen") from None
    if size > MAX_PATH:
        raise ProjectError("Arbeitsordner zu lang")
    if path.startswith("/") or path.startswith("~"):
        raise ProjectError("Arbeitsordner muss relativ zur Workspace-Wurzel sein")
    if _CTRL.search(path) or "\\" in path:
        raise ProjectError("Arbeitsordner: Steuerzeichen oder Rückstrich")
    parts = path.split("/")
    if len(parts) > MAX_DEPTH:
        raise ProjectError("Arbeitsordner zu tief")
    for p in parts:
        if p in ("", ".", ".."):
            raise ProjectError(f"Arbeitsordner: Komponente {p!r} nicht erlaubt")
        if len(p.encode("utf-8", "surrogateescape")) > MAX_COMPONENT:
            raise ProjectError("Arbeitsordner: Komponente zu lang")
    return "/".join(parts)


def check_abs_remote(path) -> str:
    """Wurzel auf dem entfernten Rechner: absolut, ohne . und .., ohne Steuerzeichen (nur lexikalisch)."""
    if not isinstance(path, str) or not path.startswith("/") or len(path) > MAX_PATH:
        raise ProjectError("Remote-Wurzel muss ein absoluter Pfad sein")
    if _CTRL.search(path) or "\\" in path:
        raise ProjectError("Remote-Wurzel: Steuerzeichen oder Rückstrich")
    parts = [p for p in path.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise ProjectError("Remote-Wurzel: / allein, . und .. nicht erlaubt")
    return "/" + "/".join(parts)


def check_token(v, what: str) -> str | None:
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not _TOKEN.fullmatch(v):
        raise ProjectError(f"{what}: nur Buchstaben, Ziffern und ._:/@+- (höchstens 128)")
    return v


def check_description(v) -> str:
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > 2000 or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", v):
        raise ProjectError("Beschreibung: höchstens 2000 Zeichen, keine Steuerzeichen")
    return v


def check_git_remote(url) -> str | None:
    """https://, ssh:// oder scp-Form user@host:pfad. Keine Zugangsdaten in https-URLs, keine Optionen (-…),
    keine lokalen oder Hilfsprogramm-Transporte (file://, ext::, fd::)."""
    if url is None or url == "":
        return None
    if not isinstance(url, str) or len(url) > 2048 or _CTRL.search(url) or " " in url:
        raise ProjectError("Git-Remote: ungültig")
    if url.startswith("-") or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*::", url):
        raise ProjectError("Git-Remote: Optionen und Transporte mit :: nicht erlaubt")
    m = re.match(r"^(https|ssh)://(?:([^/@?#]*)@)?([^/@?#]+)(/[^?#]*)?$", url)
    if m:
        scheme, user, hostport = m.group(1), m.group(2), m.group(3)
        if user is not None and (scheme == "https" or not _USER.fullmatch(user)):
            raise ProjectError("Git-Remote: keine Zugangsdaten in der URL")
        h = re.match(r"^(\[[0-9A-Fa-f:.]+\]|[^:\[\]]+)(?::(\d{1,5}))?$", hostport)
        if not h or (h.group(2) and not 1 <= int(h.group(2)) <= 65535):
            raise ProjectError("Git-Remote: Host oder Port ungültig")
        check_host(h.group(1).strip("[]"))
        return url
    if _SCP.fullmatch(url):
        check_host(url.split("@", 1)[1].split(":", 1)[0])
        return url
    raise ProjectError("Git-Remote: nur https://, ssh:// oder user@host:pfad")


def check_host(host) -> str:
    if not isinstance(host, str) or not host or host.startswith("-"):
        raise ProjectError("Host: ungültig")
    if "%" in host:   # IPv6-Zone: ipaddress nimmt dort auch Leerzeichen und Zeilenumbrüche an
        raise ProjectError("Host: keine IPv6-Zone")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if not _HOST.fullmatch(host):
        raise ProjectError("Host: nur Name oder IP-Adresse")
    if re.fullmatch(r"[0-9]+|0[xX][0-9A-Fa-f]*", host.rsplit(".", 1)[-1]):   # 2130706433, 0x7f000001, 127.1 = IPv4-Kurzformen
        raise ProjectError("Host: Zahlenschreibweise nicht erlaubt")
    return host.lower()


def parse_host_key(line) -> tuple[str, str]:
    """known_hosts-Eintrag oder öffentlicher Schlüssel → (Typ, Base64). Pflicht, fest, geprüft.
    Erlaubt: '<typ> <base64> [kommentar]' oder '<hosts> <typ> <base64> [kommentar]'. Abgelehnt: Marker
    (@cert-authority, @revoked), gehashte Hosts mit Platzhaltern, unbekannte Typen, kaputtes Base64,
    Typ im Schlüssel ungleich Typ in der Zeile."""
    if not isinstance(line, str) or not line.strip():
        raise ProjectError("Host-Schlüssel fehlt (known_hosts-Eintrag ist Pflicht)")
    if len(line) > 16384 or "\n" in line.strip() or _CTRL.search(line.strip()):
        raise ProjectError("Host-Schlüssel: genau eine Zeile")
    f = line.split()
    if f[0].startswith("@"):
        raise ProjectError("Host-Schlüssel: Marker (@cert-authority, @revoked) nicht erlaubt")
    if f[0] not in HOSTKEY_TYPES:
        f = f[1:]
    if len(f) < 2 or f[0] not in HOSTKEY_TYPES:
        raise ProjectError("Host-Schlüssel: unbekannter Typ")
    typ, b64 = f[0], f[1]
    try:
        blob = base64.b64decode(b64, validate=True)
    except ValueError:
        raise ProjectError("Host-Schlüssel: Base64 ungültig") from None
    if len(blob) < 4:
        raise ProjectError("Host-Schlüssel: zu kurz")
    n = int.from_bytes(blob[:4], "big")
    if n != len(typ) or blob[4:4 + n] != typ.encode():
        raise ProjectError("Host-Schlüssel: Typ im Schlüssel passt nicht")
    if typ == "ssh-ed25519" and len(blob) != 51:
        raise ProjectError("Host-Schlüssel: ed25519 hat die falsche Länge")
    if typ.startswith("ecdsa-sha2-"):   # Kurvenname, dann unkomprimierter Punkt 0x04 || X || Y
        kurve = typ.rsplit("-", 1)[1].encode()
        punkt = {b"nistp256": 65, b"nistp384": 97, b"nistp521": 133}[kurve]
        kopf = len(kurve).to_bytes(4, "big") + kurve + punkt.to_bytes(4, "big") + b"\x04"
        rest = blob[4 + n:]
        if not rest.startswith(kopf) or len(rest) != len(kopf) - 1 + punkt:
            raise ProjectError("Host-Schlüssel: ECDSA-Schlüssel unvollständig oder falsch aufgebaut")
    if len(blob) <= 4 + n + 8:
        raise ProjectError("Host-Schlüssel: keine Schlüsseldaten")
    if typ == "ssh-rsa" and len(blob) < 256:
        raise ProjectError("Host-Schlüssel: RSA unter 2048 Bit")
    return typ, base64.b64encode(blob).decode()


def host_key_fingerprint(key: str) -> str:
    """SHA256-Fingerabdruck wie ssh-keygen -l (für die Anzeige im Panel)."""
    blob = base64.b64decode(key.split()[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def known_hosts_line(ws: dict) -> str:
    """Zeile für eine eigene known_hosts-Datei (später mit StrictHostKeyChecking=yes, UserKnownHostsFile=…)."""
    host = ws["host"] if ws["port"] == 22 else f"[{ws['host']}]:{ws['port']}"
    return f"{host} {ws['host_key']}"


# ------------------------------------------------------------------ Dateisystem (fd-basiert)
def _mnt_id(fd: int) -> int | None:
    """Einhängepunkt-Kennung des Deskriptors (Linux /proc/self/fdinfo). None, wenn nicht lesbar."""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("mnt_id:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _check_same_mount(fd: int, st: os.stat_result, root_dev: int, root_mnt: int | None, where: str) -> None:
    if st.st_dev != root_dev:
        raise UnsafeWorkspace(errno.EXDEV, "Mount-Grenze (anderes Dateisystem)", where)
    if root_mnt is not None:
        m = _mnt_id(fd)
        if m is not None and m != root_mnt:
            raise UnsafeWorkspace(errno.EXDEV, "Mount-Grenze (anderer Einhängepunkt)", where)


def open_root(root: str) -> tuple[int, int, int | None]:
    """Workspace-Wurzel öffnen (keine Symlinks auf dem Weg). (fd, st_dev, mnt_id)."""
    if not root or not root.startswith("/"):
        raise UnsafeWorkspace(errno.EINVAL, "Workspace-Wurzel muss absolut sein", str(root))
    fd = fs.open_dir(root)
    try:
        st = _fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise UnsafeWorkspace(errno.ENOTDIR, "Workspace-Wurzel ist kein Ordner", root)
        return fd, st.st_dev, _mnt_id(fd)
    except BaseException:
        os.close(fd)
        raise


def walk_at(root_fd: int, rel: str, root_dev: int, root_mnt: int | None, *, create_last: bool = False,
            mode: int = 0o755) -> int:
    """rel unter root_fd öffnen, Komponente für Komponente mit O_NOFOLLOW|O_DIRECTORY. Prüfung am Deskriptor.
    create_last: letzte Komponente neu anlegen (mkdir, existiert sie: Fehler). Gibt den Deskriptor zurück."""
    parts = check_relpath(rel).split("/")
    fd = os.dup(root_fd)
    done = ""
    try:
        for i, p in enumerate(parts):
            last = i == len(parts) - 1
            done = f"{done}/{p}" if done else p
            if last and create_last:
                try:
                    os.mkdir(p, mode, dir_fd=fd)
                except FileExistsError:
                    raise ProjectError(f"Ordner {done} gibt es schon (für einen vorhandenen: aus Ordner anlegen)") \
                        from None
            try:
                nfd = os.open(p, fs.O_DIR, dir_fd=fd)
            except FileNotFoundError:
                raise ProjectError(f"Ordner {done} gibt es nicht") from None
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise UnsafeWorkspace(errno.ELOOP, "Symlink im Pfad", done) from None
                if exc.errno == errno.ENOTDIR:
                    raise UnsafeWorkspace(errno.ENOTDIR, "kein Ordner (Datei, Gerät, FIFO oder Symlink)", done) \
                        from None
                raise
            os.close(fd)
            fd = nfd
            st = _fstat(fd)
            if not stat.S_ISDIR(st.st_mode):
                raise UnsafeWorkspace(errno.ENOTDIR, "kein Ordner", done)
            _check_same_mount(fd, st, root_dev, root_mnt, done)
        return fd
    except BaseException:
        os.close(fd)
        raise


def scan_at(fd: int, *, max_entries: int = SCAN_ENTRIES, max_depth: int = SCAN_DEPTH,
            seconds: float = SCAN_SECONDS) -> dict:
    """Größe und Anzahl unter fd zählen, ohne Symlinks zu folgen und ohne Mount-Grenzen zu überschreiten.
    Begrenzt nach Einträgen, Tiefe und Zeit; 'truncated' sagt, ob abgebrochen wurde."""
    st0 = _fstat(fd)
    res = {"files": 0, "dirs": 0, "bytes": 0, "symlinks": 0, "other": 0, "mounts": 0, "truncated": False}
    left = [max_entries]
    end = time.monotonic() + seconds

    def rec(dfd: int, depth: int) -> None:
        try:
            names = os.listdir(dfd)
        except OSError:
            return
        for n in names:
            if left[0] <= 0 or time.monotonic() > end:
                res["truncated"] = True
                return
            left[0] -= 1
            try:
                st = os.stat(n, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                res["symlinks"] += 1
            elif stat.S_ISREG(st.st_mode):
                res["files"] += 1
                res["bytes"] += st.st_size
            elif stat.S_ISDIR(st.st_mode):
                if st.st_dev != st0.st_dev:
                    res["mounts"] += 1
                    continue
                res["dirs"] += 1
                if depth >= max_depth:
                    res["truncated"] = True
                    continue
                try:
                    sub = os.open(n, fs.O_DIR, dir_fd=dfd)
                except OSError:
                    continue
                try:
                    if _fstat(sub).st_dev != st0.st_dev:
                        res["mounts"] += 1
                        continue
                    rec(sub, depth + 1)
                finally:
                    os.close(sub)
            else:
                res["other"] += 1

    rec(fd, 0)
    return res


# ------------------------------------------------------------------ Register
def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise RegistryError(f"doppelter Schlüssel {k!r}")
        d[k] = v
    return d


def _overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


class Registry:
    """Projektregister. state_dir: NuOrbs Zustandsordner (nuorb/), roots: Workspace-Wurzeln je Typ
    ('local', 'sandbox'; None = nicht eingehängt, nur lexikalisch)."""

    def __init__(self, state_dir: str | os.PathLike | None = None, *, local_root: str | None = None,
                 sandbox_root: str | None = None, trusted: set[int] | None = None):
        self.state_dir = str(state_dir or STATE)
        self.roots = {"local": local_root if local_root is not None else LOCAL_ROOT,
                      "sandbox": (sandbox_root if sandbox_root is not None else SANDBOX_ROOT) or None}
        self.uid = os.geteuid()
        self.trusted = trusted if trusted is not None else {0, self.uid}

    # ---------------------------------------------------- Laden und Speichern
    @contextlib.contextmanager
    def _locked(self, write: bool):
        try:
            base = fs.open_dir(self.state_dir, trusted=self.trusted)
            try:
                if write:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(REG_DIR, 0o700, dir_fd=base)
                dfd = self._open_regdir(base)
            finally:
                os.close(base)
        except fs.UnsafePath as exc:
            raise RegistryError(f"Zustandsordner unsicher: {exc}") from None
        if dfd is None:
            yield None, None
            return
        try:
            st = os.fstat(dfd)
            if st.st_uid != self.uid or stat.S_IMODE(st.st_mode) & 0o077:
                raise RegistryError("Registerordner: falscher Besitzer oder für andere zugänglich")
            fcntl.flock(dfd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            data = self._load(dfd)
            yield dfd, data
        finally:
            os.close(dfd)

    def _open_regdir(self, base: int) -> int | None:
        try:
            return os.open(REG_DIR, fs.O_DIR, dir_fd=base)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise RegistryError(f"Registerordner unsicher ({exc.strerror})") from None

    def _load(self, dfd: int) -> dict:
        try:
            fd, st = fs.open_file(dfd, REG_FILE)
        except FileNotFoundError:
            return {"schema": SCHEMA, "workspaces": {}, "projects": {}}
        except OSError as exc:
            raise RegistryError(f"Registerdatei unsicher ({exc.strerror or exc})") from None
        try:
            if st.st_uid != self.uid or stat.S_IMODE(st.st_mode) & 0o077 or st.st_nlink != 1:
                raise RegistryError("Registerdatei: falscher Besitzer, Modus oder Hardlink")
            if st.st_size > MAX_REG:
                raise RegistryError("Registerdatei zu groß")
            raw = os.read(fd, MAX_REG + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_REG:
            raise RegistryError("Registerdatei zu groß")
        try:
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dupes)
        except RegistryError:
            raise
        except (ValueError, UnicodeDecodeError) as exc:
            raise RegistryError(f"Registerdatei kein gültiges JSON: {exc}") from None
        try:
            return self._validate(data)
        except (ProjectError, TypeError, KeyError, AttributeError) as exc:
            raise RegistryError(f"Registerdatei ungültig: {exc}") from None

    def _validate(self, data) -> dict:
        if not isinstance(data, dict) or set(data) != {"schema", "workspaces", "projects"}:
            raise RegistryError("Registerdatei: Aufbau unbekannt")
        if type(data["schema"]) is not int or data["schema"] != SCHEMA:
            raise RegistryError(f"Registerdatei: Schema {data['schema']!r}, erwartet {SCHEMA}")
        ws, pr = data["workspaces"], data["projects"]
        if not isinstance(ws, dict) or not isinstance(pr, dict) or len(ws) > MAX_REMOTES or len(pr) > MAX_PROJECTS:
            raise RegistryError("Registerdatei: Listen ungültig")
        for k, w in ws.items():
            if not isinstance(w, dict) or set(w) != REMOTE_KEYS or w["id"] != k or not _ID_R.fullmatch(k):
                raise RegistryError(f"Remote-Workspace {k!r} ungültig")
            want = self._remote_entry(w["name"], w["host"], w["user"], w["root"], w["host_key"], w["port"], k,
                                      w["created"])
            if want != w:
                raise RegistryError(f"Remote-Workspace {k!r} nicht in Normalform")
        names: set[str] = set()
        for k, p in pr.items():
            if not isinstance(p, dict) or set(p) != PROJECT_KEYS or p["id"] != k or not _ID_P.fullmatch(k):
                raise RegistryError(f"Projekt {k!r} ungültig")
            if p["kind"] not in KINDS:
                raise RegistryError(f"Projekt {k!r}: Typ unbekannt")
            if p["kind"] == "remote":
                if p["workspace"] not in ws:
                    raise RegistryError(f"Projekt {k!r}: Remote-Workspace fehlt")
            elif p["workspace"] != p["kind"]:
                raise RegistryError(f"Projekt {k!r}: Workspace passt nicht zum Typ")
            if check_name(p["name"]) != p["name"] or check_relpath(p["path"]) != p["path"]:
                raise RegistryError(f"Projekt {k!r}: Name oder Pfad nicht in Normalform")
            if check_git_remote(p["git_remote"]) != p["git_remote"] or \
                    check_token(p["model"], "Modell") != p["model"] or \
                    check_token(p["profile"], "Profil") != p["profile"] or \
                    check_description(p["description"]) != p["description"]:
                raise RegistryError(f"Projekt {k!r}: Feld ungültig")
            for f in ("created",):
                if type(p[f]) is not int or p[f] < 0:
                    raise RegistryError(f"Projekt {k!r}: {f} ungültig")
            if type(p["archived"]) is not bool or not (p["archived_at"] is None or type(p["archived_at"]) is int):
                raise RegistryError(f"Projekt {k!r}: Archiv-Feld ungültig")
            if not (p["ino"] is None or (type(p["ino"]) is int and p["ino"] > 0)):
                raise RegistryError(f"Projekt {k!r}: ino ungültig")
            if p["name"].casefold() in names:
                raise RegistryError(f"Projekt {k!r}: Name doppelt")
            names.add(p["name"].casefold())
            for q in pr.values():
                if q is not p and isinstance(q, dict) and q.get("workspace") == p["workspace"] and \
                        isinstance(q.get("path"), str) and _overlap(q["path"], p["path"]):
                    raise RegistryError(f"Projekt {k!r}: Arbeitsordner überschneidet sich")
        return data

    def _save(self, dfd: int, data: dict) -> None:
        self._validate(data)   # nie etwas Ungültiges schreiben
        raw = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8") + b"\n"
        if len(raw) > MAX_REG:
            raise ProjectError("Register voll")
        fs.write_at(dfd, REG_FILE, raw, 0o600)

    @contextlib.contextmanager
    def _txn(self):
        with self._locked(True) as (dfd, data):
            yield data
            self._save(dfd, data)

    def _read(self) -> dict:
        with self._locked(False) as (_dfd, data):
            return data if data is not None else {"schema": SCHEMA, "workspaces": {}, "projects": {}}

    # ---------------------------------------------------- Remote-Workspaces (nur Datenmodell)
    @staticmethod
    def _remote_entry(name, host, user, root, host_key, port, rid, created) -> dict:
        if type(port) is not int or not 1 <= port <= 65535:
            raise ProjectError("Port 1 bis 65535")
        if not isinstance(user, str) or not _USER.fullmatch(user):
            raise ProjectError("Benutzer: Kleinbuchstaben, Ziffern, _.- (höchstens 32)")
        if type(created) is not int or created < 0:
            raise ProjectError("created ungültig")
        typ, b64 = parse_host_key(host_key)
        return {"id": rid, "name": check_name(name), "host": check_host(host), "port": port, "user": user,
                "root": check_abs_remote(root), "host_key": f"{typ} {b64}", "created": created}

    def preview_remote(self, name: Any, host: Any, user: Any, root: Any, host_key: Any, port: int = 22) -> dict:
        """Stufe 1: prüfen und den Fingerabdruck zeigen, nichts speichern."""
        e = self._remote_entry(name, host, user, root, host_key, port, "r_" + "0" * 16, 0)
        return {"name": e["name"], "host": e["host"], "port": e["port"], "user": e["user"], "root": e["root"],
                "host_key": e["host_key"], "fingerprint": host_key_fingerprint(e["host_key"]),
                "known_hosts": known_hosts_line(e)}

    def add_remote(self, name: Any, host: Any, user: Any, root: Any, host_key: Any, port: int = 22, *,
                   confirm_fingerprint: Any) -> dict:
        """Stufe 2: speichern, nur wenn confirm_fingerprint gleich dem Fingerabdruck des Schlüssels ist. Schreibt
        known_hosts/<id> (0600) für die spätere Verbindung."""
        entry = self._remote_entry(name, host, user, root, host_key, port, "r_" + secrets.token_hex(8),
                                   int(time.time()))
        if not isinstance(confirm_fingerprint, str) or \
                confirm_fingerprint.strip() != host_key_fingerprint(entry["host_key"]):
            raise ProjectError("Fingerabdruck nicht bestätigt oder abweichend (erst Vorschau, dann bestätigen)")
        with self._txn() as data:
            if len(data["workspaces"]) >= MAX_REMOTES:
                raise ProjectError("zu viele Remote-Workspaces")
            if any(w["name"].casefold() == entry["name"].casefold() for w in data["workspaces"].values()):
                raise ProjectError("Remote-Workspace mit diesem Namen gibt es schon")
            data["workspaces"][entry["id"]] = entry
            self._write_known_hosts(entry)   # vor dem Register: ohne Datei kein Eintrag
        return dict(entry, fingerprint=host_key_fingerprint(entry["host_key"]))

    def _write_known_hosts(self, ws: dict) -> None:
        base = fs.open_dir(self.state_dir, trusted=self.trusted)
        try:
            rfd = os.open(REG_DIR, fs.O_DIR, dir_fd=base)
        finally:
            os.close(base)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(KH_DIR, 0o700, dir_fd=rfd)
            kfd = os.open(KH_DIR, fs.O_DIR, dir_fd=rfd)
        except OSError as exc:
            raise RegistryError(f"known_hosts-Ordner unsicher ({exc.strerror or exc})") from None
        finally:
            os.close(rfd)
        try:
            st = os.fstat(kfd)
            if st.st_uid != self.uid or stat.S_IMODE(st.st_mode) & 0o077:
                raise RegistryError("known_hosts-Ordner: falscher Besitzer oder für andere zugänglich")
            fs.write_at(kfd, ws["id"], (known_hosts_line(ws) + "\n").encode(), 0o600)
        finally:
            os.close(kfd)

    def known_hosts_path(self, rid: str) -> str:
        """Pfad der known_hosts-Datei eines Remote-Workspaces (für UserKnownHostsFile, StrictHostKeyChecking=yes)."""
        if not isinstance(rid, str) or not _ID_R.fullmatch(rid):
            raise ProjectError("Remote-Workspace unbekannt")
        return f"{self.state_dir}/{REG_DIR}/{KH_DIR}/{rid}"

    def remove_remote(self, rid: str) -> None:
        """Nur austragen; nur wenn kein Projekt ihn nutzt."""
        with self._txn() as data:
            if rid not in data["workspaces"]:
                raise ProjectError("Remote-Workspace unbekannt")
            if any(p["workspace"] == rid for p in data["projects"].values()):
                raise ProjectError("Remote-Workspace wird noch von Projekten genutzt")
            del data["workspaces"][rid]

    def remotes(self) -> list[dict]:
        return [dict(w, fingerprint=host_key_fingerprint(w["host_key"]))
                for w in sorted(self._read()["workspaces"].values(), key=lambda w: w["name"].casefold())]

    # ---------------------------------------------------- Projekte
    def _root(self, kind: str) -> str | None:
        return self.roots.get(kind) if kind in ("local", "sandbox") else None

    def _open_checked(self, kind: str, rel: str, *, create: bool = False) -> int | None:
        """Projektordner fd-basiert öffnen (geprüft). None: Wurzel hier nicht eingehängt (Sandbox, Remote)."""
        root = self._root(kind)
        if not root:
            if kind == "local":
                raise ProjectError("lokale Workspace-Wurzel nicht eingerichtet")
            return None
        try:
            rfd, dev, mnt = open_root(root)
        except FileNotFoundError:
            if kind == "local":
                raise ProjectError("lokale Workspace-Wurzel fehlt") from None
            return None                      # Sandbox-Volume hier nicht eingehängt: nur lexikalisch
        try:
            return walk_at(rfd, rel, dev, mnt, create_last=create)
        finally:
            os.close(rfd)

    def root_state(self) -> dict:
        """Für das Panel: welche Wurzeln hier prüfbar sind."""
        out = {}
        for kind in ("local", "sandbox"):
            root, ok = self._root(kind), False
            if root:
                try:
                    os.close(open_root(root)[0])
                    ok = True
                except OSError:
                    ok = False
            out[kind] = {"available": ok}
        return out

    def create(self, name: Any, kind: str, path: Any, *, workspace: str | None = None, existing: bool = False,
               git_remote: str | None = None, model: str | None = None, profile: str | None = None,
               description: str = "") -> dict:
        """Projekt anlegen. existing=False: Ordner neu (leer) anlegen, der Elternordner muss es geben.
        existing=True: vorhandenen Ordner unter der Wurzel übernehmen. Remote: nur eintragen."""
        if kind not in KINDS:
            raise ProjectError("Typ: local, sandbox oder remote")
        entry: dict[str, Any] = {"id": "p_" + secrets.token_hex(8), "name": check_name(name), "kind": kind,
                 "workspace": workspace if kind == "remote" else kind, "path": check_relpath(path),
                 "git_remote": check_git_remote(git_remote), "model": check_token(model, "Modell"),
                 "profile": check_token(profile, "Profil"), "description": check_description(description),
                 "created": int(time.time()), "archived": False, "archived_at": None, "ino": None}
        with self._txn() as data:
            if kind == "remote" and workspace not in data["workspaces"]:
                raise ProjectError("Remote-Workspace unbekannt (erst mit Host-Schlüssel anlegen)")
            if len(data["projects"]) >= MAX_PROJECTS:
                raise ProjectError("zu viele Projekte")
            for p in data["projects"].values():
                if p["name"].casefold() == entry["name"].casefold():
                    raise ProjectError("Projekt mit diesem Namen gibt es schon")
                if p["workspace"] == entry["workspace"] and _overlap(p["path"], entry["path"]):
                    raise ProjectError(f"Arbeitsordner überschneidet sich mit Projekt {p['name']!r}")
            if kind == "sandbox":
                # Nur lesend eingehängt: NuOrb legt hier nichts an (das macht der Coding-Agent als coder, PK2)
                try:
                    fd = self._open_checked(kind, entry["path"])
                except ProjectError:
                    if existing:
                        raise
                    fd = None                       # gibt es noch nicht: wird beim ersten Lauf angelegt
                else:
                    if fd is not None and not existing:
                        os.close(fd)
                        raise ProjectError(f"Ordner {entry['path']} gibt es schon (für einen vorhandenen: aus Ordner "
                                           "anlegen)")
                if fd is None and existing:
                    raise ProjectError("Sandbox-Volume hier nicht eingehängt: vorhandenen Ordner nicht prüfbar")
            else:
                fd = self._open_checked(kind, entry["path"], create=not existing)
            if fd is not None:
                try:
                    entry["ino"] = _fstat(fd).st_ino
                finally:
                    os.close(fd)
            data["projects"][entry["id"]] = entry
        return self._public(entry)

    @staticmethod
    def _public(p: dict) -> dict:
        """Eintrag für das Panel: dazu pending (Sandbox-Ordner noch nicht angelegt) und der Hash der Coding-Ansicht."""
        return dict(p, pending=p["kind"] == "sandbox" and p["ino"] is None, coding=CODING_HASH.format(id=p["id"]))

    def _get(self, data: dict, pid: str) -> dict:
        if not isinstance(pid, str) or pid not in data["projects"]:
            raise ProjectError("Projekt unbekannt")
        return data["projects"][pid]

    def rename(self, pid: str, new_name: Any) -> dict:
        """Nur der Name im Register. Der Ordner bleibt, wo er ist."""
        n = check_name(new_name)
        with self._txn() as data:
            p = self._get(data, pid)
            if any(q is not p and q["name"].casefold() == n.casefold() for q in data["projects"].values()):
                raise ProjectError("Projekt mit diesem Namen gibt es schon")
            p["name"] = n
            return self._public(p)

    def update(self, pid: str, **fields) -> dict:
        """git_remote, model, profile, description ändern (Pfad und Typ nie)."""
        allowed = {"git_remote": check_git_remote, "model": lambda v: check_token(v, "Modell"),
                   "profile": lambda v: check_token(v, "Profil"), "description": check_description}
        bad = set(fields) - set(allowed)
        if bad:
            raise ProjectError(f"nicht änderbar: {', '.join(sorted(bad))}")
        vals = {k: allowed[k](v) for k, v in fields.items()}
        with self._txn() as data:
            p = self._get(data, pid)
            p.update(vals)
            return self._public(p)

    def archive(self, pid: str, archived: bool = True) -> dict:
        with self._txn() as data:
            p = self._get(data, pid)
            p["archived"] = bool(archived)
            p["archived_at"] = int(time.time()) if archived else None
            return self._public(p)

    def remove(self, pid: str) -> dict:
        """Nur aus dem Register austragen. Dateien und Git-Repository bleiben unberührt."""
        with self._txn() as data:
            p = self._get(data, pid)
            del data["projects"][pid]
        return {"removed": pid, "files_kept": True, "path": p["path"], "workspace": p["workspace"]}

    def rebind(self, pid: str) -> dict:
        """Nach bewusstem Austausch (Wiederherstellung aus Sicherung): neuen Ordner unter demselben Pfad übernehmen."""
        with self._txn() as data:
            p = self._get(data, pid)
            fd = self._open_checked(p["kind"], p["path"])
            if fd is None:
                raise ProjectError("Ordner hier nicht prüfbar")
            try:
                p["ino"] = _fstat(fd).st_ino
            finally:
                os.close(fd)
            return self._public(p)

    def _pin_first(self, pid: str) -> None:
        with self._txn() as data:
            p = self._get(data, pid)
            if p["ino"] is not None:
                return
            fd = self._open_checked(p["kind"], p["path"])
            if fd is not None:
                try:
                    p["ino"] = _fstat(fd).st_ino
                finally:
                    os.close(fd)

    def list(self, include_archived: bool = True) -> list[dict]:
        ps = [self._public(p) for p in self._read()["projects"].values() if include_archived or not p["archived"]]
        return sorted(ps, key=lambda p: (p["archived"], p["name"].casefold()))

    def get(self, pid: str) -> dict:
        return self._public(self._get(self._read(), pid))

    def open_project(self, pid: str) -> int:
        """Geprüften Deskriptor des Projektordners. Der Aufrufer arbeitet nur noch relativ dazu (dir_fd) und schließt
        ihn. ProjectMoved, wenn unter dem Namen ein anderer Ordner liegt als beim Anlegen."""
        p = self.get(pid)
        fd = self._open_checked(p["kind"], p["path"])
        if fd is None:
            raise ProjectError("Ordner liegt nicht in diesem Container (Sandbox oder Remote)")
        try:
            if p["ino"] is not None and _fstat(fd).st_ino != p["ino"]:
                raise ProjectMoved(errno.ESTALE, "Ordner wurde ausgetauscht (rebind nur bewusst)", p["path"])
            return fd
        except BaseException:
            os.close(fd)
            raise

    def details(self, pid: str, **limits) -> dict:
        p = self.get(pid)
        out = dict(p, verified=False, stats=None, error=None, hint=None)
        if p["kind"] == "remote":
            ws = self._read()["workspaces"][p["workspace"]]
            out["remote"] = {"host": ws["host"], "port": ws["port"], "user": ws["user"],
                             "root": ws["root"], "fingerprint": host_key_fingerprint(ws["host_key"])}
            return out
        if p["pending"]:
            try:
                fd = self._open_checked("sandbox", p["path"])
            except ProjectError:
                fd = None
            except OSError as exc:
                out["error"] = f"{exc.strerror or exc}: {exc.filename or ''}".strip()
                return out
            if fd is None:
                out["hint"] = "wird beim ersten Lauf angelegt"
                return out
            os.close(fd)
            self._pin_first(pid)              # Ordner ist inzwischen da: Inode ab jetzt festhalten
            out.update(self.get(pid))
        try:
            fd = self.open_project(pid)
        except ProjectError as exc:
            out["error"] = str(exc)
            return out
        except OSError as exc:
            out["error"] = f"{exc.strerror or exc}: {exc.filename or ''}".strip()
            return out
        try:
            out["verified"] = True
            out["stats"] = scan_at(fd, **limits)
        finally:
            os.close(fd)
        return out


# ------------------------------------------------------------------ API-Logik für das Panel (admin_main.py)
# admin_main.py prüft Anmeldung und CSRF (Middleware des Panels) und ruft nur api() auf. Fehler: ProjectError und
# UnsafeWorkspace → 400, RegistryError → 409 (Register gesperrt, fail closed), alles andere → 500.
_BODY_CREATE = {"name", "kind", "path", "workspace", "existing", "git_remote", "model", "profile", "description"}
_BODY_REMOTE = {"name", "host", "port", "user", "root", "host_key"}
_BODY_UPDATE = {"git_remote", "model", "profile", "description"}


def _only(body: dict, allowed: set[str]) -> dict:
    if not isinstance(body, dict):
        raise ProjectError("Ungültige Anfrage")
    extra = set(body) - allowed
    if extra:
        raise ProjectError(f"Unbekannte Felder: {', '.join(sorted(map(str, extra)))[:200]}")
    return body


def _confirmed(body: dict) -> None:
    if not isinstance(body, dict) or body.get("confirm") is not True:
        raise ProjectError("Bitte bestätigen (confirm: true)")


def _flag(v, what: str) -> bool:
    if v is None:
        return False
    if type(v) is not bool:
        raise ProjectError(f"{what}: true oder false")
    return v


def api(reg: Registry, op: str, body: dict | None = None, ref: str | None = None) -> dict:
    """Eine Panel-Operation. op: overview, create, get, rename, update, archive, remove, rebind,
    remote_preview, remote_add, remote_remove. ref: Projekt- bzw. Remote-ID aus dem Pfad."""
    body = body if body is not None else {}
    if op == "overview":
        return {"projects": reg.list(), "remotes": reg.remotes(), "roots": reg.root_state(),
                "default_kind": DEFAULT_KIND, "kinds": list(KINDS)}
    if op == "create":
        b = _only(body, _BODY_CREATE)
        kind = b.get("kind") or DEFAULT_KIND
        return {"project": reg.create(b.get("name"), kind, b.get("path"), workspace=b.get("workspace") or None,
                                      existing=_flag(b.get("existing"), "existing"), git_remote=b.get("git_remote"),
                                      model=b.get("model"), profile=b.get("profile"),
                                      description=b.get("description") or "")}
    if op == "remote_preview":
        b = _only(body, _BODY_REMOTE)
        return {"preview": reg.preview_remote(b.get("name"), b.get("host"), b.get("user"), b.get("root"),
                                              b.get("host_key"), b.get("port", 22))}
    if op == "remote_add":
        b = _only(body, _BODY_REMOTE | {"confirm_fingerprint"})
        return {"remote": reg.add_remote(b.get("name"), b.get("host"), b.get("user"), b.get("root"),
                                         b.get("host_key"), b.get("port", 22),
                                         confirm_fingerprint=b.get("confirm_fingerprint"))}
    if op == "remote_remove":
        _only(body, {"confirm"})
        _confirmed(body)
        if not isinstance(ref, str) or not _ID_R.fullmatch(ref):
            raise ProjectError("Remote-Workspace unbekannt")
        reg.remove_remote(ref)
        return {"removed": ref}
    if not isinstance(ref, str) or not _ID_P.fullmatch(ref):
        raise ProjectError("Projekt unbekannt")
    if op == "get":
        return {"project": reg.details(ref)}
    if op == "rename":
        return {"project": reg.rename(ref, _only(body, {"name"}).get("name"))}
    if op == "update":
        return {"project": reg.update(ref, **_only(body, _BODY_UPDATE))}
    if op == "archive":
        b = _only(body, {"archived"})
        return {"project": reg.archive(ref, _flag(b.get("archived", True), "archived"))}
    if op == "remove":
        _only(body, {"confirm"})
        _confirmed(body)
        return reg.remove(ref)
    if op == "rebind":
        _only(body, {"confirm"})
        _confirmed(body)
        return {"project": reg.rebind(ref)}
    raise ProjectError("Unbekannte Operation")
