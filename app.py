#!/usr/bin/env python3
"""Flet desktop GUI for managing YouTube playlists.

Wraps cleanup_playlists.py and audit_playlists.py with a dark Material UI:
- All Playlists: search, sort, inline rename, single & bulk delete
- Duplicates: keep strategy selector (most-items / oldest / newest), selective delete
- Dead Videos: scan all playlists for deleted/private placeholders, selective purge
- Tiny & Naming: review tiny playlists & placeholder/casing issues, rename or delete
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import webbrowser

import flet as ft
from googleapiclient.errors import HttpError

import audit_playlists as ap
import cleanup_playlists as cp

BASE_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
CREDENTIALS_PATH = BASE_DIR / "credentials.json"
TOKEN_PATH = BASE_DIR / "token.json"
REPORT_PATH = BASE_DIR / "audit_report.json"

BG = "#0f0f11"
SURFACE = "#18181c"
SURFACE_2 = "#222228"
BORDER = "#2e2e36"
TEXT = "#f3f4f6"
MUTED = "#9ca3af"
ACCENT = "#ef4444"
OK = "#22c55e"
WARN = "#f59e0b"
INFO = "#3b82f6"

CONSOLE_URLS = {
    "enable_api": "https://console.cloud.google.com/apis/library/youtube.googleapis.com",
    "audience": "https://console.cloud.google.com/auth/audience",
    "credentials": "https://console.cloud.google.com/apis/credentials",
}


def find_latest_client_secret() -> Path | None:
    """Find the newest Google OAuth client secret JSON in ~/Downloads."""
    downloads = Path.home() / "Downloads"
    if not downloads.is_dir():
        return None
    candidates = [
        p
        for p in (*downloads.glob("client_secret*.json"), downloads / "credentials.json")
        if p.is_file()
    ]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for path in candidates:
        if is_valid_oauth_json(path):
            return path
    return None


def is_valid_oauth_json(path: Path) -> bool:
    """Check whether a JSON file looks like a Google OAuth 2.0 client secrets file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(data, dict) and ("installed" in data or "web" in data)


def import_credentials_file(src: Path, dest: Path = CREDENTIALS_PATH) -> None:
    """Validate and copy an OAuth client JSON to credentials.json with 0600 permissions."""
    if not src.is_file():
        raise FileNotFoundError(f"File not found: {src}")
    if not is_valid_oauth_json(src):
        raise ValueError("Selected file is not a valid Google OAuth 2.0 client JSON.")
    shutil.copy2(src, dest)
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass


def main(page: ft.Page) -> None:
    page.title = "YouTube Playlist Manager"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = BG
    page.padding = 0
    page.window.width = 1140
    page.window.height = 760
    page.window.min_width = 860
    page.window.min_height = 560

    state: dict = {
        "yt": None,
        "playlists": [],
        "dup_groups": [],
        "dead_items": [],
        "tiny": [],
        "naming": [],
        "sel_all": set(),
        "sel_dups": set(),
        "sel_dead": set(),
        "keep_strategy": "most-items",
        "tiny_max": 5,
        "sort_mode": "title-asc",
        "search": "",
        "busy": False,
    }
    lock = threading.Lock()

    def get_yt():
        with lock:
            if state["yt"] is None:
                state["yt"] = cp.get_authenticated_service(CREDENTIALS_PATH, TOKEN_PATH)
            return state["yt"]

    def notify(msg: str, color: str = SURFACE_2) -> None:
        sb = ft.SnackBar(
            content=ft.Text(msg, color=TEXT),
            bgcolor=color,
            duration=3500,
        )
        page.show_dialog(sb)
        page.update()

    def show_confirm(title: str, body: str, confirm_label: str, on_confirm) -> None:
        def close(_=None):
            page.pop_dialog()

        def proceed(_):
            page.pop_dialog()
            on_confirm()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(title, weight=ft.FontWeight.BOLD),
            content=ft.Text(body, color=MUTED),
            bgcolor=SURFACE,
            actions=[
                ft.TextButton("Cancel", on_click=close),
                ft.FilledButton(
                    confirm_label,
                    on_click=proceed,
                    style=ft.ButtonStyle(bgcolor=ACCENT, color=ft.Colors.WHITE),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)

    def show_rename(playlist: cp.Playlist) -> None:
        field = ft.TextField(
            value=playlist.title,
            label="New playlist title",
            autofocus=True,
            border_color=BORDER,
            focused_border_color=INFO,
        )

        def close(_=None):
            page.pop_dialog()

        def save(_):
            new_title = (field.value or "").strip()
            if not new_title:
                return
            page.pop_dialog()
            run_bg(lambda: _do_rename(playlist.playlist_id, new_title))

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Rename Playlist", weight=ft.FontWeight.BOLD),
            content=ft.Column(
                [
                    ft.Text(playlist.playlist_id, size=12, color=MUTED),
                    field,
                ],
                tight=True,
                width=420,
                spacing=10,
            ),
            bgcolor=SURFACE,
            actions=[
                ft.TextButton("Cancel", on_click=close),
                ft.FilledButton(
                    "Save",
                    on_click=save,
                    style=ft.ButtonStyle(bgcolor=INFO, color=ft.Colors.WHITE),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)

    def stat_card(label: str) -> tuple[ft.Container, ft.Text]:
        val = ft.Text("—", size=24, weight=ft.FontWeight.BOLD, color=TEXT)
        card = ft.Container(
            content=ft.Column(
                [ft.Text(label.upper(), size=11, color=MUTED), val],
                spacing=2,
                tight=True,
            ),
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            expand=True,
        )
        return card, val

    c_total, v_total = stat_card("Total Playlists")
    c_dup, v_dup = stat_card("Duplicate Groups")
    c_dead, v_dead = stat_card("Dead Videos")
    c_tiny, v_tiny = stat_card("Tiny Playlists")
    c_naming, v_naming = stat_card("Naming Issues")

    progress_bar = ft.ProgressBar(visible=False, color=ACCENT, bgcolor=SURFACE_2, height=3)
    status_text = ft.Text("", size=12, color=MUTED)

    # Controls for tabs
    all_list = ft.ListView(expand=True, spacing=6, padding=ft.Padding.only(right=6))
    dups_list = ft.ListView(expand=True, spacing=10, padding=ft.Padding.only(right=6))
    dead_list = ft.ListView(expand=True, spacing=6, padding=ft.Padding.only(right=6))
    review_list = ft.ListView(expand=True, spacing=8, padding=ft.Padding.only(right=6))

    btn_del_all = ft.FilledButton(
        "Delete Selected (0)",
        disabled=True,
        style=ft.ButtonStyle(bgcolor=ACCENT, color=ft.Colors.WHITE),
    )
    btn_del_dups = ft.FilledButton(
        "Delete Checked Duplicates (0)",
        disabled=True,
        style=ft.ButtonStyle(bgcolor=ACCENT, color=ft.Colors.WHITE),
    )
    btn_purge_dead = ft.FilledButton(
        "Purge Checked (0)",
        disabled=True,
        style=ft.ButtonStyle(bgcolor=ACCENT, color=ft.Colors.WHITE),
    )
    btn_scan = ft.FilledButton(
        "Scan Dead Videos",
        icon=ft.Icons.SEARCH,
        style=ft.ButtonStyle(bgcolor=INFO, color=ft.Colors.WHITE),
    )
    btn_refresh = ft.Button("Refresh", icon=ft.Icons.REFRESH)

    def badge(label: str, color: str) -> ft.Container:
        return ft.Container(
            content=ft.Text(label, size=10, weight=ft.FontWeight.BOLD, color=color),
            padding=ft.Padding.symmetric(horizontal=7, vertical=2),
            border_radius=999,
            border=ft.Border.all(1, color),
            bgcolor=SURFACE_2,
        )

    def update_stats() -> None:
        v_total.value = str(len(state["playlists"]))
        v_dup.value = str(len(state["dup_groups"]))
        v_dead.value = str(len(state["dead_items"]))
        v_tiny.value = str(len(state["tiny"]))
        v_naming.value = str(len(state["naming"]))

    def update_action_buttons() -> None:
        n_all = len(state["sel_all"])
        btn_del_all.content = f"Delete Selected ({n_all})"
        btn_del_all.disabled = n_all == 0

        n_dups = len(state["sel_dups"])
        btn_del_dups.content = f"Delete Checked Duplicates ({n_dups})"
        btn_del_dups.disabled = n_dups == 0

        n_dead = len(state["sel_dead"])
        btn_purge_dead.content = f"Purge Checked ({n_dead})"
        btn_purge_dead.disabled = n_dead == 0

    def recompute_derived() -> None:
        playlists: list[cp.Playlist] = state["playlists"]
        dup_groups = cp.find_duplicate_groups(playlists)
        groups = []
        for norm_title, items in dup_groups.items():
            keep_item, delete_items = cp.sort_group_for_keep(items, state["keep_strategy"])
            groups.append((norm_title, keep_item, delete_items))
        state["dup_groups"] = groups
        state["sel_dups"] = {
            d.playlist_id for _, _, dels in groups for d in dels
        }

        tiny_max = state["tiny_max"]
        state["tiny"] = sorted(
            [p for p in playlists if p.item_count <= tiny_max],
            key=lambda p: (p.item_count, p.title.lower()),
        )

        dup_counts = Counter(p.normalized_title for p in playlists if p.normalized_title)
        naming = []
        for p in sorted(playlists, key=lambda x: x.title.lower()):
            issues = ap.classify_title(p.title, dup_counts)
            if issues:
                naming.append((p, issues))
        state["naming"] = naming

    def render_all_tab() -> None:
        q = state["search"].strip().lower()
        sort = state["sort_mode"]
        items = [
            p
            for p in state["playlists"]
            if q in p.title.lower() or q in p.playlist_id.lower()
        ]
        if sort == "items-desc":
            items.sort(key=lambda p: (-p.item_count, p.title.lower()))
        elif sort == "items-asc":
            items.sort(key=lambda p: (p.item_count, p.title.lower()))
        elif sort == "date-desc":
            items.sort(key=lambda p: p.published_at_raw, reverse=True)
        elif sort == "date-asc":
            items.sort(key=lambda p: p.published_at_raw)
        else:
            items.sort(key=lambda p: p.title.lower())

        all_list.controls.clear()
        if not items:
            all_list.controls.append(
                ft.Container(
                    ft.Text("No matching playlists.", color=MUTED),
                    padding=30,
                    alignment=ft.Alignment(0, 0),
                )
            )
            return

        for p in items:
            def on_toggle(e, pid=p.playlist_id):
                if e.control.value:
                    state["sel_all"].add(pid)
                else:
                    state["sel_all"].discard(pid)
                update_action_buttons()
                page.update()

            def on_open(_, pid=p.playlist_id):
                webbrowser.open(f"https://www.youtube.com/playlist?list={pid}")

            def on_del(_, pl=p):
                show_confirm(
                    "Delete Playlist",
                    f'Permanently delete "{pl.title}" ({pl.item_count} videos)? This cannot be undone.',
                    "Delete",
                    lambda: run_bg(lambda: _do_delete_playlists([pl.playlist_id])),
                )

            all_list.controls.append(
                ft.Container(
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                    content=ft.Row(
                        [
                            ft.Checkbox(
                                value=p.playlist_id in state["sel_all"],
                                on_change=on_toggle,
                            ),
                            ft.Column(
                                [
                                    ft.Text(p.title, size=14, weight=ft.FontWeight.W_600, color=TEXT),
                                    ft.Text(
                                        f"{p.playlist_id}  •  {p.created_display}",
                                        size=11,
                                        color=MUTED,
                                    ),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.Text(f"{p.item_count} videos", size=12, color=MUTED, width=90),
                            ft.IconButton(
                                icon=ft.Icons.OPEN_IN_NEW,
                                tooltip="Open on YouTube",
                                icon_color=MUTED,
                                on_click=on_open,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.EDIT_OUTLINED,
                                tooltip="Rename",
                                icon_color=INFO,
                                on_click=lambda _, pl=p: show_rename(pl),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                tooltip="Delete",
                                icon_color=ACCENT,
                                on_click=on_del,
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def render_dups_tab() -> None:
        dups_list.controls.clear()
        groups = state["dup_groups"]
        if not groups:
            dups_list.controls.append(
                ft.Container(
                    ft.Text("No duplicate playlists found!", color=OK, size=14),
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=10,
                    padding=30,
                    alignment=ft.Alignment(0, 0),
                )
            )
            return

        for norm_title, keep_item, delete_items in groups:
            rows = [
                ft.Row(
                    [
                        ft.Container(width=40),
                        badge("KEEP", OK),
                        ft.Column(
                            [
                                ft.Text(keep_item.title, size=13, weight=ft.FontWeight.W_600),
                                ft.Text(keep_item.playlist_id, size=11, color=MUTED),
                            ],
                            spacing=1,
                            expand=True,
                        ),
                        ft.Text(f"{keep_item.item_count} videos", size=12, color=MUTED, width=90),
                        ft.Text(keep_item.created_display, size=11, color=MUTED, width=140),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
            for d in delete_items:
                def on_toggle(e, pid=d.playlist_id):
                    if e.control.value:
                        state["sel_dups"].add(pid)
                    else:
                        state["sel_dups"].discard(pid)
                    update_action_buttons()
                    page.update()

                rows.append(
                    ft.Row(
                        [
                            ft.Checkbox(
                                value=d.playlist_id in state["sel_dups"],
                                on_change=on_toggle,
                            ),
                            badge("DUP", ACCENT),
                            ft.Column(
                                [
                                    ft.Text(d.title, size=13),
                                    ft.Text(d.playlist_id, size=11, color=MUTED),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.Text(f"{d.item_count} videos", size=12, color=MUTED, width=90),
                            ft.Text(d.created_display, size=11, color=MUTED, width=140),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                )

            dups_list.controls.append(
                ft.Container(
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=10,
                    padding=12,
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(norm_title, weight=ft.FontWeight.BOLD, size=13),
                                    ft.Text(
                                        f"{1 + len(delete_items)} copies",
                                        size=12,
                                        color=MUTED,
                                    ),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            ),
                            ft.Divider(height=1, color=BORDER),
                            *rows,
                        ],
                        spacing=8,
                    ),
                )
            )

    def render_dead_tab() -> None:
        dead_list.controls.clear()
        items = state["dead_items"]
        if not items:
            dead_list.controls.append(
                ft.Container(
                    ft.Text(
                        'No dead/private/deleted items loaded. Click "Scan Dead Videos" to check all playlists.',
                        color=MUTED,
                    ),
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=10,
                    padding=30,
                    alignment=ft.Alignment(0, 0),
                )
            )
            return

        for item in items:
            iid = item["playlist_item_id"]

            def on_toggle(e, item_id=iid):
                if e.control.value:
                    state["sel_dead"].add(item_id)
                else:
                    state["sel_dead"].discard(item_id)
                update_action_buttons()
                page.update()

            dead_list.controls.append(
                ft.Container(
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                    content=ft.Row(
                        [
                            ft.Checkbox(
                                value=iid in state["sel_dead"],
                                on_change=on_toggle,
                            ),
                            badge(item.get("reason", "dead"), ACCENT),
                            ft.Column(
                                [
                                    ft.Text(
                                        item.get("playlist_title", ""),
                                        size=13,
                                        weight=ft.FontWeight.W_600,
                                    ),
                                    ft.Text(
                                        f"video_id: {item.get('video_id') or '—'}",
                                        size=11,
                                        color=MUTED,
                                    ),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def render_review_tab() -> None:
        review_list.controls.clear()

        review_list.controls.append(
            ft.Text(
                f"Tiny Playlists (≤ {state['tiny_max']} items) — {len(state['tiny'])}",
                size=14,
                weight=ft.FontWeight.BOLD,
            )
        )
        if not state["tiny"]:
            review_list.controls.append(ft.Text("None found.", color=MUTED, size=12))
        else:
            for p in state["tiny"]:
                review_list.controls.append(
                    ft.Container(
                        bgcolor=SURFACE,
                        border=ft.Border.all(1, BORDER),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                        content=ft.Row(
                            [
                                ft.Text(f"{p.item_count:>2}", size=13, color=WARN, width=30),
                                ft.Column(
                                    [
                                        ft.Text(p.title, size=13, weight=ft.FontWeight.W_600),
                                        ft.Text(p.playlist_id, size=11, color=MUTED),
                                    ],
                                    spacing=1,
                                    expand=True,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.EDIT_OUTLINED,
                                    tooltip="Rename",
                                    icon_color=INFO,
                                    on_click=lambda _, pl=p: show_rename(pl),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_OUTLINE,
                                    tooltip="Delete",
                                    icon_color=ACCENT,
                                    on_click=lambda _, pl=p: show_confirm(
                                        "Delete Playlist",
                                        f'Permanently delete "{pl.title}"?',
                                        "Delete",
                                        lambda: run_bg(lambda: _do_delete_playlists([pl.playlist_id])),
                                    ),
                                ),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

        review_list.controls.append(ft.Divider(height=16, color=BORDER))
        review_list.controls.append(
            ft.Text(
                f"Naming & Casing Issues — {len(state['naming'])}",
                size=14,
                weight=ft.FontWeight.BOLD,
            )
        )
        if not state["naming"]:
            review_list.controls.append(ft.Text("No naming issues!", color=OK, size=12))
        else:
            for p, issues in state["naming"]:
                review_list.controls.append(
                    ft.Container(
                        bgcolor=SURFACE,
                        border=ft.Border.all(1, BORDER),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                        content=ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Text(p.title, size=13, weight=ft.FontWeight.W_600),
                                        ft.Row(
                                            [badge(iss, WARN) for iss in issues],
                                            spacing=4,
                                            wrap=True,
                                        ),
                                    ],
                                    spacing=4,
                                    expand=True,
                                ),
                                ft.Text(f"{p.item_count} videos", size=12, color=MUTED, width=85),
                                ft.IconButton(
                                    icon=ft.Icons.EDIT_OUTLINED,
                                    tooltip="Rename",
                                    icon_color=INFO,
                                    on_click=lambda _, pl=p: show_rename(pl),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_OUTLINE,
                                    tooltip="Delete",
                                    icon_color=ACCENT,
                                    on_click=lambda _, pl=p: show_confirm(
                                        "Delete Playlist",
                                        f'Permanently delete "{pl.title}"?',
                                        "Delete",
                                        lambda: run_bg(lambda: _do_delete_playlists([pl.playlist_id])),
                                    ),
                                ),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

    def render_all() -> None:
        recompute_derived()
        update_stats()
        render_all_tab()
        render_dups_tab()
        render_dead_tab()
        render_review_tab()
        update_action_buttons()
        page.update()

    def set_busy(busy: bool, msg: str = "") -> None:
        state["busy"] = busy
        progress_bar.visible = busy
        status_text.value = msg
        btn_refresh.disabled = busy
        btn_scan.disabled = busy
        page.update()

    def run_bg(fn) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _load_cached_report() -> None:
        if not REPORT_PATH.exists():
            return
        try:
            data = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
            items = data.get("dead_items", [])
            if isinstance(items, list):
                state["dead_items"] = items
                state["sel_dead"] = {i["playlist_item_id"] for i in items}
        except Exception:
            pass

    def _do_refresh() -> None:
        set_busy(True, "Fetching playlists from YouTube…")
        try:
            yt = get_yt()
            playlists, _ = cp.fetch_all_playlists(yt)
            state["playlists"] = playlists
            state["sel_all"] = {
                pid for pid in state["sel_all"] if any(p.playlist_id == pid for p in playlists)
            }
            render_all()
            notify(f"Loaded {len(playlists)} playlists.")
        except Exception as exc:
            notify(f"Error: {exc}", ACCENT)
        finally:
            set_busy(False, "")

    def _do_scan_dead() -> None:
        set_busy(True, "Scanning all playlists for dead/private/deleted videos…")
        try:
            yt = get_yt()
            playlists = state["playlists"] or cp.fetch_all_playlists(yt)[0]
            state["playlists"] = playlists
            found = []
            for pl in sorted(playlists, key=lambda p: p.title.lower()):
                found.extend(ap.fetch_dead_items(yt, pl))
            serialized = [asdict(i) for i in found]
            state["dead_items"] = serialized
            state["sel_dead"] = {i["playlist_item_id"] for i in serialized}

            recompute_derived()
            report_data = {
                "total_playlists": len(playlists),
                "dead_items_count": len(serialized),
                "dead_items": serialized,
                "tiny_playlists": [
                    {
                        "playlist_id": p.playlist_id,
                        "title": p.title,
                        "item_count": p.item_count,
                        "created": p.created_display,
                    }
                    for p in state["tiny"]
                ],
                "naming_issues": [
                    {
                        "playlist_id": p.playlist_id,
                        "title": p.title,
                        "item_count": p.item_count,
                        "issues": iss,
                    }
                    for p, iss in state["naming"]
                ],
            }
            REPORT_PATH.write_text(
                json.dumps(report_data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            render_all()
            notify(f"Scan complete: {len(serialized)} dead video(s) found.")
        except Exception as exc:
            notify(f"Scan failed: {exc}", ACCENT)
        finally:
            set_busy(False, "")

    def _do_delete_playlists(ids: list[str]) -> None:
        set_busy(True, f"Deleting {len(ids)} playlist(s)…")
        deleted = set()
        failed = 0
        try:
            yt = get_yt()
            for pid in ids:
                if pid in cp.SYSTEM_PLAYLIST_IDS:
                    failed += 1
                    continue
                try:
                    yt.playlists().delete(id=pid).execute()
                    deleted.add(pid)
                except HttpError:
                    failed += 1
            state["playlists"] = [p for p in state["playlists"] if p.playlist_id not in deleted]
            state["sel_all"] -= deleted
            state["sel_dups"] -= deleted
            render_all()
            notify(
                f"Deleted {len(deleted)} playlist(s)" + (f", {failed} failed." if failed else "."),
                ACCENT if failed else OK,
            )
        except Exception as exc:
            notify(f"Delete error: {exc}", ACCENT)
        finally:
            set_busy(False, "")

    def _do_rename(pid: str, new_title: str) -> None:
        set_busy(True, f'Renaming to "{new_title}"…')
        try:
            yt = get_yt()
            resp = yt.playlists().list(part="snippet,status", id=pid).execute()
            items = resp.get("items", [])
            if not items:
                notify("Playlist not found.", ACCENT)
                return
            snippet = items[0].get("snippet", {})
            status = items[0].get("status", {})
            body = {
                "id": pid,
                "snippet": {
                    "title": new_title,
                    "description": snippet.get("description", ""),
                },
            }
            if status.get("privacyStatus"):
                body["status"] = {"privacyStatus": status["privacyStatus"]}
            yt.playlists().update(part="snippet,status", body=body).execute()
            state["playlists"] = [
                cp.Playlist(p.playlist_id, new_title, p.item_count, p.published_at, p.published_at_raw)
                if p.playlist_id == pid
                else p
                for p in state["playlists"]
            ]
            render_all()
            notify(f'Renamed to "{new_title}".', OK)
        except Exception as exc:
            notify(f"Rename failed: {exc}", ACCENT)
        finally:
            set_busy(False, "")

    def _do_purge_dead(item_ids: list[str]) -> None:
        set_busy(True, f"Removing {len(item_ids)} dead video(s)…")
        removed = set()
        failed = 0
        try:
            yt = get_yt()
            for iid in item_ids:
                try:
                    yt.playlistItems().delete(id=iid).execute()
                    removed.add(iid)
                except HttpError:
                    failed += 1
            state["dead_items"] = [
                i for i in state["dead_items"] if i["playlist_item_id"] not in removed
            ]
            state["sel_dead"] -= removed
            if REPORT_PATH.exists():
                try:
                    cached = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
                    cached["dead_items"] = state["dead_items"]
                    cached["dead_items_count"] = len(state["dead_items"])
                    REPORT_PATH.write_text(
                        json.dumps(cached, indent=2, ensure_ascii=False), encoding="utf-8"
                    )
                except Exception:
                    pass
            render_all()
            notify(
                f"Removed {len(removed)} dead video(s)" + (f", {failed} failed." if failed else "."),
                ACCENT if failed else OK,
            )
        except Exception as exc:
            notify(f"Purge error: {exc}", ACCENT)
        finally:
            set_busy(False, "")

    # Wire button callbacks
    btn_refresh.on_click = lambda _: run_bg(_do_refresh)
    btn_scan.on_click = lambda _: run_bg(_do_scan_dead)
    btn_del_all.on_click = lambda _: show_confirm(
        "Delete Selected Playlists",
        f"Permanently delete {len(state['sel_all'])} selected playlist(s)?",
        "Delete All",
        lambda: run_bg(lambda: _do_delete_playlists(list(state["sel_all"]))),
    )
    btn_del_dups.on_click = lambda _: show_confirm(
        "Delete Duplicate Playlists",
        f"Permanently delete {len(state['sel_dups'])} checked duplicate playlist(s)?",
        "Delete Checked",
        lambda: run_bg(lambda: _do_delete_playlists(list(state["sel_dups"]))),
    )
    btn_purge_dead.on_click = lambda _: show_confirm(
        "Purge Dead Videos",
        f"Remove {len(state['sel_dead'])} dead/private/deleted placeholder(s) from your playlists?",
        "Purge",
        lambda: run_bg(lambda: _do_purge_dead(list(state["sel_dead"]))),
    )

    search_field = ft.TextField(
        hint_text="Search playlists…",
        prefix_icon=ft.Icons.SEARCH,
        border_color=BORDER,
        focused_border_color=INFO,
        dense=True,
        width=280,
        on_change=lambda e: (
            state.__setitem__("search", e.control.value or ""),
            render_all_tab(),
            page.update(),
        ),
    )

    sort_dd = ft.Dropdown(
        value="title-asc",
        dense=True,
        width=180,
        border_color=BORDER,
        options=[
            ft.dropdown.Option("title-asc", "Title (A–Z)"),
            ft.dropdown.Option("items-desc", "Most videos"),
            ft.dropdown.Option("items-asc", "Fewest videos"),
            ft.dropdown.Option("date-desc", "Newest first"),
            ft.dropdown.Option("date-asc", "Oldest first"),
        ],
        on_select=lambda e: (
            state.__setitem__("sort_mode", e.control.value or "title-asc"),
            render_all_tab(),
            page.update(),
        ),
    )

    keep_dd = ft.Dropdown(
        value="most-items",
        dense=True,
        width=200,
        border_color=BORDER,
        label="Keep strategy",
        options=[
            ft.dropdown.Option("most-items", "Most videos (default)"),
            ft.dropdown.Option("oldest", "Oldest"),
            ft.dropdown.Option("newest", "Newest"),
        ],
        on_select=lambda e: (
            state.__setitem__("keep_strategy", e.control.value or "most-items"),
            render_all(),
        ),
    )

    tiny_dd = ft.Dropdown(
        value="5",
        dense=True,
        width=130,
        border_color=BORDER,
        label="Tiny ≤ items",
        options=[
            ft.dropdown.Option("1", "1"),
            ft.dropdown.Option("3", "3"),
            ft.dropdown.Option("5", "5"),
            ft.dropdown.Option("10", "10"),
        ],
        on_select=lambda e: (
            state.__setitem__("tiny_max", int(e.control.value or 5)),
            render_all(),
        ),
    )

    def select_all_dead(e):
        if e.control.value:
            state["sel_dead"] = {i["playlist_item_id"] for i in state["dead_items"]}
        else:
            state["sel_dead"].clear()
        render_dead_tab()
        update_action_buttons()
        page.update()

    tabs = ft.Tabs(
        length=4,
        selected_index=0,
        expand=True,
        content=ft.Column(
            [
                ft.TabBar(
                    indicator_color=ACCENT,
                    label_color=TEXT,
                    unselected_label_color=MUTED,
                    divider_color=BORDER,
                    tabs=[
                        ft.Tab(label="All Playlists", icon=ft.Icons.PLAYLIST_PLAY),
                        ft.Tab(label="Duplicates", icon=ft.Icons.COPY_ALL),
                        ft.Tab(label="Dead Videos", icon=ft.Icons.BROKEN_IMAGE_OUTLINED),
                        ft.Tab(label="Tiny & Naming", icon=ft.Icons.CLEANING_SERVICES_OUTLINED),
                    ],
                ),
                ft.TabBarView(
                    expand=True,
                    controls=[
                        ft.Container(
                            padding=ft.Padding.only(top=12),
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Row([search_field, sort_dd], spacing=10),
                                            btn_del_all,
                                        ],
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    ),
                                    all_list,
                                ],
                                spacing=10,
                                expand=True,
                            ),
                        ),
                        ft.Container(
                            padding=ft.Padding.only(top=12),
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [keep_dd, btn_del_dups],
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    ),
                                    dups_list,
                                ],
                                spacing=10,
                                expand=True,
                            ),
                        ),
                        ft.Container(
                            padding=ft.Padding.only(top=12),
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Checkbox(
                                                label="Select all",
                                                value=True,
                                                on_change=select_all_dead,
                                            ),
                                            btn_purge_dead,
                                        ],
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    ),
                                    dead_list,
                                ],
                                spacing=10,
                                expand=True,
                            ),
                        ),
                        ft.Container(
                            padding=ft.Padding.only(top=12),
                            content=ft.Column(
                                [tiny_dd, review_list],
                                spacing=10,
                                expand=True,
                            ),
                        ),
                    ],
                ),
            ],
            expand=True,
        ),
    )

    header = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.only(bottom=ft.BorderSide(1, BORDER)),
        padding=ft.Padding.symmetric(horizontal=20, vertical=12),
        content=ft.Row(
            [
                ft.Row(
                    [
                        ft.Container(
                            ft.Icon(ft.Icons.PLAY_ARROW, color=ft.Colors.WHITE, size=18),
                            bgcolor=ACCENT,
                            border_radius=6,
                            width=30,
                            height=22,
                            alignment=ft.Alignment(0, 0),
                        ),
                        ft.Text("YouTube Playlist Manager", size=16, weight=ft.FontWeight.BOLD),
                    ],
                    spacing=10,
                ),
                ft.Row([status_text, btn_refresh, btn_scan], spacing=10),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        ),
    )

    def mount_main_ui() -> None:
        page.controls.clear()
        page.add(
            ft.Column(
                [
                    header,
                    progress_bar,
                    ft.Container(
                        expand=True,
                        padding=ft.Padding.symmetric(horizontal=20, vertical=14),
                        content=ft.Column(
                            [
                                ft.Row([c_total, c_dup, c_dead, c_tiny, c_naming], spacing=10),
                                tabs,
                            ],
                            spacing=14,
                            expand=True,
                        ),
                    ),
                ],
                spacing=0,
                expand=True,
            )
        )
        page.update()
        _load_cached_report()
        run_bg(_do_refresh)

    def mount_setup_wizard() -> None:
        path_field = ft.TextField(
            label="Or paste full path to downloaded JSON",
            hint_text="/home/user/Downloads/client_secret_....json",
            border_color=BORDER,
            focused_border_color=INFO,
            dense=True,
            expand=True,
        )
        wizard_status = ft.Text("", size=12, color=MUTED)

        def finish_import(src: Path) -> None:
            try:
                import_credentials_file(src, CREDENTIALS_PATH)
                notify(f"Imported credentials from {src.name}!", OK)
                mount_main_ui()
            except Exception as exc:
                wizard_status.value = str(exc)
                wizard_status.color = ACCENT
                page.update()

        def on_auto_import(_):
            found = find_latest_client_secret()
            if not found:
                wizard_status.value = (
                    "No client_secret*.json found in ~/Downloads. "
                    "Complete Step 3 first, then try again."
                )
                wizard_status.color = WARN
                page.update()
                return
            finish_import(found)

        def on_manual_import(_):
            raw = (path_field.value or "").strip()
            if not raw:
                return
            finish_import(Path(raw).expanduser())

        def step_row(num: str, title: str, desc: str, btn_label: str, url: str) -> ft.Container:
            return ft.Container(
                bgcolor=SURFACE_2,
                border=ft.Border.all(1, BORDER),
                border_radius=10,
                padding=ft.Padding.symmetric(horizontal=16, vertical=12),
                content=ft.Row(
                    [
                        ft.Container(
                            ft.Text(num, size=13, weight=ft.FontWeight.BOLD, color=TEXT),
                            width=28,
                            height=28,
                            border_radius=999,
                            bgcolor=INFO,
                            alignment=ft.Alignment(0, 0),
                        ),
                        ft.Column(
                            [
                                ft.Text(title, size=13, weight=ft.FontWeight.W_600, color=TEXT),
                                ft.Text(desc, size=12, color=MUTED),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.Button(btn_label, on_click=lambda _, u=url: webbrowser.open(u)),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=12,
                ),
            )

        page.controls.clear()
        page.add(
            ft.Column(
                [
                    header,
                    ft.Container(
                        expand=True,
                        alignment=ft.Alignment(0, 0),
                        padding=24,
                        content=ft.Container(
                            width=680,
                            bgcolor=SURFACE,
                            border=ft.Border.all(1, BORDER),
                            border_radius=14,
                            padding=28,
                            content=ft.Column(
                                [
                                    ft.Text(
                                        "One-Time Google OAuth Setup",
                                        size=20,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    ft.Text(
                                        "credentials.json was not found. Complete these 3 quick steps "
                                        "in Google Cloud Console, then click Auto-Import from Downloads.",
                                        size=13,
                                        color=MUTED,
                                    ),
                                    step_row(
                                        "1",
                                        "Enable YouTube Data API v3",
                                        "Create or select a project, then click Enable.",
                                        "Open Library",
                                        CONSOLE_URLS["enable_api"],
                                    ),
                                    step_row(
                                        "2",
                                        "Add yourself as a Test User",
                                        "Choose External consent screen, then add your Gmail under Test users.",
                                        "Open Audience",
                                        CONSOLE_URLS["audience"],
                                    ),
                                    step_row(
                                        "3",
                                        "Download Desktop OAuth JSON",
                                        "Create Credentials → OAuth client ID → Desktop app → Download JSON.",
                                        "Open Credentials",
                                        CONSOLE_URLS["credentials"],
                                    ),
                                    ft.Row(
                                        [
                                            ft.FilledButton(
                                                "Auto-Import from Downloads",
                                                icon=ft.Icons.DOWNLOAD_DONE,
                                                style=ft.ButtonStyle(
                                                    bgcolor=OK,
                                                    color=ft.Colors.BLACK,
                                                ),
                                                on_click=on_auto_import,
                                            ),
                                            ft.Text(
                                                "Looks for client_secret*.json in ~/Downloads",
                                                size=12,
                                                color=MUTED,
                                            ),
                                        ],
                                        spacing=12,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Row(
                                        [
                                            path_field,
                                            ft.Button("Import", on_click=on_manual_import),
                                        ],
                                        spacing=8,
                                    ),
                                    wizard_status,
                                ],
                                spacing=14,
                                tight=True,
                            ),
                        ),
                    ),
                ],
                spacing=0,
                expand=True,
            )
        )
        page.update()

    if CREDENTIALS_PATH.exists():
        mount_main_ui()
    else:
        mount_setup_wizard()


if __name__ == "__main__":
    ft.run(main)
