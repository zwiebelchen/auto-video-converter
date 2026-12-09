# auto-video-converter

Überwacht einen Ordner nach neuen Medien-Dateien und konvertiert sie ins gewünschte Format.

Ein schlanker, selbst gehosteter Batch-Transcoder mit Web-Oberfläche: Er durchsucht eine Video-Library,
entscheidet anhand von **Profilen**, welche Dateien umzuwandeln sind, und arbeitet sie mit **ffmpeg** in
einer Warteschlange ab, entweder **zeitgesteuert per Cron-Ausdruck** oder **manuell** für ausgewählte Dateien
und Ordner. Komplett frei (GPL-3.0), ohne Limits, ohne Konto.

## Funktionen

- **Web-UI** mit Übersicht, Datei-Browser, Jobs, Profilen und Verlauf
- **Manuell:** in der UI Dateien/Ordner anhaken, Profil wählen, *Vorschau* oder *In Warteschlange*
- **Jobs mit Zeitplan:** Ordner + Profil + Cron-Ausdruck (z. B. `0 3 * * *`); jeder Lauf reiht nur ein,
  was neu ist bzw. laut Profil noch nicht passt. Ohne Zeitplan per Knopf startbar, mit Vorschau.
- **Profile** (Zielformat):
  - Video: HEVC, H.264, AV1 oder nur remuxen; Qualität (CRF/QP), Preset, optional herunterskalieren
  - Encoder: **CPU (Standard)**, optional VAAPI (Intel/AMD), Intel QuickSync, NVIDIA NVENC
  - **HDR → SDR** (Tonemapping per zscale/tonemap, Hable/Mobius/Reinhard) für HDR10/HLG-Quellen:
    automatisch, wenn das Ziel kein HDR halten kann (H.264, VAAPI/QSV), wahlweise immer oder nie
  - Container MKV/MP4/wie Quelle, Audio kopieren oder AAC/Opus/AC3, Untertitel übernehmen
  - Filter: Codecs überspringen (Standard: `hevc,av1`), nur bestimmte Codecs, Mindestgröße
  - eigene zusätzliche ffmpeg-Argumente
  - mitgelieferte Profile, u. a. **„H.264 CRF 22, max. 2,5 Mbit/s – _small daneben“**
    (`-c:v libx264 -crf 22 -maxrate 2500k -bufsize 5000k -profile:v high -level 4.1 -pix_fmt yuv420p`,
    Audio und Untertitel werden kopiert, Ergebnis als `Film_small.mkv` neben dem Original)
- **Was mit Ergebnis und Quelle passiert, entscheidest du pro Profil:**

  | Neue Datei | Quelle danach | Ergebnis |
  |---|---|---|
  | neben die Quelle (mit Suffix) | behalten | `film.mkv` + `film.hevc.mkv` |
  | neben die Quelle | in Archiv verschieben | `film.mkv` ist neu, Original liegt in `/archive/…` |
  | neben die Quelle | löschen | Original wird ersetzt |
  | in anderen Ordner | behalten / verschieben / löschen | neue Datei in `/output/…` (Unterordner bleiben erhalten) |

- **Sicher:** kodiert in eine temporäre Datei, prüft das Ergebnis mit ffprobe (Videostream vorhanden,
  Laufzeit stimmt) und fasst erst dann die Quelle an. Optional *Mindest-Ersparnis*: Wird die Datei nicht
  mindestens X % kleiner, wird das Ergebnis verworfen und das Original bleibt.
- Rechte, Besitzer und Zeitstempel der Quelle werden übernommen.
- Erledigte Dateien werden gemerkt, Cron-Läufe kodieren nichts doppelt (auch nicht die eigenen Ausgaben).
- Parallelität und Pause zur Laufzeit einstellbar, laufende Jobs abbrechbar, Log pro Datei.

## Schnellstart (Docker)

```bash
git clone https://github.com/zwiebelchen/auto-video-converter.git
cd auto-video-converter
# Pfade in docker-compose.yml anpassen, dann:
docker compose up -d --build
```

Danach: <http://host:8080>

Das Image wird außerdem bei jedem Push auf `main` gebaut und als
`ghcr.io/zwiebelchen/auto-video-converter:latest` veröffentlicht.

### Volumes

| Pfad im Container | Zweck |
|---|---|
| `/config` | SQLite-Datenbank (Profile, Jobs, Verlauf) |
| `/library` | die zu überwachende Library. Nur hier darf die UI browsen und einreihen |
| `/output` | Ziel für Profile mit „in anderen Ordner“ (frei wählbar, muss nur gemountet sein) |
| `/archive` | Ziel für Profile mit „Quelle in Archiv verschieben“ |

### Umgebungsvariablen

| Variable | Standard | Bedeutung |
|---|---|---|
| `PUID` / `PGID` | `1000` | Benutzer, unter dem kodiert wird (`0` = root) |
| `TZ` | `Europe/Berlin` | Zeitzone für die Cron-Ausdrücke |
| `AVC_LIBRARY_PATHS` | `/library` | mehrere Libraries mit `:` trennen |
| `AVC_WORKERS` | `1` | parallele ffmpeg-Prozesse beim ersten Start |
| `AVC_MAX_WORKERS` | `8` | Obergrenze für die Einstellung in der UI |
| `AVC_PORT` | `8080` | Port der Web-UI |
| `AVC_VIDEO_EXTENSIONS` | `mkv,mp4,m4v,avi,mov,…` | welche Endungen als Video gelten |
| `AVC_LOG_LEVEL` | `INFO` | Log-Level |

### GPU (optional)

Standard ist CPU-Encoding, eine GPU ist nicht nötig.

- **Intel/AMD (VAAPI, QuickSync):** `devices: ["/dev/dri:/dev/dri"]` in die Compose-Datei, im Profil
  Encoder *VAAPI* bzw. *QuickSync* wählen. Der Container nimmt den Benutzer automatisch in die Gruppe des
  Render-Devices auf.
- **NVIDIA:** nvidia-container-toolkit auf dem Host, GPU per `deploy.resources` durchreichen (siehe
  `docker-compose.yml`), Encoder *NVENC*.
- Im Tab **System** siehst du, welche Encoder ffmpeg kennt und welche Geräte im Container sichtbar sind.

Beim GPU-Encoding wird in Software dekodiert und auf der GPU kodiert. Das ist robust bei allen
Eingangsformaten. VAAPI/QSV kodieren dabei in 8 Bit.

## Wie entschieden wird, was umgewandelt wird

Eine Datei wird eingereiht, wenn

1. sie eine Video-Endung hat und ffprobe einen Videostream findet,
2. ihr Video-Codec **nicht** in *Überspringen, wenn Codec* steht (bzw. in *Nur diese Codecs*, falls gesetzt),
3. sie mindestens die *Mindestgröße* hat,
4. sie nicht schon mit diesem Profil verarbeitet wurde (gleicher Pfad und gleiche Größe) und keine vom
   Konverter selbst erzeugte Datei ist,
5. sie nicht schon in der Warteschlange steht.

Mit **erzwingen** (manuell) bzw. **Wiederholen** (Verlauf) werden die Punkte 2–4 ignoriert.

## Ohne Docker

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
AVC_DATA_DIR=./data AVC_LIBRARY_PATHS=/srv/videos python -m avc.main
```

`ffmpeg` und `ffprobe` müssen im `PATH` sein.

## Sicherheit

Die Web-UI hat **keine eigene Anmeldung**. Nicht direkt ins Internet stellen, sondern hinter einen Reverse
Proxy mit Authentifizierung (z. B. Nginx Proxy Manager mit Access List) oder nur im LAN betreiben.

## REST-API

Alles, was die UI kann, geht auch per API (OpenAPI-Doku unter `/docs`), zum Beispiel:

```bash
# Ordner manuell einreihen
curl -X POST http://host:8080/api/enqueue -H 'Content-Type: application/json' \
     -d '{"paths": ["/library/Filme/Neu"], "profile_id": 1}'
# Job sofort starten
curl -X POST http://host:8080/api/jobs/1/run
```

## Entwicklung

```bash
pip install -r requirements-dev.txt
python -m pytest -q      # braucht ffmpeg, erzeugt kleine Testvideos
```

Aufbau: `avc/engine.py` (Queue, Worker, Scan, Scheduler), `avc/profiles.py` (Profil-Modell,
ffmpeg-Kommando, Zielpfade), `avc/probe.py` (ffprobe, Datei-Katalog), `avc/main.py` (FastAPI),
`avc/static/` (Web-UI ohne Build-Schritt).

## Lizenz

GPL-3.0, siehe [LICENSE](LICENSE).
