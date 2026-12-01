#!/usr/bin/env python3
"""NuOrb-Server (Docker): Dateioperationen ohne Symlink-Folgen und Aufbau des Zustands-Volumes (ab v0.7.8).

Warum: /opt/data gehört hermes. Wer Pfade darunter per Namen öffnet, kann von hermes umgeleitet werden (Ordner
umbenennen, Symlink an die Stelle, Austausch zwischen Prüfung und Nutzung). Darum:

  * NuOrbs eigener Zustand liegt ab v0.7.8 im eigenen Volume /opt/nuorb-state (Einhängepunkt gehört root, hermes kann
    dort nichts umbenennen). Aufbau und Rechte setzt `init` (als root aus nuorb-init) nur über Deskriptoren.
  * Jede Pfadkomponente wird mit O_NOFOLLOW|O_DIRECTORY geöffnet, Dateien mit O_NOFOLLOW|O_NONBLOCK und danach per
    fstat geprüft (nur reguläre Dateien und Ordner). Besitz und Modus werden am Deskriptor gesetzt (fchown/fchmod).
  * Zwischendateien bekommen zufällige Namen im Zielordner (O_CREAT|O_EXCL), werden mit fsync geschrieben und per
    renameat umbenannt. Keine festen Namen, keine rekursiven chown/chmod in Bäumen, die hermes kontrolliert.

Migration aus dem alten Ort /opt/data/nuorb (bis v0.7.7): einmalig, kopiert nur (die Quelle bleibt für ein Rollback
unverändert), über einen Zwischenordner mit Zufallsnamen, erst eine Marke `.layout` macht sie gültig. Ein Abbruch
(Container gestoppt, Platte voll) lässt nichts Halbes zurück: beim nächsten Start wird von vorn kopiert.
Vollständig übernommen wird nur ein alter Ordner, der nuorb gehört und am Deskriptor geprüft an seinem Platz liegt
(v0.7.4 bis v0.7.7). Gehört er hermes, gilt sein Inhalt als von hermes geschrieben: nur harmlose Einstellungen,
Passwort, Geräte, Tokens, Zertifikate, Werkzeugmodus und Regeln beginnen neu (UNTRUSTED_TAKE).
"""
from __future__ import annotations

import errno
import json
import os
import secrets
import stat
import sys
import time
from dataclasses import dataclass, field

O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
O_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
MAX_FILE = 64 << 20          # größere Dateien werden bei der Migration übersprungen (Protokoll)
MAX_TOTAL = 1 << 30
MAX_ENTRIES = 100_000
MAX_DEPTH = 16


class UnsafePath(OSError):
    """Ein Pfad verlässt die erwarteten Besitzverhältnisse (Symlink, falscher Besitzer, beschreibbar für Fremde)."""


def log(msg: str) -> None:
    print(f"[nuorb-init] {msg}", flush=True)


# ------------------------------------------------------------------ Grundbausteine (fd-basiert)
def _parts(path: str) -> list[str]:
    parts = [p for p in path.split("/") if p]
    for p in parts:
        if p in (".", ".."):
            raise UnsafePath(errno.EINVAL, f"Pfadkomponente {p!r} nicht erlaubt", path)
    return parts


def check_dir_stat(st: os.stat_result, trusted: set[int] | None, what: str) -> None:
    """trusted: erlaubte Besitzer. Ein Ordner darf außerdem nicht für Gruppe/andere beschreibbar sein (außer sticky)."""
    if not stat.S_ISDIR(st.st_mode):
        raise UnsafePath(errno.ENOTDIR, "kein Ordner", what)
    if trusted is None:
        return
    if st.st_uid not in trusted:
        raise UnsafePath(errno.EPERM, f"Besitzer {st.st_uid} nicht vertrauenswürdig", what)
    if st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
        raise UnsafePath(errno.EPERM, f"für Fremde beschreibbar ({stat.S_IMODE(st.st_mode):o})", what)


def open_dir(path: str, *, dir_fd: int | None = None, trusted: set[int] | None = None, search: bool = False) -> int:
    """Ordner öffnen, ohne irgendeinem Symlink zu folgen: jede Komponente einzeln mit O_NOFOLLOW|O_DIRECTORY.
    Absolute Pfade beginnen bei /, relative bei dir_fd. Mit trusted wird jeder Ordner der Kette geprüft
    (check_dir_stat), auch / bzw. dir_fd selbst. Gibt einen Deskriptor zurück (der Aufrufer schließt ihn).
    search=True: nur durchgehen (O_PATH). Dafür reicht das x-Recht wie beim normalen Öffnen eines Pfads (Ordner 0711).
    Der Deskriptor taugt dann nur als dir_fd, nicht zum Auflisten oder Ändern. Symlinks bleiben gesperrt."""
    flags = O_DIR | os.O_PATH if search else O_DIR
    if path.startswith("/"):
        fd = os.open("/", flags)
    elif dir_fd is not None:
        fd = os.open(".", flags, dir_fd=dir_fd)
    else:
        raise UnsafePath(errno.EINVAL, "relativer Pfad ohne dir_fd", path)
    try:
        check_dir_stat(os.fstat(fd), trusted, "/" if path.startswith("/") else ".")
        done = ""
        for p in _parts(path):
            nfd = os.open(p, flags, dir_fd=fd)
            os.close(fd)
            fd = nfd
            done += "/" + p
            check_dir_stat(os.fstat(fd), trusted, done)
        return fd
    except BaseException:
        os.close(fd)
        raise


def mkdir_at(dfd: int, name: str, mode: int, uid: int = -1, gid: int = -1) -> int:
    """Ordner name in dfd anlegen (oder den vorhandenen nehmen), öffnen ohne Symlink, Besitz und Modus am Deskriptor.
    Ein Symlink oder eine Datei an der Stelle ist ein Fehler (UnsafePath), nichts wird überschrieben."""
    if "/" in name or name in ("", ".", ".."):
        raise UnsafePath(errno.EINVAL, "ungültiger Name", name)
    try:
        os.mkdir(name, 0o700, dir_fd=dfd)
    except FileExistsError:
        pass
    try:
        fd = os.open(name, O_DIR, dir_fd=dfd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath(exc.errno, "kein Ordner (Symlink oder Datei)", name) from None
        raise
    try:
        st = os.fstat(fd)
        if (uid != -1 and st.st_uid != uid) or (gid != -1 and st.st_gid != gid):
            os.fchown(fd, uid, gid)
        if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
            os.fchmod(fd, mode)
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_file(dfd: int, name: str, *, flags: int = 0) -> tuple[int, os.stat_result]:
    """Reguläre Datei name in dfd öffnen (kein Symlink, kein FIFO/Gerät). (fd, stat)."""
    fd = os.open(name, O_FILE | flags, dir_fd=dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UnsafePath(errno.EINVAL, "keine reguläre Datei", name)
        return fd, st
    except BaseException:
        os.close(fd)
        raise


def read_at(dfd: int, name: str, max_bytes: int = MAX_FILE) -> bytes | None:
    """Inhalt einer regulären Datei, None wenn sie fehlt. Symlinks und Sonderdateien: UnsafePath."""
    try:
        fd, st = open_file(dfd, name)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePath(errno.ELOOP, "Symlink", name) from None
        raise
    try:
        if st.st_size > max_bytes:
            raise UnsafePath(errno.EFBIG, "zu groß", name)
        chunks, total = [], 0
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            total += len(b)
            if total > max_bytes:
                raise UnsafePath(errno.EFBIG, "zu groß", name)
            chunks.append(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def write_at(dfd: int, name: str, data: bytes, mode: int = 0o600, uid: int = -1, gid: int = -1) -> None:
    """Atomar schreiben: Zwischendatei mit Zufallsnamen im selben Ordner (O_CREAT|O_EXCL|O_NOFOLLOW), fsync,
    Besitz/Modus am Deskriptor, renameat, fsync des Ordners. Ein Symlink am Ziel wird ersetzt, nicht verfolgt."""
    if "/" in name or name in ("", ".", ".."):
        raise UnsafePath(errno.EINVAL, "ungültiger Name", name)
    for _ in range(20):
        tmp = f".{name[:40]}.{secrets.token_hex(6)}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
            break
        except FileExistsError:
            continue
    else:
        raise OSError(errno.EEXIST, "keine freie Zwischendatei", name)
    try:
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            if uid != -1 or gid != -1:
                os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise
    try:
        os.fsync(dfd)
    except OSError:
        pass


def atomic_write(path: str, data: bytes, mode: int = 0o600, uid: int = -1, gid: int = -1,
                 trusted: set[int] | None = None) -> None:
    """write_at für einen absoluten Pfad: der Elternordner wird ohne Symlinks geöffnet (open_dir)."""
    parent, name = os.path.split(path)
    dfd = open_dir(parent or "/", trusted=trusted)
    try:
        write_at(dfd, name, data, mode, uid, gid)
    finally:
        os.close(dfd)


def remove_tree_at(dfd: int, name: str, _depth: int = 0) -> None:
    """name in dfd löschen (Datei, Symlink oder Ordner samt Inhalt), ohne einem Symlink zu folgen."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(name, dir_fd=dfd)
        return
    if _depth > 64:
        raise UnsafePath(errno.ELOOP, "zu tief", name)
    sub = os.open(name, O_DIR, dir_fd=dfd)
    try:
        for e in os.listdir(sub):
            remove_tree_at(sub, e, _depth + 1)
    finally:
        os.close(sub)
    os.rmdir(name, dir_fd=dfd)


def reclaim_at(dfd: int, from_uid: int, to_uid: int, to_gid: int, *, skip: tuple[str, ...] = (), depth: int = 0,
               limit: list[int] | None = None, hold=None, held: list[str] | None = None, rel: str = "") -> int:
    """Einträge von from_uid unter dfd an to_uid:to_gid geben, ohne Symlinks zu folgen (fchownat mit
    AT_SYMLINK_NOFOLLOW am festgehaltenen Ordner-Deskriptor; ein Austausch eines Eintrags trifft höchstens den Symlink
    selbst). Für Bäume, in denen nuorb früher als Gast schrieb (Modell-Volume, einmalig /opt/data).
    hold(dfd, name, st, depth) -> Grund | None (optional): solche Einträge von from_uid bleiben unverändert (bei
    Ordnern samt Inhalt, nicht betreten), der Grund kommt nach held."""
    limit = limit if limit is not None else [MAX_ENTRIES]
    n = 0
    if depth > MAX_DEPTH:
        return 0
    for e in os.listdir(dfd):
        if depth == 0 and e in skip:
            continue
        limit[0] -= 1
        if limit[0] < 0:
            break
        r = f"{rel}/{e}" if rel else e
        try:
            st = os.stat(e, dir_fd=dfd, follow_symlinks=False)
            if hold is not None and st.st_uid == from_uid:
                why = hold(dfd, e, st, depth)
                if why:
                    if held is not None and len(held) < 200:
                        held.append(f"{r}: {why}")
                    continue
            if st.st_uid == from_uid:
                os.chown(e, to_uid, to_gid, dir_fd=dfd, follow_symlinks=False)
                n += 1
            if stat.S_ISDIR(st.st_mode):
                sub = os.open(e, O_DIR, dir_fd=dfd)
                try:
                    n += reclaim_at(sub, from_uid, to_uid, to_gid, depth=depth + 1, limit=limit, hold=hold, held=held,
                                    rel=r)
                finally:
                    os.close(sub)
        except OSError:
            continue   # verschwunden, ausgetauscht oder kein Zugriff: weiter, nie abbrechen
    return n


def is_mountpoint(path: str, mountinfo: str = "/proc/self/mountinfo") -> bool:
    """Ist path ein eigener Einhängepunkt (eigenes Volume)? Aus mountinfo (Feld 5), sonst über st_dev."""
    want = os.path.normpath(path)
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                if len(fields) > 4 and fields[4].replace("\\040", " ") == want:
                    return True
        return False
    except OSError:
        try:
            return os.stat(want).st_dev != os.stat(os.path.dirname(want) or "/").st_dev
        except OSError:
            return False


# ------------------------------------------------------------------ Kopieren (Migration)
@dataclass
class CopyStats:
    files: int = 0
    dirs: int = 0
    bytes: int = 0
    skipped: list[str] = field(default_factory=list)

    def skip(self, rel: str, why: str) -> None:
        if len(self.skipped) < 200:
            self.skipped.append(f"{rel}: {why}")


def copy_tree_at(src: int, dst: int, *, accept, file_meta, dir_meta, stats: CopyStats, rel: str = "",
                 depth: int = 0, transform=None) -> None:
    """Inhalt von src nach dst kopieren (beide Ordner-Deskriptoren). Nur reguläre Dateien und Ordner, keine Symlinks,
    keine FIFOs/Geräte. accept(rel, st) -> bool entscheidet je Eintrag (z. B. nur Besitzer nuorb).
    file_meta(rel, st) -> (uid, gid, mode), dir_meta(rel, st) -> (uid, gid, mode) setzen Besitz und Rechte im Ziel.
    transform(rel, data) -> bytes | None (optional) prüft oder bereinigt den Inhalt; None: nicht übernommen."""
    if depth > MAX_DEPTH:
        stats.skip(rel or ".", "zu tief")
        return
    for name in sorted(os.listdir(src)):
        r = f"{rel}/{name}" if rel else name
        if stats.files + stats.dirs > MAX_ENTRIES:
            stats.skip(r, "zu viele Einträge")
            return
        try:
            st = os.stat(name, dir_fd=src, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            stats.skip(r, "kein Ordner und keine Datei (Symlink, FIFO …)")
            continue
        if not accept(r, st):
            stats.skip(r, f"ausgeschlossen oder fremder Besitzer ({st.st_uid})")
            continue
        if stat.S_ISDIR(st.st_mode):
            try:
                s2 = os.open(name, O_DIR, dir_fd=src)
            except OSError as exc:
                stats.skip(r, f"nicht lesbar ({exc.strerror})")
                continue
            try:
                uid, gid, mode = dir_meta(r, os.fstat(s2))
                d2 = mkdir_at(dst, name, mode, uid, gid)
                try:
                    stats.dirs += 1
                    copy_tree_at(s2, d2, accept=accept, file_meta=file_meta, dir_meta=dir_meta, stats=stats, rel=r,
                                 depth=depth + 1, transform=transform)
                    os.fsync(d2)
                finally:
                    os.close(d2)
            finally:
                os.close(s2)
            continue
        if st.st_size > MAX_FILE or stats.bytes + st.st_size > MAX_TOTAL:
            stats.skip(r, f"zu groß ({st.st_size} Bytes)")
            continue
        try:
            data = read_at(src, name)
        except OSError as exc:   # ausgetauscht (jetzt Symlink/FIFO) oder nicht lesbar
            stats.skip(r, f"nicht gelesen ({exc.strerror or exc})")
            continue
        if data is None:
            continue
        if transform is not None:
            data = transform(r, data)
            if data is None:
                stats.skip(r, "Inhalt ungültig, nicht übernommen")
                continue
        uid, gid, mode = file_meta(r, st)
        write_at(dst, name, data, mode, uid, gid)
        stats.files += 1
        stats.bytes += len(data)


# ------------------------------------------------------------------ Layout des Zustands-Volumes
@dataclass
class Ids:
    root: int = 0
    root_g: int = 0
    nuorb: int = 10010
    nuorb_g: int = 10010
    hermes: int = 10000
    hermes_g: int = 10000
    pol: int = 10011
    pol_g: int = 10011
    hermescode_g: int | None = None   # Gruppe des Coding-Gateways (falls angelegt): liest Proxy-Tokens (llmproxy-out)

    @classmethod
    def from_system(cls) -> "Ids":
        import grp
        import pwd

        def u(n: str) -> tuple[int, int]:
            pw = pwd.getpwnam(n)
            return pw.pw_uid, pw.pw_gid
        nu, he, po = u("nuorb"), u("hermes"), u("nuorbpol")
        try:
            hc = grp.getgrnam("hermescode").gr_gid
        except KeyError:
            hc = None
        return cls(0, 0, nu[0], grp.getgrnam("nuorb").gr_gid, he[0], grp.getgrnam("hermes").gr_gid, po[0],
                   grp.getgrnam("nuorbpol").gr_gid, hc)


# Dateien in nuorb/config, die Hermes lesen muss (MCP „nuorb“, Wetter, Stimme, Werkzeugmodus). Alles andere 0600.
HERMES_READS = ("mcp.token", "weather.json", "weather.env", "ui.json", "tools.json")
# Was aus dem alten Ort nicht übernommen wird: Protokolle, Zwischenspeicher, Fortschritt der Downloads (alles neu),
# Steuerdateien des Panels; policy wird gesondert behandelt (nur rules.json).
LEGACY_SKIP = ("logs", "cache", "models-status.json", "ctl", "policy", "legacy")
# Vertrauenswürdige Quelle (Art „nuorb“, v0.7.4 bis v0.7.7): nur diese Ordner der obersten Ebene. In v0.7.7 durfte
# hermes in J (1770, sticky) neue Einträge anlegen, die nuorb-init beim nächsten Start an nuorb gab; unbekannte Namen
# werden deshalb nicht übernommen (protokolliert). config/admin/certs legte nuorb-init immer vorher an.
LEGACY_TOP = ("config", "admin", "certs", "wakeword")
# Nicht vertrauenswürdige Quelle (Art „hermes“: J gehört hermes). Das ist entweder ein Stand von vor v0.7.4 oder ein
# Ordner, den hermes nach dem letzten Start von v0.7.7 ausgetauscht hat (v0.7.7 gab J bei jedem Start an nuorb).
# Beides ist nicht zu unterscheiden, also gilt der Inhalt als von hermes geschrieben. Entscheidung je Datei:
#   übernommen (harmlos, ohne Sicherheitsbezug; JSON muss ein Objekt sein):
#     config/ui.json          Stimme, Persona, Weckwort, Oberflächenschalter. Ohne piper_voice mit Pfad (nur Namen).
#                             Persona und Schalter kann hermes ohnehin über SOUL.md und config.yaml beeinflussen.
#                             Wirkt nur zusammen mit first-run.json: fehlt die Marke, läuft die Grundkonfiguration,
#                             und first_run.main_finish schreibt Persona, Stimme und Modus (Standardwerte) darüber.
#     config/weather.json     Ort, Koordinaten, Anbieter
#     config/first-run.json   Marke „schon eingerichtet“ (sonst setzte die Grundkonfiguration config.yaml neu)
#     config/setup-done.json  Marke der Ersteinrichtung (Zeit, Gehirn-Modus), kein Zugang
#     admin/brain.json        gemerkte Modell-Einstellungen; wirksam ist nur config.yaml, die hermes ohnehin gehört
#     wakeword/*              Weckwort-Modelle für die App (die App prüft sie per SHA-256)
#   verworfen (sicherer Standard, beim nächsten Start neu angelegt):
#     admin/auth.json, sessions.json, setup-code.txt  → kein Passwort, Setup-Code, Admin richtet neu ein
#     admin/backups/          Sicherungen von Hermes-Dateien (böten untergeschobene Inhalte zur Wiederherstellung an)
#     config/devices.json, pairing.json               → Geräte neu koppeln
#     config/internal.token, mcp.token                → neu erzeugt
#     config/tools.json       → enger Werkzeugmodus (nie „extended“ aus fremder Quelle), Hinweis im Panel
#     config/weather.env      Schlüssel (Open-Meteo) aus fremder Quelle: neu eintragen
#     config/update-check.json und alles Unbekannte
#     certs/*                 CA- und Server-Schlüssel → neue Heim-CA (Geräte vertrauen ihr neu)
#     policy/rules.json       auch nicht als Kopie in legacy/ (keine Altregeln aus fremder Quelle)
UNTRUSTED_TAKE = ("config/ui.json", "config/weather.json", "config/first-run.json", "config/setup-done.json",
                  "admin/brain.json")
UNTRUSTED_DIRS = ("config", "admin", "wakeword")
LAYOUT_FILE = ".layout"
LAYOUT_VERSION = 1


def layout_dirs(ids: Ids) -> list[tuple[str, int, int, int]]:
    """(relativer Pfad, uid, gid, Modus) der festen Ordner, in dieser Reihenfolge anzulegen."""
    return [
        ("nuorb", ids.nuorb, ids.hermes_g, 0o710),              # hermes: nur durchgehen (zu config)
        ("nuorb/config", ids.nuorb, ids.hermes_g, 0o2750),      # setgid: neue Dateien Gruppe hermes (Modus 0600/0640)
        ("nuorb/admin", ids.nuorb, ids.nuorb_g, 0o700),
        ("nuorb/certs", ids.nuorb, ids.nuorb_g, 0o700),
        ("nuorb/ctl", ids.nuorb, ids.nuorb_g, 0o700),
        ("nuorb/logs", ids.nuorb, ids.nuorb_g, 0o750),
        ("nuorb/logs/ui", ids.nuorb, ids.nuorb_g, 0o750),
        ("nuorb/logs/admin", ids.nuorb, ids.nuorb_g, 0o750),
        ("nuorb/legacy", ids.nuorb, ids.nuorb_g, 0o700),        # unveränderte Kopien aus v0.7.7 (policy-rules.json)
        # PK6: Projektregister (nuorb_projects.py) und known_hosts je Remote-Workspace, nur nuorb
        ("nuorb/projects", ids.nuorb, ids.nuorb_g, 0o700),
        ("nuorb/projects/known_hosts", ids.nuorb, ids.nuorb_g, 0o700),
        # LLM-Proxy (nuorb_llmproxy.py): clients.json (nur Hashes), usage.jsonl, nur nuorb
        ("nuorb/llmproxy", ids.nuorb, ids.nuorb_g, 0o700),
        ("nuorb/tasks", ids.nuorb, ids.nuorb_g, 0o700),         # PK5: Aufgaben (nuorb_tasks.py), nur nuorb
        ("hermes", ids.hermes, ids.nuorb_g, 0o750),             # Bereich von hermes: Cache, STT-Protokoll, Download-Stand
        # Policy (/opt/nuorb-policy zeigt im Image hierher): rules.json und mode.json schreibt das Panel (nuorb, 0644),
        # der Ordner ist für hermes nicht schreibbar (prüft nuorb_policyd.untrusted). Zustand nur nuorbpol.
        ("policy", ids.nuorb, ids.pol_g, 0o755),
        ("policy/state", ids.pol, ids.nuorb_g, 0o2750),         # nur der Policy-Dienst schreibt, das Panel liest (Gruppe)
    ]


def workspace_dirs(ids: Ids) -> list[tuple[str, int, int, int]]:
    """PK6: Wurzel lokaler Coding-Projekte (nuorb_projects.LOCAL_ROOT). Im Zustands-Volume, weil das Dateisystem des
    Images schreibgeschützt ist (compose.yaml read_only); hermes kommt nicht hinein (0700 nuorb). Nicht Teil der
    Migration (layout_dirs), ensure_layout legt sie bei jedem Start an. Nichts darunter wird angefasst."""
    out = [("workspace", ids.nuorb, ids.nuorb_g, 0o700)]
    # LLM-Proxy: Übergabe von Client-Tokens an das Coding-Gateway (hermescode). setgid, damit neue Dateien die Gruppe
    # hermescode erben; nuorb schreibt sie 0640. hermes (Sprach-Gateway) ist nicht in der Gruppe und liest nichts.
    if ids.hermescode_g is not None:
        out.append(("llmproxy-out", ids.nuorb, ids.hermescode_g, 0o2750))
    return out


def _mkdirs(base: int, ids: Ids, only: str | None = None) -> None:
    for rel, uid, gid, mode in layout_dirs(ids):
        if only and not (rel == only or rel.startswith(only + "/")):
            continue
        parent, name = os.path.split(rel)
        pfd = open_dir(parent, dir_fd=base) if parent else os.dup(base)
        try:
            os.close(mkdir_at(pfd, name, mode, uid, gid))
        finally:
            os.close(pfd)


def fix_file_at(dfd: int, name: str, *, owner: int, uid: int, gid: int, mode: int) -> bool:
    """Datei name (regulär, Besitzer owner) auf uid:gid und mode setzen, am Deskriptor. Sonst nichts tun."""
    try:
        fd, st = open_file(dfd, name)
    except OSError:
        return False
    try:
        if st.st_uid != owner:
            return False
        if (uid != -1 and st.st_uid != uid) or (gid != -1 and st.st_gid != gid):
            os.fchown(fd, uid, gid)
        if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
            os.fchmod(fd, mode)
        return True
    finally:
        os.close(fd)


def ensure_layout(base: int, ids: Ids) -> None:
    """Feste Ordner mit Besitz und Modus, Lesedateien für Hermes (0640, Gruppe hermes), Regeldatei für nuorbpol.
    Idempotent, bei jedem Start. Nichts rekursiv."""
    _mkdirs(base, ids)
    for name, uid, gid, mode in workspace_dirs(ids):
        os.close(mkdir_at(base, name, mode, uid, gid))
    cfd = open_dir("nuorb/config", dir_fd=base)
    try:
        for f in HERMES_READS:
            fix_file_at(cfd, f, owner=ids.nuorb, uid=ids.nuorb, gid=ids.hermes_g, mode=0o640)
    finally:
        os.close(cfd)
    pfd = open_dir("policy", dir_fd=base)
    try:
        for f in ("rules.json", "mode.json"):
            fix_file_at(pfd, f, owner=ids.nuorb, uid=-1, gid=-1, mode=0o644)
    finally:
        os.close(pfd)


def _layout_info(base: int) -> dict | None:
    try:
        raw = read_at(base, LAYOUT_FILE, 1 << 16)
    except OSError:
        return None
    if raw is None:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    return d if isinstance(d, dict) and d.get("version") == LAYOUT_VERSION else None


def _set_aside(base: int, ids: Ids, names: list[str]) -> str | None:
    """Reste einer abgebrochenen Migration beiseite legen (nicht löschen): .unfinished-<Zeit>/<name>."""
    present = []
    for n in names:
        try:
            os.stat(n, dir_fd=base, follow_symlinks=False)
            present.append(n)
        except FileNotFoundError:
            pass
    if not present:
        return None
    holder = f".unfinished-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    hfd = mkdir_at(base, holder, 0o700, ids.root, ids.root_g)
    try:
        for n in present:
            os.rename(n, n, src_dir_fd=base, dst_dir_fd=hfd)
    finally:
        os.close(hfd)
    return holder


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _trusted_legacy(jfd: int, dfd: int, ids: Ids, where: str, quiet: bool = False) -> bool:
    """Ist der geöffnete alte Ordner (jfd, Eintrag „nuorb“ in dfd) vertrauenswürdiger NuOrb-Zustand? Alles am
    Deskriptor geprüft, nicht per Pfad:
      * Besitzer nuorb (hermes kann keinen Ordner an nuorb geben),
      * er liegt wirklich direkt in data_dir: der Eintrag „nuorb“ in dfd und „..“ von jfd sind dieselben Inodes wie
        jfd und dfd (kein Austausch zwischen Öffnen und Prüfen, kein Ordner von anderswo),
      * hermes konnte darin keine Einträge von nuorb ersetzen: nicht für andere beschreibbar, für die Gruppe nur mit
        sticky (v0.7.4 bis v0.7.7: 1770 nuorb:hermes)."""
    st = os.fstat(jfd)
    if st.st_uid != ids.nuorb or not stat.S_ISDIR(st.st_mode):
        return False
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o002 or (mode & 0o020 and not mode & stat.S_ISVTX):
        if not quiet:
            log(f"Migration: {where} belongs to nuorb but is writable for others ({mode:o}), not trusted.")
        return False
    try:
        here = os.stat("nuorb", dir_fd=dfd, follow_symlinks=False)
        up = os.stat("..", dir_fd=jfd)
    except OSError:
        return False
    if not _same(here, st) or not _same(up, os.fstat(dfd)):
        if not quiet:
            log(f"Migration: {where} was moved or replaced while being checked, not trusted.")
        return False
    if (st.st_gid, mode) != (ids.hermes_g, 0o1770) and not quiet:
        log(f"Migration: {where} has mode {mode:o}, group {st.st_gid} (v0.7.7: 1770 nuorb:hermes). Not writable "
            "for hermes, taken over.")
    return True


def _legacy_source(data_dir: str, ids: Ids, quiet: bool = False) -> tuple[int | None, str]:
    """Alten NuOrb-Ordner unter data_dir öffnen und einordnen. (fd oder None, Art):
    "nuorb"      vertrauenswürdig (v0.7.4 bis v0.7.7, siehe _trusted_legacy): wird vollständig übernommen,
    "hermes"     gehört hermes (vor v0.7.4, oder von hermes nach dem letzten Start von v0.7.7 ausgetauscht; nicht zu
                 unterscheiden): nicht vertrauenswürdig, nur UNTRUSTED_TAKE,
    "none"       nichts da, "suspicious": nichts übernehmen."""
    where = f"{data_dir}/nuorb"
    try:
        dfd = open_dir(data_dir)
    except FileNotFoundError:
        return None, "none"
    except OSError as exc:
        if not quiet:
            log(f"Migration: {data_dir} not readable ({exc}), starting with a fresh state.")
        return None, "none"
    try:
        try:
            jfd = os.open("nuorb", O_DIR, dir_fd=dfd)
        except FileNotFoundError:
            return None, "none"
        except OSError as exc:
            if not quiet:
                log(f"Migration: {where} is not a folder ({exc.strerror}), ignored.")
            return None, "suspicious"
        st = os.fstat(jfd)
        if st.st_uid == ids.nuorb:
            if _trusted_legacy(jfd, dfd, ids, where, quiet):
                return jfd, "nuorb"
            os.close(jfd)
            return None, "suspicious"
        if st.st_uid == ids.hermes:
            # Liegt daneben etwas von nuorb, hat hermes den echten Ordner vermutlich nur weggeschoben: gar nichts
            # übernehmen. Die Probe ist nicht vollständig (hermes kann ihn tiefer verstecken); deshalb gilt ein Ordner
            # von hermes in keinem Fall als Admin-Zustand (UNTRUSTED_TAKE), und reclaim_data_once gibt versteckte
            # NuOrb-Geheimnisse nicht an hermes.
            for e in os.listdir(dfd):
                try:
                    if os.stat(e, dir_fd=dfd, follow_symlinks=False).st_uid == ids.nuorb:
                        os.close(jfd)
                        if not quiet:
                            log(f"Migration: {where} belongs to hermes, but {e!r} belongs to nuorb. Possibly "
                                "replaced, NOT taken over. Fresh state (setup code, pair devices again).")
                        return None, "suspicious"
                except OSError:
                    continue
            if not quiet:
                log(f"Migration: {where} belongs to hermes (before v0.7.4, or replaced after the last start of "
                    "v0.7.7). NOT trusted: only harmless settings are taken over (voice, persona, weather location, "
                    "wake word). Admin password, sessions, devices, tokens, certificates, tool mode and tool rules "
                    "start fresh: setup code in the admin panel, pair devices and trust the new home CA again.")
            return jfd, "hermes"
        os.close(jfd)
        if not quiet:
            log(f"Migration: {where} has an unexpected owner ({st.st_uid}), ignored.")
        return None, "suspicious"
    finally:
        os.close(dfd)


def _legacy_newer(src: int, ids: Ids, since: float, limit: int = 20) -> list[str]:
    """Einträge von nuorb im alten Ordner (nur LEGACY_TOP), die nach since geändert wurden: Zeichen, dass v0.7.7 nach
    der Migration wieder lief (Rollback). Nur lesen, höchstens limit Treffer."""
    found: list[str] = []
    budget = [MAX_ENTRIES]

    def walk(dfd: int, rel: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        for name in sorted(os.listdir(dfd)):
            if (depth == 0 and name not in LEGACY_TOP) or len(found) >= limit:
                continue
            budget[0] -= 1
            if budget[0] < 0:
                return
            r = f"{rel}/{name}" if rel else name
            try:
                st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if st.st_uid != ids.nuorb:
                continue
            if st.st_mtime > since:
                found.append(r)
            if stat.S_ISDIR(st.st_mode):
                try:
                    sub = os.open(name, O_DIR, dir_fd=dfd)
                except OSError:
                    continue
                try:
                    walk(sub, r, depth + 1)
                finally:
                    os.close(sub)

    walk(src, "", 0)
    return found


def _check_legacy_newer(base: int, ids: Ids, data_dir: str, info: dict) -> list[str]:
    """Bei gültiger .layout (Migration schon erfolgt): ist der alte Ordner neuer als die Migration? Dann lief
    zwischendurch v0.7.7 (Rollback), und dessen Änderungen (Passwort, Kopplungen) fehlen hier. Nicht automatisch
    übernehmen (welcher Stand gilt, entscheidet der Betreiber), aber bei jedem Start deutlich melden."""
    since = info.get("epoch")
    if not isinstance(since, (int, float)):
        try:
            since = os.stat(LAYOUT_FILE, dir_fd=base, follow_symlinks=False).st_mtime
        except OSError:
            return []
    src, kind = _legacy_source(data_dir, ids, quiet=True)
    if src is None:
        return []
    try:
        if kind != "nuorb":
            return []
        newer = _legacy_newer(src, ids, float(since) + 1.0)   # 1 s Spiel (Zeitauflösung des Dateisystems)
    except OSError:
        return []
    finally:
        os.close(src)
    if newer:
        log(f"WARNING: {data_dir}/nuorb was changed after the migration of {info.get('time', '?')} (did v0.7.7 run "
            f"again, rollback?). Newer there: {', '.join(newer[:10])}{' …' if len(newer) > 10 else ''}. NOT taken "
            "over: this version keeps the state of the first migration, changes made under v0.7.7 since then "
            "(password, paired devices) are missing here. To take the old folder over again: stop the container, "
            "rename .layout in the volume nuorb_state (e.g. .layout.old) and start again; the current state is "
            "moved aside to .unfinished-*, not deleted. Before that, clear any lock that is set (admin panel, AI access "
            "/ KI-Zugänge, and for devices nuorb_devices.py unlock, see docker/README.md): a device lock is carried "
            "over to the taken-over list, but the send lock of the LLM proxy stays set after this step (the marker "
            ".send-gate stays, the new send.gate is not created). Afterwards allow sending again under AI access.")
    return newer


def _device_lock_set(base: int) -> bool:
    """Ist im bisherigen nuorb/config eine Gerätesperre gesetzt oder ihr Zustand unklar (Review C3)? Nur lesend am
    Deskriptor. Gesetzt: Sperrdatei ohne Schreibrecht des Besitzers oder keine normale Datei."""
    try:
        cfd = open_dir("nuorb/config", dir_fd=base)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        try:
            st = os.stat("devices.json.lock", dir_fd=cfd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return not stat.S_ISREG(st.st_mode) or not st.st_mode & stat.S_IWUSR
    finally:
        os.close(cfd)


def migrate(base: int, ids: Ids, data_dir: str = "/opt/data") -> dict:
    """Einmalige Übernahme aus data_dir/nuorb. Ergebnis wird in .layout vermerkt. Idempotent: mit gültiger .layout
    wird nichts übernommen, aber gemeldet, wenn der alte Ordner seitdem geändert wurde (legacy_newer, Rollback).
    Quelle bleibt unverändert."""
    info = _layout_info(base)
    if info is not None:
        newer = _check_legacy_newer(base, ids, data_dir, info)
        return {**info, "legacy_newer": newer} if newer else info
    # Reste früherer Versuche: Zwischenordner löschen (gehören root, nur von uns angelegt), Teilergebnisse beiseite
    for e in os.listdir(base):
        if e.startswith(".migrate-"):
            remove_tree_at(base, e)
    # Eine gesetzte Gerätesperre wandert sonst mit dem Ordner beiseite, und die übernommene alte Liste wäre offen (C3).
    # Darum die Sperre vorher feststellen und unten in der neuen config wieder setzen. Eine gesunde Installation ohne
    # Sperre bleibt unberührt. Die Sendesperre (llmproxy/send.gate) bleibt über die Marke .send-gate gesperrt.
    keep_device_lock = _device_lock_set(base)
    aside = _set_aside(base, ids, ["nuorb", "hermes", "policy"])
    if aside:
        log(f"Migration: earlier attempt was not finished, partial result moved to {aside} (kept).")
    src, kind = _legacy_source(data_dir, ids)
    trusted = kind == "nuorb"
    stage_name = f".migrate-{secrets.token_hex(6)}"
    stage = mkdir_at(base, stage_name, 0o700, ids.root, ids.root_g)
    stats = CopyStats()
    rules_copied = False
    try:
        _mkdirs(stage, ids)
        if src is not None:
            def accept(rel: str, st: os.stat_result) -> bool:
                top, name = rel.split("/", 1)[0], rel.rsplit("/", 1)[-1]
                if name.endswith(".tmp") or name.startswith(".nuorb-"):
                    return False
                if trusted:
                    return top in LEGACY_TOP and st.st_uid == ids.nuorb
                # nicht vertrauenswürdig: nur die harmlosen Einträge (UNTRUSTED_TAKE), Rest verworfen (protokolliert)
                if st.st_uid != ids.hermes:
                    return False
                if stat.S_ISDIR(st.st_mode):
                    return rel in UNTRUSTED_DIRS
                return rel in UNTRUSTED_TAKE or (top == "wakeword" and rel.count("/") == 1)

            def clean(rel: str, data: bytes) -> bytes | None:
                if trusted or rel.startswith("wakeword/"):
                    return data
                try:
                    obj = json.loads(data)
                except ValueError:
                    return None
                if not isinstance(obj, dict):
                    return None
                if rel == "config/ui.json" and "piper_voice" in obj:
                    v = obj["piper_voice"]
                    if not isinstance(v, str) or "/" in v or ".." in v:
                        del obj["piper_voice"]
                        stats.skip("config/ui.json: piper_voice", "Pfad aus fremder Quelle entfernt")
                return (json.dumps(obj, indent=1, ensure_ascii=False) + "\n").encode()

            def file_meta(rel: str, st: os.stat_result) -> tuple[int, int, int]:
                d, name = os.path.split(rel)
                if d == "config" and name in HERMES_READS:
                    return ids.nuorb, ids.hermes_g, 0o640
                if d == "config":
                    return ids.nuorb, ids.hermes_g, 0o600     # Gruppe wie vom setgid-Ordner, lesbar nur für nuorb
                if d == "certs" and name.endswith(".crt"):
                    return ids.nuorb, ids.nuorb_g, 0o644
                return ids.nuorb, ids.nuorb_g, 0o600

            def dir_meta(rel: str, st: os.stat_result) -> tuple[int, int, int]:
                for r, uid, gid, mode in layout_dirs(ids):
                    if r == "nuorb/" + rel:
                        return uid, gid, mode
                return ids.nuorb, ids.nuorb_g, 0o700

            nfd = open_dir("nuorb", dir_fd=stage)
            try:
                copy_tree_at(src, nfd, accept=accept, file_meta=file_meta, dir_meta=dir_meta, stats=stats,
                             transform=clean)
            finally:
                os.close(nfd)
            # Regeln der Werkzeug-Policy (gehörten auch in v0.7.7 hermes, also nicht vertrauenswürdig): unverändert nach
            # nuorb/legacy/policy-rules.json; first_run (ensure_policy_rules) übernimmt daraus nur verschärfende Regeln.
            # Aus einer nicht vertrauenswürdigen Quelle gar nicht.
            try:
                pfd = os.open("policy", O_DIR, dir_fd=src) if trusted else None
            except OSError:
                pfd = None
            if pfd is not None:
                try:
                    raw = read_at(pfd, "rules.json", 1 << 20)
                except OSError as exc:
                    raw = None
                    stats.skip("policy/rules.json", f"nicht übernommen ({exc.strerror or exc})")
                finally:
                    os.close(pfd)
                if raw is not None:
                    rfd = open_dir("nuorb/legacy", dir_fd=stage)
                    try:
                        write_at(rfd, "policy-rules.json", raw, 0o600, ids.nuorb, ids.nuorb_g)
                        rules_copied = True
                    finally:
                        os.close(rfd)
        if keep_device_lock:
            cfd = open_dir("nuorb/config", dir_fd=stage)
            try:
                write_at(cfd, "devices.json.lock", b"", 0o400, ids.nuorb, ids.nuorb_g)
            finally:
                os.close(cfd)
            log("Migration: the device lock was set, it is set again on the taken-over device list "
                "(nuorb_devices.py unlock releases it and revokes all devices).")
        os.fsync(stage)
        for n in ("nuorb", "hermes", "policy"):
            os.rename(n, n, src_dir_fd=stage, dst_dir_fd=base)
        os.fsync(base)
    except BaseException:
        os.close(stage)
        stage = -1
        try:
            remove_tree_at(base, stage_name)
        except OSError:
            pass
        raise
    finally:
        if src is not None:
            os.close(src)
        if stage != -1:
            os.close(stage)
    os.rmdir(stage_name, dir_fd=base)
    info = {"version": LAYOUT_VERSION, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "epoch": time.time(),
            "source": f"{data_dir}/nuorb", "source_kind": kind, "trusted": trusted, "files": stats.files,
            "dirs": stats.dirs, "bytes": stats.bytes, "rules": rules_copied, "skipped": stats.skipped[:50]}
    write_at(base, LAYOUT_FILE, (json.dumps(info, indent=1, ensure_ascii=False) + "\n").encode(), 0o644, ids.root, ids.root_g)
    if kind in ("nuorb", "hermes"):
        log(f"Migration from {data_dir}/nuorb{'' if trusted else ' (not trusted, harmless settings only)'}: "
            f"{stats.files} files, {stats.dirs} folders" + (", tool rules" if rules_copied else "")
            + ". The old folder stays unchanged (rollback).")
        for s in stats.skipped[:20]:
            log(f"  not taken over: {s}")
    return info


# ------------------------------------------------------------------ Einstieg für nuorb-init (root)
STATE = os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state")
DATA = os.environ.get("HERMES_HOME", "/opt/data")
MODELS = os.environ.get("NUORB_MODELS", "/opt/models")
CONTROL = "/opt/nuorb/control"
RUN = "/run"


def run_dirs(ids: Ids) -> None:
    """Laufzeit-Ordner in /run (tmpfs, gehört root): Sockets des Policy-Dienstes und des Hermes-Dateidienstes, Marke
    der Gateway-Prüfung."""
    rfd = open_dir(RUN, trusted={0, ids.root})
    try:
        os.close(mkdir_at(rfd, "nuorb", 0o755, ids.root, ids.root_g))
        # hermes_guard.py (als hermes) schreibt hier /run/nuorb-guard/blocked, der Healthcheck liest sie. Ohne den
        # Ordner scheitert das Schreiben still und ein blockiertes Gateway gälte als gesund (wie v0.7.7: hermes, 0755).
        os.close(mkdir_at(rfd, "nuorb-guard", 0o755, ids.hermes, ids.hermes_g))
        os.close(mkdir_at(rfd, "nuorb-policy", 0o750, ids.pol, ids.hermes_g))    # hermes verbindet sich (Gruppe)
        # Freigaben (PK7): nur nuorb (Panel, Aufgabenverwaltung) erreicht diesen Socket, hermes nicht (nicht in der
        # Gruppe nuorb); der Dienst prüft zusätzlich SO_PEERCRED
        os.close(mkdir_at(rfd, "nuorb-policy-grant", 0o750, ids.pol, ids.nuorb_g))
        os.close(mkdir_at(rfd, "nuorb-hfs", 0o2750, ids.hermes, ids.nuorb_g))    # Dienst als hermes, Panel (Gruppe)
    finally:
        os.close(rfd)


def control_dir(ids: Ids) -> None:
    """Update-Hilfe (v0.7.3): control/request gehört nuorb (nur das Panel fordert an)."""
    try:
        cfd = open_dir(CONTROL)
    except OSError:
        return   # nicht eingebunden
    try:
        os.close(mkdir_at(cfd, "request", 0o755, ids.nuorb, ids.nuorb_g))
    except OSError as exc:
        log(f"control/request not prepared ({exc})")
    finally:
        os.close(cfd)


def models_volume(ids: Ids) -> None:
    """Modell-Volume gehört hermes (die Spracherkennung lädt dort). Ältere Versionen legten als nuorb an: zurückgeben."""
    try:
        mfd = open_dir(MODELS)
    except OSError as exc:
        log(f"{MODELS} not available ({exc})")
        return
    try:
        st = os.fstat(mfd)
        if (st.st_uid, st.st_gid) != (ids.hermes, ids.hermes_g):
            os.fchown(mfd, ids.hermes, ids.hermes_g)
        n = reclaim_at(mfd, ids.nuorb, ids.hermes, ids.hermes_g)
        if n:
            log(f"{MODELS}: {n} entries returned to hermes.")
    finally:
        os.close(mfd)


# Dateinamen aus dem alten NuOrb-Ordner, die Geheimnisse oder Zugang enthalten. Liegt so etwas (von nuorb) irgendwo
# in /opt/data, hat hermes es vermutlich dorthin verschoben (J war in v0.7.7 für hermes umbenennbar): nicht an hermes.
# auth.json und sessions.json nur unterhalb der obersten Ebene (Hermes hat ein eigenes /opt/data/auth.json).
NUORB_SECRET_FILES = ("setup-code.txt", "devices.json", "pairing.json", "internal.token", "mcp.token", "weather.env",
                      "tools.json", "nuorb-ca.key", "server.key")
NUORB_SECRET_FILES_DEEP = ("auth.json", "sessions.json")


def _reclaim_hold(dfd: int, name: str, st: os.stat_result, depth: int) -> str | None:
    """Für reclaim_data_once: Einträge von nuorb, die nach altem NuOrb-Zustand aussehen, bleiben bei nuorb
    (Quarantäne: hermes kann sie weder lesen noch ändern, nichts wird gelöscht)."""
    if stat.S_ISDIR(st.st_mode):
        if not stat.S_IMODE(st.st_mode) & 0o055:
            return "private folder of nuorb (like admin/, certs/ of the old NuOrb folder)"
        try:
            sub = os.open(name, O_DIR, dir_fd=dfd)
        except OSError:
            return "folder not readable"
        try:
            names = set(os.listdir(sub))
        finally:
            os.close(sub)
        hit = names & {"admin", "certs", *NUORB_SECRET_FILES, *NUORB_SECRET_FILES_DEEP}
        if hit:
            return f"looks like a moved NuOrb folder (contains {', '.join(sorted(hit))})"
        return None
    if name in NUORB_SECRET_FILES or (depth > 0 and name in NUORB_SECRET_FILES_DEEP) or name.endswith(".key"):
        return "NuOrb secret"
    return None


def reclaim_data_once(ids: Ids, base: int | None = None) -> list[str]:
    """Einmalig nach der Migration: was nuorb früher in /opt/data angelegt hat, an hermes (ohne den alten NuOrb-Ordner
    und die großen Ordner von Hermes). Ab v0.7.8 schreibt nuorb dort nichts mehr. Was nach altem NuOrb-Zustand
    aussieht (verschobener J mit CA-Schlüssel, Tokens, Admin-Hash), bleibt bei nuorb (_reclaim_hold) und wird
    protokolliert, mit base auch in .layout ("reclaim_held"). Gibt diese Liste zurück."""
    held: list[str] = []
    try:
        dfd = open_dir(DATA)
    except OSError:
        return held
    try:
        n = reclaim_at(dfd, ids.nuorb, ids.hermes, ids.hermes_g, skip=("nuorb", "installs", "cache"),
                       hold=_reclaim_hold, held=held)
        if n:
            log(f"{DATA}: {n} entries returned to hermes.")
    finally:
        os.close(dfd)
    if held:
        log(f"WARNING: {DATA}: {len(held)} entries of nuorb look like old NuOrb secrets (possibly a moved "
            f"{DATA}/nuorb). Kept with nuorb, not given to hermes, nothing deleted:")
        for h in held[:20]:
            log(f"  kept: {h}")
        if base is not None:
            info = _layout_info(base)
            if info is not None:
                info["reclaim_held"] = held[:50]
                try:
                    write_at(base, LAYOUT_FILE, (json.dumps(info, indent=1, ensure_ascii=False) + "\n").encode(),
                             0o644, ids.root, ids.root_g)
                except OSError as exc:
                    log(f".layout not updated ({exc})")
    return held


def init(ids: Ids | None = None) -> int:
    ids = ids or Ids.from_system()
    # setgid auf Ordner fremder Gruppen setzen dürfen (ohne CAP_FSETID): root nimmt die Gruppen kurz auf
    try:
        os.setgroups(sorted({g for g in (ids.hermes_g, ids.nuorb_g, ids.pol_g, getattr(ids, "hermescode_g", None)) if g is not None}))
    except OSError as exc:
        log(f"setgroups failed ({exc}), setgid bits may be missing")
    if not is_mountpoint(STATE) and os.environ.get("NUORB_STATE_ALLOW_UNMOUNTED") != "1":
        msg = (f"{STATE} is not a separate volume. compose.yaml is older than this image (v0.7.8 needs the volume "
               f"'state:{STATE}'). Run the update again (update or install.sh) or add the volume. Nothing was changed.")
        log("ERROR: " + msg)
        write_marker("init-failed", msg)
        return 3
    base = open_dir(STATE)
    try:
        st = os.fstat(base)
        if (st.st_uid, st.st_gid) != (0, 0):
            os.fchown(base, 0, 0)
        if stat.S_IMODE(st.st_mode) != 0o755:
            os.fchmod(base, 0o755)
        first = _layout_info(base) is None
        info = migrate(base, ids, DATA)
        ensure_layout(base, ids)
        run_dirs(ids)
        control_dir(ids)
        models_volume(ids)
        if first:
            reclaim_data_once(ids, base)
    finally:
        os.close(base)
    if info.get("legacy_newer"):
        # alter Ordner neuer als die Migration (Rollback auf v0.7.7 und zurück): Marke für Diagnose, Details im Protokoll
        write_marker("legacy-newer", ", ".join(info["legacy_newer"][:10]))
    write_marker("layout-ok", "1")
    return 0


# ------------------------------------------------------------------ Gateway-Slots von Hermes (A1-Folge, v0.7.8)
# Hermes legt die s6-Slots seiner Gateways in /run/hermes-service an (cont-init.d/02-reconcile-profiles, als hermes
# über hermes_cli.container_boot._register_service; zur Laufzeit S6ServiceManager.register_profile_gateway), alles
# hermes-eigen, und überwacht sie mit einem s6-svscan ALS hermes (s6-rc.d/profile-gateways/run). Damit kann ein
# Prozess als hermes das run-Skript des Gateways umschreiben und so den Guard (Wrapper /opt/nuorb/guard/hermes)
# umgehen. NuOrbs profile-gateways/run ruft darum vor jedem Start des s6-svscan (Boot, jeder Neustart nach einem
# Absturz oder nach kill(-1) aus narrow_reset) als root pin_gateway_slots auf:
#   - Scandir und Slot-Ordner (auch log/) root-eigen 0755, run/finish/type/log/run aus der Vorlage im Image
#     (/opt/nuorb/gateway-slot, root-eigen), alles andere im Slot (notification-fd, env/, timeout-* …) umbenannt zu
#     .nuorb-off-<Name> (s6 übergeht Punkt-Namen),
#   - hermes behält nur, was s6-supervise und s6-svc als hermes schreiben müssen: supervise/ und event/ im Slot und in
#     log/ (wie H:hermes_cli/service_manager.py:380-424 sie anlegt), dazu .s6-svscan/ mit control und lock,
#   - andere Slots als gateway-default (NuOrb nutzt nur das Standardprofil) werden zu .nuorb-off-<Name> umbenannt.
# Nur /run (tmpfs) wird angefasst, nichts im Daten-Volume. Alles über Deskriptoren ohne Symlink-Folgen.
GATEWAY_SCANDIR = "/run/hermes-service"
GATEWAY_TEMPLATE = "/opt/nuorb/gateway-slot"
GATEWAY_SLOT = "gateway-default"
SLOT_FILES = ("type", "run", "finish")
SLOT_KEEP = ("down",)                 # Startzustand aus container_boot (leere Marke), bleibt, wird root-eigen
SLOT_HERMES = ("supervise", "event")  # schreibt s6-supervise/s6-svc als hermes
OFF = ".nuorb-off-"


def _set_aside_at(dfd: int, name: str) -> str:
    """Eintrag name in dfd zu .nuorb-off-<name>[.n] umbenennen (s6 übergeht Punkt-Namen). Gibt den neuen Namen zurück."""
    new, n = OFF + name, 1
    while True:
        try:
            os.stat(new, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            break
        n += 1
        new = f"{OFF}{name}.{n}"
    os.rename(name, new, src_dir_fd=dfd, dst_dir_fd=dfd)
    return new


def _real_dir_at(dfd: int, name: str, mode: int, uid: int, gid: int, notes: list) -> int:
    """Ordner name in dfd als echten Ordner öffnen (Symlink oder Datei an der Stelle: beiseite, neu anlegen)."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            notes.append(f"{name}: not a directory, set aside as {_set_aside_at(dfd, name)}")
    except FileNotFoundError:
        pass
    return mkdir_at(dfd, name, mode, uid, gid)


def _template(tdir: int, name: str) -> bytes:
    data = read_at(tdir, name, 1 << 16)
    if data is None:
        raise UnsafePath(errno.ENOENT, "Vorlage fehlt", name)
    return data


def _seed_hermes(dfd: int, ids: Ids, notes: list) -> None:
    """supervise/ (0755), supervise/event und event/ (3730), supervise/control (FIFO 0660), alles hermes; wie
    H:hermes_cli/service_manager.py:400-424. Vorhandenes (lebende FIFOs) bleibt, nur Besitz und Art werden geprüft."""
    for name, mode in (("event", 0o3730), ("supervise", 0o755)):
        os.close(_real_dir_at(dfd, name, mode, ids.hermes, ids.hermes_g, notes))
    sfd = open_dir("supervise", dir_fd=dfd)
    try:
        os.close(_real_dir_at(sfd, "event", 0o3730, ids.hermes, ids.hermes_g, notes))
        try:
            st = os.stat("control", dir_fd=sfd, follow_symlinks=False)
            if not stat.S_ISFIFO(st.st_mode):
                notes.append(f"supervise/control: not a FIFO, set aside as {_set_aside_at(sfd, 'control')}")
                raise FileNotFoundError
        except FileNotFoundError:
            _fifo_at(sfd, "control", 0o660, ids)
    finally:
        os.close(sfd)


def _fifo_at(dfd: int, name: str, mode: int, ids: Ids) -> None:
    """FIFO anlegen, Modus und Besitz am Deskriptor (mkfifo beachtet die umask, lchmod gibt es unter Linux nicht)."""
    os.mkfifo(name, mode, dir_fd=dfd)
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
    try:
        os.fchmod(fd, mode)
        os.fchown(fd, ids.hermes, ids.hermes_g)
    finally:
        os.close(fd)


def _pin_dir(dfd: int, tdir: int, files: tuple[str, ...], keep: tuple[str, ...], ids: Ids, notes: list,
             where: str) -> None:
    """Einen Slot-Ordner (oder log/) festlegen: Dateien aus der Vorlage, hermes-Teile, alles andere beiseite."""
    st = os.fstat(dfd)
    if (st.st_uid, st.st_gid) != (ids.root, ids.root_g):
        os.fchown(dfd, ids.root, ids.root_g)
    if stat.S_IMODE(os.fstat(dfd).st_mode) != 0o755:
        os.fchmod(dfd, 0o755)
    for name in files:
        want = _template(tdir, name)
        mode = 0o644 if name == "type" else 0o755
        try:
            cur = read_at(dfd, name, 1 << 16)
            fd, cst = open_file(dfd, name)
            os.close(fd)
            ok = cur == want and (cst.st_uid, cst.st_gid) == (ids.root, ids.root_g) and \
                stat.S_IMODE(cst.st_mode) == mode and cst.st_nlink == 1
        except OSError:
            ok = False
        if not ok:
            write_at(dfd, name, want, mode, ids.root, ids.root_g)   # ersetzt auch Symlinks und Hardlinks (rename)
            notes.append(f"{where}/{name} written from the image template")
    for name in keep:
        try:
            st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != ids.root:
            write_at(dfd, name, b"", 0o644, ids.root, ids.root_g)
    allowed = set(files) | set(keep) | set(SLOT_HERMES) | ({"log"} if where.endswith(GATEWAY_SLOT) else set())
    for name in sorted(os.listdir(dfd)):
        if name in allowed or name.startswith("."):
            continue
        notes.append(f"{where}/{name}: not from NuOrb, set aside as {_set_aside_at(dfd, name)}")
    _seed_hermes(dfd, ids, notes)


def pin_gateway_slots(scandir: str = GATEWAY_SCANDIR, template: str = GATEWAY_TEMPLATE,
                      ids: Ids | None = None) -> list[str]:
    """Siehe oben. Als root vor s6-svscan (profile-gateways/run). Fehler: OSError (dann startet das Gateway nicht)."""
    ids = ids or Ids.from_system()
    notes: list[str] = []
    tdir = open_dir(template, trusted={0, ids.root})
    try:
        parent, name = os.path.split(scandir.rstrip("/"))
        pfd = open_dir(parent, trusted={0, ids.root})
        try:
            sfd = mkdir_at(pfd, name, 0o755, ids.root, ids.root_g)   # Symlink an der Stelle: UnsafePath
        finally:
            os.close(pfd)
        try:
            # s6-svscan als hermes braucht .s6-svscan/control und lock; sonst nichts darin (Signal-Skripte, finish)
            vfd = _real_dir_at(sfd, ".s6-svscan", 0o755, ids.root, ids.root_g, notes)
            try:
                for e in sorted(os.listdir(vfd)):
                    st = os.stat(e, dir_fd=vfd, follow_symlinks=False)
                    if (e == "control" and stat.S_ISFIFO(st.st_mode)) or (e == "lock" and stat.S_ISREG(st.st_mode)
                                                                          and st.st_nlink == 1):
                        os.chown(e, ids.hermes, ids.hermes_g, dir_fd=vfd, follow_symlinks=False)
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        remove_tree_at(vfd, e)
                    else:
                        os.unlink(e, dir_fd=vfd)
                    notes.append(f".s6-svscan/{e} removed (only control and lock belong there)")
                try:
                    os.stat("control", dir_fd=vfd, follow_symlinks=False)
                except FileNotFoundError:
                    _fifo_at(vfd, "control", 0o600, ids)
                try:
                    os.stat("lock", dir_fd=vfd, follow_symlinks=False)
                except FileNotFoundError:
                    fd = os.open("lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=vfd)
                    os.fchown(fd, ids.hermes, ids.hermes_g)
                    os.close(fd)
            finally:
                os.close(vfd)
            for e in sorted(os.listdir(sfd)):
                if e.startswith(".") or e == GATEWAY_SLOT:
                    continue
                notes.append(f"slot {e}: not used by NuOrb, set aside as {_set_aside_at(sfd, e)}")
            gfd = _real_dir_at(sfd, GATEWAY_SLOT, 0o755, ids.root, ids.root_g, notes)
            try:
                lfd = _real_dir_at(gfd, "log", 0o755, ids.root, ids.root_g, notes)
                try:
                    ltd = open_dir("log", dir_fd=tdir)
                    try:
                        _pin_dir(lfd, ltd, ("run",), (), ids, notes, f"{GATEWAY_SLOT}/log")
                    finally:
                        os.close(ltd)
                finally:
                    os.close(lfd)
                _pin_dir(gfd, tdir, SLOT_FILES, SLOT_KEEP, ids, notes, GATEWAY_SLOT)
            finally:
                os.close(gfd)
            st = os.fstat(sfd)
            if (st.st_uid, st.st_gid) != (ids.root, ids.root_g):
                os.fchown(sfd, ids.root, ids.root_g)
            if stat.S_IMODE(os.fstat(sfd).st_mode) != 0o755:
                os.fchmod(sfd, 0o755)
        finally:
            os.close(sfd)
    finally:
        os.close(tdir)
    return notes


def slot_problem(scandir: str = GATEWAY_SCANDIR, template: str = GATEWAY_TEMPLATE, root: int = 0) -> str | None:
    """Für den Guard (als hermes): Scandir, Slot, log/ und ihre Skripte gehören root, sind für niemanden sonst
    schreibbar und entsprechen der Vorlage. Sonst ein Grund."""
    try:
        tdir = open_dir(template)
    except OSError as exc:
        return f"gateway slot template {template} missing ({exc.__class__.__name__})"
    try:
        sfd = open_dir(scandir, trusted={0, root})
        try:
            gfd = open_dir(GATEWAY_SLOT, dir_fd=sfd, trusted={root})
            try:
                lfd = open_dir("log", dir_fd=gfd, trusted={root})
                try:
                    ltd = open_dir("log", dir_fd=tdir)
                    try:
                        checks = [(gfd, tdir, n, f"{GATEWAY_SLOT}/{n}") for n in SLOT_FILES] + \
                                 [(lfd, ltd, "run", f"{GATEWAY_SLOT}/log/run")]
                        for dfd, tfd, n, what in checks:
                            fd, st = open_file(dfd, n)
                            os.close(fd)
                            if st.st_uid != root or st.st_mode & 0o022 or st.st_nlink != 1:
                                return f"{what} is not owned by root or writable by others"
                            if read_at(dfd, n, 1 << 16) != read_at(tfd, n, 1 << 16):
                                return f"{what} differs from NuOrb's template"
                    finally:
                        os.close(ltd)
                finally:
                    os.close(lfd)
            finally:
                os.close(gfd)
        finally:
            os.close(sfd)
    except OSError as exc:
        return f"gateway slot {scandir}/{GATEWAY_SLOT} not pinned ({getattr(exc, 'strerror', None) or exc})"
    finally:
        os.close(tdir)
    return None


# ------------------------------------------------------------------ Hermes-Ausführungsorte in die Quarantäne (A1-1, A1-8)
# Runde 2 des Reviews: Hermes startet Profile unter /opt/data/profiles/<name>/ selbst (eigene config.yaml, .env, Cron,
# Plugins; H:hermes_cli/container_boot.py:88-157), ein Kommandozeilenaufruf folgt der Marke active_profile
# (H:hermes_cli/main.py:450-461). NuOrb nutzt nur das Standardprofil: beides wandert in jedem Modus in die Quarantäne.
# Im engen Modus zusätzlich Ordner, aus denen Hermes ohne Werkzeugaufruf Programme startet: scripts/ (Cron-Skripte,
# Webhook-Routen, H:cron/scheduler_script.py:341, H:gateway/platforms/webhook_filters.py:45), .local/bin
# (pip --user, uv tool; H:hermes_cli/auth_external_process.py:32 sucht dort, Login-Shells setzen es in den PATH) und
# installs/ mit aktiver Generation (Lazy Installs, beim Start jedes Hermes-Prozesses geladen, _active_generations).
# Läuft als hermes (Besitzer von /opt/data), nur über Deskriptoren: kein Symlink wird verfolgt, ein Symlink an der
# Stelle wandert selbst. Nichts wird gelöscht. Ziel wie nuorb_common._quarantine: nuorb-quarantine/<Zeit>-<Zufall>/.
QUARANTINE = "nuorb-quarantine"
PROFILE_PATHS = (("profiles",), ("active_profile",))
NARROW_EXEC_PATHS = (("scripts",), (".local", "bin"), ("installs",))


def _active_generations(dfd: int, any_facts: bool = False) -> list[str]:
    """Abhängigkeits-Generationen unter installs/, die Hermes beim Start JEDES Prozesses lädt (Folgeauftrag A1-8):
    H:pm/environments.py:464-512 activate_dependencies liest installs/<key>/facts.json und hängt die dort genannte
    Generation per site.addsitedir ein (führt ihre .pth-Dateien aus), unabhängig von security.allow_lazy_installs
    (Aufrufer: H:hermes_bootstrap.py:617, gateway/run.py, cron/worker_bootstrap.py:56). Aktiv ist ein Eintrag, dessen
    facts.json packages.venv.environment nennt; Symlink, Sonderdatei oder unlesbare Datei zählt als aktiv (fail
    closed). Ohne solche Datei nimmt Hermes das versiegelte /opt/hermes/.venv (H:pm/environments.py:297-305)."""
    try:
        ifd = os.open("installs", O_DIR, dir_fd=dfd)
    except FileNotFoundError:
        return []
    except OSError:   # Symlink oder Datei an der Stelle
        return ["installs"]
    found = []
    try:
        with os.scandir(ifd) as it:
            names = sorted(e.name for e in it)
        for n in names:
            try:
                kfd = os.open(n, O_DIR, dir_fd=ifd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP,):
                    found.append(f"installs/{n}")
                continue   # Datei: Hermes sucht nur Ordner installs/<key>/
            try:
                try:
                    data = read_at(kfd, "facts.json", 1 << 20)
                except OSError:
                    found.append(f"installs/{n}/facts.json")
                    continue
                if data is None:
                    continue
                try:
                    env = json.loads(data.decode("utf-8-sig")).get("packages", {}).get("venv", {}).get("environment")
                except (ValueError, AttributeError, UnicodeError):
                    found.append(f"installs/{n}/facts.json")
                    continue
                if env is not None or any_facts:   # any_facts: jede Auswahl (Boot, vor stage2: siehe boot_quarantine)
                    found.append(f"installs/{n}")
            finally:
                os.close(kfd)
    finally:
        os.close(ifd)
    return found


def install_generations(data_dir: str = "/opt/data") -> list[str]:
    """_active_generations für einen Pfad (Guard). Nicht prüfbar: als aktiv gemeldet."""
    try:
        base = open_dir(data_dir)
    except OSError as exc:
        return [f"{data_dir} ({exc.__class__.__name__})"]
    try:
        return _active_generations(base)
    except OSError as exc:
        return [f"installs ({exc.__class__.__name__})"]
    finally:
        os.close(base)


def _entry_in_use(dfd: int, name: str, any_facts: bool = False) -> bool:
    """Lohnt das Verschieben? Symlink, Datei oder Sonderdatei immer; ein Ordner nur mit Inhalt (Hermes legt
    profiles/ beim Start leer an, H:docker/stage2-hook.sh:250); active_profile nur, wenn es nicht „default“ nennt."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if name == "installs" and stat.S_ISDIR(st.st_mode):   # nur mit aktiver Generation (Hermes legt Sperren u. a. an)
        return bool(_active_generations(dfd, any_facts))
    if stat.S_ISDIR(st.st_mode):
        fd = os.open(name, O_DIR, dir_fd=dfd)
        try:
            with os.scandir(fd) as it:
                return any(True for _ in it)
        finally:
            os.close(fd)
    if name == "active_profile" and stat.S_ISREG(st.st_mode):
        data = read_at(dfd, name, 4096)
        return (data or b"").decode("utf-8", "replace").strip().lstrip("\ufeff") not in ("", "default")
    return True


def quarantine_hermes_paths(data_dir: str = "/opt/data", narrow: bool = False, *, boot: bool = False) -> list[str]:
    """profiles/ und active_profile (jeder Modus), im engen Modus scripts/, .local/bin und installs/ nach
    <data_dir>/nuorb-quarantine/<Zeit>-<Zufall>/<name> verschieben (renameat, nichts gelöscht). Meldungen zurück.
    boot=True (als root vor Hermes' stage2, boot_quarantine): installs/ schon mit irgendeiner facts.json, und neue
    Quarantäne-Ordner bekommen den Besitzer von data_dir (sonst gehörten sie root)."""
    notes: list[str] = []
    paths = PROFILE_PATHS + (NARROW_EXEC_PATHS if narrow else ())
    base = open_dir(data_dir)
    bst = os.fstat(base)

    def own(fd: int) -> None:
        if boot and os.geteuid() == 0:
            os.fchown(fd, bst.st_uid, bst.st_gid)

    qfd = None
    try:
        for parts in paths:
            rel = "/".join(parts)
            try:
                pfd = open_dir("/".join(parts[:-1]), dir_fd=base) if len(parts) > 1 else os.dup(base)
            except FileNotFoundError:
                continue
            except OSError as exc:   # Symlink in der Kette (.local als Link): der Link selbst wandert
                if exc.errno not in (errno.ELOOP, errno.ENOTDIR):
                    notes.append(f"{rel} not checked ({exc.__class__.__name__})")
                    continue
                parts, rel = parts[:1], parts[0]
                pfd = os.dup(base)
            try:
                if not _entry_in_use(pfd, parts[-1], any_facts=boot):
                    continue
                if qfd is None:
                    try:
                        os.mkdir(QUARANTINE, 0o700, dir_fd=base)
                    except FileExistsError:
                        pass
                    try:
                        bfd = os.open(QUARANTINE, O_DIR, dir_fd=base)
                    except OSError:   # Symlink oder Datei an der Stelle: eigener neuer Name daneben
                        alt = f"{QUARANTINE}-{secrets.token_hex(4)}"
                        os.mkdir(alt, 0o700, dir_fd=base)
                        bfd = os.open(alt, O_DIR, dir_fd=base)
                    try:
                        if os.fstat(bfd).st_uid == 0:
                            own(bfd)
                        sub = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
                        os.mkdir(sub, 0o700, dir_fd=bfd)
                        qfd = os.open(sub, O_DIR, dir_fd=bfd)
                        own(qfd)
                    finally:
                        os.close(bfd)
                dst = rel.replace("/", "-").lstrip(".")
                os.rename(parts[-1], dst, src_dir_fd=pfd, dst_dir_fd=qfd)   # qfd ist neu und leer: nichts ersetzt
                notes.append(f"{data_dir}/{rel} moved to {QUARANTINE}/.../{dst} (not used by NuOrb here, nothing deleted)")
            except OSError as exc:
                notes.append(f"{rel} not moved ({exc.__class__.__name__})")
            finally:
                os.close(pfd)
    finally:
        os.close(base)
        if qfd is not None:
            os.close(qfd)
    return notes


# ------------------------------------------------------------------ Ordner von hermes (Befund B, v0.7.8)
# hermes braucht im eigenen Bereich des Zustands-Volumes und im Modell-Volume feste Ordner: logs/stt (s6-log als
# hermes, nuorb-stt-log), cache/weather (Wetter-Cache), voices/ und stt/ (Modelle). Bis v0.7.8-Vorstufe legte
# nuorb-init sie per `mkdir -p` an. Das folgt einem Symlink an der Stelle (logs/stt -> nuorb/admin: s6-log scheitert
# an lock, Permission denied) und übernimmt die umask des Aufrufers: in s6-overlays stage2 ist die umask 0 (so auch
# H:hermes_cli/service_manager.py:449), neue Ordner wurden 0777. Darum hier, als hermes ohne Fähigkeiten, Komponente
# für Komponente über Deskriptoren: Symlink, Datei oder fremder Ordner an der Stelle wird beiseitegelegt (umbenannt zu
# .nuorb-off-<Name>, nichts gelöscht, Ziel eines Symlinks unberührt), dann neu angelegt, Modus fest 0755 am
# Deskriptor (auch vorhandene 0777-Ordner). Läuft bei jedem Start (nuorb-init, Schritt 2), idempotent.
HERMES_DIR_MODE = 0o755
HERMES_DIRS = (
    ("state", (("cache", "weather"), ("logs", "stt"))),   # unter $NUORB_HERMES_AREA (gehört hermes, 0750)
    ("models", (("voices",), ("stt",))),                  # unter $NUORB_MODELS (gehört hermes, models_volume)
)


def _own_dir_at(dfd: int, name: str, mode: int, uid: int, notes: list, where: str) -> int:
    """Ordner name in dfd, Besitzer uid, Modus mode. Alles andere an der Stelle: beiseite (Protokoll), neu anlegen."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        st = None
    if st is not None:
        why = None
        if stat.S_ISLNK(st.st_mode):
            why = "symlink"
        elif not stat.S_ISDIR(st.st_mode):
            why = "not a directory"
        elif st.st_uid != uid:
            why = f"directory of uid {st.st_uid}"
        if why:
            notes.append(f"{where}/{name}: {why}, set aside as {_set_aside_at(dfd, name)} (nothing deleted)")
        elif stat.S_IMODE(st.st_mode) != mode:
            notes.append(f"{where}/{name}: mode {stat.S_IMODE(st.st_mode):o} set to {mode:o}")
    # mkdir_at: O_NOFOLLOW|O_DIRECTORY, Modus am Deskriptor; wurde zwischendurch getauscht, scheitert es (UnsafePath/EPERM)
    fd = mkdir_at(dfd, name, mode, uid, -1)
    if os.fstat(fd).st_uid != uid:
        os.close(fd)
        raise UnsafePath(errno.EPERM, "Ordner gehört einem anderen Benutzer", f"{where}/{name}")
    return fd


def ensure_hermes_dirs(state_area: str | None = None, models: str | None = None, *, uid: int | None = None,
                       mode: int = HERMES_DIR_MODE) -> list[str]:
    """Ordner von hermes (HERMES_DIRS) prüfen und anlegen, als hermes (uid: erwarteter Besitzer, Standard euid).
    Fehlt ein Volume, wird es übersprungen (Meldung). Gibt die Meldungen zurück; unerwartete Fehler: OSError."""
    uid = os.geteuid() if uid is None else uid
    bases = {"state": state_area or os.environ.get("NUORB_HERMES_AREA", os.path.join(STATE, "hermes")),
             "models": models or MODELS}
    notes: list[str] = []
    for key, rels in HERMES_DIRS:
        top = bases[key]
        try:
            bfd = open_dir(top)
        except FileNotFoundError:
            notes.append(f"{top} not available, skipped")
            continue
        try:
            for rel in rels:
                fd, where = os.dup(bfd), top
                try:
                    for part in rel:
                        nfd = _own_dir_at(fd, part, mode, uid, notes, where)
                        os.close(fd)
                        fd, where = nfd, f"{where}/{part}"
                finally:
                    os.close(fd)
        finally:
            os.close(bfd)
    return notes


def boot_mode() -> str:
    """Werkzeugmodus beim Boot, wie nuorb_common.effective_mode (tools.json und mode.json im Zustands-Volume, gehören
    nuorb; hermes schreibt dort nichts). Nicht lesbar oder kaputt: narrow (strenger geht nicht falsch)."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import nuorb_common
        return nuorb_common.effective_mode()
    except Exception:   # noqa: BLE001
        return "narrow"


def boot_quarantine(data_dir: str = "/opt/data", mode: str | None = None) -> list[str]:
    """Review final F1: /etc/cont-init.d/00-nuorb-quarantine, als root VOR Hermes' stage2 (cont-init 01). stage2 baut
    als hermes die in installs/*/facts.json festgehaltenen Extras und Plugins neu (H:docker/stage2-hook.sh:666-683,
    H:pm/recovery.py:92-131 refresh_dependencies -> sync_venv), cont-init 02 liest die Profile. Ein erweiterter Lauf
    könnte dort Paketquellen hinterlegen, deren Build Code ausführt, bei jedem Boot vor nuorb-init. Darum hier schon:
    Profile und active_profile (jeder Modus), im engen Modus installs/ mit irgendeiner facts.json (eine frische
    Installation hat keine, stage2 meldet dann „base“, :111-112), scripts/, .local/bin. Zu dieser Zeit läuft kein
    Prozess als hermes (kein Wettlauf); trotzdem nur über Deskriptoren, kein Symlink verfolgt, nichts gelöscht."""
    narrow = (mode or boot_mode()) != "extended"
    return quarantine_hermes_paths(data_dir, narrow, boot=True)


def write_marker(name: str, text: str) -> None:
    try:
        rfd = open_dir(RUN, trusted={0})
        try:
            nfd = mkdir_at(rfd, "nuorb", 0o755, 0, 0)
        finally:
            os.close(rfd)
        try:
            write_at(nfd, name, (text + "\n").encode(), 0o644, 0, 0)
        finally:
            os.close(nfd)
    except OSError as exc:
        log(f"marker {name} not written ({exc})")


def main(argv: list[str]) -> int:
    if argv[1:2] == ["init"]:
        if os.geteuid() != 0:
            log("nuorb_fsops init must run as root")
            return 2
        try:
            return init()
        except OSError as exc:
            log(f"ERROR while preparing {STATE}: {exc}")
            write_marker("init-failed", f"state volume: {exc}")
            return 1
    if argv[1:2] == ["pin-gateway-slots"]:
        if os.geteuid() != 0:
            log("nuorb_fsops pin-gateway-slots must run as root")
            return 2
        try:
            for n in pin_gateway_slots(argv[2] if len(argv) > 2 else GATEWAY_SCANDIR):
                log(f"gateway slots: {n}")
        except OSError as exc:
            log(f"ERROR: gateway slots not pinned ({exc}), the Hermes gateway is not started")
            write_marker("gateway-slots-failed", str(exc)[:500])
            return 1
        return 0
    if argv[1:2] == ["quarantine-hermes-paths"]:
        # als hermes (nuorb-init, vor dem Hermes-Teil von first_run): Profile und active_profile beiseite
        if os.geteuid() == 0:
            log("nuorb_fsops quarantine-hermes-paths must not run as root (as hermes)")
            return 2
        narrow = "--narrow" in argv[2:]
        data = next((a for a in argv[2:] if not a.startswith("--")), os.environ.get("HERMES_HOME", "/opt/data"))
        try:
            for n in quarantine_hermes_paths(data, narrow):
                log(f"Hermes profiles: {n}")
        except OSError as exc:
            log(f"ERROR: {data} not checked for Hermes profiles ({exc})")
            return 1
        return 0
    if argv[1:2] == ["hermes-dirs"]:
        # als hermes (nuorb-init, Schritt 2): logs/stt, cache/weather, voices/, stt/ (Befund B)
        if os.geteuid() == 0:
            log("nuorb_fsops hermes-dirs must not run as root (as hermes)")
            return 2
        try:
            for n in ensure_hermes_dirs():
                log(f"hermes folders: {n}")
        except OSError as exc:
            log(f"ERROR: hermes folders not prepared ({exc})")
            return 1
        return 0
    if argv[1:2] == ["boot-quarantine"]:
        # als root aus /etc/cont-init.d/00-nuorb-quarantine, vor Hermes' stage2
        if os.geteuid() != 0:
            log("nuorb_fsops boot-quarantine must run as root")
            return 2
        data = argv[2] if len(argv) > 2 else os.environ.get("HERMES_HOME", "/opt/data")
        try:
            for n in boot_quarantine(data):
                log(f"before Hermes setup: {n}")
        except FileNotFoundError:
            return 0   # kein Volume (noch nichts da)
        except OSError as exc:
            log(f"ERROR: {data} not checked before Hermes setup ({exc})")
            return 1
        return 0
    print("usage: nuorb_fsops.py init | pin-gateway-slots [SCANDIR] | quarantine-hermes-paths [--narrow] [DATA]"
          " | hermes-dirs | boot-quarantine [DATA]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
