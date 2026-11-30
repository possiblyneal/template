"""Reject fixed filesystem paths written into pytest test files.

The gate's pytest sandbox (pytest_sandbox.py beside this file) fails a test
that writes outside its tmp_path, but only for writes this Python process makes.
A child process -- `git`, `bash`, any program a test starts -- writing a literal
absolute path gets through. This is the other half: the pre-commit hook
`sandbox-literal-paths` runs it over every test file and conftest.py.

It rejects:

- a call to `Path.home()`, `.expanduser()`, or `os.path.expanduser`, anywhere;
- an absolute or `~` string literal that heads a path reaching the filesystem:
  an argument of `open`, an `os` or `shutil` function, a `subprocess` call
  (its arguments, `cwd`, `env`), `monkeypatch.setenv` or `.chdir`, or the
  receiver of a Path method that writes (`Path("/x").write_text(...)`).

A literal heads a path when it starts the expression: `"/x"`, `f"/x/{n}"`,
`Path("/x") / "y"`, `os.path.join("/x", n)`. `str(tmp_path) + "/x"` starts
with tmp_path, so it is not one. A literal that never reaches the filesystem,
such as a fake media root compared in an assertion, is left alone.

Read-only system paths tests commonly read are allowed: /usr/, /etc/, /bin/,
/proc/ and /dev/null. Any other line takes a waiver with its reason:
`# sandbox: allow-literal-path <reason>`. Paths built at runtime are out of
reach; the sandbox and review cover those.

Stdlib only, so pre-commit runs it with whatever python3 is on PATH.
"""

import ast
import re
import sys

ALLOWED_PREFIXES = ("/usr/", "/etc/", "/bin/", "/proc/")
WAIVER = re.compile(r"#\s*sandbox:\s*allow-literal-path\s+\S")

# os attributes that are not filesystem calls, or are pure path arithmetic.
OS_PURE = {"path", "environ", "getenv", "fspath", "fsencode", "fsdecode", "sep"}
SUBPROCESS_CALLS = {"run", "call", "check_call", "check_output", "Popen"}
# Path methods whose receiver is the path written. `replace` is left out: it is
# far more often str.replace, whose receiver is no path at all.
PATH_WRITES = {
    "write_text",
    "write_bytes",
    "mkdir",
    "touch",
    "unlink",
    "rmdir",
    "rename",
    "open",
    "symlink_to",
    "hardlink_to",
    "chmod",
}
PATH_CONSTRUCTORS = {"Path", "PurePath", "PosixPath", "pathlib.Path"}


def dotted(node: ast.expr) -> str:
    """`os.path.join` for the expression naming it, else ""."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else ""
    return ""


def is_fixed(text: str) -> bool:
    if text == "/dev/null" or text.startswith("/dev/null/"):
        return False
    if text.startswith("~"):
        return True
    # A lone "/" or "//" is a separator, not a path.
    return (
        len(text) > 1
        and text[0] == "/"
        and text[1] not in "/ "
        and not text.startswith(ALLOWED_PREFIXES)
    )


def heads(node: ast.expr | None):
    """The string literals that could start the path this expression builds."""
    if node is None:
        return
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node, node.value
    elif isinstance(node, ast.JoinedStr):
        first = node.values[0] if node.values else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            yield node, first.value
    elif isinstance(node, ast.BinOp):
        yield from heads(node.left)
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for element in node.elts:
            yield from heads(element)
    elif isinstance(node, ast.Dict):
        for value in node.values:
            yield from heads(value)
    elif isinstance(node, ast.Starred):
        yield from heads(node.value)
    elif isinstance(node, ast.IfExp):
        yield from heads(node.body)
        yield from heads(node.orelse)
    elif isinstance(node, ast.Call) and node.args:
        name = dotted(node.func)
        if name in PATH_CONSTRUCTORS or name in ("os.path.join", "str", "os.fspath"):
            yield from heads(node.args[0])


def call_paths(call: ast.Call):
    """The expressions of this call that name a path on the filesystem."""
    name = dotted(call.func)
    root, _, attr = name.partition(".")
    arguments = [*call.args, *(keyword.value for keyword in call.keywords)]
    if name in ("open", "io.open"):
        return arguments
    if root == "os" and attr and attr.split(".")[0] not in OS_PURE:
        return arguments
    if root == "shutil" and attr:
        return arguments
    if root == "subprocess" and attr in SUBPROCESS_CALLS:
        return arguments
    if isinstance(call.func, ast.Attribute):
        method = call.func.attr
        if method == "setenv" and len(call.args) >= 2:
            return [call.args[1]]
        if method == "chdir":
            return arguments
        if method in PATH_WRITES:
            receiver = [call.func.value]
            if method in ("rename", "symlink_to", "hardlink_to"):
                return receiver + arguments
            return receiver
    return []


def home_call(call: ast.Call) -> str | None:
    name = dotted(call.func)
    if name in ("Path.home", "pathlib.Path.home"):
        return "Path.home()"
    if name in ("os.path.expanduser", "expanduser"):
        return "os.path.expanduser"
    if isinstance(call.func, ast.Attribute) and call.func.attr == "expanduser":
        return ".expanduser()"
    return None


def findings(source: str, filename: str):
    tree = ast.parse(source, filename)
    lines = source.splitlines()

    def waived(node: ast.expr) -> bool:
        line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
        return bool(WAIVER.search(line))

    seen = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        home = home_call(node)
        if home and not waived(node):
            yield (
                node.lineno,
                f"{home} reads the real home; use the sandbox's HOME or tmp_path",
            )
        for expression in call_paths(node):
            for literal, text in heads(expression):
                key = (literal.lineno, literal.col_offset)
                if is_fixed(text) and key not in seen and not waived(literal):
                    seen.add(key)
                    yield (
                        literal.lineno,
                        f"fixed path {text!r} reaches the filesystem; build it from tmp_path",
                    )


def main(paths: list[str]) -> int:
    failed = False
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        try:
            found = sorted(findings(source, path))
        except SyntaxError as error:
            print(f"{path}:{error.lineno}: does not parse: {error.msg}")
            failed = True
            continue
        for line, message in found:
            print(f"{path}:{line}: {message}")
            failed = True
    if failed:
        print(
            "Waive a line that must keep its path with: # sandbox: allow-literal-path <reason>"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
