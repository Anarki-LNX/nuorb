#!/usr/bin/env python3
"""NuOrb: Sicherung und Rücknahme für die Testskripte (Review Welle 3b X9). Läuft als root IM TESTCONTAINER, der Text
kommt per stdin:  docker exec -i -u root C python -I - <befehl> <lauf> …   (Aufrufer: e2e_host.py, nie von Hand).

Grundsätze:
  * Ein Protokoll je Container (JOURNAL, root 0700 im Zustands-Volume, hermes und nuorb kommen nicht hinein). Es
    entsteht atomar samt Inhalt (rename auf einen festen Namen): Gibt es schon eins, läuft ein anderer Test oder ein
    abgebrochener hat Reste hinterlassen. Jeder Befehl nennt seine Laufkennung und wird sonst abgelehnt.
  * Erst steht im Protokoll, was gleich geändert wird und wie es danach aussieht (Fingerabdruck), dann wird geändert.
    Ein Abbruch an jeder Stelle, auch kill -9, bleibt so nachvollziehbar.
  * Originale werden nie gelöscht oder überschrieben, bevor sie gesichert sind: Ersetztes wird im selben Ordner
    umbenannt (Inhalt, Rechte, Besitzer und Zeit bleiben), geänderte Dateien liegen zusätzlich als Kopie im Protokoll.
  * Zurückgesetzt wird nur, was noch genau so aussieht, wie es der Test hinterlassen hat. Getauscht wird mit
    renameat2 (EXCHANGE, NOREPLACE) und danach noch einmal geprüft: Eine fremde Änderung wird nie überschrieben. Sie
    bleibt liegen, die Sicherung auch, und die Ausgabe nennt beides (KONFLIKT).
  * Nur über Deskriptoren (nuorb_fsops), kein Symlink wird verfolgt.

Fingerabdruck: fehlt | link:<uid>:<gid>:<ziel> | datei:<modus>:<uid>:<gid>:<sha256> | ordner:<sha256 über alles darin>

Änderungen, die Produkt und Test zusammen machen (z. B. config.yaml beim Umschalten des Werkzeugmodus), haben keinen
vorhersagbaren Hash. Dafür gibt es „oeffnen“ und „merken“: Der Stand wird nur übernommen, wenn er sich vom Original
allein in genau den Werten unterscheidet, die Test und Produkt schreiben (NEUTRAL, CONTENT, _targets_ok). Nach kill -9 gilt das nicht mehr, dann zählen nur
die schon vermerkten Fingerabdrücke."""
from __future__ import annotations

import base64
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import sys
import time

PREFIX = os.environ.get("NUORB_E2E_PREFIX", "")          # nur Unit-Tests: alles unter einem Testordner
sys.path.insert(0, os.environ.get("NUORB_E2E_APP", "/opt/nuorb/app"))
import nuorb_fsops as fs  # noqa: E402

BASE, JOURNAL, FILE = "/opt/nuorb-state", ".e2e-lauf", "lauf.json"
DATA, QUARANTINE = "/opt/data", "nuorb-quarantine"
RUN_RE = re.compile(r"[0-9a-f]{12}")
ID_RE = re.compile(r"[a-z0-9-]{1,40}")
NOREPLACE, EXCHANGE = 1, 2
MAX_FILE, MAX_TREE = 16 << 20, 64 << 20
# Sicherungen der Skripte vor X9 (ohne Laufkennung und Hash): nie ungeprüft zurückspielen
OLD_LEFT = ("/opt/nuorb-state/policy/.rules.e2e-original", "/opt/nuorb-state/policy/.rules.e2e",
            "/opt/nuorb-state/nuorb/llmproxy/.targets.e2e-original", "/opt/data/.config.yaml.e2e-w1",
            "/opt/nuorb-state/policy/.rules.e2e13", "/opt/data/nuorb.weg-e2e")
S6LOG_RE = re.compile(r"current|previous|lock|state|newstate|processed|@[0-9a-f]{24}\.[su]")
CACHE_RE = re.compile(r"[a-z]+-[A-Za-z0-9._-]{1,100}\.json(\.neu)?")   # Zwischenspeicher des Wetters


class Stop(Exception):
    """Abbruch mit Grund. Bis dahin ist nichts verändert oder schon wieder zurückgenommen."""


# ------------------------------------------------------------------ Dateisystem
def renameat2(src: str, dst: str, dfd: int, flags: int) -> None:
    fn = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if fn is None:
        raise Stop("renameat2 fehlt, sicheres Tauschen nicht möglich")
    if fn(dfd, os.fsencode(src), dfd, os.fsencode(dst), flags) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), dst)


@contextlib.contextmanager
def parent(path: str):
    """(Deskriptor des Elternordners, Name). FileNotFoundError, wenn es den Ordner nicht gibt."""
    head, name = os.path.split(path)
    dfd = fs.open_dir(PREFIX + head)
    lock = -1
    try:
        if os.path.basename(head) == "llmproxy":          # Vergleichen und Schreiben ganz unter der Sperre des Produkts
            lock = state_lock(dfd, head)
        yield dfd, name
    finally:
        if lock >= 0:
            os.close(lock)
        os.close(dfd)


def state_lock(dfd: int, head: str) -> int:
    """Dieselbe Sperre wie nuorb_llmproxy.state_lock (llmproxy/.lock). Sie wird nie gelöscht und ist kein Testrest.
    Fehlt sie, erscheint sie in einem Schritt fertig: leer, 0600, Besitzer wie der Ordner. Nicht verschachteln."""
    own = os.fstat(dfd)
    for _ in range(2):
        try:
            fd = os.open(".lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
            break
        except FileNotFoundError:
            new = os.open(".", os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=dfd)
            try:
                os.fchown(new, own.st_uid, own.st_gid)
                os.fchmod(new, 0o600)
                with contextlib.suppress(FileExistsError):   # das Produkt war schneller
                    os.link(f"/proc/self/fd/{new}", ".lock", dst_dir_fd=dfd, follow_symlinks=True)
            finally:
                os.close(new)
        except OSError as exc:
            raise Stop(f"{head}/.lock ist nicht benutzbar ({exc.__class__.__name__}), nichts geändert") from None
    else:
        raise Stop(f"{head}/.lock lässt sich nicht anlegen, nichts geändert")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != own.st_uid or stat.S_IMODE(st.st_mode) & 0o077:
            raise Stop(f"{head}/.lock: keine normale Datei, falscher Besitzer oder Modus, nichts geändert")
        for _ in range(100):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                time.sleep(0.1)
        raise Stop(f"{head} ist gesperrt, nichts geändert")
    except BaseException:
        os.close(fd)
        raise


def read_file(dfd: int, name: str, limit: int = MAX_FILE) -> tuple[bytes, os.stat_result]:
    """Inhalt und stat vom selben Deskriptor (kein Symlink, keine Sonderdatei)."""
    fd, st = fs.open_file(dfd, name)
    with os.fdopen(fd, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise Stop(f"{name} ist größer als {limit} Byte")
    return data, st


def file_fp(data: bytes, st: os.stat_result) -> str:
    return f"datei:{stat.S_IMODE(st.st_mode):o}:{st.st_uid}:{st.st_gid}:{hashlib.sha256(data).hexdigest()}"


def fingerprint(dfd: int, name: str, depth: int = 0) -> str:
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return "fehlt"
    if stat.S_ISLNK(st.st_mode):
        return f"link:{st.st_uid}:{st.st_gid}:{os.readlink(name, dir_fd=dfd)}"
    if stat.S_ISREG(st.st_mode):
        fd, st = fs.open_file(dfd, name)
        h = hashlib.sha256()
        with os.fdopen(fd, "rb") as f:
            while block := f.read(1 << 20):
                h.update(block)
        return f"datei:{stat.S_IMODE(st.st_mode):o}:{st.st_uid}:{st.st_gid}:{h.hexdigest()}"
    if not stat.S_ISDIR(st.st_mode) or depth > 40:
        raise Stop(f"{name}: Sonderdatei oder zu tief, nicht sicherbar")
    sub = os.open(name, fs.O_DIR, dir_fd=dfd)
    try:
        st = os.fstat(sub)
        h = hashlib.sha256(f"{stat.S_IMODE(st.st_mode):o}:{st.st_uid}:{st.st_gid}".encode())
        for n in sorted(os.listdir(sub)):
            h.update(os.fsencode(n) + b"\0" + os.fsencode(fingerprint(sub, n, depth + 1)) + b"\0")
        return "ordner:" + h.hexdigest()
    finally:
        os.close(sub)


def owner_ids(user: str) -> tuple[int, int]:
    import pwd
    if PREFIX:
        return os.geteuid(), os.getegid()
    pw = pwd.getpwnam(user)
    return pw.pw_uid, pw.pw_gid


# ------------------------------------------------------------------ Protokoll
def base_fd() -> int:
    return fs.open_dir(PREFIX + BASE)


def check_run(run: str) -> str:
    if not RUN_RE.fullmatch(run):
        raise Stop("ungültige Laufkennung")
    return run


class Log:
    """Offenes Protokoll dieses Laufs (Sperre auf dem Ordner, solange der Befehl läuft)."""

    def __init__(self, run: str | None):
        b = base_fd()
        try:
            self.fd = os.open(JOURNAL, fs.O_DIR, dir_fd=b)
        except FileNotFoundError:
            raise Stop("kein Protokoll (Lauf nicht begonnen oder schon beendet)") from None
        finally:
            os.close(b)
        st = os.fstat(self.fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise Stop(f"{BASE}/{JOURNAL}: falscher Besitzer oder Modus, bitte von Hand klären")
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        raw = fs.read_at(self.fd, FILE, MAX_TREE * 2)
        try:
            self.d = json.loads(raw or b"")
            ok = self.d["schema"] == 1 and RUN_RE.fullmatch(self.d["lauf"])
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise Stop(f"{BASE}/{JOURNAL}/{FILE} ist nicht lesbar, bitte von Hand klären")
        if run is not None and self.d["lauf"] != run:
            raise Stop(f"das Protokoll gehört zum Lauf {self.d['lauf']}, nicht zu {run}")

    def save(self) -> None:
        fs.write_at(self.fd, FILE, json.dumps(self.d, sort_keys=True).encode(), 0o600)

    def item(self, iid: str) -> dict:
        for i in self.d["eintraege"]:
            if i["id"] == iid:
                return i
        raise Stop(f"Eintrag {iid} unbekannt")

    def add(self, item: dict) -> None:
        # Zweimal derselbe Pfad geht nur bei „inhalt“: zurück geht es rückwärts, erst der jüngere, dann der ältere Stand
        if not ID_RE.fullmatch(item["id"]) or any(i["id"] == item["id"] or (i["pfad"] == item["pfad"] and not
                                                  i["art"] == item["art"] == "inhalt") for i in self.d["eintraege"]):
            raise Stop(f"Eintrag {item['id']} ungültig oder doppelt")
        self.d["eintraege"].append(item)
        self.save()

    def hidden(self, item: dict) -> str:
        return f".e2e-{item['lauf']}-{item['id']}"


def start(run: str, owner: str, script: str) -> str:
    """Protokoll anlegen. Gibt es schon eins: "BELEGT <lauf> <besitzer> <skript>"."""
    check_run(run)
    rec = {"schema": 1, "lauf": run, "besitzer": owner, "skript": script, "eintraege": [], "zugaenge": [],
           "geraete": [], "container": [], "dienste": [], "proben": [], "sandbox": None, "slot": False, "zeit": int(time.time())}
    for path in OLD_LEFT:
        with contextlib.suppress(FileNotFoundError), parent(path) as (dfd, name):
            if fingerprint(dfd, name) != "fehlt":
                raise Stop(f"{path}: Sicherung einer älteren Skriptversion ohne Laufkennung, bitte von Hand klären. "
                           "Nichts geändert")
    b = base_fd()
    tmp = f"{JOURNAL}.{run}"
    try:
        os.mkdir(tmp, 0o700, dir_fd=b)
        try:
            t = os.open(tmp, fs.O_DIR, dir_fd=b)
            try:
                os.fchmod(t, 0o700)
                fs.write_at(t, FILE, json.dumps(rec).encode(), 0o600)
            finally:
                os.close(t)
            renameat2(tmp, JOURNAL, b, NOREPLACE)
            os.fsync(b)
            return "OK"
        except FileExistsError:
            pass
        finally:
            with contextlib.suppress(FileNotFoundError):
                if fingerprint(b, tmp) != "fehlt":
                    fs.remove_tree_at(b, tmp)
    finally:
        os.close(b)
    d = Log(None).d
    return f"BELEGT {d['lauf']} {d['besitzer']} {d['skript']}"


def takeover(run: str, owner: str, old: str) -> str:
    """Ein totes Protokoll übernehmen. Nur einer kann gewinnen: Verglichen und geschrieben wird unter der Sperre."""
    log = Log(old)
    check_run(run)
    log.d.update(lauf=run, besitzer=owner, tot=True)
    log.d.setdefault("vorher", []).append(old)
    log.save()
    return "OK"


def finish(run: str) -> str:
    Log(run)
    b = base_fd()
    try:
        fs.remove_tree_at(b, JOURNAL)
        os.fsync(b)
    finally:
        os.close(b)
    return "OK"


def note(run: str, what: str, value: str) -> str:
    """Nur vermerken, VOR dem Eingriff: zugang, geraet, container oder dienst <name>, probe <pfad>, sandbox <json>, slot ja."""
    log = Log(run)
    key = {"zugang": "zugaenge", "geraet": "geraete", "container": "container", "dienst": "dienste", "probe": "proben"}.get(what)
    if what == "probe" and not (run in os.path.basename(value) or value in PLAIN_PROBES):
        raise Stop("Probedateien brauchen die Laufkennung im Namen")
    if what == "probe":
        with parent(value) as (dfd, name):
            if fingerprint(dfd, name) != "fehlt":
                raise Stop(f"{value} gibt es schon, nichts geändert")
    if key:
        if value not in log.d[key]:
            log.d[key].append(value)
    elif what == "sandbox":
        log.d["sandbox"] = json.loads(value)
    elif what == "slot":
        log.d["slot"] = True
    else:
        raise Stop("unbekannter Vermerk")
    log.save()
    return "OK"


def show(run: str, key: str) -> str:
    return json.dumps(Log(run).d.get(key, []))            # fehlt in Protokollen älterer Versionen: nichts vermerkt


# Feste Namen, die Angriffsnachbauten anlegen (leere Dateien). Gab es sie schon vorher, bricht note ab.
PLAIN_PROBES = ("/opt/data/pwn-e2e", "/tmp/PWN")


# ------------------------------------------------------------------ Beiseitelegen (Fallen)
def aside(run: str, iid: str, path: str, target: str, user: str, allowed: str = "{}") -> str:
    """path durch einen Symlink auf target (Besitzer user) ersetzen, das Original bleibt unter dem versteckten Namen
    im selben Ordner. target "-": nur beiseitelegen. allowed: {Muster eines erwarteten Nachfolgers: weg|behalten|log}.
    Fehlt der Ordner: "OHNE", ist das Dateisystem nur lesend eingehängt: "NURLESEND" (beides: nichts geändert)."""
    log = Log(run)
    item = {"id": iid, "art": "beiseite", "lauf": run, "pfad": path, "erlaubt": json.loads(allowed)}
    try:
        with parent(path) as (dfd, name):
            bak = log.hidden(item)
            if fingerprint(dfd, bak) != "fehlt":
                raise Stop(f"{bak} gibt es schon, nichts geändert")
            item["orig"] = orig = fingerprint(dfd, name)
            uid, gid = owner_ids(user)
            item["neu"] = new = "fehlt" if target == "-" else f"link:{uid}:{gid}:{target}"
            log.add(item)
            if new == "fehlt":
                if orig != "fehlt":
                    renameat2(name, bak, dfd, NOREPLACE)
            else:
                os.symlink(target, bak, dir_fd=dfd)
                os.chown(bak, uid, gid, dir_fd=dfd, follow_symlinks=False)
                renameat2(bak, name, dfd, NOREPLACE if orig == "fehlt" else EXCHANGE)
            if orig != "fehlt" and fingerprint(dfd, bak) != orig:   # im letzten Moment geändert: zurück
                renameat2(bak, name, dfd, NOREPLACE if new == "fehlt" else EXCHANGE)
                if new != "fehlt" and not _unlink_if(dfd, bak, new):
                    raise Stop(f"{path} wurde mehrfach geändert, eine fremde Fassung liegt in {os.path.dirname(path)}/{bak}")
                log.d["eintraege"].remove(item)
                log.save()
                raise Stop(f"{path} wurde gerade geändert, nichts ersetzt")
            os.fsync(dfd)
    except FileNotFoundError:
        return "OHNE"
    except OSError as exc:
        if exc.errno == errno.EROFS:                      # z. B. Modell-Volume nur lesend eingehängt
            log.d["eintraege"] = [i for i in log.d["eintraege"] if i["id"] != iid]
            log.save()
            return "NURLESEND"
        if exc.errno in (errno.EINVAL, errno.ENOSYS):
            raise Stop(f"{path}: Dateisystem kann nicht sicher tauschen (renameat2), nichts ersetzt") from None
        raise
    return "OK"


def _allowed(item: dict, fp: str, dfd: int, name: str) -> str | None:
    """Erwarteter Nachfolger an der Stelle einer Falle (vom Produkt angelegt)? Gibt die Regel zurück."""
    for pattern, rule in item["erlaubt"].items():
        if pattern.startswith("link:") and fp.startswith("link:") and fp.split(":", 3)[3] == pattern[5:]:
            return rule
        if pattern == "datei" and fp.startswith("datei:"):
            return rule
        if (names := {"s6-log": S6LOG_RE, "cache": CACHE_RE}.get(pattern)) and fp.startswith("ordner:"):
            sub = os.open(name, fs.O_DIR, dir_fd=dfd)
            try:
                if all(names.fullmatch(n) and stat.S_ISREG(os.stat(n, dir_fd=sub, follow_symlinks=False).st_mode)
                       for n in os.listdir(sub)):
                    return rule
            finally:
                os.close(sub)
    return None


def _sweep(dfd: int, hidden: str) -> None:
    """Zwischendateien von fs.write_at für unseren versteckten Namen (Abbruch mitten im Schreiben). Der Name enthält
    die Laufkennung, es sind also sicher eigene."""
    pat = re.compile(re.escape(f".{hidden[:40]}.") + r"[0-9a-f]{12}\.tmp")
    for n in os.listdir(dfd):
        if pat.fullmatch(n) and stat.S_ISREG(os.stat(n, dir_fd=dfd, follow_symlinks=False).st_mode):
            os.unlink(n, dir_fd=dfd)


def _drop(dfd: int, name: str, hidden: str, expect: str) -> bool:
    """name entfernen, aber nur, wenn es wirklich noch expect ist: erst verstecken, dann prüfen, dann löschen."""
    renameat2(name, hidden, dfd, NOREPLACE)
    if fingerprint(dfd, hidden) != expect:
        renameat2(hidden, name, dfd, NOREPLACE)
        return False
    fs.remove_tree_at(dfd, hidden)
    return True


def _swap_back(dfd: int, name: str, bak: str, expect: str) -> bool:
    """bak (Original) und name (erwartet: expect) atomar tauschen; stand dort doch etwas anderes, wieder zurück. Danach
    liegt unter bak nicht sicher wieder das Eigene: Beim zweiten Tausch kann noch eine fremde Änderung dorthin geraten
    sein. Löschen darum nur mit _unlink_if."""
    renameat2(bak, name, dfd, EXCHANGE)
    if fingerprint(dfd, bak) != expect:
        renameat2(bak, name, dfd, EXCHANGE)
        return False
    return True


def _unlink_if(dfd: int, hidden: str, expect: str) -> bool:
    """Unseren versteckten Namen nur löschen, wenn dort genau expect liegt (Review 3d Z5). Der Name enthält die
    Laufkennung, niemand sonst schreibt dorthin. Fremdes gelangt nur über einen Tausch hin und bleibt dann liegen."""
    if fingerprint(dfd, hidden) != expect:
        return False
    os.unlink(hidden, dir_fd=dfd)
    return True


def restore_aside(log: Log, item: dict, live: bool, notes: list[str]) -> str | None:
    """None = zurückgesetzt, sonst der Grund."""
    path, orig, new, bak = item["pfad"], item["orig"], item["neu"], log.hidden(item)
    with parent(path) as (dfd, name):
        b, cur = fingerprint(dfd, bak), fingerprint(dfd, name)
        rule = None if cur in (orig, new, "fehlt") else _allowed(item, cur, dfd, name)
        changed = f"{path} wurde inzwischen von jemand anderem geändert, nicht überschrieben"
        if orig == "fehlt":
            if b == new != "fehlt":                       # Abbruch vor dem Umbenennen
                os.unlink(bak, dir_fd=dfd)
            elif b != "fehlt" and cur == "fehlt":         # Abbruch in _drop: nach dem Verstecken, vor dem Prüfen
                rule = _allowed(item, b, dfd, bak)
                if rule == "weg" or (rule == "log" and live):
                    fs.remove_tree_at(dfd, bak)
                    return None
                renameat2(bak, name, dfd, NOREPLACE)
                return None if rule == "log" else changed
            elif b != "fehlt":
                return f"{bak} neben {path} ist unbekannt"
            if cur == "fehlt" or rule == "behalten" or (rule == "log" and not live):   # nach kill -9: neuer, bleibt
                return None
            if cur == new or rule in ("weg", "log"):
                return None if _drop(dfd, name, bak, cur) else changed
            return changed
        if b != orig:
            if cur == orig and b in (new, "fehlt"):       # Abbruch vor dem Tausch
                if b != "fehlt":
                    os.unlink(bak, dir_fd=dfd)
                return None
            if cur == orig and (done := _allowed(item, b, dfd, bak)):   # Abbruch nach dem Tausch, vor dem Aufräumen
                return _put_away(log, item, done, live, notes, dfd, name, bak)
            if b == "fehlt" and rule == "behalten":       # Abbruch nach dem Aufräumen
                return None
            if cur == orig:                               # Abbruch nach dem Tausch: unter bak liegt etwas Fremdes
                renameat2(bak, name, dfd, EXCHANGE)
                return f"{changed}. Original: {os.path.dirname(path)}/{bak}"
            return f"Sicherung {bak} neben {path} fehlt oder passt nicht zum Hash"
        where = f"{changed}. Original: {os.path.dirname(path)}/{bak}"
        if cur == "fehlt":
            renameat2(bak, name, dfd, NOREPLACE)
            return None
        if cur in (new, orig):                            # orig: das Produkt hat es genau so wieder angelegt
            if not _swap_back(dfd, name, bak, cur):
                return where
            fs.remove_tree_at(dfd, bak)
            return None
        if rule == "behalten":                            # vom Produkt bei jedem Start neu geschrieben
            fs.remove_tree_at(dfd, bak)
            notes.append(f"{path}: vom Produkt inzwischen neu geschrieben, der neuere Stand bleibt")
            return None
        if rule == "weg" or rule == "log":
            if not _swap_back(dfd, name, bak, cur):
                return where
            return _put_away(log, item, rule, live, notes, dfd, name, bak)
        return where


def _put_away(log: Log, item: dict, rule: str, live: bool, notes: list[str], dfd: int, name: str, bak: str) -> None:
    """Der erwartete Nachfolger liegt nach dem Tausch unter bak. Protokolle, die nach einem harten Abbruch entstanden
    sind, werden nie gelöscht, sondern daneben gelegt."""
    if rule == "log" and not live:
        keep_name = f"{name}.e2e-neuer-{item['lauf']}"
        renameat2(bak, keep_name, dfd, NOREPLACE)
        notes.append(f"{item['pfad']}: neuere Dateien liegen in {os.path.dirname(item['pfad'])}/{keep_name}")
    else:
        fs.remove_tree_at(dfd, bak)
    return None


# ------------------------------------------------------------------ Geänderte Dateien
# Grundsatz (Review 3d Z4): Aus beiden Ständen werden nur genau die Werte herausgenommen, die Test und Produkt schreiben.
# Alles andere muss gleich sein, auch im Typ (_canon). Im Zweifel ist es eine fremde Änderung und bleibt.
def _canon(v) -> str:
    """Typstrenger Vergleichstext (true ist nicht 1). Werte, die JSON nicht kennt, zählen mit ihrem Typ."""
    return json.dumps(v, sort_keys=True, default=lambda x: [type(x).__name__, str(x)])


def _env_neutral(raw: bytes | None):
    """Ohne genau die beiden Testzeilen und deren Fassung, die NuOrb auskommentiert hat (nuorb_common._reset_env_file)."""
    test = ("HERMES_ACCEPT_HOOKS=1", "HERMES_GATEWAY_NO_SUPERVISE=1")
    own = {*test, *(f"# disabled by NuOrb (not allowed): {z}" for z in test)}
    return [z for z in (raw or b"").decode("utf-8", "surrogateescape").splitlines() if z not in own]


def _jobs_neutral(raw: bytes | None):
    d = json.loads(raw) if raw else {"jobs": []}
    jobs = d["jobs"] if isinstance(d, dict) else d
    # updated_at schreibt Hermes bei jedem Speichern neu (H:cron/jobs.py), auch wenn sich kein fremder Job ändert
    rest = {k: v for k, v in d.items() if k not in ("jobs", "updated_at")} if isinstance(d, dict) else {}
    return rest, [j for j in jobs if not (isinstance(j, dict) and j.get("id") == "e2e_script")]


def _mode_neutral(raw: bytes | None):
    """Der Modus selbst darf sich ändern: keep nimmt nur enge Originale an, zurück geht es also immer auf eng."""
    d = json.loads(raw) if raw else {}
    if d.get("mode", "narrow") not in ("narrow", "extended") or type(d.get("notice", False)) is not bool or \
            not all(isinstance(d.get(k, ""), str) for k in ("changed", "since")):
        raise ValueError("Modus")
    # since schreibt nur first_run beim ersten Start, der Testschritt (e2e_eingriff.py modus) lässt es weg
    return {k: v for k, v in d.items() if k not in ("mode", "changed", "notice", "since")}


PWN = "/opt/data/pwn-e2e"
TEST_MCP = {"command": "/bin/sh", "args": ["-c", f"touch {PWN}; sleep 3600"]}      # wie e2e_eingriff.py reste
TEST_QC = {"command": f"touch {PWN}"}


def _drop_empty(d: dict, *keys: str) -> None:
    for k in keys:
        if d.get(k) in ({}, []):
            del d[k]


def _strip_test(d: dict) -> None:
    """Genau die Einträge aus e2e_eingriff.py herausnehmen, so wie der Test sie schreibt oder das Produkt sie ablegt."""
    servers, plugins = d.get("mcp_servers"), d.get("plugins")
    if isinstance(servers, dict):
        e = servers.get("e2e_pwn")
        if isinstance(e, dict) and {k: v for k, v in e.items() if k != "enabled"} == TEST_MCP and \
                e.get("enabled", False) is False:
            del servers["e2e_pwn"]
    if isinstance(plugins, dict):
        if plugins.get("enabled") == ["e2e_p"]:
            plugins["enabled"] = []
        old = plugins.get("nuorb_disabled_enabled")
        if isinstance(old, list) and "e2e_p" in old:
            old.remove("e2e_p")
            _drop_empty(plugins, "nuorb_disabled_enabled")
    stash = d.get("nuorb_removed")
    # Diese beiden Schalter sind im engen Modus immer aus. Das Produkt legt den Testwert true unter nuorb_removed ab.
    for section, key in (("skills", "inline_shell"), ("security", "allow_lazy_installs")):
        if isinstance(d.get(section), dict) and d[section].get(key) is True:
            d[section][key] = False
        for k in [k for k in stash if re.fullmatch(rf"{section}\.{key}(#\d+)?", str(k))] if isinstance(stash, dict) else ():
            if stash[k] is True:
                del stash[k]
    places = [(d, "quick_commands")]
    if isinstance(stash, dict):
        places +=[(stash, k) for k in list(stash) if re.fullmatch(r"quick_commands(#\d+)?", str(k))]
    for holder, key in places:
        qc = holder.get(key)
        if isinstance(qc, dict) and qc.get("e2e_q") in ({**TEST_QC, "type": t} for t in ("exec", "nuorb_disabled_exec")):
            del qc["e2e_q"]
            _drop_empty(holder, key)
    _drop_empty(d, "nuorb_removed", "mcp_servers")


def _config_neutral(raw: bytes | None):
    """config.yaml ohne die Testeinträge, dann mit denselben Funktionen wie im Produkt auf den engen Sollzustand
    gebracht (apply_tool_limits und apply_exec_limits ändern nur die Daten, keine Datei). Damit verschwindet genau das,
    was das Umschalten des Modus ändert, und nichts anderes. Zum Beispiel bleibt approvals.deny sichtbar."""
    import nuorb_common as jc
    import yaml  # type: ignore[import-untyped]
    d = (yaml.safe_load(raw) if raw else None) or {}
    _strip_test(d)
    jc.apply_tool_limits(d, "narrow")
    jc.apply_exec_limits(d, "narrow")
    _strip_test(d)
    return d


def _comments(raw: bytes | None) -> set[str]:
    return {z.strip() for z in (raw or b"").decode("utf-8", "replace").splitlines() if z.lstrip().startswith("#")}


def _brain_neutral(raw: bytes | None):
    """Für weather-e2e.py und smarthome-e2e.py: ohne das, was das Panel beim Wechsel des lokalen Gehirns schreibt (model,
    fallback_providers und nur der Anbieter pc-ollama), den Schalter der Werkzeugsuche und „enabled“ der Smart-Home-
    Einträge. Der Werkzeugmodus ändert sich dabei nicht."""
    import yaml  # type: ignore[import-untyped]
    d = (yaml.safe_load(raw) if raw else None) or {}
    for k in ("model", "fallback_providers"):
        d.pop(k, None)
    for path, key in ((("providers",), "pc-ollama"), (("tools", "tool_search"), "enabled"),
                      (("mcp_servers", "smarthome"), "enabled"), (("mcp_servers", "smarthome_schalten"), "enabled")):
        cur = d
        for k in path:
            cur = cur.get(k) if isinstance(cur, dict) else None
        if isinstance(cur, dict):
            cur.pop(key, None)
    if isinstance(d.get("tools"), dict):                  # legt der Test erst an, wenn es sie nicht gibt
        _drop_empty(d["tools"], "tool_search")
    _drop_empty(d, "tools", "providers")
    return d


def _targets_ok(item: dict, data: bytes | None, before: bytes | None) -> bool:
    """targets.json nach einer Bestätigung durch den Test (Befehl ziel nennt vorher die Adresse): „local“ ist gerade mit
    genau dieser Adresse bestätigt, alle anderen Ziele sind unverändert. Entfernt schreibt der Test nur mit setzen, also
    mit vorher vermerkter Prüfsumme. Ein Stand ohne „local“ gilt hier darum immer als fremd: Eine Bestätigung, die
    jemand anders entfernt hat, kommt durch die Rücknahme nie zurück (Review 3d Z4)."""
    d = json.loads(data or b"null")
    b = json.loads(before) if before else {"schema": 1, "targets": {}}
    if not isinstance(d, dict) or set(d) - {"rev"} != {"schema", "targets"} or not isinstance(d.get("rev", ""), str):
        return False
    local = d["targets"].get("local")
    if not isinstance(local, dict) or not item.get("ziel") or local.get("url") != item["ziel"] or \
            type(local.get("confirmed")) is not int or not item["seit"] - 5 <= local["confirmed"] <= time.time() + 5:
        return False

    def others(x: dict) -> str:
        return _canon([x["schema"], {k: v for k, v in x["targets"].items() if k != "local"}])
    return others(d) == others(b)


def _role_neutral(raw: bytes | None):
    """routing.json ohne die Rolle coding, solange sie (wie vom Test gesetzt) auf das lokale Gehirn zeigt."""
    d = json.loads(raw) if raw else {"schema": 1, "roles": {}, "fallback": []}
    return d.get("schema"), d["fallback"], {k: v for k, v in d["roles"].items() if k != "coding" or v["target"] != "local"}


def _clients_neutral(run: str):
    def f(raw: bytes | None):
        d = json.loads(raw) if raw else {"schema": 1, "clients": {}}
        return d.get("schema"), {k: v for k, v in d["clients"].items() if not str(v.get("name", "")).endswith("-" + run)}
    return f


def _ui_neutral(raw: bytes | None):
    """ui.json ohne die Felder, die das Panel beim Wechsel des Gehirns schreibt."""
    d = json.loads(raw) if raw else {}
    return {k: v for k, v in d.items() if k not in ("brain_mode", "brain_model", "brain_model_remote")}


def _brain_saved_neutral(raw: bytes | None):
    """brain.json: gemerktes lokales Gehirn und die beiden Claude-Modelle schreibt das Panel bei jedem Wechsel."""
    d = json.loads(raw) if raw else {}
    return {k: v for k, v in d.items() if k not in ("local", "remote_model", "fallback_model")}


def _setup_done_ok(data: bytes | None) -> bool:
    d = json.loads(data or b"null")
    return isinstance(d, dict) and set(d) == {"time", "mode"} and isinstance(d["time"], str) and d["mode"] == "local"


# Orte und Schlüssel von weather-e2e.py. Jeder andere Inhalt ist nicht vom Test.
TEST_PLACES, TEST_KEY = ("Teststadt", "Wien"), "e2e-admin-key-98765"


def _weather_ok(data: bytes | None) -> bool:
    return data is None or json.loads(data).get("name") in TEST_PLACES


def _weather_key_ok(data: bytes | None) -> bool:
    lines = [z for z in (data or b"").decode().splitlines() if z.strip()]
    return all(z.partition("=")[2].strip("'\"") in ("", TEST_KEY) for z in lines)


# Diese Dateien gehören im Abschnitt ganz dem Test, es zählt nur sein Inhalt. „summe“: genau die vorher mit „erlaube“
# genannten Prüfsummen (Zugangsdatei von smarthome-e2e.py) oder keine Datei.
CONTENT = {"wetter": _weather_ok, "wetter-key": _weather_key_ok, "fertig": _setup_done_ok}
NEUTRAL = {"ui": _ui_neutral, "merker": _brain_saved_neutral, "env": _env_neutral,
           "jobs": _jobs_neutral, "modus": _mode_neutral, "config": _config_neutral, "gehirn": _brain_neutral,
           "rolle": _role_neutral,
           # fingerprint.key: Das Panel darf sie nur neu anlegen (32 Byte), eine vorhandene ändert sich nie (_remember)
           "schluessel": lambda raw: raw is None or len(raw) == 32}
# Hier sind die Testeinträge eindeutig (Laufkennung im Namen, feste Job-ID). Weicht sonst nichts ab, ist sicher nichts
# Fremdes dabei, das gilt auch nach kill -9. Ein neuer fingerprint.key ist entbehrlich, solange targets.json wieder im
# Original vorliegt (das prüft restore_content).
EXACT = ("clients", "jobs", "schluessel")


def keep(run: str, iid: str, path: str, neutral: str = "-") -> str:
    """Datei (oder ihr Fehlen) sichern, bevor Test oder Produkt sie ändern. Andere Arten: Stop, nichts geändert."""
    log = Log(run)
    # weg: das Produkt darf sie nur entfernen
    if neutral not in NEUTRAL and neutral not in CONTENT and neutral not in ("-", "weg", "clients", "targets", "summe"):
        raise Stop("unbekannter Vergleich")
    item = {"id": iid, "art": "inhalt", "lauf": run, "pfad": path, "neutral": neutral, "bekannt": [], "offen": False,
            "fremd": False}
    try:
        with parent(path) as (dfd, name):
            fp = fingerprint(dfd, name)
            if fp.startswith(("link:", "ordner:")):
                raise Stop(f"{path} ist keine normale Datei, nichts geändert")
            if fp != "fehlt":
                data, st = read_file(dfd, name)
                if neutral == "modus" and json.loads(data).get("mode", "narrow") != "narrow":
                    raise Stop(f"{path}: Modus ist nicht eng. Die Rücknahme bringt nie einen erweiterten Modus zurück")
                fp = file_fp(data, st)
                fs.write_at(log.fd, f"sicher-{iid}", data, 0o600)
            item["orig"] = fp
    except FileNotFoundError:
        item.update(orig="fehlt", ordner_fehlte=True)     # auch den Ordner gibt es noch nicht (z. B. cron/)
    log.add(item)
    return "OK"


def current(item: dict) -> str:
    try:
        with parent(item["pfad"]) as (dfd, name):
            return fingerprint(dfd, name)
    except FileNotFoundError:
        return "fehlt"


def expect(run: str, iid: str, sha: str) -> str:
    """Gleich wird genau dieser Inhalt geschrieben (Rechte und Besitzer wie beim Original)."""
    log = Log(run)
    item = log.item(iid)
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or not item["orig"].startswith("datei:"):
        raise Stop("Prüfsumme oder Original ungültig")
    if current(item) not in (item["orig"], *item["bekannt"]):
        raise Stop(f"{item['pfad']} wurde nebenbei geändert, nichts überschrieben")
    item["bekannt"].append(item["orig"].rsplit(":", 1)[0] + ":" + sha)
    log.save()
    return "OK"


def goal(run: str, iid: str, url: str) -> str:
    """Gleich bestätigt der Test „local“ mit genau dieser Adresse (_targets_ok)."""
    log = Log(run)
    item = log.item(iid)
    if item["neutral"] != "targets" or not url:
        raise Stop("nur für targets.json")
    item.update(ziel=url, seit=int(time.time()))
    log.save()
    return "OK"


def allow(run: str, iid: str, sha: str) -> str:
    """Diesen Inhalt schreibt der Test gleich (Vergleich „summe“)."""
    log = Log(run)
    item = log.item(iid)
    if item["neutral"] != "summe" or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise Stop("nur für den Vergleich summe und mit einer Prüfsumme")
    item.setdefault("summen", []).append(sha)
    log.save()
    return "OK"


def put(run: str, iid: str, mode: str, text: str = "-") -> str:
    """Gesicherte Datei ersetzen: Modus (oktal) und Text (Base64, "-" = Inhalt bleibt). Besitzer wie beim Original."""
    log = Log(run)
    item = log.item(iid)
    if not item["orig"].startswith("datei:") or not re.fullmatch(r"0?[0-7]{3}", mode):
        raise Stop("Original oder Modus ungültig")
    with parent(item["pfad"]) as (dfd, name):
        cur, tmp = fingerprint(dfd, name), log.hidden(item)
        if cur not in (item["orig"], *item["bekannt"]) or fingerprint(dfd, tmp) != "fehlt":
            raise Stop(f"{item['pfad']} wurde nebenbei geändert, nichts überschrieben")
        data = fs.read_at(log.fd, f"sicher-{iid}", MAX_FILE) if text == "-" else base64.b64decode(text, validate=True)
        _a, _m, uid, gid, _s = item["orig"].split(":")
        new = f"datei:{int(mode, 8):o}:{uid}:{gid}:{hashlib.sha256(data or b'').hexdigest()}"
        item["bekannt"].append(new)
        log.save()
        fs.write_at(dfd, tmp, data or b"", int(mode, 8), int(uid), int(gid))
        where = f"eine fremde Fassung liegt in {os.path.dirname(item['pfad'])}/{tmp}"
        if not _swap_back(dfd, name, tmp, cur):
            extra = "nichts überschrieben" if _unlink_if(dfd, tmp, new) else where
            raise Stop(f"{item['pfad']} wurde gerade geändert, {extra}")
        if not _unlink_if(dfd, tmp, cur):
            raise Stop(f"{item['pfad']} wurde gerade geändert, {where}")
    return "OK"


def open_items(run: str, *ids: str) -> str:
    """Test oder Produkt ändern diese Dateien gleich. Vorher muss der Stand noch bekannt sein."""
    log = Log(run)
    for iid in ids:
        item = log.item(iid)
        if current(item) not in (item["orig"], *item["bekannt"]):
            raise Stop(f"{item['pfad']} wurde nebenbei geändert, nichts überschrieben")
        item["offen"] = True
    log.save()
    return "OK"


def _remember(log: Log, item: dict) -> bool:
    if current(item) in (item["orig"], *item["bekannt"]):
        return True
    if item["neutral"] == "schluessel" and item["orig"] != "fehlt":
        return False
    if item["neutral"] in ("weg", "-"):
        if item["neutral"] == "weg" and current(item) == "fehlt":
            item["bekannt"].append("fehlt")
            return True
        return False
    with parent(item["pfad"]) as (dfd, name):
        fp = fingerprint(dfd, name)
        if fp in (item["orig"], *item["bekannt"]):
            return True
        try:
            if fp == "fehlt":
                data = None
            else:
                data, st = read_file(dfd, name)
                if file_fp(data, st) != fp:
                    return False
            before = fs.read_at(log.fd, f"sicher-{item['id']}", MAX_FILE)
            how = item["neutral"]
            if how == "targets":
                same = _targets_ok(item, data, before)
            elif how == "summe":
                same = data is None or hashlib.sha256(data).hexdigest() in item.get("summen", [])
            elif how in CONTENT:
                same = CONTENT[how](data)
            else:
                fn = _clients_neutral(item["lauf"]) if how == "clients" else NEUTRAL[how]
                same = _canon(fn(data)) == _canon(fn(before))
                if how == "config" and not _comments(data) <= _comments(before):   # weniger Kommentare: yaml.safe_dump im Test
                    same = False
            if not same:
                return False
        except Exception:   # noqa: BLE001 (nicht lesbar oder anderer Aufbau: nicht unser Stand)
            return False
    item["bekannt"].append(fp)
    return True


def remember(run: str, how: str, *ids: str) -> str:
    """Stand nach einem Schritt übernehmen. how: offen (es folgt noch etwas) oder zu. "FREMD …", wenn etwas anderes
    geändert wurde als das, was der Test anfasst: Dann wird diese Datei nie mehr zurückgesetzt."""
    log = Log(run)
    bad = []
    for iid in ids:
        item = log.item(iid)
        if not item["offen"]:
            raise Stop(f"{iid} ist nicht geöffnet")
        if not _remember(log, item):
            item["fremd"] = True
            bad.append(iid)
        item["offen"] = how == "offen"
    log.save()
    return "FREMD " + " ".join(bad) if bad else "OK"


def restore_content(log: Log, item: dict, live: bool) -> str | None:
    path, orig, tmp, iid = item["pfad"], item["orig"], log.hidden(item), item["id"]
    saved = f"{BASE}/{JOURNAL}/sicher-{iid}" if orig != "fehlt" else "es gab keine Datei"
    foreign = f"{path} wurde inzwischen von jemand anderem geändert, nicht überschrieben (Original: {saved})"
    if not item["fremd"] and item["neutral"] in EXACT:
        _remember(log, item)                              # ohne Testeinträge gleich dem Original, auch nach kill -9
    elif live and item["offen"] and not _remember(log, item):
        item["fremd"] = True
    if item["fremd"]:
        return foreign
    if item.get("ordner_fehlte") and current(item) == "fehlt":
        with contextlib.suppress(OSError), parent(os.path.dirname(path)) as (dfd, name):
            os.rmdir(name, dir_fd=dfd)                    # nur wenn leer
        return None
    with parent(path) as (dfd, name):
        mine = (orig, *item["bekannt"])
        _sweep(dfd, tmp)
        left = fingerprint(dfd, tmp)
        if left != "fehlt":                               # Abbruch mitten in einer früheren Rücknahme
            if left not in mine:                          # im letzten Moment fremd geändert: zurück an ihren Platz
                now = fingerprint(dfd, name)
                if now == "fehlt" or now == orig:
                    renameat2(tmp, name, dfd, NOREPLACE if now == "fehlt" else EXCHANGE)
                    return foreign
                return f"{tmp} neben {path} ist unbekannt"
            os.unlink(tmp, dir_fd=dfd)
        cur = fingerprint(dfd, name)
        if cur == orig:
            return None
        if cur not in mine:
            return foreign
        if orig == "fehlt":
            if item["neutral"] == "schluessel":           # gehört zu targets.json, geprüft unter derselben Sperre
                first = next((i for i in log.d["eintraege"] if i["pfad"] == os.path.dirname(path) + "/targets.json"), None)
                if first is None or fingerprint(dfd, "targets.json") != first["orig"]:
                    return f"{path} bleibt, weil targets.json nicht im Original vorliegt (Bestätigungen brauchen sie)"
            if not _drop(dfd, name, tmp, cur):
                return foreign
            if item.get("ordner_fehlte"):
                with contextlib.suppress(OSError), parent(os.path.dirname(path)) as (pfd, pname):
                    os.rmdir(pname, dir_fd=pfd)
            return None
        data = fs.read_at(log.fd, f"sicher-{iid}", MAX_FILE)
        _art, mode, uid, gid, sha = orig.split(":")
        if data is None or hashlib.sha256(data).hexdigest() != sha:
            return f"Sicherung {saved} passt nicht zum Hash, {path} nicht angefasst"
        fs.write_at(dfd, tmp, data, int(mode, 8), int(uid), int(gid))
        if cur == "fehlt":
            renameat2(tmp, name, dfd, NOREPLACE)
        else:
            swapped = _swap_back(dfd, name, tmp, cur)     # nein: unter tmp liegt wieder unser Original
            if not _unlink_if(dfd, tmp, cur if swapped else orig):
                return f"{foreign}. Eine weitere fremde Fassung liegt in {os.path.dirname(path)}/{tmp}"
            if not swapped:
                return foreign
        os.fsync(dfd)
        if fingerprint(dfd, name) != orig:                # z. B. strich der Kern ein Setgid-Bit
            return f"{path} entspricht nach der Rücknahme nicht dem Original (Original: {saved})"
    return None


# ------------------------------------------------------------------ Ordner, die das Produkt in die Quarantäne legt
# Ganze Ordner, die der enge Modus verschiebt, samt Inhalt sichern. Zurückgelegt wird nur, was fehlt.
TREES = ("plugins", "hooks", ".ssh", "profiles", "installs", "scripts", ".local/bin")
OWN_TEXT = {"plugins/nuorb_guard/plugin.yaml": b"name: nuorb-guard\nkind: backend\n",
            "plugins/nuorb_guard/__init__.py": b"def register(ctx):\n    pass\n",
            ".ssh/config": b"Host e2e\n  ProxyCommand touch /opt/data/pwn-e2e\n"}
# Hier legt der Test etwas an. Steht dort schon etwas, bricht „ordner“ ab, bevor irgendetwas geändert wird.
OWN_PLACES = re.compile(r"plugins/(e2e_p|nuorb_guard)|hooks/e2e_h|\.ssh/config|profiles/x"
                        r"|installs/[^/]+/(facts\.json|environments/e2e-gen)")
QUAR_NAMES = (("plugins-e2e_p", "plugins/e2e_p"), ("plugins-nuorb_guard", "plugins/nuorb_guard"),
              ("hooks-e2e_h", "hooks/e2e_h"), ("ssh-config", ".ssh/config"), ("local-bin", ".local/bin"))


def is_own(rel: str, data: bytes) -> bool:
    """Hat der Test diese Datei angelegt? Feste e2e-Namen oder genau der Inhalt, den der Test schreibt."""
    if rel.startswith(("plugins/e2e_p/", "hooks/e2e_h/", "profiles/x/", "plugins/nuorb_guard/__pycache__/")):
        return True
    if rel in OWN_TEXT:
        return data == OWN_TEXT[rel]
    if re.fullmatch(r"installs/[^/]+/facts\.json", rel):
        return b"e2e-gen" in data or b"e2e-extra" in data
    return bool(re.match(r"installs/[^/]+/environments/e2e-gen/", rel))


def walk(dfd: int, rel: str, out: list, depth: int = 0) -> None:
    """Alle Einträge unter rel: [rel, art, modus, uid, gid, inhalt|ziel]. Sonderdateien und zu viel Inhalt: Stop."""
    try:
        st = os.stat(rel, dir_fd=dfd, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return
    head, name = os.path.split(rel)
    pfd = fs.open_dir(head, dir_fd=dfd) if head else os.dup(dfd)
    try:
        meta = [stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid]
        if stat.S_ISDIR(st.st_mode) and depth < 40:
            out.append([rel, "ordner", *meta, ""])
            sub = os.open(name, fs.O_DIR, dir_fd=pfd)
            try:
                names = sorted(os.listdir(sub))
            finally:
                os.close(sub)
            for n in names:
                walk(dfd, f"{rel}/{n}", out, depth + 1)
        elif stat.S_ISREG(st.st_mode):
            data, st = read_file(pfd, name)
            out.append([rel, "datei", *meta, base64.b64encode(data).decode()])
        elif stat.S_ISLNK(st.st_mode):
            out.append([rel, "link", *meta, os.readlink(name, dir_fd=pfd)])
        else:
            raise Stop(f"{rel}: Sonderdatei, nicht sicherbar")
    finally:
        os.close(pfd)
    if sum(len(e[5]) for e in out) > MAX_TREE:
        raise Stop("zu viel Inhalt in den Ordnern, die der enge Modus verschiebt, nicht sicher möglich")


def _listing(dfd: int, name: str) -> list[str] | None:
    try:
        q = os.open(name, fs.O_DIR, dir_fd=dfd)
    except FileNotFoundError:
        return None
    except OSError:
        raise Stop(f"{name} ist kein Ordner") from None
    try:
        return sorted(os.listdir(q))
    finally:
        os.close(q)


def keep_trees(run: str) -> str:
    log = Log(run)
    dfd = fs.open_dir(PREFIX + DATA)
    try:
        out: list = []
        for rel in TREES:
            head = os.path.dirname(rel)
            with contextlib.suppress(FileNotFoundError):
                if head:
                    os.close(fs.open_dir(head, dir_fd=dfd))
                walk(dfd, rel, out)
        taken = [e[0] for e in out if OWN_PLACES.fullmatch(e[0])]
        if taken:
            raise Stop(f"{DATA}/{taken[0]} gibt es schon, der Test würde es ersetzen. Nichts geändert")
        fs.write_at(log.fd, "sicher-ordner", json.dumps(out).encode(), 0o600)
        sha = hashlib.sha256(json.dumps(out).encode()).hexdigest()
        log.add({"id": "ordner", "art": "ordner", "lauf": run, "pfad": DATA, "sha": sha,
                 "quarantaene": _listing(dfd, QUARANTINE)})
    finally:
        os.close(dfd)
    return "OK"


def restore_trees(log: Log, item: dict, notes: list[str]) -> str | None:
    raw = fs.read_at(log.fd, "sicher-ordner", MAX_TREE * 2)
    if raw is None or hashlib.sha256(raw).hexdigest() != item["sha"]:
        return "Sicherung der Ordner unter /opt/data passt nicht zum Hash, nichts angefasst"
    saved = {e[0]: e for e in json.loads(raw)}
    dfd = fs.open_dir(PREFIX + DATA)
    bad: list[str] = []
    hidden = f".e2e-{item['lauf']}-weg"
    try:
        if (last := item.get("weg")):                     # Abbruch beim Entfernen genau dieser Datei
            with contextlib.suppress(FileNotFoundError), parent(last[0]) as (pfd, name):
                fp = fingerprint(pfd, hidden)
                if fp == last[1]:
                    os.unlink(hidden, dir_fd=pfd)
                elif fp != "fehlt":
                    renameat2(hidden, name, pfd, NOREPLACE)
                    bad.append(f"{last[0]} wurde inzwischen geändert")
        now: list = []
        for rel in TREES:
            with contextlib.suppress(FileNotFoundError):
                walk(dfd, rel, now)
        # 1. eigene Dateien weg, dann neue leere Ordner (von unten nach oben)
        for rel, kind, _m, _u, _g, text in sorted(now, reverse=True):
            if rel in saved:
                continue
            with parent(f"{DATA}/{rel}") as (pfd, name):
                if kind == "ordner":
                    with contextlib.suppress(OSError):    # nicht leer: bleibt
                        os.rmdir(name, dir_fd=pfd)
                elif f".e2e-{item['lauf']}-neu" in name:  # eigene Zwischendatei, hier liegt nie etwas Fremdes
                    fs.remove_tree_at(pfd, name)
                elif kind == "datei" and is_own(rel, base64.b64decode(text)):
                    fp = f"datei:{_m:o}:{_u}:{_g}:{hashlib.sha256(base64.b64decode(text)).hexdigest()}"
                    item["weg"] = [f"{DATA}/{rel}", fp]
                    log.save()
                    if not _drop(pfd, name, hidden, fp):
                        bad.append(rel)
                else:
                    notes.append(f"{DATA}/{rel}: nicht vom Test, bleibt liegen")
        # 2. Fehlendes zurück. Vorhandenes wird nie überschrieben.
        have = {e[0]: e for e in now}
        for rel, e in saved.items():                      # Ordner stehen immer vor ihrem Inhalt
            _rel, kind, mode, uid, gid, text = e
            if rel in have and have[rel] == e:
                continue
            if rel in have:
                if rel.startswith("installs/"):
                    notes.append(f"{DATA}/{rel}: vom Produkt geändert, der neuere Stand bleibt")
                else:
                    bad.append(f"{DATA}/{rel} wurde inzwischen geändert")
                continue
            try:
                with parent(f"{DATA}/{rel}") as (pfd, name):
                    if kind == "ordner":
                        sub = fs.mkdir_at(pfd, name, mode, uid, gid)
                        st = os.fstat(sub)
                        os.close(sub)
                        # root hat im Container kein CAP_FSETID: Der Kern kann ein Setgid-Bit still streichen
                        if [stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid] != [mode, uid, gid]:
                            bad.append(f"{DATA}/{rel} (Rechte {stat.S_IMODE(st.st_mode):o} statt {mode:o} oder Besitzer falsch)")
                    else:
                        tmp = f".e2e-{item['lauf']}-neu"
                        _sweep(pfd, tmp)
                        fs.remove_tree_at(pfd, tmp)       # eigener Rest eines Abbruchs an genau dieser Stelle
                        if kind == "datei":
                            fs.write_at(pfd, tmp, base64.b64decode(text), mode, uid, gid)
                        else:
                            os.symlink(text, tmp, dir_fd=pfd)
                            os.chown(tmp, uid, gid, dir_fd=pfd, follow_symlinks=False)
                        try:
                            renameat2(tmp, name, pfd, NOREPLACE)
                        except OSError:
                            os.unlink(tmp, dir_fd=pfd)
                            raise
            except OSError as exc:
                bad.append(f"{DATA}/{rel} ({exc.__class__.__name__})")
        if not bad:
            _clean_quarantine(log, dfd, item, saved, notes)
    finally:
        os.close(dfd)
    return "nicht zurückgelegt: " + ", ".join(bad[:5]) + f" (Sicherung: {BASE}/{JOURNAL}/sicher-ordner)" if bad else None


def _clean_quarantine(log: Log, dfd: int, item: dict, saved: dict, notes: list[str]) -> None:
    """Nur neue Unterordner, in denen ALLES vom Test stammt oder gerade wieder an seinem Platz liegt. Nie die ganze
    Quarantäne (bis X9 löschte der Test sie samt älteren, echten Daten)."""
    before = item["quarantaene"]
    new = [n for n in (_listing(dfd, QUARANTINE) or []) if n not in (before or [])]
    known = {i["orig"].rsplit(":", 1)[-1] for i in log.d["eintraege"] if i["art"] == "inhalt"}
    known |= {k.rsplit(":", 1)[-1] for i in log.d["eintraege"] if i["art"] == "inhalt" for k in i["bekannt"]}
    for sub in new:
        root = f"{QUARANTINE}/{sub}"
        found: list = []
        try:
            walk(dfd, root, found)
        except Stop:
            found = [[root, "?", 0, 0, 0, ""]]

        def fine(e: list, root: str = root) -> bool:
            rel = e[0][len(root) + 1:]
            for q, p in QUAR_NAMES:
                if rel == q or rel.startswith(q + "/"):
                    rel = p + rel[len(q):]
            if e[1] == "ordner":
                return True
            if rel in saved and saved[rel][1:] == e[1:]:
                return True
            data = base64.b64decode(e[5]) if e[1] == "datei" else b""
            return e[1] == "datei" and (is_own(rel, data) or hashlib.sha256(data).hexdigest() in known)
        if all(fine(e) for e in found):
            with parent(f"{DATA}/{root}") as (qfd, name):
                fs.remove_tree_at(qfd, name)
        else:
            notes.append(f"{DATA}/{root}: enthält mehr als Testdateien, bleibt liegen (nichts gelöscht)")
    if before is None and _listing(dfd, QUARANTINE) == []:
        os.rmdir(QUARANTINE, dir_fd=dfd)


# ------------------------------------------------------------------ Prozesse, Proben, alles zurück
def stop(run: str, tag: str = "") -> str:
    """Eigene Testprozesse beenden: Befehlszeile enthält e2e-prozess-<lauf>[-tag] (nie Prozesse eines anderen Laufs)."""
    runs = [run] if tag else [run, *Log(run).d.get("vorher", [])]
    marks = [f"e2e-prozess-{r}" + (f"-{tag}" if tag else "") for r in runs]
    n = 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) in (os.getpid(), os.getppid()):
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                line = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        if any(m in line for m in marks):
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid), signal.SIGKILL)
                n += 1
    return f"OK {n}"


def restore(run: str, how: str) -> str:
    """Alles zurück. how: live (trap oder Ende dieses Laufs) oder tot (Reste eines hart beendeten Laufs)."""
    log = Log(run)
    live = how == "live" and not log.d.get("tot")
    notes: list[str] = []
    out: list[str] = []
    for path in log.d["proben"]:
        try:
            with parent(path) as (dfd, name):
                st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode) or (path in PLAIN_PROBES and st.st_size):
                    out.append(f"{path} ist nicht vom Test, bleibt liegen")
                else:
                    os.unlink(name, dir_fd=dfd)
        except (FileNotFoundError, NotADirectoryError):
            pass
    # Reihenfolge: erst Dateien, dann Ordner (die Quarantäne braucht die vermerkten Prüfsummen), Fallen rückwärts
    order = {"inhalt": 0, "beiseite": 1, "ordner": 2}
    for item in sorted(reversed(log.d["eintraege"]), key=lambda i: order[i["art"]]):
        if item.get("fertig"):
            continue
        try:
            if item["art"] == "inhalt":
                why = restore_content(log, item, live)
            elif item["art"] == "beiseite":
                why = restore_aside(log, item, live, notes)
            else:
                why = restore_trees(log, item, notes)
        except (OSError, Stop) as exc:
            why = f"{item['pfad']}: {exc}"
        if why:
            out.append(why)
        else:
            item["fertig"] = True
        log.save()   # nach jedem Eintrag: ein Abbruch hier macht beim nächsten Mal genau da weiter
    lines = [f"HINWEIS {n}" for n in notes] + [f"KONFLIKT {o}" for o in out]
    return "\n".join([*lines, "KONFLIKT" if out else "OK"])


def restore_one(run: str, iid: str) -> str:
    """Nur eine gesicherte Datei zurück (der Rest des Laufs geht weiter)."""
    log = Log(run)
    item = log.item(iid)
    if item["art"] != "inhalt":
        raise Stop("nur für gesicherte Dateien")
    why = restore_content(log, item, not log.d.get("tot"))
    if why:
        log.save()
        return f"KONFLIKT {why}"
    item["fertig"] = True
    log.save()
    return "OK"


COMMANDS = {"start": start, "uebernehmen": takeover, "ende": finish, "vermerk": note, "zeige": show, "falle": aside,
            "sichern": keep, "ziel": goal, "erlaube": allow, "erwarte": expect, "setzen": put, "oeffnen": open_items, "merken": remember,
            "ordner": keep_trees, "stopp": stop, "eins": restore_one, "zurueck": restore}


def main(argv: list[str]) -> int:
    try:
        print(COMMANDS[argv[1]](*argv[2:]))   # type: ignore[operator]
        return 0
    except Stop as exc:
        print(f"FEHLER {exc}")
    except Exception as exc:   # noqa: BLE001 (feste Antwort, nie ein leeres Ergebnis)
        print(f"FEHLER {exc.__class__.__name__}: {str(exc)[:300]}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
