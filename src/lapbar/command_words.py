"""Reads a hook command the way a shell does: words, quotes, substitutions, here-documents and
the simple commands between control operators. Nothing is run and no file is looked at.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import groupby

HOME_TOKENS = ("~", "$HOME", "${HOME}")
REDIRECT_CHARS = frozenset("<>")
COMMENT_START = "#"
# One piece of a command line. A word is a run of pieces with no space, newline or operator
# between them. Double quotes and expansions can nest, so _closing finds where those end.
SPACE, NEWLINE, OPERATOR, JOIN, SINGLE, DOUBLE, ESCAPED, BARE, EXPANSION, ARITHMETIC_COMMAND = (
    "space", "newline", "operator", "join", "single", "double", "escaped", "bare", "expansion", "arithmetic")
SHELL_PIECE = re.compile(
    r"""(?P<space>[ \t\r]+)|(?P<newline>\n)|(?P<operator>(?:(?!\(\()[();<>|&])+(?:(?<=(?<!<)<<)-)?)"""
    r"""|(?P<join>\\\n)|'(?P<single>[^']*)'|\\(?P<escaped>.)"""
    r"""|(?P<bare>(?:[^ \t\r\n();<>|&'"\\`$]|\$\{[A-Za-z_]\w*\}|\$(?![({]))+)""", re.DOTALL)
DOUBLE_QUOTE, BACKTICK, SUBSTITUTION, ARITHMETIC = '"', "`", "$(", "$(("
CLOSERS = {DOUBLE_QUOTE: '"', SUBSTITUTION: ")", "${": "}", BACKTICK: "`"}
ARITHMETIC_OPEN = "(("  # `(( x = 1 << 2 ))` is one word here: no redirection, no commands of its own
COMMENT_BEFORE = " \t\n;|&("  # a # right after one of these begins a comment
DOUBLE_QUOTE_ESCAPE = re.compile(r"\\(?:\n|([$`\"\\]))")
BACKTICK_ESCAPE = re.compile(r"\\([$`\\])")
ESCAPED_PAIR = re.compile(r"\\.", re.DOTALL)
PLAIN_VARIABLE = re.compile(r"\$[A-Za-z_]")
ESCAPED_VARIABLE = re.compile(r"(?<!\\)(?:\\\\)*\\\$[A-Za-z_]")
GLOB_CHARS = frozenset("*?[")
HEREDOC = re.compile(r"(?<!<)<<-?$")
HEREDOC_TABS = "<<-"  # this form drops leading tabs, also before the closing word
# A command may start right after one of these words, so a `case` there is the keyword.
COMMAND_FOLLOWS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "{", "!", "time"})
CASE, CASE_IN, CASE_END = "case", "in", "esac"
BRANCH_END = re.compile(r";[;&]")
# Where the reader is in the innermost `case`: before its subject, before `in`, in the patterns
# of a branch, or in the commands of a branch.
AT_SUBJECT, AT_IN, AT_PATTERN, AT_COMMANDS = "subject", "in", "pattern", "commands"


@dataclass(frozen=True)
class Heredoc:
    opener: str  # `<<EOF`
    body: str
    closed: bool  # False: no closing line, so the shell takes the whole rest as the body


class Word(str):
    """One shell word without its quotes, plus what the quotes decided."""

    operator: bool  # an unquoted `|`, `;`, `>>`, newline, ...
    literal_home: bool  # starts with ~ or $HOME, but quoted so that the shell keeps it as text
    unresolved: bool  # holds a glob or a command substitution: the shell makes another text of it
    commands: tuple[str, ...]  # what its unquoted command substitutions run
    kept_variable: bool  # holds a `$NAME` that quotes or a backslash keep as text
    heredoc: Heredoc | None  # the text that a `<<` operator reads

    def __new__(cls, text: str, operator: bool = False, literal_home: bool = False,
                unresolved: bool = False, commands: tuple[str, ...] = (),
                kept_variable: bool = False, heredoc: Heredoc | None = None) -> Word:
        word = super().__new__(cls, text)
        word.operator, word.literal_home = operator, literal_home
        word.unresolved, word.commands = unresolved, commands
        word.kept_variable, word.heredoc = kept_variable, heredoc
        return word


def split_command(command: str) -> list[Word]:
    """Shell-like split that also cuts `>>`, `|`, `;`, `&&` and newlines out of the words around
    them. A command substitution stays inside its word.

    A `#` inside a word is a plain character; an unquoted `#` at the start of a word begins a
    comment up to the end of the line. A here-document body is kept on its `<<` operator and gives
    no words. Raises ValueError on an unclosed quote or substitution."""
    words: list[Word] = []
    pieces: list[tuple[str, str]] = []
    position = line_start = 0
    while position < len(command):
        kind, text, position = _next_piece(command, position)
        if kind == BARE and not pieces and text.startswith(COMMENT_START):
            position = _line_end(command, position)
        elif kind in (SPACE, OPERATOR, NEWLINE, ARITHMETIC_COMMAND):
            words += [_word(pieces)] if pieces else []
            words += [_separator(kind, text)] if kind != SPACE else []
            pieces = []
            if kind == NEWLINE:
                line, position = _read_heredocs(command, position, words[line_start:])
                words = words[:line_start] + line
                line_start = len(words)
        elif kind != JOIN:
            pieces = [*pieces, (kind, text)]
    return words + ([_word(pieces)] if pieces else [])


def simple_commands(words: list[Word]) -> tuple[tuple[Word, ...], ...]:
    """Words of each simple command between control operators, without the patterns of a `case` and
    without redirections (the operator, its target, and an fd number right before it)."""
    words = _without_case_patterns(words)
    redirects = [i for i, w in enumerate(words) if w.operator and REDIRECT_CHARS & set(w)]
    fds = {i - 1 for i in redirects if i > 0 and words[i - 1].isdigit()}
    dropped = fds | {j for i in redirects for j in (i, i + 1)}
    kept = [w for i, w in enumerate(words) if i not in dropped]
    return tuple(tuple(group) for is_op, group in groupby(kept, key=lambda w: w.operator) if not is_op)


def heredoc_readers(words: list[Word]) -> tuple[tuple[tuple[Word, ...], Heredoc], ...]:
    """(simple command, here-document) for each command that is given one; the last one counts."""
    found = []
    for is_control, group in groupby(words, key=lambda w: w.operator and not REDIRECT_CHARS & set(w)):
        part = list(group)
        documents = [w.heredoc for w in part if w.heredoc is not None]
        commands = simple_commands(part)
        if not is_control and documents and commands:
            found = [*found, (commands[0], documents[-1])]
    return tuple(found)


def whole_substitution(word: Word) -> tuple[str, ...]:
    """The command inside a word that is one `$(...)` or one pair of backticks and nothing else."""
    opener = next((o for o in (SUBSTITUTION, BACKTICK) if word.startswith(o)), None)
    if opener is None:
        return ()
    try:
        end = _closing(word, len(opener), CLOSERS[opener])
    except ValueError:  # quoted text that only looks like a substitution
        return ()
    return _substituted(str(word)) if end == len(word) else ()


def _next_piece(command: str, position: int) -> tuple[str, str, int]:
    """(kind, text, end) of the piece that starts at `position`."""
    if command.startswith(ARITHMETIC_OPEN, position):
        end = _arithmetic_end(command, position)
        if end is None:  # two subshells: `((a) && (b))`
            return OPERATOR, command[position], position + 1
        return ARITHMETIC_COMMAND, command[position:end], end
    match = SHELL_PIECE.match(command, position)
    if match is not None:
        return match.lastgroup, match[match.lastgroup], match.end()
    opener = next((o for o in CLOSERS if command.startswith(o, position)), None)
    if opener is None:  # a lone ' or a backslash at the very end
        raise ValueError("unclosed quote")
    end = _closing(command, position + len(opener), CLOSERS[opener])
    if opener == DOUBLE_QUOTE:
        return DOUBLE, command[position + 1:end - 1], end
    return EXPANSION, command[position:end], end


def _arithmetic_end(command: str, position: int) -> int | None:
    """The position after `))`, or None when the two closing parentheses do not stand together."""
    try:
        end = _closing(command, position + len(ARITHMETIC_OPEN), ")")
    except ValueError:
        return None
    return end + 1 if command.startswith(")", end) else None


def _closing(text: str, at: int, closer: str) -> int:
    """The position after `closer`, for a quote or expansion whose inside starts at `at`."""
    waiting = [closer]
    while waiting:
        if at >= len(text):
            raise ValueError("unclosed quote")
        char, inside = text[at], waiting[-1]
        if char == "\\":
            at += 2
        elif char == inside:
            waiting.pop()
            at += 1
        elif inside == BACKTICK:
            at += 1
        elif char == "'" and inside != DOUBLE_QUOTE and waiting[-2:] != [DOUBLE_QUOTE, "}"]:
            at = text.find("'", at + 1) + 1 or len(text)
        elif char == COMMENT_START and inside == ")" and text[at - 1] in COMMENT_BEFORE:
            at = _line_end(text, at)
        else:
            opener = next((o for o in CLOSERS if text.startswith(o, at)), "")
            if not opener and char == "(" and inside == ")":
                opener, nested = char, ")"
            else:
                nested = CLOSERS.get(opener)
            waiting += [nested] if nested else []
            at += len(opener) or 1
    return at


def _line_end(text: str, at: int) -> int:
    end = text.find("\n", at)
    return len(text) if end < 0 else end


def _read_heredocs(command: str, position: int, line: list[Word]) -> tuple[list[Word], int]:
    """`line` with each `<<` operator holding its body, and `position` moved past those bodies."""
    read = list(line)
    for i, (operator, closer) in enumerate(zip(line, line[1:])):
        if operator.operator and HEREDOC.search(operator):
            body, position, closed = _heredoc_body(command, position, closer, operator.endswith(HEREDOC_TABS))
            opener = HEREDOC.search(operator)[0] + closer
            read[i] = Word(operator, operator=True, heredoc=Heredoc(opener, body, closed))
    return read, position


def _heredoc_body(command: str, start: int, closer: str, tabs: bool) -> tuple[str, int, bool]:
    """(body, position after the closing line, whether there was a closing line)."""
    position = start
    while position < len(command):
        line_start, end = position, _line_end(command, position)
        text, position = command[line_start:end], end + 1
        if (text.lstrip("\t") if tabs else text) == closer:
            return command[start:line_start], position, True
    return command[start:], position, False


def _separator(kind: str, text: str) -> Word:
    if kind != ARITHMETIC_COMMAND:
        return Word(text, operator=True)
    inner = text[len(ARITHMETIC_OPEN):-len("))")]
    return Word(ARITHMETIC_OPEN, commands=tuple(c for w in split_command(inner) for c in w.commands))


def _word(pieces: list[tuple[str, str]]) -> Word:
    text = "".join(DOUBLE_QUOTE_ESCAPE.sub(lambda m: m[1] or "", raw) if kind == DOUBLE else raw
                   for kind, raw in pieces)
    commands = tuple(c for kind, raw in pieces if kind == EXPANSION for c in _substituted(raw))
    return Word(text, literal_home=text.startswith(HOME_TOKENS) and not _home_is_live(pieces),
                unresolved=any(_is_unresolved(*piece) for piece in pieces), commands=commands,
                kept_variable=any(_keeps_variable(*piece) for piece in pieces))


def _is_unresolved(kind: str, raw: str) -> bool:
    if kind == DOUBLE:
        return BACKTICK in ESCAPED_PAIR.sub("", raw)
    return kind == EXPANSION or (kind == BARE and not GLOB_CHARS.isdisjoint(raw))


def _keeps_variable(kind: str, raw: str) -> bool:
    if kind == SINGLE:
        return PLAIN_VARIABLE.search(raw) is not None
    return raw == "$" if kind == ESCAPED else kind == DOUBLE and ESCAPED_VARIABLE.search(raw) is not None


def _substituted(raw: str) -> tuple[str, ...]:
    """The command inside `$(...)` or backticks; none for `${...}` and `$((...))`."""
    if raw.startswith(BACKTICK):
        return (BACKTICK_ESCAPE.sub(r"\1", raw[1:-1]),)
    if raw.startswith(SUBSTITUTION) and not raw.startswith(ARITHMETIC):
        return (raw[len(SUBSTITUTION):-1],)
    return ()


def _home_is_live(pieces: list[tuple[str, str]]) -> bool:
    """Whether the shell expands the ~ or $HOME this word starts with. A ~ counts only when it and
    everything up to the first slash are unquoted; $HOME also works inside double quotes."""
    kind, raw = pieces[0]
    if raw.startswith("~"):
        return kind == BARE and ("/" in raw or len(pieces) == 1)
    kind, raw = next(piece for piece in pieces if piece[1])
    return kind in (BARE, DOUBLE) and raw.startswith(HOME_TOKENS[1:])


def _without_case_patterns(words: list[Word]) -> list[Word]:
    """`words` without what stands between `in` or `;;` and the `)` of each branch of a `case`."""
    kept: list[Word] = []
    cases: list[str] = []  # one state per open `case`, the innermost last
    starts = True  # whether a command, or the first pattern of a branch, may start at this word
    for word in words:
        state = cases[-1] if cases else None
        if state == AT_PATTERN and not (starts and word == CASE_END):
            if word.operator and ")" in word:
                kept.append(word)
                cases[-1] = AT_PATTERN if BRANCH_END.search(word, word.index(")")) else AT_COMMANDS
            starts = word.operator and "|" not in word
            continue
        kept.append(word)
        if word.operator:
            if state == AT_COMMANDS and BRANCH_END.search(word):
                cases[-1] = AT_PATTERN
            starts = REDIRECT_CHARS.isdisjoint(word)
        elif state == AT_SUBJECT:
            cases[-1] = AT_IN
        elif state == AT_IN and word == CASE_IN:
            cases[-1], starts = AT_PATTERN, True
        elif starts and word == CASE:
            cases, starts = [*cases, AT_SUBJECT], False
        elif starts and word == CASE_END and cases:
            cases, starts = cases[:-1], False
        else:
            starts = starts and word in COMMAND_FOLLOWS
    return kept
