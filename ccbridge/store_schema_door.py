# -*- coding: utf-8 -*-
"""Migration 5: who may write which row through the store's door (docs/design/STORE.md 3.2, "Rights"). No code that runs here.

The door's transactions take the role `factory_door` (`store_door_rights.enter`) and name their person. That role may write only the
columns granted here, and each table it may write has a trigger `door` that judges the row before and after. So a function, a column or a
table added later is refused until it has a rule. The core's own transactions have the role `factory`: no trigger's body runs for them."""

VERSION = 5                     # what config `door` needs of a store; with the door off nothing outside `store_door*` uses what it brings
ROLE = "factory_door"
MAKE = (f"CREATE ROLE {ROLE} NOLOGIN", f"GRANT {ROLE} TO factory WITH INHERIT FALSE, SET TRUE")      # by `dbadmin`, before migration 5: a role is the server's

V5 = r"""
CREATE FUNCTION door_me() RETURNS text LANGUAGE plpgsql STABLE AS $$        -- whom this transaction works for
  DECLARE me text := current_setting('ccbridge.person', true); BEGIN
    IF coalesce(me, '') = '' THEN RAISE insufficient_privilege USING MESSAGE = 'this change names no person'; END IF;
    RETURN me; END $$;
CREATE FUNCTION door_no(what text, whose text) RETURNS void LANGUAGE plpgsql AS $$
  BEGIN RAISE insufficient_privilege USING MESSAGE = format('%s is %s''s, this caller works for %s: only %s changes it', what, whose, door_me(), whose); END $$;
CREATE FUNCTION door_never(what text) RETURNS void LANGUAGE plpgsql AS $$
  BEGIN RAISE insufficient_privilege USING MESSAGE = what; END $$;
CREATE FUNCTION door_given(item text) RETURNS boolean LANGUAGE sql STABLE AS $$     -- handed on in this very transaction
  SELECT coalesce(coalesce(nullif(current_setting('ccbridge.given', true), ''), '[]')::jsonb ? item, false) $$;
CREATE FUNCTION door_id(item text, form text) RETURNS void LANGUAGE plpgsql AS $$   -- a caller makes ids: plain ones, that hold no separator of anything
  BEGIN
    IF (item ~ form AND length(item) <= 150) IS NOT TRUE THEN PERFORM door_never(format('%s is no id ccbridge makes', to_json(left(item, 80)))); END IF; END $$;
CREATE FUNCTION door_whose(name text) RETURNS text LANGUAGE sql IMMUTABLE AS $$     -- `orch_ident.person_of`
  SELECT CASE WHEN name ~ '^[a-z][a-z0-9]{0,15}:.' AND split_part(name, ':', 1) NOT IN ('app', 'repo', 'ccbridge') THEN split_part(name, ':', 1) ELSE 've' END $$;
CREATE FUNCTION door_task(item text) RETURNS void LANGUAGE plpgsql AS $$
  DECLARE whose text; BEGIN
    SELECT person INTO whose FROM tasks WHERE id = item;
    IF whose <> door_me() AND NOT door_given(item) THEN PERFORM door_no(item, whose); END IF; END $$;
CREATE FUNCTION door_job(item text) RETURNS void LANGUAGE plpgsql AS $$
  DECLARE whose text; BEGIN
    SELECT person INTO whose FROM jobs WHERE id = item;
    IF whose <> door_me() THEN PERFORM door_no(item, whose); END IF; END $$;
CREATE FUNCTION door_wish(item text) RETURNS void LANGUAGE plpgsql AS $$            -- a goal, REQ or idea
  DECLARE whose text; BEGIN
    SELECT person INTO whose FROM (SELECT person FROM reqs WHERE id = item UNION ALL SELECT person FROM goals WHERE id = item
      UNION ALL SELECT person FROM ideas WHERE id = item) x WHERE person <> door_me() LIMIT 1;
    IF whose IS NOT NULL THEN PERFORM door_no(item, whose); END IF; END $$;
CREATE FUNCTION door_owner(name text) RETURNS void LANGUAGE plpgsql AS $$           -- an orchestrator's name in a row or its document
  BEGIN
    IF name <> '' AND name !~ '(^|:)(legacy-)?unknown$' AND door_whose(name) <> door_me() THEN PERFORM door_no('the name ' || name, door_whose(name)); END IF; END $$;
CREATE FUNCTION door_actor(who text) RETURNS void LANGUAGE plpgsql AS $$           -- who did it: the person, a name of theirs, or a word that is nobody's
  BEGIN
    IF who = door_me() THEN RETURN; END IF;
    IF lower(translate(who, '_-', '  ')) ~ '^(ccbridge|merge queue|import|github|gate|lab|decider|job( .*)?)$' THEN
      PERFORM door_never(format('%s is a name of ccbridge itself, never a caller''s', who)); END IF;
    IF EXISTS (SELECT 1 FROM people WHERE id = who) THEN PERFORM door_no('the name ' || who, who); END IF;
    IF who ~ '[:/]' OR who = 'overview' THEN PERFORM door_owner(who); END IF; END $$;
CREATE FUNCTION door_doc(doc jsonb, whose text) RETURNS void LANGUAGE plpgsql AS $$         -- what a document says of its person and owner
  BEGIN
    IF doc ->> 'person' <> whose THEN PERFORM door_no('the person in that document', doc ->> 'person'); END IF;
    IF whose = door_me() THEN PERFORM door_owner(doc ->> 'owner');
    ELSIF doc ->> 'owner' <> '' AND door_whose(doc ->> 'owner') NOT IN (whose, door_me()) THEN
      PERFORM door_no('the name ' || (doc ->> 'owner'), door_whose(doc ->> 'owner')); END IF; END $$;

CREATE FUNCTION door_tasks() RETURNS trigger LANGUAGE plpgsql AS $$
  DECLARE me text := door_me(); new_ boolean := TG_OP = 'INSERT'; BEGIN
    IF new_ THEN
      IF NEW.person <> me THEN PERFORM door_no(NEW.id, NEW.person); END IF;
      PERFORM door_id(NEW.id, '^(?!(G|REQ|I)-[0-9]+$)[A-Za-z0-9][A-Za-z0-9._-]*$');         -- nor one of a goal, REQ or idea: texts and notes know both by id
    ELSE
      IF OLD.person <> me AND NOT door_given(OLD.id) AND NOT (NEW.person = me AND EXISTS (       -- a plan one gave away and nobody took yet comes back
          SELECT 1 FROM tasks t LEFT JOIN tasks o ON o.id = t.review_of JOIN tasks p ON p.id IN (t.id, t.plan_id, o.plan_id) AND p.kind = 'plan'
            WHERE t.id = OLD.id AND p.doc #>> '{given,from}' = me AND coalesce(p.doc ->> 'owner', '') ~ '^$|(^|:)unknown$'
              AND door_whose(coalesce(p.doc ->> 'owner', '')) = p.doc #>> '{given,to}')) THEN
        PERFORM door_no(OLD.id, OLD.person); END IF;
      IF NEW.person <> OLD.person THEN
        IF me NOT IN (OLD.person, NEW.person) THEN PERFORM door_no(OLD.id, OLD.person); END IF;
        IF (OLD.id, OLD.doc, OLD.state, OLD.plan_id, OLD.review_of, OLD.repo, OLD.owner) IS DISTINCT FROM
           (NEW.id, NEW.doc, NEW.state, NEW.plan_id, NEW.review_of, NEW.repo, NEW.owner) THEN
          PERFORM door_never(OLD.id || ' changes hands as it is, nothing else of it changes with that'); END IF;
        PERFORM set_config('ccbridge.given', (coalesce(nullif(current_setting('ccbridge.given', true), ''), '[]')::jsonb || to_jsonb(OLD.id))::text, true);
        RETURN NEW; END IF; END IF;
    IF new_ OR (NEW.plan_id, NEW.doc -> 'plan') IS DISTINCT FROM (OLD.plan_id, OLD.doc -> 'plan') THEN
      PERFORM door_task(NEW.plan_id), door_task(NEW.doc ->> 'plan'); END IF;
    IF new_ OR (NEW.review_of, NEW.doc -> 'review_of') IS DISTINCT FROM (OLD.review_of, OLD.doc -> 'review_of') THEN
      PERFORM door_task(NEW.review_of), door_task(NEW.doc ->> 'review_of'); END IF;
    IF new_ OR (NEW.req_id, NEW.doc -> 'req') IS DISTINCT FROM (OLD.req_id, OLD.doc -> 'req') THEN
      PERFORM door_wish(NEW.req_id), door_wish(NEW.doc ->> 'req'); END IF;
    IF new_ OR (NEW.owner, NEW.doc -> 'owner', NEW.doc -> 'person') IS DISTINCT FROM (OLD.owner, OLD.doc -> 'owner', OLD.doc -> 'person') THEN
      PERFORM door_doc(NEW.doc, NEW.person), door_doc(jsonb_build_object('owner', NEW.owner), NEW.person); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON tasks FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_tasks();

CREATE FUNCTION door_jobs() RETURNS trigger LANGUAGE plpgsql AS $$
  DECLARE me text := door_me(); BEGIN
    IF TG_OP = 'INSERT' THEN
      IF NEW.person <> me THEN PERFORM door_no(NEW.id, NEW.person); END IF;
      PERFORM door_id(NEW.id, '^[A-Za-z0-9][A-Za-z0-9._-]*$');
    ELSIF NEW.person <> OLD.person THEN                                     -- a queued one goes along with its task (`give`)
      IF NOT door_given(OLD.task_id) OR OLD.state <> 'queued' OR OLD.doc <> NEW.doc THEN PERFORM door_no(OLD.id, OLD.person); END IF;
      RETURN NEW;
    ELSIF OLD.person <> me THEN PERFORM door_no(OLD.id, OLD.person); END IF;
    PERFORM door_task(NEW.task_id), door_task(NEW.doc ->> 'task'), door_doc(NEW.doc, NEW.person);
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON jobs FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_jobs();

CREATE FUNCTION door_part() RETURNS trigger LANGUAGE plpgsql AS $$          -- a row that belongs to a task, job or REQ: the arguments name its columns
  DECLARE me text := door_me(); r jsonb; col text; item text; BEGIN
    FOREACH r IN ARRAY CASE TG_OP WHEN 'INSERT' THEN ARRAY[to_jsonb(NEW)] WHEN 'DELETE' THEN ARRAY[to_jsonb(OLD)] ELSE ARRAY[to_jsonb(OLD), to_jsonb(NEW)] END LOOP
      FOREACH col IN ARRAY TG_ARGV LOOP
        item := r ->> col;
        IF col IN ('owner', 'item_id', 'req_id') AND NOT EXISTS (SELECT 1 FROM tasks WHERE id = item UNION ALL SELECT 1 FROM reqs WHERE id = item
            UNION ALL SELECT 1 FROM goals WHERE id = item UNION ALL SELECT 1 FROM ideas WHERE id = item) THEN
          PERFORM door_never(format('%s has no row %s', TG_TABLE_NAME, item)); END IF;
        IF col = 'job_id' THEN PERFORM door_job(item); ELSE PERFORM door_task(item), door_wish(item); END IF;
      END LOOP;
      IF TG_OP = 'INSERT' THEN PERFORM door_actor(r ->> 'actor'); END IF;
      IF r ->> 'person' <> me AND NOT coalesce(door_given(r ->> 'task_id'), false) THEN PERFORM door_no('that row of ' || TG_TABLE_NAME, r ->> 'person'); END IF;
    END LOOP;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER door BEFORE INSERT ON texts FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('owner');
CREATE TRIGGER door BEFORE INSERT ON notes FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('owner');
CREATE TRIGGER door BEFORE INSERT ON decisions FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('task_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON findings FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('review_id', 'task_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON routes FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('task_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON bg_runs FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('req_id');
CREATE TRIGGER door BEFORE DELETE ON holds FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('job_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON names FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('item_id');

CREATE FUNCTION door_number() RETURNS trigger LANGUAGE plpgsql AS $$        -- P7 is one plan of a repository, and nobody uses the numbers up
  BEGIN
    IF EXISTS (SELECT 1 FROM names WHERE kind = 'plan' AND n = NEW.n AND path IS NOT DISTINCT FROM NEW.path AND item_id <> NEW.item_id)
      OR NEW.n > 100 + (SELECT coalesce(max(n), 0) FROM names WHERE kind = 'plan') THEN PERFORM door_never(format('P%s is taken, or far from the next short number', NEW.n)); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door_number BEFORE INSERT OR UPDATE OF n ON names FOR EACH ROW WHEN (current_user = 'factory_door' AND NEW.kind = 'plan') EXECUTE FUNCTION door_number();

CREATE FUNCTION door_wishes() RETURNS trigger LANGUAGE plpgsql AS $$        -- goals, reqs, ideas
  DECLARE me text := door_me(); r jsonb := to_jsonb(NEW); BEGIN
    IF TG_OP = 'UPDATE' AND OLD.person <> me THEN PERFORM door_no(OLD.id, OLD.person); END IF;
    IF NEW.person <> me THEN PERFORM door_no(NEW.id, NEW.person); END IF;
    IF TG_OP = 'INSERT' THEN PERFORM door_id(NEW.id, '^(G|REQ|I)-[1-9][0-9]*$'); END IF;
    PERFORM door_doc(NEW.doc, NEW.person), door_owner(r ->> 'owner'), door_wish(r ->> 'goal_id'), door_wish(NEW.doc ->> 'goal');
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON goals FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_wishes();
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON reqs FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_wishes();
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON ideas FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_wishes();

CREATE FUNCTION door_messages() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    IF NEW.sender = 'ccbridge' OR NEW.kind = 'system' AND NEW.sender <> door_me() || ':ccbridge' THEN PERFORM door_never('a message of ccbridge itself is never a caller''s'); END IF;
    IF NEW.person <> door_me() THEN PERFORM door_no('that message', NEW.person); END IF;
    IF NEW.doc ->> 'from' IS DISTINCT FROM NEW.sender OR NEW.doc ->> 'kind' IS DISTINCT FROM NEW.kind THEN PERFORM door_never('a message''s document names its sender and kind'); END IF;
    PERFORM door_owner(NEW.sender), door_id(NEW.id, '^[A-Za-z0-9][A-Za-z0-9._-]*$');
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT ON messages FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_messages();

CREATE FUNCTION door_events() RETURNS trigger LANGUAGE plpgsql AS $$
  DECLARE me text := door_me(); BEGIN
    IF TG_OP = 'INSERT' THEN
      IF NEW.person <> me THEN PERFORM door_no('that event', NEW.person); END IF;
      IF NEW.from_role NOT IN ('ve', 'orchestrator', 'eureka', 'builder', 'reviewer') OR NEW.from_role = 've' AND NEW.actor <> me THEN
        PERFORM door_never(format('an event %s of %s is never a caller''s', NEW.kind, NEW.from_role)); END IF;
      IF NEW.trust = 'ccbridge' THEN PERFORM door_never('only ccbridge itself writes an event with its own trust'); END IF;
      IF NEW.at <> now() AND NEW.kind <> 'usage' OR NEW.at > now() THEN PERFORM door_never('an event is written when it happens'); END IF;
      IF num_nonnulls(NEW.closed_at, NEW.closed_by) > 0 THEN PERFORM door_never('a new event is open'); END IF;
      IF NOT (NEW.ref IS NULL OR NEW.ref ~ '^(ask|req-ask|log|mergeq-line):[0-9a-f]{32}$'      -- a name says a thing once: a caller takes none that is the core's or another's
          OR NEW.kind = 'usage' AND coalesce(starts_with(NEW.ref, 'usage:' || NEW.job_id || ':'), false)
          OR EXISTS (SELECT 1 FROM messages WHERE 'msg:' || id = NEW.ref AND person = me)) THEN
        PERFORM door_never(format('the name %s of an event is never a caller''s', to_json(left(NEW.ref, 80)))); END IF;
      IF EXISTS (SELECT 1 FROM repos WHERE key = NEW.repo AND person <> me) THEN PERFORM door_never('that is a private repository of somebody else'); END IF;
      PERFORM door_actor(NEW.actor);
    ELSIF OLD.closed_at IS NOT NULL OR OLD.kind NOT IN ('needs-ve', 'question', 'proposal') THEN PERFORM door_never('that event is not open');
    ELSE PERFORM door_actor(nullif(NEW.closed_by, 'ended')); END IF;
    PERFORM door_task(NEW.task_id), door_task(NEW.plan_id), door_job(NEW.job_id), door_wish(NEW.req_id);
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON events FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_events();

CREATE FUNCTION door_repos() RETURNS trigger LANGUAGE plpgsql AS $$         -- a shared one is everybody's
  BEGIN
    IF TG_OP = 'UPDATE' AND OLD.person <> door_me() THEN PERFORM door_no('the private repository ' || OLD.name, OLD.person); END IF;
    IF NEW.person <> door_me() THEN PERFORM door_no('the private repository ' || NEW.name, NEW.person); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON repos FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_repos();

CREATE FUNCTION door_people() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN IF OLD.id <> door_me() THEN PERFORM door_no('that row of people', OLD.id); END IF; RETURN NEW; END $$;
CREATE TRIGGER door BEFORE UPDATE ON people FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_people();

CREATE FUNCTION door_cursors() RETURNS trigger LANGUAGE plpgsql AS $$       -- a reader's place begins with its person
  DECLARE reader text := CASE TG_OP WHEN 'DELETE' THEN OLD.reader ELSE NEW.reader END; BEGIN
    IF NOT starts_with(reader, door_me() || '/') THEN PERFORM door_no('the place ' || reader, split_part(reader, '/', 1)); END IF;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE OR DELETE ON cursors FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_cursors();

CREATE FUNCTION door_kv() RETURNS trigger LANGUAGE plpgsql AS $$            -- each kind of document by its key; one that is not here is the core's
  DECLARE me text := door_me(); k text; e text; was jsonb := 'null'; now_ jsonb := 'null'; BEGIN
    IF TG_OP <> 'INSERT' THEN k := OLD.key; was := OLD.doc; END IF;
    IF TG_OP <> 'DELETE' THEN k := NEW.key; now_ := NEW.doc; END IF;
    IF starts_with(k, me || '/') THEN NULL;
    ELSIF k IN ('orch.status', 'billing.eureka', 'eureka.sched', 'eureka.sched_ended', 'eureka.sched_closed') THEN       -- everybody's in one: by entry
      IF jsonb_typeof(was) <> 'object' THEN was := '{}'; END IF;
      IF jsonb_typeof(now_) NOT IN ('object', 'null') THEN PERFORM door_never(k || ' has an entry for each'); END IF;
      IF jsonb_typeof(now_) <> 'object' THEN now_ := '{}'; END IF;
      FOR e IN SELECT x FROM jsonb_object_keys(was || now_) x WHERE was -> x IS DISTINCT FROM now_ -> x LOOP
        IF k = 'orch.status' THEN PERFORM door_owner(e);
        ELSIF NOT starts_with(e, me || '/') THEN PERFORM door_no(format('%s in %s', e, k), split_part(e, '/', 1)); END IF;
      END LOOP;
    ELSIF starts_with(k, 'eureka.pane_wait.') THEN
      IF coalesce(was ->> 'person', me) <> me OR coalesce(now_ ->> 'person', me) <> me THEN PERFORM door_no(k, coalesce(was ->> 'person', now_ ->> 'person')); END IF;
    ELSIF k IN ('orch.headsup', 'pause.models', 'stopall.notrec', 'stray_ack') OR starts_with(k, 'ab.') THEN NULL;      -- the machine's: whoever looks writes what they saw
    ELSE PERFORM door_never(k || ' is ccbridge''s own or another person''s document'); END IF;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE OR DELETE ON kv FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_kv();

GRANT SELECT ON tasks, holds, resources, texts, notes, decisions, findings, names, goals, reqs, ideas, bg_runs, merge_batches, merge_queue, messages, events,
  routes, repos, people, cursors, counters, kv TO factory_door;
GRANT SELECT (id, task_id, kind, state, priority, wants, amounts, host, cwd, runner_pid, runner_start, now_text, now_at, doc, result, version, created,
  claimed, ended, person) ON jobs TO factory_door;
GRANT INSERT (id, kind, title, state, repo, plan_id, review_of, req_id, owner, priority, beacon_run, ended, person, doc, created, updated),
  UPDATE (kind, title, state, repo, plan_id, review_of, req_id, owner, priority, beacon_run, started, ended, hidden_at, hidden_why, person, doc, version, updated)
  ON tasks TO factory_door;
GRANT INSERT (id, task_id, kind, state, wants, host, cwd, spool_key, doc, person, created),
  UPDATE (state, doc, result, ended, cwd, runner_pid, runner_start, person, version) ON jobs TO factory_door;
GRANT DELETE ON holds TO factory_door;
GRANT INSERT (owner, name, rev, body, sha256, locked, actor, at) ON texts TO factory_door;
GRANT INSERT (owner, book, at, actor, body) ON notes TO factory_door;
GRANT INSERT (task_id, step, kind, req_id, reason, actor, at, doc) ON decisions TO factory_door;
GRANT INSERT (review_id, id, task_id, severity, state, title, doc), UPDATE (state, doc) ON findings TO factory_door;
GRANT INSERT (item_id, kind, n, parent, title, path, doc, created), UPDATE (n, parent, title, doc) ON names TO factory_door;
GRANT INSERT (id, state, title, person, doc, created, updated), UPDATE (state, title, doc, version, updated) ON goals, ideas TO factory_door;
GRANT INSERT (id, state, title, goal_id, key, owner, repo, person, doc, created, updated),
  UPDATE (state, title, goal_id, key, owner, repo, doc, version, updated) ON reqs TO factory_door;
GRANT INSERT (req_id, name, state, host, pid, person, doc, updated), UPDATE (state, host, pid, doc, updated) ON bg_runs TO factory_door;
GRANT INSERT (id, at, sender, recipients, reply_to, kind, urgent, relay_turn, doc, person) ON messages TO factory_door;
GRANT INSERT (at, kind, from_role, to_role, actor, trust, level, repo, plan_id, task_id, job_id, req_id, person, text, ref, reply_to, tokens_in, tokens_cached,
  tokens_out, cost_usd, work_ms, wait_ms, model), UPDATE (closed_at, closed_by) ON events TO factory_door;
GRANT INSERT (task_id, attempt, doc, chosen, chosen_by, reason, person), UPDATE (used, ended, passed, first_try, rounds, tokens, cost_usd, work_ms)
  ON routes TO factory_door;
GRANT INSERT (key, path, name, doc), UPDATE (path, name, doc, person) ON repos TO factory_door;
GRANT UPDATE (git_name, git_mail, version) ON people TO factory_door;
GRANT INSERT (reader, doc, at), UPDATE (doc, last_tx, last_id, at), DELETE ON cursors TO factory_door;
GRANT INSERT (key, doc, version, updated), UPDATE (doc, version, updated), DELETE ON kv TO factory_door;
"""
