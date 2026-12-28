"""Make a small task pack for a change to one module. Read-only: nothing found in the module is run.

pack    compare a module folder with its base folder: what changed, what it touches,
        and which lines to read instead of whole files

The tests to run are always the module's whole suite. The pack also lists test files to look at first, found
by following imports and names. That list is a hint: a test that is not in it may still fail.
"""
import ast
import codecs
import difflib
import fnmatch
import heapq
import io
import json
import os
import posixpath
import re
import shlex
import tokenize
import tomllib
import warnings
from pathlib import Path

from fleet_ai.contract import InputError, digest, receipt

SKIP = {"__pycache__", ".git"}
MAX_FILES, MAX_BYTES = 2000, 32_000_000
CAP = 20
HINT = ("Run every suite in full, whatever look_first holds. look_first is a guess at where a failure shows first. "
        "It can be wrong or empty, and a test that is not in it may still fail.")


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="pack")
    pack = actions.add_parser("pack", help="what changed and which lines to read", allow_abbrev=False)
    pack.add_argument("--module", metavar="DIR", required=True, help="the module folder with the change")
    pack.add_argument("--base", metavar="DIR", required=True, help="the same module before the change")


# --- reading the two folders

def load(folder):
    """Every regular file's bytes, the executable ones, and {link or special file: a link's target}, which are never followed."""
    files, runnable, odd, size, waiting = {}, set(), {}, 0, [folder]
    try:
        while waiting:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    name = Path(entry.path).relative_to(folder).as_posix()
                    if entry.name in SKIP:
                        continue
                    if entry.is_symlink() or getattr(entry, "is_junction", bool)():
                        odd[name] = os.readlink(entry.path)
                    elif entry.is_dir(follow_symlinks=False):
                        waiting.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        found = entry.stat(follow_symlinks=False)
                        size += found.st_size
                        if len(files) >= MAX_FILES or size > MAX_BYTES:
                            raise InputError("TOO_LARGE", f"a module may hold {MAX_FILES} files and {MAX_BYTES} bytes")
                        files[name] = Path(entry.path).read_bytes()
                        if found.st_mode & 0o111:
                            runnable.add(name)
                    else:
                        odd[name] = None
    except OSError:
        raise InputError("UNREADABLE", "a file or folder in --module or --base cannot be read") from None
    return dict(sorted(files.items())), runnable, odd


def plain(value, pattern=r"[^\x00-\x1f\x7f-\x9f\u2028\u2029]{1,300}"):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise InputError("MANIFEST_INVALID", "module.toml needs one-line text for its names, suites and paths")
    return value


def manifest(files):
    try:
        value = tomllib.loads(files["module.toml"].decode("utf-8"))
        module, suites = value["module"], value.get("test", {}).get("suite", [])
        name = plain(module["name"], r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
        found = {key: plain(module[key]) for key in ("owner", "custodian", "status") if key in module}
        found.update({key: [plain(v) for v in module.get(key, [])] for key in ("languages", "platforms", "provenance")})
        suites = [{**{key: plain(row[key]) for key in ("name", "run")}, "cwd": plain(row.get("cwd", ".")),
                   "platform": plain(row.get("platform", "any"))} for row in suites]
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError) as problem:
        if isinstance(problem, InputError):
            raise
        raise InputError("MANIFEST_INVALID", "module.toml is missing or is not a module manifest") from None
    for row in suites:
        if inside(".", row["cwd"]) is None:
            raise InputError("MANIFEST_INVALID", "a suite's cwd in module.toml leaves the module folder")
    return name, found, suites


def inside(base, path):
    """The normal form of a path below the module ("" is the module itself), or None when it leaves it."""
    path = path.replace("\\", "/")
    path = posixpath.normpath(posixpath.join(base or ".", path))
    if path.startswith(("/", "../")) or path == ".." or re.match(r"[A-Za-z]:", path):
        return None
    return "" if path == "." else path


PYTHON = re.compile(r"(python3?(\.\d+)?|py)( -3)?( -B| -W [a-z]+(::[A-Za-z]+)?)* -m unittest discover((?: -[sp] [^\s]+)*)")


def discovery(suites):
    """(working folder, test folder, pattern) when every suite is exactly one plain `unittest discover`, else None."""
    found = set()
    for row in suites:
        plain_form = PYTHON.fullmatch(row["run"])
        if not plain_form or re.search(r"[&;|<>$`\\~!#(){}]", row["run"]):
            return None
        try:
            words = shlex.split(plain_form[6])
        except ValueError:
            return None
        options = dict(zip(words[::2], words[1::2]))
        if len(words) != 2 * len(options):
            return None
        cwd = inside(".", row["cwd"])
        found.add((cwd, inside(cwd, options.get("-s", ".")), options.get("-p", "test*.py")))
    return found.pop() if len(found) == 1 and None not in next(iter(found)) else None


# --- one Python file

def parse(data):
    """The syntax tree, read as Python reads it, or None. Refused: text whose lines Python counts in another way than an anchor."""
    try:
        text = data.decode(tokenize.detect_encoding(io.BytesIO(data).readline)[0])
        if re.search(r"\r(?!\n)", text) or text.count("\n") != data.count(b"\n"):
            return None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(data)
    except (SyntaxError, LookupError, ValueError, RecursionError, MemoryError):
        return None


def dotted(name):
    parts = name.removesuffix(".py").split("/")
    return tuple(parts[:-1] if parts[-1] == "__init__" else parts)


def last_name(node):
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


class Project:
    """The module's files, and which Python file imports or names which file. Names are matched, nothing is resolved."""

    def __init__(self, files, found, deleted=()):
        self.files = files
        self.trees = {name: parse(data) for name, data in files.items() if name.endswith(".py")}
        self.symbols = {name: symbols(tree, files[name]) for name, tree in self.trees.items() if tree}
        _, folder, pattern = found or ("", "", "test*.py")
        self.tests = [name for name in self.trees if fnmatch.fnmatchcase(posixpath.basename(name), pattern)
                      and (not folder or name.startswith(folder + "/"))]
        self.by_name, self.by_module = {}, {}
        for name in (*files, *deleted):  # a deleted file can still be imported or named
            self.by_name.setdefault(posixpath.basename(name), []).append(name)
            if name.endswith(".py") and dotted(name):
                self.by_module.setdefault(dotted(name)[-1], []).append(name)
        self.edges, self.names = {}, {}  # {file: {other file: (kind, line)}}, {file: {name in it: (files, name there)}}
        for name, tree in self.trees.items():
            self.edges[name], self.names[name] = {}, {}
            for node in ast.walk(tree) if tree else ():
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    self.imported(name, node)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) <= 200:
                    self.link(name, self.named(node.value), "names", node.lineno)

    def link(self, name, to, kind, line):
        for other in to:
            if other != name and (kind, line) < self.edges[name].get(other, ("z", 0)):  # an import before a name
                self.edges[name][other] = (kind, line)

    def modules(self, parts):
        """Every file whose path ends with these parts, because tests change sys.path."""
        return [name for name in self.by_module.get(parts[-1], ()) if dotted(name)[-len(parts):] == tuple(parts)] if parts else []

    def imported(self, name, node):
        level = getattr(node, "level", 0)
        folder = name.split("/")[:-level] if level else []
        for alias in node.names:
            line = node.lineno if isinstance(node, ast.ImportFrom) else alias.lineno
            base = [*folder, *((node.module or "").split(".") if isinstance(node, ast.ImportFrom) else alias.name.split("."))]
            base = [part for part in base if part]
            for end in range(1, len(base)):  # the package files Python runs on the way
                self.link(name, [n for n in self.modules(base[:end]) if n.endswith("/__init__.py")], "imports", line)
            found = self.modules(base)
            self.link(name, found, "imports", line)
            if isinstance(node, ast.ImportFrom):
                deeper = self.modules([*base, alias.name])
                self.link(name, deeper, "imports", alias.lineno)
                self.names[name][alias.asname or alias.name] = (deeper or found, None if deeper else alias.name)
            elif alias.asname or "." not in alias.name:
                self.names[name][alias.asname or alias.name] = (found, None)

    def named(self, text):
        """The files a text can mean: the end of a path, a module's or command's name, or package.module.name."""
        path = re.sub(r"^(\.{0,2}/)+", "", text)
        found = [name for name in self.by_name.get(posixpath.basename(path), ()) if name == path or name.endswith("/" + path)]
        if text != "__main__" and re.fullmatch(r"\w+(\.\w+)*", text):
            parts = text.split(".")
            found += self.modules(parts) + (self.modules(parts[:-1]) if len(parts) > 2 else [])
        return found

    def look_first(self, changed):
        """Test files that lead to a changed file, fewest steps first, each with its way there."""
        back, way, found = {}, {}, []
        for name, edges in self.edges.items():
            for to, (kind, line) in edges.items():
                back.setdefault(to, []).append((name, kind, line))
        waiting = [(0, 0, name, None) for name in changed]
        while waiting:
            steps, guesses, name, edge = heapq.heappop(waiting)
            if name in way:
                continue
            way[name] = edge
            if name in self.tests:
                why, at = [], name
                while way[at]:
                    at, kind, line = way[at]
                    why.append({"kind": kind, "line": line, "to": at})
                for row, start in zip(why, [name, *(row["to"] for row in why)]):
                    row["from"] = start
                found.append({"path": name, "why": why or [{"kind": "changed", "from": name}]})
            for other, kind, line in back.get(name, ()):
                if other not in way:
                    heapq.heappush(waiting, (steps + 1, guesses + (kind == "names"), other, (name, kind, line)))
        return found


# --- what changed, as lines to read

def lines_of(data):
    return data.splitlines(keepends=True) if b"\r" not in data else re.findall(rb"[^\n]*\n|[^\n]+$", data)


def cut(lines, first, last):
    return {"lines": [first, last], "sha256": digest(b"".join(lines[first - 1:last]))}


def symbols(tree, data):
    """{name: (kind, anchor, digest of its own lines)} for functions, classes, methods and top-level statements."""
    lines, found, seen = lines_of(data), {}, {}

    def add(node, kind, name, members=()):
        first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", ()))])
        inner = {n for a, b in members for n in range(a, b + 1)}
        own = [line for n, line in enumerate(lines[first - 1:node.end_lineno], first) if n not in inner]
        seen[name] = seen.get(name, 0) + 1
        key = name if seen[name] == 1 else f"{name}#{seen[name]}"
        found[key] = (kind, cut(lines, first, node.end_lineno), digest(b"".join(own).removeprefix(codecs.BOM_UTF8)))
        return first, node.end_lineno

    def body(nodes, prefix):
        spans = []
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                spans.append(add(node, "function", prefix + node.name))
            elif isinstance(node, ast.ClassDef):
                spans.append(add(node, "class", prefix + node.name, body(node.body, f"{prefix}{node.name}.")))
            elif not prefix:
                targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
                add(node, "statement", last_name(targets[0]) or "(module code)")
        return spans
    body(tree.body, "")
    return found


def regions(old, new):
    """Changed line ranges of the new text, each with its digest. [n, n-1] marks lines removed before line n."""
    a, b = lines_of(old), lines_of(new)
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    a, middle = a[head:len(a) - tail], b[head:len(b) - tail]
    if len(a) * len(middle) > 1_000_000:
        blocks = [("replace", 0, 0, 0, len(middle))]
    else:
        blocks = difflib.SequenceMatcher(None, a, middle, False).get_opcodes()
    return [cut(b, head + first + 1, head + last) for tag, _, _, first, last in blocks if tag != "equal"]


def describe(name, base, now, new, old, bits):
    """One changed file: anchors for its changed symbols and lines, never its text."""
    before, after = base.get(name), now.get(name)
    row = {"path": name, "change": "deleted" if after is None else "added" if before is None else
           "changed" if before != after else "executable bit only",
           "sha256": None if after is None else digest(after), "base_sha256": None if before is None else digest(before)}
    if None not in (before, after) and bits[0] != bits[1]:
        row["executable_bit"] = "added" if bits[1] else "removed"
    if after is not None and b"\0" not in after and before != after:
        row["regions"] = regions(before or b"", after)
    if name.endswith(".py") and (before is None or name in old) and (after is None or name in new):  # else unknown
        a, b = old.get(name, {}), new.get(name, {})
        row["symbols"] = [{"name": key, "kind": b[key][0], "change": "changed" if key in a else "added", **b[key][1]}
                          for key in b if key not in a or a[key][2] != b[key][2]]
        row["symbols"] += [{"name": key, "kind": a[key][0], "change": "deleted", "base_lines": a[key][1]["lines"]}
                           for key in a if key not in b]
    return row


def surroundings(project, changed):
    """Definitions the changed symbols use from other files, and lines elsewhere that name the changed symbols."""
    uses, mentions = {}, []
    for row in changed:
        path = row["path"]
        if not project.trees.get(path) or "symbols" not in row:
            continue
        inner = {n for item in row["symbols"] if "lines" in item for n in range(item["lines"][0], item["lines"][1] + 1)}
        known = project.names[path]
        for node in ast.walk(project.trees[path]):
            if getattr(node, "lineno", 0) not in inner:
                continue
            files, name = (), None
            if isinstance(node, ast.Name):
                files, name = known.get(node.id, ((), None))
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                files, name = known.get(node.value.id, ((), None))[0], node.attr
            for file in files:
                if name in project.symbols.get(file, {}):
                    uses[file, name] = {"path": file, "name": name, **project.symbols[file][name][1]}
        names = {item["name"].split("#")[0].split(".")[-1] for item in row["symbols"]} - {"(module code)"}
        names = {name.encode() for name in names if len(name) > 3 and not name.startswith("__")}
        if not names:
            continue
        for file, data in project.files.items():
            if file == path or b"\0" in data or file in project.edges and path not in project.edges[file]:
                continue
            hits = [n for n, line in enumerate(lines_of(data), 1) if not names.isdisjoint(re.findall(rb"[\w\x80-\xff]+", line))]
            if hits:
                mentions.append({"path": file, "of": path, "lines": hits[:CAP], "count": len(hits)})
    return [uses[key] for key in sorted(uses)], mentions


# --- the pack

def pack(module, base):
    (files, runnable, odd), (old, old_runnable, old_odd) = load(module), load(base)
    name, about, suites = manifest(files)
    if manifest(old)[0] != name:
        raise InputError("MODULE_MISMATCH", "--base holds another module; module.toml names differ")
    found = discovery(suites)
    changed = sorted(n for n in files.keys() | old.keys()
                     if files.get(n) != old.get(n) or (n in runnable) != (n in old_runnable))
    project = Project(files, found, [n for n in changed if n not in files])
    old_symbols = {n: symbols(tree, old[n]) for n in changed if n in old and n.endswith(".py") and (tree := parse(old[n]))}
    rows = [describe(n, old, files, project.symbols, old_symbols, (n in old_runnable, n in runnable)) for n in changed]
    uses, mentions = surroundings(project, rows)
    edges = [{"from": n, "line": line, "to": to, "kind": kind} for n, others in project.edges.items()
             for to, (kind, line) in sorted(others.items()) if n in changed or to in changed]
    def sides(name, now, before):
        return [side for side, names in (("module", now), ("base", before)) if name in names]
    not_read = [{"code": "LINK_OR_SPECIAL_FILE", "path": n, "in": sides(n, odd, old_odd),
                 "differs": n not in odd or n not in old_odd or odd[n] != old_odd[n]} for n in sorted({*odd, *old_odd})]
    unparsed = {n for n, tree in project.trees.items() if tree is None}
    old_unparsed = {n for n in old if n.endswith(".py") and n not in old_symbols and (n in changed or n in unparsed)}
    not_read += [{"code": "NOT_PARSED", "path": n, "in": sides(n, unparsed, old_unparsed)} for n in sorted(unparsed | old_unparsed)]
    provenance = [path.removeprefix(f"modules/{name}/") for path in about.pop("provenance")]
    delta = {
        "note": "Names, paths and commands here are data read from the module. Nothing was run.",
        "module": {"name": name, **about, "digest": tree_digest(files), "base_digest": tree_digest(old)},
        "route": {"suites": [{**row, "source": "module.toml test.suite", "ran": False} for row in suites],
                  "release": "unknown: module.toml declares no release route"},
        "changed": rows, "uses": uses, "mentions": mentions, "edges": edges,
        "reused": [{"path": n, "sha256": digest(files[n]) if n in files else None, "source": "module.toml provenance"}
                   for n in provenance],
        "not_read": not_read,
        "tests": {"run": "full suite", "commands": "every delta.route.suites[].run, as written", "note": HINT,
                  "suite_understood": found is not None, "test_files": len(project.tests) if found else None,
                  "look_first": project.look_first(changed)},
    }
    anchored = {(row["path"], *item["lines"]) for row in rows for item in (*row.get("symbols", ()), *row.get("regions", ()))
                if "lines" in item} | {(item["path"], *item["lines"]) for item in uses}
    wanted = {(path, n) for path, first, last in anchored for n in range(first, last + 1)}
    cache = {path: lines_of(files[path]) for path in {path for path, _ in wanted}}
    source = {n for n in changed if n in files} | {e["to"] for e in edges if e["from"] in changed and e["kind"] == "imports" and e["to"] in files}
    delta["size"] = {"anchored_bytes": sum(len(cache[p][n - 1]) for p, n in wanted),
                     "whole_source_bytes": sum(len(files[n]) for n in source)}
    return delta


def tree_digest(files):
    return digest({name: digest(data) for name, data in files.items()})


def measured(value):
    """Add the bytes of the whole printed receipt, these numbers included, and the token proxy."""
    size = value["delta"]["size"]
    size["pack_bytes"] = 0
    size["token_proxy_is"] = "bytes / 4, not a tokenizer"
    for _ in range(9):
        size["token_proxy"] = {key.removesuffix("_bytes"): size[key] // 4 for key in list(size) if key.endswith("_bytes")}
        printed = len(json.dumps(value, indent=2, ensure_ascii=True)) + 1
        if printed == size["pack_bytes"]:
            break
        size["pack_bytes"] = printed
    return value


def run(args):
    module, base = Path(args.module), Path(args.base)
    if not module.is_dir() or not base.is_dir():
        raise InputError("FOLDER_MISSING", "--module and --base must be existing folders")
    module, base = module.resolve(), base.resolve()
    if module == base or module in base.parents or base in module.parents:
        raise InputError("SAME_FOLDER", "--module and --base must be two separate folders")
    delta = pack(module, base)
    codes = {row["code"] for row in delta["not_read"]}
    status, step = "usable", "read the anchored lines, then run the full suite"
    if not delta["changed"] and any(row.get("differs") for row in delta["not_read"]):
        step = "look at the links or special files in delta.not_read that differ: they were not followed. Then run the full suite"
    elif not delta["changed"]:
        codes |= {"NO_CHANGE"}
        step = "check --base: both folders hold the same readable files. The tests to run are still the full suite"
    if not delta["tests"]["suite_understood"]:
        codes |= {"SUITE_NOT_UNDERSTOOD"}
        step += ", exactly as module.toml writes it: this command could not tell which test files it runs"
    if not delta["route"]["suites"]:
        status, step = "blocked", "declare a test suite in module.toml: there is none to run"
        codes = codes - {"SUITE_NOT_UNDERSTOOD"} | {"NO_SUITE"}
    elif delta["tests"]["test_files"] == 0:
        status, step = "blocked", "add a test: the module's suite finds no test file"
        codes |= {"NO_TESTS"}
    asked = digest([delta["module"]["digest"], delta["module"]["base_digest"], delta["changed"], delta["not_read"]])
    return measured(receipt("context.pack", asked, status, reason_codes=codes, next_action=step, delta=delta,
                            evidence_refs=[f"{key}:{delta['module'][key]}" for key in ("digest", "base_digest")]))
