## =============================================================================
## CHRONOLOGY MOD — permanent tombstone
## =============================================================================
## This file must live in game/ and must NOT be deleted when the mod is
## uninstalled. It is the only thing standing between "mod removed" and
## "every save made while it was installed fails to load".
##
## Why: the mod stores a TLSnapshotCache instance on renpy.game.log, and the
## log is pickled into every save. Pickle records the class by name
## (store.TLSnapshotCache). If the mod folder is gone, that name cannot be
## resolved and the load dies with:
##
##     AttributeError: Can't get attribute 'TLSnapshotCache'
##     on <renpy.python.StoreModule object>
##
## Defining the class here makes the load succeed. __setstate__ throws the
## cached payload away, and an after_load callback removes the empty object, so
## a save made after loading no longer needs this file. Saves you never re-save
## still do.
##
## =============================================================================

init -999 python:

    class TLSnapshotCache(object):
        """
        State-discarding stand-in for the mod's snapshot cache.

        An instance of this class is pickled inside every save written while
        the mod was installed. Restoring the payload would cost hundreds of MB
        of memory for a feature that no longer exists, so it is dropped.
        """

        def __init__(self):
            self.menu = dict()
            self.chapter = dict()
            self._last_roots = None

        def __setstate__(self, state):
            # Deliberately ignore `state`.
            self.menu = dict()
            self.chapter = dict()
            self._last_roots = None

        def __reduce__(self):
            return (TLSnapshotCache, ())

    class _TLTestResults(object):
        """Same idea, for the mod's test-runner result object."""

        def __setstate__(self, state):
            pass

        def __reduce__(self):
            return (_TLTestResults, ())

    ## Containers that some older mod versions may have put in saves.
    class _TlNoRollbackList(list):
        pass

    class _TlNoRollbackSet(set):
        pass

    class _TlNoSaveList(list):
        pass

    class _TlNoSaveSet(set):
        pass

    def _tl_tombstone_after_load():
        ## While the mod is installed it handles its own data.
        if hasattr(store, "_tl_get_snapshot_cache"):
            return
        ## Otherwise the empty stand-in is saved again, and the new save
        ## would still depend on this file.
        for name in ("_tl_snapshot_cache", "_tl_snap_index"):
            renpy.game.log.__dict__.pop(name, None)

    config.after_load_callbacks.append(_tl_tombstone_after_load)
