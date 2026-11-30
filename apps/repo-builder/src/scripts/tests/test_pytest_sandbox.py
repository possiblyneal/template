"""Hold the payload's pytest sandbox to what the gate promises of it.

Every generated repository's gate runs its suite with
`scripts/libs/pytest_sandbox.py` loaded, in parallel and shuffled, and its
Template Contract tells the agent there that a test may write only under its
tmp_path or a path tempfile made. These run a small suite through that plugin,
in a pytest subprocess as the gate does, and check each half of the promise: a
fixed path fails every run, the ways to own a path pass, `~` is the test's own,
and a test marked shared_state is let through and listed.
"""

import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[5]
PLUGIN_DIR = (
    REPOSITORY_ROOT / "apps/github-repository-template/src/base-repo/scripts/libs"
)

SUITE = textwrap.dedent(
    """
    import os
    import tempfile
    from pathlib import Path

    import pytest

    REPO_TMP = Path(__file__).parent / "tmp"


    def test_fixed_path_under_repo_tmp():
        (REPO_TMP / "fixed.txt").write_text("x")


    def test_fixed_path_through_os_open():
        os.close(os.open(REPO_TMP / "flags.txt", os.O_WRONLY | os.O_CREAT))


    def test_fixed_path_through_rename(tmp_path):
        (tmp_path / "made.txt").write_text("x")
        (tmp_path / "made.txt").rename(REPO_TMP / "moved.txt")


    def test_fixed_directory(tmp_path):
        (REPO_TMP / "made").mkdir()


    def test_temporary_directory_under_repo_tmp():
        with tempfile.TemporaryDirectory(dir=REPO_TMP) as made:
            (Path(made) / "owned.txt").write_text("x")


    def test_tmp_path(tmp_path):
        (tmp_path / "owned.txt").write_text("x")


    def test_home_is_the_tests_own(tmp_path):
        home = tmp_path / "home"
        assert Path("~").expanduser() == home
        assert os.environ["XDG_CACHE_HOME"] == str(home / ".cache")
        assert os.environ["XDG_CONFIG_HOME"] == str(home / ".config")
        assert os.environ["XDG_DATA_HOME"] == str(home / ".local" / "share")
        assert os.environ["XDG_STATE_HOME"] == str(home / ".local" / "state")
        assert tempfile.gettempdir() == str(tmp_path)
        (Path("~").expanduser() / "note.txt").write_text("x")


    def test_toolchain_caches_stay_shared(tmp_path):
        for name in ("PRE_COMMIT_HOME", "UV_CACHE_DIR", "GOMODCACHE", "CARGO_HOME"):
            assert not os.environ[name].startswith(str(tmp_path)), name


    def test_reading_a_fixed_path():
        assert Path(__file__).read_text()


    @pytest.mark.shared_state("writes the cache every test shares")
    def test_shared_cache():
        (REPO_TMP / "shared.txt").write_text("x")
    """
)

EXPECTED = {
    "test_fixed_path_under_repo_tmp": "FAILED",
    "test_fixed_path_through_os_open": "FAILED",
    "test_fixed_path_through_rename": "FAILED",
    "test_fixed_directory": "FAILED",
    "test_temporary_directory_under_repo_tmp": "PASSED",
    "test_tmp_path": "PASSED",
    "test_home_is_the_tests_own": "PASSED",
    "test_toolchain_caches_stay_shared": "PASSED",
    "test_reading_a_fixed_path": "PASSED",
    "test_shared_cache": "PASSED",
}

OUTCOME = re.compile(r"^(PASSED|FAILED|ERROR) \S*::(\w+)", re.MULTILINE)


def run_suite(repo: Path, *options: str) -> tuple[subprocess.CompletedProcess, str]:
    """Run the suite in `repo` as the gate does; the output and the shared_state listing."""
    listing = repo / "shared-state.txt"
    environment = {
        **os.environ,
        "PYTHONPATH": str(PLUGIN_DIR),
        "PYTEST_SANDBOX_SHARED_STATE": str(listing),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "pytest_sandbox",
            "-rA",
            "-c",
            os.devnull,
        ]
        + ["--rootdir", str(repo), "-p", "no:cacheprovider", *options, str(repo)],
        check=False,
        cwd=repo,
        env=environment,
        capture_output=True,
        text=True,
    )
    return result, listing.read_text() if listing.exists() else ""


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        (self.repo / "tmp").mkdir()
        (self.repo / "test_suite.py").write_text(SUITE)

    def test_each_write_is_judged_the_same_in_every_run(self):
        # Serial and parallel, under three seeds: a fixed path that failed only
        # now and then would be the flake the sandbox exists to remove.
        for options in (
            ("-n", "0", "--randomly-seed=1"),
            ("-n", "2", "--randomly-seed=2"),
            ("-n", "2", "--randomly-seed=3"),
        ):
            with self.subTest(options=options):
                result, _ = run_suite(self.repo, *options)
                outcomes = {
                    name: state for state, name in OUTCOME.findall(result.stdout)
                }
                self.assertEqual(outcomes, EXPECTED, result.stdout + result.stderr)
                self.assertIn("test wrote outside its tmp_path", result.stdout)

    def test_a_shared_state_test_is_listed(self):
        result, listing = run_suite(self.repo, "-n", "2")
        self.assertEqual(listing, "test_suite.py::test_shared_cache\n", result.stdout)
        self.assertIn("shared_state: run outside the sandbox", result.stdout)
        self.assertIn(
            "test_suite.py::test_shared_cache -- writes the cache every test shares",
            result.stdout,
        )

    def test_a_shared_state_mark_needs_a_reason(self):
        (self.repo / "test_suite.py").write_text(
            "import pytest\n\n\n@pytest.mark.shared_state\ndef test_bare():\n    pass\n"
        )
        result, _ = run_suite(self.repo, "-n", "0")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("needs a reason", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
