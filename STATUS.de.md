# NuOrb: Stand und Roadmap

[English](STATUS.md) · [README](README.md) · [Installationsanleitung](INSTALL.de.md)

**Entwicklungsversion 0.7.8-dev.1, Branch `work-next`, 1. Dezember 2026. Das ist kein Release.** Das neueste Release ist
v0.7.7. Die Einzeiler und die veröffentlichten Images installieren diese Version, ohne die unten mit **0.7.8** markierten Funktionen.

## Was die Wörter bedeuten

| Wort | Bedeutung |
|---|---|
| **Umgesetzt** | Der Code ist da und hat automatische Tests. Das allein belegt nicht, dass es im Alltag funktioniert |
| **Praktisch geprüft** | Zusätzlich wirklich benutzt, mit dem genannten Aufbau. Über andere Hardware oder Modelle sagt das nichts |
| **Geplant** | Noch nicht vorhanden, siehe Roadmap |

Praktische Prüfungen gab es bisher **nur auf amd64**, mit Docker 29 und einem lokalen Qwen-Modell über Ollama. Es gab zwei Arten von Systemen:
- **Wegwerfinstallationen** auf einem PC, mit dem aktuellen Installer eingerichtet und über die normale API der Verwaltung
  benutzt, ohne Browser.
- **Der Testserver des Maintainers:** eine frühere Entwicklungsversion von 0.7.8, von Hand in einem Debian-LXC eingerichtet. Die
  Verwaltung ist dieselbe, der neue Installer wurde dort aber **nicht** benutzt.

## Funktionen

| Bereich | Stand | Praktisch geprüft | Nicht geprüft oder Grenzen |
|---|---|---|---|
| **Lokale KI** (Ollama, llama.cpp, vLLM, LM Studio, andere OpenAI-kompatible Server) | Umgesetzt | 0.7.8 mit Ollama und einem Qwen-Modell, auf beiden Systemen | Die anderen Server wurden nur mit früheren Versionen geprüft, siehe [INSTALL.de.md](INSTALL.de.md#4-gehirn). Nötig sind mindestens 64k Kontext |
| **Externe Modelle** (Claude, OpenAI, OpenRouter, DeepSeek, Gemini, Mistral, eigene Endpunkte) | Umgesetzt, optional, mit eigenem API-Schlüssel | Nicht mit 0.7.8 | Für andere Anbieter als Claude ist kein Lauf mit einem echten Schlüssel dokumentiert. Kosten berechnet der Anbieter. Für Coding wird ein Cloud-Modell nur genutzt, wenn du es erlaubst |
| **Verwaltung mit Standard- und Expertenmodus (0.7.8)** | Umgesetzt. Der Modus ändert nur die Anzeige, nie die Rechte | Vom Maintainer im Browser auf dem Testserver, ohne eigenes Ergebnis für jeden Schritt. Außerdem in einem echten Browser mit Beispieldaten | Auf den neuen Installationen nicht im Browser bedient |
| **Orb in drei Größen (0.7.8)**: Knopf, angedockt, groß | Umgesetzt | Wie oben | Reduzierte Bewegung und Kontrast nur im Code geprüft |
| **Gespräche** | Umgesetzt, es entsteht keine Aufgabe | Der Start auf den neuen Installationen. War auch Teil des Browsertests des Maintainers | Ein Gespräch im Panel ist nach dem Neuladen weg |
| **Allgemeine Aufgaben (0.7.8)** | Umgesetzt, ohne Projekt und ohne Sandbox | Auf beiden Systemen | |
| **Projektaufgaben (Coding, 0.7.8)** | Umgesetzt. Sie brauchen ein Sandbox-Projekt, sonst werden sie abgelehnt. Coding ist optional (`--coding`) | Kleine Aufgaben auf beiden Systemen: eine Datei lesen oder schreiben | Wie zuverlässig größere Aufgaben laufen, ist nicht bekannt. **Noch gibt es keinen unterstützten Weg**, ein eigenes Projekt in die Sandbox zu kopieren oder Änderungen daraus zu übernehmen. Nach Shell-Befehlen kann die Liste der Änderungen unvollständig sein. Testergebnisse, die das Modell nennt, prüft NuOrb nicht |
| **Coding-Sandbox und Netzkontrolle (0.7.8)** | Umgesetzt: eigener Container ohne root und ohne Linux-Fähigkeiten, kein Weg ins Heimnetz, nach außen nur über einen Proxy mit fester Liste | Auf beiden Systemen, dazu der Sicherheitslauf unten | Die Grenze ist die Sandbox, nicht der Projektordner: Aufgaben erreichen auch andere Projekte in derselben Sandbox. Braucht Docker 28 oder neuer |
| **Aufgaben abbrechen (0.7.8)** | Umgesetzt: Auch der laufende Befehl endet | Mit `sleep 120` auf beiden Systemen, der Prozess war danach weg | Im erweiterten Werkzeugmodus können Unteragenten weiterlaufen. Startet nur das Coding-Gateway neu, kann Coding gesperrt sein, bis der ganze Container neu startet |
| **Sprache** (Erkennen und Vorlesen, auf dem Server) | Umgesetzt, Deutsch und Englisch | 0.7.8: Auf einer neuen Installation wurde ein deutscher Satz vorgelesen und wieder erkannt | Aufnahme im Browser und Sprachoberfläche wurden mit 0.7.8 nicht erneut geprüft. **In der Verwaltung ist das Mikrofon ausgeschaltet** |
| **Android-App** (eigenständig, ihr Quellcode ist nicht in diesem Repository) | Umgesetzt: Koppeln, Gespräche, Diktat. Eine Entwicklungsversion kann auch Aufgaben | Aufgabenfunktionen: **nein** | Noch nicht öffentlich erschienen. Die Aufgabenfunktionen haben 169 eigene automatische Tests, aber keinen Test auf einem Handy und kein unabhängiges Review. Geräte mit Coding-Recht können noch keine allgemeinen Aufgaben starten. Beim Abbrechen zeigt die App vielleicht kurz „Pausiert“ |

## Installationswege

| Weg | Stand | Praktisch geprüft |
|---|---|---|
| **Docker mit fertigen Images** (`install.sh`) | v0.7.7 ist veröffentlicht. Für 0.7.8 sind **keine Images veröffentlicht**, weder auf GitHub noch auf Docker Hub. `nuorb-sandbox` und `nuorb-egress` gibt es dort noch gar nicht | 0.7.8 aus einer **lokalen** Registry installiert und aktualisiert, mit nachgebautem Release-Server. Die Herkunftsprüfung war nur für diesen Test abgeschaltet. Mit ihr wurden ungeprüfte Dateien und Images abgelehnt. Die echte Prüfung wurde mit v0.7.7 getestet (GitHub und Docker Hub). **Nicht geprüft:** ein Download von 0.7.8-Images |
| **Docker, aus dem Quellcode gebaut** (`install.sh --build`) | Umgesetzt (0.7.8) | Neuinstallation, Neustart, neue Container, Update und ein Rollback von Hand |
| **Docker Compose von Hand** | Umgesetzt, ohne Coding | Mit 0.7.8 nicht als Neuinstallation |
| **Proxmox-LXC** (Skript und Template, amd64) | Umgesetzt, für 0.7.8 angepasst | **Nein.** Die Skripte von 0.7.8 liefen nur mit nachgebauten Proxmox-Befehlen. Das Template wurde nicht gebaut |

- **arm64:** Die Basis-Images gibt es, und v0.7.7 ist für arm64 veröffentlicht. Die Images von 0.7.8 wurden auf arm64 **weder gebaut
  noch gestartet**.
- **Zurück zur vorigen Version (`--rollback`):** hat einmal von Hand zwischen zwei Builds aus dem Quellcode funktioniert, nach einem
  fehlgeschlagenen Update. **Nicht belegt:** der automatische Rückweg der Update-Hilfe, der Weg zurück auf v0.7.7 und zwischen
  veröffentlichten Images. Projekte werden nie zurückgesetzt.
- **Alle Daten mit Coding löschen:** nur mit nachgebautem Docker getestet.
- **Ein Neustart des ganzen Rechners** wurde mit Coding nicht geprüft.

## Testergebnisse

Die Tabelle zeigt verschiedene Arten von Prüfungen. **Bitte zähle die Zahlen nicht zusammen.** Mehrere Läufe derselben Prüfungen zählen einmal.

| Art der Prüfung | Ergebnis (lokal, amd64, 1. Dezember 2026) |
|---|---|
| **Automatische Tests** (Unit-Tests und Tests mit nachgebauten Diensten) | 2090 gelaufen, davon 15 übersprungen, 0 fehlgeschlagen. Die Tests des Installers sind darin enthalten |
| **Absichtlich eingebaute Fehler** | Diese Tests fanden 36 von 36 Fehlern, die in den Installationsweg eingebaut wurden. Das prüft die Tests selbst und zählt nicht als 36 weitere Produkttests |
| **Sicherheitslauf der Sandbox** in einem eigenen Testaufbau (Mock-Modell) | 601 Prüfungen bestanden (164 Sandbox, 206 Dateien, 231 Werkzeugregeln), 0 Fehler, 0 ausgelassen |
| **Dieselben Sandbox-Prüfungen** auf einem mit `install.sh` eingerichteten System | 156 bestanden, 0 Fehler, 1 ausgelassen (im Lauf darüber enthalten). Eine Wiederholung auf einem anderen System, keine zusätzlichen Prüfungen |
| **Neuinstallation mit echter Nutzung** (lokales Qwen-Modell) | Dieselben 14 Prüfungen auf zwei neuen Installationen (aus dem Quellcode und wie ein Release), alle bestanden |
| **Neustart, neue Container, Updates, Rollback** | Jeweils dieselben 6 Prüfungen. Mit dem endgültigen Code alle bestanden. Neustart und neue Container wurden mit einem etwas früheren Build geprüft, vor der letzten Korrektur der Dateirechte |
| **Proxmox-Skripte** (nachgebautes Proxmox) | 73 bestanden |
| **Linter** (ruff, mypy, shellcheck) | Keine Befunde |

Ein Update-Test schlug zuerst fehl, weil sich einige Dateien im Image nicht ausführen ließen. Der Image-Build setzt und prüft
diese Rechte jetzt selbst, und das wiederholte Update hat bestanden. Die Testergebnisse des öffentlichen Repositorys stehen auf der
[Actions-Seite](https://github.com/Anarki-LNX/nuorb/actions?query=branch%3Awork-next). Ein Push auf `work-next` startet die
automatischen Tests, die Linter und eine Prüfung der Python-Pakete auf bekannte Sicherheitslücken. Der Ende-zu-Ende-Test mit
Docker und der Migrationstest laufen dabei **nicht**.

## Bekannte Grenzen

- NuOrb ist ein junges Projekt und größtenteils mit KI geschrieben ([KI-Erklärung, englisch](AI_DECLARATION.md)). Bevor 0.7.8
  erscheint, muss der Maintainer noch die offenen Sicherheitspunkte durchgehen.
- Im erweiterten Werkzeugmodus laufen Shell- und Dateiwerkzeuge im NuOrb-Container. Dieser Modus trennt gekoppelte Geräte nicht
  voneinander. Er ist standardmäßig aus.
- Die Suche in früheren Gesprächen geht nur im Chat der Verwaltung. Sie filtert dort nicht nach Besitzer und umfasst
  deshalb auch Gespräche von Geräten. Für gekoppelte Geräte und Aufgaben ist sie gesperrt, bis sie filtern kann.
- Die Zusammenarbeit mehrerer Agenten ist derzeit kein Ziel. NuOrb setzt auf **einen verlässlichen Agenten**.

## Roadmap

Die Reihenfolge kann sich ändern, und es gibt keine Termine. Sicherheit, Privatsphäre und lokale Modelle gehen vor.

1. **Vor einem Release von 0.7.8:** veröffentlichte Testimages, Neuinstallationen damit (auch im LXC), offene
   Sicherheitspunkte, Updates und Rückweg
2. **Premium-Orb** und eine einfachere Gesprächsoberfläche
3. **Sichere Sprachsteuerung im Browser.** Bis dahin bleibt das Mikrofon in der Verwaltung aus
4. **Anmeldung mit ChatGPT (Sign in with ChatGPT)**, nur wenn OpenAI das für eine App wie NuOrb offiziell unterstützt
5. **Android:** Aufgaben verlässlich steuern und weniger Akku verbrauchen
6. **Bessere Berichte:** vollständige, gut lesbare Änderungen und Testergebnisse mit klarer Herkunft
7. **An eigenen Projekten arbeiten:** sie sicher in die Sandbox kopieren und Änderungen erst nach deiner Freigabe übernehmen
8. **Freigegebene Linux-Rechner:** Aufgaben nur auf Rechnern ausführen, die du erlaubst, mit festen Hostschlüsseln, eigenem
   Benutzer und wenigen Rechten

Frühere Pläne für die Zusammenarbeit vieler Agenten gehören **nicht** zu dieser Roadmap.
