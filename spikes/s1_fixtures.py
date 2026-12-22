"""Genera PDF de prueba realistas (LibreOffice, fuentes subset) y uno de 500 páginas."""
import subprocess, pathlib, docx, pymupdf
from docx.shared import Cm
from docx.oxml.ns import qn
from PIL import Image, ImageDraw
out = pathlib.Path(__file__).parent / "out"; out.mkdir(exist_ok=True)
im = Image.new("RGB", (600, 300), "#cfe3ff"); ImageDraw.Draw(im).ellipse((150, 40, 450, 260), fill="#d0451b"); im.save(out/"img.png")
LOREM = ("La conversión de documentos exige conservar el orden de lectura, los acentos y la "
         "maquetación. Este párrafo sirve para comprobar que el texto corrido se recupera bien. ") * 3
d = docx.Document()
d.add_heading("Informe de prueba", 0); d.add_heading("Introducción", 1)
d.add_paragraph(LOREM); d.add_paragraph("El importe total asciende a 1250 euros.")
for t in ("Primer punto", "Segundo punto"): d.add_paragraph(t, style="List Bullet")
t = d.add_table(rows=4, cols=3, style="Table Grid")
for r in range(4):
    for c in range(3): t.cell(r, c).text = f"Celda {r+1}.{c+1}"
d.add_picture(str(out/"img.png"), width=Cm(8))
s = d.add_section(); cols = s._sectPr.find(qn("w:cols")); cols.set(qn("w:num"), "2")
d.add_heading("Dos columnas", 1)
for _ in range(6): d.add_paragraph(LOREM)
d.save(out/"origen.docx")
subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", out, out/"origen.docx"], check=True, capture_output=True)
big = pymupdf.open(); src = pymupdf.open(out/"origen.pdf")
while len(big) < 500: big.insert_pdf(src)
for i, p in enumerate(big): p.insert_text((30, 30), f"p{i+1}")
big.ez_save(out/"grande.pdf")
print("origen:", len(src), "pág; grande:", len(big), "pág", (out/"grande.pdf").stat().st_size//1024, "KB")
