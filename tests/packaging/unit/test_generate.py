from __future__ import annotations

import json
from typing import Any

from tests.packaging.unit.helpers import FakePipeline, UnitCase, installation, project_and_toolkit
from tools.packaging.generate import generate
from tools.packaging.inputs import validate_installation


class GenerationTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.input = installation(self.root / "game's input")
        self.screened = validate_installation(self.input)
        self.project, self.toolkit = project_and_toolkit(self.root)
        self.cache, self.evidence = self.root / "private cache", self.root / "retained evidence"
        self.runner = FakePipeline()

    def generate(self, game: str = "ra2") -> Any:
        return generate(
            self.screened,
            game,
            self.cache,
            self.evidence,
            project=self.project,
            toolkit=self.toolkit,
            runner=self.runner,
        )

    def test_both_target_layouts_and_validated_warm_reuse(self) -> None:
        for game in ("ra2", "yr"):
            with self.subTest(game=game):
                cold = self.generate(game)
                count = len(self.runner.calls)
                warm = self.generate(game)
                self.assertFalse(cold.reused)
                self.assertTrue(warm.reused)
                self.assertEqual(len(self.runner.calls), count)
                self.assertEqual(cold.receipt["statistics"]["no_terminator"], 7)
                self.assertEqual(cold.receipt["statistics"]["unresolved"], 2)
        self.assertTrue(all(isinstance(argv, list) for argv in self.runner.calls))
        self.assertTrue(any("pinned toolkit" in arg for argv in self.runner.calls for arg in argv))
        self.assertFalse(
            any(p.name == "game" and p.parent.name == "workspace" for p in self.evidence.rglob("*"))
        )
        self.assertFalse(
            any(p.is_symlink() or p.suffix.casefold() == ".exe" for p in self.evidence.rglob("*"))
        )
        self.assertTrue(any(p.name == "owned.c" for p in self.evidence.rglob("*")))

    def test_corrupt_missing_and_added_outputs_invalidate_reuse(self) -> None:
        first = self.generate()
        path = first.workspace / "src/recomp/gen_game/recomp_dispatch.c"
        for mutation in (
            lambda: path.write_text("corrupted"),
            path.unlink,
            lambda: (path.parent / "extra.c").write_text("dirty extra source"),
        ):
            mutation()
            before = len(self.runner.calls)
            result = self.generate()
            self.assertFalse(result.reused)
            self.assertEqual(len(self.runner.calls), before + 4)

    def test_dirty_source_is_retained_before_owned_cache_replacement(self) -> None:
        first = self.generate()
        (first.workspace / "src/runtime/host.c").write_text("valuable dirty source")
        self.generate()
        retained = list(self.evidence.glob("ra2/previous-*/workspace/src/runtime/host.c"))
        self.assertTrue(any(p.read_text() == "valuable dirty source" for p in retained))

    def test_missing_marker_and_escaping_workspace_alias_rerun(self) -> None:
        first = self.generate()
        marker = first.workspace.parent / "generation.json"
        marker.unlink()
        self.assertFalse(self.generate().reused)
        alias = first.workspace / "game/game.exe"
        alias.unlink()
        alias.symlink_to(self.project / "run_lift.py")
        self.assertFalse(self.generate().reused)

    def test_binary_source_and_tool_identity_changes_get_distinct_workspaces(self) -> None:
        first = self.generate()
        (self.project / "src/runtime/host.c").write_text("new authored source")
        source_changed = self.generate()
        (self.toolkit / "tools/owned.py").write_text("changed pinned-tree contents")
        tool_changed = self.generate()
        path = self.input / "game.exe"
        path.write_bytes(path.read_bytes() + b"same timestamp; changed binary")
        self.screened = validate_installation(self.input)
        binary_changed = self.generate()
        self.assertEqual(
            len({g.workspace for g in (first, source_changed, tool_changed, binary_changed)}), 4
        )
        self.assertTrue(first.workspace.exists())

    def test_zero_exit_with_errors_or_stubs_has_no_success_marker(self) -> None:
        for errors, stubs in ((1, 0), (0, 1)):
            self.runner = FakePipeline(errors=errors, stubs=stubs)
            with (
                self.subTest(errors=errors, stubs=stubs),
                self.assertRaisesRegex(ValueError, "incomplete lift"),
            ):
                self.generate()
            self.assertFalse(list(self.cache.glob("generation/*/generation.json")))
        self.assertTrue(list(self.evidence.glob("ra2/failed-*/failure.json")))

    def test_process_failure_and_interruption_retain_logs_and_never_succeed(self) -> None:
        self.runner = FakePipeline(exit_code=3)
        with self.assertRaisesRegex(ValueError, "exited 3"):
            self.generate()
        self.runner = FakePipeline(interrupt=True)
        with self.assertRaises(KeyboardInterrupt):
            self.generate()
        self.assertFalse(list(self.cache.glob("generation/*/generation.json")))
        self.assertTrue(list(self.evidence.glob("ra2/failed-*/logs/pe.log")))
        failures = [
            json.loads(p.read_text()) for p in self.evidence.glob("ra2/failed-*/failure.json")
        ]
        self.assertTrue(any(f["status"] == "cancelled" for f in failures))

    def test_unowned_cache_is_preserved(self) -> None:
        first = self.generate()
        (first.workspace.parent / ".owner.json").unlink()
        (first.workspace / "src/runtime/host.c").write_text("preserve this")
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.generate()
        self.assertEqual((first.workspace / "src/runtime/host.c").read_text(), "preserve this")
