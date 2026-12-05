#!/usr/bin/env python3
"""Run an update's mechanical steps and report each as JSON.

`preflight.py` is read-only by contract and only classifies the delta. The
steps here write the destination -- apply what needs no judgment, prove the
copies, advance the recorded commit -- so they live beside it, and reuse its
helpers by import. What `apply` leaves is what the flow reconciles by hand.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import json
import os
import posixpath
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import preflight
import retrofit
from preflight import PreflightError, git_output, run_git

SCHEMA_VERSION = 1
MANIFEST = ".repo-template.json"
AUTOMATION_PREFIX = ".github/"
DEPENDABOT = ".github/dependabot.yml"
DEPENDABOT_LIBRARY = "scripts/libs/dependabot.sh"
CODEQL = ".github/workflows/codeql.yml"
EXECUTABLE = "100755"
SYMLINK = "120000"
SLOT = "[[FILL:"
ISSUE_TITLE = "Template update needs a hand"
TRIAGE_ROLE = "needs-triage"
# Where `mark` keeps the template commit the last batch run finished at. A ref
# is shared by every worktree of the checkout, so `due` reads it from any.
MARK_REF = "refs/repo-builder/batch-update"
# The gate's pytest sandbox. An update that brings it brings the adapter that
# runs pytest in parallel and shuffled, and fails without these two plugins.
PYTEST_SANDBOX = "scripts/libs/pytest_sandbox.py"
PARALLEL_PLUGINS = ("pytest-xdist", "pytest-randomly")
# The folders under a unit that are not domains, from scripts/structure:
# src/, every scoped folder, and every toolchain folder.
NOT_DOMAINS = frozenset(
    {"src", "assets", "config", "deploy", "docs", "examples", "libs", "scripts"}
    | {"tests", "tools", "vendor", "gradle", "public"}
)


def blob_bytes(repository: Path, revision: str) -> bytes:
    """A blob's exact bytes; `run_git` decodes, which would rewrite a binary file."""
    try:
        return subprocess.run(
            ["git", "cat-file", "blob", revision],
            cwd=repository,
            check=True,
            capture_output=True,
        ).stdout
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode(errors="replace").strip()
        raise PreflightError(detail or f"cannot read {revision}") from error


def payload_mode(template_repo: Path, target: str, subtree: str, path: str) -> str:
    entry = git_output(template_repo, "ls-tree", target, "--", f"{subtree}/{path}")
    if not entry:
        raise PreflightError(f"payload has no {path} at {target}")
    return entry.split()[0]


def is_ignored(destination: Path, path: str) -> bool:
    found = run_git(destination, "check-ignore", "-q", "--", path, check=False)
    if found.returncode not in (0, 1):
        raise PreflightError(found.stderr.strip() or "git check-ignore failed")
    return found.returncode == 0


def stage(destination: Path, path: str) -> None:
    """Stage a write, except where the ignore file excludes the path.

    An ignored path is written to disk only: forcing it into the index would
    commit what the destination chose to keep out of git.
    """
    if not is_ignored(destination, path):
        run_git(destination, "add", "--", path)


def write_content(destination: Path, path: str, content: bytes, mode: str) -> None:
    """Write bytes at a path, at the payload's mode, and stage them."""
    file = destination / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.unlink(missing_ok=True)
    if mode == SYMLINK:
        os.symlink(content.decode(), file)
    else:
        file.write_bytes(content)
        file.chmod(0o755 if mode == EXECUTABLE else 0o644)
    stage(destination, path)


def write_payload(
    destination: Path, template_repo: Path, target: str, subtree: str, path: str
) -> None:
    """Write the payload's version of a path, at the payload's mode."""
    mode = payload_mode(template_repo, target, subtree, path)
    content = blob_bytes(template_repo, f"{target}:{subtree}/{path}")
    write_content(destination, path, content, mode)


def merge_payload(
    destination: Path,
    template_repo: Path,
    recorded: str,
    target: str,
    subtree: str,
    path: str,
    old_path: str | None = None,
) -> str:
    """Three-way merge a modified path: the old payload, the destination, the new.

    Returns `merge` once the clean result is written, `conflicted` for
    overlapping edits, and `modified` where `git merge-file` cannot run, as on
    a binary file, or where either side is a symlink, whose bytes are a link
    target rather than content. Only a clean merge writes. For a renamed path,
    `old_path` is where the old payload and the destination hold the file; the
    result is written at `path` and the old name removed.
    """
    held = old_path or path
    modes = {
        payload_mode(template_repo, recorded, subtree, held),
        payload_mode(template_repo, target, subtree, path),
    }
    if (destination / held).is_symlink() or SYMLINK in modes:
        return "modified"
    with tempfile.TemporaryDirectory() as scratch:
        base, current, other = (Path(scratch) / name for name in ("base", "cur", "new"))
        base.write_bytes(blob_bytes(template_repo, f"{recorded}:{subtree}/{held}"))
        current.write_bytes((destination / held).read_bytes())
        other.write_bytes(blob_bytes(template_repo, f"{target}:{subtree}/{path}"))
        merged = subprocess.run(
            ["git", "merge-file", "-p", str(current), str(base), str(other)],
            capture_output=True,
            check=False,
        )
    if merged.returncode == 0:
        mode = payload_mode(template_repo, target, subtree, path)
        write_content(destination, path, merged.stdout, mode)
        if held != path:
            remove(destination, held)
        return "merge"
    return "conflicted" if 1 <= merged.returncode <= 127 else "modified"


def remove(destination: Path, path: str) -> None:
    """Delete a path, from the index too where the destination tracks it."""
    if git_output(destination, "ls-files", "--", path):
        run_git(destination, "rm", "-q", "-f", "--", path)
    else:
        (destination / path).unlink(missing_ok=True)


def list_entries(text: str, key: str) -> list[tuple[int, int, object]]:
    """Each element of the JSON array under `key` as (start, end, value).

    Spans into the manifest's own text, so an edit there keeps the file's
    formatting, as `advance` does for `template.commit`.
    """
    found = re.search(rf'"{re.escape(key)}"\s*:\s*\[', text)
    if not found:
        return []
    decoder = json.JSONDecoder()
    entries: list[tuple[int, int, object]] = []
    index = found.end()
    while True:
        while text[index].isspace():
            index += 1
        if text[index] == "]":
            return entries
        value, end = decoder.raw_decode(text, index)
        entries.append((index, end, value))
        index = end
        while text[index].isspace():
            index += 1
        if text[index] == ",":
            index += 1


def named_entries(
    entries: list[tuple[int, int, object]],
) -> dict[str, tuple[int, dict[str, object]]]:
    """Each object element by its `"path"`, with its position in the list."""
    return {
        str(value.get("path")): (index, value)
        for index, (_, _, value) in enumerate(entries)
        if isinstance(value, dict)
    }


def follow_instruction_rename(destination: Path, old_path: str, path: str) -> bool:
    """Carry a moved instruction file's name into the manifest's `"path"` values.

    The destination's ownership rules and overrides name `CLAUDE.md`; left as
    they are, the next update finds `AGENTS.md` unmatched, hence product-owned,
    and lands no payload change to it. Where the same list already names
    `AGENTS.md`, renaming would duplicate a path the manifest forbids twice:
    an old-name entry saying the same (the mode, or the reason) is dropped.
    Where any says otherwise, every entry is left as it is for a hand merge,
    and True is returned.
    """
    if (old_path, path) != (
        posixpath.join(posixpath.dirname(old_path), preflight.LEGACY_INSTRUCTION_FILE),
        posixpath.join(posixpath.dirname(old_path), preflight.INSTRUCTION_FILE),
    ):
        return False
    manifest = destination / MANIFEST
    text = manifest.read_text(encoding="utf-8")
    original = text
    lists = (("ownership", "mode"), ("overrides", "reason"))
    for key, field in lists:
        named = named_entries(list_entries(text, key))
        # Dropping or renaming only some of the old name's entries could
        # leave an override on a path no rule manages.
        if (
            old_path in named
            and path in named
            and named[old_path][1].get(field) != named[path][1].get(field)
        ):
            return True
    for key, _ in lists:
        entries = list_entries(text, key)
        named = named_entries(entries)
        if old_path not in named:
            continue
        index = named[old_path][0]
        start, end, _ = entries[index]
        if path not in named:
            renamed = re.sub(
                rf'("path"\s*:\s*"){re.escape(old_path)}(")',
                lambda m: f"{m[1]}{path}{m[2]}",
                text[start:end],
            )
            text = text[:start] + renamed + text[end:]
        else:
            if index + 1 < len(entries):
                end = entries[index + 1][0]
            elif index > 0:
                start = entries[index - 1][1]
            text = text[:start] + text[end:]
    if text != original:
        manifest.write_text(text, encoding="utf-8")
        stage(destination, MANIFEST)
    return False


def manifest_entries_differ(old_path: str) -> dict[str, str]:
    """The `left` entry for a `CLAUDE.md` whose manifest entries need a hand merge."""
    return {
        "path": old_path,
        "status": "R",
        "destination_state": "modified",
        "reason": "manifest-entries-differ",
    }


def instruction_file_kept(path: str) -> str | None:
    """Why a `CLAUDE.md` at `path` keeps its name: `vendor`, `dot-folder`, or None.

    Vendored trees are third-party text kept verbatim, and no `AGENTS.md`
    belongs inside a dot folder. The rename and every later manifest check
    read this one rule, so neither renames what the other leaves.
    """
    folders = path.split("/")[:-1]
    if "vendor" in folders:
        return "vendor"
    if any(folder.startswith(".") for folder in folders):
        return "dot-folder"
    return None


def rename_legacy_instruction_files(
    destination: Path, pending: set[str]
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Rename each tracked `CLAUDE.md` to `AGENTS.md`, returning (moved, left).

    Claude Code reads `AGENTS.md` only where no `CLAUDE.md` exists at or above
    the working directory, so one left behind hides the contract. Vendored
    trees are third-party text kept verbatim. A directory already holding an
    `AGENTS.md` is left for the flow: two files cannot both keep their text.
    So is one inside a dot folder, where no `AGENTS.md` belongs: its text goes
    into the nearest `AGENTS.md` outside it, by hand.
    A path in `pending` is the old name of a delta rename left `conflicted`
    or `modified`, whose three-way read in step 4 needs it where it is.
    """
    moved: list[dict[str, str]] = []
    left: list[dict[str, str]] = []
    tracked = set(preflight.nul_fields(destination, "ls-files", "-z"))
    for old_path in sorted(tracked):
        kept = instruction_file_kept(old_path)
        if (
            posixpath.basename(old_path) != preflight.LEGACY_INSTRUCTION_FILE
            or kept == "vendor"
            or old_path in pending
        ):
            continue
        if kept == "dot-folder":
            left.append(
                {
                    "path": old_path,
                    "status": "R",
                    "destination_state": "modified",
                    "reason": "dot-folder",
                }
            )
            continue
        path = posixpath.join(posixpath.dirname(old_path), preflight.INSTRUCTION_FILE)
        if path in tracked or (destination / path).exists():
            left.append(
                {
                    "path": old_path,
                    "status": "R",
                    "destination_state": "modified",
                    "reason": "agents-md-exists",
                }
            )
            if follow_instruction_rename(destination, old_path, path):
                left.append(manifest_entries_differ(old_path))
            continue
        run_git(destination, "mv", "--", old_path, path)
        if follow_instruction_rename(destination, old_path, path):
            left.append(manifest_entries_differ(old_path))
        moved.append({"path": path, "action": "move", "old_path": old_path})
    return moved, left


def stale_placeholders(destination: Path) -> list[str]:
    """Each tracked unit or domain `src/.gitkeep` beside another tracked file.

    The payload ships `apps/app-name/src/.gitkeep` so an empty source tree
    exists in git; once the tree holds source, the file holds nothing open.
    """
    tracked = preflight.nul_fields(destination, "ls-files", "-z", "--", "apps/")
    stale = []
    for path in tracked:
        parts = path.split("/")
        if len(parts) not in (4, 5) or parts[-2:] != ["src", ".gitkeep"]:
            continue
        if len(parts) == 5 and parts[2] in NOT_DOMAINS:
            continue
        tree = path.removesuffix(".gitkeep")
        if any(other.startswith(tree) and other != path for other in tracked):
            stale.append(path)
    return stale


def dependabot_library(template_repo: Path, target: str, subtree: str) -> str:
    """The payload's dependabot.sh at the target: the one source of the mapping."""
    try:
        content = blob_bytes(template_repo, f"{target}:{subtree}/{DEPENDABOT_LIBRARY}")
    except PreflightError as error:
        raise PreflightError(
            f"payload has no {DEPENDABOT_LIBRARY} at {target} to derive dependabot.yml"
        ) from error
    return content.decode()


def run_library(
    library: str, driver: str, *arguments: str, cwd: Path, stdin: str = ""
) -> list[str]:
    """Run bash `driver` with the payload's dependabot library sourced; its lines."""
    found = subprocess.run(
        ["bash", "-c", f"{library}\n{driver}", "bash", *arguments],
        cwd=cwd,
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )
    if found.returncode != 0:
        raise PreflightError(found.stderr.strip() or "dependabot.sh failed")
    return found.stdout.splitlines()


def watched_pairs(library: str, config: Path) -> list[tuple[str, str]]:
    """The (ecosystem, directory) pairs a config watches, read by the library."""
    lines = run_library(
        library, 'dependabot_watched_pairs "$1"', str(config), cwd=config.parent
    )
    return [(pair[0], pair[1]) for pair in (line.split("\t") for line in lines)]


def ecosystems_of(library: str, names: list[str], cwd: Path) -> dict[str, str]:
    """The ecosystem each manifest basename earns; a name earning none is absent."""
    driver = (
        'while IFS= read -r name; do printf "%s\\t%s\\n" "$name" '
        '"$(dependabot_ecosystem_of "$name")"; done'
    )
    lines = run_library(library, driver, cwd=cwd, stdin="\n".join(names) + "\n")
    return {
        name: ecosystem
        for name, ecosystem in (line.split("\t") for line in lines)
        if ecosystem
    }


def workspace_globs(manifest: Path) -> list[str]:
    """Member globs a workspace manifest lists; none for a manifest that is not one."""
    try:
        members = workspace_members(manifest)
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(members, list):
        return []
    return [member for member in members if isinstance(member, str)]


def workspace_members(manifest: Path) -> object:
    text = manifest.read_text()
    if manifest.name == "package.json":
        workspaces = json.loads(text).get("workspaces", [])
        if isinstance(workspaces, dict):
            return workspaces.get("packages", [])
        return workspaces
    data = tomllib.loads(text)
    if manifest.name == "Cargo.toml":
        return data.get("workspace", {}).get("members", [])
    return data.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", [])


def is_workspace_member(directory: str, workspace: str, globs: list[str]) -> bool:
    return any(
        fnmatch.fnmatchcase(directory, posixpath.normpath(posixpath.join(workspace, g)))
        for g in globs
        if not g.startswith("!")
    )


def manifest_directories(
    destination: Path, tracked: list[str], ecosystems: dict[str, str]
) -> dict[str, list[str]]:
    """Directories to watch per ecosystem, from the tracked manifests."""
    manifests = [path for path in tracked if posixpath.basename(path) in ecosystems]
    members = {
        path: workspace_globs(destination / path)
        for path in manifests
        if posixpath.basename(path) in ("Cargo.toml", "pyproject.toml", "package.json")
    }
    paths = set(tracked)
    found: dict[str, set[str]] = {}
    for path in manifests:
        name, directory = posixpath.basename(path), posixpath.dirname(path) or "."
        if any(
            other != path
            and posixpath.basename(other) == name
            and is_workspace_member(directory, posixpath.dirname(other) or ".", globs)
            for other, globs in members.items()
        ):
            continue
        ecosystem = ecosystems[name]
        lockfile = posixpath.normpath(posixpath.join(directory, "uv.lock"))
        if ecosystem == "pip" and lockfile in paths:
            ecosystem = "uv"
        found.setdefault(ecosystem, set()).add(
            "/" if directory == "." else f"/{directory}"
        )
    return {ecosystem: sorted(found[ecosystem]) for ecosystem in sorted(found)}


def entry_text(ecosystem: str, directories: list[str]) -> str:
    if len(directories) == 1:
        location = f"    directory: {directories[0]}\n"
    else:
        listed = "".join(f"      - {directory}\n" for directory in directories)
        location = f"    directories:\n{listed}"
    return (
        f"  - package-ecosystem: {ecosystem}\n{location}"
        "    schedule:\n      interval: weekly\n"
        "    cooldown:\n      default-days: 7\n"
        f'    groups:\n      {ecosystem}:\n        patterns:\n          - "*"\n'
    )


def add_payload_pre_commit(text: str, subtree: str) -> str:
    """Point the payload's `pre-commit` entry at the destination's payload copy too.

    Edits the payload's text in place, so a payload entry of another shape is
    refused rather than left half-edited.
    """
    opening = "  - package-ecosystem: pre-commit\n"
    directory = "    directory: /\n"
    group = "      pre-commit:\n        patterns:"
    start = text.find(opening)
    head, entry = text[:start], text[start:]
    if start < 0 or directory not in entry or group not in entry:
        raise PreflightError(
            f"payload {DEPENDABOT} has no pre-commit entry of the expected shape"
        )
    entry = entry.replace(
        directory, f"    directories:\n      - /\n      - /{subtree}\n", 1
    ).replace(
        group,
        "      pre-commit:\n        group-by: dependency-name\n        patterns:",
        1,
    )
    return head + entry


def derive_dependabot(destination: Path, subtree: str, library: str) -> None:
    """Append the entries the destination's tracked manifests earn, and stage."""
    prefix = f"{subtree.rstrip('/')}/"
    tracked = preflight.nul_fields(destination, "ls-files", "-z")
    kept = [path for path in tracked if not path.startswith(prefix)]
    names = sorted({posixpath.basename(path) for path in kept})
    ecosystems = ecosystems_of(library, names, destination)
    config = destination / DEPENDABOT
    text = config.read_text()
    if f"{prefix}.pre-commit-config.yaml" in tracked:
        text = add_payload_pre_commit(text, subtree.rstrip("/"))
    if not text.endswith("\n"):
        text += "\n"
    for ecosystem, directories in manifest_directories(
        destination, kept, ecosystems
    ).items():
        text += "\n" + entry_text(ecosystem, directories)
    config.write_text(text)
    stage(destination, DEPENDABOT)


def apply_one(
    change: dict[str, object],
    destination: Path,
    template_repo: Path,
    target: str,
    subtree: str,
) -> dict[str, str]:
    """Land one change and describe it.

    An expired override's old path is untracked, so nothing is removed for it:
    the payload's version lands at the new path.
    """
    status = str(change["status"])
    path = str(change["path"])
    expired = bool(change.get("override_expired"))
    if status.startswith("D"):
        if expired or change.get("destination_state") == "absent":
            return {"path": path, "action": "already-absent"}
        remove(destination, path)
        return {"path": path, "action": "delete"}
    if status.startswith("R"):
        old_path = str(change["old_path"])
        if not expired:
            remove(destination, old_path)
        write_payload(destination, template_repo, target, subtree, path)
        return {"path": path, "action": "move", "old_path": old_path}
    write_payload(destination, template_repo, target, subtree, path)
    if change.get("destination_state") == "current":
        return {"path": path, "action": "already-current"}
    return {"path": path, "action": "write"}


def left_reason(
    change: dict[str, object],
    codeql_omitted: bool,
    rules: list[preflight.OwnershipRule],
) -> str | None:
    """Why `apply` does not land a change, or None where it does."""
    path = str(change["path"])
    if "old_path" in change and (
        preflight.classify_path(str(change["old_path"]), rules)[0] != "managed"
    ):
        return "product-owned"
    if path.startswith(AUTOMATION_PREFIX):
        if codeql_omitted and path == CODEQL:
            return "codeql-omitted-by-choice"
        return None
    if change["ownership"] != "managed":
        return "product-owned"
    if change.get("override_expired"):
        return None
    state = change["destination_state"]
    if state in ("unmodified", "current"):
        return None
    if state == "absent" and str(change["status"])[0] in "AD":
        return None
    return str(state)


def declared_requirements(manifest: Path) -> set[str]:
    """Every requirement name `pyproject.toml` declares, normalized as PEP 503 does."""
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    project = data.get("project", {})
    lists = [
        project.get("dependencies", []),
        *project.get("optional-dependencies", {}).values(),
        *data.get("dependency-groups", {}).values(),
        data.get("tool", {}).get("uv", {}).get("dev-dependencies", []),
    ]
    names = set()
    for requirements in lists:
        for requirement in requirements:
            # A dependency group may include another group by table.
            if isinstance(requirement, str):
                name = re.split(r"[^A-Za-z0-9._-]", requirement.strip(), maxsplit=1)[0]
                names.add(re.sub(r"[-_.]+", "-", name).lower())
    return names


def require_parallel_plugins(destination: Path, changes: list) -> None:
    """Refuse an update that brings the sandbox to a suite never audited for it.

    The adapter it lands fails the gate without pytest-xdist and
    pytest-randomly, and a suite that has never run in parallel, shuffled and
    sandboxed has fixed paths and order dependencies to find first. That audit
    is the destination's work, so the update stops before writing anything.
    """
    manifest = destination / "pyproject.toml"
    if not manifest.is_file() or not any(
        change["path"] == PYTEST_SANDBOX for change in changes
    ):
        return
    missing = [
        name for name in PARALLEL_PLUGINS if name not in declared_requirements(manifest)
    ]
    if missing:
        raise PreflightError(
            f"{destination} declares no {' or '.join(missing)}: this update runs its"
            " pytest suite in parallel, shuffled and sandboxed, so the destination"
            " needs the parallel-safety audit and both plugins in its dev"
            " dependencies first"
        )


def apply_update(arguments: argparse.Namespace) -> dict[str, object]:
    result = preflight.update_preflight(
        argparse.Namespace(**{**vars(arguments), "manifest": MANIFEST})
    )
    template = result["template"]
    assert isinstance(template, dict)
    target, subtree = str(template["target_commit"]), str(template["subtree"])
    recorded = str(template["recorded_commit"])
    destination = arguments.destination.resolve()
    template_repo = arguments.template_repo.resolve()
    manifest, rules, overrides = preflight.validate_manifest(destination / MANIFEST)
    generation = manifest.get("generation", {})
    assert isinstance(generation, dict)
    features = generation.get("features", {})
    codeql_omitted = isinstance(features, dict) and (
        features.get("codeql") == "omitted-by-choice"
    )

    changes = result["changes"]
    assert isinstance(changes, list)
    require_parallel_plugins(destination, changes)
    touches_dependabot = any(change["path"] == DEPENDABOT for change in changes)
    baseline = None
    if touches_dependabot:
        library = dependabot_library(template_repo, target, subtree)
        baseline = (library, watched_pairs(library, destination / DEPENDABOT))

    applied: dict[str, list[str]] = {}
    removed: list[dict[str, str]] = []
    discarded: list[dict[str, str]] = []
    left: list[dict[str, str]] = []
    overridden: list[dict[str, str]] = []
    unmatched = result["unmatched_overrides"]
    assert isinstance(unmatched, list)
    refused_overrides = [
        {"path": entry["path"], "reason": entry["reason"]}
        for entry in unmatched
        if entry["path"].startswith(AUTOMATION_PREFIX)
    ]
    for change in changes:
        refused = False
        path = str(change["path"])
        if change.get("overridden"):
            entry = {
                "path": path if path in overrides else str(change["old_path"]),
                "reason": str(change.get("override_reason")),
            }
            if not path.startswith(AUTOMATION_PREFIX):
                overridden.append(entry)
                continue
            refused_overrides.append(entry)
            refused = True
        reason = left_reason(change, codeql_omitted, rules)
        status = str(change["status"])
        old_path = str(change["old_path"]) if status.startswith("R") else None
        if reason == "modified" and (
            status == "M" or (old_path and not (destination / path).exists())
        ):
            merged = merge_payload(
                destination, template_repo, recorded, target, subtree, path, old_path
            )
            if merged == "merge":
                applied.setdefault("merge", []).append(path)
                if old_path:
                    removed.append(
                        {"path": path, "action": "move", "old_path": old_path}
                    )
                continue
            reason = merged
        if reason:
            left.append(
                {
                    "path": path,
                    "status": str(change["status"]),
                    "destination_state": str(change.get("destination_state")),
                    "reason": reason,
                }
            )
            continue
        if old_path and change.get("destination_state") == "current":
            # The destination made this rename itself and holds the target's
            # text: the old name is already gone and the new one current.
            write_payload(destination, template_repo, target, subtree, path)
            applied.setdefault("already-current", []).append(path)
            applied.setdefault("already-absent", []).append(old_path)
            removed.append({"path": old_path, "action": "already-absent"})
            continue
        landed = apply_one(change, destination, template_repo, target, subtree)
        applied.setdefault(landed["action"], []).append(landed["path"])
        if landed["action"] not in ("write", "already-current"):
            removed.append(landed)
        lost = landed.get("old_path", landed["path"])
        if lost.startswith(AUTOMATION_PREFIX) and (
            refused or change.get("destination_state") == "modified"
        ):
            discarded.append(landed)
    # Whether the move landed or was left for the flow, the file ends under
    # the new name, and an entry still naming the old one would leave it
    # product-owned to the next update.
    for change in changes:
        if "old_path" in change and follow_instruction_rename(
            destination, str(change["old_path"]), str(change["path"])
        ):
            left.append(manifest_entries_differ(str(change["old_path"])))
    # Only a rename step 4 reads three ways needs its old name kept; a
    # product-owned one is never read so, and is renamed like any other.
    read_three_ways = {
        entry["path"] for entry in left if entry["reason"] in ("conflicted", "modified")
    }
    pending = {
        str(change["old_path"])
        for change in changes
        if "old_path" in change and str(change["path"]) in read_three_ways
    }
    renamed, blocked = rename_legacy_instruction_files(destination, pending)
    for landed in renamed:
        applied.setdefault("move", []).append(landed["path"])
        removed.append(landed)
    left.extend(entry for entry in blocked if entry not in left)
    dependabot = None
    if baseline is not None:
        library, old_pairs = baseline
        if (destination / DEPENDABOT).is_file():
            derive_dependabot(destination, subtree, library)
        watched = watched_pairs(library, destination / DEPENDABOT)
        dependabot = {
            "watched": [list(pair) for pair in watched],
            "dropped": [list(pair) for pair in sorted(set(old_pairs) - set(watched))],
        }
    pruned = stale_placeholders(destination)
    for path in pruned:
        remove(destination, path)
    return {
        "operation": "update-apply",
        "template": template,
        "destination": result["destination"],
        "applied": {action: len(paths) for action, paths in sorted(applied.items())},
        "applied_paths": dict(sorted(applied.items())),
        "removed": removed,
        "discarded": discarded,
        "left": left,
        "dependabot": dependabot,
        "pruned": pruned,
        "overridden": overridden,
        "refused_overrides": refused_overrides,
        "unmatched_overrides": [
            entry
            for entry in unmatched
            if not entry["path"].startswith(AUTOMATION_PREFIX)
        ],
    }


def ignored_payload_paths(
    destination: Path, template_repo: Path, recorded: str, target: str, subtree: str
) -> list[str]:
    """Delta paths the destination's ignore rules exclude and disk holds.

    Only paths the update could have written: a payload path it never touched
    may carry a long-standing local edit, which is not this update's to prove.
    """
    prefix = f"{subtree.rstrip('/')}/"
    delta = preflight.nul_fields(
        template_repo,
        "diff",
        "--name-only",
        "--diff-filter=d",
        "-z",
        "--find-renames",
        recorded,
        target,
        "--",
        subtree,
    )
    paths = [
        path
        for path in (entry.removeprefix(prefix) for entry in delta)
        if (destination / path).is_file() or (destination / path).is_symlink()
    ]
    if not paths:
        return []
    found = subprocess.run(
        ["git", "check-ignore", "-z", "--stdin"],
        cwd=destination,
        input="\0".join(paths) + "\0",
        text=True,
        capture_output=True,
        check=False,
    )
    if found.returncode not in (0, 1):
        raise PreflightError(found.stderr.strip() or "git check-ignore failed")
    return [path for path in found.stdout.split("\0") if path]


def prove_copies(arguments: argparse.Namespace) -> dict[str, object]:
    destination = preflight.require_git_repository(arguments.destination, "destination")
    template_repo = preflight.require_git_repository(
        arguments.template_repo, "template repository"
    )
    target = preflight.resolve_commit(template_repo, arguments.target)
    manifest, _, _ = preflight.validate_manifest(destination / MANIFEST)
    template = manifest["template"]
    assert isinstance(template, dict)
    subtree = str(template["subtree"])
    recorded = preflight.resolve_commit(template_repo, str(template["commit"]))
    ignored = ignored_payload_paths(
        destination, template_repo, recorded, target, subtree
    )
    return {
        "operation": "update-proof",
        "template": {"subtree": subtree, "target_commit": target},
        **copy_proof(destination, template_repo, target, subtree, ignored),
    }


def copy_proof(
    destination: Path,
    template_repo: Path,
    target: str,
    subtree: str,
    ignored: list[str],
) -> dict[str, object]:
    """Split the staged paths, plus `ignored` proved against disk, into copies.

    `ignored` is the caller's: which ignored payload paths a flow wrote differs
    by flow, and the index never lists them.
    """
    staged = preflight.nul_fields(
        destination, "diff", "--cached", "--name-only", "--diff-filter=d", "-z"
    )
    paths = sorted({*staged, *ignored, MANIFEST})
    authored: list[str] = []
    for path in paths:
        file = destination / path
        held = (
            git_output(destination, "hash-object", "--", path)
            if file.is_file() or file.is_symlink()
            else None
        )
        source = run_git(
            template_repo,
            "rev-parse",
            "--verify",
            "--quiet",
            f"{target}:{subtree}/{path}",
            check=False,
        )
        if path == MANIFEST or source.returncode != 0 or source.stdout.strip() != held:
            authored.append(path)
    return {
        "identical": len(paths) - len(authored),
        "total": len(paths),
        "authored": authored,
    }


def advance_commit(arguments: argparse.Namespace) -> dict[str, object]:
    destination = preflight.require_git_repository(arguments.destination, "destination")
    template_repo = preflight.require_git_repository(
        arguments.template_repo, "template repository"
    )
    new = preflight.resolve_commit(template_repo, arguments.target)
    path = destination / MANIFEST
    manifest, _, _ = preflight.validate_manifest(path)
    template = manifest["template"]
    assert isinstance(template, dict)
    old = str(template["commit"])
    text = path.read_text(encoding="utf-8")
    pair = re.compile(rf'("commit"\s*:\s*"){re.escape(old)}(")')
    found = len(pair.findall(text))
    if found != 1:
        raise PreflightError(
            f'{MANIFEST} holds {found} "commit": "{old}" pairs; refusing to rewrite it'
        )
    path.write_text(pair.sub(lambda m: f"{m[1]}{new}{m[2]}", text), encoding="utf-8")
    try:
        preflight.validate_manifest(path)
    except PreflightError:
        path.write_text(text, encoding="utf-8")
        raise
    run_git(destination, "add", "--", MANIFEST)
    return {"operation": "update-advance", "old_commit": old, "new_commit": new}


def read_record(destination: Path, suffix: str) -> str:
    record = Path(f"{destination}{suffix}")
    if not record.is_file():
        raise PreflightError(f"missing record {record}")
    return record.read_text(encoding="utf-8")


def fence(text: str) -> list[str]:
    return ["```", text.rstrip(), "```"]


def render_pr_body(arguments: argparse.Namespace) -> dict[str, object]:
    """Fill the destination's pull-request template from the run's records.

    Headings are the template's `## ` lines in order. What the records settle
    is written; a heading they do not cover, or a `left` that needs a hand
    merge, becomes a `[[FILL: <name>]]` slot.
    """
    destination = arguments.destination.resolve()
    apply = json.loads(read_record(destination, ".apply.json"))
    proof = json.loads(read_record(destination, ".proof.json"))
    check = read_record(destination, ".check.txt")
    settings = read_record(destination, ".settings.txt")
    template_file = destination / ".github/PULL_REQUEST_TEMPLATE.md"
    if not template_file.is_file():
        raise PreflightError(f"missing {template_file}")
    headings = [
        line
        for line in template_file.read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    ]
    template_repo = arguments.template_repo
    recorded = str(apply["template"]["recorded_commit"])
    target = str(apply["template"]["target_commit"])
    subtree = str(apply["template"]["subtree"])
    commits = git_output(
        template_repo, "log", "--format=%h %s", f"{recorded}..{target}", "--", subtree
    ).splitlines()
    overridden = {entry["path"] for entry in apply["overridden"]}
    delta = [
        path
        for line in git_output(
            template_repo,
            "diff",
            "--name-only",
            "--no-renames",
            recorded,
            target,
            "--",
            subtree,
        ).splitlines()
        if (path := line.removeprefix(f"{subtree}/")) not in overridden
    ]
    authored = proof["authored"]
    dropped = (apply["dependabot"] or {}).get("dropped", [])
    schedule = getattr(arguments, "schedule", None)
    slots: list[str] = []

    def slot(name: str) -> str:
        slots.append(name)
        return f"[[FILL: {name}]]"

    sections = {
        "## Intent": [
            (
                f"Carries the template payload from `{recorded}` to `{target}`, "
                "recorded in `.repo-template.json`:"
            ),
            "",
            *[f"- {commit}" for commit in commits],
            *(["", f"Opened by the scheduled run `{schedule}`."] if schedule else []),
        ],
        "## Read first": [
            *[f"- `{path}`" for path in authored],
            "",
            (
                "The other paths are byte-identical to the payload at the target "
                "commit and safe to skim."
            ),
        ],
        "## Decisions": (
            [slot("decisions")]
            if apply["left"]
            else [
                f"- `{path}`: clean three-way merge against the payload at `{recorded}`"
                for path in apply["applied_paths"].get("merge", [])
            ]
            or ["None. Every delta path landed without a hand merge."]
        ),
        "## Out of scope": ["None."],
        "## Verified": [
            *fence(check),
            "",
            *fence(settings),
            "",
            (
                f"{proof['identical']}/{proof['total']} copied paths byte-identical "
                f"to the payload; authored: {', '.join(authored)}"
            ),
        ],
        "## Not verified": [
            (
                "- Code review had not run when this was written: the scheduled "
                "run reviews this pull request once it is open and signs it off "
                "with the `code-reviewed` label."
                if schedule
                else "- Code review skipped: the copied lines were reviewed in the "
                "template repository and the copy proof stands in for it."
            ),
            "- CI on this pull request had not run when this was written.",
        ],
        "## Merge danger": [
            "**Door:** two-way: a revert restores everything",
            "",
            "**Blast radius:**",
            "",
            *[f"- `{path}`" for path in delta],
            *[f"- discarded: `{entry['path']}`" for entry in apply["discarded"]],
            *[f"- pruned: `{path}`" for path in apply["pruned"]],
            *[
                f"- dependabot dropped: `{ecosystem}` in `{directory}`"
                for ecosystem, directory in dropped
            ],
        ],
    }
    lines: list[str] = []
    for heading in headings:
        body = sections.get(heading) or [slot(heading[3:].lower())]
        lines += [heading, "", *body, ""]
    path = Path(f"{destination}.pr-body.md")
    path.write_text("\n".join(lines), encoding="utf-8")
    return {"operation": "update-pr-body", "path": str(path), "slots": slots}


def execute(cwd: Path, *command: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command, cwd=cwd, text=True, capture_output=True, check=False
        )
    except OSError as error:
        raise PreflightError(f"{command[0]} cannot run: {error.strerror}") from error


def tail(text: str, lines: int = 3) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def encode(result: dict[str, object]) -> str:
    return json.dumps(
        {"ok": True, "schema_version": SCHEMA_VERSION, **result},
        indent=2,
        sort_keys=True,
    )


def record_json(destination: Path, suffix: str, result: dict[str, object]) -> None:
    Path(f"{destination}{suffix}").write_text(encode(result) + "\n", encoding="utf-8")


def outcome(
    status: str,
    detail: str = "",
    drift: list[str] | None = None,
    unavailable: list[str] | None = None,
) -> dict[str, object]:
    return {
        "status": status,
        "detail": detail,
        "drift": drift or [],
        "settings_unavailable": unavailable or [],
    }


def read_settings(destination: Path) -> tuple[list[str], list[str]]:
    """Drift (a setting that is off) and what could not be read, from the result rows.

    A `not-applicable` row is a setting the plan does not offer, which is
    neither. A non-zero exit with no row to show for it is unavailable too.
    Either reason is written to the record as a `settings unavailable` row,
    so `report` reads every unavailable reason from the rows alone.
    """
    record = Path(f"{destination}.settings.txt")
    try:
        settings = execute(
            destination, str(destination / "scripts/repo-settings"), "check"
        )
    except PreflightError as error:
        reason = str(error)
        record.write_text(
            f"settings unavailable {one_line(reason)}\n", encoding="utf-8"
        )
        return [], [reason]
    rows = [line.strip() for line in settings.stdout.splitlines()]
    drift = [row for row in rows if row.split()[1:2] == ["FAIL"]]
    unavailable = [row for row in rows if row.split()[1:2] == ["unavailable"]]
    output = settings.stdout
    if settings.returncode != 0 and not drift and not unavailable:
        reason = tail(settings.stderr + settings.stdout)
        unavailable.append(reason)
        output += f"settings unavailable {one_line(reason)}\n"
    record.write_text(output, encoding="utf-8")
    return drift, unavailable


def register_schedules(destination: Path) -> list[str]:
    """Register the destination's declared schedules on this host, as report lines.

    `scripts/schedules apply` writes the host's Orca automations, nothing
    remote. A host without Orca, or a command that cannot run, is reported
    and never stops the publish that called this.
    """
    script = destination / "scripts/schedules"
    if not script.is_file():
        return ["not-applicable (the destination has no scripts/schedules)"]
    try:
        applied = execute(destination, str(script), "apply")
    except PreflightError as error:
        return [f"unavailable ({one_line(str(error))})"]
    return retrofit.schedule_rows(applied.stdout) or [
        f"unavailable ({one_line(tail(applied.stderr + applied.stdout))})"
    ]


def one_line(text: str) -> str:
    return " ".join(text.split())


def run_destination(
    arguments: argparse.Namespace, destination: Path, target: str
) -> dict[str, object]:
    """One destination's mechanical steps, stopping at the first that needs a hand."""
    step = argparse.Namespace(
        template_repo=arguments.template_repo,
        target=target,
        destination=destination,
        schedule=arguments.schedule,
    )
    applied = apply_update(step)
    record_json(destination, ".apply.json", applied)
    left = applied["left"]
    assert isinstance(left, list)
    if left:
        return outcome("reconcile", ", ".join(entry["path"] for entry in left))

    if (destination / "package-lock.json").is_file():
        installed = execute(destination, "npm", "ci")
        if installed.returncode != 0:
            return outcome("install-failed", tail(installed.stderr))

    if (destination / ".pre-commit-config.yaml").is_file():
        hooks = retrofit.install_hooks(
            destination,
            destination,
            retrofit.hook_types(destination),
            Path(retrofit.prior_hooks(destination)["path"]),
        )
        if not hooks.ready:
            return outcome("stopped", "; ".join(hooks.findings))

    record_json(destination, ".proof.json", prove_copies(step))
    manifest = destination / MANIFEST
    prior_text = manifest.read_text(encoding="utf-8")
    advanced = advance_commit(step)

    def restore() -> None:
        manifest.write_text(prior_text, encoding="utf-8")
        run_git(destination, "add", "--", MANIFEST)

    try:
        checked = execute(destination, str(destination / "scripts/check"))
    except PreflightError:
        restore()
        raise
    Path(f"{destination}.check.txt").write_text(checked.stdout, encoding="utf-8")
    if checked.returncode != 0:
        restore()
        return outcome("check-failed", f"{destination}/tmp/check.log")

    drift, unavailable = read_settings(destination)

    short = target[:12]
    run_git(destination, "switch", "-c", f"repo-builder/{short}")
    committed = execute(
        destination,
        "git",
        "commit",
        "-q",
        "-m",
        f"chore(template): update to template {short}",
        "-m",
        (
            "Carries the template payload from\n"
            f"{advanced['old_commit']}\nto {advanced['new_commit']}."
        ),
        "--trailer",
        f"Generated-By: {arguments.generated_by}",
    )
    if committed.returncode != 0:
        return outcome(
            "stopped", tail(committed.stderr + committed.stdout), drift, unavailable
        )

    render_pr_body(step)
    return outcome("ready", drift=drift, unavailable=unavailable)


def run_update(arguments: argparse.Namespace) -> dict[str, object]:
    """Run every destination, reporting one short entry each; a stop is local."""
    arguments.template_repo = preflight.require_git_repository(
        arguments.template_repo, "template repository"
    )
    target = preflight.resolve_commit(arguments.template_repo, arguments.target)
    results = []
    for given in arguments.destination:
        destination = given.resolve()
        try:
            result = run_destination(arguments, destination, target)
        except PreflightError as error:
            result = outcome("stopped", str(error))
        entry = {"destination": str(destination), **result}
        record_json(
            destination,
            ".run.json",
            {**entry, "target": target, "schedule": arguments.schedule},
        )
        results.append(entry)
    return {"operation": "update-run", "destinations": results}


def publish_destination(destination: Path) -> dict[str, str]:
    branch = git_output(destination, "branch", "--show-current")
    if not branch.startswith("repo-builder/"):
        return {"status": "refused", "detail": "not on a repo-builder/ branch"}
    body = Path(f"{destination}.pr-body.md")
    if not body.is_file():
        return {"status": "refused", "detail": f"missing {body}"}
    if SLOT in body.read_text(encoding="utf-8"):
        return {"status": "refused", "detail": f"{body} holds a {SLOT} slot"}
    base = git_output(
        destination, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"
    ).removeprefix("origin/")
    if git_output(destination, "rev-list", "--count", f"origin/{base}..HEAD") == "0":
        return {"status": "refused", "detail": f"nothing ahead of origin/{base}"}
    # An earlier run at this target may have published the branch already: its
    # pull request stands, and a second commit of the same update is not pushed
    # over it.
    on_origin = run_git(
        destination,
        "ls-remote",
        "--exit-code",
        "origin",
        f"refs/heads/{branch}",
        check=False,
    )
    if on_origin.returncode == 0:
        listed = execute(
            destination,
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "url",
            "--jq",
            ".[].url",
        )
        if listed.returncode != 0:
            return {"status": "failed", "detail": tail(listed.stderr)}
        if listed.stdout.strip():
            return {"status": "published", "detail": listed.stdout.split()[0]}
        # A branch nobody has open is somebody's decision or a half-finished
        # publish. This run's commit is not that one, and nothing is forced over it.
        if on_origin.stdout.split()[0] != git_output(destination, "rev-parse", "HEAD"):
            return {
                "status": "refused",
                "detail": f"{branch} is on origin at another commit with no open "
                "pull request: delete the branch to publish it again",
            }
    elif on_origin.returncode != 2:
        return {"status": "failed", "detail": tail(on_origin.stderr)}
    run_git(destination, "push", "-q", "-u", "origin", branch)
    created = execute(
        destination,
        "gh",
        "pr",
        "create",
        "--base",
        base,
        "--head",
        branch,
        "--title",
        git_output(destination, "log", "-1", "--format=%s"),
        "--body-file",
        str(body),
    )
    if created.returncode != 0:
        return {"status": "failed", "detail": tail(created.stderr)}
    return {"status": "published", "detail": created.stdout.strip()}


def publish(arguments: argparse.Namespace) -> dict[str, object]:
    """Push each ready destination and open its pull request with the body file.

    A destination whose record already says `published` keeps that record.
    """
    results: list[dict[str, object]] = []
    for given in arguments.destination:
        destination = given.resolve()
        record = Path(f"{destination}.publish.json")
        if record.is_file():
            kept = json.loads(record.read_text(encoding="utf-8"))
            if kept.get("status") == "published":
                results.append(kept)
                continue
        try:
            result = publish_destination(destination)
        except PreflightError as error:
            result = {"status": "failed", "detail": str(error)}
        entry: dict[str, object] = {"destination": str(destination), **result}
        if result["status"] == "published":
            entry["schedules"] = register_schedules(destination)
        record_json(destination, ".publish.json", entry)
        results.append(entry)
    return {"operation": "update-publish", "destinations": results}


def triage_label(destination: Path) -> str:
    """The destination's label for the `needs-triage` role, its default unless respelled."""
    try:
        document = json.loads((destination / MANIFEST).read_text(encoding="utf-8"))
        labels = document["generation"]["features"]["triage_labels"]
        return str(labels[TRIAGE_ROLE])
    except (OSError, ValueError, KeyError, TypeError):
        return TRIAGE_ROLE


def issue_body(run: dict[str, Any], published: dict[str, Any] | None) -> str:
    """What a destination's run left for a person, from its run and publish records."""
    schedule = run.get("schedule")
    short = str(run["target"])[:12]
    drift = run.get("drift") or []
    unavailable = run.get("settings_unavailable") or []
    lines = [
        (f"The scheduled run `{schedule}`" if schedule else "A batch template update")
        + f" carried this repository toward template `{short}`.",
        "",
    ]
    if published and published.get("status") == "published":
        lines += [f"Its pull request is open: {published['detail']}", ""]
    else:
        lines += [
            "No pull request was opened.",
            "",
            f"- Run status: `{run['status']}`",
            *([f"- Detail: {run['detail']}"] if run.get("detail") else []),
            *(
                [f"- Publish: `{published['status']}` ({published.get('detail', '')})"]
                if published
                else []
            ),
            "",
            (
                "Run `/repo-builder` on this repository to finish the update by hand. "
                "The next scheduled run that updates this repository rewrites this "
                "issue, and closes it once the update's pull request is open and no "
                "setting has drifted. A repository already on the template's commit "
                "is not visited, so close this issue by hand once it is dealt with."
            ),
            "",
        ]
    if drift:
        lines += [
            "## Hosted settings that have drifted",
            "",
            "Each row carries the command that fixes it. Nothing was written.",
            "",
            *fence("\n".join(drift)),
            "",
        ]
    if unavailable:
        lines += [
            "## Hosted settings that could not be read",
            "",
            *fence("\n".join(unavailable)),
            "",
        ]
    return "\n".join(lines)


def update_issue(destination: Path, run: dict[str, Any]) -> dict[str, str]:
    """Open, rewrite or close the destination's one issue for what its run left.

    The issue stands while the destination has no published pull request or
    its settings check reported drift. It is matched by exact title among the
    open issues, so a repeat run rewrites it and never opens a second.
    """
    publish_record = Path(f"{destination}.publish.json")
    published = (
        json.loads(publish_record.read_text(encoding="utf-8"))
        if publish_record.is_file()
        else None
    )
    listed = execute(
        destination,
        "gh",
        "issue",
        "list",
        "--state",
        "open",
        "--search",
        f'"{ISSUE_TITLE}" in:title',
        "--json",
        "number,title",
    )
    if listed.returncode != 0:
        return {"status": "failed", "detail": tail(listed.stderr)}
    numbers = [
        str(issue["number"])
        for issue in json.loads(listed.stdout)
        if issue["title"] == ISSUE_TITLE
    ]
    number = numbers[0] if numbers else None
    wanted = not (published and published.get("status") == "published") or bool(
        run.get("drift")
    )
    if not wanted and number is None:
        return {"status": "none", "detail": ""}
    if not wanted:
        assert number is not None
        command = [
            "close",
            number,
            "--comment",
            "The update's pull request is open and no hosted setting has drifted.",
        ]
        status = "closed"
    elif number is not None:
        command = ["edit", number, "--body", issue_body(run, published)]
        status = "rewritten"
    else:
        command = [
            "create",
            "--title",
            ISSUE_TITLE,
            "--label",
            triage_label(destination),
            "--body",
            issue_body(run, published),
        ]
        status = "opened"
    written = execute(destination, "gh", "issue", *command)
    if written.returncode != 0:
        return {"status": "failed", "detail": tail(written.stderr)}
    return {
        "status": status,
        "detail": written.stdout.strip() or f"#{number}",
    }


def update_issues(arguments: argparse.Namespace) -> dict[str, object]:
    """Bring each destination's issue in line with its run; it sends only `gh issue`."""
    results: list[dict[str, object]] = []
    for given in arguments.destination:
        destination = given.resolve()
        run = json.loads(read_record(destination, ".run.json"))
        try:
            result = update_issue(destination, run)
        except PreflightError as error:
            result = {"status": "failed", "detail": str(error)}
        entry: dict[str, object] = {"destination": str(destination), **result}
        record_json(destination, ".issue.json", entry)
        results.append(entry)
    return {"operation": "update-issue", "destinations": results}


def origin_default_tip(template_repo: Path) -> str:
    """The commit origin's default branch is at, read from origin and not this clone."""
    listed = git_output(template_repo, "ls-remote", "--symref", "origin", "HEAD")
    for line in listed.splitlines():
        commit, _, name = line.partition("\t")
        if name == "HEAD" and not commit.startswith("ref:"):
            return commit
    raise PreflightError("origin reports no default branch")


def check_due(arguments: argparse.Namespace) -> dict[str, object]:
    """Whether origin's default branch moved since the last batch run `mark`ed it.

    Read-only, for a schedule's precheck: `main` exits 1 on `due` false, so
    2, an origin that cannot be read, starts the run that then reports it.
    """
    template_repo = preflight.require_git_repository(
        arguments.template_repo, "template repository"
    )
    target = origin_default_tip(template_repo)
    marked = run_git(
        template_repo, "rev-parse", "--verify", "-q", MARK_REF, check=False
    ).stdout.strip()
    return {
        "operation": "update-due",
        "due": marked != target,
        "target": target,
        "marked": marked or None,
    }


def mark_run(arguments: argparse.Namespace) -> dict[str, object]:
    """Record the target a batch run finished at, for the next `due`."""
    template_repo = preflight.require_git_repository(
        arguments.template_repo, "template repository"
    )
    target = preflight.resolve_commit(template_repo, arguments.target)
    run_git(template_repo, "update-ref", MARK_REF, target)
    return {"operation": "update-mark", "target": target}


def recorded_commit(repository: str) -> str | None:
    """The commit a repository's `.repo-template.json` records; None without a record."""
    found = execute(Path.cwd(), "gh", "api", f"repos/{repository}/contents/{MANIFEST}")
    if found.returncode != 0 and "HTTP 404" in found.stderr:
        return None
    if found.returncode != 0:
        raise PreflightError(f"gh api {repository}: {tail(found.stderr)}")
    try:
        record = json.loads(base64.b64decode(json.loads(found.stdout)["content"]))
        return str(record["template"]["commit"])
    except (KeyError, TypeError, ValueError):
        return None


def list_eligible(arguments: argparse.Namespace) -> dict[str, object]:
    """Judge each non-archived repository's recorded commit against the target."""
    target = preflight.resolve_commit(arguments.template_repo, arguments.target)
    listed = execute(
        Path.cwd(),
        "gh",
        "repo",
        "list",
        arguments.owner,
        "--no-archived",
        "--limit",
        "1000",
        "--json",
        "nameWithOwner",
    )
    if listed.returncode != 0:
        raise PreflightError(f"gh repo list failed: {tail(listed.stderr)}")
    if arguments.clone:
        arguments.clone.mkdir(parents=True, exist_ok=True)
        (arguments.clone / "pytest.ini").write_text("", encoding="utf-8")
    repositories = []
    for entry in json.loads(listed.stdout):
        name = str(entry["nameWithOwner"])
        commit = recorded_commit(name)
        if commit is None:
            continue
        behind = run_git(
            arguments.template_repo,
            "merge-base",
            "--is-ancestor",
            commit,
            target,
            check=False,
        )
        verdict = (
            "current"
            if commit == target
            else "eligible"
            if behind.returncode == 0
            else "not-ancestor"
        )
        result: dict[str, object] = {
            "repository": name,
            "commit": commit,
            "verdict": verdict,
        }
        clone = arguments.clone / name.split("/")[-1] if arguments.clone else None
        if verdict == "eligible" and clone and not clone.exists():
            cloned = execute(Path.cwd(), "gh", "repo", "clone", name, str(clone))
            if cloned.returncode != 0:
                raise PreflightError(f"gh repo clone {name}: {tail(cloned.stderr)}")
            result["cloned"] = str(clone)
        repositories.append(result)
    return {"operation": "update-eligible", "repositories": repositories}


def verify_destination(destination: Path) -> dict[str, object]:
    record = Path(f"{destination}.publish.json")
    published = (
        json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
    )
    if published.get("status") != "published":
        detail = published.get("detail") or f"missing {record}"
        return {"status": "not-published", "detail": detail}
    url = published["detail"]
    # A failing check exits non-zero; its conclusions, read below, are the result.
    execute(destination, "gh", "pr", "checks", url, "--watch")
    viewed = execute(
        destination,
        "gh",
        "pr",
        "view",
        url,
        "--json",
        "number,url,baseRefName,headRefName,headRefOid,changedFiles,statusCheckRollup",
    )
    if viewed.returncode != 0:
        raise PreflightError(f"gh pr view failed: {tail(viewed.stderr)}")
    view = json.loads(viewed.stdout)
    manifest = json.loads(
        git_output(destination, "show", f"{view['headRefOid']}:.repo-template.json")
    )
    checks: dict[str, int] = {}
    for check in view["statusCheckRollup"]:
        # A commit status carries `state` where a check run carries the other two.
        key = (
            check.get("conclusion")
            or check.get("status")
            or check.get("state")
            or "UNKNOWN"
        )
        checks[key] = checks.get(key, 0) + 1
    return {
        "status": "verified",
        "pull_request": url,
        "base": view["baseRefName"],
        "head": view["headRefName"],
        "files": view["changedFiles"],
        "template_commit": manifest["template"]["commit"],
        "checks": checks,
    }


def verify(arguments: argparse.Namespace) -> dict[str, object]:
    """Read each published pull request's checks and recorded template commit."""
    results = []
    for given in arguments.destination:
        destination = given.resolve()
        try:
            result = verify_destination(destination)
        except (PreflightError, OSError, ValueError, KeyError) as error:
            result = {"status": "failed", "detail": str(error)}
        entry = {"destination": str(destination), **result}
        record_json(destination, ".verify.json", entry)
        results.append(entry)
    return {"operation": "update-verify", "destinations": results}


def settled(conclusion: str) -> bool:
    return conclusion.lower() in ("success", "skipped", "neutral")


def aggregate(found: dict[str, list[str]], total: int) -> str:
    """Each label with the destinations it applies to, `all` when every one does."""
    return (
        "; ".join(
            f"{label} ({'all' if len(names) == total else ', '.join(names)})"
            for label, names in found.items()
        )
        or "none"
    )


def render_report(arguments: argparse.Namespace) -> dict[str, object]:
    """Render the several-destinations Final report from each clone's records.

    Reconciliation, File list and Verification are aggregated across the
    destinations by path. What the records cannot settle is a
    `[[FILL: <name>]]` slot, listed under `slots`; a missing record fails.
    """
    destinations = [given.resolve() for given in arguments.destination]
    target = preflight.resolve_commit(arguments.template_repo, arguments.target)
    slots: list[str] = []

    def slot(name: str) -> str:
        slots.append(name)
        return f"[[FILL: {name}]]"

    rows: list[str] = []
    olds: list[str] = []
    applied: dict[str, list[str]] = {}
    current: dict[str, list[str]] = {}
    removed: dict[str, list[str]] = {}
    overridden: dict[str, list[str]] = {}
    merged: dict[str, list[str]] = {}
    authored: dict[str, list[str]] = {}
    drift: list[str] = []
    unavailable: list[str] = []
    cleanup: list[str] = []
    schedules: list[str] = []
    checks_passed = identical = total = on_target = 0
    finished = True
    left = False
    for destination in destinations:
        apply = json.loads(read_record(destination, ".apply.json"))
        proof = json.loads(read_record(destination, ".proof.json"))
        check = read_record(destination, ".check.txt")
        settings = read_record(destination, ".settings.txt")
        published = json.loads(read_record(destination, ".publish.json"))
        verified = json.loads(read_record(destination, ".verify.json"))
        name = str(apply["destination"]["repository"])
        olds.append(str(apply["template"]["recorded_commit"]))
        left = left or bool(apply["left"])
        passed = "FAIL" not in {
            word for line in check.splitlines() for word in line.split()
        }
        checks_passed += passed
        conclusions = verified.get("checks", {})
        finished = (
            finished
            and verified["status"] == "verified"
            and published["status"] == "published"
            and bool(conclusions)
            and all(settled(key) for key in conclusions)
        )
        on_target += verified.get("template_commit") == target
        ci = ", ".join(f"{key} {count}" for key, count in sorted(conclusions.items()))
        rows.append(
            f"| {name} | {published['detail']} | {verified.get('files', '-')} "
            f"| {'pass' if passed else 'FAIL'} | {ci or 'none'} |"
        )
        cleanup.append(
            f"- Left for the operator: {destination}: carries an open pull request"
            if published["status"] == "published"
            else f"- {slot(f'cleanup {name}')}"
        )
        schedules += [
            f"- {name}: {row}"
            for row in (
                published.get("schedules", [])
                if published["status"] == "published"
                else ["not reached (no pull request published)"]
            )
        ]
        identical += proof["identical"]
        total += proof["total"]
        paths = apply["applied_paths"]
        for path in paths.get("write", []):
            applied.setdefault(f"`{path}`", []).append(name)
        for path in paths.get("merge", []):
            merged.setdefault(f"`{path}`", []).append(name)
        for path in paths.get("already-current", []):
            current.setdefault(f"`{path}`", []).append(name)
        for entry in apply["removed"]:
            label = (
                f"move `{entry['old_path']}` -> `{entry['path']}`"
                if entry["action"] == "move"
                else f"{entry['action']} `{entry['path']}`"
            )
            removed.setdefault(label, []).append(name)
        for path in apply["pruned"]:
            removed.setdefault(f"prune `{path}`", []).append(name)
        for entry in apply["overridden"]:
            label = f"`{entry['path']}`: {entry['reason']}"
            overridden.setdefault(label, []).append(name)
        for path in proof["authored"]:
            authored.setdefault(f"`{path}`", []).append(name)
        found = [line.strip() for line in settings.splitlines()]
        drift += [f"{name}: {row}" for row in found if row.split()[1:2] == ["FAIL"]]
        unavailable += [
            f"{name}: {row}" for row in found if row.split()[1:2] == ["unavailable"]
        ]
    count = len(destinations)
    lines = [
        "## Repo Builder Result",
        "",
        f"- Status: {'finished' if finished else slot('status')}",
        "- Operation: update",
        f"- Template: `{', '.join(dict.fromkeys(olds))}` -> `{target}`",
        f"- Destinations: {count}",
        "",
        "| Repository | Pull request | Files | `scripts/check` | CI checks |",
        "| --- | --- | --- | --- | --- |",
        *rows,
        "",
        "### Reconciliation",
        f"- Applied: {aggregate(applied, count)}",
        f"- Already current: {aggregate(current, count)}",
        "- Preserved/Merged/Conflicted: "
        + (
            slot("preserved-merged-conflicted")
            if left
            else f"merged {aggregate(merged, count)}"
            if merged
            else "none"
        ),
        f"- Renamed/deleted: {aggregate(removed, count)}",
        f"- Overridden: {aggregate(overridden, count)}",
        "",
        "### File list",
        f"- Authored surface: {aggregate(authored, count)}",
        "",
        "### Repository settings",
        *[f"- Drift: {row}" for row in drift],
        *[f"- Unavailable: {row}" for row in unavailable],
        *(["- Drift: none found"] if not drift and not unavailable else []),
        "",
        "### Schedules",
        *schedules,
        "",
        "### Verification",
        f"- `scripts/check`: pass on {checks_passed}/{count} destinations",
        f"- Copied paths byte-identical to their source: {identical}/{total}",
        f"- Template commit on each head equals the target: {on_target}/{count}",
        "- Code review: skipped, as Reviewing the pull request directs",
        "",
        "### Cleanup",
        *cleanup,
        "",
        "### Pending action",
        (
            f"Review and merge the {count} pull requests."
            if finished
            else slot("pending-action")
        ),
        "",
    ]
    path = destinations[0].parent / "report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return {"operation": "update-report", "path": str(path), "slots": slots}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, handler, help_text in (
        ("apply", apply_update, "land the paths that need no judgment, staged"),
        ("proof", prove_copies, "split the staged diff into copies and authored"),
        ("advance", advance_commit, "rewrite template.commit to the target"),
        ("pr-body", render_pr_body, "render the pull-request body from the records"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        command.add_argument("--template-repo", type=Path, required=True)
        command.add_argument("--target", required=True, help="template ref or commit")
        command.add_argument("--destination", type=Path, required=True)
        command.set_defaults(handler=handler)
    several = subparsers.add_parser("run", help="run the mechanical steps over clones")
    several.add_argument("--template-repo", type=Path, required=True)
    several.add_argument("--target", required=True, help="template ref or commit")
    several.add_argument("--destination", type=Path, nargs="+", required=True)
    several.add_argument("--generated-by", required=True, help="model for the trailer")
    several.add_argument(
        "--schedule", help="the scheduled run this is, named in each body and record"
    )
    several.set_defaults(handler=run_update)
    pushing = subparsers.add_parser(
        "publish", help="push each ready clone and open its pull request"
    )
    pushing.add_argument("--destination", type=Path, nargs="+", required=True)
    pushing.set_defaults(handler=publish)
    filing = subparsers.add_parser(
        "issue", help="open, rewrite or close each destination's issue for its run"
    )
    filing.add_argument("--destination", type=Path, nargs="+", required=True)
    filing.set_defaults(handler=update_issues)
    asking = subparsers.add_parser(
        "due", help="exit 1 unless origin's default branch moved since the last mark"
    )
    asking.add_argument("--template-repo", type=Path, required=True)
    asking.set_defaults(handler=check_due)
    marking = subparsers.add_parser(
        "mark", help="record the target a batch run finished at"
    )
    marking.add_argument("--template-repo", type=Path, required=True)
    marking.add_argument("--target", required=True, help="template ref or commit")
    marking.set_defaults(handler=mark_run)
    listing = subparsers.add_parser(
        "eligible", help="list an owner's repositories behind the target"
    )
    listing.add_argument("--owner", required=True)
    listing.add_argument("--template-repo", type=Path, required=True)
    listing.add_argument("--target", required=True, help="template ref or commit")
    listing.add_argument("--clone", type=Path, help="clone each eligible one here")
    listing.set_defaults(handler=list_eligible)
    reading = subparsers.add_parser(
        "verify", help="read each published pull request's checks back"
    )
    reading.add_argument("--destination", type=Path, nargs="+", required=True)
    reading.set_defaults(handler=verify)
    reporting = subparsers.add_parser(
        "report", help="render the several-destinations Final report"
    )
    reporting.add_argument("--template-repo", type=Path, required=True)
    reporting.add_argument("--target", required=True, help="template ref or commit")
    reporting.add_argument("--destination", type=Path, nargs="+", required=True)
    reporting.set_defaults(handler=render_report)
    return parser


def main() -> int:
    arguments = build_parser().parse_args()
    try:
        result = arguments.handler(arguments)
    except PreflightError as error:
        preflight.fail(str(error))
    print(encode(result))
    return 1 if result.get("due") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
