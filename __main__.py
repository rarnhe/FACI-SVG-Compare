"""Local Tornado + Three.js / SVG viewer.

Run from the repository parent: python -m FACI-SVG-Compare
Requires: pip install -r requirements.txt
"""

from time import perf_counter

if __name__ == "__main__":
    _entry_time = perf_counter()
    print("[FACI] Loading PPTX viewer...", flush=True)

import asyncio
import errno
from hashlib import sha256
import os
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

from tornado.web import Application, HTTPError, RequestHandler, StaticFileHandler
from tornado.httpserver import HTTPServer
from tornado.ioloop import IOLoop
from tornado.netutil import bind_sockets

# Both the -m package entry and direct "python __main__.py" remain supported.
if __package__:
    from .pptx_spatial import (
        SpatialPptxError, select_assets_pptx, format_spatial_report,
        parse_pptx, workbook_signature, validate_two_layer_workbook,
    )
    from .cad_validation import validate_sheet_collisions
    from .cad_service import build_cad_manifest, extract_embedded_image
    from .cad_svg_catalog import build_ellipse_svg_catalog
    from .notes import refresh_notes
else:
    from pptx_spatial import (
        SpatialPptxError, select_assets_pptx, format_spatial_report,
        parse_pptx, workbook_signature, validate_two_layer_workbook,
    )
    from cad_validation import validate_sheet_collisions
    from cad_service import build_cad_manifest, extract_embedded_image
    from cad_svg_catalog import build_ellipse_svg_catalog
    from notes import refresh_notes

HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8080"))
STATIC_DIR = Path(__file__).resolve().parent
IDENTITY_PATH = "/__onethree_identity__"
# Keep the identity tied to the running source, not just the repository name.
# A new invocation must not silently reuse a previous Python process serving old HTML.
BUILD_REVISION = sha256(
    (STATIC_DIR / "__main__.py").read_bytes()
    + (STATIC_DIR / "index.html").read_bytes()
    + (STATIC_DIR / "pptx_spatial.py").read_bytes()
    + (STATIC_DIR / "cad_service.py").read_bytes()
    + (STATIC_DIR / "cad_viewer.js").read_bytes()
    + (STATIC_DIR / "cad_geometry.mjs").read_bytes()
    + (STATIC_DIR / "cad_ui.mjs").read_bytes()
    + (STATIC_DIR / "cad_svg_catalog.py").read_bytes()
    + (STATIC_DIR / "cad_validation.py").read_bytes()
    + (STATIC_DIR / "notes.py").read_bytes()
).hexdigest()[:12]
APP_ID = f"FACI-SVG-Compare:Tornado-Three.js:{BUILD_REVISION}"


class NoCacheIndexHandler(StaticFileHandler):
    """Ensure old HTML containing references to obsolete assets is not reused."""

    def get_cache_time(self, path, modified, mime_type):
        return 0

    def set_extra_headers(self, path):
        # Windows may map .mjs to text/plain. ES module scripts require a
        # JavaScript MIME type regardless of the host's MIME registry.
        if str(path).lower().endswith((".js", ".mjs")):
            self.set_header("Content-Type", "text/javascript; charset=utf-8")
        self.set_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.set_header("Pragma", "no-cache")
        self.set_header("Expires", "0")
        self.set_header("X-App-Revision", BUILD_REVISION)


def build_workbook_snapshot(workbook, sheets, asset_dir, signature):
    """Create a coherent cache generation, including image bytes for fallback."""
    manifest = build_cad_manifest(workbook, sheets, asset_dir)
    images = {}
    for i, sheet in enumerate(sheets):
        for j, obj in enumerate(sheet["objects"]):
            if obj.get("type") == "image" and obj.get("image_part"):
                images[i, j] = extract_embedded_image(workbook, sheets, i, j)
    if workbook is not None and workbook_signature(workbook) != signature:
        raise OSError("Workbook changed while building snapshot")
    return {"workbook": workbook, "sheets": sheets, "manifest": manifest,
            "signature": signature, "images": images}


async def sync_pptx_notes(state, asset_dir):
    """Coalesce rapid PPTX saves. Only the latest validated snapshot is pending."""
    if state.get("sync_running"):
        return
    state["sync_running"] = True
    try:
        while True:
            deck, sheets, signature = state["workbook"], state["sheets"], state["signature"]
            started = perf_counter()
            print("[FACI] PPTX notes scan started (background)", flush=True)
            await asyncio.to_thread(refresh_notes, deck, asset_dir, sheets, signature=signature)
            print(f"[FACI] PPTX notes scan ended in {(perf_counter()-started)*1000:.0f} ms", flush=True)
            if signature == state["signature"]:
                break
    finally:
        state["sync_running"] = False


def reload_workbook_if_changed(state, asset_dir):
    """Refresh only on a changed signature; publish only a complete snapshot.

    Retain the last successful generation on parse/validation/read failure.
    The existing server and its port stay alive.
    """
    path = state["workbook"]
    if path is None:
        return None
    try:
        signature = workbook_signature(path)
        if signature == state.get("signature"):
            return None
        sheets = parse_pptx(path)
        validate_two_layer_workbook(sheets)
        for sheet in sheets:
            validate_sheet_collisions(sheet, error_type=SpatialPptxError)
        snapshot = build_workbook_snapshot(path, sheets, asset_dir, signature)
    except (OSError, ValueError, SpatialPptxError, KeyError) as error:
        return f"演示文稿暂无法重新加载，已保留上次有效数据：{error}"
    changed = (snapshot["sheets"] != state["sheets"] or
               snapshot["images"] != state.get("images", {}))
    content_changed = changed or snapshot["manifest"] != state["manifest"]
    state.update(snapshot)
    state["generation"] = state.get("generation", 0) + int(changed)
    state["content_revision"] = state.get("content_revision", 0) + int(content_changed)
    if "schedule_sync" in state:
        state["schedule_sync"]()
    return None


class CadManifestHandler(RequestHandler):
    """Serve a read-only JSON manifest for two linked PPTX slides."""

    def initialize(self, state):
        self.state = state

    def get(self):
        self.set_header("Cache-Control", "no-store")
        warning = reload_workbook_if_changed(self.state, STATIC_DIR / "assets")
        payload = dict(self.state["manifest"])
        payload["generation"] = self.state.get("generation", 0)
        payload["content_revision"] = self.state.get("content_revision", 0)
        if warning:
            payload["reload_warning"] = warning
        self.write(payload)


class WorkbookStatusHandler(RequestHandler):
    """Small read-only polling response; no manifest transfer on cache hit."""

    def initialize(self, state):
        self.state = state

    def get(self):
        self.set_header("Cache-Control", "no-store")
        warning = reload_workbook_if_changed(self.state, STATIC_DIR / "assets")
        self.write({"content_revision": self.state.get("content_revision", 0),
                    "reload_warning": warning})


class EllipseSvgCatalogHandler(RequestHandler):
    """SVG index and XLSX notes for the selected ellipse."""

    def initialize(self, state):
        self.state = state

    async def get(self, layer, object_index):
        self.set_header("Cache-Control", "no-store")
        try:
            # On read failure retain the last validated snapshot.
            reload_workbook_if_changed(self.state, STATIC_DIR / "assets")
            requested = self.request.headers.get("X-CAD-Generation")
            if requested is not None and requested != str(self.state.get("generation", 0)):
                self.set_status(409)
                self.write({"error": "演示文稿数据已更新，请刷新网页后重试"})
                return
            i, j = int(layer), int(object_index)
            sheets = self.state["sheets"]
            signature = self.state["signature"]
            payload = await asyncio.to_thread(
                build_ellipse_svg_catalog, STATIC_DIR / "assets", sheets, i, j)
            payload["time_descriptions"] = await asyncio.to_thread(
                refresh_notes, self.state["workbook"], STATIC_DIR / "assets",
                sheets, payload, signature=signature)
            if sheets is not self.state["sheets"]:
                self.set_status(409)
                self.write({"error": "演示文稿数据已更新，请刷新网页后重试"})
                return
        except (ValueError, OSError, KeyError, IndexError):
            self.send_error(404)
            return
        self.write(payload)


class CadImageHandler(RequestHandler):
    """Read only PPTX picture parts selected by trusted sheet/object indices."""

    def initialize(self, state):
        self.state = state

    def get(self, layer, image_index):
        try:
            key = (int(layer), int(image_index))
            if "images" in self.state:
                data, content_type = self.state["images"][key]
            else:
                data, content_type = extract_embedded_image(
                    self.state["workbook"], self.state["sheets"], *key,
                )
        except (ValueError, KeyError, FileNotFoundError, OSError):
            self.send_error(404)
            return
        self.set_header("Content-Type", content_type)
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")
        self.write(data)


class PublicAssetHandler(StaticFileHandler):
    """Check decoded paths so private Office files stay local."""

    def validate_absolute_path(self, root, absolute_path):
        path = super().validate_absolute_path(root, absolute_path)
        if path and Path(path).resolve().suffix.lower() not in {".svg", ".csv", ".md"}:
            raise HTTPError(404)
        return path


class NoServiceWorkerHandler(RequestHandler):
    """Return no content for legacy/browser /sw.js probes; register no worker."""

    def get(self):
        self.set_header("Cache-Control", "no-store")
        self.set_status(204)
        self.finish()



class ApplicationIdentityHandler(RequestHandler):
    """Identify this local server before a later invocation reuses its URL."""

    def get(self):
        self.set_header("Content-Type", "text/plain; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(APP_ID)


def is_port_conflict(error: OSError) -> bool:
    """Handle Linux EADDRINUSE and Windows WSAEADDRINUSE (WinError 10048)."""
    return error.errno in (errno.EADDRINUSE, 10048) or getattr(error, "winerror", None) == 10048


def existing_server_is_ours() -> bool:
    """Do not open an unrelated application's URL simply because 8080 is busy."""
    try:
        with urlopen(f"http://{HOST}:{PORT}{IDENTITY_PATH}", timeout=1) as response:
            return response.status == 200 and response.read(256).decode("utf-8") == APP_ID
    except (OSError, URLError, UnicodeError):
        return False


def open_viewer(url: str) -> None:
    if os.environ.get("NO_BROWSER") != "1":
        try:
            if webbrowser.open(url):
                return
        except (OSError, webbrowser.Error) as error:
            print(f"[FACI] Browser error: {error}", flush=True)
        print(f"[FACI] Open this URL manually: {url}", flush=True)


def console_message(localized: str, fallback: str, stream) -> str:
    """Preserve Chinese in supported consoles, use ASCII on CP1252 Windows pipes."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        localized.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return fallback
    return localized

def print_spatial_report(workbook, sheets):
    """Print all PPTX objects; protect output in non-Unicode Windows consoles."""
    rendered = format_spatial_report(workbook, sheets)
    encoding = sys.stdout.encoding or "utf-8"
    try:
        rendered.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        rendered = rendered.encode(encoding, errors="backslashreplace").decode(encoding)
    print(rendered, flush=True)


async def launch_viewer(url, workbook, sheets):
    # Neither a slow desktop browser nor a large coordinate dump can hold up HTTP.
    await asyncio.to_thread(open_viewer, url)
    await asyncio.to_thread(print_spatial_report, workbook, sheets)


def main():
    started = _entry_time if __name__ == "__main__" else perf_counter()
    previous = started

    def stage(name):
        nonlocal previous
        now = perf_counter()
        print(f"[FACI] {name} (+{(now-previous)*1000:.0f} ms, total {(now-started)*1000:.0f} ms)",
              flush=True)
        previous = now

    stage("Imports ready, selecting PPTX")
    # Exactly one .pptx is allowed in assets/. Compute geometry before opening
    # the browser; malformed/ambiguous input cannot silently choose a workbook.
    try:
        workbook = select_assets_pptx(STATIC_DIR / "assets")
        signature = workbook_signature(workbook)
        stage("PPTX selected, parsing slides and masters")
        spatial_sheets = parse_pptx(workbook)
        stage("PPTX parsed, validating geometry")
        validate_two_layer_workbook(spatial_sheets)
        for sheet in spatial_sheets:
            validate_sheet_collisions(sheet, error_type=SpatialPptxError)
        stage("Geometry validated, loading backgrounds")
        cad_state = build_workbook_snapshot(workbook, spatial_sheets, STATIC_DIR / "assets", signature)
        cad_state["generation"] = 0
    except (SpatialPptxError, OSError, ValueError, KeyError) as error:
        raise SystemExit(f"[PPTX ERROR] {error}") from None

    stage("Backgrounds ready, starting HTTP server")
    # A workbook-specific tab caption, set by the HTML document after it loads
    # the manifest. No other data source is used as an arbitrary HTML title.
    # An explicit revision in the URL defeats old HTML caches on first launch.
    url = f"http://{HOST}:{PORT}/viewer/index.html?rev={BUILD_REVISION}"
    try:
        application = Application([
                (r"/__onethree_identity__", ApplicationIdentityHandler),
                (r"/sw\.js", NoServiceWorkerHandler),
                (r"/viewer/sw\.js", NoServiceWorkerHandler),
                (r"/viewer/cad-layout\.json", CadManifestHandler, {"state": cad_state}),
                (r"/viewer/workbook-status\.json", WorkbookStatusHandler, {"state": cad_state}),
                (r"/viewer/cad-image/([0-9]+)/([0-9]+)", CadImageHandler, {"state": cad_state}),
                (r"/viewer/cad-svg-catalog/([0-9]+)/([0-9]+)", EllipseSvgCatalogHandler,
                 {"state": cad_state}),
                (r"/viewer/(index\.html|cad_viewer\.js|cad_geometry\.mjs|cad_ui\.mjs)", NoCacheIndexHandler, {"path": str(STATIC_DIR)}),
                (r"/viewer/assets/(.*)", PublicAssetHandler, {"path": str(STATIC_DIR / "assets")}),
        ])
        server = HTTPServer(application)
        sockets = bind_sockets(PORT, address=HOST)
        server.add_sockets(sockets)
    except OSError as error:
        if not is_port_conflict(error):
            raise
        if existing_server_is_ours():
            print(console_message(
                f"程序已在运行 (Already running)，重新打开浏览器页面：{url}",
                f"Already running. Opening existing viewer: {url}",
                sys.stdout,
            ), flush=True)
            open_viewer(url)
            return
        raise SystemExit(console_message(
            f"端口已被占用 (Port already in use)：{HOST}:{PORT}。"
            "可能仍运行旧版服务器。请在旧终端按 Ctrl+C 后重新运行；"
            "也可以设置 PORT=8081。",
            f"Port already in use: {HOST}:{PORT}. A previous viewer may still be running. "
            "Stop the old Python process with Ctrl+C and restart, or set PORT=8081.",
            sys.stderr,
        )) from None
    stage("HTTP ready")
    print("Three.js + Tornado viewer:", url, flush=True)
    loop = IOLoop.current()
    loop.spawn_callback(launch_viewer, url, workbook, spatial_sheets)
    cad_state["schedule_sync"] = lambda: loop.spawn_callback(
        sync_pptx_notes, cad_state, STATIC_DIR / "assets")
    cad_state["schedule_sync"]()
    try:
        loop.start()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
