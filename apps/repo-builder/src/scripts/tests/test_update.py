from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from test_preflight import git, git_output
from test_retrofit import COMMIT_IDENTITY, gh_calls, stub_gh
from test_template_contract import bash_array

MODULE_PATH = Path(__file__).parents[1] / "update.py"
PAYLOAD = Path(__file__).parents[5] / "apps/github-repository-template/src/base-repo"
LIBRARY_PATH = "scripts/libs/dependabot.sh"
LIBRARY = (PAYLOAD / LIBRARY_PATH).read_text()
DEPENDABOT_PAYLOAD = (PAYLOAD / ".github/dependabot.yml").read_text()
SUBTREE = "base-repo"
OLD = "old\n"
NEW = "new\n"
LINES = "one\ntwo\nthree\nfour\nfive\n"
TEMPLATE_EDIT = "ONE\ntwo\nthree\nfour\nfive\n"
DESTINATION_EDIT = "one\ntwo\nthree\nfour\nFIVE\n"
BOTH_EDITS = "ONE\ntwo\nthree\nfour\nFIVE\n"
BINARY = "bin\0ary\n"
OWNERSHIP = [
    {"path": ".repo-template.json", "mode": "managed"},
    {"path": "scripts/**", "mode": "managed"},
    {"path": ".github/**", "mode": "managed"},
    {"path": "docs/**", "mode": "managed"},
    {"path": "apps/**", "mode": "product"},
    {"path": "CLAUDE.md", "mode": "managed"},
]


def load_module() -> Any:
    sys.path.insert(0, str(MODULE_PATH.parent))
    try:
        import update

        return update
    finally:
        sys.path.remove(str(MODULE_PATH.parent))


def run(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(MODULE_PATH), *arguments],
        text=True,
        capture_output=True,
        check=False,
    )


def write(root: Path, path: str, content: str, executable: bool = False) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    file.chmod(0o755 if executable else 0o644)


class Fixture:
    """A template with two payload commits and a destination generated from the first.

    `old` and `new` map a payload path to its content; a path in `new` as
    `None` is deleted there, and `moves` renames old to new before `new` is
    written. `held` maps destination-only edits, committed on top of the old
    payload, and `executable` names the payload paths shipped at 100755 in
    the new commit.
    """

    def __init__(
        self,
        directory: str,
        old: dict[str, str],
        new: dict[str, str | None],
        *,
        moves: dict[str, str] | None = None,
        held: dict[str, str | None] | None = None,
        executable: frozenset[str] = frozenset(),
        features: dict[str, Any] | None = None,
        overrides: list[dict[str, str]] | None = None,
        ignore: str = "",
    ) -> None:
        root = Path(directory)
        self.template = root / "template"
        self.destination = root / "destination"
        self.template.mkdir()
        git("init", "-q", "-b", "main", cwd=self.template)
        for path, content in old.items():
            write(self.template, f"{SUBTREE}/{path}", content)
        git("add", "-A", cwd=self.template)
        git("commit", "-q", "-m", "old", cwd=self.template)
        self.old_commit = git_output("rev-parse", "HEAD", cwd=self.template)

        for source, target in (moves or {}).items():
            (self.template / SUBTREE / target).parent.mkdir(parents=True, exist_ok=True)
            git("mv", f"{SUBTREE}/{source}", f"{SUBTREE}/{target}", cwd=self.template)
        for path, content in new.items():
            if content is None:
                git("rm", "-q", f"{SUBTREE}/{path}", cwd=self.template)
            else:
                write(
                    self.template,
                    f"{SUBTREE}/{path}",
                    content,
                    executable=path in executable,
                )
        git("add", "-A", cwd=self.template)
        git("commit", "-q", "-m", "new", cwd=self.template)
        self.target = git_output("rev-parse", "HEAD", cwd=self.template)

        self.destination.mkdir()
        git("init", "-q", "-b", "main", cwd=self.destination)
        git(
            "remote",
            "add",
            "origin",
            "https://github.com/owner/destination.git",
            cwd=self.destination,
        )
        for path, content in old.items():
            write(self.destination, path, content)
        write(self.destination, ".gitignore", ignore)
        record = {
            "schema_version": 1,
            "template": {
                "repository": str(self.template.resolve()),
                "subtree": SUBTREE,
                "commit": self.old_commit,
            },
            "destination": {
                "repository": "owner/destination",
                "default_branch": "main",
            },
            "generation": {"features": features or {}, "overrides": overrides or []},
            "ownership": OWNERSHIP,
        }
        (self.destination / ".repo-template.json").write_text(
            json.dumps(record, indent=4) + "\n"
        )
        git("add", "-A", cwd=self.destination)
        git("commit", "-q", "-m", "generated", cwd=self.destination)
        for path, content in (held or {}).items():
            if content is None:
                git("rm", "-q", path, cwd=self.destination)
            else:
                write(self.destination, path, content)
        git("add", "-A", cwd=self.destination)
        if held:
            git("commit", "-q", "-m", "destination edits", cwd=self.destination)

    def arguments(self, *, target: str | None = None) -> list[str]:
        return [
            "--template-repo",
            str(self.template),
            "--target",
            target or self.target,
            "--destination",
            str(self.destination),
        ]

    def command(self, name: str) -> dict[str, Any]:
        result = run(name, *self.arguments())
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def staged(self) -> dict[str, str]:
        """Staged name-status, `path` to `A`/`M`/`D`."""
        lines = git_output("diff", "--cached", "--name-status", cwd=self.destination)
        return {
            line.split("\t")[-1]: line.split("\t")[0] for line in lines.splitlines()
        }

    def mode(self, path: str) -> int:
        return (self.destination / path).stat().st_mode & 0o111


class ApplyTests(unittest.TestCase):
    """Each state a delta path can arrive in, decided once by a single run."""

    result: ClassVar[dict[str, Any]]
    fixture: ClassVar[Fixture]
    directory: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        old = {
            path: f"{path} v1\n"
            for path in (
                "scripts/unmodified",
                "scripts/modified",
                "scripts/current",
                "scripts/current-script",
                "scripts/deleted",
                "scripts/deleted-modified",
                "scripts/legacy",
                "scripts/mode",
                "scripts/absent",
                "scripts/overridden",
                "scripts/expired",
                "scripts/gone-already",
                "apps/product",
                "apps/pmove",
                ".github/workflows/ci.yml",
                ".github/PULL_REQUEST_TEMPLATE.md",
            )
        } | {
            LIBRARY_PATH: LIBRARY,
            ".github/dependabot.yml": DEPENDABOT_PAYLOAD,
            "scripts/merged": LINES,
            "scripts/merged-script": LINES,
            "scripts/binary": BINARY,
        }
        cls.fixture = Fixture(
            cls.directory.name,
            old,
            {
                "scripts/unmodified": NEW,
                "scripts/modified": NEW,
                "scripts/current": NEW,
                "scripts/current-script": NEW,
                "scripts/deleted": None,
                "scripts/deleted-modified": None,
                "scripts/mode": NEW,
                "scripts/absent": NEW,
                "scripts/overridden": NEW,
                "scripts/expired": NEW,
                "scripts/gone-already": None,
                ".github/PULL_REQUEST_TEMPLATE.md": None,
                "scripts/added": NEW,
                "scripts/added-script": NEW,
                "scripts/merged": TEMPLATE_EDIT,
                "scripts/merged-script": TEMPLATE_EDIT,
                "scripts/binary": "bin\0ary changed\n",
                "apps/product": NEW,
                ".github/workflows/ci.yml": NEW,
                ".github/dependabot.yml": DEPENDABOT_PAYLOAD + "# v2\n",
            },
            moves={
                "scripts/legacy": "scripts/renamed",
                "apps/pmove": "scripts/from-product",
            },
            held={
                "scripts/modified": "destination edit\n",
                "scripts/merged": DESTINATION_EDIT,
                "scripts/merged-script": DESTINATION_EDIT,
                "scripts/binary": "bin\0ary edited\n",
                "scripts/current": NEW,
                "scripts/current-script": NEW,
                "scripts/deleted-modified": "destination edit\n",
                "scripts/absent": None,
                "scripts/overridden": "destination edit\n",
                "scripts/expired": None,
                "scripts/gone-already": None,
                ".github/workflows/ci.yml": "destination edit\n",
                ".github/PULL_REQUEST_TEMPLATE.md": "destination edit\n",
            },
            executable=frozenset(
                {
                    "scripts/mode",
                    "scripts/added-script",
                    "scripts/current-script",
                    "scripts/merged-script",
                }
            ),
            overrides=[
                {"path": "scripts/overridden", "reason": "ours"},
                {"path": "scripts/expired", "reason": "gone since"},
            ],
        )
        cls.result = cls.fixture.command("apply")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def left(self) -> dict[str, dict[str, str]]:
        entries = self.result["left"]
        assert isinstance(entries, list)
        return {entry["path"]: entry for entry in entries}

    def read(self, path: str) -> str:
        return (self.fixture.destination / path).read_text()

    def test_an_unmodified_path_takes_the_payload(self) -> None:
        self.assertEqual(self.read("scripts/unmodified"), NEW)

    def test_an_unmodified_deletion_is_deleted_and_staged(self) -> None:
        self.assertFalse((self.fixture.destination / "scripts/deleted").exists())
        self.assertEqual(self.fixture.staged()["scripts/deleted"], "D")

    def test_an_unmodified_rename_moves_the_file(self) -> None:
        self.assertFalse((self.fixture.destination / "scripts/legacy").exists())
        self.assertEqual(self.read("scripts/renamed"), "scripts/legacy v1\n")

    def test_an_absent_add_writes_the_payload(self) -> None:
        self.assertEqual(self.read("scripts/added"), NEW)
        self.assertEqual(self.fixture.staged()["scripts/added"], "A")

    def test_a_modified_path_with_overlapping_edits_is_left_as_conflicted(self) -> None:
        self.assertEqual(
            self.left()["scripts/modified"],
            {
                "path": "scripts/modified",
                "status": "M",
                "destination_state": "modified",
                "reason": "conflicted",
            },
        )
        self.assertEqual(self.read("scripts/modified"), "destination edit\n")
        self.assertNotIn("scripts/modified", self.fixture.staged())

    def test_a_modified_path_with_separate_edits_lands_merged_and_staged(self) -> None:
        self.assertEqual(self.read("scripts/merged"), BOTH_EDITS)
        self.assertEqual(self.fixture.staged()["scripts/merged"], "M")
        self.assertNotIn("scripts/merged", self.left())
        self.assertIn("scripts/merged", self.result["applied_paths"]["merge"])
        for kept in ("removed", "discarded"):
            self.assertNotIn(
                "scripts/merged", [entry["path"] for entry in self.result[kept]]
            )

    def test_a_merged_path_travels_at_the_payload_mode(self) -> None:
        self.assertEqual(self.read("scripts/merged-script"), BOTH_EDITS)
        self.assertTrue(self.fixture.mode("scripts/merged-script"))
        self.assertFalse(self.fixture.mode("scripts/merged"))
        modes = git_output(
            "ls-files", "-s", "scripts/merged-script", cwd=self.fixture.destination
        )
        self.assertTrue(modes.startswith("100755"))

    def test_a_binary_modified_path_is_left_as_modified_and_untouched(self) -> None:
        self.assertEqual(self.left()["scripts/binary"]["reason"], "modified")
        self.assertEqual(self.read("scripts/binary"), "bin\0ary edited\n")
        self.assertNotIn("scripts/binary", self.fixture.staged())

    def test_a_modified_deletion_is_left(self) -> None:
        self.assertEqual(self.left()["scripts/deleted-modified"]["reason"], "modified")
        self.assertTrue(
            (self.fixture.destination / "scripts/deleted-modified").exists()
        )

    def test_a_change_to_an_absent_path_is_left_as_a_deletion_conflict(self) -> None:
        entry = self.left()["scripts/absent"]
        self.assertEqual(entry["destination_state"], "absent")
        self.assertEqual(entry["reason"], "absent")
        self.assertFalse((self.fixture.destination / "scripts/absent").exists())

    def test_a_product_owned_path_is_left(self) -> None:
        self.assertEqual(self.left()["apps/product"]["reason"], "product-owned")
        self.assertEqual(self.read("apps/product"), "apps/product v1\n")

    def test_an_overridden_path_is_reported_and_skipped(self) -> None:
        self.assertEqual(
            self.result["overridden"],
            [{"path": "scripts/overridden", "reason": "ours"}],
        )
        self.assertNotIn("scripts/overridden", self.left())
        self.assertEqual(self.read("scripts/overridden"), "destination edit\n")

    def test_the_automation_directory_is_replaced_even_when_modified(self) -> None:
        self.assertEqual(self.read(".github/workflows/ci.yml"), NEW)

    def test_destination_edits_the_automation_replacement_discards_are_named(
        self,
    ) -> None:
        self.assertEqual(
            self.result["discarded"],
            [
                {"path": ".github/PULL_REQUEST_TEMPLATE.md", "action": "delete"},
                {"path": ".github/workflows/ci.yml", "action": "write"},
            ],
        )
        self.assertFalse(
            (self.fixture.destination / ".github/PULL_REQUEST_TEMPLATE.md").exists()
        )

    def test_an_expired_override_takes_the_payload(self) -> None:
        self.assertEqual(self.read("scripts/expired"), NEW)
        self.assertEqual(self.fixture.staged()["scripts/expired"], "A")
        self.assertNotIn("scripts/expired", self.left())

    def test_a_deletion_the_destination_already_made_is_applied_as_a_no_op(
        self,
    ) -> None:
        self.assertNotIn("scripts/gone-already", self.left())
        self.assertFalse((self.fixture.destination / "scripts/gone-already").exists())

    def test_a_rename_from_a_product_owned_path_keeps_its_old_path(self) -> None:
        self.assertEqual(self.left()["scripts/from-product"]["reason"], "product-owned")
        self.assertEqual(self.read("apps/pmove"), "apps/pmove v1\n")
        self.assertFalse((self.fixture.destination / "scripts/from-product").exists())

    def test_dependabot_is_landed_rather_than_left(self) -> None:
        self.assertNotIn(".github/dependabot.yml", self.left())
        self.assertTrue(
            self.read(".github/dependabot.yml").startswith(DEPENDABOT_PAYLOAD)
        )
        self.assertEqual(self.fixture.staged()[".github/dependabot.yml"], "M")

    def test_a_path_the_destination_already_holds_at_the_target_is_landed_not_left(
        self,
    ) -> None:
        self.assertNotIn("scripts/current", self.left())
        self.assertEqual(self.read("scripts/current"), NEW)
        removed = self.result["removed"]
        assert isinstance(removed, list)
        self.assertNotIn("scripts/current", [entry["path"] for entry in removed])

    def test_an_already_current_path_travels_at_the_payload_mode(self) -> None:
        self.assertTrue(self.fixture.mode("scripts/current-script"))
        modes = git_output(
            "ls-files", "-s", "scripts/current-script", cwd=self.fixture.destination
        )
        self.assertTrue(modes.startswith("100755"))
        self.assertEqual(self.fixture.staged()["scripts/current-script"], "M")

    def test_the_payload_mode_travels_with_the_write(self) -> None:
        self.assertTrue(self.fixture.mode("scripts/mode"))
        self.assertTrue(self.fixture.mode("scripts/added-script"))
        self.assertFalse(self.fixture.mode("scripts/unmodified"))
        modes = git_output(
            "ls-files", "-s", "scripts/mode", cwd=self.fixture.destination
        )
        self.assertTrue(modes.startswith("100755"))

    def test_applied_is_counted_by_action(self) -> None:
        self.assertEqual(
            self.result["applied"],
            {
                "already-absent": 1,
                "already-current": 2,
                "delete": 2,
                "merge": 2,
                "move": 1,
                "write": 7,
            },
        )

    def test_applied_paths_are_listed_by_action_beside_the_counts(self) -> None:
        paths = self.result["applied_paths"]
        self.assertEqual(
            paths["already-current"], ["scripts/current", "scripts/current-script"]
        )
        self.assertEqual(paths["move"], ["scripts/renamed"])
        self.assertIn("scripts/added", paths["write"])
        self.assertEqual(
            {action: len(listed) for action, listed in paths.items()},
            self.result["applied"],
        )

    def test_every_removal_is_named_for_the_reference_grep(self) -> None:
        self.assertEqual(
            self.result["removed"],
            [
                {"path": ".github/PULL_REQUEST_TEMPLATE.md", "action": "delete"},
                {"path": "scripts/deleted", "action": "delete"},
                {"path": "scripts/gone-already", "action": "already-absent"},
                {
                    "path": "scripts/renamed",
                    "action": "move",
                    "old_path": "scripts/legacy",
                },
            ],
        )

    def test_the_output_carries_the_preflight_blocks(self) -> None:
        template = self.result["template"]
        assert isinstance(template, dict)
        self.assertEqual(template["target_commit"], self.fixture.target)
        self.assertIn("unmatched_overrides", self.result)
        self.assertIn("destination", self.result)


DESTINATION_DEPENDABOT = (
    DEPENDABOT_PAYLOAD
    + """
  - package-ecosystem: terraform
    directory: /infra
    schedule:
      interval: weekly

  - package-ecosystem: gomod
    directory: /apps/old
    schedule:
      interval: weekly
"""
)
CARGO_WORKSPACE = '[workspace]\nmembers = ["crates/*"]\n'


def derivation_fixture(directory: str, tracked: dict[str, str]) -> Fixture:
    """The real library and payload file, a destination tracking `tracked`.

    The destination already holds its own `dependabot.yml` with a terraform
    entry and a gomod entry for a directory that no longer has a module.
    """
    return Fixture(
        directory,
        {LIBRARY_PATH: LIBRARY, ".github/dependabot.yml": DEPENDABOT_PAYLOAD},
        {
            LIBRARY_PATH: LIBRARY,
            ".github/dependabot.yml": DEPENDABOT_PAYLOAD + "# v2\n",
        },
        held={**tracked, ".github/dependabot.yml": DESTINATION_DEPENDABOT},
    )


def gomod_entry(directory: str) -> str:
    return f"""  - package-ecosystem: gomod
    directory: {directory}
    schedule:
      interval: weekly
    cooldown:
      default-days: 7
    groups:
      gomod:
        patterns:
          - "*"
"""


class DependabotDerivationTests(unittest.TestCase):
    """`apply` derives the ecosystem entries from the destination's tracked manifests."""

    result: ClassVar[dict[str, Any]]
    fixture: ClassVar[Fixture]
    written: ClassVar[str]
    directory: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        cls.fixture = derivation_fixture(
            cls.directory.name,
            {
                "apps/glydr/go.mod": "module glydr\n",
                "apps/glydr/Dockerfile": "FROM scratch\n",
                "apps/glydr/Dockerfile.dev": "FROM scratch\n",
                "apps/glydr/notes.md": "not a manifest\n",
                "deploy/containerfile/Containerfile": "FROM scratch\n",
                "package.json": '{"workspaces": ["apps/web"]}\n',
                "apps/web/package.json": "{}\n",
                "apps/admin/package.json": "{}\n",
                "pyproject.toml": "[project]\nname = 'root'\n",
                "uv.lock": "",
                "apps/tool/pyproject.toml": "[project]\nname = 'tool'\n",
                "Cargo.toml": CARGO_WORKSPACE,
                "crates/a/Cargo.toml": "[package]\nname = 'a'\n",
                "crates/b/Cargo.toml": "[package]\nname = 'b'\n",
                "apps/other/Cargo.toml": "[package]\nname = 'other'\n",
                f"{SUBTREE}/package.json": "{}\n",
                f"{SUBTREE}/.pre-commit-config.yaml": "repos: []\n",
            },
        )
        cls.result = cls.fixture.command("apply")
        cls.written = (cls.fixture.destination / ".github/dependabot.yml").read_text()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def watched(self, ecosystem: str) -> list[str]:
        return [
            directory
            for name, directory in self.result["dependabot"]["watched"]
            if name == ecosystem
        ]

    def test_the_payload_file_is_kept_and_the_entries_follow_it(self) -> None:
        self.assertTrue(
            self.written.startswith(
                DEPENDABOT_PAYLOAD.split("  - package-ecosystem: pre-commit")[0]
            )
        )
        self.assertIn("\n\n" + gomod_entry("/apps/glydr"), self.written)
        self.assertTrue(self.written.endswith('          - "*"\n'))

    def test_the_written_file_is_staged(self) -> None:
        self.assertEqual(self.fixture.staged()[".github/dependabot.yml"], "M")
        self.assertEqual(
            git_output("diff", ".github/dependabot.yml", cwd=self.fixture.destination),
            "",
        )

    def test_ecosystems_are_ordered_and_a_docker_directory_is_listed_once(self) -> None:
        self.assertEqual(
            self.watched("docker"), ["/apps/glydr", "/deploy/containerfile"]
        )
        names = [name for name, _ in self.result["dependabot"]["watched"]]
        self.assertEqual(
            list(dict.fromkeys(names)),
            [
                "github-actions",
                "pre-commit",
                "cargo",
                "docker",
                "gomod",
                "npm",
                "pip",
                "uv",
            ],
        )

    def test_a_pyproject_beside_a_uv_lock_earns_uv_and_the_rest_earn_pip(self) -> None:
        self.assertEqual(self.watched("uv"), ["/"])
        self.assertEqual(self.watched("pip"), ["/apps/tool"])

    def test_several_directories_are_one_entry_with_a_directories_list(self) -> None:
        self.assertEqual(self.watched("npm"), ["/", "/apps/admin"])
        self.assertIn(
            "  - package-ecosystem: npm\n    directories:\n      - /\n      - /apps/admin\n",
            self.written,
        )
        self.assertEqual(self.written.count("package-ecosystem: npm"), 1)

    def test_a_workspace_member_earns_no_entry(self) -> None:
        self.assertEqual(self.watched("cargo"), ["/", "/apps/other"])
        self.assertNotIn("/apps/web", self.watched("npm"))

    def test_the_payload_subtree_earns_no_entry_and_adds_its_pre_commit_directory(
        self,
    ) -> None:
        self.assertNotIn(f"/{SUBTREE}", self.watched("npm"))
        self.assertEqual(self.watched("pre-commit"), ["/", f"/{SUBTREE}"])
        self.assertIn(
            f"    directories:\n      - /\n      - /{SUBTREE}\n    schedule:",
            self.written,
        )
        self.assertIn(
            "      pre-commit:\n        group-by: dependency-name\n        patterns:",
            self.written,
        )

    def test_an_old_entry_the_file_lacks_is_dropped_by_pair(self) -> None:
        self.assertEqual(
            self.result["dependabot"]["dropped"],
            [["gomod", "/apps/old"], ["terraform", "/infra"]],
        )

    def test_dependabot_is_no_longer_left_for_derivation(self) -> None:
        self.assertEqual(self.result["left"], [])

    def test_a_missing_library_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {".github/dependabot.yml": DEPENDABOT_PAYLOAD},
                {".github/dependabot.yml": DEPENDABOT_PAYLOAD + "# v2\n"},
            )

            result = run("apply", *fixture.arguments())

            self.assertEqual(result.returncode, 2)
            self.assertIn(LIBRARY_PATH, result.stderr)

    def test_dependabot_is_null_when_the_delta_does_not_hold_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})

            self.assertIsNone(fixture.command("apply")["dependabot"])

    def test_an_unparsable_workspace_manifest_counts_as_no_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = derivation_fixture(
                directory,
                {"Cargo.toml": "[workspace\n", "crates/a/Cargo.toml": "[package]\n"},
            )

            result = fixture.command("apply")

            watched = [p for p in result["dependabot"]["watched"] if p[0] == "cargo"]
            self.assertEqual(watched, [["cargo", "/"], ["cargo", "/crates/a"]])


def ownership_paths(fixture: Fixture) -> list[str]:
    manifest = json.loads((fixture.destination / ".repo-template.json").read_text())
    return [rule["path"] for rule in manifest["ownership"]]


# Ten lines whose rewrite keeps too little for git's rename detection: the
# delta from every real destination's recorded commit reads `D CLAUDE.md`
# and `A AGENTS.md`, never `R`.
TEN = "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\nnine\nten\n"
TEN_REWRITTEN = "ONE\nTWO\nTHREE\nFOUR\nFIVE\nSIX\nSEVEN\neight\nnine\nten\n"
TEN_HELD = "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\nnine\nTEN\n"
TEN_MERGED = "ONE\nTWO\nTHREE\nFOUR\nFIVE\nSIX\nSEVEN\neight\nnine\nTEN\n"


class InstructionFileRenameTests(unittest.TestCase):
    """Claude Code reads `AGENTS.md` only where no `CLAUDE.md` exists above it."""

    def test_an_undetected_rename_of_an_unmodified_root_file_moves_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": TEN},
                {"CLAUDE.md": None, "AGENTS.md": TEN_REWRITTEN},
            )

            result = fixture.command("apply")

            self.assertEqual(result["left"], [])
            self.assertEqual(
                (fixture.destination / "AGENTS.md").read_text(), TEN_REWRITTEN
            )
            self.assertFalse((fixture.destination / "CLAUDE.md").exists())
            self.assertEqual(
                result["removed"],
                [{"path": "AGENTS.md", "action": "move", "old_path": "CLAUDE.md"}],
            )
            self.assertIn("AGENTS.md", ownership_paths(fixture))
            self.assertNotIn("CLAUDE.md", ownership_paths(fixture))

    def test_an_undetected_rename_of_an_edited_root_file_merges(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": TEN},
                {"CLAUDE.md": None, "AGENTS.md": TEN_REWRITTEN},
                held={"CLAUDE.md": TEN_HELD},
            )

            result = fixture.command("apply")

            self.assertEqual(result["left"], [])
            self.assertEqual(
                (fixture.destination / "AGENTS.md").read_text(), TEN_MERGED
            )
            self.assertFalse((fixture.destination / "CLAUDE.md").exists())
            self.assertEqual(result["applied_paths"]["merge"], ["AGENTS.md"])
            self.assertIn("AGENTS.md", ownership_paths(fixture))
            self.assertNotIn("CLAUDE.md", ownership_paths(fixture))

    def test_a_rename_the_destination_already_made_reads_current(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": TEN},
                {"CLAUDE.md": None, "AGENTS.md": TEN_REWRITTEN},
                held={"CLAUDE.md": None, "AGENTS.md": TEN_REWRITTEN},
            )

            result = fixture.command("apply")

            self.assertEqual(result["left"], [])
            self.assertEqual(result["applied_paths"]["already-current"], ["AGENTS.md"])
            self.assertEqual(
                result["removed"], [{"path": "CLAUDE.md", "action": "already-absent"}]
            )

    def test_a_detected_rename_the_destination_already_made_reads_current(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/old": LINES},
                {"scripts/new": TEMPLATE_EDIT},
                moves={"scripts/old": "scripts/new"},
                held={"scripts/old": None, "scripts/new": TEMPLATE_EDIT},
            )

            result = fixture.command("apply")

            self.assertEqual(result["left"], [])
            self.assertEqual(
                result["applied_paths"]["already-current"], ["scripts/new"]
            )
            self.assertEqual(
                result["removed"], [{"path": "scripts/old", "action": "already-absent"}]
            )

    def test_a_rename_the_destination_made_and_edited_is_left_modified(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": TEN},
                {"CLAUDE.md": None, "AGENTS.md": TEN_REWRITTEN},
                held={"CLAUDE.md": None, "AGENTS.md": TEN_HELD},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("AGENTS.md", "modified")],
            )
            self.assertEqual((fixture.destination / "AGENTS.md").read_text(), TEN_HELD)

    def test_a_conflicted_root_rename_still_renames_the_manifest_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES},
                {"AGENTS.md": TEMPLATE_EDIT},
                moves={"CLAUDE.md": "AGENTS.md"},
                held={"CLAUDE.md": "ONE\ndestination\n"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("AGENTS.md", "conflicted")],
            )
            self.assertIn("AGENTS.md", ownership_paths(fixture))
            self.assertNotIn("CLAUDE.md", ownership_paths(fixture))

    def test_a_root_rename_onto_a_held_agents_md_renames_the_manifest_entry(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES},
                {"AGENTS.md": TEMPLATE_EDIT},
                moves={"CLAUDE.md": "AGENTS.md"},
                held={"AGENTS.md": "destination's own\n"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("AGENTS.md", "modified")],
            )
            self.assertTrue((fixture.destination / "CLAUDE.md").exists())
            self.assertIn("AGENTS.md", ownership_paths(fixture))
            self.assertNotIn("CLAUDE.md", ownership_paths(fixture))

    def test_a_root_file_beside_a_held_agents_md_renames_the_manifest_entry(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES, "scripts/tool": OLD},
                {"scripts/tool": NEW},
                held={"AGENTS.md": "destination's own\n"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("CLAUDE.md", "agents-md-exists")],
            )
            self.assertIn("AGENTS.md", ownership_paths(fixture))
            self.assertNotIn("CLAUDE.md", ownership_paths(fixture))

    def held_agents_md_fixture(
        self, directory: str, mode: str, reason: str
    ) -> tuple[Fixture, Path]:
        """A root CLAUDE.md beside an AGENTS.md the manifest already names."""
        fixture = Fixture(
            directory,
            {"CLAUDE.md": LINES, "scripts/tool": OLD},
            {"scripts/tool": NEW},
            held={"AGENTS.md": "destination's own\n"},
            overrides=[
                {"path": "CLAUDE.md", "reason": "kept"},
                {"path": "AGENTS.md", "reason": reason},
            ],
        )
        manifest = fixture.destination / ".repo-template.json"
        record = json.loads(manifest.read_text())
        record["ownership"].append({"path": "AGENTS.md", "mode": mode})
        manifest.write_text(json.dumps(record, indent=4) + "\n")
        git("commit", "-q", "-am", "name AGENTS.md", cwd=fixture.destination)
        return fixture, manifest

    def test_an_old_name_entry_agreeing_with_the_new_one_is_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, manifest = self.held_agents_md_fixture(
                directory, "managed", "kept"
            )

            result = fixture.command("apply")

            record = json.loads(manifest.read_text())
            self.assertEqual(ownership_paths(fixture).count("AGENTS.md"), 1)
            self.assertNotIn("CLAUDE.md", ownership_paths(fixture))
            self.assertEqual(
                record["generation"]["overrides"],
                [{"path": "AGENTS.md", "reason": "kept"}],
            )
            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("CLAUDE.md", "agents-md-exists")],
            )
            proof = run("proof", *fixture.arguments())
            self.assertEqual(proof.returncode, 0, proof.stderr)

    def test_an_old_name_entry_differing_from_the_new_one_is_left(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, manifest = self.held_agents_md_fixture(
                directory, "managed", "other"
            )

            before = manifest.read_text()

            result = fixture.command("apply")

            self.assertEqual(manifest.read_text(), before)
            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [
                    ("CLAUDE.md", "agents-md-exists"),
                    ("CLAUDE.md", "manifest-entries-differ"),
                ],
            )
            proof = run("proof", *fixture.arguments())
            self.assertEqual(proof.returncode, 0, proof.stderr)

    def test_a_delta_rename_with_differing_entries_is_left_once(self) -> None:
        # The delta rename and the in-place pass both find the differing
        # entries; the CLAUDE.md is reported once.
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES, "scripts/tool": OLD},
                {"scripts/tool": NEW},
                moves={"CLAUDE.md": "AGENTS.md"},
                held={"AGENTS.md": "destination's own\n"},
                overrides=[
                    {"path": "CLAUDE.md", "reason": "kept"},
                    {"path": "AGENTS.md", "reason": "other"},
                ],
            )
            manifest = fixture.destination / ".repo-template.json"
            record = json.loads(manifest.read_text())
            record["ownership"].append({"path": "AGENTS.md", "mode": "managed"})
            manifest.write_text(json.dumps(record, indent=4) + "\n")
            git("commit", "-q", "-am", "name AGENTS.md", cwd=fixture.destination)
            before = manifest.read_text()

            result = fixture.command("apply")

            self.assertEqual(manifest.read_text(), before)
            self.assertEqual(
                [entry["reason"] for entry in result["left"]].count(
                    "manifest-entries-differ"
                ),
                1,
            )

    def test_a_superseded_record_keeps_the_old_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES, "scripts/tool": OLD},
                {"scripts/tool": NEW},
            )
            manifest = fixture.destination / ".repo-template.json"
            record = json.loads(manifest.read_text())
            superseded = [{"path": "CLAUDE.md", "did": "old notes", "by": "README.md"}]
            record["generation"]["superseded"] = superseded
            manifest.write_text(json.dumps(record, indent=4) + "\n")
            git("commit", "-q", "-am", "record superseded", cwd=fixture.destination)

            fixture.command("apply")

            record = json.loads(manifest.read_text())
            self.assertIn("AGENTS.md", ownership_paths(fixture))
            self.assertEqual(record["generation"]["superseded"], superseded)

    def test_a_product_owned_delta_rename_is_still_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"apps/web/CLAUDE.md": LINES},
                {"apps/web/AGENTS.md": LINES},
                moves={"apps/web/CLAUDE.md": "apps/web/AGENTS.md"},
                held={"apps/web/CLAUDE.md": "web\n"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("apps/web/AGENTS.md", "product-owned")],
            )
            self.assertFalse((fixture.destination / "apps/web/CLAUDE.md").exists())
            self.assertEqual(
                (fixture.destination / "apps/web/AGENTS.md").read_text(), "web\n"
            )

    def test_a_dot_folder_file_is_left_in_place_and_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/tool": OLD},
                {"scripts/tool": NEW},
                held={
                    ".claude/CLAUDE.md": "dot\n",
                    "apps/web/.config/CLAUDE.md": "nested dot\n",
                },
            )

            result = fixture.command("apply")

            for old in (".claude", "apps/web/.config"):
                self.assertTrue((fixture.destination / old / "CLAUDE.md").exists())
                self.assertFalse((fixture.destination / old / "AGENTS.md").exists())
            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [
                    (".claude/CLAUDE.md", "dot-folder"),
                    ("apps/web/.config/CLAUDE.md", "dot-folder"),
                ],
            )
            self.assertEqual(result["removed"], [])

    def test_a_destination_edited_root_file_merges_into_the_renamed_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES},
                {"AGENTS.md": TEMPLATE_EDIT},
                moves={"CLAUDE.md": "AGENTS.md"},
                held={"CLAUDE.md": DESTINATION_EDIT},
            )

            result = fixture.command("apply")

            self.assertEqual(result["left"], [])
            self.assertEqual(
                (fixture.destination / "AGENTS.md").read_text(), BOTH_EDITS
            )
            self.assertFalse((fixture.destination / "CLAUDE.md").exists())
            self.assertEqual(result["applied_paths"]["merge"], ["AGENTS.md"])
            self.assertEqual(
                result["removed"],
                [{"path": "AGENTS.md", "action": "move", "old_path": "CLAUDE.md"}],
            )
            rules = json.loads(
                (fixture.destination / ".repo-template.json").read_text()
            )["ownership"]
            self.assertIn({"path": "AGENTS.md", "mode": "managed"}, rules)
            self.assertNotIn({"path": "CLAUDE.md", "mode": "managed"}, rules)

    def test_an_overlapping_edit_to_the_renamed_root_file_is_left_conflicted(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"CLAUDE.md": LINES},
                {"AGENTS.md": TEMPLATE_EDIT},
                moves={"CLAUDE.md": "AGENTS.md"},
                held={"CLAUDE.md": "ONE\ndestination\n"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("AGENTS.md", "conflicted")],
            )
            self.assertEqual(
                (fixture.destination / "CLAUDE.md").read_text(), "ONE\ndestination\n"
            )

    def test_product_owned_nested_files_are_renamed_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/tool": OLD},
                {"scripts/tool": NEW},
                held={
                    "apps/web/CLAUDE.md": "web\n",
                    "docs/CLAUDE.md": "docs\n",
                    "apps/web/vendor/lib/CLAUDE.md": "third party\n",
                    "apps/api/CLAUDE.md": "api\n",
                    "apps/api/AGENTS.md": "already\n",
                },
            )

            result = fixture.command("apply")

            for old in ("apps/web", "docs"):
                self.assertFalse((fixture.destination / old / "CLAUDE.md").exists())
                self.assertTrue((fixture.destination / old / "AGENTS.md").exists())
            self.assertEqual(
                (fixture.destination / "apps/web/AGENTS.md").read_text(), "web\n"
            )
            self.assertTrue(
                (fixture.destination / "apps/web/vendor/lib/CLAUDE.md").exists()
            )
            self.assertEqual(
                sorted(entry["old_path"] for entry in result["removed"]),
                ["apps/web/CLAUDE.md", "docs/CLAUDE.md"],
            )
            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("apps/api/CLAUDE.md", "agents-md-exists")],
            )
            self.assertEqual(fixture.staged()["apps/web/AGENTS.md"], "R100")


class ApplyEdgeTests(unittest.TestCase):
    def test_a_source_tree_placeholder_is_pruned_once_the_tree_holds_files(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/tool": OLD},
                {"scripts/tool": NEW},
                held={
                    "apps/web/src/.gitkeep": "",
                    "apps/web/src/pkg/main.py": OLD,
                    "apps/shop/billing/src/.gitkeep": "",
                    "apps/shop/billing/src/lib.py": OLD,
                    "apps/empty/src/.gitkeep": "",
                    "apps/web/src/pkg/.gitkeep": "",
                    "apps/web/src/src/.gitkeep": "",
                    "apps/web/src/src/mod.py": OLD,
                    "apps/web/vendor/src/.gitkeep": "",
                    "apps/web/vendor/src/lib.c": OLD,
                },
            )

            result = fixture.command("apply")

            self.assertEqual(
                result["pruned"],
                ["apps/shop/billing/src/.gitkeep", "apps/web/src/.gitkeep"],
            )
            staged = fixture.staged()
            self.assertEqual(staged["apps/web/src/.gitkeep"], "D")
            self.assertEqual(staged["apps/shop/billing/src/.gitkeep"], "D")
            self.assertTrue((fixture.destination / "apps/empty/src/.gitkeep").exists())
            self.assertTrue(
                (fixture.destination / "apps/web/src/pkg/.gitkeep").exists()
            )
            self.assertTrue(
                (fixture.destination / "apps/web/src/src/.gitkeep").exists()
            )
            self.assertTrue(
                (fixture.destination / "apps/web/vendor/src/.gitkeep").exists()
            )

    def test_the_folders_that_are_not_domains_match_the_audit(self) -> None:
        toolchain = {entry.split(":")[1] for entry in bash_array("toolchain_folders")}
        self.assertEqual(
            load_module().NOT_DOMAINS,
            {"src"} | bash_array("scoped_folders") | toolchain,
        )

    def test_codeql_is_left_where_the_destination_omitted_it_by_choice(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {".github/workflows/codeql.yml": OLD, ".github/workflows/ci.yml": OLD},
                {".github/workflows/codeql.yml": NEW, ".github/workflows/ci.yml": NEW},
                features={"codeql": "omitted-by-choice"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [(".github/workflows/codeql.yml", "codeql-omitted-by-choice")],
            )
            self.assertEqual(
                (fixture.destination / ".github/workflows/codeql.yml").read_text(), OLD
            )
            self.assertEqual(
                (fixture.destination / ".github/workflows/ci.yml").read_text(), NEW
            )

    def test_a_replaced_automation_rename_lands_whatever_the_destination_holds(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {".github/workflows/old.yml": OLD},
                {},
                moves={".github/workflows/old.yml": ".github/workflows/new.yml"},
                held={".github/workflows/old.yml": "destination edit\n"},
            )

            fixture.command("apply")

            self.assertFalse(
                (fixture.destination / ".github/workflows/old.yml").exists()
            )
            self.assertEqual(
                (fixture.destination / ".github/workflows/new.yml").read_text(), OLD
            )

    def test_a_discarded_automation_move_names_both_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {".github/workflows/old.yml": OLD},
                {},
                moves={".github/workflows/old.yml": ".github/workflows/new.yml"},
                held={".github/workflows/old.yml": "destination edit\n"},
            )

            result = fixture.command("apply")

            self.assertEqual(
                result["discarded"],
                [
                    {
                        "path": ".github/workflows/new.yml",
                        "action": "move",
                        "old_path": ".github/workflows/old.yml",
                    }
                ],
            )

    def test_an_override_on_the_automation_directory_is_refused_and_landed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {".github/workflows/ci.yml": OLD},
                {".github/workflows/ci.yml": NEW},
                held={".github/workflows/ci.yml": "destination edit\n"},
                overrides=[{"path": ".github/workflows/ci.yml", "reason": "ours"}],
            )

            result = fixture.command("apply")

            self.assertEqual(
                result["refused_overrides"],
                [{"path": ".github/workflows/ci.yml", "reason": "ours"}],
            )
            self.assertEqual(result["overridden"], [])
            self.assertEqual(
                (fixture.destination / ".github/workflows/ci.yml").read_text(), NEW
            )
            self.assertEqual(
                result["discarded"],
                [{"path": ".github/workflows/ci.yml", "action": "write"}],
            )

    def test_an_automation_override_on_a_rename_names_the_recorded_path(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {".github/workflows/old.yml": OLD},
                {},
                moves={".github/workflows/old.yml": ".github/workflows/new.yml"},
                held={".github/workflows/old.yml": "destination edit\n"},
                overrides=[{"path": ".github/workflows/old.yml", "reason": "ours"}],
            )

            result = fixture.command("apply")

            self.assertEqual(
                result["refused_overrides"],
                [{"path": ".github/workflows/old.yml", "reason": "ours"}],
            )

    def test_an_automation_override_outside_the_delta_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/a": OLD, ".github/workflows/ci.yml": OLD},
                {"scripts/a": NEW},
                overrides=[{"path": ".github/workflows/ci.yml", "reason": "ours"}],
            )

            result = fixture.command("apply")

            self.assertEqual(
                result["refused_overrides"],
                [{"path": ".github/workflows/ci.yml", "reason": "ours"}],
            )
            self.assertEqual(result["unmatched_overrides"], [])

    def test_an_ignored_path_is_written_to_disk_and_not_staged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/keep": OLD},
                {"scripts/keep": NEW, "docs/local.md": NEW},
                ignore="docs/local.md\n",
            )

            fixture.command("apply")

            self.assertEqual((fixture.destination / "docs/local.md").read_text(), NEW)
            self.assertEqual(fixture.staged(), {"scripts/keep": "M"})

    def test_a_merged_ignored_path_is_written_to_disk_and_not_staged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"docs/local.md": LINES},
                {"docs/local.md": TEMPLATE_EDIT},
                ignore="docs/local.md\n",
            )
            write(fixture.destination, "docs/local.md", DESTINATION_EDIT)

            result = fixture.command("apply")

            self.assertEqual(result["applied_paths"], {"merge": ["docs/local.md"]})
            self.assertEqual(
                (fixture.destination / "docs/local.md").read_text(), BOTH_EDITS
            )
            self.assertEqual(fixture.staged(), {})

    def test_a_symlinked_modified_path_is_left_as_modified_and_untouched(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/linked": LINES},
                {"scripts/linked": TEMPLATE_EDIT},
            )
            link = fixture.destination / "scripts/linked"
            write(fixture.destination, "scripts/real", DESTINATION_EDIT)
            link.unlink()
            link.symlink_to("real")
            git("add", "-A", cwd=fixture.destination)
            git("commit", "-q", "-m", "link", cwd=fixture.destination)

            result = fixture.command("apply")

            self.assertEqual(
                [(entry["path"], entry["reason"]) for entry in result["left"]],
                [("scripts/linked", "modified")],
            )
            self.assertTrue(link.is_symlink())
            self.assertEqual(fixture.staged(), {})

    def test_an_expired_rename_writes_the_new_path_and_removes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/old": OLD},
                {},
                moves={"scripts/old": "scripts/new"},
                held={"scripts/old": None},
                overrides=[{"path": "scripts/old", "reason": "gone"}],
            )

            result = fixture.command("apply")

            self.assertEqual(result["applied"], {"move": 1})
            self.assertEqual((fixture.destination / "scripts/new").read_text(), OLD)

    def test_a_git_failure_reading_the_ignore_rules_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            module = load_module()

            with self.assertRaises(module.PreflightError):
                module.is_ignored(Path(directory), "scripts/a")

    def test_preflight_failures_are_failures_of_the_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})
            write(fixture.destination, "scripts/dirty", "x")

            result = run("apply", *fixture.arguments())

            self.assertEqual(result.returncode, 2)
            self.assertIn("must be clean", result.stderr)


class ParallelPluginTests(unittest.TestCase):
    """An update bringing the pytest sandbox to a Python destination without its plugins."""

    SANDBOX = "scripts/libs/pytest_sandbox.py"

    def fixture(self, directory: str, pyproject: str | None) -> Fixture:
        old = {"scripts/a": OLD}
        if pyproject is not None:
            old["pyproject.toml"] = pyproject
        return Fixture(directory, old, {"scripts/a": NEW, self.SANDBOX: NEW})

    def test_a_destination_missing_either_plugin_is_refused_before_any_write(
        self,
    ) -> None:
        for declared in ('"pytest-xdist>=3"', '"pytest_randomly"', ""):
            with (
                self.subTest(declared=declared),
                tempfile.TemporaryDirectory() as directory,
            ):
                fixture = self.fixture(
                    directory, f"[dependency-groups]\ndev = [{declared}]\n"
                )

                result = run("apply", *fixture.arguments())

                self.assertEqual(result.returncode, 2)
                self.assertIn("parallel-safety audit", result.stderr)
                self.assertEqual(fixture.staged(), {})

    def test_a_destination_declaring_both_plugins_is_updated(self) -> None:
        for manifest in (
            '[dependency-groups]\ndev = ["pytest-xdist>=3", "Pytest.Randomly"]\n',
            '[tool.uv]\ndev-dependencies = ["pytest-xdist", "pytest-randomly"]\n',
        ):
            with (
                self.subTest(manifest=manifest),
                tempfile.TemporaryDirectory() as directory,
            ):
                fixture = self.fixture(directory, manifest)

                fixture.command("apply")

                self.assertEqual(fixture.staged().get(self.SANDBOX), "A")

    def test_a_destination_without_python_is_updated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.fixture(directory, None)

            fixture.command("apply")

            self.assertEqual(fixture.staged().get(self.SANDBOX), "A")


class ProofTests(unittest.TestCase):
    def test_copies_are_identical_and_the_rest_is_authored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/copy": OLD, "scripts/merged": OLD, "docs/local.md": OLD},
                {"scripts/copy": NEW, "scripts/merged": NEW},
                held={"scripts/merged": "destination edit\n"},
            )
            fixture.command("apply")
            write(fixture.destination, "scripts/merged", NEW + "hand merged\n")
            write(fixture.destination, "scripts/own", "ours\n")
            git("add", "-A", cwd=fixture.destination)

            result = fixture.command("proof")

            self.assertEqual(
                result["authored"],
                [".repo-template.json", "scripts/merged", "scripts/own"],
            )
            self.assertEqual(result["total"], 4)
            self.assertEqual(result["identical"], 1)

    def test_an_ignored_payload_path_is_proved_against_disk(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/keep": OLD, "scripts/local": OLD, "docs/edited": OLD},
                {"scripts/keep": NEW, "scripts/local": NEW, "docs/edited": NEW},
                ignore="scripts/local\ndocs/edited\n",
            )
            fixture.command("apply")
            (fixture.destination / "docs/edited").write_text("edited after\n")

            result = fixture.command("proof")

            self.assertEqual(result["authored"], [".repo-template.json", "docs/edited"])
            # scripts/keep, scripts/local, docs/edited, and the record.
            self.assertEqual(result["total"], 4)
            self.assertEqual(result["identical"], 2)

    def test_an_ignored_path_the_update_never_touched_is_not_proved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/keep": OLD, "docs/standing": OLD},
                {"scripts/keep": NEW},
                ignore="docs/standing\n",
            )
            fixture.command("apply")
            (fixture.destination / "docs/standing").write_text("local edit\n")

            result = fixture.command("proof")

            self.assertEqual(result["authored"], [".repo-template.json"])
            self.assertEqual(result["total"], 2)

    def test_a_deleted_path_is_not_compared(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/gone": OLD, "scripts/a": OLD},
                {"scripts/gone": None},
            )
            fixture.command("apply")

            result = fixture.command("proof")

            self.assertEqual(result["authored"], [".repo-template.json"])
            self.assertEqual(result["total"], 1)


class AdvanceTests(unittest.TestCase):
    def test_the_commit_is_rewritten_in_place_and_formatting_survives(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})
            record = fixture.destination / ".repo-template.json"
            before = record.read_text()

            result = fixture.command("advance")

            self.assertEqual(result["old_commit"], fixture.old_commit)
            self.assertEqual(result["new_commit"], fixture.target)
            self.assertEqual(
                record.read_text(), before.replace(fixture.old_commit, fixture.target)
            )
            self.assertEqual(fixture.staged(), {".repo-template.json": "M"})

    def test_a_target_ref_resolves_to_the_full_commit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})

            result = run("advance", *fixture.arguments(target="main"))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["new_commit"], fixture.target)

    def test_the_old_commit_in_another_field_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})
            record = fixture.destination / ".repo-template.json"
            manifest = json.loads(record.read_text())
            manifest["generation"]["overrides"] = [
                {"path": "scripts/a", "reason": f"kept since {fixture.old_commit}"}
            ]
            record.write_text(json.dumps(manifest, indent=4) + "\n")
            git("commit", "-q", "-am", "note", cwd=fixture.destination)

            result = fixture.command("advance")

            self.assertEqual(result["new_commit"], fixture.target)
            written = json.loads(record.read_text())
            self.assertEqual(written["template"]["commit"], fixture.target)
            self.assertIn(
                fixture.old_commit, written["generation"]["overrides"][0]["reason"]
            )

    def test_a_commit_pair_that_occurs_twice_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})
            record = fixture.destination / ".repo-template.json"
            manifest = json.loads(record.read_text())
            manifest["generation"]["twin"] = {"commit": fixture.old_commit}
            record.write_text(json.dumps(manifest, indent=4) + "\n")
            before = record.read_text()

            result = run("advance", *fixture.arguments())

            self.assertEqual(result.returncode, 2)
            self.assertIn("holds 2", result.stderr)
            self.assertEqual(record.read_text(), before)

    def test_a_missing_manifest_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"scripts/a": OLD}, {"scripts/a": NEW})
            shutil.rmtree(
                fixture.destination / ".repo-template.json", ignore_errors=True
            )
            (fixture.destination / ".repo-template.json").unlink()

            result = run("advance", *fixture.arguments())

            self.assertEqual(result.returncode, 2)
            self.assertIn("manifest does not exist", result.stderr)


CHECK_TABLE = "| lint | pass |\n| test | pass |\n"
PASS_ROW = (
    "rulesets           pass             an active branch ruleset on owner/destination"
)
SETTINGS_OUTPUT = PASS_ROW + "\n"


def headings(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("## ")]


class PrBodyTests(unittest.TestCase):
    """The body is rendered from records the flow writes beside the clone."""

    def sibling(self, fixture: Fixture, suffix: str) -> Path:
        return Path(f"{fixture.destination}{suffix}")

    def records(self, fixture: Fixture, *, skip: str = "") -> None:
        """Write the four records the way the flow would."""
        for name in ("apply", "proof"):
            result = run(name, *fixture.arguments())
            assert result.returncode == 0, result.stderr
            self.sibling(fixture, f".{name}.json").write_text(result.stdout)
        write(
            fixture.destination,
            ".github/PULL_REQUEST_TEMPLATE.md",
            (PAYLOAD / ".github/PULL_REQUEST_TEMPLATE.md").read_text(),
        )
        self.sibling(fixture, ".check.txt").write_text(CHECK_TABLE)
        self.sibling(fixture, ".settings.txt").write_text(SETTINGS_OUTPUT)
        if skip:
            self.sibling(fixture, skip).unlink()

    def render(self, fixture: Fixture) -> tuple[dict[str, Any], str]:
        result = fixture.command("pr-body")
        body = Path(str(result["path"])).read_text()
        return result, body

    def test_the_body_follows_the_templates_headings_and_the_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/copy": OLD, "scripts/other": OLD},
                {"scripts/copy": NEW, "scripts/other": NEW},
            )
            self.records(fixture)

            result, body = self.render(fixture)

            self.assertEqual(result["operation"], "update-pr-body")
            self.assertEqual(result["path"], f"{fixture.destination}.pr-body.md")
            self.assertEqual(result["slots"], [])
            template = fixture.destination / ".github/PULL_REQUEST_TEMPLATE.md"
            self.assertEqual(headings(body), headings(template.read_text()))
            self.assertIn(f"`{fixture.old_commit}` to `{fixture.target}`", body)
            self.assertIn(f"- {fixture.target[:7]}", body)
            self.assertIn("```\n" + CHECK_TABLE.rstrip() + "\n```", body)
            self.assertIn("```\n" + SETTINGS_OUTPUT.rstrip() + "\n```", body)
            self.assertIn("2/3 copied paths byte-identical to the payload", body)
            self.assertIn("authored: .repo-template.json", body)
            self.assertIn("None. Every delta path landed without a hand merge.", body)
            self.assertIn("**Door:** two-way: a revert restores everything", body)
            self.assertIn("- `scripts/copy`", body)
            self.assertIn("- `scripts/other`", body)

    def test_a_non_empty_left_turns_decisions_into_a_slot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/merged": OLD},
                {"scripts/merged": NEW},
                held={"scripts/merged": "destination edit\n"},
            )
            self.records(fixture)

            result, body = self.render(fixture)

            self.assertEqual(result["slots"], ["decisions"])
            self.assertIn("[[FILL: decisions]]", body)
            self.assertNotIn("None. Every delta path landed", body)

    def test_merged_paths_are_named_in_decisions_when_nothing_is_left(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/merged": LINES},
                {"scripts/merged": TEMPLATE_EDIT},
                held={"scripts/merged": DESTINATION_EDIT},
            )
            self.records(fixture)

            result, body = self.render(fixture)

            self.assertEqual(result["slots"], [])
            self.assertIn(
                f"- `scripts/merged`: clean three-way merge against the payload at "
                f"`{fixture.old_commit}`",
                body,
            )
            self.assertNotIn("None. Every delta path landed", body)

    def test_the_blast_radius_names_both_sides_of_a_move_and_no_override(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/old-name": OLD, "scripts/kept": OLD},
                {"scripts/kept": NEW},
                moves={"scripts/old-name": "scripts/new-name"},
                held={"scripts/kept": "destination edit\n"},
                overrides=[{"path": "scripts/kept", "reason": "ours"}],
            )
            self.records(fixture)

            _, body = self.render(fixture)

            radius = body[body.index("**Blast radius:**") :]
            self.assertIn("- `scripts/old-name`", radius)
            self.assertIn("- `scripts/new-name`", radius)
            self.assertNotIn("scripts/kept", radius)

    def test_the_blast_radius_names_a_pruned_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(
                directory,
                {"scripts/copy": OLD},
                {"scripts/copy": NEW},
                held={"apps/web/src/.gitkeep": "", "apps/web/src/main.py": OLD},
            )
            self.records(fixture)

            _, body = self.render(fixture)

            radius = body[body.index("**Blast radius:**") :]
            self.assertIn("- pruned: `apps/web/src/.gitkeep`", radius)

    def test_a_missing_record_fails_naming_it(self) -> None:
        for suffix in (".apply.json", ".proof.json", ".check.txt", ".settings.txt"):
            with (
                self.subTest(record=suffix),
                tempfile.TemporaryDirectory() as directory,
            ):
                fixture = Fixture(
                    directory, {"scripts/copy": OLD}, {"scripts/copy": NEW}
                )
                self.records(fixture, skip=suffix)

                result = run("pr-body", *fixture.arguments())

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    f"{fixture.destination}{suffix}", result.stderr + result.stdout
                )


CHECK_STUB = '#!/bin/sh\nprintf "%s\\n" "$CHECK_OUTPUT"\nexit "${CHECK_STATUS:-0}"\n'
SETTINGS_STUB = (
    '#!/bin/sh\nprintf "%s\\n" "$SETTINGS_OUTPUT"\nexit "${SETTINGS_STATUS:-0}"\n'
)
RUN_ENV = {
    **COMMIT_IDENTITY,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "CHECK_OUTPUT": CHECK_TABLE.rstrip(),
    "SETTINGS_OUTPUT": PASS_ROW,
}


def run_with(
    *arguments: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(MODULE_PATH), *arguments],
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, **(RUN_ENV if env is None else env)},
    )


def run_fixture(
    directory: str, copy: tuple[str, str] = (OLD, NEW), **options: Any
) -> Fixture:
    """A destination a `run` can finish: PR template, stub check and settings."""
    template = (PAYLOAD / ".github/PULL_REQUEST_TEMPLATE.md").read_text()
    fixture = Fixture(
        directory,
        {"scripts/copy": copy[0], ".github/PULL_REQUEST_TEMPLATE.md": template},
        {"scripts/copy": copy[1]},
        **options,
    )
    write(fixture.destination, "scripts/check", CHECK_STUB, executable=True)
    write(fixture.destination, "scripts/repo-settings", SETTINGS_STUB, executable=True)
    git("add", "-A", cwd=fixture.destination)
    git("commit", "-q", "-m", "stubs", cwd=fixture.destination)
    return fixture


def run_command(
    fixture: Fixture,
    *destinations: Path,
    env: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    result = run_with(
        "run",
        "--template-repo",
        str(fixture.template),
        "--target",
        fixture.target,
        "--destination",
        *map(str, destinations or (fixture.destination,)),
        "--generated-by",
        "claude-test",
        env=env,
    )
    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert parsed["operation"] == "update-run"
    return parsed["destinations"]


class RunTests(unittest.TestCase):
    """The mechanical steps over clones, one short result each."""

    def test_nothing_left_ends_committed_on_the_branch_and_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            destination = fixture.destination

            [entry] = run_command(fixture)

            self.assertEqual(
                entry,
                {
                    "destination": str(destination),
                    "status": "ready",
                    "detail": "",
                    "drift": [],
                    "settings_unavailable": [],
                },
            )
            branch = f"repo-builder/{fixture.target[:12]}"
            self.assertEqual(
                git_output("branch", "--show-current", cwd=destination), branch
            )
            self.assertEqual(
                git_output("log", "-1", "--format=%s", cwd=destination),
                f"chore(template): update to template {fixture.target[:12]}",
            )
            message = git_output("log", "-1", "--format=%B", cwd=destination)
            self.assertIn(
                f"Carries the template payload from\n{fixture.old_commit}\n"
                f"to {fixture.target}.",
                message,
            )
            self.assertLessEqual(max(map(len, message.splitlines())), 100)
            self.assertIn("Generated-By: claude-test", message)
            manifest = git_output("show", "HEAD:.repo-template.json", cwd=destination)
            self.assertIn(f'"commit": "{fixture.target}"', manifest)
            self.assertEqual((destination / "scripts/copy").read_text(), NEW)
            self.assertEqual(git_output("status", "--short", cwd=destination), "")
            body = Path(f"{destination}.pr-body.md").read_text()
            self.assertIn("```\n" + CHECK_TABLE.rstrip() + "\n```", body)
            for suffix in (".apply.json", ".proof.json", ".check.txt", ".settings.txt"):
                self.assertTrue(Path(f"{destination}{suffix}").is_file(), suffix)

    def test_a_destination_whose_modified_path_merges_cleanly_ends_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory, copy=(LINES, TEMPLATE_EDIT))
            destination = fixture.destination
            write(destination, "scripts/copy", DESTINATION_EDIT)
            git("commit", "-q", "-am", "destination edit", cwd=destination)

            [entry] = run_command(fixture)

            self.assertEqual(entry["status"], "ready")
            self.assertEqual((destination / "scripts/copy").read_text(), BOTH_EDITS)
            body = Path(f"{destination}.pr-body.md").read_text()
            self.assertNotIn("[[FILL:", body)
            self.assertIn("`scripts/copy`: clean three-way merge", body)

    def test_a_destination_already_at_the_target_ends_ready_without_decisions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            destination = fixture.destination
            write(destination, "scripts/copy", NEW)
            git("commit", "-q", "-am", "destination took the fix", cwd=destination)

            [entry] = run_command(fixture)

            self.assertEqual(entry["status"], "ready")
            proof = json.loads(Path(f"{destination}.proof.json").read_text())
            self.assertEqual(proof["authored"], [".repo-template.json"])
            body = Path(f"{destination}.pr-body.md").read_text()
            self.assertNotIn("[[FILL:", body)
            self.assertIn("None. Every delta path landed without a hand merge.", body)

    def test_paths_left_stop_the_destination_as_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            destination = fixture.destination
            write(destination, "scripts/copy", "edited\n")
            git("commit", "-q", "-am", "destination edit", cwd=destination)

            [entry] = run_command(fixture)

            self.assertEqual(entry["status"], "reconcile")
            self.assertEqual(entry["detail"], "scripts/copy")
            self.assertEqual(
                git_output("branch", "--show-current", cwd=destination), "main"
            )
            record = json.loads(Path(f"{destination}.apply.json").read_text())
            self.assertEqual(record["operation"], "update-apply")
            self.assertEqual(
                [left["path"] for left in record["left"]], ["scripts/copy"]
            )
            self.assertFalse(Path(f"{destination}.proof.json").exists())
            self.assertFalse(Path(f"{destination}.check.txt").exists())

    def test_a_failed_check_restores_the_manifest_and_names_the_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            destination = fixture.destination

            [entry] = run_command(fixture, env={**RUN_ENV, "CHECK_STATUS": "1"})

            self.assertEqual(entry["status"], "check-failed")
            self.assertEqual(entry["detail"], f"{destination}/tmp/check.log")
            staged = git_output("show", ":.repo-template.json", cwd=destination)
            self.assertIn(f'"commit": "{fixture.old_commit}"', staged)
            self.assertIn(
                f'"commit": "{fixture.old_commit}"',
                (destination / ".repo-template.json").read_text(),
            )
            self.assertEqual(
                git_output("branch", "--show-current", cwd=destination), "main"
            )
            self.assertEqual(
                git_output("rev-list", "--count", "HEAD", cwd=destination), "2"
            )
            self.assertTrue(Path(f"{destination}.check.txt").is_file())

    def test_settings_drift_is_reported_without_stopping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            off = "push-protection    FAIL             disabled on owner/destination"
            unread = "admin              unavailable      settings need admin to read"
            output = f"{PASS_ROW}\n{off}\n{unread}"

            [entry] = run_command(
                fixture,
                env={**RUN_ENV, "SETTINGS_OUTPUT": output, "SETTINGS_STATUS": "1"},
            )

            self.assertEqual(entry["status"], "ready")
            self.assertEqual(entry["drift"], [off])
            self.assertEqual(entry["settings_unavailable"], [unread])

    def test_a_settings_check_that_cannot_run_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            git("rm", "-q", "scripts/repo-settings", cwd=fixture.destination)
            git("commit", "-q", "-m", "no settings", cwd=fixture.destination)

            [entry] = run_command(fixture)

            self.assertEqual(entry["status"], "ready")
            self.assertEqual(entry["drift"], [])
            [reason] = entry["settings_unavailable"]
            self.assertIn("scripts/repo-settings", reason)
            record = Path(f"{fixture.destination}.settings.txt").read_text()
            self.assertTrue(record.startswith("settings unavailable "))

    def test_a_failed_settings_check_without_rows_is_recorded_as_a_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)

            [entry] = run_command(
                fixture,
                env={**RUN_ENV, "SETTINGS_OUTPUT": "no token", "SETTINGS_STATUS": "1"},
            )

            self.assertEqual(entry["settings_unavailable"], ["no token"])
            record = Path(f"{fixture.destination}.settings.txt").read_text()
            self.assertIn("settings unavailable no token\n", record)

    def test_a_check_that_cannot_run_restores_the_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            destination = fixture.destination
            (destination / "scripts/check").chmod(0o644)
            git("commit", "-q", "-am", "not executable", cwd=destination)

            [entry] = run_command(fixture)

            self.assertEqual(entry["status"], "stopped")
            self.assertIn("scripts/check", entry["detail"])
            staged = git_output("show", ":.repo-template.json", cwd=destination)
            self.assertIn(f'"commit": "{fixture.old_commit}"', staged)

    def test_one_destination_stopping_does_not_stop_the_others(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            missing = Path(directory) / "missing"

            entries = run_command(fixture, missing, fixture.destination)

            self.assertEqual(
                [entry["status"] for entry in entries], ["stopped", "ready"]
            )
            self.assertIn(str(missing), entries[0]["detail"])

    def test_a_refused_commit_stops_with_the_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            hook = fixture.destination / ".git/hooks/commit-msg"
            hook.write_text("#!/bin/sh\necho refused by test hook >&2\nexit 1\n")
            hook.chmod(0o755)

            [entry] = run_command(fixture)

            self.assertEqual(entry["status"], "stopped")
            self.assertIn("refused by test hook", entry["detail"])


class PublishTests(unittest.TestCase):
    """Pushing and opening the pull request, after the parent's remote gate."""

    def ready(self, directory: str) -> tuple[Fixture, Path]:
        fixture = run_fixture(directory)
        run_command(fixture)
        destination = fixture.destination
        origin = Path(directory) / "origin.git"
        git("init", "-q", "--bare", "-b", "main", str(origin))
        git("remote", "set-url", "origin", str(origin), cwd=destination)
        git("push", "-q", "origin", "main", cwd=destination)
        git("remote", "set-head", "origin", "main", cwd=destination)
        return fixture, origin

    def publish(
        self, directory: str, *destinations: Path, open_pull_request: str = ""
    ) -> list[dict[str, Any]]:
        gh = Path(directory) / "gh"
        gh.mkdir()
        env = stub_gh(
            str(gh),
            [
                {
                    "args": ["pr", "create"],
                    "stdout": "https://github.com/owner/destination/pull/7\n",
                },
                {"args": ["pr", "list"], "stdout": open_pull_request},
            ],
        )
        result = run_with("publish", "--destination", *map(str, destinations), env=env)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)["destinations"]

    def test_it_pushes_the_branch_and_opens_the_pull_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, origin = self.ready(directory)
            destination = fixture.destination

            [entry] = self.publish(directory, destination)

            branch = f"repo-builder/{fixture.target[:12]}"
            self.assertEqual(entry["status"], "published")
            self.assertEqual(
                entry["detail"], "https://github.com/owner/destination/pull/7"
            )
            self.assertEqual(
                git_output("rev-parse", branch, cwd=origin),
                git_output("rev-parse", "HEAD", cwd=destination),
            )
            self.assertEqual(
                gh_calls(str(Path(directory) / "gh")),
                [
                    [
                        "pr",
                        "create",
                        "--base",
                        "main",
                        "--head",
                        branch,
                        "--title",
                        f"chore(template): update to template {fixture.target[:12]}",
                        "--body-file",
                        f"{destination}.pr-body.md",
                    ]
                ],
            )

    def test_a_branch_an_earlier_run_published_keeps_its_pull_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, origin = self.ready(directory)
            destination = fixture.destination
            branch = f"repo-builder/{fixture.target[:12]}"
            git("push", "-q", "origin", branch, cwd=destination)
            earlier = git_output("rev-parse", branch, cwd=origin)
            git(
                "commit",
                "-q",
                "--amend",
                "--no-edit",
                "--no-verify",
                "--date=2001-01-01T00:00:00",
                cwd=destination,
            )
            self.assertNotEqual(
                git_output("rev-parse", "HEAD", cwd=destination), earlier
            )

            [entry] = self.publish(
                directory,
                destination,
                open_pull_request="https://github.com/owner/destination/pull/5\n",
            )

            self.assertEqual(entry["status"], "published")
            self.assertEqual(
                entry["detail"], "https://github.com/owner/destination/pull/5"
            )
            self.assertEqual(git_output("rev-parse", branch, cwd=origin), earlier)
            self.assertEqual(
                [call[:2] for call in gh_calls(str(Path(directory) / "gh"))],
                [["pr", "list"]],
            )

    def test_another_commit_on_origin_with_no_pull_request_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, origin = self.ready(directory)
            destination = fixture.destination
            branch = f"repo-builder/{fixture.target[:12]}"
            git("push", "-q", "origin", branch, cwd=destination)
            earlier = git_output("rev-parse", branch, cwd=origin)
            git(
                "commit",
                "-q",
                "--amend",
                "--no-edit",
                "--no-verify",
                "--date=2001-01-01T00:00:00",
                cwd=destination,
            )

            [entry] = self.publish(directory, destination)

            self.assertEqual(entry["status"], "refused")
            self.assertIn("no open pull request", entry["detail"])
            self.assertEqual(git_output("rev-parse", branch, cwd=origin), earlier)
            self.assertEqual(
                [call[:2] for call in gh_calls(str(Path(directory) / "gh"))],
                [["pr", "list"]],
            )

    def test_a_pushed_branch_with_no_pull_request_gets_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            destination = fixture.destination
            branch = f"repo-builder/{fixture.target[:12]}"
            git("push", "-q", "origin", branch, cwd=destination)

            [entry] = self.publish(directory, destination)

            self.assertEqual(entry["status"], "published")
            self.assertEqual(
                entry["detail"], "https://github.com/owner/destination/pull/7"
            )
            self.assertEqual(
                [call[:2] for call in gh_calls(str(Path(directory) / "gh"))],
                [["pr", "list"], ["pr", "create"]],
            )

    def test_a_destination_off_a_repo_builder_branch_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, origin = self.ready(directory)
            git("switch", "-q", "main", cwd=fixture.destination)

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry["status"], "refused")
            self.assertIn("repo-builder/", entry["detail"])
            self.assertEqual(git_output("branch", "--list", cwd=origin), "* main")

    def test_a_branch_with_nothing_to_publish_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, origin = self.ready(directory)
            git("push", "-q", "origin", "HEAD:main", cwd=fixture.destination)

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry["status"], "refused")
            self.assertIn("nothing ahead of origin/main", entry["detail"])
            self.assertEqual(git_output("branch", "--list", cwd=origin), "* main")

    def test_a_body_with_an_open_slot_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, origin = self.ready(directory)
            body = Path(f"{fixture.destination}.pr-body.md")
            body.write_text(body.read_text() + "[[FILL: decisions]]\n")

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry["status"], "refused")
            self.assertIn("[[FILL:", entry["detail"])
            self.assertEqual(git_output("branch", "--list", cwd=origin), "* main")

    def test_it_records_each_result_beside_the_clone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            git("switch", "-q", "main", cwd=fixture.destination)

            self.publish(directory, fixture.destination)

            record = json.loads(Path(f"{fixture.destination}.publish.json").read_text())
            self.assertEqual(record["status"], "refused")
            self.assertIn("repo-builder/", record["detail"])

    def test_a_published_record_is_kept_on_a_second_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            record = Path(f"{fixture.destination}.publish.json")
            published = {
                "destination": str(fixture.destination),
                "status": "published",
                "detail": "https://github.com/owner/destination/pull/7",
            }
            record.write_text(json.dumps(published))

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry, published)
            self.assertEqual(json.loads(record.read_text()), published)
            self.assertEqual(gh_calls(str(Path(directory) / "gh")), [])

    def schedules_stub(self, destination: Path, table: str, status: int = 0) -> Path:
        """A stand-in `scripts/schedules` printing `table`, logging each call."""
        log = Path(f"{destination}.schedules-calls")
        script = destination / "scripts/schedules"
        script.parent.mkdir(exist_ok=True)
        script.write_text(
            "#!/bin/sh\n"
            f'echo "$PWD $*" >> "{log}"\n'
            f"cat <<'TABLE'\n{table}TABLE\n"
            f"exit {status}\n"
        )
        script.chmod(0o755)
        return log

    def test_a_published_destination_registers_its_schedules(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            destination = fixture.destination
            log = self.schedules_stub(
                destination,
                "repo-settings      pass             created owner/destination:repo-settings\n",
            )

            [entry] = self.publish(directory, destination)

            self.assertEqual(entry["status"], "published")
            self.assertEqual(log.read_text(), f"{destination} apply\n")
            self.assertEqual(
                entry["schedules"],
                ["repo-settings: pass (created owner/destination:repo-settings)"],
            )
            record = json.loads(Path(f"{destination}.publish.json").read_text())
            self.assertEqual(record["schedules"], entry["schedules"])

    def test_a_host_without_orca_still_publishes_and_reports_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            self.schedules_stub(
                fixture.destination,
                "orca               unavailable      the Orca CLI is not installed\n",
                status=1,
            )

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry["status"], "published")
            self.assertEqual(
                entry["schedules"],
                ["orca: unavailable (the Orca CLI is not installed)"],
            )

    def test_a_schedules_command_that_prints_no_row_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            self.schedules_stub(fixture.destination, "broke early\n", status=1)

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry["status"], "published")
            self.assertEqual(entry["schedules"], ["unavailable (broke early)"])

    def test_a_destination_without_the_command_has_nothing_to_register(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(
                entry["schedules"],
                ["not-applicable (the destination has no scripts/schedules)"],
            )

    def test_a_refused_destination_registers_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            log = self.schedules_stub(fixture.destination, "x pass y\n")
            git("switch", "-q", "main", cwd=fixture.destination)

            [entry] = self.publish(directory, fixture.destination)

            self.assertEqual(entry["status"], "refused")
            self.assertNotIn("schedules", entry)
            self.assertFalse(log.exists())


class VerifyTests(unittest.TestCase):
    """Reading the checks and the pull request back after publish."""

    ready = PublishTests.ready
    publish = PublishTests.publish
    URL = "https://github.com/owner/destination/pull/7"

    def verify(
        self, directory: str, view: dict[str, Any], *destinations: Path
    ) -> list[dict[str, Any]]:
        gh = Path(directory) / "gh-verify"
        gh.mkdir()
        env = stub_gh(
            str(gh),
            [
                {"args": ["pr", "checks"], "status": 1, "stdout": "ignored\n"},
                {"args": ["pr", "view"], "stdout": json.dumps(view)},
            ],
        )
        result = run_with("verify", "--destination", *map(str, destinations), env=env)
        assert result.returncode == 0, result.stderr
        self.calls = gh_calls(str(gh))
        return json.loads(result.stdout)["destinations"]

    def test_it_reads_the_checks_and_the_template_commit_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            destination = fixture.destination
            self.publish(directory, destination)
            head = git_output("rev-parse", "HEAD", cwd=destination)
            view = {
                "number": 7,
                "url": self.URL,
                "baseRefName": "main",
                "headRefName": f"repo-builder/{fixture.target[:12]}",
                "headRefOid": head,
                "changedFiles": 2,
                "statusCheckRollup": [
                    {"conclusion": "SUCCESS", "status": "COMPLETED"},
                    {"conclusion": "SUCCESS", "status": "COMPLETED"},
                    {"conclusion": "FAILURE", "status": "COMPLETED"},
                    {"conclusion": "", "status": "IN_PROGRESS"},
                    {"__typename": "StatusContext", "state": "PENDING"},
                ],
            }

            [entry] = self.verify(directory, view, destination)

            expected = {
                "destination": str(destination),
                "status": "verified",
                "pull_request": self.URL,
                "base": "main",
                "head": f"repo-builder/{fixture.target[:12]}",
                "files": 2,
                "template_commit": fixture.target,
                "checks": {
                    "SUCCESS": 2,
                    "FAILURE": 1,
                    "IN_PROGRESS": 1,
                    "PENDING": 1,
                },
            }
            self.assertEqual(entry, expected)
            record = json.loads(Path(f"{destination}.verify.json").read_text())
            self.assertEqual(
                {k: v for k, v in record.items() if k in expected}, expected
            )
            self.assertEqual(
                [call[:3] for call in self.calls],
                [["pr", "checks", self.URL], ["pr", "view", self.URL]],
            )
            self.assertIn("--watch", self.calls[0])

    def test_an_unpublished_destination_is_reported_and_the_rest_still_run(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture, _ = self.ready(directory)
            destination = fixture.destination
            Path(f"{destination}.publish.json").write_text(
                json.dumps({"status": "refused", "detail": "nothing ahead"})
            )
            other = Path(directory) / "never-published"

            entries = self.verify(directory, {}, other, destination)

            self.assertEqual(
                [(e["destination"], e["status"]) for e in entries],
                [(str(other), "not-published"), (str(destination), "not-published")],
            )
            self.assertIn("nothing ahead", entries[1]["detail"])
            self.assertEqual(self.calls, [])


class ReportTests(unittest.TestCase):
    """The several-destinations Final report, rendered from six records each."""

    URL = "https://github.com/owner/{}/pull/7"
    ROWS = (
        "rulesets           pass             an active branch ruleset\n"
        "secret-scanning    FAIL             disabled\n"
        "code-scanning      unavailable      needs administration\n"
    )

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = Fixture(
            self.directory.name, {"scripts/a": OLD}, {"scripts/a": NEW}
        )
        self.names = ("alpha", "beta")

    def destination(self, name: str) -> Path:
        return Path(self.directory.name) / "clones" / name

    def records(self, name: str, **changes: Any) -> None:
        """Write the six records one clone leaves, `changes` overriding a record."""
        destination = self.destination(name)
        destination.parent.mkdir(exist_ok=True)
        apply = {
            "template": {
                "recorded_commit": self.fixture.old_commit,
                "target_commit": self.fixture.target,
                "subtree": SUBTREE,
            },
            "destination": {"repository": f"owner/{name}"},
            "applied_paths": {
                "write": ["scripts/shared", f"scripts/only-{name}"],
                "already-current": ["scripts/current"] if name == "beta" else [],
            },
            "removed": [{"path": "scripts/old", "action": "delete"}],
            "pruned": ["apps/web/src/.gitkeep"],
            "left": [],
            "overridden": [],
        }
        records: dict[str, Any] = {
            "apply": apply,
            "proof": {
                "identical": 4,
                "total": 5,
                "authored": [".repo-template.json"],
            },
            "check": CHECK_TABLE,
            "settings": PASS_ROW + "\n",
            "publish": {"status": "published", "detail": self.URL.format(name)},
            "verify": {
                "status": "verified",
                "pull_request": self.URL.format(name),
                "files": 3,
                "template_commit": self.fixture.target,
                "checks": {"SUCCESS": 3},
            },
        } | changes
        suffixes = {
            "apply": ".apply.json",
            "proof": ".proof.json",
            "check": ".check.txt",
            "settings": ".settings.txt",
            "publish": ".publish.json",
            "verify": ".verify.json",
        }
        for key, suffix in suffixes.items():
            content = records[key]
            Path(f"{destination}{suffix}").write_text(
                content if isinstance(content, str) else json.dumps(content)
            )

    def report(self) -> tuple[dict[str, Any], str]:
        result = run(
            "report",
            "--template-repo",
            str(self.fixture.template),
            "--target",
            self.fixture.target,
            "--destination",
            *[str(self.destination(name)) for name in self.names],
        )
        assert result.returncode == 0, result.stderr
        written = json.loads(result.stdout)
        return written, Path(written["path"]).read_text()

    def test_it_renders_a_row_per_destination_and_the_shared_sections(self) -> None:
        for name in self.names:
            self.records(name)

        written, report = self.report()

        self.assertEqual(written["operation"], "update-report")
        self.assertEqual(
            written["path"], str(self.destination("alpha").parent / "report.md")
        )
        self.assertEqual(written["slots"], [])
        for line in (
            "- Status: finished",
            "- Operation: update",
            f"- Template: `{self.fixture.old_commit}` -> `{self.fixture.target}`",
            "- Destinations: 2",
            "| owner/alpha | https://github.com/owner/alpha/pull/7 | 3 | pass | SUCCESS 3 |",
            "| owner/beta | https://github.com/owner/beta/pull/7 | 3 | pass | SUCCESS 3 |",
            (
                "- Applied: `scripts/shared` (all); `scripts/only-alpha` (owner/alpha); "
                "`scripts/only-beta` (owner/beta)"
            ),
            "- Already current: `scripts/current` (owner/beta)",
            "- Preserved/Merged/Conflicted: none",
            (
                "- Renamed/deleted: delete `scripts/old` (all); "
                "prune `apps/web/src/.gitkeep` (all)"
            ),
            "- Overridden: none",
            "- Authored surface: `.repo-template.json` (all)",
            "- Drift: none found",
            "- `scripts/check`: pass on 2/2 destinations",
            "- Copied paths byte-identical to their source: 8/10",
            "- Template commit on each head equals the target: 2/2",
            "- Code review: skipped, as Reviewing the pull request directs",
            (
                "- Left for the operator: "
                f"{self.destination('alpha')}: carries an open pull request"
            ),
            "Review and merge the 2 pull requests.",
        ):
            self.assertIn(line, report.splitlines())

    def test_a_missing_record_fails_naming_it(self) -> None:
        for name in self.names:
            self.records(name)
        missing = Path(f"{self.destination('beta')}.verify.json")
        missing.unlink()

        result = run(
            "report",
            "--template-repo",
            str(self.fixture.template),
            "--target",
            self.fixture.target,
            "--destination",
            *[str(self.destination(name)) for name in self.names],
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"missing record {missing}", result.stderr)

    def test_a_failing_destination_is_shown_and_leaves_slots(self) -> None:
        self.records("alpha")
        self.records(
            "beta",
            check="| lint | FAIL |\n| test | pass |\n",
            settings=self.ROWS,
            verify={
                "status": "verified",
                "pull_request": self.URL.format("beta"),
                "files": 5,
                "template_commit": self.fixture.old_commit,
                "checks": {"SUCCESS": 2, "FAILURE": 1},
            },
        )

        written, report = self.report()

        lines = report.splitlines()
        self.assertEqual(written["slots"], ["status", "pending-action"])
        self.assertIn("- Status: [[FILL: status]]", lines)
        self.assertIn(
            "| owner/beta | https://github.com/owner/beta/pull/7 | 5 | FAIL "
            "| FAILURE 1, SUCCESS 2 |",
            lines,
        )
        self.assertIn(
            "- Drift: owner/beta: secret-scanning    FAIL             disabled", lines
        )
        self.assertIn(
            "- Unavailable: owner/beta: code-scanning      unavailable      "
            "needs administration",
            lines,
        )
        self.assertIn("- `scripts/check`: pass on 1/2 destinations", lines)
        self.assertIn("- Template commit on each head equals the target: 1/2", lines)
        self.assertIn("[[FILL: pending-action]]", lines)

    def test_it_reports_the_schedules_each_publish_registered(self) -> None:
        self.records(
            "alpha",
            publish={
                "status": "published",
                "detail": "https://github.com/owner/alpha/pull/7",
                "schedules": [
                    "repo-settings: pass (updated owner/alpha:repo-settings: prompt)"
                ],
            },
        )
        self.records(
            "beta",
            publish={"status": "refused", "detail": "nothing ahead"},
            verify={"status": "not-published", "detail": "nothing ahead"},
        )

        _, report = self.report()

        lines = report.splitlines()
        section = lines[lines.index("### Schedules") + 1 :]
        self.assertEqual(
            section[:2],
            [
                (
                    "- owner/alpha: repo-settings: pass "
                    "(updated owner/alpha:repo-settings: prompt)"
                ),
                "- owner/beta: not reached (no pull request published)",
            ],
        )

    def test_an_unpublished_destination_leaves_a_cleanup_slot(self) -> None:
        self.records("alpha")
        self.records(
            "beta",
            publish={"status": "refused", "detail": "nothing ahead"},
            verify={"status": "not-published", "detail": "nothing ahead"},
        )

        written, report = self.report()

        self.assertEqual(
            written["slots"], ["cleanup owner/beta", "status", "pending-action"]
        )
        lines = report.splitlines()
        self.assertIn("- [[FILL: cleanup owner/beta]]", lines)
        self.assertNotIn(
            f"- Left for the operator: {self.destination('beta')}: "
            "carries an open pull request",
            lines,
        )

    def test_a_pull_request_with_no_checks_is_not_finished(self) -> None:
        self.records("alpha")
        self.records(
            "beta",
            verify={
                "status": "verified",
                "pull_request": self.URL.format("beta"),
                "files": 3,
                "template_commit": self.fixture.target,
                "checks": {},
            },
        )

        written, _ = self.report()

        self.assertEqual(written["slots"], ["status", "pending-action"])

    def test_a_left_path_makes_the_hand_reconciled_lines_a_slot(self) -> None:
        self.records("alpha")
        self.records(
            "beta",
            apply={
                "template": {
                    "recorded_commit": self.fixture.old_commit,
                    "target_commit": self.fixture.target,
                    "subtree": SUBTREE,
                },
                "destination": {"repository": "owner/beta"},
                "applied_paths": {},
                "removed": [
                    {"path": "scripts/new", "action": "move", "old_path": "scripts/was"}
                ],
                "pruned": [],
                "left": [{"path": "scripts/x", "reason": "modified"}],
                "overridden": [{"path": "scripts/kept", "reason": "ours"}],
            },
        )

        written, report = self.report()

        lines = report.splitlines()
        self.assertEqual(written["slots"], ["preserved-merged-conflicted"])
        self.assertIn(
            "- Preserved/Merged/Conflicted: [[FILL: preserved-merged-conflicted]]",
            lines,
        )
        self.assertIn(
            "- Renamed/deleted: delete `scripts/old` (owner/alpha); "
            "prune `apps/web/src/.gitkeep` (owner/alpha); "
            "move `scripts/was` -> `scripts/new` (owner/beta)",
            lines,
        )
        self.assertIn("- Overridden: `scripts/kept`: ours (owner/beta)", lines)

    def test_merged_paths_are_aggregated_when_nothing_is_left(self) -> None:
        self.records("alpha")
        self.records("beta")
        for name, merged in (
            ("alpha", ["AGENTS.md"]),
            ("beta", ["AGENTS.md", "scripts/a"]),
        ):
            record = Path(f"{self.destination(name)}.apply.json")
            apply = json.loads(record.read_text())
            apply["applied_paths"]["merge"] = merged
            record.write_text(json.dumps(apply))

        written, report = self.report()

        self.assertEqual(written["slots"], [])
        self.assertIn(
            "- Preserved/Merged/Conflicted: merged `AGENTS.md` (all); "
            "`scripts/a` (owner/beta)",
            report.splitlines(),
        )


class EligibleTests(unittest.TestCase):
    """Listing the owner's repositories and judging each recorded commit."""

    def stubbed(
        self, directory: str, commits: Mapping[str, str | None]
    ) -> tuple[dict[str, str], str]:
        """A host listing `commits`, a repository's recorded commit or no record."""
        responses: list[dict[str, Any]] = [
            {
                "args": ["repo", "list", "owner"],
                "stdout": json.dumps(
                    [{"nameWithOwner": f"owner/{name}"} for name in commits]
                ),
            },
            {"args": ["repo", "clone"]},
        ]
        for name, commit in commits.items():
            args = ["api", f"repos/owner/{name}/contents/.repo-template.json"]
            if commit is None:
                responses.append(
                    {"args": args, "status": 1, "stderr": "Not Found (HTTP 404)"}
                )
                continue
            record = json.dumps({"template": {"commit": commit}}).encode()
            content = base64.encodebytes(record).decode()
            responses.append({"args": args, "stdout": json.dumps({"content": content})})
        gh = Path(directory) / "gh"
        gh.mkdir()
        return stub_gh(str(gh), responses), str(gh)

    def eligible(
        self, fixture: Fixture, env: dict[str, str], *extra: str
    ) -> subprocess.CompletedProcess[str]:
        return run_with(
            "eligible",
            "--owner",
            "owner",
            "--template-repo",
            str(fixture.template),
            "--target",
            fixture.target,
            *extra,
            env=env,
        )

    def sibling(self, fixture: Fixture) -> str:
        git("switch", "-q", "-c", "side", fixture.old_commit, cwd=fixture.template)
        write(fixture.template, "side.txt", "side\n")
        git("add", "-A", cwd=fixture.template)
        git("commit", "-q", "-m", "side", cwd=fixture.template)
        side = git_output("rev-parse", "HEAD", cwd=fixture.template)
        git("switch", "-q", "main", cwd=fixture.template)
        return side

    def test_each_recorded_commit_gets_a_verdict_and_a_missing_record_is_omitted(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"a": OLD}, {"a": NEW})
            commits = {
                "behind": fixture.old_commit,
                "same": fixture.target,
                "side": self.sibling(fixture),
                "unknown": "0123456789abcdef0123456789abcdef01234567",
                "bare": None,
            }
            env, _ = self.stubbed(directory, commits)

            result = self.eligible(fixture, env)

            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output["operation"], "update-eligible")
            self.assertEqual(
                output["repositories"],
                [
                    {
                        "repository": "owner/behind",
                        "commit": fixture.old_commit,
                        "verdict": "eligible",
                    },
                    {
                        "repository": "owner/same",
                        "commit": fixture.target,
                        "verdict": "current",
                    },
                    {
                        "repository": "owner/side",
                        "commit": commits["side"],
                        "verdict": "not-ancestor",
                    },
                    {
                        "repository": "owner/unknown",
                        "commit": commits["unknown"],
                        "verdict": "not-ancestor",
                    },
                ],
            )

    def test_clone_fetches_only_eligible_repositories_after_an_empty_pytest_ini(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"a": OLD}, {"a": NEW})
            commits = {
                "behind": fixture.old_commit,
                "have": fixture.old_commit,
                "same": fixture.target,
            }
            env, gh = self.stubbed(directory, commits)
            clones = Path(directory) / "update"
            (clones / "have").mkdir(parents=True)

            result = self.eligible(fixture, env, "--clone", str(clones))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((clones / "pytest.ini").read_text(), "")
            by_name = {
                entry["repository"]: entry
                for entry in json.loads(result.stdout)["repositories"]
            }
            self.assertEqual(by_name["owner/behind"]["cloned"], str(clones / "behind"))
            self.assertNotIn("cloned", by_name["owner/have"])
            self.assertNotIn("cloned", by_name["owner/same"])
            self.assertEqual(
                [call for call in gh_calls(gh) if call[:2] == ["repo", "clone"]],
                [["repo", "clone", "owner/behind", str(clones / "behind")]],
            )

    def test_a_record_that_cannot_be_read_fails_rather_than_omitting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Fixture(directory, {"a": OLD}, {"a": NEW})
            env, _ = self.stubbed(directory, {"limited": fixture.old_commit})
            stubbed = json.loads(env["GH_STUB_RESPONSES"])
            stubbed[-1] = {
                "args": stubbed[-1]["args"],
                "status": 1,
                "stderr": "API rate limit exceeded (HTTP 403)",
            }
            env["GH_STUB_RESPONSES"] = json.dumps(stubbed)

            result = self.eligible(fixture, env)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("rate limit", result.stderr)


SCHEDULE = "template-update"
ISSUE_TITLE = "Template update needs a hand"
DRIFT_ROW = (
    "auto-merge         FAIL             allow_auto_merge is true on "
    "owner/destination; turn it off with: "
    "gh api -X PATCH repos/owner/destination -F allow_auto_merge=false"
)
ROOT = Path(__file__).parents[5]


def scheduled_run(fixture: Fixture, **env: str) -> dict[str, Any]:
    """`run --schedule` over the fixture's destination, as the weekly job runs it."""
    result = run_with(
        "run",
        "--template-repo",
        str(fixture.template),
        "--target",
        fixture.target,
        "--destination",
        str(fixture.destination),
        "--generated-by",
        "claude-test",
        "--schedule",
        SCHEDULE,
        env={**RUN_ENV, **env},
    )
    assert result.returncode == 0, result.stderr
    [entry] = json.loads(result.stdout)["destinations"]
    return entry


def with_origin(directory: str, repository: Path) -> Path:
    """Point `repository` at a bare origin holding its `main`."""
    origin = Path(directory) / f"{repository.name}-origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    remotes = git_output("remote", cwd=repository).split()
    verb = ["set-url"] if "origin" in remotes else ["add"]
    git("remote", *verb, "origin", str(origin), cwd=repository)
    git("push", "-q", "origin", "main", cwd=repository)
    git("remote", "set-head", "origin", "main", cwd=repository)
    return origin


class ScheduledRunTests(unittest.TestCase):
    """What `run --schedule` adds for a run nobody is watching."""

    def test_the_body_names_the_schedule_and_the_review_still_to_come(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)

            entry = scheduled_run(fixture)

            self.assertEqual(entry["status"], "ready")
            body = Path(f"{fixture.destination}.pr-body.md").read_text()
            self.assertIn(f"Opened by the scheduled run `{SCHEDULE}`.", body)
            self.assertNotIn("Code review skipped", body)
            self.assertNotIn("[[FILL:", body)

    def test_an_attended_run_keeps_its_body(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)

            run_command(fixture)

            body = Path(f"{fixture.destination}.pr-body.md").read_text()
            self.assertNotIn("scheduled run", body)
            self.assertIn("Code review skipped", body)

    def test_each_destination_keeps_a_record_of_how_its_run_ended(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            write(fixture.destination, "scripts/copy", "edited\n")
            git("commit", "-q", "-am", "destination edit", cwd=fixture.destination)

            entry = scheduled_run(fixture)

            record = json.loads(Path(f"{fixture.destination}.run.json").read_text())
            self.assertEqual(record["status"], "reconcile")
            self.assertEqual(record["detail"], entry["detail"])
            self.assertEqual(record["target"], fixture.target)
            self.assertEqual(record["schedule"], SCHEDULE)

    def test_an_attended_run_records_no_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)

            run_command(fixture)

            record = json.loads(Path(f"{fixture.destination}.run.json").read_text())
            self.assertEqual(record["status"], "ready")
            self.assertIsNone(record["schedule"])


class IssueTests(unittest.TestCase):
    """One issue per destination a scheduled run could not finish."""

    def issue(
        self,
        directory: str,
        fixture: Fixture,
        open_issues: list[dict[str, Any]] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        gh = Path(directory) / "gh-issue"
        gh.mkdir()
        env = stub_gh(
            str(gh),
            [
                {"args": ["issue", "list"], "stdout": json.dumps(open_issues or [])},
                {
                    "args": ["issue", "create"],
                    "stdout": "https://github.com/owner/destination/issues/9\n",
                },
                {"args": ["issue", "edit"]},
                {"args": ["issue", "close"]},
            ],
        )
        result = run_with("issue", "--destination", str(fixture.destination), env=env)
        return result, gh_calls(str(gh))

    def entry(self, result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["operation"], "update-issue")
        [entry] = output["destinations"]
        return entry

    def stopped(self, directory: str, **options: Any) -> Fixture:
        fixture = run_fixture(directory, **options)
        write(fixture.destination, "scripts/copy", "edited\n")
        git("commit", "-q", "-am", "destination edit", cwd=fixture.destination)
        self.assertEqual(scheduled_run(fixture)["status"], "reconcile")
        return fixture

    def published(self, directory: str, **env: str) -> Fixture:
        fixture = run_fixture(directory)
        self.assertEqual(scheduled_run(fixture, **env)["status"], "ready")
        with_origin(directory, fixture.destination)
        gh = Path(directory) / "gh-publish"
        gh.mkdir()
        opened = stub_gh(
            str(gh),
            [
                {
                    "args": ["pr", "create"],
                    "stdout": "https://github.com/owner/destination/pull/7\n",
                }
            ],
        )
        result = run_with(
            "publish", "--destination", str(fixture.destination), env=opened
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return fixture

    def body_of(self, call: list[str]) -> str:
        return call[call.index("--body") + 1]

    def test_a_stopped_destination_gets_one_issue_and_no_pull_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.stopped(directory)

            result, calls = self.issue(directory, fixture)

            entry = self.entry(result)
            self.assertEqual(entry["status"], "opened")
            self.assertEqual(
                entry["detail"], "https://github.com/owner/destination/issues/9"
            )
            self.assertEqual(
                [call[:2] for call in calls],
                [["issue", "list"]] * 1 + [["issue", "create"]],
            )
            create = calls[1]
            self.assertEqual(create[create.index("--title") + 1], ISSUE_TITLE)
            self.assertEqual(create[create.index("--label") + 1], "needs-triage")
            body = self.body_of(create)
            self.assertIn("`reconcile`", body)
            self.assertIn("scripts/copy", body)
            self.assertIn(fixture.target[:12], body)
            self.assertIn(f"scheduled run `{SCHEDULE}`", body)
            self.assertIn("No pull request was opened", body)
            record = json.loads(Path(f"{fixture.destination}.issue.json").read_text())
            self.assertEqual(record["status"], "opened")

    def test_a_repeat_run_rewrites_the_open_issue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.stopped(directory)
            listed = [
                {"number": 3, "title": f"{ISSUE_TITLE} again"},
                {"number": 4, "title": ISSUE_TITLE},
            ]

            result, calls = self.issue(directory, fixture, listed)

            self.assertEqual(self.entry(result)["status"], "rewritten")
            self.assertEqual([call[:3] for call in calls[1:]], [["issue", "edit", "4"]])
            self.assertIn("`reconcile`", self.body_of(calls[1]))

    def test_the_issue_takes_the_destinations_own_triage_label(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.stopped(
                directory, features={"triage_labels": {"needs-triage": "triage"}}
            )

            result, calls = self.issue(directory, fixture)

            self.assertEqual(self.entry(result)["status"], "opened")
            self.assertEqual(calls[1][calls[1].index("--label") + 1], "triage")

    def test_drift_beside_a_published_pull_request_is_listed_with_its_command(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.published(
                directory, SETTINGS_OUTPUT=DRIFT_ROW, SETTINGS_STATUS="1"
            )

            result, calls = self.issue(directory, fixture)

            self.assertEqual(self.entry(result)["status"], "opened")
            body = self.body_of(calls[1])
            self.assertIn(
                "gh api -X PATCH repos/owner/destination -F allow_auto_merge=false",
                body,
            )
            self.assertIn("https://github.com/owner/destination/pull/7", body)
            self.assertNotIn("No pull request was opened", body)

    def test_a_published_destination_with_no_drift_closes_its_issue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.published(directory)

            result, calls = self.issue(
                directory, fixture, [{"number": 4, "title": ISSUE_TITLE}]
            )

            self.assertEqual(self.entry(result)["status"], "closed")
            self.assertEqual(
                [call[:3] for call in calls[1:]], [["issue", "close", "4"]]
            )

    def test_a_published_destination_with_no_issue_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.published(directory)

            result, calls = self.issue(directory, fixture)

            self.assertEqual(self.entry(result)["status"], "none")
            self.assertEqual([call[:2] for call in calls], [["issue", "list"]])

    def test_a_ready_destination_never_published_gets_the_issue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)
            self.assertEqual(scheduled_run(fixture)["status"], "ready")

            result, calls = self.issue(directory, fixture)

            self.assertEqual(self.entry(result)["status"], "opened")
            self.assertIn("No pull request was opened", self.body_of(calls[1]))

    def test_it_sends_only_issue_calls_so_no_hosted_setting_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.published(
                directory, SETTINGS_OUTPUT=DRIFT_ROW, SETTINGS_STATUS="1"
            )

            _, calls = self.issue(directory, fixture)

            self.assertEqual({call[0] for call in calls}, {"issue"})

    def test_a_destination_with_no_run_record_fails_naming_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = run_fixture(directory)

            result, calls = self.issue(directory, fixture)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"{fixture.destination}.run.json", result.stderr)
            self.assertEqual(calls, [])

    def test_an_issue_that_cannot_be_written_is_reported_as_failed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.stopped(directory)
            gh = Path(directory) / "gh-down"
            gh.mkdir()
            env = stub_gh(
                str(gh),
                [{"args": ["issue", "list"], "status": 1, "stderr": "HTTP 502"}],
            )

            result = run_with(
                "issue", "--destination", str(fixture.destination), env=env
            )

            entry = self.entry(result)
            self.assertEqual(entry["status"], "failed")
            self.assertIn("HTTP 502", entry["detail"])


class DueTests(unittest.TestCase):
    """The weekly job's precheck: has template `main` moved since the last run."""

    def template(self, directory: str) -> Fixture:
        fixture = Fixture(directory, {"a": OLD}, {"a": NEW})
        with_origin(directory, fixture.template)
        return fixture

    def due(self, template: Path) -> subprocess.CompletedProcess[str]:
        return run_with("due", "--template-repo", str(template))

    def mark(self, template: Path, target: str) -> None:
        result = run_with("mark", "--template-repo", str(template), "--target", target)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_template_never_run_is_due(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.template(directory)

            result = self.due(fixture.template)

            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertTrue(output["due"])
            self.assertEqual(output["target"], fixture.target)

    def test_main_unchanged_since_the_last_run_exits_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.template(directory)
            self.mark(fixture.template, "origin/main")

            result = self.due(fixture.template)

            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(json.loads(result.stdout)["due"])

    def test_main_moved_on_origin_since_the_last_run_is_due_again(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.template(directory)
            self.mark(fixture.template, "origin/main")
            other = Path(directory) / "other"
            git("clone", "-q", str(Path(directory) / "template-origin.git"), str(other))
            write(other, "later.txt", "later\n")
            git("add", "-A", cwd=other)
            git("commit", "-q", "-m", "later", cwd=other)
            git("push", "-q", "origin", "main", cwd=other)

            result = self.due(fixture.template)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                json.loads(result.stdout)["target"],
                git_output("rev-parse", "HEAD", cwd=other),
            )

    def test_a_mark_made_in_a_run_worktree_is_read_from_the_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.template(directory)
            worktree = Path(directory) / "run"
            git(
                "worktree",
                "add",
                "-q",
                "-b",
                "run",
                str(worktree),
                "origin/main",
                cwd=fixture.template,
            )
            self.mark(worktree, "origin/main")

            self.assertEqual(self.due(fixture.template).returncode, 1)

    def test_an_origin_that_cannot_be_read_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = self.template(directory)
            self.mark(fixture.template, "origin/main")
            shutil.rmtree(Path(directory) / "template-origin.git")

            result = self.due(fixture.template)

            self.assertEqual(result.returncode, 2)


class ScheduleJobTests(unittest.TestCase):
    """The weekly job this template alone declares for the batch update."""

    def job(self) -> dict[str, str]:
        jobs = json.loads((ROOT / "schedules.json").read_text())["jobs"]
        [job] = [job for job in jobs if job["name"] == SCHEDULE]
        return job

    def test_the_precheck_skips_only_when_main_has_not_moved(self) -> None:
        self.assertEqual(
            self.job()["precheck"],
            "timeout 45 python3 apps/repo-builder/src/scripts/update.py due "
            "--template-repo . >/dev/null; [ $? -ne 1 ]",
        )

    def test_the_prompt_bounds_what_the_run_may_do(self) -> None:
        prompt = self.job()["prompt"]
        for phrase in (
            f"scheduled run `{SCHEDULE}`",
            "/repo-builder",
            "references/update.md",
            "Unattended",
            "Merge nothing",
            "Change no hosted setting",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prompt)

    def test_the_job_runs_weekly(self) -> None:
        self.assertRegex(self.job()["trigger"], r"^FREQ=WEEKLY;BYDAY=[A-Z]{2};")

    def test_generated_repositories_do_not_get_the_job(self) -> None:
        jobs = json.loads((PAYLOAD / "schedules.json").read_text())["jobs"]
        self.assertNotIn(SCHEDULE, [job["name"] for job in jobs])

    def test_the_flow_keeps_the_attended_gates_and_writes_no_setting(self) -> None:
        reference = (MODULE_PATH.parents[1] / "references/update.md").read_text()
        unattended = reference[reference.index("## Unattended") :]
        self.assertIn(
            "Present the remote gate", reference[: reference.index("## Unattended")]
        )
        self.assertIn("writes no hosted setting", unattended)
        self.assertIn("--schedule", unattended)


if __name__ == "__main__":
    unittest.main()
