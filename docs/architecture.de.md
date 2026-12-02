# Architektur von NuOrb

[English](architecture.md) · [README](../README.de.md) · [Sicherheit](../SECURITY.md)

Diese Seite beschreibt die **Development Preview 0.7.8-dev.2** mit eingeschaltetem Coding. NuOrb folgt einer Idee: **ein
verlässlicher Agent** auf deiner eigenen Hardware, mit Regeln, die außerhalb des Sprachmodells durchgesetzt werden.

## Überblick

```mermaid
flowchart LR
  subgraph Clients["Deine Geräte (Heimnetz oder VPN)"]
    B["Browser: Admin-Panel :8444"]
    V["Browser oder Android-App: Sprachoberfläche :8443"]
  end

  subgraph Main["Container nuorb"]
    AD["Admin-Panel<br/>Passwort, Orb, Aufgaben"]
    UI["Sprachoberfläche und App-API<br/>nur nach Kopplung"]
    GW["Hermes Agent<br/>Gespräche und allgemeine Aufgaben"]
    CG["Coding-Gateway<br/>Projektaufgaben, eigener Benutzer"]
    POL["Policy-Dienst<br/>Regeln für jeden Werkzeugaufruf"]
    PX["LLM-Proxy<br/>für das Coding-Gateway"]
    STT["Spracherkennung<br/>Parakeet-TDT v3"]
    TTS["Sprachausgabe<br/>Piper"]
  end

  subgraph Coding["Coding (optional)"]
    SB["Container nuorb-sandbox<br/>ohne root, ohne Fähigkeiten"]
    EG["Container nuorb-egress<br/>Proxy mit fester Liste"]
  end

  LLM["Dein Server für Sprachmodelle<br/>Ollama, llama.cpp, vLLM, LM Studio"]
  CLOUD["Cloud-Modell, optional<br/>nur nach deiner Bestätigung"]
  NET["Internet"]

  B --> AD
  V --> UI
  AD --> GW
  AD --> CG
  UI --> GW
  UI --> STT
  UI --> TTS
  GW --> POL
  CG --> POL
  CG --> PX
  GW --> LLM
  PX --> LLM
  GW -.-> CLOUD
  CG -- "SSH, nur internes Netz" --> SB
  SB -- "einziger Weg nach außen" --> EG
  EG --> NET
```

## Die Teile

| Teil | Aufgabe |
|---|---|
| **Admin-Panel** (Port 8444) | Einrichtung, Einstellungen, der Living Intelligence Orb, Gespräche und Aufgaben. Braucht ein Passwort. Läuft als eigener Benutzer ohne Linux-Fähigkeiten. |
| **Sprachoberfläche und App-API** (Port 8443) | Nur für gekoppelte Handys und Browser. Ohne Kopplung liefert sie nur die Kopplungsseite. |
| **Hermes Agent** | Der Agent von Nous Research. Er führt Gespräche und allgemeine Aufgaben als Benutzer `hermes` aus, ohne Fähigkeiten. NuOrb ergänzt Werkzeuge wie Wetter und Smart Home über MCP. |
| **Coding-Gateway** | Eine zweite Agent-Instanz nur für Projektaufgaben, als eigener Benutzer, mit eigenen Daten. Sie erreicht Modelle nur über NuOrbs LLM-Proxy und führt Befehle nur in der Sandbox aus. Ohne funktionierende Sandbox startet sie nicht. |
| **Policy-Dienst** | Entscheidet über jeden Werkzeugaufruf beider Agenten. Er läuft als eigener Benutzer, und die Agenten können ihm Aufrufe nur vorlegen, nie seine Regeln ändern. Lassen sich die Regeln nicht prüfen, werden Aufrufe gesperrt. |
| **Sprache** | Erkennung mit NVIDIA Parakeet-TDT v3 (sherpa-onnx, CPU) und Ausgabe mit Piper, beides im Container. Audio verlässt deinen Server nicht. |
| **Sandbox** (`nuorb-sandbox`) | Der Arbeitsplatz der Projektaufgaben: ohne root, ohne Linux-Fähigkeiten, schreibgeschütztes System, keine Standardroute. Sie hängt nur an einem internen Netz. |
| **Egress-Proxy** (`nuorb-egress`) | Der einzige Weg aus der Sandbox ins Internet. Er erlaubt nur die Ziele einer festen Liste. |

## Wie eine Anfrage läuft

**Ein Gespräch:** Du schreibst in der großen Orb-Ansicht. Das Admin-Panel gibt den Text an Hermes. Hermes fragt dein Sprachmodell
und ruft vielleicht Werkzeuge auf, jeder Werkzeugaufruf geht zuerst an den Policy-Dienst. Die Antwort kommt zurück ins Panel. Ist
„Antworten vorlesen“ an, erzeugt Piper den Ton auf deinem Server, der Browser spielt ihn ab, und der Orb folgt genau diesem Ton.

**Eine Projektaufgabe:** Sie braucht ein Projekt, sonst wird sie abgelehnt. Das Coding-Gateway übernimmt sie, fragt das
Coding-Modell über den LLM-Proxy und führt Datei- und Shell-Werkzeuge per SSH in der Sandbox aus. Stoppst du sie, beendet NuOrb auch
den laufenden Befehl und meldet „abgebrochen“ erst, wenn geprüft ist, dass kein Prozess dieser Aufgabe mehr da ist.

## Der Living Intelligence Orb

- Eigener WebGL1-Renderer in einer Datei, ohne Bibliotheken, geladen von deinem Server. Schichten: ein Glaskörper mit Lichtnebel
  und Kern, Schleier, dreidimensionale Fäden, Funken und ein vorderes Glas mit Lichtkante. Alle Schichten teilen eine Form und
  dieselben Impulse.
- **Sprache:** Der Browser wertet die Tondatei aus, die wirklich abgespielt wird, in Schritten von 10 ms: Lautstärke, Tiefen,
  Mitten, Höhen und Silbenanfänge. Der Orb liest das an der aktuellen Abspielposition. Der Ton selbst läuft nie durch diesen
  Code. Scheitert die Auswertung, wird trotzdem vorgelesen, und der Orb bleibt ruhig.
- **Bedienung:** Der Orb folgt der Maus mit gedämpften Federn und kehrt weich zurück. Klicks und Tastatur funktionieren weiter.
- **Ausweichwege:** Ohne WebGL zeichnet er in 2D, ohne Canvas zeigt er eine CSS-Fassung. Bei reduzierter Bewegung läuft er ruhig
  und ohne Impulse. Ist er nicht sichtbar, pausiert er.

## Daten und Volumes

| Volume | Inhalt |
|---|---|
| `nuorb_data` | Gespräche, Gedächtnis und Einstellungen des Assistenten |
| `nuorb_state` | Admin-Zugang, gekoppelte Geräte, Zertifikate, Werkzeug-Regeln |
| `nuorb_models` | Sprachmodelle |
| `nuorb_coding`, `nuorb_sandbox_work` | Coding-Daten und die Projekte in der Sandbox |

Das System jedes Containers ist schreibgeschützt. Die Container schreiben nur in ihre Volumes und in temporären Speicher.

## Sicherheitsgrenzen

- **Netz:** Beide Ports antworten standardmäßig nur privaten Netzen. Nie ins Internet freigeben.
- **Benutzer:** Panel, Hermes, Coding-Gateway und Policy-Dienst laufen als getrennte Benutzer. NuOrbs eigene Geheimnisse gehören
  nur dem Benutzer des Panels.
- **Werkzeuge:** Shell, Dateien, Browser und Subagenten sind in Gesprächen standardmäßig aus. Nach dem Lesen fremder Inhalte
  braucht jede Aktion mit Wirkung deine Freigabe.
- **Sandbox:** abgeschottet wie oben beschrieben. Ihre Grenze ist die Sandbox, nicht ein einzelnes Projekt.
- **Herkunft:** Jedes veröffentlichte Image trägt einen signierten Herkunftsnachweis, und der Installer prüft ihn, bevor er
  etwas startet.

Hermes Agent ist an wenigen, offengelegten Stellen geändert, damit NuOrbs Regeln nicht übergangen werden können:
[NOTICE.md](../NOTICE.md). Bekannte Grenzen: [docs/quality.de.md](quality.de.md#lücken-und-bekannte-fehler).
