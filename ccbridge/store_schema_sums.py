# -*- coding: utf-8 -*-
"""Migration 7: what each person's own program counted in its home, for a core that cannot look into it (docs/design/STORE.md 3.2, "Sums"). No code that runs here.

One row per person and kind, replaced whole, so counting twice adds nothing: `use` (tokens, list prices, figures of changes), `now` (plan limits, the home's
disk). The third kind, `told`, is the core's: what its alerts said. The door writes only its own person's rows, and never `told`."""

VERSION = 7                     # what the People page and its alerts need of a store once the core has an account of its own

V7 = r"""
CREATE TABLE people_sums (                             -- numbers a person's own program counted in their home; replaced, never added up
  person text NOT NULL REFERENCES people, kind text NOT NULL CHECK (kind IN ('use','now','told')),
  at timestamptz NOT NULL DEFAULT now(), doc jsonb NOT NULL, PRIMARY KEY (person, kind));
CREATE FUNCTION door_sums() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    IF NEW.person <> door_me() THEN PERFORM door_no('those sums', NEW.person); END IF;
    IF TG_OP = 'UPDATE' AND OLD.person <> door_me() THEN PERFORM door_no('those sums', OLD.person); END IF;
    IF NEW.kind = 'told' THEN PERFORM door_never('what the alerts said is ccbridge''s own'); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON people_sums FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_sums();
GRANT SELECT, INSERT, UPDATE ON people_sums TO factory;
GRANT SELECT ON people_sums TO factory_read, factory_door;
GRANT INSERT (person, kind, at, doc), UPDATE (at, doc) ON people_sums TO factory_door;
"""
