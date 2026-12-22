import pytest

from euamopdf.core.marks import HeaderFooter, Marks, Watermark, resolve_all, roman
from euamopdf.core.document import Document, PageRef, every_n, parse_ranges


def doc(n=6):
    return Document(PageRef(1, i, (100, 200)) for i in range(n))


def order(d):
    return [p.index for p in d.pages]


@pytest.mark.parametrize("rows,at,expected,selected", [
    ([0], 3, [1, 2, 0, 3, 4, 5], [2]),
    ([4], 0, [4, 0, 1, 2, 3, 5], [0]),
    ([1, 4], 3, [0, 2, 1, 4, 3, 5], [2, 3]),
    ([2], 2, [0, 1, 2, 3, 4, 5], [2]),
    ([2], 3, [0, 1, 2, 3, 4, 5], [2]),
    ([0, 5], 6, [1, 2, 3, 4, 0, 5], [4, 5]),
])
def test_move(rows, at, expected, selected):
    d = doc()
    assert d.move(rows, at) == selected
    assert order(d) == expected


def test_undo_redo_and_dirty():
    d = doc(3)
    d.delete([1])
    d.rotate([0], -90)
    assert d.dirty and d.pages[0].rotation == 270 and d.pages[0].view_size == (200, 100)
    d.undo(); d.undo()
    assert order(d) == [0, 1, 2] and not d.dirty and d.undo_label is None
    d.redo()
    assert order(d) == [0, 2]
    d.duplicate([0])
    assert order(d) == [0, 0, 2] and d.redo_label is None


def test_noop_is_not_recorded():
    d = doc()
    d.move([2], 2)
    assert d.undo_label is None


def test_delete_everything():
    d = doc(2)
    assert d.delete([0, 1]) == []
    d.undo()
    assert len(d.pages) == 2


def test_ranges():
    assert parse_ranges("1-3, 5, 8-", 9) == [[0, 1, 2], [4], [7, 8]]
    assert parse_ranges("-2", 9) == [[0, 1]]
    for bad in ("", "0", "3-1", "10", "a", "1-x", "-", "1--3"):
        with pytest.raises(ValueError):
            parse_ranges(bad, 9)
    assert every_n(5, 2) == [[0, 1], [2, 3], [4]]


def test_numbers_follow_order_and_undo():
    d = doc(4)
    d.set_header(HeaderFooter(("", "", "", "", "{n}/{total}", ""), style="i", start=3, skip=1))
    shown = [[m[1] for m in d.page_marks(i)] for i in range(4)]
    assert shown == [[], ["iii/v"], ["iv/v"], ["v/v"]]
    d.set_watermark(Watermark("X"))
    d.undo(); d.undo()
    assert d.marks == Marks() and not d.dirty
    assert resolve_all(Marks(), 2) == [(), ()]
    assert [roman(n) for n in (4, 9, 14, 1999)] == ["IV", "IX", "XIV", "MCMXCIX"]
