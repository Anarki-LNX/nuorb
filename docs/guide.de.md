# NuOrb-Anleitung

[English](guide.md) · [README](../README.de.md) · [Installation](../INSTALL.de.md)

Diese Anleitung beginnt dort, wo die Installation endet: Das Admin-Panel ist offen, und du hast den Einrichtungscode. Sie beschreibt
die **Development Preview 0.7.8-dev.3**. Was praktisch erprobt und was noch experimentell ist: [STATUS.de.md](../STATUS.de.md).

**Inhalt:** [Ersteinrichtung](#ersteinrichtung) · [Das Admin-Panel](#das-admin-panel) · [Lokale Modelle](#lokale-modelle) ·
[Externe Modelle](#externe-modelle) · [Modellrouting](#modellrouting) · [Sprache](#sprache) · [Gespräche und Aufgaben](#gespräche-und-aufgaben) ·
[Coding-Sandbox](#coding-sandbox) · [Geräte koppeln und die Android-App](#geräte-koppeln-und-die-android-app) ·
[Smart Home](#smart-home) · [Sicher im Alltag](#sicher-im-alltag)

## Ersteinrichtung

1. `https://<server>:8444` öffnen, NuOrbs eigenes Zertifikat annehmen und den **Einrichtungscode** eingeben.
2. Ein Passwort für das Admin-Panel wählen. Es wird als Hash gespeichert (scrypt), NuOrb kann es dir später nicht anzeigen.
3. Sprache (Deutsch oder Englisch), Namen des Assistenten und eine Stimme wählen.
4. Das **Sprachmodell** wählen: deinen lokalen Server, einen Cloud-Anbieter oder beides. NuOrb testet die Verbindung und sagt dir,
   wenn der Kontext zu klein ist oder Tool-Calling fehlt.

Beim ersten Gespräch stellt sich der Assistent vor und fragt nach deinem Namen. Umbenennen geht jederzeit, auch einfach im
Gespräch („Ab jetzt heißt du Max“).

## Das Admin-Panel

- Der **Standardmodus** zeigt, was du im Alltag brauchst. Der **Expertenmodus** zeigt alle technischen Einstellungen. Der Modus
  ändert nur, was du siehst. Er ändert nie Berechtigungen, Freigaben oder Sicherheitsregeln, und wichtige Fehler und Warnungen
  erscheinen in beiden Modi.
- **Der Orb** kommt in drei Größen: als Knopf, angedockt neben der Seite oder groß. Die große Ansicht ist der Ort für Gespräche
  und Aufgaben.
- Der Orb zeigt nur echte Zustände: hört zu, denkt nach, spricht, arbeitet, wartet auf deine Freigabe, Fehler oder offline.
  Liest NuOrb eine Antwort vor, folgt der Orb der Sprache, die wirklich abgespielt wird.

Im Orb-Panel des Admin-Panels kannst du nach einem Klick auf das Mikrofon sprechen (experimentell). Das Mikrofon geht nie von
selbst an, erkannt wird nur lokal auf deinem Server, und die Aufnahme wird nicht aufbewahrt. Der Browser fragt beim ersten Mal nach
der Erlaubnis. Ausprobiert mit Browser und echtem Server, noch nicht mit einem echten Mikrofon.

## Lokale Modelle

NuOrb arbeitet mit Ollama und mit jedem Server, der die Chat-API von OpenAI spricht: llama.cpp, vLLM, LM Studio, LocalAI. Jeder
Server braucht **Tool-Calling**, mindestens **64k Kontext (65536)** und muss im Netz lauschen.

**Ollama** auf dem Rechner, auf dem es läuft:

```bash
sudo systemctl edit ollama
```

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0"
Environment="OLLAMA_CONTEXT_LENGTH=65536"
```

```bash
sudo systemctl restart ollama
sudo ufw allow from 192.168.1.0/24 to any port 11434 proto tcp          # nur dein Heimnetz
```

Läuft Ollama auf demselben Rechner wie NuOrb, auch Docker erlauben: `sudo ufw allow from 172.16.0.0/12 to any port 11434 proto tcp`.
In der Einrichtung die **IP-Adresse** eintragen, zum Beispiel `http://192.168.1.50:11434`, auch auf demselben Rechner. Namen wie
`pc.local` lösen im Container oft nicht auf. Am besten arbeiten Modelle mit gutem Tool-Calling, zum Beispiel Qwen, Gemma oder
Llama 3.x ab 8B.

**llama.cpp** (Port 8080):

```bash
llama-server -m Qwen3-8B-Q4_K_M.gguf --alias qwen3-8b --host 0.0.0.0 --port 8080 -c 65536 -ngl 99 --jinja
```

**vLLM** (Port 8000), der Tool-Parser hängt von der Modellfamilie ab (Qwen: `hermes`, Llama 3.1+: `llama3_json`, Mistral: `mistral`):

```bash
vllm serve Qwen/Qwen3-8B --host 0.0.0.0 --port 8000 --max-model-len 65536 --enable-auto-tool-choice --tool-call-parser hermes
```

**LM Studio** (Port 1234): im Entwickler-Reiter den Server starten, *Serve on Local Network* einschalten und das Modell mit
mindestens 65536 Kontext laden, **bevor** NuOrb fragt.

In der Einrichtung für diese Server „OpenAI-kompatibel“ wählen, die Adresse mit Port und ohne `/v1` eintragen und den API-Schlüssel,
falls der Server einen verlangt. Ollama, llama.cpp, vLLM (CPU-Image) und LM Studio wurden mit früheren Versionen von NuOrb getestet.
Die Preview wurde praktisch mit Ollama und einem lokalen Qwen-Modell erprobt.

## Externe Modelle

Cloud-Modelle sind **optional**. Du fügst sie mit deinem eigenen API-Schlüssel unter **Anbieter & Routing** hinzu: Claude
(Anthropic), OpenAI, OpenRouter, DeepSeek, Gemini, Mistral oder einen eigenen Endpunkt. Der Anbieter rechnet direkt mit dir ab,
und der Gesprächstext geht dann an ihn. Audio bleibt immer auf deinem Server.

- Ein Schlüssel wird im Admin-Panel eingegeben und nie wieder angezeigt. Schlüssel nicht in ein Gespräch schreiben.
- Ein OpenAI-API-Schlüssel wird nach Verbrauch abgerechnet. Ein ChatGPT-Abo gilt dafür nicht. Eine offizielle ChatGPT-Anmeldung
  steht auf der [Roadmap](../STATUS.de.md#roadmap), nur wenn OpenAI sie für eine App wie NuOrb unterstützt.
- Mit Claude gibt es einen dokumentierten Lauf mit echtem Schlüssel. Für die anderen Anbieter noch nicht.

## Modellrouting

Zwei Stellen entscheiden, welches Modell antwortet:

- **Modell & Fallback** legt den Gehirn-Modus für Gespräche fest: *Lokal* (nur dein eigener Server, nichts verlässt dein Netz),
  *Automatisch* (dein eigener Server, ein Cloud-Modell nur, wenn er nicht antwortet) oder *Remote* (nur ein Cloud-Modell).
- **Anbieter & Routing** legt ein Modell je Rolle fest: allgemeine Assistenz, Coding, Architektur, Testgenerierung,
  Dokumentation, Subagenten, Zusammenfassungen und Hintergrundaufgaben, dazu eine Fallback-Kette. Das Panel zeigt je Rolle, ob sie
  heute wirkt oder nur für später gespeichert ist.

**Cloud-Ziele brauchen deine Bestätigung.** NuOrb speichert ein Routing mit Cloud-Ziel erst, wenn du bestätigst, dass Gesprächstexte
an diese Anbieter gehen. Einen automatischen Wechsel zu einem Cloud-Modell gibt es nicht. Das Coding-Modell wählst du unter
**Einstellungen**, es wird nur für Projektaufgaben genutzt.

## Sprache

- Die **Spracherkennung** läuft auf der CPU deines Servers (NVIDIA Parakeet-TDT v3 mit sherpa-onnx), auf Deutsch und Englisch.
- Die **Sprachausgabe** nutzt Piper mit den Stimmen Thorsten (Deutsch) und Joe (Englisch), beide CC0.
- Die Sprachmodelle (etwa 530 MB) werden nach der Installation einmal geladen. Die Einrichtung zeigt den Fortschritt.
- **Antworten vorlesen** ist ein Schalter in der großen Orb-Ansicht. Die Antworten spricht dein Server, abgespielt werden sie im Browser.
- **Mit NuOrb sprechen** geht in der Sprachoberfläche (`https://<server>:8443`) und in der App. Im Admin-Panel nach einem Klick auf das Mikrofon im Orb-Panel (experimentell).
  Mit der Preview wurde die Spracherkennung auf dem Server geprüft, die Aufnahme in der Sprachoberfläche aber nicht erneut erprobt.

## Gespräche und Aufgaben

In der großen Orb-Ansicht wählst du eine von drei Eingabearten. Du wählst immer selbst, NuOrb wechselt nie von sich aus.

| Art | Was passiert |
|---|---|
| **Gespräch** | Eine direkte Antwort. Es entsteht keine Aufgabe. |
| **Allgemeine Aufgabe** | Läuft im Hintergrund ohne Projekt und ohne Sandbox, zum Beispiel eine Recherche oder eine Zusammenfassung. |
| **Projektaufgabe** | Arbeitet in der Coding-Sandbox an einem Projekt. Sie braucht ein Projekt. Ohne gültiges Projekt wird sie abgelehnt und läuft nie woanders. |

Aufgaben erscheinen mit ihrem Zustand in der Aufgabenliste. Eine laufende Aufgabe kannst du **stoppen**: NuOrb beendet auch den
laufenden Befehl und meldet erst „abgebrochen“, wenn es geprüft hat, dass kein Prozess dieser Aufgabe mehr da ist. Kann es das nicht
belegen, bleibt die Aufgabe bei „Wird abgebrochen“, statt etwas vorzutäuschen.

**Freigaben:** Vor einer Aktion mit Wirkung, zum Beispiel etwas senden oder ein Gerät schalten, zeigt NuOrb eine Karte und wartet
auf dich. „Einmal erlauben“ gilt genau für den angezeigten Aufruf. Hat der Assistent fremde Inhalte gelesen (eine Webseite, ein
Suchergebnis, eine Datei), braucht jede Aktion mit Wirkung für den Rest des Gesprächs eine Freigabe.

## Coding-Sandbox

Coding ist optional und wird bei der Installation mit `--coding` eingerichtet.

- **Was sie ist:** ein eigener Container ohne root, ohne Linux-Fähigkeiten und mit schreibgeschütztem System. Sie hat **keinen Weg
  in dein Heimnetz**. Ins Internet kommt sie nur über einen Proxy mit fester Liste (standardmäßig Python-Pakete).
- **Vor der ersten Projektaufgabe:** unter **KI-Zugänge** die Adresse des Modells bestätigen, unter **Einstellungen** das
  **Coding-Modell** wählen und unter **Projekte** ein Sandbox-Projekt anlegen.
- **Was eine Projektaufgabe kann:** Dateien lesen und schreiben und Befehle ausführen, in ihrem Projekt in der Sandbox.
- **Grenzen heute:** Es gibt noch keinen unterstützten Weg, ein eigenes Projekt in die Sandbox zu kopieren oder ihre Änderungen
  automatisch zu übernehmen. Aufgaben können andere Projekte in derselben Sandbox erreichen. Details: [STATUS.de.md](../STATUS.de.md).
- **Erlaubte Ziele im Internet:** `sandbox/egress/allowlist.txt` im Installationsordner. Ein Update behält deine geänderte Liste.

Kann der Installer die Sandbox nicht sicher einrichten, bleibt Coding aus. Projektaufgaben warten dann mit einem Grund und laufen
nie ohne Sandbox weiter.

## Geräte koppeln und die Android-App

Handys und Browser verbinden sich mit Port 8443 und brauchen eine **Kopplung**:

1. Im Admin-Panel: **Gerät koppeln** → neuen Kopplungscode erzeugen.
2. **Browser:** `https://<server>:8443` öffnen und den Code eingeben.
3. **Android-App:** „Server hinzufügen“ → QR-Code scannen. Ohne Kamera Adresse und Code von Hand eingeben. Die App zeigt dann den
   Fingerabdruck des Zertifikats, der mit dem im Admin-Panel übereinstimmen muss.

Ein Code gilt 10 Minuten und nur einmal. Gekoppelte Geräte stehen im Admin-Panel und lassen sich dort entfernen.

**Die Android-App ist noch nicht öffentlich erschienen.** Sie kann Kopplung, Gespräche und Diktat. Aufgabenfunktionen gibt es in einer
Entwicklungsversion, sie wurden aber noch nicht auf einem Handy getestet. Weniger Akkuverbrauch und eine verlässliche
Aufgabensteuerung stehen auf der [Roadmap](../STATUS.de.md#roadmap).

## Smart Home

NuOrb kann Licht, Steckdosen, Schalter, Szenen und Sensoren aus **Home Assistant** oder **ioBroker** abfragen und schalten.
Standardmäßig ist das **aus**.

1. Im Admin-Panel **Smart Home** öffnen.
2. Adresse und Zugang eintragen: bei Home Assistant ein Long-Lived Access Token aus deinem Profil, bei ioBroker den Adapter
   `rest-api` mit Benutzer und Passwort oder einem Token.
3. **Verbindung testen**, dann einschalten.

Lesen geht ohne Rückfrage, **Schalten zeigt immer eine Freigabekarte**. Der Container muss Home Assistant (Port 8123) oder ioBroker
(Port 8093) im Netz erreichen. Mit einem lokalen Modell unter **Modell & Fallback** die Werkzeugsuche ausschalten. Lokale Modelle
machen hier mehr Fehler als große Cloud-Modelle: In früheren Tests beantwortete ein lokales Modell etwa 10 von 16 Smart-Home-Fragen
richtig.

## Sicher im Alltag

- **Die Ports 8443 und 8444 nie ins Internet freigeben.** Unterwegs ein VPN nutzen.
- Shell, Dateien, Browser und Subagenten sind für den Assistenten standardmäßig **aus**. Wer sie unter **Werkzeuge** einschaltet,
  sieht eine Warnung: Eine Webseite kann versteckte Anweisungen enthalten.
- NuOrb sendet nichts über dich irgendwohin. Verbindungen nach außen gibt es nur, wenn du sie wählst (ein Cloud-Modell, Websuche,
  Wetter), dazu die einmaligen Modell-Downloads und, solange das Admin-Panel offen ist, höchstens alle 6 Stunden eine abschaltbare
  Prüfung auf neue Releases.
- Mehr: [SECURITY.md](../SECURITY.md) und [Architektur](architecture.de.md).
