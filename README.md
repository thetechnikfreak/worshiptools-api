# ChurchTools & WorshipTools Sync Gateway

[![Docker](https://img.shields.io/badge/Docker-Ready-blue.svg)](https://www.docker.com/)
[![Python](https://img.shields.io/badge/Python-3.13-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Ein eigenständiger, produktionsreifer Docker-Container für die **vollautomatische, bidirektionale Synchronisation** zwischen **ChurchTools** und **WorshipTools (Presenter & Planning)** sowie ein API-Gateway für Folien- und Medien-Uploads.

Entwickelt für Kirchengemeinden, die ChurchTools für die Gemeinde- und Gottesdienstplanung nutzen und WorshipTools Presenter für die Präsentation im Gottesdienst einsetzen.

---

## Inhaltsverzeichnis
- [1. Was macht dieser Service?](#1-was-macht-dieser-service)
- [2. Synchronisations-Features](#2-synchronisations-features)
- [3. Schnellstart mit Docker](#3-schnellstart-mit-docker)
- [4. Konfiguration](#4-konfiguration)
  - [A. Umgebungsvariablen (.env)](#a-umgebungsvariablen-env)
  - [B. Mapping-Konfiguration (config.yaml)](#b-mapping-konfiguration-configyaml)
- [5. API-Referenz](#5-api-referenz)
  - [Service-Abfragen](#service-abfragen-für-automationen)
  - [Medien- & Folien-Uploads](#medien--und-folien-uploads)
  - [Synchronisations-Steuerung](#synchronisations-steuerung)
- [6. Linux Headless Folien-Rendering](#6-linux-headless-folien-rendering)
- [7. Externe Automations-Integrationen (n8n / Make / Webhooks)](#7-externe-automations-integrationen-n8n--make--webhooks)
- [Privacy](#privacy)
- [Terms](#terms)

---

## 1. Was macht dieser Service?

Die Software läuft im Hintergrund (z. B. auf einem Linux-Server via Docker) und hält beide Systeme synchron:

```
┌────────────────────────┐                    ┌────────────────────────┐
│      ChurchTools       │◄─── Bidirektional ─►│      WorshipTools      │
│  (Termine, Agenden,    │     Synchronisation │  (Presenter & Planning │
│   Dienste, Liedarchiv) │                     │   Firestore & Storage) │
└───────────▲────────────┘                    └───────────▲────────────┘
            │                                             │
            └─────────────────┬───────────────────────────┘
                              │
               ┌──────────────┴──────────────┐
               │    worshiptools-api         │
               │   (REST API & Automation)   │
               └─────────────────────────────┘
```

1. **Hintergrund-Synchronisation:** Gleicht in regelmäßigen Abständen (Standard: alle 2 Minuten) Termine, Lied-Metadaten, Ablaufpläne (Cues ↔ Agendapunkte) und Team-Zusagen ab.
2. **Folien- & Medien-Gateway:** Ermöglicht den direkten Upload von Grafiken (JPG, PNG) und PowerPoint-Folien (`.pptx`) in die Presenter-App – inklusive automatischer Konvertierung der Einzelfolien auf dem Server.
3. **Automations-Endpunkte:** Bietet Schnittstellen für externe Workflows (z. B. n8n, Make, Webhooks) mit getrennten Abfrage-Linien für ChurchTools und WorshipTools.

---

## 2. Synchronisations-Features

### Gottesdienste & Events
- **Same-Day Matching:** Gleicht Termine am selben Datum zuverlässig ab.
- **Konfliktlösung (Last-Writer-Wins):** Der Zeitstempel des letzten Autors entscheidet. Bei zeitgleichen Änderungen (innerhalb von 60 Sekunden) hat ChurchTools Vorrang.
- **Schutz von Sammelordnern:** Mehrtägige Termin-Container in WorshipTools (z. B. Sammlungen mit mehr als 3 Terminen) werden geschützt und niemals versehentlich in ChurchTools zerlegt oder dupliziert.
- **Feld-Mapping:** 
  - ChurchTools Termin-Titel ↔ WorshipTools Service-Typ
  - ChurchTools Untertitel / Thema ↔ WorshipTools Service-Name

### Lieder & Arrangements
- Synchronisiert Titel, Autoren, CCLI-Nummer, Tonart und Tempo (BPM).
- In WorshipTools erstellte Lieder werden in ChurchTools unter der Kategorie *„Verschiedenes“* mit Standard-Arrangement automatisch angelegt.

### Abläufe / Agenden
- WorshipTools Cues ↔ ChurchTools Event-Agenda.
- **Überschriften-Erhalt:** Gruppen wie *Werbung* oder *Main* werden als ChurchTools `header`-Elemente abgebildet.
- Lieder werden mit den passenden Arrangements verknüpft, Predigt und Lesungen als Text-Elemente synchronisiert.

### Team / Dienste
- Weist Dienstzusagen aus ChurchTools automatisch den Rollen in WorshipTools zu (z. B. *Klavier* ➔ *Piano*, *Ton* ➔ *Tontechnik* gemäß `config.yaml`).

---

## 3. Schnellstart mit Docker

### 1. Repository klonen
```bash
git clone https://github.com/deine-gemeinde/worshiptools-api.git
cd worshiptools-api
```

### 2. Konfigurationsdateien anlegen
```bash
cp .env.example .env
cp config.example.yaml config.yaml
```

Passe die Werte in `.env` und `config.yaml` mit deinen Zugangsdaten an.

### 3. Container starten
```bash
docker compose up -d --build
```

### 4. Logs prüfen
```bash
docker compose logs -f
```

---

## 4. Konfiguration

### A. Umgebungsvariablen (`.env`)

Kopiere `.env.example` nach `.env`:

```ini
# ChurchTools Konfiguration
CT_URL=https://deine-gemeinde.church.tools
CT_TOKEN=dein_churchtools_login_token

# WorshipTools Konfiguration
WORSHIPTOOLS_EMAIL=admin@deine-gemeinde.de
WORSHIPTOOLS_PASSWORD=dein_worshiptools_passwort
WORSHIPTOOLS_ACCOUNT_ID=deine-worshiptools-account-uuid

# API-Sicherheit (Optional)
# Wenn gesetzt, müssen alle API-Aufrufe mit "Authorization: Bearer <KEY>" authentifiziert werden.
SYNC_API_KEY=

# Server & Speicher
PORT=5000
SYNC_STATE_DB=/data/sync_state.sqlite
CONFIG_PATH=config.yaml

# Optional: Firestore Echtzeit-Listener (WorshipTools -> ChurchTools)
ENABLE_FIRESTORE_LISTENER=1
FIRESTORE_SYNC_DEBOUNCE_SECONDS=4

# Optional: Zero-Config Canva Team Web Portal (/canva, /portal)
PORTAL_ACCESS_CODE=
N8N_WEBHOOK_BASE_URL=https://n8n.deine-gemeinde.de/webhook
PORTAL_N8N_SECRET=
```

> **Tipp zum ChurchTools-Token:** Du findest deinen Login-Token in ChurchTools unter deinem Benutzerprofil ➔ Einstellungen ➔ Berechtigungen / API-Token.

---

### B. Mapping-Konfiguration (`config.yaml`)

In der `config.yaml` legst du fest, welcher Kalender synchronisiert wird und wie Rollen und Gottesdiensttypen gemappt werden:

```yaml
churchtools:
  calendar: "Gottesdienst"      # Name des Ziel-Kalenders in ChurchTools
  sync_days_ahead: 60           # Synchronisations-Zeitraum in Tagen
  sync_timezone: Europe/Berlin

# Zuordnung der Service-Typen zwischen ChurchTools und WorshipTools
# "ChurchTools Event-Titel": "WorshipTools Service-Typ"
service_types:
  "Gottesdienst": "Gottesdienst"
  "Abendgottesdienst": "Abendgottesdienst"
  "Familiengottesdienst": "Familiengottesdienst"
  "Jugendgottesdienst": "Jugendgottesdienst"

default_template: "Gottesdienst"

sync:
  interval_seconds: 120        # Hintergrund-Sync alle 2 Minuten
  tie_window_seconds: 60       # Zeitfenster bei gleichzeitigen Änderungen
  delete_mode: "off"           # "off" (empfohlen, sicher), "ct_only", "both"
  max_deletes_per_run: 3
  missing_runs_before_delete: 2

# Zuordnung von Diensten aus ChurchTools zu Rollen in WorshipTools
# "ChurchTools Dienst": "WorshipTools Rolle"
role_map:
  "Predigt": "Prediger"
  "Moderation": "Moderation"
  "Leitung": "Leitung"
  "Ton": "Tontechnik"
  "Licht": "Lichttechnik"
  "Video": "Stream"
  "Klavier": "Piano"
  "Orgel": "Piano"
  "Band": "Musik allgemein"

people_map: {}
```

---

## 5. API-Referenz

### Service-Abfragen (für Automationen)

#### 1. `GET /api/churchtools/services`
Liefert anstehende Gottesdienste aus **ChurchTools**.

- **Query-Parameter:**
  - `?filter_subtitle=1`: Liefert nur Termine mit eingetragenem Thema/Untertitel.
  - `?all=1` bzw. `?force=1`: Umgeht den internen Gesehen-Filter (liefert alle Termine).
  - `?days=60`: Betrachteter Zeitraum in Tagen (Standard: 60).
- **Beispiel-Response:**
  ```json
  {
    "success": true,
    "source": "churchtools",
    "count": 1,
    "services": [
      {
        "id": 56,
        "appointment_id": 321170,
        "type": "Gottesdienst",
        "title": "Gottesdienst",
        "subtitle": "Ein Zeichen der Hoffnung",
        "name": "Ein Zeichen der Hoffnung",
        "has_subtitle": true,
        "date": ["2026-10-25T09:00:00Z"]
      }
    ]
  }
  ```

#### 2. `GET /api/worshiptools/services`
Liefert anstehende Gottesdienste aus **WorshipTools** (WorshipTools-Linie).
- Gleiche Datenstruktur wie die ChurchTools-Linie mit `source: "worshiptools"`.
- Löst Service-Typ-IDs automatisch in Klarnamen auf und filtert Multi-Date Container heraus.

#### 3. `GET /api/new-services`
Kombinierter Endpunkt. Über den Parameter `?source=churchtools` (Standard) oder `?source=worshiptools` kann die gewünschte Quelle gewählt werden.

---

### Medien- und Folien-Uploads

#### 1. `POST /api/upload` (Datei-Upload)
Lädt eine Datei direkt in WorshipTools hoch. Erkennt den Dateityp automatisch:
- **Präsentationen (`.pptx`, `.ppt`):** Werden automatisch in Folienbilder zerlegt und in die Presenter-Collection `slides` eingetragen.
- **Grafiken (`.jpg`, `.jpeg`, `.png`):** Werden mit generierter Vorschau in die Mediathek hochgeladen.
- **Sonstige Dateien:** Werden im Account-Dateispeicher abgelegt.

```bash
curl -X POST http://localhost:5000/api/upload \
  -H "Authorization: Bearer <SYNC_API_KEY>" \
  -F "file=@Praesentation.pptx"
```

#### 2. `POST /api/upload-urls` (Batch-URL-Upload & Auto-Cuelist-Platzierung)
Lädt Dateien direkt von URLs herunter und importiert sie in WorshipTools. Bestehende Bibliotheks-Einträge mit gleichem Namen werden standardmäßig in-place überschrieben (`overwrite: true`). Erkannte Dateien (`Werbung_*`, `Title_*`/`Titel_*`, `Predigt_*`, `Clear_*`) werden automatisch in den passenden Gottesdienst-Ablauf (Matcher über `service_id` oder Datum/Titel) eingefügt bzw. aktualisiert:

- `overwrite` (bool, Standard: `true`): Bestehende Dateien in `media`/`slides` mit gleichem Namen überschreiben.
- `apply_to_cuelist` (bool, Standard: `true`): Cues automatisch im WorshipTools-Ablauf aktualisieren oder einfügen (Fallback, wenn `cuelist_mode` nicht gesetzt ist).
- `cuelist_mode` (`"smart"` | `"append"` | `"none"`, optional): Steuert die Ablauf-Platzierung:
  - `"smart"` (Standard bei `apply_to_cuelist: true`): Erkannte `Werbung_*`, `Title_*`/`Titel_*`, `Predigt_*`, `Clear_*` automatisch einordnen.
  - `"append"`: Alle hochgeladenen Medien/Präsentationen als neue Cues anhängen (optional in die Gruppe `cuelist_group`).
  - `"none"`: Nur in die Mediathek hochladen, Ablauf nicht verändern.
- `cuelist_group` (string, optional): Ziel-Gruppe für `cuelist_mode: "append"` (wird case-insensitive gesucht oder neu am Ende angelegt).
- `service_id` (string, optional): Explizite Gottesdienst-ID (sonst Auto-Matching über `title`).
- `auto_advance_seconds` (int, Standard: `8`): Automatischer Folienwechsel für `Werbung`- bzw. angehängte Präsentationen (`cue_foreground.data.autoAdvance`).
- `auto_advance_loop` (bool, Standard: `true`): Endlosschleife für Präsentations-Folien (`autoAdvanceComplete: "loop"`).
- `set_song_background` (bool, Standard: `true`): `Clear_*`-Folie als geloopten Hintergrund (`cue_background`) auf alle Lied-Cues setzen.
- `set_default_background` (bool, Standard: folgt `set_song_background`): `Clear_*`-Folie zusätzlich als accountweiten Standard-Service-Hintergrund (`defaultCueBackground` in `accounts/{account_id}`) setzen.
- Pro Datei in `files[]` optional: `"role": "default_background"` oder `"set_as_default_background": true`, um ein beliebiges hochgeladenes Bild als Standard-Service-Hintergrund zu setzen.

```bash
curl -X POST http://localhost:5000/api/upload-urls \
  -H "Authorization: Bearer <SYNC_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Gottesdienst 25.10.2026",
    "overwrite": true,
    "apply_to_cuelist": true,
    "auto_advance_seconds": 8,
    "auto_advance_loop": true,
    "set_song_background": true,
    "files": [
      { "name": "Title_Gottesdienst 25.10.2026.png", "url": "https://mein-speicher.de/title.png" },
      { "name": "Werbung_Gottesdienst 25.10.2026.pdf", "url": "https://mein-speicher.de/werbung.pdf" }
    ]
  }'
```

#### 3. Zusätzliche Hilfs-Endpunkte
- **`GET /api/worshiptools/cuelists`**: Listet anstehende Gottesdienste/Cuelists (`?include_past=1`, `?rows=50`) für Dropdowns & Auto-Matching.
- **`GET /api/storage/stats`**: Liefert aktuellen Cloud-Speicherverbrauch, Quota und `percent_used`.

#### 4. Dynamischer Werbefolien-Builder (ChurchTools Events + transparente Canva-PNG-Overlays)
Erstellt automatisch 1920×1080-Werbefolien als reguläre WorshipTools-Presenter-Präsentation (`Werbung_*.pdf`, offline-sicher mit 8 s Auto-Advance & Loop):
- **Hintergrund:** Verwendet die logo-freie Hintergrund-Seite (`role: "ads_background"` / Dateiname `AdsBg_*`), alternativ den zuletzt gespeicherten Hintergrund, die `Clear`-Folie (optional mit Eck-Retusche über `clear_corner_retouch: true`) oder einen Standard-Verlauf. Helligkeit wird automatisch gemessen (dunkles vs. helles Glassmorphism-Theme).
- **ChurchTools-Events:** Übersichtsfolie(n) *„Nächste Termine“* + Detail-Folien für Events mit Bild/Beschreibung/Link (1:1-Flyer unbeschnitten + QR-Code). Externe iCal-Abos und interne Termine werden standardmäßig ausgeblendet.
- **Statische Social-Folien (Website, WhatsApp, Instagram):** Transparente PNG-Overlays aus einem separaten Canva-Design werden via Alpha-Compositing direkt auf den aktuellen Sonntags-Hintergrund gelegt.
- **Endpunkte:**
  - `GET /api/ads/events` – gefilterte ChurchTools-Termine (`?days_ahead=21`, `?calendars=Gottesdienst,Jugend`, `?service_date=YYYY-MM-DD`).
  - `GET /api/ads/preview` – HTML-Vorschaugalerie (`?format=json` für Metadaten, `?slide=1` für einzelnes JPEG, `?refresh=1` für frische Overlays).
  - `POST /api/ads/generate` – erzeugt die `Werbung`-Präsentation unabhängig von Canva und trägt sie optional direkt in die passende Cuelist ein.
  - `GET / POST / DELETE /api/ads/overlays` – verwaltet lokale Fallback-PNG-Overlays in `<data_dir>/ads_overlays/`.
- **`POST /api/upload-urls` Modus (`ads_mode`):** `"canva"` (Standard, unverändert), `"churchtools"` (CT + Overlays) oder `"hybrid"` (Canva-Sonderfolien + CT + Overlays).

#### 5. Eingebautes Team-Web-Portal (Zero-Config ohne Canva Enterprise)
- **`GET /canva`** (Alias: **`GET /portal`**): Responsives Browser-Portal für das Medienteam (Canva-Ordnerbrowser, Gottesdienst- & YouTube-Stream-Auto-Matching, 8 s Werbung-Auto-Advance + Loop, One-Click „Alles veröffentlichen“).
- **`GET /canva/privacy`** & **`GET /canva/terms`**: Zweisprachige Datenschutzerklärung & Nutzungsbedingungen (DE/EN) für die Canva App Marketplace Einreichung.
- Konfigurierbar über `PORTAL_ACCESS_CODE` (fällt auf `SYNC_API_KEY` zurück), `N8N_WEBHOOK_BASE_URL` und `PORTAL_N8N_SECRET` (`X-Portal-Secret`).

---

### Ready-to-Import n8n-Workflows (`n8n/`)
- [`n8n/canva-service-publisher.json`](n8n/canva-service-publisher.json): Team-fähige Auth (`CANVA_ALLOWED_BRAND_IDS`, `CANVA_TEAM_ACCESS_CODE`, `PORTAL_N8N_SECRET`), Webhooks `GET /webhook/canva-context` und `GET /webhook/canva-designs` (Ordner-IDs per `CANVA_FOLDER_1_ID` / `CANVA_FOLDER_2_ID`), expliziter PDF-Export mit Polling-Loop, kombinierte Veröffentlichung (WorshipTools + Cuelist + 8 s Loop + optionales YouTube-Thumbnail). Unterstützt optional `ads_mode` (`canva` / `churchtools` / `hybrid` bzw. `ADS_DEFAULT_MODE`): ab `churchtools`/`hybrid` wird Seite 4 als logo-freier `ads_background` (`AdsBg_*.png`) übergeben und Seiten ab 5 im Modus `hybrid` als Canva-Sonderfolien exportiert.
- [`n8n/canva-static-ads-overlays.json`](n8n/canva-static-ads-overlays.json): Exportiert ein separates Canva-Design (`CANVA_STATIC_ADS_DESIGN_ID`) mit Social-/Info-Folien als **transparente PNGs** (`transparent_background: true`) über `GET /webhook/canva-static-ads`.
- [`n8n/canva-media-uploader-starter.json`](n8n/canva-media-uploader-starter.json): Universelle Starter-Vorlage für andere Teams, um Canva-Designs einfach als **Bilder (PNG)**, **PDF** oder **einzelne Seite** in die WorshipTools-Mediathek hochzuladen — optional direkt in eine wählbare Ablauf-Gruppe (`cuelist_mode: "append"`). Nutzt das Server-Driven-UI-Schema (`ui` in `/webhook/canva-context`), ganz ohne eigenes Canva-App-Build.
- [`n8n/canva-custom-app-blueprint.json`](n8n/canva-custom-app-blueprint.json): Minimaler Blueprint für eigene Canva-Apps komplett in n8n (zeigt alle Feldtypen `text`, `textarea`, `number`, `select`, `segmented`, `checkbox`, `switch`, `info`, `section`, `showWhen` und Action-Routing über `POST /webhook/canva-action`). Schema-Dokumentation: [`N8N_APP_BUILDER.md`](https://github.com/thetechnikfreak/canva-app-worshiptools/blob/main/N8N_APP_BUILDER.md).
- [`n8n/worshiptools-autofill-fixed.json`](n8n/worshiptools-autofill-fixed.json): Behobene Version des Autofill-Workflows (`\\n`-Syntaxfehler in `Canva Autofill (Gottesdienst)`, `Skip - No Subtitle` zurück an `Loop Over Services` statt Deadlock, `No New Services` NoOp statt `Stop and Error`).

---

### Synchronisations-Steuerung

- **`POST /api/sync`**: Löst sofort einen manuellen Synchronisationslauf aus (`?dry_run=1` für Trockenlauf).
- **`GET /api/sync/status`**: Zeigt den Status und das Ergebnis des letzten Laufs sowie den `firestore_listener`-Status (`connected`, `state`, `ready_collections`, `changes_detected`, `self_writes_ignored`, `syncs_triggered`, `last_error`) an.
- **Echtzeit-Sync (WorshipTools → ChurchTools):** Ein persistenter Firestore WebChannel-Listener überwacht `cuelists` und `songs` und löst nach Änderungen automatisch einen entprellten Sync aus (Standard: `4 s`, konfigurierbar über `FIRESTORE_SYNC_DEBOUNCE_SECONDS`, deaktivierbar mit `ENABLE_FIRESTORE_LISTENER=0`). Eigene Schreibvorgänge der API werden über `client.id` ignoriert. Das periodische `sync.interval_seconds` in `config.yaml` kann dadurch als Fallback für ChurchTools → WorshipTools und Team-Zuweisungen optional deutlich erhöht werden (z. B. `600`–`900`).

---

### Live-Status aus WorshipTools Presenter (Pusher)

#### `GET /api/live/state`
Liefert den aktuellen Live-Zustand des verbundenen WorshipTools-Presenter-Rechners in Echtzeit über Pusher (derselbe Kanal wie Presenter Remote / Stage Display).

- **Authentifizierung:** Der Live-Monitor holt automatisch ein auf Echtzeit beschränktes Token über `stage.worshiptools.com` (`wePresenterStageDisplayBrowser`, `discoverable: false`, zählt nicht gegen `maxSessions`). Optional kann ein Token per `WORSHIPTOOLS_PUSHER_TOKEN` überschrieben werden.
- **Query-Parameter:**
  - `?machine_id=<id>`: Fragt gezielt einen bestimmten Presenter-Rechner ab (Standard: zuletzt aktiver Rechner).
  - `?refresh=1`: Sendet `client-command` `activate` an Presenter und wartet kurz (bis 1,5 s) auf eine frische Antwort.
  - `?include_raw=1`: Hängt die unverarbeiteten Payloads (`client_event`, `slides`, `cuelist`) unter `raw` an.
- **Mögliche `slide_type`-Werte:** `song` (`text`), `presentation` (`slides` / `presentation` / `googleSlides`), `bible` (`bible`), `media` (`media`), `web` (`web`), `web_video` (`webVid`), `live_video` (`liveVid`), `lyric_video` (`sslvid`), `color` (`color`), `blank` (`inherit` / leer), `offline`.
- **Beispiel-Response:**
  ```json
  {
    "success": true,
    "connected": true,
    "pusher_state": "connected",
    "presenter_online": true,
    "machine_count": 1,
    "is_live": true,
    "slide_type": "song",
    "raw_type": "text",
    "foreground_type": "text",
    "background_type": "media",
    "presentation_source": null,
    "cuelist": { "id": "<serviceId>", "name": "Gottesdienst" },
    "current_cue": { "id": "<cueId>", "name": "Amazing Grace", "song_id": "<songId>" },
    "current_slide": { "id": "<cueId>-<slideId>-slide-1", "slide_id": "<slideId>", "number": 1, "total": 4 }
  }
  ```

#### `GET /api/live/stream`
Liefert Live-Status-Updates in Echtzeit als **Server-Sent Events (`text/event-stream`)** — ideal für das Bitfocus Companion Plugin.
- Sendet sofort ein initiales `event: state`-Paket sowie bei jeder Status-, Cue- oder Folienänderung.
- Sendet alle 15 Sekunden ein `: keepalive`-Kommentar.
- Optionaler Query-Parameter: `?machine_id=<id>`.

#### `POST /api/live/command`
Sendet einen Remote-Befehl (`client-command`) über Pusher an die aktive Presenter-Instanz (`logout` ist aus Sicherheitsgründen blockiert).
- **Beispiel-Body:**
  ```json
  { "action": "next" }
  ```
- **Unterstützte Aktionen:** `next`, `previous`, `activate`, `clearScreen` (`layer`: `"all"` | `"foreground"` | `"background"`), `fireCue` (`id` oder 1-basierter `index`), `fireSlide` (`id` oder 1-basierte `number`), `alert` (`value`), `stageAlert` (`value`), `media`.
- **Optional:** `"machine_id"` zur Auswahl eines bestimmten Presenter-PCs.
- **Statuscodes:** `200` gesendet, `400` ungültige/blockierte Aktion, `401` fehlender/falscher `SYNC_API_KEY`, `409` kein Presenter-PC online.

---

## 6. Linux Headless Folien-Rendering

WorshipTools Presenter benötigt für jede PowerPoint-Präsentation hochauflösende Einzelbilder (`slide_id.jpg`) und Thumbnails (`slide_id_thumbnail.jpg`).

Im Docker-Container ist dieser Prozess vollständig vorinstalliert:
- **LibreOffice Impress (`soffice`)** und **`poppler-utils` (`pdftoppm`)** rendern die Präsentationen headless auf Linux in gestochen scharfe JPEGs (150 DPI).
- Standard-Schriftarten (`fonts-dejavu-core`, `fonts-liberation`) sorgen für sauberes Schriftbild.
- Die API registriert die Folien mit dem aktuellen Presenter 2026 Schema (`type: "slides"`) und internen `presenter://`-URIs.

---

## 7. Externe Automations-Integrationen (n8n / Make / Webhooks)

Über die REST-API lässt sich der Dienst nahtlos in Automationsplattformen wie [n8n](https://n8n.io/), Make oder eigene Skripte einbinden:
- **Gottesdienst-Abfrage:** Periodischer Abruf von GET /api/churchtools/services oder GET /api/worshiptools/services zur Weiterverarbeitung anstehender Termine.
- **Folien- & Medien-Upload:** Übergabe von generierten oder exportierten Dateien per POST /api/upload-urls direkt an WorshipTools.

---

## Privacy

> Eigenständige Seite (ohne `#`-Anker): [`PRIVACY.md`](PRIVACY.md)

**WorshipTools Publisher (Canva App & Team Web Portal)** · Stand: Dezember 2026

### Deutsch — Welche Daten verarbeitet werden
Diese Anwendung verbindet Canva mit WorshipTools Presenter und YouTube für autorisierte Gemeindeteams. Verarbeitet werden ausschließlich Daten, die für die angeforderte Veröffentlichung erforderlich sind:
- **Canva-Benutzer- & Team-IDs** (`userId`, `brandId`) aus dem signierten Canva-JWT ausschließlich zur Autorisierungsprüfung.
- **Design-Metadaten & Exporte** (Design-ID, Titel, PNG-/PDF-/JPG-Exporte) zur Übertragung in die eigene WorshipTools-Mediathek sowie optional als YouTube-Livestream-Thumbnail.
- **Konfigurationsdaten im Browser** (Backend-URL, Auto-Advance-Einstellungen, gespeicherte Formularwerte) werden lokal im `localStorage` gespeichert.

Es findet kein Verkauf, kein Tracking und keine Weitergabe personenbezogener Daten an unbeteiligte Dritte statt. Exporte werden direkt an die konfigurierten Dienste (WorshipTools / YouTube) weitergeleitet und nicht dauerhaft auf fremden Werbe- oder Analyseservern gespeichert.

**Löschung & Kontakt:** Wende dich an den Administrator deines Gemeindeteams, um eine gespeicherte `brandId`-Freigabe oder Zugangsdaten zu widerrufen.

### English — Data We Process
This app connects Canva with WorshipTools Presenter and YouTube for authorized church media teams. It processes only the data required to complete user-initiated publishing actions:
- **Canva identifiers** (`userId`, `brandId`) from Canva's signed JWT solely to verify authorization for the team backend.
- **Design metadata & exports** (design ID, title, PNG/PDF/JPG exports) to upload slides/graphics to WorshipTools Presenter and optionally set a YouTube live broadcast thumbnail.
- **Local preferences** (backend URL, auto-advance seconds, toggles, persisted custom fields) stored in the user's browser `localStorage`.

We do not sell, rent, or share user data with third-party advertisers or analytics networks. Exported assets are transmitted strictly to the configured WorshipTools and YouTube accounts.

**Revocation & Deletion:** Contact your team administrator to remove an authorized `brandId`, revoke OAuth connections in Canva/Google, or request deletion of uploaded files in WorshipTools.

---

## Terms

> Eigenständige Seite (ohne `#`-Anker): [`TERMS.md`](TERMS.md)

**WorshipTools Publisher (Canva App & Team Web Portal)** · Stand: Dezember 2026

### Deutsch
- Die App darf ausschließlich von autorisierten Teams für eigene Inhalte genutzt werden, für die entsprechende Rechte an Canva-Design, WorshipTools-Account und YouTube-Kanal vorliegen.
- Die Nutzung setzt eine einmalige Verbindung eines Backends (z. B. selbst gehostete n8n-Instanz + WorshipTools-API-Gateway) voraus.
- Die Software wird „wie besehen“ (as is) unter der [MIT-Lizenz](LICENSE) ohne Gewährleistung bereitgestellt. Prüfe veröffentlichte Folien und Thumbnails vor Live-Gottesdiensten.
- Bei Missbrauch oder Überschreitung von API-Limits externer Anbieter (Canva, Google/YouTube, WorshipTools) kann der Zugang vorübergehend eingeschränkt werden.

### English
- Use this app only with designs, WorshipTools accounts, and YouTube channels you are authorized to manage.
- Publishing requires a team backend configured by an administrator (self-hosted n8n webhooks and WorshipTools API gateway).
- This software is provided "as is" under the [MIT License](LICENSE) without warranty of any kind. Always verify uploaded slides and thumbnails before going live.
- Access may be limited or revoked if API quotas or platform policies (Canva, Google/YouTube, WorshipTools) are violated.

---

## Lizenz

Veröffentlicht unter der [MIT-Lizenz](LICENSE). Kann von jeder Gemeinde frei verwendet und angepasst werden.
