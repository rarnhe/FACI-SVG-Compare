"""Exercise the two-file distribution and optional frozen program in isolation."""
import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen

from openpyxl import load_workbook
from tornado.netutil import bind_sockets
from tornado.websocket import websocket_connect
from pptx_geometry_browser_fixture import PNG, shapes
from pptx_fixture import fixture

DIST = Path(__file__).resolve().parents[1] / "dist"


def check_windows_gui(binary):
    # The PE subsystem determines whether Windows allocates a console on launch.
    with binary.open("rb") as exe:
        exe.seek(0x3C)
        pe = int.from_bytes(exe.read(4), "little")
        exe.seek(pe)
        assert exe.read(4) == b"PE\0\0"
        exe.seek(pe + 4 + 20 + 68)  # signature, COFF header, Subsystem offset
        subsystem = int.from_bytes(exe.read(2), "little")
        assert subsystem == 2, f"Expected Windows GUI, found PE subsystem {subsystem}"
    print("PASS: Windows GUI subsystem (no console)")


async def check_tab_lifetime(port, proc):
    url = f"ws://127.0.0.1:{port}/viewer/session"
    first = await websocket_connect(url)
    second = await websocket_connect(url)
    first.close()
    await asyncio.sleep(3.5)
    assert proc.poll() is None, "another tab is open"
    second.close()
    await asyncio.sleep(.5)
    refreshed = await websocket_connect(url)
    await asyncio.sleep(3.5)
    assert proc.poll() is None, "refresh should cancel shutdown"
    refreshed.close()


def check_exit(port, proc):
    assert proc.wait(timeout=15) == 0
    for listener in bind_sockets(port, address="127.0.0.1"):
        listener.close()
    print("PASS: last tab closed, EXE exited and port reused")


def check(binary=None):
    with TemporaryDirectory() as folder:
        root = Path(folder) / "图纸 test"
        root.mkdir()
        if binary:
            if sys.platform == "win32":
                check_windows_gui(binary)
            program = shutil.copy2(binary, root)
            command = [program]
            data = root
        else:
            shutil.copy2(DIST/"index.html", root)
            command = [sys.executable, shutil.copy2(DIST/"__main__.py", root)]
            data = root/"assets"
            data.mkdir()
        deck = fixture(data/"floor.v2.pptx", shapes(), images=[base64.b64decode(p) for p in PNG])
        svg_dir = data/"BODYv2"
        svg_dir.mkdir()
        for suffix in ("PSD", "1-3-Octave"):
            (svg_dir/f"R_Cube_20260704101627_+X_{suffix}.svg").write_text("<svg/>")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, PORT=str(port), NO_BROWSER="1")
        proc = subprocess.Popen(command, cwd=folder, env=env)
        try:
            def read(path):
                with urlopen(f"http://127.0.0.1:{port}/viewer/{path}", timeout=5) as r:
                    return r.read()
            deadline = time.monotonic()+45
            while True:
                try:
                    html = read("index.html")
                    break
                except OSError:
                    if proc.poll() is not None or time.monotonic()>deadline:
                        raise
                    time.sleep(.2)
            assert html == (DIST/"index.html").read_bytes()
            assert b"importmap" not in html and b'src="./cad_viewer.js"' not in html
            manifest = json.loads(read("cad-layout.json"))
            assert manifest["workbook"] == deck.name
            book = deck.with_suffix(".xlsx")
            wb = load_workbook(book)
            assert list(wb.active.values) == [("BODYv2", "20260704101627", None)]
            wb.active["C1"] = "同步成功"
            wb.save(book)
            status = json.loads(read("workbook-status.json"))
            assert status["notes_revision"] >= 2 and status["content_revision"] == 0
            index = next(i for i, obj in enumerate(manifest["layers"][0]["objects"]) if obj["name"] == "Inside")
            assert json.loads(read(f"cad-svg-catalog/0/{index}"))["time_descriptions"]["20260704101627"] == "同步成功"
            if binary:
                if os.environ.get("GITHUB_ACTIONS") == "true":
                    script = Path(__file__).with_name("check_viewer_exit.mjs")
                    subprocess.run(["node", script, str(port)], check=True, timeout=60)
                else:
                    asyncio.run(check_tab_lifetime(port, proc))
                check_exit(port, proc)
            print("PASS", ascii(command))
        finally:
            if proc.poll() is None:
                if sys.platform == "win32" and binary:
                    subprocess.run(["taskkill","/F","/T","/PID",str(proc.pid)],check=True)
                else:
                    proc.terminate()
                proc.wait(timeout=15)
            if sys.platform == "win32" and binary:
                # The one-file bootloader and child can release their image
                # handles slightly after taskkill reports success.
                deadline = time.monotonic()+15
                while True:
                    try:
                        Path(program).unlink()
                        break
                    except PermissionError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.15)


if __name__ == "__main__":
    check()
    if len(sys.argv)>1:
        check(Path(sys.argv[1]).resolve())
