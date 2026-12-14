"""Real workbook/HTTP fixture for geometric fidelity; expected dimensions live in JS."""
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import base64
import sys

from tornado.ioloop import IOLoop
from tornado.netutil import bind_sockets
from tornado.httpserver import HTTPServer
from tornado.web import Application

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT.parent))
sys.path.insert(0,str(ROOT))
app=import_module(f"{ROOT.name}.__main__")
spatial=import_module(f"{ROOT.name}.pptx_spatial")
service=import_module(f"{ROOT.name}.cad_service")
from tests.pptx_fixture import fixture, picture, transform
from openpyxl import load_workbook

EMU=9525
PNG=[
    "iVBORw0KGgoAAAANSUhEUgAAAFQAAAAgCAIAAAADushBAAAAQ0lEQVR4nO3PIQEAIADAMKB/UxQCTwzEvgT/3OcO1fod8FPzquZVzauaVzWval7VvKp5VfOq5lXNq5pXNa9qXtW86gElBwMRsCVbqQAAAABJRU5ErkJggg==",
    "iVBORw0KGgoAAAANSUhEUgAAACgAAAA8CAIAAACb22+3AAAAOklEQVR4nO3NIQEAMAgAsPP+TVEIPB0wmK3AIqvfhX+yisVisVgsFovFYrFYLBaLxWKxWCwWi8XipQGgZgNJgo88eAAAAABJRU5ErkJggg==",
]


def shape(name,kind,x,y,w,h,number,rotation=0,alt=""):
    tx=' txBox="1"' if kind=="textbox" else ""
    geom="ellipse" if kind=="ellipse" else "rect"
    text={"Label":"BODYv2","Cube":"R_Cube"}.get(name,name)
    fill='<a:solidFill><a:srgbClr val="E8D7AC"/></a:solidFill>'
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{number}" name="{name}" descr="{alt}"/>'
        f'<p:cNvSpPr{tx}/></p:nvSpPr><p:spPr>{transform(x+80,y+40,w,h,rotation)}'
        f'<a:prstGeom prst="{geom}"/>{fill}'
        '<a:ln><a:solidFill><a:srgbClr val="164070"/></a:solidFill></a:ln></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>' )


def shapes():
    return "".join([
        shape("Label","textbox",10,10,240,180,3),
        shape("Square","rectangle",30,35,40,40,4),
        shape("Rotated","rectangle",100,35,80,30,5,32),
        shape("Cube","rectangle",30,110,70,50,6,alt="z=0.5x"),
        shape("Inside","ellipse",55,125,12,12,7,alt="20260704101627-第一条说明_x000D_20260706101627-第二-条说明，设备运行期间持续观察振动变化并记录各方向测量数据，确认设备状态及现场测试条件，随后复核测点编号、设备负载、运行工况、环境温度和测量仪器设置，并记录复测时间与现场人员的观察结果。"),
        shape("Partial","ellipse",94,125,12,8,8,rotation=30,alt="20260706101627-局部测点"),
        shape("Outside","ellipse",220,125,18,8,9,rotation=45,alt="保留普通文字_x000D_20250101000000-过期"),
    ])


def main():
    with TemporaryDirectory() as tmp:
        base=Path(tmp)
        assets=base/"assets";assets.mkdir()
        book=fixture(assets/"geometry.pptx",shapes(),shapes(),
                     masters=(picture(80,40,420,240),picture(80,40,280,200)),
                     images=[base64.b64decode(png) for png in PNG])
        sheets=spatial.parse_pptx(book)
        spatial.validate_two_layer_workbook(sheets)
        # Use production catalog and static handlers with private fixture assets.
        folder=assets/"BODYv2";folder.mkdir(parents=True)
        svg='<svg xmlns="http://www.w3.org/2000/svg" width="300" height="180" viewBox="0 0 300 180"><path id="curve" d="M10 60 L100 40 L200 90" stroke="#123456" stroke-width="2" fill="none"/><circle cx="100" cy="40" r="3" fill="#123456"/></svg>'
        for label,date,axis in [
            ("R_Cube","20260704101627","X"),("R_Cube","20260706101627","Z"),
            ("BODYv2","20260705101627","Y"),("Partial","20260707101627","Y"),
            ("R_Cube10","20260708101627","X"),("Cube","20260709101627","X"),
        ]:
            for suffix in ("PSD","1-3-Octave"):
                (folder/f"{label}_{date}_+{axis}_{suffix}.svg").write_text(svg,encoding="utf-8")
        for name in ("R_Cube_20260704101627_+X_PSD.csv","R_Cube_20260704101528_+X_Time.csv",
                     "R_Cube_20260706101627_+Z_PSD.csv","R_Cube_20260706101528_+Z_Time.csv",
                     "R_Cube_20260704101626_+X_extra_Time.csv",
                     "R_Cube10_20260704101627_+X_wrong.csv","R_Cube_20260704101627_+Y_wrong.csv"):
            (folder/name).write_text("frequency,value\n1,2\n",encoding="utf-8")
        app.STATIC_DIR=base
        state=app.build_workbook_snapshot(book,sheets,assets,spatial.workbook_signature(book))
        state["generation"]=0
        app.refresh_notes(book,assets,sheets)
        notes=book.with_suffix(".xlsx")
        wb=load_workbook(notes)
        assert wb.active.max_row==3
        wb.active["C1"]="第一条说明"
        wb.active["C3"]="第二条说明，设备运行期间持续观察振动变化并记录各方向测量数据，确认设备状态及现场测试条件，随后复核测点编号、设备负载、运行工况、环境温度和测量仪器设置，并记录复测时间与现场人员的观察结果。"
        wb.save(notes)
        from tornado.web import RequestHandler
        class TestWorkbookEdit(RequestHandler):
            def post(self):
                action=self.get_argument("action")
                if action=="rename":
                    with ZipFile(book) as z:
                        entries=[(i,z.read(i)) for i in z.infolist()]
                    with ZipFile(book,"w") as z:
                        for info,data in entries:
                            if info.filename=="ppt/slides/slide1.xml":
                                data=data.replace(b'name="Outside"',b'name="OutsideUpdated"')
                                data=data.replace(b'x="2857500"',b'x="2952750"')
                            z.writestr(info,data)
                elif action=="notes":
                    wb=load_workbook(notes)
                    wb.active["C1"]="外部更新的说明"
                    wb.save(notes)
                elif action=="corrupt":
                    self.application.saved_book=book.read_bytes()
                    book.write_bytes(b"invalid pptx")
                elif action=="restore":
                    book.write_bytes(self.application.saved_book)
                self.write({"action":action})
        class TestWorkbookDisk(RequestHandler):
            def get(self):
                import hashlib
                self.write({"sha256":hashlib.sha256(book.read_bytes()).hexdigest()})
        application=Application([
            (r"/test-workbook-disk",TestWorkbookDisk),
            (r"/test-workbook-edit",TestWorkbookEdit),
            (r"/viewer/cad-svg-catalog/([0-9]+)/([0-9]+)",app.EllipseSvgCatalogHandler,{"state":state}),
            (r"/viewer/assets/(.*)",app.NoCacheIndexHandler,{"path":str(assets)}),
            (r"/viewer/cad-layout\.json",app.CadManifestHandler,{"state":state}),
            (r"/viewer/workbook-status\.json",app.WorkbookStatusHandler,{"state":state}),
            (r"/viewer/cad-image/([0-9]+)/([0-9]+)",app.CadImageHandler,{"state":state}),
            (r"/viewer/(.*)",app.NoCacheIndexHandler,{"path":str(ROOT)}),
        ])
        sockets=bind_sockets(0,address="127.0.0.1")
        server=HTTPServer(application);server.add_sockets(sockets)
        print(f"GEOMETRY_PORT={sockets[0].getsockname()[1]}",flush=True)
        IOLoop.current().start()


if __name__=="__main__":
    main()
