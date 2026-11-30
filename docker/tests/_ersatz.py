"""Tests mit einem Ersatz-docker können das echte Docker nicht erreichen (Review 3d Z1). Mehrere Riegel, jeder reicht:

  * PATH enthält nur den Ordner mit dem Ersatzprogramm und einen Ordner mit einzeln verlinkten Werkzeugen. Programme für
    Container fehlen dort, ebenso sudo, ssh und Ähnliches (sudo setzt PATH und DOCKER_HOST zurück).
  * DOCKER_HOST zeigt auf einen Socket, den es nicht gibt, DOCKER_CONFIG auf einen leeren Ordner. DOCKER_CONTEXT, alle
    anderen DOCKER_*-Variablen, BASH_ENV und exportierte Bash-Funktionen sind entfernt.
  * pruefe() verlangt vor jedem Lauf, dass bash und Python wirklich das Ersatzprogramm starten. Sonst ist der Test ein
    Fehler, nie ein SKIP. Auf einem noexec-Dateisystem nähmen beide sonst das nächste docker im PATH."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from _lade import temp_ordner

FRAGE = "--nuorb-ersatz"
# Programme, die Container starten oder in eine andere Umgebung (Rechte, Rechner, Dienst) wechseln
VERBOTEN = re.compile(r"(com\.)?(docker|podman|nerdctl|containerd|buildah|skopeo|kubectl|k3s|minikube|lxc|lxd|incus).*"
                      r"|ctr|crictl|runc|crun|pct|pve.*|qm|sudo.*|doas|pkexec|su|runuser|run0|systemd-run|machinectl|ssh.*")
_ordner: dict[tuple[str, ...], Path] = {}


def werkzeuge(*namen: str) -> Path:
    """Ordner mit Links auf genau diese Programme. Ohne Namen: auf alle im PATH außer VERBOTEN."""
    if namen in _ordner:
        return _ordner[namen]
    d = temp_ordner("werkzeuge")
    if not namen or "python3" in namen:   # der laufende Interpreter, kein Starter (pyenv), der weitere Programme braucht
        (d / "python3").symlink_to(os.path.realpath(sys.executable))
    for teil in os.environ.get("PATH", "").split(":"):
        if not teil.startswith("/") or not os.path.isdir(teil):
            continue
        for name in sorted(os.listdir(teil)):
            if VERBOTEN.fullmatch(name) or (namen and name not in namen) or os.path.lexists(d / name):
                continue
            # Auch ein anders benannter Link auf ein verbotenes Programm bleibt draußen
            ziel = os.path.realpath(os.path.join(teil, name))
            if os.access(ziel, os.X_OK) and os.path.isfile(ziel) and not VERBOTEN.fullmatch(os.path.basename(ziel)):
                (d / name).symlink_to(os.path.join(teil, name))
    fehlt = [n for n in namen if not os.path.lexists(d / n)]
    assert not fehlt, f"Werkzeuge fehlen: {fehlt}"
    _ordner[namen] = d
    return d


def umgebung(*pfade: Path, basis: dict[str, str] | None = None, **mehr: str) -> dict[str, str]:
    """Umgebung für Unterprozesse: PATH nur aus pfade (Ersatzprogramme zuerst, zuletzt ein Werkzeugordner)."""
    leer = werkzeuge("sh") / ".leer"      # liegt neben den Links, ist nie ein Programm
    leer.mkdir(exist_ok=True)
    weg = ("DOCKER_", "COMPOSE_", "BUILDX_", "BUILDKIT_", "CONTAINER_", "PODMAN_", "BASH_FUNC_")
    env = {k: v for k, v in (os.environ if basis is None else basis).items()
           if not k.startswith(weg) and k not in ("BASH_ENV", "ENV", "PATH")}
    return {**env, **mehr, "PATH": ":".join(map(str, pfade)), "DOCKER_HOST": f"unix://{leer}/kein-docker.sock",
            "DOCKER_CONFIG": str(leer)}


def kennung(programm: Path) -> str:
    return f"NUORB-ERSATZ {programm}"


def schreibe(programm: Path, text: str) -> None:
    """Ersatzprogramm (sh oder bash) schreiben. Auf FRAGE antwortet es nur mit seiner Kennung."""
    kopf, rest = text.split("\n", 1)
    assert kopf.startswith("#!") and "sh" in kopf, kopf
    programm.write_text(f"{kopf}\nif [ \"${{1:-}}\" = {FRAGE} ]; then echo '{kennung(programm)}'; exit 0; fi\n{rest}")
    programm.chmod(0o755)


def pruefe(env: dict[str, str], programm: Path, im_pfad: bool = True) -> None:
    """AssertionError, wenn nicht genau dieses Ersatzprogramm startet (im_pfad: beim Aufruf über den bloßen Namen)."""
    aufruf = programm.name if im_pfad else str(programm)
    if not env.get("DOCKER_HOST", "").endswith("/.leer/kein-docker.sock") or "DOCKER_CONTEXT" in env or \
            not env.get("DOCKER_CONFIG", "").endswith("/.leer") or os.listdir(env["DOCKER_CONFIG"]):
        raise AssertionError("Umgebung nicht abgeschottet (DOCKER_HOST, DOCKER_CONTEXT oder DOCKER_CONFIG)")
    for teil in env["PATH"].split(":"):
        docker = os.path.join(teil, "docker")
        if not teil.startswith("/") or (os.path.lexists(docker) and Path(docker) != programm):
            raise AssertionError(f"PATH nicht abgeschottet: {teil or 'leerer Eintrag'}")
    # python -I -S: ohne Umgebungsvariablen für Python. subprocess sucht trotzdem im PATH der Umgebung, wie e2e_host.py
    suche = "import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:]).returncode)"
    bash = shutil.which("bash", path=env["PATH"])
    if bash is None:
        raise AssertionError("bash fehlt im abgeschotteten PATH")
    for wer, befehl in (("bash", [bash, "--norc", "-c", '"$@"', "bash", aufruf, FRAGE]),
                        ("Python", [sys.executable, "-I", "-S", "-c", suche, aufruf, FRAGE])):
        try:
            r = subprocess.run(befehl, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
            antwort = (r.returncode, r.stdout.strip())
        except (OSError, subprocess.SubprocessError) as exc:
            raise AssertionError(f"{wer} startet {aufruf} nicht: {exc.__class__.__name__}") from None
        if antwort != (0, kennung(programm)):
            raise AssertionError(f"{wer} startet nicht das Ersatzprogramm {programm}: {antwort} {r.stderr[-300:]}")
