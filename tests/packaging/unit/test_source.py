from __future__ import annotations

from tests.packaging.unit.helpers import UnitCase, project_and_toolkit
from tools.packaging.source import source_files
from tools.packaging.state import authored_digest


class SourcePolicyTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.project, _ = project_and_toolkit(self.root)

    def test_new_upstream_sources_are_included_and_invalidate_source_identity(self) -> None:
        before = authored_digest(self.project)
        source = self.project / "src/runtime/new_upstream.c"
        source.write_text("owned new upstream source")
        self.assertIn("src/runtime/new_upstream.c", source_files(self.project))
        self.assertNotEqual(before, authored_digest(self.project))
        header = self.project / "src/runtime/new_upstream.h"
        header.write_text("owned new upstream header")
        self.assertIn("src/runtime/new_upstream.h", source_files(self.project))

    def test_game_data_generated_code_and_metadata_never_enter_source_identity(self) -> None:
        before = authored_digest(self.project)
        for name in (
            "src/recomp/gen/guest.c",
            "src/recomp/gen_game/guest.c",
            "tools/game/game.exe",
            "tools/data.MIX",
            "src/runtime/extra.DLL",
            "tools/build-old/generated.c",
            "src/.DS_Store",
            "src/._host.c",
        ):
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("owned forbidden sentinel")
        self.assertEqual(before, authored_digest(self.project))

    def test_source_symlink_and_unsynchronized_docker_rules_fail_closed(self) -> None:
        alias = self.project / "src/runtime/alias.c"
        alias.symlink_to(self.project / "run_lift.py")
        with self.assertRaisesRegex(ValueError, "symlink"):
            source_files(self.project)
        alias.unlink()
        path = self.project / ".dockerignore"
        path.write_text(path.read_text() + "!game-input/**\n")
        with self.assertRaisesRegex(ValueError, "Docker rules differ"):
            source_files(self.project)
