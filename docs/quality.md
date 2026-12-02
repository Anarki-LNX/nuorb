# Quality and evidence

[Deutsch](quality.de.md) · [README](../README.md) · [Status](../STATUS.md)

This page lists what was checked, with version, commit and source, and what was **not** checked. It describes the
**Development Preview 0.7.8-dev.2**, built from commit `ad4f916`.

**How to read it:** the rows are different kinds of checks. Please do not add the numbers up. A repeated run of the same checks
counts once. Practical tests ran on amd64 with Docker 29 and a local Qwen model via Ollama on one PC (AMD RX 7800 XT, Linux).
Passing checks do not mean that every test passes at all times: see [gaps and known errors](#gaps-and-known-errors).

**Contents:** [Automated tests](#automated-tests) · [Sandbox and security run](#sandbox-and-security-run) ·
[Cancelling tasks](#cancelling-tasks) · [Published images](#published-images) · [Practical installations](#practical-installations) ·
[Browser and Orb](#browser-and-orb) · [Android](#android) · [Gaps and known errors](#gaps-and-known-errors)

## Automated tests

| Check | Source | Result |
|---|---|---|
| Unit tests and tests with imitated services | [reference run](https://github.com/Anarki-LNX/nuorb/actions/runs/46734845505), commit `ad4f916` | **2,111 passed**, 17 skipped, 0 failed |
| The same tests before publishing the preview | [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/46795985621), commit `ad4f916` | 2,111 passed, 17 skipped, 0 failed |
| Linters: ruff, mypy, shellcheck | both runs | no findings |
| Known vulnerabilities in the Python packages of the image (pip-audit) | both runs | none |
| End-to-end test of the Docker image, migration test from v0.7.7 | both runs | no errors, but **incomplete**: three sections need the coding sandbox, which the CI runner does not have (5c, 5d, 13). They are covered locally by the run below |

The unit tests include tests of the installer, the task system, the coding sandbox rules, cancelling and the new Orb.

## Sandbox and security run

| Check | Source | Result |
|---|---|---|
| Sandbox isolation, file rules and tool rules, in a separate local test setup with a mock model | development state `25fee00` | **601 passed** (164 sandbox, 206 file rules, 231 tool rules), 0 failed, 0 skipped |
| The same sandbox checks on a system installed with `install.sh` | earlier development state | 156 passed, 0 failed, 1 skipped (covered by the run above). A repeat, not additional checks |
| Deliberate errors put into the installation | earlier development state | 36 of 36 found by the tests. This checks the tests, it is not 36 more product tests |

Between `25fee00` and the preview, the admin panel (the new Orb), tests and the base packages of the egress image changed. The
sandbox, policy and cancelling code did not. The full run with 601 checks was **not** repeated with the published preview images.

## Cancelling tasks

Development state `25fee00`, real Hermes and real processes, mock model:

| Check | Result |
|---|---|
| Cancelling in the NuOrb container, in the sandbox, and with a paused sandbox | 72, 18 and 9 checks passed, 0 failed |
| Processes that start another one and end, 170 runs in each container | the old code reported the end too early in 81 runs, the new code in 0 |
| Deliberate errors put into the cancelling code | 23 of 23 found by the tests |

## Published images

The preview images were built and published by the [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/46795985621)
from commit `ad4f916`, for **linux/amd64 only**. The image scan (Grype) ran with unchanged rules and allowed the publication.

| Image | Digest (the same on GitHub and Docker Hub) |
|---|---|
| `nuorb` | `sha256:a3243403e1e67d72a757cd226bd58e10d9754b6ad480d7bb211cd31aafc72ea6` |
| `nuorb-sandbox` | `sha256:0c2a1e40a3dc2962a293d53489e339e15268f54072eab7a167dfd70dad0aae73` |
| `nuorb-egress` | `sha256:fdd0891fa3812495c013e754f93f3bb9c9428b0ebf2695eff55732f917c63cdf` |

**64 of 64 checks** from outside, without an account, after the publication:

- each image can be read anonymously, its digest is the same on GitHub and Docker Hub, and its only platform is linux/amd64;
- the labels name version `0.7.8-dev.2` and commit `ad4f916`;
- the **cryptographic proof of origin** is valid. Its certificate names the workflow `docker.yml`, the branch `work-next`, the
  commit and this run. A wrong workflow and a wrong commit are rejected;
- the earlier preview `0.7.8-dev.1`, the release `0.7.7`, the tag `latest`, all branches, tags and releases did not change.

## Practical installations

| Installation | What was checked | Result |
|---|---|---|
| **New installation of the preview** from Docker Hub on a PC, coding on, origin check on, local Qwen model | origin of all three images, setup, a conversation, a general task, a project task in the sandbox, a project task without a project and with an unknown project (both rejected), cancelling during execution | setup 8 of 8, tasks 6 of 6 |
| The same installation in Chromium | the new Orb with real delivery, Content Security Policy, a real Piper voice and the local model | 9 of 9 |
| **New installation of the preview in an existing Proxmox LXC** (Debian 12, unprivileged, `nesting` and `keyctl`), GitHub CLI from its official source | installer, origin of all three images, health and isolation of the sandbox, admin panel and voice UI reachable with the certificate checked, the Orb file is identical to `ad4f916` | installed and running, used by the maintainer |
| New installation of the earlier preview `0.7.8-dev.1` (without the new Orb) from Docker Hub on a PC | setup, tasks, restart, sandbox isolation | 8, 6, 6 and 23 checks passed |

The LXC installation shows that the preview runs inside an existing LXC. It does **not** verify the Proxmox script or the
template, which were not tried on a real Proxmox host with the new generation.

## Browser and Orb

On one PC (AMD RX 7800 XT, Linux), short runs. The checks with sample data used a local preview server with the real panel files.

| Check | Result |
|---|---|
| Real playback in Chromium with three Piper recordings | the movement matched the loudness of the file (correlation 0.88 to 0.92) with a delay of 30 ms. Shifted by one second, it was 0.24 at most |
| Mouse, real clicks, arrow keys, stop, ending, opening and closing 25 times | 18 of 18. Nothing moved, no listeners or page elements were left over |
| Frame rate at 1440 x 900 (idle, thinking, working) | Chromium 60 frames per second. Firefox 161 about 60 (idle only) |
| Without a graphics card (software rendering) | about 31 frames per second at the lowest quality. Reduced motion: 12 |
| 14 window sizes from 320 x 568 to 3440 x 1440 | the Orb was never cut off |
| Real server with the published preview images | 9 of 9, see above |

## Android

The Android app is not publicly released, and its source code is not in this repository. A development version has task functions
with **169 automated tests** of their own. They were **not** tested on a phone and have no independent review yet.

## Gaps and known errors

**A unit test that fails in CI: `test_abgekoppelter_prozess_im_container`.** It starts a detached process and expects to find it
within 10 seconds. In the [run for commit `e91a3a7`](https://github.com/Anarki-LNX/nuorb/actions/runs/46800023750), a change of
documentation only, it failed in **both attempts** (2,110 passed, 1 failed). The same test passed in both runs for `ad4f916` and
10 of 10 times locally. It also passed in the later runs for `e4c270c` and `8bc57a9`, one of them on the same older runner
image as the failing attempts, so the runner image does not explain it. The cause is **not proven**. The error is being
investigated separately, and these successful runs do not count as a fix.

**Other known errors and gaps:**

- In a local migration run, one check failed once because a process of the user `hermes` could not be read. In the end-to-end
  test, section 6 of the file rules failed once. Both causes are not proven. The checks were not made less strict, so these errors
  can come back.
- End-to-end and migration tests in CI are incomplete (5c, 5d, 13), see above.
- **Not tested:** arm64, an installation from the GitHub Container Registry, an update from v0.7.7 to the preview with published
  images, the Proxmox script and template on a real host, the run with 601 checks with the published images, restart and
  isolation checks with the `0.7.8-dev.2` images (they passed with `0.7.8-dev.1`).
- **Going back:** worked once by hand between two builds from source. The automatic way back of the update helper and going back
  between published images are not verified. The larger rollback test has not passed.
- **The Orb was not checked** on real phones and tablets (only their window sizes), in Safari, with weaker graphics cards, in long
  runs, with Bluetooth speakers, with screen readers, and its contrast was not measured.
- The limits of the product itself (for example cancelling and the coding sandbox) are listed in
  [STATUS.md](../STATUS.md#known-limits). Before 0.7.8 is released, the open security points still have to be closed.

Test results of every run: [Actions](https://github.com/Anarki-LNX/nuorb/actions).
