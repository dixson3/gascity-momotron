"""Opt-in Pi role models for a disposable Gas City 1.5.3 reviewed-build city.

Give each active trial its own city and clone of the project at the matched base
commit. Initialize the pilot with ``gc init --no-start --template gascity
--default-provider pi <city>``. Install the momotron pack and a rig importing
``gascity/roles`` under binding ``gc`` in that city. Use a separate ``GC_HOME``
for the pilot supervisor and local Beads stores. Keep other workloads out of the
trial. Use the same Pi credentials, permissions and effort policy across arms.

During setup, add ``include = ["momotron-pilot.toml"]`` at the top level of
that pilot's city.toml (append the entry if an include list exists). In the
new city root, create the empty profile slot once, with shell noclobber::

    (set -C; printf '# momotron pilot city: %s\\n' "$(pwd -P)" > momotron-pilot.toml)

Call configure(city, rig, arm, strong, worker) before starting the pilot.
Models are exact Pi provider/model IDs, e.g. magpie/codex/gpt-6.2-astra and
magpie/codex/gpt-6.2-sol. A Qwen series uses its own registered worker ID.
The sole mutable file is the designated pilot slot. It binds one city path,
rig, arm and model pair, including the candidate worker on strong-only trials.

Call preflight with the same arguments before dispatch and when resuming the
same workflow, city, rig clone, Beads stores and Pi sessions. Launch the usual
build-reviewed-graph with pilot_candidate=worker and its standard
implementation_target. Keep launch/session model overrides out of the trial.
Bind every trial session (including operators, publishers, review fixes and
retries) to its role_models entry. Use fresh cities and sessions for new arms.
These calls validate defaults and catalog membership without launching agents.
Both return a JSON-compatible dict or raise ValueError on validation failure.
"""

import fcntl
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

OVERLAY = "momotron-pilot.toml"
WORKER_ROLE = "gc.implementation-worker"
ROLES = (
    "gc.design-author", "gc.design-implementation-reviewer", "gc.design-test-risk-reviewer",
    "gc.gap-analyst", "gc.implementation-reviewer", WORKER_ROLE, "gc.publisher",
    "gc.requirements-planner", "gc.review-synthesizer", "gc.run-operator", "gc.task-decomposer",
)
ARMS = ("strong-only", "worker-only", "mixed")
_DRAINS = {"separate": "reviewed-graph-do-work", "same-session": "reviewed-graph-do-work-item"}
_MODEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.:+-]*)+")


def _profile(city, rig, arm, strong, worker):
    if arm not in ARMS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", rig):
        raise ValueError("expected a named pilot rig and arm strong-only, worker-only or mixed")
    if not all(_MODEL.fullmatch(value) for value in (strong, worker)):
        raise ValueError("strong and worker must be exact Pi provider/model identifiers")
    if strong == worker:
        raise ValueError("the strong and candidate worker model must be distinct")
    roles = {role: worker if arm == "worker-only" or (arm == "mixed" and role == WORKER_ROLE)
             else strong for role in ROLES}
    return {"city": str(city), "rig": rig, "arm": arm, "strong": strong, "worker": worker,
            "role_models": roles}


def _overlay(city, profile):
    # The operator binds this slot to the physical path before our first write.
    marker = f"# momotron pilot city: {city}\n"
    header = json.dumps({key: profile[key] for key in ("rig", "arm", "strong", "worker")}, sort_keys=True)
    blocks = [f'[[patches.agent]]\nrig = {json.dumps(profile["rig"])}\nname = {json.dumps(role)}\n'
              f'provider = "pi"\noption_defaults = {{ model = {json.dumps(model)} }}\n'
              for role, model in profile["role_models"].items()]
    return marker.encode(), (marker + "# " + header + "\n\n" + "\n".join(blocks)).encode()


def _slot(city):
    config, slot = city / "city.toml", city / OVERLAY
    if not config.is_file() or config.is_symlink() or slot.is_symlink() or not slot.is_file():
        raise ValueError(f"expected a designated pilot city with its own city.toml and {OVERLAY}")
    with config.open("rb") as stream:
        includes = tomllib.load(stream).get("include", [])
    if not isinstance(includes, list) or includes.count(OVERLAY) != 1:
        raise ValueError(f"designate this pilot with a top-level include of {OVERLAY}")
    return slot


def _command(city, *argv):
    try:
        result = subprocess.run(argv, cwd=city, text=True, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"could not run {argv[0]} in the pilot city: {exc}") from exc
    if result.returncode:
        raise ValueError(f"{argv[0]} failed in the pilot city: {result.stderr.strip() or result.returncode}")
    return result.stdout


def _gc(city, *args):
    return json.loads(_command(city, "gc", "--city", str(city), *args, "--json"))


def _config(city, profile, *extra):
    args = ("gc", "--city", str(city), "config", "show", *extra)
    _command(city, *args, "--validate")
    # TOML includes the provider option schema and launch flags omitted from the JSON DTO.
    config = tomllib.loads(_command(city, *args))
    rig = next((r for r in config.get("rigs", []) if r["name"] == profile["rig"]), None)
    if not rig or "gc" not in rig.get("imports", {}):
        raise ValueError("pilot rig must import the reviewed-build roles under gc")
    if rig.get("formula_vars", {}).get("implementation_target", WORKER_ROLE) != WORKER_ROLE:
        raise ValueError(f"the pilot implementation_target must be {WORKER_ROLE}")
    provider = config.get("providers", {}).get("pi", {})
    if provider.get("base", "builtin:pi") != "builtin:pi" or provider.get("command", "pi") != "pi":
        raise ValueError("pilot roles require the builtin Pi harness")
    schema = provider.get("options_schema", [])
    if schema and (provider.get("options_schema_merge") != "by_key" or any(s["key"] == "model" for s in schema)):
        raise ValueError("pilot roles require Pi's native model option schema")
    for role, model in profile["role_models"].items():
        agents = [a for a in config.get("agent", []) if a.get("dir") == rig["name"] and a["name"] == role.removeprefix("gc.")]
        if len(agents) != 1:
            raise ValueError(f"missing or ambiguous pilot rig role {role}")
        agent = agents[0]
        if agent.get("provider") != "pi" or agent.get("option_defaults", {}).get("model") != model:
            raise ValueError(f"resolved model for {rig['name']}/{role} must be {model} on Pi")
        if agent.get("suspended") or any(layer.get("start_command") or layer.get("resume_command")
                                         for layer in (agent, provider, config.get("workspace", {}))):
            raise ValueError(f"pilot role {role} is suspended or overrides Pi startup/resume")
        flags = [*agent.get("args", []), *provider.get("args", []), *provider.get("args_append", [])]
        if any(flag.partition("=")[0] in {"--model", "--models", "--provider"} for flag in flags):
            raise ValueError(f"conflicting Pi model/provider flags on {role}")


def _routes(city, profile):
    roles = set()

    def inspect(formula, *args):
        recipe = _gc(city, "--rig", profile["rig"], "formula", "show", formula, *args)
        defaults = {v["name"]: v.get("default") for v in recipe["vars"]}
        if defaults.get("implementation_target") != WORKER_ROLE:
            raise ValueError(f"{formula} must default implementation_target to {WORKER_ROLE}")
        targets = [s.get("metadata", {}) for s in recipe["steps"]]
        for step in targets:
            target = step.get("gc.run_target")
            if target:
                roles.add(WORKER_ROLE if target == "{{implementation_target}}" else target)
        return targets

    for policy, drain in _DRAINS.items():
        steps = inspect("build-reviewed-graph", "--var", f"drain_policy={policy}")
        if {s["gc.drain_formula"] for s in steps if "gc.drain_formula" in s} != {drain}:
            raise ValueError(f"unexpected implementation drain for {policy}")
        fixes = {s.get("gc.run_target") for s in steps if s.get("gc.continuation_group") == "build-basic-review-fixes"}
        if fixes != {WORKER_ROLE}:
            raise ValueError("compiled implementation review fixes must use the worker role")
        inspect(drain)
    if roles != set(profile["role_models"]):
        raise ValueError(f"reviewed-build routed roles differ from profile: {sorted(roles ^ set(ROLES))}")


def _check(city, profile):
    profile["gc_version"] = _command(city, "gc", "version").strip()
    _routes(city, profile)
    catalog = {"/".join(fields[:2]) for line in _command(city, "pi", "--list-models").splitlines()
               if len(fields := line.split()) >= 2}
    missing = set(profile["role_models"].values()) - catalog
    if missing:
        raise ValueError(f"model absent from pilot Pi catalog: {sorted(missing)}")


def preflight(city: Path, rig: str, arm: str, strong: str, worker: str) -> dict:
    """Verify the installed profile, resolved role defaults, compiled routes and Pi catalog."""
    city = Path(city).resolve()
    profile = _profile(city, rig, arm, strong, worker)
    if _slot(city).read_bytes() != _overlay(city, profile)[1]:
        raise ValueError("pilot profile is unconfigured, changed, or belongs to another trial")
    _config(city, profile)
    _check(city, profile)
    return profile


def configure(city: Path, rig: str, arm: str, strong: str, worker: str) -> dict:
    """Install once in a designated slot. Repeating the same request verifies the trial."""
    city = Path(city).resolve()
    profile = _profile(city, rig, arm, strong, worker)
    slot = _slot(city)
    marker, content = _overlay(city, profile)
    # Lock a stable inode across atomic slot replacements, including first install.
    directory = os.open(city, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        previous = slot.read_bytes()
        if previous == content:
            return preflight(city, rig, arm, strong, worker)
        if previous != marker:
            raise ValueError("expected a fresh path-bound pilot slot; use a fresh city for another trial")
        _check(city, profile)
        with tempfile.TemporaryDirectory(prefix=".momotron-pilot-", dir=city) as temp:
            stage, rollback = Path(temp) / "profile.toml", Path(temp) / "original.toml"
            stage.write_bytes(content)
            rollback.write_bytes(previous)
            _config(city, profile, "-f", str(stage))
            os.replace(stage, slot)
            try:
                _config(city, profile)  # The same config entry point used by the controller, without -f.
            except BaseException:
                os.replace(rollback, slot)
                raise
        return profile
    finally:
        os.close(directory)
