# The state in the hub's memory

Every name at the top of a module that holds something changing, and what it is
when [several copies of the hub](copies.md) serve one state (#498). Listed on
2026-12-23. Objects that live for one request are not here.

| Class | Meaning |
|---|---|
| Shared | A table in `copies/shared.sqlite3`. The same in every copy within a second |
| Told to the others | The truth is a file or the state database. The copy that writes it tells the others, and they read it anew |
| Lock between copies | Held in one copy, it holds in all |
| Checked against its source | Remembered with the size and time of its file, or a like mark. Another copy's change makes it unlike, so it is read again |
| For a short time | Remembered for seconds, or until the shared change counter moves |
| Its own work | The marks of timed jobs (`_LAST`, `_LAST_TICK`, `_LAST_POLL`, `_TICK`), which only the lead runs. Threads, queues, wake-ups, notes of what was logged, and the locks around them. They concern only the process they are in |
| Set at the start | Worked out once from the program or the machine, the same in each copy |

## Where the large pieces went

| Piece | Now |
|---|---|
| The attention snapshot | Each copy works it out from files and shared tables; `_FIRST_SEEN` and `_TURNS_SEEN`, which no file has, are shared |
| The change counter and its ring | One counter and the last 8,192 changes in `copies/shared.sqlite3` |
| The terminals | In the terminal host, a process of its own; what the hub adds (lines, holds, resumes, menus) is shared |
| Chats, points, threads, sends | Files and the state database; a save tells the other copies |
| Per-chat locks | Locks between copies |
| Digest and rotation | Shared, under the locks that let one check run at a time |
| Timed jobs, indexer, scheduler helper | Run in the lead only; another copy takes over when it ends |
| Session lists | Each copy has its own, worked out again when the change counter moves |

## Kept by each copy, and why that is safe

| Name | Reason |
|---|---|
| `dashboard._LAST_OPEN_CARDS`, `_LAST_REPEATS`, `points._LAST_DECISIONS` | The last answer worked out, shown while a new one is made. Each copy works out its own, as a hub does after a start |
| `dashboard._KEPT_CARDS_LOCK` | Compares with this copy's last answer. The worst case is one change counted once for each copy |
| `dashboard._CWD_CACHE`, `_GIT_ROOT_CACHE`, `_GIT_NAME_CACHE`, `issues._REPO_OF_PATH`, `permission_mode._HEAD`, `loose_sessions._ONE_SHOT` | Facts that do not change while a hub runs, or that one hub too keeps until it restarts |
| `dashboard._SESSION_INPUT_CONTEXT_CACHE` | Which seat a conversation belongs to: read from the chat's file, and kept until a restart in one hub too |
| `dashboard._SESS_GEN`, `_SESS_BOOT`, `_PAST_FOUND`, `inbox._GEN` | Marks of this copy's own lists. Another copy's change reaches them through the change counter |
| `dashboard._WARM_SAVED_SIG`, `_FLU_KEPT`, `_TURNS_CACHE_SIZE`, `_TRANSCRIPT_COPIES_LOGGED`, `_TURNSTORE_VER` | Bookkeeping of this copy's own caches and saves |
| `dashboard._NAME_NOTES`, `_LINK_NOTES`, `pacing._CACHE`, `quiet_reports._STATE`, `restart_drain._CACHE` | A file kept in memory. The lock between copies drops it when another copy wrote the file |
| `dashboard._CP_BASED`, `due._OWNER_PATHS`, `hub_links._HTTPS`, `_TS_NAMES`, `usage._codex_app_last_good`, `points._TOLD`, `_GONE` | Used by timed jobs, which only the lead runs, or learned again by each copy. A new lead begins as a restarted hub does |
| `dashboard._READ_FROM_WAS` | What a setting said when it was last read, for the moment its file cannot be read. Each copy reads the same settings and database status |
| `dashboard.LISTS_COMPARE`, `CHATS_COMPARE`, `INBOX_COMPARE` | Check answers from the database against the files while they run side by side. Each copy checks the answers it gave; what differs in two copies may be told twice |
| `points._ADOPT_SEEN` | A chat whose points exist is never adopted again, and that is checked in the file under the lock between copies |
| `attention._RUN`, `_RUN_SINCE`, `_DOING`, `_turns_looked` | Worked out by each copy from the same terminals at each look |
| `asks._MULTI`, `_SINCE` | Read from the card's own text, and from a file that is written once |
| `agent_hooks._RECENT`, `hub_metrics._SAMPLES`, `_TOTAL`, `_GONE_TOTAL` | Readings for a developer: each copy tells of the requests it answered itself |
| `changes._REV`, `_FLOOR`, `_RING` | This copy's reading of the shared counter and its last changes: the follower brings every change in, in order, with the shared numbers. Only with the sharing off are the numbers made here |
| `state_db._COPYING` | Every copy opens the database when the setting is on, and waits while one makes the full copy: all of them say "copying" until it is done |
| `ptyrun._REGISTRY`, `_DEATHS` | They live in the terminal host |
| `idle._UNSAVED`, `state_db._STOP`, `db_lists._FELLS` | What could not be written because the disk refused, or a fall back to the files: a copy that meets it handles it itself |
| `threads._CHECKED`, `readable_names._CHECKOUTS` | Notes that a check was made. Made once more in another copy, it changes nothing |
| `state_db._RUNNING` | The mark that a hub runs: every copy holds it, and a rebuild waits for all |

## Module by module

### agent_hooks.py

- **Shared:** `_STATES`
- **Lock between copies:** `_LOCK`
- Per copy, for the reason below: `_RECENT`

### agent_launch.py

- Per copy, for a short time: `_cli_yes`
- Per copy, its own work: `_opt_in`, `_lock`, `REFUSED`
- Per copy, set at the start: `_allowed`, `_installed`

### agent_models.py

- Per copy, checked against its source: `_CACHE`
- Per copy, its own work: `_CACHE_LOCK`

### agents/__init__.py

- Per copy, set at the start: `_REGISTRY`

### agents/claude.py

- **Lock between copies:** `_TRUST_LOCK`

### agents/codex.py

- **Lock between copies:** `_TRUST_LOCK`
- Per copy, checked against its source: `_META_CACHE`, `_ROLLOUT_CACHE`, `_TABLES`, `_LISTED`
- Per copy, for a short time: `_FALLBACK_INDEX`
- Per copy, its own work: `_FALLBACK_LOCK`

### app_launch.py

- Per copy, set at the start: `_LOG`

### app_setup.py

- Per copy, for a short time: `_CACHE`
- Per copy, its own work: `_LOCK`

### asks.py

- Per copy, checked against its source: `_SID_CACHE`, `_ROOM_CACHE`, `_CARDS`, `_SID_CARDS`, `_OPEN`, `_REPS`
- Per copy, for a short time: `_RESULT`, `_RESULT_REV`
- Per copy, its own work: `_WARMING`, `_WARM_AGAIN`, `_LOCK`, `_WARM_LOCK`
- Per copy, for the reason below: `_MULTI`, `_SINCE`

### attention.py

- **Shared:** `_FIRST_SEEN`, `_TURNS_SEEN`
- Per copy, checked against its source: `_ANALYSIS`, `_DEAD_ANALYSIS`, `_SUMMARY_CACHE`, `_COLD_HUMAN`
- Per copy, for a short time: `_REPORTED`, `_result`, `_result_rev`
- Per copy, its own work: `_ANALYSIS_LOCK`, `_CACHE_LOCK`, `_RESULT_LOCK`, `_COMPUTE_LOCK`
- Per copy, set at the start: `_FIRST_RUN`
- Per copy, for the reason below: `_RUN`, `_RUN_SINCE`, `_DOING`, `_turns_looked`

### backends/__init__.py

- Per copy, set at the start: `_BACKEND`

### backends/ptyrun.py

- Per copy, its own work: `_console_lock`, `_REG_LOCK`, `_DEATH_LOCK`
- Per copy, set at the start: `_console_ready`, `_death_hook`, and the functions that `use_host` puts in place of its own
- Per copy, for the reason below: `_REGISTRY`, `_DEATHS`

### backends/windows.py

- **Lock between copies:** `_CONSOLE_LOCK`
- Per copy, set at the start: `state_dir`, `_kernel32`, `_user32`, `_WNDENUMPROC`

### backup.py

- **Shared:** `_STATE`, `_HISTORY`
- **Lock between copies:** `_LOCK`
- Per copy, set at the start: `_FILE`, `_TELL`

### board.py

- **Lock between copies:** `_LOCK`

### bounded.py

- Per copy, its own work: `_AGED`, `_SWEEPER`, `_SWEEP_LOCK`
- Per copy, set at the start: `REGISTRY`, `_EXTRA`

### capture_jobs.py

- **Shared:** `_AWAY`, `_READING`
- **Lock between copies:** `_WORK`
- Per copy, its own work: `_JOBS`, `_LOCK`

### capture_worker.py

- Per copy, its own work: `VIDEO`

### change_watch.py

- Per copy, checked against its source: `_SAID`, `_TURNS`, `_STATS`
- Per copy, for a short time: `_CODEX`, `_PAGES_AT`
- Per copy, its own work: `_THREAD`, `_LOOKER`, `_LOCK`

### changes.py

- Per copy, checked against its source: `_LAST`
- Per copy, its own work: `_STREAMS`, `_THREAD`, `_ASK`, `_SAID`
- Per copy, for the reason below: `_REV`, `_FLOOR`, `_RING`

### chat_log.py

- **Told to the others:** `chat_log.replaced`
- Per copy, checked against its source: `_LIVE`
- Per copy, for a short time: `_VIEWED`
- Per copy, its own work: `_LOCK`, `_SWAP`

### chat_store.py

- **Told to the others:** `(one for each area)`
- Per copy, set at the start: `_ELSEWHERE`

### chatroom.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_INDEX`, `_CHANGES`, `_TOKEN_ROOMS`, `_CARDS`, `_FULL`, `_LOGGED`, `_DAMAGED`
- Per copy, for a short time: `ROOM_FILES`
- Per copy, its own work: `_CARDS_STATE`, `_INDEX_LOCK`
- Per copy, set at the start: `_LEAN_WAS`, `ARCHIVE_VETO`, `CARD_FACTS`

### checkpoints.py

- **Lock between copies:** `checkpoints: (one for each)`
- Per copy, its own work: `_LOCKS`, `_LOCKS_GUARD`, `_LOGGED`

### dashboard.py

- **Shared:** `_PAGE_KEYS` (from it `_UI_KEY`, `_UI_PORT`, `_FILE_DRAG_TOKEN`, `_CAPTURE_PASS`), `_LAST_INTERRUPT`, `_CP_RUNNING`, `_CP_RESTORING`, `_RESUMES`, `_COMMANDS`, `_MENUS`, `_MENU_HELD`, `_MENU_WHO`, `_MENU_RESTORE`, `_MENU_DRAINS`, `_SAY_KEYS`, `_NOTIFY_KEYS`, `_NOTIFY_SENT`, `_NOTIFY_UNSTORED`, `_NOTIFY_INFLIGHT`, `_LAUNCHING`, `_CLOSING`, `_SESSION_FOLDERS`, `_APP_UPDATE`, `_SRC_UPDATE`, `_LEASE_PURPOSE`, `PRUNE_JOB`, `_WS_SEARCHES` (a box's count; the program that searches stays with its copy, which ends it. Past 500 boxes a copy forgets the oldest it knows no program for, also one whose search runs in another copy; that search then runs to its own end), `_ROOMS_RESTORING`, `_RESTART_RESTORING` (by copy: what each still brings back)
- **Told to the others:** `dashboard.cp_saved`, `settings.saved`
- **Lock between copies:** `_PAGE_KEYS_LOCK`, `_INTERRUPT_LOCK`, `_SETTINGS_LOCK`, `_CP_LOCK`, `_RTK_SETTINGS_LOCK`, `_RESUMES_LOCK`, `_INPUT_WRITE_LOCK`, `_COMMANDS_LOCK`, `_MENU_LOCK`, `_REVIEW_LAUNCH_LOCK`, `_REVIEW_LOG_LOCK`, `_SAY_KEYS_LOCK`, `_NOTIFY_LOCK`, `_REVIEW_LIMIT_LOCK`, `_MAKE_PO_LOCK`, `_PROJECT_META_LOCK`, `_NUMBERS_LOCK`, `_CLOSED_LOCK`, `_SESSION_FOLDERS_LOCK`, `_ROADMAP_LOCK`, `_APP_UPDATE_LOCK`, `_LEASE_PURPOSE_LOCK`, `_WARM_SAVE_LOCK`, `_ATTACH_LOCK`, `_PTY_HOST_RECOVERY`, `_RESTORE_LOCK`, `_SMALL_FILES_LOCK`, `_WS_SEARCHES_LOCK`, `_RESTART_LOCK`, `_RESTORE_COUNT_LOCK`
- Per copy, checked against its source: `_STAMP_CACHE`, `_COST_CACHE`, `_SAID_AT`, `_CODEX_SAID_AT`, `_TRANSCRIPT_PATHS`, `_CODEX_COST_CACHE`, `_BRANCH_CHANGES`, `_BRANCH_COMMITS`, `_PACKED_REFS`, `_FLU_CACHE`, `_CP_CODEX`, `_TURNS_CACHE`, `_PROJECTS_CACHE`, `_TASK_INDEX`, `_TASK_INDEX_LIST`, `_CLOSED_CACHE`, `_SESSION_PROJECTS_CACHE`, `_GIT_LOG_CACHE`, `_JIRA_CREATED_CACHE`, `_JIRA_USER_CACHE`, `_SESS_REV`, `_GZIP_FILES`, `SESSIONS_FEEDS`, `PROJECTS_FEED`, `_SLIM_MEMO`, `_ROOM_STATUS`, `_THREAD_VIEWS`, `_HOLDS`, `_FACTS`, `_COLD_ROWS`
- Per copy, for a short time: `_TRANSCRIPT_MISSES`, `CLAUDE_FILES`, `_TRANSCRIPT_INDEX`, `_TRANSCRIPT_COPIES`, `_TRANSCRIPT_GROWTH`, `_SEAT_CWD_CACHE`, `_CODEX_ROLLOUT_PATHS`, `_CODEX_ROLLOUT_INDEX`, `_HEADS_SEEN`, `_CP_DIR`, `_CP_LIST`, `_SHOWN`, `_GIT_STAT_CACHE`, `_INSTALLED`, `_KEPT`, `_KEPT_READ`, `_CODEX_SID_TRIED`, `_POINT_INDEX`, `_POINT_ANSWERS`, `_PO_THERE`, `_SESSION_FOLDER_REAL`, `_FIND_DEEP_CACHE`, `_SESS_CACHE`, `_UPDATE_CHECK_CACHE`, `_PRUNE_FOLDERS`
- Per copy, its own work: `_BRANCH_WANT`, `_BRANCH_WAKE`, `_BRANCH_THREAD`, `_CHECKPOINT_SWEPT`, `_MENU_RESTORING`, `_HELD_HUB`, `_GIT_STAT_BUSY`, `_INSTALLED_LOOKING`, `_page_refusal_logged`, `_HISTORY_BUSY`, `_NAME_NOTES_ASKED`, `_NAME_NOTES_WAKE`, `_NAME_NOTES_STARTED`, `_NAME_NOTES_BASELINE_AFTER`, `_LINK_NOTES_ASKED`, `_LINK_NOTES_WAKE`, `_LINK_NOTES_STARTED`, `_LINK_NOTES_TELLING`, `_SESS_FIRST_SAVED`, `_PTY_HOST_LIVE`, `_ANSWERING`, `_ANSWERED`, `_HOLDING`, `_SLOW`, `ONE_ANSWER`, `_CHAT_REPAIRS`, `_CHAT_CATCHUPS`, `_KEPT_CARDS_LOCK`, `_TRANSCRIPT_INDEX_LOCK`, `_CODEX_ROLLOUT_INDEX_LOCK`, `_BRANCH_LOCK`, `_TURNS_CACHE_LOCK`, `_TURNS_READING`, `_SESSION_INPUT_CONTEXT_LOCK`, `_GIT_STAT_LOCK`, `_PROJECTS_CACHE_LOCK`, `_page_refusal_log_lock`, `_NAME_NOTES_LOCK`, `_TASK_INDEX_LOCK`, `_POINT_INDEX_LOCK`, `_POINT_INDEX_BUILDS`, `_LINK_NOTES_LOCK`, `_SESS_LOCKS`, `_GZIP_FILES_LOCK`, `_SLIM_LOCK`, `_ROOM_STATUS_LOCK`, `_THREAD_VIEWS_LOCK`, `_UPDATE_CHECK_LOCK`, `_CHAT_REPAIRS_LOCK`
- Per copy, set at the start: `ACCESS_TOKEN`, `HUB_PORT`, `_SETUP_FRESH_AT_BOOT`, `_BIND_OVERRIDE`, `_LOG_FILE`, `PROJECTS_ROOT_IGNORED`, `_CLAUDE_BIN`, `_PTY_HOST_MODE`, `_PTY_HOST_CLIENT`, `_BOOT_HOST_ROOMS`, `_BOOT_HOST_UNKNOWN`, `_BOOT_HOST_EXISTED`
- Per copy, for the reason below: `_LAST_OPEN_CARDS`, `_LAST_REPEATS`, `_CWD_CACHE`, `_CP_BASED`, `_GIT_NAME_CACHE`, `_TURNSTORE_VER`, `_SESSION_INPUT_CONTEXT_CACHE`, `_GIT_ROOT_CACHE`, `_NAME_NOTES`, `_LINK_NOTES`, `_SESS_GEN`, `_SESS_BOOT`, `_PAST_FOUND`, `_WARM_SAVED_SIG`, `_FLU_KEPT`, `_GIT_STAT_FIRST`, `LISTS_COMPARE`, `CHATS_COMPARE`, `INBOX_COMPARE`, `_READ_FROM_WAS`, `_TRANSCRIPT_COPIES_LOGGED`, `_TURNS_CACHE_SIZE`, `_LINK_NOTES_MAKE`

### db_chats.py

- Per copy, checked against its source: `_KNOWN`
- Per copy, its own work: `_FREE`, `_ROUND`, `_LOCK`

### db_inbox.py

- Per copy, checked against its source: `_KEPT`
- Per copy, its own work: `_PAUSED`, `_LOOK`

### db_lists.py

- Per copy, checked against its source: `_HELD`
- **Shared:** `_SWITCHING`
- **Lock between copies:** `_SWITCH_LOCK`, `_CHECKS`
- Per copy, its own work: `_LOCK`
- Per copy, for the reason below: `_FELLS`

### digest.py

- **Shared:** `_STATE`
- **Lock between copies:** `_LOCK`
- Per copy, set at the start: `_STARTED`

### due.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_PARSED`
- Per copy, its own work: `_LAST`
- Per copy, for the reason below: `_OWNER_PATHS`

### durable.py

- Per copy, checked against its source: `_KEPT`

### ensemble_tools.py

- **Shared:** `_ASK_RECENT`
- **Lock between copies:** `_ASK_KEPT`, `ask: (one for each)`
- Per copy, checked against its source: `_SPEC_GIVEN`
- Per copy, its own work: `_SPEC_GIVEN_LOCK`, `_ASK_LOCKS`, `_ASK_LOCKS_GUARD`

### feedback.py

- **Shared:** `_drafts`
- **Lock between copies:** `_lock`

### file_refs.py

- Per copy, for a short time: `_INDEX`
- Per copy, its own work: `_BUILDING`, `_INDEX_LOCK`, `WALKS`

### filefacts.py

- Per copy, checked against its source: `_FACTS`
- Per copy, its own work: `_PENDING`, `_DIRTY`, `_PRUNED`, `_SAVER`, `_SOON`, `_LOCK`
- Per copy, set at the start: `_FILE`

### filetable.py

- Per copy, checked against its source: `_PATHS`

### first_run.py

- **Shared:** `_ANSWERED`
- **Lock between copies:** `_GUARD`, `first run: (one for each)`
- Per copy, its own work: `_TRIED`, `_LOCKS`

### folder_picker.py

- Per copy, its own work: `_OPEN`, `_LOCK`

### global_search.py

- Per copy, checked against its source: `_ROOM_CACHE`
- Per copy, its own work: `_ROOM_LOCK`

### history.py

- **Shared:** `_STATE`, `_REQS`
- **Lock between copies:** `_REQS_LOCK`, `history: (one for each)`
- Per copy, its own work: `_WAKE`, `_LOCKS`, `_LOCKS_GUARD`

### hub_copies.py

- Per copy, set at the start: `_PARENT`, `_CHANNEL`, `_COUNTS`, `_HEALTH`

### hub_links.py

- **Shared:** `_SEEN`
- Per copy, for the reason below: `_TS_NAMES`, `_HTTPS`

### hub_metrics.py

- Per copy, its own work: `_OPEN`, `_REQ`, `_LOCK`
- Per copy, set at the start: `MALLOC_ARENA_MAX`
- Per copy, for the reason below: `_SAMPLES`, `_TOTAL`, `_GONE_TOTAL`

### hub_typing.py

- **Shared:** `_FAILS`, `_COUNTS`, `_ALARMS`
- **Lock between copies:** `_LOCK`

### icon_gen.py

- **Shared:** `_BUSY`
- **Lock between copies:** `_BUSY_LOCK`

### idle.py

- **Lock between copies:** `_LOCK`
- Per copy, its own work: `_LAST`
- Per copy, for the reason below: `_UNSAVED`

### inbox.py

- Per copy, for a short time: `_CACHE`, `_COLD_THREADS`
- Per copy, its own work: `_COLD_BUILDING`, `_BUILD_LOCK`, `_LOCK`
- Per copy, for the reason below: `_GEN`

### index_reader.py

- Per copy, checked against its source: `_META`
- Per copy, its own work: `_HELPER`, `_LIST`, `_LATER`, `_READING`, `_LOCK`, `_LATER_LOCK`

### input_provenance.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_CACHE`, `_ORDERED`

### issues.py

- **Lock between copies:** `_LOCK`, `_POLLING`
- Per copy, its own work: `_LAST`, `_STARTED`, `_LAST_POLL`, `_NO_LOGIN_LOGGED`
- Per copy, for the reason below: `_REPO_OF_PATH`

### link_notes.py

- **Lock between copies:** `links: (one for each)`

### loose_sessions.py

- Per copy, checked against its source: `_UNTOLD`
- Per copy, its own work: `_LOCK`
- Per copy, for the reason below: `_ONE_SHOT`

### lost_sessions.py

- **Shared:** `_RETRIED`
- **Lock between copies:** `_RETRIED_LOCK`

### model_limit.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_SEEN`

### move_check.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_TREES`

### name_notes.py

- **Lock between copies:** `names: (one for each)`

### notify.py

- **Shared:** `_FRONT`, `_BURSTS`, `_ABSENT`, `_INSTALL`
- **Told to the others:** `notify.first_device`
- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_PO_SEEN`
- Per copy, its own work: `_STARTED`, `_POOL`, `_RESEED`, `_RELOAD_AT`
- Per copy, set at the start: `_VAPID`, `_UNAVAILABLE`

### pacing.py

- **Lock between copies:** `_LOCK`
- Per copy, its own work: `_TICK`
- Per copy, for the reason below: `_CACHE`

### peer_process.py

- Per copy, checked against its source: `_PROXIES`

### permission_mode.py

- Per copy, checked against its source: `_SEEN`
- Per copy, for the reason below: `_HEAD`

### plan_picture.py

- **Lock between copies:** `_LOCK`
- Per copy, its own work: `_LAST_TICK`

### po_messages.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_HELD_CACHE`
- Per copy, its own work: `_LAST`

### points.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_CACHE`, `_SCANNED`, `SAVES`, `SAVED`, `_TEXTS`, `_LOOKUPS`, `_PARTS`
- Per copy, for a short time: `_SYNCED`
- Per copy, its own work: `_LAST_TICK`
- Per copy, for the reason below: `_LAST_DECISIONS`, `_ADOPT_SEEN`, `_TOLD`, `_GONE`

### progress.py

- **Shared:** `_work`
- **Lock between copies:** `_lock`

### project_docs.py

- Per copy, checked against its source: `_LIST_CACHE`
- Per copy, its own work: `_LIST_LOCK`, `_LIST_BUILDS`

### protected_paths.py

- Per copy, for a short time: `_cache`
- Per copy, its own work: `_cache_lock`

### provider_retry.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_SEEN`
- Per copy, for a short time: `_PATHS`
- Per copy, its own work: `_PATH_LOCK`

### prune.py

- **Lock between copies:** `_LOG_LOCK`

### quiet_reports.py

- **Lock between copies:** `_LOCK`
- Per copy, its own work: `_LAST`
- Per copy, for the reason below: `_STATE`

### readable_names.py

- Per copy, checked against its source: `_CACHE`
- Per copy, its own work: `_STATS`, `_LOCK`
- Per copy, for the reason below: `_CHECKOUTS`

### restart_drain.py

- **Shared:** `_INFLIGHT`
- **Told to the others:** `restart_drain.wake`
- **Lock between copies:** `LOCK`
- Per copy, its own work: `WAKE`, `_OBSERVE_ERROR`
- Per copy, for the reason below: `_CACHE`

### restart_guard.py

- Per copy, set at the start: `CGROUP_ROOT`

### restore_problems.py

- **Lock between copies:** `_LOCK`

### rotation.py

- **Shared:** `_STATE`, `_TASK_STATE`, `_ROTATING`, `_WATCHING`, `_HELD`, `_REPLAYING`, `_LINES`, `_SWITCHING`, `_LAST_SWITCH`
- **Lock between copies:** `_LOCK`, `GATE`, `launch: (one for each)`
- Per copy, its own work: `_LAUNCH_LOCKS`, `_LAUNCH_LOCKS_GUARD`

### running_rooms.py

- **Lock between copies:** `_LOCK`
- Per copy, set at the start: `_ACTIVE`

### scheduler.py

- Per copy, its own work: `_TL`

### scheduler_hub.py

- Per copy, its own work: `_LANES`, `RAN`, `_HELPER`, `_LANES_LOCK`, `_LOCK`

### sends.py

- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_SCANNED`, `_NOT_TAKEN_SEEN`
- Per copy, for a short time: `_SYNCED`

### service_hub.py

- **Shared:** `_RUNNING`
- **Lock between copies:** `_LOCK`, `_RUN_LOCK`
- Per copy, checked against its source: `_MODULES`

### services/slack-router/actions.py

- **Shared:** `_IMPORT_PREVIEWS`
- **Lock between copies:** `_IMPORT_PREVIEWS_LOCK`

### services/slack-router/check.py

- Per copy, checked against its source: `_SIBLINGS`

### slack_channel.py

- **Lock between copies:** `_LOCK`, `_ROUTE_LOCK`
- Per copy, its own work: `_LAST`

### slack_join.py

- **Shared:** `_REQ_SENDING`
- **Lock between copies:** `_JLOCK`, `_RJ`

### stall.py

- **Lock between copies:** `_LOCK`
- Per copy, for a short time: `_COMMIT_CACHE`
- Per copy, its own work: `_LAST`

### startup.py

- Per copy, its own work: `_BOOTED`, `_LOCK`
- Per copy, set at the start: `_state`

### state_db.py

- **Told to the others:** `state_db.saves`, `state_db.repaired`, `state_db.state`
- **Lock between copies:** `_STATUS_LOCK`, `_ALONE`, `_COPY_ALONE`
- Per copy, its own work: `_WRITER`, `_LAST`, `_NEXT_CHECK`, `_REPAIRS`, `_STATUS_WRITES`, `_LOCK`
- Per copy, set at the start: `LET_GO`, `AGAIN`
- Per copy, for the reason below: `_STOP`, `_RUNNING`, `_COPYING`

### task_brief.py

- Per copy, its own work: `_LOCK`
- Per copy, set at the start: `_STARTED`

### threads.py

- **Shared:** `_NOT_TYPED`, `_TYPING`
- **Lock between copies:** `_LOCK`
- Per copy, checked against its source: `_BAL`, `_INDEX`, `_SIDE`, `SAVES`, `_SIDS`, `_TASKS_SIG`
- Per copy, for a short time: `_QUICK`, `_PO_ROOMS`, `_OLD`
- Per copy, its own work: `_BUILDING`, `_BUILT`, `_HELD`, `_KEPT_FROM`
- Per copy, for the reason below: `_CHECKED`

### turnstore.py

- Per copy, checked against its source: `_PATHS` (and every 5 s, for another process)
- Per copy, its own work: `_LAST_PUT`, `_OWN`, `_PUTS`, `_LOCK`
- Per copy, set at the start: `_CONN`

### usage.py

- **Shared:** `_STATE`
- **Told to the others:** `usage.wake`
- **Lock between copies:** `_LOCK`
- Per copy, for a short time: `_codex_app_retry_at`
- Per copy, its own work: `_codex_app_why`, `_WAKE`
- Per copy, for the reason below: `_codex_app_last_good`

### warm_cache.py

- Per copy, set at the start: `_CODE_VERSION`
- Per copy, checked against its source: `_HELD` (by the mark each save leaves in the database)
- Per copy, its own work: `_ANEW`, `_LOCK`

### webpush.py

- Per copy, set at the start: `CURVE`
