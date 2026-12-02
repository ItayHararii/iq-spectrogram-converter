"""A local stand-in for the GitHub releases API, to test updates without publishing anything.

Point an app at it with ``SENSORZ_UPDATE_FEED=http://127.0.0.1:<port>`` (signatures are
still required, so only releases signed with the release key are offered).

Folder layout (one folder per release tag):

    <root>/converter-v1.8.1/release.json        optional: {"draft": false, "prerelease": false, "latest": false}
    <root>/converter-v1.8.1/IQ_Spectrogram_Converter.exe
    <root>/converter-v1.8.1/iq-spectrogram-converter-update.json
    <root>/converter-v1.8.1/iq-spectrogram-converter-update.json.sig

Serves ``/repos/<owner>/<repo>/releases``, ``/releases/tags/<tag>`` and the files under
``/download/<tag>/<name>`` (with Range support).

    python release/staging_feed.py --root D:\\path\\feed --port 8765
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


class FeedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root: Path, port: int = 0):
        super().__init__(("127.0.0.1", port), _Handler)
        self.root = Path(root)
        # Test switches.
        self.rate_limited = False
        self.cut_next_download_at: int | None = None  # bytes; one download is cut short there
        self.requests: list[tuple[str, dict]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def release_json(self, folder: Path) -> dict:
        meta = {}
        meta_file = folder / "release.json"
        if meta_file.is_file():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        assets = [
            {
                "name": f.name,
                "size": f.stat().st_size,
                "browser_download_url": f"{self.url}/download/{folder.name}/{f.name}",
                "state": "uploaded",
            }
            for f in sorted(folder.iterdir())
            if f.is_file() and f.name != "release.json"
        ]
        return {
            "tag_name": folder.name,
            "name": meta.get("name", folder.name),
            "draft": bool(meta.get("draft", False)),
            "prerelease": bool(meta.get("prerelease", False)),
            "created_at": meta.get("created_at", ""),
            "assets": assets,
        }

    def releases(self) -> list[dict]:
        folders = [f for f in self.root.iterdir() if f.is_dir()] if self.root.is_dir() else []
        folders.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return [self.release_json(f) for f in folders]

    def start(self) -> "FeedServer":
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self


class _Handler(BaseHTTPRequestHandler):
    server: FeedServer

    def log_message(self, *_args) -> None:
        pass

    def _send_json(self, data, status=200, headers=None) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        parts = [unquote(p) for p in url.path.strip("/").split("/")]
        self.server.requests.append((url.path, dict(self.headers)))
        if parts[:1] == ["repos"]:
            if self.server.rate_limited:
                self._send_json({"message": "API rate limit exceeded"}, 403,
                                {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4102444800"})
                return
            if len(parts) == 4 and parts[3] == "releases":
                page = int(parse_qs(url.query).get("page", ["1"])[0])
                per_page = int(parse_qs(url.query).get("per_page", ["30"])[0])
                items = self.server.releases()
                self._send_json(items[(page - 1) * per_page : page * per_page])
                return
            if len(parts) == 6 and parts[3] == "releases" and parts[4] == "tags":
                folder = self.server.root / parts[5]
                if folder.is_dir():
                    self._send_json(self.server.release_json(folder))
                else:
                    self._send_json({"message": "Not Found"}, 404)
                return
        if parts[:1] == ["download"] and len(parts) == 3:
            path = self.server.root / parts[1] / parts[2]
            if not path.is_file():
                self._send_json({"message": "Not Found"}, 404)
                return
            data = path.read_bytes()
            start = 0
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                start = int(rng[6:].split("-", 1)[0] or 0)
            if start >= len(data) and data:
                self.send_response(416)
                self.end_headers()
                return
            chunk = data[start:]
            self.send_response(206 if start else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(chunk)))
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            self.end_headers()
            cut = self.server.cut_next_download_at
            if cut is not None and len(chunk) > cut:
                self.server.cut_next_download_at = None
                self.wfile.write(chunk[:cut])
                self.wfile.flush()
                self.connection.shutdown(2)
                return
            self.wfile.write(chunk)
            return
        self._send_json({"message": "Not Found"}, 404)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = FeedServer(Path(args.root), args.port)
    print(f"Staging feed on {server.url} serving {args.root}  (set SENSORZ_UPDATE_FEED={server.url})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
