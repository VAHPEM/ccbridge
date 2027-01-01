#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Names defined in `ccbridge/` that nothing reaches: modules, functions, classes, methods, constants, imports.

    python3 tests/tools/dead_code.py                the names outside `ALIVE`; exit 1 when there are any
    python3 tests/tools/dead_code.py --with DIR     the code in DIR counts as a caller too (a plugin's checkout)
    python3 tests/tools/dead_code.py --weak         also names held only by a word that may mean something else

What counts as a use: a name that is loaded, `module.name`, an attribute of that name on anything unknown, a word in a
string that is no docstring, a word in a file that is not Python (page, hooks, `bin/`, `deploy/`, `core/`, `client/`).
What does not: the definition itself (recursion), an import or a facade's re-export that nobody uses, tests, comments,
documents, and a use inside a name that is itself dead. Only an import counts as used when a test reaches the name through
it. In doubt a name counts as used: an empty list is no proof."""
import argparse
import ast
import builtins
import collections
import importlib
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORD = re.compile(r"[A-Za-z_]\w*")
CODE = re.compile(r"(?<=\.)[A-Za-z_]\w*|[A-Za-z_]\w*(?=\()")     # in a string: `module.name`, `name(`
IMPORTS = re.compile(r"import ([\w, ]+)")
OTHER = ("bin", "deploy", "core", "client", "ccbridge")         # searched for plain words in what is not Python
TEXT = (".js", ".html", ".sh", ".rs", ".json", ".toml", ".service", ".sql", ".py", "")
SKIP = {"vendor", "target", "node_modules", "__pycache__", ".git", "orchestrator_rules"}
RUNNERS = ("tests/premerge.py", "tests/run_parallel.py")        # in tests/, but the merge queue and the suite run them
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)

# "module.name": who reaches it, and how. Only what the tool cannot see; code nobody reaches is removed, not listed.
ALIVE = {
    "approval_paths.NOT_GUARDS": "tests/test_approvals_guard.py: the imports that are no guards, each with its reason",
    "boarddial.ssh_argv": "tests/test_client_source.py holds the command line of the client (Rust) to it",
    "mergeq_bare._merge": "`mergeq_bare.split` takes it from `globals()` by the name of the function it stands for",
    "store_door_list.EXCEPT": "tests/test_store_door_list.py: the writing functions that are not on the list, and why",
    "webpeople.forget_plan_views": "tests empty the kept answers between two cases",
    "webwriter.Writer.warm": "tests wait for the thread's first build by it",
    "worker_sandbox.CCB_NAMES": "the plugin ccbridge-mast imports it (`mast_protect`)",
    "worker_sandbox.mcp_opt_in": "the plugin ccbridge-mast imports it (`mast_sandbox`)",
}


class Def:
    """One name. `outer`: the class or the module it stands in; `member`: of a class."""

    def __init__(self, mod, qual, kind, line, outer=None):
        self.mod, self.qual, self.kind, self.line, self.outer = mod, qual, kind, line, outer
        self.member = bool(outer and outer.kind == "class")
        self.name = qual.rsplit(".", 1)[-1]
        self.key = mod if kind == "module" else f"{mod}.{qual}"


def _targets(node):
    """The plain names a statement binds."""
    todo = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [n for t in todo for n in ast.walk(t) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]


def _locals(fn):
    """Names local to a function (not those of functions inside it)."""
    a = fn.args
    out = {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if x}
    shared, todo = set(), list(fn.body) if isinstance(fn.body, list) else [fn.body]
    while todo:
        n = todo.pop()
        if isinstance(n, (*FUNCS, ast.ClassDef)):
            out.add(n.name)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            shared.update(n.names)
        todo.extend(ast.iter_child_nodes(n))
    return out - shared


class Module(ast.NodeVisitor):
    """One file: what it defines, what it uses. A use is (owner, form, name, module or None); owner = the `Def`s it
    stands in: it counts only while they live."""

    def __init__(self, name, tree, package="ccbridge", caller=False):
        self.name, self.package, self.caller = name, package, caller
        self.uses, self.binds, self.outside = [], {}, {}     # binds: local name -> (module, name or None)
        self.whole = None if caller else Def(name, name, "module", 1)
        self.defs = [self.whole] if self.whole else []
        self.owner, self.scopes, self.cls = tuple(self.defs), [], None
        self.docs = {id(n.body[0].value) for n in ast.walk(tree)
                     if isinstance(n, (ast.Module, ast.ClassDef, *FUNCS)) and n.body and isinstance(n.body[0], ast.Expr)}
        self.visit(tree)

    def use(self, form, name, mod=None):
        self.uses.append((self.owner, form, name, mod))

    def define(self, name, kind, line):
        if self.caller or self.scopes or (name.startswith("__") and name.endswith("__")):
            return None
        d = Def(self.name, f"{self.cls.qual}.{name}" if self.cls else name, kind, line, self.cls or self.whole)
        self.defs.append(d)
        return d

    def inside(self, d, nodes, scope=None, cls=None):
        was = self.owner, self.cls
        self.owner, self.cls = self.owner + ((d,) if d else ()), cls
        if scope is not None:
            self.scopes.append(scope)
        for n in nodes:
            self.visit(n)
        if scope is not None:
            self.scopes.pop()
        self.owner, self.cls = was

    def function(self, node):
        d = self.define(node.name, "method" if self.cls else "function", node.lineno)
        for n in node.decorator_list:
            self.visit(n)
        if d and node.decorator_list and not self.cls:
            self.use("name", node.name)                      # a decorator may register it
        a = node.args
        notes = [x.annotation for x in [*a.posonlyargs, *a.args, *a.kwonlyargs] if x.annotation]
        self.inside(d, [*a.defaults, *[x for x in a.kw_defaults if x], *notes, *([node.returns] if node.returns else [])],
                    cls=self.cls)
        self.inside(d, node.body, scope=_locals(node))

    visit_FunctionDef = visit_AsyncFunctionDef = function

    def visit_Lambda(self, node):
        self.inside(None, [*node.args.defaults, *[x for x in node.args.kw_defaults if x]], cls=self.cls)
        self.inside(None, [node.body], scope=_locals(node))

    def visit_ClassDef(self, node):
        d = self.define(node.name, "class", node.lineno)
        for n in node.decorator_list:
            self.visit(n)
        self.inside(d, [*node.bases, *[k.value for k in node.keywords]])
        self.inside(d, node.body, cls=d, scope=None if d else set())
        if d:
            self.framework(d, node)

    def framework(self, d, node):
        """A method that replaces one of the standard library's: its base class calls it."""
        for b in node.bases:
            path = ast.unparse(b).split(".")
            at = self.outside.get(path[0])
            base = None
            if at and at.split(".")[0] in sys.stdlib_module_names:
                try:
                    full = [*at.split("."), *path[1:]]
                    base = importlib.import_module(".".join(full[:-1]))
                    base = getattr(base, full[-1], None)
                except ImportError:
                    pass
            if base is not None:
                self.uses += [((*self.owner, d), "self", m, None) for m in
                              [x.name for x in self.defs if x.outer is d]
                              if hasattr(base, m) or m.startswith(("do_", "handle_", "visit_"))]

    def assign(self, node):
        names = _targets(node)
        ds = [d for d in (self.define(n.id, "constant", node.lineno) for n in names) if d]
        # the value belongs to the name when it binds just one: a dead table keeps nothing alive
        self.inside(ds[0] if len(ds) == 1 and len(names) == 1 else None, [node.value] if node.value else [], cls=self.cls)
        for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if not isinstance(t, ast.Name):
                self.visit(t)

    visit_Assign = visit_AnnAssign = assign

    def visit_Import(self, node):
        for a in node.names:
            parts = a.name.split(".")
            if parts[0] == self.package:
                self.bind(a.asname or parts[0], parts[1] if len(parts) > 1 and a.asname else "__init__", None, node)
            else:
                self.outside[a.asname or parts[0]] = a.name if a.asname else parts[0]
                self.bind(a.asname or parts[0], "", None, node)

    def visit_ImportFrom(self, node):
        full = (node.module or "").split(".")
        ours = node.level or full[0] == self.package
        mod = ".".join(full if node.level else full[1:]) if ours else None
        for a in node.names:
            if not ours or (self.caller and node.level):
                self.outside[a.asname or a.name] = f"{node.module}.{a.name}"
                self.bind(a.asname or a.name, "", None, node)
            elif mod:
                self.bind(a.asname or a.name, mod, a.name, node)
            else:
                self.bind(a.asname or a.name, a.name, None, node)

    def bind(self, local, mod, name, node):
        """`mod` "" is a module from elsewhere, `name` None the module itself."""
        if mod:
            self.use("load", name or mod, mod if name else None)
        if self.scopes or self.caller:
            for s in self.scopes[-1:]:
                s.discard(local)
            if name:
                self.use("module", name, mod)                # an import in a function is there to be used
        elif node.__class__ is ast.Import or getattr(node, "module", "") != "__future__":
            self.define(local, "import", node.lineno)
        self.binds.setdefault(local, (mod, name))

    def visit_Name(self, node):
        if not any(node.id in s for s in self.scopes):
            self.use("name", node.id)

    def visit_Attribute(self, node):
        b = node.value
        if isinstance(b, ast.Name) and not any(b.id in s for s in self.scopes):
            self.use("attr", node.attr, b.id)
        else:
            self.use("any", node.attr)
        self.visit(b)

    def visit_Call(self, node):
        """`getattr(x, f"cmd_{what}")`: every name that begins so."""
        if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) > 1:
            head = node.args[1].values[0] if isinstance(node.args[1], ast.JoinedStr) else None
            if isinstance(head, ast.Constant):
                self.use("prefix", head.value)
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and id(node) not in self.docs:
            whole = node.value.strip()
            code = {whole, *CODE.findall(whole), *(w for m in IMPORTS.findall(whole) for w in WORD.findall(m))}
            for w in set(WORD.findall(whole)):
                self.use("string" if w in code else "word", w)


def python_files(folder):
    for at, dirs, files in os.walk(folder):
        dirs[:] = sorted(set(dirs) - SKIP)
        yield from (os.path.join(at, f) for f in sorted(files) if f.endswith(".py"))


def parsed(path, name="", caller=False):
    with open(path, encoding="utf-8") as fh:
        return Module(name or path, ast.parse(fh.read(), path), caller=caller)


def modules(folder, caller=False):
    """{module or path: `Module`} of the folder."""
    names = {p: os.path.relpath(p, folder)[:-3].replace(os.sep, ".") for p in python_files(folder)}
    return {p if caller else n: parsed(p, n, caller) for p, n in names.items()}


def words(root):
    """Every word in the files that are not ours to parse."""
    out = set()
    for top in OTHER:
        for at, dirs, files in os.walk(os.path.join(root, top)):
            dirs[:] = set(dirs) - SKIP
            for f in files:
                if os.path.splitext(f)[1] in TEXT and not (top == "ccbridge" and f.endswith(".py")):
                    with open(os.path.join(at, f), encoding="utf-8", errors="replace") as fh:
                        out.update(WORD.findall(fh.read()))
    return out


class Index:
    def __init__(self, mods):
        self.mods = mods
        self.top = {m: collections.defaultdict(list) for m in mods}      # a name can be bound more than once
        for m, x in mods.items():
            for d in x.defs:
                if not d.member and d.kind != "module":
                    self.top[m][d.qual].append(d)
        self.by_name, self.imported = collections.defaultdict(list), collections.defaultdict(list)
        for x in mods.values():
            for d in x.defs:
                (self.imported if d.kind == "import" else self.by_name)[d.name].append(d)

    def follow(self, mod, name, seen=()):
        """The definitions `mod.name` means: each import on the way, and the end."""
        hit = list(self.top.get(mod, {}).get(name, ()))
        at = self.mods[mod].binds.get(name) if mod in self.mods else None
        if at and at[0] and at[1] and (mod, name) not in seen:
            hit += self.follow(*at, (*seen, (mod, name)))
        return hit

    def module_at(self, m, local):
        """The module a local name stands for: a name of ours, "" for one from elsewhere, None when it is no module."""
        at = m.binds.get(local)
        if not at:
            return None
        if at[1] is None:
            return at[0]
        return at[1] if at[1] in self.mods and not self.follow(*at) else None

    def means(self, m, use, weak):
        own, form, name, mod = use
        if form == "load":
            return [self.mods[x].whole for x in {mod, name, f"{mod}.{name}"} if x in self.mods]
        if form == "self":
            return [d for d in self.by_name[name] if d.outer is own[-1]]
        if form == "prefix":
            return [d for n, ds in self.by_name.items() if n.startswith(name) for d in ds]
        if form == "name":
            return self.follow(m.name, name) if not m.caller else self.follow(*b) if (b := m.binds.get(name)) and b[1] else []
        if form == "module":
            return self.follow(mod, name)
        if form == "attr":
            at = self.module_at(m, mod)
            if at is not None:
                return self.follow(at, name) if at else []
            if mod in builtins.__dict__:
                return []
        if form == "word" and weak:
            return []
        found = self.by_name.get(name, []) + (self.imported.get(name, []) if form != "word" else [])
        return [d for d in found if d.member] if weak and form in ("any", "attr") else found


class Graph:
    """Who uses whom. `roots`: used by what is not ours or runs at import; `edges`: definition -> the ones its code uses."""

    def __init__(self, root=ROOT, callers=(), weak=False):
        mods = modules(os.path.join(root, "ccbridge"))
        self.idx, self.weak = Index(mods), weak
        self.edges, self.roots = collections.defaultdict(set), set()
        everyone = list(mods.values())
        for c in callers:
            everyone += modules(c, caller=True).values()
        everyone += [parsed(p, caller=True) for p in (os.path.join(root, r) for r in RUNNERS) if os.path.exists(p)]
        for m in everyone:
            self.add(m)
        self.roots |= {mods[name].whole for name in {"__init__", "__main__"} & set(mods)}
        for w in words(root) if not weak else ():
            self.roots.update(self.idx.by_name.get(w, ()))
        # a facade's re-export that only a test uses: only the tests that say such a name are parsed
        left = {d.name for d in self.dead() if d.kind == "import"}
        for p in python_files(os.path.join(root, "tests")) if left else ():
            with open(p, encoding="utf-8") as fh:
                if left & set(WORD.findall(fh.read())):
                    self.add(parsed(p, caller=True), imports=True)

    def add(self, m, imports=False):
        for use in m.uses:
            own = use[0]
            for d in self.idx.means(m, use, self.weak and not imports):
                if d not in own and (not imports or d.kind == "import"):
                    (self.edges[own[-1]] if own else self.roots).add(d)

    def dead(self, alive=()):
        """The `Def`s nothing reaches, in the order of the files. `alive`: names taken as used."""
        every = [d for x in self.idx.mods.values() for d in x.defs]
        live, todo = set(), [*self.roots, *(d for d in every if d.key in alive)]
        while todo:
            d = todo.pop()
            if d not in live:
                live.add(d)
                todo += self.edges.get(d, ())
                todo += [d.outer] if d.outer else []
        return [d for d in every if d not in live and (d.outer is None or d.outer in live)]

    def stale(self, alive):
        """Exceptions that are not needed: the name is gone, or it is used without them."""
        return sorted(k for k in alive if k not in {d.key for d in self.dead(set(alive) - {k})})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--with", dest="callers", action="append", default=[], metavar="DIR")
    p.add_argument("--weak", action="store_true")
    a = p.parse_args(argv)
    found = Graph(callers=a.callers, weak=a.weak).dead(ALIVE)
    for d in found:
        print(f"ccbridge/{d.mod.replace('.', '/')}.py:{d.line}: {d.kind} {d.qual}")
    print(f"{len(found)} unused", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
