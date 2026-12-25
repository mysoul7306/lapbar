from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests.install_fixtures import BAD_HOOK, make_assets
except ImportError:  # tests/ itself is on sys.path (`unittest discover -s tests`)
    from install_fixtures import BAD_HOOK, make_assets

from lapbar import assets as asset_mod

from lapbar import doctor
from lapbar import install as inst


class DoctorCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.base = base
        self.assets = make_assets(base / "assets")
        self.target = base / "home" / ".claude"
        result = inst.install(self.target, assets_root=self.assets)
        self.assertEqual(result.exit_code, 0)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def diagnose(self) -> tuple[doctor.Check, ...]:
        return doctor.diagnose(self.target, assets_root=self.assets, python=sys.executable)

    def results(self, checks: tuple[doctor.Check, ...]) -> dict[tuple[str, str], str]:
        return {(c.kind, c.item): c.result for c in checks}


class DoctorTest(DoctorCase):
    def test_healthy_install_passes(self) -> None:
        checks = self.diagnose()
        self.assertEqual({c.result for c in checks}, {doctor.PASS})
        self.assertEqual(doctor.exit_code(checks), 0)
        kinds = [c.kind for c in checks]
        self.assertEqual(kinds.count("asset"), 7, "includes the agents asset")
        self.assertEqual(kinds.count("wiring"), 2, "event-null hook is not a wiring check")
        self.assertEqual(kinds.count("settings"), 2, "one row per wired command")
        self.assertEqual(kinds.count("selftest"), 2, "selftest: true hooks, wired or not")
        self.assertEqual(kinds.count("probe"), 4)

    def test_diagnose_order_is_asset_wiring_settings_selftest_probe(self) -> None:
        kinds = [c.kind for c in self.diagnose()]
        order = ["asset", "wiring", "settings", "selftest", "probe"]
        self.assertEqual(kinds, sorted(kinds, key=order.index))

    def test_missing_wiring_fails(self) -> None:
        path = self.target / "settings.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "hooks": {"SessionStart": data["hooks"]["SessionStart"]}}),
                        encoding="utf-8")
        checks = self.diagnose()
        self.assertEqual(self.results(checks)[("wiring", "hooks/guard.py")], doctor.FAIL)
        self.assertEqual(self.results(checks)[("wiring", "hooks/start.py")], doctor.PASS)
        self.assertEqual(doctor.exit_code(checks), 1)

    def rewire_guard(self, matcher: str, command: str) -> None:
        path = self.target / "settings.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        guard = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
        path.write_text(json.dumps({"hooks": {**data["hooks"], "PreToolUse": [guard]}}),
                        encoding="utf-8")

    def test_home_relative_wiring_passes(self) -> None:
        self.rewire_guard("Bash", "python3 ~/.claude/hooks/guard.py")
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            checks = self.diagnose()
        self.assertEqual(self.results(checks)[("wiring", "hooks/guard.py")], doctor.PASS)

    def test_symlinked_home_passes_by_either_name(self) -> None:
        # the link was made after the install (wiring names the real folder), or before it (wiring names the link)
        link = self.base / "linked" / ".claude"
        link.parent.mkdir()
        link.symlink_to(self.target, target_is_directory=True)
        for wired_as in (self.target, link):
            with self.subTest(wired_as=wired_as.parent.name):
                self.rewire_guard("Bash", f"python3 {wired_as}/hooks/guard.py")
                for asked in (self.target, link):
                    checks = doctor.diagnose(asked, assets_root=self.assets, python=sys.executable)
                    self.assertEqual({c.result for c in checks}, {doctor.PASS}, [c for c in checks if c.result != doctor.PASS])

    def test_symlinked_home_is_checked_under_the_name_it_was_given(self) -> None:
        link = self.base / "linked" / ".claude"
        link.parent.mkdir()
        link.symlink_to(self.target, target_is_directory=True)
        out = io.StringIO()
        with mock.patch("lapbar.assets.default_root", return_value=self.assets), contextlib.redirect_stdout(out):
            code = doctor.run(argparse.Namespace(target=str(link)))
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines()[0], f"lapbar doctor -> {link}")
        seen = []
        real_run = subprocess.run
        with mock.patch("lapbar.doctor.subprocess.run", side_effect=lambda argv, **kw: seen.append(argv) or real_run(argv, **kw)):
            doctor.diagnose(link, assets_root=self.assets, python=sys.executable)
        scripts = {argv[1] for argv in seen}
        self.assertEqual(scripts, {f"{link}/hooks/guard.py", f"{link}/hooks/agent-guard.py"}, "hooks are started by the link's name, as Claude Code starts them")

    def test_wiring_under_other_matcher_fails(self) -> None:
        self.rewire_guard("Write", f"python3 {self.target}/hooks/guard.py")
        checks = self.diagnose()
        self.assertEqual(self.results(checks)[("wiring", "hooks/guard.py")], doctor.FAIL)
        self.assertEqual(doctor.exit_code(checks), 1)

    def test_failing_selftest_fails_with_reason(self) -> None:
        (self.target / "hooks/guard.py").write_text(BAD_HOOK, encoding="utf-8")
        checks = self.diagnose()
        failed = [c for c in checks if c.kind == "selftest"][0]
        self.assertEqual(failed.result, doctor.FAIL)
        self.assertIn("exit 3", failed.detail)
        self.assertEqual(doctor.exit_code(checks), 1)

    def test_missing_asset_file_fails(self) -> None:
        (self.target / "rules/a.md").unlink()
        checks = self.diagnose()
        self.assertEqual(self.results(checks)[("asset", "rules/a.md")], doctor.FAIL)
        self.assertEqual(doctor.exit_code(checks), 1)

    def test_run_prints_table_and_returns_exit_code(self) -> None:
        out = io.StringIO()
        with mock.patch("lapbar.assets.default_root", return_value=self.assets), \
                contextlib.redirect_stdout(out):
            healthy = doctor.run(argparse.Namespace(target=str(self.target)))
            (self.target / "settings.json").write_text("{}", encoding="utf-8")
            broken = doctor.run(argparse.Namespace(target=str(self.target)))
        self.assertEqual((healthy, broken), (0, 1))
        self.assertIn("selftest", out.getvalue())
        self.assertIn("FAIL", out.getvalue())


class ProbeTest(DoctorCase):
    def probes(self, checks: tuple[doctor.Check, ...]) -> dict[str, doctor.Check]:
        return {c.item: c for c in checks if c.kind == "probe"}

    def replace_hook(self, rel: str, source: str) -> None:
        (self.target / rel).write_text(source, encoding="utf-8")

    def test_probes_pass_and_name_items(self) -> None:
        probes = self.probes(self.diagnose())
        self.assertEqual(sorted(probes), [
            "hooks/agent-guard.py :: deny word is denied",
            "hooks/agent-guard.py :: plain command passes",
            "hooks/guard.py :: deny word is denied",
            "hooks/guard.py :: plain command passes"])
        self.assertEqual({c.result for c in probes.values()}, {doctor.PASS})

    def test_unexpected_decision_fails(self) -> None:
        self.replace_hook("hooks/agent-guard.py", "import sys\nsys.stdin.read()\n")
        probes = self.probes(self.diagnose())
        denied = probes["hooks/agent-guard.py :: deny word is denied"]
        self.assertEqual(denied.result, doctor.FAIL)
        self.assertIn("expected deny, got allow", denied.detail)
        self.assertEqual(probes["hooks/agent-guard.py :: plain command passes"].result, doctor.PASS)

    def test_exit_2_without_json_counts_as_deny(self) -> None:
        self.replace_hook("hooks/agent-guard.py", "import sys\nsys.stdin.read()\nsys.exit(2)\n")
        probes = self.probes(self.diagnose())
        self.assertEqual(probes["hooks/agent-guard.py :: deny word is denied"].result, doctor.PASS)
        self.assertEqual(probes["hooks/agent-guard.py :: plain command passes"].result, doctor.FAIL)

    def test_plain_line_before_deny_json_is_not_a_decision(self) -> None:
        noisy = ("import json, sys\nsys.stdin.read()\nprint('debug')\n"
                 "print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny'}}))\n")
        self.replace_hook("hooks/agent-guard.py", noisy)
        probes = self.probes(self.diagnose())
        denied = probes["hooks/agent-guard.py :: deny word is denied"]
        self.assertEqual(denied.result, doctor.FAIL)
        self.assertIn("expected deny, got allow", denied.detail)
        self.assertIn("stdout is not a single JSON object", denied.detail)

    def test_pretty_printed_deny_json_counts_as_deny(self) -> None:
        pretty = ("import json, sys\nsys.stdin.read()\n"
                  "print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny'}}, indent=2))\n")
        self.replace_hook("hooks/agent-guard.py", pretty)
        probes = self.probes(self.diagnose())
        self.assertEqual(probes["hooks/agent-guard.py :: deny word is denied"].result, doctor.PASS)
        self.assertEqual(probes["hooks/agent-guard.py :: plain command passes"].result, doctor.FAIL)

    def test_crashing_hook_fails_with_exit_code_and_stderr(self) -> None:
        crash = "import sys\nprint('boom here', file=sys.stderr)\nsys.exit(3)\n"
        self.replace_hook("hooks/agent-guard.py", crash)
        checks = self.diagnose()
        failed = self.probes(checks)["hooks/agent-guard.py :: deny word is denied"]
        self.assertEqual(failed.result, doctor.FAIL)
        self.assertIn("exit 3", failed.detail)
        self.assertIn("boom here", failed.detail)
        self.assertEqual(doctor.exit_code(checks), 1)

    def test_missing_hook_file_fails_every_probe(self) -> None:
        (self.target / "hooks/agent-guard.py").unlink()
        probes = self.probes(self.diagnose())
        for name in ("deny word is denied", "plain command passes"):
            check = probes[f"hooks/agent-guard.py :: {name}"]
            self.assertEqual((check.result, check.detail), (doctor.FAIL, "hook file missing"))

    def test_timeout_fails_and_runs_with_stdin_cwd_and_limit(self) -> None:
        expired = subprocess.TimeoutExpired(cmd="hook", timeout=doctor.PROBE_TIMEOUT_SECONDS)
        hook = next(a for a in asset_mod.load_manifest(self.assets) if a.dst == "hooks/guard.py")
        with mock.patch("lapbar.doctor.subprocess.run", side_effect=expired) as run:
            checks = doctor.check_probes(hook, self.target, sys.executable)
        self.assertEqual({c.result for c in checks}, {doctor.FAIL})
        self.assertIn("timed out", checks[0].detail)
        argv = run.call_args.args[0]
        kwargs = run.call_args.kwargs
        self.assertEqual(argv, [sys.executable, str(self.target / "hooks/guard.py")])
        self.assertEqual([json.loads(c.kwargs["input"]) for c in run.call_args_list],
                         [p.input for p in hook.probes])
        self.assertEqual((kwargs["cwd"], kwargs["timeout"]),
                         (self.target, doctor.PROBE_TIMEOUT_SECONDS))


class SettingsCheckTest(DoctorCase):
    def add_commands(self, *commands: str) -> None:
        path = self.target / "settings.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        extra = {"matcher": "Write", "hooks": [{"type": "command", "command": c} for c in commands]}
        hooks = {**data["hooks"], "PostToolUse": [extra]}
        path.write_text(json.dumps({**data, "hooks": hooks}), encoding="utf-8")

    def settings_checks(self) -> dict[str, doctor.Check]:
        """Settings rows keyed by the full command they were built from."""
        return {c.item: c for c in self.diagnose() if c.kind == "settings"}

    def row(self, checks: dict[str, doctor.Check], command: str) -> doctor.Check:
        return checks[doctor.short_tail(command)]

    def write(self, rel: str, text: str) -> Path:
        path = self.base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_every_command_is_checked_including_foreign_ones(self) -> None:
        good = self.write("other/ok.py", "print('ok')\n")
        broken = self.write("other/broken.py", "def f(:\n")
        shell = self.write("other/run.sh", "echo hi\n")
        missing = self.base / "other/gone.py"
        self.add_commands(f"python3 {good}", f"python3 {broken}", f"bash {shell} --flag",
                          f"python3 {missing}")
        checks = self.settings_checks()
        self.assertEqual(self.row(checks, f"python3 {good}").result, doctor.PASS)
        self.assertEqual(self.row(checks, f"bash {shell} --flag").result, doctor.PASS)
        failed = self.row(checks, f"python3 {broken}")
        self.assertEqual((failed.result, failed.detail), (doctor.FAIL, f"syntax error: {broken}:1"))
        gone = self.row(checks, f"python3 {missing}")
        self.assertEqual((gone.result, gone.detail), (doctor.FAIL, f"missing: {missing}"))
        lapbar_cmd = f"python3 {self.target}/hooks/guard.py"
        self.assertEqual(self.row(checks, lapbar_cmd).result, doctor.PASS)
        self.assertEqual(len(checks), 6, "2 lapbar commands + 4 foreign ones")

    def test_home_tokens_are_expanded(self) -> None:
        self.write("home/tools/hook.py", "print('ok')\n")
        self.add_commands("python3 ~/tools/hook.py", "python3 $HOME/tools/nope.py")
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            checks = self.settings_checks()
        self.assertEqual(checks["python3 ~/tools/hook.py"].result, doctor.PASS)
        nope = checks["python3 $HOME/tools/nope.py"]
        self.assertEqual((nope.result, nope.detail), (doctor.FAIL, "missing: $HOME/tools/nope.py"))

    def test_unexpandable_and_relative_tokens_are_not_failed(self) -> None:
        self.add_commands("bash $CLAUDE_PROJECT_DIR/.claude/x.sh", "node hooks/rel.js")
        checks = self.settings_checks()
        for command in ("bash $CLAUDE_PROJECT_DIR/.claude/x.sh", "node hooks/rel.js"):
            self.assertEqual(checks[command].result, doctor.PASS)
            self.assertIn("not checked", checks[command].detail)

    def test_only_the_executed_file_is_checked(self) -> None:
        good = self.write("other/hook.py", "print('ok')\n")
        log = self.base / "logs/none.log"
        passing = (f"python3 {good} >> {log}", f"python3 {good} --log {log}",
                   f"python3 {good} >> {self.base}/x",
                   f"jq -c . >> {log}", "bash -c 'cd /nowhere && run'", f"FLAG=1 python3 {good}")
        self.add_commands(*passing, f"uv run --quiet {self.base}/gone.py", f"{self.base}/gone.sh arg")
        checks = self.settings_checks()
        for command in passing:
            row = self.row(checks, command)
            self.assertEqual(row.result, doctor.PASS, (command, row.detail))
        detail = self.row(checks, f"python3 {good} >> {self.base}/x").detail
        self.assertEqual(detail, "1 path(s) ok, not checked: 1 argument path(s)")
        for command, token in ((f"uv run --quiet {self.base}/gone.py", f"{self.base}/gone.py"),
                               (f"{self.base}/gone.sh arg", f"{self.base}/gone.sh")):
            row = self.row(checks, command)
            self.assertEqual((row.result, row.detail), (doctor.FAIL, f"missing: {token}"))

    def assert_rows(self, expected: dict[str, str]) -> dict[str, doctor.Check]:
        """`expected` maps a command to PASS, or to its exact FAIL detail. Rows are keyed by
        the full command: long tempdir paths would otherwise truncate to the same tail."""
        self.add_commands(*expected)
        with mock.patch.object(doctor, "DETAIL_MAX", 10_000):
            checks = self.settings_checks()
        for command, want in expected.items():
            row = checks[command]
            got = row.result if want == doctor.PASS else row.detail
            self.assertEqual(got, want, (command, row.result, row.detail))
        return checks

    def test_inline_code_flags_follow_the_interpreter(self) -> None:
        script = self.write("other/run.sh", "echo hi\n")
        gone = self.base / "other/nope.sh"
        expected = {f'bash -lc "{script} done"': doctor.PASS, f"sh -ec '{gone} x'": doctor.PASS,
                    f"zsh -ic '{gone}'": doctor.PASS, f"node -e 'require(\"{gone}\")'": doctor.PASS,
                    f"node -p '{gone}'": doctor.PASS, f"node --eval '{gone}'": doctor.PASS,
                    f"python3 -m {gone}": doctor.PASS, f"bash -e {gone}": f"missing: {gone}",
                    f"python3 -e {gone}": f"missing: {gone}"}
        self.assert_rows(expected)

    def test_every_simple_command_is_checked(self) -> None:
        good = self.write("other/hook.py", "print('ok')\n")
        gone = self.base / "p/gone.py"
        expected = {f"cd {self.base} && python3 {gone}": f"missing: {gone}",
                    f"cat | python3 {gone} --x": f"missing: {gone}",
                    f"true; {gone} arg": f"missing: {gone}",
                    f"false || bash {gone}": f"missing: {gone}",
                    f"2>/dev/null {good} & wait": doctor.PASS,
                    f"python3 {good} >> /var/log/none.log": doctor.PASS,
                    f"python3 {good} 2> {gone} < {gone}": doctor.PASS,
                    f"/usr/bin/env FLAG=1 python3 {gone}": f"missing: {gone}",
                    f"python3.12 {gone}": f"missing: {gone}"}
        self.assert_rows(expected)

    def test_hash_inside_a_word_is_part_of_the_path(self) -> None:
        self.assertEqual(doctor.split_command("python3 /a/C#/x.py"), ["python3", "/a/C#/x.py"])
        hook = self.write("other/C#/x.py", "print('ok')\n")
        expected = {f"python3 {hook}": doctor.PASS, f"python3 {hook} # see /no/such": doctor.PASS}
        checks = self.assert_rows(expected)
        self.assertEqual(checks[f"python3 {hook} # see /no/such"].detail, "1 path(s) ok")

    def test_quoted_home_is_not_expanded(self) -> None:
        self.write("home/tools/hook.py", "print('ok')\n")
        quoted = "quoted ~ is not expanded by the shell: "
        expected = {'python3 "~/tools/hook.py"': quoted + "~/tools/hook.py",
                    "python3 '~/tools/hook.py' -v": quoted + "~/tools/hook.py",
                    "python3 '$HOME/tools/hook.py'": quoted + "$HOME/tools/hook.py",
                    'python3 "$HOME/tools/hook.py"': doctor.PASS,
                    "bash -lc '~/tools/run.sh arg'": doctor.PASS}
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            self.assert_rows(expected)

    def test_script_after_a_flag_with_a_value_is_found(self) -> None:
        self.write("other/keep.txt", "x\n")
        gone, folder = self.base / "gone.py", self.base / "other"
        heads = ("python3 -W ignore", "python3 -X dev", "python3 -uW ignore", "python3 -Wignore",
                 "python3 --check-hash-based-pycs default",
                 "uv run --python 3.12", "uv run -p 3.12", "uv run -qp 3.12", "uv run --with rich",
                 "uv run --with=rich", f"uv run --directory {folder}", f"uv --directory {folder} run",
                 "uv run python3", "uv run --python 3.12 -- python3 -W ignore",
                 "node -r dotenv", "node --import tsx", "node --require=dotenv",
                 "bash -o pipefail", "bash -eo pipefail", "bash -oe pipefail", "bash -O extglob",
                 "bash +o pipefail", "bash +x", "zsh -o pipefail", f"bash --rcfile {folder}/keep.txt",
                 f"bash --init-file {folder}/keep.txt",
                 "env -u FOO python3", "env -iu FOO A=1 python3", f"env -C {folder} python3")
        self.assert_rows({f"{head} {gone}": f"missing: {gone}" for head in heads})

    def test_script_after_a_flag_with_a_value_passes_when_it_exists(self) -> None:
        good = self.write("other/hook.py", "print('ok')\n")
        heads = ("python3 -W ignore", "uv run --python 3.12", "uv run --with=rich", "node -r dotenv",
                 "bash -eo pipefail", "env -u FOO python3")
        checks = self.assert_rows({f"{head} {good}": doctor.PASS for head in heads})
        for head in heads:
            self.assertEqual(checks[f"{head} {good}"].detail, "1 path(s) ok", head)

    def test_inline_code_wins_over_flag_values(self) -> None:
        gone = self.base / "gone.sh"
        commands = (f"bash -euo pipefail -c '{gone} x'", f"bash -ceo pipefail '{gone} x'",
                    f"python3 -W ignore -c 'open(\"{gone}\")'", f"python3 -Bc 'open(\"{gone}\")'",
                    f"python3 -W ignore -m {gone}", f"node -r dotenv --print '{gone}'",
                    f"uv run --with rich -m tool {gone}")
        self.assert_rows(dict.fromkeys(commands, doctor.PASS))

    def test_env_split_string_is_read_as_a_command(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        self.assert_rows({f'env -S "python3 -W ignore {gone}"': f"missing: {gone}",
                          f'env -S "python3 {good}"': doctor.PASS})

    def test_relative_script_is_resolved_in_the_folder_the_launcher_moves_to(self) -> None:
        self.write("proj/hooks/ok.py", "print('ok')\n")
        self.write("proj/top.py", "print('ok')\n")
        folder = self.base / "proj"
        expected = {f"uv run --directory {folder} hooks/ok.py": doctor.PASS,
                    f"uv run --directory={folder} hooks/ok.py": doctor.PASS,
                    f"uv --directory {folder} run python top.py": doctor.PASS,
                    f"env -C {folder} python3 hooks/ok.py": doctor.PASS,
                    f"uv run --directory {folder} pytest": doctor.PASS,
                    f"uv run --directory {folder} hooks/no.py": f"missing: {folder}/hooks/no.py",
                    f"uv run --directory {folder} no.py": f"missing: {folder}/no.py",
                    f"uv run --directory {folder} python no.py": f"missing: {folder}/no.py",
                    "uv run --directory $PROJ hooks/no.py": doctor.PASS}
        checks = self.assert_rows(expected)
        for command in list(expected)[:4]:
            self.assertIn("1 path(s) ok", checks[command].detail)
        self.assertIn("not checked: hooks/no.py", checks["uv run --directory $PROJ hooks/no.py"].detail)

    def test_unknown_flag_before_the_script_is_a_warning(self) -> None:
        gone = self.base / "gone.js"
        self.add_commands(f"node --brand-new-flag value {gone}", f"uv run --brand-new-flag value {gone}",
                          f"node --no-warnings hook.js {gone}")
        with mock.patch.object(doctor, "DETAIL_MAX", 10_000):
            checks = self.settings_checks()
        for head in ("node", "uv run"):
            row = checks[f"{head} --brand-new-flag value {gone}"]
            self.assertEqual(row.result, doctor.WARN, row.detail)
            self.assertIn("cannot tell which word is the script", row.detail)
        self.assertEqual(checks[f"node --no-warnings hook.js {gone}"].result, doctor.PASS)
        self.assertEqual(doctor.exit_code(tuple(checks.values())), 0, "a warning does not fail doctor")

    def test_warning_is_counted_in_the_summary(self) -> None:
        self.add_commands(f"node --brand-new-flag value {self.base}/gone.js")
        out = io.StringIO()
        with mock.patch("lapbar.assets.default_root", return_value=self.assets), \
                contextlib.redirect_stdout(out):
            code = doctor.run(argparse.Namespace(target=str(self.target)))
        self.assertEqual(code, 0)
        self.assertRegex(out.getvalue(), r"\d+ passed, 1 warning\(s\), 0 failed\n$")

    def test_partly_quoted_home_is_not_expanded(self) -> None:
        self.write("home/tools/hook.py", "print('ok')\n")
        rel = "/tools/hook.py"
        literal = (f"'~'{rel}", f'"~"{rel}', f"\\~{rel}", f'~"{rel}"', f"''~{rel}")
        literal_var = (f"'$HOME'{rel}", f"\\$HOME{rel}", f'"\\$HOME{rel}"')
        live = (f"~{rel}", f'"$HOME"{rel}', f'"${{HOME}}{rel}"', f"$HOME{rel}", f'$HOME"{rel}"',
                f"${{HOME}}'{rel}'", f"~/'tools/hook.py'")
        note = "quoted ~ is not expanded by the shell: "
        expected = {**{f"python3 {w}": f"{note}~{rel}" for w in literal},
                    **{f"python3 {w}": f"{note}$HOME{rel}" for w in literal_var},
                    **{f"python3 {w}": doctor.PASS for w in live}}
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            self.assert_rows(expected)

    def test_quoted_home_in_an_argument_is_not_a_problem(self) -> None:
        self.write("home/tools/hook.py", "print('ok')\n")
        command = 'python3 ~/tools/hook.py --self "~/tools/hook.py"'
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            self.assert_rows({command: doctor.PASS})

    def test_split_command_reads_quotes_like_a_shell(self) -> None:
        cases = {"a 'b c'\"d\"\\ e": ["a", "b cd e"], "a>>b|c&&d;e": ["a", ">>", "b", "|", "c", "&&", "d", ";", "e"],
                 "a '' b": ["a", "", "b"], "a \\\n b": ["a", "b"], "a # b": ["a"], "a '#' b": ["a", "#", "b"],
                 'a "\\$x \\n \\"q\\""': ["a", '$x \\n "q"'], "": []}
        for command, words in cases.items():
            with self.subTest(command=command):
                self.assertEqual(doctor.split_command(command), words)
        for broken in ("a 'b", 'a "b', "a \\"):
            with self.subTest(command=broken), self.assertRaises(ValueError):
                doctor.split_command(broken)

    def test_quoted_operator_is_an_argument(self) -> None:
        good = self.write("other/hook.py", "print('ok')\n")
        self.assert_rows({f"python3 {good} ';' {self.base}/gone.py": doctor.PASS,
                          f"python3 {good} ; {self.base}/gone.py": f"missing: {self.base}/gone.py"})

    def test_value_glued_to_a_known_short_flag_is_not_an_unknown_flag(self) -> None:
        good, extra = self.write("other/hook.py", "print('ok')\n"), self.base / "x.log"
        heads = ("python3 -Wignore::DeprecationWarning", "python3 -Xpycache_prefix=/x/y",
                 "python3 -uWerror::UserWarning:mod:3", "uv run -p3.12", "uv run -qp3.12", "env -uFOO_1 python3")
        checks = self.assert_rows({f"{head} {good} --log {extra}": doctor.PASS for head in heads})
        for head in heads:
            self.assertEqual(checks[f"{head} {good} --log {extra}"].detail,
                             "1 path(s) ok, not checked: 1 argument path(s)", head)

    def test_tilde_that_reaches_a_launcher_unexpanded_is_a_problem(self) -> None:
        self.write("home/tools/hook.py", "print('ok')\n")
        note = "quoted ~ is not expanded by the shell: "
        expected = {'env -S "python3 ~/tools/hook.py"': note + "~/tools/hook.py",
                    'env -S "~/tools/hook.py -x"': note + "~/tools/hook.py",
                    "env -S ~/tools/hook.py": doctor.PASS,
                    'env -S "python3 $HOME/tools/hook.py"': doctor.PASS,
                    "uv run --directory=~/tools hook.py": note + "~/tools/hook.py",
                    "env --chdir=~/tools python3 hook.py": note + "~/tools/hook.py",
                    "uv run --directory=~/tools /none/hook.py": "missing: /none/hook.py",
                    "uv run --directory ~/tools hook.py": doctor.PASS,
                    "uv run --directory=$HOME/tools hook.py": doctor.PASS}
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            checks = self.assert_rows(expected)
        for command, want in expected.items():
            if want == doctor.PASS:
                self.assertIn("1 path(s) ok", checks[command].detail, command)

    def test_newline_separates_commands(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        self.assert_rows({f"set -e\npython3 {gone}": f"missing: {gone}",
                          f"# lint hook\npython3 {gone}": f"missing: {gone}",
                          f"true # it's a \" note\npython3 {gone}": f"missing: {gone}",
                          f"set -e\npython3 {good}\n": doctor.PASS,
                          f"python3 {good} \\\n  {gone}": doctor.PASS,
                          f"python3 {good} 'a\n{gone}'": doctor.PASS})

    def test_here_document_is_input_and_not_commands(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        self.assert_rows({f"cat <<EOF\n{gone}\nit's text\nEOF\npython3 {good}": doctor.PASS,
                          f"cat <<'EOF' | python3 {good}\n{gone}\nEOF": doctor.PASS,
                          f"cat <<-EOF\n{gone}\n\tEOF\npython3 {gone}": f"missing: {gone}",
                          f"cat <<A <<\"B\"\n{gone}\nA\n{gone}\nB\npython3 {gone}": f"missing: {gone}",
                          f"cat <<EOF\n{gone}": doctor.PASS,
                          f"cat <<<EOF\npython3 {gone}": f"missing: {gone}"})

    def test_command_substitution_is_part_of_its_word(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        unknown = ("$(echo ~/.claude)/hooks/x.py", "`echo ~/.claude`/hooks/x.py", "/a/`echo b`/x.py",
                   '"/a/`echo b`/x.py"', '"$(echo "a b")/x.py"', "$(echo ')' \"$(echo \")\")\")/x.py",
                   "${ROOT:-/a b}/x.py", "$((1 + (2 * 3)))/x.py")
        checks = self.assert_rows({
            **{f"python3 {word}": doctor.PASS for word in unknown},
            f"LOG=$(pwd)/logs python3 {good}": doctor.PASS,
            f"LOG=$(pwd)/logs python3 {gone}": f"missing: {gone}",
            f"X=$(python3 {gone}) true": f"missing: {gone}",
            f"$(which python3) {gone}": f"missing: {gone}",
            f"$(which python3) {good} {gone}": doctor.PASS})
        for word in unknown:
            self.assertIn("no file paths, not checked: ", checks[f"python3 {word}"].detail)
        for broken in ("python3 $(echo x", "python3 `echo x", 'python3 "$(echo x"'):
            with self.subTest(command=broken), self.assertRaises(ValueError):
                doctor.split_command(broken)

    def test_unquoted_glob_is_not_checked(self) -> None:
        gone = self.base / "none"
        globs = (f"python3 {gone}/hook?/x.py", f"python3 {gone}/*/x.py", f"{gone}/[ab].sh",
                 f"uv run --directory {gone}/* x.py")
        checks = self.assert_rows({**dict.fromkeys(globs, doctor.PASS),
                                   f"python3 '{gone}/hook?/x.py'": f"missing: {gone}/hook?/x.py",
                                   f"python3 {gone}/hook\\?.py": f"missing: {gone}/hook?.py"})
        for command in globs:
            self.assertIn("not checked: ", checks[command].detail)

    def test_missing_path_after_an_unknown_flag_may_be_its_value(self) -> None:
        good, gone = self.write("other/hook.js", "x\n"), self.base / "gone.txt"
        self.add_commands(f"node --brand-new-flag {gone} {good}", f"uv run --brand-new-flag {gone} {good}",
                          f"node --brand-new-flag {gone} {gone}2", f"node --brand-new-flag {gone}",
                          f"node --no-warnings {gone} {good}")
        with mock.patch.object(doctor, "DETAIL_MAX", 10_000):
            checks = self.settings_checks()
        for head in ("node", "uv run"):
            self.assertEqual(checks[f"{head} --brand-new-flag {gone} {good}"].result, doctor.WARN)
        for command in (f"node --brand-new-flag {gone} {gone}2", f"node --brand-new-flag {gone}",
                        f"node --no-warnings {gone} {good}"):
            self.assertEqual(checks[command].detail, f"missing: {gone}", command)

    def test_case_pattern_is_not_a_command(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        pattern = self.base / "no/project"
        self.assert_rows({
            f'case "$PWD" in\n  {pattern}) exit 0 ;;\nesac\npython3 {good}': doctor.PASS,
            f'case "$PWD" in\n  ({pattern} | {pattern}2)\n    exit 0 ;;\nesac\npython3 {good}': doctor.PASS,
            f'case "$PWD" in {pattern}) exit 0;; {pattern}2);; esac; python3 {good}': doctor.PASS,
            f"case a in b);; {pattern}) true;; esac": doctor.PASS,
            f"case a in a) case b in {pattern}) ;; esac;; {pattern}) ;; esac": doctor.PASS,
            f"if true; then case a in\n{pattern}) ;;\nesac; fi": doctor.PASS,
            f"X=$(case a in {pattern}) echo b;; esac) python3 {good}": doctor.PASS,
            f"case a in {pattern}) python3 {gone};; esac": f"missing: {gone}",
            f"case a in\n  a)\n    {gone} ;;\nesac": f"missing: {gone}",
            f"case a in {pattern}) (true);; esac\npython3 {gone}": f"missing: {gone}",
            f"case a in {pattern}) ;; esac; {gone}": f"missing: {gone}",
            f"echo case a in\n{gone}": f"missing: {gone}"})

    def test_interpreter_found_by_a_substitution_runs_the_script(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        finders = ("$(mise which python3)", "$(command -v python3 || echo python3)", "`pyenv which python3`",
                   "$(which python3)", "$(pick-interpreter)", '"$(command -v python3)"', "$(command -v uv) run",
                   "$(which python3) -u", "$(bash pick.sh /usr/bin/python3) -W ignore")
        self.assert_rows({**{f"{finder} {gone}": f"missing: {gone}" for finder in finders},
                          **{f"{finder} {good} {gone}": doctor.PASS for finder in finders},
                          f"$(which python3) -c 'open(\"{gone}\")'": doctor.PASS,
                          f"$(command -v jq) -r .x {gone}": doctor.PASS})

    def test_shift_in_arithmetic_is_not_a_here_document(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        self.assert_rows({f"(( mask = 1 << 2 ))\npython3 {gone}": f"missing: {gone}",
                          f"true && ((mask=1<<2)); python3 {gone}": f"missing: {gone}",
                          f"for (( i = 1; i < 9; i <<= 1 )); do true; done\npython3 {gone}": f"missing: {gone}",
                          f"echo $((1 << 2))\npython3 {gone}": f"missing: {gone}",
                          f"(( n = $(python3 {gone}) ))": f"missing: {gone}",
                          f"((python3 {gone}) && (true))": f"missing: {gone}",
                          f"(( (3 + 4)/total ))\npython3 {good}": doctor.PASS})

    def test_here_document_without_an_end_is_not_dropped_in_silence(self) -> None:
        gone = self.base / "gone.py"
        checks = self.assert_rows({f"cat <<EOF\npython3 {gone}": doctor.PASS, f"cat <<EOF\n{gone}\nEOF": doctor.PASS})
        self.assertIn("not checked: text after <<EOF (no closing line)", checks[f"cat <<EOF\npython3 {gone}"].detail)
        self.assertEqual(checks[f"cat <<EOF\n{gone}\nEOF"].detail, "no file paths")

    def test_here_document_fed_to_a_shell_is_commands(self) -> None:
        good, gone = self.write("other/hook.sh", "true\n"), self.base / "gone.sh"
        feeds = ("sh <<'EOF'", "bash -eu <<EOF", "/bin/sh <<EOF", "dash <<EOF", "ksh <<EOF", "A=1 bash -s -- x <<EOF",
                 "env A=1 sh <<EOF", "true && sh <<EOF && true", "sh <<EOF 2>/dev/null")
        others = ("cat <<EOF", "tee /dev/null <<EOF", "python3 - <<EOF", f"bash {good} <<EOF", "bash -c cat <<EOF",
                  "cat <<EOF | grep x", "true sh <<EOF")
        self.assert_rows({**{f"{feed}\n{gone}\nEOF": f"missing: {gone}" for feed in feeds},
                          **{f"{feed}\ntrue\n{good}\nEOF": doctor.PASS for feed in feeds},
                          **{f"{other}\n{gone}\nEOF": doctor.PASS for other in others},
                          f"sh <<EOF\n{gone}": f"missing: {gone}",
                          f"sh <<A <<B\n{gone}\nA\n{good}\nB": doctor.PASS,
                          f"X=$(sh <<EOF\n{gone}\nEOF\n) true": f"missing: {gone}"})

    def test_maybe_value_in_one_command_does_not_hide_a_failure_in_another(self) -> None:
        good, gone = self.write("other/hook.py", "print('ok')\n"), self.base / "gone.py"
        unsure = f"node --brand-new-flag {gone} {good}"
        self.assert_rows({f"{unsure}; python3 {gone}": f"missing: {gone}",
                          f"python3 {gone}; {unsure}": f"missing: {gone}",
                          f"{unsure}; X=$(python3 {gone})": f"missing: {gone}"})
        self.add_commands(f"{unsure}; python3 {good}")
        with mock.patch.object(doctor, "DETAIL_MAX", 10_000):
            self.assertEqual(self.settings_checks()[f"{unsure}; python3 {good}"].result, doctor.WARN)

    def test_dollar_home_that_reaches_env_unexpanded_is_a_problem(self) -> None:
        """env expands ${HOME} in a -S string by itself and stops with an error at $HOME."""
        self.write("home/tools/hook.py", "print('ok')\n")
        note = "quoted ~ is not expanded by the shell: $HOME/tools/hook.py"
        expected = {"env -S 'python3 $HOME/tools/hook.py'": note, 'env -S "python3 \\$HOME/tools/hook.py"': note,
                    "env -S python3\\ '$HOME'/tools/hook.py": note,
                    "env -S 'python3 ${HOME}/tools/hook.py'": doctor.PASS,
                    'env -S "python3 ${HOME}/tools/hook.py"': doctor.PASS,
                    'env -S "python3 $HOME/tools/hook.py"': doctor.PASS,
                    "env -S 'python3 -u' $HOME/tools/hook.py": doctor.PASS}
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "home")}):
            self.assert_rows(expected)

    def test_quote_and_comment_inside_an_expansion(self) -> None:
        good = self.write("other/hook.py", "print('ok')\n")
        self.assertEqual(doctor.split_command('python3 /a/x.py "${X:-it\'s}"'), ["python3", "/a/x.py", "${X:-it's}"])
        note = "X=$(true # it's a note\n)"
        self.assertEqual(doctor.split_command(f"{note} python3 /a/x.py"), [note, "python3", "/a/x.py"])
        self.assert_rows({f'python3 {good} "${{X:-it\'s}}"': doctor.PASS, f"{note} python3 {good}": doctor.PASS})

    def test_long_command_item_is_truncated(self) -> None:
        long_path = self.write("d/" + "x" * 90 + ".py", "pass\n")
        self.add_commands(f"python3 {long_path}")
        items = [i for i in self.settings_checks() if i.endswith("xxxx.py")]
        self.assertEqual(len(items), 1)
        self.assertEqual(len(items[0]), doctor.DETAIL_MAX)
        self.assertTrue(items[0].startswith("..."), "the script name survives truncation")

    def test_unreadable_settings_is_one_failure(self) -> None:
        (self.target / "settings.json").write_text("{not json", encoding="utf-8")
        checks = [c for c in self.diagnose() if c.kind == "settings"]
        self.assertEqual([c.result for c in checks], [doctor.FAIL])


# Denies when DENY_ALL is set, crashes with the value of CRASH_WITH in its message.
ENV_HOOK = """import json, os, sys
if '--self-test' in sys.argv:
    sys.exit(0)
payload = json.load(sys.stdin)
if os.environ.get('CRASH_WITH'):
    sys.exit('cannot use ' + os.environ['CRASH_WITH'])
command = payload.get('tool_input', {}).get('command', '')
decision = 'deny' if 'deny' in command or os.environ.get('DENY_ALL') else 'allow'
print(json.dumps({'hookSpecificOutput': {'permissionDecision': decision}}))
"""
ALLOW_PROBE = "hooks/guard.py :: plain command passes"


class ProbeEnvTest(DoctorCase):
    def probe(self, env: object, item: str = ALLOW_PROBE) -> doctor.Check:
        (self.target / "hooks/guard.py").write_text(ENV_HOOK, encoding="utf-8")
        path = self.target / "settings.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "env": env}), encoding="utf-8")
        return next(c for c in self.diagnose() if (c.kind, c.item) == ("probe", item))

    def test_settings_env_reaches_the_hook_and_is_named_not_shown(self) -> None:
        check = self.probe({"DENY_ALL": "s3cret-value", "UNRELATED": "other-value"})
        self.assertEqual(check.result, doctor.FAIL)
        self.assertEqual(check.detail, "expected allow, got deny; settings.json env applied: DENY_ALL")

    def test_settings_env_value_is_masked_in_a_crash_message(self) -> None:
        check = self.probe({"CRASH_WITH": "s3cret-value"})
        self.assertEqual(check.result, doctor.FAIL)
        self.assertNotIn("s3cret", check.detail)
        self.assertIn("exit 1: cannot use <CRASH_WITH>", check.detail)
        lines = self.probe({"CRASH_WITH": "first-line\nlast-line"})
        self.assertNotIn("last-line", lines.detail, "masked before the last line is picked")
        long_value = self.probe({"CRASH_WITH": "k" * 200})
        self.assertNotIn("kkk", long_value.detail, "masked before the detail is cut")

    def test_piece_of_a_settings_env_value_is_masked(self) -> None:
        values = ("admin:s3cretpw99", "s3cretpw99 ", "https://bot:s3cretpw99@example.test/x", "a=1;pw=s3cretpw99",
                  '{"pw": "s3cretpw99"}', "x,s3cretpw99\ny")
        for value in values:
            with self.subTest(value=value):
                proc = subprocess.CompletedProcess(["x"], 1, "", "ValueError: bad password s3cretpw99")
                line = doctor._last_line(proc, {"DB_LOGIN": value, "OTHER": "LOGIN"})
                self.assertEqual(line, "ValueError: bad password <DB_LOGIN>")
        proc = subprocess.CompletedProcess(["x"], 1, "", "bad s3cretpw99-long and use of a key")
        line = doctor._last_line(proc, {"A": "s3cretpw99", "B": "u:s3cretpw99-long", "C": "of/a/key", "D": "A,<B>"})
        self.assertEqual(line, "bad <B> and use of a key", "longest first; short pieces are left alone")

    def test_long_dotted_piece_of_a_settings_env_value_is_masked(self) -> None:
        proc = subprocess.CompletedProcess(["x"], 1, "", "ValueError: bad payload middlepart0")
        for value in ("firstpart00.middlepart0.lastpart000", "Bearer firstpart00.middlepart0"):
            with self.subTest(value=value):
                self.assertEqual(doctor._last_line(proc, {"API_JWT": value}), "ValueError: bad payload <API_JWT>")
        proc = subprocess.CompletedProcess(["x"], 1, "", "example json file: no route to other.test")
        line = doctor._last_line(proc, {"URL": "https://api.example.test/conf.json"})
        self.assertEqual(line, "example json file: no route to other.test", "short host and file name pieces stay")

    def test_odd_settings_env_does_not_break_doctor(self) -> None:
        for env in (None, [], "x", {"DENY_ALL": 1, "A": None, "B": ["x"]}, {}, {"PATH": "/nonexistent"}):
            with self.subTest(env=env):
                self.assertEqual(self.probe(env).result, doctor.PASS)
        broken = self.probe({"BAD": "a\0b"})
        self.assertEqual(broken.result, doctor.FAIL)
        self.assertIn("cannot run hook: ValueError", broken.detail)

    def test_process_env_is_kept(self) -> None:
        with mock.patch.dict(os.environ, {"DENY_ALL": "1"}):
            self.assertEqual(self.probe({"OTHER": "x"}).result, doctor.FAIL)


class PackagedProbeTest(unittest.TestCase):
    def packaged_checks(self, env: dict[str, str] | None = None) -> list[doctor.Check]:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve() / ".claude"
            with mock.patch.dict(os.environ, {"HOME": tmp}):
                inst.install(target, ("hooks",))
                hooks = [a for a in asset_mod.load_manifest() if a.is_hook and a.probes]
                return [c for h in hooks for c in doctor.check_probes(h, target, sys.executable, env or {})]

    def test_packaged_guards_answer_their_manifest_probes(self) -> None:
        checks = self.packaged_checks()
        self.assertEqual(len(checks), 9, [c.item for c in checks])
        self.assertEqual([c.result for c in checks], [doctor.PASS] * 9,
                         [(c.item, c.detail) for c in checks])

    def test_unusable_guard_setting_fails_the_allow_probes(self) -> None:
        checks = self.packaged_checks({"PUSH_GUARD_EXTRA_BRANCHES": "staging production"})
        failed = [c for c in checks if c.result == doctor.FAIL]
        self.assertEqual(len(failed), 2, [(c.item, c.detail) for c in checks])
        for check in failed:
            self.assertIn("got deny; settings.json env applied: PUSH_GUARD_EXTRA_BRANCHES", check.detail)

    def test_valid_guard_settings_are_not_reported_as_broken(self) -> None:
        settings = ({"PUSH_GUARD_EXTRA_BRANCHES": "feat/probe,refs/heads/feat/dev-tools"},
                    {"PUSH_GUARD_EXTRA_PREFIXES": "feat/*, lapbar-probe"},
                    {"PUSH_GUARD_EXTRA_PREFIXES": "f,l,p,z"}, {"SUBAGENT_EFFORT_CAP": "medium"},
                    {"SUBAGENT_EFFORT_CAP": "low"}, {"PUSH_GUARD_EXTRA_BRANCHES": "staging"})
        for env in settings:
            with self.subTest(env=env):
                failed = [(c.item, c.detail) for c in self.packaged_checks(env) if c.result != doctor.PASS]
                self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
