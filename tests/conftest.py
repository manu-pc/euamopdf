import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest


@pytest.fixture
def make_pdf(tmp_path):
    def make(name, n, toc=None, size=(595, 842), **save):
        doc = pymupdf.open()
        for i in range(n):
            doc.new_page(width=size[0], height=size[1]).insert_text((72, 100), f"{name}-pag{i + 1}.")
        if toc:
            doc.set_toc(toc)
        path = tmp_path / f"{name}.pdf"
        doc.save(path, **save)
        return str(path)
    return make
