"""Integrate closed implementation anchors under graph.py's workflow lock.

``delivery.json`` is a create-only receipt for the initial integration. Review
repairs start from that delivery in a detached worktree. The review step must
CAS the branch forward, update gc.momotron.delivery_commit and obtain approval
for that exact commit. If a task result changes, stamp its full commit on the
closed anchor and include both its old and new commits in the reviewed history.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import archive_git, beads


def _git(repo, *args, allowed=(0,), env=None):
    # Ignore inherited GIT_DIR, index, identity, replacement refs and config
    # overrides. An object lookup in a partial clone must stay local as well.
    settings = {"PATH": os.environ.get("PATH", os.defpath),
                "LC_ALL": "C", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_OPTIONAL_LOCKS": "0",
                "GIT_NO_REPLACE_OBJECTS": "1", **(env or {})}
    result = subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
                             "-c", "core.fsmonitor=false", *args], env=settings, capture_output=True,
                            stdin=subprocess.DEVNULL, check=False)
    if result.returncode not in allowed:
        reason = os.fsdecode(result.stderr).strip() or f"exit {result.returncode}"
        raise ValueError(f"git {args[0]} in {repo}: {reason}")
    return os.fsdecode(result.stdout).removesuffix("\n"), result.returncode


def _commit(repo, oid, width):
    if not isinstance(oid, str) or not re.fullmatch(f"[0-9a-f]{{{width}}}", oid):
        raise ValueError(f"expected a full Git commit object ID, got {oid!r}")
    if _git(repo, "cat-file", "-t", oid)[0] != "commit":
        raise ValueError(f"{oid} is not a commit")
    return oid


def _ancestor(repo, older, newer):
    _, status = _git(repo, "merge-base", "--is-ancestor", older, newer, allowed=(0, 1))
    return not status


def _history(repo, planning, tips):
    # An ancestry check alone accepts a merge with a second, unrelated root
    # or a side branch forked before planning. Inspect every incoming parent.
    tips = sorted(set(tips))
    for tip in tips:
        if not _ancestor(repo, planning, tip):
            raise ValueError(f"{tip} does not descend from planning commit {planning}")
    lines, _ = _git(repo, "rev-list", "--parents", "--boundary", *tips, "^" + planning)
    for line in lines.splitlines():
        commit, *parents = line.split()
        if commit.startswith("-"):
            if commit[1:] != planning:
                raise ValueError(f"history enters from outside the planning baseline at {commit[1:]}")
        elif not parents:
            raise ValueError(f"unrelated root in delivery history: {commit}")


def _branch_head(repo, branch):
    ref = "refs/heads/" + branch
    _git(repo, "check-ref-format", ref)
    if _git(repo, "symbolic-ref", "--quiet", ref, allowed=(0, 1))[1] == 0:
        raise ValueError(f"feature ref is symbolic: {ref}")
    return _git(repo, "show-ref", "--verify", "--hash", ref)[0]


def _source_worktree(repo, common, raw):
    if not Path(raw).is_absolute():
        raise ValueError("source anchor lacks an absolute work_dir")
    path = Path(raw).resolve(strict=True)
    root, _ = _git(path, "rev-parse", "--show-toplevel")
    actual, _ = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(root).resolve() != path or path == repo or Path(actual).resolve() != common:
        raise ValueError(f"{path} must be a separate worktree of the rig repository")
    if _git(path, "status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=untracked")[0]:
        raise ValueError(f"dirty tracked work in {path}")
    return _git(path, "rev-parse", "--verify", "HEAD")[0]


def _read_receipt(path, expected_digest=None):
    try:
        raw = path.read_bytes()
        if expected_digest is not None and hashlib.sha256(raw).hexdigest() != expected_digest:
            raise ValueError("receipt bytes differ from the materialization digest")
        return json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not read {path.name}: {exc}") from exc


def _materialization(build):
    meta = build.meta
    receipt = _read_receipt(build.graph / "materialization.json", meta.get("gc.momotron.receipt_digest"))
    digest = meta.get("gc.momotron.materialized")
    convoy = meta.get("gc.build.implementation_convoy_id")
    if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or digest != meta.get("gc.momotron.approved") or digest != meta.get("gc.momotron.revision")
            or not convoy or convoy != meta.get("gc.input_convoy_id")):
        raise ValueError("workflow lacks matching approved revision and materialized convoy")
    identity = {"workflow": build.workflow, "rig": build.rig, "digest": digest, "convoy_id": convoy}
    if not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in identity.items()):
        raise ValueError("materialization receipt belongs to another workflow, revision, rig or convoy")
    mapping = receipt.get("beads")
    if (not isinstance(mapping, dict) or not mapping or not all(isinstance(v, str) and v for v in mapping.values())
            or len(set(mapping.values())) != len(mapping)):
        raise ValueError("materialization receipt lacks a unique mapping of tasks to beads")
    beads._Store(build.city, build.rig).verify_convoy(convoy, mapping.values())
    return identity, mapping


def _closed_anchor(row, bead_id, key, owner):
    if not isinstance(row, dict) or row.get("id") != bead_id or not isinstance(row.get("metadata"), dict):
        raise ValueError(f"materialized task identity mismatch on {bead_id}")
    data = row["metadata"]
    task = data.get("momograph")
    if (not isinstance(task, dict) or any(task.get(k) != v for k, v in owner.items())
            or not isinstance(task.get("task"), dict) or task["task"].get("key") != key):
        raise ValueError(f"materialized task identity mismatch on {bead_id}")
    if row.get("status") != "closed" or data.get("gc.outcome") != "pass":
        raise ValueError(f"implementation bead {bead_id} must be closed with gc.outcome=pass")
    return data


def _inputs(build, *, check_worktrees):
    repo = Path(build.repo).resolve(strict=True)
    identity, mapping = _materialization(build)
    meta = build.meta
    branch = meta.get("gc.momotron.archive_branch")
    if branch != "feature/momotron-" + build.workflow:
        raise ValueError("archive branch is not the pack-owned feature branch for this workflow")
    format_name, _ = _git(repo, "rev-parse", "--show-object-format")
    width = {"sha1": 40, "sha256": 64}[format_name]
    planning = _commit(repo, meta.get("gc.momotron.planning_commit"), width)
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")[0]).resolve()
    owner = {"city": str(Path(build.city).resolve()), "rig": build.rig, "root_id": build.workflow,
             "digest": identity["digest"], "role": "task"}
    pins = {}
    worktrees = {}
    for key, bead_id in sorted(mapping.items()):
        data = _closed_anchor(build.issue(bead_id), bead_id, key, owner)
        pin = _commit(repo, data.get("gc.momotron.result_commit"), width)
        pins[bead_id] = pin
        if check_worktrees:
            path = data.get("work_dir")
            if not isinstance(path, str):
                raise ValueError(f"implementation bead {bead_id} is missing its source work_dir")
            if path not in worktrees:
                worktrees[path] = _source_worktree(repo, common, path)
            if not _ancestor(repo, pin, worktrees[path]):
                raise ValueError(f"pinned commit {pin} is not in the source worktree history for {bead_id}")
    return {**identity, "branch": branch, "planning_commit": planning, "source_commits": pins}


def _merge(repo, head, task, bead_id, workflow):
    if _ancestor(repo, head, task):
        return task
    result, status = _git(repo, "merge-tree", "--write-tree", "--no-messages", head, task, allowed=(0, 1))
    if status:
        raise ValueError(f"merge conflict integrating {bead_id} ({task}) into {head}")
    # Fix the identity, time and message so a lost acknowledgement or two
    # independent callers compute precisely the same merge object.
    times, _ = _git(repo, "show", "--no-patch", "--format=%ct", head, task)
    date = "@" + str(max(map(int, times.splitlines()))) + " +0000"
    author = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
              for field, value in (("NAME", "Momotron"), ("EMAIL", "momotron@localhost"), ("DATE", date))}
    return _git(repo, "commit-tree", "--no-gpg-sign", result, "-p", head, "-p", task,
                "-m", f"Integrate {bead_id} for {workflow}", env=author)[0]


def _initial(build, inputs):
    repo = build.repo
    pins = inputs["source_commits"]
    head = inputs["planning_commit"]
    _history(repo, head, pins.values())
    # Shared drains and dependent tasks can pin several points on the same
    # line. Merge only maximal tips, retaining all pins in the receipt.
    tips = set(_git(repo, "merge-base", "--independent", *sorted(set(pins.values())))[0].splitlines())
    for bead_id, task in pins.items():
        if task in tips:
            tips.remove(task)
            head = _merge(repo, head, task, bead_id, build.workflow)
    return {**inputs, "head": head}


def _save_receipt(path, receipt):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as handle:
        tmp = Path(handle.name)
        try:
            json.dump(receipt, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            try:
                os.link(tmp, path)  # Publish only into an empty slot, including on retry.
            except FileExistsError:
                if _read_receipt(path) != receipt:
                    raise ValueError("initial delivery receipt conflicts with the closed task pins") from None
        finally:
            tmp.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def integrate(build) -> dict:
    """CAS the unoccupied local feature branch and stamp its initial delivery."""
    if build.meta.get("gc.momotron.delivery_commit"):
        return verify_delivery(build)
    path = build.graph / "delivery.json"
    stored = _read_receipt(path) if path.exists() else None
    branch = "feature/momotron-" + build.workflow
    current = _branch_head(build.repo, branch)
    # A CAS can succeed before the root stamp. Its saved receipt lets us
    # recover even if the worker checkouts have since been retired.
    reached = isinstance(stored, dict) and stored.get("head") == current
    inputs = _inputs(build, check_worktrees=not reached)
    receipt = _initial(build, inputs)
    head, planning = receipt["head"], receipt["planning_commit"]
    if current != planning and not (reached and current == head):
        raise ValueError(f"unexpected feature branch head {current}; expected the planning commit or recorded delivery")
    common = Path(_git(build.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")[0])
    protected = {getattr(build, "default_branch", "").casefold(),
                 build.meta.get("gc.momotron.archive_base_branch", "").casefold()}
    archive_git._check_destination(common, branch, protected)
    _save_receipt(path, receipt)
    # The receipt precedes the CAS, which precedes the root stamp. Each step
    # may be replayed after the preceding step succeeds and its reply is lost.
    archive_git._publish(common, branch, current, head, protected)
    build.stamp({"gc.momotron.delivery_commit": head})
    return {**receipt, "branch_head": head}


def verify_delivery(build, *, final_commit=None) -> dict:
    """Verify live task pins against the recorded delivery, even after worker cleanup.

    A successfully archived branch has exactly one final child of the reviewed
    commit. If its metadata write was interrupted, the archiver may supply its
    independently validated final object ID to reconcile that transaction.
    ``head`` always identifies the delivery; ``branch_head`` is the CAS input.
    """
    inputs = _inputs(build, check_worktrees=False)
    initial = _read_receipt(build.graph / "delivery.json")
    if (not isinstance(initial, dict) or any(initial.get(k) != v for k, v in inputs.items() if k != "source_commits")
            or not isinstance(initial.get("source_commits"), dict)
            or initial["source_commits"].keys() != inputs["source_commits"].keys()):
        raise ValueError("initial delivery receipt identity mismatch")
    planning = inputs["planning_commit"]
    repo = build.repo
    width = len(planning)
    head = _commit(repo, build.meta.get("gc.momotron.delivery_commit"), width)
    initial_head = _commit(repo, initial.get("head"), width)
    _history(repo, planning, [head])
    if not _ancestor(repo, initial_head, head):
        raise ValueError("reviewed delivery omits the initial integration")
    for bead_id, pin in inputs["source_commits"].items():
        original = _commit(repo, initial["source_commits"][bead_id], width)
        if not (_ancestor(repo, planning, original) and _ancestor(repo, original, initial_head)
                and _ancestor(repo, planning, pin) and _ancestor(repo, pin, head)):
            raise ValueError(f"delivery does not contain the pinned task history for {bead_id}")
    branch_head = _branch_head(repo, inputs["branch"])
    stamped_final = build.meta.get("gc.momotron.final_commit")
    if final_commit is not None and stamped_final and final_commit != stamped_final:
        raise ValueError("supplied final archive differs from the workflow final commit")
    final = stamped_final or final_commit
    if final is not None:
        final = _commit(repo, final, width)
        if (branch_head != final or _git(repo, "show", "--no-patch", "--format=%P", final)[0] != head):
            raise ValueError("final archive must be the feature tip and a direct child of the reviewed delivery")
    elif branch_head != head:
        raise ValueError(f"feature branch head {branch_head} differs from recorded delivery {head}")
    return {**inputs, "head": head, "branch_head": branch_head}
