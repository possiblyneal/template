"""The gate's pytest sandbox: every test writes only to space it owns.

The gate runs pytest with `-p pytest_sandbox` and this folder on PYTHONPATH
(`_capability_test_python` in detect.sh), in parallel under pytest-xdist and in
shuffled order under pytest-randomly. Two tests on different workers, or two
gates on one machine, collide only through a path both write, so a write to a
fixed path fails the test here, every run, rather than now and then under load.

While a test runs:

- HOME, the four XDG base directories, and TMPDIR point into its tmp_path, so
  `~` and every program that honors them, child processes included, land there.
  The toolchains' download caches and installs (pre-commit's, uv's, Go's,
  Cargo's, npm's) stay where they were: each is safe to share between
  processes and holds no test's state, and a test that installs pre-commit
  hooks would otherwise rebuild every hook environment from the network.
- An audit hook fails any write outside the test's tmp_path and the paths it
  made through tempfile.mkdtemp or tempfile.mkstemp, whose names are unique.
  `TemporaryDirectory(dir=<repo>/tmp)` is therefore allowed; a fixed name under
  `<repo>/tmp` is not.

The audit hook sees this process only: a child process (`git`, `bash`) writing
a literal absolute path gets through. The payload's `sandbox-literal-paths`
pre-commit hook rejects such literals in test files.

A test that truly needs a shared writable resource says so with
`@pytest.mark.shared_state("reason")`. It runs outside the sandbox, and the run
lists it: in pytest's summary, and in the file PYTEST_SANDBOX_SHARED_STATE
names, which the gate reads into its Result row.
"""

import os
import sys
import tempfile

import pytest

MARKER = "shared_state"

# The roots the running test may write under; empty between tests, when every
# write is pytest's own.
_allowed: list[str] = []

# The events whose first argument is a path being written, each mapped to the
# index of its dir_fd argument. An operation relative to an open directory
# (shutil.rmtree's walk) is judged where the walk began, by the shutil.rmtree
# event, since a bare name cannot be resolved without its directory.
_PATH_EVENTS = {"os.mkdir": 2, "os.remove": 1, "os.rmdir": 1, "shutil.rmtree": 1}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _tool_homes() -> dict[str, str]:
    """Where each toolchain keeps its shared cache or install, read before any test runs."""
    home = os.path.expanduser("~")
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    gopath = os.environ.get("GOPATH") or os.path.join(home, "go")
    # Go's os.UserCacheDir ignores XDG on macOS.
    go_cache = (
        os.path.join(home, "Library", "Caches") if sys.platform == "darwin" else cache
    )
    defaults = {
        "PRE_COMMIT_HOME": os.path.join(cache, "pre-commit"),
        "UV_CACHE_DIR": os.path.join(cache, "uv"),
        "UV_PYTHON_INSTALL_DIR": os.path.join(data, "uv", "python"),
        "GOPATH": gopath,
        "GOMODCACHE": os.path.join(gopath, "pkg", "mod"),
        "GOCACHE": os.path.join(go_cache, "go-build"),
        "CARGO_HOME": os.path.join(home, ".cargo"),
        "RUSTUP_HOME": os.path.join(home, ".rustup"),
        "npm_config_cache": os.path.join(home, ".npm"),
    }
    return {name: os.environ.get(name) or path for name, path in defaults.items()}


_TOOL_HOMES = _tool_homes()


def _resolved(path: str | bytes | os.PathLike | int | None) -> str | None:
    if path is None or isinstance(path, int):
        return None
    return os.path.realpath(os.fsdecode(path))


def _absolute(dir_fd: object) -> bool:
    """Whether a path argument stands alone: no dir_fd (None, or -1 from os)."""
    return dir_fd is None or (isinstance(dir_fd, int) and dir_fd < 0)


def _check(path: str | None) -> None:
    # The null device is everyone's and no one's: subprocess.DEVNULL opens it.
    if path is None or path == os.devnull:
        return
    if not any(path == root or path.startswith(root + os.sep) for root in _allowed):
        raise PermissionError(f"test wrote outside its tmp_path: {path}")


def _audit(event: str, args: tuple) -> None:
    if not _allowed:
        return
    if event in ("tempfile.mkdtemp", "tempfile.mkstemp"):
        created = _resolved(args[0])
        if created is not None:
            _allowed.append(created)
        return
    if event == "open":
        path, mode, flags = args
        writes = (
            any(c in mode for c in "wax+")
            if isinstance(mode, str)
            else bool(flags & _WRITE_FLAGS)
        )
        if writes:
            _check(_resolved(path))
    elif event in _PATH_EVENTS:
        if _absolute(args[_PATH_EVENTS[event]]):
            _check(_resolved(args[0]))
    elif event == "os.rename":
        src, dst, src_dir_fd, dst_dir_fd = args
        if _absolute(src_dir_fd):
            _check(_resolved(src))
        if _absolute(dst_dir_fd):
            _check(_resolved(dst))


sys.addaudithook(_audit)


# The shared_state tests this process has heard of, as (node ID, reason). Under
# xdist the controller hears every worker's through its reports.
_shared: list[tuple[str, str]] = []


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{MARKER}(reason): the test needs a shared writable resource and runs outside the sandbox",
    )


def _shared_reason(item: pytest.Item) -> str | None:
    marker = item.get_closest_marker(MARKER)
    if marker is None:
        return None
    reason = marker.args[0] if marker.args else marker.kwargs.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise pytest.UsageError(f"{item.nodeid}: @pytest.mark.{MARKER} needs a reason")
    return reason


@pytest.fixture(autouse=True)
def _sandbox(request: pytest.FixtureRequest, tmp_path, monkeypatch: pytest.MonkeyPatch):
    reason = _shared_reason(request.node)
    if reason is not None:
        # Carried on the report, so an xdist controller hears of it too.
        request.node.user_properties.append((MARKER, reason))
        yield
        return
    home = tmp_path / "home"
    home.mkdir()
    for name, value in {
        **_TOOL_HOMES,
        "HOME": home,
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_STATE_HOME": home / ".local" / "state",
        "TMPDIR": tmp_path,
    }.items():
        monkeypatch.setenv(name, str(value))
    # tempfile caches its directory on first use, so TMPDIR alone would not move it.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    _allowed[:] = [os.path.realpath(tmp_path)]
    try:
        yield
    finally:
        _allowed.clear()


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when == "setup":
        _shared.extend(
            (report.nodeid, str(reason))
            for name, reason in report.user_properties
            if name == MARKER
        )


def pytest_terminal_summary(terminalreporter) -> None:
    if _shared:
        terminalreporter.section(f"{MARKER}: run outside the sandbox")
        for nodeid, reason in sorted(_shared):
            terminalreporter.line(f"{nodeid} -- {reason}")


def pytest_unconfigure(config: pytest.Config) -> None:
    target = os.environ.get("PYTEST_SANDBOX_SHARED_STATE")
    # An xdist worker reports to its controller, which writes the one list.
    if target and not hasattr(config, "workerinput"):
        with open(target, "w", encoding="utf-8") as listing:
            listing.writelines(nodeid + "\n" for nodeid, _ in sorted(_shared))
