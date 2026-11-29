"""NuOrb-Oberfläche: Piper-Stimmen sicher öffnen (v0.7.8).

Im Container liegen die Stimmen im Modell-Volume /opt/models/voices. Das gehört hermes (die Spracherkennung lädt dort
herunter), die Oberfläche läuft als nuorb. Würde sie <Stimme>.onnx und .onnx.json per Pfad öffnen, folgte sie einem
Symlink, den ein Prozess als hermes dort hinlegt (z. B. auf nuorb/config/internal.token oder den CA-Schlüssel), und
läse mit den Rechten von nuorb Dateien, die hermes selbst nicht lesen darf. Darum:

  * Stimmnamen nur aus [A-Za-z0-9_.-], ohne Pfadtrenner, ohne führenden Punkt, ohne „..“, höchstens 80 Zeichen.
  * Der Stimmen-Ordner selbst wird mit O_DIRECTORY|O_NOFOLLOW geöffnet (hermes könnte voices/ durch einen Symlink
    ersetzen), sein Elternordner (/opt/models: Einhängepunkt, /opt gehört root) per Pfad.
  * Die Dateien mit O_NOFOLLOW|O_NONBLOCK (kein Symlink, kein Hängen an einem FIFO), dann fstat: nur reguläre Dateien,
    Größenlimit (Modell 200 MiB, Konfiguration 1 MiB).
  * Piper bekommt /proc/self/fd/<N>: das öffnet genau die geprüfte Datei wieder, egal was hermes danach umbenennt.

Nur Standardbibliothek, damit die Logik ohne fastapi/piper prüfbar ist (docker/tests/test_source.py).
"""
from __future__ import annotations

import contextlib
import errno
import os
import re
import stat

MAX_MODEL = 200 << 20
MAX_CONFIG = 1 << 20
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")
_O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_O_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class UnsafeVoice(OSError):
    """Stimmdatei ist ein Symlink, keine reguläre Datei oder zu groß."""


def voice_name(value: object) -> str | None:
    """Stimmname aus ui.json, Anfrage oder Umgebung: „x“, „x.onnx“ oder ein absoluter Pfad auf .../<x>.onnx (ältere
    ui.json und PIPER_VOICE; Anfragen an /api/tts müssen den reinen Namen schicken). Vom Pfad zählt nur der letzte Teil, geöffnet wird immer im Stimmen-Ordner. None = ungültig."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if "/" in v:   # nur absolute Pfade älterer Einstellungen, davon nur der Dateiname; relative Pfade sind ungültig
        if not v.startswith("/"):
            return None
        v = v.rsplit("/", 1)[-1]
    if v.endswith(".onnx"):
        v = v[:-5]
    if not _NAME.fullmatch(v) or ".." in v or v.endswith(".onnx.json"):
        return None
    return v


def _open_dir(voice_dir: str) -> int:
    parent, base = os.path.split(os.path.normpath(voice_dir))
    pfd = os.open(parent or "/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        try:
            return os.open(base, _O_DIR, dir_fd=pfd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeVoice(exc.errno, "Stimmen-Ordner ist kein Ordner (Symlink?)", voice_dir) from None
            raise
    finally:
        os.close(pfd)


def _open_file(dfd: int, name: str, limit: int) -> int:
    try:
        fd = os.open(name, _O_FILE, dir_fd=dfd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafeVoice(exc.errno, "Symlink", name) from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UnsafeVoice(errno.EINVAL, "keine reguläre Datei", name)
        if st.st_size > limit:
            raise UnsafeVoice(errno.EFBIG, f"größer als {limit >> 20} MiB", name)
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_voice(voice_dir: str, name: str) -> tuple[int, int]:
    """(Deskriptor Modell, Deskriptor Konfiguration). FileNotFoundError, wenn sie fehlt; UnsafeVoice bei Fallen."""
    n = voice_name(name)
    if n is None:
        raise UnsafeVoice(errno.EINVAL, "ungültiger Stimmname", str(name)[:80])
    dfd = _open_dir(voice_dir)
    try:
        mfd = _open_file(dfd, n + ".onnx", MAX_MODEL)
        try:
            cfd = _open_file(dfd, n + ".onnx.json", MAX_CONFIG)
        except BaseException:
            os.close(mfd)
            raise
        return mfd, cfd
    finally:
        os.close(dfd)


def voice_ready(voice_dir: str, name: str) -> bool:
    """Stimme vorhanden und unbedenklich (beide Dateien regulär, im Limit, kein Symlink)."""
    try:
        mfd, cfd = open_voice(voice_dir, name)
    except OSError:
        return False
    os.close(mfd)
    os.close(cfd)
    return True


@contextlib.contextmanager
def voice_paths(voice_dir: str, name: str):
    """Für PiperVoice.load(model, config_path=...): (/proc/self/fd/M, /proc/self/fd/C), gültig im with-Block."""
    mfd, cfd = open_voice(voice_dir, name)
    try:
        yield f"/proc/self/fd/{mfd}", f"/proc/self/fd/{cfd}"
    finally:
        os.close(mfd)
        os.close(cfd)
