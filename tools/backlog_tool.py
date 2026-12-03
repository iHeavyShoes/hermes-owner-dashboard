"""Reference backlog tool for JD: park a backlog item under a "Someday" heading, and restore it.

JD's backend loads this module (path: ``JD_BACKLOG_TOOL``) and calls four functions, so you can replace it with
your own implementation as long as it keeps the same interface:

* ``before_image(text, section, first_line) -> dict``   snapshot of a block and where it sits
* ``defer_block(text, before) -> str``                   move the block under the Someday heading
* ``undefer_block(text, before) -> str``                 put it back where it was
* ``apply_file(path, action, before)``                   run one of the above on a file, writing a backup first
* ``BacklogConflict``                                    raised whenever the file no longer matches (never guess)

A *block* is a top-level ``- `` bullet plus the indented lines that follow it. The tool moves whole blocks
line for line, so ``defer`` followed by ``undefer`` gives back the original bytes (the Someday heading, once
created, stays).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SOMEDAY_HEADING = os.environ.get("JD_SOMEDAY_HEADING", "## Someday").strip() or "## Someday"
CLOSED_HEADING = "## Closed"


class BacklogConflict(Exception):
    """The file does not match the before-image. Nothing was changed."""


# ── helpers ──────────────────────────────────────────────────────────────────────────────────

def _is_heading(line: str) -> bool:
    return line.startswith("# ") or line.startswith("## ")


def _section_bounds(lines: List[str], heading: str) -> Optional[Tuple[int, int]]:
    """(index of the heading line, index of the next heading or end of file)."""
    for i, line in enumerate(lines):
        if line.rstrip() == heading.rstrip() or (_is_heading(line) and line.startswith(heading)):
            end = len(lines)
            for j in range(i + 1, len(lines)):
                if _is_heading(lines[j]):
                    end = j
                    break
            return i, end
    return None


def _block_end(lines: List[str], start: int, limit: int) -> int:
    """Exclusive end of the block that starts at ``start``: the bullet and its indented lines."""
    j = start + 1
    while j < limit and lines[j].strip() and (lines[j].startswith(" ") or lines[j].startswith("\t")):
        j += 1
    return j


def _count_blank(lines: List[str], start: int, limit: int) -> int:
    n = 0
    while start + n < limit and not lines[start + n].strip():
        n += 1
    return n


def _top_bullets(lines: List[str], lo: int, hi: int) -> List[int]:
    return [i for i in range(lo, hi) if lines[i].startswith("- ")]


def _find_block(lines: List[str], heading: str, block: List[str]) -> Tuple[int, int, int]:
    """(start, end, section_end) of exactly ``block`` under ``heading``, else BacklogConflict."""
    bounds = _section_bounds(lines, heading)
    if bounds is None:
        raise BacklogConflict("block_not_found")
    h, end = bounds
    hits = []
    for i in _top_bullets(lines, h + 1, end):
        if lines[i] == block[0] and lines[i:_block_end(lines, i, end)] == block:
            hits.append(i)
    if not hits:
        raise BacklogConflict("block_not_found")
    if len(hits) > 1:
        raise BacklogConflict("ambiguous")
    return hits[0], _block_end(lines, hits[0], end), end


# ── public interface ─────────────────────────────────────────────────────────────────────────

def before_image(text: str, section: str, first_line: str) -> Dict[str, Any]:
    """Describe the block that starts with ``first_line`` under the heading line ``section``."""
    lines = text.split("\n")
    bounds = _section_bounds(lines, section)
    if bounds is None:
        raise BacklogConflict("section_not_found")
    h, end = bounds
    starts = [i for i in _top_bullets(lines, h + 1, end) if lines[i] == first_line]
    if not starts:
        raise BacklogConflict("block_not_found")
    if len(starts) > 1:
        raise BacklogConflict("ambiguous")
    i = starts[0]
    j = _block_end(lines, i, end)
    bullets = _top_bullets(lines, h + 1, end)
    prev = [b for b in bullets if b < i]
    return {
        "section": lines[h].rstrip(),
        "block": lines[i:j],
        "anchor_prev": lines[prev[-1]] if prev else None,
        "offset": None if prev else i - h,
        "gap_before": 0,  # filled below
        "gap_after": _count_blank(lines, j, end),
    } | {"gap_before": _blank_run_before(lines, i, h + 1)}


def _blank_run_before(lines: List[str], i: int, floor: int) -> int:
    n = 0
    while i - 1 - n >= floor and not lines[i - 1 - n].strip():
        n += 1
    return n


def defer_block(text: str, before: Dict[str, Any]) -> str:
    """Move the block out of its section, to the top of the Someday section (created if missing)."""
    lines = text.split("\n")
    block = list(before["block"])
    start, end, _ = _find_block(lines, before["section"], block)
    del lines[start:end + int(before.get("gap_after", 0))]
    some = _section_bounds(lines, SOMEDAY_HEADING)
    if some is None:
        # New heading goes before the Closed section if there is one, else at the end of the file.
        closed = _section_bounds(lines, CLOSED_HEADING)
        at = closed[0] if closed else len(lines)
        while at > 0 and at == len(lines) and lines[at - 1] == "":
            at -= 1
        lines[at:at] = [SOMEDAY_HEADING, ""] + block + [""] + ([] if closed else [])
        return "\n".join(lines)
    h, send = some
    bullets = _top_bullets(lines, h + 1, send)
    if bullets:
        at = bullets[0]
    else:
        at = h + 1
        if at < send and not lines[at].strip():
            at += 1
        else:
            lines.insert(at, "")
            at += 1
            send += 1
    lines[at:at] = block + [""]
    return "\n".join(lines)


def undefer_block(text: str, before: Dict[str, Any]) -> str:
    """Take the block out of the Someday section and put it back where ``before`` says."""
    lines = text.split("\n")
    block = list(before["block"])
    start, end, send = _find_block(lines, SOMEDAY_HEADING, block)
    del lines[start:end + min(1, _count_blank(lines, end, send))]
    bounds = _section_bounds(lines, before["section"])
    if bounds is None:
        raise BacklogConflict("section_not_found")
    h, sec_end = bounds
    bullets = _top_bullets(lines, h + 1, sec_end)
    anchor = before.get("anchor_prev")
    at: Optional[int] = None
    if anchor is not None:
        for i in bullets:
            if lines[i] == anchor:
                at = _block_end(lines, i, sec_end)
                at += _count_blank(lines, at, sec_end)
                break
    if at is None:  # first in its section, or its old neighbour is gone: back on top of the section
        offset = before.get("offset") if anchor is None else None
        if isinstance(offset, int) and h + offset <= sec_end:
            at = h + offset
        elif bullets:
            at = bullets[0]
        else:
            at = sec_end
    lines[at:at] = block + [""] * int(before.get("gap_after", 1))
    return "\n".join(lines)


def apply_file(path, action: str, before: Dict[str, Any]) -> None:
    """Run ``defer`` / ``undefer`` on a file. A ``<file>.bak-<timestamp>`` copy is written first."""
    if action not in ("defer", "undefer"):
        raise ValueError(f"unknown action: {action}")
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    new = defer_block(text, before) if action == "defer" else undefer_block(text, before)
    if new == text:
        return
    backup = p.with_name(f"{p.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000:06d}")
    backup.write_text(text, encoding="utf-8")
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, p)
