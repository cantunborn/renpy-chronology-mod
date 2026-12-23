## =============================================================================
## CHRONOLOGY MOD — tl_chapter_ren.py
## Chapter metadata: loading, dedup, marker tracking, timeline rollback.
## =============================================================================

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Tuple
    import renpy  # type-check-only; injected into store namespace at runtime
    from timeline_init_ren import _tl_log  # type-check-only; injected into store namespace at runtime

"""renpy
init -2 python:
"""

import os as _tl_os_ch
import json as _tl_json_ch

def _tl_chapters_path():  # type: () -> str
    """
    chapters.json belongs to the game, not the (possibly shared) mod. In order:
      1. "Ren'Py Data" next to the game folder
      2. the game's save folder
      3. the mod folder, for installs that ship it alongside the mod
    Only a "Ren'Py Data" beside game/ counts for 1: one further up is shared
    between games, and their saves are still separated by 2.
    """
    join = _tl_os_ch.path.join
    for folder in (join(renpy.config.basedir, "Ren'Py Data"), renpy.config.savedir):
        if folder:
            path = join(folder, "chapters.json")
            if _tl_os_ch.path.isfile(path):
                return path
    return join(renpy.config.gamedir, _TL_MOD_PREFIX + "chapters.json")

def _tl_load_chapters():  # type: () -> dict
    path = _tl_chapters_path()
    try:
        with open(path, "r") as f:
            raw = _tl_json_ch.load(f)
    except Exception as e:
        _tl_log("TL chapters load failed: {}".format(e))
        return {}
    seen_labels = {}
    deduped = {}
    for ch_name, ch_label in raw.items():
        if ch_name.startswith("_"):
            continue
        if ch_label in seen_labels:
            _tl_log("TL WARNING chapters.json: label '{}' mapped to both '{}' and '{}'; '{}' wins".format(
                ch_label, seen_labels[ch_label], ch_name, seen_labels[ch_label]))
        else:
            seen_labels[ch_label] = ch_name
            deduped[ch_name] = ch_label
    _tl_log("TL chapters: loaded {} from {}".format(len(deduped), path))
    return deduped

def _tl_dedup_chapters(raw):  # type: (dict) -> dict
    """
    Deduplicates a {chapter_name: end_label} dict.
    Duplicate labels (same label mapped to multiple chapters) are silently
    dropped — first occurrence wins.
    """
    seen_labels = {}
    deduped = {}
    for ch_name, ch_label in raw.items():
        if ch_label not in seen_labels:
            seen_labels[ch_label] = ch_name
            deduped[ch_name] = ch_label
    return deduped

def _tl_chapter_marker_exists(markers, chapter, after_idx):  # type: (list, str, int) -> bool
    """
    Return True if a marker for (chapter, after_idx) already exists.
    Used to deduplicate label callbacks that fire multiple times.
    """
    return any(
        m["after_index"] == after_idx and m["chapter_name"] == chapter
        for m in markers
    )

def _tl_timeline_items(history, markers, cols):  # type: (list, list, int) -> list
    """
    Lay out the timeline as ("row", nodes) and ("divider", chapter, end_label).
    A marker's after_index is the number of choices made before the chapter
    ended; several chapters can share one if they contain no menus.
    """
    ends = {}
    for m in markers:
        at = min(m["after_index"], len(history))
        ends.setdefault(at, []).append(("divider", m["chapter_name"], m["end_label"]))

    items = list(ends.get(0, []))
    row = []
    for count, node in enumerate(history, 1):
        row.append(node)
        if len(row) == cols or count in ends or count == len(history):
            items.append(("row", list(row)))
            row = []
        items.extend(ends.get(count, []))
    return items

def _tl_rollback_timeline(history, context, markers, label, chapters):  # type: (list, list, list, str, dict) -> Tuple[list, list, list]
    """
    Roll back history/context/markers to the state they had at the chapter
    end identified by `label`. Returns (history, context, markers) sliced
    to after_index. Returns originals unchanged if label is not found.
    """
    chapter = next((ch for ch, lbl in chapters.items() if lbl == label), None)
    if not chapter:
        return history, context, markers
    marker = next((m for m in markers if m["chapter_name"] == chapter), None)
    if not marker:
        return history, context, markers
    ai = marker["after_index"]
    return (
        history[:ai],
        context[:ai],
        markers[:markers.index(marker) + 1],  # not later ends at the same ai
    )