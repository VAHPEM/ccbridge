# -*- coding: utf-8 -*-
"""Migration 6: the rows that say yes to one exact version, and the state `paused` of a person (docs/design/STORE.md 3.2, "Approvals"). No code that runs here.

`approvals` is only added to: `factory` may insert, nobody that ccbridge works as may change or delete, and the door's role (`store_schema_door.ROLE`) has no
right on it at all. The mark of "pause this person", until version 5 the key `paused` of `people.doc`, is `people.state` from here on (`store_paused`)."""

VERSION = 6                     # what config `approvals` needs of a store

V6 = r"""
ALTER TABLE people                                     -- who calls: `account`; the kernel names it to the board
  DROP CONSTRAINT people_state_check, ADD CHECK (state IN ('active','paused','left')),
  DROP CONSTRAINT people_check, ADD CHECK (state <> 'left' OR slots = 0);
UPDATE people SET state = CASE WHEN state = 'active' THEN 'paused' ELSE state END, doc = doc - 'paused', version = version + 1
 WHERE doc -> 'paused' IS NOT NULL;                    -- the mark of "pause this person" moves
CREATE TABLE approvals (                               -- never changed, never deleted
  what text NOT NULL, version text NOT NULL CHECK (version ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),       -- a commit or a sha256
  person text NOT NULL REFERENCES people, at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (what, version));
GRANT SELECT ON approvals TO factory, factory_read;
GRANT INSERT ON approvals TO factory;
"""
