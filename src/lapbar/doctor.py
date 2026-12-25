"""`lapbar doctor`: verify assets exist, hooks are wired, every settings.json hook
command points at real files, and hooks pass their self-tests and probes.

A probe feeds a hook a sample stdin payload from the manifest and checks that the
hook really answers `deny` or `allow`, so a guard that silently stopped guarding
shows up as a failure.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from itertools import dropwhile
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from lapbar import assets as asset_mod
from lapbar import settings_wiring as wiring
from lapbar.assets import Asset, AssetRoot, Probe
from lapbar.command_words import (HOME_TOKENS, Word, heredoc_readers, simple_commands, split_command,
                                  whole_substitution)
from lapbar.tables import format_table

DEFAULT_TARGET = "~/.claude"
HEADERS = ("check", "item", "result", "detail")
# WARN: could not be checked and looks unusual. Shown and counted, but the exit code stays 0.
PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
SELFTEST_TIMEOUT_SECONDS = 60
PROBE_TIMEOUT_SECONDS = 10
DETAIL_MAX = 80
PYTHON_LAUNCHER = "python3"
# Claude Code hook protocol: exit 2 blocks the tool call; exit 0 may carry a JSON reply.
HOOK_BLOCK_EXIT = 2
DECISION_ALLOW, DECISION_DENY = "allow", "deny"
NOT_JSON_NOTE = "stdout is not a single JSON object"
PYTHON_SUFFIX = ".py"
# Settings check: in every simple command of a hook command, the executed file is its first
# word, or the first operand after an interpreter. `env` and `uv run` start another command.
PYTHON_KIND, SHELL_KIND, NODE_KIND, UV_KIND, ENV_KIND = "python", "shell", "node", "uv", "env"
PYTHON_NAME = re.compile(r"python[0-9.]*")
SHELL_NAMES = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
UV_RUN = "run"
ENV_SPLIT_FLAGS = frozenset({"-S", "--split-string"})
END_OF_FLAGS = "--"
SHORT_CLUSTER = re.compile(r"-[A-Za-z].+")
SHELL_CLUSTER = re.compile(r"[-+][A-Za-z]+")
SHELL_VALUE_LETTERS = "oO"  # `-eo pipefail`: each o or O in the cluster takes one word


@dataclass(frozen=True)
class Flags:
    """How a launcher reads its own flags, up to the script it runs."""

    value: frozenset[str]  # the next word is the flag's value, not the script
    code: frozenset[str]  # inline code or a module follows instead of a script file
    alone: re.Pattern[str]  # known to take no separate word; any other flag is unknown
    directory: frozenset[str] = frozenset()  # value flags that change the working directory


# Taken from each program's --help and measured (python 3.15, bash 3.2, node 26, uv 0.14).
FLAGS = {
    PYTHON_KIND: Flags(
        value=frozenset({"-W", "-X", "--check-hash-based-pycs"}),
        code=frozenset({"-c", "-m"}),
        alone=re.compile(r"-[A-Za-z?]*|--(help|version).*")),
    SHELL_KIND: Flags(
        value=frozenset({"--rcfile", "--init-file"}),
        code=frozenset({"-c"}),
        alone=re.compile(r"[-+][A-Za-z]*|--(login|norc|noprofile|noediting|posix|restricted|verbose)")),
    NODE_KIND: Flags(
        value=frozenset("""-r --require --import --loader --experimental-loader -C --conditions --env-file
            --env-file-if-exists --input-type --title --icu-data-dir --openssl-config --disable-proto
            --disable-warning --redirect-warnings --unhandled-rejections --dns-result-order
            --diagnostic-dir --report-dir --report-directory --report-filename --report-signal
            --inspect-port --debug-port --localstorage-file --max-http-header-size --secure-heap
            --secure-heap-min --tls-cipher-list --tls-keylog --trace-event-categories
            --trace-event-file-pattern --v8-pool-size --watch-path --allow-fs-read --allow-fs-write
            --cpu-prof-dir --cpu-prof-name --heap-prof-dir --heap-prof-name""".split()),
        code=frozenset({"-e", "-p", "-pe", "--eval", "--print"}),
        alone=re.compile(r"-[a-z]?|--(no|allow|enable|experimental|force|inspect|report|trace|use)-.*"
                         r"|--(check|inspect|permission|preserve-symlinks.*|throw-deprecation|watch"
                         r"|pending-deprecation|test|expose-gc|cpu-prof|heap-prof)")),
    UV_KIND: Flags(
        value=frozenset("""--extra --no-extra --group --no-group --only-group --no-editable-package --env-file
            -w --with --with-editable --with-requirements --package --python-platform --index
            --default-index -i --index-url --extra-index-url -f --find-links --index-strategy
            --keyring-provider -P --upgrade-package --upgrade-group --resolution --prerelease
            --prerelease-package --fork-strategy --exclude-newer --exclude-newer-package
            --no-sources-package --reinstall-package --link-mode -C --config-setting
            --config-settings-package --no-build-isolation-package --no-build-package
            --no-binary-package --cache-dir --refresh-package -p --python --color --tls-ca-store
            --allow-insecure-host --directory --project --config-file""".split()),
        code=frozenset({"-m", "--module"}),
        alone=re.compile(r"-[A-Za-z]*|--(no|all|only|require)-.*|--(dev|exact|isolated|active|locked"
                         r"|frozen|script|gui-script|upgrade|reinstall|compile-bytecode|refresh|quiet"
                         r"|verbose|offline|system-certs|native-tls|managed-python|help)"),
        directory=frozenset({"--directory"})),
    ENV_KIND: Flags(
        value=frozenset({"-u", "--unset", "-C", "--chdir", "-P", "-a", "--argv0"}),
        code=ENV_SPLIT_FLAGS,
        alone=re.compile(r"-[A-Za-z0]*|--(ignore-environment|null|debug|list-signal-handling)"
                         r"|--(block|default|ignore)-signal.*"),
        directory=frozenset({"-C", "--chdir"})),
}
ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
STDIN_LETTER = "s"  # `bash -s -- args`: the commands come from stdin
QUOTED_HOME_NOTE = "quoted ~ is not expanded by the shell"
# Probes run with the `env` block of settings.json. An allow probe that a valid setting of the
# owner would deny is moved out of its way: another branch name, an effort no cap can forbid.
PUSH_PROBE = re.compile(r"(git push origin )([^\s:]+)")
EXTRA_BRANCHES_ENV, EXTRA_PREFIXES_ENV = "PUSH_GUARD_EXTRA_BRANCHES", "PUSH_GUARD_EXTRA_PREFIXES"
SPARE_BRANCH_HEADS = ("lapbar-probe", "probe", "x-probe", "0-probe", "zz-probe", "Probe")
EFFORT_CAP_ENV, EFFORT_BELOW_ANY_CAP = "SUBAGENT_EFFORT_CAP", "medium"
MASK_MIN_CHARS = 4  # shorter env values are not secrets, and masking "1" would garble the message
MASK_SEPARATORS = re.compile(r"""[\s,:;=@/&?#|"'(){}\[\]<>]+""")  # where a hook may cut a value
MASK_DOT = "."  # also inside host and file names, so only long pieces around it are masked
MASK_DOTTED_MIN_CHARS = 8
MASK_PLACEHOLDER = 0xE000  # private-use characters stand in for the keys until every value is out


@dataclass(frozen=True)
class Check:
    kind: str
    item: str
    result: str
    detail: str = ""


def add_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "doctor", help="check installed assets, wiring, settings hook commands, self-tests and probes")
    parser.add_argument("--target", default=DEFAULT_TARGET,
                        help="Claude Code home to check (default: ~/.claude)")
    parser.set_defaults(func=run)
    return parser


def run(args: argparse.Namespace) -> int:
    target = wiring.absolute_target(Path(args.target))
    checks = diagnose(target)
    print(f"lapbar doctor -> {target}")
    print(format_table(HEADERS, [(c.kind, c.item, c.result, c.detail) for c in checks]))
    passed, warned, failed = (sum(c.result == r for c in checks) for r in (PASS, WARN, FAIL))
    warnings = f"{warned} warning(s), " if warned else ""
    print(f"{passed} passed, {warnings}{failed} failed")
    return exit_code(checks)


def exit_code(checks: tuple[Check, ...]) -> int:
    return 1 if any(c.result == FAIL for c in checks) else 0


def diagnose(target: Path, assets_root: AssetRoot | None = None,
             python: str | None = None) -> tuple[Check, ...]:
    """Run every check. `python` overrides the interpreter used for self-tests and probes."""
    target = wiring.absolute_target(target)  # same absolute form install wires
    manifest = asset_mod.load_manifest(assets_root)
    hooks = tuple(a for a in manifest if a.is_hook)
    exist = tuple(_check_exists(a, target) for a in manifest)
    wired = _check_wiring(tuple(h for h in hooks if h.is_wired_hook), target)
    settings = check_settings(target)
    interpreter = python or shutil.which(PYTHON_LAUNCHER)
    selftests = tuple(_check_selftest(h, target, interpreter) for h in hooks if h.selftest)
    env = settings_env(target)
    probes = tuple(c for h in hooks for c in check_probes(h, target, interpreter, env))
    return exist + wired + settings + selftests + probes


def _check_exists(asset: Asset, target: Path) -> Check:
    found = (target / asset.dst).is_file()
    return Check("asset", asset.dst, PASS if found else FAIL, "" if found else "missing")


def _check_wiring(hooks: tuple[Asset, ...], target: Path) -> tuple[Check, ...]:
    try:
        settings = wiring.load_settings(target)
    except wiring.SettingsError as exc:
        return (Check("wiring", wiring.SETTINGS_NAME, FAIL, _short(str(exc))),)
    return tuple(_wiring_check(h, settings, target) for h in hooks)


def _wiring_check(hook: Asset, settings: dict, target: Path) -> Check:
    command = wiring.hook_command(target, hook.dst)
    ok = wiring.is_wired(settings, hook.event, hook.matcher, command)
    where = f"hooks.{hook.event} [{hook.matcher or '*'}]"
    detail = where if ok else f"command not found under {where}"
    return Check("wiring", hook.dst, PASS if ok else FAIL, _short(detail))


def _check_selftest(hook: Asset, target: Path, interpreter: str | None) -> Check:
    path = target / hook.dst
    if interpreter is None:
        return Check("selftest", hook.dst, FAIL, "python3 not found on PATH")
    if not path.is_file():
        return Check("selftest", hook.dst, FAIL, "hook file missing")
    try:
        proc = subprocess.run([interpreter, str(path), "--self-test"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=SELFTEST_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return Check("selftest", hook.dst, FAIL, f"timed out after {SELFTEST_TIMEOUT_SECONDS}s")
    if proc.returncode == 0:
        return Check("selftest", hook.dst, PASS)
    return Check("selftest", hook.dst, FAIL, _short(f"exit {proc.returncode}: {_last_line(proc)}"))


def settings_env(target: Path) -> dict[str, str]:
    """The `env` block Claude Code adds to every hook; entries that are not strings are left out."""
    try:
        env = wiring.load_settings(target).get("env")
    except wiring.SettingsError:  # reported by the wiring check
        return {}
    return {k: v for k, v in env.items() if isinstance(v, str)} if isinstance(env, dict) else {}


def check_probes(hook: Asset, target: Path, interpreter: str | None,
                 env: Mapping[str, str] = MappingProxyType({})) -> tuple[Check, ...]:
    """Run each manifest probe through the hook as settings.json would launch it, with its `env`."""
    return tuple(_run_probe(hook, probe, target, interpreter, env) for probe in hook.probes)


def _probe_argv(hook: Asset, target: Path, interpreter: str) -> list[str]:
    argv = shlex.split(wiring.hook_command(target, hook.dst))
    if argv and argv[0] == PYTHON_LAUNCHER:
        return [interpreter, *argv[1:]]
    return argv


def _run_probe(hook: Asset, probe: Probe, target: Path, interpreter: str | None,
               env: Mapping[str, str]) -> Check:
    item = f"{hook.dst} :: {probe.name}"
    if interpreter is None:
        return Check("probe", item, FAIL, "python3 not found on PATH")
    if not (target / hook.dst).is_file():
        return Check("probe", item, FAIL, "hook file missing")
    hook_env = {**os.environ, **env}
    env_note = _env_note(target / hook.dst, env)
    try:
        proc = subprocess.run(_probe_argv(hook, target, interpreter),
                              input=json.dumps(_probe_input(probe, hook_env)),
                              capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS,
                              cwd=target, env=hook_env)
    except subprocess.TimeoutExpired:
        return Check("probe", item, FAIL, f"timed out after {PROBE_TIMEOUT_SECONDS}s{env_note}")
    except (OSError, ValueError) as exc:  # ValueError: a NUL in an env value
        return Check("probe", item, FAIL, f"cannot run hook: {type(exc).__name__}{env_note}")
    decision, error, note = _decision(proc, env)
    if error is not None:
        return Check("probe", item, FAIL, _short(error) + env_note)
    suffix = f" ({note})" if note else ""
    if decision == probe.expect:
        return Check("probe", item, PASS, _short(decision + suffix))
    return Check("probe", item, FAIL,
                 _short(f"expected {probe.expect}, got {decision}{suffix}") + env_note)


def _env_note(hook_path: Path, env: Mapping[str, str]) -> str:
    """Say that settings.json `env` was applied, naming the keys the hook reads. Never a value."""
    if not env:
        return ""
    try:
        source = hook_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        source = ""
    words = set(re.findall(r"\w+", source))
    names = ", ".join(k for k in env if k in words)
    return "; settings.json env applied" + (f": {names}" if names else "")


def _probe_input(probe: Probe, env: Mapping[str, str]) -> dict:
    """The probe's payload; an allow probe steps around what the owner's settings forbid."""
    tool_input = probe.input.get("tool_input")
    if probe.expect != DECISION_ALLOW or not isinstance(tool_input, dict):
        return probe.input
    push = PUSH_PROBE.fullmatch(str(tool_input.get("command", "")))
    if push:
        tool_input = {**tool_input, "command": push[1] + _unprotected_branch(push[2], env)}
    if "effort" in tool_input and env.get(EFFORT_CAP_ENV):
        tool_input = {**tool_input, "effort": EFFORT_BELOW_ANY_CAP}
    return {**probe.input, "tool_input": tool_input}


def _unprotected_branch(branch: str, env: Mapping[str, str]) -> str:
    """`branch`, or the same last part under another head when the settings protect it."""
    names = _branch_entries(env, EXTRA_BRANCHES_ENV)
    prefixes = tuple(p for p in (n.removesuffix("*") for n in _branch_entries(env, EXTRA_PREFIXES_ENV)) if p)
    tail = branch.rpartition("/")[2]
    candidates = (branch, *(f"{head}/{tail}" for head in SPARE_BRANCH_HEADS))
    return next((c for c in candidates if c not in names and not c.startswith(prefixes)), branch)


def _branch_entries(env: Mapping[str, str], key: str) -> tuple[str, ...]:
    """Entries of a comma-separated guard setting, spelled the way the guard compares them."""
    return tuple(entry.strip().removeprefix("refs/heads/").removeprefix("heads/")
                 for entry in env.get(key, "").split(","))


def _decision(proc: subprocess.CompletedProcess,
              env: Mapping[str, str]) -> tuple[str | None, str | None, str]:
    """(decision, error, note). Exit 2 blocks; exit 0 answers with JSON or allows by silence."""
    if proc.returncode == HOOK_BLOCK_EXIT:
        return DECISION_DENY, None, ""
    if proc.returncode != 0:
        return None, f"exit {proc.returncode}: {_last_line(proc, env)}", ""
    reply, note = _reply(proc.stdout or "")
    output = reply.get("hookSpecificOutput") if reply else None
    decision = output.get("permissionDecision") if isinstance(output, dict) else None
    return (decision if isinstance(decision, str) else DECISION_ALLOW), None, note


def _reply(stdout: str) -> tuple[dict | None, str]:
    """Claude Code reads stdout as one JSON object; anything else carries no decision."""
    text = stdout.strip()
    if not text:
        return None, ""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None, NOT_JSON_NOTE
    return (value, "") if isinstance(value, dict) else (None, NOT_JSON_NOTE)


def check_settings(target: Path) -> tuple[Check, ...]:
    """Every hook command in settings.json, lapbar's or not, must point at real files."""
    try:
        settings = wiring.load_settings(target)
    except wiring.SettingsError as exc:
        return (Check("settings", wiring.SETTINGS_NAME, FAIL, _short(str(exc))),)
    commands = _all_commands(settings)
    bad = tuple(Check("settings", short_tail(repr(c)), FAIL, "command is not a string")
                for c in commands if not isinstance(c, str))
    unique = tuple(dict.fromkeys(c for c in commands if isinstance(c, str)))
    return tuple(_settings_check(c) for c in unique) + bad


def _all_commands(settings: dict) -> tuple[object, ...]:
    hooks = settings.get("hooks") or {}
    return tuple(
        spec["command"]
        for entries in hooks.values() for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
        for spec in entry["hooks"] if isinstance(spec, dict) and "command" in spec
    )


def _settings_check(command: str) -> Check:
    item = short_tail(command)
    try:
        words = split_command(command)
        targets = exec_targets(words)
    except ValueError:
        return Check("settings", item, FAIL, "cannot split command (unclosed quote)")
    doubts = [t.word for t in targets if t.rivals]
    known = [t for t in targets if not t.rivals]
    quoted = [t for t in known if t.path.literal_home]
    unchecked = [t for t in known if not t.path.literal_home and not t.is_checkable]
    checked = [t for t in known if not t.path.literal_home and t.is_checkable]
    problems = ([f"{QUOTED_HOME_NOTE}: {t.word if t.word.literal_home else t.path}" for t in quoted]
                + [p for p in (_path_problem(t.shown, Path(t.path)) for t in checked) if p])
    if problems:
        return Check("settings", item, FAIL, "; ".join(problems))
    if doubts:
        return Check("settings", item, WARN, _short(
            f"cannot tell which word is the script (unknown flag before {doubts[0]!r})"))
    argument_paths = sum(_is_path_candidate(w) and w not in {t.word for t in known} for w in words)
    notes = [str(t.word) for t in unchecked]
    notes += [f"{argument_paths} argument path(s)"] if argument_paths else []
    notes += [f"text after {document.opener} (no closing line)" for reader, document in heredoc_readers(words)
              if not document.closed and not _reads_commands(reader)]
    detail = f"{len(checked)} path(s) ok" if checked else "no file paths"
    if notes:
        detail += f", not checked: {', '.join(notes)}"
    return Check("settings", item, PASS, _short(detail))


def _may_exist(target: Target) -> bool:
    if target.path.literal_home:
        return False
    return not target.is_checkable or Path(target.path).exists()


NO_FOLDER = Word("")


@dataclass(frozen=True)
class Target:
    """A file a hook command runs. `folder` is where its launcher moves to first (`uv run
    --directory`, `env -C`). `rivals` marks a word read as the script after an unknown flag: it
    may be the flag's value, and then one of these later paths is the script."""

    word: Word
    folder: Word = NO_FOLDER
    rivals: tuple[Word, ...] = ()

    @property
    def path(self) -> Word:
        return _in_folder(self.folder, self.word)

    @property
    def shown(self) -> str:
        return str(self.path if self.folder else self.word)

    @property
    def is_checkable(self) -> bool:
        path = self.path
        return "$" not in path and not path.unresolved and path.startswith("/")


def exec_targets(words: list[Word]) -> tuple[Target, ...]:
    """The files a hook command runs: in each simple command, its first word when that is a
    path, or the script an interpreter is given. Arguments and redirect targets are not.
    Commands inside an unquoted substitution, or in a here-document that a shell reads, count too."""
    found = [t for command in simple_commands(words) for t in _command_targets(command)]
    inner = [c for w in words for c in w.commands]
    inner += [document.body for reader, document in heredoc_readers(words) if _reads_commands(reader)]
    found += [t for command in inner for t in exec_targets(split_command(command))]
    return tuple({(t, t.path.literal_home): t for t in found}.values())


def _command_targets(words: tuple[Word, ...], folder: Word = NO_FOLDER) -> tuple[Target, ...]:
    words = _without_assignments(words)
    if not words:
        return ()
    head, args = words[0], words[1:]
    is_file = _is_path_candidate(head) or (bool(folder) and head.endswith(PYTHON_SUFFIX))
    own = (Target(head, folder),) if is_file else ()
    kind = _launcher_of(head)
    if kind is None and whole_substitution(head):  # `$(pick-interpreter) x.py`
        return own + tuple(Target(w, folder) for w in args[:1] if _is_path_candidate(w))
    if kind == UV_KIND:  # `uv [flags] run [flags] command`
        before = _operands(args, UV_KIND, folder)
        if before is None or before.words[:1] != (UV_RUN,):
            return own
        args, folder = before.words[1:], before.folder
    return own + (_launched(args, kind, folder) if kind else ())


def _without_assignments(words: tuple[Word, ...]) -> tuple[Word, ...]:
    return tuple(dropwhile(lambda w: ENV_ASSIGNMENT.match(w) is not None, words))


def _reads_commands(words: tuple[Word, ...]) -> bool:
    """Whether a simple command is a shell that reads its commands from stdin."""
    words = _without_assignments(words)
    kind = _launcher_of(words[0]) if words else None
    operands = _operands(words[1:], kind, NO_FOLDER) if kind in (SHELL_KIND, ENV_KIND) else None
    if operands is None:
        return False
    if kind == ENV_KIND:
        return _reads_commands(operands.words)
    flags = words[1:len(words) - len(operands.words)]
    return not operands.words or any(
        SHELL_CLUSTER.fullmatch(f) and f.startswith("-") and STDIN_LETTER in f for f in flags)


def _launcher_of(head: Word) -> str | None:
    """The launcher a command starts with. In `$(mise which python3) x.py` it is the last launcher
    name inside the substitution."""
    looked_up = [w for command in whole_substitution(head) for w in split_command(command)]
    kinds = [_launcher_kind(Path(name).name) for name in looked_up or [head]]
    return next((kind for kind in reversed(kinds) if kind), None)


def _launcher_kind(name: str) -> str | None:
    if PYTHON_NAME.fullmatch(name):
        return PYTHON_KIND
    if name in SHELL_NAMES:
        return SHELL_KIND
    return name if name in (NODE_KIND, UV_KIND, ENV_KIND) else None


def _launched(args: tuple[Word, ...], kind: str, folder: Word) -> tuple[Target, ...]:
    """What a launcher runs, given the words after its name."""
    operands = _operands(args, kind, folder)
    if operands is None:
        return _env_split_targets(args, folder) if kind == ENV_KIND else ()
    if not operands.words:
        return ()
    first, rest = operands.words[0], operands.words[1:]
    folder = operands.folder
    if kind in (ENV_KIND, UV_KIND):
        found = _command_targets(operands.words, folder)
    else:
        found = (Target(first, folder),) if folder or _is_path_candidate(first) else ()
    rivals = tuple(w for w in rest if _is_path_candidate(w)) if operands.after_unknown_flag else ()
    if any(_may_exist(Target(r, folder)) for r in rivals):  # then `first` may be the flag's value
        found = tuple(t for t in found if t.word != first)
    return found + ((Target(first, folder, rivals),) if rivals else ())


def _env_split_targets(args: tuple[Word, ...], folder: Word) -> tuple[Target, ...]:
    """`env -S "python3 -u x.py"`: the string is split into words and run as the command. No
    shell reads that string again, so a ~ in it stays a ~ unless it began the string unquoted. env
    itself expands `${HOME}` there, but stops with an error at a `$HOME` that the quotes kept."""
    at = next((i for i, w in enumerate(args) if w in ENV_SPLIT_FLAGS), None)
    if at is None or at + 1 >= len(args):
        return ()
    text = args[at + 1]
    live = 1 if text.startswith("~") and not text.literal_home else 0
    words = split_command(text)
    kept = HOME_TOKENS[:2] if text.kept_variable else HOME_TOKENS[:1]
    unexpanded = (Word(w, w.operator, literal_home=True) if w.startswith(kept) else w for w in words[live:])
    return _command_targets((*words[:live], *unexpanded, *args[at + 2:]), folder)


@dataclass(frozen=True)
class Operands:
    words: tuple[Word, ...]  # the script or command, then its arguments
    folder: Word
    after_unknown_flag: bool


def _operands(args: tuple[Word, ...], kind: str, folder: Word) -> Operands | None:
    """The words after a launcher's own flags; None when inline code or a module follows."""
    flags = FLAGS[kind]
    signs = ("-", "+") if kind == SHELL_KIND else ("-",)
    at, unknown = 0, False
    while at < len(args) and args[at].startswith(signs):
        flag = args[at]
        if flag == END_OF_FLAGS:
            at, unknown = at + 1, False
            break
        taken = _values_after(flag, kind)
        if taken is None:
            return None
        width, unknown = taken
        name, equals, value = flag.partition("=")
        if name in flags.directory:  # the shell expands a ~ after a space, but not after the =
            glued = Word(value, literal_home=value.startswith("~"), unresolved=flag.unresolved)
            folder = _in_folder(folder, glued if equals else next(iter(args[at + 1:at + 2]), NO_FOLDER))
        at += 1 + width
    return Operands(args[at:], folder, unknown)


def _values_after(flag: str, kind: str) -> tuple[int, bool] | None:
    """(how many of the next words this flag takes, whether that is a guess because the flag is
    not in the table); None when inline code or a module follows."""
    flags = FLAGS[kind]
    name, equals, _ = flag.partition("=")
    if name in flags.code:
        return None
    if name in flags.value:
        return (0 if equals else 1), False
    if kind == SHELL_KIND and SHELL_CLUSTER.fullmatch(flag):
        inline = flag.startswith("-") and "c" in flag
        return None if inline else (sum(flag.count(letter) for letter in SHELL_VALUE_LETTERS), False)
    if kind not in (SHELL_KIND, NODE_KIND) and SHORT_CLUSTER.fullmatch(flag):
        for i, letter in enumerate(flag[1:], start=2):  # -uW ignore, -Wignore, -Bc code
            if f"-{letter}" in flags.code:
                return None
            if f"-{letter}" in flags.value:
                return (0 if flag[i:] else 1), False
    return 0, not equals and flags.alone.fullmatch(flag) is None


def _is_path_candidate(token: str) -> bool:
    if token.startswith("-") or "://" in token:
        return False
    return "/" in token or token.startswith(HOME_TOKENS)


def _in_folder(folder: Word, word: Word) -> Word:
    """`word` as the shell expands it, read from `folder` when it is relative."""
    own = str(word) if word.literal_home else _expand_home(word)
    path = os.path.join(folder, own)
    base = folder if path != own else NO_FOLDER  # an absolute word leaves the folder out
    return Word(path, literal_home=word.literal_home or base.literal_home,
                unresolved=word.unresolved or base.unresolved)


def _expand_home(token: str) -> str:
    for prefix in HOME_TOKENS:
        if token == prefix or token.startswith(prefix + "/"):
            return str(Path.home()) + token[len(prefix):]
    return token


def _path_problem(token: str, path: Path) -> str | None:
    """Why this path breaks the hook command, or None when it is usable."""
    if not path.exists():
        return f"missing: {token}"
    if path.suffix != PYTHON_SUFFIX or not path.is_file():
        return None
    try:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    except SyntaxError as exc:
        return f"syntax error: {token}:{exc.lineno}"
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return f"unreadable: {token} ({type(exc).__name__})"
    return None


def _last_line(proc: subprocess.CompletedProcess,
               env: Mapping[str, str] = MappingProxyType({})) -> str:
    text = _masked(proc.stderr or proc.stdout or "", env)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1].strip() if lines else "no output"


def _masked(text: str, env: Mapping[str, str]) -> str:
    """`text` with every settings.json env value in it replaced by the key name: the whole value,
    the stripped one, a line of it, a piece between separators, each also as repr. Longest first."""
    parts = {part: i for i, value in enumerate(env.values())
             for part in (value, value.strip(), *value.splitlines(), *_value_pieces(value))}
    shapes = {shape: i for part, i in parts.items() for shape in (part, repr(part)[1:-1])}
    for shape in sorted(shapes, key=len, reverse=True):
        if len(shape) >= MASK_MIN_CHARS:
            text = text.replace(shape, chr(MASK_PLACEHOLDER + shapes[shape]))
    for i, key in enumerate(env):
        text = text.replace(chr(MASK_PLACEHOLDER + i), f"<{key}>")
    return text


def _value_pieces(value: str) -> tuple[str, ...]:
    pieces = MASK_SEPARATORS.split(value)
    dotted = (p for piece in pieces for p in piece.split(MASK_DOT) if len(p) >= MASK_DOTTED_MIN_CHARS)
    return (*pieces, *dotted)


def _short(text: str) -> str:
    return text if len(text) <= DETAIL_MAX else text[: DETAIL_MAX - 3] + "..."


def short_tail(text: str) -> str:
    """Keep the end of a long command: the script name is what tells rows apart."""
    return text if len(text) <= DETAIL_MAX else "..." + text[-(DETAIL_MAX - 3):]
