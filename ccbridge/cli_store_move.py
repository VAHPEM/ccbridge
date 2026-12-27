# -*- coding: utf-8 -*-
"""CLI: `store import [--from DIR] [--leave NAME] [--take PATH] [--keep PATH] [--dry-run] [--abort]` and `store export DIR` (docs/design/STORE.md 4). The work is in `store_import`, which is loaded
only for these two commands."""
from . import store, store_migrate


def restore_point(stack):
    """Before the import's first row: a named point the server's archive can go back to."""
    from . import cli_store, store_backup       # late, as below

    def go():
        cli_store._run(cli_store._compose(stack, "exec", "-T", *store_backup.SUPER, "postgres", "psql", "-X", "-q", "-h", "/run/superuser", "-c", store_migrate.IMPORT_POINT, "factory"),
             "the restore point before the import")
    return go


def cmd_import(args):
    from . import store_import                  # late: every ccbridge command imports this module
    if args.abort:
        if args.dry_run or args.source or args.leave or args.take or args.keep:
            raise store.StoreError("--abort goes alone: nothing was changed")
        return store_import.abort()
    return store_import.run(args.source, args.dry_run, None if args.dry_run else restore_point(store.place()["stack"]), leave=args.leave,
                            take=args.take, keep=args.keep)


def cmd_export(args):
    from . import store_import
    return store_import.export(args.dir)


def cmd_off(args):
    from . import store_off
    return store_off.run(args.keep)


def add_parsers(ssub):
    s = ssub.add_parser("import", help="move ccbridge's state from its files into the store, prove it, and set store=on; nothing may run meanwhile")
    s.add_argument("--from", dest="source", metavar="DIR", help="the records of another machine, beside this home's")
    s.add_argument("--leave", action="append", default=[], metavar="NAME", help="a folder at the top that holds no state of ccbridge: it stays, unread (may repeat)")
    s.add_argument("--dry-run", action="store_true", help="read and count everything, change nothing")
    s.add_argument("--take", action="append", default=[], metavar="PATH", help="after `store off`: a book or log in which an old line changed: add the lines the store does not have (may repeat)")
    s.add_argument("--keep", action="append", default=[], metavar="PATH", help="after `store off`: a changed file whose change is not taken in: the store's rows stay (may repeat)")
    s.add_argument("--abort", action="store_true", help="take back an import that died before its rows were saved")
    s = ssub.add_parser("off", help="the way back: the store's state as files again, in place of the old ones (moved to replaced-<date>/), and store=off")
    s.add_argument("--keep", action="append", default=[], metavar="PATH", help="a file of the spool that cannot be taken in: move it away and go on (may repeat)")
    ssub.add_parser("export", help="write the store's state as files in the old layout").add_argument("dir", metavar="DIR", help="a new or empty folder")
