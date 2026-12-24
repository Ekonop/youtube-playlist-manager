#!/usr/bin/env python3
"""Local web GUI for managing YouTube playlists.

Wraps cleanup_playlists.py and audit_playlists.py behind a localhost-only
HTTP server (127.0.0.1) with zero extra dependencies.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import traceback
from urllib.parse import urlparse
import webbrowser

from googleapiclient.errors import HttpError

import audit_playlists as ap
import cleanup_playlists as cp

BASE_DIR = Path(__file__).resolve().parent
WEB_INDEX = BASE_DIR / "web" / "index.html"


class AppState:
    def __init__(self, credentials_path: Path, token_path: Path, report_path: Path) -> None:
        self.credentials_path = credentials_path
        self.token_path = token_path
        self.report_path = report_path
        self.lock = threading.Lock()
        self._yt = None
        self.playlists: list[cp.Playlist] = []
        self.skipped_system: int = 0
        self.dead_items: list[ap.DeadItem] = []

    def get_yt(self):
        with self.lock:
            if self._yt is None:
                self._yt = cp.get_authenticated_service(self.credentials_path, self.token_path)
            return self._yt

    def refresh_playlists(self) -> list[dict]:
        yt = self.get_yt()
        playlists, skipped = cp.fetch_all_playlists(yt)
        with self.lock:
            self.playlists = playlists
            self.skipped_system = skipped
        return self.serialize_playlists()

    def ensure_playlists(self) -> list[cp.Playlist]:
        with self.lock:
            has = bool(self.playlists)
        if not has:
            self.refresh_playlists()
        with self.lock:
            return list(self.playlists)

    def serialize_playlists(self) -> list[dict]:
        with self.lock:
            items = list(self.playlists)
        return [
            {
                "id": p.playlist_id,
                "title": p.title,
                "item_count": p.item_count,
                "published_at": p.published_at_raw,
                "created": p.created_display,
                "url": f"https://www.youtube.com/playlist?list={p.playlist_id}",
            }
            for p in sorted(items, key=lambda x: x.title.lower())
        ]

    def load_cached_audit(self) -> dict | None:
        if not self.report_path.exists():
            return None
        try:
            return json.loads(self.report_path.read_text(encoding="utf-8"))
        except Exception:
            return None


STATE: AppState | None = None


def build_duplicates_payload(playlists: list[cp.Playlist], keep_strategy: str) -> dict:
    groups = cp.find_duplicate_groups(playlists)
    out = []
    for norm_title, items in groups.items():
        keep_item, delete_items = cp.sort_group_for_keep(items, keep_strategy)
        out.append(
            {
                "normalized_title": norm_title,
                "keep": {
                    "id": keep_item.playlist_id,
                    "title": keep_item.title,
                    "item_count": keep_item.item_count,
                    "created": keep_item.created_display,
                    "url": f"https://www.youtube.com/playlist?list={keep_item.playlist_id}",
                },
                "duplicates": [
                    {
                        "id": d.playlist_id,
                        "title": d.title,
                        "item_count": d.item_count,
                        "created": d.created_display,
                        "url": f"https://www.youtube.com/playlist?list={d.playlist_id}",
                    }
                    for d in delete_items
                ],
            }
        )
    return {
        "keep_strategy": keep_strategy,
        "group_count": len(out),
        "duplicate_count": sum(len(g["duplicates"]) for g in out),
        "groups": out,
    }


def build_naming_and_tiny(playlists: list[cp.Playlist], tiny_max: int = 5) -> dict:
    tiny = sorted(
        [p for p in playlists if p.item_count <= tiny_max],
        key=lambda p: (p.item_count, p.title.lower()),
    )
    dup_counts = Counter(p.normalized_title for p in playlists if p.normalized_title)
    naming = []
    for p in sorted(playlists, key=lambda x: x.title.lower()):
        issues = ap.classify_title(p.title, dup_counts)
        if issues:
            naming.append(
                {
                    "id": p.playlist_id,
                    "title": p.title,
                    "item_count": p.item_count,
                    "created": p.created_display,
                    "issues": issues,
                    "url": f"https://www.youtube.com/playlist?list={p.playlist_id}",
                }
            )
    return {
        "tiny_max": tiny_max,
        "tiny_playlists": [
            {
                "id": p.playlist_id,
                "title": p.title,
                "item_count": p.item_count,
                "created": p.created_display,
                "url": f"https://www.youtube.com/playlist?list={p.playlist_id}",
            }
            for p in tiny
        ],
        "naming_issues": naming,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return  # Keep terminal clean

    def _send_json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, path: Path) -> None:
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        assert STATE is not None
        parsed = urlparse(self.path)
        try:
            if parsed.path in ("/", "/index.html"):
                self._send_html(WEB_INDEX)
                return

            if parsed.path == "/api/status":
                self._send_json(
                    {
                        "has_credentials": STATE.credentials_path.exists(),
                        "has_token": STATE.token_path.exists(),
                        "has_report": STATE.report_path.exists(),
                        "loaded_count": len(STATE.playlists),
                    }
                )
                return

            if parsed.path == "/api/playlists":
                items = STATE.serialize_playlists() if STATE.playlists else STATE.refresh_playlists()
                self._send_json(
                    {
                        "total": len(items),
                        "skipped_system": STATE.skipped_system,
                        "playlists": items,
                    }
                )
                return

            if parsed.path == "/api/audit/cached":
                cached = STATE.load_cached_audit()
                self._send_json({"cached": cached})
                return

            self._send_json({"error": "Not found"}, status=404)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=500)

    def do_POST(self) -> None:
        assert STATE is not None
        parsed = urlparse(self.path)
        try:
            body = self._read_json()

            if parsed.path == "/api/refresh":
                items = STATE.refresh_playlists()
                self._send_json(
                    {
                        "total": len(items),
                        "skipped_system": STATE.skipped_system,
                        "playlists": items,
                    }
                )
                return

            if parsed.path == "/api/duplicates":
                keep = body.get("keep", "most-items")
                if keep not in ("most-items", "oldest", "newest"):
                    self._send_json({"error": f"Invalid keep strategy: {keep}"}, status=400)
                    return
                playlists = STATE.ensure_playlists()
                self._send_json(build_duplicates_payload(playlists, keep))
                return

            if parsed.path == "/api/insights":
                tiny_max = max(0, int(body.get("tiny_max", 5)))
                playlists = STATE.ensure_playlists()
                self._send_json(build_naming_and_tiny(playlists, tiny_max=tiny_max))
                return

            if parsed.path == "/api/audit":
                yt = STATE.get_yt()
                playlists = STATE.ensure_playlists()
                all_dead: list[ap.DeadItem] = []
                for pl in sorted(playlists, key=lambda p: p.title.lower()):
                    all_dead.extend(ap.fetch_dead_items(yt, pl))
                with STATE.lock:
                    STATE.dead_items = all_dead

                insights = build_naming_and_tiny(playlists, tiny_max=int(body.get("tiny_max", 5)))
                report_data = {
                    "total_playlists": len(playlists),
                    "dead_items_count": len(all_dead),
                    "dead_items": [asdict(i) for i in all_dead],
                    "tiny_playlists": insights["tiny_playlists"],
                    "naming_issues": insights["naming_issues"],
                }
                STATE.report_path.write_text(
                    json.dumps(report_data, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                self._send_json(report_data)
                return

            if parsed.path == "/api/playlists/delete":
                ids = body.get("ids", [])
                if not isinstance(ids, list) or not ids:
                    self._send_json({"error": "No playlist IDs provided"}, status=400)
                    return
                yt = STATE.get_yt()
                results = []
                deleted_ids = set()
                for pid in ids:
                    pid = str(pid).strip()
                    if not pid or pid in cp.SYSTEM_PLAYLIST_IDS:
                        results.append({"id": pid, "ok": False, "error": "Protected/invalid ID"})
                        continue
                    try:
                        yt.playlists().delete(id=pid).execute()
                        deleted_ids.add(pid)
                        results.append({"id": pid, "ok": True})
                    except HttpError as exc:
                        results.append(
                            {"id": pid, "ok": False, "error": f"HTTP {exc.resp.status}: {exc}"}
                        )
                if deleted_ids:
                    with STATE.lock:
                        STATE.playlists = [p for p in STATE.playlists if p.playlist_id not in deleted_ids]
                self._send_json(
                    {
                        "deleted": len(deleted_ids),
                        "failed": len(ids) - len(deleted_ids),
                        "results": results,
                    }
                )
                return

            if parsed.path == "/api/playlists/rename":
                pid = str(body.get("id", "")).strip()
                new_title = str(body.get("title", "")).strip()
                if not pid or not new_title:
                    self._send_json({"error": "Both id and non-empty title are required"}, status=400)
                    return
                yt = STATE.get_yt()
                resp = yt.playlists().list(part="snippet,status", id=pid).execute()
                items = resp.get("items", [])
                if not items:
                    self._send_json({"error": f"Playlist {pid} not found"}, status=404)
                    return
                snippet = items[0].get("snippet", {})
                status = items[0].get("status", {})
                update_body = {
                    "id": pid,
                    "snippet": {
                        "title": new_title,
                        "description": snippet.get("description", ""),
                    },
                }
                if status.get("privacyStatus"):
                    update_body["status"] = {"privacyStatus": status["privacyStatus"]}
                yt.playlists().update(part="snippet,status", body=update_body).execute()

                with STATE.lock:
                    updated = []
                    for p in STATE.playlists:
                        if p.playlist_id == pid:
                            updated.append(
                                cp.Playlist(
                                    playlist_id=p.playlist_id,
                                    title=new_title,
                                    item_count=p.item_count,
                                    published_at=p.published_at,
                                    published_at_raw=p.published_at_raw,
                                )
                            )
                        else:
                            updated.append(p)
                    STATE.playlists = updated

                self._send_json({"ok": True, "id": pid, "title": new_title})
                return

            if parsed.path == "/api/dead/purge":
                item_ids = body.get("playlist_item_ids", [])
                if not isinstance(item_ids, list) or not item_ids:
                    self._send_json({"error": "No playlist_item_ids provided"}, status=400)
                    return
                yt = STATE.get_yt()
                removed = set()
                results = []
                for iid in item_ids:
                    iid = str(iid).strip()
                    try:
                        yt.playlistItems().delete(id=iid).execute()
                        removed.add(iid)
                        results.append({"id": iid, "ok": True})
                    except HttpError as exc:
                        results.append(
                            {"id": iid, "ok": False, "error": f"HTTP {exc.resp.status}: {exc}"}
                        )
                if removed:
                    with STATE.lock:
                        STATE.dead_items = [
                            d for d in STATE.dead_items if d.playlist_item_id not in removed
                        ]
                    cached = STATE.load_cached_audit()
                    if cached and isinstance(cached.get("dead_items"), list):
                        cached["dead_items"] = [
                            d for d in cached["dead_items"] if d.get("playlist_item_id") not in removed
                        ]
                        cached["dead_items_count"] = len(cached["dead_items"])
                        STATE.report_path.write_text(
                            json.dumps(cached, indent=2, ensure_ascii=False), encoding="utf-8"
                        )
                self._send_json(
                    {
                        "removed": len(removed),
                        "failed": len(item_ids) - len(removed),
                        "results": results,
                    }
                )
                return

            self._send_json({"error": "Not found"}, status=404)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc)}, status=500)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch local web GUI for YouTube playlists.")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default: 8765).")
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open browser.")
    parser.add_argument("--credentials", default=str(BASE_DIR / "credentials.json"))
    parser.add_argument("--token", default=str(BASE_DIR / "token.json"))
    parser.add_argument("--report", default=str(BASE_DIR / "audit_report.json"))
    return parser.parse_args()


def main() -> int:
    global STATE
    args = parse_args()
    STATE = AppState(Path(args.credentials), Path(args.token), Path(args.report))

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"YouTube Playlist Manager running at {url}")
    print("Press Ctrl+C to stop.")

    if not args.no_open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
