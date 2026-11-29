#!/usr/bin/env python3
"""ProxyCommand für ssh im NuOrb-Container: verbindet stdin/stdout mit dem Unix-Socket der Coding-Sandbox.

Damit braucht der NuOrb-Container kein gemeinsames Netz mit der Sandbox (keine IP, kein Port, keine Route). Die
Verbindung geht nur in eine Richtung auf: NuOrb öffnet, die Sandbox nimmt an. Nur Standardbibliothek.
Aufruf (aus ssh_config): /opt/nuorb/venv/bin/python -I /opt/nuorb-sandbox/uds-relay.py /opt/nuorb-sandbox/sock/ssh.sock
"""
import os
import selectors
import socket
import stat
import sys

BUF = 65536


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: uds-relay.py <socket>", file=sys.stderr)
        return 2
    path = sys.argv[1]
    # Erst den Eintrag selbst öffnen (O_PATH|O_NOFOLLOW: ein Symlink wird nicht verfolgt), dann prüfen und über
    # /proc/self/fd verbinden. So kann die Sandbox zwischen Prüfung und Verbindung nichts austauschen (Review S11).
    try:
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    except OSError as e:
        print(f"uds-relay: {path}: {e.strerror}", file=sys.stderr)
        return 1
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if not stat.S_ISSOCK(os.fstat(fd).st_mode):   # kein Symlink, keine Datei: nur ein echter Socket
            print(f"uds-relay: {path} ist kein Socket", file=sys.stderr)
            return 1
        s.settimeout(10)
        s.connect(f"/proc/self/fd/{fd}")
    except OSError as e:
        print(f"uds-relay: Verbindung zu {path} fehlgeschlagen: {e}", file=sys.stderr)
        return 1
    finally:
        os.close(fd)
    s.settimeout(None)
    fin, fout = sys.stdin.fileno(), sys.stdout.fileno()
    sel = selectors.DefaultSelector()
    sel.register(fin, selectors.EVENT_READ, "stdin")
    sel.register(s, selectors.EVENT_READ, "sock")
    try:
        while True:
            for key, _ in sel.select():
                if key.data == "stdin":
                    data = os.read(fin, BUF)
                    if not data:            # ssh hat geschlossen: Schreibseite zu, Antwort noch lesen
                        sel.unregister(fin)
                        s.shutdown(socket.SHUT_WR)
                        continue
                    s.sendall(data)
                else:
                    data = s.recv(BUF)
                    if not data:
                        return 0
                    write_all(fout, data)
    except (BrokenPipeError, ConnectionResetError):
        return 0
    finally:
        s.close()


if __name__ == "__main__":
    sys.exit(main())
