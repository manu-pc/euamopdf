"""Formulario con la estructura habitual de los de Acrobat: nombres jerárquicos,
grupo de opciones con estados distintos y campos de texto sin apariencia previa."""
import pikepdf
from pikepdf import Array, Dictionary, Name, String


def make_form(path, rotate=0):
    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica,
                                        Encoding=Name.WinAnsiEncoding))
    zadb = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.ZapfDingbats))
    page = pdf.add_blank_page(page_size=(595, 842))
    if rotate:
        page.Rotate = rotate
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    labels = [("Nombre", 760), ("Notas", 720), ("Acepto", 620), ("Turno", 580), ("Curso", 540), ("Centro", 500), ("Codigo", 460)]
    page.Contents = pdf.make_stream("\n".join(
        f"BT /F1 11 Tf 60 {y} Td ({t}) Tj ET 0.6 G {'150 %d 250 20 re S' % (y - 6)}" for t, y in labels).encode())
    fields, annots = [], []

    def look(w, h, mark):
        body = f"q BT /ZaDb {h} Tf 2 2 Td ({mark}) Tj ET Q" if mark else ""
        s = pdf.make_stream(f"0 G 0.5 0.5 {w - 1} {h - 1} re S {body}".encode())
        s.Type, s.Subtype, s.BBox = Name.XObject, Name.Form, Array([0, 0, w, h])
        s.Resources = Dictionary(Font=Dictionary(ZaDb=zadb))
        return s

    def widget(rect, **k):
        w = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, F=4, Rect=Array(rect), P=page.obj, **k))
        annots.append(w)
        return w
    da = String("/Helv 11 Tf 0 g")
    group = pdf.make_indirect(Dictionary(T=String("datos")))
    group.Kids = Array([
        widget([150, 754, 400, 774], FT=Name.Tx, T=String("nombre"), DA=da, Parent=group),
        widget([150, 660, 400, 734], FT=Name.Tx, T=String("notas"), DA=da, Ff=4096, Parent=group)])
    fields.append(group)
    fields.append(widget([150, 616, 166, 632], FT=Name.Btn, T=String("acepto"), V=Name.Off, AS=Name.Off,
                         AP=Dictionary(N=Dictionary({"/Sí": look(16, 16, "4"), "/Off": look(16, 16, "")}))))
    radio = pdf.make_indirect(Dictionary(FT=Name.Btn, T=String("turno"), Ff=49152, V=Name.Off))
    radio.Kids = Array([
        widget([150 + 80 * i, 576, 166 + 80 * i, 592], AS=Name.Off, Parent=radio,
               AP=Dictionary(N=Dictionary({f"/{v}": look(16, 16, "l"), "/Off": look(16, 16, "")})))
        for i, v in enumerate(("manana", "tarde", "noche"))])
    fields.append(radio)
    fields.append(widget([150, 534, 400, 554], FT=Name.Ch, T=String("curso"), DA=da, Ff=131072,
                         Opt=Array([Array([String("1"), String("Primero")]), Array([String("2"), String("Segundo")])])))
    fields.append(widget([150, 494, 400, 514], FT=Name.Ch, T=String("centro"), DA=da, Ff=131072 + 262144,
                         Opt=Array([String("ETSE"), String("Otro")])))
    fields.append(widget([150, 454, 400, 474], FT=Name.Tx, T=String("codigo"), DA=da, MaxLen=5, Ff=1 << 24))
    page.Annots = Array(annots)
    pdf.Root.AcroForm = pdf.make_indirect(Dictionary(
        Fields=Array(fields), DA=da, DR=Dictionary(Font=Dictionary(Helv=font, ZaDb=zadb))))
    pdf.save(path)
    return str(path)
