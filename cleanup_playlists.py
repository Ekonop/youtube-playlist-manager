#!/usr/bin/env python3
"""Safely find and delete duplicate YouTube playlists using the YouTube Data API v3.

Runs in dry-run mode by default. Pass --delete to actually remove duplicate
playlists after an explicit interactive confirmation prompt.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from typing import Iterable

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/youtube"]

# Known special/system playlist IDs that should never be deleted.
SYSTEM_PLAYLIST_IDS = {"LL", "WL", "HL", "LM"}


@dataclass(frozen=True)
class Playlist:
    playlist_id: str
    title: str
    item_count: int
    published_at: datetime
    published_at_raw: str

    @property
    def normalized_title(self) -> str:
        return self.title.strip().lower()

    @property
    def created_display(self) -> str:
        return self.published_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Find and optionally delete duplicate playlists in your YouTube account. "
            "Runs as a dry run by default."
        )
    )
    parser.add_argument(
        "--keep",
        choices=("most-items", "oldest", "newest"),
        default="most-items",
        help="Strategy for choosing which playlist to keep in each duplicate group (default: most-items).",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Enable deletion mode (still requires typing DELETE to confirm).",
    )
    parser.add_argument(
        "--credentials",
        default="credentials.json",
        help="Path to OAuth 2.0 Desktop app client secrets file (default: credentials.json).",
    )
    parser.add_argument(
        "--token",
        default="token.json",
        help="Path to cached OAuth 2.0 token file (default: token.json).",
    )
    parser.add_argument(
        "--exclude-id",
        action="append",
        default=[],
        help="Playlist ID to always keep (never delete). Can be specified multiple times.",
    )
    return parser.parse_args()


def parse_iso_datetime(value: str) -> datetime:
    """Parse an RFC 3339 / ISO 8601 timestamp from the YouTube API into a UTC datetime."""
    if not value:
        return datetime.max.replace(tzinfo=timezone.utc)
    normalized = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return datetime.max.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def save_token(token_path: Path, creds: Credentials) -> None:
    token_path.write_text(creds.to_json(), encoding="utf-8")
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        # Ignore permission errors on filesystems that don't support POSIX modes.
        pass


def get_authenticated_service(credentials_path: Path, token_path: Path):
    """Authenticate via OAuth 2.0 Desktop flow and return a YouTube API client."""
    creds: Credentials | None = None

    if token_path.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        except Exception as exc:
            print(f"Warning: Could not load cached token '{token_path}' ({exc}). Re-authenticating.")
            creds = None

    if creds and not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                save_token(token_path, creds)
            except RefreshError as exc:
                print(f"Warning: Cached token could not be refreshed ({exc}). Re-authenticating.")
                creds = None
        else:
            creds = None

    if not creds:
        if not credentials_path.exists():
            print(
                f"Error: OAuth credentials file not found at '{credentials_path}'.\n"
                "Download your Desktop app OAuth 2.0 client JSON from Google Cloud Console\n"
                "and save it as credentials.json (see README.md for steps).",
                file=sys.stderr,
            )
            sys.exit(1)

        flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
        creds = flow.run_local_server(port=0)
        save_token(token_path, creds)

    return build("youtube", "v3", credentials=creds)


def is_system_playlist(item: dict) -> bool:
    playlist_id = item.get("id", "")
    if playlist_id in SYSTEM_PLAYLIST_IDS:
        return True
    return False


def fetch_all_playlists(youtube) -> tuple[list[Playlist], int]:
    """Fetch all playlists owned by the authenticated user using full pagination."""
    playlists: list[Playlist] = []
    skipped_system = 0
    page_token: str | None = None

    while True:
        try:
            request = youtube.playlists().list(
                part="snippet,contentDetails",
                mine=True,
                maxResults=50,
                pageToken=page_token,
            )
            response = request.execute()
        except HttpError as exc:
            print(f"API error while fetching playlists: {exc}", file=sys.stderr)
            sys.exit(1)

        for item in response.get("items", []):
            if is_system_playlist(item):
                skipped_system += 1
                continue

            playlist_id = item.get("id", "").strip()
            snippet = item.get("snippet", {})
            content_details = item.get("contentDetails", {})

            if not playlist_id:
                continue

            title = snippet.get("title", "")
            published_raw = snippet.get("publishedAt", "")
            item_count = int(content_details.get("itemCount", 0) or 0)

            playlists.append(
                Playlist(
                    playlist_id=playlist_id,
                    title=title,
                    item_count=item_count,
                    published_at=parse_iso_datetime(published_raw),
                    published_at_raw=published_raw,
                )
            )

        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return playlists, skipped_system


def find_duplicate_groups(playlists: Iterable[Playlist]) -> dict[str, list[Playlist]]:
    """Group playlists by normalized title and return only groups with duplicates."""
    grouped: dict[str, list[Playlist]] = defaultdict(list)
    for playlist in playlists:
        key = playlist.normalized_title
        if not key:
            continue
        grouped[key].append(playlist)

    return {
        key: items
        for key, items in sorted(grouped.items(), key=lambda pair: pair[0])
        if len(items) > 1
    }


def sort_group_for_keep(items: list[Playlist], keep_strategy: str) -> tuple[Playlist, list[Playlist]]:
    """Return (playlist_to_keep, playlists_to_delete) with deterministic tie-breaking."""
    if keep_strategy == "most-items":
        # Highest item count first, then oldest created date, then playlist ID.
        ordered = sorted(
            items,
            key=lambda p: (-p.item_count, p.published_at, p.playlist_id),
        )
    elif keep_strategy == "oldest":
        # Oldest created date first, then highest item count, then playlist ID.
        ordered = sorted(
            items,
            key=lambda p: (p.published_at, -p.item_count, p.playlist_id),
        )
    elif keep_strategy == "newest":
        # Newest created date first (missing dates last), then highest item count, then playlist ID.
        ordered = sorted(
            items,
            key=lambda p: (
                0 if p.published_at_raw else 1,
                -p.published_at.year,
                -p.published_at.month,
                -p.published_at.day,
                -p.published_at.hour,
                -p.published_at.minute,
                -p.published_at.second,
                -p.published_at.microsecond,
                -p.item_count,
                p.playlist_id,
            ),
        )
    else:
        raise ValueError(f"Unsupported keep strategy: {keep_strategy}")

    return ordered[0], ordered[1:]


def format_playlist(p: Playlist) -> str:
    return f'id={p.playlist_id} | items={p.item_count} | created={p.created_display} | title="{p.title}"'


def print_summary(
    plan: list[tuple[str, Playlist, list[Playlist]]],
    total_playlists: int,
    skipped_system: int,
    keep_strategy: str,
    delete_mode: bool,
) -> int:
    total_to_delete = 0

    mode_label = "DELETE MODE" if delete_mode else "DRY RUN (no changes will be made)"
    print(f"Mode: {mode_label}")
    print(f"Keep strategy: {keep_strategy}")
    print(f"Total playlists fetched: {total_playlists}")
    if skipped_system:
        print(f"Skipped system/special playlists: {skipped_system}")
    print("-" * 72)

    if not plan:
        print("No duplicate playlists found.")
        return 0

    for idx, (norm_title, keep_item, delete_items) in enumerate(plan, start=1):
        total_to_delete += len(delete_items)
        print(f'\n[{idx}] Group: "{norm_title}" ({1 + len(delete_items)} playlists)')
        print(f"  [KEEP]   {format_playlist(keep_item)}")
        for item in delete_items:
            label = "[DELETE]" if delete_mode else "[WOULD DELETE]"
            print(f"  {label} {format_playlist(item)}")

    print("\n" + "-" * 72)
    print(f"Duplicate groups: {len(plan)}")
    print(f"Playlists to keep: {len(plan)}")
    print(f"Playlists to delete: {total_to_delete}")
    return total_to_delete


def confirm_deletion(count: int) -> bool:
    print(
        f"\nWARNING: You are about to permanently delete {count} playlist(s).\n"
        "This action cannot be undone."
    )
    try:
        answer = input("Type DELETE to confirm: ")
    except (EOFError, KeyboardInterrupt):
        print("\nAborted. No playlists were deleted.")
        return False

    if answer != "DELETE":
        print("Confirmation did not match 'DELETE'. Aborted; no playlists were deleted.")
        return False
    return True


def delete_playlists(youtube, items: list[Playlist]) -> tuple[int, int]:
    deleted = 0
    failed = 0

    for item in items:
        try:
            youtube.playlists().delete(id=item.playlist_id).execute()
            deleted += 1
            print(f"Deleted: {format_playlist(item)}")
        except HttpError as exc:
            failed += 1
            print(
                f"Failed to delete {format_playlist(item)} -> API error ({exc.resp.status}): {exc}",
                file=sys.stderr,
            )

    return deleted, failed


def main() -> int:
    args = parse_args()
    credentials_path = Path(args.credentials)
    token_path = Path(args.token)

    youtube = get_authenticated_service(credentials_path, token_path)
    playlists, skipped_system = fetch_all_playlists(youtube)
    duplicate_groups = find_duplicate_groups(playlists)

    plan: list[tuple[str, Playlist, list[Playlist]]] = []
    all_to_delete: list[Playlist] = []
    excluded_ids = set(args.exclude_id)
    for norm_title, items in duplicate_groups.items():
        keep_item, delete_items = sort_group_for_keep(items, args.keep)
        filtered_delete = [item for item in delete_items if item.playlist_id not in excluded_ids]
        plan.append((norm_title, keep_item, filtered_delete))
        all_to_delete.extend(filtered_delete)

    total_to_delete = print_summary(
        plan=plan,
        total_playlists=len(playlists),
        skipped_system=skipped_system,
        keep_strategy=args.keep,
        delete_mode=args.delete,
    )

    if total_to_delete == 0:
        return 0

    if not args.delete:
        print("\nDry run complete. Re-run with --delete to remove the duplicates listed above.")
        return 0

    if not confirm_deletion(total_to_delete):
        return 0

    print("\nDeleting duplicate playlists...")
    deleted, failed = delete_playlists(youtube, all_to_delete)
    print("\n" + "-" * 72)
    print(f"Done. Deleted: {deleted} | Failed: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
