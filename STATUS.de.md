# NuOrb: Stand und Roadmap

[English](STATUS.md) · [README](README.de.md) · [Qualität](docs/quality.de.md)

**Development Preview 0.7.8-dev.3**, 3. Dezember 2026. Eine öffentliche Testversion für amd64, kein Release, auf GitHub eine
[Vorabversion](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3). Installation mit einem Befehl: [INSTALL.de.md](INSTALL.de.md).

## Wohin NuOrb geht

NuOrb ist ein **persönlicher, lokal betreibbarer Open-Source-KI-Assistent**: ein verlässlicher Agent auf deiner eigenen Hardware,
mit deinen eigenen Modellen, unter deiner Kontrolle. Sicherheit, Privatsphäre und lokale Modelle kommen zuerst.

NuOrb soll **kein** Ersatz für vollständige Coding-Werkzeuge wie Claude Code oder OpenCode sein, und es braucht keine Plattform
aus vielen zusammenarbeitenden Agenten. Coding ist in NuOrb eine kontrollierte Fähigkeit deines Assistenten, in einer
abgeschotteten Sandbox.

## Was die Wörter bedeuten

| Wort | Bedeutung |
|---|---|
| **Vorhanden** | Umgesetzt, durch automatisierte Tests abgedeckt und mit der Preview praktisch erprobt |
| **Experimentell** | Umgesetzt und automatisch getestet, aber mit klaren Grenzen oder noch nicht praktisch erprobt |
| **Geplant** | Noch nicht da, siehe [Roadmap](#roadmap) |

Was genau erprobt wurde und mit welchen Ergebnissen: [docs/quality.de.md](docs/quality.de.md).

## Funktionen

| Bereich | Stand | Hinweise |
|---|---|---|
| **Living Intelligence Orb** im Admin-Panel: Knopf, angedockt, groß | Vorhanden | Folgt der wirklich abgespielten Sprache, der Maus und echten Zuständen. WebGL, mit 2D- und CSS-Ausweichweg |
| **Gespräche** im Admin-Panel | Vorhanden | Ein Gespräch im Panel ist nach dem Neuladen weg |
| **Allgemeine Aufgaben** | Vorhanden | Laufen im Hintergrund ohne Projekt und ohne Sandbox |
| **Projektaufgaben in der Coding-Sandbox** | Vorhanden | Kleine echte Aufgaben wurden erprobt. Wie zuverlässig größere Aufgaben laufen, ist noch nicht bekannt |
| **Aufgaben abbrechen** | Vorhanden | Beendet auch den laufenden Befehl. Manche Prozesse lassen sich nicht erkennen, siehe [bekannte Grenzen](#bekannte-grenzen) |
| **Coding-Sandbox und Netzkontrolle** | Vorhanden | Eigener Container, ohne root, ohne Fähigkeiten, kein Weg ins Heimnetz, Internet nur über einen Proxy mit fester Liste. Braucht Docker 28 oder neuer |
| **Lokale Modelle** (Ollama, llama.cpp, vLLM, LM Studio, OpenAI-kompatible Server) | Vorhanden | Mit der Preview erprobt: Ollama mit einem Qwen-Modell. Die anderen mit früheren Versionen. Mindestens 64k Kontext |
| **Modellrouting** je Rolle, Gehirn-Modi, Fallback-Kette | Vorhanden | Cloud-Ziele nur nach deiner Bestätigung. Manche Rollen sind für später gespeichert und wirken noch nicht, das Panel zeigt welche |
| **Externe Modelle** (Claude, OpenAI, OpenRouter, DeepSeek, Gemini, Mistral, eigene Endpunkte) | Experimentell | Mit eigenem API-Schlüssel. Einen dokumentierten Lauf mit echtem Schlüssel gibt es nur für Claude |
| **Spracherkennung und Sprachausgabe** auf dem Server, Deutsch und Englisch | Vorhanden | Die Erkennung wurde mit der Preview auf dem Server geprüft. Die Aufnahme in der Sprachoberfläche wurde nicht erneut erprobt |
| **Spracheingabe im Admin-Panel** | Experimentell | Im Orb-Panel nach einem Klick, nur lokale Spracherkennung, jede Aufnahme wird auf dem Server geprüft und nicht aufbewahrt. Mit echtem Server und Browser getestet, noch nicht mit einem echten Mikrofon |
| **Admin-Panel mit Standard- und Expertenmodus** | Vorhanden | Der Modus ändert nur die Anzeige, nie Berechtigungen |
| **Kopplung von Handys und Browsern** | Vorhanden | Einmalcode mit Zertifikats-Fingerabdruck |
| **Android-App** | Experimentell | Nicht öffentlich erschienen. Kopplung, Gespräche und Diktat. Aufgabenfunktionen gibt es in einer Entwicklungsversion, sie wurden nicht auf einem Handy getestet |
| **Smart Home** (Home Assistant, ioBroker) | Experimentell | Standardmäßig aus. Schalten fragt immer zuerst nach. Lokale Modelle machen hier mehr Fehler |
| **Kryptografische Herkunftsprüfung der Images** | Vorhanden | Macht der Installer mit einer aktuellen GitHub-CLI |
| **Installation mit einem Befehl** | Vorhanden | amd64, aus der GitHub Container Registry oder von Docker Hub. Erprobt auf einem PC: Neuinstallation von beiden und Update von 0.7.8-dev.2 mit allen Daten. Eine frühere Preview lief auch in einem bestehenden Proxmox-LXC |
| **Proxmox-Skript und -Template** der Preview | Experimentell | Mit der Vorabversion veröffentlicht. **Noch nicht auf einem echten Proxmox-Host getestet**, nur mit nachgebildeten Proxmox-Befehlen. Skript und Template unter `releases/latest` installieren weiter v0.7.7 |
| **arm64** | Geplant | Die Preview-Images gibt es nur für amd64 |
| **Gedächtnis und Gesprächssuche** | Experimentell | Die Suche in früheren Gesprächen geht nur im Chat des Admin-Panels und ist nicht nach Besitzer gefiltert. Für gekoppelte Geräte und Aufgaben ist sie gesperrt |

## Bekannte Grenzen

- **Abbrechen** erkennt nicht jeden Prozess einer Aufgabe: zum Beispiel Prozesse, die ihre Umgebungsvariablen leeren oder
  überschreiben, vom Kernel geschützte Prozesse (wie `ssh-agent`) und Prozesse, die das Werkzeug `execute_code` abkoppelt. Es ist
  keine Sicherheitsgrenze gegen bösartigen Code. Kann NuOrb nicht belegen, dass alles beendet ist, bleibt die Aufgabe bei „Wird
  abgebrochen“. Das braucht Linux 5.1 oder neuer.
- **Coding:** Die Grenze ist die Sandbox, nicht der Projektordner, Aufgaben können also andere Projekte in derselben Sandbox
  erreichen. Es gibt noch keinen unterstützten Weg, ein eigenes Projekt in die Sandbox zu kopieren oder ihre Änderungen zu
  übernehmen. Nach Shell-Befehlen kann eine Änderungsliste unvollständig sein. Testergebnisse, die das Modell nennt, prüft NuOrb nicht.
- Im erweiterten Werkzeugmodus laufen Shell- und Dateiwerkzeuge im NuOrb-Container. Dieser Modus trennt gekoppelte Geräte nicht
  voneinander. Er ist standardmäßig aus.
- Nach einem Neustart nur des Coding-Gateways kann Coding gesperrt bleiben, bis der ganze Container neu startet.
- **Zurückgehen** mit `--rollback` ist zwischen den veröffentlichten Previews 0.7.8-dev.3 und 0.7.8-dev.2 belegt, auf v0.7.7 nur in
  einem lokalen Nachbau. Der automatische Rückweg der Update-Hilfe im Panel ist nicht geprüft.
- **Den stabilen Einzeiler nicht über eine Preview laufen lassen:** Der Installer von v0.7.7 kennt Vorabversionen nicht und startet
  NuOrb ohne das Zustands-Volume (Anmeldung, Geräte, Heim-CA fehlen dann). `--rollback` mit dem Befehl der Preview holt alles zurück.
- Lehnt der Installer ein Image ohne gültigen Herkunftsnachweis ab, startet er es nie, die Einstellungen nennen aber schon die neue
  Version. Dann `--rollback` ausführen, wie er es meldet.
- NuOrb ist ein junges Projekt und entsteht zum großen Teil mit KI-Unterstützung ([KI-Erklärung](AI_DECLARATION.md)). Vor einem
  Release von 0.7.8 müssen die offenen Sicherheitspunkte noch geschlossen werden.

## Roadmap

Die Reihenfolge kann sich ändern, und es gibt keine Termine.

| | Thema | Was es bedeutet |
|---|---|---|
| 1 | **Sichere Spracheingabe im Browser** | Experimentell in 0.7.8-dev.3. Offen: Erprobung mit echten Mikrofonen |
| 2 | **Sicheres Gedächtnis im Admin-Panel** | Ansehen und verwalten, was der Assistent sich merkt, mit Zugriff nach Identität und Berechtigung. Eigene frühere Gespräche bleiben durchsuchbar |
| 3 | **Offizielle ChatGPT-Anmeldung** | Nur wenn OpenAI sie offiziell für eine App wie NuOrb unterstützt |
| 4 | **Android: Aufgabensteuerung** | Aufgaben vom Handy aus verlässlich starten, verfolgen und freigeben |
| 5 | **Android: Akkuverbrauch** | Weniger Akkuverbrauch der App |
| 6 | **Nachvollziehbare Ergebnisse** | Vollständige, gut lesbare Änderungen und Testergebnisse mit klarer Quelle |
| 7 | **Eigene Projekte** | Eigene Projekte sicher in die Sandbox kopieren |
| 8 | **Kontrollierte Übernahme** | Änderungen aus der Sandbox erst übernehmen, wenn du sie geprüft und freigegeben hast |
| 9 | **Autorisierte Remote-Linux-Worker** | Aufgaben nur auf Linux-Rechnern ausführen, die du freigibst, mit festen Host-Schlüsseln, eigenem Benutzer und wenigen Rechten |
| | **Vor dem Release 0.7.8** | Offene Sicherheitspunkte schließen, das Update von v0.7.7 mit veröffentlichten Images testen, den Proxmox-Weg auf einem echten Host prüfen |

## Versionen

| Version | Was sie ist |
|---|---|
| **[0.7.8-dev.3](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3)** | Aktuelle Development Preview: Installation mit einem Befehl, Spracheingabe im Panel. amd64, Docker Hub und GitHub Container Registry, gebaut aus `f3b5fa3` |
| 0.7.8-dev.2 | Frühere Preview mit dem Living Intelligence Orb, gebaut aus `ad4f916` |
| 0.7.8-dev.1 | Frühere Preview ohne den neuen Orb, gebaut aus `7c3fb87` |
| v0.7.7 | Neuestes Release. Das Tag `latest` und der Einzeiler `releases/latest/…` zeigen noch darauf |

Ältere Versionen und ihre Hinweise: [Releases](https://github.com/Anarki-LNX/nuorb/releases). Jede Änderung steht in der Git-Historie.
