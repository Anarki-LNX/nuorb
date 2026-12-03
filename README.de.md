<p align="center">
  <img src="docs/media/orb-hero.png" width="760" alt="Der Living Intelligence Orb von NuOrb im Admin-Panel beim Sprechen">
</p>

<h1 align="center">NuOrb</h1>

<p align="center"><strong>Deine KI. Deine Hardware. Deine Regeln.</strong><br>
Ein persönlicher Open-Source-KI-Assistent, den du selbst betreibst.</p>

<p align="center"><strong><em>Mit Anspruch gebaut. Mit Sorgfalt geprüft.</em></strong></p>

<p align="center"><a href="https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3"><img src="https://img.shields.io/badge/Neu_ver%C3%B6ffentlicht-v0.7.8--dev.3_Development_Preview-ff9f43?style=for-the-badge&labelColor=0d1b24" alt="Neu veröffentlicht: v0.7.8-dev.3 Development Preview"></a></p>

<p align="center">
  <a href="docs/quality.de.md#automatisierte-tests"><img src="https://img.shields.io/badge/Unit--Tests-2125_bestanden-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="2125 Unit-Tests bestanden"></a>
  <a href="docs/quality.de.md#sandbox--und-sicherheitslauf"><img src="https://img.shields.io/badge/Sandbox_%26_Sicherheit-603_Pr%C3%BCfungen_bestanden-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="603 Sandbox- und Sicherheitsprüfungen bestanden"></a>
  <a href="docs/quality.de.md#veröffentlichte-images"><img src="https://img.shields.io/badge/Image--Pr%C3%BCfung-56%2F56-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="56 von 56 Image-Prüfungen"></a>
  <a href="INSTALL.de.md#3-herkunft-der-images-prüfen"><img src="https://img.shields.io/badge/Image--Herkunft-verifiziert-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="Image-Herkunft verifiziert"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/Lizenz-MIT-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="MIT-Lizenz"></a>
</p>

<p align="center"><sub>Development Preview 0.7.8-dev.3, Commit <code>f3b5fa3</code>. Quellen, Testläufe und bekannte Grenzen: <a href="docs/quality.de.md">Qualitätsbericht</a>.</sub></p>

<p align="center">
  <a href="INSTALL.de.md">Installation</a> ·
  <a href="docs/guide.de.md">Anleitung</a> ·
  <a href="docs/architecture.de.md">Architektur</a> ·
  <a href="docs/quality.de.md">Qualität</a> ·
  <a href="STATUS.de.md">Stand und Roadmap</a> ·
  <a href="README.md">English</a>
</p>

> **Neu: [Development Preview v0.7.8-dev.3](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3)**, mit einem Befehl installierbar, mit Spracheingabe im Admin-Panel.
> Öffentliche Testversion für amd64, auf GitHub eine Vorabversion, kein Release. Sie ist die hier gezeigte Version, und die
> Installationsbefehle unten verwenden sie. Das stabile Release bleibt v0.7.7, ältere Releases bleiben auf der
> [Release-Seite](https://github.com/Anarki-LNX/nuorb/releases).

## Ein neuer Ansatz für persönliche Intelligenz

NuOrb vereint Gespräche mit KI, Sprachbedienung, intelligente Aufgabensteuerung und abgeschottete Coding-Fähigkeiten in einer
selbst gehosteten Open-Source-Plattform.

Im Mittelpunkt steht der **Living Intelligence Orb**: eine ausdrucksstarke, interaktive Oberfläche, die auf die abgespielte
Sprache, auf deine Bedienung und auf die Aktivität des Assistenten reagiert.

NuOrb ist für lokale Intelligenz, Privatsphäre und deine Kontrolle gebaut. Du wählst deine Hardware, deine Sprachmodelle und
wie deine KI arbeitet.

Mehr als ein Chatbot. Mehr als ein Sprachassistent. Deine persönliche KI, nach deinen Regeln.

<p align="center">
  <a href="docs/media/orb-speaking-de.mp4"><img src="docs/media/orb-speaking.webp" width="720" alt="Der Orb, während NuOrb eine Antwort vorliest"></a><br>
  <sub>Der Orb folgt der Stimme, die wirklich abgespielt wird. <a href="docs/media/orb-speaking-de.mp4">Die Aufnahme mit Ton ansehen</a>,
  entstanden auf einer echten Installation der Preview mit einem lokalen Sprachmodell, in Echtzeit.</sub>
</p>

| | |
|---|---|
| <img src="docs/media/panel-large-de.png" alt="Die große Orb-Ansicht, während NuOrb eine Antwort spricht" width="420"> | <img src="docs/media/project-task-de.png" alt="Eine Projektaufgabe läuft in der Coding-Sandbox, der Orb ist angedockt" width="420"> |
| **Gespräch** mit vorgelesener Antwort | **Projektaufgabe** in der abgeschotteten Coding-Sandbox |
| <img src="docs/media/overview-de.png" alt="Die Übersicht des Admin-Panels mit den letzten Ergebnissen" width="420"> | <img src="docs/media/mobile-de.png" alt="Die große Orb-Ansicht auf einem Handy" width="200"> |
| **Übersicht** mit den letzten Ergebnissen | **Auf dem Handy** |

## Was NuOrb kann

| | |
|---|---|
| **Gespräche** | Sprechen oder schreiben. Antworten liest eine Stimme vor, die auf deinem Server läuft. |
| **Aufgaben** | Allgemeine Aufgaben laufen im Hintergrund. Projektaufgaben arbeiten in einer abgeschotteten Sandbox an einem Projekt. Du wählst immer selbst, was du startest. |
| **Coding-Sandbox** | Optional. Ein eigener Container ohne root und ohne Linux-Fähigkeiten, kein Weg ins Heimnetz, Internet nur über einen Proxy mit fester Liste. |
| **Lokal zuerst** | Ollama, llama.cpp, vLLM, LM Studio oder ein anderer OpenAI-kompatibler Server. Cloud-Modelle sind optional, mit eigenem Schlüssel, und werden erst nach deiner Freigabe genutzt. |
| **Sprache** | Spracherkennung und Sprachausgabe auf deinem eigenen Server, auf Deutsch und Englisch. |
| **Der Orb** | Eigener WebGL-Renderer ohne Bibliotheken. Er folgt der wirklich abgespielten Sprache, der Maus und dem Zustand des Assistenten. |
| **Kontrolle** | Bestätigungskarten vor Aktionen mit Wirkung, Passwort für das Admin-Panel, Kopplung für Geräte, keine Telemetrie. |
| **Smart Home** | Optional mit Home Assistant oder ioBroker. Schalten fragt immer zuerst nach. |

Was davon praktisch erprobt, was experimentell und was geplant ist: [STATUS.de.md](STATUS.de.md).

## Die Preview installieren

Du brauchst einen Linux-Rechner (amd64) mit Docker 28 oder neuer, etwa 8 GB freien Speicher und einen Server für
Sprachmodelle, zum Beispiel [Ollama](https://ollama.com). Alle Voraussetzungen und weiteren Wege: [INSTALL.de.md](INSTALL.de.md).

```bash
curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8-dev.3/install.sh | bash -s -- --coding --lang de
```

Die Adresse nennt die Version: Der Befehl installiert die Preview `0.7.8-dev.3` und nie das ältere `latest`. Er prüft jede Datei
und mit einer aktuellen [GitHub-CLI](INSTALL.de.md#3-herkunft-der-images-prüfen) die kryptografische Herkunft jedes Images. Am
Ende zeigt er die Adresse des Admin-Panels und einen Einrichtungscode. Auf Proxmox VE legt ein Befehl auf dem Host ein komplettes
LXC an: [INSTALL.de.md](INSTALL.de.md#proxmox-skript).

## Belegt, mit Quellen

Die Preview-Images hat [dieser Lauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47067968441) aus dem Tag `v0.7.8-dev.3` (Commit `f3b5fa3`) gebaut und veröffentlicht.
Bei jeder Installation unten hat der Installer ihre Herkunft kryptografisch geprüft.

| Prüfung | Ergebnis |
|---|---|
| Automatisierte Tests ([Lauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47065619241), `f3b5fa3`) | 2125 bestanden |
| Sandbox- und Sicherheitsprüfungen (lokaler Testaufbau, derselbe Produktcode) | 603 bestanden |
| Veröffentlichte Images von außen geprüft (Digests, Plattform, Herkunft) | 56 von 56 Prüfungen |
| Neuinstallation mit dem Einzeiler, aus der GitHub Container Registry und von Docker Hub | je 9 von 9 |
| Update von 0.7.8-dev.2 mit allen Daten, Rückweg und erneutes Update | 14 von 14 |
| Proxmox-Skript und -Template | **noch nicht auf einem echten Proxmox-Host getestet** |

Was diese Zahlen umfassen, was nicht, und die bekannten Fehler: [docs/quality.de.md](docs/quality.de.md).

## Dokumentation

| | |
|---|---|
| [INSTALL.de.md](INSTALL.de.md) | Voraussetzungen, alle Installationswege, Herkunftsprüfung, Updates, Sicherung, Fehlerbehebung |
| [docs/guide.de.md](docs/guide.de.md) | Ersteinrichtung, Modelle und Routing, Sprache, Aufgaben, Coding, Android-Kopplung, Smart Home |
| [docs/architecture.de.md](docs/architecture.de.md) | Wie die Teile zusammenspielen |
| [SECURITY.md](SECURITY.md) | Sicherheitsmodell und Meldung von Problemen |
| [docs/quality.de.md](docs/quality.de.md) | Testergebnisse mit Version, Commit und Grenzen |
| [STATUS.de.md](STATUS.de.md) | Was es gibt, was experimentell ist, was geplant ist |
| [docs/proxmox.de.md](docs/proxmox.de.md) | Proxmox VE |

## Open Source

NuOrbs eigener Code steht unter [MIT](LICENSE) © 2026 Anarki-LNX. NuOrb baut auf [Hermes Agent](https://github.com/NousResearch/hermes-agent)
von Nous Research auf. Die Sprachausgabe nutzt [Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0) mit den Stimmen Thorsten
und Joe (beide CC0), die Spracherkennung [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) mit NVIDIA Parakeet-TDT v3 (CC-BY-4.0).
Alle Bestandteile und Lizenzen: [NOTICE.md](NOTICE.md), [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) und [SOURCES.md](SOURCES.md).

NuOrb entsteht zum großen Teil mit KI-Unterstützung, siehe die [KI-Erklärung](AI_DECLARATION.md). Mitmachen:
[CONTRIBUTING.md](CONTRIBUTING.md). Claude, Gemma, Qwen und andere Namen sind Marken ihrer jeweiligen Inhaber.
