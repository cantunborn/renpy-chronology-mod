## =============================================================================
## CHRONOLOGY MOD — uninstall / self-disable
## =============================================================================
## Reference implementation of the missing uninstall path. Drop this file into
## game/ alongside the rest of the mod.
##
## It runs once, on the first save load after installation:
##
##   1. restores the engine patches the mod installed at init,
##   2. removes every callback, hotkey and overlay screen it registered,
##   3. deletes its cached snapshots and per-rollback-point copies,
##   4. deletes its own data variables,
##   5. sets persistent._tl_disabled so it stays off on later launches.
##
## After that the mod is inert but its classes remain importable, which is what
## keeps saves made while it was installed loadable. Pair this with
## tombstone.rpy if the mod folder itself is going to be deleted.
##
## Manual trigger from the console (no save load needed):
##   $ _tl_uninstall()
## =============================================================================

init 999 python:

    ## Per-save state only. Helper functions are deliberately not listed:
    ## deleting them breaks any patch that is still installed, because the
    ## patched code resolves helpers as store globals at call time.
    _TL_DATA_VARS = (
        "_tl_history", "_tl_context", "_tl_node_count",
        "_tl_chapter_markers", "_tl_shadow_path", "_tl_ghost_nodes",
        "_tl_skip_ghost_ifs", "_tl_pending_var_changes",
        "_tl_menu_var_snap", "_tl_recently_changed_vars",
        "_tl_var_if_seen_keys", "_tl_modal_node", "_tl_load_slot",
        "_tl_label_jump", "_tl_chap_end_slot",
        "_tl_pending_save_index", "_tl_early_save_idx",
        "_tl_ast_ready",
    )

    def _tl_uninstall():
        """Undo every change the mod made to the running game."""

        ## Alias the engine package: a plain "import renpy.ast" here would
        ## shadow the store's renpy, and get_screen/hide_screen below would
        ## fail silently.
        import renpy as _tl_engine

        # -- engine patches -------------------------------------------------
        # Class-level monkey patches cannot be removed through a callback
        # list, so they have to be restored explicitly. The originals were
        # captured by the mod before patching.
        try:
            orig = getattr(_tl_engine.store, "_tl_orig_if_execute", None)
            if orig is not None:
                _tl_engine.ast.If.execute = orig
        except Exception:
            pass
        try:
            orig = getattr(_tl_engine.store, "_tl_route_orig_python_execute", None)
            if orig is not None:
                _tl_engine.ast.Python.execute = orig
        except Exception:
            pass

        # -- menu wrappers --------------------------------------------------
        try:
            orig = getattr(_tl_engine.store, "_tl_original_exports_menu", None)
            if orig is not None:
                _tl_engine.exports.menu = orig
        except Exception:
            pass
        try:
            orig = getattr(_tl_engine.store, "_tl_original_store_menu", None)
            if orig is not None:
                _tl_engine.store.menu = orig
        except Exception:
            pass

        # -- callbacks ------------------------------------------------------
        for attr in ("after_load_callbacks", "start_callbacks",
                     "interact_callbacks", "label_callbacks", "quit_callbacks",
                     "statement_callbacks"):
            lst = getattr(config, attr, None)
            if not lst:
                continue
            ## Assign a new list. Ren'Py may be iterating the old one, and
            ## removing from it would skip other callbacks.
            setattr(config, attr, [
                fn for fn in lst
                if getattr(fn, "__name__", "") == "_tl_uninstall_after_load"
                or not getattr(fn, "__name__", "").startswith("_tl_")
            ])

        # -- hotkeys (empty list, not deletion: screens still name the keys) -
        for key in ("chronology_toggle", "chronology_route", "tl_debug_toggle",
                    "tl_run_tests"):
            try:
                config.keymap[key] = []
            except Exception:
                pass

        # -- overlay screens ------------------------------------------------
        for scr in ("_tl_keylistener", "_tl_debug_overlay", "_tl_test_runner"):
            try:
                while scr in config.overlay_screens:
                    config.overlay_screens.remove(scr)
            except Exception:
                pass
            try:
                if renpy.get_screen(scr) is not None:
                    renpy.hide_screen(scr)
            except Exception:
                pass

        for scr in ("timeline", "tl_route", "tl_modal"):
            try:
                if renpy.get_screen(scr) is not None:
                    renpy.hide_screen(scr)
            except Exception:
                pass

    def _tl_purge_save_data():
        """Delete the mod's data from the loaded log and the store."""

        import renpy as _tl_engine

        log = getattr(_tl_engine.game, "log", None)
        if log is None:
            return

        # The snapshot cache is a mod class instance living on the rollback
        # log, so it is pickled into every save. Dropping it here is what
        # turns a 400MB log back into a few MB.
        try:
            for name in ("_tl_snapshot_cache", "_tl_snap_index"):
                log.__dict__.pop(name, None)
        except Exception:
            pass

        # Every Rollback keeps a delta of store changes. _tl_history is
        # replaced wholesale on each menu, so those deltas contain full
        # copies of the history list.
        try:
            for rb in (getattr(log, "log", None) or ()):
                for attr in ("stores", "delta_ebc"):
                    changes_map = getattr(rb, attr, None)
                    if not changes_map:
                        continue
                    for changes in changes_map.values():
                        if not isinstance(changes, dict):
                            continue
                        for key in [k for k in changes
                                    if isinstance(k, str) and k.startswith("_tl_")]:
                            del changes[key]
        except Exception:
            pass

        try:
            sd = _tl_engine.python.store_dicts.get("store", None)
            if sd is not None:
                for name in _TL_DATA_VARS:
                    try:
                        if name in sd:
                            del sd[name]
                    except Exception:
                        pass
        except Exception:
            pass

    def _tl_uninstall_after_load():
        # Order matters: restore patches first, while _tl_original_* and the
        # helper functions still exist.
        _tl_uninstall()
        _tl_purge_save_data()
        try:
            persistent._tl_disabled = True
            renpy.save_persistent()
        except Exception:
            pass

    config.after_load_callbacks.append(_tl_uninstall_after_load)

    ## Already uninstalled in a previous session? Stay off.
    try:
        if getattr(persistent, "_tl_disabled", False):
            _tl_uninstall()
    except Exception:
        pass
