# repos

Repositories and projects: ids, clones, adding, renaming, deleting.

## `ccbridge/termrepos.py`

- Terminal tab repos (Contract C): registry, checks, rename status.
- `create(parent="~")`: under the flock `~/.ccbridge/term/repos.lock` takes the first free `<parent>/new-repository[-N]` by `os.mkdir` (atomic), `git init` (branch main, no hooks, no signing) + one
  empty commit authored and committed as Ve, registers it in `repos.json` (`{"repos": [{"name", "path", "created_ts"}]}`, 0600, temp file + `os.replace`; dir via `termsess.term_dir`, its real-home
  guard);
- any failure removes only the folder it made.
- `extra_repos()`: registered rows whose folder exists, newest `created_ts` first, each with its `rename` status when one is recorded.
- `page_fields(path, rows)`: what `/api/term/repos` adds to a repo's entry.
- `PANES` is `termsess.PANES` (0..7, review R2 B01).
- `check_name` (kebab-case, <= 64), `resolve` (path, or a registered name), `known_paths` / `known`, `_refusal` (not a dir, same name, destination exists, `in_use`, another git worktree);
- `in_use` (shared with `termdelete`: not registered / a task's repo / in `sessions.json`, ccbridge's checkout or home, an open task whose repo / workdir is inside it or around it, a live job whose
  cwd / repo is inside it or around it (review R3 F3); `_inside` = `termguard.inside`, by identity too (R3 F2));
- `worktree_refusal(real, what)` (other git worktrees: rename and delete, R3 F4);
- `_finish_stale()` (`termdelete.finish_stale` at the top of `extra_repos` and `create`, never raises);
- `_log_to(file, line)` (`rename.log`, `delete.log`);
- `pane_keys` (sha256(real path)[:12] and the real path), `pane_dir_path` (= `termsess.pane_dir` without creating it), `from_pane`, `helper_env` (no kill tag / host tag / token / pane var).
- Rename status (N2): `term/rename_status.json` keyed by real path, `put_status` (caller holds the flock) / `set_status`;
- `rename_status(path)`: renaming | renamed | failed | partial + reason, a "renaming" whose owner is dead (`termguard.owner_alive`: pid + start time) reads as failed ("died mid-rename"), a "renamed"
  older than `STATUS_KEEP` (1 day) is dropped;
- a "deleting" mark (`termdelete`) whose owner is dead reads as none;
- `renaming(path)`: a live renaming or deleting (what `termsess.start` checks).
- `rename` / `helper_main` delegate to `termrename`.
- Tests `tests/test_termrepos.py`, `tests/test_termrename.py` `register(real)` adds a registry row (Eureka pane);
- `in_use(real)` names open REQs, so rename / delete refuse while one is open.

## `ccbridge/termdelete.py`

- `repo delete` and the page's delete (Ve: every repo can be deleted, always to the Trash, never `rm`).
- `delete(path, *, confirm_name, mover=None, from_cli=False)`: `termrepos._finish_stale()`, then `check` (`termrepos.resolve`, `confirm_name` == the real folder's basename, `refusal`, and the folder's
  (dev, ino) from `termguard.folder_ident`, opened `O_NOFOLLOW`).
- `refusal(real, *, from_cli, token)`: not an existing directory;
- `termguard.path_refusal` (`/`, `$HOME` and its ancestors, volume roots, the macOS folders, the `protected()` paths, all by identity);
- `busy` (a live renaming / deleting record, this process included, unless it carries this call's token: R3 F9);
- `from_cli` and `own_pane`;
- `termrepos.in_use` (both directions);
- another existing known repo inside it (R3 F3);
- `termrepos.worktree_refusal`.
- `_do_delete`: under `resources.lock()` + the registry flock re-check and mark "deleting" with `termguard.owner_fields()` (pid, pstart, token) + `ident`;
- a previous renaming / deleting record is never kept for restoring;
- `_stop_panes` (termrename's: panes 0..7, both key forms) outside the locks;
- under both locks re-check, stop the panes again, `termguard.same_folder` (no symlink, realpath unchanged, same lstat dev/ino: R3 F1), `_set_aside` BEFORE the move (pane dirs and `sessions.json`
  entries under every recorded spelling of the folder (`termrename.spellings_of`, kept in the record as `aliases` for `finish_stale`) and, unless another known repo shares the file
  (`termrename.namesake_of`: only a folder that differs by identity counts, as APFS ignores case), the per-name override / reports / notes go to `term/deleted/<stamp>-<name>-XXXX/`, planned moves
  first in its `manifest.json`; R3 F5), `kept` written into the record, `mover(real)` (default `trash`: `finder_trash` = `osascript` Finder `delete` with the path as argv, checked: source gone and the
  returned Trash path exists; `FinderRefused` only for a fast recognised "not allowed" error (`NOT_ALLOWED`, e.g. -1743) -> `home_trash`: `~/.Trash/<name>`, `<name> <H.M.S>`, `<name> <H.M.S>-N`, by
  `renamex_np(RENAME_EXCL)`; `FinderTimeout` (`FINDER_TIMEOUT`) -> no fallback, "Finder did not answer, nothing was moved; check the Trash, then retry" (R3 F10); `FinderFailed` otherwise, no
  fallback);
- a failed move runs `_restore(kept)` (idempotent);
- after the move the registry rows go and the record is dropped.
- Every write to the record is checked against the call's token (`_own`);
- on failure only the call's own record is dropped (a previous renamed / failed record restored when nothing moved).
- `finish_stale()`: a "deleting" record whose owner is dead: folder gone or another (dev, ino) -> registry rows dropped + `_set_aside` again (idempotent);
- the same folder -> `_restore(kept)`;
- the record dropped.
- `dirty(real)`: `git status --porcelain` (timeout `DIRTY_TIMEOUT`) -> True / False / None;
- `preview(path)` -> {name, path, dirty, refusal} for the page's dialog.
- Every outcome in `~/.ccbridge/term/delete.log`.
- Tests `tests/test_repo_delete.py`, `tests/test_repo_delete_r3.py` (`repo_delete`, `finder_timeout`)

## `ccbridge/termguard.py`

- guards of delete / rename (review R3).
- `ident` / `chain` / `inside(p, root)` / `same` / `related`: "is", "lies inside", "contains" by real-path string or by (st_dev, st_ino) of the path and its ancestors (APFS ignores case and
  normalisation; `realpath` keeps them).
- `protected()` (ccbridge's checkout / home / tasks / jobs / worktrees, frozen source, beacon_home, `~/.claude`, `CLAUDE_CONFIG_DIR`: neither be, contain nor lie inside);
- `system_folders()` (`USER_FOLDERS` under `$HOME`, `SYSTEM_FOLDERS`: neither be nor contain);
- `path_refusal(real)` (those, `/`, `$HOME` and its ancestors, `os.path.ismount`, `/Volumes/<x>`);
- `folder_ident` (`O_DIRECTORY|O_NOFOLLOW` + fstat), `same_folder(real, want)`.
- `owner_fields()` (pid, `pstart` = `jobs.proc_start`, cached for this process, uuid token), `owner_alive(rec)` (pid alive and, when recorded and ps can tell, the same start time).
- `listable(path)` (existing directory and not `never_listed`: the Terminal tab's rule), `unlisted_why`, `repo_key(path)` (sha256 of the real path, 12 hex; `webterm.repo_key` calls it).
- Tests `tests/test_repo_delete_r3.py`

## `ccbridge/termforget.py`

- the task history of a repo path to the Trash.
- `find(path)` (dossiers whose `repo` is the path: normalised, real path or identity), `refusal` (not absolute, still `listable` for a standalone forget, open dossier, live job, nothing found),
  `move_history` (under `resources.lock()`: `os.rename` of the dossier dir, its run dir (directly under the configured runs root, named by the task id), job dirs (under `jobs_dir`) and
  `<worktrees_dir>/<id>` into ONE new `~/.Trash/ccbridge history <name> <yyyy-mm-dd HH.MM.SS>[-N]` + `manifest.json`; an item that cannot be renamed is reported in `failed`, never copied; registry
  rows dropped; moves logged to `delete.log`), `forget` / `preview` / `web_forget` (`POST /api/term/repos/forget`), `history_after_delete` (called by `termdelete.delete` once the folder moved; its
  failure is `history_error`).
- Tests `tests/test_repo_forget.py`, `tests/test_webterm_forget.py`

## `ccbridge/termrename.py`

- `repo rename`.
- `rename(path, new_name, *, detach=None)`: checks (`termrepos._refusal`), then directly `_do_rename`, or from a pane (`CCBRIDGE_TERM_PANE` set or cwd inside the repo) a detached
  `python -m ccbridge.termrename --helper <caller pid> <path> <name>` (`start_new_session`, `termrepos.helper_env`) recorded as "renaming" with the helper's pid;
- `helper_main` waits for the caller (`HELPER_WAIT`, `HELPER_GRACE`), records a refusal as failed.
- `_do_rename` (review R2 B04, N2): under `resources.lock()` then the registry flock (lock order: start lock first) check and record "renaming" (refused while another live rename owns it);
- `_stop_panes` (every pane 0..7 under both key forms of every spelling, outside the locks; returns the ones that ran, each with an armed watch noted by `termrestart.note_watch` before its stop);
- under both locks again re-check, then `_migrate`: `lexists(dest)` re-checked;
- before the move, every recorded spelling of the folder (`spellings_of(real)`: registry rows, task repos, `sessions.json` keys; by identity, delete's rule too) and `namesake_of(others, real)`;
- then `os.rename`, registry (`created_ts` kept), `sessions.json` keys (`_set_sessions`: a second spelling's entry for an already taken pane stays and is reported), pane dirs (`_migrate_pane_dirs`,
  state / spec `repo` rewritten), `_per_name_files` (override / reports / notes of panes `termlaunch.CLAUDE_PANES`: moved, or copied when another known repo shares the file:
  `namesake_of(others, real)` over `per_name_paths`, by identity; the renamed folder in another spelling is no other repo, R2 B03; an existing target, a dangling link too, kept and reported in
  `kept`).
- Every undo is recorded before or as its move is made, so a failure midway loses none;
- `sessions.json` is restored exactly (`_restore_sessions`);
- on failure `_undo_all` runs them in reverse: status "failed" ("rolled back") only when every undo worked, else "partial" naming the failed undos.
- Success: `termproject.follow` (Claude Code's project data; never fails the rename), then status "renamed" on the new path (old path's record dropped), then `termrestart.after_rename` (a noted pane's
  start carries the `rearm` message);
- no "renaming" mark is left behind.
- Every outcome in `~/.ccbridge/term/rename.log` (0600).
- Tests `tests/test_termrename.py`, `tests/test_termrepos.py` Pane 7's `role.json` is rewritten to the new path (mtime kept; undo restores it) and `scratch/eureka/<name>/` moves with the repo (F01).
- With the store on, `store_people.rename_refusal` (in `termrepos._refusal`) refuses before a pane stops, and `store_people.renamed` moves the repository's row and its tasks as `_migrate`'s last step;
- its undo asks the server whether that was saved and moves them back.

## `ccbridge/termback.py`

- `ccbridge repo restore MANIFEST`: takes a forget or delete back, in both settings of `store`.
- The manifest is not believed: only `manifest.json` in a `ccbridge history ...` folder of this user's Trash, each thing only to its own name under today's folders, the repository only to where
  `delete.log` says it came from (`path_refusal(real, lies=)`: a scratch repository's `.git` is looked for in the Trash).
- All checks precede the first move;
- a failed move undoes those before it;
- the rows are shown last, and the same command finishes a killed run.
- Tests `tests/test_store_hidden.py` (Linux; a real Mac is untested)

## `ccbridge/repoid.py`

- which repository a folder belongs to (section "Repositories and their clones"): `key` (read only), `meet` (written down), `back` / `labels_left` (for `repo restore`), `main` (its first clone here),
  `clones`, `same`, `name`, `label` (files and pages), `pane_id`, `setting` / `listed` / `only` (configuration by name, `Ambiguous`), `queue_folder`, `log_home` / `log_folder` / `log_ids` / `handed`
  (the log's folders), `move` / `drop` / `join` / `leave` / `may_go`.
- The rows are in `<CCBRIDGE_HOME>/repos.json` (single writer, `repos.json.lock`) or, store on, in `repos.doc`.
- Tests `tests/test_repo_id.py`

## `ccbridge/repoid_rows.py`

- `repoid`'s rules on the rows, without writing: `Table` (`find`, `put_back`), `meet_in`, `join_in`, `leave_in`, `move_in`, `drop_in`, `name_in`, `fixed` (why a clone cannot be taken out),
  `path_hash`;
- `machine` / `keep_machine` (this machine's id)

## `ccbridge/repoaddr.py`

read from `.git` without a subprocess: `address` (one form of a remote's address), `origin(path)`, `top(path)` (a linked worktree's main checkout)

## `ccbridge/repoid_now.py`

whose a goal, REQ, idea or task is now, from the path and time in its document: `of(doc)` (the first clone now; what two of them are compared by, never the stored path), `name(doc)` (what is printed),
`had(path)` (the folders it had, for a REQ's key), `rows` / `merged` (`termalias.renames()` and `repoid.handed()`, for `termalias.current`)

## `ccbridge/store_repos.py`

`repoid`'s rows in the table `repos`, only with config `store` on: `change_in(tx, fn)` under one advisory lock, `meet_in`, `find`, `change(fn, tasks_of)` (the tasks of a clone that joins or leaves go
along)

## `ccbridge/mergeq_clones.py`

one merge queue for several clones of one account: `first`, `head` (fetches a task's branch from its clone), `main_of` (the first clone's main, fetched into the clone of a task:
`merge_checks.whose_red`), `follow` (the other clones' main after the fast-forward)

## `ccbridge/termalias.py`

- where a renamed repo's runs show on the board.
- Rows (old spellings, new, `ts`, `since`), epoch seconds.
- `settle()` (before a rename marks its status) and `record(old, new, aliases, ts, known)` (right after the move; Ctrl-C: written again), both called by `termrename._do_rename` under the start lock
  and the registry lock, write `~/.ccbridge/term/renames.json` (a garbled file is kept as `renames.json.bad-<ts>`).
- `renames()` = the record + each "renamed" entry of `rename_status.json` whose time (`at`, the exact move time; `ts` in older ones) the record lacks + a "renaming" entry whose process died after the
  move (`_died_moved`: the entry, written right before the move, has the folder's `inode`, and that folder is at the new path);
- without a record also `rename.log`'s `ok` lines (local times: a status' time goes first, the lines' order bounds the rest).
- `since` (`_since`): the latest earlier rename from / to the path and the folder's age (`_born`: its birth time, Linux: `statx`; there a copy that kept its times has an older mtime, which counts);
- the deletes there (`delete.log`: local times, maybe logged late) only without a birth time, or for such a copy those before it was made.
- `spellings`: the folder's other stored paths, by identity, also those of goals, REQs, ideas, logs and token audits (before the move).
- `current(path, created, rows)`: applies in order every rename with `since` <= created < `ts` (chains, rename back, a reused old path, nested paths, other spellings).
- Used through `webruns.repo_now` by `load_tasks`, `board_route`, `webeureka._each` and `logmast.sources`;
- `project_of` / `with_old_paths` by `webusage._interactive` (a conversation counts for the repo it began in: its first `cwd` and timestamp, as a rename moves the files);
- `origins` by `tokaudit_tick.board_info`, `place` by `tokaudit_state.placed` (the audit states), `current` by `tokaudit_policy.repo_jobs`;
- `stretches` by `logread._stretches`.
- Dossiers and logs are never rewritten.
- Tests `tests/test_termalias.py`, `tests/test_termalias_times.py`

## `ccbridge/termproject.py`

- Claude Code's project data after a rename: `follow(aliases, dest, others)`, called by `termrename._do_rename` once `_migrate` succeeded, under both locks and before the status is "renamed" (so
  before any pane starts);
- never raises (Ctrl-C: noted as INTERRUPTED, the rename is finished; once `_migrate` succeeded `_do_rename` records nothing but "renamed");
- each outcome is a `claude project data:` line in `rename.log`, anything but a plain move also a note in the repo's status.
- Key = path with every non-alphanumeric UTF-16 unit as `-` (`key`; old and new paired in the same Unicode form; above 200 characters: left, reported).
- New key free: `os.rename` of the folder.
- New key present: `_copy_missing` (recursive; temp file + `os.link`, so never over an existing file and never half a file; links kept as links; a locked file's copy is locked too, and reported; a
  link or another kind of file at the target, the key folder itself included, is never written through: reported).
- A transcript (`.jsonl` outside `memory/`) at the new key that is a strict byte prefix of the old folder's copy is its earlier state: the longer one replaces it (`_outdated`, `os.replace`; not a
  link, not a locked file, not when its last line is unfinished).
- With every file there, and the folder wholly this repo's, `_put_away` takes the old folder off its key FIRST, in one rename to `.renamed-<UTC stamp>/<old key>` (renaming the repo back must not
  resume its old state, even if this process is killed or Finder acts late; a link: `<old key>.renamed-<UTC stamp>`, its target may be relative), logs that place at once (a kill leaves no other
  record), then `_catch_up` copies what was written since the `_snapshot` taken before the copy, then `termdelete.trash` (Finder, else `~/.Trash`) moves it and the empty helper folder goes.
- It stays set aside, with the reason in the text, when a kept file is not equal to the one at the new key (`_equal`: bytes; links: target), when it is a link or still written to, or when the Trash
  fails, times out or is interrupted (then Finder may still act: the text says to check the Trash);
- after an incomplete copy it stays.
- Nothing is deleted.
- Folder shared with another repo (`_shared`, existing folders only: a known repo's key is the same folder by identity, or a transcript's `cwd` is another existing folder with this key): only
  transcripts `sessions.json` maps to this repo or started in it, with their `<sid>/` folder (`_own_items`);
- `memory/` stays.
- A `cwd` of an older name does not make a folder foreign (repo renamed twice).
- Tests `tests/test_termproject.py`

## `ccbridge/cli_repo.py`

- `cmd_repo`: `repo list [--json]` (read-only), `repo add PATH ...` (existing repositories; every path is checked before any is registered), `repo new [--parent DIR]` and
  `repo rename <path-or-name> <new-name>` behind `refuse_inside_worker`;
- `repo share` / `repo private <path-or-name>` (`store_people`; exit 2 while the store is off);
- `ValueError` -> `UsageError` (exit 2);
- `repo list` prints a repo's rename status (`<state>: <reason>`) as a third column;
- a detached rename says the panes stop and where the outcome shows;
- a direct one prints `kept` notes.
- Tests `tests/test_cli_repo.py`
