"""Freeze and verify local task graphs. Call every public API under the run flock.

The caller owns the run directory and its ancestors. Only trusted local code may
write the journal. It detects corruption and incomplete commits, and does not
provide authentication against its owner. An event directory becomes visible in
one rename. HEAD anchors the committed prefix; replay completes an interrupted
HEAD update only after validating every file in the journal.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import yaml


class ArtifactError(ValueError):
    """Invalid graph, binding, evidence, or on-disk journal."""


_LANES = ("implementation", "test-risk")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_MAX_BYTES = 4 * 1024 * 1024
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_GENESIS = "0" * 64
_NONCOVERED = ("not_applicable", "deferred", "blocked", "out_of_scope", "superseded")


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _json(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", value):
        raise ArtifactError(f"{label} must be nonempty text")
    return value


def _key(value, label):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ArtifactError(f"invalid {label}: {value!r}")
    return value


def _digest(value):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ArtifactError("invalid SHA-256 digest")
    return value


def _lane(value):
    if value not in _LANES:
        raise ArtifactError(f"invalid review lane: {value!r}")
    return value


def _mapping(value, label, required=(), optional=()):
    if not isinstance(value, dict):
        raise ArtifactError(f"{label} must be a mapping")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing or extra:
        raise ArtifactError(f"{label}: missing {sorted(missing)}, unexpected {sorted(extra)}")
    return value


def _list(value, label, *, empty=False):
    if not isinstance(value, list) or (not empty and not value):
        raise ArtifactError(f"invalid list for {label}")
    return value


def _strings(value, label, *, empty=False, keys=False):
    items = _list(value, label, empty=empty)
    for item in items:
        (_key if keys else _text)(item, label)
    if len(set(items)) != len(items):
        raise ArtifactError(f"duplicate {label}")
    return items


class _Loader(yaml.SafeLoader):
    """Plain YAML with unique string keys and bounded, unshared trees."""

    def __init__(self, stream):
        super().__init__(stream)
        self.depth = 0
        self.nodes = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if getattr(event, "anchor", None) or getattr(event, "tag", None):
            raise ArtifactError("YAML anchors, aliases and explicit tags are not supported")
        self.depth += 1
        self.nodes += 1
        if self.depth > 48 or self.nodes > 80000:
            raise ArtifactError("YAML exceeds document limits")
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ArtifactError(f"invalid or duplicate YAML key: {key!r}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _yaml(text):
    try:
        value = yaml.load(text, Loader=_Loader)
    except (yaml.YAMLError, ValueError, OverflowError) as exc:
        raise ArtifactError(f"invalid YAML: {exc}") from exc
    if not isinstance(value, dict):
        raise ArtifactError("expected a YAML mapping")
    return value


def _markdown(raw, label):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ArtifactError(f"{label} must be UTF-8") from exc
    return _text(text, label).replace("\r\n", "\n").replace("\r", "\n")


def _coverage_record(record, *, require_status):
    if not isinstance(record, dict):
        raise ArtifactError("expected a requirement coverage record")
    rid = _key(record.get("id"), "requirement ID")
    status = record.get("status", None if require_status else "covered")
    if status not in ("covered", *_NONCOVERED):
        raise ArtifactError(f"invalid coverage status for {rid}")
    result = {"id": rid, "status": status}
    if "rationale" in record or status != "covered":
        result["rationale"] = _text(record.get("rationale"), "coverage rationale")
    return result


def _requirements(raw, rig):
    text = _markdown(raw, "requirements")
    match = re.match(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", text, re.M | re.S)
    if not match:
        raise ArtifactError("missing requirements frontmatter")
    meta = _yaml(match[1])
    if meta.get("rig", rig) != rig:
        raise ArtifactError("requirements rig mismatch")
    if "trace" in meta:
        trace = meta["trace"]
        if not isinstance(trace, dict):
            raise ArtifactError("requirements trace must be a mapping")
        records = _list(trace.get("coverage"), "trace.coverage")
        canonical = [_coverage_record(r, require_status=True) for r in records]
    else:
        fields = meta.keys() & {"requirements", "requirement_ids"}
        if len(fields) != 1:
            raise ArtifactError("frontmatter requires a canonical requirement ID list")
        records = _list(meta[fields.pop()], "canonical requirements")
        canonical = [_coverage_record({"id": r} if isinstance(r, str) else r, require_status=False) for r in records]
    by_id = {r["id"]: r for r in canonical}
    if len(by_id) != len(canonical):
        raise ArtifactError("duplicate canonical requirement ID")
    return by_id


def _fenced_yaml(raw, title):
    text = _markdown(raw, "graph")
    headings = list(re.finditer(r"^## " + re.escape(title) + r"[ \t]*$", text, re.M))
    if len(headings) != 1:
        raise ArtifactError(f"expected exactly one {title} heading")
    heading = headings[0]
    fence = ""
    for line in text[:heading.start()].splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
    match = re.match(r"\n(?:[ \t]*\n)*```ya?ml[ \t]*\n(.*?)^```([^\n]*)", text[heading.end():], re.M | re.S)
    if fence or not match or match[2].strip():
        raise ArtifactError(f"expected a fenced YAML block under {title}")
    return _yaml(match[1])


def _payload(raw):
    return _fenced_yaml(raw, "Bead Creation Payload")


def pilot_predictions(raw, tasks, candidate):
    packet = _mapping(_fenced_yaml(raw, "Worker Predictions"), "predictions", ["candidate", "tasks"])
    if packet["candidate"] != candidate:
        raise ArtifactError("prediction candidate differs from the configured pilot candidate")
    keys = [task["key"] for task in tasks]
    rows = _mapping(packet["tasks"], "task predictions", keys)
    for key, row in rows.items():
        _mapping(row, key, ["outcome", "reason"])
        if row["outcome"] not in ("unassisted", "needs-help", "needs-replanning"):
            raise ArtifactError(f"invalid predicted outcome for {key}")
        _text(row["reason"], f"prediction reason for {key}")
    return packet


def _coverage(canonical, assigned, coverage):
    if not isinstance(coverage, dict) or coverage.keys() - canonical.keys():
        raise ArtifactError("coverage contains an unknown requirement or is not a mapping")
    result = []
    for rid, source in canonical.items():
        entry = source
        if rid in coverage:
            override = _mapping(coverage[rid], rid, ["status"], ["rationale"])
            entry = _coverage_record({"id": rid, **override}, require_status=True)
            if source["status"] != "covered" and source["status"] != entry["status"]:
                raise ArtifactError(f"coverage contradicts canonical status for {rid}")
        if (rid in assigned) != (entry["status"] == "covered"):
            raise ArtifactError(f"missing or contradictory bead coverage for {rid}")
        result.append(entry)
    return result


def _dispositions(entries, reviews):
    expected = {(lane, f["id"]): f for lane, review in reviews.items() for f in review["findings"]}
    for entry in _list(entries, "dispositions", empty=True):
        _mapping(entry, "disposition", ["lane", "id", "disposition", "rationale"])
        pair = (_lane(entry["lane"]), _key(entry["id"], "finding ID"))
        finding = expected.pop(pair, None)
        if finding is None:
            raise ArtifactError(f"unknown or repeated finding disposition: {pair}")
        _text(entry["rationale"], "disposition rationale")
        if entry["disposition"] == "addressed":
            continue
        if entry["disposition"] != "deferred" or finding["severity"] == "blocker":
            raise ArtifactError(f"invalid disposition for {pair}")
    if expected:
        raise ArtifactError(f"missing finding dispositions for {sorted(expected)}")


def _validate_graph(graph, requirements, rig, workflow, reviews):
    canonical = _requirements(requirements, rig)
    payload = _mapping(_payload(graph), "payload", ["target_rig", "convoys"], ["coverage", "dispositions", "workflow"])
    if payload["target_rig"] != rig or payload.get("workflow", workflow) != workflow:
        raise ArtifactError("graph target rig or workflow mismatch")
    convoys = _list(payload["convoys"], "convoys")
    if len(convoys) != 1:
        raise ArtifactError("expected one root convoy")
    convoy = _mapping(convoys[0], "convoy", ["key", "title", "description", "beads"])
    root_key = _key(convoy["key"], "convoy key")
    _text(convoy["title"], "convoy title")
    _text(convoy["description"], "convoy description")
    deps = {}
    assigned = set()
    tasks = []
    required = ["key", "title", "description", "dependencies", "acceptance_criteria", "verification", "requirements"]
    for task in _list(convoy["beads"], "beads"):
        _mapping(task, "bead", required, ["files", "type"])
        key = _key(task["key"], "bead key")
        if key == root_key or key in deps:
            raise ArtifactError(f"duplicate graph key {key}")
        _text(task["title"], "bead title")
        _text(task["description"], "bead description")
        if task.get("type", "task") not in ("task", "feature", "bug", "chore"):
            raise ArtifactError("invalid bead type")
        for label in ("acceptance_criteria", "verification"):
            _strings(task[label], label)
        refs = _strings(task["requirements"], "bead requirements", keys=True)
        if set(refs) - canonical.keys():
            raise ArtifactError(f"unknown requirement in {key}")
        assigned.update(refs)
        deps[key] = _strings(task["dependencies"], "dependencies", empty=True, keys=True)
        for path in _strings(task.get("files", []), "files", empty=True):
            if "\\" in path or re.match(r"[A-Za-z]:", path) or any(p in ("", ".", "..") for p in path.split("/")):
                raise ArtifactError(f"invalid repository-relative file: {path!r}")
        tasks.append({"files": [], "type": "task", **task})
    for key, links in deps.items():
        if set(links) - deps.keys():
            raise ArtifactError(f"unknown dependency in {key}")
    try:
        TopologicalSorter(deps).prepare()
    except CycleError as exc:
        raise ArtifactError("dependency cycle") from exc
    coverage = _coverage(canonical, assigned, payload.get("coverage", {}))
    _dispositions(payload.get("dispositions", []), reviews)
    identity = {field: convoy[field] for field in ("key", "title", "description")}
    return identity, tasks, coverage


def _verdict(raw, bindings, lane):
    report = _mapping(_yaml(_markdown(raw, "report")), "review report",
                      [*bindings, "lane", "verdict", "findings"], ["summary"])
    if any(report[k] != v for k, v in bindings.items()) or report["lane"] != lane:
        raise ArtifactError("review binding mismatch")
    if "summary" in report:
        _text(report["summary"], "review summary")
    verdict = report["verdict"]
    if verdict not in ("accept", "revise"):
        raise ArtifactError("invalid review verdict")
    seen = set()
    for finding in _list(report["findings"], "findings", empty=(verdict == "accept")):
        _mapping(finding, "finding", ["id", "severity", "message"])
        fid = _key(finding["id"], "finding ID")
        if fid in seen or finding["severity"] not in ("blocker", "advisory"):
            raise ArtifactError("duplicate finding or invalid severity")
        if finding["severity"] == "blocker" and verdict == "accept":
            raise ArtifactError("accept verdict has a blocker")
        seen.add(fid)
        _text(finding["message"], "finding message")
    return report


@contextmanager
def _directory(parent, name, *, create=False, owned=False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        else:
            os.fsync(parent)
    fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if owned and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise ArtifactError(f"unsafe journal directory: {name}")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _path_directory(path):
    # Open each component relative to its already-open parent. A symlink to a
    # directory is as significant as one replacing the leaf file.
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ArtifactError(f"parent traversal in path: {path}")
    fd = os.open(path.anchor, _DIR_FLAGS)
    try:
        for name in path.parts[1:]:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(parent, name, *, sealed=False):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_BYTES:
            raise ArtifactError(f"unsafe or oversized file: {name}")
        if sealed and (info.st_uid != os.geteuid() or info.st_mode & 0o222):
            raise ArtifactError(f"unsealed journal file: {name}")
        raw = stream.read(_MAX_BYTES + 1)
        end = os.fstat(fd)
        if len(raw) != info.st_size or end.st_ctime_ns != info.st_ctime_ns:
            raise ArtifactError(f"file changed during read: {name}")
        return raw


def _input(path):
    path = Path(path)
    try:
        with _path_directory(path.parent) as parent:
            return _read(parent, path.name)
    except OSError as exc:
        raise ArtifactError(f"cannot read input {path}: {exc}") from exc


def _write(parent, name, raw):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fchmod(fd, 0o400)
        os.fsync(fd)


def _head(parent, seq, tip):
    temp = ".head-" + secrets.token_hex(16)
    _write(parent, temp, _json({"sequence": seq, "tip": tip}))
    os.replace(temp, "HEAD", src_dir_fd=parent, dst_dir_fd=parent)
    os.fsync(parent)


@dataclass
class _History:
    sequence: int = 0
    tip: str = _GENESIS
    seen: set = field(default_factory=set)
    current: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    reviews: dict = field(default_factory=dict)
    reports: dict = field(default_factory=dict)
    review_events: dict = field(default_factory=dict)
    convoy: dict = field(default_factory=dict)
    tasks: list = field(default_factory=list)
    coverage: list = field(default_factory=list)
    revision_event: int = 0

    def bindings(self):
        return {k: self.current[k] for k in ("digest", "requirements_digest", "plan_digest")}

    def require_latest(self, digest):
        if self.current.get("digest") != _digest(digest):
            raise ArtifactError("requested graph is not the latest revision")

    def revision(self, sources, rig, workflow):
        _text(rig, "rig")
        _text(workflow, "workflow")
        graph, req, plan = (sources[name] for name in ("graph.md", "requirements.md", "plan.md"))
        _markdown(plan, "plan")
        digest = _hash(graph)
        if digest in self.seen:
            raise ArtifactError("graph digest already used for a revision")
        convoy, tasks, coverage = _validate_graph(graph, req, rig, workflow, self.reviews)
        self.current = {"digest": digest, "requirements_digest": _hash(req), "plan_digest": _hash(plan),
                        "rig": rig, "workflow": workflow}
        self.sources = sources
        self.seen.add(digest)
        self.reviews = {}
        self.reports = {}
        self.review_events = {}
        self.convoy = convoy
        self.tasks = tasks
        self.coverage = coverage
        self.revision_event = self.sequence + 1
        return {"kind": "revision", **self.current}

    def review(self, raw, lane):
        if not self.current or _lane(lane) in self.reports:
            raise ArtifactError("review is missing a revision or the lane is already sealed")
        bindings = self.bindings()
        report = _verdict(raw, bindings, lane)
        self.reviews[lane] = report
        self.reports[lane] = raw
        self.review_events[lane] = self.sequence + 1
        return {"kind": "review", **bindings, "lane": lane, "report_digest": _hash(raw)}

    def manifest(self, event):
        return _json({"sequence": self.sequence + 1, "previous": self.tip, **event})

    def advance(self, manifest):
        self.sequence += 1
        self.tip = _hash(manifest)

    def result(self, root):
        journal = Path(root).absolute() / "task-graph" / "journal"
        graph = journal / f"{self.revision_event:08d}" / "graph.md"
        reviews = {
            lane: {**report, "report_digest": _hash(self.reports[lane]),
                   "report_path": str(journal / f"{self.review_events[lane]:08d}" / "report.yaml")}
            for lane, report in self.reviews.items()
        }
        accepted = all(reviews.get(lane, {}).get("verdict") == "accept" for lane in _LANES)
        return {**self.current, "revision": len(self.seen), "graph_path": str(graph),
                "convoy": self.convoy, "tasks": self.tasks, "coverage": self.coverage,
                "reviews": reviews, "approved": accepted}


def _entries(parent):
    try:
        return os.listdir(parent)
    except OSError as exc:
        raise ArtifactError(f"cannot enumerate journal directory: {exc}") from exc


def _record(parent, name):
    raw = _read(parent, name, sealed=True)
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or _json(value) != raw:
            raise ArtifactError(f"invalid journal record: {name}")
    except (RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise ArtifactError(f"invalid journal record {name}: {exc}") from exc
    return value, raw


def _replay(parent, create):
    names = set(_entries(parent))
    events = sorted(n for n in names if re.fullmatch(r"[0-9]{8}", n))
    if any(not re.fullmatch(r"\.(head|stage)-[a-f0-9]{32}", n) for n in names.difference(events, {"HEAD"})):
        raise ArtifactError("unexpected entry in task graph journal")
    state = _History()
    if "HEAD" not in names:
        if events:
            raise ArtifactError("missing task graph journal HEAD")
        if not create:
            return state
        _head(parent, 0, _GENESIS)
    head, _ = _record(parent, "HEAD")
    _mapping(head, "HEAD", ["sequence", "tip"])
    seq = head["sequence"]
    if type(seq) is not int or not 0 <= seq <= len(events):
        raise ArtifactError("missing journal event")
    _digest(head["tip"])
    if seq == 0 and head["tip"] != _GENESIS:
        raise ArtifactError("incorrect genesis anchor")
    for ordinal, name in enumerate(events, 1):
        if name != f"{ordinal:08d}":
            raise ArtifactError("gap in task graph journal")
        with _directory(parent, name, owned=True) as entry:
            obj, manifest = _record(entry, "manifest.json")
            if obj.get("kind") == "revision":
                files = ("graph.md", "requirements.md", "plan.md")
                sources = {f: _read(entry, f, sealed=True) for f in files}
                event = state.revision(sources, obj.get("rig"), obj.get("workflow"))
            elif obj.get("kind") == "review":
                files = ("report.yaml",)
                event = state.review(_read(entry, files[0], sealed=True), obj.get("lane"))
            else:
                raise ArtifactError("unknown journal event kind")
            if set(_entries(entry)) != {*files, "manifest.json"} or state.manifest(event) != manifest:
                raise ArtifactError("event evidence does not match its manifest")
        state.advance(manifest)
        if ordinal == seq and state.tip != head["tip"]:
            raise ArtifactError("journal tip mismatch")
    if seq < state.sequence:
        # The event was published before the previous process could update HEAD.
        os.fsync(parent)
        _head(parent, state.sequence, state.tip)
    return state


@contextmanager
def _journal(root, *, create=False, missing_ok=False):
    with ExitStack() as opened:
        try:
            run = opened.enter_context(_path_directory(root))
            artifacts = opened.enter_context(_directory(run, "task-graph", create=create, owned=True))
            parent = opened.enter_context(_directory(artifacts, "journal", create=create, owned=True))
        except FileNotFoundError as exc:
            if missing_ok:
                yield None, _History()
                return
            raise ArtifactError("missing task graph journal") from exc
        except OSError as exc:
            raise ArtifactError(f"cannot open task graph journal: {exc}") from exc
        try:
            state = _replay(parent, create)
        except OSError as exc:
            raise ArtifactError(f"cannot read task graph evidence: {exc}") from exc
        yield parent, state


def _publish(parent, state, event, files):
    ordinal = state.sequence + 1
    if ordinal > 99_999_999:
        raise ArtifactError("journal full")
    name = f"{ordinal:08d}"
    if name in _entries(parent):
        raise ArtifactError("journal event collision")
    stage = ".stage-" + secrets.token_hex(16)
    manifest = state.manifest(event)
    try:
        os.mkdir(stage, 0o700, dir_fd=parent)
        with _directory(parent, stage, owned=True) as entry:
            for filename, raw in files.items():
                _write(entry, filename, raw)
            _write(entry, "manifest.json", manifest)
            os.fsync(entry)
        os.rename(stage, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
        state.advance(manifest)
        _head(parent, state.sequence, state.tip)
    except OSError as exc:
        raise ArtifactError(f"cannot commit journal event {ordinal}: {exc}") from exc


def freeze(root: Path, draft: Path, requirements: Path, plan: Path, rig: str, workflow: str, *, candidate="") -> dict:
    """Publish the exact input bytes, or return an identical latest revision."""
    sources = {"graph.md": _input(draft), "requirements.md": _input(requirements), "plan.md": _input(plan)}
    with _journal(root, create=True) as (parent, state):
        if state.sources == sources and state.current["rig"] == rig and state.current["workflow"] == workflow:
            if candidate:
                pilot_predictions(sources["graph.md"], state.tasks, candidate)
            return state.result(root)
        event = state.revision(sources, rig, workflow)
        if candidate:
            pilot_predictions(sources["graph.md"], state.tasks, candidate)
        _publish(parent, state, event, sources)
        return state.result(root)


def submit(root: Path, digest: str, lane: str, report: Path) -> dict:
    """Seal one exact YAML report per review lane for the latest revision."""
    _lane(lane)
    raw = _input(report)
    with _journal(root) as (parent, state):
        state.require_latest(digest)
        if state.reports.get(lane) != raw:
            event = state.review(raw, lane)
            _publish(parent, state, event, {"report.yaml": raw})
        return {**state.reviews[lane], "report_digest": _hash(raw)}


def latest(root: Path) -> dict | None:
    """Recover the latest committed graph and verdicts, or None before the first freeze."""
    with _journal(root, missing_ok=True) as (_, state):
        return state.result(root) if state.current else None


def approved(root: Path, digest: str, requirements: Path, plan: Path, rig: str, workflow: str, *, candidate="") -> dict:
    """Return the verified in-memory task snapshot for use under the caller's lock."""
    with _journal(root) as (_, state):
        state.require_latest(digest)
        if state.current["rig"] != rig or state.current["workflow"] != workflow:
            raise ArtifactError("approved graph rig or workflow mismatch")
        if _input(requirements) != state.sources["requirements.md"] or _input(plan) != state.sources["plan.md"]:
            raise ArtifactError("approved graph source bytes changed")
        if candidate:
            pilot_predictions(state.sources["graph.md"], state.tasks, candidate)
        for lane in _LANES:
            if state.reviews.get(lane, {}).get("verdict") != "accept":
                raise ArtifactError(f"missing accept verdict for {lane}")
        return state.result(root)
