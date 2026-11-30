#!/usr/bin/env python3
"""NuOrb: Messwerkzeug für die Sprachkette (M42-01, Vorarbeit für M34-03 und M35-01). Ändert kein Produktverhalten.

Gemessen werden je Testsatz und Wiederholung (in Millisekunden):
  tts      Sprachsynthese Piper (Text -> WAV), dazu Audiodauer und Echtzeitfaktor (RTF = tts / Audiodauer)
  stt      Spracherkennung: das von Piper erzeugte WAV geht an den STT-Router (HTTP) oder direkt an Parakeet (sherpa-onnx)
  fast     Weiche/Fast-Path-Erkennung: Server-Muster DEVICE_WORDS/HOME_WORDS aus src/ui/server.py (Route standard/geraet)
  llm      optional: Zeit bis zum ersten Token (TTFT) und gesamt gegen einen OpenAI-kompatiblen Endpunkt (z. B. tools/mock-llm.py)
  gesamt   stt + fast + tts je Durchlauf (ohne LLM, ohne Aufnahme, ohne Wiedergabe); nur wenn STT gemessen wurde

Messwerkzeug, keine Abnahme: Die Weiche ist nachgebaut (Muster aus server.py), nicht die echte Route /api/ask.
Exit: 0 = gemessen. 1 = Erkennung unter --min-erkennung, gar nichts erkannt oder LLM ohne Inhalt. Sonst: Aufruf falsch
(z. B. weder --stt-url noch --parakeet-dir noch ausdrücklich --ohne-stt).

Testaudio: nur synthetisch (Piper), keine Aufnahmen echter Personen. Es wird nichts heruntergeladen und nichts gespeichert,
außer den WAVs im Ordner --wav-dir (Standard: ein Temp-Ordner, nach dem Lauf gelöscht).

Beispiele
  # nur TTS lokal (Piper-Python-Umgebung mit piper-tts), ohne STT
  nice -n 19 ionice -c3 /pfad/zum/venv/bin/python -I docker/tools/voice-bench.py --piper-model voices/de_DE-thorsten-medium.onnx --ohne-stt
  # im Testcontainer: STT-Router (127.0.0.1:Port im Container) und UI
  python3 voice-bench.py --stt-url http://127.0.0.1:8178/v1/audio/transcriptions --ui-url http://127.0.0.1:8443 --out bench.json
  # Parakeet direkt (sherpa-onnx vorhanden)
  python3 voice-bench.py --piper-model … --parakeet-dir /opt/models/stt/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import os
import platform
import re
import statistics
import sys
import time
import urllib.request
import uuid
import wave
from pathlib import Path

HIER = Path(__file__).resolve().parent
SERVER_PY = HIER.parent / "src" / "ui" / "server.py"

# Kurze deutsche Testsätze, quer durch die Befehlsarten (Uhrzeit, Status, Lautstärke, Stopp, Aufgabe, Licht, Wetter, Frage)
SAETZE = [
    "Wie spät ist es?",
    "Mach das Licht im Wohnzimmer an.",
    "Stell die Lautstärke auf dreißig Prozent.",
    "Stopp.",
    "Zeig mir meine Aufgaben.",
    "Brich die Aufgabe ab.",
    "Wie ist das Wetter morgen?",
    "Wie ist der Status vom Server?",
    "Wie warm ist es im Bad?",
    "Erzähl mir einen kurzen Witz.",
    "Was ist die Hauptstadt von Frankreich?",
    "Schreib eine Notiz: Milch kaufen.",
]

PHASEN = ("stt", "fast", "tts", "llm_ttft", "llm_gesamt", "gesamt")


# ----------------------------------------------------------------------------------------------- Statistik (getestet)
def perzentil(werte: list[float], p: float) -> float:
    """Perzentil mit linearer Interpolation (wie numpy.percentile, Standard). p in 0..100."""
    if not werte:
        raise ValueError("keine Werte")
    if not 0 <= p <= 100:
        raise ValueError("p ausserhalb 0..100")
    s = sorted(werte)
    if len(s) == 1:
        return float(s[0])
    pos = (len(s) - 1) * p / 100
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return float(s[lo] + (s[hi] - s[lo]) * (pos - lo))


def statistik(werte: list[float]) -> dict:
    """n, Minimum, Median, Mittel, p90, p95, Maximum. Leere Liste -> {"n": 0}."""
    w = [float(x) for x in werte if x is not None]
    if not w:
        return {"n": 0}
    return {"n": len(w), "min": min(w), "median": statistics.median(w), "mittel": statistics.fmean(w),
            "p90": perzentil(w, 90), "p95": perzentil(w, 95), "max": max(w)}


def auswerten(messungen: list[dict]) -> dict:
    """messungen: Liste von {"satz", "stt", "fast", "tts", ...} (ms, fehlende Phasen = None/fehlend).
    Gibt {"gesamt_stat": {phase: statistik}, "je_satz": {satz: {phase: median}}} zurück."""
    phasen: dict[str, list[float]] = {}
    je_satz: dict[str, dict[str, list[float]]] = {}
    for m in messungen:
        for k in PHASEN + ("audio_s", "rtf"):
            v = m.get(k)
            if v is None:
                continue
            phasen.setdefault(k, []).append(v)
            je_satz.setdefault(m.get("satz", "?"), {}).setdefault(k, []).append(v)
    return {"stat": {k: statistik(v) for k, v in phasen.items()},
            "je_satz": {s: {k: statistics.median(v) for k, v in d.items()} for s, d in je_satz.items()}}


def tabelle(auswertung: dict) -> str:
    kopf = f"{'Phase':<12}{'n':>4}{'min':>9}{'median':>9}{'mittel':>9}{'p90':>9}{'max':>9}"
    zeilen = [kopf, "-" * len(kopf)]
    for k in PHASEN + ("audio_s", "rtf"):
        s = auswertung["stat"].get(k)
        if not s or not s.get("n"):
            continue
        einheit = "" if k in ("audio_s", "rtf") else " ms"
        f = (lambda x: f"{x:9.3f}") if k == "fast" else (lambda x: f"{x:9.2f}") if k in ("audio_s", "rtf") else (lambda x: f"{x:9.0f}")
        zeilen.append(f"{k + einheit:<12}{s['n']:>4}{f(s['min'])}{f(s['median'])}{f(s['mittel'])}{f(s['p90'])}{f(s['max'])}")
    return "\n".join(zeilen)


def normalisiere(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\säöüß]", " ", t.lower())).strip()


# ----------------------------------------------------------------------------------------------- Fast-Path / Weiche
def lade_weiche(pfad: Path = SERVER_PY):
    """DEVICE_WORDS und HOME_WORDS aus server.py lesen, ohne das Modul (FastAPI, Hermes) zu importieren."""
    baum = ast.parse(pfad.read_text(encoding="utf-8"))
    muster = {}
    for n in baum.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                and n.targets[0].id in ("DEVICE_WORDS", "HOME_WORDS"):
            muster[n.targets[0].id] = eval(compile(ast.Expression(n.value), str(pfad), "eval"), {"re": re})
    if set(muster) != {"DEVICE_WORDS", "HOME_WORDS"}:
        raise RuntimeError("DEVICE_WORDS/HOME_WORDS nicht gefunden")
    return muster


def weiche(muster: dict, text: str) -> str:
    """Spiegelt die Cloud-Weiche in /api/ask (ohne Raumnamen): 'geraet' wenn ein Geräte-/Haus-/Wetterwort trifft."""
    return "geraet" if muster["DEVICE_WORDS"].search(text) else "standard"


# ----------------------------------------------------------------------------------------------- TTS
class PiperLokal:
    """Wie PiperTTS.synth in src/ui/server.py: PiperVoice.load, synthesize_wav mit SynthesisConfig(length_scale)."""

    def __init__(self, modell: str, length_scale: float = 0.95):
        from piper import PiperVoice, SynthesisConfig  # type: ignore
        t0 = time.perf_counter()
        self.voice = PiperVoice.load(modell)
        self.ladezeit_ms = (time.perf_counter() - t0) * 1000
        self.cfg = SynthesisConfig(length_scale=length_scale)

    def synth(self, text: str) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            self.voice.synthesize_wav(text, wf, syn_config=self.cfg)
        return buf.getvalue()


class TtsHttp:
    def __init__(self, ui_url: str):
        self.url = ui_url.rstrip("/") + "/api/tts"
        self.ladezeit_ms = None

    def synth(self, text: str) -> bytes:
        req = urllib.request.Request(self.url, data=json.dumps({"text": text}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Origin": self.url.rsplit("/api", 1)[0]})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()


def wav_dauer(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


# ----------------------------------------------------------------------------------------------- STT
def multipart(felder: dict, datei: tuple) -> tuple[bytes, str]:
    grenze = uuid.uuid4().hex
    teile = []
    for k, v in felder.items():
        teile.append(f'--{grenze}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    name, inhalt, ctype = datei
    teile.append(f'--{grenze}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                 f'Content-Type: {ctype}\r\n\r\n'.encode() + inhalt + b"\r\n")
    teile.append(f"--{grenze}--\r\n".encode())
    return b"".join(teile), f"multipart/form-data; boundary={grenze}"


class SttHttp:
    def __init__(self, url: str):
        self.url = url

    def erkenne(self, wav: bytes) -> str:
        body, ct = multipart({"model": "parakeet", "language": "de", "response_format": "json"},
                             ("aufnahme.wav", wav, "audio/wav"))
        req = urllib.request.Request(self.url, data=body, method="POST", headers={"Content-Type": ct})
        with urllib.request.urlopen(req, timeout=60) as r:
            return (json.loads(r.read().decode()).get("text") or "").strip()


class SttDirekt:
    """Parakeet über das Modul src/stt/stt_router.py (gleiche Dekodierung per ffmpeg, gleicher Recognizer)."""

    def __init__(self, parakeet_dir: str):
        os.environ["PARAKEET_DIR"] = parakeet_dir
        sys.path.insert(0, str(HIER.parent / "src" / "stt"))
        import stt_router  # type: ignore
        self.r = stt_router
        t0 = time.perf_counter()
        self.r.RECOGNIZER = self.r.lade_parakeet()
        self.ladezeit_ms = (time.perf_counter() - t0) * 1000

    def erkenne(self, wav: bytes) -> str:
        return self.r.lokal_erkennen(wav)[0]


# ----------------------------------------------------------------------------------------------- LLM (optional)
def llm_messen(url: str, modell: str, text: str) -> tuple[float, float]:
    """Streaming-Chat gegen OpenAI-kompatiblen Endpunkt -> (TTFT ms, gesamt ms). Keine Cloud, nur die angegebene URL.
    RuntimeError, wenn der Strom keinen Inhalt bringt: die Gesamtzeit ist dann keine Zeit bis zum ersten Token."""
    body = json.dumps({"model": modell, "stream": True, "messages": [{"role": "user", "content": text}]}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    ttft = None
    with urllib.request.urlopen(req, timeout=120) as r:
        for zeile in r:
            if zeile.startswith(b"data:") and b"[DONE]" not in zeile and ttft is None:
                try:
                    d = json.loads(zeile[5:])
                    if ((d.get("choices") or [{}])[0].get("delta") or {}).get("content"):
                        ttft = (time.perf_counter() - t0) * 1000
                except (ValueError, AttributeError, TypeError, KeyError):   # kein JSON oder andere Form: kein Inhalt
                    pass
    gesamt = (time.perf_counter() - t0) * 1000
    if ttft is None:
        raise RuntimeError(f"LLM lieferte keinen Inhalt (nach {gesamt:.0f} ms): TTFT nicht messbar")
    return ttft, gesamt


# ----------------------------------------------------------------------------------------------- Hardware
def hardware() -> dict:
    cpu = ""
    try:
        for z in Path("/proc/cpuinfo").read_text().splitlines():
            if z.startswith("model name"):
                cpu = z.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    ram = None
    try:
        ram = int(Path("/proc/meminfo").read_text().split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return {"cpu": cpu or platform.processor(), "kerne": os.cpu_count(), "ram_mb": ram, "os": platform.platform(),
            "python": platform.python_version()}


# ----------------------------------------------------------------------------------------------- Lauf
def messen(args) -> dict:
    if args.ohne_stt and (args.stt_url or args.parakeet_dir):
        raise SystemExit("--ohne-stt passt nicht zu --stt-url oder --parakeet-dir")
    if not args.ohne_stt and not (args.stt_url or args.parakeet_dir):
        raise SystemExit("STT fehlt: --stt-url oder --parakeet-dir angeben, oder bewusst --ohne-stt (nur TTS und Weiche)")
    if args.wiederholungen < 1:
        raise SystemExit("--wiederholungen muss mindestens 1 sein (sonst wird nichts gemessen)")
    if not 0 <= args.min_erkennung <= 1:
        raise SystemExit("--min-erkennung muss zwischen 0 und 1 liegen")
    tts = TtsHttp(args.ui_url) if args.ui_url and not args.piper_model else (PiperLokal(args.piper_model) if args.piper_model else None)
    stt = None
    if not args.ohne_stt:
        if args.stt_url:
            stt = SttHttp(args.stt_url)
        elif args.parakeet_dir:
            stt = SttDirekt(args.parakeet_dir)
    if tts is None:
        raise SystemExit("TTS nötig: --piper-model oder --ui-url (sonst gibt es kein Testaudio)")
    muster = lade_weiche()
    saetze = SAETZE[: args.saetze] if args.saetze else SAETZE
    ergebnisse: list[dict] = []
    for lauf in range(-args.warmup, args.wiederholungen):
        for satz in saetze:
            m: dict = {"satz": satz}
            t0 = time.perf_counter()
            wav = tts.synth(satz)
            m["tts"] = (time.perf_counter() - t0) * 1000
            m["audio_s"] = wav_dauer(wav)
            m["rtf"] = (m["tts"] / 1000) / m["audio_s"] if m["audio_s"] else None
            t0 = time.perf_counter()
            m["route"] = weiche(muster, satz)
            m["fast"] = (time.perf_counter() - t0) * 1000
            if stt:
                t0 = time.perf_counter()
                text = stt.erkenne(wav)
                m["stt"] = (time.perf_counter() - t0) * 1000
                m["erkannt"] = text
                m["treffer"] = normalisiere(text) == normalisiere(satz)
            if args.llm_url:
                m["llm_ttft"], m["llm_gesamt"] = llm_messen(args.llm_url, args.llm_modell, satz)
            if stt:   # ohne STT gibt es keine Gesamtzeit (sie wirkte zu schnell)
                m["gesamt"] = m["stt"] + m["fast"] + m["tts"]
            if lauf >= 0:
                ergebnisse.append(m)
    aus = auswerten(ergebnisse)
    treffer = [m["treffer"] for m in ergebnisse if "treffer" in m]
    return {
        "werkzeug": "voice-bench", "version": 1, "zeit": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hardware": hardware(),
        "aufbau": {"tts": "piper-lokal" if isinstance(tts, PiperLokal) else "ui-http", "stt": type(stt).__name__ if stt else None,
                   "llm": args.llm_url or None, "wiederholungen": args.wiederholungen, "warmup": args.warmup,
                   "saetze": len(saetze), "tts_ladezeit_ms": getattr(tts, "ladezeit_ms", None),
                   "stt_ladezeit_ms": getattr(stt, "ladezeit_ms", None)},
        "erkennungsrate": (sum(treffer) / len(treffer)) if treffer else None,
        "auswertung": aus,
        "messungen": ergebnisse,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="NuOrb Sprachketten-Benchmark (Teilzeiten STT, Weiche, TTS)")
    ap.add_argument("--piper-model", help="Pfad zu <stimme>.onnx (lokales Piper, braucht piper-tts im Interpreter)")
    ap.add_argument("--ui-url", help="Basis-URL der NuOrb-UI (z. B. http://127.0.0.1:8443): TTS über /api/tts")
    ap.add_argument("--stt-url", help="STT-Router, z. B. http://127.0.0.1:8178/v1/audio/transcriptions")
    ap.add_argument("--parakeet-dir", help="Parakeet-Ordner: STT direkt per sherpa-onnx statt HTTP")
    ap.add_argument("--ohne-stt", action="store_true", help="STT überspringen (nur TTS und Weiche)")
    ap.add_argument("--min-erkennung", type=float, default=0.5,
                    help="kleinste Erkennungsrate (0 bis 1, exakt nach Normalisierung), darunter Exit 1 (Standard 0.5)")
    ap.add_argument("--llm-url", help="optional: http://127.0.0.1:18434/v1/chat/completions (Mock oder lokales LLM)")
    ap.add_argument("--llm-modell", default="mock")
    ap.add_argument("--wiederholungen", type=int, default=5)
    ap.add_argument("--warmup", type=int, default=1, help="Durchläufe vor der Messung (Modelle warm)")
    ap.add_argument("--saetze", type=int, default=0, help="nur die ersten N Sätze")
    ap.add_argument("--out", help="JSON-Datei für das Ergebnis")
    args = ap.parse_args(argv)
    try:
        erg = messen(args)
    except RuntimeError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 1
    print(f"Hardware: {erg['hardware']['cpu']} ({erg['hardware']['kerne']} Kerne)  Aufbau: {erg['aufbau']}")
    if erg["erkennungsrate"] is not None:
        print(f"Erkennungsrate (exakt nach Normalisierung): {erg['erkennungsrate']:.0%}")
    else:
        print("STT nicht gemessen (--ohne-stt): keine Gesamtzeit, kein Ergebnis für die ganze Sprachkette")
    print(tabelle(erg["auswertung"]))
    if args.out:
        Path(args.out).write_text(json.dumps(erg, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"JSON: {args.out}")
    if erg["erkennungsrate"] is not None:
        if not any(m.get("erkannt") for m in erg["messungen"]):
            print("FEHLER: Spracherkennung lieferte nie Text", file=sys.stderr)
            return 1
        if erg["erkennungsrate"] < args.min_erkennung:
            print(f"FEHLER: Erkennungsrate {erg['erkennungsrate']:.0%} unter {args.min_erkennung:.0%}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
