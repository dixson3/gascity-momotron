"""Materialize an approved graph in one explicitly scoped Gas City rig store."""

import fcntl
import hashlib
import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


@dataclass
class _Issue:
    id: str
    fields: dict
    # Pairs in bd's stored direction (this issue depends on / tracks the target).
    edges: set[tuple[str, str]]


def _issues(city, rig, root_id, digest, tasks, prefix, convoy_spec=None):
    owner = {"schema": 1, "city": str(city), "rig": rig, "root_id": root_id}

    def issue_id(role, key=None):
        # Independent of digest. A second revision for the same root collides
        # with its original barrier and must prove the same approved identity.
        return f"{prefix}-mg{_hash([owner, role, key])[:32]}"

    by_key = {task["key"]: {"files": [], "type": "task", **task} for task in tasks}
    ids = {key: issue_id("task", key) for key in by_key}
    barrier_id = issue_id("barrier")
    convoy_id = issue_id("convoy")
    identity = {**owner, "digest": digest, "tasks_sha256": _hash(by_key)}
    convoy_title = f"Implementation convoy for {root_id}"
    convoy_description = ""
    convoy_data = {}
    if convoy_spec is not None:
        convoy_title = convoy_spec["title"]
        convoy_description = convoy_spec["description"]
        convoy_data["key"] = convoy_spec["key"]
        identity["convoy_sha256"] = _hash([convoy_data["key"], convoy_title, convoy_description])

    def issue(id_, role, title, issue_type, edges, *, description="", acceptance="", notes="", **data):
        return _Issue(id_, {
            "title": title, "issue_type": issue_type, "description": description,
            "acceptance_criteria": acceptance, "notes": notes,
            "metadata": {"momograph": {**identity, "role": role, **data}},
        }, edges)

    barrier = issue(barrier_id, "barrier", f"Materialize graph for {root_id}", "chore", set())
    ordered = [barrier]
    dependencies = {key: task["dependencies"] for key, task in by_key.items()}
    for key in TopologicalSorter(dependencies).static_order():
        task = by_key[key]
        edges = {("blocks", barrier_id), *(("blocks", ids[k]) for k in dependencies[key])}
        sections = []
        for heading, field in [("Verification", "verification"), ("Requirements", "requirements"), ("Files", "files")]:
            if task[field]:
                sections.append(heading + "\n" + "\n".join(f"- {line}" for line in task[field]))
        # bd has no built-in docs issue type. Preserve the approved kind in metadata.
        issue_type = "task" if task["type"] == "docs" else task["type"]
        ordered.append(issue(ids[key], "task", task["title"], issue_type, edges,
                             description=task["description"],
                             acceptance="\n".join(f"- {line}" for line in task["acceptance_criteria"]),
                             notes="\n\n".join(sections), task=task))
    convoy_edges = {("blocks", barrier_id), *(("tracks", id_) for id_ in ids.values())}
    ordered.append(issue(convoy_id, "convoy", convoy_title, "convoy", convoy_edges,
                         description=convoy_description, **convoy_data))
    if len({item.id for item in ordered}) != len(tasks) + 2:
        raise ValueError("duplicate graph key or generated bead ID")
    return ordered, ids


class _Store:
    def __init__(self, city, rig):
        self.city = city
        self.rig = rig

    def gc(self, *args):
        command = [os.environ.get("GC_BIN", "gc"), "--city", str(self.city), *args, "--json"]
        # gc can start a long-lived store daemon. Keep the lock in this process;
        # explicit create-only IDs reconcile a CLI write that outlives its caller.
        result = subprocess.run(command, cwd=self.city, stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"gc {args[0]} failed ({result.returncode}): "
                               f"{result.stderr.strip()} {result.stdout.strip()}".rstrip())
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError(f"gc {args[0]} returned invalid JSON") from exc

    def bd(self, *args):
        return self.gc("bd", "--rig", self.rig, *args)

    def snapshot(self, ids, *, existing=False):
        found = {}
        # Exact list filters probe for absent IDs without interpreting bd show
        # errors as absence. Show then reads complete typed edges and content.
        for start in range(0, len(ids), 64):
            chunk = ids[start:start + 64]
            if existing:
                rows = self.bd("list", "--all", "--limit=0", "--include-ephemeral", "--include-infra",
                               "--include-gates", "--include-templates", "--id=" + ",".join(chunk))
                present = [row["id"] for row in rows]
                if not set(present) <= set(chunk) or len(set(present)) != len(present):
                    raise ValueError("unexpected IDs in rig list")
                chunk = present
            if chunk:
                rows = self.bd("show", *chunk, "--brief-deps", "--include-dependents")
                returned = {row["id"]: row for row in rows}
                if set(returned) != set(chunk) or len(returned) != len(rows):
                    raise ValueError("rig readback returned missing, duplicate or unrelated IDs")
                found.update(returned)
        return found

    def create(self, issue, *, barrier):
        fields = issue.fields
        # bd 1.4 creates the issue and --deps in the same transaction. Never
        # emulate this with create followed by dep add, even on a retry.
        args = ["create", "--id=" + issue.id, "--storage-class=versioned",
                "--status=" + ("blocked" if barrier else "open"), "--type=" + fields["issue_type"],
                "--title=" + fields["title"], "--description=" + fields["description"],
                "--acceptance=" + fields["acceptance_criteria"], "--notes=" + fields["notes"],
                "--metadata=" + _json(fields["metadata"])]
        if issue.edges:
            names = {"blocks": "blocked-by", "tracks": "tracks"}
            args.append("--deps=" + ",".join(f"{names[kind]}:{target}" for kind, target in sorted(issue.edges)))
        if self.bd(*args).get("id") != issue.id:
            raise ValueError(f"create returned wrong ID for {issue.id}")

    def verify_convoy(self, convoy_id, members):
        view = self.gc("convoy", "status", convoy_id)
        children = [item["id"] for item in view["children"]]
        if (view.get("ok") is not True or view["convoy"]["id"] != convoy_id
                or sorted(children) != sorted(members)):
            raise ValueError(f"gc convoy membership mismatch for {convoy_id}")


def _edges(row, field, count_field):
    edges = [(edge["dependency_type"], edge["id"]) for edge in row.get(field, [])]
    if len(edges) != row[count_field] or len(set(edges)) != len(edges):
        raise ValueError(f"incomplete or duplicate {field} on {row['id']}")
    return set(edges)


def _verify(issues, rows, release_reason):
    """Verify an interrupted prefix or a complete graph. Never repair foreign data."""
    barrier = issues[0]
    if not rows:
        return False
    if barrier.id not in rows:
        raise ValueError("managed bead ID occupied without the graph barrier")
    gate = rows[barrier.id]
    released = gate["status"] == "closed"
    if released:
        if gate.get("close_reason") != release_reason or len(rows) != len(issues):
            raise ValueError("barrier closed without a complete graph release")
    elif gate["status"] != "blocked":
        raise ValueError(f"unexpected barrier status on {barrier.id}")

    incoming = {id_: set() for id_ in rows}
    for issue in issues:
        if issue.id not in rows:
            continue
        row = rows[issue.id]
        for key, expected in issue.fields.items():
            if key == "metadata":
                # The scheduler can add routing data as soon as the barrier closes.
                matches = row.get("metadata", {}).get("momograph") == expected["momograph"]
            else:
                matches = row.get(key, "") == expected
            if not matches:
                raise ValueError(f"{key} mismatch on {issue.id}")
        if not released and issue.id != barrier.id and (row["status"] != "open" or row.get("assignee")):
            raise ValueError(f"unexpected status or assignee before release on {issue.id}")
        if _edges(row, "dependencies", "dependency_count") != issue.edges:
            raise ValueError(f"dependency mismatch on {issue.id}")
        for kind, target in issue.edges:
            if target not in incoming:
                raise ValueError(f"missing dependency target {target}")
            incoming[target].add((kind, issue.id))
    # An unrelated dependent of the barrier could become runnable when it
    # closes. Check incoming edges too, up to the point of release. Downstream
    # workflows may legitimately reference these objects after the handoff.
    if not released:
        for id_, expected in incoming.items():
            if _edges(rows[id_], "dependents", "dependent_count") != expected:
                raise ValueError(f"unexpected dependent on {id_}")
    return released


def materialize(*, city: Path, rig: str, root_id: str, digest: str, tasks: list[dict], state_dir: Path,
                convoy_spec: Mapping[str, str] | None = None, release: bool = True) -> dict:
    """Return the verified rig convoy and local-key-to-ID mapping for an approved root."""
    city = city.resolve(strict=True)
    if not rig or not root_id or not digest:
        raise ValueError("materialization requires a pinned rig, root and digest")
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / ".beads-materialize.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        store = _Store(city, rig)
        prefix = store.bd("config", "get", "issue_prefix")["value"]
        if not isinstance(prefix, str) or not prefix:
            raise ValueError("rig store has no issue prefix")
        issues, ids = _issues(city, rig, root_id, digest, tasks, prefix, convoy_spec)
        barrier, convoy = issues[0], issues[-1]
        all_ids = [issue.id for issue in issues]
        reason = f"Verified implementation graph {digest} for {root_id}"
        rows = store.snapshot(all_ids, existing=True)
        released = _verify(issues, rows, reason)
        if len(rows) < len(issues):
            for issue in issues:
                if issue.id not in rows:
                    store.create(issue, barrier=issue.id == barrier.id)
            rows = store.snapshot(all_ids)
            released = _verify(issues, rows, reason)
        store.verify_convoy(convoy.id, ids.values())
        if release and not released:
            store.bd("close", barrier.id, "--reason=" + reason)
            gate = store.snapshot([barrier.id])[barrier.id]
            if gate["status"] != "closed" or gate.get("close_reason") != reason:
                raise ValueError(f"unconfirmed release of {barrier.id}")
        return {"convoy_id": convoy.id, "beads": ids}
