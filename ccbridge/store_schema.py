# -*- coding: utf-8 -*-
"""The store's SQL as docs/design/STORE.md gives it: the migrations (sections 2 and 2.3), the server's roles and a product's (6.1).
No code that runs here: `store_migrate.py` applies the migrations and makes a product, `cli_store.py` sends the roles to a new server.
`tests/test_store_migrate.py` compares this text with the document's: the document changes first, then a new migration."""

from .store_schema_approvals import V6
from .store_schema_door import V5
from .store_schema_sums import V7

# (version, SQL), numbered from 1, forward only; one that was applied anywhere is never edited, a change is the next number
V1 = r"""
CREATE TABLE migrations (version int PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), ccbridge text NOT NULL);

CREATE TABLE repos (key text PRIMARY KEY, path text NOT NULL, name text NOT NULL, doc jsonb NOT NULL DEFAULT '{}');

CREATE TABLE tasks (                                   -- a task, a plan or a review task
  id text PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('task','plan','review')),
  title text NOT NULL, state text NOT NULL,
  repo text, plan_id text REFERENCES tasks, review_of text REFERENCES tasks, req_id text,
  owner text, priority int, beacon_run text,
  started timestamptz, ended timestamptz,              -- first job claimed; done or abandoned
  hidden_at timestamptz, hidden_why text CHECK (hidden_why IN ('forgotten','start undone')),   -- on no list; the rows stay
  doc jsonb NOT NULL,                                  -- the whole task.json
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL,
  CHECK ((hidden_at IS NULL) = (hidden_why IS NULL)));
CREATE INDEX tasks_open ON tasks (state, updated) WHERE hidden_at IS NULL;
CREATE INDEX tasks_ended ON tasks (ended) WHERE ended IS NOT NULL;
CREATE INDEX tasks_plan ON tasks (plan_id) WHERE plan_id IS NOT NULL;
CREATE INDEX tasks_review ON tasks (review_of) WHERE review_of IS NOT NULL;

CREATE TABLE jobs (                                    -- also the job queue: state 'queued' waits for a slot and its holds
  id text PRIMARY KEY, task_id text REFERENCES tasks, kind text NOT NULL,
  state text NOT NULL,                                 -- queued, starting, running, then today's end states
  priority int NOT NULL DEFAULT 0, wants text[] NOT NULL DEFAULT '{}',   -- resources it holds while it runs
  host text NOT NULL, cwd text, runner_pid int, runner_start text,       -- a pid means something only with its host
  spool_key bytea,                                     -- signs what this job's runner spools (section 3)
  now_text text CHECK (char_length(now_text) <= 200), now_at timestamptz,        -- the worker's one line, each replaces the last
  doc jsonb NOT NULL, result jsonb,                    -- meta.json, result.json
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, claimed timestamptz, ended timestamptz);
CREATE INDEX jobs_task ON jobs (task_id, created);
CREATE INDEX jobs_live ON jobs (state) WHERE ended IS NULL;
CREATE UNIQUE INDEX jobs_one_per_tree ON jobs (host, cwd) WHERE ended IS NULL AND state <> 'queued' AND cwd IS NOT NULL;

CREATE TABLE holds (                                   -- one row while a live job holds a resource
  resource text NOT NULL, slot int NOT NULL DEFAULT 0, job_id text NOT NULL REFERENCES jobs,
  at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (resource, slot));

CREATE TABLE texts (                                   -- spec, checklist, brief, result ...: a new revision, never an overwrite
  owner text NOT NULL, name text NOT NULL, rev int NOT NULL,
  body text NOT NULL, sha256 text NOT NULL, locked boolean NOT NULL DEFAULT false,
  actor text NOT NULL, at timestamptz NOT NULL, PRIMARY KEY (owner, name, rev));

CREATE TABLE notes (                                   -- decisions.md, progress.md, observations.jsonl: append only
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner text NOT NULL, book text NOT NULL,
  at timestamptz, actor text NOT NULL, body text NOT NULL, ref text UNIQUE);
CREATE INDEX notes_owner ON notes (owner, book, id);

CREATE TABLE decisions (                               -- a plan's decision markers: decided again = a new row, the highest rev counts
  task_id text NOT NULL REFERENCES tasks, step text NOT NULL, rev bigint GENERATED ALWAYS AS IDENTITY,
  kind text NOT NULL, req_id text, reason text,
  actor text NOT NULL, at timestamptz NOT NULL, doc jsonb NOT NULL, PRIMARY KEY (task_id, step, rev));

CREATE TABLE findings (                                -- a review's findings, for lists; the file stays the original
  review_id text NOT NULL REFERENCES tasks, id text NOT NULL, task_id text REFERENCES tasks,
  severity text, state text NOT NULL, title text NOT NULL, doc jsonb NOT NULL, PRIMARY KEY (review_id, id));

CREATE TABLE names (                                   -- P3, T2, R1 ...
  item_id text PRIMARY KEY, kind text NOT NULL, n int, parent text, title text, path text,
  doc jsonb NOT NULL, created timestamptz NOT NULL);

CREATE TABLE goals (
  id text PRIMARY KEY, state text NOT NULL, title text NOT NULL, doc jsonb NOT NULL,
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL);
CREATE TABLE reqs (
  id text PRIMARY KEY, goal_id text REFERENCES goals, key text, state text NOT NULL, owner text, repo text, title text NOT NULL,
  doc jsonb NOT NULL, version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL);
CREATE UNIQUE INDEX reqs_key ON reqs (key) WHERE key IS NOT NULL AND state <> 'canceled';
CREATE INDEX reqs_state ON reqs (state, updated);
CREATE TABLE ideas (
  id text PRIMARY KEY, state text NOT NULL, title text NOT NULL, doc jsonb NOT NULL,
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL);
CREATE TABLE bg_runs (
  req_id text NOT NULL REFERENCES reqs, name text NOT NULL, state text NOT NULL, host text NOT NULL, pid int,
  doc jsonb NOT NULL, updated timestamptz NOT NULL, PRIMARY KEY (req_id, name));

CREATE TABLE merge_batches (
  repo text NOT NULL, id text NOT NULL, state text NOT NULL, base text, runner text NOT NULL,
  suite_pid int, suite_start text, out_path text,
  doc jsonb NOT NULL, started timestamptz NOT NULL, ended timestamptz, PRIMARY KEY (repo, id));
CREATE UNIQUE INDEX merge_one_running ON merge_batches (repo) WHERE ended IS NULL;
CREATE TABLE merge_queue (
  repo text NOT NULL, task_id text NOT NULL REFERENCES tasks, batch_id text, priority int NOT NULL DEFAULT 0,
  doc jsonb NOT NULL, enqueued timestamptz NOT NULL, PRIMARY KEY (repo, task_id));

CREATE TABLE messages (                                -- between orchestrators
  id text PRIMARY KEY, at timestamptz NOT NULL, sender text NOT NULL, recipients text[] NOT NULL,
  reply_to text, kind text, urgent boolean NOT NULL DEFAULT false, relay_turn text UNIQUE, doc jsonb NOT NULL);
CREATE INDEX messages_at ON messages (at);

CREATE TABLE events (                                  -- what happened to what, who, when
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tx xid8 NOT NULL DEFAULT pg_current_xact_id(),       -- for cursors: ids become visible out of order, see below
  at timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL CHECK (kind IN (
    'handover','question','answer','proposal','accepted','rejected','finding','merge','usage',    -- the Map counts these
    'created','state','decision','problem','milestone','needs-ve','system')),
  from_role text NOT NULL, to_role text,               -- who to whom; to_role is NULL when nobody is addressed
  actor text NOT NULL,                                 -- set by ccbridge, never by the caller: 've', 'pane ..', 'job ..'
  trust text NOT NULL CHECK (trust IN ('ccbridge','orchestrator','worker')),   -- who worded `text`
  level text NOT NULL DEFAULT 'info' CHECK (level IN ('info','warn','error')),
  repo text, plan_id text, task_id text, job_id text, req_id text,       -- no foreign key: an event outlives what it names
  text text NOT NULL CHECK (char_length(text) <= 500), -- a sentence
  ref text UNIQUE,                                     -- import, spool, retry: one source line gives one row
  reply_to text,                                       -- the `ref` this answers, accepts or rejects
  tokens_in bigint, tokens_cached bigint, tokens_out bigint, cost_usd numeric(12,6), work_ms bigint, wait_ms bigint,
  model text CHECK (model IS NULL OR kind IN ('handover','usage','proposal','merge')),   -- which model does / did it
  closed_at timestamptz, closed_by text,               -- a question, proposal or needs-ve is open while closed_at IS NULL
  CHECK (from_role IN ('ve','orchestrator','decider','eureka','builder','reviewer','gate','lab','merge_queue','github','ccbridge')),
  CHECK (to_role IN ('ve','orchestrator','decider','eureka','builder','reviewer','gate','lab','merge_queue','github','ccbridge')),
  CHECK (kind = 'usage' OR num_nonnulls(tokens_in, tokens_cached, tokens_out, cost_usd, work_ms, wait_ms) = 0));
CREATE INDEX events_at ON events (at);
CREATE INDEX events_tx ON events (tx, id);
CREATE INDEX events_task ON events (task_id, id) WHERE task_id IS NOT NULL;
CREATE INDEX events_plan ON events (plan_id, id) WHERE plan_id IS NOT NULL;
CREATE INDEX events_open ON events (id) WHERE closed_at IS NULL AND kind IN ('needs-ve','question','proposal');
CREATE INDEX events_model ON events (at, model) WHERE model IS NOT NULL;

CREATE TABLE routes (                                  -- which model builds a task: one row per choice
  task_id text NOT NULL REFERENCES tasks, attempt int NOT NULL CHECK (attempt > 0),
  doc jsonb NOT NULL CHECK (doc ? 'kind' AND doc ? 'difficulty'),        -- the features the choice was made from
  chosen text NOT NULL, used text,                     -- they differ in shadow mode; `used` is set when the job starts
  chosen_by text NOT NULL CHECK (chosen_by IN ('decider','rule','orchestrator','ve')),
  reason text NOT NULL, confidence real CHECK (confidence BETWEEN 0 AND 1), at timestamptz NOT NULL DEFAULT now(),
  ended timestamptz,                                   -- the task ended, or the next attempt was chosen; then:
  passed boolean, first_try boolean,                   -- accepted; accepted at its first proposal. NULL: given up for another reason
  rounds int, tokens bigint, cost_usd numeric(12,6), work_ms bigint, PRIMARY KEY (task_id, attempt),
  CHECK (ended IS NOT NULL OR num_nonnulls(passed, first_try, rounds, tokens, cost_usd, work_ms) = 0),
  CHECK (passed IS NOT NULL OR first_try IS NULL), CHECK (passed OR NOT first_try));

CREATE TABLE cursors (reader text PRIMARY KEY, last_tx xid8, last_id bigint, doc jsonb NOT NULL DEFAULT '{}', at timestamptz NOT NULL);
CREATE TABLE counters (name text PRIMARY KEY, next int NOT NULL);
CREATE TABLE kv (key text PRIMARY KEY, doc jsonb NOT NULL, version int NOT NULL DEFAULT 1, updated timestamptz NOT NULL);
CREATE TABLE imports (                                 -- one row per old file taken in or written back (section 4); the highest rev counts
  source text NOT NULL, path text NOT NULL, rev int NOT NULL DEFAULT 1, sha256 text NOT NULL, bytes bigint NOT NULL, rows int NOT NULL,
  target text NOT NULL, at timestamptz NOT NULL, PRIMARY KEY (source, path, rev));

CREATE FUNCTION events_tell() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN PERFORM pg_notify('events', NEW.kind); RETURN NULL; END $$;
CREATE TRIGGER events_tell AFTER INSERT OR UPDATE ON events FOR EACH ROW EXECUTE FUNCTION events_tell();
CREATE FUNCTION now_tell() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN PERFORM pg_notify('events', 'now'); RETURN NULL; END $$;
CREATE TRIGGER now_tell AFTER UPDATE OF now_text ON jobs FOR EACH ROW WHEN (NEW.now_text IS DISTINCT FROM OLD.now_text)
  EXECUTE FUNCTION now_tell();
CREATE FUNCTION task_over() RETURNS trigger LANGUAGE plpgsql AS $$          -- the end of a task or plan closes its open rows
  BEGIN UPDATE events SET closed_at = now(), closed_by = 'ended' WHERE closed_at IS NULL AND kind IN ('needs-ve','question','proposal')
          AND (task_id = NEW.id OR (task_id IS NULL AND plan_id = NEW.id)); RETURN NULL; END $$;
CREATE TRIGGER task_over AFTER UPDATE OF ended ON tasks FOR EACH ROW WHEN (OLD.ended IS NULL AND NEW.ended IS NOT NULL)
  EXECUTE FUNCTION task_over();
CREATE FUNCTION texts_locked() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.owner || '/' || NEW.name, 0));
    IF EXISTS (SELECT 1 FROM texts WHERE owner = NEW.owner AND name = NEW.name AND locked) THEN
      RAISE EXCEPTION 'text %/% is locked', NEW.owner, NEW.name; END IF;
    RETURN NEW;
  END $$;
CREATE TRIGGER texts_locked BEFORE INSERT ON texts FOR EACH ROW EXECUTE FUNCTION texts_locked();
CREATE FUNCTION prune_events(keep interval, most int) RETURNS bigint
  LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH old AS (SELECT id FROM events WHERE NOT (kind IN ('needs-ve','question','proposal') AND closed_at IS NULL)
      AND at < now() - greatest(keep, interval '365 days') ORDER BY at LIMIT most),
    gone AS (DELETE FROM events USING old WHERE events.id = old.id RETURNING 1)
  SELECT count(*) FROM gone $$;
REVOKE EXECUTE ON FUNCTION prune_events(interval, int) FROM PUBLIC;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO factory, factory_read;
REVOKE SELECT ON jobs FROM factory_read;
GRANT SELECT (id, task_id, kind, state, priority, wants, host, cwd, now_text, now_at, doc, result, version, created, claimed, ended)
  ON jobs TO factory_read;
GRANT INSERT, UPDATE ON repos, tasks, jobs, findings, names, goals, reqs, ideas, bg_runs, merge_batches, merge_queue,
  cursors, counters, kv TO factory;
GRANT INSERT ON texts, notes, decisions, messages, events, routes, imports TO factory;    -- history: no UPDATE, no DELETE
GRANT UPDATE (closed_at, closed_by) ON events TO factory;
GRANT UPDATE (used, ended, passed, first_try, rounds, tokens, cost_usd, work_ms) ON routes TO factory;   -- never the choice
GRANT INSERT, DELETE ON holds TO factory;
GRANT DELETE ON merge_queue, kv, cursors TO factory;
GRANT EXECUTE ON FUNCTION prune_events(interval, int) TO factory;
"""
# two people: `people`, whose each row is, private repositories
V2 = r"""
CREATE TABLE people (                                  -- never deleted; `id` never changes
  id text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9]{0,15}$'), name text NOT NULL,
  account text UNIQUE,                                 -- the Linux account; NULL: the only one there is
  git_name text, git_mail text,                        -- his commits' author; NULL: what git is set to
  state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','left')),
  slots int NOT NULL CHECK (slots >= 0),               -- worker slots that are his for sure; the machine's total is the sum
  seen timestamptz,                                    -- his runner's last call
  doc jsonb NOT NULL DEFAULT '{}', version int NOT NULL DEFAULT 1,       -- doc: where his notices go, his choices
  CHECK (state = 'active' OR slots = 0));
INSERT INTO people (id, name, slots) VALUES ('ve', 'Ve', 24);

ALTER TABLE repos ADD person text REFERENCES people;   -- NULL: shared; else private to him
ALTER TABLE tasks ADD person text NOT NULL DEFAULT 've' REFERENCES people;         -- whose plan or task it is
ALTER TABLE jobs ADD person text NOT NULL DEFAULT 've' REFERENCES people;          -- whose runner, login and Claude plan
ALTER TABLE bg_runs ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE goals ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE reqs ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE ideas ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE messages ADD person text NOT NULL DEFAULT 've' REFERENCES people;      -- the sender's
ALTER TABLE routes ADD person text NOT NULL DEFAULT 've' REFERENCES people;        -- whose Claude plan was used
ALTER TABLE events ADD person text REFERENCES people;  -- who must act or did it; `usage`: whose Claude plan. NULL: the owner of its plan, task or REQ
CREATE INDEX tasks_person ON tasks (person, state) WHERE ended IS NULL;
CREATE INDEX jobs_person ON jobs (person, state) WHERE ended IS NULL;

CREATE FUNCTION job_stays() RETURNS trigger LANGUAGE plpgsql AS $$          -- a job that began ends under the one who began it
  BEGIN RAISE EXCEPTION 'job % runs as %', OLD.id, OLD.person; END $$;
CREATE TRIGGER job_stays BEFORE UPDATE OF person ON jobs FOR EACH ROW
  WHEN (OLD.state <> 'queued' AND NEW.person <> OLD.person) EXECUTE FUNCTION job_stays();
CREATE FUNCTION private_repo() RETURNS trigger LANGUAGE plpgsql AS $$       -- nobody owns open work in another's private repository
  DECLARE whose text; BEGIN
    PERFORM pg_advisory_xact_lock_shared(hashtextextended('repo ' || NEW.repo, 0));     -- waits for `repo_private` under way, also of a new row
    SELECT person INTO whose FROM repos WHERE NEW.repo IN (key, path);
    IF whose <> NEW.person THEN RAISE EXCEPTION 'repository % is private to %: share it first', NEW.repo, whose; END IF;
    RETURN NEW; END $$;
CREATE TRIGGER private_repo BEFORE INSERT OR UPDATE OF person, repo ON tasks FOR EACH ROW
  WHEN (NEW.ended IS NULL AND NEW.repo IS NOT NULL) EXECUTE FUNCTION private_repo();
CREATE FUNCTION repo_private() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('repo ' || r, 0)) FROM unnest(ARRAY[NEW.key, NEW.path]) r;   -- waits for new work under way
    IF EXISTS (SELECT 1 FROM tasks WHERE repo IN (NEW.key, NEW.path) AND ended IS NULL AND person <> NEW.person) THEN
      RAISE EXCEPTION 'repository % has open work of somebody else than %', NEW.key, NEW.person; END IF;
    RETURN NEW; END $$;
CREATE TRIGGER repo_private BEFORE INSERT OR UPDATE OF person ON repos FOR EACH ROW
  WHEN (NEW.person IS NOT NULL) EXECUTE FUNCTION repo_private();
CREATE FUNCTION usage_person() RETURNS trigger LANGUAGE plpgsql AS $$       -- tokens count for the one whose job used them, for ever
  BEGIN NEW.person := coalesce((SELECT person FROM jobs WHERE id = NEW.job_id), 've'); RETURN NEW; END $$;
CREATE TRIGGER usage_person BEFORE INSERT ON events FOR EACH ROW WHEN (NEW.kind = 'usage' AND NEW.person IS NULL)
  EXECUTE FUNCTION usage_person();

GRANT SELECT ON people TO factory, factory_read;
GRANT SELECT (person) ON jobs TO factory_read;
GRANT INSERT, UPDATE ON people TO factory;
GRANT UPDATE (person) ON routes TO factory;
"""
# a hidden task is no open work: nobody sees it and nothing ends it
V3 = r"""
CREATE OR REPLACE FUNCTION repo_private() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('repo ' || r, 0)) FROM unnest(ARRAY[NEW.key, NEW.path]) r;   -- waits for new work under way
    IF EXISTS (SELECT 1 FROM tasks WHERE repo IN (NEW.key, NEW.path) AND ended IS NULL AND hidden_at IS NULL AND person <> NEW.person) THEN
      RAISE EXCEPTION 'repository % has open work of somebody else than %', NEW.key, NEW.person; END IF;
    RETURN NEW; END $$;
DROP TRIGGER private_repo ON tasks;
CREATE TRIGGER private_repo BEFORE INSERT OR UPDATE OF person, repo, ended, hidden_at ON tasks FOR EACH ROW     -- also reopened, or shown again
  WHEN (NEW.ended IS NULL AND NEW.hidden_at IS NULL AND NEW.repo IS NOT NULL) EXECUTE FUNCTION private_repo();
"""
# holds with an amount, resources with a capacity (step 6c)
V4 = r"""
-- first the end of a job under way: it is committed and seen here, or it waits and meets `job_over`
LOCK TABLE jobs, holds IN ACCESS EXCLUSIVE MODE;
-- what jobs hold when this runs: a job of version 3 has its names in `wants` only
DELETE FROM holds USING jobs j WHERE j.id = job_id AND j.ended IS NOT NULL;
CREATE TABLE resources (                               -- what a job can hold; a name nobody set up gets a row with capacity 1 when a job wants it
  name text PRIMARY KEY, capacity int NOT NULL CHECK (capacity > 0), unit text NOT NULL DEFAULT 'piece',
  grp text);                                           -- several of a kind: `card` = any card with room
INSERT INTO resources (name, capacity) SELECT resource, count(*) FROM holds GROUP BY resource;
INSERT INTO resources (name, capacity) SELECT DISTINCT w, 1 FROM jobs, unnest(wants) w WHERE ended IS NULL ON CONFLICT DO NOTHING;
INSERT INTO holds (resource, job_id, at) SELECT DISTINCT ON (w) w, id, coalesce(claimed, created) FROM jobs, unnest(wants) w     -- two live rows
  WHERE ended IS NULL AND state <> 'queued' AND NOT EXISTS (SELECT 1 FROM holds h WHERE h.resource = w)     -- with one name: the older one's runner is dead
  ORDER BY w, coalesce(claimed, created) DESC, id DESC;
ALTER TABLE jobs ADD amounts int[] NOT NULL DEFAULT '{}',                -- beside `wants` (a resource or a group), in its order; empty: 1 of each
  ADD CHECK (cardinality(amounts) IN (0, cardinality(wants)) AND 0 < ALL (amounts) AND array_position(amounts, NULL) IS NULL);
ALTER TABLE holds DROP CONSTRAINT holds_pkey, DROP COLUMN slot,
  ADD amount int NOT NULL DEFAULT 1 CHECK (amount > 0), ADD PRIMARY KEY (resource, job_id), ADD FOREIGN KEY (resource) REFERENCES resources;
CREATE FUNCTION holds_fit() RETURNS trigger LANGUAGE plpgsql AS $$          -- also when some other code than the claim writes
  DECLARE most int; BEGIN
    SELECT capacity INTO most FROM resources WHERE name = NEW.resource FOR UPDATE;
    IF NEW.amount + (SELECT coalesce(sum(amount), 0) FROM holds WHERE resource = NEW.resource) > most THEN
      RAISE EXCEPTION 'no room for % on %', NEW.amount, NEW.resource; END IF;
    RETURN NEW; END $$;
CREATE TRIGGER holds_fit BEFORE INSERT ON holds FOR EACH ROW EXECUTE FUNCTION holds_fit();
CREATE FUNCTION job_over() RETURNS trigger LANGUAGE plpgsql AS $$           -- also when a runner with the code of version 3 writes the end
  BEGIN DELETE FROM holds WHERE job_id = NEW.id; RETURN NULL; END $$;
CREATE TRIGGER job_over AFTER UPDATE ON jobs FOR EACH ROW WHEN (OLD.ended IS NULL AND NEW.ended IS NOT NULL) EXECUTE FUNCTION job_over();
GRANT SELECT ON resources TO factory, factory_read;
GRANT INSERT, UPDATE ON resources TO factory;
GRANT SELECT (amounts) ON jobs TO factory_read;
"""
MIGRATIONS = ((1, V1), (2, V2), (3, V3), (4, V4), (5, V5), (6, V6), (7, V7))
LATEST = MIGRATIONS[-1][0]

# run once by the superuser of a new, empty server; %(role)s is a quoted SCRAM verifier (`store_migrate.verifier`), never the password
ROLES = r"""
CREATE ROLE factory_owner NOLOGIN;
CREATE ROLE factory LOGIN PASSWORD %(factory)s;
CREATE ROLE factory_read LOGIN PASSWORD %(factory_read)s;
CREATE ROLE dbadmin LOGIN CREATEDB CREATEROLE PASSWORD %(dbadmin)s;
CREATE ROLE barman LOGIN REPLICATION PASSWORD %(barman)s;
GRANT factory_owner TO factory WITH INHERIT FALSE, SET TRUE;
GRANT pg_read_all_settings, pg_read_all_stats, pg_checkpoint TO barman;
CREATE DATABASE factory OWNER factory_owner;
REVOKE CONNECT, TEMPORARY ON DATABASE factory FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC;
GRANT CONNECT ON DATABASE factory TO factory, factory_read;
GRANT CONNECT ON DATABASE postgres TO dbadmin, barman;
"""
LOGINS = ("factory", "factory_read", "dbadmin", "barman")

# run by `dbadmin`, statement by statement (CREATE DATABASE takes no transaction); NAME is a quoted, checked name
PRODUCT = r"""
CREATE ROLE NAME LOGIN PASSWORD %(password)s;
GRANT NAME TO dbadmin WITH INHERIT TRUE, SET TRUE;
CREATE DATABASE NAME OWNER NAME;
REVOKE CONNECT, TEMPORARY ON DATABASE NAME FROM PUBLIC;
"""
