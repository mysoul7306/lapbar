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
- A git push inside a one-line quoted text (`bash -c '...'`, `eval`, an ssh remote string) is denied (the message says to move it out).
  A quoted text of several lines and a heredoc body are read as scripts of their own (they may be fed to a shell), and each push in them is
  judged by where it goes (in a quoted text it has to name its destination). A body that cannot be read as a script is read line by line; an apostrophe alone does not block the command.
- Only variables that can change what a push does block every git command (`GIT_CONFIG*`, `GIT_DIR`, `GIT_WORK_TREE`, `HOME` ...);
  another `GIT_*` variable blocks a command only when the word push is in it.
- A feature branch push passes untouched (no output).

More protected names, for repos with other integration branches (both comma-separated, empty by default, additive only -
the four built-in names cannot be removed; blanks around an entry are trimmed and empty entries are ignored, a leading
`refs/heads/` or `heads/` is dropped). An entry that cannot be a branch name would protect nothing without a word, so it blocks every git push:
- `PUSH_GUARD_EXTRA_BRANCHES=staging,production` blocks these exact names.
- `PUSH_GUARD_EXTRA_PREFIXES=release_` blocks every name that starts with one of these (plain text; one trailing `*` is dropped).

`python3 git-push-guard.py --self-test` = regression cases (a temp repo, down to current branch and upstream resolution).
"""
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
import typing

# Matched against the whole destination name, so feat/dev-tools, dev/x, a remote named dev and a redirect to /dev/null are not caught (pinned in the self-test).
PROTECTED = ("develop", "main", "master", "dev")
EXTRA_BRANCHES_ENV = "PUSH_GUARD_EXTRA_BRANCHES"   # more exact names to block
EXTRA_PREFIXES_ENV = "PUSH_GUARD_EXTRA_PREFIXES"   # more name heads to block: release_ blocks release_2026, not feat/release_x or releasex
GIT_GLOBAL_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--attr-source", "--super-prefix", "--config-env")
GIT_GLOBAL_FLAGS = frozenset("""-p -P --paginate --no-pager --bare --no-replace-objects --no-lazy-fetch --no-optional-locks --no-advice
 --literal-pathspecs --glob-pathspecs --noglob-pathspecs --icase-pathspecs --version -v --help -h --html-path --man-path --info-path""".split())   # global options that take no value: the word after them is the subcommand
CONFIG_DEFINES = ("alias.", "include.", "includeif.")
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
ANSI_ESCAPE = re.compile(r"\\([xu]\{[0-9a-fA-F]{1,8}\}|x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c.|.)", re.DOTALL)
ANSI_PAIR = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[0-7]{1,3}|.)", re.DOTALL)   # one escape of a $'...' text, as it is written
ANSI_NAMED = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v"}
CLOBBER = ">!"   # `>! x` redirects to x in zsh, but in bash it writes a file named ! and x stays an argument - ambiguous, so deny
# The only substitutions that are understood, as a whole refspec: they name the current branch.
CURRENT_BRANCH = re.compile(r"(\"?)\$\(\s*git\s+(?:branch\s+--show-current|rev-parse\s+--abbrev-ref\s+HEAD|symbolic-ref\s+--short\s+HEAD)\s*\)\1")
CURRENT = "$(current branch)"
SHELL_LEFTOVER = re.compile(r"[()<>&;|?\[]|\$$")
BEFORE_A_COMMAND = frozenset("if then elif else while until do ! { time exec command env sudo nohup".split())
ASSIGNMENT = re.compile(r"\w+\+?=.*", re.DOTALL)
NOT_IN_BRANCH_NAME = re.compile(r"[\s*?\[~^:\\]")


ALIAS_DEFINE_REASON = "Blocked: a command that defines a git alias or passes -c alias.* cannot be judged for push."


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


class Reader:
    """Splits shell text into simple commands the way a shell does. The one place that decides what a push argument is, in this order:
    a comment is nothing; a redirect goes away with its target; an expansion marks its word; only then do unquoted symbols end the command.
    `commands` = (where, words): where is "" for a plain command, "$(" inside a substitution, "=(" inside an array or other stuck parentheses.
    A heredoc body is not read here - read_script reads each one as a script of its own."""

    def __init__(self, text, pos=0, one_line=False, in_heredoc=False, live_comments=False, eager_comments=True):
        self.text, self.pos, self.one_line = text, pos, one_line
        self.in_heredoc = in_heredoc   # an unquoted heredoc expands `$` before its reader sees the quotes around it
        self.live_comments = live_comments   # an expanding heredoc runs substitutions in every line, comment lines too
        self.eager_comments, self.tests = eager_comments, 0   # which of the two readings of `#` this is - read_script does both
        self.commands, self.bodies, self.shift = [], [], 0   # shift: characters taken out of the text while reading

    def read(self, where="", closer=""):
        """Reads to the end (one_line: of this line), or to the `)` closing this nesting. ValueError when a quote or parenthesis stays open."""
        words, heredocs, redirect, depth, cases, word_end = [], [], "", 0, 0, -1
        while True:
            self.pos = BLANKS.match(self.text, self.pos).end()
            ch = self.text[self.pos:self.pos + 1]
            operator = REDIRECT.match(self.text, self.pos)
            # eager: every `#` that starts a word; otherwise only after a blank and outside [[ ]] (`(^|#)`, zsh `(a)#b` are patterns)
            if ch == "#" and (self.eager_comments or (not self.tests and (self.pos == 0 or self.text[self.pos - 1] in " \t\r\n"))):
                self._skip_comment()
            elif operator:
                if word_end == self.pos and FILE_DESCRIPTOR.fullmatch(words[-1].source):
                    words.pop()
                redirect, self.pos = operator.group(), operator.end()
            elif not ch or ch in "\n;&|()":
                self.commands.append((where, tuple(words)))
                if not ch or (ch == "\n" and self.one_line):
                    if closer:
                        raise ValueError("open parenthesis")
                    return
                words, redirect, self.pos = [], "", self.pos + 1
                if ch == ")" and closer and not depth and not cases:   # inside a case, `)` ends a pattern
                    return
                depth = max(0, depth + (ch == "(") - (ch == ")"))
                if ch == "\n":
                    self._skip_heredocs(heredocs)
                    heredocs = []
            else:
                word = self._word()
                if not word.source:   # never expected; a hook that hangs would let the push through
                    raise ValueError("stuck")
                if redirect:
                    self._redirect_target(where, redirect, word, words, heredocs)
                else:
                    if word.source == "}" and sum(1 for before in words if before.source == "}") >= MAX_CLOSERS:
                        raise TooManyClosers()
                    if word.source == "}":   # ends the command in zsh, is an argument in bash: read as both
                        self.commands.append((where, tuple(words)))
                    if all(before.source in BEFORE_A_COMMAND for before in words) or words[-1].source == "in":
                        cases = max(0, cases + (word.source == "case") - (word.source == "esac"))
                        self.tests += word.source == "[["
                    self.tests = 0 if word.source == "]]" else self.tests
                    words.append(word)
                    word_end = self.pos
                redirect = ""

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
                self.pos = plain.end()
                text, bare = text + plain.group(), bare + plain.group()
                continue
            if self.text[self.pos:self.pos + 2] in ("<(", ">("):
                self.pos += 1
                piece = self._nested("$(")
            elif ch == "(" and self.pos > start:
                piece = self._nested("=(")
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
        if CURRENT_BRANCH.fullmatch(source):
            return Word(CURRENT, source, False)
        return Word(text, source, expands or BRACE_EXPANSION.search(bare) is not None)

    def _pass(self, match):
        """Moves past a match. ValueError when there is none, or when it leaves the line in one_line mode."""
        if match is None or (self.one_line and "\n" in match.group()):
            raise ValueError("open quote")
        self.pos = match.end()
        return match

    def _nested(self, where):
        self.pos += 1
        self.read(where, closer=")")
        return "(...)"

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
            inner = Reader(re.sub(r"\\([\\`$])", r"\1", self._pass(BACKTICKS.match(self.text, self.pos)).group(1)), eager_comments=self.eager_comments)
            try:
                inner.read("$(")
            finally:   # a shell runs what it could read before the text broke
                self.commands += inner.commands
                self.bodies += inner.bodies
            return "(...)"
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


class Reading(typing.NamedTuple):
    commands: list      # (where, words), see Reader
    unread: list        # lines that show a push which did not come out as a command
    pushes: int = 0     # how many pushes were read - never more than there are, see read_script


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


def _wild_escapes(command):
    """How many escapes that a shell may read as a letter or as the end of the word are written in $'...' texts, at any depth of
    wrapping. Nothing is decoded for this: shells do not agree on these forms (bash reads \\x{74} and \\x{174}, zsh reads \\C-@ as a NUL),
    so the guard counts them instead. Every `$'` opens a text here, also one that only looks like it."""
    levels, total = [command], 0
    while "$'" in levels[-1].replace("\\\n", "") and len(levels) <= MAX_QUOTING_DEPTH + 1:
        levels.append(_ansi(levels[-1], cut=False))
    for level in levels:
        most = 0
        collapse = lambda base: base.replace("'\"'\"'", "'").replace("'\\''", "'")   # with and without line continuations, each also with a quote inside single quotes collapsed ('a'\''b', 'a'"'"'b')
        for text in {form for base in (level, level.replace("\\\n", "")) for form in (base, collapse(base))}:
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
    for _, words in commands:
        if words in again:   # read once more with `}` as an argument: the shorter copy is not counted
            continue
        total += sum(1 for i, word in enumerate(words) if _is_git(word.text) and parse_push(words, i)
                     and LOOSE_PUSH.search(_probe(" ".join(w.source for w in words[i:]))))
    return total


def read_script(text, in_heredoc=False, live_comments=False, depth=0):
    """Reads a text as a shell script. A heredoc body is a script of its own (it may be fed to a shell), at any depth.
    A text that cannot be read whole (an apostrophe in a note) keeps the commands read before that point and is read line by line."""
    if depth > MAX_BODY_DEPTH:
        return _read_lines(text)
    commands, unread, readings, counts, inner = [], [], [], [], {}
    for eager in (True, False) if "#" in text else (True,):   # shells may disagree about a `#`: both readings are judged
        whole = Reader(text, in_heredoc=in_heredoc, live_comments=live_comments, eager_comments=eager)
        by_line = 0
        try:
            whole.read()
        except ValueError:
            lines = _read_lines(text)
            commands, unread, by_line = commands + lines.commands, unread + lines.unread, lines.pushes
        commands = commands + whole.commands
        for body in whole.bodies:
            if body not in inner:
                inner[body] = read_script(body[0], in_heredoc=True, live_comments=body[1], depth=depth + 1)
        readings.append(whole.commands)
        counts.append(max(by_line, _pushes(whole.commands) + sum(inner[body].pushes for body in whole.bodies)))
    for body in inner.values():
        commands, unread = commands + body.commands, unread + body.unread
    commands = list(dict.fromkeys(commands))
    # the two readings differ and the text shows more pushes than either reading found. Counted per reading: a push that both
    # readings found (as two different commands) must not stand in for one that neither of them read
    if len(readings) == 2 and readings[0] != readings[1] and len(LOOSE_PUSH.findall(_probe(text))) > max(counts):
        unread.append(text)
    return Reading(commands, unread, max(counts))


def _read_lines(text):
    """Line by line, each one alone. A quote left open on the line before is not known here, so a line may only look like a comment:
    a line that shows more `git ... push` than the pushes read from it is unread."""
    commands, unread, pos, pushes = [], [], 0, 0
    while pos < len(text):
        end = LINE_END.search(text, pos).end()
        if "git" in _probe(text[pos:end]):
            found, stop, counts = [], end, []
            for eager in (True, False) if "#" in text[pos:end] else (True,):
                line = Reader(text, pos, one_line=True, in_heredoc=True, live_comments=True, eager_comments=eager)
                try:
                    line.read()
                    found, stop = found + line.commands, max(stop, line.pos + line.shift + 1)
                    counts.append(_pushes(line.commands))
                except ValueError:
                    counts.append(0)
            found, end = list(dict.fromkeys(found)), stop
            if len(LOOSE_PUSH.findall(_probe(text[pos:end]))) > min(counts):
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


def _probe(text):
    """The letters a shell would see, for a quick 'is it there at all' test: quotes and backslashes resolved, braces and $IFS as blanks,
    and $'...' escapes resolved at every level of wrapping (the levels follow each other in the result)."""
    levels = [text.replace("\\\n", "")]
    while "$'" in levels[-1] and len(levels) <= MAX_QUOTING_DEPTH + 1:
        levels.append(_ansi(levels[-1], cut=False))
    levels = [level.replace("\0", " ") for level in levels] + [re.sub("\0[^']*", "", level) for level in levels if "\0" in level]   # a NUL: zsh ends the word there, bash ends the $'...' there and goes on behind the quote
    return re.sub(r"\$\{?IFS\}?|[{},]", " ", _unquoted(re.sub(r"\$(?=['\"])", "", "\n".join(levels))))


def _global_options(words, start, greedy=False):
    """words[start] is git. Returns (index of the first word that is not a global option, the -C folder, a config override, an alias or include given by -c).
    greedy: an option this guard does not know is taken to use the next word as its value, as git may."""
    i, repo_dir, override, defines = start + 1, None, False, False
    while i < len(words) and (words[i].text.startswith("-") or words[i].expands):
        t = words[i].text
        if t in GIT_GLOBAL_WITH_VALUE:
            value = words[i + 1].text if i + 1 < len(words) else ""
            if t == "-C":
                repo_dir = os.path.expanduser(value) if value and words[i + 1].source.startswith("~") else value
            if t == "-c":
                override = override or value.lower().startswith(CONFIG_OVERRIDE_PREFIXES)
                defines = defines or value.lower().startswith(CONFIG_DEFINES)
            if t in ("--git-dir", "--work-tree", "--namespace"):
                override = True
            i += 2
        else:
            if t.startswith(("--git-dir=", "--work-tree=", "--namespace=")):
                override = True
            unknown = greedy and t.startswith("-") and "=" not in t and t not in GIT_GLOBAL_FLAGS and not words[i].expands
            i += 2 if unknown else 1
    return i, repo_dir, override, defines


def _subtree_push(words, i):
    """words[i] is subtree. The index of its push word (`git subtree push --prefix=dist origin main` starts a real push), or i."""
    j = i + 1
    while j < len(words) and words[j].text != "push" and (words[j].text.startswith("-") or words[j - 1].text.startswith("-")):
        j += 1
    return j if j < len(words) and words[j].text == "push" else i


def _may_be_push(words, idx):
    """Whether a git command that did not read as a push may still be one: an unknown option that uses the next word as its value
    (`git --attr-source HEAD push`), a word the shell expands into a push (`git {push,origin,develop}`), or a word that holds more than
    the subcommand and is split again by eval or a remote shell (`eval git "push origin develop"`)."""
    if parse_push(words, idx, greedy=True) is not None:
        return True
    i = _global_options(words, idx)[0]
    if any(word.expands and "push" in _unquoted(word.source) + word.text for word in words[idx + 1:i]):
        return True
    return i < len(words) and words[i].text != "push" and words[i].text.split()[:1] == ["push"]


def parse_push(words, start, greedy=False):
    """words[start] is git. Returns a dict if this is the push subcommand, otherwise None."""
    i, repo_dir, override = _global_options(words, start, greedy)[:3]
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
            "all_or_mirror": all_or_mirror, "override": override, "hides": hides}


def judge(command, cwd):
    """A deny reason string, or None (pass)."""
    if (CONFIG_INJECT.search(command) or (OTHER_GIT_ENV.search(command) and "push" in _probe(command))) and _mentions_git(command):
        return "Blocked: a command with git config injection (--config-env, GIT_CONFIG_* env) cannot be judged for push."
    if ALIAS_DEFINE.search(command):
        return ALIAS_DEFINE_REASON
    alias_reason = alias_push_reason(command, cwd)
    if alias_reason:
        return alias_reason
    wild = _wild_escapes(command)
    if wild > 1 or (wild and re.search(r"git|push", _probe(command))):
        return "Blocked: $'...' texts with escapes that shells decode differently cannot be judged (two or more of them, or one next to git or push). Write the words out."
    if "git" not in _probe(command):
        return None
    try:
        return _read_reason(command, cwd)
    except TooManyClosers:   # git is in the command (checked above): nothing was read, so nothing can be let through
        return "Blocked: a command with this many `}` words is not read, and git is in it. Run the git command on its own."


def _read_reason(command, cwd):
    """The deny reason from reading the command as a script, or None."""
    reading = read_script(command)
    for where, words in reading.commands:
        reason = _command_reason(where, words, cwd)
        if reason:
            return reason
    return _hidden_reason(reading.unread[0]) if reading.unread else None


def _hidden_reason(text):
    return ("Blocked: a git push inside quotes, bash -c, an ssh string, an array or a line with mismatched quotes cannot be judged for its target: "
            "`%s`. Move the push out into a top-level command and retry." % text.strip()[:120])


MAX_QUOTING_DEPTH = 3
MAX_BODY_DEPTH = 40   # heredoc bodies nested deeper than this are read line by line
MAX_CLOSERS = 8   # a command with more `}` words than this is not read (each one is a second reading of the command)
TIME_BUDGET = 10   # seconds; a command that takes longer to judge is refused - a hook that runs out of time lets the command through
REJOINERS = ("eval", "ssh")   # these join their arguments with blanks and hand the result to a shell


def _holds_push(text, depth=0):
    """Whether a text, read as a shell script, starts a git push at any quoting depth (`eval 'git -c "a=b c" push'`).
    Too deep to read counts as yes when the words git and push are both there."""
    plain = _probe(text)
    if "git" not in plain or "push" not in plain:
        return False
    if RAW_PUSH.search(plain) or depth >= MAX_QUOTING_DEPTH:
        return True
    reading = read_script(text, in_heredoc=True)   # the outer shell has already replaced a `$x`, also inside this text's single quotes
    if reading.unread:
        return True
    for _, words in reading.commands:
        for idx, word in enumerate(words):
            if _is_git(word.text) and (parse_push(words, idx) is not None or _may_be_push(words, idx) or _global_options(words, idx)[3]):
                return True
            if word.text != text and _holds_push(word.text, depth + 1):
                return True
    return False


def _word_reason(text, cwd, depth):
    """A deny reason for what a word holds when a shell reads it as a script, or None. One line with a push is refused
    (`bash -c 'git push'`); several lines are judged like a heredoc body, each push by where it goes."""
    plain = _probe(text)
    if "git" not in plain or "push" not in plain:
        return None
    if "\n" not in text.replace("\\\n", ""):
        return _hidden_reason(text) if _holds_push(text) else None
    return _script_reason(text, cwd, depth)


def _script_reason(text, cwd, depth):
    """A deny reason for a text read as a script of its own, each push in it judged by where it goes, or None."""
    if depth >= MAX_QUOTING_DEPTH:
        return _hidden_reason(text)
    reading = read_script(text, in_heredoc=True)
    for where, words in reading.commands:
        reason = _command_reason(where, words, cwd, depth + 1, resolve=False)   # a quoted script may run somewhere else: the branch here says nothing
        if reason:
            return reason
    return _hidden_reason(reading.unread[0]) if reading.unread else None


def _command_reason(where, words, cwd, depth=0, resolve=True):
    """A deny reason for one simple command, or None. `where` is what Reader found around it."""
    texts = [word.text for word in words]
    for idx, text in enumerate(texts):
        reason = _word_reason(text, cwd, depth)
        if reason:
            return reason
        if not _is_git(text):
            continue
        push = parse_push(words, idx)
        if _global_options(words, idx)[3]:
            reason = ALIAS_DEFINE_REASON
        elif push is None:
            reason = _alias_reason(texts, idx, cwd)
            if not reason and _may_be_push(words, idx):
                reason = _hidden_reason(" ".join(texts))
        elif where == "=(" or (where == "$(" and not all(t in BEFORE_A_COMMAND or ASSIGNMENT.fullmatch(t) for t in texts[:idx])):
            reason = _hidden_reason(" ".join(texts))   # `$(echo git push) origin develop`: the words are data and run somewhere else
        else:
            reason = judge_push(push, cwd, " ".join(word.source for word in words), resolve)
        if reason:
            return reason
    head = next((t for t in texts if t not in BEFORE_A_COMMAND and not ASSIGNMENT.fullmatch(t)), "")
    if head in REJOINERS and len(texts) > texts.index(head) + 1:
        return _script_reason(" ".join(texts[texts.index(head) + 1:]), cwd, depth)
    return None


def _mentions_git(command):
    """Whether a git invocation is present, by shlex arguments (so quotes cannot hide it). Fail-closed True if unparsable."""
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return True
    return any(_is_git(t) for t in tokens)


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
            if tokens[j] == "-C" and j + 1 < len(tokens):
                repo_dir = tokens[j + 1]
            j += 2
        else:
            j += 1
    name = re.split(r"[()<>&;]", tokens[j])[0] if j < len(tokens) else ""
    if name in KNOWN_SUBCOMMANDS or not re.fullmatch(r"[A-Za-z][\w-]*", name):
        return None
    expansion = _git_alias(os.path.join(cwd or os.getcwd(), os.path.expanduser(repo_dir or "")), name)
    if expansion and (expansion.startswith("!") or re.search(r"(?<![\w/.-])push(?![\w./-])", expansion)):
        return "Blocked: `git %s` is an alias that can expand to a push (use git push directly instead of the alias)." % name
    return None


@functools.lru_cache(maxsize=None)   # a text is read more than once
def _git_alias(repo_dir, name):
    try:
        out = subprocess.run(["git", "-C", repo_dir, "config", "--get", "alias." + name],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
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
        return ("Blocked: a config override (-c push.*/remote.*/branch.*, --git-dir) with a push that has no refspec "
                "cannot be judged for its target: `%s`." % segment[:120])
    here = cwd or os.getcwd()
    # The substitution runs where the shell is, not in the -C folder.
    for repo_dir in [os.path.join(here, push["repo_dir"] or "")] * need_resolve + [here] * (CURRENT in named):
        resolved = resolve_targets(repo_dir, include_upstream=no_refspec)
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


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    cwd = payload.get("cwd") or os.getcwd()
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
                    "echo a" + " }" * 9 + "\nbash -c \"true\ngit push origin develop\ntrue\"", "echo a" + " }" * 9 + "\nx='\n'; git push origin develop; y='\n'",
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
    with _guard_env():   # the caller's extra names must not change the verdicts below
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
        _word_cases(check)
        _output_cases(check, on_feature)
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
