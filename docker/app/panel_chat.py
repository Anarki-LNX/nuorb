#!/usr/bin/env python3
"""NuOrb-Server (Docker): Orb im Admin-Panel (M21), Weiterleitung an die Sprachoberfläche.

Das Panel bekommt keine eigene Chat- oder Sprachlogik. Es ruft für den angemeldeten Admin genau die unten genannten
Routen der Oberfläche im selben Container auf (Loopback, volles internes Token, wie bisher schon beim Probehören).
Persona, Sitzungen, Modellwahl, Werkzeuge mit Policy, Spracherkennung und Stimme bleiben dort.

Was die Trennung von Panel (8444) und Oberfläche (8443) erhält:
  * Die Oberfläche erfährt nichts von der Admin-Sitzung: kein Cookie, kein Kopf und kein Feld des Browsers geht weiter.
    Jeder Aufruf wird hier neu gebaut, nur mit geprüften Feldern.
  * Pfade sind fest. Aus der Anfrage kommt nur eine Run-ID, und die nur mit gültigem Beleg (siehe unten).
  * Antworten werden auf bekannte Felder verkürzt. Kopfzeilen der Oberfläche, Cookies und das Token kommen nie zurück.
  * Ziel nur 127.0.0.1 oder ::1, TLS wie bei ui_tasks (Heim-CA oder gepinntes Zertifikat), kein Umgebungsproxy,
    keine Weiterleitungen.
  * Anmeldung, CSRF (Kopf X-NuOrb, Origin), CSP und SameSite prüft und setzt die Middleware des Panels unverändert.
    Die Anmeldung wird hier noch einmal geprüft, beim Ereignisstrom alle paar Sekunden.

Belege (HMAC, ohne Speicher): Nur die Admin-Sitzung, die einen Lauf gestartet hat, darf ihn lesen, stoppen oder
fortsetzen. Läufe der App, anderer Anmeldungen und der Aufgabenverwaltung sind hier nicht erreichbar, Aufgaben laufen nur über
/api/tasks. Eine Freigabe braucht zusätzlich den Beleg aus genau dem Ereignis approval.request, das diese Sitzung
bekommen hat. Der Schlüssel dafür ist aus dem internen Token abgeleitet, Stopp klappt so auch nach einem Neustart des Panels.

  GET  /api/orb/status, /api/orb/cards
  POST /api/orb/ask                  {text, session_id?, session_ticket?}
  GET  /api/orb/runs/{id}            (Kopf X-NuOrb-Ticket)
  GET  /api/orb/runs/{id}/events     (Kopf X-NuOrb-Ticket, Ereignisstrom)
  POST /api/orb/runs/{id}/stop       {ticket}
  POST /api/orb/runs/{id}/approval   {ticket, choice: once|deny, request_id, execution_generation, approval_ticket}
  POST /api/orb/tts                  {text}
  POST /api/orb/stt                  Aufnahme als Körper (audio/webm, audio/ogg, audio/mp4)

Sprache (Auftrag 010): Die Aufnahme wird hier geprüft, bevor sie die Spracherkennung erreicht. Anfang der Datei passend zum
angegebenen Format, Dekodieren mit genau diesem Format und nur über Pipes (ffmpeg ohne Datei- und Netzzugriff), höchstens
REC_S Sekunden, eine Aufnahme je Anmeldung und STT_PER_MIN je Minute. Weiter geht nur das dekodierte Signal als WAV. Nichts
davon wird gespeichert oder protokolliert, auch der erkannte Text nicht.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import re
import shutil
import struct
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from pathlib import Path
from typing import Any

import anyio
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect

import ui_tasks

RUN_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}")
SESSION_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._:-]{0,119}")
TICKET = re.compile(r"[0-9a-f]{64}")
TICKET_HEADER = "x-nuorb-ticket"

MAX_JSON = 32 << 10            # Körper der JSON-Anfragen
MAX_TEXT = 4000                # Zeichen je Nachricht
MAX_SPEAK = 600                # wie speakable() der Oberfläche
MAX_AUDIO_IN = 2 << 20         # Aufnahme (30 s Opus oder AAC brauchen höchstens etwa 1 MB)
REC_S = 32.0                   # längste Aufnahme. Der Browser hört nach 30 s auf.
RATE = 16000                   # dekodiert: 16 kHz, mono, 16 Bit, wie die Spracherkennung es braucht
MIN_S = 0.25                   # kürzer ist keine Sprache, dann gar nicht erst erkennen
DECODE_S = 15.0                # Zeit für ffmpeg
STT_PER_MIN = 20               # Aufnahmen je Anmeldung und Minute
MAX_AUDIO_OUT = 12 << 20       # WAV-Antwort der Sprachausgabe
MAX_ANSWER = 1 << 20           # JSON-Antworten der Oberfläche
MAX_LINE = 256 << 10           # eine Zeile im Ereignisstrom
MAX_STREAM = 16 << 20          # ganzer Ereignisstrom
MAX_STREAM_S = 3600.0
BODY_S = 30.0                  # Zeit zum Empfangen eines Anfragekörpers
TICK_S = 5.0                   # so oft prüft ein wartender Strom die Anmeldung
STREAMS_PER_SESSION, STREAMS_TOTAL, MEDIA_TOTAL = 2, 4, 4

AUDIO_IN = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a"}
# Format -> (Demuxer für ffmpeg, Prüfung des Dateianfangs). Erkannt wird nur, was zum angegebenen Format passt.
DEMUX: dict[str, tuple[str, Callable[[bytes], bool]]] = {
    "audio/webm": ("matroska", lambda b: b[:4] == b"\x1aE\xdf\xa3"),
    "audio/ogg": ("ogg", lambda b: b[:4] == b"OggS"),
    "audio/mp4": ("mov", lambda b: b[4:8] == b"ftyp"),
}
END_EVENTS = {"run.completed", "run.failed", "run.cancelled", "run.interrupted"}
# Ereignis -> Felder, die der Browser bekommt. approval.request geht bis auf den Schlüssel der Karte (pattern_key)
# vollständig durch (volle Anzeige), alles Unbekannte gar nicht. Gedankentexte (reasoning.available) werden nicht
# übertragen.
EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "run.queued": (), "reasoning.available": (), "approval.responded": ("request_id", "prompt_id"),
    "message.delta": ("delta",), "tool.started": ("tool", "preview", "tool_call_id"),
    "tool.completed": ("tool", "tool_call_id", "error"), "run.completed": ("output",), "run.failed": ("error",),
    "run.cancelled": (), "run.interrupted": (),
}
STATUS_FIELDS = ("brain_ok", "brain_mode", "brain_effective", "brain_model", "hermes", "stt", "tts", "mode")
PASS_STATUS = {400, 404, 409, 413, 422, 429, 503}   # nie 401/403: das hieße für die Seite „Admin abgemeldet“
PASS_CODES = {"no_brain", "voice_loading"}


class BridgeError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def _de(de: str, en: str) -> str:
    return de


class _Stream(StreamingResponse):
    """Schließt den Erzeuger immer sofort, auch wenn der Browser während des Sendens abbricht. Sonst bliebe die
    Verbindung zur Oberfläche offen, bis die Speicherbereinigung den Erzeuger findet."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()   # type: ignore[attr-defined]


class Bridge:
    """Aufrufe an die Oberfläche. verify ist eine Funktion: die Zertifikate entstehen erst nach dem Import."""

    def __init__(self, ui_url: Callable[[], str], token_file: Callable[[], Path | str], *, verify: Callable[[], Any] = lambda: True,
                 plain: Callable[[], bool] = lambda: False, transport: httpx.AsyncBaseTransport | None = None,
                 tr: Callable[[str, str], str] = _de):
        self.ui_url, self.token_file, self.verify, self.plain = ui_url, token_file, verify, plain
        self.transport, self.tr = transport, tr
        self.streams: dict[str, int] = {}
        self.media = 0
        self.hearing: set[str] = set()                 # Anmeldungen mit laufender Erkennung
        self.heard: dict[str, list[float]] = {}        # Zeitpunkte der Aufnahmen je Anmeldung (letzte Minute)

    # ---------------- Token und Belege
    def token(self) -> str:
        try:
            tok = Path(self.token_file()).read_text(encoding="ascii").strip()
        except (OSError, ValueError):
            tok = ""
        if not tok:
            raise BridgeError(503, "not_ready", self.tr("Interne Verbindung noch nicht bereit.", "Internal connection not ready yet."))
        return tok

    def ticket(self, kind: str, owner: str, *parts: Any) -> str:
        key = hmac.new(self.token().encode(), b"nuorb-orb-panel-v1", hashlib.sha256).digest()
        return hmac.new(key, json.dumps([kind, owner, *parts]).encode(), hashlib.sha256).hexdigest()

    def check(self, given: Any, kind: str, owner: str, *parts: Any) -> None:
        if not (isinstance(given, str) and TICKET.fullmatch(given)
                and hmac.compare_digest(given, self.ticket(kind, owner, *parts))):
            raise BridgeError(409, "not_yours", self.tr("Das gehört nicht zu dieser Anmeldung. Bitte ein neues Gespräch beginnen.",
                                                        "This does not belong to this login. Please start a new conversation."))

    def clean(self, text: Any, n: int = 300) -> str:
        """Text der Oberfläche für den Browser: gekürzt und nie mit dem Token darin."""
        return (text if isinstance(text, str) else "").replace(self.token(), "***")[:n]

    def simple(self, v: Any) -> Any:
        """Nur einfache Werte, Texte wie bei clean()."""
        if isinstance(v, str):
            return self.clean(v, 80)
        return v if isinstance(v, (bool, int, float)) else None

    # ---------------- Aufrufe
    @contextlib.asynccontextmanager
    async def request(self, method: str, path: str, *, read_s: float | None, **kw: Any) -> AsyncIterator[httpx.Response]:
        token = self.token()
        try:
            # Ziel bei jedem Aufruf prüfen: das Token verlässt den Container nie
            base = ui_tasks.check_admin_url(self.ui_url(), allow_plain=self.plain())
            if self.plain() and not base.startswith("http://"):
                raise ValueError("ohne TLS nur http")
            verify = self.verify()
        except (OSError, ValueError) as exc:
            print(f"[nuorb-admin] Orb-Panel: Verbindung zur Oberfläche nicht sicher eingerichtet ({exc})", flush=True)
            raise BridgeError(503, "not_secure", self.tr("Verbindung zur Sprachoberfläche nicht sicher eingerichtet.",
                                                         "Connection to the voice interface is not set up securely.")) from None
        headers = {"X-NuOrb-Internal": token, "Accept-Encoding": "identity", **kw.pop("headers", {})}
        async with (httpx.AsyncClient(verify=verify, transport=self.transport, trust_env=False, follow_redirects=False,
                                      timeout=httpx.Timeout(read_s, connect=3, write=30, pool=3)) as c,
                    c.stream(method, base + path, headers=headers, **kw) as r):
            yield r

    async def call(self, method: str, path: str, *, total: float, limit: int = MAX_ANSWER, **kw: Any) -> tuple[httpx.Response, bytes]:
        """Ein Aufruf mit Gesamtzeit und Größengrenze. Fehler der Oberfläche werden zu BridgeError."""
        try:
            async with asyncio.timeout(total), self.request(method, path, read_s=total, **kw) as r:
                data = bytearray()
                async for chunk in r.aiter_raw():
                    data += chunk
                    if len(data) > limit:
                        raise BridgeError(502, "too_large", self.tr("Antwort der Oberfläche zu groß.", "The interface's answer is too large."))
        except (TimeoutError, httpx.TimeoutException):
            raise BridgeError(504, "timeout", self.tr("Die Sprachoberfläche hat nicht rechtzeitig geantwortet.",
                                                      "The voice interface did not answer in time.")) from None
        except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
            raise BridgeError(503, "unreachable", self.tr("Sprachoberfläche nicht erreichbar", "Voice interface not reachable")
                              + f" ({exc.__class__.__name__}).") from None
        if not 200 <= r.status_code < 300:
            d = self._dict(bytes(data))
            err = d.get("error")
            detail = d.get("detail") or (err.get("message") if isinstance(err, dict) else None)
            raise BridgeError(r.status_code if r.status_code in PASS_STATUS else 502,
                              str(d["code"]) if str(d.get("code")) in PASS_CODES else "ui_error",
                              self.clean(detail) or self.tr("Die Sprachoberfläche meldet einen Fehler.", "The voice interface reports an error."))
        return r, bytes(data)

    @staticmethod
    def _dict(raw: bytes) -> dict:
        try:
            d = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
        return d if isinstance(d, dict) else {}

    async def json(self, method: str, path: str, *, total: float, **kw: Any) -> dict:
        return self._dict((await self.call(method, path, total=total, **kw))[1])

    @contextlib.contextmanager
    def media_slot(self):
        if self.media >= MEDIA_TOTAL:
            raise BridgeError(429, "busy", self.tr("Gerade laufen zu viele Sprachaufträge.", "Too many speech requests right now."))
        self.media += 1
        try:
            yield
        finally:
            self.media -= 1

    # ---------------- Sprache
    @contextlib.contextmanager
    def stt_slot(self, owner: str, now: Callable[[], float] = time.monotonic):
        """Eine Erkennung je Anmeldung zur Zeit und höchstens STT_PER_MIN je Minute."""
        t = now()
        for k in [k for k, v in self.heard.items() if not v or v[-1] < t - 60]:
            self.heard.pop(k)
        if owner in self.hearing:
            raise BridgeError(429, "busy", self.tr("Die letzte Aufnahme wird noch erkannt.", "The last recording is still being recognized."))
        times = [x for x in self.heard.get(owner, []) if x >= t - 60]
        if len(times) >= STT_PER_MIN:
            raise BridgeError(429, "busy", self.tr("Zu viele Aufnahmen in kurzer Zeit. Bitte kurz warten.",
                                                   "Too many recordings in a short time. Please wait a moment."))
        self.heard[owner] = [*times, t]
        self.hearing.add(owner)
        try:
            yield
        finally:
            self.hearing.discard(owner)

    async def decode(self, blob: bytes, kind: str) -> bytes:
        """Aufnahme -> 16-kHz-Mono-PCM. Nur das angegebene Format, nur Pipes, höchstens REC_S Sekunden."""
        bad = BridgeError(400, "bad_audio", self.tr("Die Aufnahme ist beschädigt oder kein unterstütztes Audio.",
                                                    "The recording is damaged or not supported audio."))
        demux, looks = DEMUX[kind]
        if len(blob) < 16 or not looks(blob):
            raise bad
        exe = shutil.which("ffmpeg")
        if not exe:
            raise BridgeError(503, "no_decoder", self.tr("Spracherkennung nicht verfügbar.", "Speech recognition not available."))
        cmd = [exe, "-hide_banner", "-nostats", "-loglevel", "error", "-protocol_whitelist", "pipe", "-f", demux,
               "-i", "pipe:0", "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", f"{REC_S + 1:.1f}", "-ac", "1", "-ar", str(RATE),
               "-f", "s16le", "-threads", "1", "pipe:1"]
        proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        try:
            pcm, _ = await asyncio.wait_for(proc.communicate(blob), DECODE_S)
        except (TimeoutError, asyncio.TimeoutError):
            raise bad from None
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with anyio.CancelScope(shield=True):
                    await proc.wait()
        if proc.returncode != 0 or len(pcm) < 2:
            raise bad
        if len(pcm) > REC_S * RATE * 2:
            raise BridgeError(413, "too_long", self.tr(f"Aufnahme zu lang (höchstens {REC_S:.0f} Sekunden).",
                                                       f"Recording too long (at most {REC_S:.0f} seconds)."))
        return pcm[:len(pcm) // 2 * 2]

    @staticmethod
    def wav(pcm: bytes) -> bytes:
        return b"RIFF" + struct.pack("<I4s4sIHHIIHH4sI", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, RATE, RATE * 2, 2, 16,
                                     b"data", len(pcm)) + pcm

    # ---------------- Ereignisstrom
    def stream_free(self, owner: str) -> bool:
        return self.streams.get(owner, 0) < STREAMS_PER_SESSION and sum(self.streams.values()) < STREAMS_TOTAL

    def event(self, raw: bytes, owner: str, run: str) -> dict | None:
        """Ein Ereignis der Oberfläche für den Browser, None = nicht weitergeben."""
        ev = self._dict(raw)
        name = ev.get("event")
        if not isinstance(name, str):
            return None
        if name == "approval.request":
            ev = self._dict(json.dumps(ev).replace(self.token(), "***").encode())
            for k in ("pattern_key", "pattern_keys"):   # Anfang des Argument-Hashs, wie in der Oberfläche
                ev.pop(k, None)
            rid, gen = ev.get("prompt_id") or ev.get("request_id"), ev.get("execution_generation")
            ok = isinstance(rid, str) and 0 < len(rid) <= 256 and (
                gen is None or (isinstance(gen, (int, str)) and not isinstance(gen, bool) and len(str(gen)) <= 64))
            # „panel“ kommt immer von hier, nie aus dem Ereignis. Ohne eindeutige Kennung gibt es keinen Beleg
            # und damit keine Freigabe, nur Stopp.
            ev["panel"] = {"request_id": rid, "execution_generation": gen,
                           "ticket": self.ticket("approval", owner, run, rid, gen)} if ok else None
            return ev
        if name not in EVENT_FIELDS:
            return None
        out: dict[str, Any] = {"event": name}
        for f in EVENT_FIELDS[name]:
            v = ev.get(f)
            if isinstance(v, str):
                out[f] = self.clean(v, MAX_LINE if f in ("delta", "output") else 300)
            elif f == "error" and v is not None:
                out[f] = bool(v)
        return out

    @staticmethod
    async def chunks(r: httpx.Response) -> AsyncGenerator[bytes | None, None]:
        """Stücke des Stroms, None nach TICK_S ohne Daten. Ein offener Leseauftrag endet hier, bevor die Verbindung
        geschlossen wird. Lesen und Schließen laufen so nie gleichzeitig."""
        it = r.aiter_raw().__aiter__()
        nxt: asyncio.Future | None = None
        try:
            while True:
                nxt = nxt or asyncio.ensure_future(it.__anext__())   # type: ignore[arg-type]
                done, _ = await asyncio.wait({nxt}, timeout=TICK_S)
                if not done:
                    yield None
                    continue
                try:
                    chunk = nxt.result()
                except StopAsyncIteration:
                    return
                finally:
                    nxt = None
                yield chunk
        finally:
            if nxt is not None:
                nxt.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.gather(nxt, return_exceptions=True)

    async def events(self, owner: str, run: str, alive: Callable[[str], bool]) -> AsyncGenerator[bytes, None]:
        def out(ev: dict) -> bytes:
            return b"data: " + json.dumps(ev, ensure_ascii=False).encode("utf-8", "replace") + b"\n\n"

        def closed(code: str) -> bytes:   # der Lauf selbst kann weiterlaufen, Stopp bleibt möglich
            return out({"event": "panel.closed", "code": code})

        if not self.stream_free(owner):
            yield closed("too_many_streams")
            return
        self.streams[owner] = self.streams.get(owner, 0) + 1
        try:
            yield b": verbunden\n\n"
            end = time.monotonic() + MAX_STREAM_S
            async with (self.request("GET", f"/api/runs/{run}/events", read_s=None,
                                     headers={"Accept": "text/event-stream"}) as r,
                        contextlib.aclosing(self.chunks(r)) as chunks):
                if r.status_code != 200 or not r.headers.get("content-type", "").startswith("text/event-stream"):
                    yield closed("ui_error")
                    return
                buf, total = bytearray(), 0
                async for chunk in chunks:
                    if not alive(owner):
                        yield closed("logged_out")
                        return
                    if time.monotonic() > end:
                        yield closed("time_limit")
                        return
                    if chunk is None:
                        yield b": ping\n\n"
                        continue
                    buf += chunk
                    total += len(chunk)
                    while (i := buf.find(b"\n")) >= 0:
                        line = bytes(buf[:i]).strip()
                        del buf[:i + 1]
                        if len(line) > MAX_LINE:   # auch eine zu lange Freigabe: nicht anzeigbar, also nicht freigebbar
                            yield closed("too_large")
                            return
                        if not line.startswith(b"data:"):
                            continue
                        ev = self.event(line[5:], owner, run)
                        if ev is not None:
                            yield out(ev)
                            if ev["event"] in END_EVENTS:
                                return
                    if len(buf) > MAX_LINE or total > MAX_STREAM:
                        yield closed("too_large")
                        return
            yield closed("ended")
        except BridgeError as exc:
            yield closed(exc.code)
        except (httpx.HTTPError, OSError) as exc:
            print(f"[nuorb-admin] Orb-Panel: Ereignisstrom abgerissen ({exc.__class__.__name__})", flush=True)
            yield closed("unreachable")
        finally:
            self.streams[owner] -= 1
            if self.streams[owner] <= 0:
                self.streams.pop(owner, None)


# ------------------------------------------------------------------ Routen
def routes(br: Bridge, owner_of: Callable[[Request], str | None], alive: Callable[[str], bool],
           audit: Callable[[Request, str], None]) -> list[APIRoute]:
    """owner_of: Kennung der angemeldeten Admin-Sitzung (nie das Cookie selbst) oder None."""
    tr = br.tr

    async def read(request: Request, limit: int) -> bytes:
        too_large = BridgeError(413, "too_large", tr("Anfrage zu groß.", "Request too large."))
        with contextlib.suppress(ValueError):
            if int(request.headers.get("content-length") or 0) > limit:
                raise too_large
        data = bytearray()   # auch ohne Content-Length (chunked) begrenzt
        try:
            async with asyncio.timeout(BODY_S):
                async for chunk in request.stream():
                    data += chunk
                    if len(data) > limit:
                        raise too_large
        except TimeoutError:
            raise BridgeError(408, "timeout", tr("Anfrage kam nicht rechtzeitig an.", "The request did not arrive in time.")) from None
        except ClientDisconnect:   # Browser hat abgebrochen (Stopp): kein Serverfehler, niemand liest die Antwort
            raise BridgeError(400, "aborted", tr("Anfrage abgebrochen.", "Request aborted.")) from None
        return bytes(data)

    async def body(request: Request, allowed: set[str]) -> dict:
        try:
            d = json.loads(await read(request, MAX_JSON))
        except (ValueError, RecursionError):
            d = None
        if not isinstance(d, dict) or set(d) - allowed:
            raise BridgeError(400, "bad_request", tr("Ungültige Anfrage.", "Invalid request."))
        return d

    def text_of(d: dict, limit: int) -> str:
        t = d.get("text")
        if not isinstance(t, str) or not t.strip():
            raise BridgeError(400, "bad_request", tr("Text fehlt.", "Text is missing."))
        if len(t) > limit:
            raise BridgeError(413, "too_large", tr(f"Text zu lang (höchstens {limit} Zeichen).",
                                                   f"Text too long (at most {limit} characters)."))
        return t.strip()

    def run_of(rid: str, owner: str, given: Any) -> str:
        if not RUN_ID.fullmatch(rid):
            raise BridgeError(400, "bad_request", tr("Ungültige Kennung.", "Invalid ID."))
        br.check(given, "run", owner, rid)
        return rid

    def route(path: str, fn: Callable[..., Any], method: str) -> APIRoute:
        async def endpoint(request: Request) -> Response:
            owner = owner_of(request)   # zusätzlich zur Middleware des Panels
            if not owner:
                return JSONResponse({"detail": tr("Bitte anmelden.", "Please log in.")}, status_code=401)
            try:
                res = await fn(request, owner)
            except BridgeError as exc:
                return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status,
                                    headers={"Cache-Control": "no-store"})
            return res if isinstance(res, Response) else JSONResponse(res, headers={"Cache-Control": "no-store"})
        return APIRoute(path, endpoint, methods=[method], response_model=None)

    async def status(request: Request, owner: str) -> dict:
        d = await br.json("GET", "/api/status", total=10)
        return {k: br.simple(d.get(k)) for k in STATUS_FIELDS}

    async def cards(request: Request, owner: str) -> dict:
        d = await br.json("GET", "/api/widgets", total=10)
        jobs, notes = d.get("jobs"), d.get("notes")
        return {"jobs": [{k: br.clean(j.get(k), 120) for k in ("name", "next", "schedule")}
                         for j in (jobs if isinstance(jobs, list) else [])[:4] if isinstance(j, dict)],
                "notes": [br.clean(n, 140) for n in (notes if isinstance(notes, list) else [])[:4] if isinstance(n, str)]}

    async def ask(request: Request, owner: str) -> dict:
        d = await body(request, {"text", "session_id", "session_ticket"})
        # no_haiku: keine Cloud-Weiche für Gerätesätze (das Panel steuert kein Gerät). Sonst wie in der Oberfläche.
        out: dict[str, Any] = {"text": text_of(d, MAX_TEXT), "device": "", "wake_available": False, "no_haiku": True}
        sid = d.get("session_id")
        if sid is not None:   # nur eigene Gespräche fortsetzen
            if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
                raise BridgeError(400, "bad_request", tr("Ungültige Kennung.", "Invalid ID."))
            br.check(d.get("session_ticket"), "session", owner, sid)
            out["session_id"] = sid
        try:
            r = await br.json("POST", "/api/ask", total=40, json=out)
        except BridgeError as exc:
            if exc.code == "timeout":   # ehrlich: der Lauf kann begonnen haben, nicht von selbst wiederholen
                raise BridgeError(504, "unclear", tr("Keine Antwort beim Start. Es ist unklar, ob der Lauf begonnen hat.",
                                                     "No answer when starting. It is unclear whether the run has started.")) from None
            raise
        run, sid = r.get("run_id"), r.get("session_id")
        if not (isinstance(run, str) and RUN_ID.fullmatch(run) and isinstance(sid, str) and SESSION_ID.fullmatch(sid)):
            raise BridgeError(502, "ui_error", tr("Unerwartete Antwort der Oberfläche.", "Unexpected answer from the interface."))
        return {"run_id": run, "ticket": br.ticket("run", owner, run),
                "session_id": sid, "session_ticket": br.ticket("session", owner, sid)}

    async def run_status(request: Request, owner: str) -> dict:
        run = run_of(request.path_params["rid"], owner, request.headers.get(TICKET_HEADER))
        d = await br.json("GET", f"/api/runs/{run}", total=10)
        out = d.get("output")
        return {"status": br.simple(d.get("status")), "output": br.clean(out, MAX_LINE) if isinstance(out, str) else None}

    async def run_events(request: Request, owner: str) -> Response:
        run = run_of(request.path_params["rid"], owner, request.headers.get(TICKET_HEADER))
        if not br.stream_free(owner):
            raise BridgeError(429, "too_many_streams", tr("Zu viele offene Gespräche.", "Too many open conversations."))
        return _Stream(br.events(owner, run, alive), media_type="text/event-stream",
                       headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def run_stop(request: Request, owner: str) -> dict:
        d = await body(request, {"ticket"})
        run = run_of(request.path_params["rid"], owner, d.get("ticket"))
        r = await br.json("POST", f"/api/runs/{run}/stop", total=10)
        # Die Oberfläche meldet den Status von Hermes im Körper. Nur eine angenommene Anfrage ist ein Erfolg.
        st = r.get("status")
        ok = isinstance(st, int) and 200 <= st < 300
        return {"ok": ok, "gone": st in (404, 409, 410)}

    async def run_approval(request: Request, owner: str) -> dict:
        d = await body(request, {"ticket", "choice", "request_id", "execution_generation", "approval_ticket"})
        run = run_of(request.path_params["rid"], owner, d.get("ticket"))
        choice, rid, gen = d.get("choice"), d.get("request_id"), d.get("execution_generation")
        if choice not in ("once", "deny") or not isinstance(rid, str) or not 0 < len(rid) <= 256 \
                or isinstance(gen, (bool, float, list, dict)):
            raise BridgeError(400, "bad_request", tr("Ungültige Anfrage.", "Invalid request."))
        br.check(d.get("approval_ticket"), "approval", owner, run, rid, gen)
        out = {"choice": choice, "request_id": rid, **({} if gen is None else {"execution_generation": gen})}
        audit(request, f"Orb panel: approval {choice} sent for run {run[:40]}")
        await br.json("POST", f"/api/runs/{run}/approval", total=30, json=out)
        return {"ok": True, "choice": choice}

    async def tts(request: Request, owner: str) -> Response:
        d = await body(request, {"text"})
        text = text_of(d, MAX_SPEAK)
        with br.media_slot():
            r, wav = await br.call("POST", "/api/tts", total=30, limit=MAX_AUDIO_OUT, json={"text": text})
        if r.status_code == 204:
            return Response(status_code=204)
        if r.headers.get("content-type", "").split(";")[0].strip() != "audio/wav":
            raise BridgeError(502, "ui_error", tr("Unerwartete Antwort der Oberfläche.", "Unexpected answer from the interface."))
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    async def stt(request: Request, owner: str) -> dict:
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind not in AUDIO_IN:
            raise BridgeError(415, "bad_audio", tr("Dieses Audioformat wird nicht unterstützt.", "This audio format is not supported."))
        with br.stt_slot(owner), br.media_slot():
            blob = await read(request, MAX_AUDIO_IN)
            pcm = await br.decode(blob, kind)
            del blob                                         # die Aufnahme selbst wird nirgends aufgehoben
            if len(pcm) < MIN_S * RATE * 2:
                return {"text": ""}
            d = await br.json("POST", "/api/stt", total=40, files={"audio": ("aufnahme.wav", br.wav(pcm), "audio/wav")})
        return {"text": br.clean(d.get("text"), MAX_TEXT)}

    return [
        route("/api/orb/status", status, "GET"),
        route("/api/orb/cards", cards, "GET"),
        route("/api/orb/ask", ask, "POST"),
        route("/api/orb/tts", tts, "POST"),
        route("/api/orb/stt", stt, "POST"),
        route("/api/orb/runs/{rid}", run_status, "GET"),
        route("/api/orb/runs/{rid}/events", run_events, "GET"),
        route("/api/orb/runs/{rid}/stop", run_stop, "POST"),
        route("/api/orb/runs/{rid}/approval", run_approval, "POST"),
    ]


def install(adm: Any, jc: Any) -> list[APIRoute]:
    """Für admin_main.NEW. Kennung der Sitzung ist der Hash, unter dem das Panel sie ohnehin führt (adm.SESSIONS)."""

    def owner_of(request: Request) -> str | None:
        if adm.session_of(request) is None:
            return None
        return hashlib.sha256(request.cookies.get("nuorb_sess", "").encode()).hexdigest()

    def alive(owner: str) -> bool:   # ohne session_of(): ein offener Strom verlängert die Anmeldung nicht
        s = adm.SESSIONS.get(owner)
        return bool(s) and s["exp"] >= time.time()

    def verify() -> Any:
        ctx = ui_tasks.tls_context(jc.tls_mode(), ca_file=adm.UI_CERTS / "nuorb-ca.crt", cert_file=jc.cert_paths()[0])
        return ctx if ctx is not None else False   # nur NUORB_TLS=off: http auf Loopback, nichts zu prüfen

    br = Bridge(lambda: adm.UI_URL, lambda: adm.INTERNAL_TOKEN_FILE, verify=verify, plain=lambda: jc.tls_mode() == "off", tr=jc.tr)
    return routes(br, owner_of, alive, lambda request, what: adm.audit(adm.who(request), what))
