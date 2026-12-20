"""Disposable Gas City role-profile tests. Set MOMOTRON_REFERENCE_CITY for the pinned pack test."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK / "assets/scripts"))
profiles = import_module("momograph.pilot_profiles")

ASTRA = "magpie/codex/gpt-6.2-astra"
SOL = "magpie/codex/gpt-6.2-sol"
QWEN = "lmstudio/qwen/qwen3.6-27b"
RIG = "trial"


class PilotProfilesTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="momotron-profile-test-")))
        self.city = self.base / "city"
        self.city.mkdir()
        self.slot = self.city / profiles.OVERLAY
        self.marker = f"# momotron pilot city: {self.city}\n".encode()
        self.slot.write_bytes(self.marker)
        (self.city / "city.toml").write_text(f'include = ["{profiles.OVERLAY}"]\n')

    def configure(self, arm="mixed", worker=SOL):
        return profiles.configure(self.city, RIG, arm, ASTRA, worker)

    def preflight(self, arm="mixed", worker=SOL):
        return profiles.preflight(self.city, RIG, arm, ASTRA, worker)

    def test_no_implicit_designation_and_no_symlink_writes(self):
        config = self.city / "city.toml"
        config.write_text('[workspace]\nprovider="pi"\n')
        with self.assertRaisesRegex(ValueError, "include"):
            self.configure()
        config.write_text(f'include=["{profiles.OVERLAY}"]\n')
        self.slot.write_text("# unowned\n")
        with self.assertRaisesRegex(ValueError, "path-bound"):
            self.configure()
        destination = self.base / "production.toml"
        self.slot.rename(destination)
        self.slot.symlink_to(destination)
        with self.assertRaisesRegex(ValueError, "designated"):
            self.configure()
        self.assertEqual(destination.read_text(), "# unowned\n")

    def test_relocated_marker_and_invalid_arguments(self):
        self.slot.write_text("# momotron pilot city: /elsewhere\n")
        with self.assertRaisesRegex(ValueError, "path-bound"):
            self.configure()
        for rig, arm, worker in (("*", "mixed", SOL), (RIG, "all", SOL), (RIG, "mixed", "sol")):
            with self.subTest(rig=rig, arm=arm, worker=worker), self.assertRaises(ValueError):
                profiles.configure(self.city, rig, arm, ASTRA, worker)

    def test_racing_configures_bind_one_arm(self):
        with patch.object(profiles, "_config"), patch.object(profiles, "_check"):
            with ThreadPoolExecutor(max_workers=2) as threads:
                futures = [threads.submit(self.configure, arm) for arm in ("mixed", "strong-only")]
            self.assertEqual(sum(f.exception() is None for f in futures), 1)
            self.assertIsInstance(next(f.exception() for f in futures if f.exception()), ValueError)
            winner = next(f.result() for f in futures if not f.exception())
            self.assertEqual(self.preflight(winner["arm"]), winner)
            with self.assertRaises(ValueError):
                self.configure(winner["arm"], QWEN)

    def test_rollback_if_installed_readback_fails(self):
        with patch.object(profiles, "_config", side_effect=[None, ValueError("readback failed")]), \
                patch.object(profiles, "_check"), self.assertRaisesRegex(ValueError, "readback"):
            self.configure()
        self.assertEqual(self.slot.read_bytes(), self.marker)

    def native_fixture(self):
        if not shutil.which("gc"):
            self.skipTest("Gas City required for native config resolution")
        home, binary = self.base / "home", self.base / "bin"
        home.mkdir()
        binary.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), "GC_HOME": str(self.base / "gc-home"),
                                                "PATH": str(binary) + os.pathsep + os.environ["PATH"]}, clear=True))
        # Offline catalog, no accounts or model invocations. The gc executable is real.
        pi = binary / "pi"
        pi.write_text("#!/bin/sh\n[ \"$1\" = --list-models ] || exit 1\n"
                      "printf '%s\\n' 'magpie codex/gpt-6.2-astra' 'magpie codex/gpt-6.2-sol' "
                      "'lmstudio qwen/qwen3.6-27b'\n")
        pi.chmod(0o755)
        runtime = self.city / ".gc"
        runtime.mkdir()
        for name in (RIG, "other"):
            (self.base / name).mkdir()
        (runtime / "site.toml").write_text('workspace_name="pilot-test"\n' + ''.join(
            f'[[rig]]\nname="{n}"\npath={json.dumps(str(self.base / n))}\n' for n in (RIG, "other")))

    def set_rigs(self, roles):
        (self.city / "city.toml").write_text(f'include = ["{profiles.OVERLAY}"]\n[workspace]\nprovider="pi"\n'
                                             '[providers.pi]\nbase="builtin:pi"\n' + ''.join(
            f'[[rigs]]\nname="{n}"\n[rigs.imports.gc]\nsource={json.dumps(str(roles))}\n' for n in (RIG, "other")))

    def synthetic_roles(self):
        roles = self.base / "roles"
        roles.mkdir()
        (roles / "pack.toml").write_text('[pack]\nname="roles"\nschema=2\n')
        for role in profiles.ROLES:
            agent = roles / "agents" / role.removeprefix("gc.")
            agent.mkdir(parents=True)
            (agent / "agent.toml").write_text('scope="rig"\noption_defaults={ thinking="medium" }\n')
        (self.city / "pack.toml").write_text('[pack]\nname="pilot"\nschema=2\n')
        self.set_rigs(roles)

    def check_arm(self, arm, worker):
        self.native_fixture()
        self.synthetic_roles()
        config = self.city / "city.toml"
        original = config.read_bytes()
        with patch.object(profiles, "_routes"):
            report = self.configure(arm, worker)
            models = report["role_models"]
            self.assertEqual(models["gc.implementation-worker"], ASTRA if arm == "strong-only" else worker)
            self.assertEqual(models["gc.run-operator"], worker if arm == "worker-only" else ASTRA)
            self.assertEqual(models["gc.publisher"], models["gc.run-operator"])
            self.assertEqual(report["worker"], worker)
            self.assertEqual(report["gc_version"], subprocess.check_output(["gc", "version"], text=True).strip())
            self.assertEqual((report["rig"], report["arm"]), (RIG, arm))
            self.assertEqual(len(models), 11)
            self.assertEqual(self.configure(arm, worker), self.preflight(arm, worker))
            patches = tomllib.loads(self.slot.read_text())["patches"]["agent"]
            self.assertEqual({p["name"]: p["option_defaults"]["model"] for p in patches}, models)
            resolved = profiles._gc(self.city, "config", "show")["config"]
            other = {a["Name"]: a["OptionDefaults"] for a in resolved["Agents"] if a["Dir"] == "other"}
            for role, model in models.items():
                name = role.removeprefix("gc.")
                self.assertEqual(other[name], {"thinking": "medium"})
                agent = next(a for a in resolved["Agents"] if a["Dir"] == RIG and a["Name"] == name)
                self.assertEqual(agent["OptionDefaults"], {"thinking": "medium", "model": model})
            self.assertEqual(config.read_bytes(), original)

    def test_strong_only_native(self):
        self.check_arm("strong-only", SOL)

    def test_worker_only_native(self):
        self.check_arm("worker-only", SOL)

    def test_mixed_native(self):
        self.check_arm("mixed", SOL)

    def test_qwen_worker_native(self):
        self.check_arm("mixed", QWEN)

    def test_native_unavailable_model_missing_role_and_route_override(self):
        self.native_fixture()
        self.synthetic_roles()
        with patch.object(profiles, "_routes"):
            with self.assertRaisesRegex(ValueError, "catalog"):
                self.configure(worker="unavailable/missing")
            config = self.city / "city.toml"
            original = config.read_text()
            config.write_text(original.replace('name="trial"', 'name="trial"\nformula_vars={implementation_target="gc.publisher"}'))
            with self.assertRaisesRegex(ValueError, "implementation_target"):
                self.configure()
            config.write_text(original)
            (self.base / "roles/agents/publisher").rename(self.base / "removed")
            with self.assertRaisesRegex(ValueError, "publisher"):
                self.configure()
        self.assertEqual(self.slot.read_bytes(), self.marker)

    @unittest.skipUnless(os.environ.get("MOMOTRON_REFERENCE_CITY"), "set MOMOTRON_REFERENCE_CITY for pinned native packs")
    def test_pinned_reviewed_graph_routes_and_fixes(self):
        # Read installed local pack paths only. All configuration and formula checks use the fixture.
        reference = profiles._gc(Path(os.environ["MOMOTRON_REFERENCE_CITY"]), "formula", "show", "build-basic")
        parents = [Path(directory).parent for directory in reference["search_paths"]]
        # Make a disposable pack copy so a routing change can be tested through gc itself.
        pack = self.base / "momotron"
        pack.mkdir()
        shutil.copy(PACK / "pack.toml", pack)
        shutil.copytree(PACK / "formulas", pack / "formulas")
        for directory in ("assets", "commands"):
            (pack / directory).symlink_to(PACK / directory, target_is_directory=True)
        layers = {"gc": next(p for p in parents if (p / "formulas/build-basic.formula.toml").is_file()),
                  "core": next(p for p in parents if p.name == "core"),
                  "bd": next(p.parent for p in parents if p.name == "dolt" and p.parent.name == "bd"),
                  "momotron": pack}
        self.native_fixture()
        self.set_rigs(layers["gc"] / "roles")
        (self.city / "pack.toml").write_text('[pack]\nname="pilot"\nschema=2\n' + ''.join(
            f'[imports.{name}]\nsource={json.dumps(str(path))}\n' for name, path in layers.items()))
        profile = self.configure()
        self.assertEqual(self.preflight(), profile)
        steps = profiles._gc(self.city, "--rig", RIG, "formula", "show", "build-reviewed-graph")["steps"]
        fix, = [s for s in steps if s["id"].endswith(".apply-review-findings")]
        self.assertEqual(profile["role_models"][fix["metadata"]["gc.run_target"]], SOL)
        self.assertEqual(profile["role_models"]["gc.run-operator"], ASTRA)
        review = pack / "formulas/reviewed-graph-build-review.formula.toml"
        review.write_text(review.read_text().replace('"gc.run_target" = "{implementation_target}"',
                                                      '"gc.run_target" = "gc.publisher"'))
        with self.assertRaisesRegex(ValueError, "review fixes"):
            self.preflight()
        self.slot.write_bytes(self.slot.read_bytes().replace(SOL.encode(), QWEN.encode()))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.preflight()


if __name__ == "__main__":
    unittest.main()
