"""Real workbook/HTTP fixture for geometric fidelity; expected dimensions live in JS."""
from importlib import import_module
import json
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
spatial=import_module(f"{ROOT.name}.xlsx_spatial")
service=import_module(f"{ROOT.name}.cad_service")
from tests.test_xlsx_spatial import fixture, marker, image

EMU=9525
PNG=[
    "iVBORw0KGgoAAAANSUhEUgAAAFQAAAAgCAIAAAADushBAAAAQ0lEQVR4nO3PIQEAIADAMKB/UxQCTwzEvgT/3OcO1fod8FPzquZVzauaVzWval7VvKp5VfOq5lXNq5pXNa9qXtW86gElBwMRsCVbqQAAAABJRU5ErkJggg==",
    "iVBORw0KGgoAAAANSUhEUgAAACgAAAA8CAIAAACb22+3AAAAOklEQVR4nO3NIQEAMAgAsPP+TVEIPB0wmK3AIqvfhX+yisVisVgsFovFYrFYLBaLxWKxWCwWi8XipQGgZgNJgo88eAAAAABJRU5ErkJggg==",
]


def transform(x,y,w,h,rotation=0):
    # Picture X is the saved origin; every shape X is deliberately stale.
    # Row anchors remain the only source of Y, independent of off@y.
    x_saved=80 if x==0 and y==0 else x+80+49+x%17
    y_attr='' if x==0 and y==0 else (' y="invalid"' if x==30 else f' y="{(y+49+x%17)*EMU}"')
    return (f'<a:xfrm rot="{rotation*60000}"><a:off x="{x_saved*EMU}"{y_attr}/>'
            f'<a:ext cx="{w*EMU}" cy="{h*EMU}"/></a:xfrm>')


def column_marker(px):
    remaining=float(px)
    col=0
    while col<16384:
        width=(75,145)[col] if col<2 else 64
        if remaining<width:
            break
        remaining-=width
        col+=1
    return col,round(remaining*EMU)


def anchored(x,y,w,h,child,anchor_scale=1):
    # X uses independently scaled column markers; Y uses row markers.
    left=(x+80)*anchor_scale
    top=40+y*anchor_scale
    right=left+w*anchor_scale
    bottom=top+(h if x==0 and y==0 else h+7)*anchor_scale
    def mark(tag,px,py):
        col,dx=column_marker(px)
        row,dy=divmod(round(py*EMU),20*EMU)
        return marker(tag,col,row+1,dx,dy)
    return (f'<xdr:twoCellAnchor editAs="oneCell">{mark("from",left,top)}'
            f'{mark("to",right,bottom)}{child}<xdr:clientData/></xdr:twoCellAnchor>')


def shape(name,kind,x,y,w,h,number,rotation=0,alt="",anchor_scale=1):
    tx=' txBox="1"' if kind=="textbox" else ""
    geom="ellipse" if kind=="ellipse" else "rect"
    text={"Label":"BODYv2","Cube":"R_Cube"}.get(name,name)
    fill='<a:solidFill><a:srgbClr val="E8D7AC"/></a:solidFill>'
    return anchored(x,y,w,h,
        f'<xdr:sp><xdr:nvSpPr><xdr:cNvPr id="{number}" name="{name}" descr="{alt}"/>'
        f'<xdr:cNvSpPr{tx}/></xdr:nvSpPr><xdr:spPr>{transform(x,y,w,h,rotation)}'
        f'<a:prstGeom prst="{geom}"/>{fill}'
        '<a:ln><a:solidFill><a:srgbClr val="164070"/></a:solidFill></a:ln></xdr:spPr>'
        f'<xdr:txBody><a:bodyPr/><a:p><a:r><a:t>{text}</a:t></a:r></a:p></xdr:txBody></xdr:sp>',anchor_scale)


def anchors(w,h):
    pic=image("Background").replace('<xdr:spPr/>',f'<xdr:spPr>{transform(0,0,w,h)}</xdr:spPr>')
    a=0.8 if w==420 else 1.25
    return "".join([
        anchored(0,0,w,h,pic,a),
        shape("Label","textbox",10,10,240,180,3,anchor_scale=a),
        shape("Square","rectangle",30,35,40,40,4,anchor_scale=a),
        shape("Rotated","rectangle",100,35,80,30,5,32,anchor_scale=a),
        shape("Cube","rectangle",30,110,70,50,6,alt="z=0.5x",anchor_scale=a),
        shape("Inside","ellipse",55,125,12,12,7,alt="20260704101627-第一条说明_x000D_20260706101627-第二-条说明，设备运行期间持续观察振动变化并记录各方向测量数据，确认设备状态及现场测试条件，随后复核测点编号、设备负载、运行工况、环境温度和测量仪器设置，并记录复测时间与现场人员的观察结果。",anchor_scale=a),
        shape("Partial","ellipse",94,125,12,8,8,rotation=30,alt="20260706101627-局部测点",anchor_scale=a),
        shape("Outside","ellipse",220,125,18,8,9,rotation=45,alt="保留普通文字_x000D_20250101000000-过期",anchor_scale=a),
    ])


def main():
    with TemporaryDirectory() as tmp:
        base=Path(tmp)
        raw=fixture(base/"raw.xlsx",anchors(420,240),sheet_count=2,
                    second_anchors=anchors(280,200),media=True,
                    worksheet_xml='<sheetFormatPr defaultColWidth="8.43" defaultRowHeight="15"/>'
                                  '<cols><col min="1" max="1" width="10"/>'
                                  '<col min="2" max="2" width="20"/></cols>'
                                  '<sheetData><row r="1" hidden="1"/></sheetData>')
        assets=base/"assets";assets.mkdir()
        book=assets/"geometry.xlsx"
        # Replace fixture dummy raster with independently sized real PNGs.
        with ZipFile(raw) as src, ZipFile(book,"w") as dst:
            for name in src.namelist():
                if name=="xl/media/image1.png":
                    continue
                data=src.read(name)
                if name=="xl/drawings/_rels/drawing2.xml.rels":
                    data=data.replace(b"image1.png",b"image2.png")
                dst.writestr(name,data)
            for i,png in enumerate(PNG,1):
                dst.writestr(f"xl/media/image{i}.png",base64.b64decode(png))
        sheets=spatial.parse_xlsx(book)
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
        from tornado.web import RequestHandler
        class TestWorkbookEdit(RequestHandler):
            def post(self):
                action=self.get_argument("action")
                if action=="rename":
                    with ZipFile(book) as z:
                        entries=[(i,z.read(i)) for i in z.infolist()]
                    with ZipFile(book,"w") as z:
                        for info,data in entries:
                            if info.filename=="xl/drawings/drawing1.xml":
                                data=data.replace(b'name="Outside"',b'name="OutsideUpdated"')
                                # X is now derived from cell column markers, not xfrm/off@x.
                                # Move both ends of this object's horizontal anchor by 10 px.
                                name_pos=data.find(b'name="OutsideUpdated"')
                                anchor_start=data.rfind(b'<xdr:twoCellAnchor',0,name_pos)
                                anchor_end=data.find(b'</xdr:twoCellAnchor>',name_pos)
                                anchor_end+=len(b'</xdr:twoCellAnchor>')
                                anchor=data[anchor_start:anchor_end]
                                for marker_tag in (b'<xdr:from>',b'<xdr:to>'):
                                    marker_start=anchor.find(marker_tag)
                                    offset_start=anchor.find(b'<xdr:colOff>',marker_start)+len(b'<xdr:colOff>')
                                    offset_end=anchor.find(b'</xdr:colOff>',offset_start)
                                    offset=int(anchor[offset_start:offset_end])+10*EMU
                                    anchor=anchor[:offset_start]+str(offset).encode()+anchor[offset_end:]
                                data=data[:anchor_start]+anchor+data[anchor_end:]
                            z.writestr(info,data)
                elif action=="notes":
                    with ZipFile(book) as z:
                        entries=[(i,z.read(i)) for i in z.infolist()]
                    with ZipFile(book,"w") as z:
                        for info,data in entries:
                            if info.filename=="xl/drawings/drawing1.xml":
                                data=data.replace("第一条说明".encode("utf-8"),"外部更新的说明".encode("utf-8"))
                            z.writestr(info,data)
                elif action=="corrupt":
                    self.application.saved_book=book.read_bytes()
                    book.write_bytes(b"invalid xlsx")
                elif action=="restore":
                    book.write_bytes(self.application.saved_book)
                self.write({"action":action})
        class TestWorkbookDisk(RequestHandler):
            def get(self):
                import hashlib
                self.write({"sha256":hashlib.sha256(book.read_bytes()).hexdigest()})
        class TestSceneDisk(RequestHandler):
            def get(self):
                sidecar=book.with_suffix(".json")
                document=json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else None
                self.write({"exists":sidecar.is_file(),"name":sidecar.name,"document":document})
        application=Application([
            (r"/test-workbook-disk",TestWorkbookDisk),
            (r"/test-workbook-edit",TestWorkbookEdit),
            (r"/viewer/scenes\.json",app.SceneStoreHandler,{"state":state,"asset_dir":assets}),
            (r"/test-scene-disk",TestSceneDisk),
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
