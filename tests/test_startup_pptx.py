"""Entry-point tests: PPTX drives startup and deferred synchronization."""

import asyncio
from contextlib import redirect_stdout
from importlib import import_module
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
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
            self.assertIn("CAD.PPTX",output)
            self.assertIn("Three.js + Tornado viewer:",output)
            self.assertIn("左上",output)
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

    def test_slow_scan_allows_browser_and_coalesces_pptx_updates(self):
        from threading import Event, get_ident
        owner = get_ident()
        release = Event()
        calls = []

        async def exercise():
            loop = asyncio.get_running_loop()
            scanning = asyncio.Event()
            state = {"workbook": Path("test.pptx"), "sheets": [], "signature": 1}

            def slow_scan(deck, directory, sheets, *, signature):
                calls.append((deck, signature, get_ident()))
                loop.call_soon_threadsafe(scanning.set)
                if not release.wait(5):
                    raise TimeoutError("Viewer blocked by note discovery")

            with (patch.object(app, "refresh_notes", side_effect=slow_scan),
                  patch.object(app, "open_viewer") as browser,
                  patch.object(app, "print_spatial_report")):
                scan = asyncio.create_task(app.sync_pptx_notes(state, Path(".")))
                try:
                    await asyncio.wait_for(scanning.wait(), 3)
                    await asyncio.wait_for(app.launch_viewer("http://localhost/", state["workbook"], []), 3)
                    browser.assert_called_once()
                    self.assertFalse(scan.done())
                    for version in (2, 3):
                        state["signature"] = version
                        await app.sync_pptx_notes(state, Path("."))
                finally:
                    release.set()
                    await scan
            self.assertEqual([entry[1] for entry in calls], [1, 3])
            self.assertTrue(all(deck == state["workbook"] and tid != owner for deck, _, tid in calls))

        asyncio.run(exercise())

    def test_only_pptx_changes_schedule_sync(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as tmp:
            deck = fixture(Path(tmp)/"test.pptx")
            state = app.build_workbook_snapshot(deck, app.parse_pptx(deck),
                                                deck.parent, app.workbook_signature(deck))
            state["schedule_sync"] = Mock()
            deck.with_suffix(".xlsx").write_bytes(b"edited notes")
            self.assertIsNone(app.reload_workbook_if_changed(state, deck.parent))
            state["schedule_sync"].assert_not_called()
            fixture(deck, first=shapes.shape("新矩形"))
            self.assertIsNone(app.reload_workbook_if_changed(state, deck.parent))
            state["schedule_sync"].assert_called_once()
            self.assertEqual(state["sheets"][0]["objects"][1]["name"], "新矩形")

    def test_failed_browser_launch_prints_manual_url(self):
        import os
        output = StringIO()
        with (patch.dict(os.environ, NO_BROWSER="0"),
              patch.object(app.webbrowser, "open", return_value=False),
              redirect_stdout(output)):
            app.open_viewer("http://localhost:8080/")
        self.assertIn("Open this URL manually: http://localhost:8080/", output.getvalue())
