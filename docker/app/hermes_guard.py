"""NuOrb-Server: Prüfung vor dem Start des Hermes-Gateways (v0.7.4, v0.7.8: alle Ausführungskanäle, fail closed).

Liest Hermes seine config.yaml nicht (Rechte, kaputte Datei) oder fehlen dort NuOrbs Grenzen, startet Hermes mit
Standardeinstellungen: alle Werkzeuge, keine Bestätigungen. Das darf nie passieren. Darum prüft dieses Skript als
hermes, bevor das Gateway startet (Wrapper /opt/nuorb/guard/hermes):
  - config.yaml ist lesbar und gültiges YAML,
  - hooks.pre_tool_call enthält den NuOrb-Hook mit fail_closed und Matcher .*, hooks.post_tool_call den NuOrb-Hook
    mit Matcher .*, beide stehen in Hermes' Hook-Allowlist (sonst laufen sie ohne Rückfrage nicht),
  - platform_toolsets: jede bekannte Plattform genau wie NuOrbs Profil für den Modus (enger Standard oder
    „extended“), unbekannte Plattform-Schlüssel leer (Default-deny, H1),
  - agent.disabled_toolsets enthält NuOrbs Sperren für den Modus (gilt auch für Cron-Jobs mit eigener
    enabled_toolsets-Liste und für Unteragenten),
  - approvals: cron_mode, unattended_mode, single_query_mode nicht „approve“, mode nicht „off“,
  - cron.allow_agent_scheduling nicht an, das Plugin nuorb-guard nicht abgeschaltet, kein HERMES_YOLO_MODE,
  - im engen Modus kein Cron-Job mit Skript, no_agent oder Monitor-Skript (die laufen ohne Modell und ohne Hooks),
  - A1: maßgeblich ist der Modus aus mode.json des Policy-Dienstes, nicht config.yaml (gehört hermes). Im engen Modus
    keine Ausführung ohne Werkzeugaufruf: fremde stdio-MCP-Server, plugins.enabled, Plugin-Ordner, inline_shell,
    hooks_auto_accept, quick_commands exec, Gateway-Hooks, fremde Hook-Zustimmungen, ssh-Konfiguration mit
    ProxyCommand/LocalCommand/KnownHostsCommand/Match exec, security.allow_lazy_installs, PATH in .env; eigene
    stdio-MCP-Server nur mit Freigabe im Panel (mcp-allow.json, mit Datei-Hashes) (nuorb_common.config_exec_problems,
    file_exec_problems). In jedem Modus: kein Schatten-Plugin der Wache, kein LD_*/YOLO/SAFE in Umgebung oder .env,
  - der Policy-Dienst antwortet (sonst würde jeder Werkzeugaufruf ohnehin blockiert).
Exit 0 = starten. Sonst Grund auf stderr, Exit 1 (der Wrapper wartet und s6 versucht es neu); die Marke für den Healthcheck
setzt und löscht nur der Start im s6-Slot (supervised_start), nie ein anderer abgelehnter Aufruf.
"""
from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

# python -I nimmt den Ordner des Skripts nicht in sys.path auf; nuorb_common liegt daneben (im Image, nur root schreibt)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nuorb_common as jc  # noqa: E402

DATA = Path(os.environ.get("HERMES_HOME", "/opt/data"))
MARK = Path(os.environ.get("NUORB_GUARD_MARK", "/run/nuorb-guard/blocked"))
POLICY_CMD = jc.POLICY_CMD
TRUTHY = {"1", "true", "yes", "on"}
GUARD_PLUGIN = {"nuorb-guard", "nuorb_guard"}


def _list(v) -> list[str] | None:
    return [str(x) for x in v] if isinstance(v, list) else None


def mode_of(pt: dict) -> str | None:
    api = _list(pt.get("api_server"))
    if api is None:
        return None
    for mode, want in jc.TOOLSETS.items():
        if set(api) == set(want):
            return mode
    return None


def toolset_problems(cfg: dict, data_dir: Path = DATA, policy_mode: str | None = None) -> list[str]:
    """policy_mode: Modus aus mode.json (Policy-Dienst, gehört nuorb), maßgeblich. Sagt config.yaml (von hermes
    schreibbar) „erweitert“, mode.json aber „eng“, startet nichts. Eng ist, wenn eines von beiden eng sagt."""
    out = []
    p = cfg.get("platform_toolsets")
    pt: dict = p if isinstance(p, dict) else {}
    mode = mode_of(pt)
    pmode = policy_mode or jc.policy_mode()
    if mode is None:
        out.append(f"platform_toolsets.api_server is neither the narrow default nor extended: {pt.get('api_server')!r}")
        mode = "narrow"
    elif mode == "extended" and pmode != "extended":
        out.append("config.yaml has extended tools, but NuOrb's tool mode (policy mode.json) is narrow")
        mode = "narrow"
    strict = mode == "narrow"
    out += jc.config_exec_problems(cfg, strict)
    out += file_exec_problems(data_dir, strict, cfg)
    if out and mode_of(pt) is None:
        return out
    want = jc.platform_profiles(mode)
    for plat, val in want.items():
        got = _list(pt.get(plat))
        if got is None or set(got) != set(val):
            out.append(f"platform_toolsets.{plat} must be {val!r} in {mode} mode, found {pt.get(plat)!r}")
    for plat in pt:
        if plat not in want and _list(pt.get(plat)) != []:
            out.append(f"platform_toolsets.{plat} (unknown platform) must be an empty list, found {pt.get(plat)!r}")
    agent = cfg.get("agent") if isinstance(cfg.get("agent"), dict) else {}
    disabled = set(_list(agent.get("disabled_toolsets")) or [])
    missing = [t for t in jc.disabled_toolsets(mode) if t not in disabled]
    if missing:
        out.append(f"agent.disabled_toolsets lacks {', '.join(missing)} ({mode} mode)")
    appr = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
    for key in jc.APPROVAL_LIMITS:   # Hermes liest alles außer approve/off/allow/yes als deny (approval_context.py:369-376)
        if str(appr.get(key, "deny")).lower().strip() in {"approve", "off", "allow", "yes", "true"}:
            out.append(f"approvals.{key} must be deny (unattended runs must never approve)")
    if str(appr.get("mode", "manual")).lower().strip() in {"off", "false", "no", "0"}:
        out.append("approvals.mode must not be off")
    cron = cfg.get("cron") if isinstance(cfg.get("cron"), dict) else {}
    if cron.get("allow_agent_scheduling"):
        out.append("cron.allow_agent_scheduling must be off")
    if strict:
        out += cron_job_problems(data_dir)
    return out


def file_exec_problems(data_dir: Path, strict: bool, cfg: dict | None = None) -> list[str]:
    """Ausführung ohne Werkzeugaufruf über Dateien unter /opt/data (A1, siehe nuorb_common): Schatten-Plugin der Wache
    und .env in jedem Modus, im engen Modus zusätzlich Plugin-Ordner, Gateway-Hooks und fremde Hook-Zustimmungen."""
    out = []
    for d in jc.shadow_plugin_dirs(data_dir):
        out.append(f"plugin folder {d} shadows NuOrb's bundled nuorb-guard plugin")
    for name in jc.ENV_FILES:   # A1 Runde 2: .env und .op.env, eng mit Erlaubnisliste und strenger Zeilenform
        for _, why in jc.env_violations(data_dir / name, strict):
            out.append(f"{name} {why} (not allowed{' in narrow mode' if strict else ''})")
    if not strict:
        return out
    for r in jc.webhook_script_routes(data_dir):
        out.append(f"webhook route {r} in webhook_subscriptions.json runs a script, not allowed in narrow mode")
    shadow = set(jc.shadow_plugin_dirs(data_dir))
    for d in jc.user_plugin_dirs(data_dir):
        if d not in shadow:
            out.append(f"plugin folder {d} is not allowed in narrow mode (plugins run without a tool call)")
    for d in jc.gateway_hook_dirs(data_dir):
        out.append(f"gateway hook {d} is not allowed in narrow mode (handler.py runs inside the gateway)")
    for f, why in jc.ssh_exec_files(data_dir):
        out.append(f"ssh config {f} runs commands ({why}), not allowed in narrow mode")
    try:
        allow = json.loads((data_dir / "shell-hooks-allowlist.json").read_text(encoding="utf-8")).get("approvals") or []
    except (OSError, ValueError, AttributeError):
        allow = []
    for e in allow if isinstance(allow, list) else []:
        if isinstance(e, dict) and not jc.own_hook_approval(e):
            out.append(f"shell hook {e.get('event')} {str(e.get('command'))[:120]!r} is approved in "
                       "shell-hooks-allowlist.json, not allowed in narrow mode")
    return out


def cron_job_problems(data_dir: Path) -> list[str]:
    """Jobs, die Code ohne Modell und ohne Hooks ausführen (H:cron/scheduler.py:1464 _run_no_agent_job, Skript und
    Monitor-Skript je Lauf), gibt es im engen Modus nicht. Angelegt werden können sie dort nicht (der Policy-Dienst
    lehnt ab); ein Job aus dem erweiterten Modus wird beim Start im engen Modus entschärft (reset_exec_files)."""
    try:
        _, jobs = jc.cron_jobs(data_dir)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        return [f"cron/jobs.json not readable ({exc.__class__.__name__})"]
    out = []
    for j in jobs:
        if (risky := jc.cron_job_risk(j)):
            out.append(f"cron job {j.get('id') or j.get('name') or '?'} runs a script ({', '.join(risky)}), not allowed "
                       "in narrow mode: restart the container (NuOrb pauses it) or switch to extended tools")
    return out


def env_problems(env=os.environ) -> list[str]:
    out = []
    if str(env.get("HERMES_YOLO_MODE", "")).lower() in TRUTHY:
        out.append("HERMES_YOLO_MODE is set (would approve every flagged action)")
    if str(env.get("HERMES_SAFE_MODE", "")).lower() in TRUTHY:
        out.append("HERMES_SAFE_MODE is set (would skip the nuorb-guard plugin)")
    # A1: Lader-Variablen liefen in jedem Kindprozess des Gateways, auch im Policy-Hook
    for k in sorted(k for k in env if k.upper().startswith(jc.ENV_NEVER_PREFIX) and env.get(k)):
        out.append(f"{k} is set in the environment (would run code in every child process)")
    # Der Wrapper (/opt/nuorb/guard/hermes) nimmt die Einrichtungswerte heraus; stehen sie noch da, startet nichts
    left = sorted(k for k in env if k.startswith("NUORB_INIT_"))
    if left:
        out.append(f"setup values {', '.join(left)} still in the environment (would reach tool subprocesses)")
    return out


def slot_problems(env=os.environ) -> list[str]:
    """Verteidigung in der Tiefe (A1-Folge): startet s6 das Gateway (HERMES_S6_SUPERVISED_CHILD=1), muss sein Slot
    unter /run/hermes-service root gehören und der Vorlage im Image entsprechen (profile-gateways/run legt ihn vor
    jedem s6-svscan fest). Ein umgeschriebenes run-Skript ruft diesen Guard zwar meist gar nicht erst auf; hier
    fällt aber jede halbe Manipulation auf (Slot hermes-eigen, Skript geändert, Hardlink)."""
    if env.get("HERMES_S6_SUPERVISED_CHILD") != "1":
        return []
    try:
        import nuorb_fsops
        p = nuorb_fsops.slot_problem()
    except Exception as exc:   # noqa: BLE001 (nicht prüfbar: nicht starten)
        p = f"gateway slot not checkable ({exc.__class__.__name__})"
    return [p] if p else []


# ------------------------------------------------------------------ A1-1/A1-8 (Review Runde 2): Profile, Startaufruf
# NuOrb nutzt nur das Standardprofil. Hermes startet Profile unter profiles/ selbst oder bedient sie im Standard-Gateway
# mit (H:hermes_cli/container_boot.py:88-157, eigene config.yaml, Cron, Plugins, die NuOrb nicht prüft); ein Aufruf
# mit -p/--profile anderswo im argv wählt ein Profil (H:hermes_cli/_parser.py:440-480). nuorb-init und
# reset_exec_files legen beides beiseite (nuorb_fsops.quarantine_hermes_paths), der Guard startet nichts, solange es
# noch da ist. Im engen Modus ebenso scripts/ und .local/bin (Programme, die Hermes ohne Werkzeugaufruf startet).
GATEWAY_INFO = frozenset({"status", "list", "stop", "start", "setup", "install", "uninstall", "migrate",
                          "migrate-legacy"})   # starten selbst kein Gateway (start/stop: s6-svc auf den Slot)
RUN_FLAGS = frozenset({"--replace", "-v", "-vv", "-vvv", "--verbose", "-q", "--quiet", "--no-supervise"})
FOREGROUND_NAMES = ("HERMES_GATEWAY_NO_SUPERVISE", "HERMES_S6_SUPERVISED_CHILD")   # .env lädt Hermes vor der Weiche


def _has_entries(p: Path) -> bool:
    try:
        os.lstat(p)
        if p.is_symlink() or not p.is_dir():
            return True
        with os.scandir(p) as it:
            return any(True for _ in it)
    except FileNotFoundError:
        return False
    except OSError:
        return True   # nicht lesbar: lieber melden


def profile_problems(data_dir: Path = DATA, strict: bool = True) -> list[str]:
    """Hermes-Profile (jeder Modus) und, im engen Modus, nicht leere scripts/ und .local/bin."""
    out = []
    root = data_dir / "profiles"
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        out.append(f"{root} is not a plain folder (Hermes profiles are not used by NuOrb)")
    elif root.is_dir():
        try:
            names = sorted(os.listdir(root))
        except OSError as exc:
            names = []
            out.append(f"{root} not readable ({exc.__class__.__name__})")
        for n in names:
            if (root / n).is_dir():
                out.append(f"Hermes profile {root / n} is not allowed (NuOrb uses only the default profile; a profile "
                           "brings its own config.yaml, cron jobs and plugins): restart the container (NuOrb moves it "
                           "to nuorb-quarantine)")
    ap = data_dir / "active_profile"
    try:
        sticky = ap.read_text(encoding="utf-8-sig").strip() if not ap.is_symlink() else "?"
    except FileNotFoundError:
        sticky = ""
    except (OSError, UnicodeError):
        sticky = "?"
    if sticky not in ("", "default"):
        out.append(f"{ap} selects Hermes profile {sticky[:40]!r} (only the default profile is allowed)")
    if strict:
        for rel in ("scripts", ".local/bin"):
            if _has_entries(data_dir / rel):
                out.append(f"{data_dir / rel} is not empty, not allowed in narrow mode (Hermes runs programs from "
                           "there without a tool call)")
        try:
            import nuorb_fsops
            gens = nuorb_fsops.install_generations(str(data_dir))
        except Exception as exc:   # noqa: BLE001 (nicht prüfbar: nicht starten)
            gens = [f"installs ({exc.__class__.__name__})"]
        for gname in gens:
            out.append(f"dependency generation {data_dir / gname} is active, not allowed in narrow mode (Hermes loads "
                       "it into every process, .pth files included): restart the container (NuOrb moves it to "
                       "nuorb-quarantine, Hermes then uses its sealed environment)")
    return out


def _profile_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """(argv ohne -p/--profile default, Probleme). Hermes sucht das Profil im ganzen argv (_parser.py:440-480)."""
    out, rest, i = [], [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("-p", "--profile"):
            val = argv[i + 1] if i + 1 < len(argv) else ""
            if val.strip().casefold() != "default":
                out.append(f"{a} {val[:40]!r}: only the default Hermes profile is allowed")
            i += 2
            continue
        if a.startswith("--profile="):
            if a.split("=", 1)[1].strip().casefold() != "default":
                out.append(f"{a[:60]!r}: only the default Hermes profile is allowed")
        elif (a.startswith("-p") and not a.startswith("--")) or a.startswith("--prof"):
            out.append(f"{a[:60]!r}: profile option not allowed")
        else:
            rest.append(a)
        i += 1
    return rest, out


def launch_kind(argv: list[str]) -> str | None:
    """None: kein Gateway-Aufruf. "info": Gateway-Befehl, der selbst keins startet. "launch": alles andere mit dem
    Wort gateway (run, bare gateway, restart, ensure, Unbekanntes), vorsichtig gezählt."""
    rest, _ = _profile_args(argv)
    if "gateway" not in rest:
        return None
    after = rest[rest.index("gateway") + 1:]
    sub = next((a for a in after if not a.startswith("-")), None)
    return "info" if sub in GATEWAY_INFO else "launch"


def launch_problems(argv: list[str], env=os.environ, data_dir: Path = DATA) -> tuple[list[str], bool]:
    """Prüfung eines Aufrufs über den Wrapper /opt/nuorb/guard/hermes. (Probleme, volle Prüfung nötig).
    Ein startender Gateway-Aufruf muss genau „gateway [run [Optionen]]“ sein (Optionen aus RUN_FLAGS, -p default
    erlaubt): keine globalen Optionen davor (--yolo, --safe-mode, --ignore-user-config, --accept-hooks, -t …), kein
    Profil. Volle Prüfung (problems), wenn s6 ihn startet oder er im Vordergrund liefe (--no-supervise oder ein
    Name aus FOREGROUND_NAMES in Umgebung, .env oder .op.env); sonst leitet Hermes ihn an den Slot weiter, der
    wieder hier landet (H:hermes_cli/gateway.py:4818-4829)."""
    kind = launch_kind(argv)
    if kind is None:
        return [], False
    rest, out = _profile_args(argv)
    if kind == "info":
        return out, False
    home = env.get("HERMES_HOME")
    if home and os.path.realpath(home) != os.path.realpath(data_dir):
        out.append(f"HERMES_HOME={home[:80]} is not {data_dir} (only the default Hermes profile is allowed)")
    if rest[:1] != ["gateway"] or (len(rest) > 1 and rest[1] != "run") or not set(rest[2:]) <= RUN_FLAGS:
        out.append(f"gateway start {' '.join(argv)[:200]!r} not allowed (only: gateway run [{' '.join(sorted(RUN_FLAGS))}])")
    full = env.get("HERMES_S6_SUPERVISED_CHILD") == "1" or "--no-supervise" in rest
    full = full or any(str(env.get(k, "")).strip() for k in FOREGROUND_NAMES)
    for f in (".env", ".op.env"):
        try:
            text = (data_dir / f).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError:
            full = True
            continue
        full = full or any(k in text for k in FOREGROUND_NAMES)
    return out, full


def service_problem(path: str | None = None, timeout: float = 3.0) -> str | None:
    """Antwortet der Policy-Dienst auf ping? Sonst würde jeder Werkzeugaufruf blockiert; besser nicht starten."""
    path = path or str(jc.POLICY_SOCKET)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(b'{"op": "ping"}\n')
            buf = b""
            while not buf.endswith(b"\n") and len(buf) < 4096:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
        if json.loads(buf.decode()).get("pong") is True:
            return None
        return "NuOrb policy service gave an unexpected answer"
    except (OSError, ValueError, AttributeError) as exc:
        return f"NuOrb policy service not reachable at {path} ({exc.__class__.__name__})"


def problems(data_dir: Path = DATA, check_service: bool = True) -> list[str]:
    try:
        import yaml  # type: ignore[import-untyped]
        cfg = yaml.safe_load((data_dir / "config.yaml").read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"config.yaml is not readable ({exc.__class__.__name__}: {exc.strerror or exc})"]
    except Exception as exc:   # YAML-Fehler
        return [f"config.yaml is not valid YAML ({exc.__class__.__name__})"]
    if not isinstance(cfg, dict):
        return ["config.yaml is empty or not a mapping"]
    out = []
    h = cfg.get("hooks")
    hooks: dict = h if isinstance(h, dict) else {}
    pre = [h for h in hooks.get("pre_tool_call") or [] if isinstance(h, dict) and h.get("command") == f"{POLICY_CMD} pre"]
    post = [h for h in hooks.get("post_tool_call") or [] if isinstance(h, dict) and h.get("command") == f"{POLICY_CMD} post"]
    if not pre or pre[0].get("fail_closed") is not True:
        out.append("NuOrb policy hook pre_tool_call (fail_closed) is missing")
    elif str(pre[0].get("matcher", ".*")) != jc.POLICY_PRE:
        out.append(f"NuOrb policy hook pre_tool_call must match every tool ({jc.POLICY_PRE})")
    if not post:
        out.append("NuOrb policy hook post_tool_call is missing")
    elif str(post[0].get("matcher", ".*")) != jc.POLICY_POST:
        out.append(f"NuOrb policy hook post_tool_call must match every tool ({jc.POLICY_POST})")
    try:
        allow = json.loads((data_dir / "shell-hooks-allowlist.json").read_text(encoding="utf-8")).get("approvals") or []
    except (OSError, ValueError, AttributeError):
        allow = []
    for ev, arg in (("pre_tool_call", "pre"), ("post_tool_call", "post")):
        if not any(isinstance(e, dict) and e.get("event") == ev and e.get("command") == f"{POLICY_CMD} {arg}" for e in allow):
            out.append(f"NuOrb policy hook {arg} is not in shell-hooks-allowlist.json")
    out += slot_problems()
    pmode = jc.policy_mode()
    out += profile_problems(data_dir, pmode != "extended")
    out += toolset_problems(cfg, data_dir, pmode)
    out += env_problems()
    strict = pmode != "extended" or mode_of(cfg.get("platform_toolsets") if isinstance(cfg.get("platform_toolsets"), dict) else {}) != "extended"
    if strict:
        out += [f"{k} is set in the environment (not allowed in narrow mode)" for k in jc.ENV_NARROW
                if str(os.environ.get(k, "")).lower() in TRUTHY]
    if check_service and (svc := service_problem()):
        out.append(svc)
    return out


def supervised_start(env=os.environ) -> bool:
    """Start aus dem s6-Slot? Nur dann gehört die Marke für den Healthcheck diesem Aufruf (schreiben und löschen).
    Die Slot-Vorlage (root, /opt/nuorb/gateway-slot/run) setzt HERMES_S6_SUPERVISED_CHILD=1. Ein Prozess als hermes kann
    den Namen selbst setzen (Umgebung gehört dem Aufrufer); er erreicht damit nur „ungesund“ (fail closed) oder, mit
    bestandener Prüfung, das Löschen einer Marke, die die nächste Prüfung im Slot wieder schreibt. Beides setzt Code als
    hermes voraus, im engen Modus also einen Werkzeugaufruf. Andere abgelehnte Aufrufe (Wrapper, Vordergrund über
    .env, ein hermes-Prozess mit -p …): Exit 1 und Meldung auf stderr, ohne Marke, das laufende Gateway bleibt gesund.
    Der Container-Befehl leitet an den Slot weiter; liefe er im Vordergrund und würde abgelehnt, endet der Container."""
    return env.get("HERMES_S6_SUPERVISED_CHILD") == "1"


def _set_mark(msg: str | None) -> None:
    try:
        if msg is None:
            MARK.unlink(missing_ok=True)
        else:
            MARK.parent.mkdir(parents=True, exist_ok=True)
            MARK.write_text(msg[:4000] + "\n", encoding="utf-8")
    except OSError:
        pass


def launch_main(argv: list[str], env=os.environ) -> int:
    """Wrapper: hermes_guard.py launch <argv von hermes>. Exit 0 = Aufruf darf an Hermes gehen."""
    try:
        found, full = launch_problems(argv, env)
    except Exception as exc:   # noqa: BLE001 (nicht prüfbar: nicht starten)
        found, full = [f"hermes call not checkable ({exc.__class__.__name__})"], False
    mark = supervised_start(env)
    if found:
        msg = "; ".join(found)
        print(f"[nuorb-guard] NOT running hermes {' '.join(argv)[:200]}: {msg}", file=sys.stderr, flush=True)
        if mark and launch_kind(argv) == "launch":
            _set_mark(msg)
        return 1
    return main(mark=mark) if full else 0


def main(mark: bool = True) -> int:
    """Volle Prüfung. mark: Marke für den Healthcheck setzen bzw. löschen (nur der Start im s6-Slot)."""
    found = problems()
    if not found:
        if mark:
            _set_mark(None)
        return 0
    msg = "; ".join(found)
    print(f"[nuorb-guard] NOT starting the Hermes gateway: {msg}. Hermes would otherwise run without NuOrb's tool "
          "limits. Restart the container (nuorb-init and first_run repair hooks and tool lists) or check the file.",
          file=sys.stderr, flush=True)
    if mark:
        _set_mark(msg)
    return 1


if __name__ == "__main__":
    sys.exit(launch_main(sys.argv[2:]) if sys.argv[1:2] == ["launch"] else main(mark=supervised_start()))
