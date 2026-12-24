# YouTube Playlist Manager

A lightweight, **privacy-first desktop GUI (Flet) + local Web GUI + CLI toolkit** to clean up, audit, rename, and deduplicate your YouTube playlists using the **YouTube Data API v3**.

No Tkinter, no cloud backend, and zero data leaves your machine — runs natively as a **Flet desktop app** (`app.py`) or as a zero-dependency **local web GUI** (`gui.py`).

---

## Features

- **Native Desktop GUI (`app.py`, powered by Flet)** & **Local Web GUI (`gui.py`)**
  - **All Playlists:** Search, sort (title, video count, date), inline **Rename**, and single or bulk **Delete** with confirmation dialogs.
  - **Duplicates:** Group playlists by normalized title (`title.strip().lower()`), choose keep strategy (`Most videos`, `Oldest`, or `Newest`), uncheck any copy you want to preserve, and delete the rest.
  - **Dead Videos:** Scan every playlist for `[Deleted video]` and `[Private video]` placeholders and purge selected items.
  - **Tiny & Naming Review:** Spot empty/tiny playlists (configurable threshold) and placeholder or inconsistent titles (punctuation-only, `My playlist #N`, duplicate names, ALL CAPS / all lowercase).
- **Safe CLI Tools**
  - `cleanup_playlists.py` — dry-run by default; requires `--delete` **plus** typing `DELETE` before removing anything. Supports `--keep`, `--exclude-id`, `--credentials`, and `--token`.
  - `audit_playlists.py` — read-only audit saving `audit_report.json`; supports `--tiny-max` and `--purge-dead` (also requires typing `DELETE`).

---

## Quick Start

### 1. Clone & install

```bash
git clone https://github.com/Ekonop/youtube-playlist-manager.git
cd youtube-playlist-manager

python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Get OAuth 2.0 `credentials.json`

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create/select a project.
2. Go to **APIs & Services → Library**, search **YouTube Data API v3**, and click **Enable**.
3. Go to **Google Auth Platform / OAuth consent screen → Audience**:
   - Choose **External** and complete the required app name and email fields.
   - Under **Test users**, add your own Google account email.
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Select **Desktop app**, create it, and click **Download JSON**.
5. Save the file as `credentials.json` in the project root (next to `gui.py`).

### 3. Launch the GUI

**Option A — Flet Desktop App (recommended):**
```bash
python3 app.py
```

**Option B — Local Web GUI (zero frontend dependencies):**
```bash
python3 gui.py
```
Your browser will open at `http://127.0.0.1:8765`. Options: `--port <port>`, `--no-open`, `--credentials <path>`, `--token <path>`, `--report <path>`.

On first run, a Google OAuth tab lets you authorize your account and caches the token locally in `token.json` (`0600` permissions on POSIX).

---

## CLI Usage

### Deduplicate playlists

```bash
# 1. Dry run (default — makes no changes)
python3 cleanup_playlists.py --keep most-items

# 2. Delete duplicates (prompts you to type DELETE)
python3 cleanup_playlists.py --delete --keep most-items

# Keep an extra specific playlist ID even if its title matches
python3 cleanup_playlists.py --delete --keep most-items --exclude-id <PLAYLIST_ID>
```

Keep strategies:
- `most-items` *(default)*: highest `itemCount` → oldest `publishedAt` → lowest `id`
- `oldest`: oldest `publishedAt` → highest `itemCount` → lowest `id`
- `newest`: newest `publishedAt` → highest `itemCount` → lowest `id`

### Audit dead videos, tiny playlists & naming

```bash
# Read-only audit (saves audit_report.json)
python3 audit_playlists.py --tiny-max 5

# Remove dead/private/deleted placeholders (prompts you to type DELETE)
python3 audit_playlists.py --purge-dead
```

---

## Privacy & Security

- Runs strictly on localhost (`127.0.0.1`).
- `credentials.json`, `token.json`, `client_secret*.json`, and `audit_report.json` are all listed in `.gitignore` and never uploaded.
- System/special playlist IDs (`LL`, `WL`, `HL`, `LM`) are skipped automatically.
- Delete `credentials.json` and `token.json` anytime if you no longer need local access.

## License

[MIT](LICENSE)
