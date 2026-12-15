"""Entry-point tests: PPTX drives startup and deferred synchronization."""

import asyncio
from contextlib import redirect_stdout
from importlib import import_module
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
app = import_module(f"{ROOT.name}.__main__")
shapes = import_module(f"{ROOT.name}.tests.pptx_fixture")
fixture = shapes.fixture


class TestStartupWithPptx(TestCase):
    def run_entrypoint(self, assets: Path):
        captured = StringIO()
        with (patch.object(app, "STATIC_DIR", assets.parent),
              patch.object(app, "HTTPServer") as mocked_server,
              patch.object(app, "bind_sockets") as mocked_bind,
              patch.object(app, "IOLoop") as mocked_loop,
              patch.object(app, "open_viewer") as mocked_browser,
              redirect_stdout(captured)):
            callbacks = []
            loop = mocked_loop.current.return_value
            loop.spawn_callback.side_effect = lambda *args: callbacks.append(args)
            def run_callbacks():
                for fn, *args in callbacks:
                    asyncio.run(fn(*args))
            loop.start.side_effect = run_callbacks
            app.main()
        mocked_server.assert_called_once()
        mocked_bind.assert_called_once_with(app.PORT, address=app.HOST)
        mocked_server.return_value.add_sockets.assert_called_once_with(mocked_bind.return_value)
        mocked_loop.current.return_value.start.assert_called_once()
        mocked_server.return_value.stop.assert_called_once()
        mocked_browser.assert_called_once()
        return captured.getvalue()

    def test_startup_ignores_notes_and_lock_files(self):
        with TemporaryDirectory() as tmp:
            assets=Path(tmp)/"assets"
            assets.mkdir()
            fixture(assets/"CAD.PPTX")
            for filename in ["~$CAD.pptx", "CAD.xlsx", "CAD.json"]:
                (assets/filename).write_bytes(b"unrelated")
            output=self.run_entrypoint(assets)
            self.assertNotIn("CAD.PPTX", output)
            self.assertIn("Three.js + Tornado viewer:",output)
            for detail in ("[PPTX]", "[Slide:", "左上", "矩形14", "图片12", "颜色:", "宽="):
                self.assertNotIn(detail, output)
            self.assertEqual((assets/"CAD.xlsx").read_bytes(),b"unrelated")

    def test_bad_inputs_stop_before_server(self):
        with TemporaryDirectory() as tmp:
            assets=Path(tmp)/"assets"
            assets.mkdir()
            for opts in [None, dict(order=(1,)), dict(masters=("", shapes.picture())),
                         dict(first=shapes.shape()*2), dict(first=shapes.shape().replace('y="0"','y="bad"'))]:
                if opts is not None:
                    fixture(assets/"a.pptx",**opts)
                with self.assertRaisesRegex(SystemExit, "PPTX ERROR"):
                    self.run_entrypoint(assets)
            fixture(assets/"b.pptx")
            with self.assertRaisesRegex(SystemExit, "exactly one"):
                self.run_entrypoint(assets)

    def test_snapshot_does_not_start_notes_or_require_excel(self):
        with TemporaryDirectory() as tmp, patch.object(app, "refresh_notes") as refresh:
            deck = fixture(Path(tmp)/"test.pptx")
            state = app.build_workbook_snapshot(deck, app.parse_pptx(deck),
                                                deck.parent, app.workbook_signature(deck))
            refresh.assert_not_called()
            self.assertEqual(len(state["images"]), 2)
            self.assertFalse(deck.with_suffix(".xlsx").exists())

    def test_startup_creates_empty_notes_before_browser(self):
        with TemporaryDirectory() as tmp:
            assets=Path(tmp)/"assets"
            assets.mkdir()
            deck=fixture(assets/"test.pptx")
            output=self.run_entrypoint(assets)
            self.assertTrue(deck.with_suffix(".xlsx").exists())
            self.assertLess(output.index("synchronizing XLSX"),output.index("HTTP ready"))

    def test_independent_updates_and_recovery(self):
        from openpyxl import Workbook
        with TemporaryDirectory() as tmp:
            deck = fixture(Path(tmp)/"test.pptx")
            state = app.build_workbook_snapshot(deck, app.parse_pptx(deck),
                                                deck.parent, app.workbook_signature(deck))
            app.refresh_notes(state,deck.parent,rescan=True)
            path=deck.with_suffix(".xlsx")
            wb=Workbook()
            wb.active.append(["A","20260704120000","更新"])
            wb.save(path)
            with patch.object(app,"parse_pptx") as parse:
                self.assertIsNone(app.reload_workbook_if_changed(state, deck.parent))
                app.refresh_notes(state,deck.parent)
                parse.assert_not_called()
            self.assertEqual(state["notes"][("A","20260704120000")],"更新")
            path.write_bytes(b"partial")
            app.refresh_notes(state,deck.parent)
            self.assertTrue(state["notes_warning"])
            self.assertEqual(path.read_bytes(),b"partial")
            self.assertEqual(state["notes"][("A","20260704120000")],"更新")
            wb.save(path)
            app.refresh_notes(state,deck.parent)
            self.assertIsNone(state["notes_warning"])
            before=path.read_bytes()
            fixture(deck, first=shapes.shape("新矩形"))
            self.assertIsNone(app.reload_workbook_if_changed(state, deck.parent))
            self.assertEqual(state["sheets"][0]["objects"][1]["name"],"新矩形")
            self.assertEqual(path.read_bytes(),before)

    def test_failed_browser_launch_prints_manual_url(self):
        import os
        output = StringIO()
        with (patch.dict(os.environ, NO_BROWSER="0"),
              patch.object(app.webbrowser, "open", return_value=False),
              redirect_stdout(output)):
            app.open_viewer("http://localhost:8080/")
        self.assertIn("Open this URL manually: http://localhost:8080/", output.getvalue())

    def test_windowed_browser_failure_shows_address_without_console(self):
        import os
        url = "http://localhost:8080/"
        with (patch.dict(os.environ, NO_BROWSER="0"),
              patch.object(app, "FROZEN", True),
              patch.object(sys, "platform", "win32"),
              patch.object(sys, "stdout", None),
              patch.object(sys, "stderr", None),
              patch.object(app.webbrowser, "open", return_value=False),
              patch.object(app, "show_windows_error") as alert):
            app.open_viewer(url)
        alert.assert_called_once()
        self.assertIn(url, alert.call_args.args[0])


class TestViewerLifetime(TestCase):
    def test_exe_cancels_startup_timeout_and_allows_refresh(self):
        loop = Mock()
        with patch.object(app, "FROZEN", True):
            sessions = app.ViewerSessions(loop)
            loop.call_later.assert_called_once_with(60, loop.stop)
            sessions.connect("first")
            loop.remove_timeout.assert_called_once_with(loop.call_later.return_value)
            sessions.disconnect("first")
            loop.call_later.assert_called_with(1, loop.stop)
            sessions.connect("refreshed")
            self.assertEqual(loop.remove_timeout.call_count, 2)

    def test_python_stays_running(self):
        loop = Mock()
        with patch.object(app, "FROZEN", False):
            sessions = app.ViewerSessions(loop)
            sessions.connect("tab")
            sessions.disconnect("tab")
            loop.call_later.assert_not_called()
