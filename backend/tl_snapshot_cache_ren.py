## =============================================================================
## CHRONOLOGY MOD — tl_snapshot_cache_ren.py
## Snapshot cache: capture, store, retrieve, and transfer game state snapshots.
## Snapshots are files in <savedir>/_tl_cache/, NOT part of the save. The
## save only carries renpy.game.log._tl_snap_index, made of builtin dicts,
## tuples and strings, so it still loads after the mod is removed:
##     {"menu": {node_index: (filename, sha256)}, "chapter": {label: (...)}}
## Files are never rewritten, so saves from different branches can't clobber
## each other. A missing file just means the jump falls back to a save slot.
##
## IMPORTANT: All cache and snap dicts must be plain builtins.dict, NOT
## RevertableDict. In Ren'Py init python blocks, {} literals are transformed
## to __renpy__dict__() which creates RevertableDict — tracked by the rollback
## system and reverted on rollback. _TL_PLAIN_DICT bypasses this.
## =============================================================================

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Optional, Any
    import renpy  # type-check-only; injected into store namespace at runtime
    from timeline_init_ren import _tl_log  # type-check-only; injected into store namespace at runtime

"""renpy
init -2 python:
"""

import builtins as _tl_builtins
_TL_PLAIN_DICT = _tl_builtins.dict

## Disk budget for all snapshot files; least recently used are deleted first.
TL_SNAPSHOT_CACHE_MAX_BYTES = 1024 * 1024 * 1024

def _tl_snap_dir():  # type: () -> str
    import os
    return os.path.join(renpy.config.savedir, "_tl_cache")

def _tl_write_snap(snap):  # type: (dict) -> tuple
    import os, zlib, hashlib, uuid
    import renpy.compat.pickle as _tl_pickle
    data = zlib.compress(_tl_pickle.dumps(snap), 1)
    folder = _tl_snap_dir()
    if not os.path.isdir(folder):
        os.makedirs(folder)
    name = uuid.uuid4().hex + ".snap"
    path = os.path.join(folder, name)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.rename(path + ".tmp", path)
    return (name, hashlib.sha256(data).hexdigest())

def _tl_read_snap(entry):  # type: (Optional[tuple]) -> Optional[dict]
    if not entry:
        return None
    import os, zlib, hashlib
    import renpy.compat.pickle as _tl_pickle
    name, digest = entry
    path = os.path.join(_tl_snap_dir(), name)
    try:
        with open(path, "rb") as f:
            data = f.read()
        ## Unpickling can run code. Only load the exact bytes this save recorded.
        if hashlib.sha256(data).hexdigest() != digest:
            _tl_log("TL snapshot: hash mismatch, ignoring {}".format(name))
            return None
        os.utime(path, None)
        return _tl_pickle.loads(zlib.decompress(data))
    except Exception as e:
        _tl_log("TL snapshot: cannot read {}: {}".format(name, e))
        return None

def _tl_prune_snaps():  # type: () -> None
    import os
    try:
        folder = _tl_snap_dir()
        files = []
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            st = os.stat(path)
            files.append((st.st_mtime, st.st_size, path))
        total = sum(f[1] for f in files)
        for _mtime, size, path in sorted(files):
            if total <= TL_SNAPSHOT_CACHE_MAX_BYTES:
                break
            os.remove(path)
            total -= size
    except Exception as e:
        _tl_log("TL snapshot: prune failed: {}".format(e))

def _tl_snap_index():  # type: () -> dict
    index = getattr(renpy.game.log, "_tl_snap_index", None)
    if index is None:
        index = _TL_PLAIN_DICT()
        index["menu"]    = _TL_PLAIN_DICT()
        index["chapter"] = _TL_PLAIN_DICT()
        renpy.game.log._tl_snap_index = index
    return index

class _TLSnapFiles(object):
    """Dict-like view of one section of the current log's index."""

    def __init__(self, section):
        self._section = section

    def _refs(self):
        return _tl_snap_index()[self._section]

    def __setitem__(self, key, snap):
        try:
            self._refs()[key] = _tl_write_snap(snap)
        except Exception as e:
            self._refs().pop(key, None)  # never leave a stale entry behind
            _tl_log("TL snapshot: write failed key={}: {}".format(key, e))

    def get(self, key, default=None):
        snap = _tl_read_snap(self._refs().get(key))
        return default if snap is None else snap

    def __getitem__(self, key):
        snap = self.get(key)
        if snap is None:
            raise KeyError(key)
        return snap

    def __contains__(self, key):
        return key in self._refs()

    def __len__(self):
        return len(self._refs())

    def __iter__(self):
        return iter(list(self._refs()))

    def keys(self):
        return list(self._refs())

    def values(self):
        return [snap for snap in (self.get(k) for k in self.keys()) if snap is not None]

    def items(self):
        for key in self.keys():
            snap = self.get(key)
            if snap is not None:
                yield key, snap

    def pop(self, key, default=None):
        snap = self.get(key, default)
        self._refs().pop(key, None)
        return snap

    def clear(self):
        self._refs().clear()

    def update(self, other):
        for key in other:
            self[key] = other[key]

    def copy(self):
        out = _TL_PLAIN_DICT()
        for key in self.keys():
            snap = self.get(key)
            if snap is not None:
                out[key] = snap
        return out

def _tl_values_equal(a, b):  # type: (Any, Any) -> bool
    """
    Generic "is this the same content" check for any value, used to decide
    whether _freeze_roots can reuse a prior frozen copy. Plain == is not
    enough on its own: it's correct for dict/list/etc, but custom classes
    without their own __eq__ fall back to identity, which would always be
    False between a live value and its previously frozen (deep-copied)
    counterpart — permanently defeating reuse for those objects. Comparing
    pickled bytes works uniformly across every value type, no per-type
    special-casing required.
    """
    if a is b:
        return True
    import pickle as _tl_std_pickle
    try:
        return _tl_std_pickle.dumps(a) == _tl_std_pickle.dumps(b)
    except Exception:
        return False

class TLSnapshotCache(object):
    """
    Captures snapshots and reads/writes them through the file cache. One
    instance per process, never attached to the log, so never saved.

    The name must stay: saves from older versions contain a pickled instance,
    which _tl_init_snapshot_cache converts to files.
    """

    def __init__(self):
        self._last_roots = None

    @property
    def menu(self):
        return _TLSnapFiles("menu")

    @property
    def chapter(self):
        return _TLSnapFiles("chapter")

    def _freeze_roots(self, live_roots):
        """
        For each key in live_roots: reuse the previously frozen reference
        if the value is unchanged since the last capture (per
        _tl_values_equal), otherwise deep-copy it fresh. The frozen result
        never aliases a live store object — every value handed back here
        is either a reused prior frozen copy or a fresh deep copy.
        """
        import copy as _copy
        frozen = _TL_PLAIN_DICT()
        prev   = self._last_roots or _TL_PLAIN_DICT()
        for key, value in live_roots.items():
            if key in prev and _tl_values_equal(value, prev[key]):
                frozen[key] = prev[key]
            else:
                frozen[key] = _copy.deepcopy(value)
        self._last_roots = frozen
        return frozen

    def capture(self):
        """
        Capture full game state as a snapshot dict
        {"roots": ..., "ctx": ..., "rollback_limit": ...}.

        ctx comes from renpy.game.context().rollback_copy() — the same
        copy Ren'Py's own rollback machinery relies on, which already
        guarantees an independent Context object with interacting forced
        False. It is then pickled to bytes (via renpy.compat.pickle, the
        same wrapper renpy/loadsave.py itself uses) rather than stored
        live: rollback_copy() shallow-copies scene_lists, aliasing
        ScreenDisplayable objects between the live context and every
        cached snapshot — pickling snapshots the whole object graph by
        value instead, closing that hole uniformly rather than auditing
        each shared sub-object individually. Snapshot files outlive
        Ren'Py/Python version bumps, which renpy.compat.pickle handles.

        roots comes from renpy.game.log.get_roots(), passed through
        _freeze_roots so unchanged values are shared with the cache's
        existing frozen pool rather than re-copied.

        rollback_limit is the live log's value at this exact point in
        time — capturing it lets a later jump to this snapshot reproduce
        "made a save right here, then loaded it" instead of resetting the
        player's rollback allowance.

        In compiled .rpyc files ctx.current is a (filename, serial,
        linenumber) tuple that has_label() cannot resolve. Patched to the
        enclosing label before returning so RollbackLog.rollback() stops
        correctly at our synthetic entry.
        """
        renpy.game.log.complete(False)  # flush pending store deltas into the log
        ctx = renpy.game.context().rollback_copy()

        # patch ctx.current for compiled .rpyc files where the label is a tuple
        ctx_cur = getattr(ctx, "current", None)
        if ctx_cur is not None and not renpy.game.script.has_label(ctx_cur):
            if isinstance(ctx_cur, tuple) and len(ctx_cur) >= 3:
                target_file, target_line = ctx_cur[0], ctx_cur[2]
                best_label, best_line = None, -1
                for lname, lnode in renpy.game.script.namemap.items():
                    if (isinstance(lname, str)
                            and type(lnode).__name__ == "Label"
                            and getattr(lnode, "filename", None) == target_file
                            and getattr(lnode, "linenumber", -1) <= target_line
                            and lnode.linenumber > best_line):
                        best_line = lnode.linenumber
                        best_label = lname
                if best_label:
                    ctx.current = best_label
                    _tl_log("TL snapshot: patched current {} → {}".format(ctx_cur, best_label))
                else:
                    _tl_log("TL snapshot: WARNING no enclosing label for {}".format(ctx_cur))

        live_roots     = renpy.game.log.get_roots()
        frozen_roots   = self._freeze_roots(live_roots)
        rollback_limit = renpy.game.log.rollback_limit

        import renpy.compat.pickle as _tl_pickle

        snap = _TL_PLAIN_DICT()
        snap["roots"]          = frozen_roots
        snap["ctx"]            = _tl_pickle.dumps(ctx)
        snap["rollback_limit"] = rollback_limit
        return snap

    def cache_menu(self, node_index, snap):
        """Write snap to self.menu[node_index]. Called after history append."""
        self.menu[node_index] = snap
        _tl_prune_snaps()
        _tl_log("TL snapshot: cached idx={} cache_menu_total={}".format(
            node_index, len(self.menu)))

    def cache_chapter(self, label_name, snap):
        """Write snap to self.chapter[label_name]."""
        self.chapter[label_name] = snap
        _tl_prune_snaps()
        _tl_log("TL snapshot: chapter cached label={} cache_chapter_total={}".format(
            label_name, len(self.chapter)))

    def get_menu(self, node_index):
        """Return self.menu.get(node_index) or None."""
        return self.menu.get(node_index)

    def get_chapter(self, label_name):
        """Return self.chapter.get(label_name) or None."""
        return self.chapter.get(label_name)

def _tl_make_cache():  # type: () -> TLSnapshotCache
    return TLSnapshotCache()

def _tl_get_snapshot_cache():  # type: () -> TLSnapshotCache
    cache = getattr(renpy.game, "_tl_snapshot_files", None)
    if not isinstance(cache, TLSnapshotCache):
        cache = renpy.game._tl_snapshot_files = _tl_make_cache()
    return cache

def _tl_init_snapshot_cache():  # type: () -> None
    """
    Called by _tl_on_load. Moves a cache embedded by an older version out to
    files, so the next save is small and no longer depends on the mod.
    """
    old = getattr(renpy.game.log, "_tl_snapshot_cache", None)
    if old is None:
        return
    cache = _tl_get_snapshot_cache()
    for section in ("menu", "chapter"):
        ## Read __dict__ directly: menu/chapter are now properties.
        for key, snap in old.__dict__.get(section, {}).items():
            getattr(cache, section)[key] = snap
    del renpy.game.log._tl_snapshot_cache
    _tl_prune_snaps()
    _tl_log("TL snapshot: migrated embedded cache to files")

def _tl_capture_snapshot():  # type: () -> dict
    return _tl_get_snapshot_cache().capture()

def _tl_cache_menu_snapshot(node_index, snap):  # type: (int, dict) -> None
    _tl_get_snapshot_cache().cache_menu(node_index, snap)

def _tl_cache_chapter_snapshot(label_name, snap):  # type: (str, dict) -> None
    _tl_get_snapshot_cache().cache_chapter(label_name, snap)

def _tl_get_menu_snapshot(node_index):  # type: (int) -> Optional[dict]
    return _tl_get_snapshot_cache().get_menu(node_index)

def _tl_get_chapter_snapshot(label_name):  # type: (str) -> Optional[dict]
    return _tl_get_snapshot_cache().get_chapter(label_name)

def _tl_transfer_snapshot_cache(new_log):  # type: (Any) -> None
    """Carry the index over to the log that replaces renpy.game.log."""
    new_log._tl_snap_index = _tl_snap_index()

def _tl_build_and_unfreeze(roots, ctx, log_prefix, rollback_limit):  # type: (dict, Any, str, int) -> None
    """
    Shared tail end of both the live and legacy unfreeze paths: build a
    single-entry RollbackLog at (roots, ctx) and call unfreeze(). Never returns.

    rollback_limit is set to the value captured at snapshot time (what a real
    save made at that point would have carried). RollbackLog.rollback() — called
    from inside unfreeze() — decrements it by 1 while consuming the synthetic
    entry, exactly as a real load costs -1 against the save's own rollback_limit.
    So passing the captured value straight through (no extra offset) costs the
    same -1 a real load costs against the save's own rollback_limit, matching a
    real save-then-load rather than resetting the allowance.
    """
    try:
        import renpy.rollback as rb_mod
    except ImportError:
        import renpy.python as rb_mod

    ctx.interacting = False

    # Build synthetic RollbackLog with one entry at the target context.
    # Rollback() __init__ reads renpy.game.log — construct BEFORE unfreeze replaces it.
    # stores={} and objects=[] means no state changes on rollback; roots handles that.
    # not_greedy=True stops the greedy pass immediately at this entry.
    new_log             = rb_mod.RollbackLog()
    rb                  = rb_mod.Rollback()
    rb.context          = ctx
    rb.stores           = {}
    rb.objects          = []
    rb.checkpoint       = True
    rb.hard_checkpoint  = True
    rb.purged           = False
    rb.retain_after_load = False
    rb.random           = []
    rb.forward          = None
    if hasattr(rb, "not_greedy"):
        rb.not_greedy = True
    new_log.log            = [rb]
    ## A real loaded log has current set; some older rollback() code needs it.
    new_log.current        = rb
    new_log.rollback_limit = rollback_limit

    _tl_transfer_snapshot_cache(new_log)

    _tl_log("{}: ctx={} roots_keys={}".format(
        log_prefix, getattr(ctx, "current", "?"), len(roots)))

    ## Never returns — execution resumes via _after_load label.
    new_log.unfreeze(roots, label="_after_load")

def _tl_unfreeze_legacy(snap):  # type: (dict) -> None
    """
    Legacy path: consumes a snap in the pre-blob {"roots": ..., "context": ...}
    shape — the only legacy shape that ever shipped to players. Kept for
    snapshots cached inside saves made under an older mod version and not
    yet re-captured under the current code — every menu revisit naturally
    replaces the cache entry with the current shape, so this path only
    ever serves stale, not-yet-revisited nodes. Never returns.

    deepcopy roots and ctx so Ren'Py's post-unfreeze mutations don't corrupt the
    stored snapshot. Ren'Py's real unfreeze() aliases roots values directly into
    store_dicts (store[name] = value, no copy) — without this, any store var
    mutated in place after this jump (dict[key]=x, list.append) would silently
    corrupt this cached snapshot for every future jump to the same node.

    A deepcopy failure is not caught here: the snapshot either successfully
    deep-copies or the unfreeze fails outright — never falls back to handing
    out the original live/aliased reference (the exact bug fixed for the
    capture path in commit 5327730; this closes the matching hole on read).

    These pre-upgrade snaps never captured a historical rollback_limit, so there
    is no "value at that point in time" to reproduce. Fall back to the engine's
    configured ceiling (config.hard_rollback_limit) — never worse than the old
    hardcoded 1, and self-corrects to the real captured value the next time this
    node's snapshot is recaptured under the current format.
    """
    import copy as _copy
    roots = _copy.deepcopy(snap["roots"])
    ctx   = _copy.deepcopy(snap["context"])

    fallback_rollback_limit = getattr(renpy.config, "hard_rollback_limit", 1) or 1
    _tl_build_and_unfreeze(roots, ctx, "TL unfreeze legacy", fallback_rollback_limit)

def _tl_unfreeze_from_snapshot(snap):  # type: (dict) -> None
    """
    Dispatch on shape and unfreeze. Never returns. Caller is responsible for
    writing the recovery save and staging persistent vars before calling this.

    - {"roots": ..., "ctx": ..., "rollback_limit": ...} (current format): the
        snapshot's roots are deep-copied fresh before being handed to
        Ren'Py's real unfreeze() — without this, the cache's own frozen
        objects (which may be shared by other cached snapshots) would get
        mutated in place by later gameplay, corrupting every snapshot that
        shares them. ctx is a pickled bytes blob (see capture()) — unpickling
        it always produces a fresh, independent object graph, so no
        additional deepcopy is needed on this path.
    - {"roots": ..., "context": ...} (pre-blob legacy format, still present
        inside saves that haven't had every cached node re-visited yet):
        routed to _tl_unfreeze_legacy, unchanged from the original
        deepcopy-based behavior.
    """
    if "context" in snap:
        _tl_unfreeze_legacy(snap)
        return

    import copy as _copy
    import renpy.compat.pickle as _tl_pickle
    roots          = _copy.deepcopy(snap["roots"])
    ctx            = _tl_pickle.loads(snap["ctx"])
    rollback_limit = snap["rollback_limit"]

    _tl_build_and_unfreeze(roots, ctx, "TL unfreeze", rollback_limit)