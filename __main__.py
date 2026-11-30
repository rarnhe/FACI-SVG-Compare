"""One-process Bokeh Server + Three.js viewer integration demo.

Run from the repository parent: python -m OneThreeOctave-SVG-Compare
Requires: pip install 'bokeh>=3.8,<4'
"""

import errno
import json
from hashlib import sha256
from datetime import datetime, timedelta
from html import escape
from math import sin
import os
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

from bokeh.application import Application
from bokeh.application.handlers.function import FunctionHandler
from bokeh.events import DocumentReady
from bokeh.layouts import column
from bokeh.models import ColumnDataSource, CustomJS, Div
from bokeh.plotting import figure
from bokeh.server.server import Server
from tornado.web import RequestHandler, StaticFileHandler
from urllib.parse import unquote, urlsplit

# Both the -m package entry and direct "python __main__.py" remain supported.
if __package__:
    from .xlsx_spatial import (
        SpatialXlsxError, load_assets_spatial_report, format_spatial_report,
        parse_xlsx, workbook_signature, validate_two_layer_workbook,
    )
    from .cad_validation import validate_sheet_collisions
    from .cad_service import build_cad_manifest, extract_embedded_image
    from .cad_svg_catalog import build_ellipse_svg_catalog, svg_selection_key, svg_legend_name
    from .scene_store import (SceneStoreError, SceneStoreConflict, load_scene_store, save_scene)
else:
    from xlsx_spatial import (
        SpatialXlsxError, load_assets_spatial_report, format_spatial_report,
        parse_xlsx, workbook_signature, validate_two_layer_workbook,
    )
    from cad_validation import validate_sheet_collisions
    from cad_service import build_cad_manifest, extract_embedded_image
    from cad_svg_catalog import build_ellipse_svg_catalog, svg_selection_key, svg_legend_name
    from scene_store import (SceneStoreError, SceneStoreConflict, load_scene_store, save_scene)

HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8080"))
STATIC_DIR = Path(__file__).resolve().parent
IDENTITY_PATH = "/__onethree_identity__"
# Keep the identity tied to the running source, not just the repository name.
# A new invocation must not silently reuse a previous Python process serving old HTML.
BUILD_REVISION = sha256(
    (STATIC_DIR / "__main__.py").read_bytes()
    + (STATIC_DIR / "index.html").read_bytes()
    + (STATIC_DIR / "xlsx_spatial.py").read_bytes()
    + (STATIC_DIR / "cad_service.py").read_bytes()
    + (STATIC_DIR / "cad_viewer.js").read_bytes()
    + (STATIC_DIR / "cad_geometry.mjs").read_bytes()
    + (STATIC_DIR / "cad_ui.mjs").read_bytes()
    + (STATIC_DIR / "cad_svg_catalog.py").read_bytes()
    + (STATIC_DIR / "cad_validation.py").read_bytes()
    + (STATIC_DIR / "scene_store.py").read_bytes()
).hexdigest()[:12]
APP_ID = f"OneThreeOctave-SVG-Compare:Bokeh-Three.js:{BUILD_REVISION}"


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
        sheets = parse_xlsx(path)
        validate_two_layer_workbook(sheets)
        for sheet in sheets:
            validate_sheet_collisions(sheet, error_type=SpatialXlsxError)
        snapshot = build_workbook_snapshot(path, sheets, asset_dir, signature)
    except (OSError, ValueError, SpatialXlsxError, KeyError) as error:
        return f"工作簿暂无法重新加载，已保留上次有效数据：{error}"
    def geometry(sheets):
        return [(s["sheet"], [{k: v for k, v in o.items()
                 if k not in {"alt_text", "time_descriptions"}} for o in s["objects"]])
                for s in sheets]
    changed = (geometry(state["sheets"]) != geometry(snapshot["sheets"]) or
               snapshot["images"] != state.get("images", {}))
    # Content revision includes externally changed notes and raster bytes,
    # while generation protects the geometry/object indices.
    content_changed = (snapshot["sheets"] != state["sheets"] or
                       snapshot["manifest"] != state["manifest"] or
                       snapshot["images"] != state.get("images", {}))
    state.update(snapshot)
    state["generation"] = state.get("generation", 0) + int(changed)
    state["content_revision"] = state.get("content_revision", 0) + int(content_changed)
    return None


class SceneStoreHandler(RequestHandler):
    """Read and append scenes in the sidecar JSON belonging to the loaded XLSX."""

    def initialize(self, state, asset_dir):
        self.state = state
        self.asset_dir = Path(asset_dir)

    def _scene_path(self) -> Path:
        workbook = self.state.get("workbook")
        if workbook is None:
            raise SceneStoreConflict("当前没有已载入的 XLSX，无法读取或保存场景")
        workbook = Path(workbook)
        if workbook.suffix.lower() != ".xlsx" or workbook.is_symlink():
            raise SceneStoreError("当前工作簿路径无效")
        resolved = workbook.resolve()
        if resolved.parent != self.asset_dir.resolve():
            raise SceneStoreError("工作簿必须位于 assets 根目录")
        return resolved.with_suffix(".json")

    def _catalog_index(self):
        """Resolve compact scene keys to current SVG pairs and CSV companions."""
        resolved = {}
        sheets = self.state.get("sheets") or []

        def relative_asset(url):
            path = urlsplit(url).path
            prefix = "/viewer/assets/"
            if not path.startswith(prefix):
                return None
            value = unquote(path[len(prefix):])
            parts = value.split("/")
            if any(part in ("", ".", "..") for part in parts):
                return None
            return value

        for layer_index, sheet in enumerate(sheets):
            for object_index, obj in enumerate(sheet.get("objects", [])):
                if obj.get("type") != "shape" or obj.get("shape_kind") != "ellipse":
                    continue
                try:
                    catalog = build_ellipse_svg_catalog(
                        self.asset_dir, sheets, layer_index, object_index,
                    )
                except (ValueError, OSError, KeyError, IndexError):
                    continue
                for date, axes in catalog.get("pairs", {}).items():
                    for axis, pair in axes.items():
                        key = svg_selection_key(catalog, date, axis)
                        psd = relative_asset(pair.get("psd", ""))
                        octave = relative_asset(pair.get("octave", ""))
                        if not psd or not octave:
                            continue
                        resolved.setdefault(key, {
                            "label": svg_legend_name(catalog, date, axis),
                            "files": {"psd": psd, "octave": octave},
                            "downloadFiles": (
                                catalog.get("csv_files", {}).get(date, {}).get(axis, [])
                            ),
                        })
        return resolved

    def _response(self, path, store):
        """Expose resolved resource paths without writing them into the sidecar."""
        index = self._catalog_index() if store["scenes"] else {}
        scenes = []
        for scene in store["scenes"]:
            overlays = []
            for overlay in scene["overlays"]:
                match = index.get(overlay["key"])
                overlays.append({
                    **overlay,
                    "label": match["label"] if match else None,
                    "files": match["files"] if match else None,
                    "downloadFiles": match["downloadFiles"] if match else [],
                })
            scenes.append({**scene, "overlays": overlays})
        return {
            "filename": path.name,
            "revision": store["revision"],
            "scenes": scenes,
        }

    def set_default_headers(self):
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")

    def get(self):
        try:
            path = self._scene_path()
            store = load_scene_store(path, self.asset_dir)
        except SceneStoreConflict as error:
            self.set_status(409)
            self.write({"error": str(error)})
            return
        except (SceneStoreError, OSError) as error:
            self.set_status(500)
            self.write({"error": str(error)})
            return
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.write(self._response(path, store))

    def post(self):
        if len(self.request.body) > 2 * 1024 * 1024:
            self.set_status(413)
            self.write({"error": "场景请求超过 2 MiB 限制"})
            return
        content_type = self.request.headers.get("Content-Type", "")
        if not content_type.lower().startswith("application/json"):
            self.set_status(415)
            self.write({"error": "场景保存仅接受 application/json"})
            return
        origin = self.request.headers.get("Origin")
        if origin and urlsplit(origin).netloc.lower() != self.request.host.lower():
            self.set_status(403)
            self.write({"error": "拒绝跨来源场景写入"})
            return
        try:
            path = self._scene_path()
            payload = json.loads(self.request.body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise SceneStoreError("请求必须是 JSON 对象")
            scene_value = payload.get("scene")
            if not isinstance(scene_value, dict):
                raise SceneStoreError("场景必须是 JSON 对象")
            overlays = scene_value.get("overlays", [])
            if isinstance(overlays, list):
                catalog_index = self._catalog_index()
                for overlay in overlays:
                    if not isinstance(overlay, dict) or overlay.get("key") not in catalog_index:
                        raise SceneStoreError(
                            "场景 key 未匹配到当前 assets 中成对的 PSD 与 1-3-Octave SVG"
                        )
            store = save_scene(
                path, self.asset_dir,
                payload.get("revision"), scene_value,
            )
        except SceneStoreConflict as error:
            self.set_status(409)
            self.write({"error": str(error)})
            return
        except (SceneStoreError, UnicodeError, json.JSONDecodeError, OSError) as error:
            self.set_status(400)
            self.write({"error": str(error)})
            return
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.write(self._response(path, store))

class CadManifestHandler(RequestHandler):
    """Serve a read-only JSON manifest for two linked XLSX sheets."""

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
    """Read-only SVG index and saved XLSX descriptions for the selected ellipse."""

    def initialize(self, state):
        self.state = state

    def get(self, layer, object_index):
        self.set_header("Cache-Control", "no-store")
        try:
            # On read failure retain the last validated snapshot.
            reload_workbook_if_changed(self.state, STATIC_DIR / "assets")
            requested = self.request.headers.get("X-CAD-Generation")
            if requested is not None and requested != str(self.state.get("generation", 0)):
                self.set_status(409)
                self.write({"error": "工作簿数据已更新，请刷新网页后重试"})
                return
            i, j = int(layer), int(object_index)
            sheets = self.state["sheets"]
            payload = build_ellipse_svg_catalog(STATIC_DIR / "assets", sheets, i, j)
            notes = sheets[i]["objects"][j].get("time_descriptions", {})
            payload["time_descriptions"] = {
                date: notes[date] for date in payload["dates"] if notes.get(date)
            }
        except (ValueError, OSError, KeyError, IndexError):
            self.send_error(404)
            return
        self.write(payload)


class CadImageHandler(RequestHandler):
    """Read only XLSX picture parts selected by trusted sheet/object indices."""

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


class PrivateWorkbookHandler(RequestHandler):
    """The source Excel workbook is local input data, never public static media."""

    def get(self, _filename):
        self.send_error(404)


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
        webbrowser.open(url)


def console_message(localized: str, fallback: str, stream) -> str:
    """Preserve Chinese in supported consoles, use ASCII on CP1252 Windows pipes."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        localized.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return fallback
    return localized

def print_spatial_report(workbook, sheets):
    """Print all XLSX objects; protect output in non-Unicode Windows consoles."""
    rendered = format_spatial_report(workbook, sheets)
    encoding = sys.stdout.encoding or "utf-8"
    try:
        rendered.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        rendered = rendered.encode(encoding, errors="backslashreplace").decode(encoding)
    print(rendered, flush=True)


# Replace with your own database-backed mapping / query results.
SENSORS = {
    "C001": {"label": "Subfab 柱 C001", "base": 21.4, "amplitude": 0.7},
    "C002": {"label": "Fab 柱 C002", "base": 24.6, "amplitude": 1.3},
    "C003": {"label": "Fab 柱 C003", "base": 26.2, "amplitude": 0.9},
}


def query_sensor_history(element_id: str) -> dict:
    """Example data only. Replace with your existing Python analysis query."""
    meta = SENSORS[element_id]
    t0 = datetime.now().replace(second=0, microsecond=0)
    return {
        "time": [t0 - timedelta(minutes=5 * (23 - n)) for n in range(24)],
        "value": [
            round(meta["base"] + meta["amplitude"] * sin(n / 3 + len(element_id)), 3)
            for n in range(24)
        ],
    }


def make_bokeh_document(doc):
    # Each browser has its own Bokeh session and its own data source.
    current_id = "C001"
    selection_bridge = ColumnDataSource(data={"element_id": [current_id]})
    history = ColumnDataSource(data=query_sensor_history(current_id))
    heading = Div(text=f"<h3>{escape(SENSORS[current_id]['label'])}</h3><p>示例：历史温度曲线 (°C)</p>")

    plot = figure(
        title="最近 2 小时 · 5 分钟采样",
        x_axis_type="datetime",
        height=330,
        sizing_mode="stretch_width",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    plot.line("time", "value", source=history, line_width=2.5, color="#248bba")
    plot.scatter("time", "value", source=history, size=5, color="#248bba")
    plot.xaxis.axis_label = "时间"
    plot.yaxis.axis_label = "温度 (°C)"

    def on_selection_changed(attr, old, new):
        element_ids = new.get("element_id", [])
        if not element_ids:
            return
        element_id = element_ids[0]
        if element_id not in SENSORS:
            heading.text = f"<p>没有绑定数据：{escape(str(element_id))}</p>"
            history.data = {"time": [], "value": []}
            return

        # This runs on the Python/Bokeh server; no iframe reload.
        data = query_sensor_history(element_id)
        history.data = data
        heading.text = (
            f"<h3>{escape(SENSORS[element_id]['label'])}</h3>"
            f"<p>最近采样：{data['value'][-1]:.2f} °C（示例数据）</p>"
        )

    selection_bridge.on_change("data", on_selection_changed)

    # Run once inside Bokeh's iframe after its document is ready.
    # postMessage bridges the Three.js parent page to Bokeh's JS model.
    doc.js_on_event(DocumentReady, CustomJS(args=dict(bridge=selection_bridge), code="""
        if (window.__threeBokehBridgeReady) return;
        window.__threeBokehBridgeReady = true;
        window.addEventListener('message', (event) => {
            if (event.origin !== window.location.origin) return;
            if (!event.data || event.data.type !== 'SELECT_ELEMENT') return;
            const id = event.data.elementId;
            if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(id)) return;
            // Assign a fresh object to trigger BokehJS -> Python server sync.
            bridge.data = {element_id: [id]};
        });
        window.parent.postMessage({type: 'BOKEH_READY'}, window.location.origin);
    """))

    doc.add_root(column(heading, plot, sizing_mode="stretch_width"))
    doc.title = "工程数据分析"


def main():
    # Exactly one .xlsx is allowed in assets/. Compute geometry before opening
    # the browser; malformed/ambiguous input cannot silently choose a workbook.
    try:
        workbook, spatial_sheets = load_assets_spatial_report(STATIC_DIR / "assets")
    except (SpatialXlsxError, OSError) as error:
        raise SystemExit(f"[XLSX ERROR] {error}") from None

    try:
        signature = workbook_signature(workbook) if workbook else None
        # Parse again against the recorded signature to guard startup races.
        if workbook:
            spatial_sheets = parse_xlsx(workbook)
            validate_two_layer_workbook(spatial_sheets)
            for sheet in spatial_sheets:
                validate_sheet_collisions(sheet, error_type=SpatialXlsxError)
        cad_state = build_workbook_snapshot(workbook, spatial_sheets, STATIC_DIR / "assets", signature)
        cad_state["generation"] = 0
    except (SpatialXlsxError, OSError, ValueError, KeyError) as error:
        raise SystemExit(f"[XLSX ERROR] {error}") from None

    # A workbook-specific tab caption, set by the HTML document after it loads
    # the manifest. No other data source is used as an arbitrary HTML title.
    # An explicit revision in the URL defeats old HTML caches on first launch.
    url = f"http://{HOST}:{PORT}/viewer/index.html?rev={BUILD_REVISION}"
    try:
        server = Server(
            {"/analysis": Application(FunctionHandler(make_bokeh_document))},
            address=HOST,
            port=PORT,
            allow_websocket_origin=[f"{HOST}:{PORT}"],
            extra_patterns=[
                (r"/__onethree_identity__", ApplicationIdentityHandler),
                (r"/sw\.js", NoServiceWorkerHandler),
                (r"/viewer/sw\.js", NoServiceWorkerHandler),
                (r"/viewer/scenes\.json", SceneStoreHandler, {"state": cad_state, "asset_dir": STATIC_DIR / "assets"}),
                (r"/viewer/cad-layout\.json", CadManifestHandler, {"state": cad_state}),
                (r"/viewer/workbook-status\.json", WorkbookStatusHandler, {"state": cad_state}),
                (r"/viewer/cad-image/([0-9]+)/([0-9]+)", CadImageHandler, {"state": cad_state}),
                (r"/viewer/cad-svg-catalog/([0-9]+)/([0-9]+)", EllipseSvgCatalogHandler,
                 {"state": cad_state}),
                (r"/viewer/(index\.html|cad_viewer\.js|cad_geometry\.mjs|cad_ui\.mjs)", NoCacheIndexHandler, {"path": str(STATIC_DIR)}),
                (r"/viewer/assets/((?i:.*\.xlsx))", PrivateWorkbookHandler),
                (r"/viewer/assets/(.*)", StaticFileHandler, {"path": str(STATIC_DIR / "assets")}),
            ],
        )
    except OSError as error:
        if not is_port_conflict(error):
            raise
        if existing_server_is_ours():
            print(console_message(
                f"程序已在运行 (Already running)，重新打开浏览器页面：{url}",
                f"Already running. Opening existing viewer: {url}",
                sys.stdout,
            ), flush=True)
            print_spatial_report(workbook, spatial_sheets)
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
    server.start()
    print("Three.js + Bokeh viewer:", url, flush=True)
    print_spatial_report(workbook, spatial_sheets)
    open_viewer(url)
    try:
        server.io_loop.start()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
