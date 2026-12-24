# YouTube Playlist Manager

A lightweight, **privacy-first Flet desktop app + CLI toolkit** to clean up, audit, rename, and deduplicate your YouTube playlists using the **YouTube Data API v3**.

No Tkinter, no web server, and no cloud backend — runs natively on **Linux** and **Windows** with your credentials stored locally next to the app.

---

## Download Binaries

Grab the latest standalone executable from [GitHub Releases](https://github.com/Ekonop/youtube-playlist-manager/releases):

- **Linux (x86_64):** `YouTubePlaylistManager-linux-x86_64`
- **Windows (x86_64):** `YouTubePlaylistManager-windows-x86_64.exe`

*(On Linux, run `chmod +x YouTubePlaylistManager-linux-x86_64` before launching.)*

---

## Features

- **Native Desktop GUI (`app.py`, powered by Flet)**
  - **First-Run OAuth Setup Wizard:** Opens when `credentials.json` is missing, with 1-click Google Cloud Console links and **Auto-Import from Downloads**.
  - **All Playlists:** Search, sort (title, video count, date), inline **Rename**, and single or bulk **Delete** with confirmation dialogs.
  - **Duplicates:** Group playlists by normalized title (`title.strip().lower()`), choose keep strategy (`Most videos`, `Oldest`, or `Newest`), uncheck any copy you want to preserve, and delete the rest.
  - **Dead Videos:** Scan every playlist for `[Deleted video]` and `[Private video]` placeholders and purge selected items.
  - **Tiny & Naming Review:** Spot empty/tiny playlists (configurable threshold) and placeholder or inconsistent titles (punctuation-only, `My playlist #N`, duplicate names, ALL CAPS / all lowercase).
- **Safe CLI Tools**
  - `cleanup_playlists.py` — dry-run by default; requires `--delete` **plus** typing `DELETE` before removing anything. Supports `--keep`, `--exclude-id`, `--credentials`, and `--token`.
  - `audit_playlists.py` — read-only audit saving `audit_report.json`; supports `--tiny-max` and `--purge-dead` (also requires typing `DELETE`).

---

## Run from Source

### 1. Clone & install

```bash
git clone https://github.com/Ekonop/youtube-playlist-manager.git
cd youtube-playlist-manager

python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Launch the Desktop App

```bash
python3 app.py
```

If `credentials.json` isn't present yet, the built-in **Setup Wizard** walks you through the 3 one-time Google Cloud Console steps and lets you auto-import the downloaded `client_secret_*.json` from `~/Downloads`.

### Manual Google Cloud Console Setup (optional)

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create/select a project.
2. Go to **APIs & Services → Library**, search **YouTube Data API v3**, and click **Enable**.
3. Go to **Google Auth Platform / OAuth consent screen → Audience**, choose **External**, and add your Google account email under **Test users**.
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID → Desktop app → Download JSON**.
5. Save the file as `credentials.json` next to `app.py` (or the compiled binary).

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

- `credentials.json`, `token.json`, `client_secret*.json`, and `audit_report.json` stay strictly local and are listed in `.gitignore`.
- System/special playlist IDs (`LL`, `WL`, `HL`, `LM`) are skipped automatically.
- Delete `credentials.json` and `token.json` anytime if you no longer need local access.

## License

[MIT](LICENSE)
