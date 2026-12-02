# NuOrb: status and roadmap

[Deutsch](STATUS.de.md) · [README](README.md) · [Install guide](INSTALL.md)

**Development version 0.7.8-dev.2, branch `work-next`, 2 December 2026. This is not a release.** The newest release is
v0.7.7. The one-line installers and the images tagged `latest` install that version, without the features marked **0.7.8** below.

## What the words mean

| Word | Meaning |
|---|---|
| **Implemented** | The code is there and covered by automated tests. This alone does not prove that it works in everyday use |
| **Tried in practice** | Also used for real, with the setup that is named. Says nothing about other hardware or models |
| **Planned** | Not there yet, see the roadmap |

Practical tests so far: **amd64 only**, Docker 29, a local Qwen model with Ollama. They ran on two kinds of systems:
- **Throwaway installations** on a PC, made with the current installer and used through the normal API of the admin panel,
  without a browser.
- **The maintainer's test server:** an earlier development version of 0.7.8, set up by hand in a Debian LXC. It has the same
  admin panel but was **not** installed with the new installer.

## Features

| Area | Status | Tried in practice | Not verified, or limits |
|---|---|---|---|
| **Local AI** (Ollama, llama.cpp, vLLM, LM Studio, other OpenAI-compatible servers) | Implemented | 0.7.8 with Ollama and a Qwen model, on both systems | The other servers were only tried with earlier versions, see [INSTALL.md](INSTALL.md#4-brain). At least 64k context is needed |
| **External models** (Claude, OpenAI, OpenRouter, DeepSeek, Gemini, Mistral, own endpoints) | Implemented, optional, with your own API key | Not with 0.7.8 | For providers other than Claude there is no documented run with a real key. Costs are charged by the provider. For coding, a cloud model is only used after you allow it |
| **Admin panel with Standard and Expert mode (0.7.8)** | Implemented. The mode only changes what is shown, never permissions | Maintainer in the browser on the test server, without separate results for each step. Also a real browser with sample data | The panel was not used in a browser on the new installations |
| **Orb in three sizes (0.7.8)**: button, docked, large | Implemented. **New Orb** in the test images `0.7.8-dev.2`, see [below](#new-orb) | Only the version before it, by the maintainer on the test server. The new Orb: see [below](#new-orb) | The maintainer approved the new look. Contrast was not measured |
| **Conversations** | Implemented, create no task | Starting one on the new installations. Also part of the maintainer's browser test | A conversation in the panel is gone after a reload |
| **General tasks (0.7.8)** | Implemented, without a project and without the sandbox | On both systems | |
| **Project tasks (coding, 0.7.8)** | Implemented. Need a sandbox project, otherwise they are rejected. Coding is optional (`--coding`) | Small tasks on both systems: reading a file or writing one | Reliability with larger tasks is not known. **There is no supported way yet** to copy your own project into the sandbox or to take over its changes. A change list can be incomplete after shell commands. NuOrb does not check test results named by the model |
| **Coding sandbox and network control (0.7.8)** | Implemented: own container, no root, no Linux capabilities, no way into the home network, outside only through a proxy with a fixed list | On both systems, plus the security run below | The limit is the sandbox, not the project folder: tasks can reach other projects in the same sandbox. Needs Docker 28 or newer |
| **Cancelling tasks (0.7.8)** | Implemented: the command that is running ends too. A task only counts as cancelled after a check that can rule out new processes of this task | With `sleep 120` on both systems, the process was gone afterwards. That was before the latest fix | Some processes cannot be recognized (see [known limits](#known-limits)). In the extended tool mode, subagents can keep running. After a restart of only the coding gateway, coding can be blocked until the whole container restarts |
| **Speech** (recognition and reading aloud, on the server) | Implemented, German and English | 0.7.8: one German sentence was spoken and recognised again on a new installation | Recording in the browser and the voice UI were not tried again with 0.7.8. **The microphone is switched off in the admin panel** |
| **Android app** (separate, its source code is not in this repository) | Implemented: pairing, conversations, dictation. A development version also has tasks | Task functions: **no** | Not publicly released yet. The task functions have 169 automated tests of their own, but no test on a phone and no independent review. Devices with the coding permission cannot start general tasks yet. During a cancel the app may briefly show "paused" |

## Ways to install

| Way | Status | Tried in practice |
|---|---|---|
| **Docker with published images** (`install.sh`) | v0.7.7 released. 0.7.8: **only test images** `0.7.8-dev.1` and `0.7.8-dev.2` (with the new Orb) for **amd64**: `nuorb`, `nuorb-sandbox` and `nuorb-egress` on GitHub and Docker Hub, with proof of origin. `latest` is still v0.7.7. Not a release | `0.7.8-dev.1` and `0.7.8-dev.2` from **Docker Hub**, each on a new installation with coding, with the origin check **on**. See [dev.2](#test-images-078-dev2) and [dev.1](#test-images-078-dev1). **Not tested:** installing it from GitHub, in an LXC, and updating from v0.7.7 with these images. Updates of 0.7.8 were only tried from a **local** registry, with a copy of the release server and the origin check switched off for that test only |
| **Docker, built from source** (`install.sh --build`) | Implemented (0.7.8) | New installation, restart, new containers, update and one manual rollback |
| **Docker Compose by hand** | Implemented, without coding | Not with 0.7.8 as a new installation |
| **Proxmox LXC** (script and template, amd64) | Implemented, adapted for 0.7.8 | **No.** The 0.7.8 scripts only ran against imitated Proxmox commands. The template was not built |

- **arm64:** the base images exist and v0.7.7 is published for arm64. The 0.7.8 images were **not built or started** on arm64, and the test images are for amd64 only.
- **Going back (`--rollback`):** worked once by hand between two builds from source, after an update that had failed. **Not
  verified:** the automatic way back of the update helper, going back to v0.7.7 and between published images. Projects are
  never rolled back.
- **Deleting all data with coding:** only tested with an imitation of Docker.
- **Restarting the whole computer** was not tested with coding.

## Test results

The table shows different kinds of checks. **Please do not add the numbers up.** Repeated runs of the same checks count once.

| Kind of check | Result (local, amd64, 1 December 2026) |
|---|---|
| **Automated tests** (unit tests and tests with imitated services) | 2,106 run, of which 15 were skipped, 0 failed (Python 3.11). They include the tests of the installer and 16 new tests for cancelling. More tests were added later: one for publishing development images, four for the migration test and six for the end-to-end test. Full local run with all of them and the new Orb: 2,112 passed, 15 skipped, **1 failed** (`test_hup`). It was started with `nohup`, which makes programs ignore the HUP signal, and that test checks this signal. With `nohup` it failed again, without it passed. The full run was not repeated. The current numbers are on the Actions page |
| **Deliberate errors in cancelling** | 23 of 23 errors put into the cancelling code were found by these tests. This checks the tests, it is not 23 more product tests |
| **Cancelling tasks** (real Hermes and processes, mock model) | 72 checks passed in the NuOrb container, 18 in the sandbox and 9 in a separate run with a paused sandbox, 0 failed. Some setup checks are part of both sandbox runs |
| **Cancelling under load** (the cancelling code itself in both containers, 170 runs each) | Processes that start another one and then end, either once (85 runs) or again and again (85 runs). The old code reported the end too early in 81 runs, the new code in 0. The test programs were not started by a task |
| **Deliberate errors** | 36 of 36 errors put into the installation were found by these tests. This checks the tests, it is not 36 more product tests |
| **Security run of the sandbox** in a separate test setup (mock model) | 601 checks passed (164 sandbox, 206 files, 231 tool rules), 0 failed, 0 skipped. Repeated with the fix for cancelling, with the same result |
| **The same sandbox checks** on a system installed with `install.sh` | 156 passed, 0 failed, 1 skipped (covered by the run above). A repeat on another system, not additional checks |
| **New installation with real use** (local Qwen model) | The same 14 checks on two new installations (from source and release-like), all passed |
| **Restart, new containers, updates, rollback** | The same 6 checks each time. All passed with the final code. Restart and new containers were tested with a slightly earlier build, before the last fix of the file permissions |
| **Proxmox scripts** (imitated Proxmox) | 73 passed |
| **Linters** (ruff, mypy, shellcheck) | No findings |

One update test failed at first: some files in an image could not be executed. The image build now sets and checks these
permissions, and the repeated update passed. The test results of the public repository are on the
[Actions page](https://github.com/Anarki-LNX/nuorb/actions?query=branch%3Awork-next). A push to `work-next` runs the automated
tests, the linters and a check for known vulnerabilities in the Python packages. It does **not** run the Docker end-to-end
test or the migration test. Both run when
started by hand or for a release. The end-to-end test also runs for pull requests, and the migration test on `main`.

The other rows (new installation, restart, updates, rollback, Proxmox) are from before the fix for cancelling. They were not
repeated with it.

**Failed CI run and fix:** In the [CI run for commit `70ccc3b`](https://github.com/Anarki-LNX/nuorb/actions/runs/46631500453), one
test failed (2,072 passed, 1 failed, 17 skipped). After a task was cancelled, one of its processes was still running.

- **Proven:** The old check could miss a process. If a process started another one during the check and then ended, NuOrb could
  report the end too early. This affected both the NuOrb container and the coding sandbox. A new test shows this every time with
  the old code and passes with the new code.
- **Likely, but not proven:** This also caused the failure in CI. It fits, but the CI log does not show the exact order of events.

**Failed migration test and fix:** In the [first full run started by hand (commit `e8398ab`)](https://github.com/Anarki-LNX/nuorb/actions/runs/46688330735),
the update test from v0.7.7 to 0.7.8 failed. All other jobs passed. The end-to-end test left out three sections that need the
coding sandbox (5c, 5d and 13). If the migration test fails in a run started by hand, no development images are published.

- **Cause:** In a local repeat with an empty model folder, two security checks failed because the speech recognition was not
  running yet. Its model was still being downloaded. The CI log does not name the two checks, so it is very likely, but not
  proven, that they were the same ones.
- **Fix in the test:** It now waits up to 10 minutes until the speech recognition answers. If it does not, the test fails. The log
  now names every failed check. The security checks and NuOrb itself were not changed.
- **Two local runs with the final fix:** One had no errors but was incomplete (without 5c, 5d and 13). **The other failed** on a
  different check: one process of the user `hermes` could not be read. The two original checks passed in both runs, and so did
  the checks for the update, for going back to v0.7.7 and for updating again.
- **Still open:** The cause of the second error is not proven. A process that was just ending may have caused it. A measuring
  script that was running at the time started such processes, and NuOrb itself might do so too. The check was not made less strict, so
  this error can come back and would fail the test.
- The larger rollback test is not part of the automated tests and has still not passed.

**Second full run and fixes:** In the [second full run (commit `451df89`)](https://github.com/Anarki-LNX/nuorb/actions/runs/46704879333),
the migration test had no errors but was incomplete (without 5c, 5d and 13). Two other jobs failed:

- **Unit tests:** one test used only a part of the migration script. The new waiting function was missing there. The test now
  includes it and still checks the same eight cases.
- **End-to-end test:** "Brain uses the new address" failed, and the weather and security checks after it did not run. Very
  likely, all three attempts ended while Hermes was still restarting. The log does not contain the HTTP codes, so this is not
  proven. The test now waits up to 90 seconds, but only after HTTP 502 or 503. Its own question must reach the new address,
  and an empty answer still fails the test. NuOrb itself was not changed.

**Third full run:** The [full run for commit `5c8fbc9`](https://github.com/Anarki-LNX/nuorb/actions/runs/46712485786) passed: 2,100 unit tests, 17 skipped, 0 failed, and all other
jobs. Its end-to-end and migration tests had no errors but were incomplete (without 5c, 5d and 13).

## Test images 0.7.8-dev.2

The second test version contains the [new Orb](#new-orb). It was built from commit `ad4f916` after the maintainer approved the
new look. Like `0.7.8-dev.1`, it is **for amd64 only**, not a release, and `latest` still points to v0.7.7.

- **Build:** The [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/46795985621) passed every job. 2,111 unit tests passed and 17 were skipped. The end-to-end and
  migration tests had no errors but left out 5c, 5d and 13 again. The image scan ran with unchanged rules.
- **Checked without an account:** Each image is the same on GitHub and Docker Hub, for amd64 only, and has the right version and
  commit. The proof of origin names this run. A wrong workflow and a wrong commit were rejected. `0.7.8-dev.1`, `latest`,
  `0.7.7`, tags and releases did not change.
- **New installation from Docker Hub** (PC, local Qwen model, origin check on): The installer checked the origin of all three
  images. 8 setup checks and 6 checks with tasks (one real task in the sandbox and one cancelled while running) passed. In
  Chromium against this installation, 9 of 9 checks of the new Orb passed, with a real Piper voice and no Content Security
  Policy violations. This is **not** the full security run with 601 checks, and restart and isolation were not tested again
  with these images.

| Image | Digest |
|---|---|
| `nuorb` | `sha256:a3243403e1e67d72a757cd226bd58e10d9754b6ad480d7bb211cd31aafc72ea6` |
| `nuorb-sandbox` | `sha256:0c2a1e40a3dc2962a293d53489e339e15268f54072eab7a167dfd70dad0aae73` |
| `nuorb-egress` | `sha256:fdd0891fa3812495c013e754f93f3bb9c9428b0ebf2695eff55732f917c63cdf` |

## Test images 0.7.8-dev.1

- **First attempt:** The [first publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/46718391171) stopped and **published nothing**. The image scan had found a
  critical, already fixed vulnerability in `nuorb-egress` (`zlib`, CVE-2026-4738). The fixed base image was a few days old, and
  the build did not update its packages. It does now (commit `7c3fb87`). The scan rules were not changed.
- **Second attempt:** The [second run](https://github.com/Anarki-LNX/nuorb/actions/runs/46723318883) passed every job for commit `7c3fb87` and published the three images. Again
  2,100 unit tests passed and 17 were skipped. 5c, 5d and 13 were left out again.
- **Checked without an account:** Each image is the same on GitHub and Docker Hub, for amd64 only, and has the right version and
  commit. The proof of origin names this run. A wrong workflow and a wrong commit were rejected. `latest`, `0.7.7`, tags and
  releases did not change. All three images have a list of their contents (SBOM), as files of the run.
- **New installation from Docker Hub** (PC, local Qwen model): The installer checked the origin of all three images. 8 setup
  checks, 6 checks with tasks (one real task in the sandbox and one cancelled while running), 6 checks after a restart and
  23 checks of the sandbox isolation passed. This is **not** the full security run with 601 checks. That ran before, with
  images built locally.

| Image | Digest |
|---|---|
| `nuorb` | `sha256:8f3aba29d9a6fa416de5bb76d20ca27304cde61b936e56c5d8740dc00f832eba` |
| `nuorb-sandbox` | `sha256:70c8f9f6400280f6506fb718bdd93b594010dbb7ed9ce4e8be2111124551c6dc` |
| `nuorb-egress` | `sha256:106118290d316ea7dadef3cdb9e9bc1c287ac8bc8c88ecf6ac658f9b00f19e76` |

## New Orb

The admin panel (overview, docked and large view) has a new Orb, and the large view has been rearranged. It is part of the
[test images `0.7.8-dev.2`](#test-images-078-dev2), not of `0.7.8-dev.1`. A [build from source](INSTALL.md#6-build-from-source-or-install-manually) works too. The Orb of the
voice UI, the app and the device has not changed.

- **Rendering:** its own WebGL code without any libraries, loaded from your server. A glass ball with a light mist, veils,
  threads, sparks and a light edge, all moving together. Without WebGL there is a simpler 2D version, then the Orb from CSS.
- **Speaking:** NuOrb evaluates the exact audio file that is being played, in the browser. Low, middle and high tones, pauses and
  the start of syllables move different parts. There is no made-up speaking movement. If the evaluation fails, the answer is
  still read aloud and the Orb stays calm. A louder or quieter device volume is not known to the browser.
- **States:** "working" only appears when the task list reports a running task. A new approval in a conversation comes into view at once.
- **Three kinds of input** are now a compact selection in the input field. The rules are the same: no project task without
  a valid project, never a silent change to a general task. The microphone stays off.

Tried on one PC (AMD RX 7800 XT, Linux, short runs). The tests with sample data used a local preview server:

| Check | Result |
|---|---|
| Real playback in Chromium with three Piper recordings | The movement matched the volume of the file (correlation 0.88 to 0.92) with a delay of 30 ms. Shifted by one second, it was 0.24 at most |
| Mouse, real clicks, arrow keys, stop, ending, opening and closing 25 times | 18 of 18 checks passed (including the three recordings and the frame rate). Nothing was moved, and no listeners or page elements were left over |
| Frame rate in Chromium at 1440 x 900 (idle, thinking, working) | 60 frames per second. Firefox 161: also about 60 (idle only) |
| Without a graphics card (software) | About 31 frames per second at the lowest quality. Reduced motion: 12. Losing the graphics context: drawing continued afterwards |
| 14 window sizes from 320 x 568 to 3440 x 1440 | The Orb was never cut off. On very small phones, the page scrolls as a whole |
| **Real server:** a throwaway installation of `0.7.8-dev.1` with the new files, Chromium, a real Piper voice and a local Qwen model | 9 of 9 checks passed, including the Content Security Policy |
| **Published images:** a new installation of `0.7.8-dev.2` from Docker Hub, same checks | 9 of 9 checks passed |

**Not checked:** real phones and tablets (only their window sizes), Safari, weaker graphics cards, long runs over hours, the delay
of Bluetooth speakers, screen readers, and the speakers themselves: the playback ran without sound output.

## Known limits

- Cancelling cannot recognize every process of a task: for example, processes that clear or overwrite their environment
  variables, processes protected by the kernel (such as `ssh-agent`), and processes detached by the `execute_code` tool. It is not
  a security boundary against malicious code. If NuOrb cannot prove that everything has ended, the task stays at "Cancelling".
  This can happen while other programs in the same container start new processes without a break, or while the sandbox cannot
  be reached. Confirming a cancellation needs Linux 5.1 or newer.
- NuOrb is a young project and mostly written by AI ([AI declaration](AI_DECLARATION.md)). Before 0.7.8 is released, the
  maintainer still has to go through the open security points.
- In the extended tool mode, shell and file tools run in the NuOrb container. This mode does not separate paired devices
  from each other. It is off by default.
- Search in past conversations only works in the admin panel chat. It is not filtered by owner there, so it also covers
  conversations from devices. It is blocked for paired devices and tasks until it can filter.
- Several agents working together is not a goal at the moment. NuOrb relies on **one dependable agent**.

## Roadmap

The order can change, and there are no dates. Security, privacy and local models come first.

1. **Before a release of 0.7.8:** install the test images in an LXC, open security points, updates and going back
   (the test images are published, see above)
2. **New Orb** and a simpler conversation view: implemented (see above). Next: the maintainer looks at it, then new test images
3. **Secure voice control in the browser.** Until then the microphone stays off in the admin panel
4. **Sign in with ChatGPT**, only if OpenAI officially supports it for an app like NuOrb
5. **Android:** control tasks reliably and use less battery
6. **Better reports:** complete and easy-to-read changes, test results with a clear source
7. **Work on your own projects:** copy them into the sandbox safely and take over changes only after you approve them
8. **Authorized Linux computers:** run tasks only on computers you approve, with fixed host keys, a separate user and few
   permissions

Earlier plans for many agents working together are **not** part of this roadmap.
