#!/usr/bin/env python3
"""git push guard (PreToolUse: Bash).

**Always denies** a `git push` that goes to develop / main / master / dev, or to a name added by env (below). The rule that push belongs to the
owner (~/.claude/rules/git-workflow.md) broke twice when it was only written down (a workflow description
misread as a go-ahead, then a reply to a sign-off list misread as delegation). A matcher cannot catch it, so this hook blocks the push.

Judgement is conservative (fail-closed):
- An explicit refspec (`origin develop`, `HEAD:develop`, `+develop`, `refs/heads/main`, `develop:develop`)
  is judged by its destination (after `:`, or the whole spec if there is none). Deletes (`:develop`, `--delete develop`) are blocked too.
- With no refspec (`git push`, `git push origin`, `git push -u origin HEAD`) the current branch and `@{push}`
  (a feature branch whose upstream points at develop) are resolved with real git. If that fails, deny.
- `--all`, `--mirror`, a matching push (`:`) and a pattern refspec (`refs/heads/*`) are denied. `--dry-run` gets no exception
  (the owner runs dry-runs). Shortened long options (`--mirr`) count as the full option, as git accepts them.
- The command is read the way a shell reads it (class Reader): comments, redirects (`2>&1`, `>/dev/null`) and the symbol that ends the command
  (`develop&`, `feat/x)`, `feat/x }`) are not part of a name, and a quoted symbol is only a letter.
- An expansion in the remote, an option or a refspec (`$B`, `$(...)`, backticks, `<(...)`, `{a,b}`) hides what git gets, so deny - on a feature branch
  too. One exception: a whole refspec `$(git branch --show-current)` (or `rev-parse --abbrev-ref HEAD`, `symbolic-ref --short HEAD`) is read as HEAD.
- An expansion or a glob where git reads its subcommand (`git $X`, `git pu{s..s}h`) may be any subcommand, so deny. A program name that a glob or a
  brace expansion may turn into git (`/usr/bin/gi[t]`) is git. When git cannot be asked whether an unknown subcommand is an alias, deny.
- A git push inside a one-line quoted text (`bash -c '...'`, `eval`, an ssh remote string) is denied (the message says to move it out).
  A quoted text of several lines and a heredoc body are read as scripts of their own (they may be fed to a shell), and each push in them is
  judged by where it goes (in a quoted text it has to name its destination). A body that cannot be read as a script is read line by line; an apostrophe alone does not block the command.
- Only variables that can change what a push does block every git command (`GIT_CONFIG*`, `GIT_DIR`, `GIT_WORK_TREE`, `HOME` ...);
  another `GIT_*` variable blocks a command only when the word push is in it.
- The aliases and functions of the user's shell count too: Claude Code sources a snapshot of them (`<config>/shell-snapshots/snapshot-*.sh`) before
  it runs a command, so `gp origin develop` may be a push. An alias is replaced by its value where a shell would do that, and the result is judged
  as if it had been written out. A function whose body starts a push is denied wherever it goes, and so is a global alias (`alias -g`) that holds
  git or push. The command is always judged as written first: a snapshot can only add a deny. A missing or unreadable snapshot denies nothing.
  Aliases count where this shell runs a command and in what is written out behind `eval`. A text it gets by way of a variable, a file, `trap` or a
  new shell (`X='gp origin develop'; eval $X`, `source x.sh`, `zsh -ic gp`) is not searched for them.
- `git config` that writes a key which moves a push (`push.default`, `remote.<name>.push`, `branch.<name>.merge` ...) counts like the same key given
  with -c, for every push of the command. Some of these keys also move a branch that is named without a `:`, so that push is denied too.
- `git "$@"` or `git $X` in a heredoc body is denied like anywhere else: the body may be fed to a shell, and no list of programs that
  only store a text holds (a pipe behind a block, a function, a file that is written and run). Such a script is written with the editor tool.
- A feature branch push passes untouched (no output).

More protected names, for repos with other integration branches (both comma-separated, empty by default, additive only -
the four built-in names cannot be removed; blanks around an entry are trimmed and empty entries are ignored, a leading
`refs/heads/` or `heads/` is dropped). An entry that cannot be a branch name would protect nothing without a word, so it blocks every git push:
- `PUSH_GUARD_EXTRA_BRANCHES=staging,production` blocks these exact names.
- `PUSH_GUARD_EXTRA_PREFIXES=release_` blocks every name that starts with one of these (plain text; one trailing `*` is dropped).

`python3 git-push-guard.py --self-test` = regression cases (a temp repo, down to current branch and upstream resolution).
"""
import base64
import contextlib
import functools
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import typing

# Matched against the whole destination name, so feat/dev-tools, dev/x, a remote named dev and a redirect to /dev/null are not caught (pinned in the self-test).
PROTECTED = ("develop", "main", "master", "dev")
EXTRA_BRANCHES_ENV = "PUSH_GUARD_EXTRA_BRANCHES"   # more exact names to block
EXTRA_PREFIXES_ENV = "PUSH_GUARD_EXTRA_PREFIXES"   # more name heads to block: release_ blocks release_2026, not feat/release_x or releasex
GIT_GLOBAL_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--attr-source", "--super-prefix", "--config-env")
GIT_GLOBAL_FLAGS = frozenset("""-p -P --paginate --no-pager --bare --no-replace-objects --no-lazy-fetch --no-optional-locks --no-advice
 --literal-pathspecs --glob-pathspecs --noglob-pathspecs --icase-pathspecs --version -v --help -h --html-path --man-path --info-path""".split())   # global options that take no value: the word after them is the subcommand
CONFIG_DEFINES = ("alias.", "include.", "includeif.")
# Keys that change where a push without a refspec goes, and the ones that also send a branch named without a `:` to another one (measured).
MOVES_A_PUSH = re.compile(r"remote\..*\.(?:push|mirror)|push\.default|remote\.pushdefault|branch\..*\.(?:merge|remote|pushremote)", re.DOTALL)
MOVES_A_NAME = re.compile(r"remote\..*\.push|push\.default|branch\..*\.merge", re.DOTALL)
MOVING_SECTIONS, MOVING_VARIABLES = ("push", "remote", "branch"), ("push", "mirror", "default", "pushdefault", "merge", "remote", "pushremote")   # how the keys above start and end
PLAIN_DEFAULTS = ("nothing", "matching", "simple", "current")   # values of push.default with which a named branch goes to its own name
CONFIG_ACTIONS = ("get", "set", "unset", "rename-section", "remove-section", "list", "edit")
CONFIG_OPT_WITH_VALUE = ("--file", "--blob", "--type", "--default", "--comment", "--value", "--url")
# Only options that also take their value as a separate argument (-o is handled in _takes_value). --force-with-lease and --signed take a value only via `=`,
# and --force-if-includes is a flag: listing it here would swallow the next argument (the remote) and shift the branch into the remote slot (2026-10-22 security review).
# Each one with the shortest form git still accepts for it.
PUSH_OPT_WITH_VALUE = {"--push-option": "--pu", "--repo": "--rep", "--receive-pack": "--rece", "--exec": "--e", "--recurse-submodules": "--recu"}
# git stops on any other value of --recurse-submodules (measured on git 2.98; upper case and "" are accepted), so nothing else is skipped.
RECURSE_VALUES = ("check", "on-demand", "only", "no", "off", "false", "0", "")
PUSH_EVERYTHING = ("--all", "--mirror", "--branches")
# Config overrides that can flip the verdict - fail-closed when they come with a push that has no refspec.
CONFIG_OVERRIDE_PREFIXES = ("push.", "remote.", "branch.", "alias.", "include.", "includeif.", "url.", "core.hookspath")
ALIAS_DEFINE = re.compile(r"(?<![\w.-])git\b[^\n;&|]*?(?:\s-c\s+alias\.|\s+config\b[^\n;&|]*\balias\.)", re.IGNORECASE)
# Every git config injection path - they can change alias and push settings from outside the command line, so fail-closed (2026-10-22 security review, round 2).
CONFIG_INJECT = re.compile(r"--config-env\b|(?<![\w-])(GIT_CONFIG[A-Z_]*|GIT_DIR|GIT_WORK_TREE|GIT_COMMON_DIR|GIT_NAMESPACE|GIT_EXEC_PATH|GIT_CEILING_DIRECTORIES"
                           r"|GIT_DISCOVERY_ACROSS_FILESYSTEM|HOME|XDG_CONFIG_HOME)=")   # the variables that change which repository, config or git program a push uses
OTHER_GIT_ENV = re.compile(r"(?<![\w-])GIT_[A-Z_]+=")   # any other GIT_ variable: blocks only a command that holds the word push
KNOWN_SUBCOMMANDS = frozenset("""add am apply archive bisect blame branch bundle cat-file check-ignore checkout cherry-pick
 clean clone commit config count-objects describe diff fetch filter-branch for-each-ref format-patch fsck gc grep help init
 log ls-files ls-remote ls-tree merge merge-base mv name-rev notes prune pull push rebase reflog remote repack replace
 reset restore rev-list rev-parse revert rm shortlog show show-ref stash status submodule switch symbolic-ref tag
 update-index update-ref var version worktree""".split())
GUIDE = ("Pushing a protected branch (%s) is the owner's job - Claude pushes feature branches only, does the merge, then "
         "leaves it as \"push = owner\". (rule ~/.claude/rules/git-workflow.md)")
DENY_FALLBACK = "Blocked to be safe: the git push guard could not build its message. Pushing a protected branch is the owner's job."
SEGMENT_SPLIT = re.compile(r"&&|\|\||;|(?<!>)\||\n")   # `>|` is a redirect, not a pipe
# Allows `/` before `git` so /usr/bin/git and ./git are caught too (2026-10-22 security review, round 4).
RAW_PUSH = re.compile(r"(?<![\w.-])git\b(?:\s+-\S+(?:\s+[^\s-]\S*)?)*\s+push(?![\w./-])")
BLANKS = re.compile(r"(?:[ \t\r]|\\\n)*")
PLAIN = re.compile(r"[^ \t\r\n;&|()<>$`'\"\\]+")
IN_DOUBLE = re.compile(r"[^\"\\$`]*")
BACKTICKS = re.compile(r"`((?:[^`\\]|\\.)*)`", re.DOTALL)
ANSI_QUOTED = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.DOTALL)
REDIRECT = re.compile(r"&?>>?&?\|?(?!\()|<<<|<<-?|<>|<&|<(?!\()")   # not `<(` and `>(`: those are substitutions
FILE_DESCRIPTOR = re.compile(r"\d+|\{\w+\}")
BRACE_EXPANSION = re.compile(r"\{.*(?:,|\.\.).*\}")
LINE_END = re.compile(r"(?<!\\)\n|\Z")
LOOSE_PUSH = re.compile(r"(?<![\w.-])git\b(?:\s+(?:[-$`{]|\d*[<>]|&>|subtree\b)\S*(?:\s+\S+)*?)?\s+push(?![\w./-])")   # a net for a line that cannot be trusted: git, an option, an expansion or a redirect, anything, push
PUSH_WORD = re.compile(r"\spush(?![\w./-])")   # how LOOSE_PUSH ends
ANSI_ESCAPE = re.compile(r"\\([xu]\{[0-9a-fA-F]{1,8}\}|x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c.|.)", re.DOTALL)
ANSI_PAIR = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[0-7]{1,3}|.)", re.DOTALL)   # one escape of a $'...' text, as it is written
ANSI_NAMED = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v"}
CLOBBER = ">!"   # `>! x` redirects to x in zsh, but in bash it writes a file named ! and x stays an argument - ambiguous, so deny
WORD_SHAPE = re.compile(r"(?:\\.|'[^']*'|\"(?:[^\"\\]|\\.)*\"|[^\s;&|()<>'\"\\])+", re.DOTALL)   # a word up to its end or its first parenthesis
FUNCTION_HEAD = re.compile(r"\([ \t]*\)\Z")   # f() - also the end of an empty array, which makes no difference: a command follows both
RUN_INTO_A_FILE = re.compile(r"(?:\w+(?:\[[^\]]*\])?\+?=)?=")   # what stands before the parenthesis of zsh's =(command)
# The only substitutions that are understood, as a whole refspec: they name the current branch.
CURRENT_BRANCH = re.compile(r"(\"?)\$\(\s*git\s+(?:branch\s+--show-current|rev-parse\s+--abbrev-ref\s+HEAD|symbolic-ref\s+--short\s+HEAD)\s*\)\1")
CURRENT = "$(current branch)"
SUBSTITUTED = "$(...)"   # any other one in the text of a word: still a substitution when an `eval` reads that text again
SHELL_LEFTOVER = re.compile(r"[()<>&;|?\[]|\$$")
BEFORE_A_COMMAND = frozenset("if then elif else while until do ! { time exec command env sudo nohup".split())
ASSIGNMENT = re.compile(r"\w+\+?=.*", re.DOTALL)
NOT_IN_BRANCH_NAME = re.compile(r"[\s*?\[~^:\\]")
# Programs that run the command behind them, for "is this word what the command runs".
WRAPPERS = BEFORE_A_COMMAND | frozenset("timeout gtimeout nice ionice stdbuf setsid xargs noglob nocorrect builtin doas caffeinate repeat always".split())
# The variables of CONFIG_INJECT again, for a word whose quotes are already resolved (`"GIT_DIR"=x`, `GIT_DIR+=x`).
INJECT_NAMES = ("GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS", "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR",
                "GIT_NAMESPACE", "GIT_EXEC_PATH", "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "HOME", "XDG_CONFIG_HOME")
INJECT_NAME = re.compile(r"GIT_CONFIG\w*|" + "|".join(INJECT_NAMES))
GIT_ENV_NAME = re.compile(r"GIT_[A-Z_]+")
ENV_HINT = re.compile(r"GIT|HOME|XDG|--config-env")
GIVES_A_VALUE = frozenset("export typeset declare local readonly read printf".split())   # these set or export a variable that is named without a `=`
LOOPS = ("for", "foreach", "select")   # these set the variable (in zsh: the variables) before `in`
DEFAULT_VALUE = re.compile(r"\$\{(?:\([^)]*\))?(\w+)(?:\[[^\]]*\])?:{0,2}=")   # ${NAME:=x}, ${NAME=x} and zsh ${NAME::=x} set the variable
WILD = re.compile(r"[*?\[{]")   # a glob or a brace expansion may be in this word
SPELLING = re.compile(r"\[[^\]]+\]+|\*+|[?{},]|[^*?{},\[]+|\[")
QUOTED_PART = re.compile(r"\\.|'[^']*'|\"[^\"]*\"", re.DOTALL)
# Ways to turn a list with commas into words: a variable that is split, a builtin that reads a list, a program that rewrites text (the
# known ones, not all there are) - and, whatever stands in between, a place where the output is run: a pipe into a shell, eval, source.
# The place where it is run is also read from the commands themselves, see _runs_a_text.
# A list next to none of them is a text (a message, topics for gh): it is left alone.
SPLITS_AT_COMMAS = re.compile(
    r"IFS|\$\{[^}]*[,/(]|\b(?:g?(?:tr|sed|cut|paste|xargs|column)|\w*awk|perl|python[\d.]*|ruby|node|php|jq|readarray|mapfile)\b"
    r"|\bread\b[^\n;&|]*?\s-[\w\"']*d|\|\s*(?:\S*/)?(?:ba|z|da|k)?sh\b|(?:^|[;&|({]\s*)(?:eval|source|\.)\s", re.MULTILINE)
# One piece of a line outside of quotes, or a quoted piece that ends on its line. What is left out ends the scan in _closing_dollars.
ONE_LINE_PIECE = re.compile(r"\\.|\$'(?:[^'\\\n]|\\[^\n])*'|'[^'\n]*'|\"(?:[^\"\\$`\n]|\\[^\n]|\$(?![({]))*\"|[^\\'\"`$]+|\$(?!['\"]|\\\n)|\$(?=\")", re.DOTALL)
WORD_IS_OVER = re.compile(r"[\s;&|),]|\Z")
LOOKUP_FAILED = object()   # the answer of _git_alias when git could not be asked
# Shell aliases and functions of a Claude Code shell snapshot (see _shell_names).
NAME_LETTERS = r"""[^\s;&|()<>`'"\\$]+"""
# Each pattern starts with fixed letters (a search for those is far cheaper than `^`: a snapshot has 70 KB and is read on every call).
SNAPSHOT_ALIAS = re.compile(r"\nalias[ \t]+((?:-[A-Za-z-]*[ \t]+)*)((?:[^\s='\"\\]|\\.|'[^'\n]*')+)=")
SNAPSHOT_PARENTHESES = re.compile(r"\(\)\s*(?=\{)")
SNAPSHOT_FUNCTION = re.compile(r"(?:function[ \t]+)?([^\s#=(){}'\"\\]+)[ \t]*")   # what stands before the parentheses on their line
SNAPSHOT_ENCODED = re.compile(r"\neval \"\$\(echo '([A-Za-z0-9+/=\s]+)' \| base64 -d\)\"")   # how a function may stand in a bash snapshot
SNAPSHOTS_READ = 20   # newest files per folder
MAX_ALIAS_DEPTH = 10   # aliases inside aliases; deeper is refused
MAX_ALIASES = 200   # aliases expanded in one text; more is refused
MATTERS = re.compile(r"git|GIT|push|HOME|XDG|--config-env")   # what makes an alias or a function worth a second reading
# Words behind which a shell still looks for a command and expands an alias (behind `command`, `sudo`, `env` it does not).
BEFORE_AN_ALIAS = frozenset("if then elif else while until do ! { time coproc nocorrect always -p".split())
ALIAS_ASSIGNMENT = re.compile(r"\w+(?:\[(?:[^\[\]]|\[[^\[\]]*\])*\])?\+?=.*", re.DOTALL)
SUBSCRIPT_OPENS, SUBSCRIPT_ENDS = re.compile(r"\w+\[[^\]]*"), re.compile(r"[^\[]*\]\+?=.*", re.DOTALL)   # the first and the last word of `a[ 1 ]=x`
# (what stands before it, a name) where a command may start, for _spread: behind a symbol, a keyword, an assignment, `eval "`.
_COMMAND_STARTS = r"((?:%s)[ \t]*(?:(?:if|then|elif|else|while|until|do|!|\{|time|coproc|nocorrect|noglob|-p|eval[ \t]*[\"']?|\w+\+?=[^\s;&|]*)(?:[ \t]+|(?<=[\"'])))*)((?![{}])" + NAME_LETTERS + ")"
COMMAND_STARTS = re.compile(_COMMAND_STARTS % r"\A|[\n;&|(){}`]")
SUBSTITUTION_STARTS = re.compile(_COMMAND_STARTS % r"[;&|(`]")
ANY_NAME = re.compile(r"(?<![^\s;&|()<>`'\"\\])" + NAME_LETTERS)
TEXT_MAKERS = ("echo", "print", "printf")
ARGUMENT = re.compile(r"(\")?\$(\{)?([@*]|[1-9])(?(2)(?::-([^}\"]*))?\})(?(1)\")")   # "$@", $1, ${1:-x} in a function body
NOWHERE, IN_SUBSTITUTIONS, EVERYWHERE = 0, 1, 2   # where in a text the shell expands aliases: a quoted heredoc, an open heredoc, a command
CALL, ANY_WORD = "call", "any word"   # marks in Reader.commands: a known function is run, an alias that counts in any place is used


ALIAS_DEFINE_REASON = "Blocked: a command that defines a git alias or a config include, or passes one with -c, cannot be judged for push."
CONFIG_INJECT_REASON = "Blocked: a command with git config injection (--config-env, GIT_CONFIG_* env) cannot be judged for push."
TOO_MANY_CLOSERS_REASON = "Blocked: a command with this many `}` words is not read, and git is in it. Run the git command on its own."


def branch_name(ref):
    """refs/heads/x, heads/x and x are the same destination to git."""
    return ref.removeprefix("refs/heads/").removeprefix("heads/")


def _env_entries(name):
    """(usable, unusable) entries of a comma-separated env value. Empty entries are dropped: an empty prefix would match every branch."""
    usable, unusable = [], []
    for entry in filter(None, (raw.strip() for raw in os.environ.get(name, "").split(","))):
        plain = branch_name(entry)
        if name == EXTRA_PREFIXES_ENV:
            plain = plain.removesuffix("*")
        if plain and not NOT_IN_BRANCH_NAME.search(plain):
            usable.append(plain)
        else:
            unusable.append(entry)
    return tuple(usable), tuple(unusable)


def env_problem():
    """A deny reason when an env entry cannot be a branch name (what it meant to protect would be open without a word), or None."""
    for name in (EXTRA_BRANCHES_ENV, EXTRA_PREFIXES_ENV):
        unusable = _env_entries(name)[1]
        if unusable:
            return ("Blocked: %s has an entry that cannot be a branch name (%s), so the names it should protect are unknown. "
                    "Every git push is blocked until the owner fixes that value." % (name, ", ".join("`%s`" % e for e in unusable)))
    return None


def is_protected(branch):
    """Whether a destination branch name is protected (exact name, or starts with an extra prefix)."""
    return (branch in PROTECTED or branch in _env_entries(EXTRA_BRANCHES_ENV)[0]
            or branch.startswith(_env_entries(EXTRA_PREFIXES_ENV)[0]))


def protected_label():
    """The names and prefixes in force right now, for the deny messages."""
    label = ", ".join(dict.fromkeys(PROTECTED + _env_entries(EXTRA_BRANCHES_ENV)[0]))
    prefixes = _env_entries(EXTRA_PREFIXES_ENV)[0]
    return label + ("; names starting with " + ", ".join(prefixes) if prefixes else "")


def deny(reason):
    """Print the deny. Nothing here may raise: a crash is exit code 1, which lets the push through. So the output is pure ASCII JSON
    (a command or an env value may hold bytes that are not UTF-8) and a message that cannot be built falls back to a fixed one."""
    try:
        text = reason + " " + GUIDE % protected_label()
    except Exception:
        text = DENY_FALLBACK
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": text}}))


def _git(args, cwd):
    try:
        r = subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def resolve_targets(cwd, include_upstream):
    """Returns the current branch name (plus, when there is no refspec at all, the remote branch that @{push}
    and @{upstream} point at - push.default=upstream sends it there). None when it cannot be resolved."""
    head = _git(["symbolic-ref", "-q", "HEAD"], cwd)   # the full name: with a tag of the same name, --abbrev-ref says heads/<branch>
    if not head or not head.startswith("refs/heads/"):
        return None
    head = head.removeprefix("refs/heads/")
    targets = {head}
    if include_upstream:
        for ref in ("@{push}", "@{upstream}"):
            remote_ref = _git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", ref], cwd)
            if remote_ref and "/" in remote_ref:
                targets.add(remote_ref.split("/", 1)[1])
        named = _git(["for-each-ref", "--format=%(push:remoteref) %(upstream:remoteref)", "refs/heads/" + head], cwd)
        targets.update(branch_name(ref) for ref in (named or "").split())
    return targets


def dst_of(refspec):
    """Destination branch name of a refspec. HEAD/@ mean 'the current branch', so they return None."""
    spec = refspec.lstrip("+")
    if ":" in spec:
        dst = spec.split(":", 1)[1]
    else:
        dst = spec
    dst = branch_name(dst)
    if dst in ("HEAD", "@", ""):
        return None
    return dst


class Word(typing.NamedTuple):
    text: str       # quotes and escapes resolved
    source: str     # as written
    expands: bool   # the shell puts something else here ($x, `...`, $(...), <(...), {a,b}), so the text is not what git gets


class TooManyClosers(Exception):
    """A command with more `}` words than MAX_CLOSERS. Not a ValueError: the text must not fall back to line-by-line reading."""


class TooManyAliases(Exception):
    """Aliases deeper than MAX_ALIAS_DEPTH or more than MAX_ALIASES. Not a ValueError, for the same reason."""


class Names(typing.NamedTuple):
    """The aliases and functions the shell knows, as far as this command can reach them. Never changed, only replaced (see _using)."""
    aliases: dict      # name -> value, expanded where a command starts
    anywhere: dict     # name -> value, expanded as any word (zsh `alias -g`)
    functions: dict    # name -> body


NO_NAMES = Names({}, {}, {})


class _Known(threading.local):   # judge() may run in more than one thread (a fuzzer does that)
    aliases, anywhere, functions = NO_NAMES


_known = _Known()   # the Names that Reader expands. One place instead of an argument of every reader: a call that forgot it would be a hole


@contextlib.contextmanager
def _using(names):
    before = _known.__dict__.copy()
    _known.__dict__.update(names._asdict())
    try:
        yield
    finally:
        _known.__dict__.clear()
        _known.__dict__.update(before)


def _knows_names():
    return bool(_known.aliases or _known.anywhere or _known.functions)


def _awaits_command(words):
    """Whether the word behind these is where a shell looks for a command and expands an alias."""
    k = len(words) - 1
    if words and words[k].source == CLOBBER:   # the name of a file comes next
        return False
    while k >= 0:   # back to where the command starts: f() cmd, function f { cmd, `if [[ x ]] cmd`
        source, before = words[k].source, words[k - 1].source if k else ""
        if source in ("{", "]]") or FUNCTION_HEAD.search(source) or _ends_group(words, k):
            return True
        if SUBSCRIPT_ENDS.fullmatch(source):   # a[ 1 ]=x cmd
            k = next((j for j in range(k) if SUBSCRIPT_OPENS.fullmatch(words[j].source)), k)
        elif before in (CLOBBER, "repeat"):   # >! file cmd, repeat 2 cmd
            k -= 1
        elif source not in BEFORE_AN_ALIAS and not ALIAS_ASSIGNMENT.fullmatch(source):
            return False
        k -= 1
    return True


def _ends_group(words, k):
    """Whether words[k] is a `}` behind which zsh starts another command (`if { true } cmd`)."""
    return words[k].source == "}" and (k == 0 or any(words[j].source == "{" and _awaits_command(words[:j]) for j in range(k)))


def _opens_group(text, pos, words):
    """Whether the `{` at pos starts a group. zsh reads it as a word of its own wherever a command starts, also in `{git push; }`. Left alone is
    what bash expands (`{git,push}`): a command as well, and read as one."""
    end = WORD_SHAPE.match(text, pos).end()
    shape, depth = QUOTED_PART.sub("_", text[pos:end]), 0
    if not _awaits_command(words) or shape.startswith("{}") or (FILE_DESCRIPTOR.fullmatch(shape) and text[end:end + 1] in ("<", ">")):
        return False
    for k, letter in enumerate(shape):
        depth += (letter == "{") - (letter == "}")
        if not depth:
            return "," not in shape[:k] and ".." not in shape[:k]
    return True


def _is_sum(text, pos):
    """Whether the `((` that ends at pos holds a sum: the parentheses that close it stand together. Otherwise a shell reads a subshell in a
    subshell (`((cmd) | cmd)`). Not looked into further when there is a quote - that counts as commands."""
    depth = 2
    for found in re.compile(r"[()'\"`\\]").finditer(text, pos):
        if found.group() not in "()":
            return False
        depth += 1 if found.group() == "(" else -1
        if depth == 1:
            return text[found.end():found.end() + 1] == ")"
    return False


class Cases:
    """The `case` commands that are open in one reading, and whether a pattern is read (`zgp)`: a name in it is not run)."""

    def __init__(self):
        self.open, self.patterns = 0, []   # open: as far as a `)` may belong to one. patterns: one entry per case that surely is one

    def in_pattern(self):
        return bool(self.patterns) and self.patterns[-1]

    def word(self, words, word):
        """An unquoted word was read behind these."""
        if word.source in ("case", "esac") and (all(before.source in BEFORE_A_COMMAND for before in words) or words[-1].source == "in" or _awaits_command(words)):
            self.open = max(0, self.open + (word.source == "case") - (word.source == "esac"))
        if word.source == "in" and len(words) > 1 and words[-2].source == "case" and _awaits_command(words[:-2]):
            self.patterns.append(True)
        elif word.source == "esac" and self.patterns and (self.in_pattern() or _awaits_command(words)):
            self.patterns.pop()

    def symbol(self, ch, last_two):
        if self.patterns and ch == ")":
            self.patterns[-1] = False
        elif self.patterns and last_two in (";;", ";&", ";|"):
            self.patterns[-1] = True


class LetterHash:
    """Where a `#` behind a blank is no comment although it starts a word: inside `(( ))` and `$(( ))` (`(( n = #v ))`), and while a `[` is
    open (`$[ #v ]`, `a[ #k ]=1`)."""

    def __init__(self, opened):
        self.opened, self.sums, self.brackets = opened, None, 0   # the end of the last `(` (-1: none), the depth around an open `((`, open `[`
        self.adds = False   # inside of a `((` that surely is a sum: no name in it is run

    def here(self):
        return self.sums is not None or self.brackets > 0

    def symbol(self, ch, text, pos, before, depth):
        """An unquoted symbol was read, pos is behind it. before, depth: open parentheses before and after it."""
        if ch == "(":
            if self.sums is None and self.opened >= 0 and not text[self.opened:pos - 1].replace("\\\n", ""):
                self.sums, self.adds = before, _is_sum(text, pos)
            self.opened = pos
        elif self.sums is not None and depth <= self.sums:
            self.sums, self.adds = None, False
        if ch in "\n;":
            self.brackets = 0

    def word(self, source):
        if "[" in source or "]" in source:
            bare = QUOTED_PART.sub("", source)
            self.brackets = max(0, self.brackets + bare.count("[") - bare.count("]"))


class Reader:
    """Splits shell text into simple commands the way a shell does. The one place that decides what a push argument is, in this order:
    a comment is nothing; a redirect goes away with its target; an expansion marks its word; only then do unquoted symbols end the command.
    `commands` = (where, words): where is "" for a plain command, "$(" inside a substitution, "=(" inside an array or other stuck parentheses,
    CALL and ANY_WORD for the marks above. An alias of _known is replaced by its value in the text and read on from there, as a shell does.
    A heredoc body is not read here - read_script reads each one as a script of its own."""

    def __init__(self, text, pos=0, one_line=False, in_heredoc=False, live_comments=False, eager_comments=True, aliases=NOWHERE):
        self.text, self.pos, self.one_line = text, pos, one_line
        self.in_heredoc = in_heredoc   # an unquoted heredoc expands `$` before its reader sees the quotes around it
        self.live_comments = live_comments   # an expanding heredoc runs substitutions in every line, comment lines too
        self.eager_comments, self.tests = eager_comments, 0   # which of the two readings of `#` this is - read_script does both
        self.commands, self.bodies, self.shift = [], [], 0   # shift: characters taken out of the text while reading
        self.aliases, self.substitutions = aliases, 0   # where aliases are expanded, how many `$(` are open
        self.inside, self.expanded, self.follow = [], 0, None   # aliases being read (distance of their end from the end of the text, name), how many so far, see _expand
        self.groups = 0   # open `{ }` groups of this nesting

    def read(self, where="", closer=""):
        """Reads to the end (one_line: of this line), or to the `)` closing this nesting. ValueError when a quote or parenthesis stays open."""
        words, heredocs, redirect, depth, word_end = [], [], "", 0, -1
        letters, cases = LetterHash(self.pos if closer else -1), Cases()
        while True:
            blanks, idle = BLANKS.match(self.text, self.pos), letters.adds or cases.in_pattern()   # idle: no word here is run
            self.pos = blanks.end()
            ch, operator = self.text[self.pos:self.pos + 1], REDIRECT.match(self.text, self.pos)
            if "\r" in blanks.group() and ch not in ("", "\n") and not redirect:   # not a line end: a letter to a shell, so a word is not what it looks like
                words.append(Word("\r", "\r", True))
            # eager: every `#` that starts a word; otherwise only after a blank and outside [[ ]] (`(^|#)`, zsh `(a)#b` are patterns), see also LetterHash
            if ch == "#" and (self.eager_comments or not (self.tests or letters.here() or (self.pos and self.text[self.pos - 1] not in " \t\n"))):
                self._skip_comment()
            elif operator:
                if word_end == self.pos and FILE_DESCRIPTOR.fullmatch(words[-1].source):
                    words.pop()
                elif words and re.fullmatch(r"\{\w+\}", words[-1].source):   # `{x} >log`: goes away in zsh, is an argument in bash
                    words[-1] = words[-1]._replace(expands=True)
                redirect, self.pos = operator.group(), operator.end()
            elif not ch or ch in "\n;&|()":
                self._command(where, words, idle)
                if not ch or (ch == "\n" and self.one_line):
                    if closer:
                        raise ValueError("open parenthesis")
                    return
                words, redirect, self.pos = [], "", self.pos + 1
                if ch == ")" and closer and not depth and not cases.open:   # inside a case, `)` ends a pattern
                    return
                before, depth = depth, max(0, depth + (ch == "(") - (ch == ")"))
                letters.symbol(ch, self.text, self.pos, before, depth)
                cases.symbol(ch, self.text[max(0, self.pos - 2):self.pos])
                if ch == "\n":
                    self._skip_heredocs(heredocs)
                    heredocs = []
            else:
                start, word = self.pos, self._group_or_word(words, redirect or idle)
                if self._expand(where, words, word, start, redirect or idle):
                    continue
                if redirect:
                    self._redirect_target(where, redirect, word, words, heredocs)
                else:
                    cases.word(words, word)
                    self._add_word(where, words, word, idle)
                    letters.word(word.source)
                    word_end = self.pos
                redirect = ""

    def _group_or_word(self, words, blocked):
        if self.text[self.pos] == "{" and not blocked and _opens_group(self.text, self.pos, words):
            self.pos, self.groups = self.pos + 1, self.groups + 1
            return Word("{", "{", False)
        return self._word()

    def _add_word(self, where, words, word, idle):
        if word.source == "}":   # ends the command in zsh, is an argument in bash: read as both
            if sum(1 for before in words if before.source == "}") >= MAX_CLOSERS:
                raise TooManyClosers()
            self._command(where, words, idle)
            self.groups = max(0, self.groups - 1)
        if word.source == "[[" and (all(before.source in BEFORE_A_COMMAND for before in words) or words[-1].source == "in"):
            self.tests += 1
        self.tests = 0 if word.source == "]]" else self.tests
        words.append(word)

    def _knows(self):
        """Whether the shell that knows the names of _known runs what is read right now."""
        return self.aliases == EVERYWHERE or (self.aliases == IN_SUBSTITUTIONS and self.substitutions > 0)

    def _command(self, where, words, idle=False):
        self.commands.append((where, tuple(words)))
        if _known.functions and self._knows() and not idle and where != "=(":   # not the words of an array
            for k, word in enumerate(words):   # a function is looked up when the command runs, so its name may be quoted
                if word.text in _known.functions and (_runs(words, k) or [before.source for before in words[:k]] == ["-"]):
                    self.commands.append((CALL, tuple(words[k:])))

    def _expand(self, where, words, word, start, blocked):
        """Puts the value of an alias in the place of the word that was just read (from start on) and goes back there. False: no alias.
        An alias is not expanded inside its own value, and a value that ends with a blank makes the word behind it a candidate too.
        blocked: no command starts here (the target of a redirect, a sum, a pattern), only an alias that counts as any word does."""
        if not (_known.aliases or _known.anywhere) or not self._knows():
            return False
        size, name = len(self.text), word.source.replace("\\\n", "")
        follows = self.follow is not None and start >= size - self.follow
        if follows:
            self.follow = None
        value = _known.anywhere.get(name)
        if value is None and where != "=(" and not blocked and (follows or _awaits_command(words)):
            value = _known.aliases.get(name)
        self.inside = [(tail, outer) for tail, outer in self.inside if start < size - tail]
        if value is None or any(outer == name for _, outer in self.inside):
            return False
        self.expanded += MATTERS.search(value) is not None or sum(1 for token in _name_tokens(value) if token in _known.aliases) > 1   # ll='ls -l' neither matters nor makes the text grow
        if len(self.inside) >= MAX_ALIAS_DEPTH or self.expanded > MAX_ALIASES:
            raise TooManyAliases()
        if name in _known.anywhere and MATTERS.search(value):
            self.commands.append((ANY_WORD, (word,)))
        if self.one_line:
            value = value.replace("\n", ";")
        tail = size - self.pos
        self.text, self.shift, self.pos = self.text[:start] + value + self.text[self.pos:], self.shift + self.pos - start - len(value), start
        self.inside.append((tail, name))
        if value[-1:] in (" ", "\t"):
            self.follow = tail
        return True

    def _redirect_target(self, where, redirect, word, words, heredocs):
        if redirect in ("<<", "<<-"):
            heredocs.append((word.text, redirect == "<<-", word.source == word.text))
        elif word.source == "!":
            words.append(Word(CLOBBER, CLOBBER, True))
        else:
            self.commands.append((where, (word,)))   # `bash <<< "git push ..."`: looked at as a word of its own

    def _skip_comment(self):
        end = self.text.find("\n", self.pos)
        end = len(self.text) if end < 0 else end
        while self.live_comments and self.pos < end:
            if self.text[self.pos] in "$`":
                self._expansion(in_double=True)
            else:
                self.pos += 2 if self.text[self.pos] == "\\" else 1
        self.pos = max(self.pos, end)

    def expansions(self):
        """Reads only the substitutions of the text, which is all that the shell runs of an unquoted heredoc: a quote in it is a letter."""
        while self.pos < len(self.text):
            found = re.compile(r"[$`\\]").search(self.text, self.pos)
            if not found:
                return
            self.pos = found.start()
            if found.group() == "\\":
                self.pos += 2
            else:
                self._expansion(in_double=True)

    def _skip_heredocs(self, heredocs):
        for delimiter, tabs, expanding in heredocs:
            last = re.compile("^%s%s$" % ("\t*" if tabs else "", re.escape(delimiter)), re.MULTILINE).search(self.text, self.pos)
            self.bodies.append((self.text[self.pos:last.start() if last else len(self.text)], expanding))
            self.pos = min(last.end() + 1, len(self.text)) if last else len(self.text)   # no end mark: the rest is the body, read once

    def _word(self):
        start, text, bare, expands = self.pos, "", "", False
        while self.pos < len(self.text):
            ch, hidden = self.text[self.pos], True
            plain = PLAIN.match(self.text, self.pos)
            if plain:
                size = self._up_to_closer(bare, plain.group())
                self.pos += size
                text, bare = text + plain.group()[:size], bare + plain.group()[:size]
                if size < len(plain.group()):
                    break
                continue
            if self.text[self.pos:self.pos + 2] in ("<(", ">("):
                self.pos += 1
                piece = self._nested("$(")
            elif ch == "(" and self.pos > start:
                opened, head = self.pos, self.text[start:self.pos].replace("\\\n", "")
                piece = self._nested("$(" if RUN_INTO_A_FILE.fullmatch(head) else "=(")
                if FUNCTION_HEAD.fullmatch(self.text, opened, self.pos) and re.compile(r"(?:\\\n)*[{(]").match(self.text, self.pos):   # f(){ cmd
                    text, expands = text + piece, True
                    break
            elif ch in "$`":
                self._join_dollar()
                fixed = ANSI_QUOTED.match(self.text, self.pos)   # $'...' with no escape in it is a fixed text; with one it counts as an expansion
                hidden = not (fixed and "\\" not in fixed.group(1))
                piece = self._expansion()
            elif ch in "'\"\\":
                piece, hidden = self._quoted(ch)
            else:
                break
            text, bare, expands = text + piece, bare + "_", expands or hidden
        source = self.text[start:self.pos]
        if not source:   # never expected; a hook that hangs would let the push through
            raise ValueError("stuck")
        if CURRENT_BRANCH.fullmatch(source):
            return Word(CURRENT, source, False)
        return Word(text, source, expands or BRACE_EXPANSION.search(bare) is not None)

    def _up_to_closer(self, bare, piece):
        """How much of this piece belongs to the word (bare is the word so far): zsh ends it at a `}` that closes an open group
        (`{ git push origin develop}`). The `}` that a word would start with is a word of its own."""
        depth = bare.count("{") - bare.count("}")
        for k, letter in enumerate(piece if self.groups and "}" in piece else ""):
            depth += (letter == "{") - (letter == "}")
            if depth < 0:
                return k if bare or k else 1
        return len(piece)

    def _pass(self, match):
        """Moves past a match. ValueError when there is none, or when it leaves the line in one_line mode."""
        if match is None or (self.one_line and "\n" in match.group()):
            raise ValueError("open quote")
        self.pos = match.end()
        return match

    def _nested(self, where):
        self.pos += 1
        self.substitutions += where == "$("
        groups, self.groups = self.groups, 0
        self.read(where, closer=")")
        self.substitutions, self.groups = self.substitutions - (where == "$("), groups
        return "(...)" if where == "=(" else SUBSTITUTED

    def _quoted(self, ch):
        """(text, holds an expansion) of a backslash escape, a '...' or a "..." piece."""
        if ch == "\\":
            escaped = self.text[self.pos + 1:self.pos + 2]
            self.pos = min(self.pos + 2, len(self.text))
            return "" if escaped == "\n" else escaped, self.in_heredoc and escaped in ("$", "`")
        if ch == "'":
            quoted = self._pass(re.compile("'([^']*)'").match(self.text, self.pos)).group(1)
            return quoted, self.in_heredoc and re.search(r"[$`]", quoted) is not None
        self.pos += 1
        text, expands = "", False
        while True:
            text += self._pass(IN_DOUBLE.match(self.text, self.pos)).group()
            ch, following = self.text[self.pos:self.pos + 1], self.text[self.pos + 1:self.pos + 2]
            if not ch:
                raise ValueError("open quote")
            if ch == '"':
                self.pos += 1
                return text, expands
            if ch == "\\":
                self.pos = min(self.pos + 2, len(self.text))
                text += "" if following == "\n" else following if following in '$`"\\' else ch + following
                expands = expands or (self.in_heredoc and following in ("$", "`"))
            else:
                text, expands = text + self._expansion(in_double=True), True

    def _join_dollar(self):
        """A line continuation right behind a `$` is nothing to a shell: `$\\<newline>'git'` is $'git', `$\\<newline>(...)` a substitution."""
        end = self.pos + 1
        while self.text[self.pos] == "$" and self.text.startswith("\\\n", end):
            end += 2
        if end > self.pos + 1:
            self.text, self.shift = self.text[:self.pos + 1] + self.text[end:], self.shift + end - self.pos - 1

    def _expansion(self, in_double=False):
        self._join_dollar()
        start, two = self.pos, self.text[self.pos:self.pos + 2]
        if two[0] == "`":
            escaped = r"\\([\\`$\"])" if in_double else r"\\([\\`$])"   # inside "..." a `\"` in backticks is a quote again
            inner = Reader(re.sub(escaped, r"\1", self._pass(BACKTICKS.match(self.text, self.pos)).group(1)), eager_comments=self.eager_comments,
                           aliases=EVERYWHERE if self.aliases else NOWHERE)
            try:
                inner.read("$(")
            finally:   # a shell runs what it could read before the text broke
                self.commands += inner.commands
                self.bodies += inner.bodies
            return SUBSTITUTED
        if two == "$(":
            self.pos += 1
            return self._nested("$(")
        if two == "${":
            self._braced(in_double)
            return self.text[start:self.pos].replace(":-", ": ")   # a default value may hold a push
        if two == "$'" and not in_double:
            return _ansi(self._pass(ANSI_QUOTED.match(self.text, self.pos)).group(1))
        self.pos += 1
        return "" if two == '$"' and not in_double else "$"

    def _braced(self, in_double):
        self.pos += 2
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch in "$`":
                self._expansion(in_double)
            elif ch in '"\\' or (ch == "'" and not in_double):
                self._quoted(ch)
            elif ch == "\n" and self.one_line:
                break
            else:
                self.pos += 1
                if ch == "}":
                    return
        raise ValueError("open brace")


def _unquoted(text):
    """The text without line continuations, quotes and backslashes."""
    return re.sub(r"[\"'\\]", "", text.replace("\\\n", ""))


def _is_git(text):
    return text in ("git", "=git") or text.endswith("/git")   # =git: the path of git in zsh


def _spells(source, name):
    """Whether a word with a glob or a brace expansion in it may come out as this name (`gi[t]`, `pu{s..s}h`, `{a,push}`).
    A bare `*` does not count: in a text it is a bullet far more often than a name."""
    if not WILD.search(source):
        return False
    quoted, source = re.search(r"[\"'\\]", source), _unquoted(source)
    if not source.strip("*") or re.search(r"\s", source):
        return False
    if set(re.sub(r"\[[^\]]*\]+|\{.*\}|[*?]", "", source)) - set(name):   # a letter that is always there and not in the name
        return False
    source = re.sub(r"\{[^{},]*\}", "\0", re.sub(r"\{[^{},]*\.\.[^{},]*\}", "*", source))   # a range may be any letter, `{x}` stays as it is
    pattern, depth = "", 0
    for piece in SPELLING.findall(source):
        if piece == "{":
            piece, depth = "(?:", depth + 1
        elif piece == "}" and depth:
            piece, depth = ")", depth - 1
        elif piece == "," and depth:
            piece = "|"
        elif piece[0] == "[" and len(piece) > 1:
            piece = "." if quoted else _one_of(piece[1:-1])
        else:
            piece = ".*" if piece[0] == "*" else "." if piece == "?" else re.escape(piece)
        pattern += piece
    return not depth and re.fullmatch(pattern, name) is not None


def _one_of(letters):
    """The pattern for what stands between the brackets of a glob: `[0-9]` is never a g. Any letter when it is not a plain list. Upper and
    lower case count as the same, since the order of letters in a range depends on the locale."""
    if not re.fullmatch(r"[\w=:+@%~,/-]+", letters):
        return "."
    ranges = [found.group(1, 2) for found in re.finditer(r"(.)-(.)", letters)]
    if any(low > high or low.isalpha() != high.isalpha() for low, high in ranges):
        return "."
    return "(?i:[%s])" % re.sub(r"(.)-(.)|(.)", lambda found: found.expand(r"\1-\2") if found.group(1) else re.escape(found.group(3)), letters)


def _file_name(source):
    """The word without its folders, also inside braces (`/usr/{bin/gi[t],x}` is `{gi[t],x}`)."""
    return re.sub(r"[^{},/]*/", "", re.sub(r"\{[^{}/]*\}(?=[^{},]*/)", "", source)) if "/" in source else source


def _names_git(text, plain):
    """Whether git is in this text at all (plain is its _probe), written out or as a word that may expand to it."""
    pieces = [piece for piece in re.split(r"[\s;&|<>()`]+", text) if WILD.search(piece)] if "git" not in plain else []
    return "git" in plain or any(_spells(_file_name(form), "git") for piece in pieces for form in {piece, piece.lstrip("{")})   # {gi{t..t} push: see _opens_group


def _names_push(text, plain):
    """The same for the word push."""
    return "push" in plain or any(_spells(piece, "push") for piece in re.split(r"[\s;&|<>()`]+", text) if WILD.search(piece))


def _at_command(words, idx):
    """Whether words[idx] is what this simple command runs: only assignments, wrappers (with their options and numbers) and redirects stand
    before it. Counted from the body of a function that is defined here (`f() { git "$@"; }`), and from what else a command may follow."""
    words = words[_command_start(words, idx):idx]
    if _only_asks(words):
        return False
    for k, word in enumerate(words):
        if CLOBBER in (word.source, words[k - 1].source if k else ""):
            continue
        behind_wrapper = k and (word.text.startswith("-") or words[k - 1].text.startswith("-") or word.text[:1].isdigit() or words[k - 1].text == "repeat")
        if not (word.text in WRAPPERS or ALIAS_ASSIGNMENT.fullmatch(word.text) or behind_wrapper):
            return False
    return True


def _runs(words, k):
    """Whether words[k] is what a command runs, for a word that is no program (a builtin, a function)."""
    return _at_command(words, k) or _awaits_command(words[:k])


def _command_start(words, idx):
    """Where the command starts that words[idx] belongs to: behind the last f(), `function f {`, `[[ x ]]` or closed group."""
    for k in range(idx - 1, -1, -1):
        source = words[k].source
        if FUNCTION_HEAD.search(source):   # only names and keywords stand before it, or it is a part of some text
            return 0 if any(re.search(r"[^\w:.+{}!-]", word.source) for word in words[:k]) else k + 1
        if source == "]]" or _ends_group(words, k) or (source == "{" and any(word.source == "function" for word in words[:k])):
            return k + 1
    return 0


def _only_asks(words):
    """Whether there is a `command -v` (or -V) in these words: the names behind it are looked up, not run."""
    for k in (k for k, word in enumerate(words) if word.text == "command"):
        for word in words[k + 1:]:
            if not word.text.startswith("-"):
                break
            if "v" in word.text.lower():
                return True
    return False


def _program(words):
    """The name of what this simple command runs, "" when there is none. In a function that is defined here, what its body runs."""
    if words and (words[0].source.endswith("()") or words[0].source == "function"):
        words = words[2 if words[0].source == "function" else 1:]
    return next((os.path.basename(word.text) for word in words if word.text not in BEFORE_A_COMMAND and not ASSIGNMENT.fullmatch(word.text)), "")


def _eval_at(words):
    """The index of the `eval` that this simple command runs, or len(words). The same shell reads what stands behind it once more, so
    aliases count there. Other quoted texts and heredocs go to some other program: `g = 1` in python code is no alias."""
    return next((k for k, word in enumerate(words) if word.text == "eval" and _runs(words, k)), len(words))


def _joined(words):
    """(text, aliases) of what `eval` or ssh puts together from its arguments and hands to a shell, or None."""
    at = _eval_at(words)
    if at == len(words):
        at = next((k for k, word in enumerate(words) if word.text not in BEFORE_A_COMMAND and not ASSIGNMENT.fullmatch(word.text)), at)
        if at == len(words) or words[at].text != "ssh":
            return None
    return " ".join(word.text for word in words[at + 1:]), EVERYWHERE if words[at].text == "eval" else NOWHERE


def _may_be_git(words, idx):
    """Whether words[idx] is git, or a glob or brace expansion that may become git where a command is run or a push follows."""
    if _is_git(words[idx].text):
        return True
    source = words[idx].source
    if "(" in source:   # zsh: git(N), gi(t)
        head = _file_name(source.split("(")[0])
        return (_is_git(_unquoted(head)) or _spells(head + "*", "git")) and parse_push(words, idx) is not None
    return _spells(_file_name(source), "git") and (_at_command(words, idx) or parse_push(words, idx) is not None)


class Reading(typing.NamedTuple):
    commands: list      # (where, words), see Reader
    unread: list        # lines that show a push which did not come out as a command
    pushes: int = 0     # how many pushes were read - never more than there are, see read_script
    fed: frozenset = frozenset()     # the words of commands that stand only in a heredoc body, so this shell does not run them itself


def _ansi(text, cut=True):
    """What $'...' stands for: the shell turns its escapes into characters before anything runs."""
    def one(match):
        escape = match.group(1)
        if escape[0] in "xuU" and len(escape) > 1:
            return chr(min(int(escape[1:].strip("{}"), 16), 0x10FFFF))
        if escape[0] in "01234567":
            return chr(int(escape, 8) & 0xFF)
        if escape[0] == "c" and len(escape) > 1:
            return "\x7f" if escape[1] == "?" else chr(ord(escape[1].upper()) & 0x1f)
        if escape == "\n":   # bash keeps the backslash and the line end: a shell that reads the value again (eval) joins the halves
            return ""
        return ANSI_NAMED.get(escape, escape)
    value = ANSI_ESCAPE.sub(one, text)
    return value.split("\0")[0] if cut else value   # a shell ends the value at a NUL


def _wild(escape):
    """Whether a $'...' escape may stand for a letter, a digit or the end of the word in some shell. Let off are only the forms every
    shell reads alike and that cannot be either: the named ones, a punctuation mark, and a hex, octal or unicode escape of a control or
    non-ASCII character (a color code)."""
    if escape in ANSI_NAMED or not (escape.isalnum() or escape == "\n"):
        return False
    if escape[0] in "xuU" and len(escape) > 1:
        value = int(escape[1:], 16)
    elif escape[0] in "01234567":
        value = int(escape, 8) & 0xFF
    else:
        return True
    return not (0 < value < 0x20 or 0x7F <= value <= 0x10FFFF)


def _closing_dollars(text):
    """Where a `$'` only ends a '...' text (`grep 'x$' f`) and the word ends with it, so no shell can read it as the start of $'...', not
    even one that reads the word again. Only as far as the text is surely read: a quote that stays open on its line (or an apostrophe in
    a note, which looks the same), a backtick or a substitution inside "..." ends the scan, and every `$'` behind that counts as a start."""
    found, pos = set(), 0
    while pos < len(text):
        piece = ONE_LINE_PIECE.match(text, pos)
        if not piece:
            break
        if text[pos] == "'" and piece.group().endswith("$'") and WORD_IS_OVER.match(text, piece.end()):
            found.add(piece.end() - 2)
        pos = piece.end()
    return found


def _collapsed(text):
    """The text with a quote inside single quotes ('a'\\''b', 'a'"'"'b') written as that quote alone."""
    return text.replace("'\"'\"'", "'").replace("'\\''", "'")


def _starts_ansi(command):
    """Whether any `$'` of the command may start a $'...' text, now or when a shell reads one of its words again."""
    if _collapsed(command) != command or "\\\\\n" in command:
        return "$'" in command.replace("\\\n", "")
    return any({opener.start() for opener in re.finditer(r"\$'", text)} - _closing_dollars(text) for text in {command, command.replace("\\\n", "")})


def _wild_escapes(command):
    """How many escapes that a shell may read as a letter or as the end of the word are written in $'...' texts, at any depth of
    wrapping. Nothing is decoded for this: shells do not agree on these forms (bash reads \\x{74} and \\x{174}, zsh reads \\C-@ as a NUL),
    so the guard counts them instead. Every `$'` opens a text here, also one that only looks like it - unless all of them surely end one."""
    if not _starts_ansi(command):
        return 0
    levels, total = [command], 0
    while "$'" in levels[-1].replace("\\\n", "") and len(levels) <= MAX_QUOTING_DEPTH + 1:
        levels.append(_ansi(levels[-1], cut=False))
    for level in levels:
        most = 0
        for text in {form for base in (level, level.replace("\\\n", "")) for form in (base, _collapsed(base))}:   # with and without line continuations
            spots = set()
            for opener in re.finditer(r"\$'", text):
                closed = ANSI_QUOTED.match(text, opener.start())
                body = closed.group(1) if closed else text[opener.end():]
                spots.update(opener.end() + pair.start() for pair in ANSI_PAIR.finditer(body) if _wild(pair.group(1)))
            most = max(most, len(spots))
        total += most   # added up over the depths of wrapping: one too many refuses a command, one too few lets it through
    return total


def _pushes(commands):
    """How many of these commands read as a git push that the net (LOOSE_PUSH) shows as well - the two numbers are compared."""
    total, again = 0, {later[:k] for _, later in commands for k, word in enumerate(later) if word.source == "}"}
    for where, words in commands:
        if words in again or where in (CALL, ANY_WORD):   # read once more with `}` as an argument: the shorter copy is not counted
            continue
        total += sum(1 for i, word in enumerate(words) if _is_git(word.text) and parse_push(words, i)
                     and LOOSE_PUSH.search(_probe(" ".join(w.source for w in words[i:]))))
    return total


def _spread(text, aliases):
    """The text with every known alias where a command may start written as its value, a function that names git and push as those two
    words. Coarser than Reader, for the nets: it does not know what is quoted. A name that stands anywhere else (`"$gp"`, `gp = 1`
    behind a word) is a word like any other."""
    if not aliases or not _knows_names():
        return text
    opening = re.search(r"\$\(|`", text) if aliases == IN_SUBSTITUTIONS else re.match("", text)
    if not opening:
        return text
    size, starts = [0], COMMAND_STARTS if aliases == EVERYWHERE else SUBSTITUTION_STARTS

    def value_of(name, outer):
        value = _known.anywhere.get(name, _known.aliases.get(name))
        if value is None and name in _known.functions:
            value = "git push" if re.search("git", _known.functions[name]) and "push" in _known.functions[name] else None
        if value is None or name in outer:
            return name
        size[0] += len(value)
        if len(outer) >= MAX_ALIAS_DEPTH or size[0] > 200 * MAX_ALIASES + 20 * len(text):
            raise TooManyAliases()
        return replaced(value, outer + (name,), COMMAND_STARTS)

    def replaced(part, outer, places):
        part = places.sub(lambda match: match.group(1) + value_of(match.group(2), outer), part)
        if _known.anywhere:
            part = ANY_NAME.sub(lambda match: value_of(match.group(), outer) if match.group() in _known.anywhere else match.group(), part)
        return part

    head, rest = text[:opening.start()], text[opening.start():].replace("\\\n", "")
    return head + replaced(rest, (), starts)


def read_script(text, in_heredoc=False, live_comments=False, depth=0, aliases=None):
    """Reads a text as a shell script. A heredoc body is a script of its own (it may be fed to a shell), at any depth.
    A text that cannot be read whole (an apostrophe in a note) keeps the commands read before that point and is read line by line."""
    if aliases is None:   # a quoted text goes to another shell, which does not know them - unless the caller knows better (`eval`)
        aliases = NOWHERE if in_heredoc else EVERYWHERE
    if depth > MAX_BODY_DEPTH:
        return _read_lines(text, aliases)
    commands, unread, readings, counts, inner, shown = [], [], [], [], {}, _spread(text, aliases)
    strange = {}   # bodies that say nothing about the names of _known: python code, a note, a commit message
    for eager in (True, False) if "#" in shown else (True,):   # shells may disagree about a `#`: both readings are judged
        whole = Reader(text, in_heredoc=in_heredoc, live_comments=live_comments, eager_comments=eager, aliases=aliases)
        by_line, broken = 0, False
        try:
            whole.read()
        except ValueError:
            broken = True
        strange.update((body, None) for body in whole.bodies if _knows_names() and not _body_aliases(aliases, body) and not _names_git(body[0], _probe(body[0])))
        if broken:
            lines = _read_lines(_without(text, strange), aliases)
            commands, unread, by_line = commands + lines.commands, unread + lines.unread, lines.pushes
            if live_comments and not lines.unread:   # an unquoted heredoc with an apostrophe: what the shell runs in it can still be read
                part = Reader(text, in_heredoc=True, eager_comments=eager, aliases=aliases)
                with contextlib.suppress(ValueError):
                    part.expansions()
                commands = commands + part.commands
        commands = commands + whole.commands
        for body in whole.bodies:
            if body not in inner:   # no git in a strange one: there is nothing in it to judge
                inner[body] = Reading([], []) if body in strange else read_script(
                    body[0], in_heredoc=True, live_comments=body[1], depth=depth + 1, aliases=_body_aliases(aliases, body))
        readings.append(whole.commands)
        counts.append(max(by_line, _pushes(whole.commands) + sum(inner[body].pushes for body in whole.bodies)))
    fed = _fed_commands(commands, inner)
    for body in inner.values():
        commands, unread = commands + body.commands, unread + body.unread
    commands = list(dict.fromkeys(commands))
    # the two readings differ and the text shows more pushes than either reading found. Counted per reading: a push that both
    # readings found (as two different commands) must not stand in for one that neither of them read
    if len(readings) == 2 and readings[0] != readings[1] and _loose_pushes(text, aliases, inner) > max(counts):
        unread.append(text)
    return Reading(commands, unread, max(counts), fed)


def _fed_commands(commands, bodies):
    """Reading.fed from the commands outside of the heredoc bodies and body -> its Reading."""
    fed = {words for reading in bodies.values() for _, words in reading.commands}
    return frozenset(fed.difference(words for _, words in commands))


def _body_aliases(aliases, body):
    """Where a shell expands aliases in a heredoc body (see Reader.bodies) of a text that is read with `aliases`."""
    return IN_SUBSTITUTIONS if aliases and (body[1] or aliases == IN_SUBSTITUTIONS) else NOWHERE


def _without(text, bodies):
    for body in bodies:
        text = text.replace(body[0], "\n", 1) if body[0] else text
    return text


def _loose_pushes(text, aliases, bodies):
    """How many pushes the net sees in a text, the bodies each with the aliases that count in it."""
    if not _knows_names():
        return _count_loose(_probe(text))
    parts = [_spread(_without(text, bodies), aliases)] + [_spread(body[0], _body_aliases(aliases, body)) for body in bodies]
    return sum(_count_loose(_probe(part)) for part in parts)


def _count_loose(plain):
    """How often LOOSE_PUSH is in the text. Only up to the last word push: behind that, every `git -` would search the rest in vain."""
    last = max((found.end() for found in PUSH_WORD.finditer(plain)), default=-1)
    return len(LOOSE_PUSH.findall(plain[:last + 1]))


def _read_lines(text, aliases=NOWHERE):
    """Line by line, each one alone. A quote left open on the line before is not known here, so a line may only look like a comment:
    a line that shows more `git ... push` than the pushes read from it is unread."""
    commands, unread, pos, pushes = [], [], 0, 0
    while pos < len(text):
        end = LINE_END.search(text, pos).end()
        shown = _spread(text[pos:end], aliases)
        if _names_git(shown, _probe(shown)):
            found, stop, counts = [], end, []
            for eager in (True, False) if "#" in shown else (True,):
                line = Reader(text, pos, one_line=True, in_heredoc=True, live_comments=True, eager_comments=eager, aliases=aliases)
                try:
                    line.read()
                    found, stop = found + line.commands, max(stop, line.pos + line.shift + 1)
                    counts.append(_pushes(line.commands))
                except ValueError:
                    counts.append(0)
            found, end = list(dict.fromkeys(found)), stop
            if _count_loose(_probe(_spread(text[pos:end], aliases))) > min(counts):
                unread.append(text[pos:end])
            commands = commands + found
            pushes += max(counts)
        pos = end
    return Reading(commands, unread, pushes)


def _short_for(token, options):
    """Whether a long option is one of these, or a shortened form (ambiguous ones too: git refuses those anyway)."""
    return len(token) > 2 and any(option.startswith(token) for option in options)


def _takes_value(token, following):
    """Whether this push option uses the next argument as its value."""
    if re.fullmatch(r"-[^-o]*o", token):   # -o, also at the end of a bundle (-qo)
        return True
    option = next((o for o, shortest in PUSH_OPT_WITH_VALUE.items() if o.startswith(token) and token.startswith(shortest)), None)
    return option is not None and (option != "--recurse-submodules" or following.lower() in RECURSE_VALUES)


def _comma_blanks(text):
    """Commas that may split words as blanks: the ones between braces that belong together (`{git,push}`), or between the first `{` and the
    last `}` of a line (a quoted brace may hide how they pair). In a plain list (`git, push`, `a,git,push`) a comma is a letter."""
    if "," not in text or "{" not in text:
        return text
    spans, opened, start = [], [], 0
    for brace in re.finditer(r"[{}]", text):
        if brace.group() == "{":
            opened.append(brace.start())
        elif opened:
            spans.append((opened.pop(), brace.end()))
    for line in text.split("\n"):
        if "{" in line and "}" in line:
            spans.append((start + line.index("{"), start + line.rindex("}")))
        start += len(line) + 1
    pieces, end = [], 0
    for first, last in sorted(spans):
        if last > end:
            first = max(first, end)
            pieces += [text[end:first], text[first:last].replace(",", " ")]
            end = last
    return "".join(pieces) + text[end:]


RUNS_A_TEXT = frozenset(("eval", "source", "."))
SHELL_PROGRAM = re.compile(r"(?:.*/)?(?:ba|z|da|k|a|c|tc|fi)?sh")


def _runs_a_text(command):
    """Whether some command here is a shell, eval, source or `.`: a place where a text may become a command, however the text gets there
    (a pipe, `-c`, `<(...)`, a file). Read from the words of the commands, so quotes, keywords and wrappers do not hide it."""
    try:
        commands = read_script(command).commands
    except TooManyClosers:
        return True
    return any((word.text in RUNS_A_TEXT or SHELL_PROGRAM.fullmatch(word.text)) and _runs(words, k)
               for _, words in commands for k, word in enumerate(words))


def _pushes_behind_commas(plain):
    """Whether a push comes out only when commas become blanks (`X=git,push,origin,develop; ${X//,/ }`). One that is there without that is
    judged like any other, so the two are told apart by their place: a plain push next to a hidden one does not cover it."""
    written = {found.span() for found in RAW_PUSH.finditer(plain) if plain[:found.start()][-1:] != ","}
    return any(found.span() not in written for found in RAW_PUSH.finditer(plain.replace(",", " ")))


def _probe(text):
    """The letters a shell would see, for a quick 'is it there at all' test: quotes and backslashes resolved, braces (and the commas in them)
    and $IFS as blanks, and $'...' escapes resolved at every level of wrapping (the levels follow each other in the result)."""
    levels = [text.replace("\\\n", "")]
    while "$'" in levels[-1] and len(levels) <= MAX_QUOTING_DEPTH + 1:
        levels.append(_ansi(levels[-1], cut=False))
    levels = [level.replace("\0", " ") for level in levels] + [re.sub("\0[^']*", "", level) for level in levels if "\0" in level]   # a NUL: zsh ends the word there, bash ends the $'...' there and goes on behind the quote
    return re.sub(r"\$\{?IFS\}?|[{}]", " ", _comma_blanks(_unquoted(re.sub(r"\$(?=['\"])", "", "\n".join(levels)))))


def _hides_key(word):
    """Whether an expansion stands in the part before the `=` (`ali{a..a}s.p=x`, `$OPTION=x`), so it is unknown what is set."""
    return word.expands and re.search(r"[${(]", word.text.split("=", 1)[0]) is not None


def _global_options(words, start, greedy=False):
    """words[start] is git. Returns (index of the first word that is not a global option, the -C folder, a config override, an alias or include
    given by -c, a key given by -c that moves a branch named without a `:`).
    greedy: an option this guard does not know is taken to use the next word as its value, as git may."""
    i, repo_dir, override, defines, renames = start + 1, None, False, False, False
    while i < len(words) and (words[i].text.startswith("-") or words[i].expands):
        t = words[i].text
        if t in GIT_GLOBAL_WITH_VALUE:
            value = words[i + 1].text if i + 1 < len(words) else ""
            if t == "-C":   # each -C starts from the one before it
                folder = os.path.expanduser(value) if value and words[i + 1].source.startswith("~") else value
                repo_dir = os.path.join(repo_dir or "", folder)
            if t == "-c":
                hidden = i + 1 < len(words) and _hides_key(words[i + 1])
                override = override or hidden or value.lower().startswith(CONFIG_OVERRIDE_PREFIXES)
                defines = defines or value.lower().startswith(CONFIG_DEFINES) or (hidden and not re.match(r"[\w-]+\.", value))   # url."$X".insteadOf=y is no alias
                renames = renames or (i + 1 < len(words) and _key_effect(words[i + 1], None if words[i + 1].expands else value.partition("=")[2])[1])
            if t in ("--git-dir", "--work-tree", "--namespace"):
                override = True
            i += 2
        else:
            if t.startswith(("--git-dir=", "--work-tree=", "--namespace=")):
                override = True
            unknown = greedy and t.startswith("-") and "=" not in t and t not in GIT_GLOBAL_FLAGS and not words[i].expands
            i += 2 if unknown else 1
    return min(i, len(words)), repo_dir, override, defines, renames   # the value of a last option may be missing (`git -C` at the end of a note)


def _subtree_push(words, i):
    """words[i] is subtree. The index of its push word (`git subtree push --prefix=dist origin main` starts a real push), or i."""
    j = i + 1
    while j < len(words) and words[j].text != "push" and (words[j].text.startswith("-") or words[j - 1].text.startswith("-")):
        j += 1
    return j if j < len(words) and words[j].text == "push" else i


def _defines_alias(words, idx):
    """words[idx] is git. Whether it gets an alias or an include by -c, or runs `git config` with an alias or an include key."""
    return _global_options(words, idx)[3] or _names_key(_config_arguments(words, idx), CONFIG_DEFINES)


def _config_arguments(words, idx):
    """words[idx] is git. What stands behind its `config`, () when it runs something else."""
    i = _global_options(words, idx)[0]
    return words[i + 1:] if i < len(words) and words[i].text.lower() == "config" else ()


def _names_key(words, heads):
    """Whether these arguments of `git config` name a key that starts with one of these heads, or give a section that name."""
    texts, sections = [word.text.lower() for word in words], [head.rstrip(".") for head in heads]
    if any(text.startswith(heads) for text in texts) or (any(text.endswith("rename-section") for text in texts) and any(text in sections for text in texts)):
        return True
    return any(word.expands and (any(head in word.text.lower() for head in heads)
                                 or any(_spells(re.split(r"(?<!\.)\.(?!\.)", word.source)[0], section) for section in sections)) for word in words)   # ali{a..a}s.p


def _key_effect(word, value):
    """What a config key that is set changes: (where a push without a refspec goes, where a branch named without a `:` goes). word starts
    with the key, value is its text or None when it is not known. A key that an expansion hides may be any that fits how it ends."""
    key = word.text.split("=", 1)[0].lower()
    if _hides_key(word):
        section, variable = key.split(".")[0], key.rsplit(".", 1)[-1]
        other = "." in key and ((re.fullmatch(r"[\w-]+", section) and section not in MOVING_SECTIONS) or (re.fullmatch(r"[\w-]+", variable) and variable not in MOVING_VARIABLES))
        return not other, not other
    plain = key == "push.default" and value is not None and value.lower() in PLAIN_DEFAULTS
    return MOVES_A_PUSH.fullmatch(key) is not None, MOVES_A_NAME.fullmatch(key) is not None and not plain


def _config_effect(words, idx):
    """words[idx] is git. The _key_effect of what it writes to the config: by `git config`, or a mirror by `git remote add` (which moves
    no named branch: git refuses a refspec for a mirror)."""
    i = _global_options(words, idx)[0]
    if i < len(words) and words[i].text == "remote":
        options = [word.text for word in words[i + 1:] if word.text.startswith("--m") and word.text != "--mirror=fetch"]
        adds = [word.text for word in words[i + 1:] if not word.text.startswith("-")][:1] == ["add"]
        return adds and any("--mirror".startswith(option.split("=")[0]) for option in options), False
    action, k, arguments = "", 0, _config_arguments(words, idx)
    while k < len(arguments):
        text = arguments[k].text.lower()
        if text.startswith("-"):
            option = text.lstrip("-").split("=")[0]
            action = action or next((name for name in CONFIG_ACTIONS if len(option) > 1 and (name.startswith(option) or option.startswith(name + "-"))), "")
            k += 2 if text in ("-f", "-t") or _short_for(text, CONFIG_OPT_WITH_VALUE) else 1
        elif not action and text in CONFIG_ACTIONS:
            action, k = text, k + 1
        else:
            break
    return _written_effect(action, (*arguments[k:], *[Word("$", "$", True)] * 2) if _behind_xargs(words, idx) else arguments[k:])   # xargs adds words that are not known


def _written_effect(action, words):
    """The same for the arguments of `git config` behind its options."""
    if not words or action in ("get", "list", "edit"):
        return False, False
    if action.endswith("section"):   # a new name may bring other settings along
        moves = [word.expands or word.text.lower().split(".")[0] in MOVING_SECTIONS for word in words]
        return any(moves), action.startswith("rename") and any(moves[1:])
    if action == "unset":
        return _key_effect(words[0], None)[0], False
    if len(words) < 2 and not BRACE_EXPANSION.search(words[0].source):   # a key alone is read
        return False, False
    return _key_effect(words[0], words[1].text if len(words) > 1 and not words[1].expands else None)


def _behind_xargs(words, idx):
    """Whether words[idx] is run by xargs, which adds arguments that are not in the command."""
    return any(os.path.basename(word.text) == "xargs" and _at_command(words, k) for k, word in enumerate(words[:idx]))


def _hides_verb(words, idx):
    """words[idx] is git. Whether an expansion or a glob stands where the subcommand is read, so any subcommand may come out: one that may
    spell push (`git pu{s..s}h`), or any at all when this git is what the command runs (`git $X` - in `grep git $X` it is only a word)."""
    i = _global_options(words, idx)[0]
    before = [k for k in range(idx + 1, i) if words[k].expands]
    if any(_spells(words[k].source, "push") for k in before + [i] * (i < len(words))):
        return True
    if not _at_command(words, idx):
        return False
    if _behind_xargs(words, idx) and (i >= len(words) or not re.fullmatch(r"[A-Za-z][\w-]*", words[i].text)):   # `xargs git`, `xargs -I{} git {}`
        return True
    if "{" in words[idx].source and "," in words[idx].source and not _is_git(words[idx].text):   # {gi{t..t},push}: the subcommand is in the same word
        return True
    values = {k + 1 for k in range(idx + 1, i) if words[k].text in GIT_GLOBAL_WITH_VALUE and k + 1 < i}
    return (any(_hides_key(words[k]) if words[k].text.startswith("-") else k not in values for k in before)
            or (i < len(words) and re.search(r"[*?\[]", words[i].source) is not None))


def _may_be_push(words, idx):
    """Whether a git command that did not read as a push may still be one: an unknown option that uses the next word as its value
    (`git --attr-source HEAD push`), a word the shell expands into a push (`git {push,origin,develop}`), or a word that holds more than
    the subcommand and is split again by eval or a remote shell (`eval git "push origin develop"`)."""
    if parse_push(words, idx, greedy=True) is not None or _hides_verb(words, idx):
        return True
    i = _global_options(words, idx)[0]
    if any(word.expands and "push" in _unquoted(word.source) + word.text for word in words[idx + 1:i]):
        return True
    return i < len(words) and words[i].text != "push" and words[i].text.split()[:1] == ["push"]


def parse_push(words, start, greedy=False):
    """words[start] is git. Returns a dict if this is the push subcommand, otherwise None."""
    i, repo_dir, override, _, renames = _global_options(words, start, greedy)
    if i < len(words) and words[i].text == "subtree":
        i = _subtree_push(words, i)
    if i >= len(words) or words[i].text != "push":
        return None
    positional = []
    delete = all_or_mirror = False
    hides = any(word.expands for word in words[i + 1:])
    i += 1
    while i < len(words):
        t = words[i].text
        if t.startswith("-"):
            if _short_for(t, PUSH_EVERYTHING):
                all_or_mirror = True
            if t == "-d" or _short_for(t, ("--delete",)):
                delete = True
            if i + 1 < len(words) and _takes_value(t, words[i + 1].text):
                hides = hides or words[i + 1].text == CURRENT
                i += 1
        else:
            hides = hides or (t == CURRENT and not positional)   # only understood as a refspec, not as the remote
            positional.append(t)
        i += 1
    return {"repo_dir": repo_dir, "positional": positional, "delete": delete,
            "all_or_mirror": all_or_mirror, "override": override, "renames": renames, "hides": hides}


def _snapshot_folders():
    """Where Claude Code keeps its shell snapshots. Every one that exists is read: CLAUDE_CONFIG_DIR adds a folder and replaces none."""
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    parents = [config] * bool(config) + [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.expanduser("~/.claude")]
    return list(dict.fromkeys(os.path.realpath(os.path.join(parent, "shell-snapshots")) for parent in parents))


def _snapshots():
    """The texts of the newest snapshots of each folder. One that cannot be read is no reason to refuse a command."""
    texts = {}
    for folder in _snapshot_folders():
        files = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.startswith("snapshot-") and entry.name.endswith(".sh"):
                        with contextlib.suppress(OSError):   # one entry that cannot be read does not hide the others
                            files.append((entry.stat().st_mtime, entry.path))
        except OSError:
            continue
        files.sort(reverse=True)
        for _, path in files[:SNAPSHOTS_READ]:
            with contextlib.suppress(OSError):
                with open(path, "rb") as file:
                    texts[file.read().decode("utf-8", "replace")] = None
    return list(texts)


def _decoded(match):
    try:
        return "\n" + base64.b64decode(match.group(1)).decode("utf-8", "replace") + "\n"
    except ValueError:
        return match.group()


def _functions_in(text):
    """name -> (start, end) of each function body. The end is the head of the next function: a `}` in the first column may stand in a quoted text."""
    heads = []
    for found in SNAPSHOT_PARENTHESES.finditer(text):
        line = text.rfind("\n", 0, found.start()) + 1
        head = SNAPSHOT_FUNCTION.fullmatch(text, line, found.start())
        if head:
            heads.append((head.group(1), found.end(), line))
    ends = [line for _, _, line in heads[1:]] + [len(text)]
    return {name: (start, end) for (name, start, _), end in zip(heads, ends)}


def _in_snapshot(text, tokens):
    """The aliases and functions of a snapshot that these words name, and the ones that those name in turn."""
    text = SNAPSHOT_ENCODED.sub(_decoded, "\n" + text)
    lines = {_unquoted(match.group(2)) if "'" in match.group(2) else match.group(2): match for match in SNAPSHOT_ALIAS.finditer(text)}
    bodies = _functions_in(text)
    names, queue, seen = Names({}, {}, {}), list(tokens), set()
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        found = []
        if name in lines and "s" not in lines[name].group(1):   # not `alias -s`: that one names a file ending
            with contextlib.suppress(ValueError):
                reader = Reader(text, lines[name].end())
                value = "" if text[reader.pos:reader.pos + 1] in ("", "\n") else reader._word().text
                (names.anywhere if "g" in lines[name].group(1) else names.aliases)[name] = value
                found.append(value)
        if name in bodies:
            start, end = bodies[name]
            alias_line = text.find("\nalias ", start, end)
            names.functions[name] = text[start:end if alias_line < 0 else alias_line]
            found.append(names.functions[name])
        queue += [token for value in found for token in _name_tokens(value)]
    return names


def _definitions(command):
    """The aliases that the command itself defines, as the tables that hold one after the other: a name that gets another value starts a new
    one, since bash reads the command line by line and may have used the old value before."""
    tables = [Names({}, {}, {})]
    for _, words in _every_command(read_script(command).commands):
        texts = [word.text for word in words]
        for k, text in enumerate(texts):
            if "=" in text and "alias" in texts[:k]:
                (name, value), flags = text.split("=", 1), "".join(flag for flag in texts[texts.index("alias"):k] if flag.startswith("-"))
                kind = "anywhere" if "g" in flags else "aliases"
                if getattr(tables[-1], kind).get(name, value) != value:
                    tables.append(Names(dict(tables[-1].aliases), dict(tables[-1].anywhere), {}))
                getattr(tables[-1], kind)[name] = value
    return tables


def _name_tokens(text):
    """Every word that may be a name, also the value of a `NAME=word`."""
    tokens = set(re.findall(NAME_LETTERS, text))
    return tokens | {token.split("=", 1)[1] for token in tokens if "=" in token}


def _shell_names(command):
    """What the names in this command may stand for: Claude Code sources a snapshot of the user's shell (aliases and functions) before it runs
    a command, so `gp origin develop` can be a push. One Names per different snapshot, and each again with what the command defines itself.
    Only the ones that can matter: the command has none of the names, or none of them leads to git, and there is nothing to read again."""
    plain = _probe(command)
    tokens = _name_tokens(command.replace("\\\n", "")) | _name_tokens(plain)

    def matters(names):
        values = [*names.aliases.values(), *names.anywhere.values(), *names.functions.values()]
        return any(MATTERS.search(value) or _names_git(value, "") for value in values) or (names.anywhere and _names_git(command, plain))

    found = [_in_snapshot(text, tokens) for text in _snapshots()]
    if "alias" in plain and (_names_git(command, plain) or any(map(matters, found))):   # without git there is nothing a new alias could lead to
        before = found + [NO_NAMES]
        for own in _definitions(command):   # the names of a snapshot stay as well: a shell may not know the new ones yet on the same line
            found += [Names({**names.aliases, **own.aliases}, {**names.anywhere, **own.anywhere}, names.functions) for names in before]
    kept = []
    for names in filter(matters, found):
        if names not in kept:
            kept.append(names)
    return kept


def _with_arguments(body, words):
    """A function body with the arguments of a call in the places of "$@", "$*", $1 ... (`f () { git "$@" }`)."""
    def argument(match):
        if match.group(3) in "@*":
            return " ".join(word.source for word in words)
        k = int(match.group(3)) - 1
        return words[k].source if k < len(words) else match.group(4) or ""
    return ARGUMENT.sub(argument, body)


def _call_reason(words, cwd):
    """words[0] is a known function. A deny reason when its body starts a push - wherever it goes, the arguments are not followed - or None."""
    name = words[0].text
    reason = ("Blocked: the shell function `%s` can run a git push, and where that goes is not judged. Write the git command out: "
              "`git push origin <feature-branch>`." % name)
    body, others = _with_arguments(_known.functions[name], words[1:]), {other: text for other, text in _known.functions.items() if other != name}
    with _using(Names(_known.aliases, _known.anywhere, others)):   # ends a recursion
        reading = read_script(body)
        for where, inner in reading.commands:
            pushes = where not in (CALL, ANY_WORD) and any(_may_be_git(inner, k) and parse_push(inner, k) is not None for k in range(len(inner)))
            if pushes or _command_reason(where, inner, cwd, resolve=False):
                return reason
    return reason if reading.unread else None


def judge(command, cwd):
    """A deny reason string, or None (pass). First the command as it is written, then with the aliases and functions of the shell."""
    reason = _written_reason(command, cwd)
    if reason:
        return reason
    try:
        for names in _shell_names(command):
            with _using(names):
                reason = _read_reason(command, cwd)
            if reason:
                return reason
    except TooManyClosers:
        return TOO_MANY_CLOSERS_REASON
    except TooManyAliases:
        return "Blocked: the shell aliases in this command are nested too deep to read, and they lead to git. Write the git command out."
    return None


def _written_reason(command, cwd):
    """A deny reason from the command alone, or None."""
    if (CONFIG_INJECT.search(command) or (OTHER_GIT_ENV.search(command) and "push" in _probe(command))) and _mentions_git(command):
        return CONFIG_INJECT_REASON
    if ALIAS_DEFINE.search(command):
        return ALIAS_DEFINE_REASON
    alias_reason = alias_push_reason(command, cwd)
    if alias_reason:
        return alias_reason
    wild, plain = _wild_escapes(command), _probe(command)
    if wild > 1 or (wild and re.search(r"git|push", plain)):
        return "Blocked: $'...' texts with escapes that shells decode differently cannot be judged (two or more of them, or one next to git or push). Write the words out."
    if not _names_git(command, plain):
        return None
    if (_pushes_behind_commas(plain) and (SPLITS_AT_COMMAS.search(command) or _runs_a_text(command))
            and _pushes_behind_commas(_probe(_without_messages(command)))):
        return _hidden_reason(command)
    try:
        return _read_reason(command, cwd)
    except TooManyClosers:   # git is in the command (checked above): nothing was read, so nothing can be let through
        return TOO_MANY_CLOSERS_REASON


def _without_messages(command):
    """The command without the quoted messages of `git commit` and the like that hold a comma: no other program reads a list in them."""
    with contextlib.suppress(TooManyClosers):
        for _, words in read_script(command).commands:
            for idx in (k for k, word in enumerate(words) if _is_git(word.text) and _at_command(words, k)):
                i = _global_options(words, idx)[0]
                for word in words[i + 1:] if i < len(words) and words[i].text in ("commit", "merge", "tag") else ():
                    if "," in word.text and word.source[0] in "'\"" and not word.expands:
                        command = command.replace(word.source, " ", 1)
    return command


def _read_reason(command, cwd):
    """The deny reason from reading the command as a script, or None."""
    reading, plain = read_script(command), _probe(_spread(command, EVERYWHERE))
    if _injects_config(reading.commands, plain):
        return CONFIG_INJECT_REASON
    for where, words in reading.commands:
        reason = _command_reason(where, words, cwd)
        if reason:
            return reason
    if reading.unread:
        return _hidden_reason(reading.unread[0])
    return _config_reason(reading, cwd) if re.search("config|--m", plain, re.IGNORECASE) else None


def _config_reason(reading, cwd):
    """A deny reason when the command writes a config key that moves one of its pushes, or None. All of them would pass on their own."""
    moves = renames = False
    for depth, words in _every_command(reading.commands):
        for k in range(len(words)):   # in a quoted text or a heredoc only what would be run: a note may well mention `git config`
            if _may_be_git(words, k) and ((not depth and words not in reading.fed) or _at_command(words, k)):
                effect = _config_effect(words, k)
                moves, renames = moves or effect[0], renames or effect[1]
    for _, words in reading.commands if moves or renames else ():
        for push in (parse_push(words, k) for k in range(len(words)) if _may_be_git(words, k)):
            reason = push and judge_push({**push, "override": True, "renames": push["renames"] or renames}, cwd, " ".join(word.source for word in words))
            if reason:
                return reason
    return None


def _hidden_reason(text):
    return ("Blocked: a git push inside quotes, bash -c, an ssh string, an array or a line with mismatched quotes cannot be judged for its target: "
            "`%s`. Move the push out into a top-level command and retry." % text.strip()[:120])


MAX_QUOTING_DEPTH = 3
MAX_BODY_DEPTH = 40   # heredoc bodies nested deeper than this are read line by line
MAX_CLOSERS = 8   # a command with more `}` words than this is not read (each one is a second reading of the command)
TIME_BUDGET = 10   # seconds; a command that takes longer to judge is refused - a hook that runs out of time lets the command through


def _holds_push(text, depth=0, fed=False):
    """Whether a text, read as a shell script, starts a git push at any quoting depth (`eval 'git -c "a=b c" push'`).
    Too deep to read counts as yes when the words git and push are both there. fed: an `eval` reads it, see _eval_at."""
    plain = _probe(text)
    if not ("git" in plain and "push" in plain) and not _globs_a_push(text) and not (fed and _holds_name(text)):
        return False
    if RAW_PUSH.search(plain) or depth >= MAX_QUOTING_DEPTH:
        return True
    reading = read_script(text, in_heredoc=True, aliases=EVERYWHERE if fed else NOWHERE)   # the outer shell has already replaced a `$x`, also inside this text's single quotes
    if reading.unread:
        return True
    for where, words in reading.commands:
        joined, evals = _joined(words) if fed and where != CALL else None, _eval_at(words)
        if where == ANY_WORD or (where == CALL and _call_reason(words, "")) or (joined and _script_reason(joined[0], "", depth, joined[1])):
            return True
        for idx, word in enumerate(words):
            if _may_be_git(words, idx) and (parse_push(words, idx) is not None or _may_be_push(words, idx) or _defines_alias(words, idx)):
                return True
            if word.text != text and _holds_push(word.text, depth + 1, idx > evals):
                return True
    return False


def _shows(source, name):
    """Whether a letter of this name is written out in a word that may become it: `gi[t]`, not the `[a-z]*` of a regular expression."""
    return any(letter in source for letter in name)


def _globs_a_push(text, depth=0):
    """Whether a quoted text runs a push whose git or push is spelled by a glob or a brace expansion (`bash -c '/usr/bin/gi[t] push'`).
    A regular expression is full of brackets and stars, so this counts only where the text reads as a script without a slip, for the word
    that is run and its subcommand, and only when they show a letter of the name."""
    plain = _probe(text)
    if not (_names_git(text, plain) and _names_push(text, plain)):
        return False
    try:
        Reader(text, in_heredoc=True).read()
    except ValueError:
        return False
    for _, words in read_script(text, in_heredoc=True, aliases=NOWHERE).commands:
        for idx, word in enumerate(words):
            if _shows(_file_name(word.source), "git") and _at_command(words, idx) and _may_be_git(words, idx):
                spelled = any(_spells(later.source, "push") and _shows(later.source, "push") for later in words[idx:])
                if parse_push(words, idx) is not None or (spelled and _may_be_push(words, idx)):
                    return True
            if _is_git(word.text) and any("{" in later.source and _spells(later.source, "push") for later in words[idx + 1:]) and _hides_verb(words, idx):   # eval git pu{s..s}h, set -- git pu{s..s}h
                return True
            if depth < MAX_QUOTING_DEPTH and word.text != text and _globs_a_push(word.text, depth + 1):
                return True
    return False


def _holds_name(text):
    """Whether a text that a shell with the names of _known reads holds one of them (a single word is only a name of something)."""
    return (re.search(r"\s", text.strip()) is not None
            and any(token in table for token in _name_tokens(text) for table in (_known.aliases, _known.anywhere, _known.functions)))


def _word_reason(text, cwd, depth, fed=False):
    """A deny reason for what a word holds when a shell reads it as a script, or None. One line with a push is refused
    (`bash -c 'git push'`); several lines are judged like a heredoc body, each push by where it goes. fed: see _holds_push."""
    plain = _probe(text)
    if not ("git" in plain and "push" in plain) and not _globs_a_push(text) and not (fed and _holds_name(text)):
        return None
    if "\n" not in text.replace("\\\n", ""):
        return _hidden_reason(text) if _holds_push(text, fed=fed) else None
    return _script_reason(text, cwd, depth, EVERYWHERE if fed else NOWHERE)


def _script_reason(text, cwd, depth, aliases=NOWHERE):
    """A deny reason for a text read as a script of its own, each push in it judged by where it goes, or None."""
    if depth >= MAX_QUOTING_DEPTH:
        plain = _probe(text)
        return _hidden_reason(text) if (_names_git(text, plain) and _names_push(text, plain)) or (aliases and _holds_name(text)) else None
    reading = read_script(text, in_heredoc=True, aliases=aliases)
    for where, words in reading.commands:
        reason = _command_reason(where, words, cwd, depth + 1, resolve=False)   # a quoted script may run somewhere else: the branch here says nothing
        if reason:
            return reason
    return _hidden_reason(reading.unread[0]) if reading.unread else None


def _command_reason(where, words, cwd, depth=0, resolve=True):
    """A deny reason for one simple command, or None. `where` is what Reader found around it."""
    if where == CALL:
        return _call_reason(words, cwd)
    if where == ANY_WORD:
        return "Blocked: `%s` is a global shell alias that stands for a part of a git command. Write it out." % words[0].source
    texts, evals = [word.text for word in words], _eval_at(words)
    for idx, text in enumerate(texts):
        reason = _word_reason(text, cwd, depth, idx > evals)
        if reason:
            return reason
        if not _may_be_git(words, idx):
            continue
        push = parse_push(words, idx)
        if _defines_alias(words, idx):
            reason = ALIAS_DEFINE_REASON
        elif push is None and _hides_verb(words, idx):
            reason = ("Blocked: an expansion or a glob stands where git reads its subcommand, so `%s` may be a push. Write the subcommand out."
                      % " ".join(word.source for word in words)[:120])
        elif push is None:
            reason = _alias_reason(texts, idx, cwd)
            if not reason and _may_be_push(words, idx):
                reason = _hidden_reason(" ".join(texts))
        elif where == "=(" or (where == "$(" and not all(t in BEFORE_A_COMMAND or ASSIGNMENT.fullmatch(t) for t in texts[:idx])):
            reason = _hidden_reason(" ".join(texts))   # `$(echo git push) origin develop`: the words are data and run somewhere else
        elif _behind_xargs(words, idx):
            reason = "Blocked: xargs adds arguments to `%s`, so where it goes is not known. Write the push out as a command of its own." % " ".join(texts)[:120]
        else:
            reason = judge_push(push, cwd, " ".join(word.source for word in words), resolve)
        if reason:
            return reason
    if _program(words) in TEXT_MAKERS and any(re.search(r"\sgit\Z", text) and following.split()[:1] == ["push"] for text, following in zip(texts, texts[1:])):
        return _hidden_reason(" ".join(texts))   # echo 'echo 'git push: the first word is `echo git`
    joined = _joined(words)
    return _script_reason(joined[0], cwd, depth, joined[1]) if joined else None


def _mentions_git(command):
    """Whether a git invocation is present, by shlex arguments (so quotes cannot hide it). Fail-closed True if unparsable."""
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return True
    return any(_is_git(t) for t in tokens)


def _every_command(commands, depth=0):
    """(depth, words) of each command, also of the ones inside a word that a shell may read again (`bash -c 'git p'`)."""
    for where, words in commands:
        if where in (CALL, ANY_WORD):
            continue
        yield depth, words
        evals = _eval_at(words)
        if evals < len(words) and depth < MAX_QUOTING_DEPTH:   # eval "git config" key value
            yield from _every_command(read_script(" ".join(word.text for word in words[evals + 1:]), in_heredoc=True, aliases=EVERYWHERE).commands, depth + 1)
        for k, word in enumerate(words):
            if depth < MAX_QUOTING_DEPTH and re.search(r"[\s;&|]", word.text) and re.search(r"git|GIT|HOME|XDG|alias", word.text):
                with contextlib.suppress(TooManyClosers):
                    yield from _every_command(read_script(word.text, in_heredoc=True, aliases=EVERYWHERE if k > evals else NOWHERE).commands, depth + 1)


def _gives_env(words, k, with_push):
    """Whether words[k] gives a value to a variable that changes what git does (any GIT_ variable when the word push is in the command)."""
    def counts(name):
        return INJECT_NAME.fullmatch(name) or (with_push and GIT_ENV_NAME.fullmatch(name))

    text = words[k].text
    name = re.split(r"\+?=|\[", text)[0].removeprefix("-v")   # printf -vNAME
    if counts(name):
        return name != text or _sets_named(words, k)
    if text.startswith("--config-env") or any(map(counts, DEFAULT_VALUE.findall(text.replace("\\\n", "")))):
        return True
    return "=" in text and words[k].expands and any(_spells(words[k].source.split("=")[0].rstrip("+"), known) for known in INJECT_NAMES)   # GIT_DI{R,X}=x


def _sets_named(words, k):
    """Whether the variable that words[k] only names gets a value or is exported here: `read NAME`, `export NAME`, `for NAME in`. The word
    that does it has to be what the command runs (`fix: fallback for HOME` is a message)."""
    for j in range(k):
        if words[j].text in LOOPS and _runs(words, j):
            return k < next((i for i in range(j + 1, len(words)) if words[i].text == "in"), len(words))   # no `in`: for a b (1 2) cmd
        if words[j].text in GIVES_A_VALUE and _runs(words, j):
            return words[j].text != "printf" or words[k - 1].text == "-v"
    return False


def _injects_config(commands, plain):
    """Whether git runs in a command that sets a variable of CONFIG_INJECT, by the words a shell gets: the patterns in judge() see only the
    text as written and miss a quoted name, `+=` and a git right behind a symbol. plain is the _probe of the command."""
    if not ENV_HINT.search(plain):
        return False
    gives = runs = False
    for depth, words in _every_command(commands):
        gives = gives or any(_gives_env(words, k, "push" in plain) for k in range(len(words)))
        runs = runs or any(_may_be_git(words, k) and (not depth or _at_command(words, k)) for k in range(len(words)))
    return gives and runs


def alias_push_reason(command, cwd):
    """A deny reason when `git <alias>` expands to a push, for every piece of the command that can be split into arguments."""
    if "git" not in command:
        return None
    for segment in SEGMENT_SPLIT.split(command):
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            continue
        for idx, tok in enumerate(tokens):
            reason = _alias_reason(tokens, idx, cwd) if _is_git(tok) else None
            if reason:
                return reason
    return None


def _alias_reason(tokens, idx, cwd):
    """tokens[idx] is git. Unknown subcommands are checked against the repo's alias config."""
    j, repo_dir = idx + 1, None
    while j < len(tokens) and tokens[j].startswith("-"):
        if tokens[j] in GIT_GLOBAL_WITH_VALUE:
            if tokens[j] == "-C" and j + 1 < len(tokens):   # each -C starts from the one before it
                repo_dir = os.path.join(repo_dir or "", os.path.expanduser(tokens[j + 1]))
            j += 2
        else:
            j += 1
    name = re.split(r"[()<>&;]", tokens[j])[0] if j < len(tokens) else ""
    if name in KNOWN_SUBCOMMANDS or not re.fullmatch(r"[A-Za-z][\w-]*", name):
        return None
    folder = os.path.join(cwd or "", repo_dir or "")
    expansion = _git_alias(folder, name) if cwd or os.path.isabs(folder) else LOOKUP_FAILED
    if expansion is LOOKUP_FAILED:
        return "Blocked: git could not be asked whether `git %s` is an alias, so it may be a push." % name
    if expansion and (expansion.startswith("!") or re.search(r"(?<![\w/.-])push(?![\w./-])", expansion)):
        return "Blocked: `git %s` is an alias that can expand to a push (use git push directly instead of the alias)." % name
    return None


@functools.lru_cache(maxsize=None)   # a text is read more than once
def _git_alias(repo_dir, name):
    """What the alias stands for, None when there is no such alias, LOOKUP_FAILED when git did not answer (not the same as no alias)."""
    try:
        out = subprocess.run(["git", "-C", repo_dir, "config", "--get", "alias." + name],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return LOOKUP_FAILED
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def judge_push(push, cwd, segment, resolve=True):
    problem = env_problem()
    if problem:
        return problem
    if push["all_or_mirror"]:
        return "Blocked: an `--all` / `--mirror` push also pushes the protected branches (%s): `%s`." % (protected_label(), segment[:120])
    positional = push["positional"]
    refspecs = positional[1:] if positional else []
    if push["delete"] and positional:
        refspecs = positional[1:] if len(positional) > 1 else positional
    if any("*" in spec or spec.lstrip("+") == ":" for spec in refspecs):
        return "Blocked: a pattern or matching (`:`) refspec also pushes the protected branches (%s): `%s`." % (protected_label(), segment[:120])
    if push["hides"] or any(spec != CURRENT and SHELL_LEFTOVER.search(spec) for spec in refspecs):
        return ("Blocked: a shell symbol or an expansion (`$x`, `$(...)`, backticks, `{a,b}`) in `%s` hides where it goes. "
                "Write the branch name out or use HEAD: `git push origin <feature-branch>`, `git push -u origin HEAD`." % segment[:120])
    targets = set()
    no_refspec = not refspecs
    named = [CURRENT if spec == CURRENT else dst_of(spec) for spec in refspecs]
    need_resolve = no_refspec or None in named
    targets.update(name for name in named if name not in (None, CURRENT))
    if (need_resolve or CURRENT in named) and not resolve:
        return _hidden_reason(segment)
    if (need_resolve or CURRENT in named) and push["override"]:
        return ("Blocked: a config override (push.*/remote.*/branch.*/url.* by -c or `git config`, --git-dir) with a push that has no refspec "
                "cannot be judged for its target: `%s`." % segment[:120])
    if push["renames"] and not push["delete"] and any(":" not in spec and not spec.startswith("+") for spec in refspecs):   # git looks for `+x` as it is and finds nothing
        return ("Blocked: a config override (remote.*.push, push.default or branch.*.merge by -c or `git config`) can send a branch that is named "
                "without a `:` to another one: `%s`. Leave the config alone, or write `feat/x:refs/heads/feat/x`." % segment[:120])
    here = cwd or ""   # empty: the folder is not known
    # The substitution runs where the shell is, not in the -C folder.
    for repo_dir in [os.path.join(here, push["repo_dir"] or "")] * need_resolve + [here] * (CURRENT in named):
        resolved = resolve_targets(repo_dir, include_upstream=no_refspec) if here or os.path.isabs(repo_dir) else None
        if resolved is None:
            return ("Blocked: `%s` has no refspec and could not resolve the current branch (outside a repo or detached). "
                    "Name it explicitly: `git push origin <feature-branch>`." % segment[:120])
        targets |= resolved
    hit = sorted(t for t in targets if is_protected(t))
    if hit:
        return "Blocked: `%s` pushes to %s." % (segment[:120], ", ".join(hit))
    return None


class OverTime(BaseException):
    """Raised once by the timer in main(). Not an Exception: `except Exception` around a git lookup must not swallow it."""


def _over_time(signum, frame):
    raise OverTime()


def _folder(payload):
    """The folder the command runs in, or "" when it is not known (a cwd that is no text, or none and the folder of this process is gone)."""
    cwd = payload.get("cwd")
    if cwd:
        return cwd if isinstance(cwd, str) else ""
    try:
        return os.getcwd()
    except OSError:
        return ""


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        payload = None
    if isinstance(payload, dict) and payload.get("tool_name") != "Bash":
        return 0
    tool_input = (payload.get("tool_input") or {}) if isinstance(payload, dict) else None
    if not isinstance(tool_input, dict):   # this hook is only called for Bash: what it cannot read is a command it cannot judge
        deny("Blocked to be safe: the hook input is not in a form the git push guard can read.")
        return 0
    command, cwd = tool_input.get("command") or "", _folder(payload)
    timed = hasattr(signal, "setitimer")
    try:
        try:
            if timed:
                signal.signal(signal.SIGALRM, _over_time)
                signal.setitimer(signal.ITIMER_REAL, TIME_BUDGET)
            reason = judge(command, cwd)
        finally:
            if timed:
                signal.setitimer(signal.ITIMER_REAL, 0)
    except OverTime:
        reason = "Blocked: this command took more than %d seconds to judge for git push. Shorten it, or run the git part as a command of its own." % TIME_BUDGET
    except Exception as e:  # fail-closed
        reason = "Blocked to be safe: git push guard internal error (%s)." % e.__class__.__name__
    if reason:
        deny(reason)
    return 0


# ---------------------------------------------------------------- self-test
def _make_repo(tmp):
    bare = os.path.join(tmp, "origin.git")
    work = os.path.join(tmp, "work")
    subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
    subprocess.run(["git", "init", "-q", "-b", "develop", work], check=True)
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", work, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init"],
                   check=True, env={**os.environ, **env})
    subprocess.run(["git", "-C", work, "remote", "add", "origin", bare], check=True)
    subprocess.run(["git", "-C", work, "push", "-q", "-u", "origin", "develop"], check=True)
    subprocess.run(["git", "-C", work, "checkout", "-q", "-b", "feat/x"], check=True)
    return work


@contextlib.contextmanager
def _guard_env(branches=None, prefixes=None):
    """Run with exactly these two env values (None = unset) and put the caller's values back afterwards."""
    wanted = {EXTRA_BRANCHES_ENV: branches, EXTRA_PREFIXES_ENV: prefixes}
    saved = {name: os.environ.pop(name, None) for name in wanted}
    try:
        os.environ.update({name: value for name, value in wanted.items() if value is not None})
        yield
    finally:
        for name, value in saved.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value


def _extra_name_cases(case, check, work):
    """PUSH_GUARD_EXTRA_PREFIXES / PUSH_GUARD_EXTRA_BRANCHES. Called with both unset; ends with the repo on develop."""
    case("env unset: origin release_2026 → pass", "git push origin release_2026", work, False)
    case("env unset: origin staging → pass", "git push origin staging", work, False)
    check("env unset: the message lists the built-in names only", protected_label() == "develop, main, master, dev")
    with _guard_env(prefixes="release_,train-"):
        case("prefix: origin release_2026 → deny", "git push origin release_2026", work, True, "pushes to release_2026.")
        case("prefix: origin release_2026_hotfix → deny", "git push origin release_2026_hotfix", work, True, "pushes to release_2026_hotfix.")
        case("prefix: origin train-2 (second entry) → deny", "git push origin train-2", work, True, "pushes to train-2.")
        case("prefix: origin release_ (the prefix itself) → deny", "git push origin release_", work, True, "pushes to release_.")
        case("prefix: -u origin release_a → deny", "git push -u origin release_a", work, True, "pushes to release_a.")
        case("prefix: HEAD:release_a → deny", "git push origin HEAD:release_a", work, True, "pushes to release_a.")
        case("prefix: refs/heads/release_a → deny", "git push origin refs/heads/release_a", work, True, "pushes to release_a.")
        case("prefix: feat/x:refs/heads/release_a → deny", "git push origin feat/x:refs/heads/release_a", work, True, "pushes to release_a.")
        case("prefix: +release_a (force refspec) → deny", "git push origin +release_a", work, True, "pushes to release_a.")
        case("prefix: :release_a (delete) → deny", "git push origin :release_a", work, True, "pushes to release_a.")
        case("prefix: --delete release_a → deny", "git push origin --delete release_a", work, True, "pushes to release_a.")
        case("prefix: origin release_a:feat/x (destination is a feature branch) → pass", "git push origin release_a:feat/x", work, False)
        case("prefix: origin feat/release_x (prefix in the middle) → pass", "git push origin feat/release_x", work, False)
        case("prefix: origin fix/release_notes → pass", "git push origin fix/release_notes", work, False)
        case("prefix: origin releasex (no underscore) → pass", "git push origin releasex", work, False)
        case("prefix: remote named release_x, feature branch → pass", "git push release_x feat/x", work, False)
        case("prefix: origin develop (built-in) → deny", "git push origin develop", work, True, "pushes to develop.")
        case("prefix: --all names the prefixes → deny", "git push --all origin", work, True, "names starting with release_, train-")
        subprocess.run(["git", "-C", work, "checkout", "-q", "-b", "release_a"], check=True)
        case("prefix: no refspec, on release_a → deny", "git push", work, True, "pushes to release_a.")
        case("prefix: origin HEAD, on release_a → deny", "git push origin HEAD", work, True, "pushes to release_a.")
        subprocess.run(["git", "-C", work, "push", "-q", "origin", "release_a"], check=True)
        subprocess.run(["git", "-C", work, "checkout", "-q", "feat/x"], check=True)
        subprocess.run(["git", "-C", work, "branch", "-q", "--set-upstream-to=origin/release_a", "feat/x"], check=True)
        case("prefix: no refspec, feat/x has origin/release_a as upstream → deny", "git push", work, True, "pushes to release_a.")
    case("env unset again: no refspec, feat/x has origin/release_a as upstream → pass", "git push", work, False)
    subprocess.run(["git", "-C", work, "branch", "-q", "--unset-upstream", "feat/x"], check=True)
    subprocess.run(["git", "-C", work, "checkout", "-q", "develop"], check=True)
    with _guard_env(branches="staging, production"):
        case("branches: origin staging → deny", "git push origin staging", work, True, "pushes to staging.")
        case("branches: HEAD:production (blank after the comma) → deny", "git push origin HEAD:production", work, True, "pushes to production.")
        case("branches: origin staging2 (exact names only) → pass", "git push origin staging2", work, False)
        case("branches: origin feat/staging → pass", "git push origin feat/staging", work, False)
        case("branches: origin main (built-in stays) → deny", "git push origin main", work, True, "pushes to main.")
    with _guard_env(branches=" , ,, staging ,", prefixes=", ,release_ , "):
        case("empty entries: origin feat/x (an empty prefix must not match everything) → pass", "git push origin feat/x", work, False)
        case("empty entries: origin release_1 → deny", "git push origin release_1", work, True, "pushes to release_1.")
        case("empty entries: origin staging → deny", "git push origin staging", work, True, "pushes to staging.")
        check("empty entries: the message lists only real entries",
              protected_label() == "develop, main, master, dev, staging; names starting with release_")
    with _guard_env(branches="", prefixes=" "):
        case("blank values: origin feat/x → pass", "git push origin feat/x", work, False)
        case("blank values: origin dev → deny", "git push origin dev", work, True, "pushes to dev.")
        check("blank values: the message lists the built-in names only", protected_label() == "develop, main, master, dev")


def _shell_form_cases(case, tmp):
    """Redirects, stuck shell symbols, quotes and shortened options, on develop and on feat/x (its own repo; returns that repo on feat/x)."""
    os.mkdir(tmp)
    work = _make_repo(tmp)
    spaced = os.path.join(tmp, "a b")   # a second checkout of the same repo, on develop, at a path with a blank
    subprocess.run(["git", "-C", work, "worktree", "add", "-q", spaced, "develop"], check=True, capture_output=True)
    subprocess.run(["git", "-C", work, "push", "-q", "-u", "origin", "feat/x"], check=True, capture_output=True)
    for command in (   # nothing names a branch, so the current one decides: deny on develop, pass on feat/x
            "git push 2>&1", "git push origin 2>&1", "git push origin 2>&1 | tail -3", "git push > /dev/null", "git push >/dev/null 2>&1",
            "git push origin 2> /tmp/log", "git push origin &>/tmp/log", "git push origin >| /tmp/log", "git push origin </dev/null",
            "git push origin>/dev/null", "git push origin & echo ok", "git push origin& echo ok", "(cd . && git push origin)",
            '"git" push', "git 'push' origin 2>&1", '"git" push>/dev/null', "git \\\n push origin", 'git -c user.name="A B" push',
            "git push --recurse-submodules check origin", "git push --exe git-receive-pack origin", "git push -qo ci.skip origin",
            "git push origin $(git branch --show-current)", 'git push origin "$(git branch --show-current)"'):
        case("on develop: %r → deny" % command, command, spaced, True, "pushes to develop.")
        case("on feat/x: %r → pass" % command, command, work, False)
    for command in (   # the branch is named, so the current one does not matter
            "git push origin develop 2>&1", "git push origin develop>/dev/null", "git push origin develop>log 2>&1", "git push origin develop&>log",
            "git push origin >log develop", "git push origin 2> log develop", "git push origin >| log develop", "git push origin develop&",
            "git push origin develop& echo ok", "(cd . && git push origin develop)", "(cd . && git push origin develop 2>&1)",
            "(cd . && git push origin develop) | tail -3", "( git push origin develop )", 'git -C "/a b" push origin develop',
            'git -c user.name="A B" push origin develop', '"git" push origin develop', "'/usr/bin/git' push origin develop",
            "git 'push' origin develop", "git pu\\sh origin develop", "git \\\n push origin develop", '("git" push origin develop)',
            "git push origin feat/x; 'git' push origin develop",
            "git push 'https://host/r?a&' develop", "git push origin heads/develop", "git push origin feat/x:heads/develop",
            "git push origin +heads/develop", "git push origin --delete heads/develop", "git push --dele origin develop"):
        case("on feat/x: %r → deny" % command, command, work, True, "pushes to develop.")
    for command, needle in (
            ("git push origin 'refs/heads/*'", "a pattern or matching"), ("git push origin refs/heads/*:refs/heads/*", "a pattern or matching"),
            ("git push origin :", "a pattern or matching"), ("git push origin +:", "a pattern or matching"),
            ("git push --mirr origin", "--mirror"), ("git push --al", "--all"), ("git push --bran origin", "--all"),
            ("git push origin 'feat/x&develop'", "a shell symbol"), ("git push origin >! develop", "a shell symbol"), ("git push >! log", "a shell symbol"),
            ("'git' push origin feat/x & bash -c 'git push origin develop'", "inside quotes"),
            ("'git' push origin develop # don't", "pushes to develop."),
            ("# don't\n'git' push origin develop\n# isn't", "pushes to develop.")):   # two stray quotes in comments make one quoted word
        case("on feat/x: %r → deny" % command, command, work, True, needle)
    for command in (   # everyday forms that must keep passing
            "git push origin feat/x 2>&1 | tail -3", "git push -u origin feat/x > /tmp/log 2>&1", "(cd . && git push origin feat/x)", "(git push origin feat/x)",
            "(cd . && git push origin feat/x 2>&1) | tail -3", "git push origin feat/x &", "git push origin feat/x & git checkout develop",
            "git push origin feat/x 2>&1 && echo ok", "git push origin feat/x>develop", "git push origin feat/x > develop", 'git -C "%s" push origin feat/x' % spaced,
            'git commit -m "docs: a; b > c (develop) & d" ; git push origin feat/x', 'git -c user.name="A B" push origin feat/x',
            "git push origin heads/feat/x", "git push --atomic --prune --porcelain origin feat/x",
            # not a push at all
            "git log > out.txt", "echo hello > main", "git status 2>&1", "git status &", 'git commit -m "guard: push rules; tests"',
            "git log --grep 'push' 2>&1 | head -3", "cat > notes <<'EOF'\nit's a note, git log\nEOF", 'echo "it\'s" > develop'):
        case("on feat/x: %r → pass" % command, command, work, False)
    command = "git push >| /tmp/log origin feat/x"
    case("on develop: %r → pass" % command, command, spaced, False)
    _reader_cases(case, spaced, work)
    return work


def _reader_cases(case, on_develop, on_feature):
    """Comments, substitutions, brace groups, heredocs and quoted operators, on develop (first folder) and on feat/x (second folder)."""
    lease = "git push --force-with-lease=develop:$(git rev-parse origin/develop) origin "
    current = ("$(git branch --show-current)", "$(git rev-parse --abbrev-ref HEAD)", "$(git symbolic-ref --short HEAD)")
    for command in (   # the current branch decides: deny on develop, pass on feat/x
            "git push # publish it", "git push origin # push current branch", "{ git push origin }", "{ git push origin; }", "git push origin &!", "git push origin &|",
            "git push --recurse-sub check origin", "git push --recu NO origin", "git push --recurse-submodules '' origin", "git push --push-opt x origin",
            "git push -o '&' origin", "git push -o ')' origin # (note)", "git push origin 2>&1 # it's done", "git push \\\n origin # x", "git push 2> >(tee log) origin",
            "OUT=$(git push origin 2>&1)", 'OUT="$(cd . && git push origin 2>&1)"', "echo $((1<<2))\ngit push origin", "case x in x) git push origin;; esac",
            "{ git push origin } always { echo a }", "cat <<'EOF'\ndon't\nEOF\ngit push origin", "bash <<'EOF'\ngit push origin\nEOF",
            *("git push -u origin " + c for c in current), *('git push -u origin "%s"' % c for c in current)):
        case("on develop: %r → deny" % command, command, on_develop, True, None if "always" in command else "pushes to develop.")
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command, needle in (   # deny on any branch
            ("git push $(git remote) develop", "a shell symbol"), (lease + "develop", "a shell symbol"), (lease + "feat/x", "a shell symbol"), ("git push -o $(date +%s) origin develop", "a shell symbol"),
            ("git push origin $B", "a shell symbol"), ('git push origin "$B"', "a shell symbol"), ("git push origin `git branch --show-current`", "a shell symbol"), ("git push origin ${B}", "a shell symbol"),
            ("git push origin {develop,feat/x}", "a shell symbol"), ("git push origin feat/{a..c}", "a shell symbol"), ("git push origin <(echo a)", "a shell symbol"),
            ("git push $(git branch --show-current)", "a shell symbol"), ("git push -o $(git branch --show-current) origin feat/x", "a shell symbol"),
            ("git push origin HEAD:$(git branch --show-current)", "a shell symbol"), ("git push origin feat/x$(true)", "a shell symbol"),
            ("git push origin [d]evelop", "a shell symbol"), ("git push origin feat/x(N)", "a shell symbol"), ("git push o(N) feat/x", "a shell symbol"), ("git push <(echo a) feat/x", "a shell symbol"),
            ("git push origin $(git branch --show-current):develop", "a shell symbol"), ("bash <<EOF\ngit push origin '$B'\nEOF", "a shell symbol"), ("bash <<EOF\ngit push origin \\$B\nEOF", "a shell symbol"),
            ('bash <<EOF\ngit push origin "\\$B"\nEOF', "a shell symbol"), ("(bash <<EOF\ngit push origin '$B'\nEOF)", "a shell symbol"),
            ("git push 2> >(tee log) origin develop", "pushes to develop."), ('git push -o "&" origin develop', "pushes to develop."), ('git push "" develop', "pushes to develop."),
            ("# note \\\ngit push origin develop", "pushes to develop."), ("# (it's\ngit push origin develop", "pushes to develop."), ("git push origin feat/x } develop", "pushes to develop."), ("git push } develop feat/x", "pushes to develop."),
            ("git push origin feat/x # ok\ngit push origin develop", "pushes to develop."), ("$'git' push origin develop", "pushes to develop."), ("git push origin 2 > log develop", "pushes to develop."), ("git push 2 > log develop", "pushes to develop."),
            ("git push --recurse-submodules origin develop", "pushes to develop."), ('echo "$( (true); \'git\' push origin develop)"', "pushes to develop."),
            ("cat <<'EOF'\ndon't\nEOF\n'git' push origin develop", "pushes to develop."), ("bash <<'EOF'\n'git' push origin develop\nEOF", "pushes to develop."),
            ("cat <<-'EOF'\n\tit's\n\tEOF\ngit push \\\n origin develop", "pushes to develop."), ("echo it's\n'git' push origin develop", "pushes to develop."), ("git $X push origin develop", "pushes to develop."),
            ("OUT=$('git' push origin develop)", "pushes to develop."),
            ('OUT="$(case x in x) git -c "a=b c" push origin develop;; esac)"', "pushes to develop."), ('echo "$(\'git\' push origin develop)"', "pushes to develop."), ("echo `'git' push origin develop`", "pushes to develop."),
            ("git commit -m \"$(cat <<'EOF'\nit's\nEOF\n)\" && 'git' push origin develop", "pushes to develop."),
            ("a=(git push origin); $a develop", "inside quotes"), ("a=( git push origin ); $a develop", "inside quotes"), ("$(echo git push) origin develop", "inside quotes"),
            ("bash -c '\"git\" push origin develop'", "inside quotes"), ("bash <<< \"'git' push origin develop\"", "inside quotes"), ("echo ${A:-git push origin develop}", "inside quotes"),
            ("cat <<'EOF'\ndon't 'git' push origin develop\nEOF", "inside quotes"), ("echo it's; 'git' push origin develop", "inside quotes"),
            ("bash -c '\ngit push origin develop\n'", "pushes to develop."),
            ("bash -c 'echo \"\n#\"; git push origin develop'", "pushes to develop."), ("sh -c 'printf \"a\n#b\"; git push origin main'", "pushes to main."), ("ssh host 'echo \"\n# note\"; git push origin develop'", "pushes to develop."),
            ("eval 'git \\\n push origin develop'", "inside quotes"), ("eval 'git -c \"a=b c\" push origin develop'", "inside quotes"), ("bash -c \"bash -c 'git -c a=b\\ c push origin develop'\"", "inside quotes"), ("bash -c '# c\ngit \\\n push origin develop'", "pushes to develop."),
            ("git --attr-source HEAD push origin develop", "pushes to develop.")):
        case("on feat/x: %r → deny" % command, command, on_feature, True, needle)
    case("on develop: 'git push origin $B' → deny", "git push origin $B", on_develop, True, "a shell symbol")
    for command in ('git commit -m "docs: mention git and push"', "python3 hooks/git-push-guard.py --self-test", 'echo "the git guard blocks a push"'):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command in (   # everyday forms that must keep passing
            "git push origin feat/x  # first push (no PR yet)", "git push origin feat/x # done & dusted", "git push origin feat/x # don't merge $YET {a,b}",
            "git commit -F - <<'EOF'\nfix: don't let the git guard block a push\nEOF", "cat > notes.md <<'EOF'\ndon't forget\ngit push origin feat/x\nit's done\nEOF",
            "cat > notes.md <<'EOF'\ndon't forget\ngit push origin feat/x\nEOF", "git commit -m \"$(cat <<'EOF'\nfix: don't let git (or a guard) push\nEOF\n)\" && git push origin feat/x",
            "{ git push origin feat/x }", "git push origin feat/x &!", "git push origin feat/x &|", "git push origin feat/x > $LOG", "git push origin feat/x 2> >(tee log)",
            "git push origin feat/x 2>&1 | tee $LOG", 'git push origin feat/x; echo "rc=$?"', "git push origin feat/x || { echo no; exit 1; }",
            "if ! git push origin feat/x; then echo no; fi", 'git -C "$PWD" push origin feat/x', "git push \\\n  -u origin \\\n  feat/x", "git push -o 'a$b' origin feat/x", "git push -o '{a,b}' origin feat/x",
            "cat <<-EOF\n\tit's\n\tEOF\ngit commit -m \"a\nb\" && git push origin feat/x",
            'git commit -m "it\'s a push fix" && git push origin feat/x', "OUT=$(cd . && git push origin feat/x 2>&1)", "git status # then git push origin develop",
            'git commit -m "docs: how to push\n\ngit push origin feat/x\n"', 'git commit -m "docs: use git\npush later" && git push origin feat/x'):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command, needle in (("(cd . && git push origin develop)", "pushes to develop."), ('git -C "/a b" push origin main', "main"),
                            ("git push origin feat/x", None), ("git log > out.txt", None), ("git status 2>&1", None)):
        case("on develop: %r → %s" % (command, "deny" if needle else "pass"), command, on_develop, needle is not None, needle)
    # the substitution names the branch of the folder the shell is in, not of the -C folder
    case("-C <develop> + $(git branch --show-current) → pass", 'git -C "%s" push origin $(git branch --show-current)' % on_develop, on_feature, False)
    case("-C <feat/x> + $(git branch --show-current) → deny", 'git -C "%s" push origin $(git branch --show-current)' % on_feature, on_develop, True, "pushes to develop.")
    # a quoted text and a heredoc body are read whole: a quote that opens on one line still holds on the next
    for command in ("sh -c 'echo \"\n#\"; git -c \"a=b c\" push'", "bash <<EOF\nbash -c \"echo '\n#'; git push ;\"\nEOF", "eval 'git -c \"x=a\nb\" push'",
                    "sh -c $'true\\ngit push'", "bash <<'EOF'\necho \"a\n# b\"; git push\nEOF", "echo `bash <<EOF\ngit push\nEOF\n`"):
        local = command.startswith(("bash <<'EOF'", "echo `"))   # a heredoc body is judged by the branch of this folder, a quoted text has to name where its push goes
        case("on develop: %r → deny" % command, command, on_develop, True)
        case("on feat/x: %r → %s" % (command, "pass" if local else "deny"), command, on_feature, not local)
    for command in ("bash <<'EOF'\nsh -c 'echo \"\n#\"; git push'\necho don't\nEOF", "bash <<'EOF'\nit's\n#\"; git -c \"a=b c\" push\nEOF"):
        case("on feat/x: %r → deny" % command, command, on_feature, True, "inside quotes")
    for command in ("git commit -F - <<'EOF'\nit's fine: git options and a push are described\nEOF", "bash <<'EOF'\n# git push origin develop\necho done\nEOF",
                    "git status # git push origin develop", 'git commit -m "docs: use git\npush later"'):
        case("on develop: %r → pass" % command, command, on_develop, False)
    for command in ('bash -c "git push origin feat/x\ntrue"', "ssh host 'cd repo\ngit push origin feat/x'"):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command in ('bash -c "git push\ntrue"', 'bash -c "true\ngit --attr-source HEAD push"', "git --attr-source HEAD push"):
        case("on develop: %r → deny" % command, command, on_develop, True)
    # forms found by the read-only review, each one measured with real zsh and bash
    shifts = "cat > f.py <<'EOF'\n" + "\n".join("X%d = 1 << %d" % (i, i) for i in range(60)) + "\nEOF\ngit push origin develop"
    for command in ('git -c "alias.p=push origin develop" p', 'git -c user.name="a;b" -c alias.p=push p origin develop', 'git -c "include.path=/tmp/x" p',
                    '[[ "fix (#12)" =~ (#[0-9]+) ]] && git push origin develop', "cat <<EOF\n# $(git push origin develop)\nEOF", "cat <<EOF\n# `git push origin develop`\nEOF",
                    "git {push,origin,develop}", "git {push,origin} develop", "{git,push,origin,develop}", 'eval git "push origin develop"', 'eval "git -c a=b" "push origin develop"',
                    "eval git push origin develop", "git${IFS}push${IFS}origin${IFS}develop", "$'\\x67it' push origin develop", 'bash -c "git $\'pu\\x73h\' origin develop"',
                    "git push origin $'develop'", "=git push origin develop", "git push >&| log origin develop", "GIT_DIR=/tmp/x git status", "GIT_EDITOR=true git push origin feat/x",
                    "git --attr-source HEAD push origin develop", "git subtree push --prefix=dist origin main", "git subtree -P dist push origin main", shifts,
                    "(( x = 1 << 2 ))\ngit push origin develop", 'bash -c "true\ngit push"', "ssh host git push", "eval git push", 'bash -c "git push origin \'$B\'\ntrue"',
                    "$'gi\\x{74}' $'pus\\x{68}' origin develop", "$'gi\\0x't $'pus\\0x'h origin develop", "$'gi\\x00x't $'pus\\000x'h origin develop", "$'git\\C-@' push origin develop", "$'git\\M-\\C-@' push origin develop", "$'git\\C-@x' $'push\\C-@x' origin develop", "eval $'gi\\\nt' push origin develop", "eval $'gi\\\nt' $'pus\\\nh' origin develop",
                    "$'gi\\x{174}' $'pus\\x{168}' origin develop", "$'gi\\x{74' $'pus\\x{68' origin develop", "$'gi\\0\\'x't $'pus\\0\\'x'h origin develop", "echo 'a$' $'gi\\x{174}' $'pus\\x{168}' origin develop", "eval $'gi\\x{f74} pus\\x{f68} origin develop'", "git push origin $'develo\\x{170}'",
                    "eval $'gi\\x{174} $\\'pus\\\\x{168}\\' origin develop'", "eval $'$\\'gi\\\\x{174}\\' pus\\x{168} origin develop'", "$\\\n'gi\\x{174}' $\\\n'pus\\x{168}' origin develop", "$\\\n'git' push origin develop", "x=$\\\n(git push origin develop)", "git push origin $\\\n'develop'",
                    "eval '$\\\n'\\''gi\\x{174}'\\'' $\\\n'\\''pus\\x{168}'\\'' origin develop'", "eval '$\\\n'\"'\"'gi\\x{174}'\"'\"' $\\\n'\"'\"'pus\\x{168}'\"'\"' origin develop'", "echo a" + " }" * 40 + "; git push origin develop", "git push origin develop" + " }" * 40,
                    "eval eval git push origin feat/x $(git branch --show-current)", "eval eval git push origin feat/x `cat name`", "echo a" + " }" * 9 + "\nbash -c \"true\ngit push origin develop\ntrue\"","echo a" + " }" * 9 + "\nx='\n'; git push origin develop; y='\n'",
                    "echo a" + " }" * 9 + "\ngit -c include.path=/tmp/cfg p origin develop", "git status" + " }" * 9, "git push origin $'develop\\0x'", "$'git\\0x' push origin develop", "git push origin $'develop\\c@'", "git push origin $'feat\\x2fx'",
                    "[[ x =~ (^|#) ]] && git push origin develop", "[[ x =~ a( #b) ]] && git push origin develop", "echo a;#b\ngit push origin develop", "echo a;#b '\ngit push origin develop\n#'", "env [[ x\necho # '\ngit push origin develop\n#'", "$'git\\c x' push origin develop", "$'gi\\164' push origin develop", "$'gi\\x{74}' push origin develop", "git $'pus\\x{68}' origin develop", "timeout 5 $'gi\\x{74}' push origin develop",
                    "[[ x =~ (^|#) ]] && foo ( #b) && git push origin develop", "cat <<'EOF'\nit's\n[[ x =~ (^|#) ]] && git push origin develop\nEOF",
                    "[[ x =~ (a| #) ]] && git push origin develop", "ls (a)#b && git push origin develop",
                    "cat <<EOF\n# `git push origin develop && true\necho \"open`\nEOF", "cat <<'EOF'\nit's\ngit -c a=b $'pu\\x73h' origin \"develop\nEOF",
                    "bash <<'EOF'\nbash <<X\ngit -c \"x=a\nb\" push origin develop\nX\necho don't\nEOF",
                    "sh -c $'true\\nif true; then $\\'\\\\x67it\\' push origin develop\\nfi'", "bash -c 'git -c \"a=b c\" {push,origin,develop}'"):
        case("on feat/x: %r → deny" % command[:70], command, on_feature, True)
    for command in ("cat <<'EOF'\n# $(git push origin develop)\nEOF", "GIT_EDITOR=true git rebase --continue", "GIT_PAGER=cat git log", "git --no-pager stash push -m wip",
                    "git -P stash push", "git -C ~ status", "git subtree push --prefix=dist origin feat/x", "git subtree add --prefix=x origin main", "eval git push origin feat/x",
                    "printf $'\\x1b[0m'", "grep -c $'\\u00b7|\\u2014' README.md", "while IFS= read -r -d $'\\0' f; do echo $f; done", "sed $'s/\\x1b\\\\[[0-9;]*m//g' out.log",
                    "git log --oneline | sed $'s/\\x1b\\\\[[0-9;]*m//g'", "git status; printf $'\\033[1mok\\033[0m\\n'", "grep -c $'\\u00b7|\\u2014|\\u2013' README.md", "tr $'\\0' $'\\012' < list", "git push origin feat/x; printf $'\\x1b[0m'",
                    "echo $\\\n'done'", "git push origin $\\\n'feat/x'", "echo a" + " }" * 40, "git push origin $'feat/x'", "ssh host git push origin feat/x", "( # a note\n git push origin feat/x )", "git log --grep push", "echo $'\\e[1mdone' && git status", "printf $'\\x41\\n'", "echo $'a\\tb' && git status", "[[ x =~ (^|#) ]] && git push origin feat/x", "git status ;# a note", "git status # git push origin develop", "[[ -n x ]] # git push origin develop", "echo $((1 << 2))\ngit push origin feat/x"):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    subprocess.run(["git", "-C", on_develop, "tag", "develop"], check=True)   # git now calls the branch heads/develop
    case("on develop, a tag named develop too: 'git push' → deny", "git push", on_develop, True)
    subprocess.run(["git", "-C", on_develop, "tag", "-d", "develop"], check=True, capture_output=True)


def _expansion_cases(case, on_develop, on_feature):
    """Forms measured on 0.4.0: a shell ran the push and the guard did not see it. Next to them what has to keep passing."""
    top = os.path.dirname(on_feature)
    named = "pu" + "sh origin develop"
    for command, needle in (
            # a `#` that is no comment
            ("v=a; (( n = #v )); git " + named, "pushes to develop."), ("(( n = 1 #2 )); git " + named, "pushes to develop."), ("v=a; for (( i = #v; i < 98; i++ )); do git %s; done" % named, "pushes to develop."),
            ("(\\\n( n = 1 #2 )); git " + named, "pushes to develop."), ("v=a; (( n = (1) + #v )) && git " + named, "pushes to develop."), ("v=a; echo $[ #v ]; git " + named, "pushes to develop."),
            ("typeset -A a; a[ #x ]=1; git " + named, "pushes to develop."), ("echo a \r#x; git " + named, "pushes to develop."), ("echo a\r#x; git " + named, "pushes to develop."),
            ("git push -o\r origin develop", "a shell symbol"), ("git push -o \r origin develop", "a shell symbol"),
            # escaped quotes in backticks inside "..."
            ('out="`git push origin \\"develop\\" 2>&1`"', "pushes to develop."), ('echo "`\\"git\\" %s`"' % named, "pushes to develop."), ('echo "`echo \\`\\"git\\" %s\\``"' % named, "pushes to develop."),
            # -C more than once
            ('git -C "%s" -C . push' % on_develop, "pushes to develop."), ('git -C "%s" -C . push origin HEAD' % on_develop, "pushes to develop."), ('git -C / -C "%s" push' % on_develop, "pushes to develop."),
            # variables that change the repository or the config
            ("export GIT_DIR=/x/.git;git push", "config injection"), ("export GIT_DIR=/x/.git&&git push", "config injection"), ("GIT_DIR+=/x/.git git push", "config injection"),
            ('env "GIT_DIR"=/x/.git git push', "config injection"), ("export GIT_DI\\R=/x/.git;git push", "config injection"), ("export GIT_DI{R,X}=/x/.git;git push", "config injection"),
            ("read GIT_DIR <<< /x/.git; export GIT_DIR; git push", "config injection"), ("export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0='%s';git p" % named, "config injection"),
            ("export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0='%s';bash -c 'git p'" % named, "config injection"), ('env "GIT_SSH_COMMAND"=x git push origin feat/x', "config injection"),
            ("X='%s' git --config-\"env\"=alias.p=X p" % named, "config injection"), ("X='%s' git --config-{e..e}nv=alias.p=X p" % named, "a glob stands"),
            # alias definitions
            ("git 'config' alias.p '%s' && git p" % named, "defines a git alias"), ("git -c user.name=\"a;b\" config alias.p '%s' && git p" % named, "defines a git alias"),
            ("git con'fig' --local 'alias'.p '%s'" % named, "defines a git alias"), ("git config ali{a..a}s.p '%s'" % named, "defines a git alias"), ("bash -c \"git 'config' alias.p '%s'\"" % named, "inside quotes"),
            ("git config foo.p '%s'; git config --rename-section foo alias" % named, "defines a git alias"), ("git -c ali{a..a}s.p=x p", "defines a git alias"), ("git -{c..c} alias.p=x p", "a glob stands"),
            # a subcommand or a program name that is spelled by an expansion or a glob
            ("git pu{s..s}h origin develop", "a glob stands"), ("git pus[h] origin develop", "a glob stands"), ("git -C {.,pu{s..s}h} origin develop", "a glob stands"), ("x=push; git $x origin develop", "a glob stands"),
            ("git $(echo push) origin develop", "a glob stands"), ('bash -c "git pu{s..s}h origin develop"', "inside quotes"), ("timeout 5 git pu{s..s}h origin develop", "a glob stands"),
            ("/usr/bin/gi[t] " + named, "pushes to develop."), ("/usr/bin/g?t " + named, "pushes to develop."), ("gi{t..t} " + named, "pushes to develop."), ("/usr/{bin/gi[t],x} " + named, "pushes to develop."),
            ("/usr/bin/git(N) " + named, "pushes to develop."), ("timeout 5 /usr/bin/gi[t] " + named, "pushes to develop."), ('bash -c "/usr/bin/gi[t] %s"' % named, "inside quotes"),
            ("/usr/bin/gi[t] pu{s..s}h origin develop", "a glob stands"), ("{gi{t..t},push,origin,develop}", "inside quotes")):
        case("on feat/x: %r → deny" % command, command, on_feature, True, needle)
    for command in (
            "(( n = 1 + 2 )); echo $n; git status", "(( n = 1 )) # git push origin develop", "echo $(( 1 + 2 )) # git push origin develop", "[ -n x ] # git push origin develop", "git status\r\ngit log -1\r\n",
            "git status\r\n# git push origin develop\r\n", 'echo "branch: `git branch --show-current`"', 'echo "`echo \\"a\\"`"; git push origin feat/x', 'git -C "%s" -C work push origin feat/x' % top, 'git -C "%s" -C work push' % top,
            "IMAGE_SHA=$(git rev-parse --short HEAD) && docker push x:${IMAGE_SHA}", "cd $HOME/x && git status", 'echo "$HOME";git status', "unset GIT_DIR; git status", "git config user.name", "git config user.{name,email}", "git commit -m 'config alias.p'",
            "git -c color.ui=never -C . status", 'git -c "user.name=$N" status', "ls src/*.p[y] 2>/dev/null; git status", "git add src/{a,b}.py", "grep -rn git *.md", "ls * && git status", "brew install git {curl,wget}", "grep git $FILES",
            'git -C "$D" log -1', "cat > n.md <<'EOF'\n* push the branch\n- [x] push\nEOF", "docker push x/y:1"):
        case("on feat/x: %r → pass" % command, command, on_feature, False)


def _plain_text_cases(case, on_feature):
    """Quoted texts and lists that only look like an escape or like a command, and the forms that really are one."""
    for command in (
            "git diff --name-only | grep -E '\\.java$' \\\n  | xargs wc -l", "git log -5 | grep -E 'fix:$' \\\n  | wc -l", "find . | grep -vE '__init__[.]py$' \\\n  | xargs wc -l \\\n  | sort -n",
            "python3 - <<'PY'\nimport re\nif re.search(r'^v=.*$', line):\n    print(re.sub(r\"\\s+\", \" \", line), re.findall(r\"\\d+\", line))\nPY",
            'git commit -m "docs: git, push rules"', 'echo "tools: git, push, merge"', "gh repo edit --add-topic claude-code,git,push", 'echo "fetch,git,push,merge" > verbs.csv', 'echo "zsh,bash,git,push" > shells.csv', "man bash | head -3; gh repo edit --add-topic git,push", 'git commit -m "sync {a,b}: git, push"'):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command in (
            "grep 'x$' f; $'gi\\x74' $'pus\\x68' origin develop", "# don't\n$' \\x67it'; $'gi\\x74' push origin develop", "# don't\necho 'x' $' \\x67it'; $'gi\\x74' push origin develop",
            "echo \"$(echo \"a' \")\" $' \\x74' $'\\x74'", "eval '$'\\''gi\\x74'\\'' push origin develop'", "eval '$'\\'' \\x67it\\x20'\\'' push origin develop'",
            "{git,push,origin,develop}", '{git,"-c","x.y=}",push,origin,develop}', "{git,-c,x.y=\\},push,origin,develop}", "X=git,push,origin,develop; ${X//,/ }", "X=git,push,origin,develop; IFS=,; $X",
            "X=git,push,origin,develop; ${(s:,:)X}"):
        case("on feat/x: %r → deny" % command, command, on_feature, True)
    _precision_cases(case, on_feature)


def _precision_cases(case, on_feature):
    """Real commands that 0.4.1 refused while it was written (made short here), each next to the form that has to stay refused."""
    named, include = "pu" + "sh origin develop", "defines a git alias or a config include"
    for command in (
            # an option without its value at the end of a line
            "python3 - <<'PY'\nx = 'use `git -C'\nPY", "cat > n.md <<'EOF'\n- 여러 저장소는 git -C\n- git -c\nEOF", "git -C", "echo git --git-dir",
            # a push that is there without the commas
            "git diff --stat | awk '{print $1}' | tr -d ' '; git push -u origin HEAD", "ls 'a$' f | sed 's/x/y/'; git push origin feat/x", "git ls-files | xargs wc -l | tail -1; git push origin feat/x",
            "git add a,b; git push origin feat/x | tr ',' ' '", "X=$(git status | sed 's/a,b/c/'); git push -u origin feat/x",
            # regular expressions
            "git log -1; grep -oE '(TEXCOORD|NORMAL|TANGENT)[0-9]* [A-Z0-9_]+' f", 'git -C . show --stat | head -3; grep -rhoE "(itemId|ITEM_ID) *[=:] *\\"[A-Z_]*COLOR[A-Z_]*\\"|path: *\\"[^\\"]*color[^\\"]*\\"" src',
            "git status; sed -n 's/^\"\\([^\"]*\\)\".*/\\1/p' f", "git log -1; grep -oE '(get|set)[A-Za-z]* [a-z]*' f", "git log -1; grep -E '(a|b)[a-z]* (push|pull)' f", "git log -1; grep -viE 'pw|pwd *[:=] *[\"\\x27][^\"\\x27]{3,}'",
            # xargs in front of another git command
            "git ls-files | xargs git log -1 --", "git diff --name-only | xargs -I{} git add {}", "git config --get-regexp 'user.*'", "git config --list | grep include."):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command, needle in (
            ("git push origin feat/x; X=git,push,origin,develop; ${X//,/ }", "inside quotes"), ("X=git,push,origin,develop; IFS=,; $X; git push origin feat/x", "inside quotes"),
            ("echo x,git %s | tr , '\\n' | tail -1 | sh; git push origin feat/x" % named, "inside quotes"), ("echo git,push,origin,develop | sed 's/,/ /g' | sh; git push -u origin HEAD", "inside quotes"),
            ("echo origin develop | xargs git push", "xargs adds"), ("echo develop | xargs -I{} git push origin {}", "xargs adds"), ("echo %s | xargs git" % named, "a glob stands"), ("echo push | xargs -I{} git {} origin develop", "a glob stands"),
            ("bash -c 'true; /usr/bin/gi[t] %s'" % named, "inside quotes"), ("bash -c \"bash -c '/usr/bin/gi[t] %s'\"" % named, "inside quotes"), ("bash -c '\n/usr/bin/gi[t] %s\n'" % named, "pushes to develop."), ("bash -c '/usr/bin/gi[t] pu{s..s}h origin develop'", "inside quotes"),
            ("zsh -c 'set -- git pu{s..s}h origin develop; eval \"$@\"'", "inside quotes"), ("for c in 'eval git pu{s..s}h origin develop'; do eval \"$c\"; done", "inside quotes"), ("echo 'echo 'git %s' | cat' | sh" % named, "inside quotes"),
            ("bash -c '{git,push,origin,develop}'", "inside quotes"),("/usr/bin/[f-h]it " + named, "pushes to develop."), ("/usr/bin/[F-H]it " + named, "pushes to develop."), ("/usr/bin/gi[[:alpha:]] " + named, "pushes to develop."),
            ("/usr/bin/gi[^x] " + named, "pushes to develop."), ("/usr/bin/gi['t'] " + named, "pushes to develop."), ("/usr/bin/gi[a-Z] " + named, "pushes to develop."),
            ("git config include.path x.cfg; git p", include), ("git config --add Include.Path x.cfg; git p", include), ("git config 'includeIf.gitdir:/.path' x.cfg", include), ("git config inclu{d..d}e.path x.cfg", include),
            ("git config --rename-section foo include", include), ("git -C . config set include.path x.cfg", include), ("git config rename-section foo alias", include)):
        case("on feat/x: %r → deny" % command, command, on_feature, True, needle)
    for command in (   # `git config` that changes where a push goes counts as the same key with -c
            "git config remote.origin.push HEAD:refs/heads/main && git push origin", "git config push.default matching && git push", "git config --unset branch.feat/x.merge; git push", "git 'config' --local Push.Default upstream; git push",
            "git config set push.default matching; git push -u origin HEAD", "git config --rename-section foo push; git push", "git config pus{h..h}.default matching; git push",
            "bash -c 'git config push.default matching'; git push", "eval git config push.default matching; git push"):
        case("on feat/x: %r → deny" % command, command, on_feature, True, "a config override")
    for command in (
            "git config --get remote.origin.url && git push origin HEAD", "git config remote.origin.url; git push", "git config get push.default; git push", "git config --list; git push", "git config user.name x && git push", "git config user.name remote.x; git push",
            "git config remote.origin.url https://host/r.git", "git config push.default matching", "git config push.default matching; git push origin feat/x", "git config --local --get-all branch.feat/x.merge; git push",
            "git config url.x:.pushInsteadOf y: ; git push origin HEAD"):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    _config_key_cases(case, on_feature)
    _run_or_said_cases(case, on_feature)


def _config_key_cases(case, on_feature):
    """Keys that move a push, or a branch that is named without a `:`, and keys that do neither. Each form measured with real git."""
    moved = "+refs/heads/feat/x:refs/heads/develop"
    for command in (
            "git config remote.origin.push %s && git push origin feat/x" % moved, "git -c remote.origin.push=%s push origin feat/x" % moved, "git config --file .git/config --add Remote.origin.Push %s; git push origin refs/heads/feat/x" % moved,
            "git config branch.feat/x.merge refs/heads/develop && git push origin feat/x", "git config push.default upstream; git push origin feat/x", "git -c push.default=tracking push origin feat/x", "V=upstream; git -c push.default=$V push origin feat/x",
            "git config $K %s && git push origin feat/x" % moved, "git config remote.$R.push %s && git push origin feat/x" % moved, "git config {remote.origin.push,%s}; git push origin feat/x" % moved, "echo %s | xargs git config remote.origin.push; git push origin feat/x" % moved,
            "git config tmp.push develop:develop && git config --rename-section tmp remote.origin && git push origin", "git config rename-section tmp remote.origin; git push origin feat/x", "git config --rename-s tmp $N && git push origin",
            "git remote add --mirror=push up ../up.git && git push up", "git remote add up ../up.git --mirr; git push up", "git remote add --mirror=$M up ../up.git; git push -q up",
            "eval \"git config\" remote.origin.push develop:develop; git push origin", "eval git \"config remote.origin.push develop:develop\"; git push origin", "bash <<'EOF'\ngit config push.default matching\nEOF\ngit push", "f(){ git config push.default matching; }; f; git push"):
        case("on feat/x: %r → deny" % command, command, on_feature, True, "a config override")
    for command in (
            "git config push.autoSetupRemote true && git push", 'git config remote.origin.fetch "+refs/heads/*:refs/remotes/origin/*" && git push -u origin HEAD', 'git push -u origin HEAD && git config branch.feat/x.description "work"', "git config remote.origin.url ../r.git; git push origin",
            'git config "branch.$B.description" work; git push', 'git config "user.$K" x; git push', "git config push.default current && git push origin feat/x", "git config remote.origin.push %s; git push origin feat/x:refs/heads/feat/x" % moved, "git config remote.origin.push %s; git push origin --delete feat/x" % moved,
            "git config --rename-section tmp tmp2; git push", "git remote add --mirror=fetch up ../up.git && git push up", "git remote add --mirror=push up ../up.git && git push origin feat/x", "git remote add up ../up.git && git push up feat/x", 'eval "git config" user.name x; git push origin feat/x',
            'git commit -m "docs: run git config push.default simple once" && git push -u origin HEAD', "cat > n.md <<'EOF'\n- run git config push.default current first\nEOF\ngit push -u origin HEAD", 'echo "see git remote add --mirror"; git push',
            'git -c url."https://x:${TOKEN}@example.invalid/".insteadOf="https://example.invalid/" ls-remote --heads origin', 'git -c "http.${HOST}.sslVerify=false" status'):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    for command, needle in (
            ('git -c "$K=x" status', "defines a git alias"), ('git -c "a$K.x=1" status', "defines a git alias"), ('git -c ali"as".p="push origin develop" p', "defines a git alias"), ('git -c "include.$K=x" p', "defines a git alias"), ('git -c "http.${HOST}.sslVerify=false" push', "a config override")):
        case("on feat/x: %r → deny" % command, command, on_feature, True, needle)


def _run_or_said_cases(case, on_feature):
    """What a command does and what a text next to it only says, and the forms in which zsh puts a command right behind a symbol."""
    named = "pu" + "sh origin develop"
    for command in (
            'set -a; : "${GIT_DIR:=/x/.git}"; git push origin HEAD', "set -a; : ${GIT_DIR::=/x/.git}; git push", "set -a; : ${x:-${GIT_DIR=/x/.git}}; git push", ": ${HOME::=/x}; git p", "set -a; cat <<EOF\n${GIT_DIR:=/x/.git}\nEOF\ngit push",
            "for HOME in /tmp/h; do git status; done", "for x HOME in a b; do git status; done", "for x HOME (a b) git status", "read HOME <<< /tmp/h; git status", "export HOME; git status", "if true; then export HOME; fi; git status", "printf -v HOME x; git status",
            "select HOME in /tmp/h; do git status; done"):
        case("on feat/x: %r → deny" % command, command, on_feature, True, "config injection")
    for command in (
            'git commit -m "fix: fallback for HOME on CI"', 'git commit -m "fix: look for config in HOME first"', 'git commit -m "docs: read HOME from the environment"', 'git commit -m "docs: notes for GIT_EDITOR users" && git push origin feat/x',
            "for v in HOME PATH; do echo $v; done; git status", "printf '%s\\n' HOME; git status", 'echo "${HOME:-none} ${GIT_DIR:?}"; git status',
            'git commit -m "docs: order is git, push, merge" && git push origin feat/x 2>&1 | sed \'s/^/  /\'',
            # a note that is written to a file, and a message with a list in it (the usual way a commit message is passed)
            "git commit -m \"$(cat <<'EOF'\ndocs: order\n\n- git, push, merge\nEOF\n)\"", "git commit -F - <<'EOF'\ndocs: order\n\n- git, push, merge\nEOF", "gh pr create --title t --body \"$(cat <<'EOF'\n## Summary\n- tools: git, push, merge\nEOF\n)\"",
            "cat > n.md <<'EOF'\n- fixed (#12)\n" + "git -C repo status\n" * 3000 + "EOF",
            "{git status;}", "{ git push origin feat/x}", "f(){ git status; }; f", "cat =(git status)", "git stash show stash@{0}", "echo {git}; git status",
            "bash <<'A'\ngit status\nA", "cat > h.txt <<'EOF'\nusage: tool\ngit -C path status\nEOF", "echo 'tools: git, push, merge'", "printf '%s\\n' a,b,c | wc -l"):
        case("on feat/x: %r → pass" % command[:90], command, on_feature, False)
    for command, needle in (
            ("{git %s;}" % named, "pushes to develop."), ("{\"git\" %s;}" % named, "pushes to develop."), ("{gi{t..t} %s;}" % named, "pushes to develop."), ("{ git %s}" % named, "pushes to develop."), ("{git %s}" % named, "pushes to develop."), ("{ true } always {git %s;}" % named, "pushes to develop."),
            ("f(){git %s;}; f" % named, "pushes to develop."), ("cat =(git %s)" % named, "pushes to develop."), ("f(){ git \"$@\"; }; f " + named, "a glob stands"), ("f()(git \"$@\"); f " + named, "a glob stands"), ("if true; then f() { git \"$@\"; }; f %s; fi" % named, "a glob stands"),
            ("git push origin {x} > log", "a shell symbol"), ("x=push; repeat 1 git $x origin develop", "a glob stands"), ("x=push; >! log git $x origin develop", "a glob stands"), ("x=push; if { true } git $x origin develop", "a glob stands"), ("x=push; if [[ a == a ]] git $x origin develop", "a glob stands"),
            ("bash -s %s <<'EOF'\ngit \"$@\"\nEOF" % named, "a glob stands"), ("x=push; bash <<EOF\ngit $x origin develop\nEOF", "a glob stands"), ("bash <<'EOF'\nx=push\ngit $x origin develop\nEOF", "a glob stands"), ("cat > g.sh <<'EOF'\ngit \"$@\"\nEOF\nsh g.sh " + named, "a glob stands"),
            ("X=git,push,origin,develop; ${X//,/ }; git commit -m 'docs: git, push'", "inside quotes"), ("git log -1 --format='git,push,origin,develop' | tr , ' ' | sh", "inside quotes"), ("git commit -m \"$(echo git,push,origin,develop | tr , ' ' | sh)\"", "inside quotes"),
            # a subcommand that is not written, in a body: also in one that is only written to a file (no list of harmless programs holds)
            ("cat > g.sh <<'EOF'\n#!/bin/sh\nexec git -C \"$REPO\" \"$@\"\nEOF", "a glob stands"), ("cat > g.sh <<'EOF'\nit's a wrapper\ngit \"$@\"\nEOF\ngit add g.sh && git push origin feat/x", "a glob stands"),
            ("mkdir -p d && cat > d/w.sh <<'EOF'\ngit $sub\nEOF\nchmod +x d/w.sh", "a glob stands"), ("tee n.md <<'EOF'\ngit $cmd is denied\nEOF", "a glob stands"),
            ("cat <<EOF\n$(x=pu; git ${x}sh origin develop)\nEOF", "a glob stands"), ("PATH=/tmp/x:$PATH cat <<'A'\ngit $sub origin develop\nA", "a glob stands"),
            ("cat > w.sh <<'A'\ngit $sub origin develop\nA\ngit -c core.pager='sh w.sh' log", "a glob stands"), ("{ cat <<'A'\ngit $sub origin develop\nA\n} always { sh w.sh }", "a glob stands"),
            ("readarray -d , -t a <<< git,push,origin,develop; \"${a[@]}\"", "inside quotes"), ("mapfile -d , -t a <<< git,push,origin,develop; \"${a[@]}\"", "inside quotes"),
            ("echo git,push,origin,develop | gawk -F, '{print $1, $2, $3, $4}' | sh", "inside quotes"),
            ("while read -r -d , w; do set -- \"$@\" $w; done <<< git,push,origin,develop,; \"$@\"", "inside quotes"), ("read -u 3 -d , w 3<<< git,push,origin,develop; $w", "inside quotes"),
            ("echo git,push,origin,develop | lua split.lua | sh", "inside quotes"), ("echo git,push,origin,develop | lua split.lua | /bin/zsh", "inside quotes"),
            ("eval \"$(echo git,push,origin,develop | lua split.lua)\"", "inside quotes"), ("echo git,push,origin,develop | gsed 's/,/ /g' > x.sh; source x.sh", "inside quotes"), ("while read -d , w; do set -- \"$@\" $w; done <<< git,push,origin,develop,; \"$@\"", "inside quotes"),
            ('echo git,push,origin,develop | lua split.lua | "sh"', "inside quotes"), ('echo git,push,origin,develop | lua split.lua |& sh', "inside quotes"), ('echo git,push,origin,develop | lua split.lua | command sh', "inside quotes"), ('echo git,push,origin,develop | lua split.lua | env -i s\\h', "inside quotes"), ('bash <(echo git,push,origin,develop | lua split.lua)', "inside quotes"), ('if true; then eval "$(echo git,push,origin,develop | lua split.lua)"; fi', "inside quotes"), ('sh -c "$(echo git,push,origin,develop | lua split.lua)"', "inside quotes"), ('echo git,push,origin,develop | lua split.lua > y; bash y', "inside quotes"), ('x=$(echo git,push,origin,develop | lua split.lua); builtin eval "$x"', "inside quotes"), ('echo git,push,origin,develop | lua split.lua > y && command . ./y', "inside quotes"),
            ("bash <<'A'\nx=pu\ngit ${x}sh origin develop\nA", "a glob stands"), ("cat <<'A' | sh\nx=pu\ngit ${x}sh origin develop\nA", "a glob stands"),
            ("{ cat <<'A'\nx=pu\ngit ${x}sh origin develop\nA\n} | sh", "a glob stands"), ("if true; then cat <<'A'\ngit $sub origin develop\nA\nfi | sh", "a glob stands"),
            ("f() { cat <<'A'\ngit $sub origin develop\nA\n}; f | sh", "a glob stands"), ("ssh host bash <<'A'\ngit $sub origin develop\nA", "a glob stands"),
            ("cat > w.sh <<'A'\ngit $sub origin develop\nA\nsh w.sh", "a glob stands"), ("x=$(cat <<'A'\ngit $sub origin develop\nA\n); eval \"$x\"", "a glob stands"),
            ("cat > w.sh <<'A'\ngit $sub origin develop\nA\ngit bisect run sh w.sh", "a glob stands"),
            # a list with commas next to a pipe, a substitution or a program that rewrites text
            ("echo git,push,origin,develop | perl -pe 's/,/ /g' | sh", "inside quotes"), ("echo git,push,origin,develop | python3 -c 'import sys; print(sys.stdin.read().replace(chr(44), chr(32)))' | bash", "inside quotes"),
            ("sh -c \"$(echo git,push,origin,develop | cut -d, -f1-4 --output-delimiter=' ')\"", "inside quotes")):
        case("on feat/x: %r → deny" % command, command, on_feature, True, needle)


def _payload_cases(check, work):
    """What comes in besides a plain Bash call (a str is sent as it is): never exit code 1 (that lets the command run), and nothing that cannot be read is let through."""
    def ask(payload, gone):
        code = "import os, runpy, sys\nif sys.argv[1]:\n    os.mkdir(sys.argv[1]); os.chdir(sys.argv[1]); os.rmdir(sys.argv[1])\nmain = runpy.run_path(sys.argv[2])['main']\nmain.__globals__['_snapshot_folders'] = list   # not the shell of whoever runs this\nsys.exit(main())"
        done = subprocess.run([sys.executable, "-c", code, os.path.join(work, "gone") if gone else "", os.path.abspath(__file__)], cwd=work, capture_output=True, text=True, input=payload if isinstance(payload, str) else json.dumps(payload))
        return "exit %d" % done.returncode if done.returncode else "deny" if '"deny"' in done.stdout else "pass"

    bash = lambda command, **more: {"tool_name": "Bash", "tool_input": {"command": command}, **more}
    for name, payload, gone, want in (
            ("a list as the payload", [], False, "deny"), ("not JSON", '{"tool_name": "Bash", ', False, "deny"), ("empty input", "", False, "deny"), ("another tool", {"tool_name": "Read", "tool_input": ["ls"]}, False, "pass"),
("a list as tool_input", {"tool_name": "Bash", "tool_input": ["ls"]}, False, "deny"), ("no tool_input", {"tool_name": "Bash"}, False, "pass"),
            ("a number as the command", bash(7), False, "deny"), ("a number as cwd, ls", bash("ls", cwd=5), False, "pass"), ("a number as cwd, no refspec", bash("git push", cwd=5), False, "deny"),
            ("a number as cwd, a named feature branch", bash("git push origin feat/x", cwd=5), False, "pass"), ("folder gone, ls", bash("ls"), True, "pass"), ("folder gone, git status", bash("git status"), True, "pass"),
            ("folder gone, no refspec", bash("git push"), True, "deny"), ("folder gone, origin develop", bash("git push origin develop"), True, "deny"), ("folder gone, an unknown subcommand", bash("git pp"), True, "deny")):
        got = ask(payload, gone)
        check("payload: %s → %s%s" % (name, want, "" if got == want else " (got %s)" % got), got == want)
    path = os.environ.get("PATH", "")
    _git_alias.cache_clear()
    os.environ["PATH"] = os.path.join(work, "nowhere")
    try:
        check("git cannot be asked: an unknown subcommand → deny", "is an alias, so it may be" in (judge("git pp", work) or ""))
        check("git cannot be asked: git status → pass", judge("git status", work) is None)
    finally:
        os.environ["PATH"] = path
        _git_alias.cache_clear()


@contextlib.contextmanager
def _snapshots_from(*folders):
    """Look for shell snapshots in these folders only: the aliases of whoever runs the self-test must not change a verdict."""
    global _snapshot_folders
    before, _snapshot_folders = _snapshot_folders, lambda: list(folders)
    try:
        yield
    finally:
        _snapshot_folders = before


TEST_SNAPSHOT = """# Snapshot file
unalias -a 2>/dev/null || true
tok () {
	git status "$@"
}
tship () {
	git push origin "${1:-develop}"
}
tcalls () {
	tship "$@"
}
truns () {
	command git "$@"
}
tquote () {
	echo '
}
'
	git push origin develop
}
tself () {
	tself
	git log -1
}
alias -- tg=git
alias -- tp='git push'
alias -- tpd='git push origin develop'
alias -- tst='git status'
alias -- tstash='git stash push'
alias -- tl='ls -l'
alias -- tp2=tp
alias -- tboth='git fetch origin && git push origin develop'
alias -- tq='git -c user.name='\\''a b'\\'' push'
alias -- tf!='git push --force'
alias -- trun='command '
alias -- tnote='git status #'
alias -- git='git --no-pager'
alias -- tenv='GIT_DIR=/x/.git git'
alias told='git push origin'
alias -g TG='| git push origin develop'
alias -g TD=develop
alias -s txt='git push origin develop'
""" + "".join("alias -- td%d=td%d\n" % (i, i + 1) for i in range(20)) + "alias -- td20=git\n"


def _snapshot_cases(case, check, tmp, on_develop, on_feature):
    """Aliases and functions of the user's shell, read from a snapshot of Claude Code (a test one, see _snapshots_from)."""
    folder = os.path.join(tmp, "shell-snapshots")
    os.mkdir(folder)
    os.mkdir(os.path.join(folder, "snapshot-zsh-0-dir.sh"))   # cannot be read as a file
    with open(os.path.join(folder, "snapshot-zsh-1-test.sh"), "w") as out:
        out.write(TEST_SNAPSHOT)
    encoded = base64.b64encode(b"tcoded () \n{ \n    git push origin develop\n}\n").decode()
    with open(os.path.join(folder, "snapshot-bash-2-test.sh"), "w") as out:
        out.write("alias tb='git push origin develop'\neval \"$(echo '%s' | base64 -d)\" > /dev/null 2>&1\n" % encoded)
    case("without a snapshot: 'tp origin develop' → pass", "tp origin develop", on_feature, False)
    with _snapshots_from(os.path.join(tmp, "nowhere"), folder):
        _alias_cases(case, on_develop, on_feature)
        _function_cases(case, on_feature)
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    os.environ["CLAUDE_CONFIG_DIR"] = tmp
    try:
        found = _SNAPSHOT_FOLDERS_OF_THE_HOOK()
        check("snapshot folders: CLAUDE_CONFIG_DIR adds one and replaces none", os.path.realpath(folder) == found[0] and os.path.realpath(os.path.expanduser("~/.claude/shell-snapshots")) in found)
    finally:
        del os.environ["CLAUDE_CONFIG_DIR"]
        if config is not None:
            os.environ["CLAUDE_CONFIG_DIR"] = config


_SNAPSHOT_FOLDERS_OF_THE_HOOK = _snapshot_folders


def _alias_cases(case, on_develop, on_feature):
    for command in ("tp", "tg push", "tp origin", "tp origin HEAD", "tp -u origin HEAD 2>&1 | tail -3", "tq origin", "tf!"):   # the current branch decides
        case("alias, on develop: %r → deny" % command, command, on_develop, True, "pushes to develop.")
        case("alias, on feat/x: %r → pass" % command, command, on_feature, False)
    for command in (
            "tp origin develop", "tg push origin develop", "tpd", "tp2 origin develop", "tboth", "tb", "told develop", "tq origin develop", "tf! origin develop", "X=1 tp origin develop", "X='a b' Y+=2 a[1]=x tp origin develop",
            "f() { X=1 Y=2 tp origin develop\n}; f", "f() { ! tp origin develop; }; f", "f() time tp origin develop; f", "function f { nocorrect tp origin develop\n}; f", "if [[ a == a ]] time tp origin develop", "repeat 1 time tp origin develop",
            "eval 'f() { ! tp origin develop;\n}; f\ntrue'", "cd . && tp origin develop", "true;tp origin develop", "echo a|tp origin develop", "(tp origin develop)", "{ tp origin develop; }", "! tp origin develop", "time -p tp origin develop", "nocorrect tp origin develop", "repeat 1 tp origin develop",
            "if true; then tp origin develop; fi", "if [[ a == a ]] tp origin develop", "for r (a) tp origin develop", "case x in x) tp origin develop;; esac", "f() { tp origin develop; }; f", "f() tp origin develop; f",
            "2>/dev/null tp origin develop", "tp origin develop>/dev/null", "t\\\np origin develop", "tp \\\n origin develop", "echo $(tp origin develop)", 'echo "$(tp origin develop)"', "echo `tp origin develop`", 'echo "`tp origin develop`"',
            "cat <<EOF\n$(tp origin develop)\nEOF", "tst # ok\ntp origin develop", "tnote x\ntp origin develop", "trun tp origin develop", "tg -C . push origin develop", "git status; tp origin develop", "git push origin feat/x; tp origin develop",
            "[[ x =~ (^|#) ]] && tp origin develop", "tp origin feat/x\ntp origin develop", "eval tp origin develop", 'eval "\ntp origin develop\n"', "bash -c 'true'; eval '\ntp origin develop\n'",
            "alias tz=git\ntz push origin develop", "alias tz=tpd\ntz", "alias tz='tg push'\ntz origin develop", "alias -g TZ=develop\ngit push origin TZ", "eval alias tz=git\ntz push origin develop",
            "alias tp=echo; tp origin develop", "git push origin TD", "tp origin TD", 'eval "alias tz=tg"\ntz push origin develop'):
        case("alias, on feat/x: %r → deny" % command, command, on_feature, True, "pushes to develop.")
    for command, needle in (
            ("tp origin $B", "a shell symbol"), ("tg $X origin develop", "a glob stands"), ("tg pu{s..s}h origin develop", "a glob stands"), ("tp --all", "--all"), ("tg config alias.p 'push origin develop'; tg p", "defines a git alias"),
            ("tg -c alias.p=push p origin develop", "defines a git alias"), ("tg subtree push -P d origin main", "pushes to main."), ("GIT_DIR=/x/.git tp", "config injection"), ("export GIT_DIR=/x/.git; tp origin feat/x", "config injection"),
            ("export GIT_DIR=/x/.git;tst", "config injection"), ("tenv push", "config injection"), ("HOME=/x tg p", "config injection"), ("eval 'tp origin feat/x'", "inside quotes"), ("tg config push.default matching; tp", "a config override"),
            ("eval eval tp origin feat/x $(git branch --show-current)", "a shell symbol"), ("cat <<EOF\nit's $(tp origin develop)\nEOF", "inside quotes"), ("ls TG", "a global shell alias"), ("ls >TG", "a global shell alias"), ("td0 status", "nested too deep"),
            ("td12 push origin develop", "pushes to develop.")):
        case("alias, on feat/x: %r → deny" % command, command, on_feature, True, needle)
    for command in (
            "tp origin feat/x", "tg push -u origin feat/x 2>&1 | tail -3", "tst", "tg status", "tstash", "tl", "tg log --oneline -1 | cat", "tg fetch origin && tg merge --ff-only origin/feat/x", "tg commit -m 'tp origin develop'", "trun tst",
            "echo tp origin develop", "printf '%s\\n' tp tpd tship", "ls tp 2>/dev/null; echo done", "grep -n tpd notes.txt", "man tp", 'echo "use tp origin develop"', "tst # tp origin develop", "cat > n.md <<'EOF'\ntp origin develop\nEOF", "cat > n.md <<EOF\ntp origin develop\nEOF",
            "cat <<'EOF'\n$(tp origin develop)\nEOF", "bash -c 'tp origin develop'", "ssh host tp origin develop", "source .venv/bin/activate && grep tp README.md", 'eval "$(ssh-agent)"; ls tpd', "a=(tp origin develop)", "ls notes.txt", "echo 'TG'", "alias tz='git status'\ntz", "GIT_PAGER=cat tst"):
        case("alias, on feat/x: %r → pass" % command, command, on_feature, False)
    case("alias, on develop: 'git status && tst' → pass", "git status && tst", on_develop, False)
    for command in ('f() { tg "$@"; }; f push origin develop', 'f() { git "$@"; }; f push origin develop', 'function f { git "$@"; }; f push origin develop'):
        case("on feat/x: %r → deny" % command, command, on_feature, True, "a glob stands")
    for command in ('f() { git -C "$1" log -1; }; f .', "f() { git status; }; f", 'f() { echo "$@"; git log -1; }; f x'):
        case("on feat/x: %r → pass" % command, command, on_feature, False)
    _fed_text_cases(case, on_feature)
    _command_place_cases(case, on_feature)


def _command_place_cases(case, on_feature):
    """Places where a shell runs a name that do not look like it, and names that stand where nothing is run. Measured with zsh and bash."""
    line = "tp origin develop"
    for command in (
            "f(){ %s; }; f" % line, "function f(){ %s; }; f" % line, "f(){%s;}; f" % line, "f()(%s); f" % line, "f( ){ %s; }; f" % line, "f()\\\n{ %s; }; f" % line, "(){ %s; }" % line, "{%s;}" % line, "{tpd}", "{ tpd}", "for r (a) {%s;}" % line, "{ true } always {%s;}" % line,
            "cat =(%s)" % line, "cat =(true; %s)" % line, "a==(%s)" % line, "if true; then repeat 1 %s; fi" % line, "{ repeat 1 %s; }" % line, "! repeat 1 %s" % line, "repeat 1 repeat 1 %s" % line,
            ">! log %s" % line, "X=1 >>! log %s" % line, "&>! log 2>/dev/null %s" % line, ">| log %s" % line, "&> log %s" % line, "if { true } %s" % line, "if { true; } %s" % line, "if [[ a == b ]] { true } else %s; fi" % line, "b=(1); a[b[1]]=x %s" % line, "a[ 1 ]=x %s" % line,
            "alias tz=ls\nalias tz=git\ntz push origin develop", "alias tz=git\ntz push origin develop\nalias tz=ls", "alias tz=a\nalias tz=tpd\nalias tz=b\ntz",
            "case a in a) %s;; esac" % line, "case a in b) :;; (a) %s;; esac" % line, "case a in b) :;; esac; %s" % line, "echo in case x in; %s" % line, "case a in $(%s)) :;; esac" % line, "case a in a) for ((;;)) { %s; break };; esac" % line,
            "((%s) )" % line, "((%s) || (true))" % line, "echo $((%s); true)" % line, "echo $(( $(%s) + 1 ))" % line, "((%s #)\n))" % line, "(( 1 )); %s" % line, "((1))&&%s" % line, "((case a in a) %s;; esac))" % line,
            "echo $(repeat 1 case a in a) %s;; esac)" % line, "echo $(f(){ case a in a) %s;; esac; }; f)" % line):
        case("place, on feat/x: %r → deny" % command, command, on_feature, True, "pushes to develop.")
    for command in ("f(){ tship; }; f", "{tship;}", "cat =(tship)", "if true; then repeat 1 tship; fi", ">! log tship", "if { true } tship", "command tship", "command -v tship && tship", "case a in a) tship;; esac", "((tship) )", "(( 1 )) && tship"):
        case("place, on feat/x: %r → deny" % command, command, on_feature, True, "the shell function")
    for command in (
            "command -v tship >/dev/null && echo present", "command -pV tship", "command -p -v tl tship", "if command -v tship; then echo a; fi", "type tship", "whence -w tship", "hash tship", "declare -f tship", "typeset -f tship", "functions tship", "unset -f tship", "unalias tpd", "alias tpd",
            "names=(tship tok); echo ${#names[@]}", "names=(\n  tship\n  tok\n)", 'case "$1" in\n  tpd) echo deploy ;;\n  *) echo other ;;\nesac', "case a in a) echo one;; tship|tpd) echo two;; (tpd) echo three;; esac", "case a in a) case b in tpd) echo;; esac;; tpd) echo;; esac",
            "tpd=3; echo $(( tpd + 1 ))", "(( tpd = 1 ))", 'echo "$((tpd*2)) $((tship+1))"', "for (( tpd=0; tpd<2; tpd++ )); do echo $tpd; done", "(( (tpd) + (tship) ))", "f(){ tp origin feat/x; }; f", "{tp origin feat/x;}", "cat =(tp origin feat/x)", "echo x > tpd", "echo a >! tpd",
            "alias tz=ls\nalias tz='git status'\ntz", "\n".join(["tst"] + ["tl"] * 201), "alias x=ls; cat > d.txt <<'EOF'\na" + " }" * 9 + "\nEOF"):
        case("place, on feat/x: %r → pass" % command[:90], command, on_feature, False)


def _fed_text_cases(case, on_feature):
    """Texts that this shell itself reads for sure, and code, notes and variables that only hold the same letters."""
    line = "tp origin develop"
    for command in (
            "builtin eval '%s'" % line, "repeat 1 eval '%s'" % line, "eval 'true; eval %s'" % line, "eval \"eval '%s'\"" % line, "f() { eval '%s'; }; f" % line, "x=$(eval '%s')" % line,
            "cat <<EOF\nit's\n$(true;\n%s)\nEOF" % line, "python3 - <<'PY'\nimport os\nPY\neval '%s'" % line, "cat <<EOF\nx = `%s`\nEOF" % line):
        case("fed text, on feat/x: %r → deny" % command, command, on_feature, True)
    for command in (
            "python3 - <<'PY'\nt=f=e=tg=0; n=0\nPY\nbash gradlew test --warning-mode all", "/bin/sh ./gradlew test --info; t='%s'" % line, "python3 - <<'PY'\nx = '''source a.sh\nstart job \"$tp\" \"a: b\"\n# don't\n'''\nPY",
            "eval \"$(ssh-agent)\"; python3 - <<'PY'\ntp = 3\n%s\nPY" % line, "eval \"$(ssh-agent)\"; cat > n.md <<'EOF'\n%s\nEOF" % line, "source ~/x.sh; echo '%s'" % line, "source ~/x.sh; git commit -m '%s'" % line,
            "trap 'rm -f x' EXIT; git commit -m 'note: %s'" % line, "x='a'; eval $x; y='%s'; echo $y" % line, "cat > run.sh <<'EOF'\nsource lib.sh\n%s\nEOF\nzsh -n run.sh" % line, "python3 - <<'PY'\neval %s\nPY" % line,
            "for tp in develop main; do eval \"echo $tp\"; done", "for tg in a b; do eval \"x_$tg=1\"; done", "eval \"$(ssh-agent)\"; echo 'use git' and push", "cat <<EOF\nit's $(date) and `pwd`\nEOF",
            "git log --format=%h | while read -r tg; do echo \"$tg\"; done","cat <<EOF\n%s $(date)\nit's\n%s\nEOF" % (line, line), "python3 - <<'PY'\nprint('a')  # it's %s\ntp = 1\nPY\necho '#'" % line):
        case("no fed text, on feat/x: %r → pass" % command, command, on_feature, False)


def _function_cases(case, on_feature):
    for command in ("tship", "tship feat/x", "'tship' main", "\\tship", "true; tcalls", "X=1 tship", "noglob tship", "echo $(tship)", "if tship; then :; fi", "tquote", "tcoded", "truns push origin feat/x", "truns -C . push", "eval tship", 'eval "tship main"', "f() { tship; }; f"):
        case("function, on feat/x: %r → deny" % command, command, on_feature, True, "inside quotes" if '"' in command else "the shell function")
    for command in ("tok", "tok -s", "truns status", "truns log -1 && tok", "tself", "echo tship", "which tship", "bash -c tship", 'echo "tship main"', "cat > n.md <<'EOF'\ntship main\nEOF"):
        case("function, on feat/x: %r → pass" % command, command, on_feature, False)


def _word_cases(check):
    """What is left of the push arguments. Both readings of a command back each other up, so a verdict alone would not show a slip here."""
    for tokens, words in (
            ("origin 2>&1", "origin"), ("origin 2> log x", "origin x"), ("origin {fd}>log x", "origin x"), ("origin feat/x>log", "origin feat/x"),
            ("origin feat/x> log y", "origin feat/x y"), ("origin feat/x&>log", "origin feat/x"), ("origin feat/x) x", "origin feat/x"),
            ("origin feat/x& x", "origin feat/x"), ("origin & x", "origin"), ("origin 2>&1) x", "origin"), ("origin <<< x y", "origin y")):
        reader = Reader("git push " + tokens)
        reader.read()
        got = next(found for _, found in reader.commands if found[0].text == "git")
        check("words of %r" % tokens, [word.text for word in got[2:]] == words.split(" "))


def _env_value_cases(case, check, work):
    """Entries written as a ref or a glob are understood; one that cannot be a branch name blocks every push, and only pushes."""
    with _guard_env(branches="refs/heads/staging,heads/production", prefixes="release_*, refs/heads/train-"):
        case("env: refs/heads/staging as an entry → deny", "git push origin staging", work, True, "pushes to staging.")
        case("env: heads/production as an entry → deny", "git push origin production", work, True, "pushes to production.")
        case("env: release_* as a prefix → deny", "git push origin release_1", work, True, "pushes to release_1.")
        case("env: refs/heads/train- as a prefix → deny", "git push origin train-2", work, True, "pushes to train-2.")
        case("env: origin feat/x → pass", "git push origin feat/x", work, False)
        check("env: the message shows the plain names",
              protected_label() == "develop, main, master, dev, staging, production; names starting with release_, train-")
    for name, value, entry in ((EXTRA_BRANCHES_ENV, "staging,release_*", "release_*"), (EXTRA_BRANCHES_ENV, "staging production", "staging production"),
                               (EXTRA_PREFIXES_ENV, "ok_,rel?", "rel?"), (EXTRA_PREFIXES_ENV, "*", "*"), (EXTRA_PREFIXES_ENV, "release_**", "release_**"),
                               (EXTRA_PREFIXES_ENV, "[ab]", "[ab]"), (EXTRA_BRANCHES_ENV, "a:b", "a:b"), (EXTRA_BRANCHES_ENV, "a~1", "a~1"),
                               (EXTRA_BRANCHES_ENV, "a^", "a^"), (EXTRA_BRANCHES_ENV, "a\\b", "a\\b"), (EXTRA_BRANCHES_ENV, "refs/heads/", "refs/heads/")):
        with _guard_env(**{"branches" if name == EXTRA_BRANCHES_ENV else "prefixes": value}):
            case("unusable %s=%r: origin feat/x → deny" % (name, value), "git push origin feat/x", work, True,
                 "%s has an entry that cannot be a branch name (`%s`)" % (name, entry))
            case("unusable %s=%r: a git command that is not a push → pass" % (name, value), "git fetch && git status 2>&1", work, False)


def _output_cases(check, work):
    """The deny has to come out as JSON with exit code 0, whatever bytes are in the command or the env, and whatever breaks on the way."""
    def ask(command, **env):
        done = subprocess.run([sys.executable, os.path.abspath(__file__)], capture_output=True, text=True, env={**os.environ, **env},
                              input=json.dumps({"tool_name": "Bash", "cwd": work, "tool_input": {"command": command}}))
        try:
            return done.returncode == 0 and json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
        except ValueError:
            return False

    check("output: origin main, env entry with a byte that is not UTF-8 → deny",
          ask("git push origin main", **{EXTRA_BRANCHES_ENV: os.fsdecode(b"rel\xff")}))
    check("output: origin main, prefix entry with a byte that is not UTF-8 → deny",
          ask("git push origin main", **{EXTRA_PREFIXES_ENV: os.fsdecode(b"rel\xff")}))
    check("output: a lone surrogate in the command → deny", ask("git push origin main \ud800"))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        deny(None)   # a reason that cannot be joined to the guide
    check("output: a message that cannot be built → the fixed one, still a deny",
          json.loads(printed.getvalue())["hookSpecificOutput"] == {
              "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": DENY_FALLBACK})


def self_test():
    with _guard_env(), _snapshots_from():   # the caller's extra names and shell aliases must not change the verdicts below
        return _run_cases()


def _run_cases():
    results = []

    def case(name, command, cwd, expect_deny, needle=None):
        reason = judge(command, cwd)
        ok = (reason is not None) == expect_deny and (needle is None or (reason and needle in reason))
        results.append(ok)
        print("%s - %s%s" % ("PASS" if ok else "FAIL", name, "" if ok else " → %r" % reason))

    def check(name, ok):
        results.append(ok)
        print("%s - %s" % ("PASS" if ok else "FAIL", name))

    with tempfile.TemporaryDirectory() as tmp:
        work = _make_repo(tmp)
        # --- explicit refspec
        case("origin develop → deny", "git push origin develop", work, True, "pushes to develop.")
        case("origin main → deny", "git push -q origin main", work, True, "pushes to main.")
        # --- dev (exact name)
        case("origin dev → deny", "git push origin dev", work, True, "pushes to dev.")
        case("HEAD:dev → deny", "git push origin HEAD:dev", work, True, "pushes to dev.")
        case("refs/heads/dev → deny", "git push origin refs/heads/dev", work, True)
        case(":dev (delete) → deny", "git push origin :dev", work, True)
        case("--delete dev → deny", "git push origin --delete dev", work, True)
        case("origin feat/dev-tools (feature with dev in its name) → pass", "git push origin feat/dev-tools", work, False)
        case("origin dev:feat/x (destination is a feature branch) → pass", "git push origin dev:feat/x", work, False)
        case("origin feat/x 2>/dev/null (redirect to /dev/null) → pass", "git push origin feat/x 2>/dev/null", work, False)
        case("origin feat/x > /dev/null (redirect with a space) → pass", "git push origin feat/x > /dev/null", work, False)
        case("remote named dev, feature branch → pass", "git push dev feat/x", work, False)
        case("remote named dev/x, feature branch → pass", "git push dev/x feat/x", work, False)
        case("origin dev/one (dev/ is a folder, not dev) → pass", "git push origin dev/one", work, False)
        case("HEAD:dev/two → pass", "git push origin HEAD:dev/two", work, False)
        case("origin dev/one:feat/x → pass", "git push origin dev/one:feat/x", work, False)
        case("origin feat/dev/one (dev/ in the middle) → pass", "git push origin feat/dev/one", work, False)
        case("origin devtools (starts with dev) → pass", "git push origin devtools", work, False)
        case("origin dev-one (hyphen) → pass", "git push origin dev-one", work, False)
        case("origin dev_tools (underscore) → pass", "git push origin dev_tools", work, False)
        case("origin dev_beta → pass", "git push origin dev_beta", work, False)
        # --- option forms
        case("-u origin develop → deny", "git push -u origin develop", work, True)
        case("HEAD:develop → deny", "git push origin HEAD:develop", work, True)
        case("feat/x:develop → deny", "git push origin feat/x:develop", work, True)
        case("+develop (force refspec) → deny", "git push origin +develop", work, True)
        case("refs/heads/main → deny", "git push origin refs/heads/main", work, True)
        case("--force develop → deny", "git push --force origin develop", work, True)
        case("--force-with-lease=x develop → deny", "git push --force-with-lease=develop origin develop", work, True)
        case('--force-with-lease origin develop (no value form) → deny', 'git push --force-with-lease origin develop', work, True, "pushes to develop.")
        case('--force-if-includes --force-with-lease origin main → deny', 'git push --force-if-includes --force-with-lease origin main', work, True)
        case('--signed origin main → deny', 'git push --signed origin main', work, True, "pushes to main.")
        case('--force-with-lease origin feat/x → pass', 'git push --force-with-lease origin feat/x', work, False)
        case('-c alias.p=push p origin develop → deny', 'git -c alias.p=push p origin develop', work, True, "alias")
        case('git config alias definition → deny', "git config --global alias.p 'push origin develop'", work, True, "alias")
        case('-c push.default=x, no refspec → deny', 'git -c push.default=upstream push', work, True, "a config override")
        case('-c user.name=x origin feat/x → pass', 'git -c user.name=x push origin feat/x', work, False)
        case('-c Alias.p (uppercase) → deny', 'git -c Alias.p=push p origin develop', work, True, 'alias')
        case('-c PUSH.default, no refspec → deny', 'git -c PUSH.default=upstream push', work, True, 'cannot be judged')
        case('--config-env → deny', 'git --config-env=alias.p=X p origin develop', work, True, 'config injection')
        case('GIT_CONFIG_PARAMETERS env → deny', "GIT_CONFIG_PARAMETERS='alias.p=push' git p origin develop", work, True, 'config injection')
        case('GIT_CONFIG_COUNT env → deny', 'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p git p', work, True, 'config injection')
        case('GIT_DIR env + push → deny', 'GIT_DIR=/tmp/x/.git git pu' + 'sh', work, True, 'config injection')
        case('HOME env + git → deny', 'HOME=/tmp/h git pu' + 'sh origin feat/x', work, True, 'config injection')
        case('-c include.path, no refspec → deny', 'git -c include.path=/tmp/c pu' + 'sh', work, True, 'cannot be judged')
        case('HOME env but not git → pass', 'HOME=/tmp/h ls', work, False)
        case('/usr/bin/git absolute path push develop → deny', '/usr/bin/git push origin develop', work, True, "pushes to develop.")
        case('./git relative path push main → deny', './git push origin main', work, True)
        case('/usr/bin/git push feat/x → pass', '/usr/bin/git push origin feat/x', work, False)
        case(":develop (delete) → deny", "git push origin :develop", work, True)
        case("--delete develop → deny", "git push origin --delete develop", work, True)
        case("--all → deny", "git push --all origin", work, True, "--all")
        case("--mirror → deny", "git push --mirror origin", work, True)
        case("--dry-run develop → deny (no exception)", "git push --dry-run origin develop", work, True)
        case("origin feat/x → pass", "git push origin feat/x", work, False)
        case("-u origin feat/x → pass", "git push -u origin feat/x", work, False)
        case("origin develop:feat/x (destination is a feature branch) → pass", "git push origin develop:feat/x", work, False)
        case("origin feat/x:refs/heads/feat/x → pass", "git push origin feat/x:refs/heads/feat/x", work, False)
        case("-o ci.skip origin feat/x → pass", "git push -o ci.skip origin feat/x", work, False)
        case("develop inside a chain → deny", "git fetch -q && git merge --no-ff x && git push origin develop", work, True)
        case("feature inside a chain → pass", "git add -A && git commit -q -m x && git push -u origin feat/x", work, False)
        case("git without push → pass", "git push-check 2>/dev/null; git log --oneline -1", work, False)
        case("look-alike word such as pushd → pass", "pushd /tmp && git status && popd", work, False)
        # --- no refspec → resolve the current branch in a real repo
        case("no refspec, on feat/x (no upstream) → pass", "git push", work, False)
        case("origin only, on feat/x → pass", "git push origin", work, False)
        case("origin HEAD, on feat/x → pass", "git push origin HEAD", work, False)
        subprocess.run(["git", "-C", work, "branch", "-q", "--set-upstream-to=origin/develop", "feat/x"], check=True)
        case("no refspec, feat/x has origin/develop as upstream → deny", "git push", work, True, "pushes to develop.")
        case("-u origin HEAD, on feat/x (HEAD ignores upstream) → pass", "git push -u origin HEAD", work, False)
        case("-C <repo> push (outside cwd) → deny", "git -C %s push" % work, "/", True)
        subprocess.run(["git", "-C", work, "branch", "-q", "--unset-upstream", "feat/x"], check=True)
        subprocess.run(["git", "-C", work, "checkout", "-q", "develop"], check=True)
        case("no refspec, on develop → deny", "git push", work, True, "pushes to develop.")
        case("origin HEAD, on develop → deny", "git push origin HEAD", work, True)
        subprocess.run(["git", "-C", work, "checkout", "-q", "-b", "dev"], check=True)
        case("no refspec, on dev → deny", "git push", work, True, "pushes to dev.")
        case("origin HEAD, on dev → deny", "git push origin HEAD", work, True, "pushes to dev.")
        # --- extra names from env
        _extra_name_cases(case, check, work)
        # --- shell forms, env values, output
        on_feature = _shell_form_cases(case, os.path.join(tmp, "shell"))
        if hasattr(signal, "setitimer"):
            signal.signal(signal.SIGALRM, _over_time)
            signal.setitimer(signal.ITIMER_REAL, 0.3)
            try:
                _git(["-c", "alias.wait=!sleep 3", "wait"], on_feature)
                fired = False
            except OverTime:
                fired = True
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
            check("the time budget ends a git lookup that hangs (its exception is not swallowed)", fired)
        _env_value_cases(case, check, on_feature)
        _expansion_cases(case, os.path.join(tmp, "shell", "a b"), on_feature)
        _plain_text_cases(case, on_feature)
        _snapshot_cases(case, check, tmp, os.path.join(tmp, "shell", "a b"), on_feature)
        _word_cases(check)
        _output_cases(check, on_feature)
        _payload_cases(check, on_feature)
        case("cwd is not a repo + no refspec → deny (blocked when unresolvable)", "git push", tmp, True, "could not resolve")
        subprocess.run(["git", "-C", work, "config", "alias.pp", "push origin develop"], check=True)
        subprocess.run(["git", "-C", work, "config", "alias.st", "status -s"], check=True)
        case("repo alias pp → expands to push, deny", "git pp", work, True, "alias")
        case("repo alias st (status) → pass", "git st", work, False)
        case("repo alias pp with a symbol stuck to it → deny", "(cd . && git pp)", work, True, "alias")
        case("repo alias pp inside quotes → deny", "bash -c 'true; ( git pp); true'", work, True, "alias")
        case("unknown subcommand (not an alias) → pass", "git whatchanged", work, False)
        # --- hidden push (fail-closed)
        case("push inside bash -c → deny", "bash -c 'git push origin develop'", work, True, "inside quotes, bash -c")
        case("push inside an ssh remote string → deny", "ssh gw 'cd repo && git push origin feat/x'", work, True)
        case("mismatched quotes → deny", "git push origin feat/x && echo \"x", work, True)
        # --- not git
        case("empty command → pass", "", work, False)
        case("ls → pass", "ls -la", work, False)
    n = len(results)
    print("self-test: %d/%d PASS" % (sum(results), n))
    return 0 if all(results) else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    sys.exit(main())
