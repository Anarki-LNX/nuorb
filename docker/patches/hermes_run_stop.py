"""NuOrb-Server: schmaler Patch an Hermes beim Bauen des Images (v0.7.8): Ein Stopp beendet alles, was zum Lauf gehört.

Hermes koppelt Unteragenten (delegate_task) vom Lauf ab. Ein Stopp über /v1/runs erreicht sie dann nicht: „Background
delegations are not the turn: they keep running“ (gateway/session_authority.py, interrupt). Der Lauf ist schon fertig
oder abgebrochen gemeldet, und sie rufen weiter Modell und Werkzeuge auf. Mit Session-Authority beendet stop_run
(gateway/platforms/api_server_authority_runs.py) auch die Hintergrundprozesse des Laufs nicht. Befund B2.

1. tools/delegate_tool_dispatch.py, _run_batch: Unteragenten laufen immer im Lauf des Elternagenten (Hermes' eigener Weg
   _execute_and_aggregate). Sie folgen seinem Stopp, und der Lauf endet erst nach ihnen. Das hängt weder von einer
   Einstellung noch von der gespeicherten Form von delegate_task in alten Sitzungen ab. Was nur abgekoppelt laufen darf
   (detached_only), wird abgelehnt.
2. gateway/run_turn_runner.py, TurnRunner.run_sync: Wurde genau dieser Lauf gestoppt, endet er erst, wenn seine
   Werkzeuge, Unteragenten und Prozesse beendet sind (tools/nuorb_run_stop.py, das liegt in patches/).
3. tools/environments/ssh.py (Coding-Sandbox), tools/environments/local.py und tools/process_registry.py (Container):
   Befehle tragen die Kennung ihres Laufs. Ein Stopp findet daran auch abgekoppelte Prozesse.

Der Build bricht ab, wenn eine Stelle nicht genau einmal so im Hermes-Code steht (etwa nach einem Hermes-Update). Dann
bleiben alle Dateien unverändert.
"""
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else "/opt/hermes")

DISPATCH_OLD = '''    if batch.detached_only or (background and not session_joins_delegation(batch.parent_agent)):
        return _dispatch_background(batch)
    return json.dumps(_execute_and_aggregate(batch), ensure_ascii=False)
'''
DISPATCH_NEW = '''    # NuOrb-Patch: nie vom Lauf abkoppeln, sonst erreicht ein Stopp die Unteragenten nicht
    if batch.detached_only:
        return _refuse_detached_only(batch, "NuOrb runs subagents only inside the current run")
    result = _execute_and_aggregate(batch)
    if background and not session_joins_delegation(batch.parent_agent) and isinstance(result, dict):
        result["note"] = ("NuOrb runs subagents inside this run: they have finished and their results are included "
                          "above. Nothing is running in the background.")
    return json.dumps(result, ensure_ascii=False)
'''
DISPATCH_HEAD = "def _run_batch(batch: _Batch, background: bool) -> str:\n"

TURN_OLD = '''                try:
                    result = self._run_sync_scoped()
                finally:
                    persist_turn_cwd(self._runner, self._ctx.session_key, cwd_owner)
'''
TURN_NEW = '''                try:
                    from tools import nuorb_run_stop   # NuOrb-Patch
                    with nuorb_run_stop.run(self._ctx, self._approval_owner):
                        result = self._run_sync_scoped()
                finally:
                    persist_turn_cwd(self._runner, self._ctx.session_key, cwd_owner)
'''
TURN_HEAD = "    def run_sync(self):\n"
# Befehle tragen die Kennung des Laufs. Die Variable bleibt aus dem gespeicherten Zustand der Shell
# heraus (Hermes' eigener Weg für solche Namen), sonst bekäme ein späterer Lauf eine alte Kennung.
SSH_HEAD = "class SSHEnvironment(BaseEnvironment):"
SSH_OLD = '''        cmd = self._build_ssh_command(send_env=values) + bash_argv(shlex.quote(prepend_unset(cmd_string, unset_names)), login)
'''
SSH_NEW = '''        from tools.nuorb_run_stop import mark   # NuOrb-Patch
        cmd = (self._build_ssh_command(send_env=values) + mark(self)
               + bash_argv(shlex.quote(prepend_unset(cmd_string, unset_names)), login))
'''
SSH_RUN = "    def _run_bash(self, cmd_string: str, *, login: bool = False, timeout: int = 120,\n"
SSH_NAMES = '''    def _snapshot_excluded_passthrough_names(self) -> tuple[str, ...]:
        return (*super()._snapshot_excluded_passthrough_names(), "NUORB_RUN")   # NuOrb-Patch

'''
LOCAL_HEAD = "    def _snapshot_excluded_passthrough_names(self) -> tuple[str, ...]:\n"
LOCAL_OLD = "        return tuple(sorted({*super()._snapshot_excluded_passthrough_names(), *session_env_names(), *declared}))\n"
LOCAL_NEW = '''        return tuple(sorted({"NUORB_RUN", *super()._snapshot_excluded_passthrough_names(),   # NuOrb-Patch
                             *session_env_names(), *declared}))
'''
LOCAL_ENV_OLD = "        run_env = _make_run_env(self.env)\n"
LOCAL_ENV_NEW = LOCAL_ENV_OLD + '''        from tools.nuorb_run_stop import local_mark   # NuOrb-Patch
        run_env.update(local_mark())
'''
REG_HEAD = "    def _spawn_env(env_vars: dict) -> dict:\n"
REG_OLD = '''        env["PYTHONUNBUFFERED"] = "1"
        return env
'''
REG_NEW = '''        env["PYTHONUNBUFFERED"] = "1"
        from tools.nuorb_run_stop import local_mark   # NuOrb-Patch
        env.update(local_mark())
        return env
'''


def fail(path: Path) -> None:
    sys.exit(f"NuOrb patch: expected block not found exactly once in {path} (Hermes changed?), refusing to build")


def patched(path: Path, head: str, old: str, new: str, need: tuple[str, ...] = ()) -> str:
    src = path.read_text(encoding="utf-8")
    if any(src.count(x) != 1 for x in (head, old)) or any(x not in src for x in need) or "nuorb" in src \
            or not src.index(head) < src.index(old) \
            or any(x in src[src.index(head) + len(head):src.index(old)] for x in ("\ndef ", "\n    def ", "\nclass ")):
        fail(path)   # die Stelle liegt nicht in genau dieser Funktion
    return src.replace(old, new)


dispatch, turn, ssh, local, registry = (ROOT / x for x in (
    "tools/delegate_tool_dispatch.py", "gateway/run_turn_runner.py", "tools/environments/ssh.py",
    "tools/environments/local.py", "tools/process_registry.py"))
done = {
    dispatch: patched(dispatch, DISPATCH_HEAD, DISPATCH_OLD, DISPATCH_NEW,
                      ("def _refuse_detached_only(", "def _execute_and_aggregate(")),
    turn: patched(turn, TURN_HEAD, TURN_OLD, TURN_NEW, ("    _approval_owner = None\n",)),
    ssh: patched(ssh, SSH_RUN, SSH_OLD, SSH_NEW, ("    def _run_ssh(self, remote_cmd: str, timeout: float)",)),
    local: patched(local, LOCAL_HEAD, LOCAL_OLD, LOCAL_NEW),
    registry: patched(registry, REG_HEAD, REG_OLD, REG_NEW),
}
if done[local].count(LOCAL_ENV_OLD) != 1 or "    def _run_bash(" not in done[local] \
        or done[local].index(LOCAL_ENV_OLD) < done[local].index("    def _run_bash("):
    fail(local)
done[local] = done[local].replace(LOCAL_ENV_OLD, LOCAL_ENV_NEW)
if done[ssh].count(SSH_HEAD) != 1 or "def _snapshot_excluded_passthrough_names(" in done[ssh] \
        or done[ssh].index(SSH_HEAD) > done[ssh].index(SSH_RUN):
    fail(ssh)
done[ssh] = done[ssh].replace(SSH_RUN, SSH_NAMES + SSH_RUN)
for path, text in done.items():
    compile(text, str(path), "exec")
for path, text in done.items():   # erst alles prüfen, dann schreiben: nie nur ein Teil
    path.write_text(text, encoding="utf-8")
    print(f"NuOrb patch applied: {path}")
