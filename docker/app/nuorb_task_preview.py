#!/usr/bin/env python3
"""NuOrb-Server (Docker): Vorschau einer Aktion, die auf Freigabe wartet (M29-06). Nur Anzeige, ohne Modell, ohne Netz.

Die Vorschau entscheidet nichts: Policy-Dienst und Freigabe (tasks_api._bind_card) lesen sie nie.

Zwei Teile:
  arguments  ALLE Argumente des wartenden Aufrufs, ungekürzt. Zugangsdaten sind sichtbar geschwärzt, so dass ein
             geschwärzter Wert nie einen weiteren Befehl verdeckt (`token=x;rm -r y` endet vor dem Semikolon), der Inhalt
             einer Datei mit Geheimnisnamen ist zurückgehalten. Dann gilt: complete false, unklar mit Grund redacted und
             keine Prüfsumme (sie verriete kurze Geheimnisse durch Ausprobieren). Zeichen, die die Anzeige verfälschen
             (Steuerzeichen, Schreibrichtung, unsichtbare und besondere Leerzeichen), stehen als ⟦U+202E⟧ da. Das ist umkehrbar (reveal), nichts geht verloren.
  effects    erkannte sensible Wirkungen (Push, Löschen, Rechte, Deployment …) mit Zielen, nur aus den Argumenten.

Die Erkennung ist absichtlich schmal und behauptet nie, etwas sei harmlos: Alles, was nicht wörtlich und vollständig
erkannt ist (unbekannter Befehl, Variablen, Muster, Unterbefehle, Code, unbekanntes Werkzeug, Ziel nicht genannt),
setzt `unclear` mit Grund. Erkannte Wirkungen bleiben dann trotzdem sichtbar. Keine Wirkung erkannt heißt unklar.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

import nuorb_code_view as cv
import nuorb_task_redact as rd

MAX_COMMANDS = 200
MAX_DEPTH = 3
MAX_STEPS = 1000         # gelesene Befehle je Vorschau, auch in Hüllen
MAX_EFFECTS = 50         # darüber: unklar (die Argumente stehen trotzdem vollständig da)
EFFECTS = {
    "git_push": ("Git-Push", "Git push"), "git_force_push": ("Git-Push mit Überschreiben", "Git force push"),
    "delete": ("Löschen oder Verwerfen", "Delete or discard"), "permissions": ("Rechte oder Konten ändern",
                                                                               "Change permissions or accounts"),
    "privileged": ("Mit erhöhten Rechten", "With elevated privileges"),
    "deploy": ("Deployment", "Deployment"), "publish": ("Veröffentlichen", "Publish"),
    "packages": ("Pakete installieren oder entfernen", "Install or remove packages"),
    "service": ("Dienste oder System steuern", "Control services or the system"),
    "transfer": ("Daten übertragen", "Transfer data"), "write": ("Dateien schreiben", "Write files"),
    "schedule": ("Geplante Aufgabe ändern", "Change a scheduled job"),
}
UNCLEAR = {
    "unknown_tool": ("Wirkung dieses Werkzeugs ist unbekannt", "The effect of this tool is unknown"),
    "unknown_command": ("Wirkung dieses Befehls ist unbekannt", "The effect of this command is unknown"),
    "dynamic": ("Teile entstehen erst beim Ausführen (Variablen, Muster, Unterbefehle)",
                "Parts are only known when it runs (variables, patterns, nested commands)"),
    "indirect": ("Führt weitere Befehle aus", "Runs further commands"),
    "code": ("Führt Programmcode aus", "Runs program code"),
    "environment": ("Setzt Umgebungsvariablen", "Sets environment variables"),
    "unparsed": ("Nicht vollständig lesbar", "Cannot be read completely"),
    "target_implicit": ("Das Ziel steht nicht oder nur als Name in den Argumenten",
                        "The target is missing from the arguments or only named there"),
    "input": ("Verarbeitet weitere Eingaben oder Dateien", "Processes further input or files"),
    "redacted": ("Teile der Argumente sind geschwärzt oder zurückgehalten", "Parts of the arguments are hidden"),
    "not_bound": ("Keinem wartenden Aufruf eindeutig zugeordnet, die Argumente sind unbekannt",
                  "Not matched to exactly one waiting call, the arguments are unknown"),
    "too_large": ("Argumente zu groß für die Vorschau", "Arguments are too large for the preview"),
    "policy_unreachable": ("Policy-Dienst nicht erreichbar", "Policy service not reachable"),
}
_MARK = re.compile(r"⟦U\+([0-9A-F]{4,6})⟧")


# ------------------------------------------------------------------ Anzeige
def visible(text: str) -> str:
    """Umkehrbare Anzeige: Zeilenumbruch, Tabulator und normales Leerzeichen bleiben, alles Verfälschende und die
    Klammer ⟦ selbst werden zu ⟦U+XXXX⟧. Die Liste unsichtbarer Zeichen steht nur in nuorb_code_view."""
    return "".join(c if c in "\n\t " or (c != "⟦" and unicodedata.category(c)[0] not in "CZM"
                                         and not cv._UNSEEN.match(c))
                   else f"⟦U+{ord(c):04X}⟧" for c in text)


def reveal(text: str) -> str:
    """Umkehrung von visible()."""
    return _MARK.sub(lambda m: chr(int(m.group(1), 16)), text)


def args_hash(args: Any) -> str:
    """Wie nuorb_policyd.args_hash (gleiche Normalform, im Test verglichen)."""
    try:
        return hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                         allow_nan=False).encode("utf-8")).hexdigest() if isinstance(args, dict) else ""
    except (TypeError, ValueError):
        return ""


def _arguments(args: dict, flt: rd.Filter) -> list[dict]:
    out = []
    files = " ".join(str(args.get(k) or "") for k in ("path", "file_path")) + " " + " ".join(
        re.findall(r"^\*\*\* \w+ File:(.*)$", str(args.get("patch") or ""), re.M))
    secret_file = bool({"key", "secret"} & cv._file_marks(files))
    for k in sorted(args):
        v = args[k]
        raw = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
        shown = flt.card(raw)
        if secret_file and k in ("content", "old_string", "new_string", "patch") and raw:
            shown = rd.withheld("credentials")
        elif flt.names_secret(k) and v not in ("", None, [], {}):
            shown = rd.REDACTED              # das Argument selbst heißt password, token …
        out.append({"name": visible(k), "type": "text" if isinstance(v, str) else "json", "value": visible(shown),
                    "chars": len(raw), "redacted": shown != raw, "escaped": visible(raw) != raw,
                    "non_ascii": not raw.isascii()})
    return out


def _label(table: dict, code: str) -> dict[str, str]:
    de, en = table[code]
    return {"de": de, "en": en}


def unclear(codes: list[str]) -> list[dict]:
    return [{"code": c, "text": _label(UNCLEAR, c)} for c in codes]


class _Found:
    def __init__(self, flt: rd.Filter) -> None:
        self.flt = flt
        self.effects: list[dict] = []
        self.codes: list[str] = []
        self.steps = 0

    def effect(self, kind: str, action: str = "", targets: list[str] | None = None, flags: list[str] | None = None) -> None:
        e = {"type": kind, "label": _label(EFFECTS, kind), "action": visible(self.flt.card(action)),
             "targets": [visible(self.flt.card(t)) for t in targets or []],
             "flags": [visible(self.flt.card(f)) for f in flags or []]}
        if len(self.effects) >= MAX_EFFECTS:
            self.why("unparsed")
        elif e not in self.effects:
            self.effects.append(e)
        if not targets:
            self.why("target_implicit")

    def why(self, code: str) -> None:
        if code not in self.codes:
            self.codes.append(code)


# ------------------------------------------------------------------ Shell (nur lesen, nie ausführen)
def split_shell(text: str, found: _Found) -> list[list[str]]:
    """Einfache Befehle als Wortlisten. Nur Anführungszeichen, Maskierung und Trenner werden ausgewertet, alles andere
    (Variablen, Muster, Gruppen, Umleitungen, Heredocs) wird gemeldet und macht die Vorschau unklar."""
    cmds: list[list[str]] = []
    words: list[str] = []
    word: list[str] | None = None
    quote = ""
    i, n = 0, len(text)

    def put(s: str) -> None:
        nonlocal word
        if word is None:
            word = []
        word.append(s)

    def end_word() -> None:
        nonlocal word
        if word is not None:
            words.append("".join(word))
            word = None

    def end_command() -> None:
        nonlocal words
        end_word()
        if words:
            cmds.append(words)
            words = []
    while i < n:
        c = text[i]
        if quote:
            if c == quote:
                quote = ""
            elif quote == '"' and c in "$`":
                found.why("dynamic")
                put(c)
            elif quote == '"' and c == "\\" and i + 1 < n:
                i += 1
                put(text[i] if text[i] in '"\\$`' else "" if text[i] == "\n" else "\\" + text[i])
            else:
                put(c)
        elif c in "'\"":
            quote, word = c, word or []
        elif c == "\\":
            i += 1
            if i >= n:
                found.why("unparsed")
            elif text[i] != "\n":
                put(text[i])
        elif c in " \t":
            end_word()
        elif c in ";\n|&":
            end_command()
        elif c in "<>":
            end_word()
            if c == ">":
                found.effect("write", ">")
            found.why("input" if c == "<" else "unparsed")
        elif c in "(){}":
            found.why("dynamic")
            if c in "()" or (word is None and text[i + 1:i + 2] in ("", " ", "\n", ";")):
                end_command()
            else:
                put(c)
        elif c == "#" and word is None:
            found.why("unparsed")       # Kommentar: Rest der Zeile wird trotzdem gelesen, nichts fällt weg
        else:
            if c in "$`*?[~!" or ord(c) < 32:
                found.why("dynamic")
            put(c)
        i += 1
    if quote:
        found.why("unparsed")
    end_command()
    if len(cmds) > MAX_COMMANDS:
        found.why("unparsed")
    return cmds[:MAX_COMMANDS]


_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=.*", re.S)
_KEYWORDS = frozenset({"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac",
                       "function", "time", "coproc", "select", "in"})
_WRAP = frozenset({"env", "nohup", "nice", "ionice", "timeout", "stdbuf", "setsid", "xargs", "watch", "command", "exec",
                   "builtin", "chroot", "flock", "parallel", "ssh", "docker", "podman", "kubectl", "find", "busybox"})
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "fish", "ash"})
_CODE = frozenset({"python", "python3", "node", "perl", "ruby", "php", "lua", "awk", "eval", "source", ".", "make"})
_DELETE = frozenset({"rm", "rmdir", "unlink", "shred", "truncate", "wipefs", "mkfs", "dropdb"})
_RIGHTS = frozenset({"chmod", "chown", "chgrp", "setfacl", "chattr", "setcap", "usermod", "useradd", "userdel", "groupadd",
                     "groupmod", "groupdel", "gpasswd", "passwd", "chpasswd", "visudo", "adduser", "deluser"})
_TRANSFER = frozenset({"scp", "sftp", "rsync", "rclone", "nc", "ncat", "ftp"})
# Programm → {Unterbefehl: Wirkung}; "*" = jeder Aufruf
_SUB: dict[str, dict[str, str]] = {
    "npm": {"publish": "publish", "unpublish": "publish", "install": "packages", "i": "packages", "ci": "packages",
            "add": "packages", "uninstall": "packages", "update": "packages"},
    "yarn": {"publish": "publish", "add": "packages", "remove": "packages", "install": "packages"},
    "pnpm": {"publish": "publish", "add": "packages", "remove": "packages", "install": "packages"},
    "cargo": {"publish": "publish", "yank": "publish", "install": "packages"}, "twine": {"upload": "publish"},
    "gem": {"push": "publish", "yank": "publish", "install": "packages"}, "poetry": {"publish": "publish"},
    "uv": {"publish": "publish"}, "gh": {"release": "publish", "pr": "publish", "repo": "publish", "api": "transfer",
                                         "secret": "permissions", "workflow": "deploy"},
    "docker": {"push": "publish", "compose": "deploy", "stack": "deploy", "service": "deploy", "rm": "delete",
               "rmi": "delete", "volume": "delete", "system": "delete"},
    "podman": {"push": "publish", "rm": "delete", "rmi": "delete", "volume": "delete", "system": "delete"},
    "docker-compose": {"*": "deploy"},
    "kubectl": {"apply": "deploy", "create": "deploy", "replace": "deploy", "patch": "deploy", "rollout": "deploy",
                "scale": "deploy", "set": "deploy", "delete": "delete", "drain": "service"},
    "helm": {"install": "deploy", "upgrade": "deploy", "rollback": "deploy", "uninstall": "delete"},
    "terraform": {"apply": "deploy", "destroy": "delete"}, "tofu": {"apply": "deploy", "destroy": "delete"},
    "ansible-playbook": {"*": "deploy"}, "vercel": {"*": "deploy"}, "flyctl": {"deploy": "deploy"}, "fly": {"deploy": "deploy"},
    "netlify": {"deploy": "deploy"}, "wrangler": {"deploy": "deploy", "publish": "deploy"},
    "systemctl": {"*": "service"}, "service": {"*": "service"}, "reboot": {"*": "service"}, "shutdown": {"*": "service"},
    "kill": {"*": "service"}, "pkill": {"*": "service"}, "killall": {"*": "service"}, "crontab": {"*": "schedule"},
    "apt": {"*": "packages"}, "apt-get": {"*": "packages"}, "dnf": {"*": "packages"}, "yum": {"*": "packages"},
    "apk": {"*": "packages"}, "pacman": {"*": "packages"}, "zypper": {"*": "packages"}, "snap": {"*": "packages"},
    "flatpak": {"*": "packages"}, "brew": {"*": "packages"},
    "pip": {"install": "packages", "uninstall": "packages"}, "pip3": {"install": "packages", "uninstall": "packages"},
}
_GIT_DISCARD = frozenset({"clean", "reset", "rm", "filter-branch", "filter-repo", "gc", "prune", "checkout", "restore",
                          "stash", "branch", "tag", "reflog", "update-ref"})


def _operands(words: list[str]) -> list[str]:
    """Alles außer Optionen. Werte von Optionen bleiben dabei: lieber ein Ziel zu viel zeigen als eins zu wenig."""
    out, rest = [], False
    for w in words:
        if w == "--" and not rest:
            rest = True
        elif rest or not w.startswith("-") or w == "-":
            out.append(w)
    return out


def _options(words: list[str]) -> list[str]:
    return [w for w in (words[:words.index("--")] if "--" in words else words) if w.startswith("-") and w != "-"]


def _short(opts: list[str], letter: str) -> bool:
    return any(re.fullmatch(r"-[A-Za-z0-9]+", o) and letter in o for o in opts)


def _git(args: list[str], found: _Found) -> None:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-c" or args[i].startswith(("--config-env", "--exec-path")):
            found.why("environment")        # Alias, Hook oder anderes Programm möglich
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env") else 1
    if i >= len(args):
        found.why("unknown_command")
        return
    sub, rest = args[i], args[i + 1:]
    opts, ops = _options(rest), _operands(rest)
    if sub in ("push", "send-pack"):
        force = any(o.startswith(("--force", "--mirror")) for o in opts) or _short(opts, "f") \
            or any(o.startswith("+") for o in ops)
        removes = any(o.startswith(("--delete", "--mirror", "--prune")) for o in opts) or _short(opts, "d") \
            or any(o.startswith(":") for o in ops)
        flags = [f for f, on in (("force", force), ("delete", removes),
                                 ("all_branches", any(o in ("--all", "--branches", "--mirror") for o in opts)),
                                 ("tags", any(o in ("--tags", "--follow-tags", "--mirror") for o in opts))) if on]
        found.effect("git_force_push" if force else "git_push", "git " + sub, ops, flags)
        if removes:
            found.effect("delete", "git push (Remote)", ops, flags)
        if any(o not in _GIT_PUSH_KNOWN for o in opts if not o.startswith("--force")):
            found.why("unknown_command")
        # Ein Name wie origin sagt nicht, wohin es geht; ohne Zweig entscheidet die Einstellung des Repos
        if not ops or not re.match(r"[a-z+]+://|[^/]+@[^/]+:|/", ops[0]) or len(ops) < 2:
            found.why("target_implicit")
    elif sub in _GIT_DISCARD:
        found.effect("delete", "git " + sub, ops, sorted(set(opts)))
        if sub not in ("clean", "rm"):
            found.why("unknown_command")    # je nach Optionen auch nur Anzeige
    else:
        found.why("unknown_command")


_GIT_PUSH_KNOWN = frozenset({"-f", "-d", "-u", "-v", "-q", "--delete", "--mirror", "--prune", "--all", "--branches",
                             "--tags", "--follow-tags", "--set-upstream", "--verbose", "--quiet", "--dry-run", "-n"})


def _command(words: list[str], found: _Found, depth: int) -> None:
    found.steps += 1
    if found.steps > MAX_STEPS:
        found.why("unparsed")
        return
    while words and (_ASSIGN.fullmatch(words[0]) or words[0] in _KEYWORDS):
        found.why("environment" if "=" in words[0] else "dynamic")
        words = words[1:]
    if not words:
        found.why("unknown_command")
        return
    path, args = words[0], words[1:]
    name = path.rsplit("/", 1)[-1]
    if "/" in path and not re.fullmatch(r"/(usr/(local/)?)?s?bin/[^/]+", path):
        found.why("unknown_command")       # eigenes Programm, das nur so heißt
    opts, ops = _options(args), _operands(args)
    if name in ("sudo", "doas", "su", "pkexec", "runuser"):
        found.effect("privileged", name, [" ".join(args)] if args else None)
        found.why("indirect")
        _nested(args, found, depth)
    elif name in _SHELLS:
        found.why("indirect")
        if depth < MAX_DEPTH and any(_short([a], "c") for a in args) and ops:
            _shell(ops[0], found, depth + 1)
        else:
            found.why("input")
    elif name == "git":
        _git(args, found)
    elif name in _DELETE or name.startswith("mkfs."):
        found.effect("delete", name, ops, [f for f, on in (
            ("recursive", _short(opts, "r") or _short(opts, "R") or "--recursive" in opts),
            ("force", _short(opts, "f") or "--force" in opts)) if on])
    elif name == "dd":
        found.effect("delete", name, [a for a in args if a.startswith("of=")])
        found.why("input")
    elif name in _RIGHTS:
        found.effect("permissions", name, ops, ["recursive"] if _short(opts, "R") or "--recursive" in opts else [])
    elif name in _TRANSFER:
        found.effect("transfer", name, ops)
        found.why("input")
        if any(o.startswith(("--delete", "--remove")) for o in opts):
            found.effect("delete", name, ops)
    elif name in ("curl", "wget"):
        found.effect("transfer", name, ops, ["upload"] if any(
            o.startswith(("--data", "--form", "--upload", "--json", "--post", "--body", "--request", "--method"))
            for o in opts) or any(_short(opts, x) for x in "dFTX") else [])
        found.why("input")
    elif name in ("tee", "cp", "mv", "ln", "install", "touch", "mkdir"):
        found.effect("write", name, ops)
        if name in ("mv", "cp", "ln", "install"):
            found.why("unknown_command")   # kann Vorhandenes ersetzen, das die Argumente nicht zeigen
    elif name in _SUB:
        table = _SUB[name]
        sub = next((o for o in ops if o in table), None)
        if "*" in table:
            found.effect(table["*"], name, ops)
            found.why("unknown_command")   # auch reine Anzeige möglich (systemctl status)
        elif sub is not None:
            found.effect(table[sub], f"{name} {sub}", [o for o in ops if o != sub])
            found.why("input")             # das Ergebnis hängt von Dateien im Ordner ab (Manifest, Chart, Paket)
        else:
            found.why("unknown_command")
        if name in _WRAP:
            _nested(args, found, depth)
    elif name in _WRAP:
        found.why("indirect")
        if name == "find" and "-delete" in args:
            found.effect("delete", "find -delete", ops)
        _nested(args, found, depth)
    elif name in _CODE or re.fullmatch(r"python3?\.\d+", name):
        found.why("code")
        m = args.index("-m") if "-m" in args else -1
        if 0 <= m < len(args) - 1:
            _nested(args[m + 1:], found, depth)
    else:
        found.why("unknown_command")


def _nested(args: list[str], found: _Found, depth: int) -> None:
    """Hülle (sudo, env, xargs, ssh …): jede Stelle könnte der innere Befehl sein. Gesucht werden nur Wirkungen, die
    Vorschau bleibt unklar. Ein Argument mit Leerzeichen wird auch als eigener Befehl gelesen."""
    if depth >= MAX_DEPTH:
        found.why("unparsed")
        return
    for i, a in enumerate(args[:50]):
        name = a.rsplit("/", 1)[-1]
        if " " in a or "\n" in a:
            _shell(a, found, depth + 1)
        elif name in _SHELLS or name == "git" or name in _DELETE or name in _RIGHTS or name in _TRANSFER or name in _SUB:
            _command(args[i:], found, depth + 1)


def _shell(text: str, found: _Found, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        found.why("unparsed")
        return
    for words in split_shell(text, found):
        _command(words, found, depth)


# ------------------------------------------------------------------ Werkzeuge
def _patch(text: str, found: _Found) -> None:
    for kind, name in re.findall(r"^\*\*\* (Add|Update|Delete|Move) File:(.*)$", text, re.M):
        found.effect("delete" if kind == "Delete" else "write", f"{kind} File", [name.strip()])
    if not found.effects:
        found.why("unparsed")


def analyze(tool: str, args: dict, flt: rd.Filter) -> _Found:
    found = _Found(flt)
    known: set[str] = set()
    if tool == "terminal" and isinstance(args.get("command"), str):
        known = {"command", "workdir", "timeout", "background", "pty", "notify", "heartbeat", "persist_on_release"}
        _shell(args["command"], found)
    elif tool == "write_file" and isinstance(args.get("path"), str):
        known = {"path", "content"}
        found.effect("write", tool, [args["path"]])
    elif tool == "patch":
        known = {"path", "old_string", "new_string", "replace_all", "mode", "patch"}
        if isinstance(args.get("path"), str) and args["path"]:
            found.effect("write", tool, [args["path"]])
        if isinstance(args.get("patch"), str) and args["patch"]:
            _patch(args["patch"], found)
    elif tool == "execute_code":
        found.why("code")
    elif tool == "cronjob_manage":
        found.effect("schedule", str(args.get("action") or ""),
                     [str(args[k]) for k in ("job_id", "name") if args.get(k)])
        found.why("unknown_tool")
    else:
        found.why("unknown_tool")
    base = args.get("workdir")
    if not (isinstance(base, str) and base.startswith("/")) and any(
            e["type"] in ("delete", "permissions", "write") and any(not t.startswith("/") for t in e["targets"])
            for e in found.effects):
        found.why("target_implicit")   # relatives Ziel, der Arbeitsordner steht nicht in den Argumenten
    if known and set(args) - known:
        found.why("unknown_tool")      # Argument, dessen Bedeutung hier unbekannt ist
    if not found.effects and not found.codes:
        found.why("unknown_command")
    return found


_FLAGS = frozenset({"force", "delete", "all_branches", "tags", "recursive", "upload"})


def build(tool: str, args: dict, flt: rd.Filter | None = None) -> dict:
    """Vorschau eines eindeutig zugeordneten Aufrufs."""
    flt = flt or rd.Filter()
    try:
        found = analyze(tool, args, flt)
    except (RecursionError, ValueError, IndexError, TypeError):   # die Argumente werden trotzdem ganz gezeigt
        found = _Found(flt)
        found.why("unparsed")
    shown = _arguments(args, flt)
    if any(a["redacted"] for a in shown):
        # Ein Ziel ist ein einzelnes Wort ohne Zusammenhang (curl -u name:wort). Es bleibt nur stehen, wenn es auch im
        # geschwärzten Argument noch steht; lieber ein Ziel zu viel geschwärzt, die Wirkung selbst bleibt sichtbar.
        text = "\n".join(a["value"] for a in shown)
        for e in found.effects:
            e["targets"] = [t if t in text else rd.REDACTED for t in e["targets"]]
            e["flags"] = [f if f in _FLAGS or f in text else rd.REDACTED for f in e["flags"]]
    hidden = any(a["redacted"] for a in shown) or any(rd.filtered(found.effects).values())
    if hidden:
        found.why("redacted")
    return {"tool": visible(tool), "arguments": shown, "complete": not hidden,
            "args_sha256": None if hidden else args_hash(args), "effects": found.effects,
            "unclear": bool(found.codes), "unclear_reasons": unclear(found.codes)}


def unavailable(code: str) -> dict:
    """Keine Vorschau möglich: nie leer und damit scheinbar harmlos, immer unklar mit Grund."""
    return {"tool": None, "arguments": [], "complete": False, "args_sha256": None, "effects": [], "unclear": True,
            "unclear_reasons": unclear([code])}
