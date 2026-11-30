"""NuOrb-Server (Docker): gemeinsame Bausteine für UI- und Admin-Hülle.

- Pfade im Container
- Zertifikate (eigene Heim-CA + Server-Zertifikat, oder eigene Dateien)
- Kopplung: Einmal-Codes (Admin erzeugt), Geräte-Tokens (UI prüft)

Geheimnisse liegen nur als SHA-256 auf der Platte (Codes und Tokens), Dateien mit Modus 600.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import contextvars
import os
import re
import secrets
import sys
import time
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import nuorb_devices   # Geräteliste, liegt daneben (nur Standardbibliothek)

# ------------------------------------------------------------------ Pfade
DATA = Path(os.environ.get("HERMES_HOME", "/opt/data"))          # Hermes-Daten (Volume, gehört hermes)
# Ab v0.7.8: NuOrbs Zustand im eigenen Volume (Einhängepunkt gehört root, siehe nuorb_fsops.py), nicht mehr unter DATA.
# Darunter nuorb/ (Geheimnisse, Einstellungen: nur nuorb), hermes/ (was Hermes-Prozesse für NuOrb schreiben: Cache,
# STT-Protokoll, Download-Stand) und policy/ (Regeln: nuorb schreibt, Zustand: nur der Policy-Dienst nuorbpol).
STATE_ROOT = Path(os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state"))
# alles von NuOrb-Server. NUORB_DIR=/proc/self/fd/N (Deskriptor-Umweg von v0.7.5) wird weiter verstanden.
J = Path(os.environ["NUORB_DIR"]) if os.environ.get("NUORB_DIR", "").startswith("/proc/self/fd/") \
    else Path(os.environ.get("NUORB_STATE", STATE_ROOT / "nuorb"))
HERMES_AREA = Path(os.environ.get("NUORB_HERMES_AREA", STATE_ROOT / "hermes"))
CONF = J / "config"                                              # ui.json, internal.token, devices.json, pairing.json
CERTS = J / "certs"
MODELS = Path(os.environ.get("NUORB_MODELS", "/opt/models"))    # Stimmen + STT-Modelle (Volume)
APP = Path(__file__).resolve().parent
DEVICES = CONF / "devices.json"
PAIRING = CONF / "pairing.json"

# ------------------------------------------------------------------ getrennte Benutzer (v0.7.4, v0.7.8)
# Admin-Panel und Oberfläche laufen als „nuorb“, Hermes und damit die Werkzeuge des Sprachmodells als „hermes“, die
# Werkzeug-Policy als „nuorbpol“. Ab v0.7.8 schreibt nuorb nie mehr im Bereich von Hermes (das erledigen der Hermes-Teil
# von first_run und der Hermes-Dateidienst als hermes) und hat keine Fähigkeiten mehr. Hermes darf genau diese
# NuOrb-Dateien lesen (CONF ist setgid Gruppe hermes, diese Dateien 0640, alle anderen 0600):
NUORB_USER, HERMES_USER = "nuorb", "hermes"
HERMES_READS = ("mcp.token", "weather.json", "weather.env", "ui.json", "tools.json")   # ui.json: Stimme; tools.json: Modus
RECLAIM_SKIP = ("installs", "cache")                                  # Laufzeiten und Zwischenspeicher von Hermes, groß


def user_ids(name: str) -> tuple[int, int] | None:
    import pwd
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        return None
    return pw.pw_uid, pw.pw_gid


# ------------------------------------------------------------------ Wer lauscht auf einem lokalen Port? (Review Gate D G2)
# Clients mit Schlüssel (Aufgabenverwaltung -> Coding-Gateway 8643, Coding-Gateway -> LLM-Proxy 8650) prüfen vor dem
# Senden, dass der lauschende Socket der erwarteten uid gehört. Sonst ginge der Bearer an jeden, der den Port gerade
# hält (Neustart, Absturz, Start des Containers). /proc/net/tcp gilt für den Netz-Namespace des Containers.
# Zwei Prüfungen (Review Welle 3 W9):
#   listener_problem  vor dem Verbinden: wer könnte eine Verbindung an 127.0.0.1:<Port> annehmen? Dazwischen kann der
#                     Lauscher wechseln. Reicht allein nur, wo NuOrb die Verbindung nicht selbst aufbaut (Guard, 8650).
#   peer_problem      nach dem Verbinden, vor dem Schlüssel: wer HAT genau diese Verbindung angenommen? (HttpTransport)
PROC_NET_TCP = ("/proc/net/tcp", "/proc/net/tcp6")


NOTHING_LISTENS = "nothing listens, key not sent"   # einziger Grund, bei dem Warten erlaubt ist (nuorb_coding)
# Lokale Adressen, deren Lauscher eine Verbindung an 127.0.0.1 annehmen kann (IPv4-mapped vorher aufgelöst). [::]
# nur ohne V6ONLY (v6only_inodes). Andere (127.0.0.2, [::1], Netzadressen) können es nicht: sie sind weder ein Grund
# zum Ablehnen (sonst legt hermes den Coding-Weg lahm) noch je der erwartete Lauscher.
_LOOPBACK_ACCEPT = frozenset({"127.0.0.1", "0.0.0.0", "::"})  # noqa: S104 (Vergleich, kein bind)


def _proc_addr(text: str) -> tuple[str, int]:
    """'0100007F:21C3' aus /proc/net/tcp(6) -> ('127.0.0.1', 8643); ::ffff:a.b.c.d wird a.b.c.d. ValueError bei
    anderem Format. Der Kern schreibt jedes 32-Bit-Wort in der Byte-Reihenfolge der CPU."""
    host, sep, port = text.rpartition(":")
    if not sep or len(host) not in (8, 32):
        raise ValueError(text)
    raw = b"".join(int(host[i:i + 8], 16).to_bytes(4, sys.byteorder) for i in range(0, len(host), 8))
    ip = ipaddress.ip_address(raw)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip), int(port, 16)


def _proc_rows(files: tuple[str, ...]) -> list[list[str]]:
    """Zeilen aus tcp und tcp6, in Felder zerlegt. Die erste Datei (tcp) muss lesbar sein (sonst OSError), weitere
    (tcp6) dürfen fehlen. Zu kurze Zeilen werden übergangen."""
    out: list[list[str]] = []
    for i, path in enumerate(files):
        try:
            with open(path, encoding="ascii", errors="replace") as f:
                lines = f.read(1 << 24).splitlines()[1:]
        except FileNotFoundError:
            if i == 0:
                raise
            continue
        out += [p for p in map(str.split, lines) if len(p) >= 8 and ":" in p[1]]
    return out


def v6only_inodes(port: int) -> set[int]:
    """Inodes der IPv6-Lauscher auf diesem Port, die sicher V6ONLY sind (sie nehmen nichts an 127.0.0.1 an). Steht
    nicht in /proc/net/tcp6, darum über sock_diag (Netlink, ohne Rechte, linux/inet_diag.h). V6ONLY lässt sich nach
    dem bind nicht mehr ändern. Nicht verfügbar oder unklare Antwort: OSError."""
    import socket
    import struct
    out: set[int] = set()
    family = getattr(socket, "AF_NETLINK", None)
    if family is None:
        raise OSError("no netlink")
    with socket.socket(family, socket.SOCK_RAW, 4) as s:   # 4 = NETLINK_SOCK_DIAG
        s.settimeout(2)
        s.bind((0, 0))
        # inet_diag_req_v2: Familie, TCP, keine Zusatzfelder, nur LISTEN (1 << 10), Quellport; alles andere offen
        req = struct.pack("=BBBBI", socket.AF_INET6, socket.IPPROTO_TCP, 0, 0, 1 << 10) + struct.pack(">HH", port, 0) \
            + bytes(36) + b"\xff" * 8
        # nlmsghdr: SOCK_DIAG_BY_FAMILY (20), NLM_F_REQUEST | NLM_F_DUMP
        s.sendto(struct.pack("=IHHII", 16 + len(req), 20, 0x301, 1, 0) + req, (0, 0))
        while True:
            data, (sender, _groups) = s.recvfrom(1 << 17)
            if sender != 0:   # nur Antworten des Kerns (pid 0)
                continue
            while data:
                if len(data) < 16:
                    raise OSError("short netlink message")
                length, typ = struct.unpack_from("=IH", data)
                if length < 16 or length > len(data) or typ == 2:   # NLMSG_ERROR
                    raise OSError("sock_diag failed")
                if typ == 3:   # NLMSG_DONE
                    return out
                # inet_diag_msg (72 Byte): Familie, Zustand, …, Quellport ab 4, Inode ab 68, danach Attribute
                if typ == 20 and length >= 16 + 72 and data[17] == 10 \
                        and struct.unpack_from(">H", data, 20)[0] == port:
                    inode = struct.unpack_from("=I", data, 16 + 68)[0]
                    pos = 16 + 72
                    while pos + 4 <= length:
                        alen, atyp = struct.unpack_from("=HH", data, pos)
                        if alen < 4 or pos + alen > length:
                            raise OSError("bad sock_diag attribute")
                        if atyp == 11 and alen >= 5 and data[pos + 4] == 1 and inode:   # INET_DIAG_SKV6ONLY
                            out.add(inode)
                        pos += (alen + 3) & ~3
                data = data[(length + 3) & ~3:]


def listener_uids(port: int, files: tuple[str, ...] = PROC_NET_TCP) -> set[int]:
    """uids ALLER Lauscher (Zustand 0A) auf diesem Port, jede Adresse, IPv4 und IPv6. Für Ziele, die auf irgendeiner
    eigenen Adresse liegen können (nuorb_llmproxy.check_listener): dort darf kein Lauscher wegfallen. Für Verbindungen
    an 127.0.0.1 siehe loopback_listener_uids. Unlesbare Zeilen werden übergangen, /proc nicht lesbar: OSError."""
    out: set[int] = set()
    for parts in _proc_rows(files):
        if parts[3] != "0A":
            continue
        try:
            if int(parts[1].rsplit(":", 1)[1], 16) == port:
                out.add(int(parts[7]))
        except ValueError:
            continue
    return out


def loopback_listener_uids(port: int, files: tuple[str, ...] = PROC_NET_TCP) -> set[int]:
    """uids aller Sockets im Zustand LISTEN (0A) auf diesem Port, die eine Verbindung an 127.0.0.1 annehmen können:
    127.0.0.1, 0.0.0.0 (auch als ::ffff:…) und [::] ohne V6ONLY. Lässt sich V6ONLY nicht feststellen, zählt [::]
    mit (fail closed), ebenso eine nicht lesbare Adresse. OSError, wenn /proc nicht lesbar ist."""
    out: set[int] = set()
    v6only: set[int] | None = None
    for parts in _proc_rows(files):
        if parts[3] != "0A":
            continue
        try:
            if int(parts[1].rsplit(":", 1)[1], 16) != port:
                continue
            uid = int(parts[7])
        except ValueError:
            continue
        try:
            host = _proc_addr(parts[1])[0]
        except ValueError:
            host = "::ffff:0.0.0.0"   # unklar: wie jede Adresse behandeln
        else:
            if host not in _LOOPBACK_ACCEPT:
                continue
        if host == "::":
            if v6only is None:
                try:
                    v6only = v6only_inodes(port)
                except OSError:
                    v6only = set()
            if len(parts) > 9 and parts[9].isdigit() and int(parts[9]) in v6only:
                continue
        out.add(uid)
    return out


def _peer_name(sock: Any) -> list[tuple[str, int]]:
    """[(Gegenstelle), (eigenes Ende)] eines verbundenen Sockets, IPv4-mapped aufgelöst."""
    return [(str(getattr(ip, "ipv4_mapped", None) or ip), int(a[1]))
            for a in (sock.getpeername(), sock.getsockname()) for ip in (ipaddress.ip_address(a[0]),)]


def _accepted(ends: list[tuple[str, int]], files: tuple[str, ...], wait: float,
              expected: frozenset[int] | None) -> tuple[set[int], bool]:
    """(uids der Gegenstelle, sicher angenommen?) für peer_problem und peer_uids. expected None: jede uid ist recht.

    Sicher ist nur ein Ergebnis, das in zwei Lesungen nacheinander gleich ist (uid und Inode). Der Kern liest uid und
    Inode einer Zeile nicht gemeinsam: Während accept() kann sie schon eine Inode, aber noch die alte uid zeigen (0
    auf älteren Kerneln, sonst die des Lauschers). Steht die Inode, ist das Annehmen so gut wie fertig, die zweite
    Lesung zeigt die echte uid (Review 3b X3). Erst damit ist auch uid 0 aussagekräftig."""
    peer, own = ends
    end = time.monotonic() + wait
    pause = 0.002
    last: set[tuple[int, int]] = set()
    while True:
        rows: set[tuple[int, int]] = set()
        pending = False
        for parts in _proc_rows(files):
            try:
                if parts[3] != "01" or _proc_addr(parts[1]) != peer or _proc_addr(parts[2]) != own:
                    continue
                uid, inode = int(parts[7]), int(parts[9])
            except (ValueError, IndexError):
                continue
            if inode == 0 or (uid == 0 and expected is not None and 0 not in expected):
                pending = True
            else:
                rows.add((uid, inode))
        uids = {uid for uid, _ in rows}
        if expected is not None and uids - expected:
            return uids, False                    # fremde uid: sofort ablehnen
        good = bool(rows) and not pending
        if good and rows == last:
            return uids, True
        if time.monotonic() >= end and not (good and not last):   # nach der ersten guten Lesung noch genau eine
            return set(), False
        last = rows if good else set()
        time.sleep(pause)
        pause = min(pause * 2, 0.05)


def peer_uids(sock: Any, files: tuple[str, ...] = PROC_NET_TCP, wait: float = 10.0) -> set[int]:
    """uid des Prozesses, der diese bestehende Verbindung angenommen hat, egal welche (für die Bestätigung einer
    Zieladresse, nuorb_llmproxy.accept_uids). OSError, wenn es sich in der Zeit nicht sicher feststellen lässt."""
    try:
        uids, sure = _accepted(_peer_name(sock), files, wait, None)
    except ValueError as exc:
        raise OSError(f"peer address not readable ({exc.__class__.__name__})") from None
    if not sure:
        raise OSError("connection not accepted in time")
    return uids


def peer_problem(sock: Any, expect_uid: int | Iterable[int] | None, what: str = "",
                 files: tuple[str, ...] = PROC_NET_TCP, wait: float = 10.0) -> str | None:
    """None, wenn die Gegenstelle GENAU dieser bestehenden Verbindung ein angenommener Socket der uid expect_uid ist
    (oder einer der uids, Review 3b X3). Vor dem Senden eines Schlüssels auf demselben Socket aufrufen (Review Welle 3 W9, kein Fenster mehr zwischen
    Prüfung und Verbindung).

    Was /proc/net/tcp für die Gegenstelle zeigt (Adressen vertauscht, Versuch mit getrennten uids auf Kernel 7.3):
      * angenommen: inode != 0 und die uid des Prozesses, der accept() aufgerufen hat (nicht des Lauschers),
      * noch nicht angenommen: inode 0, uid des Lauschers. Ältere Kernel liefern ohne Socket-Inode uid 0 (laut
        Kernelquelle, hier nicht nachgestellt).
    Darum zählt nur eine angenommene Verbindung (Zustand 01, inode != 0), zweimal nacheinander gleich gelesen
    (_accepted). Vorher wird höchstens wait Sekunden gewartet, ohne etwas zu senden. uid 0 gilt als Übergang, außer sie
    wird ausdrücklich erwartet. Eine fremde uid lehnt sofort ab. Blockiert bis zu wait Sekunden, in einer
    Ereignisschleife also nur in einem eigenen Thread aufrufen. Keine Zeile, Zeit abgelaufen, Socket zu, /proc nicht lesbar, erwarteter Benutzer unbekannt: abgelehnt (fail closed)."""
    name = what or "peer"
    expected: frozenset[int] = frozenset()
    if isinstance(expect_uid, int):
        expected = frozenset({expect_uid})
    elif expect_uid is not None:
        expected = frozenset(expect_uid)
    if not expected:
        return f"{name}: expected owner unknown, key not sent"
    try:
        ends = _peer_name(sock)
        name = f"{name} ({ends[0][0]}:{ends[0][1]})"
        uids, sure = _accepted(ends, files, wait, expected)
    except (OSError, ValueError) as exc:
        return f"{name}: owner of the connection not checkable ({exc.__class__.__name__}), key not sent"
    if uids - expected:
        return (f"{name}: connection accepted by uid {','.join(str(u) for u in sorted(uids))}, expected "
                f"{','.join(str(u) for u in sorted(expected))}: key not sent (port taken over?)")
    return None if sure else f"{name}: owner of the connection not checkable (not accepted in time), key not sent"


def listener_problem(port: int, expect_uid: int | None, what: str = "",
                     files: tuple[str, ...] = PROC_NET_TCP) -> str | None:
    """None, wenn alle Lauscher, die eine Verbindung an 127.0.0.1:port annehmen können (loopback_listener_uids), der uid
    expect_uid gehören. Sonst der Grund (fail closed: nichts lauscht, fremde uid, gemischte uids, /proc nicht lesbar,
    erwarteter Benutzer unbekannt). Gilt nur für diesen Augenblick, siehe peer_problem."""
    name = f"{what} (127.0.0.1:{port})" if what else f"127.0.0.1:{port}"
    if expect_uid is None:
        return f"{name}: expected owner unknown, key not sent"
    try:
        uids = loopback_listener_uids(int(port), files)
    except OSError as exc:
        return f"{name}: listener not checkable ({exc.__class__.__name__}), key not sent"
    if not uids:
        return f"{name}: {NOTHING_LISTENS}"
    if uids != {expect_uid}:
        return (f"{name} is held by uid {','.join(str(u) for u in sorted(uids))}, expected {expect_uid}: "
                "key not sent (port taken over?)")
    return None


def separated() -> bool:
    """True, wenn dieser Prozess als nuorb läuft (Image ab v0.7.4). In Tests und alten Images: False."""
    ids = user_ids(NUORB_USER)
    return ids is not None and os.geteuid() == ids[0]


def in_nuorb_area(p: Path) -> bool:
    """Gehört p zu den Dateien von nuorb (Geheimnisse, Einstellungen)? Ab v0.7.8 ist das genau J (eigenes Volume)."""
    if not isinstance(p, Path):
        return False
    try:
        Path(os.path.abspath(p)).relative_to(J)
    except ValueError:
        return False
    return True


def fix_owner(p: Path, target: Path | None = None) -> None:
    """Beim Schreiben als nuorb (Haken PREPARE_TMP/AFTER_WRITE des Panels): Lesedateien für Hermes in CONF auf 0640 (Gruppe
    hermes vom setgid-Ordner), Regeln und Modus der Policy auf 0644. Ab v0.7.8 nie ein chown, nichts außerhalb.
    target: Ziel, wenn p die Zwischendatei vor dem Umbenennen ist. Pfade von Hermes (HPath, Hermes-Dateidienst) und
    alles außerhalb: nichts. Ohne Trennung (Tests, alte Images) passiert nichts. Fehler werden ignoriert."""
    t = target if target is not None else p
    if not separated() or not isinstance(t, Path) or not isinstance(p, Path):
        return
    t = Path(os.path.abspath(t))
    with contextlib.suppress(OSError):
        if t.parent == Path(os.path.abspath(CONF)) and t.name in HERMES_READS:
            os.chmod(p, 0o640)
        elif t in (Path(os.path.abspath(POLICY_RULES)), Path(os.path.abspath(POLICY_MODE))):
            os.chmod(p, 0o644)   # Regeln/Modus (Datei-Editor): wie write_policy_file, gehört nuorb, nie chown


def admin_hooks(adm) -> None:
    """Hooks von NuOrb-Admin (server.py) für getrennte Benutzer setzen: im Panel und in first_run gleich."""
    adm.PREPARE_TMP = fix_owner
    adm.AFTER_WRITE = fix_owner
    adm.AFTER_HERMES = None     # ab v0.7.8 läuft die Hermes-CLI als hermes (Hermes-Dateidienst), nichts zurückzugeben
    adm.ENV_MODE = 0o600        # .env liest nur noch hermes (die Oberfläche bekommt ihren Schlüssel vom Panel)
    orig = getattr(adm, "dump_rt", None)
    if orig is not None and not getattr(orig, "_nuorb_fb", False):
        def dump_rt(data, _orig=orig) -> str:   # A1 Runde 2: markierten Fallback-Block erhalten (fix_fallback_block)
            return fix_fallback_block(_orig(data))
        dump_rt._nuorb_fb = True   # type: ignore[attr-defined]
        adm.dump_rt = dump_rt


FB_START = "# >>> nuorb-claude-fallback (scripts/steuerung-claude-fallback.sh)\n"
FB_END = "# <<< nuorb-claude-fallback\n"
_FB_BLOCK = re.compile(r"# >>> nuorb-claude-fallback.*?# <<< nuorb-claude-fallback\n", re.S)
_FB_LINE = re.compile(r"^[ \t]*# (?:>>>|<<<) nuorb-claude-fallback[^\n]*\n?", re.M)
_FB_KEY = re.compile(r"^fallback_providers:[^\n]*\n(?:(?:[ \t]+[^\n]*|[ \t]*)\n)*", re.M)
_FB_PANEL = re.compile(r"fallback_providers:\n  - provider: anthropic\n    model: [^\s#]+\n")


def fix_fallback_block(text: str) -> str:
    """Das Panel verwaltet den Claude-Fallback als markierten Block am Dateiende (nuorb-admin server.py fb_block_set,
    FB_BLOCK). Löscht die Erlaubnisliste Schlüssel davor, gehen in ruamel die Kommentare und damit die Marken verloren
    (der Block stünde dann „außerhalb“, das Panel meldet 409). Steht fallback_providers genau in der Form des Panels
    unmarkiert da, kommt es wieder markiert ans Ende; verwaiste Marken fallen weg. Andere Formen bleiben unberührt."""
    if _FB_BLOCK.search(text) and not re.search(r"^fallback_providers:", _FB_BLOCK.sub("", text), re.M):
        return text
    rest = _FB_LINE.sub("", text)
    m = _FB_KEY.search(rest)
    if not m or not _FB_PANEL.fullmatch(m.group(0).rstrip("\n").rstrip() + "\n"):
        return text
    body = m.group(0).rstrip("\n") + "\n"
    rest = rest[:m.start()] + rest[m.end():]
    return rest.rstrip("\n") + "\n" + FB_START + body + FB_END


def reclaim_hermes_files(root: Path = DATA) -> int:
    """Bis v0.7.7: was nuorb im Bereich von Hermes anlegte, an hermes zurückgeben (rekursives chown mit Fähigkeiten,
    angreifbar über Symlinks). Ab v0.7.8 schreibt nuorb dort nicht mehr; die einmalige Rückgabe alter Reste macht
    nuorb_fsops.reclaim_data_once fd-basiert als root. Bleibt als leere Hülle für ältere Aufrufer."""
    return 0

# ------------------------------------------------------------------ Werkzeuge von Hermes (S5/S6, v0.7.8: H1 alle Kanäle)
# Enger Standard für die Plattform api_server (NuOrb-Oberfläche und App): was ein Sprachassistent braucht.
# Alle aktiven MCP-Server kommen von Hermes automatisch dazu. „extended“ = alle Werkzeuge des API-Servers.
TOOLS_FILE = CONF / "tools.json"
TOOLSETS = {"narrow": ["web", "vision", "skills", "cronjob", "todo", "memory", "session_search"],
            "extended": ["hermes-api-server"]}
# Default-deny für jede Plattform (H1). Hermes nimmt für eine Plattform ohne Eintrag ihr volles Standard-Bündel
# (H:hermes_cli/tools_config.py:572-582, z. B. hermes-cron = alle Kernwerkzeuge, H:toolsets.py:200). Darum steht jede
# in Hermes v0.23.4 bekannte Plattform (H:hermes_cli/platforms.py:15-34) ausdrücklich in config.yaml. Eine
# ausdrücklich leere Liste heißt: keine Werkzeuge, auch keine MCP-Server (H:hermes_cli/tools_config.py:631-634).
KNOWN_PLATFORMS = ("cli", "telegram", "discord", "slack", "whatsapp", "whatsapp_cloud", "signal", "bluebubbles",
                   "email", "mattermost", "matrix", "dingtalk", "feishu", "wecom", "wecom_callback", "weixin", "qqbot",
                   "webhook", "api_server", "cron")
# Cron (Erinnerungen, Berichte): wie der enge Standard, ohne cronjob (Hermes sperrt es in Cron ohnehin,
# H:cron/scheduler.py:419-430). Erweitert nie mehr als der API-Server erweitert.
CRON_TOOLSETS = {"narrow": ["web", "vision", "skills", "todo", "memory", "session_search"],
                 "extended": ["hermes-api-server"]}
# agent.disabled_toolsets: globale Sperre, zuletzt abgezogen, für alle Plattformen (H:hermes_cli/tools_config.py:
# 640-647, H:model_tools.py:333-354), auch für Cron-Jobs mit eigener enabled_toolsets-Liste (H:cron/scheduler.py:
# 419-438,2465-2466) und für Unteragenten, die die Sperrliste der Eltern erben (H:tools/delegate_tool_toolsets.py:
# 77-123). Immer gesperrt: was NuOrb nie braucht und ein Cron-Job sonst über enabled_toolsets bekäme.
DISABLED_ALWAYS = ["computer_use", "kanban", "tts", "video", "video_gen", "discord", "discord_admin"]
DISABLED_NARROW = ["terminal", "file", "code_execution", "browser", "delegation", "image_gen", "connections"]
NUORB_DISABLED = set(DISABLED_ALWAYS + DISABLED_NARROW)   # Einträge, die NuOrb verwaltet (eigene bleiben)
# Freigaben dort, wo niemand eine Karte beantworten kann: immer ablehnen (Hermes-Standard ist deny,
# H:tools/approval_context.py:369-393; NuOrb schreibt es ausdrücklich, und hermes_guard.py prüft es).
# Modellrunden je Lauf (Review Bündel B7). Ohne agent.max_turns hat Hermes keine Grenze (H:hermes_cli/config.py:1609-
# 1641), auch unter /v1/runs (H:gateway/platforms/api_server.py:2222, H:gateway/run_turn_runner.py:1391-1393). Nur eine
# Vorgabe: ein vorhandener Wert bleibt, auch beim Update. Hermes' eigene Startkonfiguration setzt 500.
DEFAULT_MAX_TURNS = 200
APPROVAL_LIMITS = {"cron_mode": "deny", "unattended_mode": "deny", "single_query_mode": "deny"}
POLICY_CMD = "/opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_policy.py"
POLICY_PRE = r".*"    # jeder Aufruf: Regeln aus rules.json können jedes Werkzeug betreffen (v0.7.2)
POLICY_POST = r".*"   # v0.7.8: jeder Aufruf; welche Werkzeuge fremde Inhalte liefern, entscheidet nur der Dienst (M2)
POLICY_TIMEOUT = 10

# Policy-Dienst (v0.7.8, H3): Regeln und Modus schreibt nur das Admin-Panel (nuorb), Marken und Protokoll nur der
# Dienst (nuorbpol). hermes darf hier nichts schreiben. Pfade wie in nuorb_policyd.py (gleiche Umgebungsvariablen).
POLICY_SOCKET = Path(os.environ.get("NUORB_POLICY_SOCKET", "/run/nuorb-policy/policy.sock"))
POLICY_RULES = Path(os.environ.get("NUORB_POLICY_RULES", "/opt/nuorb-policy/rules.json"))
POLICY_DIR = POLICY_RULES.parent
POLICY_MODE = POLICY_DIR / "mode.json"
POLICY_STATE = Path(os.environ.get("NUORB_POLICY_STATE", "/opt/nuorb-policy/state"))
POLICY_LOG = POLICY_STATE / "log.jsonl"
# bis v0.7.7 unter /opt/data/nuorb/policy (im Bereich von hermes). nuorb-init (nuorb_fsops.migrate) kopiert sie einmalig
# unverändert hierher; übernommen werden daraus nur verschärfende Regeln (Pfad vom Dateirechte-Agenten angepasst).
POLICY_LEGACY_RULES = J / "legacy" / "policy-rules.json"
POLICY_TEMPLATE = {
    "_info": "NuOrb tool rules. The first matching rule wins. Without a matching rule: tools with an effect need a "
             "confirmation after outside content was read, everything else is allowed. "
             "level: allow | confirm | confirm_after_outside | deny. timeout (seconds) caps shell and Python. "
             "outside: true marks the conversation like a web page does. A broken file or rule never allows more: "
             "an invalid rule acts as deny for its pattern, a broken file asks for confirmation of every action.",
    "rules": [],
    "examples": [
        {"match": "terminal", "level": "confirm", "timeout": 60},
        {"match": "mcp__smarthome_schalten__*", "level": "confirm"},
        {"match": "mcp__myserver__*", "level": "confirm_after_outside", "outside": True},
        {"match": "image_generate", "level": "deny"},
    ],
}


def write_policy_file(p: Path, data) -> None:
    """Datei im Policy-Ordner schreiben (Regeln, Modus): atomar, 0644, ohne Symlinks zu folgen und OHNE fix_owner.
    Die Datei muss nuorb gehören bleiben; gehört sie hermes, behandelt der Dienst sie als manipuliert (H3)."""
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def write_policy_mode(mode: str) -> bool:
    """Modus für den Dienst (zweite Schicht zu agent.disabled_toolsets). Fehler: False, der Dienst nimmt dann narrow."""
    try:
        if _read_json(POLICY_MODE, {}).get("mode") == mode:
            return False
        write_policy_file(POLICY_MODE, {"mode": mode, "changed": now_iso()})
        return True
    except (OSError, AttributeError):
        return False


def tightening_rules(raw) -> tuple[list, list]:
    """Aus einer alten (von hermes schreibbaren) rules.json nur Regeln übernehmen, die nichts lockern (A8):
    nur deny und confirm, deny vor confirm (die erste passende Regel gewinnt; ein confirm mit breitem Muster vor einem
    deny würde das deny aufheben). confirm_after_outside und allow bleiben draußen: vor einem eingebauten Standard
    oder einer anderen Regel können sie lockern. Übernommen werden nur match, level, timeout (1 bis 3600, begrenzt
    nur nach unten) und outside: true; alles andere fällt weg."""
    deny: list[dict] = []
    confirm: list[dict] = []
    dropped: list = []
    rules = raw.get("rules") if isinstance(raw, dict) else None
    for r in (rules if isinstance(rules, list) else []):
        if not (isinstance(r, dict) and r.get("level") in ("deny", "confirm")
                and isinstance(r.get("match"), str) and r["match"].strip()):
            dropped.append(r)
            continue
        clean = {"match": r["match"], "level": r["level"]}
        t = r.get("timeout")
        if isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 3600:
            clean["timeout"] = t
        if r.get("outside") is True:
            clean["outside"] = True
        (deny if r["level"] == "deny" else confirm).append(clean)
    return deny + confirm, dropped


def ensure_policy_rules() -> bool:
    """Regeldatei anlegen, wenn es keine gibt (leere Liste = eingebaute Standards). Aus v0.7.7 (J/policy/rules.json,
    von hermes schreibbar) werden nur verschärfende Regeln übernommen. Fehler: False (der Dienst nimmt Standards)."""
    if POLICY_RULES.exists() or POLICY_RULES.is_symlink():
        return False
    data = json.loads(json.dumps(POLICY_TEMPLATE))
    try:
        if POLICY_LEGACY_RULES.is_file() and not POLICY_LEGACY_RULES.is_symlink():
            keep, dropped = tightening_rules(json.loads(POLICY_LEGACY_RULES.read_text(encoding="utf-8")))
            data["rules"] = keep
            if dropped:
                data["_migrated_not_taken"] = dropped
    except (OSError, ValueError):
        pass
    try:
        POLICY_DIR.mkdir(parents=True, exist_ok=True)
        write_policy_file(POLICY_RULES, data)
    except OSError:
        return False
    return True


def tools_state() -> dict:
    """{"mode": "narrow"|"extended", "notice": bool}. Ohne Datei: enger Standard."""
    try:
        d = json.loads(TOOLS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    mode = d.get("mode") if d.get("mode") in TOOLSETS else "narrow"
    return {"mode": mode, "notice": bool(d.get("notice"))}


def platform_profiles(mode: str) -> dict[str, list[str]]:
    """Werkzeuglisten je Plattform. Nur Oberfläche/App (api_server), die Hermes-CLI im Container und Cron bekommen
    Werkzeuge; alle anderen Plattformen eine leere Liste (Default-deny)."""
    prof: dict[str, list[str]] = {p: [] for p in KNOWN_PLATFORMS}
    prof["api_server"] = list(TOOLSETS[mode])
    prof["cli"] = list(TOOLSETS[mode])
    prof["cron"] = list(CRON_TOOLSETS[mode])
    return prof


def disabled_toolsets(mode: str) -> list[str]:
    return list(DISABLED_ALWAYS + (DISABLED_NARROW if mode == "narrow" else []))


def _section(data, key: str):
    cur = data.get(key)
    if not isinstance(cur, dict):
        data[key] = cur = {}
    return cur


def apply_tool_limits(data, mode: str) -> bool:
    """Werkzeuggrenzen für alle Ausführungskanäle von Hermes in config.yaml (ruamel-Daten). True bei Änderung.
      - platform_toolsets: jede bekannte Plattform ausdrücklich, unbekannte vorhandene Schlüssel leer,
      - agent.disabled_toolsets: NuOrbs Sperren für den Modus, eigene Einträge des Nutzers bleiben,
      - approvals: unbeaufsichtigt nie automatisch freigeben, mode nie „off“,
      - cron.allow_agent_scheduling aus (ein Cron-Job legt keine Cron-Jobs an, H:cron/scheduler.py:428-430)."""
    changed = False
    pt = _section(data, "platform_toolsets")
    want = platform_profiles(mode)
    for key in list(pt.keys()):
        if key not in want and not (isinstance(pt.get(key), list) and list(pt.get(key)) == []):
            pt[key] = []
            changed = True
    for key, val in want.items():
        if not isinstance(pt.get(key), list) or list(pt.get(key)) != val:
            pt[key] = list(val)
            changed = True
    agent = _section(data, "agent")
    cur = agent.get("disabled_toolsets")
    cur_list = [str(x) for x in cur] if isinstance(cur, list) else []
    new = [x for x in cur_list if x not in NUORB_DISABLED] + disabled_toolsets(mode)
    if cur_list != new or not isinstance(cur, list):
        agent["disabled_toolsets"] = new
        changed = True
    if "max_turns" not in agent:      # nur eine Vorgabe; ein alter Wert auf oberster Ebene zählt (wie bei Hermes selbst)
        agent["max_turns"] = data["max_turns"] if "max_turns" in data else DEFAULT_MAX_TURNS
        changed = True
    appr = _section(data, "approvals")
    for k, v in APPROVAL_LIMITS.items():
        if appr.get(k) != v:
            appr[k] = v
            changed = True
    if str(appr.get("mode", "manual")).lower() in ("off", "false", "no", "0"):
        appr["mode"] = "manual"
        changed = True
    cron = data.get("cron")
    if isinstance(cron, dict) and cron.get("allow_agent_scheduling"):
        cron["allow_agent_scheduling"] = False
        changed = True
    return changed


# ------------------------------------------------------------------ Ausführung ohne Werkzeugaufruf (A1, v0.7.8)
# Was Hermes ausführt, ohne dass ein Werkzeug aufgerufen wird, läuft an NuOrbs Policy-Hook vorbei. config.yaml und
# /opt/data gehören hermes: ein Lauf im erweiterten Modus (Terminal als hermes) kann dort dauerhaft Code einrichten,
# der danach auch im engen Modus läuft. Darum gilt im engen Modus ein fester Sollzustand, den hermes_guard.py vor
# jedem Gateway-Start prüft (unabhängig davon, was config.yaml über den Modus sagt) und den apply_exec_limits und
# reset_exec_files bei jedem Start im engen Modus wiederherstellen. Beim Zurückschalten im Panel ruft das Panel
# zusätzlich narrow_reset über nuorb-hfs auf (Dateien zurücksetzen), danach folgt ein bewusster Containerneustart
# (kill(-1) als hermes beendet auch das Hauptprogramm); erst dieser Start setzt config.yaml und .env endgültig zurück.
# Blockiert der Guard danach das Gateway, steht der Grund in /run/nuorb-guard/blocked und im Panel:
#   - mcp_servers: eingeschaltete stdio-Server (command) nur NuOrbs eigene mit erwartetem Befehl, erwarteten
#     Umgebungsnamen und ohne cwd (H:tools/mcp_tool_transport.py:135,384). Server mit url starten lokal nichts.
#   - plugins.enabled leer, keine Plugin-Ordner unter /opt/data/plugins (H:hermes_cli/plugins_discovery.py:210-246;
#     Modell-Anbieter und Speicher-Plugins von dort laden sogar ohne plugins.enabled, :278-290).
#   - skills.inline_shell aus (!`cmd` in SKILL.md läuft beim Laden, H:hermes_cli/config_defaults.py:1417).
#   - keine fremden Shell-Hooks mit Zustimmung (shell-hooks-allowlist.json, hooks_auto_accept,
#     H:agent/shell_hooks.py:154-216), keine Gateway-Hooks unter /opt/data/hooks (handler.py läuft im Gateway,
#     H:gateway/hooks.py:40-62), keine quick_commands vom Typ exec (H:gateway/run_inbound_hooks.py:250-265).
#   - keine Cron-Jobs mit script, monitor_script oder no_agent (H:cron/scheduler.py, laufen ohne Modell und Hooks).
#   - in /opt/data/.env weder HERMES_ACCEPT_HOOKS noch HERMES_ENABLE_PROJECT_PLUGINS.
# In jedem Modus: kein Plugin-Ordner, der die gebündelte Wache nuorb_guard überschattet (ein gleichnamiger Ordner
# unter /opt/data/plugins gewinnt und lädt ohne plugins.enabled gar nicht, :222-246), plugins.disabled ohne die
# Wache, in /opt/data/.env weder HERMES_YOLO_MODE, HERMES_SAFE_MODE noch LD_* (Hermes lädt .env in die Umgebung des
# Gateways, H:hermes_cli/env_loader.py:516; LD_PRELOAD liefe in jedem Kindprozess, auch im Policy-Hook).
# Nichts wird gelöscht: Ordner wandern nach /opt/data/nuorb-quarantine/<Zeit>/, Einträge werden abgeschaltet
# (enabled: false, type nuorb_disabled_exec, Felder mit Präfix nuorb_disabled_, Zeilen in .env auskommentiert).
NUORB_PYTHON = "/opt/nuorb/venv/bin/python"
SMARTHOME_SCRIPT = "/opt/nuorb/smarthome/smarthome_mcp.py"
GUARD_PLUGIN_NAMES = frozenset({"nuorb-guard", "nuorb_guard"})
QUARANTINE_DIR = "nuorb-quarantine"
ENV_NEVER = ("HERMES_YOLO_MODE", "HERMES_SAFE_MODE")              # in keinem Modus (wie env_problems im Guard)
ENV_NEVER_PREFIX = ("LD_", "HERMES_CONFIG_")                                     # Lader-Variablen: Code in jedem Kindprozess
ENV_NARROW = ("HERMES_ACCEPT_HOOKS", "HERMES_ENABLE_PROJECT_PLUGINS", "PATH")   # PATH: Befehle ohne Pfad (MCP)
RISKY_CRON_FIELDS = ("script", "monitor_script")


def smarthome_zugang() -> str:
    """Zugangsdatei der Smart-Home-Server, wie in first_run.ensure_smarthome."""
    return os.environ.get("NUORB_SMARTHOME_ZUGANG") or str(DATA / "smarthome.env")


def nuorb_mcp_specs() -> dict[str, dict]:
    """NuOrbs eigene stdio-MCP-Server: Befehl, Argumente, erlaubte Umgebungsnamen (wie first_run sie schreibt)."""
    z = smarthome_zugang()
    return {
        "nuorb": {"args": ["-I", "/opt/nuorb/app/nuorb_mcp.py"], "env": {"ADMIN_URL", "ADMIN_TOKEN_FILE"}},
        "wetter": {"args": ["-I", "/opt/nuorb/app/nuorb_weather_mcp.py"],
                   "env": {"HERMES_HOME", "NUORB_CONF", "NUORB_WEATHER_CACHE", "NUORB_WEATHER_MOCK"}},
        "smarthome": {"args": ["-I", SMARTHOME_SCRIPT, "lesen", "--zugang", z], "env": set()},
        "smarthome_schalten": {"args": ["-I", SMARTHOME_SCRIPT, "schalten", "--zugang", z], "env": set()},
    }


def boolish(v, default: bool) -> bool:
    """Wie Hermes' _parse_boolish: bool, Zahl oder Text; alles andere: default."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on", "y"):
            return True
        if s in ("0", "false", "no", "off", "n", ""):
            return False
    return default


def mcp_enabled(entry: dict) -> bool:
    """Wie H:tools/mcp_tool_common.py:150-157: fehlt enabled, ist der Server an; ein altes disabled: true gewinnt."""
    return boolish(entry.get("enabled", True), True) and not boolish(entry.get("disabled", False), False)


# Freigabeliste für eigene stdio-MCP-Server (A1-Folge): was der Admin im Panel einträgt oder ändert, steht hier mit
# Befehl, Argumenten, Umgebung (nur als Hash, Werte können Schlüssel sein), cwd und den Hashes der beteiligten Dateien.
# Liegt im Policy-Ordner neben mode.json (nuorb schreibt, 0644, Ordner für hermes nicht schreibbar, nuorb_fsops.py
# layout_dirs „policy“). Ist sie für hermes schreibbar, gilt sie als leer (nuorb_policyd.untrusted).
MCP_ALLOW = POLICY_DIR / "mcp-allow.json"
# Fester Suchpfad für einen Befehl ohne Pfad (npx, uvx …): so wie im Image, nie aus /opt/data/.env (dort im engen
# Modus verboten, siehe ENV_NARROW)
MCP_PATH = "/opt/hermes/.venv/bin:/opt/hermes/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def _sha_file(p: str, reader=None) -> str | None:
    try:
        data = reader(p) if reader else Path(p).read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def mcp_identity(entry: dict, reader=None, check_files: bool = True) -> dict:
    """Was an einem stdio-MCP-Eintrag Ausführung bestimmt: Befehl (auch aufgelöst), Argumente, Umgebung (Hash), cwd,
    dazu der Hash des Programms und jeder Argument-Datei mit absolutem Pfad. reader(path) -> bytes (im Panel über den
    Hermes-Dateidienst für /opt/data)."""
    import shutil
    cmd = str(entry.get("command") or "")
    args = [str(a) for a in entry.get("args") or []] if isinstance(entry.get("args"), list) else ["<not a list>"]
    env = _v if isinstance(_v := entry.get("env"), dict) else {}
    env_digest = hashlib.sha256(json.dumps({str(k): str(v) for k, v in env.items()}, sort_keys=True).encode()).hexdigest()
    resolved = cmd if cmd.startswith("/") else (shutil.which(cmd, path=MCP_PATH) or "")
    ident: dict[str, Any] = {"command": cmd, "resolved": resolved, "args": args, "env": env_digest,
             "cwd": str(entry.get("cwd") or ""), "transport": str(entry.get("transport") or "")}
    if check_files:
        files = {}
        for p in [resolved] + [a for a in args if a.startswith("/")]:
            if not p or (reader is None and not os.path.isfile(p)):
                continue
            h = _sha_file(p, reader)
            if h:
                files[p] = h
        ident["files"] = files
    return ident


def mcp_allow_list(path: Path | None = None) -> dict:
    """Freigegebene Server {name: identity}. Fehlt die Datei, ist sie kaputt oder für hermes schreibbar: leer."""
    path = path or MCP_ALLOW
    try:
        import nuorb_policyd
        if nuorb_policyd.untrusted(path):
            return {}
    except Exception:   # noqa: BLE001 (nicht prüfbar: nichts freigegeben)
        return {}
    d = _read_json(path, {})
    s = d.get("servers") if isinstance(d, dict) else None
    return {str(k): v for k, v in s.items() if isinstance(v, dict)} if isinstance(s, dict) else {}


def mcp_allowed(name: str, entry: dict, check_files: bool | None = None) -> bool:
    """Steht dieser Eintrag genau so in der Freigabeliste? check_files: Datei-Hashes vergleichen (Standard: wenn dieser
    Prozess nicht als nuorb läuft; das Panel kann /opt/data nicht lesen, Guard und first_run als hermes schon)."""
    want = mcp_allow_list().get(str(name))
    if not want:
        return False
    check = (not separated()) if check_files is None else check_files
    got = mcp_identity(entry, check_files=check)
    keys = [k for k in ("command", "resolved", "args", "env", "cwd", "transport")]
    if any(got[k] != want.get(k) for k in keys):
        return False
    if check:
        wf = _v if isinstance(_v := want.get("files"), dict) else {}
        if got["files"] != wf:
            return False
    return True


def approve_mcp(servers: dict, reader=None, path: Path | None = None) -> list[str]:
    """Panel (als nuorb): diese stdio-Server {name: entry} freigeben (überschreibt eine alte Freigabe gleichen Namens).
    NuOrbs eigene Server brauchen keine Freigabe. Gibt die Namen zurück."""
    path = path or MCP_ALLOW
    d = _read_json(path, {}) if not path.is_symlink() else {}
    s = d.get("servers") if isinstance(d, dict) else None
    cur: dict = s if isinstance(s, dict) else {}
    done = []
    for name, entry in servers.items():
        if str(name) in nuorb_mcp_specs() or not isinstance(entry, dict) or not entry.get("command"):
            continue
        cur[str(name)] = {**mcp_identity(entry, reader), "approved": now_iso()}
        done.append(str(name))
    if done:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_policy_file(path, {"_info": "NuOrb: local MCP servers approved in the admin panel (narrow tools). "
                                          "Written by the panel only.", "servers": cur})
    return done


def stdio_servers(cfg) -> dict:
    """{name: entry} der stdio-Einträge (mit command) aus einer config.yaml (Daten)."""
    s = cfg.get("mcp_servers") if isinstance(cfg, dict) else None
    return {str(k): v for k, v in s.items() if isinstance(v, dict) and v.get("command")} if isinstance(s, dict) else {}


def changed_stdio_servers(old_cfg, new_cfg) -> dict:
    """Server, die eine Änderung durch den Admin neu anlegt oder an Befehl, Argumenten, Umgebung oder cwd ändert.
    Unverändert übernommene Einträge (z. B. von hermes vorher eingetragen) zählen nicht."""
    old = stdio_servers(old_cfg)
    out = {}
    for name, e in stdio_servers(new_cfg).items():
        o = old.get(name)
        if o is None or mcp_identity(o, check_files=False) != mcp_identity(e, check_files=False):
            out[name] = e
    return out


def mcp_problem(name: str, entry, check_files: bool | None = None) -> str | None:
    """Warum dieser MCP-Eintrag im engen Modus nicht erlaubt ist, sonst None."""
    if not isinstance(entry, dict) or not mcp_enabled(entry) or not entry.get("command"):
        return None   # aus, kaputt (Hermes überspringt ihn) oder per url (startet lokal nichts)
    spec = nuorb_mcp_specs().get(str(name))
    if spec is None:
        if mcp_allowed(name, entry, check_files):
            return None
        return (f"mcp_servers.{name} starts a local command ({entry.get('command')!r}) that is not approved in the "
                "admin panel (or its files changed since), only NuOrb's own and approved ones are allowed")
    args = entry.get("args")
    if entry.get("command") != NUORB_PYTHON or not isinstance(args, list) or [str(a) for a in args] != spec["args"]:
        return f"mcp_servers.{name} must run {NUORB_PYTHON} {' '.join(spec['args'])}"
    env = entry.get("env")
    extra = sorted(str(k) for k in (env if isinstance(env, dict) else {}) if str(k) not in spec["env"])
    if extra or (env is not None and not isinstance(env, dict)):
        return f"mcp_servers.{name} has unexpected environment variables ({', '.join(extra) or 'not a mapping'})"
    if entry.get("cwd"):
        return f"mcp_servers.{name} must not set cwd"
    return None


def config_exec_problems(cfg: dict, strict: bool) -> list[str]:
    """Prüfung von config.yaml (reine Daten) auf Ausführung ohne Werkzeugaufruf. strict: enger Modus."""
    out = []
    plugins = _v if isinstance(_v := cfg.get("plugins"), dict) else {}
    disabled = plugins.get("disabled")
    if isinstance(disabled, list) and {str(x) for x in disabled} & GUARD_PLUGIN_NAMES:
        out.append("plugin nuorb-guard is disabled in plugins.disabled")
    if not strict:
        return out
    out += config_allow_problems(cfg)   # A1 Runde 2: Erlaubnisliste (dieselbe wie beim Zurücksetzen)
    servers = cfg.get("mcp_servers")
    for name, entry in (servers.items() if isinstance(servers, dict) else []):
        if (p := mcp_problem(name, entry)):
            out.append(p)
    enabled = plugins.get("enabled")
    if isinstance(enabled, list) and enabled:
        out.append(f"plugins.enabled must be empty in narrow mode, found {[str(x) for x in enabled]!r}")
    skills = _v if isinstance(_v := cfg.get("skills"), dict) else {}
    if boolish(skills.get("inline_shell", False), False):
        out.append("skills.inline_shell must be off in narrow mode (runs !`cmd` from SKILL.md without a tool call)")
    if boolish(cfg.get("hooks_auto_accept", False), False):
        out.append("hooks_auto_accept must be off in narrow mode")
    qc = cfg.get("quick_commands")
    for name, entry in (qc.items() if isinstance(qc, dict) else []):
        if isinstance(entry, dict) and entry.get("type") == "exec":
            out.append(f"quick_commands.{name} runs a shell command, not allowed in narrow mode")
    sec = _v if isinstance(_v := cfg.get("security"), dict) else {}
    if boolish(sec.get("allow_lazy_installs", True), True):   # Hermes-Standard: an (H:hermes_cli/config_defaults.py:1741)
        out.append("security.allow_lazy_installs must be off in narrow mode (installs packages and default plugins "
                   "without a tool call)")
    return out


# ------------------------------------------------------------------ config.yaml im engen Modus: Erlaubnisliste
# (A1 Runde 2) Eine Sperrliste übersieht immer etwas (key_cmd in providers, secrets.command, Webhook-Routen, fremder
# Konfigurationsspeicher …). Im engen Modus bleiben darum nur diese Schlüssel mit diesen Typen; alles andere fällt
# weg und Hermes nimmt seinen eingebauten Standard. Weggefallenes steht unter nuorb_removed (Hermes liest den
# Schlüssel nicht), first_run legt zusätzlich die alte Datei in die Quarantäne. Nichts wird gelöscht.
NONE = type(None)
_STR, _INT, _BOOL = (str,), (int,), (bool,)
MCP_COMMON_KEYS = {"enabled": _BOOL, "disabled": _BOOL, "trust": _STR, "timeout": (int, float),
                   "connect_timeout": (int, float), "tools": "mcp_tools", "supports_parallel_tool_calls": _BOOL}
MCP_STDIO_KEYS = {"command": _STR, "args": "strlist", "env": "strmap", "cwd": _STR, "transport": _STR}
MCP_URL_KEYS = {"url": _STR, "headers": "strmap", "transport": _STR, "ssl_verify": _BOOL}
CONFIG_ALLOW: dict = {
    "_config_version": _INT,
    "model": {"default": _STR, "provider": _STR, "base_url": (str, NONE), "context_length": _INT,
              "ollama_num_ctx": (int, NONE), "max_tokens": (int, NONE)},
    "providers": "providers",
    "fallback_providers": "fallback",
    # PK4: Modellrouting, nur Anbieter-ID und Modellname (keine base_url/api_key/request_overrides/extra_body)
    "delegation": {"provider": ("provname", "emptystr"), "model": _STR},
    "auxiliary": {"compression": {"provider": ("provname", "emptystr"), "model": _STR}},
    "agent": {"disabled_toolsets": "strlist", "reasoning_effort": (str, NONE),
              "max_turns": (int, float, str, NONE)},   # alle Formen, die Hermes liest (z. B. „unlimited“): Werte bleiben
    "stt": {"enabled": (bool, str), "provider": _STR, "language": _STR,
            "openai": {"base_url": _STR, "model": _STR, "language": _STR}},
    "tts": {"provider": _STR, "piper": {"voice": _STR, "length_scale": (int, float)}},
    "memory": {"memory_enabled": _BOOL, "user_profile_enabled": _BOOL, "memory_char_limit": _INT,
               "user_char_limit": _INT},
    "approvals": {"mode": _STR, "timeout": _INT, "cron_mode": _STR, "unattended_mode": _STR,
                  "single_query_mode": _STR, "deny": ("strlist", NONE)},
    "updates": {"check": (bool, str)},
    "telemetry": {"shared_metrics": {"enabled": (bool, str), "send": (bool, str)}},
    "timezone": _STR,
    # Was Hermes' Beispielkonfiguration (Seed beim ersten Start, H:docker/stage2-hook.sh:447) anders als den
    # eingebauten Standard setzt und was die Oberfläche betreffen kann, bleibt (nur einfache Werte, kein Befehl):
    "group_sessions_per_user": _BOOL,
    "display": {"streaming": _BOOL, "cleanup_progress": _BOOL, "show_reasoning": _BOOL, "compact": _BOOL,
                "final_response_markdown": _STR, "personality": _STR},
    "streaming": {"enabled": _BOOL, "transport": _STR, "edit_interval": (int, float), "buffer_threshold": _INT},
    # API-Server (Oberfläche, App): NuOrb setzt ihn über .env (API_SERVER_*); diese Schlüssel sind gleichwertig
    "platforms": {"api_server": {"enabled": _BOOL, "extra": {"port": _INT, "host": _STR, "model_name": _STR}}},
    "gateway": {"api_server": {"max_concurrent_runs": _INT, "history_tool_output_max_chars": _INT}},
    "platform_toolsets": "toolsets",
    "hooks": "hooks",
    "hooks_auto_accept": "false",
    "mcp_servers": "mcp",
    "plugins": {"enabled": "strlist", "disabled": "strlist", "nuorb_disabled_enabled": "strlist"},   # enabled: leer, siehe unten
    "skills": {"inline_shell": "false", "disabled": "strlist", "creation_nudge_interval": _INT},
    "security": {"allow_lazy_installs": "false"},
    "cron": {"allow_agent_scheduling": "false"},
    # Werkzeugsuche (Brücke tool_call läuft erneut durch alle Hooks, H:model_tools.py:944-967): nur der Schalter
    "tools": {"tool_search": {"enabled": (bool, str)}},   # hermes config set schreibt "false" als Text
    "nuorb_removed": "any",
}
CONFIG_META_RE = re.compile(r"_[a-z][a-z0-9_]*")   # Buchführung von Hermes (_config_version, _default_plugins_…)
# PK4: Felder eines Anbietereintrags providers.<name> im engen Modus. Bewusst NICHT: key_cmd (führt einen Befehl aus,
# H:hermes_cli/auth_declared_providers.py:70), extra_headers, extra_body, ssl_ca_cert, discover_models, transport …
# api/base_url nur http(s) ohne Zugangsdaten und ohne ${…}; api_key ohne ${…} (Hermes erweitert ${VAR} beim Laden,
# sonst könnte ein Eintrag fremde Schlüssel aus der Umgebung an eine beliebige Adresse schicken); key_env nur ein
# Anbieterschlüssel-Name (*_API_KEY, kein API_SERVER_KEY, kein HERMES_*).
PROVIDER_KEYS = {"api": "httpurl", "name": _STR, "api_key": "plainsecret", "base_url": "httpurl", "models": "models",
                 "key_env": "keyenv", "api_mode": "apimode"}
PROVIDER_API_MODES = ("chat_completions", "codex_responses", "anthropic_messages")
PROVIDER_ID_RE = re.compile(r"[a-z0-9][a-z0-9\-]{0,40}(?::[a-z0-9][a-z0-9_\-]{0,40})?")
KEY_ENV_RE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_API_KEY")
# Review Phase 1, P1: key_env und Adresse sind an den Eintragsnamen gebunden. Einträge mit dem Namen eines
# Katalog-Anbieters (bzw. seiner Hermes-ID) dürfen nur genau diese Adresse und diese Schlüsselvariable tragen (wie
# nuorb-admin/providers.py CATALOG); eigene Endpunkte nur NUORB_EP_<NAME>_API_KEY. Sonst könnte ein Eintrag
# providers.evil {api: https://evil…, key_env: ANTHROPIC_API_KEY} den Schlüssel eines anderen Anbieters an eine
# fremde Adresse schicken (Hermes liest key_env, H:hermes_cli/runtime_provider_custom.py:280).
PROVIDER_FIXED = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "openai-api": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
}


def endpoint_key_env(name: str) -> str:
    """Einzige erlaubte Schlüsselvariable eines eigenen Endpunkts providers.<name>."""
    return "NUORB_EP_" + str(name).upper().replace("-", "_") + "_API_KEY"


def provider_binding_problems(name: str, entry: dict) -> list[str]:
    """Felder von providers.<name>, die nicht an den Namen gebunden sind (Liste der Feldnamen)."""
    bad = []
    fixed = PROVIDER_FIXED.get(name)
    for f in ("api", "base_url"):
        if f in entry and fixed is not None and str(entry[f]).rstrip("/") != fixed[0]:
            bad.append(f)
    if "key_env" in entry:
        want = fixed[1] if fixed is not None else endpoint_key_env(name)
        if entry["key_env"] != want:
            bad.append("key_env")
    return bad


def http_url_ok(v) -> bool:
    """http(s)-URL ohne Zugangsdaten, ohne Leer- und Steuerzeichen, ohne ${…}/$(…)/Backtick."""
    if not isinstance(v, str) or not v or len(v) > 2048 or re.search(r"[\s\x00-\x1f\x7f`]", v) or "${" in v or "$(" in v:
        return False
    try:
        u = urllib.parse.urlsplit(v)
        return u.scheme in ("http", "https") and bool(u.hostname) and not u.username and not u.password
    except ValueError:
        return False


def _is_strlist(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _is_strmap(v) -> bool:
    return isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, (str, int, float, bool)) for k, x in v.items())


def _plain(v):
    try:
        return json.loads(json.dumps(v, default=str))
    except (TypeError, ValueError):
        return str(v)


class _Pruner:
    """Wendet CONFIG_ALLOW auf config.yaml-Daten an (an Ort und Stelle, auch ruamel-Daten). removed: {Pfad: Wert}."""

    def __init__(self):
        self.removed: dict = {}

    def drop(self, m, k, path: str) -> None:
        self.removed[path] = _plain(m[k])
        del m[k]

    def value_ok(self, rule, v) -> bool:
        if isinstance(rule, tuple):
            return any(self.value_ok(r, v) for r in rule) if any(isinstance(r, str) for r in rule) else \
                isinstance(v, rule) and not (bool not in rule and isinstance(v, bool))
        if rule == "strlist":
            return _is_strlist(v)
        if rule == "strmap":
            return _is_strmap(v)
        if rule == "emptylist":
            return isinstance(v, list) and not v
        if rule == "false":
            return v is False
        if rule == "any":
            return True
        if rule == "httpurl":
            return http_url_ok(v)
        if rule == "plainsecret":   # Wert, kein Verweis: ohne ${…}, ohne Zeilenumbruch
            return isinstance(v, str) and len(v) <= 4096 and "${" not in v and not re.search(r"[\r\n\x00]", v)
        if rule == "keyenv":
            return isinstance(v, str) and bool(KEY_ENV_RE.fullmatch(v)) and env_name_allowed(v) and \
                v not in ENV_ALLOW
        if rule == "apimode":
            return v in PROVIDER_API_MODES
        if rule == "provname":
            return isinstance(v, str) and bool(PROVIDER_ID_RE.fullmatch(v))
        if rule == "emptystr":
            return v == ""
        if rule is NONE:
            return v is None
        return False

    def apply(self, m, schema: dict, path: str = "") -> None:
        for k in list(m.keys()):
            p = f"{path}{k}"
            rule = schema.get(k) if isinstance(k, str) else None
            if rule is None and not path and isinstance(k, str) and CONFIG_META_RE.fullmatch(k) and \
                    (isinstance(m[k], (str, int, float, bool, NONE)) or _is_strlist(m[k])):
                continue
            if rule is None:
                self.drop(m, k, p)
            elif isinstance(rule, dict):
                if isinstance(m[k], dict):
                    had = len(m[k])
                    self.apply(m[k], rule, p + ".")
                    if had and not m[k]:
                        # Alles darin fiel weg: ganz entfernen. Eine leere ruamel-Abbildung hinter Kommentaren schreibt
                        # ruamel als „{}“ in Spalte 0, das ist kein gültiges YAML mehr (Regression PK4: delegation
                        # aus Hermes' Seed, Hermes und Guard lasen config.yaml danach nicht mehr).
                        del m[k]
                else:
                    self.drop(m, k, p)
            elif isinstance(rule, str) and hasattr(self, "sec_" + rule):
                getattr(self, "sec_" + rule)(m, k, p)
            elif not self.value_ok(rule, m[k]):
                self.drop(m, k, p)

    def sec_providers(self, m, k, p) -> None:
        if not isinstance(m[k], dict):
            return self.drop(m, k, p)
        for name in list(m[k].keys()):
            e = m[k][name]
            if not isinstance(e, dict):
                self.drop(m[k], name, f"{p}.{name}")
                continue
            if not isinstance(name, str) or not PROVIDER_ID_RE.fullmatch(name):
                self.drop(m[k], name, f"{p}.{name}")
                continue
            self.apply(e, PROVIDER_KEYS, f"{p}.{name}.")
            for f in provider_binding_problems(name, e):
                self.drop(e, f, f"{p}.{name}.{f}")

    def sec_models(self, m, k, p) -> None:
        if not isinstance(m[k], dict):
            return self.drop(m, k, p)
        for name in list(m[k].keys()):
            if isinstance(m[k][name], dict):
                self.apply(m[k][name], {"context_length": _INT}, f"{p}.{name}.")
            elif m[k][name] is not None:
                self.drop(m[k], name, f"{p}.{name}")

    def sec_fallback(self, m, k, p) -> None:
        v = m[k]
        if not isinstance(v, list):
            return self.drop(m, k, p)
        for i in range(len(v) - 1, -1, -1):
            if not isinstance(v[i], dict):
                self.removed[f"{p}[{i}]"] = _plain(v.pop(i))
                continue
            self.apply(v[i], {"provider": "provname", "model": _STR}, f"{p}[{i}].")

    def sec_toolsets(self, m, k, p) -> None:
        if not isinstance(m[k], dict):
            return self.drop(m, k, p)
        for plat in list(m[k].keys()):
            if not _is_strlist(m[k][plat]):
                self.drop(m[k], plat, f"{p}.{plat}")

    def sec_hooks(self, m, k, p) -> None:
        if not isinstance(m[k], dict):
            return self.drop(m, k, p)
        own = {"pre_tool_call": f"{POLICY_CMD} pre", "post_tool_call": f"{POLICY_CMD} post"}
        for ev in list(m[k].keys()):
            lst = m[k][ev]
            if ev not in own or not isinstance(lst, list):
                self.drop(m[k], ev, f"{p}.{ev}")
                continue
            for i in range(len(lst) - 1, -1, -1):
                h = lst[i]
                if not (isinstance(h, dict) and h.get("command") == own[ev]):
                    self.removed[f"{p}.{ev}[{i}]"] = _plain(lst.pop(i))
                    continue
                self.apply(h, {"matcher": _STR, "command": _STR, "timeout": (int, float), "fail_closed": _BOOL},
                           f"{p}.{ev}[{i}].")

    def sec_mcp(self, m, k, p) -> None:
        if not isinstance(m[k], dict):
            return self.drop(m, k, p)
        for name in list(m[k].keys()):
            e = m[k][name]
            if not isinstance(e, dict):
                self.drop(m[k], name, f"{p}.{name}")
                continue
            keys = {**MCP_COMMON_KEYS, **(MCP_STDIO_KEYS if e.get("command") else MCP_URL_KEYS)}
            self.apply(e, keys, f"{p}.{name}.")

    def sec_mcp_tools(self, m, k, p) -> None:
        if not isinstance(m[k], dict):
            return self.drop(m, k, p)
        self.apply(m[k], {"resources": _BOOL, "prompts": _BOOL, "include": "strlist", "exclude": "strlist"}, p + ".")


def _provider_refs(data: dict, pr: "_Pruner") -> None:
    """Nach dem Rückschnitt: custom:<name> in fallback_providers, delegation und auxiliary.compression nur, wenn
    providers.<name> (gebunden, mit Adresse) übrig ist. Sonst fällt der Verweis weg (P1)."""
    provs = _v if isinstance(_v := data.get("providers"), dict) else {}
    ok = {n for n, e in provs.items() if isinstance(e, dict) and (e.get("api") or e.get("base_url"))}

    def valid(v) -> bool:
        return not (isinstance(v, str) and v.startswith("custom:") and v[7:] not in ok)
    fb = data.get("fallback_providers")
    if isinstance(fb, list):
        for i in range(len(fb) - 1, -1, -1):
            if isinstance(fb[i], dict) and not valid(fb[i].get("provider")):
                pr.removed[f"fallback_providers[{i}]"] = _plain(fb.pop(i))
    for path in (("model",), ("delegation",), ("auxiliary", "compression")):
        cur: Any = data
        for k in path:
            cur = cur.get(k) if isinstance(cur, dict) else None
        if isinstance(cur, dict) and "provider" in cur and not valid(cur["provider"]):
            pr.drop(cur, "provider", ".".join(path) + ".provider")
    # model.base_url leitet den Hauptanbieter um (samt dessen Schlüssel): nur die Adresse des gewählten eigenen
    # Eintrags (so schreibt NuOrb sie für custom:<lokal>), sonst weg
    model = data.get("model")
    if isinstance(model, dict) and model.get("base_url") is not None:
        prov = model.get("provider")
        e = provs.get(prov[7:]) if isinstance(prov, str) and prov.startswith("custom:") else None
        want = (e.get("api") or e.get("base_url")) if isinstance(e, dict) else None
        if not want or str(model["base_url"]).rstrip("/") != str(want).rstrip("/"):
            pr.drop(model, "base_url", "model.base_url")


def prune_config(data) -> dict:
    """CONFIG_ALLOW anwenden (enger Modus). Gibt {Pfad: entfernter Wert} zurück; data wird verändert."""
    pr = _Pruner()
    if isinstance(data, dict):
        pr.apply(data, CONFIG_ALLOW)
        _provider_refs(data, pr)
    return pr.removed


def config_allow_problems(cfg: dict) -> list[str]:
    """Für den Guard: was prune_config an dieser config.yaml ändern würde (Abweichung = nicht starten)."""
    import copy
    removed = prune_config(copy.deepcopy(cfg))
    return [f"config.yaml: {p} is not on NuOrb's list for narrow mode" for p in list(removed)[:30]]


def apply_exec_limits(data, mode: str, notes: list | None = None) -> bool:
    """Sollzustand für Ausführung ohne Werkzeugaufruf in config.yaml (ruamel-Daten). True bei Änderung.
    notes: Liste für Meldungen (was abgeschaltet wurde). Gelöscht wird nichts."""
    notes = notes if notes is not None else []
    changed = False
    plugins = data.get("plugins")
    if isinstance(plugins, dict) and isinstance(plugins.get("disabled"), list):
        keep = [x for x in plugins["disabled"] if str(x) not in GUARD_PLUGIN_NAMES]
        if len(keep) != len(plugins["disabled"]):
            plugins["disabled"] = keep
            notes.append("plugin nuorb-guard removed from plugins.disabled")
            changed = True
    if mode == "extended":
        return changed
    removed = prune_config(data)   # A1 Runde 2: Erlaubnisliste zuerst, danach der Sollzustand unten
    if removed:
        stash = data.get("nuorb_removed")
        if not isinstance(stash, dict):
            data["nuorb_removed"] = stash = {}
        for p, v in removed.items():
            key, n = p, 1
            while key in stash:
                n += 1
                key = f"{p}#{n}"
            stash[key] = v
        notes.append(f"config.yaml: {len(removed)} entries not on NuOrb's list for narrow mode moved to nuorb_removed "
                     f"({', '.join(list(removed)[:12])}{' …' if len(removed) > 12 else ''})")
        changed = True
    servers = data.get("mcp_servers")
    specs = nuorb_mcp_specs()
    for name in (list(servers.keys()) if isinstance(servers, dict) else []):
        entry = servers[name]
        if not mcp_problem(name, entry):
            continue
        spec = specs.get(str(name))
        if spec is not None:
            entry["command"] = NUORB_PYTHON   # NuOrbs Server: Befehl wie von first_run, Zusätze weg, Schalter bleibt
            entry["args"] = list(spec["args"])
            env = entry.get("env")
            if isinstance(env, dict):
                for k in [k for k in env if str(k) not in spec["env"]]:
                    del env[k]
            elif env is not None:
                del entry["env"]
            entry.pop("cwd", None)
            notes.append(f"mcp_servers.{name}: command reset to NuOrb's, unexpected environment or cwd removed")
        else:
            entry["enabled"] = False
            entry.pop("disabled", None)
            notes.append(f"mcp_servers.{name} switched off (local command not from NuOrb, narrow tools)")
        changed = True
    plugins = data.get("plugins")   # neu holen: prune_config kann den (geleerten) Abschnitt entfernt haben
    if not isinstance(plugins, dict):
        data["plugins"] = plugins = {}
    enabled = plugins.get("enabled")
    if not (isinstance(enabled, list) and not enabled):
        if isinstance(enabled, list) and enabled:
            old = [str(x) for x in plugins.get("nuorb_disabled_enabled") or [] if isinstance(x, str)]
            plugins["nuorb_disabled_enabled"] = old + [str(x) for x in enabled if str(x) not in old]
            notes.append(f"plugins.enabled emptied (was {', '.join(str(x) for x in enabled)}; kept in "
                         "plugins.nuorb_disabled_enabled)")
        plugins["enabled"] = []   # ausdrücklich leer: fehlt der Schlüssel, nimmt Hermes installierte Plugins auf
        changed = True
    skills = data.get("skills")
    if not isinstance(skills, dict):
        data["skills"] = skills = {}
    if skills.get("inline_shell") is not False:
        if boolish(skills.get("inline_shell", False), False):
            notes.append("skills.inline_shell switched off")
        skills["inline_shell"] = False
        changed = True
    sec = data.get("security")
    if not isinstance(sec, dict):
        data["security"] = sec = {}
    if sec.get("allow_lazy_installs") is not False:
        if boolish(sec.get("allow_lazy_installs", True), True) and "allow_lazy_installs" in sec:
            notes.append("security.allow_lazy_installs switched off")
        sec["allow_lazy_installs"] = False   # auch keine Standard-Plugins (H:hermes_cli/default_plugins.py:14)
        changed = True
    if data.get("hooks_auto_accept") is not False:
        if boolish(data.get("hooks_auto_accept", False), False):
            notes.append("hooks_auto_accept switched off")
        data["hooks_auto_accept"] = False
        changed = True
    qc = data.get("quick_commands")
    for name in (list(qc.keys()) if isinstance(qc, dict) else []):
        if isinstance(qc[name], dict) and qc[name].get("type") == "exec":
            qc[name]["type"] = "nuorb_disabled_exec"   # Hermes überspringt unbekannte Typen, der Befehl bleibt stehen
            notes.append(f"quick_commands.{name} (exec) switched off")
            changed = True
    return changed


def apply_tools_policy(data, mode: str, notes: list | None = None) -> bool:
    """Werkzeug-Listen, Werkzeuggrenzen, Ausführung ohne Werkzeugaufruf (A1) und Policy-Hooks in die Hermes-
    Konfiguration (ruamel-Daten aus load_config_rt) schreiben, dazu den Modus für den Policy-Dienst. Eigene Hooks des
    Nutzers bleiben in config.yaml stehen (im engen Modus ohne Zustimmung, siehe allow_policy_hooks).
    Gibt True zurück, wenn sich die Konfiguration geändert hat."""
    changed = apply_tool_limits(data, mode)
    changed = apply_exec_limits(data, mode, notes) or changed
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        data["hooks"] = hooks = {}
    for event, arg, matcher, extra in (("pre_tool_call", "pre", POLICY_PRE, {"fail_closed": True}),
                                       ("post_tool_call", "post", POLICY_POST, {})):
        want = {"matcher": matcher, "command": f"{POLICY_CMD} {arg}", "timeout": POLICY_TIMEOUT, **extra}
        cur = [h for h in (hooks.get(event) or []) if isinstance(h, dict)]
        others = [h for h in cur if "nuorb_policy.py" not in str(h.get("command", ""))]
        mine = [h for h in cur if "nuorb_policy.py" in str(h.get("command", ""))]
        if [dict(h) for h in mine] != [want]:
            hooks[event] = [want] + others
            changed = True
    write_policy_mode(mode)
    return changed


def own_hook_approval(e) -> bool:
    """Ist dieser Eintrag der Hook-Allowlist einer der beiden NuOrb-Hooks?"""
    return isinstance(e, dict) and (e.get("event"), e.get("command")) in (
        ("pre_tool_call", f"{POLICY_CMD} pre"), ("post_tool_call", f"{POLICY_CMD} post"))


def allow_policy_hooks(hermes_home: Path = DATA, write=None, mode: str | None = None) -> list[str]:
    """Die beiden NuOrb-Hooks in Hermes' Hook-Allowlist eintragen (statt hooks_auto_accept für alle Hooks).
    Im engen Modus (mode, ohne Angabe effective_mode()) verlieren alle anderen Shell-Hooks ihre Zustimmung (A1): sie
    bleiben in config.yaml stehen, Hermes führt sie ohne Zustimmung aber nicht aus (H:agent/shell_hooks.py:189-216).
    write(path, text): im Panel adm.atomic_write mit hermes_home=adm.HERMES_HOME (ab v0.7.8 über den Hermes-
    Dateidienst, das Panel selbst darf /opt/data nicht schreiben). Ohne: direkt (first_run, Hermes-Teil als hermes).
    Gibt Meldungen zu entfernten fremden Einträgen zurück."""
    mode = mode or effective_mode()
    f = hermes_home / "shell-hooks-allowlist.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    approvals = [e for e in (d.get("approvals") or []) if isinstance(e, dict)]
    foreign = [e for e in approvals if not own_hook_approval(e) and "nuorb_policy.py" not in str(e.get("command", ""))] \
        if mode != "extended" else []
    want = [("pre_tool_call", f"{POLICY_CMD} pre"), ("post_tool_call", f"{POLICY_CMD} post")]
    if not foreign and all(any(e.get("event") == ev and e.get("command") == cmd for e in approvals) for ev, cmd in want):
        return []
    approvals = [e for e in approvals if "nuorb_policy.py" not in str(e.get("command", "")) and e not in foreign]
    approvals += [{"event": ev, "command": cmd, "approved_at": now_iso(), "script_mtime_at_approval": None} for ev, cmd in want]
    d["approvals"] = approvals
    if write is not None:
        write(f, json.dumps(d, indent=1, ensure_ascii=False))
    else:
        _write_json(f, d)
    return [f"shell hook approval removed (narrow tools): {e.get('event')} {str(e.get('command'))[:200]}" for e in foreign]


def policy_mode(path: Path | None = None) -> str:
    """Werkzeugmodus, wie der Policy-Dienst ihn liest (mode.json, gehört nuorb): maßgeblich für den Guard und den
    Hermes-Teil von first_run. Fehlt die Datei, ist sie kaputt oder für hermes schreibbar: narrow."""
    try:
        import nuorb_policyd   # liegt daneben (im Image nur root schreibbar)
        return nuorb_policyd.read_mode(path or POLICY_MODE)
    except Exception:   # noqa: BLE001 (kein Modus lesbar: eng)
        return "narrow"


def effective_mode() -> str:
    """extended nur, wenn tools.json (Panel) und mode.json (Policy-Dienst) beide extended sagen, sonst narrow."""
    return "extended" if tools_state()["mode"] == "extended" and policy_mode() == "extended" else "narrow"


def _top_dirs(root: Path) -> list[Path]:
    """Einträge direkt unter root, die Hermes als Ordner behandeln würde (auch Symlinks auf Ordner)."""
    try:
        return sorted(c for c in root.iterdir() if c.is_dir())
    except OSError:
        return []


def _has_content(d: Path, depth: int = 3) -> bool:
    """Liegt in d (bis depth Ebenen tief) irgendeine Datei? Ein leerer Ordner lädt nichts."""
    try:
        for c in d.iterdir():
            if not c.is_dir() or (depth > 1 and _has_content(c, depth - 1)):
                return True
    except OSError:
        return True   # nicht lesbar: lieber melden
    return False


def _manifest_name(d: Path) -> str:
    for n in ("plugin.yaml", "plugin.yml", "plugin.json"):
        f = d / n
        try:
            text = f.read_text(encoding="utf-8-sig")[:65536]
        except OSError:
            continue
        try:
            if n.endswith(".json"):
                v = json.loads(text)
            else:
                import yaml  # type: ignore[import-untyped]
                v = yaml.safe_load(text)
        except Exception:   # noqa: BLE001 (kaputtes Manifest: Ordnername zählt)
            return ""
        return str(v.get("name") or "") if isinstance(v, dict) else ""
    return ""


def shadow_plugin_dirs(data_dir: Path = DATA) -> list[Path]:
    """Ordner unter /opt/data/plugins (flach oder eine Kategorie tief), die die Wache nuorb_guard überschatten
    könnten: Ordnername oder Manifest-Name nuorb_guard/nuorb-guard (H:hermes_cli/plugins_discovery.py:222-246)."""
    root = data_dir / "plugins"
    found = []
    for c in _top_dirs(root):
        if c.name in GUARD_PLUGIN_NAMES or _manifest_name(c) in GUARD_PLUGIN_NAMES:
            found.append(c)
            continue
        found += [s for s in _top_dirs(c) if s.name in GUARD_PLUGIN_NAMES or _manifest_name(s) in GUARD_PLUGIN_NAMES]
    return found


def user_plugin_dirs(data_dir: Path = DATA) -> list[Path]:
    """Alle nicht leeren Ordner unter /opt/data/plugins (im engen Modus gibt es dort keine). Ist plugins selbst ein
    Symlink, zählt der Symlink."""
    root = data_dir / "plugins"
    if root.is_symlink():
        return [root]
    return [c for c in _top_dirs(root) if c.is_symlink() or _has_content(c)]


def gateway_hook_dirs(data_dir: Path = DATA) -> list[Path]:
    """Gateway-Hooks (/opt/data/hooks/<name>/HOOK.yaml + handler.py, H:gateway/hooks.py:40-62)."""
    root = data_dir / "hooks"
    if root.is_symlink():
        return [root]
    return [c for c in _top_dirs(root) if c.is_symlink() or (c / "handler.py").exists() or (c / "HOOK.yaml").exists()]


SSH_EXEC = ("proxycommand", "localcommand", "knownhostscommand", "pkcs11provider", "securitykeyprovider")


def ssh_exec_files(data_dir: Path = DATA, files: list | None = None) -> list[tuple[Path, str]]:
    """ssh-Konfiguration von hermes (Heimordner /opt/data, ~/.ssh/config und deren Include-Dateien), die beim Aufruf
    von ssh Code ausführt: ProxyCommand, LocalCommand/PermitLocalCommand, KnownHostsCommand, Match exec,
    PKCS11Provider/SecurityKeyProvider (laden Bibliotheken). [(Datei, Grund)]."""
    import glob as _glob
    files = files if files is not None else [data_dir / ".ssh" / "config"]
    out: list[tuple[Path, str]] = []
    seen: set[str] = set()
    todo = [(f, 0) for f in files]
    while todo:
        f, d = todo.pop(0)
        if str(f) in seen or d > 5:
            continue
        seen.add(str(f))
        try:
            text = f.read_text(encoding="utf-8", errors="replace")[:1 << 20]
        except OSError:
            continue
        for line in text.splitlines():
            s = line.split("#", 1)[0].strip()
            if not s:
                continue
            m = re.match(r"([A-Za-z0-9]+)\s*(?:=\s*|\s+)(.*)$", s)
            if not m:
                continue
            key, val = m.group(1).lower(), m.group(2).strip()
            if key in SSH_EXEC and val.strip("\"'").lower() != "none":
                out.append((f, f"{m.group(1)} {val[:80]}"))
            elif key == "permitlocalcommand" and val.lower() == "yes":
                out.append((f, "PermitLocalCommand yes"))
            elif key == "match" and re.search(r"(^|\s)!?exec(\s|$)", val, re.I):
                out.append((f, "Match exec"))
            elif key == "include":
                for pat in val.split():
                    pat = pat.strip("\"'")
                    pat = str(data_dir / pat[2:]) if pat.startswith("~/") else pat
                    pat = pat if pat.startswith("/") else str(data_dir / ".ssh" / pat)
                    todo += [(Path(p), d + 1) for p in sorted(_glob.glob(pat))[:50]]
    return out


def webhook_script_routes(data_dir: Path = DATA) -> list[str]:
    """Routen in /opt/data/webhook_subscriptions.json mit script (laufen je eingehendem Webhook ohne Werkzeugaufruf,
    H:gateway/platforms/webhook.py:454,720, H:gateway/platforms/webhook_filters.py:40-57). Unlesbar: ["?"]."""
    f = data_dir / "webhook_subscriptions.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return ["? (file not readable)"]
    routes = d.get("routes") if isinstance(d, dict) and isinstance(d.get("routes"), dict) else d
    return [str(k) for k, v in (routes.items() if isinstance(routes, dict) else [])
            if isinstance(v, dict) and v.get("script")]


def _reset_webhook_subscriptions(data_dir: Path, notes: list) -> None:
    if webhook_script_routes(data_dir):
        _quarantine([data_dir / "webhook_subscriptions.json"], data_dir, "webhook", notes)


# .env und .op.env (A1 Runde 2): Hermes liest beide mit python-dotenv (H:hermes_cli/env_loader.py:516-556,897-899).
# Dessen Grammatik ist großzügig (export mit Tab, Namen in Anführungszeichen, Mehrzeiler). Darum gilt im engen Modus
# eine ERLAUBNISLISTE und eine strenge Zeilenform: jede Zeile ist leer, ein Kommentar oder genau NAME=Wert mit einem
# erlaubten NAME, ohne export, ohne Anführungszeichen um den Namen, ein Wert in Anführungszeichen endet in derselben
# Zeile. Alles andere wird auskommentiert (Reset) bzw. blockiert (Guard). Im erweiterten Modus: jede Zeile, die
# (großzügig gelesen) einen der immer verbotenen Namen setzt.
ENV_FILES = (".env", ".op.env")
ENV_ALLOW = frozenset({"API_SERVER_ENABLED", "API_SERVER_HOST", "API_SERVER_PORT", "API_SERVER_KEY", "TZ", "LANG"})
# Zugangsdaten von Anbietern (ANTHROPIC_API_KEY, OPENROUTER_API_KEY, …): nur Werte, nie ausgeführt. Nie mit HERMES_.
# Restrisiko F4 (PK4, bewusst so entschieden): *_BASE_URL bleibt erlaubt (z. B. OPENAI_BASE_URL). Wer .env schreiben
# kann, kann damit Anfragen samt Schlüssel eines Anbieters an eine fremde Adresse umleiten. Das ist kein
# Ausführungsweg, und wer .env schreiben kann (erweiterter Modus), liest die Schlüssel ohnehin direkt. Im engen Modus
# schreibt nur das Panel .env.
ENV_ALLOW_RE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_(?:API_KEY|API_TOKEN|ACCESS_TOKEN|AUTH_TOKEN|TOKEN|SECRET|"
                          r"SECRET_KEY|PASSWORD|BASE_URL)")
ENV_LINE_RE = re.compile(r"[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*=(.*)")


def env_name_allowed(name: str) -> bool:
    """Darf dieser Name im engen Modus in .env/.op.env stehen?"""
    if env_forbidden(name, True) or name.upper().startswith("HERMES_"):
        return False
    return name in ENV_ALLOW or bool(ENV_ALLOW_RE.fullmatch(name))


def _env_value_ok(value: str) -> bool:
    """Wert in einer Zeile: ohne Anführungszeichen, oder in '…'/"…", die in dieser Zeile schließen (danach nur ein
    Kommentar). Sonst könnte python-dotenv über mehrere Zeilen lesen."""
    v = value.strip()
    if not v or v[0] not in "'\"":
        return True
    q, i = v[0], 1
    while i < len(v):
        if v[i] == "\\" and q == '"':
            i += 2
            continue
        if v[i] == q:
            rest = v[i + 1:].strip()
            return not rest or rest.startswith("#")
        i += 1
    return False


def env_line_name(line: str) -> str | None:
    """Name, den python-dotenv in dieser Zeile sehen KÖNNTE (großzügig: export mit Leerraum, Anführungszeichen)."""
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        return None
    m = re.match(r"export[ \t]+(.*)", s)
    s = m.group(1) if m else s
    name = s.split("=", 1)[0].strip().strip("'\"").strip()
    return name or None


def env_text(raw: bytes) -> tuple[str, str | None]:
    """Inhalt einer .env so, dass jeder Name sichtbar ist, den Hermes laden könnte (Abschlussreview F2): Hermes liest
    utf-8-sig und UTF-16 mit BOM (H:hermes_cli/env_loader.py:516-556,719). UTF-8-BOM wird entfernt (harmlos), UTF-16/32,
    NUL-Bytes und ungültiges UTF-8 sind in jedem Modus ein Problem (zweiter Wert); der Text kommt dann dekodiert und
    ohne NUL zurück, damit auch darin jeder Name geprüft wird."""
    problem = None
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        text, problem = raw.decode("utf-32", errors="replace"), "UTF-32"
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text, problem = raw.decode("utf-16", errors="replace"), "UTF-16"
    else:
        if raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text, problem = raw.decode("utf-8", errors="replace"), "not valid UTF-8"
    if "\x00" in text:
        text, problem = text.replace("\x00", ""), problem or "NUL bytes"
    return text.lstrip("\ufeff"), problem


def _env_read(path: Path) -> tuple[str, str | None, bytes] | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    text, problem = env_text(raw)
    return text, problem, raw


def env_violations(path: Path, strict: bool) -> list[tuple[int, str]]:
    """[(Zeile 0-basiert, Grund)] für .env/.op.env. strict: enger Modus (Erlaubnisliste und strenge Form).
    Zeile -1: die Datei als Ganzes (UTF-16/32, NUL-Bytes, kein UTF-8), in jedem Modus."""
    got = _env_read(path)
    if got is None:
        return []
    text, problem, _ = got
    out: list[tuple[int, str]] = [(-1, f"is not plain UTF-8 text ({problem})")] if problem else []
    for i, line in enumerate(text.splitlines()):   # splitlines trennt an mehr Zeichen als Hermes: strenger
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        name = env_line_name(line)
        if name and env_forbidden(name, strict):
            out.append((i, f"sets {name}"))
            continue
        if not strict:
            continue
        m = ENV_LINE_RE.fullmatch(line.rstrip("\r\n"))
        if not m:
            out.append((i, f"line {i + 1} is not NAME=value ({(name or s)[:40]!r})"))
        elif not env_name_allowed(m.group(1)):
            out.append((i, f"sets {m.group(1)} (not on NuOrb's list)"))
        elif not _env_value_ok(m.group(2)):
            out.append((i, f"{m.group(1)}: quoted value does not end in the same line"))
    return out


def env_file_keys(path: Path) -> dict[str, int]:
    """Namen in einer .env (großzügig gelesen, siehe env_line_name) mit Zeilennummer (0-basiert)."""
    got = _env_read(path)
    if got is None:
        return {}
    lines = got[0].splitlines()
    out: dict[str, int] = {}
    for i, line in enumerate(lines):
        if (n := env_line_name(line)):
            out.setdefault(n, i)
    return out


def env_forbidden(name: str, strict: bool) -> bool:
    n = name.upper()
    return n in ENV_NEVER or n.startswith(ENV_NEVER_PREFIX) or (strict and n in ENV_NARROW)


def _reset_env_file(path: Path, strict: bool, notes: list) -> None:
    """Zeilen aus env_violations auskommentieren (atomar, Modus bleibt). Nichts wird gelöscht. Ist die Datei als
    Ganzes kein reines UTF-8 (F2), kommt sie unverändert als Kopie in die Quarantäne und wird bereinigt (dekodiert,
    ohne NUL, als UTF-8) mit auskommentierten Zeilen neu geschrieben."""
    bad = env_violations(path, strict)
    if not bad:
        return
    try:
        got = _env_read(path)
        if got is None:
            return
        text, problem, raw = got
        if problem:
            quarantine_copy(path.parent, path.name, raw, notes)
        lines = text.splitlines(True)
        for i, _ in bad:
            if i >= 0:
                lines[i] = "# disabled by NuOrb (not allowed): " + lines[i]
        out = "".join(lines)
        if out and not out.endswith(("\n", "\r")):
            out += "\n"
        mode_bits = os.stat(path).st_mode & 0o777
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(out)
            os.chmod(tmp, mode_bits)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise
        notes.append(f"{path.name}: commented out: " + "; ".join(r for _, r in bad[:20]))
    except OSError as exc:
        notes.append(f"{path.name} not fixed ({exc.__class__.__name__})")


def cron_jobs(data_dir: Path = DATA):
    """(Rohdaten, Jobliste) aus cron/jobs.json; ([], []) ohne Datei. Fehler: OSError/ValueError."""
    raw = json.loads((data_dir / "cron" / "jobs.json").read_text(encoding="utf-8"))
    jobs = raw.get("jobs") if isinstance(raw, dict) else raw
    return raw, [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []


def cron_job_risk(j: dict) -> list[str]:
    """Felder eines Cron-Jobs, mit denen er Code ohne Modell und ohne Hooks ausführt."""
    risky = [k for k in RISKY_CRON_FIELDS if isinstance(j.get(k), str) and j[k].strip()]
    if j.get("no_agent"):
        risky.append("no_agent")
    return risky


def _quarantine_dir(data_dir: Path) -> tuple[Path, str, int]:
    """Neuer Ordner /opt/data/nuorb-quarantine/<Zeit>-<Zufall> (ohne Symlinks zu folgen): (Basis, Name, Deskriptor)."""
    base = data_dir / QUARANTINE_DIR
    with contextlib.suppress(FileExistsError):
        os.mkdir(base, 0o700)
    try:
        bfd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:   # Symlink oder keine Ordner: eigener neuer Name daneben
        base = data_dir / f"{QUARANTINE_DIR}-{secrets.token_hex(4)}"
        os.mkdir(base, 0o700)
        bfd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        sub = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        os.mkdir(sub, 0o700, dir_fd=bfd)
        return base, sub, os.open(sub, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=bfd)
    finally:
        os.close(bfd)


def quarantine_copy(data_dir: Path, name: str, data: bytes, notes: list) -> None:
    """Kopie (z. B. der alten config.yaml) in einen neuen Quarantäne-Ordner, 0600, ohne Symlinks zu folgen."""
    try:
        base, sub, qfd = _quarantine_dir(data_dir)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=qfd)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        finally:
            os.close(qfd)
        notes.append(f"copy of the old {name} kept in {base / sub / name}")
    except OSError as exc:
        notes.append(f"copy of {name} not kept ({exc.__class__.__name__})")


def _quarantine(paths: list[Path], data_dir: Path, kind: str, notes: list) -> None:
    """Ordner (oder Symlinks) nach /opt/data/nuorb-quarantine/<Zeit>-<Zufall>/<kind>-<name> verschieben, ohne
    Symlinks im Ziel zu folgen. Nichts wird gelöscht."""
    if not paths:
        return
    base, sub, qfd = _quarantine_dir(data_dir)
    try:
        for p in paths:
            try:
                pfd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except OSError as exc:
                notes.append(f"{p} not moved ({exc.__class__.__name__})")
                continue
            try:
                dst, n = f"{kind}-{p.name}", 1
                while True:   # nie ein schon verschobenes Element überschreiben (rename ersetzt Dateien still)
                    try:
                        os.stat(dst, dir_fd=qfd, follow_symlinks=False)
                    except FileNotFoundError:
                        break
                    n += 1
                    dst = f"{kind}-{p.name}.{n}"
                os.rename(p.name, dst, src_dir_fd=pfd, dst_dir_fd=qfd)
                notes.append(f"{p} moved to {base / sub / dst} (not allowed here, nothing deleted)")
            except OSError as exc:
                notes.append(f"{p} not moved ({exc.__class__.__name__})")
            finally:
                os.close(pfd)
    finally:
        os.close(qfd)


def _quarantine_hermes_paths(data_dir: Path, strict: bool) -> list[str]:
    """nuorb_fsops.quarantine_hermes_paths (fd-basiert, liegt daneben im Image). Fehler stehen in den Meldungen."""
    try:
        import nuorb_fsops
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import nuorb_fsops
    try:
        return nuorb_fsops.quarantine_hermes_paths(str(data_dir), strict)
    except OSError as exc:
        return [f"profiles/scripts not checked ({exc.__class__.__name__})"]


def reset_exec_files(data_dir: Path = DATA, mode: str = "narrow") -> list[str]:
    """Sollzustand der Dateien unter /opt/data für Ausführung ohne Werkzeugaufruf (A1), als hermes (Hermes-Teil von
    first_run, vor dem Gateway). Jeder Modus: Schatten-Plugins der Wache in Quarantäne, in .env HERMES_YOLO_MODE,
    HERMES_SAFE_MODE und LD_* auskommentiert. Enger Modus zusätzlich: alle Plugin-Ordner und Gateway-Hooks in
    Quarantäne, Cron-Jobs mit Skript entschärft und pausiert, HERMES_ACCEPT_HOOKS und HERMES_ENABLE_PROJECT_PLUGINS
    in .env auskommentiert. Gibt Meldungen zurück; Fehler einzelner Schritte stehen dort, nichts bricht ab."""
    notes: list[str] = []
    strict = mode != "extended"
    notes += _quarantine_hermes_paths(data_dir, strict)   # A1-1/A1-8: Profile, active_profile; eng: scripts/, .local/bin
    _quarantine(user_plugin_dirs(data_dir) if strict else shadow_plugin_dirs(data_dir), data_dir, "plugins", notes)
    if strict:
        _quarantine(gateway_hook_dirs(data_dir), data_dir, "hooks", notes)
        root = os.path.abspath(data_dir) + "/"
        found = {f for f, _ in ssh_exec_files(data_dir)}
        ssh = sorted({f for f in found if os.path.abspath(f).startswith(root)})
        if len(ssh) < len(found) and (data_dir / ".ssh" / "config") not in ssh:
            ssh.append(data_dir / ".ssh" / "config")   # Include ausserhalb: die einbindende Datei aus dem Weg
        _quarantine(ssh, data_dir, "ssh", notes)   # ssh-Dateien ausserhalb von /opt/data kann hermes nicht schreiben
    for name in ENV_FILES:   # A1 Runde 2: Erlaubnisliste und strenge Zeilenform (env_violations)
        _reset_env_file(data_dir / name, strict, notes)
    if strict:
        _reset_webhook_subscriptions(data_dir, notes)
    if strict:
        try:
            raw, jobs = cron_jobs(data_dir)
        except FileNotFoundError:
            jobs = []
        except (OSError, ValueError) as exc:
            notes.append(f"cron/jobs.json not readable ({exc.__class__.__name__})")
            jobs = []
        fixed = []
        for j in jobs:
            risky = cron_job_risk(j)
            if not risky:
                continue
            for k in risky:
                j[f"nuorb_disabled_{k}"] = j.pop(k)
            j.update(enabled=False, state="paused", paused_at=now_iso(), paused_reason="NuOrb narrow tools: script removed")
            fixed.append(f"{j.get('id') or j.get('name') or '?'} ({', '.join(risky)})")
        if fixed:
            try:
                _write_json(data_dir / "cron" / "jobs.json", raw)
                notes.append(f"cron jobs paused, script fields renamed to nuorb_disabled_*: {', '.join(fixed)}")
            except OSError as exc:
                notes.append(f"cron/jobs.json not fixed ({exc.__class__.__name__})")
    return notes


PRODUCT = "nuorb"
API_VERSION = 1
CODE_TTL = 600            # Kopplungscode: 10 Minuten, einmalig
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # ohne 0/O/1/I


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def lang() -> str:
    """Sprache: im Admin gewählt (ui.json "lang"), sonst NUORB_LANG aus der .env."""
    v = _read_json(CONF / "ui.json", {}).get("lang") if (CONF / "ui.json").exists() else None
    if v not in ("de", "en"):
        v = "en" if env("NUORB_LANG", "de").lower().startswith("en") else "de"
    return v


# Sprache des Admin-Webinterfaces (Einrichtung, Koppeln, Fehlermeldungen); getrennt von der Sprache des Assistenten.
REQ_LANG: contextvars.ContextVar[str | None] = contextvars.ContextVar("nuorb_req_lang", default=None)


def ui_lang() -> str:
    """Kopf X-UI-Lang der laufenden Anfrage (Wahl im Browser), sonst ADMIN_LANG/UI_LANG, Standard Englisch."""
    v = REQ_LANG.get()
    if v in ("de", "en"):
        return v
    return "de" if (env("ADMIN_LANG") or env("UI_LANG", "en")).lower().startswith("de") else "en"


def ui_lang_setting() -> str:
    """Admin-Sprache für den Browser: de | en | auto (auto = Browsersprache).
    Reihenfolge: ui.json ui_lang (im Admin gewählt), ADMIN_LANG (Image-Standard en), UI_LANG."""
    v = str(ui_cfg().get("ui_lang") or "").lower()
    if v not in ("de", "en"):
        v = (env("ADMIN_LANG") or env("UI_LANG", "auto")).lower()
    return v if v in ("de", "en") else "auto"


def server_label() -> str:
    """Sichtbarer Servername mit Version, z. B. „NuOrb Server v0.2.1“ (nur mit der Marke)."""
    ver = env("NUORB_BUILD").lstrip("v")
    return f"{brand()} Server" + (f" v{ver}" if ver and ver != "dev" else (" (dev)" if ver else ""))


def version() -> str:
    """Version dieses Images ohne „v“ (NUORB_BUILD beim Bauen), z. B. „0.7.3“, sonst „dev“."""
    return env("NUORB_BUILD").lstrip("v") or "dev"


def version_tuple(v: str) -> tuple[int, int, int] | None:
    """„v0.7.3“ oder „0.7.3“ -> (0, 7, 3). Alles andere (dev, test, Vorabversionen) -> None."""
    m = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", (v or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def tr(de: str, en: str) -> str:
    return de if ui_lang() == "de" else en


DEFAULT_VOICE = {"de": "de_DE-thorsten-medium", "en": "en_US-joe-medium"}
# Stimmen, die der Assistent zur Auswahl anbietet (Piper, rhasspy/piper-voices). Nur Stimmen, deren Daten UND
# Basismodell CC0/CC-BY sind (Lizenzkette siehe THIRD_PARTY_LICENSES.md).
VOICE_CHOICES = {
    "de": [("de_DE-thorsten-medium", "Thorsten (male, CC0)")],
    "en": [("en_US-joe-medium", "Joe (US, male, CC0)")],
}
# Namensnennung für die Seite „Über“ der Verwaltung (Lizenzkette: Aufnahmen + Basisstimme, siehe MODEL_CARD).
VOICE_CREDITS = {
    "de_DE-thorsten-medium": {"name": "Thorsten", "license": "CC0-1.0",
                              "data": "Thorsten-Voice by Thorsten Müller", "data_url": "https://www.thorsten-voice.de",
                              "base": "rdh (CC0)"},
    "en_US-joe-medium": {"name": "Joe", "license": "CC0-1.0",
                         "data": "OHF-Voice/voice-datasets", "data_url": "https://github.com/OHF-Voice/voice-datasets",
                         "base": "rdh (CC0)"},
}
STT_CREDIT = {"name": "NVIDIA Parakeet-TDT-0.6B-v3", "license": "CC-BY-4.0",
              "url": "https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3",
              "license_url": "https://creativecommons.org/licenses/by/4.0/",
              "conversion": "int8 ONNX export by k2-fsa/sherpa-onnx", "conversion_url": "https://github.com/k2-fsa/sherpa-onnx",
              "text": "Speech recognition: NVIDIA Parakeet-TDT-0.6B-v3 (CC-BY-4.0), ONNX export by k2-fsa/sherpa-onnx"}
# Nicht für kommerzielle Nutzung freigegeben (Forschungs-/NC-Daten oder -Basismodell): werden ersetzt und gelöscht.
# lessac (Blizzard 2013, nur Forschung) und alles darauf Aufbauende, ryan (CC-BY-NC-SA) und Abgeleitete, amy (unklar).
RESTRICTED_VOICE = re.compile(r"^(en_GB-alan-.*|en_US-ryan-.*|en_US-amy-.*|en_US-lessac-.*|en_US-libritts_r-.*"
                              r"|de_DE-kerstin-low|de_DE-thorsten-high)$")


def voice_replacement(name: str) -> str | None:
    """Ersatz für eine nicht freigegebene Stimme (EN → Joe, sonst Thorsten), None wenn die Stimme in Ordnung ist."""
    if not isinstance(name, str) or not RESTRICTED_VOICE.match(name):
        return None
    return DEFAULT_VOICE["en"] if name.startswith("en_") else DEFAULT_VOICE["de"]


def voice_name() -> str:
    v = _read_json(CONF / "ui.json", {}).get("piper_voice") if (CONF / "ui.json").exists() else None
    v = v if isinstance(v, str) and v else (env("NUORB_VOICE") or DEFAULT_VOICE[lang()])
    return voice_replacement(v) or v


MODELS_STATUS = HERMES_AREA / "models-status.json"   # schreibt die Spracherkennung (hermes), Panel und Einrichtung lesen


def read_untrusted_file(p, max_bytes: int = 1 << 20) -> bytes | None:
    """Datei im Bereich von hermes lesen (hermes kann Symlinks und FIFOs unterschieben): O_NOFOLLOW|O_NONBLOCK,
    fstat, nur reguläre Dateien, Größenlimit. None bei fehlend, Symlink, Sonderdatei oder zu groß."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        import stat as _st
        st = os.fstat(fd)
        if not _st.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        data = os.read(fd, max_bytes + 1)
        return data if len(data) <= max_bytes else None
    except OSError:
        return None
    finally:
        os.close(fd)


def safe_tail(path, lines: int) -> list[str]:
    """Letzte Zeilen einer Protokolldatei im Bereich von hermes, gleiche Regeln wie read_untrusted_file."""
    import stat as _st
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return []
    try:
        st = os.fstat(fd)
        if not _st.S_ISREG(st.st_mode):
            return []
        chunk = min(st.st_size, max(65536, lines * 400), 8 << 20)
        data = os.pread(fd, chunk, st.st_size - chunk).decode("utf-8", "replace")
    except OSError:
        return []
    finally:
        os.close(fd)
    return data.splitlines()[-lines:]


def models_status() -> dict:
    raw = read_untrusted_file(MODELS_STATUS)
    try:
        d = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeError):
        return {}
    return d if isinstance(d, dict) else {}


def set_models_status(**kw) -> None:
    """Fortschritt der Modell-Downloads für Einrichtung und Panel. Nur eine Anzeige: ein Fehler beim Schreiben darf den
    Download nie abbrechen (v0.7.4: PermissionError im Sticky-Ordner brach die Erstinstallation ab)."""
    try:
        d = models_status()
        d.update(kw, time=now_iso())
        _write_json(MODELS_STATUS, d)
        os.chmod(MODELS_STATUS, 0o644)
    except OSError as exc:
        print(f"[nuorb] models-status.json not written ({exc.__class__.__name__}: {exc})", file=sys.stderr, flush=True)


def ui_cfg() -> dict:
    return _read_json(CONF / "ui.json", {}) if (CONF / "ui.json").exists() else {}


def brand() -> str:
    """Produktname (ui.json brand_name vor BRAND_NAME), Standard NuOrb."""
    b = ui_cfg().get("brand_name")
    return (b if isinstance(b, str) and b.strip() else env("BRAND_NAME", "NuOrb") or "NuOrb").strip()[:40]


def assistant_name() -> str:
    """Name, mit dem man den Assistenten anspricht (ui.json assistant_name), Standard = Marke."""
    a = ui_cfg().get("assistant_name")
    if isinstance(a, str) and a.strip():
        return a.strip()[:40]
    return env("ASSISTANT_NAME")[:40] or brand()


def user_name() -> str:
    u = ui_cfg().get("user_name")
    return u.strip()[:40] if isinstance(u, str) else ""


def onboarded() -> bool:
    return ui_cfg().get("onboarded") is True


def server_name() -> str:
    return env("NUORB_NAME") [:40] or assistant_name()


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


@contextlib.contextmanager
def json_lock(p: Path):
    """Sperre über Prozessgrenzen (Oberfläche und Verwaltung schreiben dieselben Dateien): Lesen, Ändern und Schreiben
    von devices.json und pairing.json als ein Schritt. Sperrdatei <datei>.lock daneben, 0600. Mit Frist wie bei der
    Geräteliste (Bündel B4), danach StoreError busy (503)."""
    p.parent.mkdir(parents=True, exist_ok=True)
    with nuorb_devices._flock(p.with_name(p.name + ".lock")):
        yield


def _read_json(p: Path, default):
    with contextlib.suppress(FileNotFoundError, ValueError):
        return json.loads(p.read_text(encoding="utf-8"))
    return default


def _write_json(p: Path, data) -> None:
    """Atomar: Zwischendatei mit Zufallsnamen (O_EXCL, kein Symlink), fsync, Rechte vor dem Umbenennen."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(8)}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=1, ensure_ascii=False))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        fix_owner(tmp, p)   # Rechte vor dem Umbenennen (siehe fix_owner)
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    fix_owner(p)


DEFAULT_NETS = "127.0.0.0/8,::1/128,10.0.0.0/8,192.168.0.0/16,100.64.0.0/10,fc00::/7,fe80::/10"


def default_gateway(route_file: str = "/proc/net/route") -> str | None:
    """IPv4-Standardgateway (im Container: der Docker-Gateway), None wenn unbekannt."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in Path(route_file).read_text().splitlines()[1:]:
            f = line.split()
            if len(f) > 2 and f[1] == "00000000":
                return str(ipaddress.IPv4Address(bytes.fromhex(f[2])[::-1]))
    return None


def allowed_nets() -> list:
    """Heimnetz, VPN und Link-Local, dazu der eigene Docker-Gateway (nicht das ganze 172.16.0.0/12): unter dieser
    Adresse erscheinen Clients, wenn Docker die Ports per Proxy weiterreicht. NUORB_ALLOWED_NETS ersetzt die Liste."""
    raw = env("NUORB_ALLOWED_NETS")
    if not raw:
        gw = default_gateway()
        raw = DEFAULT_NETS + (f",{gw}/32" if gw else "")
    return [ipaddress.ip_network(n.strip(), strict=False) for n in raw.split(",") if n.strip()]


def proxy_kwargs() -> dict:
    """Reverse-Proxy (NUORB_TRUSTED_PROXY, Komma-Liste): nur dann X-Forwarded-For auswerten, und nur von diesen Adressen.
    Dann sehen Allowlist und Sperre die echte Client-Adresse statt der des Proxys."""
    p = env("NUORB_TRUSTED_PROXY")
    return {"proxy_headers": True, "forwarded_allow_ips": p} if p else {"proxy_headers": False}


def is_loopback(host: str | None) -> bool:
    try:
        return ipaddress.ip_address((host or "").split("%")[0]).is_loopback
    except ValueError:
        return False


# ------------------------------------------------------------------ Zertifikate
def hosts() -> list[str]:
    """Namen/IPs, unter denen der Server erreichbar ist (NUORB_HOSTS, kommagetrennt)."""
    out = []
    for h in env("NUORB_HOSTS").replace(" ", ",").split(","):
        h = h.strip().strip("[]")
        if h and h not in out:
            out.append(h)
    return out


def tls_mode() -> str:
    """selfsigned (Standard) | custom (eigene Dateien) | off (TLS macht ein Proxy davor, z. B. Caddy)"""
    m = env("NUORB_TLS", "selfsigned").lower()
    return m if m in ("selfsigned", "custom", "off") else "selfsigned"


def cert_paths() -> tuple[Path, Path]:
    if tls_mode() == "custom":
        return Path(env("NUORB_TLS_CERT", "/certs/fullchain.pem")), Path(env("NUORB_TLS_KEY", "/certs/privkey.pem"))
    return CERTS / "server.crt", CERTS / "server.key"


# Namensbeschränkung der Heim-CA (NameConstraints): Eine auf dem Smartphone installierte CA soll nur für das Heimnetz
# gelten, nicht für jede Domain. Erlaubt: Heimnetz-Endungen, localhost, die DNS-Namen aus NUORB_HOSTS beim Anlegen der
# CA und private IP-Bereiche. Bestehende CAs bleiben unverändert (sonst müssten alle Geräte neu koppeln).
CA_DNS_SUFFIXES = ("local", "lan", "home", "home.arpa", "internal", "localdomain", "fritz.box", "localhost", "nuorb")
CA_IP_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
              "::1/128", "fc00::/7", "fe80::/10")


def ca_name_constraints(names: list[str]):
    from cryptography import x509
    dns = list(CA_DNS_SUFFIXES)
    for h in names:
        try:
            ipaddress.ip_address(h)
        except ValueError:
            h = h.lower().rstrip(".")
            if h and h not in dns and not any(h == d or h.endswith("." + d) for d in CA_DNS_SUFFIXES):
                dns.append(h)
    return x509.NameConstraints(
        permitted_subtrees=[x509.DNSName(d) for d in dns] + [x509.IPAddress(ipaddress.ip_network(n)) for n in CA_IP_NETS],
        excluded_subtrees=None)


def ca_covers(ca_crt, name: str) -> bool:
    """Deckt die Namensbeschränkung der CA diesen Namen ab? CAs ohne Beschränkung decken alles ab."""
    from cryptography import x509
    try:
        nc = ca_crt.extensions.get_extension_for_class(x509.NameConstraints).value
    except x509.ExtensionNotFound:
        return True
    try:
        ip = ipaddress.ip_address(name)
        nets = [g.value for g in nc.permitted_subtrees or [] if isinstance(g, x509.IPAddress)]
        return any(isinstance(n, (ipaddress.IPv4Network, ipaddress.IPv6Network)) and ip in n for n in nets)
    except ValueError:
        n = name.lower().rstrip(".")
        return any(isinstance(g, x509.DNSName) and (n == g.value or n.endswith("." + g.value)) for g in nc.permitted_subtrees or [])


def ensure_certs() -> None:
    """Heim-CA einmalig, Server-Zertifikat neu bei geänderten Namen oder < 30 Tage Restlaufzeit."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    CERTS.mkdir(parents=True, exist_ok=True)
    os.chmod(CERTS, 0o700)
    ca_key_p, ca_crt_p = CERTS / "nuorb-ca.key", CERTS / "nuorb-ca.crt"
    now = dt.datetime.now(dt.timezone.utc)

    def save_key(k, p):
        p.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
        os.chmod(p, 0o600)

    if not (ca_key_p.exists() and ca_crt_p.exists()):
        k = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{brand()} Home CA {secrets.token_hex(3)}"),
                          x509.NameAttribute(NameOID.ORGANIZATION_NAME, f"{brand()} (self-hosted)")])
        crt = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
               .not_valid_after(now + dt.timedelta(days=3650))
               .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
               .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
               .add_extension(ca_name_constraints(hosts()), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(k.public_key()), critical=False)
               .sign(k, hashes.SHA256()))
        save_key(k, ca_key_p)
        ca_crt_p.write_bytes(crt.public_bytes(serialization.Encoding.PEM))
        os.chmod(ca_crt_p, 0o644)
        print(f"[nuorb] New home CA created, fingerprint {ca_fingerprint()}", flush=True)
    if tls_mode() != "selfsigned":
        return
    want_all = sorted(set(hosts() + ["localhost", "127.0.0.1", "nuorb"]))
    ca_crt = x509.load_pem_x509_certificate(ca_crt_p.read_bytes())
    # Nur Namen, die die CA abdeckt: ein einziger nicht erlaubter Name macht das ganze Zertifikat ungültig (RFC 5280)
    nicht = [h for h in want_all if not ca_covers(ca_crt, h)]
    want = [h for h in want_all if h not in nicht]
    srv_crt_p, srv_key_p = CERTS / "server.crt", CERTS / "server.key"
    with contextlib.suppress(OSError, ValueError, x509.ExtensionNotFound):   # fehlt oder beschädigt: neu ausstellen
        cur = x509.load_pem_x509_certificate(srv_crt_p.read_bytes())
        san = cur.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        have = sorted({str(v) for v in san.get_values_for_type(x509.DNSName)}
                      | {str(v) for v in san.get_values_for_type(x509.IPAddress)})
        if have == want and cur.not_valid_after_utc - now > dt.timedelta(days=30) and srv_key_p.exists():
            return
    ca_key = serialization.load_pem_private_key(ca_key_p.read_bytes(), None)
    assert isinstance(ca_key, ec.EllipticCurvePrivateKey), "Heim-CA mit EC-Schlüssel erwartet"
    k = ec.generate_private_key(ec.SECP256R1())
    alt: list[x509.GeneralName] = []
    for h in want:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            alt.append(x509.DNSName(h))
    if nicht:
        print(f"[certs] WARNING: the home CA does not cover {', '.join(nicht)} (name constraints set when it was created). "
              "Apps and browsers will reject the certificate for these names. Use a home network name or IP, "
              "or start with a new CA (delete certs/ in the data volume, then pair all devices again).", flush=True)
    crt = (x509.CertificateBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, next((h for h in hosts() if h in want), "localhost"))]))
           .issuer_name(ca_crt.subject).public_key(k.public_key()).serial_number(x509.random_serial_number())
           .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=825))
           .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
           .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
           .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
           .add_extension(x509.SubjectAlternativeName(alt), critical=False)
           .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
           .sign(ca_key, hashes.SHA256()))
    save_key(k, srv_key_p)
    srv_crt_p.write_bytes(crt.public_bytes(serialization.Encoding.PEM))
    os.chmod(srv_crt_p, 0o644)
    print(f"[nuorb] Server certificate created for {', '.join(want)} (825 days).", flush=True)


def ca_fingerprint() -> str:
    """SHA-256 über das CA-Zertifikat (DER), 64 Hex-Zeichen groß. Leer, wenn keine eigene CA im Spiel ist."""
    if tls_mode() != "selfsigned":
        return ""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    try:
        crt = x509.load_pem_x509_certificate((CERTS / "nuorb-ca.crt").read_bytes())
    except OSError:
        return ""
    return hashlib.sha256(crt.public_bytes(serialization.Encoding.DER)).hexdigest().upper()


def cert_names() -> list[str]:
    from cryptography import x509
    try:
        crt = x509.load_pem_x509_certificate(cert_paths()[0].read_bytes())
        san = crt.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return [str(v) for v in san.get_values_for_type(x509.DNSName)] + \
               [str(v) for v in san.get_values_for_type(x509.IPAddress)]
    except (OSError, ValueError, x509.ExtensionNotFound):
        return []


def ssl_kwargs() -> dict:
    if tls_mode() == "off":
        return {}
    c, k = cert_paths()
    return {"ssl_certfile": str(c), "ssl_keyfile": str(k)}


# ------------------------------------------------------------------ Kopplung
def _norm_code(c: str) -> str:
    return "".join(ch for ch in str(c).upper() if ch in CODE_ALPHABET)


def new_pairing_code(created_by: str) -> dict:
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    exp = time.time() + CODE_TTL
    with json_lock(PAIRING):
        data = {k: v for k, v in _read_json(PAIRING, {}).items() if v.get("exp", 0) > time.time()}
        data[_sha(code)] = {"exp": exp, "by": created_by[:40], "created": now_iso()}
        _write_json(PAIRING, data)
    return {"code": f"{code[:4]}-{code[4:]}", "expires": int(exp), "ttl": CODE_TTL}


def redeem_pairing_code(code: str) -> bool:
    c = _norm_code(code)
    if len(c) != 8:
        return False
    h = _sha(c)
    with json_lock(PAIRING):  # einmalig, auch bei gleichzeitigen Anfragen
        data = _read_json(PAIRING, {})
        hit = None
        for k, v in data.items():
            if hmac.compare_digest(k, h) and v.get("exp", 0) > time.time():
                hit = k
        if not hit:
            return False
        data.pop(hit, None)
        _write_json(PAIRING, {k: v for k, v in data.items() if v.get("exp", 0) > time.time()})
    return True


# Geräteliste: Lesen, Widerruf und Rotation in nuorb_devices.py. Alle Funktionen hier können StoreError werfen (Liste
# fehlt, kaputt, unlesbar, verlinkt, zu groß). Das heißt nie „nicht gekoppelt“: Aufrufer antworten dann mit 503.
def devices() -> dict:
    return nuorb_devices.devices(DEVICES)


def add_device(name: str, platform: str, ip: str, proof_sha256: str | None = None) -> tuple[str, str]:
    entry = {"name": (name or "Device")[:60], "platform": (platform or "unknown")[:20],
             "created": now_iso(), "last_seen": now_iso(), "ip": ip}
    if proof_sha256 is not None:
        entry["proof"] = proof_sha256
    return nuorb_devices.add(DEVICES, entry)


_seen_cache: dict[str, float] = {}


def device_auth(token: str, ip: str = "") -> nuorb_devices.Auth:
    """Zustand eines Tokens (nuorb_devices.Auth). „Zuletzt gesehen“ wird höchstens einmal pro Minute geschrieben."""
    a = nuorb_devices.check(DEVICES, token)
    if a.state == "ok" and a.device and time.time() - _seen_cache.get(a.device, 0) > 60:
        _seen_cache[a.device] = time.time()
        return nuorb_devices.touch(DEVICES, token, ip)
    return a


def device_for_token(token: str, ip: str = "") -> str | None:
    a = device_auth(token, ip)
    return a.device if a.state == "ok" else None


def revoke_device(did: str) -> bool:
    return nuorb_devices.revoke(DEVICES, did)


def set_device_coding(did: str, on: bool) -> bool:
    """Geräterecht „coding“ (Review P2): Freigaben und Projekt-Aufgaben über die App. Standard aus (Feld fehlt).
    Nur dieses eine Feld wird geändert. False, wenn das Gerät unbekannt ist."""
    if not isinstance(on, bool):
        raise ValueError("coding muss true/false sein")
    return nuorb_devices.set_coding(DEVICES, did, on)


def pairing_required() -> bool:
    return env("NUORB_REQUIRE_PAIRING", "1") != "0"


# ------------------------------------------------------------------ Lokales Gehirn: Server-Erkennung (docs/llm-backends.md §1.4)
def llm_detect(base: str, api_key: str = "", timeout: float = 5) -> dict:
    """Erkennt den Server hinter einer OpenAI-kompatiblen Adresse (nur Anzeige, nie Pflicht).
    -> {"server": Name, "models": [ids], "ctx": int|None, "ok": bool, "error": str}"""
    import urllib.request
    base = base.rstrip("/").removesuffix("/v1")
    hdr = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):   # urllib nähme den Schlüssel mit
            return None
    # Review Welle 3 W4 und 3b X1: das lokale Gehirn nie über einen Proxy-Server aus der Umgebung, auch nicht per https
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)

    def get(path: str):
        try:
            with opener.open(urllib.request.Request(base + path, headers=hdr), timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, {}
        except (OSError, ValueError):   # nicht erreichbar, Zeitüberschreitung, keine JSON-Antwort
            return 0, {}
    st, mj = get("/v1/models")
    out = {"server": "OpenAI-kompatibel", "models": [], "ctx": None, "ok": st == 200, "error": ""}
    if st in (401, 403):
        out["error"] = "api_key"
        return out
    if st != 200:
        out["error"] = "unreachable" if st == 0 else f"http {st}"
        return out
    data = mj.get("data") or []
    out["models"] = [d.get("id") for d in data if isinstance(d, dict) and d.get("id")]
    owners = {str(d.get("owned_by", "")) for d in data if isinstance(d, dict)}
    if "library" in owners or (get("/api/version")[1].get("version") and "models" in get("/api/tags")[1]):
        out["server"] = "Ollama"
    elif "llamacpp" in owners or "default_generation_settings" in get("/props")[1]:
        out["server"] = "llama.cpp"
        out["ctx"] = (get("/props")[1].get("default_generation_settings") or {}).get("n_ctx")
    elif "vllm" in owners or get("/version")[1].get("version"):
        out["server"] = "vLLM"
        out["ctx"] = next((d.get("max_model_len") for d in data if isinstance(d, dict) and d.get("max_model_len")), None)
    elif "organization_owner" in owners or get("/api/v0/models")[0] == 200:
        out["server"] = "LM Studio"
        # nur Sprachmodelle (keine Embeddings), geladene zuerst; Kontext = loaded_context_length der geladenen
        v = get("/api/v0/models")[1].get("data")
        if isinstance(v, list):
            llms = [d for d in v if isinstance(d, dict) and d.get("id") and d.get("type", "llm") in ("llm", "vlm")]
            loaded = [d for d in llms if d.get("state") == "loaded" and isinstance(d.get("loaded_context_length"), int)]
            out["models"] = [d["id"] for d in loaded] + [d["id"] for d in llms if d not in loaded] or out["models"]
            out["ctx"] = min((d["loaded_context_length"] for d in loaded), default=None)
    elif get("/readyz")[0] == 200:
        out["server"] = "LocalAI"
    return out