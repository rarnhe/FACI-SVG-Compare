"""Entry-point tests: PPTX reporting is synchronous with Tornado startup."""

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
