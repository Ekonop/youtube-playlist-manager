#!/usr/bin/env python3
"""Audit YouTube playlists for dead/private/deleted videos, tiny playlists,
and placeholder/casing issues. Read-only by default.

Pass --purge-dead to remove dead playlist items (requires typing DELETE to confirm).
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sys

from googleapiclient.errors import HttpError

import cleanup_playlists as cp

DEAD_TITLES = {"deleted video", "private video"}
DEFAULT_NAME_RE = re.compile(r"^my playlist\s*#?\d*$", re.IGNORECASE)
HAS_ALNUM_RE = re.compile(r"[a-zA-Z0-9]")


@dataclass(frozen=True)
class DeadItem:
    playlist_id: str
    playlist_title: str
    playlist_item_id: str
    video_id: str
    title: str
    privacy_status: str
    reason: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Audit YouTube playlists (dead videos, tiny playlists, naming/casing)."
    )
    parser.add_argument(
        "--tiny-max",
        type=int,
        default=5,
        help="Flag playlists with at most this many items as tiny (default: 5).",
    )
    parser.add_argument(
        "--credentials",
        default="credentials.json",
        help="Path to OAuth 2.0 credentials.json.",
    )
    parser.add_argument(
        "--token",
        default="token.json",
        help="Path to cached OAuth 2.0 token.json.",
    )
    parser.add_argument(
        "--report",
        default="audit_report.json",
        help="Where to save the JSON audit report (default: audit_report.json).",
    )
    parser.add_argument(
        "--purge-dead",
        action="store_true",
        help="Remove dead/private/deleted items from playlists (requires typing DELETE).",
    )
    return parser.parse_args()


def fetch_dead_items(youtube, playlist: cp.Playlist) -> list[DeadItem]:
    dead: list[DeadItem] = []
    page_token: str | None = None

    while True:
        try:
            resp = (
                youtube.playlistItems()
                .list(
                    part="id,snippet,status",
                    playlistId=playlist.playlist_id,
                    maxResults=50,
                    pageToken=page_token,
                )
                .execute()
            )
        except HttpError as exc:
            print(
                f'Warning: Could not read items for "{playlist.title}" '
                f"({playlist.playlist_id}): HTTP {exc.resp.status}",
                file=sys.stderr,
            )
            return dead

        for item in resp.get("items", []):
            item_id = item.get("id", "")
            snippet = item.get("snippet", {})
            status = item.get("status", {})
            title = snippet.get("title", "") or ""
            privacy = status.get("privacyStatus", "") or ""
            video_id = snippet.get("resourceId", {}).get("videoId", "") or ""

            title_norm = title.strip().lower()
            reason = ""
            if title_norm == "deleted video":
                reason = "deleted"
            elif title_norm == "private video":
                reason = "private"
            elif not video_id:
                reason = "missing-video-id"
            elif privacy == "privacyStatusUnspecified":
                reason = "unavailable"

            if reason:
                dead.append(
                    DeadItem(
                        playlist_id=playlist.playlist_id,
                        playlist_title=playlist.title,
                        playlist_item_id=item_id,
                        video_id=video_id,
                        title=title,
                        privacy_status=privacy,
                        reason=reason,
                    )
                )

        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    return dead


def classify_title(title: str, dup_counts: Counter[str]) -> list[str]:
    issues: list[str] = []
    stripped = title.strip()

    if not HAS_ALNUM_RE.search(stripped):
        issues.append("symbol-only/placeholder")
    elif DEFAULT_NAME_RE.match(stripped):
        issues.append("default-name")

    if dup_counts[stripped.lower()] > 1:
        issues.append("duplicate-title")

    letters = [ch for ch in stripped if ch.isalpha()]
    if len(letters) >= 3:
        if all(ch.islower() for ch in letters):
            issues.append("all-lowercase")
        elif all(ch.isupper() for ch in letters):
            issues.append("all-uppercase")

    if title != stripped:
        issues.append("leading/trailing-space")

    return issues


def purge_dead_items(youtube, dead_items: list[DeadItem]) -> tuple[int, int]:
    deleted = 0
    failed = 0
    for item in dead_items:
        try:
            youtube.playlistItems().delete(id=item.playlist_item_id).execute()
            deleted += 1
            print(
                f'Removed [{item.reason}] from "{item.playlist_title}" '
                f"(item_id={item.playlist_item_id}, video_id={item.video_id})"
            )
        except HttpError as exc:
            failed += 1
            print(
                f'Failed to remove [{item.reason}] from "{item.playlist_title}" '
                f"(item_id={item.playlist_item_id}) -> HTTP {exc.resp.status}: {exc}",
                file=sys.stderr,
            )
    return deleted, failed


def main() -> int:
    args = parse_args()
    yt = cp.get_authenticated_service(Path(args.credentials), Path(args.token))
    playlists, skipped_system = cp.fetch_all_playlists(yt)

    print(f"Total playlists fetched: {len(playlists)} (skipped system: {skipped_system})")
    print("Scanning playlists for dead/private/deleted videos...")

    all_dead: list[DeadItem] = []
    dead_by_playlist: dict[str, list[DeadItem]] = {}
    for idx, pl in enumerate(sorted(playlists, key=lambda p: p.title.lower()), start=1):
        dead = fetch_dead_items(yt, pl)
        if dead:
            all_dead.extend(dead)
            dead_by_playlist[pl.playlist_id] = dead

    # #2 Dead videos summary
    print("\n" + "=" * 72)
    print(f"[#2] DEAD / PRIVATE / DELETED VIDEOS: {len(all_dead)} item(s) across {len(dead_by_playlist)} playlist(s)")
    print("=" * 72)
    if not all_dead:
        print("None found!")
    else:
        for pid, items in dead_by_playlist.items():
            counts = Counter(i.reason for i in items)
            breakdown = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
            print(f'- "{items[0].playlist_title}" ({pid}): {len(items)} dead ({breakdown})')

    # #3 Tiny / empty playlists
    tiny = sorted(
        [p for p in playlists if p.item_count <= args.tiny_max],
        key=lambda p: (p.item_count, p.title.lower()),
    )
    print("\n" + "=" * 72)
    print(f"[#3] EMPTY / TINY PLAYLISTS (<= {args.tiny_max} items): {len(tiny)}")
    print("=" * 72)
    for p in tiny:
        print(f'- items={p.item_count:>2} | id={p.playlist_id} | title="{p.title}"')

    # #5 Placeholder names & casing
    dup_counts = Counter(p.normalized_title for p in playlists if p.normalized_title)
    naming_issues = []
    for p in sorted(playlists, key=lambda x: x.title.lower()):
        issues = classify_title(p.title, dup_counts)
        if issues:
            naming_issues.append((p, issues))

    print("\n" + "=" * 72)
    print(f"[#5] NAMING & CASING ISSUES TO REVIEW: {len(naming_issues)}")
    print("=" * 72)
    for p, issues in naming_issues:
        print(
            f'- [{", ".join(issues)}] items={p.item_count:>4} | '
            f'id={p.playlist_id} | title="{p.title}"'
        )

    # Save JSON report
    report_path = Path(args.report)
    report_data = {
        "total_playlists": len(playlists),
        "dead_items_count": len(all_dead),
        "dead_items": [asdict(i) for i in all_dead],
        "tiny_playlists": [
            {
                "playlist_id": p.playlist_id,
                "title": p.title,
                "item_count": p.item_count,
                "created": p.created_display,
            }
            for p in tiny
        ],
        "naming_issues": [
            {
                "playlist_id": p.playlist_id,
                "title": p.title,
                "item_count": p.item_count,
                "issues": issues,
            }
            for p, issues in naming_issues
        ],
    }
    report_path.write_text(json.dumps(report_data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved full report to: {report_path}")

    if not args.purge_dead:
        return 0

    if not all_dead:
        print("\nNothing to purge.")
        return 0

    print(
        f"\nWARNING: You are about to remove {len(all_dead)} dead/private/deleted "
        "video placeholder(s) from your playlists."
    )
    try:
        answer = input("Type DELETE to confirm: ")
    except (EOFError, KeyboardInterrupt):
        print("\nAborted.")
        return 0

    if answer != "DELETE":
        print("Confirmation did not match 'DELETE'. Aborted.")
        return 0

    print("\nRemoving dead items...")
    deleted, failed = purge_dead_items(yt, all_dead)
    print("-" * 72)
    print(f"Done. Removed: {deleted} | Failed: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
