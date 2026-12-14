from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
spatial = import_module(f"{ROOT.name}.pptx_spatial")
helpers = import_module(f"{ROOT.name}.tests.pptx_fixture")
fixture, shape, picture = helpers.fixture, helpers.shape, helpers.picture
A, P = helpers.A, helpers.P


class TestSlides(unittest.TestCase):
    def parse(self, content="", **opts):
        with TemporaryDirectory() as tmp:
            return spatial.parse_pptx(fixture(Path(tmp)/"test.pptx", content, **opts))

    def test_slide_order_follows_relationships(self):
        pages = self.parse(order=(2,1))
        self.assertEqual([p["sheet"] for p in pages], ["Sheet2","Sheet1"])
        self.assertEqual(pages[0]["objects"][0]["image_part"], "ppt/media/image2.png")

    def test_master_fill_uses_page_size_and_layout_picture_keeps_offset(self):
        fill = '<p:bg><p:bgPr><a:blipFill><a:blip r:embed="img"/></a:blipFill></p:bgPr></p:bg>'
        pages = self.parse(picture(), masters=("",""), backgrounds=(fill,""),
                           layouts=("",picture(20,10)))
        self.assertEqual(pages[0]["objects"][0]["bounds_emu"],
                         dict(x=0,y=0,width=9144000,height=6858000))
        self.assertEqual(pages[1]["objects"][0]["bounds_emu"]["y"], 95250)

    def test_page_count_and_master_count(self):
        for order in [(),(1,),(1,2,1)]:
            with self.assertRaisesRegex(ValueError,"2 slides"):
                self.parse(order=order)
        for pictures in ["",picture()*2]:
            with self.assertRaisesRegex(ValueError,"1 master image"):
                self.parse(picture(), masters=(pictures,picture()))

    def test_invalid_transform(self):
        with self.assertRaisesRegex(ValueError,"矩形14"):
            self.parse(shape().replace('y="0"','y="bad"'))

    def test_rotation_and_rectangle_height_preserved(self):
        obj=self.parse(shape().replace('rot="0"', 'rot="5400000"').replace(
            'id="3"', 'id="3" descr="z=0.5x"'))[0]["objects"][1]
        self.assertEqual(obj["rotation_degrees"],90)
        self.assertEqual(obj["vertices_px"][0],dict(x=15,y=-5))
        self.assertEqual(obj["alt_text"]["description"],"z=0.5x")

    def test_no_ellipse_alt_import(self):
        obj=self.parse(shape("椭圆1").replace('id="3"', 'id="3" descr="20260704101627-secret"'))[0]["objects"][1]
        self.assertEqual(obj["shape_kind"],"ellipse")
        self.assertNotIn("alt_text",obj)
        self.assertNotIn("time_descriptions",obj)

    def test_textbox_uses_explicit_run_font_size_color_and_layout_position(self):
        import xml.sax.saxutils
        textbox = shape(name="文本框B1").replace(
            '</p:nvSpPr>',
            '<p:cNvSpPr txBox="1"/></p:nvSpPr>')
        original='<p:txBody><a:p><a:r><a:rPr>'
        start=textbox.index("<p:txBody>")
        end=textbox.index("</p:txBody>",start)+len("</p:txBody>")
        styled=(
            '<p:txBody>'
            '<a:bodyPr lIns="19050" rIns="38100" '
            'tIns="28575" bIns="47625" anchor="ctr"/>'
            '<a:p><a:pPr algn="ctr"><a:defRPr sz="1200">'
            '<a:latin typeface="Arial"/></a:defRPr></a:pPr>'
            '<a:r><a:rPr sz="1650" b="1">'
            '<a:solidFill><a:srgbClr val="112233"/></a:solidFill>'
            '<a:latin typeface="Aptos"/><a:ea typeface="Microsoft YaHei"/>'
            '</a:rPr><a:t>深度B1</a:t></a:r>'
            '<a:r><a:rPr sz="1400" i="1">'
            '<a:solidFill><a:schemeClr val="accent1"/></a:solidFill>'
            '</a:rPr><a:t> +Y</a:t></a:r></a:p>'
            '<a:p><a:pPr algn="r"><a:defRPr sz="900"/></a:pPr>'
            '<a:r><a:rPr/><a:t>第二行</a:t></a:r></a:p>'
            '</p:txBody>')
        textbox=textbox[:start]+styled+textbox[end:]
        item=self.parse(textbox)[0]["objects"][1]
        self.assertEqual(item["shape_kind"],"textbox")
        self.assertEqual(item["text"],"深度B1 +Y\n第二行")
        layout=item["text_layout"]
        self.assertEqual(layout["anchor"],"middle")
        self.assertEqual(layout["insets_px"],{
            "left":2,"right":4,"top":3,"bottom":5,
        })
        self.assertEqual([p["align"] for p in layout["paragraphs"]],
                         ["center","right"])
        first,second=layout["paragraphs"][0]["runs"]
        self.assertEqual(first["font_family"],"Aptos")
        self.assertEqual(first["east_asian_font"],"Microsoft YaHei")
        self.assertEqual(first["font_size_pt"],16.5)
        self.assertEqual(first["color"],"#112233")
        self.assertTrue(first["bold"])
        self.assertFalse(first["italic"])
        self.assertEqual(second["font_family"],"Arial")
        self.assertEqual(second["font_size_pt"],14)
        self.assertEqual(second["color"],"#5B9BD5")
        self.assertTrue(second["italic"])
        self.assertEqual(layout["paragraphs"][1]["runs"][0]["font_size_pt"],9)
        self.assertEqual(item["colors"]["outline"],"#5B9BD5")

    def test_textbox_default_style_and_line_break_are_preserved(self):
        textbox=shape(name="文本框19").replace(
            '</p:nvSpPr>',
            '<p:cNvSpPr txBox="1"/></p:nvSpPr>')
        start=textbox.index("<p:txBody>")
        end=textbox.index("</p:txBody>",start)+len("</p:txBody>")
        styled=(
            '<p:txBody><a:bodyPr anchor="b"/>'
            '<a:p><a:r><a:rPr sz="2400">'
            '<a:solidFill><a:srgbClr val="DD00AA"/></a:solidFill></a:rPr>'
            '<a:t>上</a:t></a:r><a:br/><a:r><a:rPr/>'
            '<a:t>下</a:t></a:r></a:p></p:txBody>')
        textbox=textbox[:start]+styled+textbox[end:]
        item=self.parse(textbox)[0]["objects"][1]
        layout=item["text_layout"]
        self.assertEqual(layout["anchor"],"bottom")
        self.assertEqual(layout["insets_px"],{
            "left":9.6,"right":9.6,"top":4.8,"bottom":4.8,
        })
        runs=layout["paragraphs"][0]["runs"]
        self.assertEqual([run["text"] for run in runs],["上","\n","下"])
        self.assertEqual(runs[0]["color"],"#DD00AA")
        self.assertEqual(runs[0]["font_size_pt"],24)
        self.assertEqual(runs[2]["font_size_pt"],11)

    def test_theme_font_scheme_and_font_reference_defaults(self):
        from xml.etree import ElementTree as ET
        theme = (
            '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:themeElements><a:fontScheme name="Custom">'
            '<a:majorFont><a:latin typeface="Aptos Display"/>'
            '<a:ea typeface="Microsoft YaHei"/></a:majorFont>'
            '<a:minorFont><a:latin typeface="Aptos"/>'
            '<a:ea typeface="SimSun"/></a:minorFont>'
            '</a:fontScheme></a:themeElements></a:theme>')
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"fonts.zip"
            with ZipFile(path,"w") as output:
                output.writestr("ppt/theme/theme1.xml",theme)
            with ZipFile(path) as archive:
                theme_fonts=spatial.theme_text_fonts(archive,"ppt/theme/theme1.xml")
        self.assertEqual(theme_fonts["major"],
                         {"latin":"Aptos Display","ea":"Microsoft YaHei"})
        self.assertEqual(theme_fonts["minor"],
                         {"latin":"Aptos","ea":"SimSun"})
        element=ET.fromstring(
            f'<p:sp xmlns:p="{P}" xmlns:a="{A}">'
            '<p:style><a:fontRef idx="major">'
            '<a:schemeClr val="accent1"/></a:fontRef></p:style>'
            '<p:txBody><a:bodyPr/><a:p><a:r><a:rPr sz="1800"/>'
            '<a:t>TEST</a:t></a:r></a:p></p:txBody></p:sp>')
        layout=spatial.textbox_text_layout(element,
            {"accent1":"5B9BD5"},theme_fonts)
        run=layout["paragraphs"][0]["runs"][0]
        self.assertEqual(run["font_family"],"Aptos Display")
        self.assertEqual(run["east_asian_font"],"Microsoft YaHei")
        self.assertEqual(run["font_size_pt"],18)
        self.assertEqual(run["color"],"#5B9BD5")

    def test_invalid_relationship_escape_is_rejected(self):
        with self.assertRaises(spatial.SpatialPptxError):
            spatial.resolve_part("ppt/presentation.xml", "../../../outside")


class OutlineWidthTests(unittest.TestCase):
    def test_direct_and_theme_line_width(self):
        import xml.etree.ElementTree as ET
        direct = ET.fromstring('<ln w="28575"/>')
        theme = [ET.fromstring('<ln w="38100"/>')]
        style = ET.fromstring('<style><lnRef idx="1"/></style>')
        self.assertEqual(spatial.outline_width_px(direct, style, theme), 3)
        self.assertEqual(spatial.outline_width_px(None, style, theme), 4)
        self.assertIsNone(spatial.outline_width_px(None, None, []))


class ThemeOutlineColorTests(unittest.TestCase):
    def setUp(self):
        self.theme = (f'<a:theme xmlns:a="{A}"><a:themeElements><a:clrScheme name="Custom">'
                      '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
                      '<a:lt1><a:srgbClr val="FAFAFA"/></a:lt1>'
                      '<a:dk2><a:srgbClr val="123456"/></a:dk2>'
                      '<a:lt2><a:srgbClr val="EEEEEE"/></a:lt2>'
                      '<a:accent1><a:srgbClr val="5B9BD5"/></a:accent1>'
                      '</a:clrScheme><a:fmtScheme name="Custom"><a:lnStyleLst>'
                      '<a:ln w="28575"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
                      '<a:ln w="38100"><a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:ln>'
                      '<a:ln><a:noFill/></a:ln>'
                      '<a:ln><a:solidFill><a:schemeClr val="phClr"><a:shade val="50000"/></a:schemeClr></a:solidFill></a:ln>'
                      '</a:lnStyleLst></a:fmtScheme></a:themeElements></a:theme>')

    def parsed(self, line="", ref=""):
        source = shape().replace(
            '<a:ln><a:solidFill><a:srgbClr val="5B9BD5"/></a:solidFill></a:ln>', line)
        if ref:
            source = source.replace('</p:spPr>', '</p:spPr><p:style>'+ref+'</p:style>')
        with TemporaryDirectory() as tmp:
            path = fixture(Path(tmp)/"colors.pptx", source, theme_xml=self.theme)
            return spatial.parse_pptx(path)[0]["objects"][1]

    def test_direct_black_and_logical_theme_aliases(self):
        for val, expected in [('tx1','#000000'),('bg1','#FAFAFA'),
                              ('tx2','#123456'),('bg2','#EEEEEE'),('dk1','#000000')]:
            with self.subTest(val=val):
                obj = self.parsed(f'<a:ln><a:solidFill><a:schemeClr val="{val}"/></a:solidFill></a:ln>')
                self.assertEqual(obj["colors"]["outline"], expected)
                self.assertEqual(obj["outline_status"], "color")
        for color in ['<a:srgbClr val="000000"/>','<a:prstClr val="black"/>',
                      '<a:sysClr val="windowText" lastClr="000000"/>']:
            self.assertEqual(self.parsed(f'<a:ln><a:solidFill>{color}</a:solidFill></a:ln>')["colors"]["outline"],"#000000")

    def test_lnref_placeholder_and_fixed_style_color(self):
        ref = '<a:lnRef idx="1"><a:schemeClr val="tx1"/></a:lnRef>'
        obj = self.parsed('<a:ln/>', ref)
        self.assertEqual(obj["colors"]["outline"],"#000000")
        self.assertEqual(obj["outline_width_px"],3)
        self.assertEqual(self.parsed('<a:ln><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>',ref)["colors"]["outline"],"#000000")
        fixed = self.parsed("",'<a:lnRef idx="2"><a:schemeClr val="accent1"/></a:lnRef>')
        self.assertEqual(fixed["colors"]["outline"],"#000000")
        self.assertEqual(fixed["outline_width_px"],4)
        shaded = self.parsed("",'<a:lnRef idx="4"><a:srgbClr val="808080"/></a:lnRef>')
        self.assertEqual(shaded["colors"]["outline"],"#404040")

    def test_direct_overrides_and_no_border(self):
        ref = '<a:lnRef idx="1"><a:schemeClr val="tx1"/></a:lnRef>'
        obj = self.parsed('<a:ln><a:solidFill><a:srgbClr val="FF0000"/></a:solidFill></a:ln>',ref)
        self.assertEqual(obj["colors"]["outline"],"#FF0000")
        cases = [('<a:ln><a:noFill/></a:ln>',ref),
                 ('','<a:lnRef idx="3"><a:schemeClr val="tx1"/></a:lnRef>'),
                 ('','<a:lnRef idx="0"><a:schemeClr val="tx1"/></a:lnRef>'),
                 ('',''),
                 ('<a:ln><a:solidFill><a:srgbClr val="000000"><a:alpha val="0"/></a:srgbClr></a:solidFill></a:ln>',ref)]
        for line, inherited in cases:
            with self.subTest(line=line,ref=inherited):
                obj = self.parsed(line,inherited)
                self.assertEqual(obj["colors"]["outline"],"无/透明")
                self.assertEqual(obj["outline_status"],"none")
                self.assertEqual(obj["colors"]["fill"],"#5B9BD5")

    def test_unknown_color_is_not_no_border_and_does_not_inherit(self):
        obj = self.parsed('<a:ln><a:solidFill><a:schemeClr val="unknown"/></a:solidFill></a:ln>',
                          '<a:lnRef idx="1"><a:schemeClr val="tx1"/></a:lnRef>')
        self.assertEqual(obj["colors"]["outline"],"未解析")
        self.assertEqual(obj["outline_status"],"unresolved")
        obj = self.parsed("",'<a:lnRef idx="99"><a:schemeClr val="tx1"/></a:lnRef>')
        self.assertEqual(obj["outline_status"],"unresolved")

    def test_explicit_logical_mapping_uses_workbook_rgb(self):
        import xml.etree.ElementTree as ET
        p = spatial.mapped_theme_palette({"dk1":"000000","dk2":"123456","lt1":"FFFFFF"},
                                        ET.fromstring('<clrMap tx1="dk2" bg1="dk1"/>'))
        self.assertEqual(spatial.get_color(ET.fromstring('<schemeClr val="tx1"/>'),p),"#123456")
        self.assertEqual(spatial.get_color(ET.fromstring('<schemeClr val="bg1"/>'),p),"#000000")
