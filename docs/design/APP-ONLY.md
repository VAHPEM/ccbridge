# The run board only as the desktop app: design and contract

Ve's decision (25 Dec 2026): the board has no web version any more. Port 8765 closes. The app talks to ccbridge over a Unix socket. The commands that open a browser and the board on a phone go. From another machine the app comes in over SSH.

**What is built** (26 Dec 2026):

| step | what | commits on main |
|---|---|---|
| design | this document and its measurements | 821f9a7 |
| A | the socket beside the port, `app dial` | 8e74395, 8042bba |
| B | the window over the socket, `web/transport.js` | 228d725, ef1be50 |
| C | the port, the browser and the phone are gone; `app open`; a notice's click | 05c8602, 60a12d4, f40a749, 85d0377 |
| D | the texts, and `tests/test_app_only_texts.py`, which keeps them so | the commit that adds this table |

The window for another machine is in `client/` (27 Dec 2026): built and measured on Windows and on Linux (Ubuntu), written but not built
and not tried for macOS (section 6). Not built: more than one person (`person(uid)` answers one account). Sections 1 to 12 are written as the
plan was, so "today", "now" and "then" in them mean before step A; the code and `docs/ARCHITECTURE.md` say how it is.

This document is the contract for steps A, B, C and D (section 10). `H` is the ccbridge home (`config.home()`). Measured on Linux x86-64, WebKitGTK 2.52.6, GTK 3, Python 3.14. Section 12 has the numbers and what is untested.

## 1. The socket

**Names.** New module `ccbridge/boardsock.py` (step A); everything of the socket is in it.

| path | mode | what |
|---|---|---|
| `H/run/` | 0700 | made by `run_dir()`; the mode is set again at every start |
| `H/run/board.sock` | 0600 | the listening socket (bound under umask 0177) |
| `H/run/board.lock` | 0600 | `flock`, held by the server process from before the bind until it ends |
| `H/run/board.json` | 0600 | the record: `{"pid", "code", "by": "systemd"\|"direct", "why", "ts"}` |

- **Length.** The kernel takes 107 bytes. No second place and no hash: open `H/run` with `O_PATH | O_DIRECTORY`, then bind and connect to `/proc/self/fd/<fd>/board.sock`, always. Measured with a path of 309 bytes. Close the descriptor afterwards.
- **One board per home, several homes.** The path follows `CCBRIDGE_HOME`. There is no config key and no variable for it. Tests get a socket of their own by their own home, as they get everything else.
- **Stale file.** Only the holder of `board.lock` may unlink `board.sock`, and does so before the bind. A file left by a killed server refuses connections (`ECONNREFUSED`), so it reads as "stopped". The kernel frees the lock with the process, also while panes it started live on, because Python passes no descriptor to children. Never `fork` without `exec` in the server.
- **Start.** `serve` -> `ensure_server` -> `python -m ccbridge.graphserver ROOT`, as today through the systemd user service when it is installed, else directly. The service's unit stays as it is. No systemd socket unit: the board has to run without a client.
- **Old starters.** The merge runner has the code from before its merge in memory, and without the service it starts the new file itself. So from A on, and for good, `graphserver` takes both `ROOT` and `PORT ROOT` (the first argument is all digits), each with today's optional folder of page files after it. A and B: the port is the one given, else `graph_port`. C: the port is ignored. The starter also stops a child that it does not see answering within 15 s. So from A on `_spawn` starts with `PORT ROOT` (C: `ROOT`) and is content when **either** `boardsock.state()` or the port's `X-Ccbridge-Pid` names its child (C: the socket alone). Where the socket answers, A's code reads `board.json` and not `graph-server.pid`, which C does not write. Then a runner of the step before can start the board of the next step, and after a revert the other way round. (A process from before A that starts C's board stops it again; `ccbridge serve` then starts it.) `tests/test_boardsock.py` starts it both ways.
- **The record** is written by the server itself after `listen()` and before the first `accept()`. `by` and `why` come to it in `CCBRIDGE_BOARD_BY` and `CCBRIDGE_BOARD_WHY`, which it removes from its environment (panes must not inherit them); without them (an old starter) `"direct"` and `""`.
- **Replacement.** The rules of `ensure_server` stay: other code (`record.code != graphserver.current_code()`), only from the main checkout, under `H/graph-server.lock`. New: SIGTERM goes to the pid that the kernel names for the live connection, and "it let go" means that `board.lock` can be taken (30 tries, 0.1 s apart, as now).

**What takes the place of what:**

| today | then |
|---|---|
| `graph_port`, `CCBRIDGE_GRAPH_PORT` | the path under `H` |
| `boardproof` (tables of `/proc/net`, pid file) | `boardsock.connect()`: the peer's uid is ours **and** its pid is `board.json`'s |
| `X-Ccbridge-Graph` (is it a board?) | the same proof |
| `X-Ccbridge-Code`, `X-Ccbridge-Pid` | `code` and `pid` in `board.json` |
| `graph-server.pid`, `graph-server.start.json` | `board.json` |
| "nothing answers on the port" | `connect()` raises `Stopped` |

**The module's functions** (B may rely on the names; signatures are final):

```python
class NotOwn(Exception)       # not proven to be our board; str() is one sentence for the user
class Stopped(NotOwn)         # nothing listens (no file, or ECONNREFUSED)
class Busy(Exception)         # listen(): another process holds board.lock

run_dir() -> Path                         # the one place that names the directory (its mode and group, later)
path(name="board") -> Path                # H/run/<name>.sock: the one place that names a socket; .lock and .json lie beside it
listen(name="board") -> socket            # lock, unlink, bind, listen(128); the lock lives as long as the process
write_record(code, name="board") -> None  # the server, after listen()
connect(timeout=30.0, name="board") -> socket   # connected AND proven; nothing has been sent yet
state(name="board") -> dict | None        # the record of the proven, running board; None: stopped. NotOwn as above
wait(seconds=10.0, name="board") -> dict  # state(), retried while stopped or not yet recorded; then NotOwn / Stopped
request(method, path, headers=None, body=b"", login=None, timeout=None, connect=connect)
    -> (status, [(name, value)], bytes)   # one HTTP request on one new connection, never sent twice
    # timeout: seconds without a byte of the answer, then TimeoutError; None: no limit. connect() keeps its own 30 s
    # Stopped / NotOwn: nothing was sent. ConnectionError: it was sent and the connection ended before the whole answer
peer(sock) -> (pid, uid)                  # SO_PEERCRED, struct "3i" without the gid
person(uid) -> str | None                 # the id of a person (`ve`) for os.getuid(), else None
```

**The server's side.** `graphserver.BoardServer(ThreadingHTTPServer)`: `AF_UNIX`, own `server_bind` (the inherited one looks up a host name), `request_queue_size = 128`, `daemon_threads = True`, `get_request` returns the address `("local", 0)`. It asks `peer()` for each connection and closes it unread when `person(uid)` is None. This is the only place that decides who calls. The handler hands the person on as an argument: `webapi.route(h, person, head=False)` and `webterm.route(h, method, person, head=False)`.

**The hook for 2 to 3 people** is `person(uid)` and nothing else. If the board later runs in an account of its own, that function answers from a table, `connect()` expects the service's uid, and `run_dir()` and `path()` give a shared directory and a socket of mode 0660 with a group. No message changes: a client never says who it is.

### People

`boardsock.person(uid)` decides once per connection, before any handler (`graphserver.BoardServer.finish_request`), and the handler hands the person on as an argument: `boardforward.route`, `webapi.route`, `webterm.route`, and everything below them (`me=`, `person=`). Nothing below asks the serving process who it is; `tests/test_board_person.py` makes `orch_ident.person` raise during the requests. `boardpeople` is the table: `own()` (whose home this is; the last known one while the store is away, else `unknown`, never the first person), `terminals()` (person -> socket of their terminal server, one row today), `admin(person)`. The store's reads of a request answer as its person sees them: `webpeople.viewing(person)`.

What is per person: "needs you", waiting and quiet panes, notices (each terminal server's own), orphans, the owner's name on a plan. `runs.json` has `me` = `{id, admin}` and each run its `person` only while there is more than one person; with one the document and the pages are what they were. The pages then offer Mine / All and leave out what the reader may not do; the server refuses it as well: Stop all, Pause and the machine are the administrator's (the first person; 403 for others, also while the store is away and cannot say how many people there are), a page of a private repository of somebody else answers 403. While the store is away and cannot say whose a page is: one it let this person see within the last minute stays open for as long as it keeps asking, every other one answers 500 with the reason (`webpeople.refused`).

### The terminal server

`python -m ccbridge.term_server ROOT`, one per person, on `H/run/term.sock` (0600), on no port. It does all that acts in that person's home: `/api/term/*` (panes, WebSocket, the tab's repositories) and the panes' loops (restart, restore, notices). Pages, read-only JSON, Stop all / Pause (`/api/term/control`) and the model server's sleep (`/api/term/machine`) stay on the board (`webterm.FACTORY`); a second person's Stop all / Pause go to their own terminal server and act on their home alone.

- **Forwarding** (`boardforward`). The board connects to the socket that `boardpeople.terminal(person)` names, never to one from the request, and sends the request line, a fixed list of headers, the body and `X-CCB-Person`, which it writes itself and never takes from a client. The answer goes back byte for byte, a WebSocket both ways until one side ends. Nothing is sent twice.
- **Whom it believes** (`term_server.caller`). The kernel names the peer's user id: the board's (today our own) counts, any other is closed unread. Then `X-CCB-Person` has to be there once and name this home's person, else 403: a board that mixes two people up opens nothing. The login (`X-CCB-Login`) is checked here against the logins of this home, because a worker has the same user id.
- **When the core gets an account of its own**, two checks change and no message: `term_server.caller` expects that account's user id instead of ours, and `boardsock.person` / `boardpeople.terminals` answer from `people`. The socket then needs a directory both accounts reach (`run_dir`), `connect()` the uid it expects.
- **Start and restart** (`term_start`). The board starts it, detached and in the board's log, and looks every 2 s: one that has ended is started again, one that ends at once ever later (at most every 30 s). So no command, unit or setting is new, and the first board with this code brings it up. A board that starts leaves a running one alone when its code is the checkout's, and replaces it otherwise, only from the main checkout: a merge replaces both, a restart of the board alone leaves the terminal server and its open terminals' processes running (a window reconnects, because its connection went through the board). The systemd service's board, which takes over a board started by hand, takes over that board's terminal server too (`by` in `run/term.json`), so that new panes live in the service's control group. The panes have hosts of their own and outlive both.
- **Away.** `/api/term/*` answers 503 `{"error", "terminal": "down"}` at once, or after up to 10 s while it is just starting; the Terminal tab says so, every other page works. `ccbridge doctor` and `autostart status` have a row for it.

### The People page

There only while more than one person is known and config `people_page` is on (default); with one person every page, document and question to the store is what it was, and `GET /api/people.json` answers 404. It adds no exporter, no daemon, no schema version.

**Who sees what.** `people_doc.build` decides it by the person of the connection: the administrator (`boardpeople.admin`) gets everybody, any other person their own row alone, whatever the request says. The answer is kept per reader (`boardpages`), so while the store is away each gets their own last page, or 503. Above the numbers stands what is measured, how long it is kept and that no text of a prompt or an answer is collected. People go by name, repositories and models by the alphabet, days in theirs: no sorting by an amount, no places, no colour that compares people, no table or chart with two people in it.

**The numbers** over 1, 7 or 30 times 24 h; what is not known is `{"v": null, "why"}` and reads "not known: why", never 0:

| figure | from |
|---|---|
| tokens, list price by repository, model, day | the sessions `webusage` has parsed; whose each is says `usage_people.people` (its `into`); `usage_split` takes them apart by model with the sessions' own `modelUsage`, a running session by its messages at the list price. A model without a list price is said beside the sum. A day is a calendar day of this machine; a job without a task counts whole at its end, its model is "not recorded" |
| jobs | the jobs' rows (files: `meta.json`): ended in the window, of them not `done` or `stopped` (failed); running and waiting now. For each reader without those of a hidden task or in a repository that somebody else keeps private: by the task's repository, the job's own `repo_id`, or its folder when it names neither (`store_jobrows.seen_since`) |
| processor, memory, disk traffic | the person's slice `user-<uid>.slice`, so their sessions, panes and the jobs that are units in it: now from its cgroup files, over the window from Prometheus (cAdvisor's series by the slice's path; config `prometheus_url`), or from the files when the slice began inside the window (the page then says since when). When it began says the system's systemd (`ActiveEnterTimestamp` of the slice); where it does not say, the figure is not known. The times of the slice's folder are no beginning: they move with every session or unit that comes or goes. Disk traffic has each byte once (`people_machine.once`, for the files and for Prometheus' rows per device): the kernel counts what goes through LVM, encryption or RAID on that device and again on the disks below, so only the lowest devices that are listed count (a disk's row has what went through LVM or encryption and what did not), and a loop device only when nothing else is. RAID: a mirror (RAID 1) writes a byte once per member, the extra copies are taken off (a hot spare gets no byte and is no member until it rebuilds; a member that failed has an unknown part of the bytes, so writes are then told as with parity); with parity, RAID 10 or a RAID of LVM the RAID's own row stands for its disks when they hold nothing else. A disk that is only partly in such a RAID, or whose row has less than the RAID's: "not known". Limit: copies that a file system makes itself (btrfs, ZFS) are counted as written |
| size of the home, disk limit | two gauges that the host measures as root, label `person`: config `person_home_metric` (`person_home_bytes`) and `person_limit_metric` (`""`: not looked for) |
| graphics memory | `nvidia-smi`'s processes by the owner of each |
| sign-ins, administrator grants | the host's file, below |

A second person's interactive conversations lie in their own home, which this board cannot read: their row says so.

**Sign-ins and grants.** ccbridge cannot read another person's journal. The host's configuration writes one file, whose whole path is config `people_events`; JSON lines, UTF-8, appended:

    {"at": 1798440000, "person": "account", "kind": "sign-in", "what": "publickey", "from": "192.0.2.7"}

`at`: unix seconds or `YYYY-MM-DDTHH:MM:SS+ZZZZ`; `person`: the Linux account or the person's id, looked for in this order, so a name that is one person's account and another's id belongs to the account (`people_events.names`; the account of this home counts for its person also while none is on record); `kind`: `sign-in`, `grant` (administrator rights begin) or `grant-end`; `what`, `from`: text of at most 200 characters, or left out. The file and its folder belong to root or to the board's account and nobody else can write them (no symbolic link), else nothing of it is shown and the page says why. A line over 4096 bytes, of another type, from the future or about a name that nobody here has is left out and counted; it hides no other. Read are the last 1 MiB, shown the newest 50 of a person. The host rotates the file.

**Acting** (`POST /api/term/people`, `people_act`): the administrator's own window alone, by the checks of an approval (`webapproval._refused`: no other person, pane, worker, copied login or other machine), answered by the board and never forwarded. `{"action": "slots", "person", "slots", "had"}` is `ccbridge share`'s `set_slots`, refused when the number is no longer the one the page showed (compared under the lock of `set_slots`, so a `ccbridge share` at the same moment is never overwritten); `{"action": "pause" | "continue", "person"}` is `store_paused.put`. The page says what will happen and asks once. The disk limit is the host's: the page shows it and, from config `person_limit_command` (`{account}` is filled in), the command to copy.

**Alerts** (`people_alerts`, a thread of the board in the first person's home): one notice per occurrence through `termnotify`, to screen and phone. An alert stops nothing, and no limit is switched on. It looks every 60 s (tokens: every 5 min), from the first time a page has seen a second person. With the core in an account of its own the core looks, over the sums that each person's program hands in, and those programs show the notices: STORE.md 3.2, "Sums".

| alert | rule |
|---|---|
| token spike | the tokens of the last hour are at least 5 times the person's usual hour and at least 2,000,000. Usual: the median of their hours with any use in the 7 days before. Silent without a base of 10 such hours on 3 different days |
| plan limit | the last `rate_limit_event` of a running job's session is `allowed_warning` or says 90 % used, or a job waits for the limit (`digest.usage_limit`, as in `usage_waits`). Once per person, account and reset time |
| idle card | a job's process holds memory of a card whose load stayed under 5 % for 30 min, seen at every look; a failed look, or one more than 200 s after the last, begins anew. The load is the whole card's, so while somebody else works on it nothing is said |
| full disk | the system disk or the one of ccbridge's home is more than 90 % used, as `df` counts |

An occurrence is over when its rule has not held for 6 h; that of a plan limit whose reset time is known, not before that time, however long no job ran. In the core a full disk that holds several homes is one occurrence, whoever tells of it, and at most 20 limits of one person are held. What was told is in `run/people-alerts.json`, written before the notice goes out, so a restart repeats none.

**The result card** (`people_card`), per person, repository and goal, over the last 90 days, from ccbridge's records alone. A **change** is a task (no plan, no review) that is `done` and `merged`, or committed without a worktree; its goal is its plan's, else its request's.

| number | how it is counted | over |
|---|---|---|
| list price per merged change | the sum of all sessions of the task's run and of its reviews' runs at list price, divided by the changes | the changes whose every session has a price; the page says how many of how many |
| sent back | the changes where a review's finding became a step of the task (not `skipped`, not `not reproduced`), or whose decisions book has a `reject` or `reopen` of the orchestrator | all changes |
| the administrator stepped in | the sum of questions to them that name the task (in the queue or in the decisions book: the greater number, they are two records of the same), approvals clicked for it, `needs-ve` lines about it (what `--about` names, else the task that wrote the line). A question counts only when the administrator is who answers it: in the queue by `askq.person_of`, in the book when the task is theirs. A withdrawn one counts in neither | all changes |
| from start to merge | the median from the start of the task's first job to its end | the changes whose start is on record; the page says how many of how many |

Fewer than 5 changes: their number alone. `tests/test_people_numbers.py` and `tests/test_people_results.py` count a run of two people without any of this code and allow 2 %; `tests/test_people_scope.py` does the same with a real process in a unit of its own.

**Speed.** 45 ms for the document with 1000 runs and two people (28 Dec 2026). No transcript is read again; Prometheus, `nvidia-smi` and the slices are asked on a thread of their own, only while a page is open, and the page has them a moment later. With nobody on the page the alerts alone ask the store, and with one person nothing does.

### Kept answers

What depends on the reader has the person in its key. An `ETag` is a hash of the body, so it needs none; a window keeps its own WebKit cache. A new store in one of these modules needs a row here (`tests/test_board_person.py`); the line numbers are those of 26 Dec 2026.

| where | kept | who may get it |
|---|---|---|
| `webapi.py:53` | `_last` | per person: key (endpoint, person); `eureka.json` from files has None: the same for all |
| `boardpages.py:27` | `_last`, `_values` | per person: key (reader, address): the last pages and lists, for when the store is away; one of each server |
| `webapi.py:54` | `_runs` | per person: key (runs root, person) |
| `webdelta.py:37` | `_known` | per person: key (runs root, person): the versions a page holds are its reader's |
| `webwriter.py:221` | `_writers` | per person: key (runs root, person, home, page): one writer thread per person and page (runs.json, eureka.json, home.json, plans.json) while somebody asks, in memory only |
| `boardfacts.py:40` | `_docs` | per person: key (runs root, person) |
| `webplans.py:39` | `_docs` | per person: key (runs root, person) |
| `webpeople.py:15` | `_open` | per person: key (home, person, id): the pages the store let them see in the last minute, for when it is away |
| `webpeople.py:16` | `_plan_views` | per person: key (home, person): an orphan is one to its own person |
| `boardpeople.py:20` | `_asked` | per person: key: the socket of that person's terminal server |
| `boardpeople.py:21` | `_own` | per person: who this home's person is, for one home |
| `orch_ident.py:43` | `_state` | per person: `several`: key (folder, person); `person`, `as`, `memo`: this process's own, asked by no request |
| `names.py:21` | `_cache` | per person: with the store on the reader is in the key (the index leaves out private repositories of others); files: the same for all |
| `webplans.py:39` | `_logs` | same for all: per `decisions.md`: a file, no answer |
| `webplans.py:39` | `_found` | same for all: per findings file |
| `names.py:22` | `_dossiers` | same for all: per task.json |
| `webapi.py:153` | `_dec_cache` | same for all: per run: names no reader; whoever may not see the run got 403 before |
| `boardsock.py:30` | `_started` | same for all: who started this process |
| `webcache.py:25` | `_lists` | same for all: per folder |
| `webread.py:16` | `_cache` | same for all: per file |
| `webversion.py:12` | `_seen` | same for all: per served file of the page: its digest |
| `webparts.py:167` | `_boards` | same for all: per runs root: parts of files, compared by identity; its `names` are made again for another reader's index |
| `webusage.py:50` | `_cache` | same for all: per session file |
| `webusage.py:51` | `_panes` | same for all: per transcript |
| `webusage.py:52` | `_series` | same for all: per project |
| `webusage.py:53` | `_sums` | same for all: per run or project: numbers |
| `webusage.py:54` | `_names` | same for all: per run: names of files |
| `webusage.py:55` | `_lists` | same for all: listings of folders |
| `webusage.py:56` | `_dirs` | same for all: folders |
| `usage_people.py:23` | `_whose` | same for all: per task: its person, by the documents that decide it |
| `usage_people.py:24` | `_folded` | same for all: per (runs root, person whose tokens, repository): the sums of the parts it was made of, compared by identity |
| `usage_people.py:25` | `_tasked` | same for all: folders of jobs that have a task |
| `webeureka.py:46` | `_sessions` | same for all: per file |
| `webeureka.py:47` | `_texts` | same for all: per file |
| `webmachine.py:374` | `_kept` | same for all: the machine's numbers |
| `webmachine.py:375` | `_age` | same for all: a counter |
| `webplans_git.py:18` | `_diffs` | same for all: per task and commit; without a commit for at most 3 s |
| `webterm_machine.py:23` | `_doing` | same for all: the one machine's operation under way |
| `webclicks.py:28` | `_looks` | per person: key (runs root, person, home): what the Plans page tells, made with their runs.json; replaced about once a second, given for at most 2.8 s and only while the store says that their lists hold the same tasks and the same repositories are closed to them; thrown away 60 s after the last one |
| `webclicks.py:29` | `_maps` | per person: the same key: the Map of today, under the same conditions |
| `webplans_git.py:19` | `_asked` | same for all: per task and commit: git is under way, no answer |
| `mapfacts.py:68` | `_made` | same for all: per job: the sums of one job; asked for only by the ids on the reader's own lists |
| `mapread.py:17` | `_cache` | same for all: per file |
| `mapread.py:17` | `_sessions` | same for all: per file |
| `eureka_names.py:34` | `_reqs` | same for all: per req.json; the name made of it is worded for `me` each time |
| `req_plan.py:28` | `_best` | same for all: its stamp has the plans it was made of, so another reader's list makes it again |
| `req_plan.py:30` | `_marks` | same for all: per plan |
| `repoid.py:28` | `_seen` | same for all: the table of repositories |
| `termpoll.py:199` | `_shown` | same for all: in a terminal server: key is the pane's name with its person |
| `termidle.py:53` | `_states` | same for all: in a terminal server, which has one person |
| `termidle.py:54` | `_running` | same for all: as above |
| `termwait.py:29` | `_rec` | same for all: per file |
| `termwait.py:30` | `_ids` | same for all: per process |
| `termrepos.py:59` | `_docs` | same for all: per file, in a terminal server |
| `people_doc.py:26` | `_machine` | per person: key (the people shown with their user ids, days): the machine figures of just those; one who sees themselves alone has a key of their own |
| `people_card.py:27` | `_done` | same for all: per (home, task): how one change went, by the documents it was made of; whose card it is on is decided at each page |
| `people_machine.py:27` | `_seen` | same for all: per slice: the last look at its processor time |
| `people_machine.py:174` | `apps` | same for all: the processes on the graphics cards; handed on only as one person's sums |

**Views from the database.** A view is a function of (person, arguments), so its data may come from files today and from tables later.

## 2. The protocol

Today's HTTP requests and WebSocket frames, spoken over the Unix socket. `webapi`, `webterm`, `termws` keep their behaviour in A and B (only the `person` argument is new).

- It is measured: every page and every pane worked over it without a change in those files.
- Python's standard library speaks both ends. The client's WebSocket part is about 40 lines, with the pongs that a browser sends by itself (section 4, "Pings").
- One HTTP request per connection, as now (1.4 to 1.7 ms median on the machine under load). No pool, no keep-alive.
- A protocol of our own would touch about 20 endpoints and win nothing that was measured.

In A and B clients send what the port's rules ask for: `Host: 127.0.0.1:<graph_port>`, `Origin`, the login cookie, `Sec-Fetch-Site: same-origin`. Step C deletes those rules (section 3) and the clients' headers with them.

## 3. Workers

A job may run under Ve's user id. So the user id proves nothing about a worker, and the socket alone is no lock.

**An approval** (`webapproval`, 28 Dec; STORE.md 3.2, "Approvals, as built") asks for more than a login. The login must carry the mark `window` = [pid, start time], which `deskapp.mint` gives only to a window that the administrator opened, and the kernel must name that same
process as the sender of the request. So the login is worth nothing in another process, from a pane or through `app dial`.
This keeps order, it is no wall: until the core has its own account (STORE.md, step 11), a program of the same account that is under no pane or job can write a login record of its own into `term/logins.json`, or do the INSERT into `approvals` with the
store's password. Step 11 ends both; taking over the window's process itself stays possible for a program of that person.

| who | today | then |
|---|---|---|
| a worker in the box | shares the network: reads `/`, `/api/*.json`, the repo list over TCP | cannot see `H`, so no socket: less. `run` is in `box.SECRET_H`, so no setting (`box_tools`) can bind it either |
| a worker outside the box | reads the same without a login | reads the same over the socket, no more |
| both, `/api/term/*` | 401 without a login | 401 without a login |
| another account | reaches the port | refused by the directory, then by `person(uid)` |

**The login after step C.** Header `X-CCB-Login: <64 hex>`, a record of `termauth.new_login()`. Made by three processes only, each behind `refuse_inside_worker()`: the window, `eureka_pane`, `app dial`. The page never sees it: the window adds it and drops a header of that name, `Cookie`, `Host`, `Origin` and `Sec-*` from what the page sent. `logins.json` holds only its sha256, so reading that file gives nothing. The deny rules on `H/term` stay. Limit, as today: a process outside the box that ignores the deny rules can write `H/term`; only the box is a wall.

| rule | step C | why |
|---|---|---|
| login, records, renewal, `term logout`, 1 s re-check of an open pane | **stays** | a worker has the same uid |
| cookie | goes; `X-CCB-Login` | no browser keeps it; there is no port in its name |
| `board.secret`, `/api/term/login`, `#/terminal?k=`, `--rotate` | goes | only a browser had to be handed a secret |
| Host rule | goes | attacker was DNS rebinding; no web page can open a Unix socket |
| Origin, `Sec-Fetch-Site` | goes | attacker was a page of another site in the browser |
| `X-CCB-Token`, `/api/term/token` | goes | same attacker; it never stopped a local program |
| "whose program has the port" | goes; section 1's proof | another program could take the port |
| CSP, `nosniff`, `textContent` only | **stays** | text of agents is still shown in a page that can type into panes |
| JSON only, body limits, time limits, 404 for unknown repos | **stays** | a faulty client |
| no query string in the log, log 0600 | **stays** | costs nothing |
| `refuse_inside_worker()` on commands | **stays** | the first wall |

`termauth` in C: records lose `port` and `fp`; a record that has `port` is dropped when read, so every old browser cookie ends at once.

## 4. The window

**Scheme.** `ccbridge://board/`. Pages are `ccbridge://board/#/...`. Register it before the first `WebView`: `register_uri_scheme("ccbridge", ...)`, and on the security manager `register_uri_scheme_as_secure` and `..._as_cors_enabled`. Nothing else (not local, not no-access). The page's CSP stays word for word: `'self'` matches `ccbridge://board`.

**A request** (`on_scheme(request)`, on GTK's main loop):

1. Host other than `board`: `finish_error`. Read method, path, headers and body, nothing more. A body over 64 KiB: 413.
2. A GET goes to a pool of 12 threads -> `boardsock.request(..., timeout=60)`. Every other method goes to a second pool of 32 threads -> `boardsock.request(..., timeout=None)`: a restart of five jobs takes 40 s and more, a delete may take 60 s, and the page has to hear how it ended, as with today's `fetch`. Two pools, so that long actions never hold up the reads. Nothing is answered by the window itself: panes do not use the scheme.
3. The thread hands the answer back with `GLib.idle_add`. Then `URISchemeResponse.new(MemoryInputStream, length)`, `set_status`, `set_content_type` (without parameters), `set_http_headers` (all but `Content-Length`, `Connection`, `Transfer-Encoding`, `Set-Cookie`).
4. No answer: status 502 with `{"error": ...}`. `NotOwn`: its sentence. The connection ended: "The board ended before it answered. The action may have been done: look before you repeat it." (GET: the first sentence alone.) A GET over its time limit: status 504. The page shows its usual "no answer" state and polls on. An `AbortError` ends the page's wait only; the thread waits on and its answer is dropped.

Headers dropped from the page's request: section 3, and `Accept-Encoding` (else the body comes back compressed).

**Panes: script messages (candidate a).** In: script message handler `pane`. Out: `evaluate_javascript("ccbTransport.deliver(" + JSON + ")")`. At most **two calls** are in flight; the callback of one lets the next start, so a busy page slows the window and not the other way round. Two and not one: the next text is ready while the page works on the last (section 12 has both). WebKit runs the calls in the order they were made. A call that fails counts as done. A call takes at most **256 KiB** of output (before base64): with 512 KiB the page's and GTK's longest pauses missed the bar, and with one call of 256 KiB in flight the time did. Output of one pane that came meanwhile is joined into one piece. **One exception:** calls that carry nothing but the first 512 KiB of panes just opened (their replay) may go beyond the two, up to 16 under way, each still at most 256 KiB. The page draws a whole frame between two calls, so six replays of 256 KiB in turn put the last pane on the screen a third of a second later than today's WebSockets do (measured). Everything later keeps to the two.

| candidate | result |
|---|---|
| (a) message in, `evaluate_javascript` out | **chosen**: meets every bar (section 12) |
| (b) one streamed response body per pane | **out**: WebKit kept the last part back in 4 of 5 runs. The window had written all of 20.3 MB, the page had 14.3 to 19.3 MB until one more line came |
| (d) message in, `fetch` reads out that the window answers when it has output | works, but **misses the 20 MB bar**: +46 % with one read open, +30 % with four |

**Panes take turns.** The window keeps one queue per pane and gives each pane with waiting output an equal share of a call, cutting a `b` piece where needed. So a key's echo waits for three calls at most (two in flight, one whose text is already made), whatever another pane prints. (The probe does this too. The echo of one pane beside a flood in another was not timed.) The base64 and JSON text are made on a worker thread, not on the main loop.

**No blocking call on the main loop.** Not one `connect`, `recv`, `sendall`, `flock` or file read in a GTK callback. Per pane there is one reader thread and one writer thread with a queue. (The probe wrote input from the main loop. Do not copy that.)

**Limits:** at most 32 MiB of unread output per pane; then the reader thread waits, the board's send waits, and the host's own limit (32 MiB, `ptyhost.OUT_MAX`) drops the pane as it does today. **Do not make the 32 smaller:** with 4 MiB a burst of 20 MB got the pane dropped in 5 of 5 runs (it attached again, but 12 to 13 MB never came to the page). WebKit's own WebSocket holds such a burst in memory today; the new code has to do the same. At most 1 MiB per input message and 4 MiB of input waiting: beyond, the stream closes with 1009. At most 64 streams: 1013.

**Pings.** The board pings a pane every 30 s and closes it with 1001 when it has read no frame of the client for 75 s. The stream answers each ping with a pong. A reader that waits (32 MiB unread, or `hold`) reads no ping. So the **writer thread** also sends a pong unasked whenever it has sent nothing for 30 s; the board counts it like any frame. All frames of a stream go out through the writer thread, masked. This holds for every client of a pane, over `app dial` too. `tests/test_deskapp_scheme.py` has both cases: a quiet pane, and a reader that waits longer than the board's limit. What stays as today: a board whose send cannot go on for 60 s ends the connection.

**A page that goes away.** `load-changed` COMMITTED (another page has taken the place of this one) and `web-process-terminated` close every pane stream and drop its waiting output; an answer of a call from before does not start a new one for the old page. Without this a reload left its panes attached (measured). Not at STARTED: a load given up before it commits (an outside link clicked while the board is slow, `window.stop`) leaves the old page on the screen, and its panes must go on living (measured: they were dead and still said open).

**The rest of the window:** `deskapp.own(uri)` is scheme `ccbridge` and host `board`. Links to `http(s)` open in the default browser, as now. The cookie jar is not used any more. The smallest window is 700x500 (`set_size_request`). `F5` = `ensure_board()`, a valid login, `reload()`. Closing drops the login.

## 5. The page's transport

New file `ccbridge/web/transport.js`, the first `defer` script of `index.html`. It gives `window.ccbTransport`; no other file names WebKit, `window.fetch` or `window.WebSocket`. The seven files that build an `env` with `fetch` (`board`, `eureka`, `finder`, `machine`, `machine_live`, `map`, `plans`) put `ccbTransport.request` there; `env.WebSocket` in `board`, `eureka` and `term_core` becomes `env.openPane`.

```js
ccbTransport.request(path, opts) -> Promise<Response>
  // path: "/..." only, else TypeError. opts: {method, headers, body: string, signal, cache}. Response as from fetch:
  // status, ok, headers.get(), text(), json(). Rejects: AbortError (signal), TypeError (the shell is gone).
  // Every HTTP status, 502 too, is an answer and no rejection.

ccbTransport.openPane({repo: string, pane: number | string}) -> PaneStream      // never throws for a refused pane
PaneStream.state                       // "opening" | "open" | "closed"
PaneStream.send(text: string) -> bool  // false: not open. Order is kept. text: today's {"type": "input"|"resize"} JSON
PaneStream.close()                     // at once "closed"; onclose is NOT called; later data is dropped
PaneStream.onopen   = () => {}
PaneStream.ontext   = (text) => {}                     // today's text frames
PaneStream.ondata   = (bytes: Uint8Array) => void | Promise    // a Promise: no more data until it settles (back-pressure)
PaneStream.onclose  = ({code: number, reason: string}) => {}   // once, last, also when it never opened
```

`code`: what the board sent (1000 ended, 1001 idle, 1008 logged out, 1009 too big), 1006 connection lost, 1013 too many streams, 4000 + HTTP status when the board refused the pane (4401 no login, 4404 unknown repo). `ontext`, `ondata` and `onclose` come in the order the board sent them. A Promise from `ondata` makes `transport.js` send `hold` for that pane, and `go` when it settles; pieces already on their way are kept and handed over in order. Step B returns no Promise: as today, `xterm.write` takes the bytes and keeps its own queue. A page that waits for the drawing would run into the limit above.

**What a shell supplies** (GTK now, WKWebView and WebView2 later) is only this:

1. An origin of its own whose requests go to the board, answered later if need be.
2. `window.ccbShell.post(string)`, put in before any page script; messages arrive in order.
3. Calls of `ccbTransport.deliver(list)` in the page, in order, with a small fixed number under way at once (GTK: two).

Messages, JSON: `{"op": "open", "id", "repo", "pane"}`, `{"op": "send", "id", "data"}`, `{"op": "close", "id"}`, `{"op": "hold", "id"}`, `{"op": "go", "id"}` (no more output of this pane until `go`). `id` = `[a-z0-9]{8,32}-[0-9]{1,9}`: random per page load, then a counter. A malformed message or an unknown id is ignored.

`deliver(list)`: `[[id, kind, data], ...]`. Kinds: `"o"` open (data `""`), `"b"` bytes (base64), `"t"` text, `"c"` closed (data `{"code", "reason"}`, always the last of its id). It returns nothing and never throws: an unknown id is ignored (closed, or of an earlier page), an error of a handler goes to the console and the next entry is handled. After a `close` message the window sends nothing more for the id, no `c` either.

## 6. From another machine

`ccbridge app dial` joins standard input and output to the board's socket. The client starts `ssh HOST ccbridge app dial` (`-T`, no forwarded port, no agent) and speaks frames over that one pipe. New file `ccbridge/boarddial.py` (step A): both ends, standard library only.

**One SSH connection carries everything.** Frame: `struct "!IBI"`: stream id, type, number. For types 0 and 2 the number is the length of the payload that follows (type 0: at most 65536). For type 4 it is the credit. For types 1, 3 and 5 it is 0. Types 1, 3, 4 and 5 have no payload.

| type | name | meaning |
|---|---|---|
| 0 | hello | server's first frame, stream 0, payload JSON `{"v": 1, "code", "login"}`. An unknown `v`: the client ends |
| 1 | open | client only; ids count up from 1. The server connects to the socket (`boardsock.connect`) |
| 2 | data | at most 16384 bytes |
| 3 | end | no more data from this side; both sides ended: the id is over |
| 4 | credit | the number of bytes the other side took. Window: 262144 bytes per stream and direction |
| 5 | reset | the stream failed (no board: right after open) |

Three rules, learned from a first version that locked up: the reader never blocks (it only fills queues, bounded by the credit); one writer takes one chunk per stream in turn, credits first; credit goes back only after the local side took the bytes. The window of 262144 bytes also bounds a pane: over a slow line a burst of more than 8 MiB gets the pane dropped by the host, and it attaches again, as on any slow client today. At most 256 streams, else reset. A malformed frame ends the process.

**Cost** over a pipe, five runs, median of medians (worst p95):

| | request | key and echo | echo beside bulk output | bulk |
|---|---|---|---|---|
| the socket itself | 1.6 (5.7) ms | 0.6 (3.7) ms | 1.1 (5.0) ms | 310 MB/s |
| one connection for all | 4.3 (13.0) ms | 1.0 (3.5) ms | 3.1 (8.8) ms | 101 MB/s |
| one process per stream | 24.9 (35.0) ms | 0.7 (2.6) ms | 0.8 (5.5) ms | 34 MB/s |

One process per stream costs 25 ms of Python start for every request, and over SSH a login each (OpenSSH on Windows cannot share a connection). The network's round trip comes on top of all three; numbers over SSH are below.

**The login there.** SSH has already proved who it is. `dial` is refused to workers, makes a login, sends it in `hello` and revokes it when the pipe ends. The client treats it as the window treats its own. Nothing but frames goes to standard output; errors go to standard error, exit code 1. A client on Windows has to open both pipes in binary mode. `dial` starts no board: without one it says so.

### The client as built (27 Dec 2026)

`client/`: a Tauri 2 program in Rust, one source for Windows, macOS and Linux; `client/README.md` says how to use and build it. It is the window for the board of ANOTHER machine; the board of the same machine keeps `ccbridge app` (Linux). The rest of ccbridge needs no Rust.

- **The host** is asked for in the window at the first start and can be changed (menu "Connection"): a name from `~/.ssh/config` or `user@host`. A leading `-`, spaces and control characters are refused. One window per host; a second start shows the first.
- **ssh** is started with a list of arguments, never by a shell: `-T`, no agent, no forwarding, `BatchMode=yes`. ssh checks the host's key as always; the program never accepts an unknown one.
- **A failure** is a sentence with "Try again", and ssh's last lines as text. **A line that breaks** (no answer for 30 s, or ssh ends): the window says so over the page and tries again after 1, 2, 4, 8, 15 and then every 30 s. Panes attach again. An action whose answer was lost is not sent again.
- **Calls into the page** go through one thread, in order, with the limits of `ccbridge app` (two calls of 256 KiB in flight, more only for the first bytes of a pane). Without that thread 20 MB came whole but in the wrong order. A call that fails or a window that closes frees its place.
- **The page** has no more power than in a browser: Tauri's commands, permissions, downloads and new windows are refused, only the board's own origin loads. The program adds its own policy to every answer of the board, so a host that sends none gives its page no more. The web view has no network: on Windows by switches of its browser (WebView2 sends the request for a foreign address before the window can refuse it; WebRTC has a switch of its own), on Linux by a proxy that cannot be reached, as in `ccbridge app`; on macOS the policy stands alone. A web link opens in the person's browser only when a person clicks it. The login stays in the program's memory.
- **Keys in a pane** are those of `ccbridge app`: Ctrl+Shift+C copies, Ctrl+Shift+V pastes, Ctrl+C goes to the program.

Measured in a lab, the board on Ubuntu, a real SSH line with a round trip of 40 ms, every run counted (range over the runs):

| | Windows 11, 5 of 5 runs | Ubuntu 26.04, 3 of 3 runs | bar |
|---|---|---|---|
| key to echo in a pane | 48 to 53 ms | 48 to 51 ms | 70 ms |
| the same beside 20 MB of output | 49 to 53 ms | 45 to 46 ms | 70 ms |
| start until the first page is there | 1.4 to 2.7 s | 1.8 to 2.2 s | 5 s |
| 20 MB of output, whole and in order | 3.5 to 3.7 s | 3.2 to 3.4 s | whole |
| failed HTTP checks, listening ports | 0, 0 | 0, 0 | 0, 0 |
| the program's files | 12.8 MB | 7.2 MB | |
| memory with the web view, first page / after the run | 392 / 511 MB | 732 / 868 MB | |

- **The last build** differs from the measured one by one repair only: the program's script does nothing in a frame of the page, and the program's policy allows no frame.
- **Tried by hand:** on Windows and on Ubuntu, with a page that tries what a page must not be able to do (`client/tests/probe.py`); which trial ran where: the README.
- **After a network cut** the `app dial` of the old line stays on the host until its system gives the dead connection up (about a quarter of an hour, unless sshd has a `ClientAliveInterval`); its login lives as long.
- **ssh on Windows** (OpenSSH 9.5) sometimes hangs without a word when the command on the other side ends at once: 3 of 16 starts. A first try that is silent for 12 s is ended and made once more.
- **Open:** signing, an installer, updates (the program is unsigned, so Windows may warn of it), a build with Microsoft's compiler, and **macOS: not built, not tried**. The README names the steps for a Mac.

## 7. Links

`ccbridge app open <plan | task | repository>` brings the open window to that page, or opens one.

- **Argument:** a plan's or task's id (or the unambiguous start of one) or a repository's name or path. Ids win over names. Nothing found: exit 1. Several: exit 2 and their list. The page's route is made by today's `webruns.board_route`; a repository is `#/r/<name>`.
- **How:** `python -m ccbridge.deskapp_win --route ROUTE`. If the window's bus name has an owner on the session bus, it calls `org.gtk.Actions.Activate` on it, action `route`, one string; no display is needed for that. Else it opens a window that starts at ROUTE.
- **Several homes.** `deskapp.bus_name()` gives the window's `application_id`: `com.vahpem.ccbridge` for the home `~/.ccbridge`, else that name with `.h` and the first 12 hex digits of the SHA-256 of the home's real path. So each home has a window of its own, and a route or a notification's click never reaches the window of another home. `APP_ID` stays the name of the icon, the launcher and the program (`set_prgname`), so the dock still groups them.
- **The window** takes a route only if it matches `#/[A-Za-z0-9%._~/:?=&-]{0,500}`, sets `location.hash` (the value as an argument of the script, never inside its text) and calls `present()`.
- **A pane has no display variable?** The command takes `WAYLAND_DISPLAY` and `DISPLAY` from `systemctl --user show-environment`. Without one: exit 1, with the reason.
- **A worker** is refused (`refuse_inside_worker()`), as for `ccbridge app`. The action itself only shows a page.

**What prints it.** `orch_base.board_open(cfg, task)` and `termlaunch.board_open(cfg, name)` return the command as text, quoted with `shlex`. They replace `board_url`, `board_link`, `server_url`. Lines read `run board: ccbridge app open t1225-…`. An agent writes for Ve the plan's name and that command.

**A desktop notification's click** (Linux): `notify-send --action=default=Open --activation-token-fd=N` waits for the click in its own thread, for at most 10 minutes, at most 8 at a time (more: without an action). On `default` the board process does what `app open` does, with the token as `XDG_ACTIVATION_TOKEN`. The phone's notice (`ntfy`) stays and loses its link.

## 8. Tests

- **HTTP tests** talk to the socket: `tests/board_http.py`, `class BoardConnection(http.client.HTTPConnection)` over `AF_UNIX`, and `serve(root)`, a `BoardServer` on a thread in a scratch home. `term_helpers.ServerBase` uses it, so most files change nothing (step A adds it, step C moves the last ones).
- **Pages in headless Chrome:** `tests/chrome_shell.py` holds the only TCP listener, on `127.0.0.1`, port 0, for the time of a test. It passes requests on to the socket, takes `ccbShell.post` as `POST /__shell`, and sends the lists for `ccbTransport.deliver` in one streamed answer of `GET /__shell/out` (a small script it puts into the page does both; Chrome streams such an answer well). So the page's real `transport.js` is tested. It uses the window's `deskapp_panes.py`, so queues, turns and limits are tested without GTK.
- **A guard** (step C), `tests/test_no_tcp.py`: no file in `ccbridge/` names `AF_INET`, `HTTPServer((`, `TCPServer` or `8765`, but for a short list with a reason each; and a started board has no row in `/proc/net/tcp*` for its pid's sockets.
- **Transport:** `tests/test_transport.py` under node: order, `close()` without `onclose`, `hold` and `go`, all codes, an unknown id, a handler that throws.
- **Which go:** section 11.

## 9. macOS

This section is about a Mac as the machine that runs ccbridge. A Mac as the client of another machine is section 6: written, not built, not tried.

There the app does not exist, so there is no board. The command line, jobs, reviews and merges stay. This goes: the LaunchAgent (`autostart install`: "Linux only"; `autostart uninstall` stays, so that an installed agent can be removed), `serve` and `graph` do not start a board, `term open`, `boardserver`'s launchd half, `doctor`'s row about it, and with the board its panes: Terminal, Eureka panes, restore after a restart. `boardsock` raises `NotOwn("Linux only …")` there. `app open` says "Linux only". Callers that print a link print the plan's name and `ccbridge task show ID`. `finish` skips the board's restart.

## 10. Order

**A and B run at the same time. A is merged first**; B then merges main in. B writes against section 1's signatures and, until then, against `tests/fake_boardsock.py` (its own file).

| step | files it may touch (new ones in bold) |
|---|---|
| **A: the socket beside the port** | **`boardsock.py`**, **`boarddial.py`**, `graphserver.py` (serves both; writes the record), `webapi.py` and `webterm.py` (`route`'s argument only), `boardserver.py`, `eureka_pane.py`, `orch_finish.py`, `cli_app.py` (`dial` only), `worker_sandbox.py` (`run` in `CCB_NAMES`), `box.py` (`run` in `SECRET_H`; its test is in `test_boardsock.py`), `docs/MAP.md`, `docs/ARCHITECTURE.md`; **`tests/board_http.py`**, **`tests/test_boardsock.py`**, **`tests/test_boarddial.py`**, `tests/term_helpers.py`, `tests/test_eureka_pane.py`, `tests/test_finish_board.py`, `tests/test_graph_restart.py` |
| **B: the window** | **`deskapp_scheme.py`** (requests), **`deskapp_panes.py`** (streams, no `gi`), `deskapp.py`, `deskapp_win.py`, **`web/transport.js`**, `web/index.html`, `web/term_core.js`, `web/term_conn.js`, `web/term_base.js`, `web/board.js`, `web/eureka.js`, `web/map.js`, `web/machine.js`, `web/machine_live.js`, `web/plans.js`, `web/finder.js`; **`tests/fake_boardsock.py`**, **`tests/chrome_shell.py`**, **`tests/test_transport.py`**, **`tests/test_deskapp_scheme.py`**, `tests/deskapp_fakes.py`, `tests/test_desktop_app_*.py`, `tests/fixtures/webterm/harness.js`, `tests/fixtures/webboard/harness.js`, tests with a WebSocket of their own (`eureka_page_js.py`, `test_term_stopped_view.py`), tests that list `index.html`'s scripts (`test_web_board.py`, `test_board_split.py`, `test_web_terminal.py`, `test_term_split.py`) |
| **C: the port and the browser go** | section 11, code and tests; alone, after A and B |
| **D: texts** | section 11, documents; after C |

The Terminal's `harness.js` keeps its fake server side (`WS.all`, `WS.live`, `url`, `sent`, `recv`, `bin`, `drop`) and offers it as `openPane`. Tried with a mechanical change in a copy, 52 test files of the pages: then only files on B's list still fail; without it 12 more do. B needs rows in `docs/MAP.md` and `docs/ARCHITECTURE.md` for its two modules: it adds them after merging A in.

- **A.** One process, two listeners, one handler class. The port keeps every rule. A connection from the socket has `h.port = graph_port`, so logins count on both. Own clients (`eureka_pane`, `boardserver`'s probes, `finish`) use the socket and fall back to the port when `connect()` says `Stopped` (a board from before A). `eureka_pane` keeps its 60 s (`timeout=HTTP_TIMEOUT`); the probes keep their 2 s. `graph-server.pid` and `start.json` are still written.
- **B.** `transport.js` uses `ccbShell` when it is there, else `fetch` and `WebSocket`, so a browser works until C. The window sends the port's headers (section 2). `ensure_board()` runs `serve` when `boardsock.state()` is None or the board has no socket yet.
- **C.** Deletes the port, the fall-backs in A's clients and in `transport.js`, and makes the switches of section 3. The page and the server change together: they are one checkout.

| step merged | a window that is open then |
|---|---|
| A | goes on over the port. The board restarts once, panes reconnect as at every merge |
| B | goes on over the port with its old code. New after closing and opening; `F5` alone is not enough |
| C, window opened after B | the pages come back after the restart, the panes do not: B's code in its memory sends a cookie and makes logins with `port`, and C takes neither. `F5` does not help. **Close it and open it again** |
| C, window opened before B | gets no answer any more. **Close it and open it again** |

Panes and jobs live on in every row. Before C is merged, its notice for Ve must say: close the ccbridge window and open it again after the merge.

**The way back.** Steps are taken back newest first: C, then B, then A, because B's window needs A's module and socket. After a revert of C or of B, close the window and open it again: one opened under C sends its login in a header that the earlier server does not read, and one opened under B gets the old page, whose WebSocket does not exist in the window's scheme. A window opened under A or before goes on, after a revert of C with one `F5`: the secret is still on disk and the earlier server reads it again, but the login records with a `port` are over once C has written `logins.json`, so the window needs a new login. No other state is lost.

## 11. What goes, what changes, what stays

Searched in this repository and its two plugin repositories (`ccbridge-mast`, `ccbridge-tokaudit`). The plugins have one hit, in ccbridge-mast's own `docs/LESSONS.md` (history: stays).

**C deletes (files):** `boardproof.py`, `cli_remote.py`, `webremote.py`, `termdevice.py`; `web/devices.js`, `web/mobile.css`, `web/term_touch.js`, `web/manifest.webmanifest`, `web/apple-touch-icon.png`.

**C changes (`ccbridge/`):**

| file | what |
|---|---|
| `graphserver.py` | the TCP server, `allowed_hosts`, `host_ok`, `refuse`, `MARK`, `CODE`, `PID`, `own_server`, `pid_command`, `term_token`; a PORT argument is still accepted, and ignored (section 1, "Old starters") |
| `boardserver.py` | `server_url`, `_headers`, `_probe`, `_answers`, `_serving_pid`, `_old_server`, `_own_server`, `start_file`, launchd's half; `launchd_row` becomes `service_row`; `agent_board` compares the runs folder alone; `kick_file` moves to `H/run/kick.json` |
| `termauth.py` | the secret, `rotate`, cookies, `login_cookie`, `open_cmd`, `open_url`, `revoke_device`, `port`; stays: `new_login`, `revoke`, `revoke_all`, `renew`, `still_valid` |
| `webterm.py` | `/api/term/login`, `/api/term/token`, `origin_ok`, `token_origin_ok`, `token_ok`; the login from `X-CCB-Login`; 401's `open` field |
| `webterm_control.py`, `webterm_eureka.py`, `webterm_eurekas.py`, `webterm_machine.py`, `termdelete.py`, `termforget.py` | module texts that name cookie, Origin and token |
| `webapi.py` | `webmanifest` in `WEB_NAME` and its type; `manifest-src` in the CSP (WebKitGTK does not know it) |
| `cli_term.py` | `term open`, `open_in_browser`, `_open_linux`, `in_session`; stays: `logout`, `restore`, `prompt`; `browser_env` moves to `deskapp.py` as `clean_env` |
| `cli_parser.py`, `cli.py` | `term open` and its options, `device`, `remote`; the help of `serve`; stays: `--chrome` |
| `cli_app.py`, `deskapp.py`, `deskapp_win.py` | new: `app open`, the `route` action, `deskapp.bus_name()`; goes: the port's headers, "open the board in the browser" |
| `cli_autostart.py`, `autostart_linux.py` | the LaunchAgent's `install`; `status` and the doctor row name the socket |
| `cli_admin.py` | doctor: the `xdg-open` row (stays as "links in the app"), the row of who started the board |
| `config.py` | `graph_port`, `CCBRIDGE_GRAPH_PORT`, `remote_host`; an old config.json that has them is read and they are ignored |
| `orch_base.py`, `orchestrator.py`, `orch_plans.py`, `cli_tasks.py`, `cli_review.py`, `termlaunch.py`, `eureka_launch.py`, `ledgerio.py` | `board_url`, `board_link`, `server_url` -> `board_open` |
| `orch_finish.py`, `eureka_pane.py` | the fall-back to the port; `finish` prints no address |
| `proctree.py` | `owner()` reads `H/run/board.json` and matches `-m ccbridge.graphserver` as now |
| `ntfy.py`, `termnotify.py`, `plan_notice.py` | `click_for` and `click`; the desktop notice's click (section 7) |
| `worker_sandbox.py` | `graph-server.pid` in `CCB_NAMES`; `graph-server.log` stays |
| `web/index.html` | links to the deleted files, the `apple-*` and `mobile-web-app` lines, `#dev` |
| `web/transport.js` | the browser half |
| `web/board.js`, `web/board_core.js`, `web/board_model.js` | the Devices panel, `takeSecret`, `?k=` |
| `web/term.js`, `web/term_core.js`, `web/term_base.js`, `web/term_conn.js`, `web/eureka.js` | `getToken`, `login`, `wsUrl`, `OPEN_CMD`, `OPEN_RE`, `LOCKED`: the text becomes "Press F5 to log in again. If that does not help, close the window and open it again." |
| `web/board_repo_dialog.js`, `web/control.js`, `web/machine.js` | `OPEN_CMD` in their messages, `X-CCB-Token` in `makeApi` |
| `web/term_keys.js`, `web/term_card.js`, `web/term_top.js`, `web/term.css` | the phone's key bar, `touchScroll`, the pane strip and `@media (max-width:600px)`; stays: `holdBack`, `fontSize`, layouts above 600 px |

**State files C leaves behind:** `graph-server.pid`, `graph-server.start.json`, `graph-server.kick.json`, and in `H/term` the secret and the devices' list. They stay on disk, nothing reads them, and no code deletes them: whether they go is the user's decision. The deny rules and guards that name the secret's file stay. `graph-server.lock` and `graph-server.log` are still in use.

**Tests C deletes:** `test_remote_access.py`, `test_remote_cli.py`, `test_remote_ws.py`, `test_web_devices.py`, `test_web_mobile.py`, `test_web_touch_scroll.py`, `test_term_open_own_board.py`, `test_term_open_pane.py`, `test_graph_host.py`, `test_linux_port.py`, `test_board_launchd.py`.

**Tests C changes:**

| why | files |
|---|---|
| link -> `app open` | `test_board_url.py`, `test_plan_link.py`, `test_tasks.py`, `test_termlaunch.py`, `test_task_new_model_hint.py`, `test_api_billing.py`, `test_web_polish.py` |
| login header, no cookie, Origin or token | `test_term_auth.py`, `test_term_renew.py`, `test_term_security.py`, `test_term_api.py`, `test_term_ws.py`, `test_term_v2.py`, `test_term_running.py`, `test_term_e2e.py`, `test_pane_size_sync.py`, `test_replay_after_resize.py`, `test_webterm_forget.py`, `test_control_integration.py`, `test_eureka_integration.py`, `test_eureka_pane.py`, `test_board_repo_delete.py`, `test_web_control.py`, `test_web_pause.py`, `test_web_eureka_tab.py`, `test_web_machine.py`, `test_web_terminal.py`, `test_desktop_app_login.py`, `test_term_secret_deny.py`, `term_helpers.py`, `eureka_page_js.py`, `fixtures/webterm/harness.js`, `fixtures/webboard/harness.js` |
| the server on the socket | `test_webapi.py`, `test_board_decisions.py`, `test_term_csp.py`, `test_term_vendor.py`, `test_term_model.py`, `test_web_map_data.py`, `test_web_map_page.py`, `test_next_action_views.py`, `test_overview_feed.py`, `test_pane_restore.py`, `test_desktop_app_window.py`, `test_graph_restart.py`, `test_finish_board.py`, `test_watch_round_cost.py` |
| no port, no pid file | `hermetic_env.py`, `deskapp_fakes.py`, `term_guard.py`, `conftest.py`, `box_world.py`, `test_ccbridge.py`, `test_config_env_keys.py`, `test_env_hermetic.py`, `test_term_guard_live.py`, `test_suite_guard_owner.py`, `test_termalias.py`, `test_eureka_close_done.py`, `test_load_robust_gate.py`, `test_linux_autostart.py`, `test_linux_doctor.py`, `test_linux_mac_only_code.py`, `test_autostart.py`, `test_ext.py`, `tools/dispatch_test/common.py`, `tools/helpers_test/common.py` |
| no phone, no removed file | `test_ntfy.py`, `test_plan_notice.py`, `test_web_board.py`, `test_term_split.py`, `test_board_split.py`, `test_web_theme.py`, `test_web_term_layout.py`, `test_web_term_plan_names.py`, `test_term_first_pane.py`, `test_shell_doubts.py`, `test_old_pages_gone.py`, `test_area_rules.py`, `test_rule_texts.py` |

**D (texts):**

| document | what |
|---|---|
| `docs/phone-remote.md` | deleted |
| `docs/desktop-app.md` | the login, "the board does not answer", its limit about the port; new: `app open`, `app dial` |
| `README.md` | the board's address, `term open`, the security section, `device`, `remote`, the config rows, macOS, the first start on Linux |
| `docs/ARCHITECTURE.md`, `docs/MAP.md`, `docs/overview.md` | rows of removed modules, "Terminal tab", "Invariants in full" |
| `docs/LESSONS.md` | history stays; the phone's and the launchd sections get one line "gone since …" |
| `.claude/rules/board.md` | Host, cookie, Origin, token, LaunchAgent -> socket, login header |
| `docs/design/STORE.md` | "In the browser", sign-in by Tailscale Serve: the way in is `app dial` and `person(uid)` |
| `docs/design/EUREKA.md`, `docs/design/HELPERS.md` | mentions of the cookie, the port and the browser |
| `orchestrator_rules/src/12-pane.md`, `30-supervise.md`, `50-lab.md`, `60-worker.md`, `70-reviewer.md`, `90-index.md`, `rulepack.py`, `contract.py` | only "never open the board's Terminal tab" goes, and what an agent prints for Ve (section 7); the browser tools stay |

**Stays although it sounds like the web:**

- The window opens outside links in the default browser: `deskapp.decide`, `deskapp_win.browse`, `xdg-utils`.
- A worker's or a pane's browser (Claude in Chrome): `--chrome`, `worker_chrome`, `runner.py`, `billing.py`, `small_path.py`, `test_worker_chrome.py`, `test_bakeoff_claude.py`.
- Addresses of other programs: `health.py`, `localmodel.py`, `pause_ollama.py`, `webmachine.py` (Prometheus; it also names Tailscale's network card), `otlp.py`, `otlp_metrics.py`, `otlp_spans.py`, `otlp_traces.py`, `otlp_usage.py`, and their tests: `test_hold_health.py`, `test_local_model.py`, `test_pause_models.py`, `test_otlp.py`, `test_traces_out.py`, `test_telemetry_inherited.py`, `test_load_robust_relay.py`, `test_model_bakeoff_rules.py`, `test_model_bakeoff_runner.py`, `test_problem_cmds.py`, `test_req_bg.py`, `tools/model_bakeoff/`, `tools/trace_trial.py`.
- `deploy/products/` (its own pages, Langfuse, Tailscale), with `test_products_place_chart.py` and `test_products_place_files.py`.
- `graphserver` as the module's name, also in `mergeq.py`, `jobstray.py`, `machine_live.py`, `termrestart.py`, `termrestore.py`, `deskapp_install.py`, `test_desktop_app_install.py`, `test_store_schema.py`. Renaming it would only cost merges.
- `termws.py` and `test_term_ws_idle.py`, `test_term_r1_fixes.py`: the framing is still spoken. `ntfy` itself: notices to a phone are not the board.
- `testenv_files.py`, `test_term_real_home_guard.py` and `test_helper_read.py` name the secret's file to keep it out: harmless, stays as a guard. `.claude/rules/jobs.md` lists `boardserver.py`, which stays.
- Words only: `web/plans.js`, `web/plans.css`, `web/term_menu.js`, `web/term_repos.js`, `test_web_visibility.py`, `test_web_plans_page.py`, `test_webeureka.py`, `test_term_ime.py`, `test_term_delete_dialog.py`, `test_term_waiting_badge.py`, `test_pane_goes_on.py`, `test_overview_wake.py`, `test_eureka_asks_orch.py`, `test_termhook_ask.py`, `test_tokens_round2.py`, `chrome_page.py`, `fake_beacon/`, `fixtures/webboard/make_fixtures.py`, `plan_graph.json`, `runs.json`, `fixtures/webplans/dom.js`.

## 12. Measurements

One window at a time in a headless GNOME session (private home, bus and compositor; a board with a port and a socket of its own), 1600x1000, real key events, today's page files. "Now" is today's TCP and WebSocket in the same window. (a) is the chosen way of section 4: two calls in flight, 256 KiB each. The machine did other work all the time (load 25 to 124 on 32 processors), so the two ways ran in turn; compare only within a row.

| measurement | now | (a) | bar |
|---|---|---|---|
| key to echo, plain shell, 8 runs of 100 keys: median / p95, median of runs (worst run's p95) | 1.5 / 8 (17) ms | 2 / 7.5 (12) ms | p95 at most +5 ms: **met** |
| 20 MB of output until drawn, 40 runs each: median (worst) | 2.62 (8.65) s | 2.04 (6.79) s | at most +25 %: **met** |
| the same: longest pause of the page | 159 (722) ms | 148 (798) ms | at most +25 %: **met**, -7 % |
| the same: longest pause of GTK's loop | 28 (50) ms | 30.5 (77) ms | at most +25 %: **met**, +9 % (the worst single run is above) |
| six streams beside Home and Machine, SHA-256 of each | 6 of 6 runs whole | 10 of 10 | nothing lost: **met** |
| 100 requests at once, 5 runs: all answered after (worst) | 247 (636) ms | 227 (324) ms | the window answers: **met**; GTK's longest pause 29 ms, now 24 ms |

- **Load.** The echo row is from load 25 to 45. Six earlier runs of the same setting at load 96 to 124 gave a p95 of 41.5 ms, now 34 ms. That is 7.5 ms more, but today's own runs went from 7 to 65 ms there, so they decide nothing. Step B measures the echo once more with the real window.
- **Whole or not.** The six streams with (a): 6 runs with 512 KiB a call, 4 with 256 KiB. In the 20 MB row one of today's 40 runs lost its connection and got 11.7 MB; it is counted. Without it today's medians are 2.62 s, 156 ms and 28 ms, and every mark stays.
- **Size and number of calls,** 20 MB, beside today's in turn: two calls of 512 KiB 2.71 s, but page pause 294 ms against 203 and GTK 43 ms against 31, both **missed**; one call of 512 KiB 1.56 s, with two 1.09 s; one call of 256 KiB 2.45 s against 1.66 s, **missed**.
- **The rejected ways,** beside today's in turn: (d) with four reads 1.69 s for 20 MB against 1.30 s, with one read 1.07 s against 0.73 s; (b) stopped short in 4 of 5 runs. Six streams were whole with (d) in 14 of 14 runs.
- **Pages** (Home, Terminal, Map, Machine, Eureka, Plans): 36 of 36 loads whole with (a), no violation of the content security policy, no page error. `DOMContentLoaded`, median per page of 5 loads: 23 to 62 ms, now 41 to 89 ms.
- **HTTP over the scheme**, same answers as now: `If-None-Match` -> 304 with no body; 403, 404 and 413 with their JSON body; POST with a body and an own header; `AbortError`; `localStorage`; `#/machine` after a reload; a fetch to another address refused by the policy. An answer that takes long arrives: POST after 45, 90 and 180 s, GET after 90 s; WebKit sets no limit of its own there.
- **Streams:** `close()` and a reload both end the board's side; a refused pane gives a close.
- **Untested:** other WebKitGTK versions and architectures, a real display with a graphics card, macOS and Windows shells, `dial` over a real SSH connection, raising the window from a notification's token, input from an input method over the new way. Read from today's code and not run, because the steps do not exist yet: a runner of one step that starts the board of the next, and the way back. Step A tests the first with both forms of the arguments (section 1); step C tries both on a scratch home before its merge.
