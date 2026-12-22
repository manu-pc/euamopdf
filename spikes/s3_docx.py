"""PDF→DOCX y vuelta a PDF para comparar a ojo y por texto."""
import pathlib, subprocess, time, difflib, pymupdf, docx, logging
from pdf2docx import Converter
logging.disable(logging.CRITICAL)
out = pathlib.Path(__file__).parent / "out"
t = time.time(); c = Converter(str(out/"origen.pdf")); c.convert(str(out/"conv.docx")); c.close(); t = time.time()-t
subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", out, out/"conv.docx"], check=True, capture_output=True)
a, b = pymupdf.open(out/"origen.pdf"), pymupdf.open(out/"conv.pdf")
w = lambda d: " ".join(p.get_text() for p in d).split()
d = docx.Document(out/"conv.docx")
print(f"{t:.1f}s; páginas {len(a)}->{len(b)}; similitud palabras {difflib.SequenceMatcher(None, w(a), w(b), autojunk=False).ratio():.3f}; tablas {len(d.tables)}; imágenes {len(d.inline_shapes)}; estilos {({p.style.name for p in d.paragraphs})}")
for n, x in (("orig", a), ("conv", b)):
    for i in range(min(2, len(x))): x[i].get_pixmap(dpi=60).save(out/f"{n}{i}.png")
