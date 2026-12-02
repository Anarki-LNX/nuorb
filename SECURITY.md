# Security policy

[Deutsch](#sicherheitsrichtlinie-deutsch) · [Architecture](docs/architecture.md) · [Quality](docs/quality.md)

NuOrb runs in your home network and controls a language model with tools, so security reports are very welcome.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use GitHub's private reporting instead:

1. Open the [Security tab](https://github.com/Anarki-LNX/nuorb/security) of this repository.
2. Choose **Report a vulnerability** and describe the problem, how to reproduce it and which version you used.

Only the maintainer sees the report. You get an answer within a few days. Once a fix is published, the advisory is published too,
and you are credited if you like.

## Supported versions

| Version | Security fixes |
|---|---|
| Development Preview `0.7.8-dev.N` (currently `0.7.8-dev.2`) | in the next preview, please report against the newest one |
| Newest release (currently v0.7.7) | yes |
| Older releases | no, please update |

## What NuOrb does

- **Access:** the admin panel needs a password (scrypt). Sessions are stored as hashes, cookies are HttpOnly, Secure and
  SameSite=Strict. Phones and browsers pair with a one-time code and the certificate fingerprint. The server refuses write
  requests from foreign web pages and unknown host names. Both ports answer only private networks by default.
- **Separate users:** the admin panel, the agent, the coding gateway and the policy service run as separate users without Linux
  capabilities. NuOrb's own secrets belong only to the admin panel's user.
- **Rules outside the model:** a separate policy service decides about every tool call. The agent can submit calls to it but cannot
  change its rules. If the rules cannot be checked, calls are blocked. After the assistant has read outside content (web search,
  web page, file), every action with an effect needs your approval. Shell, files, browser and subagents are off by default.
- **Coding sandbox:** project tasks run only in a separate container without root, without Linux capabilities and with a
  read-only system. It has no way into the home network and reaches the internet only through a proxy with a fixed list. The
  installer checks the isolation and keeps coding off if something is wrong. Project tasks never fall back to another way.
- **Read-only containers:** the system of every container is read-only. They write only to their volumes and temporary memory.
- **Origin of the images:** every release and every published image has a signed proof of origin from GitHub (build provenance).
  The installer checks it with a current GitHub CLI for each image before it starts anything and pins the digest. Without a
  possible check it stops when it runs without questions, and otherwise asks first with the default "no". An image without a
  valid proof is never started. How to set this up: [INSTALL.md](INSTALL.md#3-check-the-origin-of-the-images).
- **Supply chain:** Python packages are installed only with pinned hashes. Every image publication is scanned (pip-audit, Grype)
  and ships an SBOM. Speech models are checked against stored checksums.
- **Changes to Hermes Agent:** a few small changes make sure NuOrb's rules cannot be skipped. They are documented in
  [NOTICE.md](NOTICE.md) and in the image.
- **No telemetry.** Outside connections are only the ones you choose (a cloud model, web search, weather), the one-time model
  downloads and an optional check for new releases.

Known limits, for example of cancelling and the sandbox: [STATUS.md](STATUS.md#known-limits). Before 0.7.8 is released, the open
security points still have to be closed.

## Please do not

- open ports 8443 or 8444 to the internet. Use a VPN when you are away.
- loosen the protection of the LXC, Docker or the sandbox to make something run.
- skip the origin check of the images.
- test against installations that are not your own.

---

# Sicherheitsrichtlinie (Deutsch)

**Meldungen:** Bitte **kein öffentliches Issue** öffnen, sondern im Reiter [Security](https://github.com/Anarki-LNX/nuorb/security)
auf **Report a vulnerability** gehen und Problem, Nachvollziehbarkeit und Version beschreiben. Nur der Maintainer sieht die Meldung,
die Antwort kommt innerhalb weniger Tage.

**Unterstützte Versionen:** die aktuelle Development Preview (`0.7.8-dev.2`, Korrekturen in der nächsten Preview) und das neueste
Release (v0.7.7). Ältere Releases bitte aktualisieren.

**Was NuOrb tut:** Passwort für das Admin-Panel, Kopplung mit Einmalcode und Zertifikats-Fingerabdruck, getrennte Benutzer ohne
Linux-Fähigkeiten, ein eigener Policy-Dienst für jeden Werkzeugaufruf außerhalb des Modells, Freigaben vor Aktionen mit Wirkung,
eine abgeschottete Coding-Sandbox ohne Weg ins Heimnetz, schreibgeschützte Container, ein kryptografischer Herkunftsnachweis für
jedes Image, den der Installer vor dem Start prüft, und keine Telemetrie. Einrichtung der Prüfung:
[INSTALL.de.md](INSTALL.de.md#3-herkunft-der-images-prüfen). Details: [Architektur](docs/architecture.de.md), Grenzen:
[STATUS.de.md](STATUS.de.md#bekannte-grenzen).

**Bitte nicht:** die Ports 8443 und 8444 ins Internet freigeben (unterwegs ein VPN nutzen), den Schutz von LXC, Docker oder Sandbox
lockern, die Herkunftsprüfung überspringen oder fremde Installationen testen.
