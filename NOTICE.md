# NuOrb: notices

NuOrb's own code is under the MIT license, see [LICENSE](LICENSE).

Third-party material in this repository keeps its own license:

- `ui/static/fonts/*.woff2`: Inter, JetBrains Mono, Space Grotesk, all under the SIL Open Font License 1.1 (see `ui/static/fonts/LICENSE-*.txt`).
- `ui/static/orb.js`: the simplex noise function is from webgl-noise, Copyright (C) 2011 Ashima Arts, (C) 2011-2016 Stefan Gustavson, MIT license (see `docker/licenses/webgl-noise-LICENSE.txt`).
- `voice/saetze.tsv`: sentences from Mozilla Common Voice (German sentence collector and Wikipedia extracts), CC0 1.0.

Modified third-party code in the Docker image (since NuOrb 0.7.4):

- Hermes Agent (Nous Research, MIT), file `agent/tool_executor.py`, function `_pre_tool_block`: an error in the `pre_tool_call` hook dispatch blocks the tool call instead of letting it run, so NuOrb's tool rules cannot be skipped silently. The patch and its explanation are in [`docker/patches/hermes_hook_fail_closed.py`](docker/patches/hermes_hook_fail_closed.py) and in the image under `/usr/share/doc/nuorb/patches/`. The image build stops if the patched code is not found exactly once. NuOrb also adds its own plugin `/opt/hermes/plugins/nuorb_guard` (MIT). The image label `org.nuorb.hermes.modified` names these changes.
- Hermes Agent (Nous Research, MIT), file `agent/context_references.py`, function `preprocess_context_references_async` (since NuOrb 0.7.8): @-references in user text (`@file:`, `@folder:`, `@git:`, `@diff`, `@staged`, `@url:` and plugin references) are never expanded, the text stays unchanged. Hermes expands them before the model call and without a tool call, so NuOrb's tool rules would not apply. The patch and its explanation are in [`docker/patches/hermes_no_context_references.py`](docker/patches/hermes_no_context_references.py) and in the image under `/usr/share/doc/nuorb/patches/`. The image build stops if the patched code is not found exactly once. The image label `org.nuorb.hermes.modified` names this change too.
- Hermes Agent (Nous Research, MIT), file `gateway/session_pending_controls.py`, method `PendingControls.register` (since NuOrb 0.7.8): an approval prompt carries its `pattern_key` if it exactly matches NuOrb's card key format. This lets NuOrb bind an approval to one tool call. Other prompts are unchanged, and Hermes does not use this field for approval decisions. The patch and its explanation are in [`docker/patches/hermes_approval_pattern_key.py`](docker/patches/hermes_approval_pattern_key.py) and in the image under `/usr/share/doc/nuorb/patches/`. The image build stops if the patched code is not found exactly once.
- Hermes Agent (Nous Research, MIT), since NuOrb 0.7.8: subagents always run inside the current run (`tools/delegate_tool_dispatch.py`). A stopped run ends only after its tool calls, subagents and processes have ended (`gateway/run_turn_runner.py`). Terminal commands carry a random ID of their run, so a stop can find their processes (`tools/environments/ssh.py`, `tools/environments/local.py`, `tools/process_registry.py`). NuOrb adds the module `tools/nuorb_run_stop.py`. See [`docker/patches/hermes_run_stop.py`](docker/patches/hermes_run_stop.py) and [`docker/patches/nuorb_run_stop.py`](docker/patches/nuorb_run_stop.py).

Separate images for coding (optional, since NuOrb 0.7.8): `nuorb-sandbox` is a Debian system with OpenSSH, socat, Git and Python. `nuorb-egress` is an Alpine system with the Squid proxy (GPL-2.0-or-later). Both run as separate programs in their own containers and are not linked with NuOrb. See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md), section 9.

All third-party components of the Docker image, the Proxmox LXC template and the models NuOrb downloads are listed in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
