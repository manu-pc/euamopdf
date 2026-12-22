"""Reutiliza la fuente incrustada reconstruyendo su cmap (unicode->glifo) desde el texto de la página;
si faltan letras, usa la misma familia instalada en el sistema (fontconfig)."""
import pathlib, io, subprocess, pymupdf
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
out = pathlib.Path(__file__).parent / "out"
def embedded(doc, page, name):
    short = name.split("+")[-1]
    xref = next(f[0] for f in page.get_fonts() if f[3].split("+")[-1] == short)
    m = {ch[0]: ch[1] for p in doc for s in p.get_texttrace() if s["font"].split("+")[-1] == short for ch in s["chars"] if ch[1] > 0}
    tt = TTFont(io.BytesIO(doc.extract_font(xref)[3])); order = tt.getGlyphOrder()
    st = CmapSubtable.newSubtable(4); st.platformID, st.platEncID, st.language = 3, 1, 0
    st.cmap = {u: order[g] for u, g in m.items() if g < len(order) and u < 65536}
    tt["cmap"] = newTable("cmap"); tt["cmap"].tableVersion = 0; tt["cmap"].tables = [st]
    b = io.BytesIO(); tt.save(b); return pymupdf.Font(fontbuffer=b.getvalue()), set(st.cmap)
def edit(old, new, name):
    doc = pymupdf.open(out/"origen.pdf"); page = doc[0]
    s = next(s for b in page.get_text("dict")["blocks"] for l in b.get("lines", []) for s in l["spans"] if old in s["text"])
    text = s["text"].replace(old, new); font, have = embedded(doc, page, s["font"]); miss = {c for c in text if ord(c) not in have}
    if miss:
        path, fam = subprocess.run(["fc-match", "-f", "%{file}|%{family}", s["font"].split("+")[-1]], capture_output=True, text=True).stdout.split("|")
        font = pymupdf.Font(fontfile=path); print("faltan", miss, "->", fam)
    else: print("fuente incrustada reutilizada")
    page.add_redact_annot(pymupdf.Rect(s["bbox"]) + (0, 1, 0, -1)); page.apply_redactions(images=0, graphics=0)
    tw = pymupdf.TextWriter(page.rect); tw.append(s["origin"], text, font=font, fontsize=s["size"]); tw.write_text(page)
    doc.subset_fonts(); f = out/f"edit_{name}.pdf"; doc.ez_save(f); d = pymupdf.open(f)
    print("  viejo:", old in d[0].get_text(), "nuevo:", new in d[0].get_text())
    r = pymupdf.Rect(s["bbox"]); d[0].get_pixmap(dpi=130, clip=(60, r.y0-60, 540, r.y1+40)).save(out/f"edit_{name}.png")
edit("1250", "2015", "ok"); edit("1250 euros", "9876 WŽK€", "nuevas")
