"""Small OPC packages with real presentation, layout and master relationships."""
from zipfile import ZipFile

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"'
PNG = b"\x89PNG\r\n\x1a\n"
EMU = 9525


def transform(x,y,w,h,rotation=0):
    return (f'<a:xfrm rot="{rotation*60000}"><a:off x="{x*EMU}" y="{y*EMU}"/>'
            f'<a:ext cx="{w*EMU}" cy="{h*EMU}"/></a:xfrm>')


def picture(x=80,y=42,w=420,h=240):
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="2" name="图片12"/></p:nvPicPr>'
            f'<p:blipFill><a:blip r:embed="img"/></p:blipFill>'
            f'<p:spPr>{transform(x,y,w,h)}</p:spPr></p:pic>')


def shape(name="矩形14"):
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="3" name="{name}"/></p:nvSpPr>'
            f'<p:spPr>{transform(0,0,20,10)}<a:solidFill><a:schemeClr val="accent1"/></a:solidFill>'
            '<a:ln><a:solidFill><a:srgbClr val="5B9BD5"/></a:solidFill></a:ln>'
            '</p:spPr><p:txBody><a:p><a:r><a:rPr>'
            '<a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
            '</a:rPr></a:r></a:p></p:txBody></p:sp>')


def rels(*items):
    return ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + ''.join(f'<Relationship Id="{key}" Type="{R}/{kind}" Target="{target}"/>'
                      for key,kind,target in items) + '</Relationships>')


def fixture(path, first=None, second="", masters=None, images=(PNG,PNG), order=(1,2),
            theme_xml='<theme><clrScheme><accent1><srgbClr val="5B9BD5"/></accent1></clrScheme></theme>',
            backgrounds=("", ""), layouts=("", "")):
    if masters is None:
        masters = (picture(), picture(10,20,280,200))
    with ZipFile(path,"w") as z:
        ids = ''.join(f'<p:sldId id="{256+i}" r:id="s{i}"/>' for i in order)
        z.writestr("ppt/presentation.xml",f'<p:presentation {NS}><p:sldIdLst>{ids}</p:sldIdLst>'
                   '<p:sldSz cx="9144000" cy="6858000"/></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels",
                   rels(*[(f"s{i}","slide",f"slides/slide{i}.xml") for i in (1,2)]))
        z.writestr("ppt/theme/custom.xml",theme_xml)
        for i, content in enumerate((shape() if first is None else first, second),1):
            for kind, body, links in [
                ("slide",content,[("l","slideLayout",f"../slideLayouts/slideLayout{i}.xml")]),
                ("slideLayout",layouts[i-1],[("m","slideMaster",f"../slideMasters/slideMaster{i}.xml")]),
                ("slideMaster",masters[i-1],[("t","theme","../theme/custom.xml")]),
            ]:
                tag = {"slide":"sld","slideMaster":"sldMaster","slideLayout":"sldLayout"}[kind]
                bg = backgrounds[i-1] if kind=="slideMaster" else ""
                z.writestr(f"ppt/{kind}s/{kind}{i}.xml",
                           f'<p:{tag} {NS}><p:cSld name="Sheet{i}">{bg}<p:spTree>{body}</p:spTree></p:cSld></p:{tag}>')
                z.writestr(f"ppt/{kind}s/_rels/{kind}{i}.xml.rels",
                           rels(*links, ("img","image",f"../media/image{i}.png")))
            z.writestr(f"ppt/media/image{i}.png",images[i-1])
    return path
