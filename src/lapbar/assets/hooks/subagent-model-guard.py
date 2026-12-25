#!/usr/bin/env python3
"""Subagent model guard (PreToolUse: Task | Agent | Workflow).

Background: a subagent that omits model inherits the parent (session) model as is. Model tier rules kept
recurring when they were only advice, so this blocks it at the harness level.

What it blocks is **omitted or unclear values**, **the top tier without owner approval** and **effort low** - a literal
opus / sonnet / haiku model passes (which of the three to use is left to the calling session), fable only together with an approval
mark inside that call (`[<owner>-approved: fable]`, where `<owner>` is env SUBAGENT_GUARD_OWNER and defaults to `owner`),
and effort must be medium or higher (rule 9).

Check rules:
  1. model and effort count only as **string literals at the top level of opts** - variables, ternaries, parenthesized
     expressions, nested objects (metadata.model), and values inside nested agent() calls are all denied. Values are read
     only at key positions found in the code with strings and comments blanked out (the text "model: 'opus'" inside a
     prompt string does not fool it). A comment before the value (`effort: /*j*/ 'high'`) is read as a literal.
  2. inherit and names outside the allow list are denied. Full model IDs (claude-haiku-4-5 and similar) are normalized
     to their family and get the same rules.
  3. Up to FABLE_MAX fable agent() **call sites** per Workflow script. One site inside a loop that runs N times cannot be
     counted statically - the run-count limit is left to the rule (rules/subagent-review.md) and to announcing the scale.
  4. fable only with a mark **inside that call** (prompt for Agent, inside the parentheses for agent(); a comment
     inside the parentheses counts too). The model could write the mark itself; that limit is known, and writing a mark
     without owner approval is treated as a rule violation.
  5. effort is a lowercase literal from EFFORTS. Levels above the cap EFFORT_CAP (default xhigh, set with env
     SUBAGENT_EFFORT_CAP - put it in settings.json env to cover every session) need a `[<owner>-approved: <level>]` mark
     inside that call.
  6. opts must be **one flat object literal, and the second of exactly two plain arguments** - JS reads opts by position, so
     `agent('p', undefined, {…})`, `agent({…})` and `agent(...a, {…})` hand over something else than the object in the text.
     An object chosen by a ternary (`c ? {…} : {…}`), spread (`...`), computed keys (`['effort']`), get/set, identifier
     escapes, and a shorthand or a method (quoted or not) named model or effort get a shape deny too, whether a literal precedes them or not
     (a later value overrides the earlier literal). agent may not be reached around its name: `o['agent']`, and eval,
     Function or globalThis anywhere in code except as an object key or a member name. `this` is refused as a whole (it is the
     global object, and `this.workflow` would run a script that is not read), and so is `constructor` except as the method of a class.
     A character outside ASCII that is no letter or digit is refused in code position: JS may read it as part of a name.
  7. fail-closed: a regex literal (a `/` where JS reads one: after an operator (a prefix ++ or -- too, a postfix one is
     followed by division), an opening bracket, `}`, a spread, the start of the script, a keyword such as return, the `)`
     that closes an if / while / for / with header, `let x`, `break label`, or an import line - a quote or
     a comment opener inside the regex would pair up with later text and hide an agent() in between; a `/` after any other
     identifier, a number, a string, `]` or any other `)` is read as division; as a safety net for any context the hook misreads,
     a `/` read as division is still denied when, at the next `/` on the same line, a string is open or an odd number of
     some quote was seen, or when that next `/` starts a comment glued to what stands before it (`a//`, `(a)/*`); on a line that
     starts with `/` below a list (`let a, b`) also when any comment starts there or a brace is unpaired - _division_error),
     a backslash in code position (a regex body with
     escaped slashes would open a comment; an identifier escape renames a key), a newline inside a quoted string (a JS syntax
     error; the same hiding trick across lines), a unicode line separator (U+2028 / U+2029) anywhere and an HTML-style
     comment (`<!--`, `-->`) or a hashbang (`#!`) in code position (JS treats them as line ends and comments, the hook would not),
     an unclosed string, comment or `${`, an unreadable scriptPath, and internal hook exceptions are all denied. Every character JS skips as a
     blank (NBSP, VT, FF, U+3000, BOM and the rest of JS_BLANKS) is read as a space, so none of them can hide a later key from the checks.
     Every source a Workflow call names is checked: script, scriptPath (`~` expanded, a relative path from the session cwd), and
     for a saved name each existing `workflows/<name>.js` under `~/.claude`, the Claude home this hook is installed in,
     `$CLAUDE_CONFIG_DIR` when the session sets it (a per-account config folder holds its own `workflows/`) and
     `<cwd>/.claude` (none = built in, passes). A script, scriptPath or name that is not a string is denied.
  8. deny text = reason + where to fix + one short GUIDE line. Detailed rules live in rules/subagent-review.md.
  9. effort has a floor: `low` is denied for every model (EFFORT_MIN = medium). In a trial a haiku run at low effort ignored
     its output instructions (the numbers were right), and one rule for all tiers is simpler than a per-tier window, so the
     floor applies to opus and sonnet too. haiku itself needs no mark (the 0.2.0 approval mark and role mode are gone). A
     SUBAGENT_EFFORT_CAP below the floor is raised to the floor. Old marks left in a call are harmless text.
 10. The owner name inside the marks comes from env SUBAGENT_GUARD_OWNER (default `owner`, so the default mark is
     `[owner-approved: fable]`); a value left as a `<placeholder>` counts as unset. Put it in settings.json env so it
     reaches every session.
 11. The checks are linear in the script size (one prefix depth table per text, and calls inside the arguments of other calls only
     CALLS_MAX_DEEP levels deep, because every level reads its arguments again); the self-test asserts that a 1500-key
     schema passes in under 2 seconds and that a 40,000-character comment inside opts and 1,000 nested calls are denied in under 1,
     because a hook that outruns the harness timeout is skipped, not denied.

`python3 subagent-model-guard.py --self-test` = regression cases (must_contain in the self-test is reason-only text that is not in GUIDE).
 11. workflow('name') and workflow({scriptPath: '…'}) inside a script are followed: the target file is read and checked
     the same way (a name that is not a saved workflow is a built-in - nothing to read). A target that is not one string
     literal or one flat object literal (rule 6), a `workflow` alias, an unreadable file, or nesting deeper than NESTED_MAX is denied.
"""
import json
import os
import re
import sys

GUIDE = (
    "Rules: model is an opus / sonnet / haiku literal (no omission, inherit, or variables) - which of the three is left to the calling session "
    "(read and judge = opus, collection, parsing and allowed-command procedures = sonnet, aggregation the parent verifies mechanically = haiku). "
    "fable only when the owner approved it for that task - a '[<owner>-approved: fable]' mark inside that call (up to 2 sites per workflow). "
    "effort is a literal too (medium/high/xhigh - low is denied, max needs a '[<owner>-approved: max]' mark - work agents high, mechanical collection medium, judge/critic xhigh. omitted = inherits the session effort). "
    "<owner> = env SUBAGENT_GUARD_OWNER, default 'owner'. "
    "Limits differ by plan, so check /usage first. Details = ~/.claude/rules/subagent-review.md"
)

TIERS = ("fable", "opus", "sonnet", "haiku")
FABLE_MAX = 2                      # cap on fable agent() call sites in one Workflow script
OWNER_ENV = "SUBAGENT_GUARD_OWNER"   # name inside the approval marks ([<owner>-approved: …]). A team member puts their own name in settings.json env
OWNER_DEFAULT = "owner"
EFFORTS = ("low", "medium", "high", "xhigh", "max")   # lowest first. Agent/Task effort and workflow agent() effort: must be one of these as a literal
EFFORT_MIN = "medium"              # levels below this (low) are denied for every model (in a trial a low-effort run ignored its output instructions; one rule for all tiers)
EFFORT_CAP_DEFAULT = "xhigh"       # levels above this (max) need the mark ([owner-approved: max]) inside that call. Set with env SUBAGENT_EFFORT_CAP (a value below the floor is raised to the floor)

AGENT_CALL = re.compile(r'(?<![\w$])agent\s*\(')  # x.agent( also counts as a call and gets the same checks
# agent used outside a call (alias assignment, argument, property access) hides call sites, so deny (2026-10-22 security review).
AGENT_ALIAS = re.compile(r'(?<![\w$])agent\b(?!\s*\()')
# eval, Function and globalThis reach agent without naming it, and an alias (`const g = globalThis`) works as well as a call, so the bare word is enough
# to deny. `.eval` is a property of something else; `...globalThis` is a spread of the value, not a property.
NOT_MEMBER = r'(?:(?<![\w$.])|(?<=\.\.\.))'
DYNAMIC_WORD = re.compile(NOT_MEMBER + r'(?:eval|Function|globalThis)(?![\w$])')
# `this` at the top of a script is the global object, and every use of it can hand eval, Function or workflow on under another name
# (this.eval, this['eval'], const t = this, this.valueOf(), this.self). A list of names does not close that and a workflow script has no
# use for the word, so it is refused as a whole. `o.this` is a property of something else.
THIS_WORD = re.compile(NOT_MEMBER + r'this(?![\w$])')
# .constructor of any function is Function, so the word is refused as a member of anything, as a name that is destructured or kept
# (`{constructor: F} = f`, `{constructor} = f`) and in quotes (o['constructor'], {'constructor': F}). What stays is the method of a class:
# `constructor(` with no dot before it.
CONSTRUCTOR_WORD = re.compile(r'\.\s*constructor(?![\w$])|(?<![\w$])constructor(?![\w$])(?!\s*\()')
# `with (f) { constructor('…')() }` puts the members of an object in scope, so a name needs no dot before it. Strict code has no `with` at all.
WITH_STATEMENT = re.compile(NOT_MEMBER + r'with\s*\(')
# an escape in a quoted name, as JS reads it: a line continuation, \\x61, \\u0061, \\u{61}, an octal one, or a backslash before any other letter
JS_ESCAPE = re.compile(r'\\(?:(\r\n|[\n\r])|x([0-9A-Fa-f]{2})|u([0-9A-Fa-f]{4})|u\{([0-9A-Fa-f]+)\}|([0-3][0-7]{0,2}|[4-7][0-7]?)|(.))', re.DOTALL)
JS_ESCAPE_LETTERS = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}
BRACKET_AGENT = re.compile(r'\[\s*agent\s*\]')                       # o[agent] - the name in quotes is QUOTED_BRACKET, read from the original
QUOTED_BRACKET = re.compile(r"""\[\s*(['"`])([ \r\n]*)\1\s*\]""")    # ['…'] in the blanked code (the content is blanks of the same length; a line continuation leaves a newline)
# workflow('name') / workflow({scriptPath: '…'}) runs another script whose agent() calls never pass through this hook, so its target is read and checked too.
WORKFLOW_CALL = re.compile(NOT_MEMBER + r'workflow\s*\(')
WORKFLOW_ALIAS = re.compile(NOT_MEMBER + r'workflow\b(?!\s*\()')
NESTED_MAX = 3                     # workflow() nesting depth the hook follows (the runtime allows one level)
CALLS_MAX_DEEP = 8                 # agent() inside the arguments of agent() (or workflow() of workflow()): the time and memory of the checks grow with this depth
LITERAL = re.compile(r"""\s*(['"`])([A-Za-z0-9_.\-]+)\1""")         # string literal in a value position
REGEX_PREV = set("(,=:[!&|?{};+-*/%<>~^.")                          # a `/` after one of these is a regex literal, not division (`.` = after a spread, + and - unless postfix)
REGEX_KEYWORDS = {"return", "typeof", "case", "in", "of", "void", "delete", "instanceof", "new", "throw", "yield", "await", "else", "do", "default",
                  "extends", "break", "continue", "debugger"}      # a `/` after one of these words is a regex too (not after `.word`, which is a property)
NO_VALUE_WORDS = ("let", "var", "break", "continue")                 # the word after one of these is a new name or a label, which nothing can divide
SLASH_OR_LINE_END = re.compile(r"[/\n\r]")
WORD_WINDOW = 16                                                     # characters read back to see whether one of these words comes right before (longer than any of them)
CONTROL_WORDS = {"if", "while", "for", "with"}                      # a `/` after the `)` that closes one of these headers is a regex, after any other `)` division
LINE_SEPARATORS = (" ", " ")                              # JS line terminators besides LF and CR - never needed in a script, so fail-closed
# ECMAScript WhiteSpace besides tab and space: VT, FF, NBSP, BOM and the other Zs characters. In code position each one becomes a plain space, so that after
# blank_strings_and_comments every blank is one of CODE_BLANKS and the scans below cannot disagree about what a blank is (issue #8). Not str.isspace or \s:
# those miss U+FEFF and add U+001C to U+001F and U+0085, which JS rejects.
JS_BLANKS = frozenset("\x0b\x0c\u00a0\ufeff\u1680\u202f\u205f\u3000") | frozenset(chr(c) for c in range(0x2000, 0x200B))
CODE_BLANKS = " \t\r\n"
OPT_KEYS = ("model", "effort")                                       # keys that must be literals at the top level of agent() opts
TARGET_KEYS = ("scriptPath",)                                        # the same for the object form of workflow()
CLAUDE_HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the Claude home this hook is installed in (<home>/hooks/<this file>)
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"   # the config folder of this session when it is not ~/.claude (hooks inherit the session env)
QUOTED_KEY = re.compile(r"""(['"`])([ \r\n]*)\1\s*:""")              # a quoted key in the blanked code (its content is blanks of the same length; a line continuation leaves a newline)
PLAIN_KEY = re.compile(r"""\s*(?:[\w$]+|(['"])[ \r\n]*\1)\s*:""")      # `key:` or `'key':` at the head of a property
SHORTHAND = re.compile(r"\s*([\w$]+)\s*$")                           # {effort} = the variable effort passed under its own name
ACCESSOR = re.compile(r"\s*(?:get|set)\b\s*[\w$'\"]")                # get x() / set 'x'()
NESTED_ACCESSOR = re.compile(r"(?<![\w.$])(?:get|set)\s+[\w$]+\s*\(")     # the same at any depth of the object
# x() / async x() / *x() / 'x'(), matched on text without leading blanks. Two `\s*` with only optional parts between them would take quadratic time on a long
# comment (blanks here), so each `\s*` follows something that must match.
METHOD = re.compile(r"""(?:async\b\s*)?(?:\*\s*)?(?:([\w$]+)|(['"])([ \r\n]*)\2)\s*\(""")


def owner():
    """Name inside the approval marks - env SUBAGENT_GUARD_OWNER, or the default when it is empty or still a <placeholder>."""
    v = os.environ.get(OWNER_ENV, "").strip()
    if not v or (v.startswith("<") and v.endswith(">")):
        return OWNER_DEFAULT
    return v


def fable_mark():
    return "[%s-approved: fable]" % owner()   # fable approval mark - must be inside that call (prompt for Agent)


def effort_mark(level):
    return "[%s-approved: %s]" % (owner(), level)   # mark for an effort level above the cap (same shape as the fable mark)


def deny(reason):
    json.dump({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }, sys.stdout)
    sys.exit(0)


# ----------------------------------------------------------------------------- reading the source

def _full_path(path, cwd):
    """scriptPath as the file to open: `~` expanded, a relative path taken from the session cwd (the hook process may run somewhere else)."""
    return os.path.join(cwd or os.getcwd(), os.path.expanduser(path))


def _saved_workflow_files(name, cwd):
    """Every existing file a saved workflow name can mean: ~/.claude, the Claude home this hook is installed in, the session's
    own config folder ($CLAUDE_CONFIG_DIR, when set) and the project."""
    found = {}
    session_home = (os.environ.get(CONFIG_DIR_ENV) or "").strip()
    homes = [os.path.expanduser("~/.claude"), CLAUDE_HOME, os.path.join(cwd or os.getcwd(), ".claude")]
    if session_home:
        homes.append(_full_path(session_home, cwd))
    for home in homes:
        path = os.path.join(home, "workflows", name + ".js")
        if os.path.isfile(path):
            found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def read_script(tool_input, cwd=None):
    """([(text, source)], error) - every script this input can run. cwd = the session cwd from the payload.

    The runtime takes scriptPath over script and name, but the order is not this hook's to rely on: whatever is given is read, and one bad
    script is enough to deny. An empty list means nothing to check (a built-in workflow); an error is the deny reason.
    """
    for key in ("script", "scriptPath", "name"):
        value = tool_input.get(key)
        if value is not None and not isinstance(value, str):
            return [], "%s must be a string (got %s) - the hook cannot read other shapes" % (key, type(value).__name__)
    files = []
    if tool_input.get("scriptPath"):
        files.append((_full_path(tool_input["scriptPath"], cwd), "scriptPath"))
    if tool_input.get("name"):
        files += [(path, "name:" + path) for path in _saved_workflow_files(tool_input["name"], cwd)]
    found = [(tool_input["script"], "script")] if tool_input.get("script") else []
    for path, source in files:
        try:
            with open(path, encoding="utf-8") as fh:
                found.append((fh.read(), source))
        except (OSError, ValueError) as e:                      # ValueError: not UTF-8, or a NUL in the path
            return [], "cannot read %s (%s): %s" % (source.split(":")[0], e.__class__.__name__, path)
    return found, None


# ----------------------------------------------------------------------------- extracting the code region

class _Before:
    """What stands before the next character of code - enough to tell a division from a regex literal (issue #8, third round)."""

    def __init__(self):
        self.last = None          # last non-blank character of code (a string counts as its closing quote)
        self.newline = False      # a line ended since then (a comment with a newline counts, as in JS)
        self.word = ""            # the word just before, "" after any other token
        self.word_open = False    # the next letter continues that word (a blank, a comment, a string or ${ closes it)
        self.prev_word = ""       # the word right before that word (`for await (`, `let hits`)
        self.prev_char = None     # the character before that word
        self.is_name = False      # that word follows a dot, so it is a property name and not a keyword (`cfg.default / 2`)
        self.dots = 0             # dots in a row: `...typeof` is a keyword
        self.number_dot = False   # the dot ends a number: `1. in x` is a keyword too
        self.sign_at = -2         # offset of an unpaired + or - (its neighbour makes it ++ or --)
        self.sign_value = False   # did a value stand before that sign, on the same line
        self.postfix = False      # the last token is a postfix ++ or --, so a `/` after it divides
        self.parens = []          # per open `(`: did an if / while / for / with precede it
        self.header = False       # did the last `)` close such a header
        self.quoted = ""          # the word before the last string (`from 'x'`)

    def gap(self, newline=False):
        self.word_open = False
        self.newline = self.newline or newline

    def quote(self, c):
        """A string starts (its content is not code, so the closing quote is the token that stays)."""
        self.quoted = self.word
        self.token(c, -2)

    def token(self, c, at):
        """A non-blank character of code at offset at."""
        if c in "+-":
            self._sign(c, at)
        elif c == ".":
            self.dots = self.dots + 1 if self.last == "." else 1
            self.number_dot = self.word_open and self.word[:1].isdigit()
        elif c == "(":
            self.parens.append((self.word in CONTROL_WORDS and not self.is_name) or (self.word == "await" and self.prev_word == "for"))
        elif c == ")":
            self.header = self.parens.pop() if self.parens else False
        if not (c.isalnum() or c in "_$"):
            self.word, self.word_open = "", False
        elif self.word_open:
            self.word += c
        else:
            self.prev_word, self.prev_char = self.word, self.last
            self.is_name = self.last == "." and self.dots == 1 and not self.number_dot
            self.word, self.word_open = c, True
        self.last, self.newline = c, False

    def _sign(self, c, at):
        if self.last == c and self.sign_at == at - 1:                # the second half of ++ or --
            self.postfix, self.sign_at = self.sign_value, -2
        else:
            self.sign_value, self.sign_at, self.postfix = not self.regex_next() and not self.newline, at, False

    def regex_next(self):
        """A `/` here cannot divide, so JS reads a regex literal."""
        if self.last is None or self.last in REGEX_PREV:
            return not (self.last in ("+", "-") and self.postfix)
        if self.last == ")":
            return self.header
        if self.last in ("'", '"'):
            return self.newline and self.quoted in ("from", "import")   # an import ends with its line
        return self.word in REGEX_KEYWORDS and not self.is_name or self.prev_word in NO_VALUE_WORDS and bool(self.word)

    def maybe_regex(self):
        """A division unless the word before ends a list of declarations without a value (`let a, b` + newline: JS ends the statement there)."""
        return self.newline and bool(self.word) and self.prev_char == ","


def _open_after(text):
    """True when a string that starts in text (code) is still open at its end."""
    quote, i = "", 0
    while i < len(text):
        c = text[i]
        if quote and c == "\\":
            i += 1
        elif quote:
            quote = "" if c == quote else quote
        elif c in "'\"`":
            quote = c
        i += 1
    return bool(quote)


def _brackets_differ(body):
    """True when a regex with this body would leave the hook with other open braces or brackets than JS. JS refuses an unpaired paren unless a class ([(]) holds it."""
    pairs = {"{": "}", "[": "]", "(": ")"} if "[" in body else {"{": "}"}
    waiting = []
    for c in body:
        if c in pairs:
            waiting.append(pairs[c])
        elif c in "}])" and (c in pairs.values() or c != ")") and (not waiting or waiting.pop() != c):
            return True
    return bool(waiting)


def _division_error(src, i, maybe_regex):
    """Safety net for a `/` at src[i] that is read as division, in case JS reads a regex there. Why it is refused, or None.

    A regex ends at a `/` on its own line, and the hook is back in step with JS when it reaches that `/` in code state. So the text up to the next
    `/` is refused when a string is open at that point, when it holds an odd number of any quote, or when that `/` opens a comment glued to what
    stands before it. Where the statement may have ended before src[i] (maybe_regex) any comment there and any unpaired bracket is refused too.
    """
    end = SLASH_OR_LINE_END.search(src, i + 1)
    if not end or end.group() != "/":
        return None
    body, comment = src[i + 1:end.start()], src[end.end():end.end() + 1] in ("/", "*")
    if any(body.count(q) % 2 for q in "'\"`") or _open_after(body):
        return ("a `/` read as division is followed on the same line by an unpaired quote and another `/` - "
                "if that is a regex literal switch to new RegExp('…'); if it is division, move the string or the second `/` to its own line")
    if comment and body[-1:] not in JS_BLANKS and body[-1:] not in CODE_BLANKS:
        return ("a comment opener (// or /*) glued to a word or a bracket after a division on the same line looks like a regex closing - "
                "put a space before the comment, or switch to new RegExp('…')")
    if maybe_regex and (comment or _brackets_differ(body)):
        return ("a line that starts with `/` after a list (`let a, b`) can be a regex literal, and the hook cannot tell - "
                "end the statement above with `;` and use new RegExp('…'), or keep the division on one line")
    return None


def _refuse_unreadable(src, i, c, before):
    """Raise ValueError for code the hook cannot read the way JS does. c = src[i], in code state and not the start of a comment."""
    if c == "/":
        sure = before.regex_next()
        error = _division_error(src, i, before.maybe_regex()) if not sure or before.last in ("+", "-") else None
        if error:
            raise ValueError(error)
        if sure:
            # a quote or a comment opener inside a regex would open string or comment state, and when later text closes that state again,
            # every agent() in between is blanked and escapes the check
            raise ValueError("a regex literal (/…/) cannot be read by the hook - switch to new RegExp('…')")
    if c == "\\":
        # legal JS has no backslash in code position: it is a regex body (`/a\/\//` - the escaped slashes would
        # open a line comment and hide the rest of the line) or an identifier escape (`\\u006d`); both are unreadable here
        raise ValueError("a backslash outside strings and comments (a regex literal with an escaped slash, or an identifier escape) cannot be read - use new RegExp('…')")
    if c == "#" and src.startswith("#!", i):
        # JS reads a first line that starts with #! as a comment; anywhere else in code it is a syntax error
        raise ValueError("a hashbang line (#!) cannot be read by the hook - remove it, a workflow script does not need one")
    if c == "<" and src.startswith("<!--", i):
        raise ValueError("an HTML-style comment (<!--) in code position cannot be read - remove it")
    if c == "-" and src.startswith("-->", i):
        raise ValueError("an HTML-style comment (-->) in code position cannot be read - remove it (write `a-- > b` with the operator spaced)")
    if c.isspace() and c not in CODE_BLANKS:
        raise ValueError("a control character (U+%04X) in code position is not a blank in JS - remove it" % ord(c))
    if ord(c) > 127 and not c.isalnum():
        # JS takes a combining mark, a connector (U+203F), U+00B7 and the zero-width joiners as part of a name; here a word would end there,
        # and the two would disagree about which word stands before a `/` or a key. No JS operator is outside ASCII, so nothing is lost.
        raise ValueError("a character outside ASCII that is no letter or digit (U+%04X) in code position cannot be read the way JS reads it - "
                         "keep it inside strings and comments" % ord(c))


def blank_strings_and_comments(src):
    """Return (text of the same length with string and comment contents replaced by spaces, end state).

    Newlines are kept so line numbers and offsets match the original 1:1. Inside a template literal, ${ … } is code and stays as is (nested
    braces are tracked; one that never closes ends in template state). Regex literals are not parsed: a `/` where JS reads a regex raises
    ValueError (_Before.regex_next), because a quote or a comment opener inside the regex would pair up with later text and hide the code in
    between, and a `/` read as division still has to pass _division_error. A newline inside a ' or " string is a JS syntax error and raises too, as do
    U+2028 / U+2029 anywhere and what _refuse_unreadable names. Every other character JS skips as a blank (JS_BLANKS) comes out as a plain
    space, so the only blanks in the result are CODE_BLANKS.
    """
    if any(sep in src for sep in LINE_SEPARATORS):
        raise ValueError("a unicode line separator (U+2028 / U+2029) ends a line in JS but not here - remove it")
    out, i, state = [], 0, "code"
    stack = []            # brace depth of each code level entered through ${ inside a template
    before = _Before()
    while i < len(src):
        c, nxt = src[i], src[i + 1:i + 2]
        if state == "code":
            if c == "/" and nxt in ("/", "*"):
                state = "line" if nxt == "/" else "block"
                before.gap(); out.append("  "); i += 2; continue
            c = " " if c in JS_BLANKS else c
            _refuse_unreadable(src, i, c, before)
            if c in CODE_BLANKS:
                before.gap(c in "\n\r")
            elif c in "'\"`":
                state = c; before.quote(c)                           # the quote itself stays in the text (to track literal positions)
            elif c == "}" and stack and stack[-1] == 0:
                state = "`"; stack.pop(); before.token(c, i)
            else:
                if stack and c in "{}":
                    stack[-1] += 1 if c == "{" else -1
                before.token(c, i)
            out.append(c); i += 1
        elif state == "line":
            if c in "\n\r":                                          # JS ends a line comment at CR too
                state = "code"; before.gap(True)
            out.append(c if state == "code" else " "); i += 1
        elif state == "block":
            if c == "*" and nxt == "/":
                state = "code"; out.append("  "); i += 2; continue
            before.gap(c in "\n\r")
            out.append(c if c == "\n" else " "); i += 1
        elif c == "\\":                                              # string states (' " `) from here on
            crlf = src.startswith("\r\n", i + 1)                     # CRLF line continuation inside a string
            out.append("  \n" if crlf else " \n" if nxt == "\n" else "  "); i += 3 if crlf else 2
        elif state == "`" and c == "$" and nxt == "{":
            stack.append(0); state = "code"; before.token("{", i); out.append("${"); i += 2
        elif state != "`" and c in "\n\r":
            # a JS syntax error - a quote inside a regex literal that opened string state would carry it across lines and hide an agent()
            raise ValueError("newline inside a quoted string - an unclosed string, or a quote inside a regex literal (/…/); switch to new RegExp('…')")
        else:
            out.append(c if c == state or c == "\n" else " "); i += 1
            if c == state:
                state = "code"; before.token(c, -2)
    return "".join(out), "`" if stack else state


_DEPTH_CACHE = {}   # text -> (brace, paren, bracket) depth per prefix length. Recounting per character is quadratic: a 1500-key (about 30 KB) schema took 17 seconds


def _depth_table(text):
    t = _DEPTH_CACHE.get(text)
    if t is None:
        t = [(0, 0, 0)]
        b = p = k = 0
        for ch in text:
            if ch == "{": b += 1
            elif ch == "}": b -= 1
            elif ch == "(": p += 1
            elif ch == ")": p -= 1
            elif ch == "[": k += 1
            elif ch == "]": k -= 1
            t.append((b, p, k))
        _DEPTH_CACHE[text] = t
    return t


def _depths_at(text, idx):
    """(brace, paren, bracket) depth of text[:idx] - one table per text, then a lookup."""
    return _depth_table(text)[idx]


def _literal_value(code, raw, pos):
    """If the value starting at pos (after the colon of model:) is **a single string literal**, return it, else None.

    Only , } or the end may follow the literal - an expression like 'opus' ? 'haiku' : 'sonnet' is not a literal.
    Whitespace and comments before the value are skipped in the blanked code (comment = spaces), and the value is read
    from the original starting at the quote (effort: /*j*/ 'high' is a literal too).
    """
    q = pos
    while q < len(code) and code[q] in CODE_BLANKS:
        q += 1
    m = LITERAL.match(raw, q)
    if not m:
        return None
    tail = code[m.end():].lstrip()
    if tail and tail[0] not in ",}":
        return None
    return m.group(2)


def _after_separator(text, idx):
    """True when the first non-blank character before text[idx] is `{` or `,` - a key position. `c ? model : 'x'` is not one."""
    j = idx - 1
    while j >= 0 and text[j] in CODE_BLANKS:
        j -= 1
    return j >= 0 and text[j] in "{,"


def _key_ends(code, script, start, end, key):
    """End offsets (relative to start) of every top-level `key:` / 'key': inside code[start:end] - brace depth 1, paren and bracket depth 0, right after `{` or `,`."""
    args = code[start:end]
    bare = re.compile(r"(?<![\w.$])%s\s*:" % key)                 # $effort: and o.effort : are not this key
    quoted = re.compile(r"""(['"`])\s{%d}\1\s*:""" % len(key))
    ends = []
    for km in bare.finditer(args):
        if _depths_at(args, km.start()) == (1, 0, 0) and _after_separator(args, km.start()):
            ends.append(km.end())
    for qm in quoted.finditer(args):
        if (script[start + qm.start() + 1: start + qm.start() + 1 + len(key)] == key and _depths_at(args, qm.start()) == (1, 0, 0)
                and _after_separator(args, qm.start())):
            ends.append(qm.end())
    return ends


def _raw_string(code, script, pos):
    """The ' / " / ` literal that starts at pos in the blanked code (blanks skipped), with no escape and no ${} -> (value, end after the quote), else (None, pos)."""
    q = pos
    while q < len(code) and code[q] in CODE_BLANKS:
        q += 1
    if q >= len(code) or code[q] not in "'\"`":
        return None, pos
    close = code.find(code[q], q + 1)
    if close < 0 or code[q + 1:close].strip(" ") or "\\" in script[q + 1:close]:   # blanked content is spaces; a newline, ${ or a backslash leaves other characters
        return None, pos
    return script[q + 1:close], close + 1


def _top_level(text, token, begin=0):
    """Offsets of token in text at depth 0 (outside every bracket)."""
    return [i for i in range(begin, len(text)) if text.startswith(token, i) and _depths_at(text, i) == (0, 0, 0)]


def _key_raw_string(code, script, start, end, key):
    """(status, value) of a top-level key whose value must be one plain string literal (paths, names) - status in ok | missing | not a string literal."""
    ends = _key_ends(code, script, start, end, key)
    if not ends:
        return "missing", None
    value, vend = _raw_string(code, script, start + max(ends))
    if value is None:
        return "not a string literal", None
    tail = code[vend:end].lstrip()
    if tail and tail[0] not in ",}":
        return "not a string literal", None
    return "ok", value


def _opt_literal(code, script, start, end, key):
    """Value of the **top-level** `key:` (or 'key':) of opts inside the agent() parentheses (code[start:end]) -> (status, value), status in missing | expr | ok.

    Top level = brace depth 1, paren and bracket depth 0. The same key in nested objects or nested calls is ignored (= missing). If the key repeats, the last one wins, as in JS.
    A quoted key looks like `'     ':` (spaces as long as the key) in the blanked code, so the name is confirmed in the original.
    """
    ends = _key_ends(code, script, start, end, key)
    if not ends:
        return "missing", None
    val = _literal_value(code, script, start + max(ends))
    if val is None:
        return "expr", None
    return "ok", val


ESCAPED_KEY = "an escape sequence inside a quoted key ('eff\\u006frt') cannot be read"


def _property_error(prop, raw, keys):
    """Why one top-level property of an object literal can hide or override the literal value of one of keys, or None. prop = blanked code, raw = the original."""
    lead = len(prop) - len(prop.lstrip())
    if PLAIN_KEY.match(prop):
        quoted = QUOTED_KEY.match(prop.lstrip())
        if quoted and "\\" in raw[lead: lead + quoted.end()]:
            return ESCAPED_KEY
        return None
    if not prop.strip():
        return None                                                  # after a trailing comma
    if _top_level(prop, "..."):
        return "spread (...) lets a later value override the earlier literal"
    if re.match(r"[\s*]*(?:(?:async|get|set)\b[\s*]*)?\[", prop):
        return "a computed key (['effort']) cannot be read"
    if ACCESSOR.match(prop):
        return "get/set methods cannot be read"
    short = SHORTHAND.match(prop)
    if short:
        return "shorthand ({%s}) is a variable and cannot be read" % short.group(1) if short.group(1) in keys else None
    method = METHOD.match(prop.lstrip())
    if method:
        name = method.group(1) or raw[lead + method.start(3): lead + method.end(3)]   # a quoted name is blank in prop
        if "\\" in name:
            return ESCAPED_KEY
        if name not in keys:
            return None
    return "a method, or another property the hook cannot read, may override the literal - write `key: 'value'`"


def _object_error(args, raw_args, open_at, keys):
    """Why the object literal at args[open_at] is not flat, or not the last thing in args, else None. A trailing comma may follow."""
    close = next((i for i in range(open_at + 1, len(args)) if args[i] == "}" and _depths_at(args, i + 1) == (0, 0, 0)), None)
    if close is None:
        return "the object is not closed"
    if args[close + 1:].strip() not in ("", ","):
        return "another expression after the opts object"
    body, raw_body = args[open_at + 1:close], raw_args[open_at + 1:close]
    if NESTED_ACCESSOR.search(body):
        return "get/set methods cannot be read"
    head = 0
    for comma in _top_level(body, ",") + [len(body)]:
        err = _property_error(body[head:comma], raw_body[head:comma], keys)
        if err:
            return err
        head = comma + 1
    return None


def _opts_shape(code, script, start, end):
    """If the opts inside the agent() parentheses is not **one flat object literal in the second position**, return the reason, else None.

    Every form where the runtime value could differ from the literal the hook read is rejected (fail-closed): more than one top-level object literal (c ? {…} : {…}),
    another expression before or after the object (c ? X : {…}, {…}.x), an object that is not the second argument (JS reads opts by position: exactly one
    comma before it, and no spread that could shift it), and the properties _property_error refuses.
    `${` (an expression in a prompt template literal) is not an object. If there is no object at all (opts omitted, a variable), it is left here and missing reports it.
    """
    args = code[start:end]
    opens = [i for i in _top_level(args, "{") if not (i > 0 and args[i - 1] == "$")]
    if not opens:
        return None
    if len(opens) > 1:
        return "%d object literals in the opts position (chosen by a ternary) - use only one" % len(opens)
    before = args[:opens[0]]
    commas = _top_level(before, ",")
    if before[(commas[-1] + 1) if commas else 0:].strip(CODE_BLANKS + "."):
        return "another expression before the opts object (c ? X : {…} form)"
    if len(commas) != 1 or _top_level(before, "..."):
        return "opts is not the second argument - call agent(prompt, opts) with two plain arguments and no spread"
    return _object_error(args, script[start:end], opens[0], OPT_KEYS)


def _js_text(raw):
    """The text JS reads from the inside of a quoted string: 'ag\\x65nt', 'ag\\u{65}nt', 'ag\\145nt' and a name cut by a line continuation are all agent."""
    def one(m):
        if m.group(1) is not None:
            return ""
        for group in (2, 3, 4):
            if m.group(group):
                return chr(min(int(m.group(group), 16), 0x10FFFF))
        if m.group(5):
            return chr(int(m.group(5), 8))
        return JS_ESCAPE_LETTERS.get(m.group(6), m.group(6))
    return JS_ESCAPE.sub(one, raw) if "\\" in raw else raw


def _dynamic_access(code, script):
    """Offset of the first place that can reach agent without naming it in a call (eval, Function, globalThis, `this`, constructor, a `with` block, o['agent'],
    o[agent] - a quoted name is compared as JS reads it, escapes resolved), else None."""
    hits = [m.start() for pattern in (BRACKET_AGENT, THIS_WORD, CONSTRUCTOR_WORD, WITH_STATEMENT) for m in pattern.finditer(code)]
    hits += [m.start() for m in QUOTED_KEY.finditer(code) if _js_text(script[m.start(2):m.end(2)]) == "constructor"]   # {'constructor': F} = f
    for m in DYNAMIC_WORD.finditer(code):
        if not (_after_separator(code, m.start()) and code[m.end():].lstrip()[:1] == ":"):   # {eval: …} is a key; `c ? eval : x` is the value
            hits.append(m.start())
    for m in QUOTED_BRACKET.finditer(code):
        name = _js_text(script[m.start(2):m.end(2)])
        if name == "constructor":                                    # in any place: [x]['constructor'] and ['constructor'].map(k => f[k]) both lead there
            hits.append(m.start())
        if name != "agent":
            continue
        head = code[:m.start()].rstrip()
        word = re.search(r"\.?[\w$]*$", head[-WORD_WINDOW:]).group(0)   # `.of` is a property name, not the keyword
        access = head[-1:] and (head[-1] in ")]}.'\"`" or (word and word not in REGEX_KEYWORDS))   # after a value it is an access, elsewhere an array literal
        if access or (_after_separator(code, m.start()) and code[m.end():].lstrip()[:1] == ":"):    # {['agent']: run} = this
            hits.append(m.start())
    return min(hits) if hits else None


def _call_spans(code, pattern, name):
    """[(line, start, end)] of the arguments of every call pattern finds in the blanked code; end = its `)`, or len(code) when unbalanced.

    One pass pairs the parens of the whole code. Raises ValueError when calls sit in each other's arguments more than CALLS_MAX_DEEP levels deep:
    the callers read the arguments of every call from the start, so without a limit nested calls would take quadratic time and memory.
    """
    closers, waiting = {}, []
    for paren in re.finditer(r"[()]", code):
        if paren.group() == "(":
            waiting.append(paren.end())
        elif waiting:
            closers[waiting.pop()] = paren.start()
    spans, outer = [], []
    line, counted = 1, 0
    for m in pattern.finditer(code):
        line, counted = line + code.count("\n", counted, m.start()), m.start()
        while outer and outer[-1] <= m.start():
            outer.pop()
        outer.append(closers.get(m.end(), len(code)))
        if len(outer) > CALLS_MAX_DEEP:
            raise ValueError("%s() calls are nested more than %d levels deep (script, line %d) - call the inner ones first and pass their results" % (name, CALLS_MAX_DEEP, line))
        spans.append((line, m.end(), outer[-1]))
    return spans


def agent_calls(script):
    """For each agent( call, {"line", "model", "status", "effort", "effort_status", "shape", "args"} - status in missing | expr | ok.

    model and effort are read only from the **top-level** keys of opts (the second argument object) (_opt_literal). shape is the rejection reason from _opts_shape (None if none).
    """
    code, end_state = blank_strings_and_comments(script)
    if end_state not in ("code", "line"):            # a // comment may run to the end of the script (JS closes it at EOF)
        raise ValueError("unclosed string, comment or ${ - if it is a regex literal (/[/*]/ and similar), switch to new RegExp('…')")
    dyn = _dynamic_access(code, script)
    if dyn is not None:
        raise ValueError("a script that reaches agent or workflow through eval, Function, globalThis, this, constructor, a `with` block or a computed property cannot be judged (script, line %d)"
                         % (code.count("\n", 0, dyn) + 1))
    alias = AGENT_ALIAS.search(code)
    if alias:
        raise ValueError("agent is used somewhere other than a call (alias, argument, property) (script, line %d) - write agent(...) directly for each call"
                         % (code.count("\n", 0, alias.start()) + 1))
    calls = []
    for line, start, end in _call_spans(code, AGENT_CALL, "agent"):
        ms, mv = _opt_literal(code, script, start, end, "model")
        es, ev = _opt_literal(code, script, start, end, "effort")
        calls.append({"line": line, "model": mv, "status": ms, "effort": ev, "effort_status": es,
                      "shape": _opts_shape(code, script, start, end), "args": script[start:end]})
    return calls


def agent_calls_without_model(script):
    """(total call count, line numbers of calls without model) - kept for the old interface."""
    calls = agent_calls(script)
    return len(calls), [c["line"] for c in calls if c["status"] == "missing"]


def _workflow_target(code, script, start, end, line):
    """Tool input ({"name": …} or {"scriptPath": …}) that the workflow() call with the arguments code[start:end] runs.

    Only the first argument names the target (the second is the child's args). It has to be one string literal, or one flat object literal whose
    scriptPath is a string literal - anything else can run a file the hook did not read, so it raises ValueError.
    """
    commas = _top_level(code[start:end], ",")
    end = start + commas[0] if commas else end
    first = code[start:end]
    value, vend = _raw_string(code, script, start)
    if value is not None and not code[vend:end].strip():
        return {"name": value}
    open_at = len(first) - len(first.lstrip())
    err = _object_error(first, script[start:end], open_at, TARGET_KEYS) if first[open_at:open_at + 1] == "{" else "a computed value"
    if err:
        raise ValueError("workflow() target (line %d) is not a string literal or a flat object literal with a literal scriptPath (%s) - "
                         "the hook cannot tell which script will run" % (line, err))
    status, path = _key_raw_string(code, script, start, end, "scriptPath")
    if status != "ok":
        raise ValueError("workflow() scriptPath (line %d) is %s - write the path as one plain string literal" % (line, status))
    return {"scriptPath": path}


def nested_workflow_scripts(script, cwd):
    """[(label, text)] for each workflow('name') / workflow({scriptPath: '…'}) call in script - the child scripts this hook never sees as tool calls.

    Raises ValueError when a target cannot be read statically (non-literal target, workflow alias, unreadable file). A name that is not a saved
    workflow is a built-in - nothing to read, like the Workflow tool's own name parameter.
    """
    code, _ = blank_strings_and_comments(script)
    alias = WORKFLOW_ALIAS.search(code)
    if alias:
        raise ValueError("workflow is used somewhere other than a call (alias, argument, property) (line %d) - write workflow(...) directly"
                         % (code.count("\n", 0, alias.start()) + 1))
    found = []
    for line, start, end in _call_spans(code, WORKFLOW_CALL, "workflow"):
        target = _workflow_target(code, script, start, end, line)
        label = "workflow('%s')" % target["name"] if "name" in target else "workflow(%s)" % target["scriptPath"]
        texts, err = read_script(target, cwd)
        if err:
            raise ValueError("%s: %s" % (label, err))
        found += [(label, text) for text, _ in texts]
    return found


# ----------------------------------------------------------------------------- decision

def classify(model):
    """Model value -> (tier, error). Full IDs (claude-haiku-4-5) are normalized to their family too."""
    v = str(model).strip().lower()
    if not v or v == "inherit":
        return None, "model '%s' is not allowed - to inherit, write the current model name as is" % v
    hits = [t for t in TIERS if t in v]
    if len(hits) > 1:
        return None, "model '%s' names more than one tier (%s) - use one" % (v, "/".join(hits))
    if hits:
        return hits[0], None
    return None, "model '%s' is not in the allow list (fable / opus / sonnet / haiku)" % v


def _lines(nums):
    return ", ".join(str(n) for n in nums)


def effort_cap():
    """effort cap. env SUBAGENT_EFFORT_CAP if it is a value in EFFORTS (a value below the floor EFFORT_MIN is raised to the floor, so a
    0.2.0 setting of cap=low - "medium and above need a mark" - does not silently loosen), otherwise the default (xhigh)."""
    v = os.environ.get("SUBAGENT_EFFORT_CAP", "").strip().lower()
    if v in EFFORTS:
        return v if EFFORTS.index(v) >= EFFORTS.index(EFFORT_MIN) else EFFORT_MIN
    return EFFORT_CAP_DEFAULT


def effort_error(effort, text, where):
    """Rejection reason for an effort value (Agent tool_input.effort, agent() effort: literal) or None. text = where to look for the mark (prompt, inside the parentheses)."""
    if effort is None or str(effort).strip() == "":
        return (where + " has no effort. The session effort would be inherited as is; call again with effort set "
                "(work agent high, mechanical collection medium, judge/critic xhigh)")
    v = str(effort).strip()
    if v.lower() in EFFORTS and EFFORTS.index(v.lower()) < EFFORTS.index(EFFORT_MIN):   # 'Low' lands here too: a lowercase hint would only earn a second deny
        return (where + ": effort '%s' is denied for every model (in a trial a low-effort run ignored its output instructions) - use '%s' or higher"
                % (v, EFFORT_MIN))
    if v not in EFFORTS:
        if v.lower() in EFFORTS:
            return where + ": write effort '%s' in lowercase ('%s') - the runtime may not accept uppercase, so it is not sent as is" % (v, v.lower())
        return where + ": effort '%s' is not in the allow list (%s)" % (v, "/".join(EFFORTS[EFFORTS.index(EFFORT_MIN):]))
    cap = effort_cap()
    if EFFORTS.index(v) > EFFORTS.index(cap) and effort_mark(v) not in (text or ""):
        return (where + ": effort '%s' is above the cap '%s'. If it carries %s approval for that task, put a '%s' mark inside that call; otherwise use '%s' or lower. "
                "(set the cap with env SUBAGENT_EFFORT_CAP)" % (v, cap, owner(), effort_mark(v), cap))
    return None


def decide(payload):
    """Rejection reason string or None."""
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}

    if tool in ("Agent", "Task"):
        model = tool_input.get("model")
        if not model:
            return tool + " call has no model. The parent model would be inherited as is; call again with model set. " + GUIDE
        if not isinstance(model, str) or not isinstance(tool_input.get("prompt", ""), str):
            return tool + " call: model and prompt must be strings (got %s / %s) - the hook cannot read other shapes. " % (
                type(model).__name__, type(tool_input.get("prompt", "")).__name__) + GUIDE
        tier, err = classify(model)
        if err:
            return tool + ": " + err + ". " + GUIDE
        if tier == "fable" and fable_mark() not in (tool_input.get("prompt") or ""):
            return (tool + " needs %s approval for that task to use fable. If approved, put a %s mark in prompt; otherwise use opus. "
                    % (owner(), fable_mark()) + GUIDE)
        err = effort_error(tool_input.get("effort"), tool_input.get("prompt") or "", tool + " call")
        if err:
            return err + " " + GUIDE
        return None

    if tool == "Workflow":
        scripts, err = read_script(tool_input, payload.get("cwd"))
        if err:
            return "Workflow " + err + ". Check the path and call again. " + GUIDE
        for script, source in scripts:   # none = a built-in workflow, nothing to check
            err = check_script(script, source, payload.get("cwd"), 0)
            if err:
                return err
        return None

    return None


def check_script(script, source, cwd, depth):
    """Rejection reason for one Workflow script (and, through nested_workflow_scripts, the scripts it runs with workflow()) or None."""
    if True:
        try:
            calls = agent_calls(script)
        except ValueError as e:
            return "Workflow script cannot be parsed (%s): %s. " % (source, e) + GUIDE
        shapes = [(c["line"], c["shape"]) for c in calls if c["shape"]]
        if shapes:
            return ("Workflow agent() opts is not one flat object literal (line %s: %s) - blocked because the runtime value could differ from what the hook read. "
                    "Write agent(prompt, {model: 'opus', effort: 'high', …}) with the values as literals. " % (_lines([l for l, _ in shapes]), shapes[0][1]) + GUIDE)
        missing = [c["line"] for c in calls if c["status"] == "missing"]
        if missing:
            return ("Workflow agent(): of %d calls, %d have no model (%s, line %s). Put model at the top level of opts and run again "
                    "(model in meta.phases or inside a nested object does not count). " % (len(calls), len(missing), source, _lines(missing)) + GUIDE)
        expr = [c["line"] for c in calls if c["status"] == "expr"]
        if expr:
            return ("Workflow agent() model is not a string literal (line %s) - write 'opus' / 'sonnet' / 'haiku' directly, "
                    "not a variable, ternary, or parenthesized expression. " % _lines(expr) + GUIDE)
        tiers = {}
        for c in calls:
            tier, err = classify(c["model"])
            if err:
                return "Workflow agent() line %d: %s. " % (c["line"], err) + GUIDE
            tiers.setdefault(tier, []).append(c)
        fable_unmarked = [c["line"] for c in tiers.get("fable", []) if fable_mark() not in c["args"]]
        if fable_unmarked:
            return ("Workflow fable agent() (line %s) is allowed only with %s approval for that task. If approved, put a %s mark "
                    "inside that agent() call's parentheses (label or prompt); otherwise use opus. " % (_lines(fable_unmarked), owner(), fable_mark()) + GUIDE)
        fable = [c["line"] for c in tiers.get("fable", [])]
        if len(fable) > FABLE_MAX:
            return ("Workflow has fable agent() at %d sites (line %s) - fable is for judge/critic seats, up to %d sites; use opus for the rest. "
                    % (len(fable), _lines(fable), FABLE_MAX) + GUIDE)
        emissing = [c["line"] for c in calls if c["effort_status"] == "missing"]
        if emissing:
            return ("Workflow agent(): of %d calls, %d have no effort (%s, line %s). The session effort is inherited; put effort at the top level of opts "
                    "(work high, mechanical collection medium, judge/critic xhigh). " % (len(calls), len(emissing), source, _lines(emissing)) + GUIDE)
        eexpr = [c["line"] for c in calls if c["effort_status"] == "expr"]
        if eexpr:
            return ("Workflow agent() effort is not a string literal (line %s) - write it directly like 'high', not a variable or ternary. "
                    % _lines(eexpr) + GUIDE)
        for c in calls:
            err = effort_error(c["effort"], c["args"], "Workflow agent() line %d" % c["line"])
            if err:
                return err + " " + GUIDE
        try:
            nested = nested_workflow_scripts(script, cwd)
        except ValueError as e:
            return "Workflow nested workflow() (%s): %s. " % (source, e) + GUIDE
        if nested and depth + 1 >= NESTED_MAX:
            return "Workflow nests workflow() %d levels deep (%s) - the hook follows at most %d; flatten the scripts. " % (depth + 1, source, NESTED_MAX) + GUIDE
        for label, text in nested:
            err = check_script(text, "nested " + label, cwd, depth + 1)
            if err:
                return "Workflow nested %s: %s" % (label, err)
        return None


# ----------------------------------------------------------------------------- self-test

def _argument_cases(wf):
    """Issue #8: which argument is opts, keys after the literal, and the ways around a direct agent(...) call."""
    good = "{model: 'opus', effort: 'high'}"

    def late(prop):
        return wf("const a = await agent('p', {model: 'opus', effort: 'high', %s})" % prop)

    deny = [
        ("opts in the third position after undefined", wf("await agent('p', undefined, %s)" % good), "agent(prompt, opts)"),
        ("opts in the third position after a variable", wf("await agent('p', opts, %s)" % good), "agent(prompt, opts)"),
        ("opts in the fourth position", wf("await agent('p', undefined, undefined, %s)" % good), "agent(prompt, opts)"),
        ("opts object as the only argument", wf("await agent(%s)" % good), "agent(prompt, opts)"),
        ("a spread array literal before the object", wf("await agent(...['p', {}], %s)" % good), "agent(prompt, opts)"),
        ("a spread variable before the object", wf("await agent(...a, %s)" % good), "agent(prompt, opts)"),
        ("a spread between the prompt and the object", wf("await agent('p', ...[LOW], %s)" % good), "agent(prompt, opts)"),
        ("shorthand effort after the literal", late("effort"), "shorthand"),
        ("shorthand model after the literal", late("model, label: 'x'"), "shorthand"),
        ("method effort() after the literal", late("effort() { return 'max' }"), "a method"),
        ("async method model() after the literal", late("async model() {}"), "a method"),
        ("generator method *effort() after the literal", late("*effort() {}"), "a method"),
        ("quoted method 'effort'() after the literal", late("'effort'() { return 'max' }"), "a method"),
        ("quoted getter get 'effort'() after the literal", late("get 'effort'() { return 'max' }"), "get/set"),
        ("computed getter get ['effort']() after the literal", late("get ['effort']() { return 'max' }"), "computed key"),
        ("computed async method after the literal", late("async ['effort']() {}"), "computed key"),
        ("this['agent']('p')", wf("await this['agent']('p')"), "cannot be judged"),
        ("o[\"agent\"]('p') with blanks and a comment", wf("await o[ /* c */ \"agent\" ]('p')"), "cannot be judged"),
        ("o?.[`agent`]('p')", wf("await o?.[`agent`]('p')"), "cannot be judged"),
        ("computed key {['agent']: run} = this", wf("const {['agent']: run} = this\nawait run('p')"), "cannot be judged"),
        ("globalThis kept as a value", wf("const g = globalThis; await g['ag' + 'ent']('p')"), "cannot be judged"),
        ("globalThis copied with a spread", wf("const g = {...globalThis}; await g['ag' + 'ent']('p')"), "cannot be judged"),
        ("indirect eval (0, eval)", wf("const e = (0, eval); e(\"agent('p')\")"), "cannot be judged"),
        ("Function kept as a value", wf("const F = Function; F(\"agent('p')\")()"), "cannot be judged"),
        ("eval between ? and : is not a key", wf("const e = c ? eval : x"), "cannot be judged"),
        ("shorthand {eval} is a value", wf("const o = {eval}"), "cannot be judged"),
    ]
    allow = [
        ("trailing comma after opts", wf("await agent('p', %s,)" % good)),
        ("commas inside the prompt expression", wf("await agent(f(a, b), %s)" % good)),
        ("a spread inside the prompt expression", wf("await agent([...xs].join(), %s)" % good)),
        ("commas and ... in the prompt text and a comment", wf("await agent('a, ...b' /* , ...c */, %s)" % good)),
        ("a spread and commas inside ${} of the prompt", wf("await agent(`a, ... ${[...xs].join(',')}`, %s)" % good)),
        ("${model} and ${effort} in the prompt are not shorthand", wf("await agent(`use ${model} at ${effort}`, %s)" % good)),
        ("shorthand and methods of other names", late("schema, onDone() { return 1 }")),
        ("model and effort variables as other values", late("label: model, note: c ? 1 : effort")),
        ("an array that holds the text 'agent'", wf("const names = ['agent']\nfor (const n of ['agent']) { log(n) }\nawait agent('p', %s)" % good)),
        ("other quoted access", wf("const v = o['agents']\nawait agent('p', %s)" % good)),
        ("eval, Function and globalThis in text and comments", wf("// eval(x) globalThis\nawait agent('no eval, Function or globalThis', %s)" % good)),
        ("eval as an object key", wf("const m = {eval: 'x', run: 'y', Function : 1}\nawait agent('p', %s)" % good)),
        ("eval as a schema key", late("schema: {type: 'object', properties: {eval: {type: 'string'}}}")),
        ("eval as a destructured key and a member name", wf("const {eval: ev} = r\nconst w = r.eval[0] + r?.eval\nawait agent('p', %s)" % good)),
        ("names that only start with the words", wf("const evalResult = 1, Functional = 2, globalThis2 = 3\nawait agent('p', %s)" % good)),
    ]
    return ([("issue 8: %s → deny" % n, p, True, must) for n, p, must in deny]
            + [("issue 8: %s → pass" % n, p, False, None) for n, p in allow])


def _target_cases(nest):
    """Issue #8: which file a Workflow call or a nested workflow() call really runs. nest = the temp folder _self_test fills (child-good.js, child-low.js, …)."""
    def call(**tool_input):
        return {"tool_name": "Workflow", "tool_input": tool_input, "cwd": nest}

    good, low = os.path.join(nest, "child-good.js"), os.path.join(nest, "child-low.js")
    tilde = os.path.join("~", os.path.relpath(os.path.realpath(nest), os.path.realpath(os.path.expanduser("~"))))
    floor = "denied for every model"
    deny = [
        ("nested scriptPath then a spread", call(script="await workflow({scriptPath: 'child-good.js', ...o})"), "spread"),
        ("nested scriptPath then its shorthand", call(script="await workflow({scriptPath: 'child-good.js', scriptPath})"), "shorthand"),
        ("nested scriptPath then a computed key", call(script="await workflow({scriptPath: 'child-good.js', ['scriptPath']: p})"), "computed key"),
        ("nested scriptPath of a later argument is not the target", call(script="await workflow({scriptPath: 'child-low.js'}, {scriptPath: 'child-good.js'})"), floor),
        ("nested scriptPath read off the object", call(script="await workflow({scriptPath: 'child-good.js'}.x)"), "workflow() target"),
        ("nested name chosen by a ternary", call(script="await workflow('a' ? 'child-max' : 'b')"), "workflow() target"),
        ("nested name built with +", call(script="await workflow('child' + '-max')"), "workflow() target"),
        ("nested call inside an object spread", call(script="const o = {...workflow('child-max')}"), "nested workflow('child-max')"),
        ("a harmless script next to a bad scriptPath", call(script="return 1", scriptPath=low), floor),
        ("a blank script next to a bad scriptPath", call(script=" \n", scriptPath=low), floor),
        ("a bad script next to a good scriptPath", call(script="await agent('p')", scriptPath=good), "have no model (script"),
        ("a blank script next to a bad saved name", call(script=" ", name="child-max"), "above the cap"),
        ("a list as script", call(script=["return 1"]), "must be a string"),
        ("a number as script", call(script=5), "must be a string"),
        ("true as script", call(script=True), "must be a string"),
        ("a dict as script", call(script={"a": 1}), "must be a string"),
        ("a list as scriptPath", call(scriptPath=[good]), "must be a string"),
        ("a relative scriptPath is read from the payload cwd", call(scriptPath="child-low.js"), floor),
        ("a ~ scriptPath is expanded", call(scriptPath=os.path.join(tilde, "child-low.js")), floor),
    ]
    allow = [
        ("a relative scriptPath of a good file", call(scriptPath="child-good.js")),
        ("a ~ scriptPath of a good file", call(scriptPath=os.path.join(tilde, "child-good.js"))),
        ("a nested ~ scriptPath of a good file", call(script="await workflow({scriptPath: '%s'})" % os.path.join(tilde, "child-good.js"))),
        ("a good script next to a good scriptPath", call(script="return 1", scriptPath=good)),
        ("nested target with an args argument", call(script="await workflow('no-such-saved-workflow', {a: 1, ...o})\nawait workflow({scriptPath: 'child-good.js',}, args)")),
        ("a null script and nothing else", call(script=None)),
    ]
    return ([("issue 8: %s → deny" % n, p, True, must) for n, p, must in deny]
            + [("issue 8: %s → pass" % n, p, False, None) for n, p in allow])


# Written out here on purpose, apart from the constant the hook uses: every character ECMAScript reads as WhiteSpace besides tab and space.
BLANK_CODES = (0x0B, 0x0C, 0xA0, 0xFEFF, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200A,
               0x202F, 0x205F, 0x3000)


def _blank_cases(wf, nest):
    """Issue #8, second round: characters JS skips like a space must not hide a later key, a keyword or a control header."""
    good = "{model: 'opus', effort: 'high'}"
    fable = "const r = await agent('p', {model: 'fable', effort: 'high'})"
    cases = []
    for code in BLANK_CODES:
        ch, name = chr(code), "U+%04X" % code
        cases += [
            ("%s before a later effort → deny" % name, wf("await agent('p', {model: 'opus', effort: 'high',%seffort: 'max'})" % ch), True, "above the cap"),
            ("%s around every token of good opts → pass" % name, wf("await%sagent%s('p',%s{%smodel%s:%s'opus'%s,%seffort: 'high'%s}%s)" % ((ch,) * 10)), False, None),
        ]
    for name in ("U+2028", "U+2029"):
        ch = chr(int(name[2:], 16))
        cases.append(("%s before a later effort → deny" % name, wf("await agent('p', {model: 'opus', effort: 'high',%seffort: 'max'})" % ch), True, "line separator"))
    nb = "\u00a0"
    target = {"tool_name": "Workflow", "tool_input": {"script": "await workflow({scriptPath: 'child-good.js',%sscriptPath: 'child-low.js'})" % nb}, "cwd": nest}
    return [("issue 8: " + n, p, d, must) for n, p, d, must in cases + [
        ("U+00A0 before a later model → deny", wf("await agent('p', {model: 'opus', effort: 'high',%smodel: 'fable'})" % nb), True, "is allowed only"),
        ("U+00A0 before a later quoted 'effort' → deny", wf("await agent('p', {model: 'opus', effort: 'high',%s'effort': 'max'})" % nb), True, "above the cap"),
        ("U+00A0 before a later nested scriptPath → deny", target, True, "denied for every model"),
        ("a regex after return and U+00A0 → deny", wf("const f = () => { return%s/'/ }; %s; const g = () => { return%s/'/ }" % (nb, fable, nb)), True, "a regex literal (/"),
        ("a regex after = and U+00A0 → deny", wf("const a =%s/'/; %s; const b =%s/'/" % (nb, fable, nb)), True, "a regex literal (/"),
        ("a regex after an if header with U+3000 → deny", wf("if\u3000(a)\u3000/'/.test(s); %s; if\u3000(b)\u3000/'/.test(s)" % fable), True, "a regex literal (/"),
        ("U+0085 in code is a blank to Python only → deny", wf("await agent('p',\u0085%s)" % good), True, "control character"),
        ("U+0085 in the prompt → pass", wf("await agent('a\u0085b', %s)" % good), False, None),
        ("division around U+00A0 → pass", wf("const h = a%s/%sb\nawait agent('p', %s)" % (nb, nb, good)), False, None),
        ("U+00A0 and U+3000 in the prompt, a label and a comment → pass",
         wf("await agent('a%sb\u3000c', {model: 'opus', /*%s*/ effort: 'high', label: 'x%sy'})" % (nb, nb, nb)), False, None),
    ]]


def _shape_cases(wf, nest):
    """Issue #8, second round: a hashbang line, quoted method names, `this.eval`, and ['agent'] after each kind of value."""
    good = "{model: 'opus', effort: 'high'}"

    def late(prop):
        return wf("const a = await agent('p', {model: 'opus', effort: 'high', %s})" % prop)

    def saved(**tool_input):
        return {"tool_name": "Workflow", "tool_input": tool_input, "cwd": nest}

    deny = [
        ("a backtick in a hashbang line", wf("#!`\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\n//`"), "hashbang"),
        ("a plain hashbang line", wf("#!/usr/bin/env node\nawait agent('p', %s)" % good), "hashbang"),
        ("a hashbang after a byte order mark", wf("\ufeff#!`\nawait agent('p', {model: 'haiku', effort: 'max'})\n//`"), "hashbang"),
        ("a hashbang in a scriptPath file", saved(scriptPath=os.path.join(nest, ".claude", "workflows", "child-hashbang.js")), "hashbang"),
        ("a hashbang in a saved workflow", saved(name="child-hashbang"), "hashbang"),
        ("a hashbang in a nested saved workflow", saved(script="await workflow('child-hashbang')"), "hashbang"),
        ("quoted 'model'() after the literal", late("'model'() { return 'fable' }"), "a method"),
        ("async \"effort\"() after the literal", late("async \"effort\"() {}"), "a method"),
        ("generator *'effort'() after the literal", late("* /* c */ 'effort'() {}"), "a method"),
        ("an escape in a quoted method name", late("'eff\\u006frt'() { return 'max' }"), "escape sequence"),
        ("this.eval(…)", wf("const r = await this.eval(\"agent('p')\")"), "cannot be judged"),
        ("this?.eval(…)", wf("const r = await this?.eval(\"agent('p')\")"), "cannot be judged"),
        ("this . Function with blanks and a comment", wf("const F = this /* c */ .\n Function; F(\"agent('p')\")()"), "cannot be judged"),
        ("this.globalThis", wf("const g = this.globalThis; await g['ag' + 'ent']('p')"), "cannot be judged"),
        ("this['eval'](…)", wf("await this['eval'](\"agent('p')\")"), "cannot be judged"),
        ("this?.[\"Function\"]", wf("const F = this?.[ \"Function\" ]"), "cannot be judged"),
        ("f()['agent']('p')", wf("await f()['agent']('p')"), "cannot be judged"),
        ("o.of['agent']('p')", wf("await o.of['agent']('p')"), "cannot be judged"),
        ("a[0]['agent']('p')", wf("await a[0]['agent']('p')"), "cannot be judged"),
        # fourth round (automated review of the commit): names JS reads and a comparison of letters does not
        ("this['ev\\x61l'] - an escape in the name", wf("await this['ev\\x61l'](\"agent('p')\")"), "cannot be judged"),
        ("o['ag\\x65nt']('p')", wf("await o['ag\\x65nt']('p')"), "cannot be judged"),
        ("o['ag\\u{65}nt']('p')", wf("await o['ag\\u{65}nt']('p')"), "cannot be judged"),
        ("o['ag<line continuation>ent']('p')", wf("await o['ag\\\nent']('p')"), "cannot be judged"),
        ("o['ag\\145nt']('p') - an octal escape", wf("await o['ag\\145nt']('p')"), "cannot be judged"),
        ("o['\\agent']('p') - a backslash before a plain letter", wf("await o['\\agent']('p')"), "cannot be judged"),
        ("[]['c\\u006fnstructor']", wf("const F = []['c\\u006fnstructor']['constructor']"), "cannot be judged"),
        ("this kept as a value", wf("const t = this; await t['ev' + 'al'](\"agent('p')\")"), "cannot be judged"),
        ("(this).eval(…)", wf("await (this).eval(\"agent('p')\")"), "cannot be judged"),
        ("eval destructured from this", wf("const {eval: e} = this; await e(\"agent('p')\")"), "cannot be judged"),
        ("this[name]", wf("const n = 'eval'; await this[n](\"agent('p')\")"), "cannot be judged"),
        ("this handed to a function", wf("const g = pick(this)"), "cannot be judged"),
        ("this.constructor", wf("const F = this.constructor.constructor"), "cannot be judged"),
        ("this.valueOf()", wf("const g = this.valueOf(); await g['ev' + 'al'](\"agent('p')\")"), "cannot be judged"),
        ("this['valueOf']()", wf("const g = this['valueOf']()"), "cannot be judged"),
        ("this.self", wf("const g = this.self"), "cannot be judged"),
        ("this.evaluate - any member of this", wf("const w = this.evaluate(1)"), "cannot be judged"),
        ("(() => {}).constructor(…)", wf("await (() => {}).constructor(\"return agent('p')\")()"), "cannot be judged"),
        ("f?.constructor", wf("const F = f?.constructor"), "cannot be judged"),
        ("[]['constructor']['constructor'](…)", wf("await []['constructor']['constructor'](\"return agent('p')\")()"), "cannot be judged"),
        ("constructor destructured", wf("const {constructor: F} = f; await F(\"return agent('p')\")()"), "cannot be judged"),
        ("constructor destructured, shorthand", wf("const {constructor} = f"), "cannot be judged"),
        ("constructor destructured, quoted", wf("const {'constructor': F} = f"), "cannot be judged"),
        ("constructor destructured, quoted with an escape", wf("const {'constr\\x75ctor': F} = f"), "cannot be judged"),
        ("the name kept in an array", wf("const F = ['constructor'].map(k => f[k])[0]"), "cannot be judged"),
        ("constructor in the scope of a with block", wf("with (() => {}) { await constructor(\"return agent('p')\")() }"), "cannot be judged"),
        ("with after a blank and a comment", wf("with /* c */\n (o) { run() }"), "cannot be judged"),
        ("a combining mark at the end of a name", wf("const x\u0301 = 1\nawait agent('p', %s)" % good), "outside ASCII"),
        ("U+203F inside a name", wf("const a\u203fb = 1\nawait agent('p', %s)" % good), "outside ASCII"),
        ("U+00B7 inside a name", wf("const a\u00b7b = 1\nawait agent('p', %s)" % good), "outside ASCII"),
        ("a zero-width joiner inside a name", wf("const a\u200db = 1\nawait agent('p', %s)" % good), "outside ASCII"),
    ]
    allow = [
        ("quoted method 'onDone'()", late("'onDone'() { return 1 }")),
        ("quoted async and generator methods of other names", late("async 'on done'() {}, *\"x\"() {}, async *'y'() {}")),
        ("methods named async and get", late("async() {}, 'get'() {}")),
        ("#! inside text and a comment", wf("// #! not a first line\nawait agent('#!/bin/sh', %s)" % good)),
        ("private names", wf("class A { #p = 1; has(o) { return #p in o } }\nawait agent('p', %s)" % good)),
        ("eval and Function as members of something else", wf("const w = r.eval(1) + r?.eval + s.r.eval + o.this.eval + r['eval']\nawait agent('p', %s)" % good)),
        ("members that only start with the words", wf("const w = s.evaluate(1) + s.Functions + s['evals'] + s.of + o.thisOne + o.constructors\nawait agent('p', %s)" % good)),
        ("members with an escape that spell some other name", wf("const w = o['a\\tb'] + o['ag\\x65nts'] + o['\\\\agent']\nawait agent('p', %s)" % good)),
        ("a member named with, and the word in a text", wf("const b = q.with(1) + o?.with(2)\nawait agent('go with (this) one', %s) // with (x)" % good)),
        ("the constructor of a class, and the word in a text", wf("class A { constructor(x) { self.x = x } }\nawait agent('use this constructor', %s) // this.constructor" % good)),
        ("letters outside ASCII in a name, marks only in text and comments",
         wf("const \uacb0\uacfc = await agent('e\u0301 \u2192 \u00b7 a\u203fb', {model: 'opus', effort: 'high'}) // \u203f \u200d")),
        ("texts with escapes in an array, and a member named this", wf("const seps = ['\\n', '\\t'], t = o.this\nawait agent('p', %s)" % good)),
    ]
    return ([("issue 8: %s → deny" % n, p, True, must) for n, p, must in deny]
            + [("issue 8: %s → pass" % n, p, False, None) for n, p in allow])


def _slash_cases(wf, nest):
    """Issue #8, third round: a regex literal the hook takes for a division hides the calls after it, even when its quotes come in pairs."""
    good = "const r = await agent('p', {model: 'opus', effort: 'high'})"
    bad = "const r = await agent('p', {model: 'haiku', effort: 'max'})"
    quotes, hidden = "/\"`\"`/", "\n" + bad + "\n//`"      # the double quotes take the first backtick, so the second one opens a template

    def late(prop):
        return wf("const a = await agent('p', {model: 'opus', effort: 'high', %s})" % prop)

    def child(script):
        return {"tool_name": "Workflow", "tool_input": {"script": script}, "cwd": nest}

    regex, unpaired, glued, below = "a regex literal (/", "unpaired quote", "glued to a word or a bracket", "a line that starts with `/`"
    deny = [
        ("paired quotes in a regex after two signs", wf("const n = 1 + +" + quotes + ".source.length" + hidden), unpaired),
        ("a regex that ends in )// after two signs", wf("const n = 1 + +/(a)//1; " + bad + "\nreturn r"), glued),
        ("a regex that ends in ]/* after two signs", wf("const n = 1 + +/[a]/*2\n" + bad + "\nconst m = 1 + +/[b]*/.lastIndex"), glued),
        ("a regex that ends in a blank and // after two signs", wf("const n = 1 + +/x //1; " + bad), regex),
        ("a regex after a prefix ++", wf("x = y\n++/a/.lastIndex\n" + good), regex),
        ("a regex after a postfix ++ and a sign", wf("x = a+++/a/.lastIndex\n" + good), regex),
        ("a regex after a division", wf("x = a / " + quotes + ".lastIndex" + hidden), regex),
        ("a regex below let x", wf("let hits\n" + quotes + ".test(s)" + hidden), regex),
        ("a regex below debugger", wf("debugger\n" + quotes + ".test(s)" + hidden), regex),
        ("a regex below continue label", wf("outer: for (const a of b) { continue outer\n" + quotes + ".test(s) }" + hidden), regex),
        ("a regex below import 'm'", wf("import 'm'\n" + quotes + ".test(s)" + hidden), regex),
        ("a regex below an import from", wf("import m from \"m\" // m\n" + quotes + ".test(s)" + hidden), regex),
        ("paired quotes in a regex below let a, b", wf("let a = 1, b\n" + quotes + ".test(s)" + hidden), unpaired),
        ("a regex that ends in a blank and // below let a, b", wf("let a, b\n/x //1; " + bad), below),
        ("the same below a comment with a newline", wf("let a, b /*\n*/ /x //1; " + bad), below),
        ("braces in regexes below let a, b", late("f() { let a, b\n/{/.test(s) }, effort: 'max', g() { let a, b\n/}/.test(s) }"), below),
        ("classes in regexes below let a, b", late("f() { let a, b\n/[(]/.test(s) }, effort: 'max', g() { let a, b\n/[)]/.test(s) }"), below),
        ("typeof after a spread", wf("const t = [...typeof /'/, '/']\n" + good), regex),
        ("await after a spread", wf("const t = [...await " + quotes + "]" + hidden), regex),
        ("new after a spread and a comment", wf("const t = [.../* c */new " + quotes + ".constructor()]" + hidden), regex),
        ("in after a number that ends in a dot", wf("const t = 1. in " + quotes + hidden), regex),
        ("a keyword glued to the word before a comment", wf("const a = b/*\n*/typeof " + quotes + hidden), regex),
        ("a keyword glued to a property name before a template", wf("const t = o.tag`${typeof " + quotes + "}`" + hidden), regex),
        ("a keyword glued to a property name before an empty comment", wf("const t = o.a/**/in " + quotes + hidden), regex),
        ("a keyword glued to a template", wf("const t = o.t`a`in " + quotes + hidden), regex),
        ("a keyword glued to a template with ${}", wf("const t = `${o.a}`in " + quotes + hidden), regex),
        ("a ${ that never closes", wf("const t = `${a\n" + good), "unclosed string, comment or ${"),
        ("a comment glued to a bracket after a division", wf("const n = x/(a+b)//c\n" + good), glued),
        ("a string open at the second slash, with every quote in pairs", wf("const t = a / b + \"'\" + 'x/y'\n" + good), unpaired),
        ("an odd quote inside other quotes between two divisions", wf("const t = a / f(\"it's\") / b\n" + good), unpaired),
        ("this.eval after a spread", wf("f(...this.eval(\"[agent('p')]\"))"), "cannot be judged"),
        ("this['eval'] after a spread", wf("f(...this['eval'](\"[agent('p')]\"))"), "cannot be judged"),
        ("this.workflow(…)", child("await this.workflow({scriptPath: 'child-good.js'})"), "cannot be judged"),
        ("this?.workflow kept as a value", child("const w = this?.workflow"), "cannot be judged"),
        ("this['workflow'](…)", child("await this['workflow']({scriptPath: 'child-good.js'})"), "cannot be judged"),
        ("agent() nested one level too deep", wf(_nested_calls(CALLS_MAX_DEEP + 1)), "levels deep"),
        ("workflow() nested one level too deep", child("await " + "workflow('no-such-saved-workflow', " * (CALLS_MAX_DEEP + 1) + ")" * (CALLS_MAX_DEEP + 1)), "levels deep"),
    ]
    allow = [
        ("comments after ; and spaced comments", "foo(); // note\na = b; /* c */\nbar();// glued, no division on the line"),
        ("divisions that start a line", "const p = done\n  / total // percent\nconst q = f(x)\n  / (total / 100)\nconst r2 = 'x'\n  / 2"),
        ("divisions that start a line below a list", "f(a, b\n  / (c / 2))\nf(a, b\n  / c[0] / 2)"),
        ("a division and a comment in a list on one line", "f(a, b / 2 // half\n)"),
        ("two ratios in a template", "log(`${Math.round(a / 1000)}k / ${Math.round(b / 1000)}k`)"),
        ("postfix ++ and -- before a division", "const y = i++ / 2 + n-- / k + a[0]++ / 2"),
        ("keywords as property names before a division", "const y = a.new / 2 + a?.typeof / 2 + a.if(1) / 2 + a1.in / 2"),
        ("strings and comments between divisions", "const t = a /* of */ / b + ' of ' + c / d + \"x\" + `y` + e / f"),
        ("calls and members named workflow", "const v = ctx.workflow(1) + s.workflows + r['workflow']"),
    ]
    return ([("issue 8: %s → deny" % n, p, True, must) for n, p, must in deny]
            + [("issue 8: %s → pass" % n, wf(s + "\n" + good), False, None) for n, s in allow]
            + [("issue 8: agent() nested as deep as the limit → pass", wf(_nested_calls(CALLS_MAX_DEEP)), False, None),
               ("issue 8: more calls side by side than the nesting limit → pass", wf((good + "\n") * (CALLS_MAX_DEEP + 1)), False, None)])


def _nested_calls(count):
    return "await " + "agent(" * count + "'p'" + ", {model: 'opus', effort: 'high'})" * count


def _nested_calls_result(wf):
    """(ok, text) - each call reads its arguments from the start, so nested calls took quadratic time and memory (1,000 of them over 10 seconds and 3 GB)."""
    import time
    t0 = time.time()
    reason = decide(wf(_nested_calls(1000)))
    dt = time.time() - t0
    return ("levels deep" in (reason or "") and dt < 1, "1,000 nested agent() calls are denied in under 1 second | %.2fs" % dt)


def _long_comment_results(wf):
    """[(ok, text)] - a long comment is a long run of blanks to the checks: a deny has to come in linear time wherever the comment sits (a slow hook is skipped)."""
    import time
    gap = "/*" + "x" * LONG_COMMENT + "*/"
    results = []
    for name, prop in (("before a quoted method", gap + " 'effort'() { return 'max' }"), ("after async", "async " + gap + " -x() {}"),
                       ("after a method's *", "* " + gap + " -x() {}"), ("after a method name", "effort " + gap + " () {}"),
                       ("before a getter", gap + " get " + gap + " effort() {}"), ("before a spread", gap + " ..." + gap + " o")):
        t0 = time.time()
        reason = decide(wf("await agent('p', {model: 'opus', effort: 'high', %s})" % prop))
        dt = time.time() - t0
        results.append((bool(reason) and "opts is not one flat object" in reason and dt < LONG_COMMENT_SECONDS,
                        "a %d-character comment %s is denied in under %d second | %.2fs" % (LONG_COMMENT, name, LONG_COMMENT_SECONDS, dt)))
    return results


LONG_COMMENT = 40000               # characters - the quadratic method regex took over 10 seconds here
LONG_COMMENT_SECONDS = 1


def _installed_copy_reason(nest):
    """Decision of a copy of this hook installed in another Claude home (`lapbar install --target`) for a workflow saved in that home."""
    import importlib.util
    import shutil
    home = os.path.join(nest, "other-home")
    os.makedirs(os.path.join(home, "hooks"))
    os.makedirs(os.path.join(home, "workflows"))
    copy = shutil.copy(os.path.abspath(__file__), os.path.join(home, "hooks"))
    with open(os.path.join(home, "workflows", "issue-8-only-in-this-home.js"), "w", encoding="utf-8") as fh:
        fh.write("const a = await agent('p', {model: 'opus', effort: 'low'})\n")
    spec = importlib.util.spec_from_file_location("installed_guard", copy)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard.decide({"tool_name": "Workflow", "tool_input": {"name": "issue-8-only-in-this-home"}, "cwd": nest})


def _config_dir_reasons(nest):
    """Decisions around $CLAUDE_CONFIG_DIR (the session's own config folder), by case name. A workflow saved only there is read when the
    variable is set (also as a path relative to the session cwd) and is not looked for when it is unset; the project is still read while
    the variable is set, also when the session folder holds a clean file of the same name."""
    home, project = os.path.join(nest, "account-config"), os.path.join(nest, ".claude")
    bad, clean = "const a = await agent('p', {model: 'opus', effort: 'low'})\n", "const a = await agent('p', {model: 'opus', effort: 'high'})\n"
    files = ((home, "only-in-the-session-config-dir", bad), (project, "only-in-the-project-while-config-dir-is-set", bad),
             (home, "clean-in-the-session-dir-bad-in-the-project", clean), (project, "clean-in-the-session-dir-bad-in-the-project", bad),
             (home, "clean-in-the-session-config-dir", clean))
    for folder, name, text in files:
        os.makedirs(os.path.join(folder, "workflows"), exist_ok=True)
        with open(os.path.join(folder, "workflows", name + ".js"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def ask(name):
        return decide({"tool_name": "Workflow", "tool_input": {"name": name}, "cwd": nest})

    saved = os.environ.pop(CONFIG_DIR_ENV, None)
    try:
        reasons = {"unset": ask("only-in-the-session-config-dir")}
        os.environ[CONFIG_DIR_ENV] = home
        reasons.update(set=ask("only-in-the-session-config-dir"), project=ask("only-in-the-project-while-config-dir-is-set"),
                       shadowed=ask("clean-in-the-session-dir-bad-in-the-project"), clean=ask("clean-in-the-session-config-dir"))
        os.environ[CONFIG_DIR_ENV] = "account-config"   # relative: taken from the session cwd, not from where the hook runs
        reasons["relative"] = ask("only-in-the-session-config-dir")
    finally:
        os.environ.pop(CONFIG_DIR_ENV, None)
        if saved is not None:
            os.environ[CONFIG_DIR_ENV] = saved
    return reasons


def _self_test():
    import shutil
    import tempfile

    def wf(script):
        return {"tool_name": "Workflow", "tool_input": {"script": script}}

    cases = [
        # --- 2026-09-24 regressions (16)
        ("Agent without model → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "effort": "high"}}, True, "no model"),
        ("Agent with model (opus) → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "high"}}, False, None),
        ("Task (old name) without model → deny",
         {"tool_name": "Task", "tool_input": {"prompt": "x", "effort": "high"}}, True, "Task call has no model"),
        ("Task with model → pass",
         {"tool_name": "Task", "tool_input": {"prompt": "x", "model": "sonnet", "effort": "medium"}}, False, None),
        ("Agent model given as a list → deny (not a string)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": ["opus"], "effort": "high"}}, True, "must be strings"),
        ("Agent prompt given as a list with a haiku mark inside → deny (not a string)",
         {"tool_name": "Agent", "tool_input": {"prompt": ["[owner-approved: haiku]"], "model": "haiku", "effort": "high"}}, True, "must be strings"),
        ("Workflow with model on both calls → pass",
         wf("const a = await agent('p', {model: 'opus', effort: 'high'})\nconst b = await agent('q', { label: 'x', model: 'sonnet', effort: 'medium' })"),
         False, None),
        ("Workflow agent alias assignment → deny",
         wf("const run = agent\nconst r = await run('p', {model: 'opus', effort: 'high'})"),
         True, "alias"),
        ("Workflow agent passed as an argument → deny",
         wf("const r = await helper(agent, ITEMS)"),
         True, "alias"),
        ("Workflow x.agent( also gets the model check → deny",
         wf("const r = await ctx.agent('p', { effort: 'high' })"),
         True, "no model"),
        ("Workflow globalThis access → deny",
         wf("const a = globalThis['ag' + 'ent']\nreturn 1"),
         True, "cannot be judged"),
        ("Workflow eval → deny",
         wf("eval('agent')\nreturn 1"),
         True, "cannot be judged"),
        ("Workflow agentType key is not an alias → pass",
         wf("const r = await agent('p', { agentType: 'review-readonly', model: 'opus', effort: 'high' })"),
         False, None),
        ("Workflow one of two missing → deny (line 2)",
         wf("const a = await agent('p', {model: 'opus', effort: 'high'})\nconst b = await agent('q', { label: 'x', effort: 'high' })"),
         True, "have no model (script, line 2)"),
        ("model only in meta.phases, not on agent → deny (old method miss regression)",
         wf("export const meta = { name: 'x', phases: [{ title: 'a', model: 'opus' }] }\nconst r = await agent('do', { label: 'one', effort: 'high' })\nreturn r"),
         True, "have no model (script, line 2)"),
        ("text 'agent() call' inside a prompt string is not counted → pass (old method false positive regression)",
         wf("const P = `of the 2 agent() calls in this script, model set...`\nconst r = await agent(P, {model: 'opus', effort: 'high'})"),
         False, None),
        ("agent( only inside comments → pass (0 calls)",
         wf("// agent('x')\n/* agent('y') */\nreturn 1"), False, None),
        ("call inside template ${} is checked too → deny",
         wf("const s = `v=${await agent('p', {label: 'l', effort: 'high'})}`"), True, "have no model (script, line 1)"),
        ("call inside template ${} with model → pass",
         wf("const s = `v=${await agent('p', {label: 'l', model: 'opus', effort: 'medium'})}`"), False, None),
        ("multi-line opts → pass",
         wf("const r = await agent(\n  'p',\n  {\n    label: 'x',\n    schema: S,\n    model: 'opus',\n    effort: 'high',\n  },\n)"), False, None),
        ("call missing inside a pipeline callback → deny (line 3)",
         wf("const r = await pipeline(\n  ITEMS,\n  it => agent(it.p, { label: it.k, schema: S, effort: 'high' }),\n  (a, it) => agent('v', { model: 'opus', effort: 'high' }),\n)"),
         True, "have no model (script, line 3)"),
        ("agentType: key is not seen as a call → pass",
         wf("const r = await agent('p', { agentType: 'general-purpose', model: 'sonnet', effort: 'medium' })"), False, None),
        ("saved workflow name (built in, no source) → pass",
         {"tool_name": "Workflow", "tool_input": {"name": "review-changes-builtin-nonexistent-zz"}}, False, None),
        ("quoted key {'model': 'opus'} → pass",
         wf("const r = await agent('p', { 'model': 'opus', label: 'x', 'effort': 'high' })"), False, None),
        # --- 2026-10-11 fable cap, haiku mark
        ("Workflow fable marks at 2 sites → pass (within cap)",
         wf("const a = await agent('p', {label: '[owner-approved: fable] judge', model: 'fable', effort: 'xhigh'})\nconst b = await agent('q', {label: '[owner-approved: fable] critic', model: 'fable', effort: 'xhigh'})\nconst c = await agent('r', {model: 'opus', effort: 'high'})"),
         False, None),
        ("Workflow fable marks at 3 sites → deny (line 1, 2, 3)",
         wf("const a = await agent('p', {label: '[owner-approved: fable]', model: 'fable', effort: 'high'})\nconst b = await agent('q', {label: '[owner-approved: fable]', model: \"fable\", effort: 'high'})\nconst c = await agent('r', { label: '[owner-approved: fable] x', model: 'fable', effort: 'high' })"),
         True, "fable agent() at 3 sites (line 1, 2, 3)"),
        # --- 2026-10-13 fable mark
        ("Agent fable without mark → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "fable", "effort": "high"}}, True, "to use fable"),
        ("Agent fable with mark → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: fable] subtle design judgment", "model": "fable", "effort": "xhigh"}}, False, None),
        ("Workflow fable without mark → deny (regression: an unmarked fable call in a parallel lane)",
         wf("const r = await parallel(G.map(g => () => agent(g.p, { label: 'verify:' + g.key, model: 'fable', effort: 'high' })))"), True, "fable agent() (line 1) is allowed only"),
        ("Workflow fable mark only in a comment outside the call → deny",
         wf("// [owner-approved: fable]\nconst a = await agent('p', {model: 'fable', effort: 'high'})"), True, "fable agent() (line 2) is allowed only"),
        ("Workflow fable mark at 1 site + opus → pass",
         wf("const a = await agent('p', {label: '[owner-approved: fable] judge', model: 'fable', effort: 'xhigh'})\nconst b = await agent('q', {model: 'opus', effort: 'high'})"), False, None),
        ("Workflow haiku without mark, effort medium → pass (haiku needs no tag)",
         wf("const a = await agent('p', {model: 'haiku', effort: 'medium'})"), False, None),
        ("Workflow haiku effort low → deny (low is denied for every model)",
         wf("const a = await agent('p', {model: 'haiku', effort: 'low'})"), True, "denied for every model"),
        ("Workflow an old haiku mark left in the label is harmless → pass",
         wf("const a = await agent('p', {label: '[owner-approved: haiku] parsing', model: 'haiku', effort: 'medium'})"), False, None),
        ("Workflow full ID claude-haiku-4-5 → pass",
         wf("const a = await agent('p', {model: 'claude-haiku-4-5', effort: 'medium'})"), False, None),
        ("Workflow full ID claude-opus-5-5 → pass",
         wf("const a = await agent('p', {model: 'claude-opus-5-5', effort: 'high'})"), False, None),
        # --- 2026-10-11 external review findings: where values are read, nesting, non-literals, inherit, parse failure
        ("text model: 'opus' inside a prompt string does not fool it → deny (actually fable)",
         wf("const a = await agent(\"use model: 'opus'\", {model: 'fable', effort: 'high'})"), True, "fable agent() (line 1) is allowed only"),
        ("only nested object metadata.model → deny (missing)",
         wf("const a = await agent('p', {metadata: {model: 'opus'}, label: 'x', effort: 'high'})"), True, "have no model (script, line 1)"),
        ("model of a nested agent() does not hide the outer one missing → deny (line 1)",
         wf("const a = await agent(await agent('inner', {model: 'opus', effort: 'high'}), {label: 'outer', effort: 'high'})"), True, "have no model (script, line 1)"),
        ("model is a variable → deny (not a literal)",
         wf("const M = pick()\nconst a = await agent('p', {model: M, effort: 'high'})"), True, "model is not a string literal"),
        ("model is a ternary 'opus' ? 'haiku' : 'sonnet' → deny",
         wf("const a = await agent('p', {model: 'opus' ? 'haiku' : 'sonnet', effort: 'high'})"), True, "model is not a string literal"),
        ("model is a parenthesized expression ('haiku') → deny",
         wf("const a = await agent('p', {model: ('haiku'), effort: 'high'})"), True, "model is not a string literal"),
        ("Workflow model: 'inherit' → deny",
         wf("const a = await agent('p', {model: 'inherit', effort: 'high'})"), True, "is not allowed - to inherit"),
        ("Agent model inherit → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "inherit", "effort": "high"}}, True, "is not allowed - to inherit"),
        ("Agent model name outside the allow list → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "gpt-6", "effort": "high"}}, True, "not in the allow list (fable / opus / sonnet / haiku)"),
        ("Agent haiku without mark, effort medium → pass (haiku needs no tag)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "haiku", "effort": "medium"}}, False, None),
        ("Agent haiku effort low → deny (low is denied for every model)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "haiku", "effort": "low"}}, True, "denied for every model"),
        ("Agent opus effort low → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "low"}}, True, "denied for every model"),
        ("Agent sonnet effort low → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "sonnet", "effort": "low"}}, True, "denied for every model"),
        ("Agent effort 'Low' (uppercase) → the floor deny, not a lowercase hint (fixing the case would only earn a second deny)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "Low"}}, True, "denied for every model"),
        ("Agent effort unknown value → the allow list shown does not include low",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "ultra"}}, True, "allow list (medium/high/xhigh/max)"),
        ("Agent haiku effort xhigh (within the cap) → pass (no haiku-only ceiling)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "haiku", "effort": "xhigh"}}, False, None),
        ("Agent old role marks [haiku role] [verify] left in the prompt are harmless → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[haiku role: lint] [verify: lint 0 hits] x", "model": "haiku", "effort": "medium"}}, False, None),
        ("Workflow sonnet effort low → deny (line 2)",
         wf("const a = await agent('p', {model: 'opus', effort: 'high'})\nconst b = await agent('q', {model: 'sonnet', effort: 'low'})"), True, "line 2: effort 'low' is denied for every model"),
        ("regex literal /[/*]/ → deny (fail-closed, reported as a regex literal)",
         wf("const r = /[/*]/\nconst a = await agent('p', {model: 'haiku', effort: 'low'})"), True, "regex literal"),
        # --- 2026-10-13 evening effort
        ("Agent without effort → deny (inherits the session effort)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus"}}, True, "no effort"),
        ("Agent effort value outside the allow list → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "ultra"}}, True, "effort 'ultra' is not in the allow list"),
        ("Agent effort max without mark → deny (cap xhigh)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "max"}}, True, "above the cap"),
        ("Agent effort max with mark → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: max] final judgment", "model": "opus", "effort": "max"}}, False, None),
        ("Agent effort xhigh (within the default cap) → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "xhigh"}}, False, None),
        ("Workflow effort missing on one of two → deny (line 2)",
         wf("const a = await agent('p', {model: 'opus', effort: 'high'})\nconst b = await agent('q', {model: 'opus'})"), True, "have no effort (script, line 2)"),
        ("Workflow effort variable → deny (not a literal)",
         wf("const E = 'high'\nconst a = await agent('p', {model: 'opus', effort: E})"), True, "effort is not a string literal"),
        ("Workflow effort ternary → deny",
         wf("const a = await agent('p', {model: 'opus', effort: big ? 'xhigh' : 'low'})"), True, "effort is not a string literal"),
        ("Workflow effort max mark inside that call → pass",
         wf("const a = await agent('p', {label: '[owner-approved: max] judge', model: 'opus', effort: 'max'})"), False, None),
        ("Workflow effort max mark only in a comment outside the call → deny",
         wf("// [owner-approved: max]\nconst a = await agent('p', {model: 'opus', effort: 'max'})"), True, "above the cap"),
        ("Workflow effort only inside a nested object → deny (missing)",
         wf("const a = await agent('p', {model: 'opus', metadata: {effort: 'high'}})"), True, "no effort"),
        ("text effort: 'low' inside a prompt string does not fool it → deny (actually omitted)",
         wf("const a = await agent(\"use effort: 'low'\", {model: 'opus'})"), True, "no effort"),
        # --- 2026-10-13 evening refutation review: opts shape, key boundaries, comment before value, shorthand, lowercase
        ("opts ternary (two objects) → shape deny (bypass where the first branch max passed without a mark)",
         wf("const a = await agent('p', big ? {model: 'opus', effort: 'max'} : {model: 'opus', effort: 'high'})"), True, "2 object literals"),
        ("opts ternary (variable : object) → shape deny",
         wf("const a = await agent('p', big ? OPTS : {model: 'opus', effort: 'high'})"), True, "expression before the opts object"),
        ("opts spread → shape deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'high', ...(c ? {effort: 'max'} : {})})"), True, "spread"),
        ("opts computed key ['effort'] → shape deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'high', ['effort']: 'max'})"), True, "computed key"),
        ("opts getter → shape deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'high', get effort() { return 'max' }})"), True, "get/set"),
        ("opts followed by .x → shape deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'high'}.x)"), True, "expression after the opts object"),
        ("$effort: is not the key → no effort deny",
         wf("const a = await agent('p', {model: 'opus', $effort: 'high'})"), True, "no effort"),
        ("o.effort : inside a label value is not the key → pass",
         wf("const a = await agent('p', {model: 'opus', effort: 'high', label: big ? cfg.effort : 'judge'})"), False, None),
        ("shorthand {effort} → deny, reported as a variable",
         wf("const effort = 'high'\nconst a = await agent('p', {model: 'opus', effort})"), True, "shorthand"),
        ("comment before the value effort: /*j*/ 'high' → pass",
         wf("const a = await agent('p', {model: 'opus', effort: /*judge*/ 'high'})"), False, None),
        ("effort 'High' (uppercase) → deny, asks for lowercase",
         wf("const a = await agent('p', {model: 'opus', effort: 'High'})"), True, "in lowercase"),
        ("${} in the prompt template, array values, and trailing commas are not shape violations → pass",
         wf("const a = await agent(`k=${key} v=${f(x)}`, {model: 'opus', effort: 'high', files: [a, b], schema: {type: 'object'},},)"), False, None),
        ("Agent effort 'XHIGH' (uppercase) → deny, asks for lowercase",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "XHIGH"}}, True, "in lowercase"),
    ]
    # lowering the cap through env makes levels above it deny without a mark (put it in settings.json env to cover every session)
    cap_cases = [
        ("SUBAGENT_EFFORT_CAP=high: Agent xhigh without mark → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "xhigh"}}, True, "the cap 'high'"),
        ("SUBAGENT_EFFORT_CAP=high: Agent xhigh with mark → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: xhigh] judge", "model": "opus", "effort": "xhigh"}}, False, None),
        ("SUBAGENT_EFFORT_CAP=high: Workflow high → pass",
         wf("const a = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("SUBAGENT_EFFORT_CAP=bogus: falls back to the default cap (xhigh) → max deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "max"}}, True, "the cap 'xhigh'"),
        ("SUBAGENT_EFFORT_CAP=high: Workflow xhigh without mark → deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'xhigh'})"), True, "the cap 'high'"),
        ("SUBAGENT_EFFORT_CAP=high: Workflow xhigh mark inside that call → pass",
         wf("const a = await agent('p', {label: '[owner-approved: xhigh] judge', model: 'opus', effort: 'xhigh'})"), False, None),
        ("SUBAGENT_EFFORT_CAP=max: Agent max without mark → pass (cap is max)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "max"}}, False, None),
        # effort floor (low is denied for every model) and a cap below the floor
        ("SUBAGENT_EFFORT_CAP=low: a cap below the floor (medium) is raised to the floor → medium passes",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "medium"}}, False, None),
        ("SUBAGENT_EFFORT_CAP=low: high denied without a mark (cap medium - a 0.2.0 cap=low setting does not silently loosen)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "high"}}, True, "the cap 'medium'"),
        ("SUBAGENT_EFFORT_CAP=low: high with a mark → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: high] x", "model": "opus", "effort": "high"}}, False, None),
        ("SUBAGENT_EFFORT_CAP=medium: haiku high denied without a mark (cap medium)",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "haiku", "effort": "high"}}, True, "the cap 'medium'"),
        ("SUBAGENT_EFFORT_CAP=max: low is denied even when the cap is max",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus", "effort": "low"}}, True, "denied for every model"),
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write("const a = await agent('p', { label: 'x', effort: 'high' })\n")
        tmp = fh.name
    cases.append(("scriptPath missing model → deny (scriptPath)",
                  {"tool_name": "Workflow", "tool_input": {"scriptPath": tmp}}, True, "scriptPath"))
    cases.append(("scriptPath unreadable → deny (fail-closed)",
                  {"tool_name": "Workflow", "tool_input": {"scriptPath": tmp + ".nope"}}, True, "cannot read"))
    # nested workflow() targets (found by the round-4 candidate run, 2026-10-28): the child script never reaches this hook as a tool call
    nest = tempfile.mkdtemp(prefix="guard-nest-")
    os.makedirs(os.path.join(nest, ".claude", "workflows"))
    with open(os.path.join(nest, ".claude", "workflows", "child-max.js"), "w", encoding="utf-8") as fh:
        fh.write("const a = await agent('p', {model: 'haiku', effort: 'max'})\n")
    with open(os.path.join(nest, "child-good.js"), "w", encoding="utf-8") as fh:
        fh.write("const a = await agent('p', {model: 'sonnet', effort: 'medium'})\n")
    with open(os.path.join(nest, "child-low.js"), "w", encoding="utf-8") as fh:
        fh.write("const a = await agent('p', {model: 'opus', effort: 'low'})\n")
    with open(os.path.join(nest, "child-nests.js"), "w", encoding="utf-8") as fh:
        fh.write("const a = await workflow('child-max')\n")
    with open(os.path.join(nest, ".claude", "workflows", "child-hashbang.js"), "w", encoding="utf-8") as fh:
        fh.write("#!`\nconst a = await agent('p', {model: 'haiku', effort: 'max'})\n//`\n")

    def nested(script):
        return {"tool_name": "Workflow", "tool_input": {"script": script}, "cwd": nest}

    cases += [
        ("nested workflow('name') whose saved script uses effort max without a mark → deny", nested("const r = await workflow('child-max')"), True, "nested workflow('child-max')"),
        ("nested workflow({scriptPath}) relative to cwd, child good → pass", nested("const r = await workflow({scriptPath: 'child-good.js'})"), False, None),
        ("nested workflow({scriptPath}) whose child uses effort low → deny (the floor applies to child scripts)", nested("const r = await workflow({scriptPath: 'child-low.js'})"), True, "denied for every model"),
        ("nested workflow({scriptPath}) whose child nests a max grandchild → deny", nested("const r = await workflow({scriptPath: 'child-nests.js'})"), True, "nested workflow('child-max')"),
        ("nested workflow(variable) → deny (target unknown)", nested("const r = await workflow(name)"), True, "workflow() target"),
        ("nested workflow({scriptPath: template with ${}}) → deny", nested("const r = await workflow({scriptPath: `${dir}/x.js`})"), True, "scriptPath (line"),
        ("nested workflow('unknown-name') → pass (built-in or absent, nothing to read)", nested("const r = await workflow('no-such-saved-workflow')"), False, None),
        ("workflow alias → deny", nested("const w = workflow\nawait w('child-good')"), True, "workflow is used somewhere other than a call"),
        ("nested scriptPath unreadable → deny", nested("const r = await workflow({scriptPath: 'missing.js'})"), True, "cannot read"),
    ]
    for token in ("fable", "opus", "sonnet", "haiku", "effort", "omit", "/usage", "low", OWNER_ENV):
        if token not in GUIDE:
            print("FAIL - GUIDE text is missing %r" % token)
            sys.exit(1)
    print("PASS - GUIDE text has all 9 tokens (fable/opus/sonnet/haiku/effort/omit//usage/low/owner env), length %d chars" % len(GUIDE))
    failed = 0

    def run(name, payload, expect_deny, must_contain):
        if must_contain and must_contain in GUIDE:   # GUIDE is appended to every deny reason, so text found there cannot tell which gate blocked
            print("FAIL -", name, "| must_contain %r is inside GUIDE (use reason-only text)" % must_contain)
            return 1
        reason = decide(payload)
        ok = (reason is not None) == expect_deny
        if ok and must_contain and must_contain not in (reason or ""):
            ok = False
        print(("PASS" if ok else "FAIL"), "-", name, ("" if ok else " | reason=%r" % reason))
        return 0 if ok else 1

    # owner name env SUBAGENT_GUARD_OWNER - the marks change with it
    owner_cases = [
        ("SUBAGENT_GUARD_OWNER=alice: Agent fable '[alice-approved: fable]' → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[alice-approved: fable] judge", "model": "fable", "effort": "high"}}, False, None),
        ("SUBAGENT_GUARD_OWNER=alice: Agent fable '[owner-approved: fable]' → deny (name mismatch)",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: fable] judge", "model": "fable", "effort": "high"}}, True, "needs alice approval"),
        ("SUBAGENT_GUARD_OWNER=alice: Workflow fable '[alice-approved: fable]' → pass",
         wf("const a = await agent('p', {label: '[alice-approved: fable] judge', model: 'fable', effort: 'high'})"), False, None),
        ("SUBAGENT_GUARD_OWNER=alice: Agent effort max '[alice-approved: max]' → pass",
         {"tool_name": "Agent", "tool_input": {"prompt": "[alice-approved: max] final", "model": "opus", "effort": "max"}}, False, None),
        ("SUBAGENT_GUARD_OWNER=: empty means the default → '[owner-approved: fable]' passes",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: fable] judge", "model": "fable", "effort": "high"}}, False, None),
        ("SUBAGENT_GUARD_OWNER=<your name>: a placeholder means unset → '[owner-approved: fable]' passes",
         {"tool_name": "Agent", "tool_input": {"prompt": "[owner-approved: fable] judge", "model": "fable", "effort": "high"}}, False, None),
    ]
    # review findings: regex literals that pair their quotes, division, more than one tier name, marks inside comments
    review_cases = [
        ("agent() between two regex literals with quotes is blanked → deny",
         wf("const a = s.replace(/\"/g, '')\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\nconst b = t.replace(/\"/g, '')"), True, "cannot be parsed"),
        ("division a / b is not a regex → pass",
         wf("const x = (a + 1) / 2\nconst y = n / m\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("model with two tier names (opus-haiku) → deny",
         {"tool_name": "Agent", "tool_input": {"prompt": "x", "model": "opus-haiku", "effort": "high"}}, True, "more than one tier"),
        ("agent() between two return /'/ regexes → deny",
         wf("const f = s => { return /'/.test(s) }\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\nconst g = s => { return /'/.test(s) }"), True, "cannot be parsed"),
        ("regex at the head of a template expression ${/'/…} → deny",
         wf("const t = `${/'/.source}`\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\nconst u = `${/'/.source}`"), True, "cannot be parsed"),
        ("i++ / 2 and n-- / k are division → pass",
         wf("let i = 1, n = 4\nconst y = i++ / 2\nconst z = n-- / k\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("a mark inside a comment within the parentheses counts → pass",
         wf("const r = await agent('p', { /* [owner-approved: fable] judge */ model: 'fable', effort: 'high' })"), False, None),
        ("a / after an identifier is division (not a keyword) → pass",
         wf("const avg = total / count\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("a quoted string broken across lines → deny (syntax error, fail-closed)",
         wf("const s = 'abc\ndef'\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), True, "cannot be parsed"),
        # review round 1: ternary and escaped keys, regex after `)` or `...`, CRLF continuation
        ("`c ? model : 'opus'` inside a label is not the model key → the real fable is seen → deny",
         wf("const model = 1\nconst a = await agent('p', {model: 'fable', effort: 'high', label: c ? model : 'opus'})"), True, "is allowed only"),
        ("`c ? 'effort' : 'high'` inside a label is not the effort key → the real max is seen → deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'max', label: c ? 'effort' : 'high'})"), True, "above the cap"),
        ("a unicode escape inside a quoted key ('eff\\u006frt' overrides effort at runtime) → shape deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'high', 'eff\\u006frt': 'max'})"), True, "escape sequence"),
        ("a regex after an if header `)` whose quote pairs with a later regex on one line → deny (regex literal)",
         wf("if (a) /'/.test(s); const r = await agent('p', {model: 'haiku', effort: 'max'}); if (b) /'/.test(t)"), True, "regex literal"),
        ("a regex after a spread (...) whose quote pairs with a later regex → deny (regex literal)",
         wf("const xs = [.../'/.source]; const r = await agent('p', {model: 'haiku', effort: 'max'}); const ys = [.../'/.source]"), True, "regex literal"),
        ("a regex after an if header that ends in // (opens a line comment that hides the rest of the line) → deny",
         wf("if (x) /a//1; const r = await agent('p', {model: 'haiku', effort: 'max'})\nreturn r"), True, "regex literal"),
        ("a regex after an if header that ends in /* (opens a block comment across lines) → deny",
         wf("if (x) /a/*2\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\nif (y) /b*/.test(t)"), True, "regex literal"),
        ("a regex after a while header with nested parens → deny",
         wf("while (f(g(x))) /y/.test(z)\nconst r = await agent('p', {model: 'haiku', effort: 'max'})"), True, "regex literal"),
        ("division after a call's `)` → pass (Math.round(budget.remaining()/1000))",
         wf("const FLEET = Math.round(budget.remaining()/1000)\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("division after a parenthesized expression and after `]` → pass",
         wf("const h = (a + b) / 2\nconst k = xs[0] / 3\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("division, a string and a trailing comment on one line → pass",
         wf("const pct = done / total + '%' // progress\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("two divisions around a string → pass",
         wf("const t = a / b + ' of ' + c / d\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("a line comment ended by a bare CR → the agent() after it is seen → deny (fable)",
         wf("// note\rconst r = await agent('p', {model: 'fable', effort: 'high'})\n"), True, "is allowed only"),
        ("a unicode line separator (U+2028) after a line comment → deny",
         wf("// note const r = await agent('p', {model: 'haiku', effort: 'max'})\nreturn r"), True, "line separator"),
        ("a quoted key with a backslash-newline line continuation (effort at runtime) → shape deny",
         wf("const a = await agent('p', {model: 'opus', effort: 'high', 'eff\\\nort': 'max'})"), True, "escape sequence"),
        ("an HTML-style comment opener in code position → deny",
         wf("<!-- /*\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\n*/ return r"), True, "HTML-style"),
        # review round 3: contexts the paren stack missed, and the safety net that makes a misread context harmless
        ("a regex after a for-await header → deny (regex literal)",
         wf("for await (const x of xs) /'/.test(x); const r = await agent('p', {model: 'haiku', effort: 'max'}); for await (const y of ys) /'/.test(y)"), True, "regex literal"),
        ("a regex after extends → deny (regex literal)",
         wf("class A extends /'/.constructor {}; const r = await agent('p', {model: 'haiku', effort: 'max'}); class B extends /'/.constructor {}"), True, "regex literal"),
        ("a regex after a unary plus (1 + +/'/) → caught by the safety net (unpaired quote before the next slash)",
         wf("const n = 1 + +/'/.source.length; const r = await agent('p', {model: 'haiku', effort: 'max'}); const m = 1 + +/'/.source.length"), True, "unpaired quote"),
        ("a misread regex that ends in // (safety net: comment opener glued to a word) → deny",
         wf("const n = 1 + +/a//1; const r = await agent('p', {model: 'haiku', effort: 'max'})\nreturn r"), True, "glued to a word"),
        ("--> after a block comment that spans lines → deny (HTML-style)",
         wf("const a = 1 /*\n*/ --> `\nconst r = await agent('p', {model: 'haiku', effort: 'max'})\n`"), True, "HTML-style"),
        ("property names are not keywords: cfg.default / 2 and arr.with(0, 1) / 2 → pass",
         wf("const h = cfg.default / 2\nconst k = arr.with(0, 1) / 2\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("division followed by a spaced trailing comment → pass",
         wf("const half = n / 2 // half of n\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("division followed by a comment glued to a digit (x/2//c) → deny (put a space before the comment)",
         wf("const half = x/2//c\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), True, "glued to a word"),
        ("division, an unpaired quote and a second slash on one line → deny (split the line)",
         wf("const n = total / 2; const u = 'a/b'\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), True, "unpaired quote"),
        ("division followed by a string without a slash → pass",
         wf("const t = total / count + ' items'\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("a // comment that runs to the end of the script with no final newline → pass (found by the acorn differential fuzz)",
         wf("const r = await agent('p', {model: 'opus', effort: 'high'}) // done"), False, None),
        ("CRLF line continuation inside a string → pass",
         wf("const s = 'ab\\\r\ncd'\r\nconst r = await agent('p', {model: 'opus', effort: 'high'})"), False, None),
        ("a regex after `)` with escaped slashes opens a line comment that hides the rest of the line → deny (backslash in code)",
         wf("if (x) /a\\/\\//.test(s); const r = await agent('p', {model: 'haiku', effort: 'max'})"), True, "cannot be parsed"),
        ("an identifier escape in a bare key (\\u006dodel) → deny (backslash in code)",
         wf("const a = await agent('p', {\\u006dodel: 'haiku', effort: 'max'})"), True, "cannot be parsed"),
    ]
    saved_cap = os.environ.pop("SUBAGENT_EFFORT_CAP", None)   # run with the default cap (the caller's values are restored at the very end)
    saved_owner = os.environ.pop(OWNER_ENV, None)
    for name, payload, expect_deny, must_contain in cases:
        failed += run(name, payload, expect_deny, must_contain)
    for name, payload, expect_deny, must_contain in cap_cases:
        os.environ["SUBAGENT_EFFORT_CAP"] = name.split(":")[0].split("=")[1]   # the case name head (SUBAGENT_EFFORT_CAP=<value>) is the env value
        failed += run(name, payload, expect_deny, must_contain)
    os.environ.pop("SUBAGENT_EFFORT_CAP", None)                 # the owner cases run with the default cap too
    for name, payload, expect_deny, must_contain in owner_cases:
        os.environ[OWNER_ENV] = name.split(":")[0].split("=", 1)[1]
        failed += run(name, payload, expect_deny, must_contain)
    os.environ.pop(OWNER_ENV, None)
    issue_cases = _argument_cases(wf) + _target_cases(nest) + _blank_cases(wf, nest) + _shape_cases(wf, nest) + _slash_cases(wf, nest)
    for name, payload, expect_deny, must_contain in review_cases + issue_cases:
        try:
            failed += run(name, payload, expect_deny, must_contain)
        except Exception as e:                                  # the hook would deny here too, but only by accident: every shape needs a reason of its own
            print("FAIL -", name, "| internal error %s: %s" % (e.__class__.__name__, e))
            failed += 1
    copy_reason = _installed_copy_reason(nest)
    ok = "denied for every model" in (copy_reason or "")
    print(("PASS" if ok else "FAIL"), "- issue 8: a workflow saved in the Claude home this hook is installed in is read → deny | reason=%r" % (copy_reason or "")[:80])
    failed += 0 if ok else 1
    reasons = _config_dir_reasons(nest)
    denied = [key for key in ("set", "project", "shadowed", "relative") if "denied for every model" in (reasons[key] or "")]
    ok = len(denied) == 4 and reasons["unset"] is None and reasons["clean"] is None
    print(("PASS" if ok else "FAIL"), "- $CLAUDE_CONFIG_DIR adds the session's own config folder to where a saved workflow name is read (also relative to the session cwd), "
          "the project is still read while it is set, a clean file there passes, and the folder is not looked for when the variable is unset | denied=%r unset=%r clean=%r"
          % (denied, reasons["unset"], reasons["clean"]))
    failed += 0 if ok else 1
    import time
    big = "const r = await agent('p', {model: 'opus', effort: 'high', schema: {type: 'object', properties: {" + ",".join("k%d: {type: 'string'}" % i for i in range(1500)) + "}}})"
    t0 = time.time(); big_reason = decide(wf(big)); dt = time.time() - t0
    ok = big_reason is None and dt < 2.0
    print(("PASS" if ok else "FAIL"), "- a 1500-key schema passes in under 2 seconds (linear depth table) | %.2fs reason=%r" % (dt, big_reason))
    failed += 0 if ok else 1
    long_results = _long_comment_results(wf) + [_nested_calls_result(wf)]
    for ok, text in long_results:
        print(("PASS" if ok else "FAIL"), "- issue 8:", text)
        failed += 0 if ok else 1
    if saved_cap is not None:                                # the caller's env comes back only after every case ran
        os.environ["SUBAGENT_EFFORT_CAP"] = saved_cap
    if saved_owner is not None:
        os.environ[OWNER_ENV] = saved_owner
    try:
        _settings = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "settings.json")   # the Claude home this hook is installed in
        _st = json.load(open(_settings, encoding="utf-8"))
        _env = _st.get("env") or {}
        print("%s env: owner=%s cap=%s (what Claude Code passes to hooks - a terminal shell does not carry it)"
              % (_settings, _env.get(OWNER_ENV) or "(unset -> default %s)" % OWNER_DEFAULT,
                 _env.get("SUBAGENT_EFFORT_CAP") or "(unset -> %s)" % EFFORT_CAP_DEFAULT))
        _cap = str(_env.get("SUBAGENT_EFFORT_CAP") or "").strip().lower()
        if _cap in EFFORTS and EFFORTS.index(_cap) < EFFORTS.index(EFFORT_MIN):
            print("WARN - settings.json env SUBAGENT_EFFORT_CAP=%s is below the floor (%s); the hook uses %s as the cap" % (_cap, EFFORT_MIN, EFFORT_MIN))
        if "SUBAGENT_HAIKU_ROLE_MODE" in _env:
            print("WARN - settings.json env still has the old key SUBAGENT_HAIKU_ROLE_MODE (no longer read since 0.3.0) - safe to remove")
    except Exception as e:
        print("settings.json next to this hook's folder not readable (%s) - skipped the env summary" % e.__class__.__name__)
    cases = cases + cap_cases + owner_cases + review_cases + issue_cases + ["installed-copy", "config-dir", "big-schema"] + long_results
    try:
        os.unlink(tmp)
        shutil.rmtree(nest, ignore_errors=True)
    except OSError:
        pass
    print("self-test: %d/%d PASS" % (len(cases) - failed, len(cases)))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    if "--self-test" in sys.argv[1:]:
        _self_test()
    try:
        payload = json.load(sys.stdin)
        reason = decide(payload)
    except Exception as e:  # fail-closed - if the hook dies, it must not fall through to allow
        deny("subagent-model-guard blocked by an internal error (fail-closed): %s: %s - check ~/.claude/hooks/subagent-model-guard.py" % (e.__class__.__name__, e))
    if reason:
        deny(reason)
