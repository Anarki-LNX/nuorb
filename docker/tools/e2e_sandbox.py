#!/usr/bin/env python3
"""NuOrb: G5-Eingriff von sandbox-e2e.sh IN DER TEST-SANDBOX (Review X9), als coder per stdin an python3:

  oeffnen DATEI TEXT OFFEN MODUS   /workspace von MODUS auf OFFEN, dazu eine lesbare Probedatei: "OFFEN" oder "NEIN …"
  zurueck DATEI TEXT OFFEN MODUS   beides zurück (auch mehrfach und nach einem Abbruch): "OK" oder "NEIN …"

Warum nicht chmod in der Shell: /workspace hat das Setgid-Bit (2750). GNU chmod behält es bei Ordnern, wenn die Zahl
höchstens vier Stellen hat. „chmod 0755“ ergibt dort also 2755, und ein Vergleich mit 755 setzt nie zurück (Overlay-Lauf
ov5). fchmod setzt genau den genannten Modus. Trotzdem kann der Kern das Setgid-Bit streichen, wenn der Prozess nicht in
der Gruppe des Ordners ist. Darum wird der Modus nach dem Öffnen gelesen: Ist es nicht genau OFFEN, geht es sofort zurück
und der Test gilt als nicht gelaufen.

OFFEN und MODUS stehen vor dem Öffnen im Protokoll. Zurückgesetzt wird nur genau OFFEN. Jeder andere Modus ist eine
fremde Änderung und bleibt, ebenso eine Datei mit anderem Inhalt."""
import os
import re
import stat
import sys

W = "/workspace"


def mode(fd: int) -> int:
    return stat.S_IMODE(os.fstat(fd).st_mode)


def open_up(d: int, name: str, text: str, planned: int, before: int) -> str:
    if mode(d) != before:
        return f"NEIN Modus vorher {mode(d):o}, nichts geändert"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=d)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o644)
        f.write(text + "\n")
    os.fchmod(d, planned)
    real = mode(d)
    if real == planned:
        return "OFFEN"
    os.fchmod(d, before)                                  # eigener Schritt von eben, kein fremder Stand
    os.unlink(name, dir_fd=d)
    return f"NEIN Modus nach dem Öffnen {real:o} statt {planned:o}, danach wieder {mode(d):o}"


def back(d: int, name: str, text: str, planned: int, before: int) -> str:
    foreign = False
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
    except FileNotFoundError:
        pass
    except OSError:
        foreign = True                                    # z. B. ein Symlink
    else:
        with os.fdopen(fd, "rb") as f:
            foreign = not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or f.read(200).strip() not in (b"", text.encode())
        if not foreign:
            os.unlink(name, dir_fd=d)
    if mode(d) == planned:
        os.fchmod(d, before)
    if mode(d) != before or foreign:
        return f"NEIN Modus {mode(d):o}, Probedatei {'fremd, bleibt' if foreign else 'weg'}"
    return "OK"


def main(argv: list) -> int:
    try:
        cmd, name, text, planned, before = argv[1:]
        if not re.fullmatch(r"\.e2e-g5-[0-9a-f]{12}", name):
            raise ValueError("Name der Probedatei")
        d = os.open(W, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        print({"oeffnen": open_up, "zurueck": back}[cmd](d, name, text, int(planned, 8), int(before, 8)))
        return 0
    except Exception as exc:   # noqa: BLE001 (feste Antwort, nie ein leeres Ergebnis)
        print(f"NEIN {exc.__class__.__name__}: {str(exc)[:200]}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
