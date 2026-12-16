# Local AI Photo Sorter (Ollama + GPS + People Fork)

> **Forked from [kairothq/claude-photo-sorter](https://github.com/kairothq/claude-photo-sorter)** — extended to run **100% locally and free with Ollama** (no Claude plan or API key required), plus **OpenCode CLI**, **smart GPS location folders**, **priority categories** (`Sunrise & Sunset`, `Food`, etc.), **blur/junk detection & sharpest-shot burst picker**, **local Apple Vision People/Face grouping**, an **interactive OpenStreetMap Map & Places manager**, **caption + OCR search**, and a **live activity feed**.

Point it at your camera roll. It reads every photo and video, groups by location and content, finds duplicates and blurry shots, clusters faces locally, and shows everything live on a local dashboard on your laptop.

![The dashboard sorting a camera roll](docs/preview.gif)

<sub>The demo above uses drawn placeholder images, not real photos.</sub>

## What's new in this fork

- **Ollama local vision (default, free & offline):** Uses a local vision model (e.g. `qwen2.5vl:7b` via Ollama) with zero rate limits and 100% privacy — your photos never leave your computer. Automatically skips duplicate copies and GPS-placed videos for speed.
- **OpenCode CLI support:** Can also label contact sheets via `opencode run` (auto-detects OpenCode Desktop / Herd / PATH).
- **Smart GPS location folders (`scripts/geocode.py`):**
  - Reads embedded EXIF GPS (JPEG/HEIC), video ISO 6709 GPS tags (`ffprobe`), and Google Takeout `.json` sidecars.
  - Uses **neighborhood names** inside your home city (e.g. `Dhumbarahi`) and **city names** when traveling (e.g. `Pokhara`), with optional date-based trip splitting (`Place YYYY-MM`).
  - Cleans ward-numbered names (e.g. `Kathmandu-08` → `Kathmandu`) and enforces `min_place_files` (default `15`) so tiny 1–2 photo stops don't create folder clutter.
- **Priority categories over location:** Categories like **`🌅 Sunrise & Sunset`**, **`🍜 Food & drinks`**, **`🧾 Documents & receipts`**, **`📱 Other screenshots`**, and **`🐶 Pets & animals`** always go to their topic folder even when the photo has GPS.
- **Interactive Map & Places UI:** Browse all your GPS photo clusters on an OpenStreetMap map, click a cluster to view those photos, click anywhere on the map to drop custom pins (`Home`, `Office`), and edit `home_cities`, `aliases`, and `trips` right in the browser.
- **Blurry / Junk detector & Best-Shot picker:** Measures Laplacian sharpness and dark/pocket-shot exposure, keeps the **sharpest** photo in burst/near-duplicate groups, and flags blurry shots into `_Review/blurry`.
- **Local Face / People grouping (`scripts/faces.py`, macOS):** Uses Apple's native Vision framework on Apple Silicon to cluster faces locally, name people, and browse photos by person.
- **Searchable library (Captions + OCR):** Ollama saves a short description and readable text for each photo (`captions.json`). Press `/` or click **Search** to filter across places, captions, screenshot text, people, dates, and folders.
- **Live activity feed:** Watch real-time per-photo progress, counters, and captions streaming inside the running card instead of a blank spinner.

## Quick start (Ollama — free, local & offline)

Works best on macOS (Apple Silicon M-series recommended); Windows and Linux also work (minus Apple Vision face grouping).

```bash
# 1. Clone this fork
git clone https://github.com/addanist/claude-photo-sorter.git
cd claude-photo-sorter

# 2. Install Ollama and pull a vision model (once)
brew install ollama
brew services start ollama
ollama pull qwen2.5vl:7b

# 3. Install Python dependencies (once) and start the dashboard
./setup.sh          # needs Python 3.9+ and ffmpeg (brew install ffmpeg)
./start.sh          # opens http://127.0.0.1:8765
```

**In the dashboard:**
1. **Choose folder:** pick the folder with your photos (a Google Takeout export, Apple Photos export, or any folder).
2. Pick where the sorted copies should go (default is `<your folder> (sorted)`). Your originals are **never** moved, renamed, or deleted. On macOS APFS, copies are instant clones taking no extra space.
3. Press **Start sorting** (or open **Advanced** to switch between Ollama, OpenCode, Claude, or Jev, toggle GPS location sorting / face grouping, or test on 200 random files first).

<details>
<summary>Don't have your photos on your computer yet?</summary>

- **Google Photos:** go to [takeout.google.com](https://takeout.google.com), select only Google Photos, download, and unzip everything into one folder.
- **iPhone or Apple Photos:** in Photos on your Mac, select all, then File > Export > Export Unmodified Originals, into a new folder.
</details>

## Customizing locations (`places.json`)

Copy [places.example.json](places.example.json) to `places.json` (gitignored so your personal pins stay private), or edit it directly from **Map & Places** in the dashboard:

```json
{
  "home_cities": ["Kathmandu"],
  "trips": false,
  "min_place_files": 15,
  "priority_categories": ["sunrise_sunset", "food", "docs", "screenshots", "pets"],
  "aliases": { "Dhumbarahi": "Home" },
  "pins": [
    { "name": "Home", "lat": 27.7278, "lon": 85.3447, "radius_m": 250 }
  ]
}
```

- `home_cities`: cities where neighborhood names are used instead of the city name (leave empty `[]` to auto-detect your most frequent city).
- `trips`: set `true` to split travel cities by date (`Pokhara 2025-11`), or `false` for one folder per city (`Pokhara`).
- `min_place_files`: minimum photos required before creating a dedicated location folder; smaller stops fall back to visual categories.
- `priority_categories`: visual category keys that override GPS location folders.

## The dashboard

| | |
|---|---|
| **Sort with Ollama** | Before sorting: asks for anything missing, then starts. After sorting: replays the animation (`?d=20` for slower replay). |
| **Search** (`/`) | Instant search across captions, screenshot OCR text, places, dates, people names, folders, and filenames. |
| **Map & Places** | Interactive OpenStreetMap pin map of your GPS photos, custom pin creator, and `places.json` editor. |
| **People** | Local Apple Vision face groups — click a person to browse their photos, or rename them inline. |
| **New sort** | Pick a new photos folder and destination. |
| **Advanced** | Edit folders, switch labeler (Ollama / OpenCode / Claude / Jev), toggle GPS or People grouping, or test 200 files first. |
| **Click a folder** | Browse everything in it (including **Duplicates** and **Blurry & Junk**). Click a photo for full size, arrow keys to flip, and **Move to** another folder. |
| **Open sorted folder** | Opens the result in Finder. |
| ☀ / ☾ | Light or dark mode. |

Want a look without your own photos? Run `./start.sh --demo`.

## Labeler comparison

| | Ollama (default) | OpenCode | Claude | Jev (optional) |
|---|---|---|---|---|
| What | Local vision model (`qwen2.5vl:7b`), 1 thumbnail at a time + captions & OCR | `opencode run` on 30-photo contact sheets | `claude -p` on 30-photo contact sheets | [TypeSafe's](https://typesafe.ai) Jev 1.14 image model |
| Cost | Free, unlimited | Uses your OpenCode provider / plan | Included in your Claude plan | Billed per file (~980 tokens) |
| Privacy | **100% offline on your computer** | Previews sent to configured OpenCode provider | Previews read by Claude Code | 280px preview sent to TypeSafe API |
| Setup | `brew install ollama && ollama pull qwen2.5vl:7b` | Install OpenCode | Install Claude Code | Put `JEV_KEY=...` in `.env` |

## Privacy

- The dashboard only listens on `127.0.0.1`, so nothing else on your network can reach it.
- Previews, labels, captions, face crops, and `places.json` live in gitignored paths (`dashboard/data/`, `dashboard/peek/`, `work/`, `places.json`) and are never committed.
- With Ollama + Apple Vision, both visual labeling and face grouping run 100% locally on your machine (only coarse ~110m GPS cluster centers are reverse-geocoded once via OpenStreetMap Nominatim and cached locally).

## Running scripts by hand

Every step is a standalone script in `scripts/`:
- `scan.py` — inventory, hashes, EXIF/video GPS & dates, sharpness/blur score, thumbnails
- `dupes.py` — exact & near-duplicate/burst detection (sharpest-shot keeper) + blurry flagging
- `geocode.py` — clustered Nominatim reverse geocoding + `places.json` rules
- `faces.py` — local macOS Apple Vision face detection & clustering
- `label_ollama.py` / `label_opencode.py` / `label_claude.py` / `label_jev.py` — AI labeling
- `apply.py` — builds sorted folders (APFS clones on macOS), `_Review/duplicates/`, `_Review/blurry/`, `sorted.csv`, and `duplicates.csv`

## License

MIT — originally created by [kairothq/claude-photo-sorter](https://github.com/kairothq/claude-photo-sorter).
