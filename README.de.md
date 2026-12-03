<p align="center">
  <img src="docs/media/orb-hero.png" width="760" alt="Der Living Intelligence Orb von NuOrb im Admin-Panel beim Sprechen">
</p>

<h1 align="center">NuOrb</h1>

<p align="center"><strong>Deine KI. Deine Hardware. Deine Regeln.</strong></p>

<p align="center">Dein selbst gehosteter Open-Source-KI-Assistent.<br>
Gespräche, lokale Sprache, Aufgaben und eine optionale, abgeschottete Coding-Sandbox in einem ausdrucksstarken Erlebnis.<br>
Nutze deine eigenen lokalen Modelle oder verbinde bewusst einen Cloud-Anbieter. Du entscheidest, wohin deine Daten gehen und was NuOrb tun darf.</p>

<p align="center">
  <a href="#installieren"><strong>Installieren</strong></a> ·
  <a href="#erlebe-die-nächste-generation"><strong>Film ansehen</strong></a> ·
  <a href="#so-sieht-es-aus"><strong>So sieht es aus</strong></a> ·
  <a href="#geprüft-in-v078"><strong>Geprüft</strong></a> ·
  <a href="README.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8"><img src="https://img.shields.io/badge/Release-v0.7.8_stabil-ff9f43?style=flat-square&labelColor=0d1b24" alt="Release v0.7.8, stabil"></a>
  <a href="docs/quality.de.md#automatisierte-tests"><img src="https://img.shields.io/badge/Unit--Tests-2129_bestanden-22c6d8?style=flat-square&labelColor=0d1b24" alt="2129 Unit-Tests bestanden"></a>
  <a href="docs/quality.de.md#sandbox--und-sicherheitslauf"><img src="https://img.shields.io/badge/Sandbox_%26_Sicherheit-603%2F603-22c6d8?style=flat-square&labelColor=0d1b24" alt="603 von 603 Sandbox- und Sicherheitsprüfungen bestanden"></a>
  <a href="docs/quality.de.md#veröffentlichte-images"><img src="https://img.shields.io/badge/Image--Herkunft-gepr%C3%BCft-22c6d8?style=flat-square&labelColor=0d1b24" alt="Herkunft der Images geprüft"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/Lizenz-MIT-22c6d8?style=flat-square&labelColor=0d1b24" alt="MIT-Lizenz"></a>
</p>

<p align="center"><em>Mit Anspruch gebaut. Mit Sorgfalt geprüft.</em></p>

## Erlebe die nächste Generation

<p align="center">
  <a href="https://youtu.be/Z_T-s6mDPzg"><img src="docs/media/film-thumbnail.webp" width="760" alt="Vorschaubild des NuOrb-Produktfilms auf YouTube"></a><br>
  <a href="https://youtu.be/Z_T-s6mDPzg"><strong>▶ Den NuOrb-Produktfilm auf YouTube ansehen</strong></a><br>
  <sub>Der Film zeigt die Vision und das Erlebnis. Die Aufnahmen darunter zeigen, was NuOrb wirklich tut.</sub>
</p>

## So sieht es aus

<p align="center">
  <a href="docs/media/orb-speaking-de.mp4"><img src="docs/media/orb-speaking.webp" width="720" alt="Der Orb bewegt sich mit der Stimme, während NuOrb eine Antwort vorliest"></a><br>
  <a href="docs/media/orb-speaking-de.mp4"><strong>▶ 30 Sekunden Bildschirmaufnahme mit Ton (Deutsch)</strong></a> ·
  <a href="docs/media/orb-speaking-en.mp4">Englische Fassung</a><br>
  <sub>Echte Bildschirmaufnahmen einer Vorabversion von 0.7.8 mit einem lokalen Sprachmodell, in Echtzeit. Der Orb folgt der Stimme, die wirklich abgespielt wird.</sub>
</p>

| | |
|---|---|
| <img src="docs/media/panel-large-de.png" alt="Die große Orb-Ansicht, während NuOrb eine Antwort spricht" width="420"> | <img src="docs/media/project-task-de.png" alt="Eine Projektaufgabe läuft in der Coding-Sandbox, der Orb ist angedockt" width="420"> |
| **Gespräch.** Tippen oder sprechen, die Antwort hören, mit einer Stimme, die auf deinem eigenen Server läuft. | **Projektaufgabe.** NuOrb arbeitet in der abgeschotteten Coding-Sandbox an einem Projekt, der Orb bleibt angedockt. |
| <img src="docs/media/overview-de.png" alt="Die Übersicht des Admin-Panels mit den letzten Ergebnissen" width="420"> | <img src="docs/media/mobile-de.png" alt="Die große Orb-Ansicht in einem schmalen Browserfenster" width="200"> |
| **Übersicht.** Status, letzte Ergebnisse und was als Nächstes kommt. | **Schmales Fenster.** Das Panel in einem Browserfenster in Handygröße. |

## Was NuOrb kann

| | | |
|---|---|---|
| **Gespräche** | Tippen oder sprechen. Antworten kann NuOrb auf Deutsch oder Englisch vorlesen. | Vorhanden |
| **Aufgaben** | Allgemeine Aufgaben laufen im Hintergrund, Projektaufgaben in der Coding-Sandbox. Du wählst immer, welche du startest, und kannst sie abbrechen. | Vorhanden |
| **Coding-Sandbox** | Optional (`--coding`). Eigener Container ohne root und ohne Linux-Fähigkeiten, schreibgeschütztes System, kein Weg in dein Heimnetz, Internet nur über einen Proxy mit fester Liste. | Vorhanden |
| **Living Intelligence Orb** | Eigener WebGL-Renderer. Er folgt dem Ton, der wirklich abgespielt wird, der Maus und dem echten Zustand des Assistenten, mit 2D- und CSS-Ausweichweg. | Vorhanden |
| **Lokale Sprache** | Spracherkennung mit sherpa-onnx und NVIDIA Parakeet-TDT v3, Sprachausgabe mit Piper (Stimmen Thorsten und Joe). Alles läuft auf deinem Server. | Vorhanden |
| **Sprache im Admin-Panel** | Nach einem Klick mit dem Orb sprechen, nur lokale Erkennung, nichts wird aufbewahrt. Mit echtem Server und Browser getestet, noch nicht mit einem echten Mikrofon. | Experimentell |
| **Smart Home** | Home Assistant oder ioBroker. Standardmäßig aus, Schalten fragt immer zuerst nach. | Experimentell |
| **Android-App** | Kopplung, Gespräche und Diktat. Noch nicht öffentlich erschienen. | Experimentell |

Jede Einstufung mit Details: [STATUS.de.md](STATUS.de.md).

## Wähle dein Modell

NuOrb ist an kein Modell und keinen Server gebunden. Lokale Modelle kommen zuerst, Cloud-Modelle sind freiwillig.

| | Anbieter | Praktisch erprobt |
|---|---|---|
| **Lokale Modellserver** | [Ollama](https://ollama.com), llama.cpp, vLLM, LM Studio, LocalAI und andere Server mit der OpenAI-Chat-API | Ollama mit einem lokalen Qwen-Modell: mit v0.7.8. llama.cpp, vLLM und LM Studio: mit früheren Versionen. LocalAI: wird erkannt, nicht eigens erprobt |
| **Cloud-Modelle** (optional) | Anthropic Claude, OpenAI API, OpenRouter, DeepSeek, Google Gemini, Mistral, dein eigener kompatibler Endpunkt | Claude: ein dokumentierter Lauf mit echtem Schlüssel. Die anderen: experimentell |

- **Was ein Modell braucht:** Tool-Calling und mindestens 64k Kontext (am Server 65.536 einstellen).
- **Cloud nur bewusst:** mit deinem eigenen API-Schlüssel, abgerechnet beim Anbieter, genutzt erst nach deiner Bestätigung. NuOrb
  wechselt nie von selbst in die Cloud. Ein ChatGPT-Abo ist kein API-Guthaben, und eine Anmeldung mit ChatGPT gibt es nicht.
- **Routing:** lokal, automatisch oder remote, ein Modell je Rolle und eine Fallback-Kette. Das Panel zeigt, welche Rollen aktiv
  sind und welche nur für später gespeichert.

Einrichtung für jeden Server: [docs/guide.de.md](docs/guide.de.md#lokale-modelle).

## Sicherheit und Kontrolle

- **Du gibst Aktionen frei.** Vor Aktionen mit Wirkung erscheint eine Bestätigungskarte. Das Admin-Panel hat ein Passwort, Geräte
  koppeln sich mit Einmalcode und Zertifikats-Fingerabdruck.
- **Getrennte Rechte.** Die Teile von NuOrb laufen als getrennte Benutzer, ein eigener Regel-Dienst entscheidet über Werkzeuge. Der
  erweiterte Werkzeugmodus ist standardmäßig aus; ist er an, ist die Bestätigungskarte keine Sicherheitsgrenze.
- **Abgeschottetes Coding.** Der Sandbox-Container hat keinen Netzweg außer seinem Proxy. Der Proxy selbst filtert nur mit Squid,
  siehe [die Restrisiken](docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- **Geprüfte Images.** Der Installer prüft vor dem Start die kryptografische Herkunft jedes Images und legt seinen Digest fest.
- **Keine Telemetrie.** NuOrb sendet keine Nutzungsdaten. Ins Internet geht es für Downloads, die Release-Prüfung und Dienste, die
  du selbst verbindest.

Sicherheitsmodell und Meldung von Problemen: [SECURITY.md](SECURITY.md). Die Ports nie ins Internet freigeben, unterwegs ein VPN nutzen.

## Installieren

Linux auf **amd64**, Docker 28 oder neuer, 4 Kerne, etwa 6 GB RAM und 8 GB freie Platte, dazu ein Modellserver (siehe oben).
v0.7.8 gibt es **nur als Neuinstallation**: Ältere Installationen (bis v0.7.7) werden nicht aktualisiert.

| Weg | Befehl |
|---|---|
| **Docker**, Images aus der GitHub Container Registry | `curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8/install.sh \| bash -s -- --coding --lang de` |
| **Docker**, Images von Docker Hub | derselbe Befehl, dazu `--registry dockerhub` |
| **Proxmox VE**, das Skript legt ein neues LXC an | `bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8/nuorb-lxc.sh)" _ --coding --lang de` |
| **Proxmox VE**, fertiges LXC-Template | `nuorb-lxc-0.7.8-amd64.tar.zst` aus dem [Release](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8), installiert v0.7.8 beim ersten Start, ohne Coding |

```bash
curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8/install.sh | bash -s -- --coding --lang de
```

Ohne Coding: `--coding` weglassen. Der Installer prüft jede Datei und mit einer aktuellen
[GitHub-CLI](INSTALL.de.md#3-herkunft-der-images-prüfen) die Herkunft jedes Images. Am Ende zeigt er die Adresse des Admin-Panels
und einen Einrichtungscode. Alle vier Wege wurden mit v0.7.8 erprobt. Alles Weitere: [INSTALL.de.md](INSTALL.de.md).

## Geprüft in v0.7.8

Jede Zahl gehört zu ihrer eigenen Art von Prüfung. Bitte nicht addieren.

| Prüfung | Ergebnis | Quelle |
|---|---|---|
| Unit-Tests und Tests mit nachgebildeten Diensten | **2129 bestanden**, 22 übersprungen, 0 fehlgeschlagen | [Lauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47103125033), [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47106859740) |
| Sandbox- und Sicherheitsprüfungen, lokaler Testaufbau mit dem Release-Stand | **603 von 603** (166 Sandbox, 206 Dateiregeln, 231 Werkzeugregeln) | [Qualitätsbericht](docs/quality.de.md#sandbox--und-sicherheitslauf) |
| Veröffentlichte Images von außen geprüft | **56 von 56**: gleiche Digests auf GHCR und Docker Hub, linux/amd64, Herkunft | [Qualitätsbericht](docs/quality.de.md#veröffentlichte-images) |
| Neuinstallation aus GHCR und von Docker Hub, mit Coding | je **9 von 9** | [Qualitätsbericht](docs/quality.de.md#praktische-installationen) |
| Proxmox VE 9.2, echter Host: Skript mit Coding und LXC-Template | beide installiert und betriebsbereit | [Qualitätsbericht](docs/quality.de.md#praktische-installationen) |
| Eine ältere Installation (v0.7.7) mit dem neuen Installer, auf 7 Wegen | bleibt unverändert | [Qualitätsbericht](docs/quality.de.md#praktische-installationen) |

Nicht abgedeckt: arm64, ein echtes Mikrofon, echte Handys und Tablets für den Orb. Der End-to-End-Test der CI lässt drei
Abschnitte aus, die die Coding-Sandbox brauchen; die lokale Prüfung oben deckt sie ab. Alle Details und bekannten Fehler:
[docs/quality.de.md](docs/quality.de.md).

## Bekannte Grenzen

- Nur Neuinstallation, nur amd64. arm64 ist geplant.
- Coding-Sandbox: Der Proxy hat keine eigenen Netzregeln, die Sandbox keine Plattengrenze, und der Rückweg von Dateien kann kurz
  Speicher im NuOrb-Container belegen (S5 bis S7). Warum das den Release nicht sperrt: [coding-sandbox.md](docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- Projekte in der Sandbox sind noch nicht voneinander getrennt, und es gibt noch keinen unterstützten Weg, ein eigenes Projekt
  hineinzubringen oder seine Änderungen zu übernehmen. Testergebnisse, die das Modell nennt, prüft NuOrb nicht.
- Abbrechen erkennt nicht jeden Prozess einer Aufgabe. Die Android-App ist nicht öffentlich.

Alle Grenzen: [STATUS.de.md](STATUS.de.md#bekannte-grenzen). Was als Nächstes kommt: [Roadmap](STATUS.de.md#roadmap).

## Dokumentation

| | |
|---|---|
| [INSTALL.de.md](INSTALL.de.md) | Voraussetzungen, alle Installationswege, Herkunftsprüfung, Updates, Sicherung, Fehlerbehebung |
| [docs/guide.de.md](docs/guide.de.md) | Ersteinrichtung, Modelle und Routing, Sprache, Aufgaben, Coding, Android-Kopplung, Smart Home |
| [docs/architecture.de.md](docs/architecture.de.md) | Wie die Teile zusammenspielen |
| [docs/quality.de.md](docs/quality.de.md) | Testergebnisse mit Version, Commit, Digests und Grenzen |
| [STATUS.de.md](STATUS.de.md) | Was vorhanden ist, was experimentell ist, was geplant ist |
| [docs/proxmox.de.md](docs/proxmox.de.md) | Proxmox VE: Skript und Template |
| [SECURITY.md](SECURITY.md) | Sicherheitsmodell und Meldung von Problemen |

## Open Source

NuOrbs eigener Code steht unter [MIT](LICENSE) © 2026 Anarki-LNX. NuOrb baut auf [Hermes Agent](https://github.com/NousResearch/hermes-agent)
von Nous Research auf. Die Sprachausgabe nutzt [Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0) mit den Stimmen Thorsten
und Joe (beide CC0), die Spracherkennung [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) mit NVIDIA Parakeet-TDT v3 (CC-BY-4.0).
Alle Bestandteile und Lizenzen: [NOTICE.md](NOTICE.md), [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) und [SOURCES.md](SOURCES.md).

NuOrb entsteht zum großen Teil mit KI-Unterstützung, siehe die [KI-Erklärung](AI_DECLARATION.md). Mitmachen:
[CONTRIBUTING.md](CONTRIBUTING.md). Claude, Gemini, Qwen, Llama und andere Namen sind Marken ihrer jeweiligen Inhaber.
