from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests.install_fixtures import FAKE_FILES, list_files, make_assets, rendered
except ImportError:  # tests/ itself is on sys.path (`unittest discover -s tests`)
    from install_fixtures import FAKE_FILES, list_files, make_assets, rendered

from lapbar import assets as asset_mod
from lapbar import install as inst
from lapbar import settings_wiring as wiring


class InstallTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.base = base
        self.assets = make_assets(base / "assets")
        self.target = base / "home" / ".claude"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def install(self, **kwargs) -> inst.InstallResult:
        categories = kwargs.pop("categories", asset_mod.CATEGORIES)
        return inst.install(self.target, categories, assets_root=self.assets, **kwargs)

    def settings(self) -> dict:
        return json.loads((self.target / "settings.json").read_text(encoding="utf-8"))

    def statuses(self, result: inst.InstallResult) -> dict[str, str]:
        return {r.item: r.status for r in result.rows}

    def backups(self) -> list[Path]:
        return sorted(self.target.glob("settings.json.bak-*"))


class FreshInstallTest(InstallTestCase):
    def test_copies_files_marks_hooks_executable_and_wires_settings(self) -> None:
        result = self.install()
        self.assertEqual(result.exit_code, 0)
        for rel in FAKE_FILES:
            self.assertEqual((self.target / rel).read_text(encoding="utf-8"),
                             rendered(rel, self.target))
            self.assertEqual(self.statuses(result)[rel], inst.INSTALLED)
        self.assertTrue(os.access(self.target / "hooks/guard.py", os.X_OK))
        self.assertFalse(os.access(self.target / "rules/a.md", os.X_OK))
        self.assertFalse(os.access(self.target / "agents/reviewer.md", os.X_OK))
        hooks = self.settings()["hooks"]
        guard_cmd = wiring.hook_command(self.target, "hooks/guard.py")
        self.assertEqual(hooks["PreToolUse"], [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": guard_cmd}]}])
        self.assertNotIn("matcher", hooks["SessionStart"][0])
        self.assertTrue(guard_cmd.startswith("python3 /"))
        self.assertEqual(self.backups(), [], "no backup when settings.json did not exist")

    def test_only_limits_categories(self) -> None:
        result = self.install(categories=asset_mod.parse_only("rules,skills"))
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(list_files(self.target), ["commands/lane.md", "rules/a.md"])

    def test_skills_pin_home_prefix_to_target(self) -> None:
        skill = "Workflow({ scriptPath: \"~/.claude/scripts/x.js\" })\n"
        (self.assets / "commands/lane.md").write_text(skill, encoding="utf-8")
        (self.assets / "rules/a.md").write_text("see ~/.claude/rules/\n", encoding="utf-8")
        self.install()
        installed = (self.target / "commands/lane.md").read_text(encoding="utf-8")
        self.assertIn(f"{self.target}/scripts/x.js", installed)
        self.assertEqual(installed.count("~/.claude/"), 0)
        rule = (self.target / "rules/a.md").read_text(encoding="utf-8")
        self.assertEqual(rule, "see ~/.claude/rules/\n", "rules are not rendered")
        again = self.install()
        self.assertEqual(self.statuses(again)["commands/lane.md"], inst.SAME)

    def test_only_agents_installs_agent_files(self) -> None:
        result = self.install(categories=asset_mod.parse_only("agents"))
        self.assertEqual(self.statuses(result), {"agents/reviewer.md": inst.INSTALLED})

    def test_parse_only_rejects_unknown_category(self) -> None:
        with self.assertRaises(ValueError):
            asset_mod.parse_only("rules,memory")


class AgentScopedHookTest(InstallTestCase):
    def all_commands(self) -> list[str]:
        return [h["command"] for entries in self.settings()["hooks"].values()
                for entry in entries for h in entry["hooks"]]

    def test_event_null_hook_is_installed_executable_but_not_wired(self) -> None:
        result = self.install()
        self.assertEqual(result.exit_code, 0)
        path = self.target / "hooks/agent-guard.py"
        self.assertEqual(self.statuses(result)["hooks/agent-guard.py"], inst.INSTALLED)
        self.assertTrue(os.access(path, os.X_OK))
        self.assertFalse(any("agent-guard" in c for c in self.all_commands()))
        self.assertFalse(any("agent-guard" in r.item and "[" in r.item for r in result.rows))
        self.assertEqual(len(self.all_commands()), 2, "only the two evented hooks are wired")

    def test_agents_pin_home_prefix_to_target(self) -> None:
        self.install()
        body = (self.target / "agents/reviewer.md").read_text(encoding="utf-8")
        self.assertIn(f"python3 {self.target}/hooks/agent-guard.py", body)
        self.assertEqual(body.count("~/.claude/"), 0)
        again = self.install()
        self.assertEqual(self.statuses(again)["agents/reviewer.md"], inst.SAME)


class ManifestProbeTest(unittest.TestCase):
    def load(self, hooks: list[dict]) -> tuple[asset_mod.Asset, ...]:
        with tempfile.TemporaryDirectory() as tmp:
            return asset_mod.load_manifest(make_assets(Path(tmp), {"hooks": hooks}, files={}))

    def test_probes_are_parsed_and_default_to_empty(self) -> None:
        probe = {"name": "p", "input": {"tool_name": "Bash"}, "expect": "deny"}
        probed, plain = self.load([
            {"src": "hooks/a.py", "event": None, "probes": [probe]},
            {"src": "hooks/b.py", "event": "PreToolUse", "matcher": "Bash"}])
        self.assertEqual(probed.probes, (asset_mod.Probe("p", {"tool_name": "Bash"}, "deny"),))
        self.assertEqual(plain.probes, ())
        self.assertEqual((probed.is_hook, probed.is_wired_hook), (True, False))
        self.assertEqual((plain.is_hook, plain.is_wired_hook), (True, True))
        self.assertIsInstance(hash(probed), int, "assets stay hashable")

    def test_bad_probe_is_rejected(self) -> None:
        bad = ({"name": "p", "input": {}, "expect": "ask"},
               {"name": "p", "input": "x", "expect": "deny"},
               {"name": "", "input": {}, "expect": "allow"})
        for probe in bad:
            with self.subTest(probe=probe), self.assertRaises(ValueError):
                self.load([{"src": "hooks/a.py", "event": None, "probes": [probe]}])

    def test_non_hook_category_is_never_a_hook(self) -> None:
        rule = asset_mod.Asset("rules", "rules/a.md", "rules/a.md")
        self.assertEqual((rule.is_hook, rule.is_wired_hook), (False, False))


class ReinstallTest(InstallTestCase):
    def test_same_content_reports_same_and_does_not_touch_settings(self) -> None:
        self.install()
        settings_before = (self.target / "settings.json").read_bytes()
        result = self.install()
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(set(self.statuses(result).values()), {inst.SAME})
        self.assertEqual((self.target / "settings.json").read_bytes(), settings_before)
        self.assertEqual(self.backups(), [])

    def test_differing_file_is_kept_without_force_and_replaced_with_force(self) -> None:
        self.install()
        rule = self.target / "rules/a.md"
        rule.write_text("# my own edits\n", encoding="utf-8")
        kept = self.install()
        self.assertEqual(self.statuses(kept)["rules/a.md"], inst.DIFFERS)
        self.assertEqual(rule.read_text(encoding="utf-8"), "# my own edits\n")
        self.assertEqual(len(kept.warnings), 1)
        self.assertEqual(kept.exit_code, 0)
        forced = self.install(force=True)
        self.assertEqual(self.statuses(forced)["rules/a.md"], inst.INSTALLED)
        self.assertEqual(rule.read_text(encoding="utf-8"), FAKE_FILES["rules/a.md"])

    def test_differing_hook_is_not_wired(self) -> None:
        hook = self.target / "hooks/guard.py"
        hook.parent.mkdir(parents=True)
        hook.write_text("# user's own guard\n", encoding="utf-8")
        result = self.install()
        label = next(r for r in result.rows if r.item.endswith("hooks/guard.py") and "[" in r.item)
        self.assertEqual(label.status, inst.SKIPPED)
        self.assertNotIn("PreToolUse", self.settings()["hooks"])


class SettingsMergeTest(InstallTestCase):
    def write_settings(self, data: dict) -> bytes:
        self.target.mkdir(parents=True)
        raw = json.dumps(data, indent=2).encode()
        (self.target / "settings.json").write_bytes(raw)
        return raw

    def test_idempotent_merge_into_existing_entry_with_backup(self) -> None:
        other = {"type": "command", "command": "python3 /elsewhere/other.py"}
        original = self.write_settings({"model": "x", "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}})
        self.install()
        self.install()
        data = self.settings()
        self.assertEqual(data["model"], "x")
        entries = data["hooks"]["PreToolUse"]
        self.assertEqual(len(entries), 1)
        commands = [h["command"] for h in entries[0]["hooks"]]
        guard_cmd = wiring.hook_command(self.target, "hooks/guard.py")
        self.assertEqual(commands, [other["command"], guard_cmd])
        self.assertEqual(len(data["hooks"]["SessionStart"]), 1)
        backups = self.backups()
        self.assertEqual(len(backups), 1, "second run changes nothing, so no second backup")
        self.assertEqual(backups[0].read_bytes(), original)

    def test_command_under_other_matcher_is_not_counted(self) -> None:
        guard_cmd = wiring.hook_command(self.target, "hooks/guard.py")
        self.write_settings({"hooks": {"PreToolUse": [
            {"matcher": "Bash|Write", "hooks": [{"type": "command", "command": guard_cmd}]}]}})
        result = self.install()
        wired = [r for r in result.rows if "[PreToolUse" in r.item]
        self.assertEqual(wired[0].status, inst.WIRED)
        matchers = [e["matcher"] for e in self.settings()["hooks"]["PreToolUse"]]
        self.assertEqual(matchers, ["Bash|Write", "Bash"])

    def test_home_relative_wiring_counts_as_wired(self) -> None:
        hand_written = {"type": "command", "command": "python3 ~/.claude/hooks/guard.py"}
        self.write_settings({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hand_written]},
            {"matcher": "Bash", "hooks": [{"type": "command",
                                           "command": "python3 $HOME/.claude/hooks/x.py"}]}]}})
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            result = self.install()
        wired = [r for r in result.rows if "[PreToolUse" in r.item]
        self.assertEqual(wired[0].status, inst.SAME)
        entries = self.settings()["hooks"]["PreToolUse"]
        self.assertEqual(entries[0]["hooks"], [hand_written], "no second guard entry")
        self.assertEqual(len(entries[1]["hooks"]), 1)

    def test_malformed_hooks_shape_aborts_before_copying(self) -> None:
        shapes = ({"hooks": None}, {"hooks": []}, {"hooks": {"PreToolUse": {"matcher": "Bash"}}})
        self.write_settings({})
        for shape in shapes:
            for dry_run in (False, True):
                with self.subTest(shape=shape, dry_run=dry_run):
                    (self.target / "settings.json").write_text(json.dumps(shape), encoding="utf-8")
                    result = self.install(dry_run=dry_run)
                    self.assertEqual(result.exit_code, 1)
                    self.assertEqual([r.status for r in result.rows], [inst.ERROR])
                    self.assertEqual(list_files(self.target), ["settings.json"])

    def test_symlinked_settings_is_written_through(self) -> None:
        real = self.base / "dotfiles" / "settings.json"
        real.parent.mkdir()
        real.write_text('{"model": "x"}\n', encoding="utf-8")
        self.target.mkdir(parents=True)
        (self.target / "settings.json").symlink_to(real)
        self.install()
        link = self.target / "settings.json"
        self.assertTrue(link.is_symlink(), "link must stay a link")
        data = json.loads(real.read_text(encoding="utf-8"))
        self.assertEqual(data["model"], "x")
        self.assertIn("PreToolUse", data["hooks"])
        self.assertEqual(len(self.backups()), 1)

    def test_backup_and_new_settings_are_owner_only(self) -> None:
        self.install(categories=("hooks",))
        created = self.target / "settings.json"
        self.assertEqual(created.stat().st_mode & 0o777, 0o600, "new settings.json")
        created.write_text("{}\n", encoding="utf-8")
        created.chmod(0o644)
        self.install(categories=("hooks",))
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600, "settings backup")
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{}\n")

    def test_merge_hook_does_not_mutate_input(self) -> None:
        before = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
        snapshot = json.dumps(before, sort_keys=True)
        merged, changed = wiring.merge_hook(before, "PreToolUse", "Bash", "python3 /x.py")
        self.assertTrue(changed)
        self.assertEqual(json.dumps(before, sort_keys=True), snapshot)
        self.assertEqual(len(merged["hooks"]["PreToolUse"][0]["hooks"]), 1)

    def test_invalid_settings_aborts_before_copying(self) -> None:
        self.target.mkdir(parents=True)
        (self.target / "settings.json").write_text("{not json", encoding="utf-8")
        result = self.install()
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(list_files(self.target), ["settings.json"])


class SafetyTest(InstallTestCase):
    def test_force_backs_up_the_file_it_overwrites(self) -> None:
        self.install()
        rule = self.target / "rules/a.md"
        rule.write_text("# my own edits\n", encoding="utf-8")
        rule.chmod(0o640)
        result = self.install(force=True)
        backups = sorted(rule.parent.glob("a.md.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "# my own edits\n")
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        row = next(r for r in result.rows if r.item == "rules/a.md")
        self.assertIn(backups[0].name, row.detail)
        self.assertEqual(rule.read_text(encoding="utf-8"), FAKE_FILES["rules/a.md"])

    def test_symlink_destinations_are_left_untouched_even_with_force(self) -> None:
        outside = self.base / "dotfiles" / "a.md"
        outside.parent.mkdir()
        outside.write_text("# dotfiles copy\n", encoding="utf-8")
        (self.target / "rules").mkdir(parents=True)
        (self.target / "rules/a.md").symlink_to(outside)
        (self.target / "commands").mkdir()
        (self.target / "commands/lane.md").symlink_to(self.base / "nowhere.md")  # dangling
        result = self.install(force=True)
        for rel in ("rules/a.md", "commands/lane.md"):
            row = next(r for r in result.rows if r.item == rel)
            self.assertEqual((row.status, row.detail), (inst.DIFFERS, "symlink, left untouched"))
            self.assertTrue((self.target / rel).is_symlink())
        self.assertEqual(outside.read_text(encoding="utf-8"), "# dotfiles copy\n")
        self.assertFalse((self.base / "nowhere.md").exists())
        self.assertEqual(sorted(outside.parent.iterdir()), [outside], "no backup next to the link target")

    def test_relative_target_is_wired_as_absolute_path(self) -> None:
        cwd = os.getcwd()
        os.chdir(self.base)
        try:
            inst.install(Path("home/.claude"), assets_root=self.assets)
        finally:
            os.chdir(cwd)
        command = self.settings()["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command, f"python3 {self.target}/hooks/guard.py")

    def link_target_to(self, real: Path) -> Path:
        """Make the target a symlink to a real folder elsewhere, as a dotfiles setup does."""
        real.mkdir(parents=True)
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.symlink_to(real, target_is_directory=True)
        return real

    def test_symlinked_target_is_written_by_the_name_it_was_given(self) -> None:
        real = self.link_target_to(self.base / "elsewhere" / "claude-home")
        result = self.install()
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(self.target.is_symlink(), "the link itself stays")
        command = self.settings()["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command, f"python3 {self.target}/hooks/guard.py")
        for rel in ("agents/reviewer.md", "commands/lane.md"):
            body = (real / rel).read_text(encoding="utf-8")
            self.assertEqual(body, rendered(rel, self.target))
            self.assertNotIn(str(real), body)
        again = self.install()
        self.assertEqual(set(self.statuses(again).values()), {inst.SAME})

    def test_files_that_name_the_real_folder_of_a_link_are_the_same_until_forced(self) -> None:
        # what 0.4.1 and older wrote into a symlinked home: the folder behind the link
        real = self.link_target_to(self.base / "elsewhere" / "claude-home")
        inst.install(real, assets_root=self.assets)
        old = (real / "agents/reviewer.md").read_text(encoding="utf-8")
        self.assertIn(f"python3 {real}/hooks/agent-guard.py", old)
        again = self.install()
        row = next(r for r in again.rows if r.item == "agents/reviewer.md")
        self.assertEqual(row.status, inst.SAME)
        self.assertIn("--force", row.detail)
        self.assertEqual(again.warnings, ())
        self.assertEqual((real / "agents/reviewer.md").read_text(encoding="utf-8"), old, "not rewritten without --force")
        self.assertEqual(self.commands("PreToolUse"), [f"python3 {real}/hooks/guard.py"], "the old wiring still counts")
        wired = [r for r in again.rows if r.item.startswith("settings.json [")]
        self.assertEqual([(r.status, r.detail) for r in wired], [(inst.SAME, inst.LINK_FOLLOWED)] * 2, "and the row says what it names")
        self.assertEqual(self.backups(), [], "settings.json is not written without --force")
        forced = self.install(force=True)
        row = next(r for r in forced.rows if r.item == "agents/reviewer.md")
        self.assertEqual(row.status, inst.INSTALLED)
        self.assertEqual((real / "agents/reviewer.md").read_text(encoding="utf-8"),
                         rendered("agents/reviewer.md", self.target))
        self.assertEqual(self.commands("PreToolUse"), [f"python3 {self.target}/hooks/guard.py"])
        self.assertEqual(self.commands("SessionStart"), [f"python3 {self.target}/hooks/start.py"])
        self.assertEqual(len(self.backups()), 1, "settings.json is backed up before the wiring is rewritten")
        settled = self.install(force=True)
        self.assertEqual(set(self.statuses(settled).values()), {inst.SAME})
        self.assertEqual({r.detail for r in settled.rows}, {""})

    def commands(self, event: str) -> list[str]:
        return [h["command"] for entry in self.settings()["hooks"][event] for h in entry["hooks"]]

    def test_force_rewrites_only_the_wiring_that_names_the_folder_behind_the_link(self) -> None:
        real = self.link_target_to(self.base / "elsewhere" / "claude-home")
        by_hand, old, new = "python3 ~/.claude/hooks/guard.py", f"python3 {real}/hooks/guard.py", f"python3 {self.target}/hooks/guard.py"
        other = {"type": "command", "command": "python3 /opt/other/audit.py", "timeout": 5}
        empty = {"matcher": "Bash", "hooks": [], "note": "kept by its owner"}

        def line(command: str, **more) -> dict:
            return {"type": "command", "command": command, **more}

        (real / "settings.json").write_text(json.dumps({"env": {"KEEP": "1"}, "hooks": {
            "PreToolUse": [{"matcher": "Write", "hooks": [line(old)]},
                           empty,
                           {"matcher": "Bash", "hooks": [other, line(old, timeout=9), line(old, **{"if": "Bash(git push *)"})]},
                           {"matcher": "Bash", "hooks": [line(new, timeout=9)]},
                           {"matcher": "Bash", "hooks": [line(new, timeout=9), line(new)]}],
            "SessionStart": [{"hooks": [line(by_hand.replace("guard", "start"))]}]}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(self.target.parent)}):
            dry = self.install(force=True, dry_run=True)
            self.assertEqual(self.backups(), [], "a dry run writes nothing")
            self.assertEqual(self.commands("PreToolUse").count(old), 3)
            row = next(r for r in dry.rows if r.item.startswith("settings.json [PreToolUse"))
            self.assertEqual(row.status, inst.DRY)
            self.install(force=True)
        settings = self.settings()
        self.assertEqual(settings["env"], {"KEEP": "1"})
        self.assertEqual(settings["hooks"]["PreToolUse"], [
            {"matcher": "Write", "hooks": [line(old)]},  # another matcher: not lapbar's wiring
            empty,  # an entry that was empty before stays
            # renamed in place with their other keys; a line that differs in a key (a condition, a timeout) is another line and stays
            {"matcher": "Bash", "hooks": [other, line(new, timeout=9), line(new, **{"if": "Bash(git push *)"})]},
            # only the exact copy of a renamed line is dropped, and the entry it leaves empty with it
            {"matcher": "Bash", "hooks": [line(new)]},
        ])
        self.assertEqual(self.commands("SessionStart"), [by_hand.replace("guard", "start")], "wiring written by hand is left alone")

    def test_two_equal_lines_that_were_there_before_are_not_touched(self) -> None:
        real = self.link_target_to(self.base / "elsewhere" / "claude-home")
        old, new = f"python3 {real}/hooks/guard.py", f"python3 {self.target}/hooks/guard.py"
        twice = [{"type": "command", "command": new}, {"type": "command", "command": new}]
        (real / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": twice}, {"matcher": "Bash", "hooks": [{"type": "command", "command": old, "timeout": 3}]}]}}),
            encoding="utf-8")
        self.install(force=True)
        self.assertEqual(self.settings()["hooks"]["PreToolUse"], [
            {"matcher": "Bash", "hooks": twice}, {"matcher": "Bash", "hooks": [{"type": "command", "command": new, "timeout": 3}]}])

    def test_old_wiring_of_a_hook_that_was_not_replaced_is_still_pointed_out(self) -> None:
        # the usual upgrade: the packaged hook changed, so without --force the file differs and its wiring is not touched
        real = self.link_target_to(self.base / "elsewhere" / "claude-home")
        inst.install(real, assets_root=self.assets)
        (self.assets / "hooks/guard.py").write_text(FAKE_FILES["hooks/guard.py"] + "# a newer version\n", encoding="utf-8")
        result = self.install()
        self.assertEqual(self.statuses(result)["hooks/guard.py"], inst.DIFFERS)
        rows = {r.item.split("] ")[1]: r for r in result.rows if r.item.startswith("settings.json [")}
        self.assertEqual(rows["hooks/guard.py"].status, inst.SKIPPED)
        self.assertIn("hook file not installed", rows["hooks/guard.py"].detail)
        self.assertIn(inst.LINK_FOLLOWED, rows["hooks/guard.py"].detail)
        self.assertEqual((rows["hooks/start.py"].status, rows["hooks/start.py"].detail), (inst.SAME, inst.LINK_FOLLOWED))
        self.assertEqual(self.backups(), [])
        # asked by the folder's own name there is no link in play: the skipped rows say nothing about one
        (real / "hooks/start.py").write_text("print('edited')\n", encoding="utf-8")
        direct = inst.install(real, assets_root=self.assets)
        self.assertEqual([r.detail for r in direct.rows if r.status == inst.SKIPPED], ["hook file not installed"] * 2)

    def test_broken_link_as_target_gets_its_folder_as_before(self) -> None:
        real = self.base / "not-yet" / "claude-home"
        self.target.parent.mkdir(parents=True)
        self.target.symlink_to(real, target_is_directory=True)
        dry = self.install(dry_run=True)
        self.assertEqual((dry.exit_code, real.exists()), (0, False))
        result = self.install()
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(self.target.is_symlink())
        self.assertTrue((real / "hooks/guard.py").is_file())
        self.assertEqual(self.commands("PreToolUse"), [f"python3 {self.target}/hooks/guard.py"])

    def test_link_whose_name_needs_quoting_falls_back_to_its_folder(self) -> None:
        # 0.4.1 wrote the folder behind the link, so such a link worked; its own name cannot be pasted unquoted
        real = self.base / "elsewhere" / "claude-home"
        real.mkdir(parents=True)
        link = self.base / "my link"
        link.symlink_to(real, target_is_directory=True)
        result = inst.install(link, assets_root=self.assets)
        self.assertEqual((result.exit_code, result.target), (0, real))
        settings = json.loads((real / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"], f"python3 {real}/hooks/guard.py")
        unsafe_real = self.base / "real folder"
        unsafe_real.mkdir()
        (self.base / "fine").symlink_to(unsafe_real, target_is_directory=True)
        self.assertEqual(inst.install(self.base / "fine", assets_root=self.assets).target, self.base / "fine")

    def test_cli_run_keeps_the_name_of_a_symlinked_target(self) -> None:
        real = self.link_target_to(self.base / "elsewhere" / "claude-home")
        out = io.StringIO()
        args = argparse.Namespace(target=str(self.target), only=None, force=False, dry_run=False)
        with mock.patch("lapbar.assets.default_root", return_value=self.assets), contextlib.redirect_stdout(out):
            code = inst.run(args)
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines()[0], f"lapbar install -> {self.target}")
        self.assertEqual(self.commands("PreToolUse"), [f"python3 {self.target}/hooks/guard.py"])
        self.assertNotIn(str(real), (real / "agents/reviewer.md").read_text(encoding="utf-8"))

    def test_file_that_names_another_folder_still_differs(self) -> None:
        self.link_target_to(self.base / "elsewhere" / "claude-home")
        other = rendered("agents/reviewer.md", self.base / "somewhere-else" / ".claude")
        (self.target / "agents").mkdir()
        (self.target / "agents/reviewer.md").write_text(other, encoding="utf-8")
        row = next(r for r in self.install().rows if r.item == "agents/reviewer.md")
        self.assertEqual(row.status, inst.DIFFERS)

    def test_dotdot_behind_a_link_is_taken_as_the_kernel_takes_it(self) -> None:
        # link/../x: cutting `link/..` out of the text names another folder than the one the path opens
        real = self.base / "deep" / "inside"
        real.mkdir(parents=True)
        (self.base / "link").symlink_to(real, target_is_directory=True)
        inst.install(self.base / "link" / ".." / ".claude", assets_root=self.assets)
        self.assertTrue((self.base / "deep" / ".claude" / "hooks/guard.py").is_file())
        self.assertFalse((self.base / ".claude").exists())
        settings = json.loads((self.base / "deep/.claude/settings.json").read_text(encoding="utf-8"))
        command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command, f"python3 {self.base}/deep/.claude/hooks/guard.py")

    def test_target_needing_shell_quoting_is_refused(self) -> None:
        names = ("my claude", "it's") + tuple(f"a{char}b" for char in ";&|()<>*?[]{}!#~")
        for name in names:
            with self.subTest(name=name):
                target = self.base / name / ".claude"
                for dry_run in (False, True):
                    result = inst.install(target, assets_root=self.assets, dry_run=dry_run)
                    self.assertEqual(result.exit_code, 1)
                    self.assertEqual([r.status for r in result.rows], [inst.ERROR])
                self.assertFalse((self.base / name).exists())


class DryRunTest(InstallTestCase):
    def test_dry_run_writes_nothing(self) -> None:
        result = self.install(dry_run=True)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(list_files(self.target), [])
        self.assertEqual(set(self.statuses(result).values()), {inst.DRY})

    def test_dry_run_leaves_existing_settings_untouched(self) -> None:
        self.target.mkdir(parents=True)
        (self.target / "settings.json").write_text("{}\n", encoding="utf-8")
        self.install(dry_run=True)
        self.assertEqual(list_files(self.target), ["settings.json"])
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), "{}\n")


class MissingAssetTest(InstallTestCase):
    def test_unpackaged_asset_is_reported_and_exit_1(self) -> None:
        (self.assets / "rules/a.md").unlink()
        result = self.install()
        self.assertEqual(self.statuses(result)["rules/a.md"], inst.MISSING)
        self.assertEqual(result.exit_code, 1)
        self.assertFalse((self.target / "rules/a.md").exists())

    def test_packaged_manifest_lists_v1_assets(self) -> None:
        manifest = asset_mod.load_manifest()
        by_cat = {c: [a.dst for a in manifest if a.category == c] for c in asset_mod.CATEGORIES}
        self.assertEqual(len(by_cat["hooks"]), 4)
        self.assertEqual(len(by_cat["scripts"]), 3)
        self.assertEqual(len(by_cat["rules"]), 5)
        self.assertEqual(by_cat["skills"], ["commands/lane.md", "commands/review-lane.md"])
        self.assertEqual(by_cat["agents"], ["agents/review-readonly.md", "agents/scout-git.md"])
        selftests = {a.dst for a in manifest if a.selftest}
        self.assertEqual(selftests, {"hooks/subagent-model-guard.py", "hooks/git-push-guard.py",
                                     "hooks/git-readonly-guard.py"})
        hooks = {a.dst: a for a in manifest if a.is_hook}
        expects = {dst: [p.expect for p in h.probes] for dst, h in hooks.items()}
        self.assertEqual(expects, {"hooks/subagent-model-guard.py": ["deny", "allow", "deny"],
                                   "hooks/git-push-guard.py": ["deny", "allow", "deny", "allow"],
                                   "hooks/git-readonly-guard.py": ["deny", "allow"],
                                   "hooks/memory-lint-hook.py": []})
        wired = {a.dst for a in manifest if a.is_wired_hook}
        self.assertNotIn("hooks/git-readonly-guard.py", wired)
        self.assertEqual(len(wired), 3)

    def test_manifest_rejects_escaping_paths(self) -> None:
        bad = {"rules": [{"src": "rules/a.md", "dst": "../outside.md"}]}
        root = make_assets(Path(self._tmp.name) / "bad", manifest=bad, files={})
        with self.assertRaises(ValueError):
            asset_mod.load_manifest(root)


class ParserTest(unittest.TestCase):
    def test_add_parser_registers_flags_and_run(self) -> None:
        parser = argparse.ArgumentParser()
        inst.add_parser(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["install", "--target", "/tmp/x", "--only", "hooks",
                                  "--force", "--dry-run"])
        self.assertIs(args.func, inst.run)
        self.assertEqual((args.target, args.only, args.force, args.dry_run),
                         ("/tmp/x", "hooks", True, True))


if __name__ == "__main__":
    unittest.main()
