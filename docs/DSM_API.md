# API between ui/cleanname.js and cleanname.dsm.service (via api.cgi)

Envelope: `{"success": true, "data": ...}` or `{"success": false, "error": {"code", "message"}}`, always HTTP 200.
Read = GET `api.cgi?action=X&param=..`; write = POST `api.cgi?action=X`, JSON object body. Header X-SYNO-TOKEN always.
One working list (one Session) for the service, shared by every open window. Paths are absolute strings. Times are
epoch seconds (float). Sizes are bytes.
Error codes the UI may test: `busy` (a job is running), `stale` (list changed since the UI read it), `forbidden_path`,
`invalid`, `not_found`; plus the CGI's `not_logged_in`, `not_admin`, `service_down`...

The model is the Mac app's: the list is the content of the **shortcuts** (`settings.bookmarks`). Nothing is checked by
default. The list is kept in the analysis cache, so it is there at once after a restart of the service.

## Jobs
Actions marked `-> job` start a background job and return `{"job": <int id>}` at once (`{"job": null}` when nothing had
to run). The UI polls `status` every second until `job` is null, then reads `last`.

## Reads
- `status` -> `{version, revision, job: null | job, last: null | last, shortcuts: [shortcut], pending: {files, folders},
  watch: str, watch_active: bool}`
  - job: `{id, kind, phase, done, total, files, folders, found, shortcut, shortcut_index, shortcut_count, current,
    started_at, phase_started_at, cancelling}`.
    `phase`: `starting | scanning | analyzing | looking up | planning | saving | applying | undoing | measuring | cleaning`.
    `done/total`: progress of the phase (`total` 0 = unknown). `files`/`folders`: read so far by the job. `found`: media
    items found so far. `shortcut`: path being read ("" when none), `shortcut_index` from 1. `current`: name of the last
    file or folder handled (just a name or a short relative path, "" when none).
  - last: `{id, kind, ok, cancelled, code, message, details: [str]}`. `message` is one ready-to-display sentence;
    `details` lists failed/skipped operations.
  - shortcut: `{path, name, count (media groups to rename), scanned: bool, verified_at: float|null, available: bool,
    magic: bool}`
  - `revision` grows whenever the list changes.
- `browse` `path` ("" = shared folders) -> `{path, folders: [{path, name, readable}]}`, writable folders only
- Rows and folder rows of `items` leave out every field at its default (false, 0, "", [], null), except `id`, `name`,
  `depth`, `status`, `status_label`. Answers over 100 KB are gzipped when the browser accepts it.
- `items` -> `{revision, pending: {files, folders}, counts: {total, ready, review, error, unchanged, excluded, ignored},
  rows: [row], folders: [folder_row]}`: the whole list; the UI filters it (shortcut, type, status, search).
  - row (Files view, depth-first order): `{id, depth, folder: bool (folder row), is_dir, count (files below, 0 = none),
    origin (shortcut path), name, folder_path (current parent), new_name (path relative to what makes the change readable,
    "" when unchanged), type (content type key or ""), type_label, types: [type filter keys the row belongs to],
    can_type, can_rename, checkable, checked, status (key), status_label, ignored: bool, added: float|null,
    size: int|null, message, problems: [{cause, solution}]}`
  - folder_row (Folders view): `{id, origin, name, folder_path, new_name, checkable, checked, status, status_label, message}`
- `actions` -> `{revision, collections_active: bool, tabs: [{key, title, explanation, actions: [{id, media, folder, text,
  hint, fixable, origin, path, item_ids: [str]}]}]}`: tabs in the Mac order, only the ones with an action (plus
  Collections, always). `id` is valid for this `revision` only.
- `sizes` `path` ("" = every shortcut) -> `{path, measured_at: float|null, missing: [shortcut paths never measured], root:
  null | node}`; node = `{name, path, size, is_dir, children: [node]}`, 4 levels deep, biggest first. `path` may be any
  folder inside a shortcut (zoom).
- `cleanup` -> `null` | `{id, scanned, partial, partial_reason, warnings: [str], notes: [str], default_action:
  "quarantine"|"delete", groups: [{level, title, categories: [{key, title, entries: [{id, name, location, size, is_dir, rule,
  action_label, selected}]}]}], protected: [{name, location, rule}], errors: [{name, location, message}]}`: the last detection
  (`selected` = the Mac app's default selection). null when there is none or files moved since.
- `quarantine` -> `{roots: [{root, files, size}]}`
- `history` -> `{batches: [{id, created_at, kind, done, failed, skipped, complete, undone, undoable}]}` newest first, 200 at most
  (cleanup batches included: Undo restores them from the quarantine; permanently deleted ones are not undoable)
- `history_detail` `id` -> `{id, ops: [{source, target, state, message}]}`
- `watch` -> `{paused, status, folders: [folder], errors: [str], entries: [{id, path, state, message, batch_id, updated}],
  events: [{at, level, path, message}] (50 last, newest first)}`; folder = `{path, type, destination, collections, preset, enabled}`
- `settings` -> `{values: {preset ("" = custom), movie_folders, title_case, word_separator, colon_replacement, collections_mode,
  collections_sort, online_enabled, language, replace_episode_titles, cleanup_action}, token_set: bool,
  choices: {preset: [[value,label]], title_case, word_separator, collections_mode, collections_sort, cleanup_action,
  content_type, type_filter, status_filter, watch_type, watch_preset}}`
- `probe`

## Writes
- `shortcut_add` `{path, magic: bool}` adds the folder and reads it. `magic`: also a watched folder of type `auto`. -> job
- `shortcut_remove` `{path}`: out of the list (no file is touched; a magic folder is no longer watched) -> `{}`
- `refresh` `{paths: [str]}` (`[]` = every shortcut) reads the shortcuts again. -> job
- `edit` `{ids: [str], name: str|null, type: str|null}`; an absent key = unchanged, null = back to automatic; `name` needs
  exactly one id. -> job
- `ignore` `{ids: [str], value: bool}` -> job
- `check` `{ids: [str], value: bool}` -> `{checked: {id: bool}, pending, revision}`: `checked` holds every row and folder row
  whose state changed and every requested id. `revision` grows (another open window must reload); the actions and their ids
  stay valid: `fix` is sent with the new `revision`.
- `apply` `{revision, pending: {files, folders}}` as shown to the user; `stale` when either differs. -> job
- `fix` `{revision, ids: [action id]}`: what Fix does on the Mac: solves the errors (names in the list only) or applies the
  items of these actions. -> job
- `cancel` `{}` -> `{}`
- `undo` `{id}` -> job
- `size_scan` `{paths: [str]}` (`[]` = every shortcut) measures the folders. -> job
- `cleanup_scan` `{paths: [str]}` (`[]` = every shortcut): detection only. -> job
- `cleanup_run` `{id, entries: [entry id], action: "quarantine"|"delete", confirm}`: `confirm` must be `"DELETE"` for `delete`,
  is ignored for `quarantine`; `stale` when `id` is not the last detection. -> job
- `quarantine_empty` `{roots: [str], confirm: "DELETE"}`: PERMANENT. -> job
- `watch_save` `{folders: [folder]}` whole list; `invalid` with the reasons when one is refused (nothing saved) -> the new `watch` answer
- `watch_retry` `{id}`, `watch_accept` `{id}`, `watch_pause` `{value: bool}` -> `{}`
- `settings_save` `{values: {...changed keys only...}, token: str (absent = unchanged, "" = delete)}` -> `{job}`
