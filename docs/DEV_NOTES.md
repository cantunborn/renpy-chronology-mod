# Developer Notes

Function-level reference for the Chronology mod codebase. For the architecture overview and subsystem relationships, see [CODE_FLOW.md](CODE_FLOW.md).

---

## Backend Modules (`backend/`)

All backend files run at `init -2 python:` — before the top-level hooks.

---

### `backend/tl_ast_utils_ren.py`

Shared AST utilities used by multiple backend files. Loads first (alphabetical sort guarantees `tl_ast_utils` < all other `tl_[c-z]*.rpy` files at `init -2`).

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_ast_literal_value` | `(node) → str or None` | Returns the string value of an AST literal node. Handles `Constant` (Py 3.8+), `Str`, `Num` (Py 2/3), and `True`/`False` `Name` nodes. Single canonical location for Python 2/3 literal compat — replaces scattered `isinstance(Constant/Str/Num)` chains in callers. |
| `_tl_extract_compare_literals` | `(cond_str) → list[str]` | Parse a condition string and return all comparator literal values from `Compare` nodes. Works across all comparison operators. Returns `[]` on parse error or if no `Compare` nodes found. |
| `_tl_walk_ast_blocks` | `(nodes, visitor_fn, initial_state=None) → None` | Walk all `Label` node blocks from game scripts, calling `visitor_fn(node, state, current_label) → new_state` once per unique visited node. State is threaded sequentially through each block; child blocks (If entries, Menu option blocks) inherit the state at the branch point — mutations inside a branch do not affect the parent flow. Stateless visitors pass `return state` unchanged. Filters to game scripts only (excludes `renpy/` internals and mod files). Recurses into `If.entries` and `Menu.items` blocks. Uses an object-id visited set to prevent cycles. |
| `_tl_strip_renpy_tags` | `(s) → str` | Strips `{tag}` markup from a string, leaving inner text. Used by ghost logic and route tracker for display-safe var values and condition labels. |
| `_tl_prettify_var` | `(name) → str` | Converts a snake_case variable name to a readable label. Strips common prefixes (`mc_`, `flag_`, `is_`, `has_`, `ch_`), splits on `_`, and title-cases each word. Example: `mc_affection_bonus` → `Affection Bonus`. |

---

### `backend/tl_snapshot_cache_ren.py`

Snapshot capture, cache management, and restore. All cache and snap dicts are plain `builtins.dict` (not `RevertableDict`) so RenPy's rollback system cannot revert them.

**Cache location and design:** a `TLSnapshotCache` instance lives at `renpy.game.log._tl_snapshot_cache`, with `.menu` (`{node_index: snap}`) and `.chapter` (`{label_name: snap}`) attributes — not subscriptable on the cache object itself. Stored on the log object so it is outside `store` and never in `get_roots()`, eliminating recursive save-file cycles.

The cache is a **reference-sharing / persistent-data-structure** design: it owns exactly one frozen (deep-copied-once) reference for every distinct mutable value ever captured. `_freeze_roots(live_roots)` diffs each live value against the value frozen in the previous capture (`self._last_roots`) via `_tl_values_equal(a, b)` — a single generic comparator (`a is b` fast path, else `pickle.dumps(a) == pickle.dumps(b)`) applied uniformly to every value type, with no assumptions about which game vars do or don't mutate. Unchanged values reuse the prior frozen reference; changed or new values get a fresh `copy.deepcopy`. Because unchanged values across many cached menus end up pointing at the same object, Ren'Py's own single combined save pickle dedupes them for free via its normal memo table when the whole `renpy.game.log` (cache included) is serialized in one `pickle.dump()` call — restoring the memoization the earlier blob/zdict approach had accidentally broken (see changelog).

**Class methods:**

| Method | Signature | Description |
|--------|-----------|-------------|
| `_freeze_roots` | `(self, live_roots) → dict` | The reuse/copy decision described above. `self._last_roots` starts `None`; the first-ever capture has nothing to compare against and deep-copies everything. Updates `self._last_roots` to the newly frozen dict before returning it. |
| `capture` | `(self) → dict` | Flushes pending store deltas (`log.complete(False)`), takes a `rollback_copy()` of the current context, patches `ctx.current` to an enclosing label when needed for compiled `.rpyc` files, records `renpy.game.log.get_roots()` and `renpy.game.log.rollback_limit`, freezes the roots via `self._freeze_roots(...)`. Returns `{"roots": frozen_roots, "ctx": ctx, "rollback_limit": rollback_limit}`. |
| `cache_menu` / `cache_chapter` | `(self, key, snap) → None` | Writes snap to `self.menu[key]` / `self.chapter[key]`. |
| `get_menu` / `get_chapter` | `(self, key) → dict or None` | `self.menu.get(key)` / `self.chapter.get(key)`. |
| `transfer_to` | `(self, new_log) → None` | Sets `new_log._tl_snapshot_cache = self`; called before `unfreeze()` so the cache survives the log replacement. |
| `__reduce__` | `(self) → tuple` | Pickles as `TL_CORE_DICT(vars(self))` (the interpreter's own dict; `__builtin__.dict` on Py2). Saves never reference the class, so they load without the mod (#1a). |

**Free-function wrappers** (`_tl_make_cache`, `_tl_get_snapshot_cache`, `_tl_init_snapshot_cache`, `_tl_capture_snapshot`, `_tl_cache_menu_snapshot`, `_tl_cache_chapter_snapshot`, `_tl_get_menu_snapshot`, `_tl_get_chapter_snapshot`, `_tl_transfer_snapshot_cache`) all delegate to the singleton instance at `renpy.game.log._tl_snapshot_cache` — no external caller's call signature changed when the cache moved from a dict to a class. `_tl_get_snapshot_cache` (and `_tl_init_snapshot_cache`, which calls it) goes through `tl_live_cache_or_none(log)`. A loaded save holds the cache as a plain dict (see `__reduce__`); it is converted in place by `tl_cache_from_state(state)`, keeping `menu`, `chapter` and `_last_roots`. Any other value gives a fresh cache.

**Restore-path functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_build_and_unfreeze` | `(roots, ctx, log_prefix, rollback_limit) → None (never returns)` | Shared tail of both unfreeze paths: forces `ctx.interacting = False`, builds a synthetic single-entry `RollbackLog` with `rollback_limit` set to the value passed in (captured at snapshot time, not hardcoded — `RollbackLog.rollback()` inside `unfreeze()` decrements it by 1 while consuming the entry, the same cost a real load pays, so the player's rollback allowance lands where a real save-then-load at that point would have left it), sets `new_log.current` to the synthetic entry (Ren'Py 8.1's `rollback()` calls `suspend_checkpointing()`, which writes `self.current.not_greedy`; a fresh `RollbackLog` has `current = None`), copies the snapshot cache to the new log, then calls `unfreeze()` — atomically replaces live game state with the captured state. |
| `_tl_unfreeze_legacy` | `(snap) → None (never returns)` | Handles pre-blob `{"roots": ..., "context": ...}` snaps: `copy.deepcopy`s both before use (Ren'Py's real `unfreeze()` aliases roots values directly into `store_dicts`, so without a copy, in-place mutation after the jump would corrupt the cached snapshot). Deepcopy failures propagate rather than falling back to live/aliased references — all-or-nothing, matching the capture-side principle. No historical `rollback_limit` was ever captured for these, so it falls back to `renpy.config.hard_rollback_limit`. Only serves stale, not-yet-revisited nodes — every revisit replaces the cache entry with the current live shape. |
| `_tl_unfreeze_from_snapshot` | `(snap) → None (never returns)` | Dispatches on shape: `"context"` key present → legacy pre-blob shape → `_tl_unfreeze_legacy()`; otherwise the current live shape (`"roots"`/`"ctx"`/`"rollback_limit"`) → deep-copies `roots`/`ctx` fresh (roots may still share frozen references with other cache entries, so the live store must never end up aliased to a cache-owned object). Both converge on `_tl_build_and_unfreeze`. |

---

### `backend/tl_saveload_ren.py`

Jump control: snapshot-primary, disk saves as backward-compat fallback. The only disk write is the recovery save.

**Store variables (transient):**
- `_tl_chap_end_slot` — slot name for a chapter-end load; cleared after use
- `_tl_load_slot` — slot name to load via `_tl_do_load` label

**Persistent variables:**
- `persistent._tl_replaying` — bool; True during active replay
- `persistent._tl_recovery_slot` — save slot name to restore on cancel
- `persistent._tl_replay_path` — list of `{index, chosen_index, ast_key}` dicts; choice history snapshot at jump time; also carries shadow path entries
- `persistent._tl_replay_target` — dict `{node_index, option_index}`; jump destination; `None` for chapter jumps
- `persistent._tl_prev_thumb` — bytes; thumbnail of the node before the jump target
- `persistent._tl_synthetic_jump` — bool; True when a snapshot is pending unfreeze on load

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_save_no_screenshot` | `(slot) → None` | Writes a save with no screenshot: uses `include_screenshot=False, mutate_flag=False` when `renpy.save`'s signature has `include_screenshot` (Ren'Py 7.7.0/8.2.0+, renpy commit `4706495e17`); otherwise shadows `interface.get_screenshot` with a 1×1 black PNG. Checked via `renpy.save.__code__` (not the version, not `inspect.signature`, which Python 2 lacks). `mutate_flag=False` skips `location.scan()` (directory listing) after save. Used for the recovery save. |
| `_tl_pre_save_slot` | `(node_index, context, ast_key=None) → str` | Returns `_pre_{NNNN}_{hash6}` slot name; hash is MD5[:6] of `context[:node_index]` + optional `ast_key`. Used by disk fallback lookup. |
| `_tl_find_pre_save` | `(node_index, context, ast_key=None, save_dir=None) → str or None` | Checks root savedir for a pre-save matching this node+context+ast_key; returns slot name or None. Used by `_find_slot` for backward compat. |
| `_tl_save_slot` | `(node_index, context) → str` | Returns `_ch_{NNNN}_{hash6}` slot name. Used by `_find_slot` to read old checkpoint saves. |
| `_tl_chap_end_slot_name` | `(label, context=None, after_index=None) → str` | Returns `_ch_chap_{label}` or `_ch_chap_{label}_{hash6}` when context is provided. |
| `_tl_chap_slot_exists` | `(slot_name, save_dir=None) → (bool, str or None)` | Checks both `-LT1.save` and `.save` extensions; returns `(exists, slot_name)`. |
| `_tl_clear_replay_state` | `() → None` | Clears all replay-related persistent variables and calls `renpy.save_persistent()`. |
| `_find_slot` | `(node_index, hist, context) → str or None` | Tier 1: exact `_pre_*` at target. Tier 2: walk history descending from `node_index-1`; for each node check pre-save then `_ch_*` checkpoint; also check chapter-end markers at each step. Tier 3: `_ch_start`. Returns first hit. |
| `_tl_jump` | `(node_index=None, option_index=None, chapter_label=None) → None` | Unified entry point for menu and chapter jumps. Writes recovery save, stages `persistent._tl_replay_path` (and shadow entries), looks up snapshot; if valid dispatches via `_dispatch_snap`; else falls back to `_find_slot` or chapter-end slot on disk. |
| `_tl_cancel_jump` | `() → None` | Cancels an in-progress jump; snapshots current thumbnails to `renpy.game._tl_thumb_cache`, clears replay state, triggers recovery load. |

---

### `backend/tl_assets_ren.py`

Asset/thumbnail resolution, image caching, and displayable creation.

**Persistent variables:**
- `persistent._tl_img_movie_cache` — `{img_name: bool}`; caches movie/webm detection results

**`renpy.game` attributes (survive `renpy.load()`, not serialised by `save_persistent()`):**
- `renpy.game._tl_thumb_cache` — `{ast_key: bytes}`; screenshot fallback thumbnail cache. Loaded from `_tl_thumbs.pkl` at game start; written back at quit via `config.quit_callbacks`.
- `renpy.game._tl_asset_thumb_cache` — `{cache_key: bytes}`; asset-derived thumbnail bytes. Same file and lifecycle.

**Transient (module-level, not saved):**
- `_tl_asset_thumb_displayable_cache` — `{display_cache_key: Displayable}`; avoids rebuilding displayables each render
- `_tl_asset_thumb_file_cache` — `{img_name: path or None}`; avoids repeated asset file walks on misses

**Constants:**
- `TL_ASSET_THUMB_CACHE_MAX = 500`
- `TL_ASSET_THUMB_CACHE_VERSION = 1`
- `TL_LOG_ASSET_THUMB_HITS = False` — verbose logging toggle
- `_TL_LOCK_B64` — base64-encoded lock icon PNG
- `_TL_UNLOCK_B64` — base64-encoded unlock icon PNG

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_capture_thumbnail` | `() → bytes or None` | Captures current screen to bytes using `renpy.screenshot_to_bytes`; returns None on RenPy < 7.5 or failure. |
| `_tl_normalize_img_name` | `(value) → str or None` | Normalizes tuple/list/string image identifiers to space-separated string form. |
| `_tl_scene_stmt_img_name` | `(stmt) → str or None` | Returns a normalized image name from a Scene/Show-like AST node. |
| `_tl_stmt_ast_key` | `(stmt) → tuple or None` | Returns a normalized `(file, line)` key for a live AST node. |
| `_tl_live_scene_entry_img_name` | `(entry) → str or None` | Returns a normalized image name from a live scene-list entry. |
| `_tl_img_name_is_movie` | `(img_name) → bool` | Best-effort check for movie/webm-backed registered images; uses persistent cache. |
| `_tl_asset_thumb_cache_key` | `(img_name, width=None, height=None, fit_mode="cover") → str` | Builds a persistent cache key for a static thumbnail derived from an asset image. |
| `_tl_asset_thumb_display_id` | `(img_name) → str` | Returns a stable id string for img_name-derived static thumbnails. |
| `_tl_asset_thumb_display_cache_key` | `(img_name, width=None, height=None, fit_mode="cover") → str` | Builds a transient cache key for final asset-thumb displayables. |
| `_tl_is_supported_thumb_file` | `(path) → bool` | Returns True if path has a supported image extension (.png, .jpg, .jpeg, .webp, .bmp). |
| `_tl_resolve_asset_file` | `(img_name) → str or None` | Resolves a plain file-backed registered image path by walking the RenPy image registry tree. |
| `_tl_render_asset_thumb_bytes` | `(img_name, width=None, height=None, fit_mode="cover") → bytes or None` | Renders a plain file-backed asset to thumbnail bytes using pygame scaling. |
| `_tl_get_asset_thumb_bytes` | `(img_name, generate=False, width=None, height=None, fit_mode="cover") → bytes or None` | Returns cached static thumbnail bytes for an img_name; optionally generates them if missing. |
| `_tl_resolve_live_menu_img_name` | `() → str or None` | Resolves the best currently displayed gameplay image for a menu from live RenPy scene state; prefers background-tagged images. |
| `_tl_thumb_displayable` | `(thumb_bytes, index) → Displayable` | Creates a RenPy displayable from thumbnail bytes; detects WEBP/JPEG/PNG from magic bytes before creating `im.Data`. |
| `_tl_node_thumb` | `(node) → bytes or None` | Returns thumbnail bytes for a node, trying `node["thumb_bytes"]` then `renpy.game._tl_thumb_cache[node["ast_key"]]`. |
| `_tl_img_thumb_displayable` | `(img_name, width, height, fit_mode="cover") → Displayable or None` | Returns a cached displayable for an asset-backed timeline thumbnail; builds and caches if missing. |
| `_tl_clear_thumb_cache` | `() → None` | Clears all thumbnail caches (persistent and transient) and notifies the user. |
| `_tl_build_menu_scene_index` | `(nodes) → None` | Populates `persistent._tl_menu_scene_map` via the shared stateful block walk. `last_img` is the walk state; Scene/Show nodes update it, Menu nodes record it for their site key (backfill only — existing entries not overwritten). Jumps are not followed; gaps are covered by runtime capture (`_tl_resolve_live_menu_img_name`) and screenshot fallback. Called from `_tl_build_ast_map`. |

---

### `backend/tl_ghost_logic_ren.py`

Ghost card synthesis. Monkey-patches `renpy.ast.If.execute` to track branch conditions at runtime. Route var change detection (`Python.execute` patch) lives in `tl_route_logic_ren.py`.

**Store variables (transient):**
- `_tl_ghost_nodes` — list of slim ghost cluster dicts; each has only 4 runtime fields: `ast_key`, `taken_index`, `branch_imgs`, `cluster_with_prev`
- `_tl_skip_ghost_ifs` — set of ast_keys; If nodes whose sibling rows are already emitted

**Persistent cache:**
- `persistent._tl_ghost_node_cache` — `{str(ast_key): {conditions, seen_fns, affecting_vars, _regions}}`; AST-derived ghost fields written once per cluster; keyed by `str(ast_key)` tuple. Invalidated only when stored `conditions` differ from current AST (i.e. game script changed that If node). Use `_tl_ghost_ast(ast_key)` to read.

**Module-level cache:**
- `_TL_SEEN_FN_CACHE` — `{id(branch_block): seen_fn_descriptor}`; memoizes `_tl_make_seen_fn` per AST branch block object. Keyed by `id()` which is stable for the session lifetime. Not persisted; not rolled back.

**Constants:**
- `_TL_KW_SKIP` — set of Python keyword strings to skip during condition prettification
- `_TL_STR_LIT_RE` — compiled regex for string literals (used by `_tl_prettify_condition`; no longer used for var extraction)

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_ghost_ast` | `(ast_key) → dict` | Returns `persistent._tl_ghost_node_cache[str(ast_key)]` or `{}`. All UI read sites use `_tl_ghost_ast(key).get(field) or ghost.get(field)` for backward compat with old saves. |
| `_tl_make_seen_fn_cached` | `(block) → tuple` | Cached wrapper for `_tl_make_seen_fn`; keyed by `id(block)`. Returns cached descriptor on hit; builds and stores on miss. |
| `_collect_branch_imgs` | `(block, max_images=5) → (list, set)` | Collects up to max_images Scene/Show images from a branch block with flat scan and one Jump/Call hop; returns `(images, visited_labels)`. Called cluster-wide from `_tl_emit_ghost_cluster` — `_tl_build_ghost_payload` leaves `branch_imgs` empty and defers to this call. |
| `_tl_parse_regions` | `(cond_str) → list or None` | Parses a condition string to DNF regions for mutual exclusivity checks. |
| `_tl_should_cluster` | `(prev_ghost, new_conds) → bool` | Returns True if new_conds are mutually exclusive with prev_ghost's conditions (safe to group visually). |
| `_tl_branch_exits_before_next` | `(block) → bool` | Returns True when a taken branch clearly exits before sibling ifs can run (explicit Jump/Return). |
| `_tl_extend_ghost_rows` | `(ghost, ast_key, conditions, seen_fns, branch_imgs, regions, affecting_vars=None) → None` | Appends hidden sibling-if rows into an existing ghost card dict. |
| `_tl_extract_vars_from_conditions` | `(conditions) → set` | Extracts variable names from a list of condition strings via `ast.parse`. Walks `ast.Name` nodes; filters out `_TL_KW_SKIP` builtins and names starting with uppercase. Handles bare truthy checks, camelCase names, boolean ops, comparisons, and `not` correctly. Used to populate `affecting_vars` in ghost payloads and to build the route index. |
| `_tl_prettify_condition` | `(cond) → str` | Prettifies snake_case var names and strips quotes from string values using `ast.parse`. `Name` nodes → `_tl_prettify_var` (defined in `tl_ast_utils_ren.py`); `Constant` string nodes → bare value (no quotes); numeric constants left as-is. Applies replacements right-to-left by `col_offset`. Falls back to regex on parse failure. Example: `route_id == "romance"` → `Route Id == romance`. |
| `_tl_get_taken_branch` | `(if_node) → int or None` | Evaluates conditions in order and returns the index of the first True one. Returns None if no condition matches or evaluation raises. |
| `_tl_build_ghost_payload` | `(if_node, taken_index, context_img=None) → dict or None` | Builds one ghost payload dict for a single If node with conditions, seen_fns, branch_imgs. Returns None when all entries collapse to a single `"True"` condition (no branching content). |
| `_tl_collect_if_run` | `(start_if_node) → list` | Collects a sequential run of player-relevant sibling If nodes with payload building. |
| `_tl_partition_if_run` | `(run) → list` | Partitions a sequential If run into mutually-exclusive cluster groups. |
| `_tl_emit_ghost_cluster` | `(group, cluster_with_prev) → None` | Emits one ghost cluster: writes AST-derived fields to `persistent._tl_ghost_node_cache` (with invalidation check), then appends a slim dict with only the 4 runtime fields to `store._tl_ghost_nodes`. |
| `_tl_on_if_execute` | `(if_node, taken_index, pre_taken_seen=None) → None` | Callback after If.execute; orchestrates ghost synthesis, visited-node marking, and branch notification via `_tl_notify_branch`. |
| `_tl_if_execute_patched` | `(self) → None` | Replacement for `renpy.ast.If.execute`; bails out immediately during `renpy.is_init_phase()` or when `_tl_is_game_file` (shared util, `tl_ast_utils_ren.py`) rejects the node's filename, then evaluates taken branch descriptor **before** executing (pre-execute snapshot) and calls `_tl_on_if_execute`. |
| `_tl_notify_branch` | `(run, taken_index, pre_taken_seen=None) → None` | Three-tier branch notification: suppress (all branches seen), icon-only `⎇` (taken seen, ≥1 alternative unseen), or "New path" (taken branch itself was never taken before). Uses index-based comparison so equal tuples from different branches are correctly distinguished. |
| `_tl_on_screen_navigate` | `(name) → None` | Registered on `config.statement_callbacks`. Clears `_tl_ghost_nodes` and `_tl_skip_ghost_ifs` before any `call screen` or `show screen` statement when a branch session is active and not replaying/skipping. Covers sandbox games that navigate via either statement form (IC uses `call screen`, PhotoHunt uses `show screen`). `renpy.show_screen()` from Python does not fire this callback. |

---

### `backend/tl_route_logic_ren.py`

Route tracker backend: AST index build, chip filtering/ordering, var change detection (`Python.execute` patch), and notification formatting. Runs at `init -2`.

**Persistent variables (survive reloads):**
- `persistent._tl_route_var_names` — list of var names assigned anywhere in game scripts
- `persistent._tl_var_if_count` — `{var_name: int}`; total If-entries referencing each var across the whole game
- `persistent._tl_if_key_to_vars` — `{(file, line): [var_names]}`; reverse map from If AST key to vars it tests
- `persistent._tl_var_domain` — `{var_name: sorted_list_of_str}`; all known literal values a var takes; sourced from Python assignment RHS literals, If-condition equality comparisons, and declared `default` values
- `persistent._tl_var_is_numeric` — `set`; var names classified as numeric (assigned via arithmetic)

**Store variables (transient):**

- `store._tl_pending_var_changes` — `{var_name: (old_val, new_val)}`; accumulated since last flush
- `store._tl_recently_changed_vars` — `set`; vars changed since last menu; cleared at each `_tl_record_before`
- `store._tl_menu_var_snap` — `{var: value}`; snapshot taken at menu-present time for init-assign detection
- `store._tl_var_if_seen_keys` — `{var_name: set(ast_key)}`; tracks which If-node AST keys have been executed this session per var; used by `_tl_var_consumed` to determine whether all branches referencing a var have been hit
- `persistent._tl_var_defaults` — `{var_name: scalar}`; declared default values from `default` AST nodes (scalar only: bool/int/float/str); written at AST-walk time; survives save/load; used by `_tl_build_route_chips` to hide vars still at their declared default
- `persistent._tl_var_notifs_enabled` — `bool`; user toggle for var change notifications; defaults to `False`; when False, `_tl_pending_var_changes` is discarded each interact rather than emitted, so enabling mid-session starts clean

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_ri_collect_assigned` | `(nodes, domain) → (route_vars, numeric_vars, if_nodes)` | Phase 1 of route index build. Walks game-script nodes via `_tl_walk_ast_blocks`; collects var names from `Assign`/`AugAssign` statements, detects numeric vars (arithmetic RHS or augmented assign), collects domain literals from assignment RHS. Mutates `domain` in place. |
| `_tl_ri_collect_defaults` | `(nodes, route_vars, domain) → defaults` | Phase 2. Walks `Default` AST nodes, evals bytecode to extract scalar declared defaults. Mutates `route_vars` (union) and `domain` (seed default value) in place. Returns `{var: scalar}` dict written to `persistent._tl_var_defaults`. |
| `_tl_ri_build_if_counts` | `(if_nodes, route_vars, domain) → (if_count, if_key_to_vars)` | Phase 3. Scans collected If nodes for var references (`_tl_extract_vars_from_conditions`) and equality-comparison domain literals (`_tl_ast_literal_value`). Counts per If NODE (not per entry). Mutates `domain` in place. |
| `_tl_build_route_index` | `(nodes) → None` | Orchestrator: calls the three phase functions above, then writes all persistent keys (`_tl_route_var_names`, `_tl_var_defaults`, `_tl_var_if_count`, `_tl_if_key_to_vars`, `_tl_var_domain`, `_tl_var_is_numeric`). |
| `_tl_var_consumed` | `(var_name) → bool` | True if `len(_tl_var_if_seen_keys[var]) >= _tl_var_if_count[var]` — every If-entry referencing this var has been visited this session. Returns False when `if_count == 0`. |
| `_tl_build_route_chips` | `() → list[(str, Any)]` | Filter and sort route vars for chip bar display. Hides vars with None values, non-scalar values, and vars still at their declared default (from `persistent._tl_var_defaults`) unless ghost-highlighted or recently-changed. Also includes highlighted vars present in `persistent._tl_var_defaults` but absent from `persistent._tl_route_var_names` (declared via `default`, only read in conditions, never `$`-assigned). Sorts highlighted (ghost/recently-changed) vars first by `if_count` desc, then remaining by `if_count` desc. |
| `_tl_python_execute_patched` | `(self) → None` | Replacement for `renpy.ast.Python.execute`. A thin dispatcher: calls `_tl_py_pre_var_snap(self)` before the original execute, then `_tl_py_post_var_diff(snap)` after. |
| `_tl_py_pre_var_snap` | `(node) → dict or None` | Bails out immediately during `renpy.is_init_phase()` or for non-game-script files. Intersects `self.code.bytecode.co_names` with a frozenset of route var names (cached in a function-level mutable default arg keyed by identity of `persistent._tl_route_var_names` — not a store var, immune to rollback) to find vars this block might touch (~0–5); returns None if intersection is empty or block is hide-mode; otherwise snapshots those vars' current values. |
| `_tl_py_post_var_diff` | `(snap) → None` | No-op if `snap` is None. Diffs the snapshot against current values: updates `_tl_recently_changed_vars` always (tinting); builds `_tl_pending_var_changes` and calls `_tl_flush_var_changes` only when `_tl_var_notifs_enabled` is True and old value was non-None. |
| `_tl_format_numeric_change` | `(label, old_val, new_val) → str` | Returns `"↑N Label"` or `"↓N Label"`. Omits magnitude when delta is exactly 1. Strips `.0` from integer deltas. Uses DejaVuSans font tags for arrow glyphs. |
| `_tl_flush_var_changes` | `() → None` | Emits one `renpy.show_screen("_tl_notify", message=...)` for all pending changes, then clears `store._tl_pending_var_changes`. No-op if nothing pending. Multiple changes joined with ` · `. |
| `_tl_flush_menu_snap` | `() → None` | Handles vars that were `None` at menu-present time but now have a value (first assignment inside menu arm). Non-init vars (old was non-None) are skipped — already handled by the Python.execute patch. Adds emitted vars to `_tl_recently_changed_vars`. Clears `store._tl_menu_var_snap`. |

---

### `backend/tl_seen_check_ren.py`

Seen-state tracking using descriptor tuples, evaluation against live RenPy state, and per-option seen checks.

**Reads (does not own):**
- `persistent._seen_ever` — RenPy's native seen-script tracker
- `persistent._chosen` — RenPy's native choice tracker
- `persistent._seen_images` — RenPy's native displayed-image tracker (via `renpy.seen_image`)

**Descriptor tuple types:**
- `("never",)` — no checkable content found; always evaluates False
- `("say", name)` — check `name in persistent._seen_ever`
- `("say_range", first, last)` — multi-Say block; fast-fail if `first` absent, confirm with `last`
- `("image", name_tuple)` — check `renpy.seen_image(name_tuple)`; used for Scene-started branches and Show nodes with expression args (ParameterizedText). RenPy stores raw imspec parts in `_seen_images`, so the tuple is passed directly without evaluation.
- `("label", target)` — check `renpy.seen_label(target)` as last resort

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_find_scene_seen_name` | `(start_node, max_hops=80) → str or None` | Walks the AST forward from a scene node to find the first translated say-name, used to key seen state to actual scene content. Handles Ren'Py 7 `Translate`-wrapped Say nodes. |
| `_tl_say_seen_name` | `(node) → str or None` | Resolves the `_seen_ever` key for a Say node through the Ren'Py translator (`translator.lookup_translate(identifier)`); falls back to `node.name` if lookup returns None or raises. |
| `_tl_follow_jump_seen_name` | `(target, max_hops=30) → str or None` | Hops one level into a jump target label to find the first Say seen name; skips Python/Scene/Show prefix nodes; handles Ren'Py 7 `Translate`-wrapped Say nodes; returns None if no Say found before a Menu/Jump/Return. |
| `_tl_first_scene_seen_name` | `(block) → str or None` | Returns the first scene-backed seen identity for a branch block. |
| `_tl_scene_ast_id` | `(stmt) → tuple or None` | Returns a stable structural `(file, line)` id for a Scene AST node. |
| `_tl_make_seen_fn` | `(block) → tuple` | Returns a picklable descriptor tuple for a branch block. Iterates the block list directly (not `.next` links). Priority: Say/TranslateSay/Translate range → Scene → expr-Show → Jump follow → `("never",)`. In Ren'Py 7 translated games, Say nodes inside menu blocks are wrapped in `Translate` AST nodes; the code dives into `node.block` to extract the Say. Plain Show nodes (all-identifier imspec, e.g. `show eileen happy`) are excluded — character sprites appear in many branches and are branch-ambiguous in `_seen_images`. Show nodes with expression args (e.g. `show txt _("кошмар")`) ARE captured as `("image", raw_parts)` because RenPy stores raw imspec parts in `_seen_images`, making them branch-specific. Multiple Says return `("say_range", first, last)`. |
| `_tl_make_scene_seen_fn` | `(block) → tuple` | Scene-only variant of `_tl_make_seen_fn`; misses branches that start with plain dialogue, jumps, or calls. |
| `_tl_eval_seen_fn` | `(seen_fn) → bool` | Evaluates a descriptor tuple against live RenPy state. `say_range`: fast-fails if `first` not in `_seen_ever`, confirms with `last`. `image`: uses `renpy.seen_image`. |
| `_tl_option_seen` | `(node, option_index) → bool` | Returns True if an option has been seen; checks live AST, `persistent._chosen`, `ChoiceReturn`, and AST map in order. |
| `_tl_option_peek_seen_fn` | `(node, option_index) → tuple or None` | Returns a live AST seen descriptor for the option's first meaningful content using runtime Menu node inspection. |
| `_tl_node_has_new` | `(node) → bool` | Returns True if a node has at least one unseen unchosen option. |

---

### `backend/tl_shadow_path_ren.py`

Shadow path: the replay-aid hint chain built from history after a jump target.

Shadow entries use `ast_key` — the same `(filename, linenumber)` tuple as `_tl_node_menu_site_key()`. Old entries with `menu_site_key` stored as a list are coerced to tuple on lookup for backward compat.

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_shadow_match` | `(shadow_path, node) → int or None` | Returns the `chosen_index` from the first entry matching the current node by `ast_key`; returns None if no match. |
| `_tl_consume_shadow_path` | `(shadow_path, node, chosen_index) → (list or None, int or None, str or None)` | Consumes shadow path entries up to and including the first `ast_key` match; returns `(remaining_path_or_none, diverged_orig_ci_or_none, match_mode_or_none)`; `diverged_orig_ci` is set only when the player's choice differs from the original. |

---

### `backend/tl_chapter_ren.py`

Chapter metadata loading, deduplication, marker tracking, and timeline rollback.

**Store variables:**
- `_tl_chapter_markers` — list of `{chapter_name, end_label, after_index}` dicts

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_load_chapters` | `() → dict` | Loads `chapters.json` from the mod directory; skips `_`-prefixed keys; deduplicates labels (first occurrence wins); returns `{chapter_name: end_label}`. |
| `_tl_dedup_chapters` | `(raw) → dict` | Deduplicates a `{chapter_name: end_label}` dict by dropping any chapter whose label has already appeared. |
| `_tl_chapter_marker_exists` | `(markers, chapter, after_idx) → bool` | Returns True if a marker for `(chapter_name, after_index)` already exists in the list. |
| `_tl_rollback_timeline` | `(history, context, markers, label, chapters) → (list, list, list)` | Rolls back history/context/markers to the state at the chapter end identified by label; returns originals unchanged if label not found. |

---

### `backend/tl_menu_location_ren.py`

Stable menu site identity keys used to match history nodes across save/load.

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_normalize_script_path` | `(path) → str` | Normalizes script paths so runtime and dumped AST paths can be compared (adds `game/` prefix if missing, strips `.rpyc`). |
| `_tl_menu_site_key` | `(file_path, line_no) → tuple or None` | Builds a normalized `(file, line)` menu site identity key. |
| `_tl_location_menu_ast_key` | `(location) → tuple or None` | Resolves a runtime `_location` tuple to the real Menu `(file, line)` key by walking the live AST namemap. |
| `_tl_location_menu_site_key` | `(location) → tuple or None` | Returns the normalized menu-site key from a runtime `_location` tuple. |
| `_tl_node_menu_site_key` | `(node) → tuple or None` | Best-effort stable menu-site identity for a history node; uses `ast_key` first, `_location` as fallback. |
| `_tl_live_menu_lookup` | `() → dict` | Returns a lazy `(file, line) → live Menu node` map from RenPy namemap; result cached in runtime store. |

---

### `backend/tl_menu_options_ren.py`

Choice menu entry filtering, indexing, and choice-return population.

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_valid_choice_entries` | `(items) → list` | Filters menu items to choosable entries (non-None values); returns list of `(label, value)` tuples with caption-only rows excluded. |
| `_tl_choice_entry_for_index` | `(items, choice_index) → tuple or None` | Returns the `(label, value)` tuple for a given valid choice_index; returns None if out of range. |
| `_tl_choice_index_from_return_value` | `(items, rv) → int or None` | Searches valid items to find the choice_index matching a return value using identity, equality, and `.value` attribute fallback. |
| `_tl_populate_choice_returns` | `(node, items) → None` | Populates the node's `ChoiceReturn` list from valid menu items using the transient runtime cache. |

---

### `backend/tl_ast_dump_ren.py`

Development-time tool: walks the live RenPy AST and writes structured JSON for offline analysis tools.

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_cfg_dump_ast` | `(labels=None, outfile=None) → None` | Dumps AST for given label names (or all labels if None) to `cfg/full_ast.json`; serializes Jump, Call, If, Menu, Python, UserStatement nodes with screen jump extraction. |

Internal helpers defined inside `_tl_cfg_dump_ast` (not part of public API): `_img_str`, `_json_safe`, `_serialize_block`, `_find_next_label`, `_stmt_next_boundary`, `_walk_sl_jumps`, `_extract_sl_jump`.

---

## Top-Level Files (`timeline_*.rpy`)

---

### `timeline_hooks_ren.py`

Menu interception, save callbacks, replay wrapper, and ghost card hook. Runs at `init -1`.

**Store variables (saved with game):**
- `_tl_history` — list of node dicts; one per menu encounter
- `_tl_node_count` — count of menu nodes encountered
- `_tl_context` — list of `(prompt, chosen_index)` tuples

**Store variables (transient):**
- `_tl_ghost_nodes` — ghost card list (see `backend/tl_ghost_logic_ren.py`)
- `_tl_ghost_highlight` — highlighted ghost row `(ast_key, branch_idx)` or None
- `_tl_skip_ghost_ifs` — set of ast_keys to skip during ghost lookahead
- `_tl_shadow_path` — list of `{index, chosen_index, ast_key}` shadow entries or None

**Persistent variables:**
- `persistent._tl_replaying` — bool; True during active replay
- `persistent._tl_replay_target` — dict or None; `{node_index, option_index}` jump destination
- `persistent._tl_replay_path` — list or None; branch choices at jump time
- `persistent._tl_prev_thumb` — bytes or None; N-1 thumbnail for restore during replay
- `persistent._tl_recovery_slot` — save slot for cancel-replay restore

**Module-level:**
- `_tl_pending` — `[node or None]`; holds pending node between before/after hooks

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_record_before` | `(items) → dict or None` | Fires before each menu: evaluates each item's condition (`entry[1]`) to filter available options into `node["options"]` (prompt detected by `block is None`), creates/reuses node with location/AST key/thumbnail, handles replay reuse; called by menu wrappers. |
| `_tl_record_after` | `(node, chosen_label=None, chosen_index=None) → None` | Fires after choice: records chosen index (prefers index identity over label), extends `_tl_context`. |
| `_tl_exports_wrapper` | `(items, set=None, args=None, kwargs=None, item_arguments=None) → choice` | Wraps `renpy.exports.menu`; calls `_tl_record_before`, delegates to original, calls `_tl_record_after`. |
| `_tl_store_wrapper` | `(items) → choice` | Wraps `renpy.store.menu`; handles replay interception (auto-pick at target, skip through path), shadow path match/consume, choice recording. |
| `_tl_on_game_start` | `() → None` | Registered `start_callback`; clears replay state; writes `_ch_start` save. |
| `_tl_on_load` | `() → None` | Registered `after_load_callback`; if `_tl_synthetic_jump` is set, hides all `config.overlay_screens` (clears `restarting=True` stale ScreenDisplayables left by `before_restart()` during unfreeze) then calls `_tl_unfreeze_from_snapshot` (never returns); otherwise clears stale replay state or resumes valid replay; reconstructs `store._tl_shadow_path` from `persistent._tl_replay_path`; migrates img_names. |
| `_tl_interact_callback` | `() → None` | Registered `interact_callback`; flushes all accumulated var changes via `_tl_flush_var_changes()` (batched since last interact). |
| `_tl_chapter_label_cb` | `(label_name, abnormal) → None` | Registered `label_callback`; fires when any chapter end label is reached; records `{chapter_name, end_label, after_index}` marker; captures and caches a chapter snapshot via `_tl_capture_snapshot` / `_tl_cache_chapter_snapshot`. |

---

### `timeline_init_ren.py`

Store/persistent initialization, constants, logging, AST map build, and utility functions. Runs at `init -2`.

**Store variables (saved with game):**
- `_tl_history` (default `[]`)
- `_tl_context` (default `[]`)
- `_tl_node_count` (default `0`)

**Store variables (transient, not saved):**
- `_tl_modal_node` (default `None`) — node whose modal is open
- `_tl_load_slot` (default `""`) — slot for `_tl_do_load` label
- `_tl_chapter_markers` (default `[]`)
- `_tl_chap_end_slot` (default `""`)
- `_tl_ast_ready` (default `False`) — True after background AST build completes
- `_tl_shadow_path` (default `None`)
- `_tl_ghost_nodes` (default `[]`)
- `_tl_ghost_highlight` (default `None`)

**Persistent variables (initialized once):**
- `persistent._tl_replaying` (init `False`)
- `persistent._tl_img_movie_cache` (init `{}`)
- `persistent._tl_menu_scene_map` (init `{}`, version 3) — primary persistent thumbnail identity store
- `persistent._tl_scene_map_version` (init `3`)

**Constants:**
- `TL_THUMB_WIDTH = 320`
- `TL_THUMB_HEIGHT = 180`
- `TL_THUMB_CACHE_MAX = 500` — max cached screenshot thumbnails
- `TL_SIZE_BODY = 21`, `TL_SIZE_TITLE = 38`, `TL_SIZE_DOT = 14`, `TL_SIZE_BADGE = 12`, `TL_SIZE_HEADER = 28`, `TL_SIZE_SUBTITLE = 17`

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_log` | `(msg) → None` | Appends msg with timestamp to `debug.txt` in the mod directory. |
| `_tl_runtime_cache_store` | `() → dict` | Returns the transient runtime cache dict hung on `renpy.game.script`; avoids polluting saveable store. |
| `_tl_runtime_choice_returns` | `(node, create=False) → list or None` | Returns transient `ChoiceReturn` slots for a node keyed by `id(node)`; creates list if `create=True`. |
| `_tl_count_locked_branches` | `() → int` | Counts globally locked branches by evaluating every descriptor in `persistent._tl_all_branch_descs` via `_tl_eval_seen_fn`. Called once per `timeline` screen open via screen `default _tl_locked_count`. |
| `_tl_build_ast_map` | `() → None` | Entry point for the background AST walk; sets `_tl_ast_ready = True`, then calls `_tl_build_route_index`, `_tl_build_coverage_index`, and `_tl_build_menu_scene_index`. |
| `_tl_migrate_img_names` | `() → None` | Stamps `img_name` onto history nodes missing it using `persistent._tl_menu_scene_map`; runs once per load. |

---

### `timeline_save_hooks_ren.py`

Post-load validation and save compatibility. Runs at `init -1`.

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_validate_on_load` | `() → None` | Registered `after_load_callback`; resets `_tl_history` if wrong type; drops malformed nodes; re-indexes; migrates pre-v1.1 `chapter_start` tags to `_tl_chapter_markers`; validates `_tl_shadow_path`; clears transient UI state (`_tl_modal_node`, `_tl_chap_end_slot`, `_tl_ghost_nodes`). |
| `_tl_heal_restarting_screens` | `() → None` | Also registered `after_load_callback`; loops `renpy.config.layers` and `renpy.get_showing_tags(layer)`, resets any stuck `restarting` flag on a shown screen, and calls `renpy.restart_interaction()`. |
| `tl_mod_global_names` | `() → set` | Store keys and `__name__`s of store values that are mod functions or classes (`tl_is_mod_callable`: code file under the mod folder). |
| `tl_pickle_names` | `(data) → set` | Global names in a pickle by regex, no unpickling: protocol 0-3 text `GLOBAL`, protocol 4+ `SHORT_BINUNICODE` before `STACK_GLOBAL`. May over-report. |
| `tl_find_unportable_saves` | `(mod_names) → list` | `(file, folder)` of every save in every active folder (sync included) whose `log` references a mod name. Reads under `disk_lock`; never writes. |
| `tl_report_unportable_saves` | `(mod_names) → None` | Logs the affected saves to `debug.txt` with a "load and save again" hint. |
| `tl_start_save_report` | `() → None` | Registered `periodic_callback`; once per session (function-attribute flag) starts a daemon thread running the report (#1a). |

**Compatibility cases handled:**
- Mod installed on existing save → graceful empty state, recording starts from installation point
- Mod removed from save with data → RenPy ignores unknown `_tl_*` variables

---

### `timeline_screen.rpy`

Main timeline screen coordinator, keybindings, and jump labels.

**Constants:**
- `config.keymap["chronology_toggle"] = ["t"]` — T to toggle timeline (cards view)
- `config.keymap["chronology_route"] = ["r"]` — R to toggle timeline (route view)

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `_tl_toggle` | `(view=None) → None` | Toggles the timeline screen. When timeline is closed: opens on `view` tab (or cards if None). When open on same tab: closes. When open on different tab: switches to `view`. |
| `_tl_capture_hover_pos` | `() → None` | Stores `renpy.get_mouse_pos()` into `store._tl_route_hover_pos`; called via `Function(...)` in chip `hovered` action to freeze the tooltip anchor at hover-start. |

**Labels:**

| Label | Description |
|-------|-------------|
| `_tl_do_load` | Exits screen context and loads `_tl_load_slot` via `renpy.load`. |
| `_tl_do_chap_end_jump` | Exits screen and dispatches: snapshot unfreeze if `_tl_pending_snap` is set, else loads `_tl_chap_end_slot` if set, else jumps to `_tl_label_jump` if non-empty, else returns. `_tl_label_jump` is always `""` so the last branch is effectively dead but guarded to prevent `renpy.jump("")`. |

**Screens:**

| Screen | Parameters | Description |
|--------|-----------|-------------|
| `timeline()` | none | Root screen; blur layer + dark overlay + header + scrollable body. Header has "History" / "Route" tab buttons. Body switches between card grid (cards view) and `use tl_route(...)` (route view). Default screen vars: `tl_view = "cards"`, `tl_route_expanded = False`, `tl_route_hover = None`. Route tooltip rendered at top level as absolute-positioned frame at `_tl_route_hover_pos + 14px`, clamped to screen bounds. Shows "Possible Routes" header + domain values with `→` current indicator. |
| `tl_chapter_divider(chapter_name, end_label)` | `(str, str)` | Centered `—— End of {chapter} ——` divider between chapter sections; clicking calls `Function(_tl_jump, chapter_label=end_label)` then jumps to `_tl_do_chap_end_jump`. |
| `_tl_keylistener()` | none | Overlay screen; maps keybinds for `chronology_toggle`, `chronology_route`, and `tl_debug_toggle`. |

---

## UI Modules (`ui/`)

Screen definitions only — no behavior logic. All logic lives in `backend/`.

---

### `ui/tl_theme.rpy`

Design tokens, color contrast helpers, styles, and hover gradient generation.

**Color palette (`TL` dict):**
- `accent` — dynamically chosen via `pick_accent_color`; contrast-checked against header/footer
- `overlay_bg = "#00000099"`
- `noise_alpha = "#ffffff0c"`
- `header_bg = "#000000bb"`, `header_text = "#f0ece4"`, `header_sub = "#9a9183"`
- `new_dot` — accent color
- `card_bg = "#00000000"`, `thumb_bg = "#0a0a0a"`, `divider` — accent at 55% transparency
- `opt_chosen_fg = "#f0ece4"`, `opt_fg = "#f0ece4"`, `opt_new_dot` — accent
- `footer_bg = "#00000055"`, `footer_text = "#9a9183"`, `btn_bg = "#ffffff14"`, `btn_hover_bg = "#ffffff28"`, `hover_bg` — accent at 30%, `btn_text = "#c8c0b4"`
- `modal_bg = "#1a1814ee"`, `modal_header = "#f0ece4"`

**Font size constants** (also defined in `timeline_init_ren.py` for backend use):
- `TL_SIZE_BODY = 21`, `TL_SIZE_TITLE = 38`, `TL_SIZE_DOT = 14`, `TL_SIZE_BADGE = 12`, `TL_SIZE_HEADER = 28`, `TL_SIZE_SUBTITLE = 17`

**Font paths and FontGroups:**

- `_tl_font_reg` — resolved regular font: `gui.text_font` if set, else `renpy-chronology-mod/fonts/Inter-Regular.ttf`
- `_tl_font_bold` — resolved bold font: `gui.name_text_font` / `gui.interface_text_font` if set, else `Inter-Bold.ttf`
- `_tl_make_fontgroup(base)` — builds a `FontGroup` with DejaVuSans overrides for six glyph ranges (· arrows ⎇ ✕ ▾ ●) before the base font catch-all; first-added range wins
- `_tl_fontgroup` — `_tl_make_fontgroup(_tl_font_reg)`; used by `style tl_base` and `style tl_icon`
- `_tl_bold_fontgroup` — `_tl_make_fontgroup(_tl_font_bold)`; used by `style tl_base_bold`

**Functions:**

| Function | Signature | Description |
|----------|-----------|-------------|
| `hex_to_rgb` | `(hex_color) → tuple` | Converts `#rrggbb` to `(r, g, b)` 0–255. |
| `relative_luminance` | `(rgb) → float` | WCAG relative luminance 0–1 from an RGB tuple. |
| `contrast_ratio` | `(rgb1, rgb2) → float` | WCAG contrast ratio 1–21 between two RGB tuples. |
| `pick_accent_color` | `(bg_colors, fallback="#e8c97e") → str` | Chooses a readable accent from gui color attributes; contrast-checks against backgrounds; returns `#rrggbb`. |
| `_tl_make_hover_gradient` | `(color_hex, center_w=100, edge_w=50, base_hex=None) → Frame` | Generates a horizontal gradient displayable; center is solid, edges fade; `base_hex` triggers Porter-Duff pre-blending so edges match the button's normal background. |
| `_tl_noise_bg` | `() → Solid` | Returns the noise overlay displayable. |

**Styles:**

| Style | Base | Description |
|-------|------|-------------|
| `tl_base` | `text` | Inter-Regular or fallback; size 21; color `#f0ece4`; no bold/italic/outline |
| `tl_base_bold` | `text` | Inter-Bold or fallback; size 21; color `#f0ece4` |
| `tl_icon` | `text` | DejaVuSans; size 14; color `#f0ece4`; no italic/outline |
| `tl_frame_base` | `_default` | Frame base; no background, no padding |

---

### `ui/tl_cards.rpy`

Past and current choice card screens.

**Screens:**

| Screen | Parameters | Description |
|--------|-----------|-------------|
| `tl_thumbnail_frame(cw, th, img_disp=None, locked=False, taken=True, highlighted=False, fallback_text=None)` | `(int, int, Displayable or None, bool, bool, bool, str or None)` | Shared thumbnail frame with lock overlay (unseen), dark overlay (not-taken), or fallback text; used by cards and ghost cards. |
| `tl_card(node, cw=300)` | `(dict, int)` | Dispatches to `tl_card_current` if no chosen_index yet, else `tl_card_past`; resolves thumbnail displayable and "has new" flag. |
| `tl_card_past(node, chosen_label, has_new, cw=300)` | `(dict, str or None, bool, int)` | Past card body: thumbnail + chosen option text + footer (`⎇` when `node["_shadow_orig_chosen"]` is set, `●` when unexplored paths exist, "All options" button). |
| `tl_card_option_row(node, i, opt, cw, shadow_ci)` | `(dict, int, str, int, int or None)` | Single option row in current card; shows unseen/replay-aid indicator, option text, var deltas, conditions. |
| `tl_card_current(node, cw=300)` | `(dict, int)` | Current (unseen) card body: lists all options as rows with "NOW" badge. |

---

### `ui/tl_ghost_cards.rpy`

Ghost branch card screens. Synthesis logic lives in `backend/tl_ghost_logic_ren.py`.

**Screens:**

| Screen | Parameters | Description |
|--------|-----------|-------------|
| `tl_ghost_card(ghost, bi, cw, th, hl)` | `(dict, int, int, int, bool)` | Single ghost branch card: thumbnail, lock/taken state, condition text; clickable to toggle highlight. |
| `tl_ghost_rows(ghost_nodes, ghost_highlight, card_w, cols, spacing, reverse_clusters=False)` | `(list, tuple or None, int, int, int, bool)` | Renders all ghost nodes as clustered rows; flattens branches into a flat list, chunks into rows; inserts separator frames between clusters. When `reverse_clusters=True`, clusters are reversed before flattening so the most-recent cluster appears top-left (used in route view). |

---

### `ui/tl_route_screen.rpy`

Route tracker chip bar and mod notification screen.

**Screens:**

| Screen | Parameters | Description |
|--------|-----------|-------------|
| `_tl_notify(message)` | `(str)` | Mod notification toast; zorder 100, auto-dismisses after 3.25 s. Separate from the game's `notify` screen so mod alerts don't interfere with game notifications. |
| `tl_route(tl_route_expanded, tl_route_hover)` | `(bool, str or None)` | Route tracker body: chip bar + ghost card rows. Chip layout computed from `_tl_build_route_chips()`. Dynamic fold row count (`_TL_ROUTE_FOLD`) ensures all highlighted chips are visible. Ghost card rows appended below with `reverse_clusters=True`. Chip tint: `TL["accent"] + "44"` on key half for highlighted vars. |

---

### `ui/tl_modal.rpy`

Full-screen modal showing all options for a single choice node.

**Screens:**

| Screen | Parameters | Description |
|--------|-----------|-------------|
| `tl_modal_option_row(node, i, opt, m_w, opt_count)` | `(dict, int, str, int, int)` | Single option row in modal: chosen/replay-aid/unseen indicator, option text; clicking jumps to and loads that choice. |
| `tl_modal(node)` | `(dict)` | Full modal overlay: node thumbnail (or fallback to thumb bytes), "All options" header, scrollable option list; dismissible via ESC or background click. |

---

### `ui/tl_debug.rpy`

Debug overlay showing game/mod state.

**Store variables (transient):**
- `_tl_debug_visible` (default `False`) — show/hide debug overlay

**Constants:**
- `config.keymap["tl_debug_toggle"] = ["K_BACKQUOTE"]` — backtick to toggle

**Screens:**

| Screen | Parameters | Description |
|--------|-----------|-------------|
| `_tl_debug_overlay()` | none | Conditional wrapper; shows `tl_debug` if `_tl_debug_visible`. |
| `tl_debug()` | none | Draggable panel: RenPy version, node/history counts, AST status, last node details (prompt, chosen, options, thumb size, ast_key), CFG dump button. |
| `tl_dbrow(label, value)` | `(str, str)` | Two-column label/value row for the debug panel. |

---

## Python Test Suite (`tests/`)

Run all Python tests: `python3 -m pytest tests/ -q`

---

### `tests/conftest.py`

RenPy stub, `.rpy` loader, and shared production namespace for all test files.

**Key components:**
- **RenPy stub**: mock `renpy`, `store`, `persistent` modules with minimal AST node classes; includes `show_screen`, `seen_image`, translator stub, and `renpy.ast` module stub
- **`.rpy` loader**: `load_rpy(rel_path, ns)` extracts and executes all `init [priority] python:` blocks from a `.rpy` file; requires trailing newline on last block line
- **Shared namespace (`_rpy_ns`)**: loads backend files in this order:
  1. `backend/tl_ast_utils_ren.py`
  2. `backend/tl_chapter_ren.py`
  3. `backend/tl_menu_location_ren.py`
  4. `backend/tl_menu_options_ren.py`
  5. `backend/tl_shadow_path_ren.py`
  6. `backend/tl_seen_check_ren.py`
  7. `backend/tl_saveload_ren.py`
  8. `backend/tl_assets_ren.py`
  9. `backend/tl_ghost_logic_ren.py`
  10. `backend/tl_route_logic_ren.py`
  11. `backend/tl_coverage_ren.py`
  12. `backend/tl_snapshot_cache_ren.py`
  13. `timeline_init_ren.py`
  14. `timeline_hooks_ren.py`

**Test helpers exported to tests:**
- `_tl_validate_history(history)` — cleans malformed history nodes
- `_tl_node_thumb(node, cache)` — retrieves thumbnail bytes from node or cache
- `_tl_extract_var_deltas_from_source(src)` — parses Python variable assignments
- `_tl_extract_condition_values(conditions)` — extracts variable comparisons from condition strings
- `_tl_build_var_setters(data)` — builds a mapping of variable names to their setters

---

### `tests/test_saveload.py`

**What it tests:** Save slot naming, pre-save slot naming, pre-save file lookup, `_find_slot` tier logic, history validation, and no-screenshot save dispatch.

**Run:** `pytest tests/test_saveload.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestSaveSlot` | 8 | Slot format `_ch_{NNNN}_{hash6}`, zero-padding, determinism, context/index sensitivity, empty context, large index |
| `TestValidateHistory` | 9 | Valid history unchanged, drops non-dict/missing-key/invalid-options entries, reindexes after drop, non-list input returns `[]`, empty options list |
| `TestTwoPhaseSlotConsistency` | 3 | Early and refresh writes produce same slot; refresh does not use next choice; consistency across multiple nodes |
| `TestPreSaveSlot` | 12 | Format, padding, hash length, determinism, context/index sensitivity, menu0 empty-context constant, context truncated to current index, ast_key disambiguation |
| `TestFindPreSave` | 9 | LT1 extension, plain extension, wrong hash, wrong index, slot-not-path, ast_key match/mismatch |
| `TestSalvageAstKeys` | 4 | Stale node rematched, valid node skipped, no candidate unmatched, restamp clears img_name |
| `TestFindSlot` | 8 | Tier 1 exact pre-save, Tier 2 pre-save walk, Tier 2 checkpoint, closest-wins priority, chapter-end marker, `_ch_start` fallback, no saves returns None |
| `TestSaveNoScreenshot` | 2 | `renpy.save` with `include_screenshot` gets `False`; without it, falls back to the screenshot override (no `TypeError`) |

---

### `tests/test_chapter.py`

**What it tests:** Chapter deduplication, marker existence, timeline rollback, chapter-end slot naming.

**Run:** `pytest tests/test_chapter.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestChapterDedup` | 6 | Clean dict unchanged, duplicate label keeps first, empty, single entry, three entries with one duplicate |
| `TestChapterMarkerExists` | 6 | Exact match, wrong index, wrong chapter, empty markers, multiple markers, after_idx zero |
| `TestRollbackTimeline` | 8 | Trims to after_index, keeps matching marker, drops later markers, unknown/no-marker label returns originals, rollback to zero, empty chapters dict, history/context sliced consistently |
| `TestChapEndSlotName` | 9 | Plain format `_ch_chap_{label}`, hashed format with context, different context → different slot, same context → same hash |

---

### `tests/test_shadow_path.py`

**What it tests:** Shadow path matching and consumption.

**Run:** `pytest tests/test_shadow_path.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestShadowMatch` | 8 | Match at index 0 and mid-path, no match, empty path, first match wins on duplicates, chosen_index zero valid, `ast_key` match preferred over `_location` (list and tuple backward-compat forms) |
| `TestConsumeShadowPathV2` | 13 | No match unchanged, first/middle/last entry consumed, no divergence on same choice, divergence on different choice, match mode is `ast_key`/None, tail preserved in order, empty/None path unchanged, `ast_key` backward-compat (list and tuple forms), chosen_index zero same choice no divergence |

---

### `tests/test_seen_check.py`

**What it tests:** New-content detection, seen-descriptor construction, seen-function descriptor evaluation, translator lookup, jump follow, scene-seen-name lookup, Show exclusion, say_range descriptor, and menu-option seen state.

**Run:** `pytest tests/test_seen_check.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestNodeHasNew` | 10 | All seen → False, none seen → True, partial → True, single option seen/unseen, empty options, chosen option skipped even if unseen, unchosen unseen triggers dot, no chosen_index checks all |
| `TestEvalSeenFn` | 9 | `("never",)` → False, `("say", key)` checks `_seen_ever` for string and tuple keys, key not in `_seen_ever` → False, None `_seen_ever` → False, `("label", name)` checks `renpy.seen_label`, label unseen, no fn |
| `TestMakeSeenFn` | 10 | Empty block → never; named Say → say descriptor; narrator Say with no name skipped, next Say used; Jump/Call → label descriptor; Return → never; Python node skipped, Say in block used; Return before Say → never; Scene then Say → say descriptor; Scene alone → image descriptor |
| `TestSaySeenName` | 6 | No identifier → node.name; new-Ren'Py identifier (Say and TranslateSay) → identifier; old-Ren'Py identifier with no translator entry → node.name; old-Ren'Py identifier with translator entry (Say and TranslateSay) → translated name |
| `TestFollowJumpSeenName` | 5 | Unknown target → None; label with Say → say name; label with Python then Say → say name; label with Jump before Say → None; label with no content → None |
| `TestMakeSeenFnExtended` | 10 | Multiple/two Say nodes → say_range; Show node excluded, Say survives; Show-only block → never; Show plain imspec → never; Show expr imspec → image descriptor (lower priority than Say); Scene then Say → say takes priority; Jump with no jump-follow → label; Jump with prior Say → say |
| `TestEvalSeenFnSayRange` | 6 | say_range: first not in seen → False; first in seen, last not → False; both in seen → True; single-name shortcut; tuple keys both seen; tuple keys first absent |
| `TestFindSceneSeenName` | 8 | Say node directly → name; Say after Python → name; hits Jump/Return/Menu before Say → None; runs out of nodes → None; max hops exceeded → None; None start → None |
| `TestOptionSeen` | 4 | Persistent chosen → True; persistent chosen miss → False; no location → False; index out of range → False |

---

### `tests/test_ghost_logic.py`

**What it tests:** Condition-variable extraction and prettification, region parsing for branch clustering, taken-branch resolution, if-run collection and partitioning, branch notification tiers, seen-fn caching, and ghost-node AST caching.

**Run:** `pytest tests/test_ghost_logic.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestExtractVarsFromConditions` | 13 | Single/multiple equality vars, `and`-joined vars, True/False sentinels skipped, function calls excluded, uppercase excluded, bare truthy/not var, camel-case var, string-literal content not picked up, empty conditions, Ren'Py builtins excluded |
| `TestPrettifyVar` | 7 | `mc_`/`flag_`/`is_`/`has_` prefix stripped, no prefix, single word, single-letter `mc_` var |
| `TestPrettifyCondition` | 7 | True → "else", snake_case var prettified, string literal value unquoted (single/double), full condition format, keyword/uppercase not prettified |
| `TestParseRegions` | 12 | Simple/numeric equality, `or` produces two regions, `and` merges region, non-equality operator/complex expression/True/else/empty/syntax-error → None, string/numeric comparator captured |
| `TestExtractCompareLiterals` | 10 | Equality string/numeric literal, greater-than numeric, compound `and` extracts both, no compare node/malformed/True/else/empty → empty list, return type is list |
| `TestShouldCluster` | 6 | Disjoint values same var clusters, overlapping values/no shared vars/no regions/unparseable/True sentinel → no cluster |
| `TestGetTakenBranch` | 6 | First-entry True literal, first true condition wins, second entry taken when first false, all false/empty entries/eval exception → None |
| `TestBranchExitsBeforeNext` | 5 | Jump/single-jump at end → True, return at end → True, non-exit node/empty block → False |
| `TestCollectIfRun` | 6 | Single parseable if, chained parseable ifs, stops at non-if next, stops when payload is None, run payload has `ast_key` and affecting vars |
| `TestPartitionIfRun` | 5 | Empty run, single payload one group, mutually exclusive payloads cluster, non-exclusive payloads split, all-branches-exit forces cluster |
| `TestNotifyBranch` | 7 | All seen → suppress; pre_taken_seen=False → "New path"; taken seen + locked alt → icon-only ⎇; standalone if (taken_index=None) + locked branch → icon-only; standalone if, all seen → suppress; index-based comparison (equal tuples at different indices) correctly excludes only taken branch |
| `TestSeenFnCache` | 8 | None block → never, not cached; result matches underlying fn; cache populated after first call; underlying fn called only once for same block; different blocks get separate entries; same block object returns cached value; empty block → never |
| `TestGhostNodeCache` | 4 | AST cache written after emit, store dict has only slim fields, `_ghost_ast` returns correct data, second emit with same key does not overwrite |

---

### `tests/test_route_logic.py`

**What it tests:** Route var formatting, pending-change flush, menu-snap flush, consumed check, chip filtering/ordering, `Python.execute` filename filter, and AST-block walking.

**Run:** `pytest tests/test_route_logic.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestFormatNumericChange` | 6 | Increase by 1 (no magnitude); increase by 3 (shows magnitude); decrease by 1; decrease by 2; integer delta strips `.0`; fractional delta preserved |
| `TestFlushVarChanges` | 7 | No pending → no-op; shows screen when enabled; no notification when flag disabled; clears pending when disabled and after flush; numeric/non-numeric var uses arrow format |
| `TestFlushMenuSnap` | 7 | No snap → no-op; init var (was None) → emits notification + adds to recently_changed; non-init var (was non-None) → skipped; init var adds to recently_changed; numeric var → arrow format; snap cleared after flush; no notification when flag disabled |
| `TestVarConsumed` | 5 | if_count 0 → False; seen below total → False; seen equals total → True; seen exceeds total → True; var not in if_count → False |
| `TestBuildRouteChips` | 15 | if_count 0 → excluded; None/list value → excluded; consumed + at default → hidden; changed from default → shown; no default set → shown when assigned; ghost-highlighted or recently-changed at default → shown; assigned/ghost/recently-changed var always shown; ghost vars ordered before non-ghost; within-group ordered by if_count desc; chip value matches store; ghost highlighting reads affecting vars from cache |
| `TestPythonExecutePatched` | 5 | game/ script (with and without `game/` prefix) → diff processing happens; mod file → bypassed; non-game/ file → bypassed; replaying=True → bypassed |
| `TestWalkAstBlocks` | 8 | If node visited, Say inside If visited, Menu node visited, already-seen node not revisited, non-label nodes ignored, Ren'Py-internal label excluded, empty nodes list, multiple labels all visited |

---

### `tests/test_assets.py`

**What it tests:** Node thumbnail retrieval priority, asset thumb cache key generation, ATL-expression asset resolution, and persistent-to-game thumb cache migration.

**Run:** `pytest tests/test_assets.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestNodeThumb` | 5 | `thumb_bytes` on node takes priority, falls back to persistent cache by `ast_key`, returns None when both missing, bytes preferred over cache, cache miss with key returns None |
| `TestAssetThumbDisplayCacheKey` | 2 | Key includes img_name/width/height/fit_mode, defaults to 320×180 cover |
| `TestResolveAssetFileATL` | 5 | Single-frame ATL resolves first image, multi-frame ATL resolves first image, non-loadable expression skipped, result is cached, plain image still resolves |
| `TestThumbCacheMigration` | 6 | Migrates thumb cache and asset thumb cache from persistent, skips migration when persistent empty, merges into existing game cache, skips migration when attr absent, migration is idempotent |

---

### `tests/test_menu_location.py`

**What it tests:** Script-path normalization, and menu site key derivation from `namemap` lookups, `_location` tuples, and history nodes.

**Run:** `pytest tests/test_menu_location.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestNormalizeScriptPath` | 6 | Already-prefixed path unchanged, no-prefix path gets `game/` prefix, `.rpyc` suffix stripped, both prefix and `.rpyc`, bare filename with no slash unchanged, non-string returned as-is |
| `TestMenuSiteKey` | 4 | Returns normalized tuple, already-prefixed path, missing file_path/line_no returns None |
| `TestLocationMenuAstKey` | 2 | Non-tuple returns None, `namemap` miss returns None |
| `TestLocationMenuSiteKey` | 3 | Falls back to `_location` file/line, short `_location` tuple returns None, non-tuple returns None |
| `TestNodeMenuSiteKey` | 4 | Uses `ast_key`, falls back to `_location`, non-dict node returns None, no `ast_key` and no `_location` returns None |

---

### `tests/test_menu_options.py`

**What it tests:** Choice entry filtering, index resolution, return value lookup, choice-return population, and `record_after` identity.

**Run:** `pytest tests/test_menu_options.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestValidChoiceEntries` | 1 | Caption-only (None value) entries filtered, order preserved |
| `TestChoiceEntryForIndex` | 2 | Valid index retrieves entry, out-of-range returns None |
| `TestChoiceIndexFromReturnValue` | 2 | Index-based match preferred with duplicate labels, `ChoiceReturn.value` attribute fallback |
| `TestPopulateChoiceReturns` | 1 | Fills array with `ChoiceReturn` objects by valid index |
| `TestRecordAfter` | 2 | Index preferred when labels repeat, legacy label fallback still works |

---

### `tests/test_cf_adapter.py`

**What it tests:** `RenpyFlowGraph` control-flow graph: edge types, successors/predecessors, cycle detection, SCC computation. 78 tests.

**Run:** `pytest tests/test_cf_adapter.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestStraightLine` | 7 | Sequential edges, entry points, terminal nodes |
| `TestIfWithElse` | 4 | `if_arm` edges for both arms, no `if_fallthrough` when else present |
| `TestIfWithoutElse` | 4 | `if_arm` + `if_fallthrough` to post-if |
| `TestMenu` | 4 | `menu_arm` edges, post-menu predecessors |
| `TestEmptyArm` | 4 | Empty arm edge deposits directly to post-if |
| `TestJumpCrossLabel` | 4 | `jump` edge to target label entry, no sequential after jump |
| `TestStringNext` | 2 | String `next` field resolves to label entry |
| `TestCallReturn` | 4 | `call` to callee entry, `return` wired to post-call, no sequential after call |
| `TestSimpleCycle` | 7 | Cycle header detection, back-edge marking, forward edges not marked, hub SCC membership |
| `TestMultiLabelCycle` | 7 | Inter-label cycle, back-edge from arm back to hub, SCC contains arm statements, exit/end-label not in SCC, arm label entry |
| `TestUserStatementHub` | 8 | `screen_jump` edge type, back-edges from both arms, hub SCC membership |
| `TestNamedEmptyBlockLabel` | 4 | Empty label resolves through `next_label` chain; jumps to empty label reach menu |
| `TestNestedIfInMenuArm` | 9 | If inside menu option, multi-path post-menu predecessors, `stmt_at` population |
| `TestCallMultipleReturns` | 4 | Multiple return paths wired to same post-call |
| `TestStmtAt` | 6 | All nids in `stmt_at`, types correct for all statement types |

---

### `tests/test_ast_walk.py`

**What it tests:** `_walk_ast_blocks` state threading and current-label tracking, and `_build_menu_scene_index` scene-before-menu bookkeeping.

**Run:** `pytest tests/test_ast_walk.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestWalkAstBlocksStateful` | 6 | Initial state passed to first node, defaults to None, state threads sequentially through block, child block inherits state at branch point, branch state does not leak past the If, multiple If branches each inherit the same state |
| `TestWalkAstBlocksCurrentLabel` | 4 | Visitor receives label name, two labels give correct names, If branch inherits label name, menu-option block inherits label name |
| `TestBuildMenuSceneIndex` | 10 | Show before Menu recorded, no scene before Menu not recorded, scene updates between menus, Say between Show/Menu does not reset scene, scene in If branch does not leak to Menu after If, scene before If carries into Menu after If, Menu inside If branch gets branch scene, existing entry not overwritten, Ren'Py-internal label excluded, mod file excluded |

---

### `tests/test_coverage.py`

**What it tests:** `_build_coverage_index` seen-descriptor accumulation per label.

**Run:** `pytest tests/test_coverage.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestBuildCoverageIndex` | 12 | Single/two entries produce descriptors, descriptor is not `("never",)`/is a tuple, `("never",)` descriptor excluded, empty block skipped, no nodes produces empty, non-label nodes ignored, Ren'Py-internal/mod file excluded, nested If inside If block, multiple labels accumulate |

---

### `tests/test_snapshot_cache.py`

**What it tests:** `_tl_make_cache` snapshot-cache construction and `_freeze_roots` reference-sharing behavior.

**Run:** `pytest tests/test_snapshot_cache.py -v`

| Class | Tests | Covers |
|-------|-------|--------|
| `TestMakeCache` | 4 | Returns `TLSnapshotCache` instance, menu/chapter are plain dict (not RevertableDict), menu/chapter start empty, `last_roots` starts None |
| `TestFreezeRoots` | 6 | Immutable values shared by reference, unchanged mutable value reuses prior frozen copy, changed mutable value gets its own frozen copy, frozen copy never aliases the live object, new key not in prior snapshot gets frozen, first-ever capture has no prior snapshot |

---

## RenPy In-Game Test Runner (`timeline_tests_ren.py`)

Tests RenPy-dependent behavior that cannot be run outside the engine.

**Trigger:** Press **Shift+F9** during gameplay.

**Output:** Written to `renpy-chronology-mod/debug.txt` via `_tl_log()`; in-game toast shows pass/fail count.

**Suites (47 total):**

| Suite | Tests | Covers |
|-------|-------|--------|
| `persistent` | 8 | Persistent and `renpy.game` state initialized as correct types; thumb caches empty after migration |
| `store_defaults` | 8 | Store variables exist with correct types and initial values |
| `hooks` | 3 | `exports.menu` and `store.menu` wrapped exactly once |
| `save_slot` | 5 | Slot format, determinism, context/index sensitivity |
| `thumbnail` | 5 | Returns bytes or None, valid PNG header, non-empty bytes, exceptions handled |
| `thumb_cache` | 6 | Write/read-back, eviction keeps at max, newest entries preserved, oldest dropped |
| `record_pipeline` | 13 | `_tl_record_before` → `_tl_record_after` full flow: node dict, options, index, context, `chosen_index`, `ghost_nodes` reset |
| `lists_append_in_place` | 6 | `_tl_record_before`, `_tl_record_after` and `_tl_chapter_label_cb` append to `_tl_history`, `_tl_context`, `_tl_chapter_markers` in place (same list object). Chapter checks skip without a chapter callback |
| `locked_options` | 5 | Locked options excluded from a menu node's options; available options and count reflect only unlocked entries |
| `option_filtering` | 9 | Menu option condition evaluation: bool/string conditions, unconditional entries, all-locked returns None, `block=None` prompt-vs-option distinction |
| `node_has_new` | 5 | New content detection via `ChoiceReturn` (live and crash-safe fallback) |
| `validate_history` | 4 | Malformed entries dropped, reindexed, exceptions handled |
| `heal_restarting_screens` | 6 | Healing screens left in a restarting state after a jump: only stale screens are healed, `restart_interaction` called once, no-op when nothing is stale |
| `chapter_store_defaults` | 3 | Chapter feature store variables exist with correct types |
| `chapter_marker_dedup` | 5 | Duplicate marker at same position detected; different position not seen; exceptions handled |
| `chap_end_slot_name` | 4 | Hashed format, prefix, context-sensitive, deterministic |
| `shadow_path_defaults` | 1 | Shadow path store variable initialized to list or None |
| `shadow_path_consume` | 3 | `_shadow_orig_chosen` stamped on divergence; path trimmed to tail; exceptions handled |
| `shadow_path_no_diverge` | 4 | No divergence flag when the same choice is made; path consumed to None; exceptions handled |
| `shadow_path_validate` | 4 | Corrupted shadow path reset to None; valid list and None preserved; exceptions handled |
| `on_game_start` | 5 | `on_game_start` hook clears stale replay state and saves the initial `_ch_start` slot |
| `on_load` | 6 | `on_load` hook: stale replay state cleared, menu-branch and chapter-branch shadow path staging |
| `interact_callback_var_flush` | 4 | Interact callback flushes pending variable-change notifications when enabled, discards silently when disabled |
| `log_truncation` | 8 | Rollback log truncation for save: full save preserved before truncation, log correctly restored after, truncated save smaller than full |
| `snapshot_cache_save_round_trip` | 10 | Writes a real save via `renpy.save()` to a private slot, reads the file back with raw `zipfile`/`pickle` (never `renpy.load()`), and asserts: the cache comes back as a plain dict (no mod class, issue #1a), menu/chapter counts match the live cache, every snapshot has the roots/ctx/rollback_limit shape, and no object shared by reference across cached snapshots carries divergent content at different appearances |
| `pre_save_slot` | 9 | Pre-save slot naming: hashed format, deterministic, distinct from post-choice slot, index/context sensitive |
| `jump_uses_pre_save` | 5 | Jump-to-node uses the pre-save slot when available: `load_slot` set to the matching pre-save slot for the target index |
| `cache_not_in_get_roots` | 9 | Snapshot cache lives on the log object, not inside roots; menu/chapter entries have valid roots, context, and resolvable labels |
| `save_loads_without_mod` | 4 | Live state pickled as `renpy.save` does holds no `store.<name>` bound to mod code (unpickled with mod names stubbed); normal load still restores a `TLSnapshotCache` with its entries |
| `saves_on_disk_mod_free` | 5 | Read-only scan of every `.save` in every active save folder: walks each `log` pickle's global opcodes (no unpickling) and fails on any file referencing mod classes/functions, until each is re-saved. The `debug.txt` report (`tl_find_unportable_saves`) must list exactly the same files. Nothing is written, renamed or re-signed |
| `cache_transfer` | 4 | Snapshot cache transferred to a new `RollbackLog` on rollback: menu and chapter entries preserved |
| `unfreeze_builds_rollback_log` | 10 | Unfreeze builds a valid `RollbackLog`/`Rollback` pair: field contract, `rollback_limit` legacy fallback, context copied not aliased |
| `snapshot_ctx_isolation` | 6 | Repeated unfreeze calls on the same snapshot never share or mutate each other's decoded context |
| `snapshot_roots_isolation` | 4 | Unfreeze returns a roots dict copy; mutating it never leaks back into the cached snapshot |
| `snapshot_capture_isolation` | 5 | `_tl_capture_snapshot` isolation: a live-store mutation made after capture never leaks back into the cached snapshot's frozen roots |
| `capture_snapshot_contract` | 9 | `_tl_capture_snapshot` returns exactly `{"roots", "ctx", "rollback_limit"}`; `ctx.interacting is False`; `rollback_limit` matches the live log at capture time |
| `capture_snapshot_reuses_unchanged_values` | 6 | Two captures back to back: every value unchanged between them is the *same object* in both snapshots' roots; only the value that actually changed gets its own distinct frozen copy — the core reference-sharing contract |
| `unfreeze_live_path` | 16 | `_tl_unfreeze_from_snapshot` on a live-shaped snap: full `Rollback`/`RollbackLog` field contract (`checkpoint`, `hard_checkpoint`, `stores={}`, `objects=[]`, `label="_after_load"`), decoded roots/ctx are copies not aliases of the snap's own values (which may themselves be shared with other cache entries) |
| `unfreeze_live_repeat_isolation` | 5 | Unfreezing the same cached snap twice never cross-contaminates, even if the caller mutates what the first call returned |
| `unfreeze_legacy_direct` | 14 | `_tl_unfreeze_legacy` (pre-blob deepcopy path) preserves its original behavior exactly, called directly; includes a hard-fail sub-test (a `threading.Lock()` value that cannot be deepcopied) asserting the exception propagates rather than falling back to a live/aliased reference |
| `unfreeze_dispatch_routes_by_shape` | 4 | `_tl_unfreeze_from_snapshot` routes purely on shape — live-shaped snaps never touch `snap["context"]`, legacy-shaped snaps never touch a nonexistent `snap["ctx"]` |
| `valid_snap_shapes` | 9 | `_valid_snap` (`tl_saveload_ren.py`) accepts both the live shape and the legacy shape, rejects everything else — enumerated case by case |
| `snapshot_cache_mixed_shapes` | 8 | A cache holding both a legacy-shaped and a live-shaped entry at once (real post-upgrade state) retrieves and unfreezes both correctly through the public path, using `.menu`/`.chapter` attribute access |
| `snapshot_no_live_aliasing` | 3 | No cached snapshot shares an object reference with live game state. Deeply immutable live roots (all-immutable tuples/frozensets, via `tl_deeply_immutable`) are skipped |
| `jump_staging` | 7 | Jump staging sets the `replaying` flag, `replay_target`, `replay_path` with `ast_key` entries, and a recovery slot |
| `jump_empty_shadow` | 2 | Jumping to the last node produces no shadow path entries |
| `cancel_jump` | 6 | Canceling a jump clears all replay state and returns the recovery slot as the load slot |
| `jump_chapter_staging` | 6 | Chapter-jump staging uses `replaying=False` as the shadow signal; `replay_path` entries all at or after the target index |
| `ghost_gate_guards` | 6 | Ghost node emission is gated: blocked while replaying or skipping |
| `ghost_on_if_execute` | 11 | Ghost node created and cached on If-branch execution: `ast_key`, `taken_index`, `branch_imgs`, `cluster_with_prev`, persistent cache entry |

---

## Tools

### `tools/cf_adapter.py`

Builds a statement-level directed graph from the Ren'Py JSON AST dump with typed edges, back-edge detection, and Tarjan SCC for cycle identification. Used as a foundation for offline analysis tools.

**Class:** `RenpyFlowGraph(ast: dict, start: str, stop: str | None = None)`

**Public API:**

| Member | Type | Description |
|--------|------|-------------|
| `successors(nid)` | method | Returns `list[(nid, edge_kind)]` — outgoing edges from `nid`. |
| `predecessors(nid)` | method | Returns `list[(nid, edge_kind)]` — incoming edges to `nid`. |
| `label_entry` | property (dict) | Maps label name → first statement's nid. |
| `stmt_at` | property (dict) | Maps nid → statement dict. |
| `is_back_edge(src, dst)` | method | Returns True if `(src, dst)` is a back-edge (detected via DFS coloring). |
| `cycle_headers` | property (set) | Nids that are destinations of back-edges (cycle entry points). |
| `hub_scc` | property (dict) | Maps each cycle header nid → set of nids in its strongly connected component. |

**Edge kinds:**
- `"sequential"` — normal statement-to-statement control flow
- `"if_arm"` — If node to a condition arm entry
- `"if_fallthrough"` — If node directly to post-If when no else arm
- `"menu_arm"` — Menu node to an option arm entry
- `"jump"` — Jump statement to target label entry
- `"call"` — Call statement to callee label entry
- `"return"` — Return statement to post-Call node (computed in pass 3)
- `"screen_jump"` — UserStatement to screen-targeted label

**Build passes (all iterative, no recursion):**
1. **Pass 1 — label discovery:** BFS from `start`; resolves empty-block labels by following `next_label` chains
2. **Pass 2 — edge collection:** walks all reachable blocks; collects typed edges and populates `stmt_at`
3. **Pass 3 — Return wiring:** BFS from each callee entry finds all reachable Return nodes and links them to post-Call nids
4. **Pass 4 — back-edge detection:** iterative DFS with grey/black coloring; grey→grey edge is a back-edge
5. **Pass 5 — Tarjan SCC:** iterative Tarjan algorithm; cycle headers are destinations of back-edges

**nid format:** Derived from `tuple(stmt["name"])` when present (gives `(filename, serial, line)`); falls back to `(filename, line)` from `linenumber`/`line` fields; last resort is a sequential counter `("_seq", n)`.

---

## Supporting Files

### `game-chapters/`

Per-game chapter definition files. The file named in the mod config is loaded at startup by `_tl_load_chapters()`.

**JSON format:**
```json
{
    "_comment": "Ignored — any key starting with _ is skipped",
    "Chapter Display Name": "renpy_end_label",
    "Another Chapter": "another_end_label"
}
```

**Rules:**
- Keys starting with `_` are ignored (metadata/comments)
- Values are RenPy label names at the chapter's narrative end
- Duplicate labels are silently dropped; first occurrence wins
- Absent or unparseable file disables chapter indicators gracefully

**To find a label name:** Open the RenPy console (Shift+O) and run `renpy.game.context().current`.

**Shipped files:**
- `sample.json` — template shipped with base releases
- `imperial-chronicles.json` — Imperial Chronicles chapter mapping
- `shutupanddance.json` — ShutUpAndDance chapter mapping

---

### `cfg/full_ast.json`

Full game AST in JSON form. Generated by calling `_tl_cfg_dump_ast()` from the debug overlay or in-game console. Source of truth for offline analysis tools.

---

### `debug.txt`

Runtime log written by `_tl_log()`. Appended to each session. Contains errors, key state transitions (jump start/load, replay resume, AST map build, save failures), and profiling output when `TL_PROFILE_TIMELINE = True`. Safe to delete — recreated on next session.