#!/usr/bin/env python3
"""NuOrb-Server (Docker): Code-Ansicht des Coding-Bereichs (M20-03, M20-05, M28), rein lesend.

Vier Dinge für angemeldete Admins des Panels: Ordner eines Projekts auflisten, eine Datei abschnittsweise lesen, Text im
Projekt suchen, Änderungen und Kommandoausgaben einer Aufgabe zeigen. Geräte (App, Sprach-UI) haben keinen Zugriff:
Es gibt keine Route unter /internal, und nur solche leitet nuorb-ui weiter.

Sicherheitsregeln:
  * **Es startet kein Programm, auch kein git.** Schon `git diff` oder `git status` führen Programme aus, die das Repo
    bestimmt (core.fsmonitor, diff.external, textconv, Filter aus .git/config und .gitattributes). Die Änderungen kommen
    darum nur aus dem Diff, den der Runner je Aufgabe im Ereignisprotokoll gespeichert hat. Das Innere von .git, .hg und
    .svn liefert dieses Modul nicht aus (Zugangsdaten in config, E-Mail-Adressen im Verlauf, sonst Binärdaten).
  * **Jeder Zugriff beginnt beim geprüften Projektordner** (Registry.open_project: Wurzel, Symlinks, Mount-Grenze,
    Inode). Danach geht es nur über Deskriptoren: Ordner je Komponente mit O_DIRECTORY|O_NOFOLLOW, `.` und `..` gibt es
    nicht. Am Deskriptor geprüft: gleiche Platte und gleicher Einhängepunkt. Anders als im Register ist ein nicht
    lesbares /proc hier ein Fehler (fail closed).
  * **Dateien werden in zwei Schritten geöffnet:** erst O_PATH|O_NOFOLLOW (öffnet nichts: weder FIFO noch Gerät noch
    Socket), dann Prüfung am Deskriptor (reguläre Datei, gleicher Einhängepunkt, genau ein Name), dann genau diese Inode
    über /proc/self/fd/<n>. Wird der Name dazwischen ausgetauscht, ändert das nichts: Er wird nicht noch einmal
    aufgelöst. Ein open(O_NONBLOCK) mit Prüfung danach (fsops.open_file) hätte einen untergeschobenen FIFO oder ein
    Gerät schon geöffnet.
  * **Hardlinks** (mehr als ein Name) werden nicht geöffnet. Der andere Name kann außerhalb des Projekts liegen. Die
    lokale Wurzel liegt auf demselben Volume wie NuOrbs eigene Geheimnisse.
  * **Geheimnisse** (sensitive()) in zwei Stufen:
      secret  (.env, Zugangsdaten, Token-Dateien): nur mit reveal: true, jede Ausgabe steht vorher im Audit-Protokoll.
              Lesbar, weil der Admin prüfen können muss, was der Agent dort eingetragen hat.
      key     (private Schlüssel, Schlüsselspeicher): nie. Am Inhalt gibt es nichts zu prüfen, der Schaden wäre endgültig.
    Die Suche zeigt beide nie. Die Erkennung geht nach Namen und, wie im Diff, nach Anfang oder Ende eines privaten
    Schlüssels, immer in der ganzen Datei (KeyScan). Ausgeliefert werden genau die geprüften Bytes. Sie ist eine Hilfe
    gegen Versehen, keine Grenze: Andere Kopien unter harmlosem Namen erkennt sie nicht. Anders als im Diff sind
    Passwörter und Token in harmlos benannten Dateien hier ungeschwärzt, das steht auch auf der Seite.
  * **Binärdateien:** Mit bekannter Endung werden sie nicht geöffnet. Andere erkennt erst ein NUL-Byte, dafür muss die
    Datei gelesen werden, ihr Inhalt wird dann nicht ausgeliefert.
  * **Diffs, Kommandos, Ausgaben und Vorschauen** kommen geschwärzt. Das Original gibt es nur je Eintrag nach einem Klick, an
    den Inhalt gebunden und vorher im Audit-Protokoll vermerkt. Private Schlüssel nie (siehe guard()).
  * **Suche:** einfacher Textvergleich, kein Muster aus der Eingabe.
  * **Grenzen** für alles, siehe Konstanten. Gleichzeitig läuft eine Suche und höchstens vier andere Anfragen (sonst 429).
  * **Antworten** sind immer JSON mit nosniff und no-store, nie HTML, nie ein Typ, der vom Inhalt abhängt.
"""
from __future__ import annotations

import asyncio
import codecs
import contextlib
import errno
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, NamedTuple

from fastapi import Request
from starlette.responses import Response

import nuorb_fsops as fs
import nuorb_projects as pj
import nuorb_tasks as nt

MAX_BODY = 16 << 10            # Anfrage
MAX_PATH = 2048                # Byte
MAX_COMPONENT = 255
MAX_DEPTH = 32                 # Ordnerebenen unter dem Projekt
LIST_ENTRIES = 1000            # Einträge je Ordner
LIST_SECONDS = 2.0
CHUNK = 128 << 10              # ein Abschnitt einer Datei
CHUNK_LINES = 2000
MAX_LINE = 2000                # Zeichen je Zeile, der Rest wird nicht ausgeliefert (Zeile steht in „long“)
MAX_VIEW = 32 << 20            # größere Dateien werden nicht geöffnet
SNIFF = 8 << 10
SCAN_STEP = 1 << 20            # die ganze Datei wird in diesen Stücken geprüft
SCAN_SECONDS = 10.0            # danach gilt sie als ungeprüft: nur nach Klick und Audit
SEARCH_MIN, SEARCH_MAX = 2, 200   # Länge des Suchtexts
SEARCH_HITS = 200
SEARCH_HITS_FILE = 20
SEARCH_ENTRIES = 20_000
SEARCH_FILE = 1 << 20
SEARCH_BYTES = 32 << 20
SEARCH_SECONDS = 5.0
SEARCH_SNIPPET = 300
SEARCH_CONTEXT = 10            # so viele Zeilen über dem Treffer beginnt der Abschnitt beim Öffnen
DIFF_INPUT = 64 << 10
DIFF_LINES = 4000
DIFF_FILES = 200
TERM_ENTRIES = 100
TERM_TEXT = 8000
TASK_EVENTS = 2000

VCS = frozenset({".git", ".hg", ".svn"})
SEARCH_SKIP = VCS | {"node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox"}
BINARY_EXT = frozenset("""7z a apk avi bin bmp bz2 class db dll dylib exe flac gif gz ico jar jpeg jpg lz4 m4a mkv mov mp3
mp4 o ogg onnx opus otf pdf png pyc rar so sqlite sqlite3 tar tgz tif tiff ttf war wasm wav webm webp whl woff woff2 xz
zip zst""".split())

TERM_TOOLS = frozenset({"terminal", "process", "execute_code"})
_ID_P = re.compile(r"p_[0-9a-f]{16}")
_ID_T = re.compile(r"t_[0-9a-f]{16}")
_VERSION = re.compile(r"[0-9a-f]{16}")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

_search_slot = threading.BoundedSemaphore(1)
_view_slots = threading.BoundedSemaphore(4)

# Meldungen (deutsch, englisch) und HTTP-Status. Der Code geht mit, die Seite unterscheidet danach.
ERRORS: dict[str, tuple[int, str, str]] = {
    "bad_request": (400, "Ungültige Anfrage.", "Invalid request."),
    "too_large_request": (413, "Anfrage zu groß.", "Request too large."),
    "bad_path": (400, "Dieser Pfad ist nicht erlaubt.", "This path is not allowed."),
    "bad_query": (400, f"Suchtext: {SEARCH_MIN} bis {SEARCH_MAX} Zeichen, eine Zeile.",
                  f"Search text: {SEARCH_MIN} to {SEARCH_MAX} characters, one line."),
    "login": (401, "Bitte anmelden.", "Please sign in."),
    "not_found": (404, "Gibt es nicht (mehr).", "Does not exist (any more)."),
    "unsafe": (400, "Nicht geöffnet: Symlink, Mount-Grenze oder kein passender Dateityp.",
               "Not opened: symlink, mount boundary or unsuitable file type."),
    "hardlink": (400, "Nicht geöffnet: Die Datei hat mehrere Namen (Hardlink).",
                 "Not opened: the file has more than one name (hard link)."),
    "internal": (403, "Interne Daten der Versionsverwaltung werden nicht angezeigt.",
                 "Internal data of the version control system is not shown."),
    "binary": (415, "Binärdatei, wird nicht angezeigt.", "Binary file, not shown."),
    "too_large": (413, f"Datei größer als {MAX_VIEW >> 20} MiB, wird nicht angezeigt.",
                  f"File larger than {MAX_VIEW >> 20} MiB, not shown."),
    "secret": (403, "Die Datei kann Zugangsdaten enthalten. Nur nach ausdrücklicher Bestätigung.",
               "The file may contain credentials. Only after explicit confirmation."),
    "key": (403, "Private Schlüssel und Schlüsselspeicher werden nie angezeigt.",
            "Private keys and key stores are never shown."),
    "changed": (409, "Die Datei hat sich geändert. Bitte neu öffnen.", "The file has changed. Please open it again."),
    "denied": (403, "NuOrb darf das nicht lesen (Dateirechte).", "NuOrb may not read this (file permissions)."),
    "busy": (429, "Es läuft schon eine Anfrage. Bitte kurz warten.", "A request is already running. Please wait a moment."),
    "io": (500, "Lesefehler.", "Read error."),
    "project": (400, "Projekt nicht verfügbar.", "Project not available."),
    "moved": (409, "Der Projektordner wurde ausgetauscht. Bitte unter „Projekte“ prüfen.",
              "The project folder was replaced. Please check it under “Projects”."),
    "registry": (409, "Projektregister gesperrt.", "Project register locked."),
    "audit": (503, "Audit-Protokoll nicht beschreibbar, darum wird nichts angezeigt.",
              "The audit log is not writable, so nothing is shown."),
}


class ViewError(Exception):
    """Abgelehnt. code steht in ERRORS, detail ersetzt den Text (nur geprüfte Meldungen des Registers)."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code)
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ Namen
def _norm(name: str) -> str:
    """Für den Vergleich: Breitenvarianten, unsichtbare Zeichen, Rand-Leerzeichen und Großschreibung zählen nicht."""
    n = unicodedata.normalize("NFKC", name)
    return "".join(c for c in n if unicodedata.category(c) != "Cf").strip().casefold()


_SECRET_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".gcloud", ".secrets"} | VCS
_SECRET_NAMES = {".envrc", ".netrc", "_netrc", ".npmrc", ".yarnrc", ".yarnrc.yml", ".pypirc", ".pgpass", ".my.cnf",
                 ".git-credentials", ".htpasswd", ".dockercfg", ".dockerconfigjson", ".s3cfg", ".boto", ".vault_pass",
                 ".vault-token", "vault_pass.txt", "credentials", "credentials.json", "client_secret.json", "token",
                 "token.json", "auth.json", "kubeconfig", "local.properties", "key.properties", "keystore.properties",
                 "terraform.tfstate", "terraform.tfvars", ".bash_history", ".zsh_history", ".python_history",
                 ".psql_history"}
_SECRET_STEM = re.compile(r"(?:secrets?|credentials|passwords?)\.[a-z0-9]{1,8}")
_SECRET_EXT = (".env", ".tfvars", ".tfstate", ".ovpn")
_KEY_EXT = (".pem", ".key", ".p8", ".p12", ".pfx", ".jks", ".keystore", ".kdb", ".kdbx", ".ppk")
_KEY_STEM = re.compile(r"id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?")
_EXAMPLE = (".example", ".sample", ".template", ".dist")
_BACKUP = (".bak", ".old", ".orig", ".save", ".backup", ".swp", ".tmp", "~")


def sensitive(path: str) -> str | None:
    """'key' (nie anzeigen), 'secret' (nur nach Bestätigung) oder None. Nur nach dem Namen, ohne Dateizugriff."""
    parts = [_norm(p) for p in path.split("/") if p]
    if not parts:
        return None
    if "private-keys-v1.d" in parts:
        return "key"
    name = parts[-1]
    for _ in range(4):           # id_rsa.bak, .env.old~
        ext = next((e for e in _BACKUP if name.endswith(e) and len(name) > len(e)), None)
        if ext is None:
            break
        name = name[: -len(ext)]
    if name.endswith(_KEY_EXT) or _KEY_STEM.fullmatch(name):
        return "key"
    if any(p in _SECRET_DIRS for p in parts):
        return "secret"
    if name.endswith(_EXAMPLE):  # .env.example gehört zum Projekt und enthält Platzhalter
        return None
    if name == ".env" or name.startswith(".env.") or name.endswith(_SECRET_EXT) or ".env." in name:
        return "secret"
    if name in _SECRET_NAMES or _SECRET_STEM.fullmatch(name) or \
            (name.startswith(("service-account", "service_account")) and name.endswith(".json")):
        return "secret"
    return None


class KeyScan:
    """Privater Schlüssel unter harmlosem Namen, dieselbe Regel wie im Diff (_KEYBLOCK, auch nach _squash), stückweise
    über die ganze Datei: am Anfang 'key', weiter hinten (z. B. in Testdaten) 'secret'. Von jedem Stück bleibt ein Rest
    stehen, länger als jede Marke. Eine angefangene Steuerfolge wartet auf das nächste Stück."""

    KEEP = 128                   # länger als jeder Treffer von _KEYBLOCK
    ESCAPE = 2200                # länger als jede Folge, die _ESC entfernt

    def __init__(self) -> None:
        self.decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        self.start: bool | None = None
        self.wait = self.raw = self.flat = ""
        self.found = False

    def feed(self, data: bytes, final: bool = False) -> None:
        if self.start is None:
            head = _squash(data[:SNIFF].decode("utf-8", "replace")).lstrip()
            self.start = _KEYBLOCK.match(head) is not None
        text, self.wait = self.wait + self.decode(data, final), ""
        i = -1 if final else text.rfind("\x1b", max(0, len(text) - self.ESCAPE))
        if i >= 0:
            text, self.wait = text[:i], text[i:]
        raw, flat = self.raw + text, self.flat + _squash(text)
        self.found = self.found or bool(_KEYBLOCK.search(raw) or _KEYBLOCK.search(flat))
        self.raw, self.flat = raw[-self.KEEP:], flat[-self.KEEP:]

    @property
    def result(self) -> str | None:
        return "key" if self.start else "secret" if self.found else None


def sensitive_content(data: bytes) -> str | None:
    """KeyScan für eine ganz gelesene Datei."""
    scan = KeyScan()
    scan.feed(data, True)
    return scan.result


def is_binary_name(name: str) -> bool:
    return _norm(name).rpartition(".")[2] in BINARY_EXT if "." in name else False


def name_ok(name: str) -> bool:
    """Lässt sich der Name unverändert als Text hin- und zurückschicken? (Kein kaputtes UTF-8, keine Steuerzeichen.)"""
    try:
        size = len(name.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return 0 < size <= MAX_COMPONENT and name not in (".", "..") and "/" not in name and not _CTRL.search(name)


def show_name(name: str) -> str:
    """Nicht darstellbaren Namen maskiert zeigen (nur Anzeige, damit öffnet niemand etwas)."""
    s = name.encode("utf-8", "backslashreplace").decode("utf-8")
    return _CTRL.sub(lambda m: f"\\x{ord(m.group()):02x}", s)


def check_path(path: Any, *, empty: bool = False) -> list[str]:
    """Pfad unter dem Projekt → Komponenten. Absolut, leer, `.`, `..`, Steuerzeichen, kaputtes Unicode, zu lang oder zu
    tief: abgelehnt. Nichts wird still bereinigt."""
    if not isinstance(path, str):
        raise ViewError("bad_path")
    if path == "" and empty:
        return []
    parts = path.split("/")
    if len(parts) > MAX_DEPTH or not all(name_ok(p) for p in parts) or len(path.encode("utf-8")) > MAX_PATH:
        raise ViewError("bad_path")
    if any(_norm(p) in VCS for p in parts):
        raise ViewError("internal")
    return parts


# ------------------------------------------------------------------ Deskriptoren
@dataclass(frozen=True)
class Base:
    """Geprüfter Projektordner. Alles Weitere geht von fd aus."""
    fd: int
    dev: int
    mnt: int
    pinned: bool


def _oserror(exc: OSError) -> ViewError:
    if exc.errno in (errno.ENOENT, errno.ESTALE):
        return ViewError("not_found")
    if exc.errno in (errno.EACCES, errno.EPERM):
        return ViewError("denied")
    if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EXDEV, errno.EINVAL, errno.ENXIO):
        return ViewError("unsafe")
    return ViewError("io")


@contextlib.contextmanager
def open_base(reg: pj.Registry, pid: Any) -> Iterator[Base]:
    if not isinstance(pid, str) or not _ID_P.fullmatch(pid):
        raise ViewError("project")
    try:
        try:
            pinned = reg.get(pid)["ino"] is not None
        except OSError:          # Zustandsordner fehlt oder ist nicht lesbar: das liegt nicht am Projekt
            raise ViewError("registry") from None
        fd = reg.open_project(pid)
    except pj.ProjectMoved:
        raise ViewError("moved") from None
    except pj.RegistryError:
        raise ViewError("registry") from None
    except pj.ProjectError as exc:
        raise ViewError("project", str(exc)[:300]) from None
    except OSError as exc:
        raise _oserror(exc) from None
    try:
        mnt = pj._mnt_id(fd)
        if mnt is None:          # ohne /proc lässt sich die Mount-Grenze nicht prüfen
            raise ViewError("unsafe")
        yield Base(fd, os.fstat(fd).st_dev, mnt, pinned)
    finally:
        os.close(fd)


def open_subdir(dfd: int, name: str, base: Base) -> int:
    """Einen Unterordner öffnen. O_DIRECTORY|O_NOFOLLOW öffnet nie Symlink, FIFO oder Gerät."""
    fd = os.open(name, fs.O_DIR, dir_fd=dfd)
    try:
        if os.fstat(fd).st_dev != base.dev or pj._mnt_id(fd) != base.mnt:
            raise ViewError("unsafe")
        return fd
    except BaseException:
        os.close(fd)
        raise


def walk(base: Base, parts: list[str]) -> int:
    """Ordner parts unter dem Projekt öffnen (Aufrufer schließt)."""
    fd = os.dup(base.fd)
    try:
        for p in parts:
            nfd = open_subdir(fd, p, base)
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _reopen(pfd: int) -> int:
    """Genau die Inode hinter dem O_PATH-Deskriptor lesend öffnen (eigener Name für Tests)."""
    return os.open(f"/proc/self/fd/{pfd}", os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)


def open_regular(dfd: int, name: str, base: Base, limit: int) -> tuple[int, os.stat_result]:
    """Reguläre Datei öffnen, ohne je etwas anderes zu öffnen. (fd, stat)."""
    pfd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
    try:
        st = os.fstat(pfd)
        if not stat.S_ISREG(st.st_mode) or pj._mnt_id(pfd) != base.mnt:
            raise ViewError("unsafe")
        if st.st_nlink > 1:
            raise ViewError("hardlink")
        if st.st_size > limit:
            raise ViewError("too_large")
        fd = _reopen(pfd)
        try:
            now = os.fstat(fd)
            if (now.st_dev, now.st_ino) != (st.st_dev, st.st_ino) or not stat.S_ISREG(now.st_mode):
                raise ViewError("unsafe")
            if now.st_nlink > 1:
                raise ViewError("hardlink")
            return fd, now
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(pfd)


def _pread(fd: int, size: int, offset: int) -> bytes:
    """Genau size Byte lesen, weniger nur am Dateiende."""
    out = bytearray()
    while len(out) < size:
        b = os.pread(fd, size - len(out), offset + len(out))
        if not b:
            break
        out += b
    return bytes(out)


def _version(st: os.stat_result) -> str:
    return hashlib.sha256(f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}".encode()).hexdigest()[:16]


# ------------------------------------------------------------------ Dateibaum
def _kind(st: os.stat_result, dev: int) -> str:
    m = st.st_mode
    if stat.S_ISDIR(m):
        return "dir" if st.st_dev == dev else "mount"
    if stat.S_ISREG(m):
        return "hardlink" if st.st_nlink > 1 else "file"
    for test, name in ((stat.S_ISLNK, "symlink"), (stat.S_ISFIFO, "fifo"), (stat.S_ISSOCK, "socket"),
                       (stat.S_ISCHR, "device"), (stat.S_ISBLK, "device")):
        if test(m):
            return name
    return "other"


def list_dir(base: Base, path: Any) -> dict:
    """Ein Ordner, eine Ebene. Jeder Eintrag wird nur mit lstat betrachtet, nichts wird geöffnet."""
    parts = check_path(path, empty=True)
    end = time.monotonic() + LIST_SECONDS
    entries: list[dict] = []
    truncated = False
    fd = walk(base, parts)
    try:
        with os.scandir(fd) as it:
            for e in it:
                if len(entries) >= LIST_ENTRIES or time.monotonic() > end:
                    truncated = True
                    break
                try:
                    st = os.stat(e.name, dir_fd=fd, follow_symlinks=False)
                except OSError:
                    continue                    # inzwischen weg
                kind = _kind(st, base.dev)
                ok = name_ok(e.name)
                rel = "/".join([*parts, e.name])
                if kind in ("dir", "file") and _norm(e.name) in VCS:
                    kind = "vcs"
                elif kind == "file" and is_binary_name(e.name):
                    kind = "binary"
                # Öffnen geht nur, wo check_path und open_regular es auch zulassen
                can = ok and kind in ("dir", "file") and len(parts) < MAX_DEPTH and \
                    len(rel.encode("utf-8", "replace")) <= MAX_PATH
                entries.append({"name": e.name if ok else show_name(e.name), "type": kind, "open": can,
                                "size": st.st_size if stat.S_ISREG(st.st_mode) else None,
                                "secret": sensitive(rel) if kind != "vcs" else None})
    finally:
        os.close(fd)
    entries.sort(key=lambda x: (x["type"] != "dir", x["name"].casefold(), x["name"]))
    return {"path": "/".join(parts), "entries": entries, "truncated": truncated, "pinned": base.pinned}


# ------------------------------------------------------------------ Datei lesen
def _int(v: Any, default: int, top: int) -> int:
    if v is None:
        return default
    if type(v) is not int or not 0 <= v <= top:
        raise ViewError("bad_request")
    return v


def _utf8_end(data: bytes) -> int:
    """Länge ohne ein am Ende angeschnittenes UTF-8-Zeichen."""
    for back in range(1, min(4, len(data)) + 1):
        b = data[-back]
        if b < 0x80:
            return len(data)
        if b >= 0xC0:
            need = 2 if b < 0xE0 else 3 if b < 0xF0 else 4
            return len(data) - back if need > back else len(data)
    return len(data)


def _read_checked(fd: int, offset: int) -> tuple[bytes, bytes, bytes, str | None]:
    """(Anfang, Byte vor offset, Abschnitt ab offset, Ergebnis von KeyScan). Ein Durchgang durch die ganze Datei: Der
    Abschnitt besteht aus genau den geprüften Bytes. Nichts wird gemerkt, jede Anfrage prüft neu."""
    scan, end = KeyScan(), time.monotonic() + SCAN_SECONDS
    want = max(0, offset - 1)
    head, part, pos, late, done = b"", bytearray(), 0, False, False
    while not done:
        data = _pread(fd, SCAN_STEP, pos)
        head = head if pos else data[:SNIFF]
        part += data[max(0, want - pos):max(0, offset + CHUNK - pos)]
        pos += len(data)
        done = len(data) < SCAN_STEP
        if pos > MAX_VIEW:                      # beim Lesen gewachsen
            raise ViewError("changed")
        if not late:
            scan.feed(data, done)
            late = not done and time.monotonic() > end
    return head, bytes(part[:offset - want]), bytes(part[offset - want:]), scan.result or ("secret" if late else None)


def read_file(base: Base, path: Any, *, offset: Any = None, line: Any = None, version: Any = None, reveal: Any = None,
              on_reveal: Callable[[str], None] | None = None) -> dict:
    """Ein Abschnitt einer Textdatei ab Byte offset. line ist die Nummer der ersten Zeile (zählt die Seite mit, der
    Server bleibt zustandslos). version aus der vorigen Antwort: hat sich die Datei geändert, gibt es 409 statt eines
    Gemischs aus zwei Ständen. on_reveal wird vor der Ausgabe einer Datei mit Zugangsdaten aufgerufen (Audit)."""
    parts = check_path(path)
    offset, line = _int(offset, 0, MAX_VIEW), _int(line, 1, MAX_VIEW + 1)
    if version is not None and not (isinstance(version, str) and _VERSION.fullmatch(version)):
        raise ViewError("bad_request")
    if reveal is not None and type(reveal) is not bool:
        raise ViewError("bad_request")
    rel = "/".join(parts)
    mark = sensitive(rel)
    if mark == "key":
        raise ViewError("key")
    if mark and not reveal:
        raise ViewError("secret")
    if is_binary_name(parts[-1]):
        raise ViewError("binary")
    dfd = walk(base, parts[:-1])
    try:
        fd, st = open_regular(dfd, parts[-1], base, MAX_VIEW)
    finally:
        os.close(dfd)
    try:
        ver = _version(st)
        if version is not None and version != ver:
            raise ViewError("changed")
        head, before, data, found = _read_checked(fd, offset)
        starts_mid = before not in (b"\n", b"")
        if _version(os.fstat(fd)) != ver:       # während des Lesens geändert
            raise ViewError("changed")
    finally:
        os.close(fd)
    if b"\0" in head or b"\0" in data:
        raise ViewError("binary")
    if found == "key":
        raise ViewError("key")
    if found and not reveal:
        raise ViewError("secret")
    mark = mark or found
    if mark and on_reveal:
        on_reveal(rel)                          # erst Audit, dann Inhalt: schlägt es fehl, gibt es nichts
    eof = offset + len(data) >= st.st_size
    if not eof:
        cut = data.rfind(b"\n") + 1
        data = data[:cut] if cut else data[:_utf8_end(data) or len(data)]
    raw = data.split(b"\n", CHUNK_LINES)
    if len(raw) > CHUNK_LINES:                  # mehr Zeilen als erlaubt: der Rest kommt im nächsten Abschnitt
        rest = raw.pop()
        if rest:
            eof = False
        data = data[:len(data) - len(rest)]
    elif raw[-1] == b"":
        raw.pop()                               # Zeilenende am Schluss ist keine eigene leere Zeile
    lines, long, crlf, bad = [], [], False, False
    for i, r in enumerate(raw):
        if r.endswith(b"\r"):
            r, crlf = r[:-1], True
        try:
            s = r.decode("utf-8")
        except UnicodeDecodeError:
            s, bad = r.decode("utf-8", "replace"), True
        if len(s) > MAX_LINE:
            s = s[:MAX_LINE]
            long.append(i)
        lines.append(s)
    return {"path": rel, "size": st.st_size, "version": ver, "offset": offset, "line": line, "lines": lines, "long": long,
            "starts_mid": starts_mid, "next": None if eof else offset + len(data),
            "next_line": line + data.count(b"\n"), "crlf": crlf, "invalid_utf8": bad, "secret": mark}


# ------------------------------------------------------------------ Suche
@dataclass
class _Search:
    q: str
    fold: bool
    end: float
    hits: list[dict] = field(default_factory=list)
    entries: int = 0
    files: int = 0
    bytes: int = 0
    stop: str | None = None      # hits, entries, bytes, time
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1

    def late(self) -> bool:
        if self.stop is None and time.monotonic() > self.end:
            self.stop = "time"
        return self.stop is not None

    def has(self, text: str) -> bool:
        return self.q in (text.casefold() if self.fold else text)


def _snippet(s: _Search, text: str) -> str:
    """Ausschnitt um den Treffer. Verschiebt casefold die Stellen (z. B. ß), ist er nur ungefähr mittig."""
    if len(text) <= SEARCH_SNIPPET:
        return text
    pos = max(0, (text.casefold() if s.fold else text).find(s.q))
    a = max(0, min(pos - SEARCH_SNIPPET // 3, len(text) - SEARCH_SNIPPET))
    return text[a:a + SEARCH_SNIPPET]


def _search_file(s: _Search, dfd: int, name: str, rel: str, base: Base) -> None:
    try:
        fd, st = open_regular(dfd, name, base, SEARCH_FILE)
    except ViewError as exc:
        return s.skip("large" if exc.code == "too_large" else "special")
    except OSError:
        return s.skip("unreadable")
    try:
        if s.bytes + st.st_size > SEARCH_BYTES:
            s.stop = "bytes"
            return None
        data = _pread(fd, SEARCH_FILE + 1, 0)
        if len(data) != st.st_size or _version(os.fstat(fd)) != _version(st):   # nur ganz gelesen und unverändert
            return s.skip("unreadable")
    except OSError:
        return s.skip("unreadable")
    finally:
        os.close(fd)
    s.files += 1
    s.bytes += len(data)
    if b"\0" in data:
        return s.skip("binary")
    if sensitive_content(data):
        return s.skip("secret")
    if not s.has(data.decode("utf-8", "replace")):
        return None
    before: deque[int] = deque(maxlen=SEARCH_CONTEXT + 1)   # Anfänge der letzten Zeilen, vorn die älteste
    pos = found = 0
    for no, raw in enumerate(data.split(b"\n"), 1):
        before.append(pos)
        pos += len(raw) + 1
        if no % 1000 == 0 and s.late():
            return None
        text = raw.decode("utf-8", "replace").removesuffix("\r")
        if not s.has(text):
            continue
        if len(s.hits) >= SEARCH_HITS:
            s.stop = "hits"
            return None
        if found >= SEARCH_HITS_FILE:
            return s.skip("more")
        found += 1
        s.hits.append({"path": rel, "line": no, "text": _snippet(s, text),
                       "offset": before[0], "from_line": no - len(before) + 1})
    return None


def _search_dir(s: _Search, dfd: int, parts: list[str], base: Base) -> None:
    names = []
    with os.scandir(dfd) as it:
        for e in it:
            if s.entries >= SEARCH_ENTRIES:
                s.stop = "entries"
                break
            if s.entries % 256 == 0 and s.late():
                break
            s.entries += 1
            names.append(e.name)
    subdirs = []
    for name in sorted(names):
        if s.late() and s.stop != "entries":    # bei „entries“ das schon Aufgezählte noch ansehen
            return
        if s.stop == "entries" and time.monotonic() > s.end:
            return
        if not name_ok(name):
            s.skip("name")
            continue
        rel = "/".join([*parts, name])
        try:
            st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except OSError:
            continue
        kind = _kind(st, base.dev)
        if len(parts) >= MAX_DEPTH or len(rel.encode("utf-8")) > MAX_PATH:
            s.skip("deep")
        elif kind == "dir":
            if _norm(name) in SEARCH_SKIP:
                s.skip("folder")
            elif len(parts) + 1 >= MAX_DEPTH:
                s.skip("deep")
            else:
                subdirs.append(name)
        elif kind != "file" or _norm(name) in VCS:
            s.skip("special")
        elif sensitive(rel):
            s.skip("secret")
        elif is_binary_name(name):
            s.skip("binary")
        else:
            _search_file(s, dfd, name, rel, base)
            if s.stop in ("hits", "bytes", "time"):
                return
    for name in subdirs:                        # erst die Dateien dieses Ordners, dann die Unterordner
        if s.stop:
            return
        try:
            sub = open_subdir(dfd, name, base)
        except (OSError, ViewError):
            s.skip("special")
            continue
        try:
            _search_dir(s, sub, [*parts, name], base)
        finally:
            os.close(sub)


def search(base: Base, q: Any, *, case: Any = None) -> dict:
    """Einfache Textsuche in Textdateien. case: Groß- und Kleinschreibung beachten."""
    if not isinstance(q, str) or not SEARCH_MIN <= len(q) <= SEARCH_MAX or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", q):
        raise ViewError("bad_query")
    if case is not None and type(case) is not bool:
        raise ViewError("bad_request")
    try:
        q.encode("utf-8")
    except UnicodeEncodeError:
        raise ViewError("bad_query") from None
    s = _Search(q if case else q.casefold(), not case, time.monotonic() + SEARCH_SECONDS)
    fd = os.open(".", fs.O_DIR, dir_fd=base.fd)   # eigener Lesezeiger für scandir
    try:
        _search_dir(s, fd, [], base)
    finally:
        os.close(fd)
    return {"hits": s.hits, "files": s.files, "stopped": s.stop, "skipped": s.skipped, "pinned": base.pinned}


# ------------------------------------------------------------------ Änderungen einer Aufgabe (gespeicherter Diff)
_HUNK = re.compile(r"@@ -(\d{1,9})(?:,(\d{1,9}))? \+(\d{1,9})(?:,(\d{1,9}))? @@")


def _diff_path(raw: str) -> str | None:
    p = raw.split("\t", 1)[0].rstrip("\r").strip()
    if len(p) > 1 and p[0] == p[-1] == '"':
        p = p[1:-1]
    if p == "/dev/null":
        return None
    return p[2:] if p.startswith(("a/", "b/")) else p


def _new_file(old: str | None, new: str | None, known: bool) -> dict:
    marks = {sensitive(p) for p in (old, new) if p}
    secret = "key" if "key" in marks else "secret" if "secret" in marks else None if known else "unknown"
    status = "unknown" if not known else "added" if old is None else "deleted" if new is None else \
        "renamed" if old != new else "modified"
    return {"path": new or old or "", "old_path": old if old != new else None, "status": status, "secret": secret,
            "ambiguous": False, "added": 0, "removed": 0, "lines": []}


_GIT_META = re.compile(r"(?:index|old mode|new mode|deleted file mode|new file mode|similarity index|dissimilarity index|"
                       r"rename from|rename to|copy from|copy to) |Binary files ")


class _DiffParser:
    """Unified Diff in Dateien und Zeilen zerlegen. Gezählt wird nach dem Kopf jedes Abschnitts (@@ -a,b +c,d @@):
    Innerhalb eines Abschnitts ist „--- x“ eine gelöschte Zeile und kein neuer Dateikopf, sonst könnte der Inhalt einer
    Datei einen Dateiwechsel vortäuschen. Der gespeicherte Diff besteht aus Stücken und kann mitten in einem Abschnitt
    gekürzt sein. Darum gilt ein vollständiger Kopf (---, +++, @@) auch dann, wenn im Abschnitt noch Zeilen fehlen:
    „@@“ am Zeilenanfang kann kein Inhalt sein. Geht die Zählung genau mit diesen zwei Zeilen auf, ist beides möglich.
    Dann gilt es als Inhalt, der Eintrag ist als „ambiguous“ markiert und übernimmt den strengeren Schutz.
    Zeilen ohne erkennbare Datei kommen in einen Eintrag unbekannter Herkunft, den diff_view zurückhält.
    Zeile: [Art, alte Nummer, neue Nummer, Text], Art: ' ', '+', '-', '@' (Abschnitt), '~' (Hinweis)."""

    def __init__(self, text: str):
        self.cut = len(text) > DIFF_INPUT
        self.rows = text[:DIFF_INPUT].split("\n")
        if self.rows[-1] == "":
            self.rows.pop()
        self.files: list[dict] = []
        self.cur: dict | None = None
        self.old_left = self.new_left = self.old_no = self.new_no = self.total = 0
        self.long = False

    def put(self, kind: str, o: int | None, n: int | None, s: str) -> dict:
        if self.cur is None:
            self.cur = _new_file(None, None, False)
            self.files.append(self.cur)
        self.long = self.long or len(s) > MAX_LINE
        self.cur["lines"].append([kind, o, n, s])
        self.total += 1
        return self.cur

    def header_at(self, i: int) -> bool:
        r = self.rows
        return r[i].startswith("--- ") and i + 2 < len(r) and r[i + 1].startswith("+++ ") and \
            _HUNK.match(r[i + 2]) is not None

    def start_file(self, f: dict) -> None:
        if self.cur is not None and self.cur["status"] == "meta":
            f["lines"] = self.cur["lines"]      # Kopf von git gehört zu dieser Datei
            self.files[-1] = f
        else:
            self.files.append(f)
        self.cur = f
        self.old_left = self.new_left = 0

    def content(self, r: str) -> bool:
        """Zeile im Abschnitt. False: kann kein Inhalt sein, der Abschnitt ist zu Ende (gekürzt)."""
        k = r[:1]
        if k == "-" and self.old_left > 0:
            self.put("-", self.old_no, None, r[1:])["removed"] += 1
        elif k == "+" and self.new_left > 0:
            self.put("+", None, self.new_no, r[1:])["added"] += 1
        elif k in (" ", "") and self.old_left > 0 and self.new_left > 0:
            self.put(" ", self.old_no, self.new_no, r[1:])
        else:
            return False
        if k != "+":
            self.old_no, self.old_left = self.old_no + 1, self.old_left - 1
        if k != "-":
            self.new_no, self.new_left = self.new_no + 1, self.new_left - 1
        return True

    def step(self, i: int) -> int:
        """Zeile i verarbeiten, gibt die nächste Zeile zurück."""
        r = self.rows[i]
        if self.header_at(i):
            f = _new_file(_diff_path(r[4:]), _diff_path(self.rows[i + 1][4:]), True)
            if (self.old_left, self.new_left) != (1, 1) or self.cur is None:
                self.start_file(f)
                return i + 2
            self.cur["ambiguous"] = True
            if f["secret"] == "key" or self.cur["secret"] is None:
                self.cur["secret"] = f["secret"]
        if (self.old_left or self.new_left) and self.content(r):
            return i + 1
        m = _HUNK.match(r)
        if m:
            if self.cur is not None and self.cur["status"] == "meta":
                self.cur = None                 # Abschnitt ohne --- und +++: Herkunft unklar
            self.old_no, self.new_no = int(m[1]), int(m[3])
            self.old_left = 1 if m[2] is None else int(m[2])
            self.new_left = 1 if m[4] is None else int(m[4])
            self.put("@", None, None, r)
        elif r.startswith("\\ "):               # „\ No newline at end of file“ beendet den Abschnitt nicht
            self.put("~", None, None, r)
        elif r:
            self.old_left = self.new_left = 0
            if r.startswith("diff --git "):
                self.cur = None
                f = _new_file(None, r[11:], True)
                f["status"] = "meta"
                self.start_file(f)
            elif not _GIT_META.match(r) and self.cur is not None and self.cur["status"] != "unknown":
                self.cur = None                 # weder Inhalt noch bekannter Kopf: nicht der vorigen Datei zuschlagen
            self.put("~", None, None, r)
        return i + 1

    def parse(self) -> dict:
        i = 0
        while i < len(self.rows):
            if self.total >= DIFF_LINES or len(self.files) > DIFF_FILES:
                self.cut = True
                break
            i = self.step(i)
        for f in self.files:
            body = "\n".join(x[3] for x in f["lines"])
            if _KEYBLOCK.search(body) or _KEYBLOCK.search(_squash(body)):
                f["secret"] = "key"         # wie bei Kommandos: ein erkannter privater Schlüssel nie, auch nicht nach Klick
            f["key"] = _key("diff", f["path"], f["old_path"], f["lines"])
        return {"files": self.files[:DIFF_FILES], "truncated": self.cut, "long_lines": self.long}


def parse_diff(text: str, *, full: bool = False) -> dict:
    """full: Zeilen ungekürzt, nur zum Schwärzen. Gekürzt wird erst danach, sonst bliebe an der Schnittstelle der
    Anfang eines bekannten Werts stehen."""
    out = _DiffParser(text).parse()
    return out if full else cut_lines(out)


def cut_lines(out: dict) -> dict:
    for f in out["files"]:
        f["lines"] = [[k, o, n, s[:MAX_LINE]] for k, o, n, s in f["lines"]]
    return out


def diff_view(diff: Any, reveal: frozenset[str] = frozenset(), on_reveal: Callable[[str], None] | None = None,
              red: Redactor | None = None) -> dict:
    """Gespeicherten Diff einer Aufgabe für die Anzeige aufbereiten. Einträge mit Zugangsdaten und solche unbekannter
    Herkunft kommen ohne Zeilen („withheld“), bis ihr key (an den Inhalt gebunden) in reveal steht. 'key' nie. Alle
    anderen kommen geschwärzt (shown: redacted), das Original ebenso nur nach Klick und Audit (revealed)."""
    red = red or Redactor()
    d = diff if isinstance(diff, dict) else {}
    text = d.get("text")
    out = parse_diff(text if isinstance(text, str) else "", full=True)
    for f in out["files"]:
        f["shown"] = "plain"
        if f["secret"] is None:
            body = "\n".join(x[3] for x in f["lines"])
            masked = red.mask(body)
            if masked == body:
                f["withheld"] = False
                continue
            rows = None if masked is None else masked.split("\n")
            if f["key"] in reveal:
                if on_reveal:
                    on_reveal(f["path"])
                f["shown"], f["withheld"] = "revealed", False
            elif rows is not None and len(rows) == len(f["lines"]):
                f["shown"], f["withheld"] = "redacted", False
                f["lines"] = [[k, o, n, s] for (k, o, n, _), s in zip(f["lines"], rows, strict=True)]
            else:                                  # nicht sicher schwärzbar oder nicht mehr je Zeile zuzuordnen
                f["secret"], f["withheld"], f["lines"] = "secret", True, []
            continue
        f["withheld"] = f["secret"] == "key" or f["key"] not in reveal
        if f["withheld"]:
            f["lines"] = []
        elif f["secret"] and on_reveal:
            on_reveal(f["path"])
    return cut_lines(out)



# ------------------------------------------------------------------ Schwärzung von Kommandos, Ausgaben und Vorschauen
# Ohne Klick nie im Klartext. Muster und Werte kommen aus dem Bestand: nuorb_tasks._PREVIEW_SECRET, TOKEN_PATTERNS und
# die Werte aus Hermes' .env (env_secret_values) aus dem Panel. _EXTRA schließt nur Lücken darin: Werte in
# Anführungszeichen mit Leerzeichen, --password WERT, Zugangsdaten in URLs, weitere Token-Formen.
# Reihenfolge: erst der ganze Text, dann kürzen. Was sich nicht schwärzen lässt (zu lang, Zeit um, .env nicht lesbar,
# Wert nur nach Entfernen von Steuerzeichen erkennbar), bleibt verborgen. Im Zweifel wird zu viel geschwärzt. Freie
# Passwörter ohne Namen und unbekannte Token-Formen erkennt das nicht, das steht auch auf der Seite.
_SGR = re.compile(r"\x1b\[[0-9;:]{0,64}m")   # nur Farben weg; alle anderen Steuerfolgen bleiben und werden sichtbar
_ESC = re.compile(r"\x1b(?:\[[0-9;:?]{0,64}[ -/]{0,8}[@-~]|\][^\x07\x1b]{0,2000}(?:\x07|\x1b\\)?|.)?")
_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")
_KEYBLOCK = re.compile(r"-----(?:BEGIN|END) [A-Z0-9 ]{0,40}PRIVATE KEY|PuTTY-User-Key-File-")
_N = r"(?:token|key|pass|pwd|secret|auth|cookie|credential)"
_V = r"""(?:\\[^\n]*(?:\n[^\n]*)?|(?:"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?|[^\s"'])+)"""
_EXTRA = [re.compile(p, re.I | re.S) for p in (
    rf"(?P<k>{_N}[\w.-]{{0,40}}[ \t]{{0,8}}:[ \t]{{0,8}})(?![\s\\\"'])[^\n]+",             # Kopfzeilen, YAML: Rest der Zeile
    rf"(?P<k>{_N}[\w.-]{{0,40}}\\{{0,8}}[\"']?\]?\s{{0,8}}[:=]>?\s{{0,8}}){_V}",          # NAME=WERT, "name": "wert"
    rf"(?P<k>(?<!\w)--?[\w-]{{0,30}}{_N}[\w-]{{0,30}}[ \t]{{1,8}}){_V}",                    # --password WERT
    rf"(?P<k>(?<!\S)(?:--user|--proxy-user|-u)[ \t=]{{0,8}})(?=[\"']?[^\s:\"']{{0,200}}:){_V}",   # -u name:passwort
    rf"(?P<k>\bsshpass[ \t]{{1,8}}-p[ \t]{{0,8}}){_V}",
    rf"(?P<k>\b(?:mysql|mariadb)\w{{0,20}}\b[^\n|;&]{{0,200}}?[ \t]-p){_V}",
    r"(?P<k>\b[a-z][a-z0-9+.-]{0,20}://)[^\s\"']{1,500}@",                                # https://name:passwort@host
    r"\b(?:gh[pousr]_|github_pat_|glpat-|hf_|xox[abeprs]-|npm_|pypi-|AKIA|ASIA|AIza|SG\.|ya29\.)[\w.-]{8,}",
)]
REDACT_MAX = 16 << 10          # längere Texte werden nicht geschwärzt, sondern verborgen
REDACT_SECONDS = 3.0           # je Anfrage
EVENT_PREVIEWS = 150           # so viele Ereignisse zeigt die Seite
_SALT = secrets.token_bytes(32)


def _key(*parts: Any) -> str:
    """Kennung für „genau dieser Inhalt an genau dieser Stelle“. Mit Zufallswert, damit sich verborgene Werte damit
    nicht durchprobieren lassen. Nach einem Neustart des Panels gelten alte Klicks nicht mehr."""
    raw = json.dumps(parts, default=str).encode()
    return hashlib.blake2b(raw, digest_size=8, key=_SALT).hexdigest()


def _squash(text: str) -> str:
    """Text ohne Steuerfolgen und unsichtbare Zeichen (nur zum Prüfen, nie zur Anzeige)."""
    t = _UNSEEN.sub("", _ESC.sub("", text))
    drop = {ord(c): None for c in set(t) if c not in "\n\t\r" and unicodedata.category(c) in ("Cc", "Cf")}
    return t.translate(drop) if drop else t


class Redactor:
    """Schwärzung für eine Anfrage. known: bekannte geheime Werte, patterns: Muster des Panels. Liefert einer der
    beiden einen Fehler, bleibt alles verborgen."""

    def __init__(self, known: Callable[[], list[str]] = list, patterns: Callable[[], list[re.Pattern[str]]] = list):
        self.ready = False
        self.known: list[str] = []
        self.patterns: list[re.Pattern[str]] = []
        self.cache: dict[str, str | None] = {}
        try:
            self.known = sorted((v for v in known() if len(v) >= 8), key=len, reverse=True)
            self.patterns = list(patterns())
            self.ready = True
        except Exception as exc:   # noqa: BLE001 (Panel-Haken, z. B. Dateidienst weg: verborgen statt Klartext)
            print(f"[nuorb-admin] Code-Ansicht: Schwärzung nicht verfügbar ({type(exc).__name__})", flush=True)
        self.end = time.monotonic() + REDACT_SECONDS

    def _apply(self, text: str) -> str:
        for v in self.known:
            text = text.replace(v, "***")
        tail = re.sub(r"(?:\.\.\.|…)\Z", "", text)
        for v in self.known:                    # Hermes kürzt: am Ende kann der Anfang eines Werts stehen
            n = next((n for n in range(min(len(v), len(tail)), 3, -1) if tail.endswith(v[:n])), 0)
            if n:
                text = tail = tail[:-n] + "***"
        for p in _EXTRA:
            text = p.sub(lambda m: (m.groupdict().get("k") or "") + "***", text)
        text = nt._PREVIEW_SECRET.sub(lambda m: (m.group("k") or "") + "***", text)
        for p in self.patterns:
            text = p.sub(lambda m: (m.group(1) if m.groups() else "") + "***", text)
        return text

    def mask(self, text: str) -> str | None:
        """Geschwärzter Text (nicht gekürzt) oder None: nur nach Klick."""
        if not text:
            return ""
        if not self.ready or len(text) > REDACT_MAX:
            return None
        if text not in self.cache:
            if time.monotonic() > self.end:
                return None
            flat = _squash(text)
            self.cache[text] = None if flat != text and self._apply(flat) != flat else self._apply(text)
        return self.cache[text]


def _file_marks(cmd: str) -> set[str | None]:
    """Nennt das Kommando Dateien mit Zugangsdaten oder Schlüsseln? (sensitive() je Wort, auch ohne Anführungszeichen)"""
    return {sensitive(w.rstrip("*?")) for c in (cmd, re.sub(r"[\"'\\]", "", cmd))
            for w in re.split(r"[\s\"'`=;|&<>(){},:@]+", c[:REDACT_MAX])}


_JSON_ESC = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))')
_JSON_CHAR = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class Shown(NamedTuple):
    """Ungekürzter Text. esc: abgeschnittenes oder sonst nicht zerlegtes JSON, für die Anzeige werden die Maskierungen
    aufgelöst. Geschwärzt wird davor und danach: Nur der Rohtext hat noch die richtigen Anführungszeichen, nur der
    aufgelöste Text zeigt, was in verschachteltem JSON steht."""
    raw: str
    esc: bool = False

    def plain(self, s: str) -> str:
        if self.esc:
            s = _JSON_ESC.sub(lambda m: chr(int(m[1], 16)) if m[1] else _JSON_CHAR.get(m[2], m[2]), s)
        return _SGR.sub("", s)

    @property
    def text(self) -> str:
        return self.plain(self.raw)

    def masked(self, red: Redactor) -> str | None:
        first = red.mask(self.raw if self.esc else self.text)
        return red.mask(self.plain(first)) if first is not None and self.esc else first


def guard(where: tuple, raw: tuple, command_: Shown, output_: Shown, red: Redactor, reveal: frozenset[str],
          on_reveal: Callable[[str], None] | None) -> dict:
    """Ein Kommando mit Ausgabe (oder eine Vorschau) für die Anzeige. where: Stelle, raw: Inhalt wie gespeichert.
    shown: plain (nichts zu schwärzen), redacted, hidden (mindestens ein Text fehlt ganz), revealed (Original nach
    Klick) oder key (privater Schlüssel, nie). key: Kennung für den Klick oder None. blocked: Ausgabe nie, weil das
    Kommando eine Schlüsseldatei nennt."""
    def cut(s: str) -> str:
        return s[:TERM_TEXT]
    command, output = command_.text, output_.text
    for t in (command, output, *(_full(r) for r in raw)):
        if _KEYBLOCK.search(t) or _KEYBLOCK.search(_squash(t)):
            return {"command": "", "output": "", "shown": "key", "key": None, "blocked": False, "cut": False}
    marks = _file_marks(command)
    blocked = "key" in marks and bool(output)
    if blocked:
        output, output_ = "", Shown("")
    cmd, out = command_.masked(red), output_.masked(red)
    if "secret" in marks and output:
        out = None
    base = {"key": None, "blocked": blocked}
    if cmd == command and out == output:
        return base | {"command": cut(command), "output": cut(output), "shown": "plain",
                       "cut": max(len(command), len(output)) > TERM_TEXT}
    key = _key(where, raw)
    if key in reveal:
        if on_reveal:
            on_reveal(f"task entry {key}")      # erst Audit, dann Original
        return base | {"command": cut(command), "output": cut(output), "shown": "revealed",
                       "cut": max(len(command), len(output)) > TERM_TEXT}
    return base | {"key": key, "command": cut(cmd or ""), "output": cut(out or ""),
                   "shown": "hidden" if cmd is None or out is None else "redacted",
                   "cut": max(len(cmd or ""), len(out or "")) > TERM_TEXT}


# ------------------------------------------------------------------ Kommandoausgaben einer Aufgabe (nur lesend)
def _full(v: Any) -> str:
    return v if isinstance(v, str) else "" if v is None else json.dumps(v, ensure_ascii=False, default=str)


def _text(v: Any) -> Shown:
    s = _full(v)
    return Shown(s, re.match(r'\s{0,100}\{\s{0,100}"', s) is not None)


def _term_result(preview: Any) -> tuple[Shown, int | None, bool]:
    """Ergebnis eines Kommandos: JSON mit output und exit_code (Hermes), sonst der Text. Hermes kürzt die Vorschau auf
    500 Zeichen, dann ist es meist kein vollständiges JSON mehr (dritter Wert: abgeschnitten)."""
    res: Any = preview
    if isinstance(preview, str):
        try:
            res = json.loads(preview)
        except (ValueError, RecursionError):
            res = None
    if isinstance(res, dict) and "output" in res:
        err, code = res.get("error"), res.get("exit_code")
        out = "\n".join(t for t in (_full(res["output"]), err if isinstance(err, str) else "") if t)
        return Shown(out), code if type(code) is int and abs(code) < 1 << 31 else None, False
    return _text(preview), None, isinstance(preview, str) and res is None and preview.lstrip().startswith("{")


def terminal_view(events: Any, red: Redactor | None = None, reveal: frozenset[str] = frozenset(),
                  on_reveal: Callable[[str], None] | None = None) -> dict:
    """Kommandos und Ausgaben aus den Aufgabenereignissen (action.started, action.finished), älteste zuerst, alle
    durch guard()."""
    red = red or Redactor()
    entries: list[dict] = []
    open_: dict[str, dict] = {}
    for e in events if isinstance(events, list) else []:
        d = e.get("data") if isinstance(e, dict) else None
        if not isinstance(d, dict) or e.get("type") not in ("action.started", "action.finished", "action.unknown"):
            continue
        aid, tool = str(d.get("id"))[:200], d.get("tool")
        if e["type"] == "action.started":
            if tool in TERM_TOOLS:
                open_[aid] = {"ts": e.get("ts"), "tool": tool, "exit_code": None, "state": "running", "cut": False,
                              "_where": ("term", aid, e.get("seq"), e.get("ts")), "_raw": (d.get("preview"), None),
                              "_text": (_text(d.get("preview")), Shown(""))}
                entries.append(open_[aid])
            continue
        x = open_.pop(aid, None)
        if x is None:
            continue
        if e["type"] == "action.unknown":
            x["state"] = "unknown"
            continue
        out, x["exit_code"], x["cut"] = _term_result(d.get("preview"))
        x["_raw"], x["_text"] = (x["_raw"][0], d.get("preview")), (x["_text"][0], out)
        x["state"] = "failed" if d.get("error") or x["exit_code"] not in (None, 0) else "done"
    out_entries = []
    for x in entries[-TERM_ENTRIES:]:
        cmd, out = x.pop("_text")
        g = guard(x.pop("_where"), x.pop("_raw"), cmd, out, red, reveal, on_reveal)
        out_entries.append(x | g | {"cut": x["cut"] or g["cut"]})
    return {"entries": out_entries, "truncated": len(entries) > TERM_ENTRIES}


def preview_view(events: Any, red: Redactor, reveal: frozenset[str] = frozenset(),
                 on_reveal: Callable[[str], None] | None = None) -> dict[str, dict]:
    """Vorschauen für die Ereignisliste. Schlüssel: seq|Art|Stelle, die Stelle im Datensatz von hinten gezählt. So passt
    sie auch, wenn die Seite vorn weniger Ereignisse hat als der Server (coding.js: NuCode.eventKeys)."""
    rows = [e for e in (events if isinstance(events, list) else []) if isinstance(e, dict)][-EVENT_PREVIEWS:]
    out: dict[str, dict] = {}
    count: dict[str, int] = {}
    for e in reversed(rows):
        typ, seq, d = e.get("type"), e.get("seq"), e.get("data")
        if typ not in ("action.started", "approval.pending") or type(seq) is not int:
            continue
        count[f"{seq}|{typ}"] = n = count.get(f"{seq}|{typ}", 0) + 1
        if not isinstance(d, dict):
            continue
        v = d.get("preview") if typ == "action.started" else d.get("command") or d.get("description")
        if v:
            where = ("event", seq, typ, n)
            out[f"{seq}|{typ}|{n}"] = guard(where, (v,), _text(v), Shown(""), red, reveal, on_reveal)
    return out


def task_view(detail: dict, reveal: Any = None, on_reveal: Callable[[str], None] | None = None,
              red: Redactor | None = None) -> dict:
    """Änderungen, Kommandoausgaben und Vorschauen aus der Antwort von TasksService.detail_raw. Fehlende oder schon
    gefilterte Felder sind erlaubt."""
    if reveal is None:
        reveal = []
    if not isinstance(reveal, list) or len(reveal) > 50 or \
            not all(isinstance(k, str) and _VERSION.fullmatch(k) for k in reveal):
        raise ViewError("bad_request")
    red, keys, events = red or Redactor(), frozenset(reveal), detail.get("events")
    return {"diff": diff_view((detail.get("task") or {}).get("diff"), keys, on_reveal, red),
            "terminal": terminal_view(events, red, keys, on_reveal),
            "previews": preview_view(events, red, keys, on_reveal)}


# ------------------------------------------------------------------ Routen (nur Panel)
OPS: dict[str, frozenset[str]] = {
    "list": frozenset({"path"}),
    "read": frozenset({"path", "offset", "line", "version", "reveal"}),
    "search": frozenset({"q", "case"}),
}


def run(reg: pj.Registry, pid: Any, op: str, body: dict, on_reveal: Callable[[str], None]) -> dict:
    """Eine Anfrage an ein Projekt (blockierend, im Thread aufrufen)."""
    if op not in OPS or set(body) - OPS[op]:
        raise ViewError("bad_request")
    slot = _search_slot if op == "search" else _view_slots
    if not slot.acquire(blocking=False):
        raise ViewError("busy")
    try:
        with open_base(reg, pid) as base:
            if op == "list":
                return list_dir(base, body.get("path", ""))
            if op == "search":
                return search(base, body.get("q"), case=body.get("case"))
            return read_file(base, body.get("path"), offset=body.get("offset"), line=body.get("line"),
                             version=body.get("version"), reveal=body.get("reveal"), on_reveal=on_reveal)
    except OSError as exc:
        raise _oserror(exc) from None
    finally:
        slot.release()


HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}


def reply(data: dict, status: int = 200) -> Response:
    """JSON nur mit ASCII: Einzelne Surrogate aus Ereignissen ließen sich als UTF-8 nicht schreiben (Fehler 500)."""
    return Response(json.dumps(data), status_code=status, media_type="application/json", headers=HEADERS)


async def _body(request: Request) -> dict:
    raw = bytearray()
    async for part in request.stream():
        raw += part
        if len(raw) > MAX_BODY:
            raise ViewError("too_large_request")
    try:
        d = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise ViewError("bad_request") from None
    if not isinstance(d, dict):
        raise ViewError("bad_request")
    return d


def routes(adm: Any, registry: Callable[[], pj.Registry], task_detail: Callable[[str, int], dict],
           tr: Callable[[str, str], str] = lambda de, en: de) -> list:
    """Routen für admin_main.NEW. adm: Panel-Server (session_of, who, audit). Alles per POST, auch das Lesen: Damit gilt
    der CSRF-Schutz des Panels (Kopf X-NuOrb, Origin), und Pfade und Suchtexte stehen in keiner Adresse und damit in
    keinem Zugriffsprotokoll. Die Anmeldung prüft die Middleware des Panels, hier noch einmal (wie docker_part)."""
    from fastapi.routing import APIRoute

    import tasks_api  # Fehlerabbildung der Aufgaben (gesperrt, unbekannt, Speicher weg)

    def auditor(request: Request, what: str) -> Callable[[str], None]:
        who = adm.who(request)

        def note(path: str) -> None:
            try:
                adm.audit(who, f"Code view: possible credentials shown: {what} {ascii(path[:300])}")
            except OSError:
                raise ViewError("audit") from None
        return note

    async def answer(request: Request, fn: Callable[[dict], Any]) -> Any:
        try:
            if adm.session_of(request) is None:
                raise ViewError("login")
            res = await fn(await _body(request))
        except ViewError as exc:
            status, de, en = ERRORS[exc.code]
            return reply({"detail": exc.detail or tr(de, en), "code": exc.code}, status)
        if not isinstance(res, dict):
            return res                          # fertige Fehlerantwort der Aufgaben
        return reply(res)

    async def project_view(pid: str, op: str, request: Request):
        return await answer(request, lambda b: asyncio.to_thread(run, registry(), pid, op, b, auditor(request, pid)))

    async def task(tid: str, request: Request):
        async def fn(body: dict) -> Any:
            if not _ID_T.fullmatch(tid) or set(body) - {"reveal"}:
                raise ViewError("bad_request")
            if not _view_slots.acquire(blocking=False):
                raise ViewError("busy")
            try:
                detail = await tasks_api._call(task_detail, tid, TASK_EVENTS)
                if not isinstance(detail, dict):
                    return detail
                return await asyncio.to_thread(
                    lambda: task_view(detail, body.get("reveal"), auditor(request, tid),
                                      Redactor(lambda: adm.env_secret_values(), lambda: adm.TOKEN_PATTERNS)))
            finally:
                _view_slots.release()
        return await answer(request, fn)

    return [
        APIRoute("/api/code/projects/{pid}/{op}", project_view, methods=["POST"]),
        APIRoute("/api/code/tasks/{tid}", task, methods=["POST"]),
    ]
