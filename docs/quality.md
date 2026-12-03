# Quality and evidence

[Deutsch](quality.de.md) · [README](../README.md) · [Status](../STATUS.md)

This page lists what was checked, with version, commit and source, and what was **not** checked. It describes the
**NuOrb v0.7.8**, built from commit `5649b8e` (tag `v0.7.8`).

**How to read it:** the rows are different kinds of checks. Please do not add the numbers up. A repeated run of the same checks
counts once. Practical tests ran on amd64 with Docker 29 and a local Qwen model via Ollama on one PC (AMD RX 7800 XT, Linux).
Passing checks do not mean that every test passes at all times: see [gaps and known errors](#gaps-and-known-errors).

**Contents:** [Automated tests](#automated-tests) · [Sandbox and security run](#sandbox-and-security-run) ·
[Cancelling tasks](#cancelling-tasks) · [Published images](#published-images) · [Practical installations](#practical-installations) ·
[Browser and Orb](#browser-and-orb) · [Android](#android) · [Gaps and known errors](#gaps-and-known-errors)

## Automated tests

| Check | Source | Result |
|---|---|---|
| Unit tests and tests with imitated services | [run for `5649b8e`](https://github.com/Anarki-LNX/nuorb/actions/runs/47103125033) | **2,129 passed**, 22 skipped, 0 failed |
| The same tests before publishing | [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/47106859740), tag `v0.7.8` | 2,129 passed, 22 skipped, 0 failed |
| Linters: ruff, mypy, shellcheck | both runs | no findings |
| Known vulnerabilities in the image's Python packages (pip-audit) | both runs | none |
| End-to-end test of the Docker image, migration test | publication run | no errors, but **incomplete**: three sections need the coding sandbox, which the CI runner does not have (5c, 5d, 13). The local run below covers them |

The unit tests include tests of the installer (also: older installations stay unchanged, amd64 only), the task system, the coding
sandbox rules, cancelling, voice input in the panel and the Orb.

## Sandbox and security run

| Check | Source | Result |
|---|---|---|
| Sandbox isolation, file and tool rules, in a separate local test setup with a mock model, images built locally from the release state | state of v0.7.8 before the tag | **603 passed** (166 sandbox, 206 file rules, 231 tool rules), 0 failed, 0 skipped, plus a restart with SSH access kept |
| Faults built into the installation on purpose | earlier development state | 36 of 36 found by the tests. This checks the tests, it is not 36 more product tests |

The installer checks the isolation and readiness of the sandbox with the published images on every installation, see
[practical installations](#practical-installations). Known residual risks of the sandbox (S5 to S7) and why they do not block the
release (German): [coding-sandbox.md, section 14](../docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).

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

The [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/47106859740) built and published the images from the tag `v0.7.8` (commit `5649b8e`), **for
linux/amd64 only**. The image scan (Grype) ran with unchanged rules and allowed the publication.

| Image | Digest (the same on GitHub and Docker Hub) |
|---|---|
| `nuorb` | `sha256:e5d9f18c3e771996bf43d354e0e3b36cb2faa8b628774124728f6ac896000310` |
| `nuorb-sandbox` | `sha256:9b646a3c8bab3fa92fbafa29ed2ca04dfd5693217d7582d025ac6a551c8ae778` |
| `nuorb-egress` | `sha256:bdcf43b51120c84808122e2d171b72057cc36b15752f493827a2fc05aa03d8d6` |

**56 of 56 checks of the images** from outside, without an account: readable without signing in, the same digest on GitHub and
Docker Hub, linux/amd64 as the only platform, labels naming `0.7.8` and `5649b8e`, and a valid **cryptographic provenance** that
names `docker.yml`, the tag `v0.7.8`, the commit and this run. A wrong workflow and a wrong commit are rejected.

**Release files:** the 11 files and the LXC template match `SHA256SUMS` and the state of the tag (except for the version written
in). Their provenance is bound to the tag; with another tag it is rejected.

**Unchanged:** all version tags that existed before on both registries, all earlier releases, branches and tags.
**`latest`** was set afterwards, without a rebuild, to exactly these three digests on both registries (before: `nuorb:latest` was
0.7.7, `sha256:31750c0c…`) and checked from outside, including the provenance.

## Practical installations

With the release files and images of **v0.7.8**, real provenance check:

| Installation | What was checked | Result |
|---|---|---|
| **New installation from GitHub Container Registry** on a PC, coding on | provenance of `SHA256SUMS` and all three images checked cryptographically, digests equal to the published ones, sandbox healthy and isolated, admin set up, device paired, the same command once more, all data kept afterwards | 9 of 9 |
| **New installation from Docker Hub** (`--registry dockerhub`) | the same | 9 of 9 |
| **Proxmox script** on a real Proxmox host (Proxmox VE 9.2), new LXC, `--coding` | version 0.7.8 with the published digest, all three containers healthy | passed, by the maintainer |
| **Proxmox template** on the same host, new LXC | checksum of the template, first start installs exactly v0.7.8, image provenance checked, NuOrb running, setup code | passed, by the maintainer |
| **An older installation** (a real v0.7.7 with admin, device and data) with the v0.7.8 installer: update button, `update` in an LXC, one-liner, new folder with the old name, `--coding`, `--rollback`, `--uninstall --delete-data` | stops on every way, folder, all volumes and container unchanged by checksum, sign-in, device and home CA fine afterwards | passed |

The two Docker installations ran before the publication: the release files came byte for byte from the draft through a local
server, images, registries and the provenance check were real.

With the pre-release **0.7.8-dev.3** (same product code, without the check for older installations): update from 0.7.8-dev.2 with
all data, going back and updating again (14 of 14), the Proxmox script on a real host including resuming after an interruption.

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

- **New installation only:** v0.7.8 does not update older installations. Older panels show v0.7.8 as an update; the button then
  fails without a change. The old `update` in an LXC still updates Debian and Docker first.
- **Coding sandbox (S5 to S7):** egress proxy without network rules of its own, no disk limit, short memory pressure on the way
  back `sync_back`. Rated as non-blocking, with reasons (German): [coding-sandbox.md, section 14](../docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- **Extended tool mode** (off by default): plugins, MCP servers, hooks and running code without a tool call are allowed there.
- **Not tested:** arm64 (there are no images), adding coding later in the template LXC (`update --coding`), voice input with a real
  microphone, the automatic way back of the update helper in the panel (the larger rollback test has not passed).
- In a local migration run one check failed once because a process of the user `hermes` was not readable. In the end-to-end test,
  section 6 of the file rules failed once. A unit test of the diff shortening failed once under load and passed afterwards. The
  causes are not proven, the checks were not loosened.
- End-to-end and migration tests in CI are incomplete (5c, 5d, 13), see above.
- **The Orb was not checked** on real phones and tablets (only their window sizes), in Safari, with weaker graphics cards, in long
  runs, with Bluetooth speakers, with screen readers, and its contrast was not measured.
- The limits of the product itself (for example in cancelling and in the coding sandbox) are in [STATUS.md](../STATUS.md#known-limits).

Test results of every run: [Actions](https://github.com/Anarki-LNX/nuorb/actions).
