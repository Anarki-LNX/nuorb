"""Netzsperre für Tests mit echten Verbindungen: nur Loopback und Unix-Sockets, keine Namensauflösung nach außen.

Review Welle 3d: Ein Test, der sich auf einen Umgebungsproxy verließ, ging nach der Korrektur direkt ins Internet. Mit
dieser Sperre scheitert so ein Versuch sofort. Sie gilt nur in diesem Prozess, nicht in gestarteten Programmen."""
from __future__ import annotations

import contextlib
import ipaddress
import sys

_aktiv = [0]
_eingebaut = [False]


def _erlaubt(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:
        return False


def _haken(ereignis: str, args: tuple) -> None:
    if not _aktiv[0]:
        return
    if ereignis in ("socket.connect", "socket.sendto"):
        ziel = args[-1]
        if isinstance(ziel, tuple) and ziel and isinstance(ziel[0], (str, bytes)) and not _erlaubt(ziel[0]):
            raise PermissionError(f"Netzsperre im Test: {ziel[0]!r}")
    elif ereignis in ("socket.getaddrinfo", "socket.gethostbyname") and not _erlaubt(args[0]):
        raise PermissionError(f"Netzsperre im Test: Auflösung von {args[0]!r}")


@contextlib.contextmanager
def nur_loopback():
    if not _eingebaut[0]:
        _eingebaut[0] = True
        sys.addaudithook(_haken)   # lässt sich nicht entfernen, darum nur mit _aktiv wirksam
    _aktiv[0] += 1
    try:
        yield
    finally:
        _aktiv[0] -= 1
