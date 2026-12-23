from conftest import _rpy_ns


def test_chapters_without_menus_keep_their_dividers():
    items = _rpy_ns["_tl_timeline_items"]
    markers = [{"chapter_name": str(n), "end_label": "c%d" % n, "after_index": at}
               for n, at in ((1, 1), (2, 2), (3, 2), (4, 3))]
    out = items(["a", "b", "c", "d"], markers, 3)
    assert [i[1] for i in out] == [["a"], "1", ["b"], "2", "3", ["c"], "4", ["d"]]
