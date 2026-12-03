# Quality and evidence

[Deutsch](quality.de.md) · [README](../README.md) · [Status](../STATUS.md)

This page lists what was checked, with version, commit and source, and what was **not** checked. It describes the
**Development Preview 0.7.8-dev.3**, built from commit `f3b5fa3` (tag `v0.7.8-dev.3`).

**How to read it:** the rows are different kinds of checks. Please do not add the numbers up. A repeated run of the same checks
counts once. Practical tests ran on amd64 with Docker 29 and a local Qwen model via Ollama on one PC (AMD RX 7800 XT, Linux).
Passing checks do not mean that every test passes at all times: see [gaps and known errors](#gaps-and-known-errors).

**Contents:** [Automated tests](#automated-tests) · [Sandbox and security run](#sandbox-and-security-run) ·
[Cancelling tasks](#cancelling-tasks) · [Published images](#published-images) · [Practical installations](#practical-installations) ·
[Browser and Orb](#browser-and-orb) · [Android](#android) · [Gaps and known errors](#gaps-and-known-errors)

## Automated tests

| Check | Source | Result |
|---|---|---|
| Unit tests and tests with imitated services | [run for `f3b5fa3`](https://github.com/Anarki-LNX/nuorb/actions/runs/47065619241) | **2,125 passed**, 22 skipped, 0 failed |
| The same tests before publishing the preview | [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/47067968441), tag `v0.7.8-dev.3` | 2,125 passed, 22 skipped, 0 failed |
| Linters: ruff, mypy, shellcheck | both runs | no findings |
| Known vulnerabilities in the image's Python packages (pip-audit) | both runs | none |
| End-to-end test of the Docker image, migration test from v0.7.7 | publication run | no errors, but **incomplete**: three sections need the coding sandbox, which the CI runner does not have (5c, 5d, 13). The local run below covers them |

The unit tests include tests of the installer (also updates between pre-releases and the way back), the task system, the coding
sandbox rules, cancelling, voice input in the panel and the Orb.

## Sandbox and security run

| Check | Source | Result |
|---|---|---|
| Sandbox isolation, file and tool rules, in a separate local test setup with a mock model, images built locally from the same product code as `f3b5fa3` | state of the preview before the tag | **603 passed** (166 sandbox, 206 file rules, 231 tool rules), 0 failed, 0 skipped, plus a restart with SSH access kept |
| The same run with an earlier state | `25fee00` | 601 passed, 0 failed, 0 skipped |
| Faults built into the installation on purpose | earlier development state | 36 of 36 found by the tests. This checks the tests, it is not 36 more product tests |

The run with 603 checks used images built locally, not the published ones. The installer checks the isolation and readiness of the
sandbox with the published images on every installation, see [practical installations](#practical-installations).

## Cancelling tasks

Development state `25fee00`, real Hermes and real processes, mock model:

| Check | Result |
|---|---|
| Cancelling in the NuOrb container, in the sandbox and with a stopped sandbox | 72, 18 and 9 checks passed, 0 failed |
| Processes that start another one and end, 170 runs per container | the old code reported the end too early in 81 runs, the new one in 0 |
| Faults built into the cancel code on purpose | 23 of 23 found by the tests |

For 0.7.8-dev.3 the sporadically failing test `test_abgekoppelter_prozess_im_container` was investigated. The cause was a race in
the test's precondition (an intermediate step while the process detaches), not an error in cancelling:

| Check | Result |
|---|---|
| Test file in the NuOrb image, before: 6 of 30 runs failed | after fixing the test 40 of 40 |
| Process search of the cancel code during 6,000 handovers to detached processes | never reported "ended" by mistake |
| Cancelling with a real Qwen model and a real sandbox: foreground, `setsid`, `nohup`, grandchild, foreign process | 12 of 12, proven with the process lists |

## Published images

The [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/47067968441) built and published the preview images from the tag `v0.7.8-dev.3` (commit `f3b5fa3`),
**for linux/amd64 only**. The image scan (Grype) ran with unchanged rules and allowed the publication.

| Image | Digest (the same on GitHub and Docker Hub) |
|---|---|
| `nuorb` | `sha256:d6652e1cfacbecdd96636b06df098675ae8f0bcb81ca905e9252332e03fe5174` |
| `nuorb-sandbox` | `sha256:e1630e29c6668d65e5528f66f2e79cfa35c7efc4df0611ca792f22c31083aceb` |
| `nuorb-egress` | `sha256:0335714e1a6300c23b2ec71b5bd88a6f9681eabde43fe22e0b8b07e5eb6a0c37` |

**56 of 56 checks of the images** from outside, without an account:

- every image is readable without signing in, its digest is the same on GitHub and Docker Hub, and its only platform is linux/amd64;
- the labels name version `0.7.8-dev.3` and commit `f3b5fa3`;
- the **cryptographic provenance** is valid. Its certificate names the workflow `docker.yml`, the tag `v0.7.8-dev.3`, the commit and
  this run. A wrong workflow and a wrong commit are rejected.

**Release files:** the 11 files and the LXC template match `SHA256SUMS` and the state of the tag (except for the version written
in). The provenance of `SHA256SUMS`, `install.sh` and `nuorb-lxc.sh` is bound to the tag, with the tag `v0.7.7` it is rejected.

**Unchanged:** all 30 image tags that existed before on both registries (also `latest` and `0.7.7`, `0.7.8-dev.1`, `0.7.8-dev.2`),
all branches and tags except `work-next` and the new tag, the release v0.7.7. It stays "Latest", `releases/latest/download/install.sh`
still installs v0.7.7.

## Practical installations

With the **published one-liner**, real images and the real provenance check, on a PC, coding on:

| Installation | What was checked | Result |
|---|---|---|
| **New installation from GitHub Container Registry** | provenance of `SHA256SUMS` and all three images checked cryptographically, digests equal to the published ones, sandbox healthy and isolated, admin set up, device paired, the same command once more, all data kept afterwards | 9 of 9 |
| **New installation from Docker Hub** (`--registry dockerhub`) | the same | 9 of 9 |
| **Update from 0.7.8-dev.2 to 0.7.8-dev.3** with the same command, no further option | data kept (sign-in with the old password, device with its old token, home CA, data and state), coding and the registry choice stay, backup first, `--rollback` back to 0.7.8-dev.2 with the old digest and old data, update again | 14 of 14 |

In a **local rebuild of the release** (own registry and release server, images built locally from the same sources, provenance
imitated, not signed):

| Installation | Result |
|---|---|
| Update from **v0.7.7** (real release from GitHub) to 0.7.8-dev.3 with `--coding`, `--rollback` to v0.7.7, update again | sign-in, device, token, home CA and data kept, coding on |
| Counter checks: an older pre-release, v0.7.7 over the preview, a manipulated file, an image without provenance | all refused, an image without provenance never starts |
| Stable one-liner of v0.7.7 over the preview | starts NuOrb without the state volume (sign-in, devices and home CA are missing). `--rollback` with the preview's command brings everything back. This error in the way back was found here and fixed before the tag |

Earlier preview: `0.7.8-dev.2` ran as a new installation in an **existing Proxmox LXC** (Debian 12, unprivileged, `nesting` and
`keyctl`) and is in use there. **The Proxmox script and template were not yet tested on a real Proxmox host**, only with imitated
Proxmox commands (73 of 73). The template was built and checked: it contains the preview's tag and installs exactly that at its
first start.

## Browser and Orb

On one PC (AMD RX 7800 XT, Linux), short runs. The checks with sample data used a local preview server with the real panel files.

| Check | Result |
|---|---|
| Real playback in Chromium with three Piper recordings | the movement matched the loudness of the file (correlation 0.88 to 0.92) with a delay of 30 ms. Shifted by one second, it was 0.24 at most |
| Mouse, real clicks, arrow keys, stop, ending, opening and closing 25 times | 18 of 18. Nothing moved, no listeners or page elements were left over |
| Frame rate at 1440 x 900 (idle, thinking, working) | Chromium 60 frames per second. Firefox 161 about 60 (idle only) |
| Without a graphics card (software rendering) | about 31 frames per second at the lowest quality. Reduced motion: 12 |
| 14 window sizes from 320 x 568 to 3440 x 1440 | the Orb was never cut off |
| Real server with the `0.7.8-dev.2` images | 9 of 9. Not repeated with `0.7.8-dev.3`, the Orb itself (`orb-living.js`) is unchanged |
| Voice input in the panel (new in 0.7.8-dev.3), real server and Chromium with an imitated microphone | server 11 of 11, browser 21 of 21. **No real microphone tested** |

## Android

The Android app is not publicly released, and its source code is not in this repository. A development version has task functions
with **169 automated tests** of their own. They were **not** tested on a phone and have no independent review yet.

## Gaps and known errors

- **Proxmox:** script and template of the preview are **not tested on a real Proxmox host**.
- **Not tested:** arm64, the update from v0.7.7 with published images (only in the local rebuild), voice input with a real
  microphone, the run with 603 checks with the published images.
- **Going back:** verified between the published previews, to v0.7.7 only in the local rebuild. The automatic way back of the
  update helper in the panel is not verified, the larger rollback test has not passed.
- **Stable one-liner over a preview:** see above. v0.7.7 cannot be changed any more, so the guides warn against it.
- If the installer refuses an image without valid provenance, it never starts it, but the settings already name the new version
  until `--rollback` runs.
- In a local migration run one check failed once because a process of the user `hermes` was not readable. In the end-to-end test,
  section 6 of the file rules failed once. Both causes are not proven. The checks were not loosened, so these errors can come back.
- End-to-end and migration tests in CI are incomplete (5c, 5d, 13), see above.
- **The Orb was not checked** on real phones and tablets (only their window sizes), in Safari, with weaker graphics cards, in long
  runs, with Bluetooth speakers, with screen readers, and its contrast was not measured.
- The limits of the product itself (for example in cancelling and in the coding sandbox) are in
  [STATUS.md](../STATUS.md#known-limits). Before 0.7.8 is released, the open security points still have to be closed.

Test results of every run: [Actions](https://github.com/Anarki-LNX/nuorb/actions).
