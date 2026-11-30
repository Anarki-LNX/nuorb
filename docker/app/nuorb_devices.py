#!/usr/bin/env python3
"""NuOrb-Server (Docker): Speicher der gekoppelten Geräte (config/devices.json), Widerruf und Token-Rotation.

Format (abwärtskompatibel: v0.7.x liest und erhält die Zusatzfelder):
  {"d_<hex>": {"name", "platform", "token": sha256, "created", "last_seen", "ip", "coding"?,
               "proof"?: sha256 des Rotationsnachweises,
               "rotation"?: {"request_id", "next": sha256, "proof": sha256, "started", "until"},   # offen
               "rotated"?: {"request_id", "at"},                                                  # letzte bestätigte
               "rotation_starts"?: [Sekunden, …]},                                                # Grenze je 24 h
   "_revoked": {"<sha256 eines widerrufenen Tokens>": {"id", "at"}}}
Schlüssel mit "_" sind nie Geräte. Unbekannte bleiben beim Schreiben erhalten. Nie gespeichert: Tokens oder Nachweise
im Klartext.

Regeln:
  * Fehlt die Datei oder ist sie kaputt, unlesbar, verlinkt, fremd oder zu groß: StoreError. Nie „leer“, nie „erlaubt“.
  * Ersteinrichtung: weder devices.json noch die Sperrdatei devices.json.lock. Die Sperrdatei entsteht erst, wenn es
    eine Geräteliste gibt (auch bei v0.7.x: add_device legte sie direkt vor dem ersten Schreiben an) und wird nie
    gelöscht. Sperrdatei ohne Liste heißt also: verloren. Den Ordner kann nur nuorb ändern (2750), hermes nicht.
    Auch im Zustand „Ersteinrichtung“ ist kein Gerät gekoppelt, und koppeln geht nur mit einem Code aus dem Panel.
  * Ein Widerruf steht in derselben Datei wie die Geräte, also in einem Schritt, und gewinnt beim Prüfen immer, auch
    wenn das Gerät (z. B. durch eine alte Version) wieder in der Liste stünde. Er wird nie verdrängt: Wird der Platz
    knapp (MAX_SLOTS), gibt es keine neuen Kopplungen mehr, der Platz für den Widerruf aller Geräte bleibt reserviert.

Werkzeug für den Notfall, als nuorb im Container (nie automatisch):
  docker exec -u nuorb nuorb /opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_devices.py status
  … reset --confirm                           nur wenn die Liste verloren oder kaputt ist: alte Datei beiseitelegen,
                                              leere Liste anlegen, alle Geräte neu koppeln
  … unlock --confirm                          nach einem gescheiterten Widerruf (status: locked): alle Geräte
                                              widerrufen, dann die Sperre aufheben, alle neu koppeln. Ohne
                                              gesetzte Sperre: Fehler, nichts wird geändert
  … prune --older-than-days 365 --confirm    alte Widerrufe vergessen (diese Tokens bleiben ungültig, melden dann
                                              aber wieder nur pairing_required)
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import datetime as dt
import errno
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

REVOKED = "_revoked"
MAX_BYTES = 1 << 20          # größer: nicht lesen, nicht schreiben
MAX_SLOTS = 1024             # Widerrufe + 2 je Gerät (aktuelles und neues Token): danach keine neuen Kopplungen
MAX_TOKEN = 200              # längere Tokens gibt es nicht
ROTATION_GRACE = 600         # so lange gilt das alte Token nach dem Start höchstens weiter (Sekunden)
ROTATION_PER_DAY = 5         # gestartete Rotationen je Gerät in 24 h
CLOCK_SLACK = 60             # kleine Uhrkorrekturen rückwärts; mehr beendet die Übergangszeit
LOCK_TIMEOUT = 5.0           # so lange wartet jeder auf die Sperre, danach StoreError busy
REVOKE_TIMEOUT = 10.0        # so lange darf ein Widerruf insgesamt dauern, danach werden alle Geräte gesperrt
CLOSE_TIMEOUT = 5.0          # so lange darf dieses Sperren dauern
STOP_COMMAND = "docker exec nuorb /command/s6-svc -d /run/service/nuorb-ui"
UNLOCK_COMMAND = "docker exec -u nuorb nuorb /opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_devices.py unlock --confirm"

HEX64 = re.compile(r"[0-9a-f]{64}")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{22,64}")
# 32 Zufallsbytes als base64url ohne „=“: 43 Zeichen, die letzten zwei Bits sind 0
SECRET_RE = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")


class StoreError(Exception):
    """Geräteliste nicht verwendbar (reason: missing, unreadable, unsafe, too_large, invalid, busy: Sperre belegt,
    locked: alle Geräte gesperrt, not_locked: Freigabe ohne Sperre abgelehnt)."""

    def __init__(self, reason: str):
        super().__init__(f"devices.json: {reason}")
        self.reason = reason


class RevokeFailed(StoreError):
    """Nicht sicher widerrufen. closed: Alle Geräte sind sicher gesperrt. Sonst kann das Gerät noch Zugriff haben."""

    def __init__(self, closed: bool, why: str):
        super().__init__("revoke_failed")
        self.closed, self.why = closed, why

    def __str__(self) -> str:
        return f"device not safely revoked ({self.why}), " + (
            "all devices locked" if self.closed else
            f"IT MAY STILL HAVE ACCESS, stop the interface now: {STOP_COMMAND}")


class StoreFull(Exception):
    """Kein Platz für weitere Kopplungen (MAX_SLOTS)."""


class RotationError(Exception):
    """Rotation abgelehnt: HTTP-Status und Code für die App."""

    def __init__(self, status: int, code: str, **extra: Any):
        super().__init__(code)
        self.status, self.code, self.extra = status, code, extra


class Auth(NamedTuple):
    """state: ok · none (kein Token) · unknown · revoked · pending (neues, unbestätigtes Token) · expired (altes Token
    nach der Übergangszeit einer offenen Rotation). device nur bei ok, pending und expired."""
    state: str
    device: str | None = None


def sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", "surrogatepass")).hexdigest()


def same(a: object, b: str) -> bool:
    """Zeitkonstant, auch mit fremden Zeichen in der Datei."""
    return hmac.compare_digest(str(a or "").encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def strong_secret(s: object) -> bool:
    """Feste Regeln für Tokens und Nachweise vom Gerät: 32 Bytes als base64url, nicht offensichtlich schwach. Ob sie
    wirklich zufällig sind, kann der Server nicht prüfen (16 verschiedene Zeichen hat echter Zufall praktisch immer)."""
    return isinstance(s, str) and SECRET_RE.fullmatch(s) is not None and len(set(s)) >= 16


# ------------------------------------------------------------------ Datei
def _lock_path(p: Path) -> Path:
    return p.with_name(p.name + ".lock")


def _exists(p: Path) -> bool:
    try:
        os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StoreError("unreadable") from exc
    return True


@contextlib.contextmanager
def _flock(lock: Path, *, locked: bool = False):
    """Sperre mit Frist (LOCK_TIMEOUT, danach StoreError busy). locked=True geht auch, wenn alle Geräte gesperrt sind:
    Die Datei ist dann nur lesbar, für flock genügt das."""
    try:
        try:
            fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
        except PermissionError:
            if not locked:
                raise
            fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise StoreError("unreadable") from exc
    try:
        end = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise StoreError("busy") from None
                time.sleep(0.02)
            except OSError as exc:
                raise StoreError("unreadable") from exc
        yield
    finally:
        os.close(fd)   # gibt die Sperre frei


def _used(p: Path, *, locked: bool = False) -> bool:
    """Gibt es die Sperrdatei, also schon eine Geräteliste? Ohne Schreibrecht für den Besitzer sind alle Geräte
    gesperrt (lock_all): StoreError locked, außer mit locked=True."""
    try:
        st = os.lstat(_lock_path(p))
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StoreError("unreadable") from exc
    if not locked and not st.st_mode & stat.S_IWUSR:
        raise StoreError("locked")
    return True


def bounded(timeout: float, fn: Callable[..., Any], *args: Any) -> Any:
    """fn in einem eigenen Thread, höchstens timeout Sekunden warten (sonst TimeoutError)."""
    f: concurrent.futures.Future = concurrent.futures.Future()

    def run() -> None:
        try:
            f.set_result(fn(*args))
        except BaseException as exc:   # noqa: BLE001  geht an den Aufrufer
            f.set_exception(exc)
    threading.Thread(target=run, name="devices-bounded", daemon=True).start()
    return f.result(timeout)


# Eigene kleine Pools: Wartet oder hängt ein Zugriff auf die Geräteliste, steht weder die Ereignisschleife noch der
# gemeinsame Thread-Vorrat. Wer keinen Platz bekommt, läuft in die Frist (503). Widerrufe haben einen eigenen Pool, damit
# sie nicht hinter anderem Zugriff warten. Hängen mehr Widerrufe, als der Pool Threads hat (4), warten die übrigen in
# dessen Schlange und laufen danach zu Ende, auch wenn ihre Anfrage inzwischen abgebrochen wurde (run_to_completion).
POOL = concurrent.futures.ThreadPoolExecutor(8, "devices")
REVOKE_POOL = concurrent.futures.ThreadPoolExecutor(4, "devices-revoke")


async def in_thread(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(POOL, fn, *args), LOCK_TIMEOUT + 2)
    except asyncio.TimeoutError:
        raise StoreError("busy") from None


_RUNNING: set[asyncio.Future] = set()   # starke Verweise auf angenommene Aufträge, bis sie fertig sind


def _taken_over(fut: asyncio.Future) -> None:
    _RUNNING.discard(fut)
    if not fut.cancelled():
        fut.exception()   # abgeholt: kein „exception was never retrieved“, wenn niemand mehr wartet


async def run_to_completion(pool: concurrent.futures.Executor, fn: Callable[..., Any], *args: Any) -> Any:
    """fn im pool ausführen. Der Auftrag ist mit der Annahme verbindlich: Wird der wartende Task abgebrochen (Anfrage
    beendet), läuft er trotzdem zu Ende, auch wenn er noch in der Schlange wartet. Sonst fiele ein Widerruf, der hinter
    hängenden steht, einfach heraus. Ergebnis oder Fehler eines Auftrags, auf den keiner mehr wartet, werden
    verworfen (keine Meldung „never retrieved“). Fristen und Sperren regelt fn selbst, hier ändert sich daran nichts. Grenze: Was beim Beenden des Dienstes noch in der Schlange
    wartet, läuft nur, solange der Prozess lebt (ein normales Ende arbeitet die Schlange ab, ein Abschuss nicht)."""
    fut = asyncio.wrap_future(pool.submit(fn, *args))
    _RUNNING.add(fut)
    fut.add_done_callback(_taken_over)
    return await asyncio.shield(fut)


async def revoke_in_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """Für revoke und unlock_all. revoke hat eigene Fristen (REVOKE_TIMEOUT, CLOSE_TIMEOUT) und muss zu Ende laufen."""
    return await run_to_completion(REVOKE_POOL, fn, *args)


def _sync(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):   # manche Dateisysteme kennen kein fsync auf Ordner
            raise


def _sync_dir(p: Path) -> None:
    dfd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        _sync(dfd)
    finally:
        os.close(dfd)


def _lock_all(p: Path) -> None:
    lock = _lock_path(p)
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        if not _exists(p):   # sonst sähe die Ersteinrichtung danach wie eine verlorene Liste aus
            raise
        fd = os.open(lock, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o400)
        _sync_dir(p)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            raise OSError(errno.EPERM, "lock file not usable")
        os.fchmod(fd, 0o400)
        _sync(fd)
    finally:
        os.close(fd)
    now = os.lstat(lock)
    if (now.st_dev, now.st_ino) != (st.st_dev, st.st_ino) or now.st_mode & stat.S_IWUSR:
        raise OSError(errno.EIO, "lock file was replaced")


def lock_all(p: Path) -> bool:
    """Alle Geräte sperren (503), ohne auf die Sperre zu warten und ohne Platz für neue Daten. Gilt auch nach einem
    Neustart. devices.json selbst taugt dafür nicht: Ein hängender Schreiber würde es später offen ersetzen. Die
    Sperrdatei ersetzt niemand. True nur, wenn es gesichert und geprüft ist."""
    try:
        bounded(CLOSE_TIMEOUT, _lock_all, p)
        return True
    except Exception as exc:   # noqa: BLE001  jeder Fehler heißt: nicht sicher gesperrt
        print(f"[devices] not locked ({exc.__class__.__name__})", file=sys.stderr, flush=True)
        return False


def _read(p: Path) -> bytes | None:
    """Inhalt oder None (Datei fehlt). Alles andere: StoreError. Nie Symlinks, FIFOs, Hardlinks oder fremde Dateien."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreError("unsafe" if exc.errno == errno.ELOOP else "unreadable") from exc
    try:
        st, parent = os.fstat(fd), os.stat(p.parent)
        # nlink 0: zwischen open und fstat wurde eine neue Fassung daruebergelegt, der alte Stand ist trotzdem ganz
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1 or st.st_mode & 0o022 \
                or st.st_uid not in (os.geteuid(), parent.st_uid):
            raise StoreError("unsafe")
        if st.st_size > MAX_BYTES:
            raise StoreError("too_large")
        data = b""
        while len(data) <= MAX_BYTES and (chunk := os.read(fd, MAX_BYTES + 1 - len(data))):
            data += chunk
    except OSError as exc:
        raise StoreError("unreadable") from exc
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES:
        raise StoreError("too_large")
    return data


def _epoch(x: object) -> bool:
    return type(x) is int and 0 <= x < 1 << 36


def _unique(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):   # der zweite Eintrag würde den ersten still ersetzen, z. B. die Widerrufsliste
        raise ValueError("duplicate key")
    return out


def _check(data: Any) -> dict:
    """Nur die Form, die jede Version seit der ersten geschrieben hat. Alles andere ist kaputt, nicht „weniger Geräte“."""
    if not isinstance(data, dict):
        raise StoreError("invalid")
    for key, v in data.items():
        if key == REVOKED:
            ok = isinstance(v, dict) and all(HEX64.fullmatch(h) and isinstance(x, dict) for h, x in v.items())
        elif key.startswith("_"):
            continue
        else:
            ok = isinstance(v, dict) and isinstance(v.get("token"), str) and v["token"] != ""
            rot = v.get("rotation") if ok else None
            if ok and "rotation" in v:
                ok = isinstance(rot, dict) and all(isinstance(rot.get(k), str) and HEX64.fullmatch(rot[k]) for k in ("next", "proof")) \
                    and isinstance(rot.get("request_id"), str) and all(_epoch(rot.get(k)) for k in ("started", "until"))
            if ok and "proof" in v:   # ein kaputter Nachweis darf nie als „kein Nachweis nötig“ gelten
                ok = isinstance(v["proof"], str) and HEX64.fullmatch(v["proof"]) is not None
            if ok and "rotated" in v:
                ok = isinstance(v["rotated"], dict)
            if ok and "rotation_starts" in v:
                ok = isinstance(v["rotation_starts"], list) and all(_epoch(t) for t in v["rotation_starts"])
        if not ok:
            raise StoreError("invalid")
    return data


def load(p: Path, *, locked: bool = False) -> dict | None:
    """Ganze Datei oder None (Ersteinrichtung: es gab noch nie eine Geräteliste). Sonst StoreError. locked=True liest
    auch, wenn alle Geräte gesperrt sind (nur für Widerruf, Freigabe, Notfallwerkzeug)."""
    # Reihenfolge: erst die Spur, dann die Datei. Die Datei entsteht vor der Sperrdatei, darum kann eine gleichzeitige
    # erste Kopplung hier nie wie eine verlorene Datei aussehen.
    used = _used(p, locked=locked)
    raw = _read(p)
    if raw is None:
        if used:
            raise StoreError("missing")
        return None
    try:
        return _check(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
    except (ValueError, RecursionError) as exc:
        raise StoreError("invalid") from exc


def _write(p: Path, data: dict) -> None:
    """Atomar und dauerhaft: Zwischendatei (O_EXCL, 0600), fsync, umbenennen, fsync des Ordners."""
    raw = json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise StoreFull("devices.json")
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(8)}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    with contextlib.suppress(OSError):   # umbenannt ist es schon; manche Dateisysteme kennen kein fsync auf Ordner
        dfd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


def _bootstrap(p: Path) -> None:
    """Erste Geräteliste anlegen, leer und vor der Sperrdatei (siehe load). Scheitert das (z. B. Platte voll), bleibt
    es bei der Ersteinrichtung. Eigene Sperre, weil devices.json.lock als Spur gilt."""
    p.parent.mkdir(parents=True, exist_ok=True)
    with _flock(p.with_name(f".{p.name}.init")):
        if load(p) is None:
            _write(p, {})


def _change(p: Path, fn: Callable[[dict], Any], *, create: bool = False, locked: bool = False) -> Any:
    """Lesen, fn(data) und Schreiben unter der gemeinsamen Sperre. fn gibt (schreiben?, Ergebnis) zurück.
    None, wenn es noch nie eine Geräteliste gab (ohne create)."""
    if load(p, locked=locked) is None:
        if not create:
            return None
        _bootstrap(p)
    with _flock(_lock_path(p), locked=locked):
        data = load(p, locked=locked)
        if data is None:
            raise StoreError("missing")
        write, result = fn(data)
        if write:
            _write(p, data)
        return result


# ------------------------------------------------------------------ Geräte
def devices(p: Path) -> dict[str, dict]:
    """Nur die Geräte, ohne die Widerrufe."""
    return {k: v for k, v in (load(p) or {}).items() if not k.startswith("_")}


def _room(data: dict) -> bool:
    n = sum(1 for k in data if not k.startswith("_"))
    return len(data.get(REVOKED, {})) + 2 * (n + 1) <= MAX_SLOTS


def check_room(p: Path) -> None:
    """Vor dem Einlösen eines Codes: Ist die Liste verwendbar und noch Platz? Sonst StoreError oder StoreFull."""
    if not _room(load(p) or {}):
        raise StoreFull("devices.json")


def add(p: Path, entry: dict) -> tuple[str, str]:
    """Neues Gerät. Gibt (Geräte-ID, Token) zurück, gespeichert wird nur der Hash."""
    token, did = secrets.token_urlsafe(32), "d_" + secrets.token_hex(6)

    def fn(data: dict):
        if not _room(data) or did in data:
            raise StoreFull("devices.json")
        data[did] = {**entry, "token": sha(token)}
        return True, None
    _change(p, fn, create=True)
    return did, token


def old_token_valid(v: dict, now: float) -> bool:
    """Altes Token während einer offenen Rotation: nur in der festen Übergangszeit."""
    rot = v.get("rotation")
    return rot is None or rot["started"] - CLOCK_SLACK <= now < min(rot["until"], rot["started"] + ROTATION_GRACE)


def _match(data: dict, h: str, now: float) -> Auth:
    """Alle Einträge ohne vorzeitiges Ende und zeitkonstant vergleichen. Ein Widerruf gewinnt immer."""
    revoked, hit = False, Auth("unknown")
    for r in data.get(REVOKED, {}):
        revoked |= same(r, h)
    for did, v in data.items():
        if did.startswith("_"):
            continue
        if same((v.get("rotation") or {}).get("next"), h):
            hit = Auth("pending", did)
        if same(v["token"], h):
            hit = Auth("ok" if old_token_valid(v, now) else "expired", did)
    return Auth("revoked") if revoked else hit


def check(p: Path, token: str, now: float | None = None) -> Auth:
    if not token:
        load(p)   # auch ohne Token: kaputte Liste heißt nie „nicht gekoppelt“
        return Auth("none")
    if len(token) > MAX_TOKEN:
        load(p)
        return Auth("unknown")
    return _match(load(p) or {}, sha(token), time.time() if now is None else now)


def touch(p: Path, token: str, ip: str) -> Auth:
    """„Zuletzt gesehen“ nachführen. Unter der Sperre noch einmal prüfen: Widerruf und Rotation gewinnen, dann wird
    nichts geschrieben. Kann nur das Schreiben nicht (Platte voll), gilt das frische Prüfergebnis."""
    found: list[Auth] = []

    def fn(data: dict):
        found.append(_match(data, sha(token), time.time()))
        a = found[0]
        if a.state == "ok" and a.device:
            data[a.device]["last_seen"], data[a.device]["ip"] = now_iso(), ip
        return a.state == "ok", None
    try:
        _change(p, fn)
    except (OSError, StoreFull) as exc:
        print(f"[devices] last_seen not written ({exc.__class__.__name__})", file=sys.stderr, flush=True)
    return found[0] if found else Auth("unknown")


def _remove(data: dict, did: str) -> bool:
    v = data.pop(did, None)
    if v is None:
        return False
    rev = data.setdefault(REVOKED, {})
    for h in (v["token"], (v.get("rotation") or {}).get("next")):
        if isinstance(h, str) and HEX64.fullmatch(h):
            rev[h] = {"id": did, "at": now_iso()}
    return True


def _revoke(p: Path, did: str) -> bool:
    def fn(data: dict):
        found = _remove(data, did)
        return found, found
    found = bool(_change(p, fn, locked=True))
    if found:
        _sync_dir(p)   # _write übergeht diesen Fehler, hier zählt er
    return found


def revoke(p: Path, did: str) -> bool:
    """Gerät entfernen und alle seine Tokens (aktuelles und neues einer offenen Rotation) dauerhaft als widerrufen
    merken, in einem Schritt. Braucht nie einen freien Eintrag (siehe _room). Gelingt es nicht sicher (Platte voll,
    Sperre belegt, Zugriff hängt), werden alle Geräte gesperrt und RevokeFailed ausgelöst. Ist die Liste selbst nicht
    verwendbar, bekommen ohnehin alle Geräte 503: dann StoreError wie bisher."""
    if did.startswith("_"):
        return False
    try:
        return bool(bounded(REVOKE_TIMEOUT, _revoke, p, did))
    except BaseException as exc:   # noqa: BLE001  danach darf das Gerät keinen Zugriff mehr haben
        if isinstance(exc, StoreError) and exc.reason != "busy":
            try:
                load(p, locked=True)
            except StoreError:
                raise exc from None
        why = exc.reason if isinstance(exc, StoreError) else exc.__class__.__name__
        raise RevokeFailed(lock_all(p), why) from None


def _require_locked(p: Path) -> None:
    """Nur bei echtem „alle Geräte gesperrt“ (Sperrdatei ohne Schreibrecht des Besitzers) geht es weiter. Fehlt die Sperrdatei
    (Ersteinrichtung) oder ist sie offen (gesunde Liste), StoreError not_locked. Legt nichts an und öffnet nichts."""
    try:
        _used(p)
    except StoreError as exc:
        if exc.reason == "locked":
            return
        raise
    raise StoreError("not_locked")


def unlock_all(p: Path) -> int:
    """Nach lock_all: alle Geräte widerrufen und erst danach die Sperre aufheben, beides unter derselben Sperre.
    Welcher Widerruf gescheitert war, lässt sich bei voller Platte nicht festhalten. Gibt die Zahl der Geräte zurück.
    Nur bei gesetzter Sperre, geprüft vor dem Öffnen der Sperrdatei und noch einmal unter der Sperre (Review C2):
    sonst entstünde bei der Ersteinrichtung eine Spur (danach „verloren“), und bei einer gesunden Liste würden alle
    Geräte widerrufen."""
    _require_locked(p)
    with _flock(_lock_path(p), locked=True):
        _require_locked(p)
        data = load(p, locked=True)
        if data is None:
            raise StoreError("missing")
        gone = [k for k in data if not k.startswith("_")]
        for did in gone:
            _remove(data, did)
        _write(p, data)
        _sync_dir(p)
        if any(not k.startswith("_") for k in load(p, locked=True) or {}):
            raise StoreError("invalid")
        fd = os.open(_lock_path(p), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
                raise StoreError("unsafe")
            os.fchmod(fd, 0o600)
            _sync(fd)
        finally:
            os.close(fd)
        return len(gone)


def set_coding(p: Path, did: str, on: bool) -> bool:
    def fn(data: dict):
        if did.startswith("_") or did not in data:
            return False, False
        if on:
            data[did]["coding"] = True
        else:
            data[did].pop("coding", None)
        return True, True
    return bool(_change(p, fn))


# ------------------------------------------------------------------ Token-Rotation (nur vom Gerät ausgelöst)
def rotation_start(p: Path, token: str, request_id: object, new_token: object, next_proof: object,
                   proof: object = None, now: float | None = None) -> dict:
    """Schritt 1, mit dem alten Token. Das Gerät schlägt das neue Token vor (vorher dort sicher gespeichert), der Server
    merkt sich nur den Hash und gibt nie ein Token aus. Damit ist die Anfrage beliebig wiederholbar: gleiche
    request_id mit gleichem Inhalt ergibt dieselbe Antwort, die Frist verlängert sich nie. Eine andere Anfrage kann eine
    offene nicht ersetzen. Hat das Gerät einen Nachweis hinterlegt (bei der Kopplung oder der letzten Rotation), ist er
    Pflicht: Wer nur das Token kennt, kann dann nicht rotieren."""
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id) or not strong_secret(new_token) \
            or not isinstance(next_proof, str) or not HEX64.fullmatch(next_proof) \
            or (proof is not None and not strong_secret(proof)):
        raise RotationError(400, "rotation_invalid")
    t = time.time() if now is None else now
    h, nxt = sha(token), sha(str(new_token))

    def fn(data: dict):
        a = _match(data, h, t)
        if a.state != "ok" or a.device is None:
            raise RotationError(401, a.state)
        v = data[a.device]
        done, rot = v.get("rotated") or {}, v.get("rotation")
        if rot is None and same(done.get("request_id"), request_id) and same(v["token"], nxt):
            return False, {"state": "active", "request_id": request_id, "device_id": a.device, "replayed": True}
        if v.get("proof") is not None and (proof is None or not same(v["proof"], sha(str(proof)))):
            raise RotationError(403, "rotation_proof_required")

        def pending(r: dict, replayed: bool) -> dict:
            return {"state": "pending", "request_id": request_id, "device_id": a.device, "replayed": replayed,
                    "old_token_valid_until": r["until"], "expires_in": max(0, int(r["until"] - t))}
        if rot is not None:
            if not same(rot["request_id"], request_id):
                raise RotationError(409, "rotation_pending", retry_after=max(1, int(rot["until"] - t)))
            if not same(rot["next"], nxt) or not same(rot["proof"], next_proof):
                raise RotationError(409, "rotation_conflict")
            return False, pending(rot, True)
        # Neues Token, alter und neuer Nachweis müssen verschieden sein, und das Token darf nirgends schon bekannt sein.
        if next_proof in (nxt, h, v.get("proof")) or _match(data, nxt, t).state != "unknown" \
                or same(done.get("request_id"), request_id):
            raise RotationError(409, "rotation_conflict")
        starts = [x for x in v.get("rotation_starts", []) if t - 86400 < x <= t + CLOCK_SLACK]
        if len(starts) >= ROTATION_PER_DAY:
            raise RotationError(429, "rotation_limit", retry_after=max(1, int(min(starts) + 86400 - t)))
        v["rotation_starts"] = [*starts, int(t)]
        rot = {"request_id": request_id, "next": nxt, "proof": next_proof, "started": int(t), "until": int(t) + ROTATION_GRACE}
        v["rotation"] = rot
        return True, pending(rot, False)
    out = _change(p, fn)
    if out is None:
        raise RotationError(401, "unknown")
    return out


def rotation_confirm(p: Path, token: str, request_id: object, now: float | None = None) -> dict:
    """Schritt 2, mit dem neuen Token (Besitznachweis). Ab hier gilt nur noch das neue, das alte sofort nicht mehr.
    Wiederholbar, auch lange nach der Übergangszeit. "changed" ist nur beim ersten Mal True."""
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise RotationError(400, "rotation_invalid")
    t = time.time() if now is None else now
    h = sha(token)

    def fn(data: dict):
        a = _match(data, h, t)
        out = {"state": "active", "request_id": request_id, "device_id": a.device}
        if a.device is None or a.state not in ("ok", "pending"):
            raise RotationError(401, a.state)
        v = data[a.device]
        if a.state == "ok":
            if v.get("rotation") is None and same((v.get("rotated") or {}).get("request_id"), request_id):
                return False, {**out, "replayed": True}
            raise RotationError(409, "rotation_conflict")
        rot = v["rotation"]
        if not same(rot["request_id"], request_id):
            raise RotationError(409, "rotation_conflict")
        v["token"], v["proof"] = rot["next"], rot["proof"]
        v["rotated"] = {"request_id": request_id, "at": now_iso()}
        del v["rotation"]
        return True, {**out, "replayed": False}
    out = _change(p, fn)
    if out is None:
        raise RotationError(401, "unknown")
    return out


def rotation_view(v: dict) -> dict:
    """Für das Panel: Zeitpunkte, nie Hashes oder request_id."""
    rot = v.get("rotation")
    return {"rotated_at": (v.get("rotated") or {}).get("at"),
            "rotation_started": dt.datetime.fromtimestamp(rot["started"]).astimezone().isoformat(timespec="seconds") if rot else None}


def audit_line(log: Path, did: str, what: str) -> None:
    """Eine Zeile im Audit-Log des Panels (gleiches Format wie audit() in server.py), auch wenn das Panel gerade nicht
    läuft. did und what kommen nur vom Server (feste Form). Ein Schreiben mit O_APPEND, nie über einen Symlink."""
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("audit.log is not a regular file")
        os.write(fd, f"{now_iso()}\tdevice:{did}\t{what}\n".encode())
    finally:
        os.close(fd)


# ------------------------------------------------------------------ Werkzeug für den Notfall
def reset_broken(p: Path) -> str:
    """Verlorene oder kaputte Liste ersetzen. Eine lesbare Liste wird nie angefasst. Nichts wird gelöscht.
    Gibt den Namen der beiseitegelegten Datei zurück (leer, wenn sie fehlte)."""
    def broken() -> None:
        try:
            load(p, locked=True)   # „alle Geräte gesperrt“ ist nicht kaputt, dafür gibt es unlock
        except StoreError:
            return
        raise ValueError("devices.json is readable (or no device has ever been paired), nothing to reset")
    broken()   # vor der Sperre: sie darf bei der Ersteinrichtung nicht entstehen
    with _flock(_lock_path(p), locked=True):   # eine gesetzte Sperre bleibt auch nach dem Zurücksetzen
        broken()
        aside = ""
        if _exists(p):
            aside = f"{p.name}.broken-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
            os.rename(p, p.with_name(aside))   # ein Symlink wird selbst umbenannt, nicht sein Ziel
        _write(p, {})
        return aside


def prune(p: Path, days: int, now: float | None = None) -> int:
    """Widerrufe vergessen, die älter als days sind. Einträge mit unlesbarer Zeit und Tokens, die ein Gerät noch
    verwendet, bleiben."""
    limit = (time.time() if now is None else now) - days * 86400

    def old(x: dict) -> bool:
        try:
            return dt.datetime.fromisoformat(str(x.get("at"))).timestamp() < limit
        except (ValueError, OverflowError, OSError):
            return False

    def fn(data: dict):
        used = {h for k, v in data.items() if not k.startswith("_")
                for h in (v["token"], (v.get("rotation") or {}).get("next"))}
        rev = data.get(REVOKED, {})
        gone = [h for h, x in rev.items() if h not in used and old(x)]
        for h in gone:
            del rev[h]
        return bool(gone), len(gone)
    return _change(p, fn) or 0


def default_path() -> Path:
    root = Path(os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state"))
    return Path(os.environ.get("NUORB_STATE", root / "nuorb")) / "config/devices.json"


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="NuOrb device list (emergency tool, run as nuorb)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("reset").add_argument("--confirm", action="store_true")
    sub.add_parser("unlock").add_argument("--confirm", action="store_true")
    pr = sub.add_parser("prune")
    pr.add_argument("--older-than-days", type=int, required=True)
    pr.add_argument("--confirm", action="store_true")
    a = ap.parse_args(argv)
    p = default_path()
    try:
        if a.cmd != "status":
            if os.stat(p.parent).st_uid != os.geteuid():   # sonst gehörte die neue Datei root, und nuorb läse sie nicht
                print("Run this as the owner of the config folder (docker exec -u nuorb …).", file=sys.stderr)
                return 2
            if not a.confirm:
                print("Nothing changed. Add --confirm.", file=sys.stderr)
                return 2
        if a.cmd == "reset":
            aside = reset_broken(p)
            print(f"New empty device list. {'Old file kept as ' + aside + '. ' if aside else ''}Pair all devices again.")
        elif a.cmd == "unlock":
            print(f"{unlock_all(p)} devices revoked, devices can connect again. Pair all devices again.")
        elif a.cmd == "prune":
            if not 30 <= a.older_than_days <= 36500:
                print("--older-than-days: 30 to 36500", file=sys.stderr)
                return 2
            print(f"{prune(p, a.older_than_days)} revocations removed.")
        else:
            data = load(p)
            if data is None:
                print("ok: no device has ever been paired")
            else:
                rev = len(data.get(REVOKED, {}))
                n = sum(1 for k in data if not k.startswith("_"))
                print(f"ok: {n} devices, {rev} revocations, {rev + 2 * n} of {MAX_SLOTS} slots used")
        return 0
    except StoreError as exc:
        if exc.reason == "not_locked":
            print("ERROR: the devices are not locked (no failed revocation). Nothing changed.", file=sys.stderr)
            return 1
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, StoreFull) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
