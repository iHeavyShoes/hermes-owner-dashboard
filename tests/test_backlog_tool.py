"""tools/backlog_tool.py: defer / undefer round-trips. Pure text tests on temp copies; no private files needed."""
import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_path = HERE.parent / "tools" / "backlog_tool.py"
_spec = importlib.util.spec_from_file_location("bt_under_test", _path)
bt = importlib.util.module_from_spec(_spec)
sys.modules["bt_under_test"] = bt
_spec.loader.exec_module(bt)

SEC = "## Active"
DOC = """# BACKLOG

## Active

- **One** **Why:** a. **What to do:** b. (about 5 minutes)

- **Two** **Why:** c. **What to do:** d. (about 10 minutes)
  - sub item
  - another sub item

- **Three** free text

## Unsorted
- (closed 30 Oct: something.)

## Someday

## Closed

- **Old — closed** (closed 2026-11-01 — reason)

## Notes
End
"""


def lines_of(text):
    return text.split("\n")


def before(text, title_prefix):
    first = next(l for l in lines_of(text) if l.startswith("- **" + title_prefix))
    return bt.before_image(text, SEC, first)


@pytest.mark.parametrize("title", ["One", "Two", "Three"])
def test_defer_then_undefer_is_byte_identical(title):
    b = before(DOC, title)
    deferred = bt.defer_block(DOC, b)
    assert deferred != DOC
    assert bt.undefer_block(deferred, b) == DOC


def test_defer_moves_the_whole_block_under_someday():
    b = before(DOC, "Two")
    out = bt.defer_block(DOC, b)
    ls = lines_of(out)
    i_some, i_closed = ls.index(bt.SOMEDAY_HEADING), ls.index("## Closed")
    assert i_some < i_closed
    seg = "\n".join(ls[i_some:i_closed])
    assert "- **Two**" in seg and "  - sub item" in seg and "  - another sub item" in seg   # sub-items travel
    work = "\n".join(ls[ls.index(SEC):ls.index("## Unsorted")])
    assert "Two" not in work and "One" in work and "Three" in work
    # nothing else changed: every other line is still there, in order
    def rest(ls_):
        return [l for l in ls_ if l.strip() and l != bt.SOMEDAY_HEADING and "Two" not in l
                and "sub item" not in l and "Why:** c" not in l]
    assert rest(ls) == rest(lines_of(DOC))


def test_defer_into_existing_heading_goes_on_top_and_roundtrips():
    b1 = before(DOC, "One")
    once = bt.defer_block(DOC, b1)
    b3 = before(once, "Three")
    twice = bt.defer_block(once, b3)
    ls = lines_of(twice)
    sd = ls[ls.index(bt.SOMEDAY_HEADING):ls.index("## Closed")]
    assert [l for l in sd if l.startswith("- ")][0].startswith("- **Three**")
    back = bt.undefer_block(twice, b3)
    assert back == once
    assert bt.undefer_block(back, b1) == DOC


def test_undefer_restores_position_or_falls_back_to_the_top():
    b = before(DOC, "Two")                         # anchor_prev = One
    out = bt.defer_block(DOC, b)
    out2 = bt.defer_block(out, before(out, "One"))  # the anchor is gone too
    back = bt.undefer_block(out2, b)
    work = [l for l in lines_of(back)[lines_of(back).index(SEC):lines_of(back).index("## Unsorted")] if l.startswith("- ")]
    assert work[0].startswith("- **Two**")          # its old neighbour moved away: back on top of the section
    assert any(l.startswith("- **Three**") for l in work)


def test_conflicts_never_guess():
    b = before(DOC, "One")
    with pytest.raises(bt.BacklogConflict):
        bt.defer_block(DOC.replace("**Why:** a.", "**Why:** changed."), b)    # changed since the before image
    with pytest.raises(bt.BacklogConflict):
        bt.undefer_block(DOC, b)                                               # not under Someday
    dup = DOC.replace("- **Three** free text", "- **Three** free text\n\n- **Three** free text")
    with pytest.raises(bt.BacklogConflict) as e:
        before(dup, "Three")
    assert "ambiguous" in str(e.value)


def test_heading_is_created_when_missing_and_stays_after_undefer():
    doc = DOC.replace("## Someday\n\n", "")
    b = before(doc, "One")
    out = bt.defer_block(doc, b)
    ls = lines_of(out)
    assert ls.index(bt.SOMEDAY_HEADING) < ls.index("## Closed")
    back = bt.undefer_block(out, b)
    assert back.replace("## Someday\n\n", "") == doc      # only the (now empty) heading remains


def test_no_closed_section_heading_goes_to_end():
    doc = DOC.split("## Someday")[0].rstrip("\n") + "\n"
    b = before(doc, "One")
    out = bt.defer_block(doc, b)
    assert out.rstrip("\n").endswith("- **One** **Why:** a. **What to do:** b. (about 5 minutes)")
    assert bt.SOMEDAY_HEADING in out


def test_apply_file_writes_a_backup_first(tmp_path):
    f = tmp_path / "BACKLOG.md"
    f.write_text(DOC, encoding="utf-8")
    b = before(DOC, "Two")
    bt.apply_file(f, "defer", b)
    assert bt.SOMEDAY_HEADING in f.read_text(encoding="utf-8")
    baks = list(tmp_path.glob("BACKLOG.md.bak-*"))
    assert baks and baks[0].read_text(encoding="utf-8") == DOC
    with pytest.raises(bt.BacklogConflict):            # already moved: conflict, file untouched
        bt.apply_file(f, "defer", b)
    bt.apply_file(f, "undefer", b)
    assert f.read_text(encoding="utf-8") == DOC
    with pytest.raises(ValueError):
        bt.apply_file(f, "explode", b)
