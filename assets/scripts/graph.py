# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Gas City command for the build-reviewed-graph workflow."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import yaml

from momograph import archive, artifacts, beads, delivery


FORMULA = "build-reviewed-graph"


def gc(city, *args):
    command = [os.environ.get("GC_BIN", "gc"), "--city", str(city), *args]
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"{args[0]} exited {result.returncode}")
    return result.stdout


def decode(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid Gas City JSON or graph state: {error}") from error


def atomic_write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def under(base, raw):
    if not raw:
        raise ValueError(f"missing artifact path under {base}")
    path = (base / raw).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"{path} is outside {base}")
    return path


class Build:
    def __init__(self, city, step_id):
        self.city = city
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]+", step_id):
            raise ValueError("a claimed workflow step ID is required via --step or GC_BEAD_ID")
        rigs = decode(gc(city, "rig", "list", "--json"))["rigs"]
        candidates = [r for r in rigs if r.get("prefix") and step_id.startswith(r['prefix'] + '-') and not r.get('hq')]
        if len(candidates) != 1:
            raise ValueError("the claimed step must belong to one registered project rig")
        self.rig = candidates[0]["name"]
        self.default_branch = candidates[0].get("default_branch") or ""
        self.repo = Path(candidates[0]["path"]).resolve(strict=True)
        self.step = self.metadata(step_id)
        self.workflow = self.step.get("gc.root_bead_id", "")
        if not self.workflow:
            raise ValueError(f"{step_id} is missing its workflow root")
        self.meta = self.metadata(self.workflow)
        if self.meta.get("gc.formula_name") != FORMULA:
            raise ValueError(f"{step_id} is not a {FORMULA} workflow step")
        self.root = under(self.repo, self.meta.get("gc.var.artifact_root"))
        if self.root == self.repo:
            raise ValueError("artifact_root must be a build directory within the rig")
        self.requirements = self.artifact("requirements")
        self.plan = self.artifact("plan")
        self.decomposition = self.artifact("decomposition")
        self.graph = under(self.root, "task-graph")
        if (not self.decomposition.is_relative_to(self.root) or self.decomposition.is_relative_to(self.graph)
                or self.decomposition in (self.requirements, self.plan)):
            raise ValueError("decomposition output must be distinct from the inputs and graph archive, under artifact_root")

    def issue(self, issue):
        result = decode(gc(self.city, "bd", "--rig", self.rig, "show", issue, "--json"))
        row = result[0] if isinstance(result, list) else result
        if row["id"] != issue:
            raise ValueError(f"unexpected issue returned for {issue}")
        return row

    def metadata(self, issue):
        return self.issue(issue).get("metadata") or {}

    def stamp(self, fields):
        args = ["bd", "--rig", self.rig, "update", self.workflow]
        for key, value in fields.items():
            args.extend(["--set-metadata", f"{key}={value}"])
        gc(self.city, *args)
        self.meta.update(fields)

    def artifact(self, key):
        return under(self.repo, self.meta.get(f"gc.build.{key}_path"))

    def ensure_pack(self):
        status = decode(gc(self.city, "import", "status", "--json"))
        item = next((entry for entry in status["imports"] if entry["name"] == "pack:momotron"), None)
        if item is None:
            raise ValueError("install this pack under the city import name 'momotron'")
        commit = (item.get("pin") or {}).get("commit")
        if not commit and item.get("kind") != "path":
            raise ValueError("remote momotron import is missing a locked commit")
        source = Path(__file__).resolve().parents[2] / "formulas" / f"{FORMULA}.formula.toml"
        if Path(self.meta.get("gc.formula_source", "")).resolve() != source:
            raise ValueError("workflow was cooked from a different pack revision or formula override")
        commit = commit or "local-development"
        provenance = {"pack_commit": commit, "workflow": self.workflow, "rig": self.rig}
        candidate = self.meta.get("gc.var.pilot_candidate", "disabled")
        if candidate != "disabled":
            if not isinstance(candidate, str) or not re.fullmatch(r"[\w.-]+/[\w./:+-]+", candidate):
                raise ValueError("pilot_candidate must name a provider/model")
            provenance["pilot_candidate"] = candidate
        path = self.graph / "provenance.json"
        if path.exists():
            if decode(path.read_text()) != provenance:
                raise ValueError("artifact directory belongs to another build or pack revision")
        else:
            write_json(path, provenance)
        return provenance


def decomposition_text(build, accepted, result):
    coverage = accepted["coverage"]
    digest = accepted["digest"]
    inputs = [{"path": str(build.requirements), "hash": "sha256:" + accepted["requirements_digest"],
               "ids": [row["id"] for row in coverage]},
              {"path": str(build.plan), "hash": "sha256:" + accepted["plan_digest"]}]
    header = {"schema": "gc.build.decomposition.v1", "workflow": {"id": build.workflow, "formula": FORMULA},
              "methodology": {"pack": "gascity-momotron", "name": FORMULA},
              "producer": {"formula": FORMULA, "stage": "decompose", "attempt": int(build.step.get("gc.attempt", 1))},
              "status": "approved", "trace": {"upstream": inputs, "coverage": coverage}}
    lines = ["---", yaml.safe_dump(header, sort_keys=False).rstrip(), "---", "# Decomposition", "",
             "## Summary", "", f"Reviewed graph `{digest}`. See `task-graph/materialization.json` for the creation receipt.",
             "", "| ID | Status |", "| --- | --- |"]
    lines.extend(f"| {row['id']} | {row['status']} |" for row in coverage)
    drain = "reviewed-graph-do-work-item" if build.meta.get("gc.var.drain_policy") == "same-session" else "reviewed-graph-do-work"
    lines += ["", "## Selected Downstream Formulas", "", f"`{drain}`", "", "## Implementation Convoy", "",
              result["convoy_id"], "", "## Work Items", ""]
    for item in accepted["tasks"]:
        lines.append(f"- `{item['key']}` → `{result['beads'][item['key']]}` — {item['title']}")
    return "\n".join(lines) + "\n"


def execute(build, args):
    graph = build.graph
    graph.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (graph / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        build.meta = build.metadata(build.workflow)
        provenance = build.ensure_pack()
        inputs = dict(requirements=build.requirements, plan=build.plan, rig=build.rig, workflow=build.workflow,
                      candidate=provenance.get("pilot_candidate", ""))
        digest = build.meta.get("gc.momotron.revision", "")
        claim = graph / "materializing.json"
        operation = build.step.get("momotron.operation", "")
        expected = args.lane if args.verb == "submit" else args.verb
        if args.verb in ("accept-delivery", "review-fix"):
            expected = "review-delivery"
        if args.verb != "status" and operation != expected:
            raise ValueError(f"this workflow step cannot perform {args.verb}")
        if args.verb == "status":
            latest = artifacts.latest(build.root) or {}
            if operation in ("implementation", "test-risk"):
                latest["reviews"] = {k: v for k, v in latest.get("reviews", {}).items() if k == operation}
            return {**provenance, **latest, "digest": latest.get("digest", ""), "artifact_root": str(build.root),
                    "draft": str(graph / "draft.md"), "requirements": str(build.requirements), "plan": str(build.plan),
                    "format": str(Path(__file__).resolve().parents[2] / "docs/graph-format.md")}
        if args.verb == "freeze":
            if claim.exists():
                raise ValueError("materialization has already started for this build")
            archive.bind_base(build)
            result = artifacts.freeze(build.root, graph / "draft.md", **inputs)
            new_digest = result["digest"]
            if digest != new_digest:
                build.stamp({"gc.momotron.revision": new_digest, "gc.momotron.approved": "pending"})
            (graph / "inbox" / new_digest).mkdir(parents=True, exist_ok=True)
            return result
        if not digest or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", digest):
            raise ValueError("no frozen graph revision")
        if args.verb == "submit":
            if args.digest != digest:
                raise ValueError("review belongs to a stale graph revision")
            return artifacts.submit(build.root, digest, args.lane, graph / "inbox" / digest / (args.lane + ".json"))
        accepted = artifacts.approved(build.root, digest, **inputs)
        if args.verb == "approved":
            build.stamp({"gc.momotron.approved": digest})
            return {"approved": digest}
        if args.verb in ("archive-planning", "archive-final"):
            return archive.checkpoint(build, accepted, args.verb.removeprefix("archive-"))
        if args.verb == "integrate":
            return delivery.integrate(build)
        if args.verb in ("accept-delivery", "review-fix"):
            return archive.review_result(build, fix=args.verb == "review-fix")
        # Bind the first attempt before creating any implementation beads. A retry
        # may finish the same graph, including after acknowledgment loss.
        start = {**provenance, "digest": digest}
        if claim.exists() and decode(claim.read_text()) != start:
            raise ValueError("a different graph has already begun materializing")
        if build.meta.get("gc.momotron.approved") != digest:
            raise ValueError("approved stage has not recorded this revision")
        write_json(claim, start)
        result = beads.materialize(city=build.city, rig=build.rig, root_id=build.workflow,
                                   digest=digest, tasks=accepted["tasks"], state_dir=graph, convoy_spec=accepted["convoy"], release=False)
        receipt = {**start, **result, "convoy_key": accepted["convoy"]["key"],
                   "requirements_digest": accepted["requirements_digest"], "plan_digest": accepted["plan_digest"],
                   "reviews": {lane: review["report_digest"] for lane, review in accepted["reviews"].items()}}
        write_json(graph / "materialization.json", receipt)
        atomic_write(build.decomposition, decomposition_text(build, accepted, result))
        build.stamp({"gc.momotron.materialized": digest, "gc.input_convoy_id": result["convoy_id"],
                     "gc.build.implementation_convoy_id": result["convoy_id"],
                     "gc.momotron.decomposition_digest": artifacts._hash(artifacts._input(build.decomposition)),
                     "gc.momotron.receipt_digest": artifacts._hash(artifacts._input(graph / "materialization.json")),
                     "gc.build.decomposition_path": str(build.decomposition)})
        return receipt


def main():
    parser = argparse.ArgumentParser(prog="gc momotron graph")
    parser.add_argument("--step", default=os.environ.get("GC_BEAD_ID", ""), help="claimed workflow step bead")
    verbs = parser.add_subparsers(dest="verb", required=True)
    for name in ("status", "freeze", "approved", "materialize", "archive-planning", "integrate",
                 "accept-delivery", "review-fix", "archive-final"):
        verbs.add_parser(name)
    submit = verbs.add_parser("submit")
    submit.add_argument("lane", choices=["implementation", "test-risk"])
    submit.add_argument("digest")
    # gc forwards explicit global scope flags to discovered commands as well.
    scope = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    scope.add_argument("--city", type=Path)
    scope.add_argument("--rig")
    selection, remaining = scope.parse_known_args()
    args = parser.parse_args(remaining)
    try:
        city = Path(os.environ["GC_CITY_PATH"]).resolve(strict=True)
        if selection.city and selection.city.resolve() != city:
            raise ValueError("requested city differs from Gas City command context")
        build = Build(city, args.step)
        if selection.rig and selection.rig not in (build.rig, str(build.repo)):
            raise ValueError("requested rig differs from claimed step")
        print(json.dumps(execute(build, args), indent=2))
    except (OSError, ValueError, KeyError, StopIteration, RuntimeError) as error:
        parser.exit(1, f"momotron graph: {error}\n")


if __name__ == "__main__":
    main()
