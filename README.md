<div align="center">

<a href="https://github.com/mysoul7306/lapbar"><img src="https://raw.githubusercontent.com/mysoul7306/lapbar/main/docs/assets/logo.svg" alt="lapbar logo: a lap bar over a roller coaster track" width="112"></a>

# lapbar

**An expensive model for thinking, cheap models for the legwork.**

A Claude Code harness enforced by hooks, plus a report that shows what the split is worth.<br />
Named after the lap bar on a roller coaster: it keeps you in your seat, it is not a cage.

[![PyPI](https://img.shields.io/pypi/v/lapbar?style=flat-square&color=419BFF)](https://pypi.org/project/lapbar/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://github.com/mysoul7306/lapbar/blob/main/pyproject.toml)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-2EA44F?style=flat-square)](https://github.com/mysoul7306/lapbar/blob/main/pyproject.toml)
[![CI](https://img.shields.io/github/actions/workflow/status/mysoul7306/lapbar/ci.yml?branch=main&style=flat-square&label=ci)](https://github.com/mysoul7306/lapbar/actions/workflows/ci.yml)
[![MIT license](https://img.shields.io/badge/license-MIT-F4C430?style=flat-square)](https://github.com/mysoul7306/lapbar/blob/main/LICENSE)

<sub>**English** · [한국어](https://github.com/mysoul7306/lapbar/blob/main/README.ko.md)</sub>

[Quick Start](#quick-start) • [How It Works](#how-it-works) • [What gets installed](#what-gets-installed) • [Using it](#using-it) • [Upgrading](#upgrading) • [The report](#what-lapbar-report-measures) • [License](#license)

<img src="https://raw.githubusercontent.com/mysoul7306/lapbar/main/docs/assets/hero.svg" alt="An Agent call that names no model is denied by subagent-model-guard and allowed once model and effort are written out. git push origin main is denied by git-push-guard, a push of a feature branch is allowed. lapbar report, the author's ten days at list price: actual $3,100.75, $4,299.48 at the head model's rate, saved $1,198.73 (27.9%)." width="880">

<sub>What the hooks answer and three lines of the report, both shortened. The numbers are <a href="#one-data-point-the-authors">the author's ten days</a> at list price, not a promise.</sub>

</div>

`lapbar install` drops a small set of hooks, rules, skills and agents into `~/.claude`;
`lapbar report` reads your own transcripts and shows how much cheaper your subagents were than the same requests at the head model's rate.

- 🧠 **A subagent call has to name its model and effort.** A call that names none inherits the head model, so a hook denies it and says what to write. 384 self-test cases.
- 🚧 **A push to a protected branch is denied.** develop / main / master / dev, plus the names you add. Merges by the AI, pushes by a human. 1,180 self-test cases.
- 📊 **Your own numbers, from day one.** `lapbar report` re-prices your subagent requests at the head model's rate, at list price (an estimate, not an invoice). [The author's ten days](#one-data-point-the-authors), with a fable head and mostly opus subagents: $3,100.75 in total instead of $4,299.48, 27.9% less.
- 🪶 **Zero dependencies.** Python 3.11+ standard library only. `install` keeps any file of yours that differs; only `--force` overwrites it, and it leaves a backup.

## Quick Start

**Requirements:** Python 3.11+ (standard library only, zero dependencies), [Claude Code](https://claude.ai/code) whose `Agent` tool has an `effort` parameter and which has the `Workflow` tool (latest as of 2026-10; without those, use the guards alone and skip `/lane` and `/review-lane`)

**Platform:** macOS and Linux. That is where it is tested (CI runs on Ubuntu). Windows is untested and not supported: hooks are wired as `python3 <path>`, paths in `settings.json` are handled as POSIX paths, the push guard reads POSIX shell commands (bash, zsh) and not PowerShell or cmd, and its time budget needs `signal.setitimer`.

```bash
pipx install lapbar           # or: uv tool install lapbar
lapbar install --dry-run      # what would be installed, nothing written
lapbar install                # then restart Claude Code
lapbar doctor                 # everything in place, hook self-tests pass
```

To take only part of it, name the categories (`hooks`, `scripts`, `rules`, `skills`, `agents`):

```bash
lapbar install --only hooks,scripts   # the guards and their scripts, no rules, skills or agents
```

`lapbar doctor` then lists the files you left out as missing; the self-test and probe lines still say whether the guards work.

`lapbar install` will:
1. Copy the hooks, rules, skills and agents listed in [What gets installed](#what-gets-installed) into `~/.claude`
2. Keep every file of yours that differs from the package and tell you which (`--force` overwrites it and leaves a backup)
3. Wire the hooks into `settings.json` after saving `settings.json.bak-<time>`; a wiring that is already there is not added twice

From source:

```bash
git clone https://github.com/mysoul7306/lapbar && cd lapbar
pipx install .                # or: pip install .
```

After that:

| Command | What you get |
|---|---|
| `lapbar report --since <install date>` | your own numbers, from your own transcripts ([what it measures](#what-lapbar-report-measures)) |
| `lapbar session` | one session: hook injection, rules loaded, subagent models, tokens |
| `lapbar doctor` | every asset in place and wired, each hook's self-test, each guard probed with a sample input |

## How It Works

```
Agent / Task / Workflow call ──> subagent-model-guard ──> denied unless model and effort are literals
git push (Bash)              ──> git-push-guard       ──> denied when it goes to a protected branch
session start                ──> memory-lint-hook     ──> a note, only when the memory folder has a problem
~/.claude/projects/*.jsonl   ──> lapbar report        ──> what the tier split was worth, at list price
```

The most expensive thing in Claude Code is the head model doing the legwork. Subagent work - scanning files, review lenses, collection - is just as good on a cheaper model, but an `Agent` / `Workflow` call that doesn't name a model inherits the head model. So hooks block that.

- **model and effort must be literals** - `subagent-model-guard.py` denies an `Agent` / `Task` / `Workflow` call whose model or effort is missing, a variable or a ternary. `opus`, `sonnet` and `haiku` need no tag (which one to use is left to the calling session); the top tier (fable) passes only with an approval tag inside that same call. Effort `low` is denied for every model.
- **lane loop** - `/lane` (the head only decodes, decomposes and synthesizes; read is opus high, collect is sonnet medium, refute is opus xhigh) and `/review-lane` (3 lenses → 2 refuters, agent cap 10) turn that split into a procedure.
- **protected-branch push block** - `git-push-guard.py` denies pushes to develop / main / master / dev, resolving refspec and upstream to decide, and failing closed when it can't. Merges by the AI, pushes by a human. Other integration branches are added by env.
- **memory hygiene** - `memory-lint-hook.py` checks the memory directory at session start for broken links, public IPs, secrets, router size, and files that are misplaced or that no index points to.

The model guard is **regex-based** and the push guard reads a command with a small shell reader of its own. Both are a safety net against the AI accidentally pushing or forgetting a model, not a sandbox against deliberate evasion (config injection, words that only exist at run time, shell tricks). Known evasion shapes are closed one by one as self-test cases (push 1,180, model 384). The model guard's JS reader is checked against a real parser by a differential fuzz (`tools/fuzz/`). A fuzz only finds what its generator builds: until 0.4.1 the generator wrote every `agent()` call with two arguments, so the 0 bypasses it reported for 0.4.0 missed the calls with one, three or spread arguments. With the wider generator, 20,000 scripts give 714 bypasses on 0.4.0 and 0 on this version. An AST-parser rewrite is the next milestone. The two guards are described in full in the folded sections below.

## What gets installed

| Kind | File | What it does |
|---|---|---|
| hook | `hooks/subagent-model-guard.py` (PreToolUse: Task, Agent, Workflow) | forces model and effort literals, denies effort `low`, the top tier needs a tag. `--self-test` 384 cases |
| hook | `hooks/git-push-guard.py` (PreToolUse: Bash) | denies develop / main / master / dev push plus names added by env, also through a shell alias or function, fail-closed. `--self-test` 1,180 cases |
| hook | `hooks/memory-lint-hook.py` (SessionStart) + `scripts/memory-lint.py` | checks the memory directory (links, index listing, public IPs, secrets, size) and notifies only on problems, most urgent first, once per session. Knows the flat layout and type folders (`feedback/`, `reference/`, an optional `router/`). A check that could not run is reported as `[check failed]`, entries it could not read as `SKIPPED`. The hook and the script read the same `memory-lint.json` in the Claude home they are installed in (`allow_ip`, 8.8.8.8 and 8.8.4.4 when it is not set), so the command a notice prints gives the result the hook saw. An `allow_ip` entry that is neither an IP nor a CIDR is a failed check too: the reason names the place of the entry, not its value |
| hook | `hooks/git-readonly-guard.py` (agent-scoped PreToolUse: Bash, not wired into `settings.json`) | allowlist for read-only git inside the `scout-git` agent: pipes, redirects, write subcommands and unknown options are denied, `--no-ext-diff` is forced. A value glued to a short option (`-n5`, `-L1,10`) is read; a form that would start a configured program (`git status -v`, a `%G` placeholder) is denied. `--self-test` 179 cases |
| rule | `rules/zsh-pitfalls.md` | silent-failure traps in the Bash tool's zsh (incident-based). Written on macOS with zsh and the largest file here (about 39 KB, loaded every session): on another shell it mostly costs context, so leave the rules out with `--only` |
| rule | `rules/security.md` | output hygiene - keep values from leaking when you read config, env, wrappers |
| rule | `rules/memory-scope.md` | four buckets for deciding which scope a memory belongs in |
| rule | `rules/subagent-review.md` | review-lane size, model tiers, the read-only principle |
| rule | `rules/git-workflow.md` | branches, commits, worktrees, push permissions |
| skill | `commands/lane.md`, `commands/review-lane.md` + `scripts/*-workflow.js` | the lane loop and review-lane procedures |
| agent | `agents/review-readonly.md` | a read-only reviewer with only Read, Grep, Glob (the lane's refute / review role) |
| agent | `agents/scout-git.md` | a git history scout for planning ("did this exist before, when and why") whose Bash is limited to read-only git by the hook above, declared in its own frontmatter |

`lapbar install` **never overwrites your files** (if contents differ it skips and tells you; use `--force` to overwrite). Before writing `settings.json` it keeps a `settings.json.bak-<time>`, and it won't re-add a hook wiring that is already there. The target is written into `settings.json`, the skills and the agents as an absolute path under the name you gave: a `~/.claude` that is a symlink stays `~/.claude` there and is not replaced by the folder it points at, so what this install writes goes on working when the link is pointed at another folder. Paths that 0.4.1 or older wrote with the folder behind the link are kept and their rows say `names the folder the target links to`; `lapbar install --force` rewrites them (skills, agents and the hook commands lapbar wired). Two cases are not covered: a link whose own name needs shell quoting (a blank, for example) is written as the folder it points at, and a hook line that names a folder the link no longer points at is left for you to remove.

`lapbar doctor` checks that every asset is in place and wired, runs each hook's `--self-test`, feeds each guard a sample input and checks that it really denies or allows (a guard that fails to load is otherwise silent), and verifies that every hook command in `settings.json` (lapbar's or not) points at a file that exists and compiles. The probes run with the `env` block of `settings.json`, as the hooks do. A hook command is read word by word like a shell reads it (`python3 -W ignore x.py`, `uv run --directory d python x.py`, `env -C d`); where an unknown flag hides which word is the script, the line is a `WARN`, which is counted but does not fail.

`lapbar session` reads one session transcript (the current one when run inside Claude Code, else `--latest` or a path) and prints, in under 40 lines, how many characters each hook injected (head session only; subagent transcripts are not scanned for hooks yet), which instruction files were loaded and how big they are, which subagent types ran on which model and effort, and the token usage on both sides. Use it before cleaning up memory or trimming rules.

Hook messages are English. The rule files and the `/lane`, `/review-lane` procedures are in Korean (the working language of the person who uses this harness). Copy and edit them as you like - that is why `install` never overwrites.

## Using it

1. `lapbar install` → restart Claude Code
2. When you call a subagent, name the model and effort (fable also needs a tag and `low` is denied). If you don't, the hook blocks it and shows why.
3. Review with `/review-lane`, long tasks with `/lane`.
4. Occasionally look at the numbers with `lapbar report`, and at one session with `lapbar session`.
5. For "was this ever here before?" questions during planning, hand the question to the `scout-git` agent; its git is read-only.

<details>
<summary><strong>The model guard in detail</strong></summary>

`subagent-model-guard.py` runs before every `Agent`, `Task` and `Workflow` call. It reads the call statically (the `Agent` input, or the text of the Workflow script) and either lets it through or denies it with a reason that names what to change. It never edits the call.

### What must be in the call

| Field | Rule |
|---|---|
| `model` | one string literal naming a tier. `opus`, `sonnet` and `haiku` pass as they are (which of the three to use is left to the calling session); `fable` needs a tag (next table). Full IDs such as `claude-opus-5-5` are mapped to their tier. `inherit`, variables, ternaries, parenthesized expressions and names with two tier words (`opus-haiku`) are denied. Allowed tiers live in the hook's single `TIERS` table |
| `effort` | one lowercase literal: `medium`, `high`, `xhigh` or `max`. `low` is denied for every model (in a trial a haiku run at low effort ignored its output instructions, so the floor was set at `medium`, and one rule for all tiers is simpler than a per-tier window). Anything above `SUBAGENT_EFFORT_CAP` needs a tag (with the default cap, that is `max`). An omitted effort would inherit the session effort, so it is denied |
| Workflow `agent()` opts | one flat object literal, as the second of exactly two plain arguments: `agent('p', undefined, {…})`, `agent({…})` and `agent(...a, {…})` are denied, because JS takes something else as opts there. An object chosen by a ternary, spread, computed keys, getters / setters, identifier escapes, and a shorthand or a method named `model` or `effort` (`{effort}`, `effort() {}`, quoted or not, also after a literal of the same name) are denied. A key counts only right after `{` or `,`, so `label: c ? model : 'x'` is not a `model` key. If a key repeats, the last one wins, as in JS |
| Workflow sources | every source the call names is read: `script`, `scriptPath` and a saved `name`. `scriptPath` may start with `~` and a relative path is resolved from the session folder; a `script` that is not a string is denied. A saved `name` is looked for as `workflows/<name>.js` in `~/.claude`, in the Claude home the hook is installed in, in `$CLAUDE_CONFIG_DIR` when the session sets it (a config folder per account keeps its own `workflows/`) and in the `.claude` of the session folder; every file found is checked |
| fable count | at most 2 fable `agent()` call sites per Workflow script, even with tags |

### Tags

A tag is plain text inside the same call: the `prompt` of an `Agent` / `Task`, or anywhere inside the parentheses of a Workflow `agent()` (label, prompt, even a comment). The hook cannot know whether the owner really approved; writing a tag without approval is a rule violation, not something it detects.

| Tag | Lets through |
|---|---|
| `[owner-approved: fable]` | fable (up to the 2-site cap) |
| `[owner-approved: max]` (or another level) | that effort level above the cap |

haiku needs no tag. It fits work the parent verifies mechanically - test-result aggregation, lint queue cleanup, grep summaries, checksum comparison - and the parent should run that check on the output rather than trust it.

`owner` is the default name in the tags; `SUBAGENT_GUARD_OWNER` replaces it (`[alice-approved: fable]`).

### Settings (`env` block of `settings.json`)

`lapbar install` does not write these. Claude Code passes the `env` block of `settings.json` to hooks; a terminal shell does not, so the hook's `--self-test` prints the values it finds in the `settings.json` of the Claude home it is installed in (the raw values, before any fallback).

| Key | Default | Effect |
|---|---|---|
| `SUBAGENT_EFFORT_CAP` | `xhigh` | highest effort allowed without a tag: one of `medium`, `high`, `xhigh`, `max`. `low` is below the floor and is raised to `medium`; any other value falls back to `xhigh` |
| `SUBAGENT_GUARD_OWNER` | `owner` | name inside the approval tags. A value left as a `<placeholder>` counts as unset |

If you set the owner name, replace `owner-approved` with the same name in the installed rules and procedures too (`rules/subagent-review.md`, `commands/lane.md`, `commands/review-lane.md`, `scripts/lane-workflow.js`; `grep -rl owner-approved ~/.claude` finds them all). Otherwise the rules tell the model to write a tag the hook no longer accepts.

```json
"env": {
  "SUBAGENT_EFFORT_CAP": "xhigh",
  "SUBAGENT_GUARD_OWNER": "alice"
}
```

### What a Workflow script may not contain

To find `agent()` calls the hook blanks strings and comments with a small state machine. It is not a JS parser, so a few constructs are refused outright because they could open a string or comment state at the wrong place and hide an `agent()` call from it. Every deny names the construct and the fix.

| Refused | Why | Do instead |
|---|---|---|
| a regex literal `/…/` where JS reads one: at the start of the script, after an operator or one of `( [ { } , ; :`, after a spread, after a keyword such as `return`, or after the `)` of an `if` / `while` / `for` / `with` header | a quote or a comment opener inside the regex pairs up with later text, and everything in between is blanked | `new RegExp('…')` |
| a division followed on the same line by an unpaired quote and another `/` (`n / 2; const u = 'a/b'`), or by a comment glued to a word (`x/2//c`) | the same shape as a misread regex; this is the safety net for contexts the hook cannot classify | split the line, or put a space before the comment |
| a backslash outside strings and comments | a regex body with escaped slashes, or an identifier escape such as `\u006dodel` | `new RegExp('…')`, plain identifiers |
| an unescaped newline or CR inside a `'` / `"` string (a `\` line continuation is fine), U+2028 / U+2029 anywhere, `<!--` or `-->` in code | JS treats these as line ends or comments, the hook would not | template literals for multi-line text, remove the separators |
| `workflow()` whose target is not a string literal or `{scriptPath: '<literal>'}`, or `workflow` used other than as a direct call | the child script never reaches the hook as a tool call, so the hook reads the target file (a saved name, looked for in the places listed under Workflow sources above, or a path relative to the session cwd) and checks it the same way, up to 3 levels | a literal name or path |
| `agent` used other than as a direct call (alias, argument, property, `o['agent']` with the name read as JS reads it, escapes included), or reached through `eval`, `Function`, `globalThis`, the word `this`, a `with` block, or `constructor` (as a member, destructured or in quotes; the method of a class is fine) | call sites cannot be counted | call `agent(...)` directly |
| `agent()` inside the arguments of `agent()` more than 8 levels deep | the checks read the arguments of every call, and their time grows with the depth | build the inner results first |
| a hashbang line (`#!`), or a character outside ASCII that is no letter or digit in code position (a combining mark, U+203F, a zero-width joiner) | JS reads a comment or a part of a name there, the hook would not | remove it; in strings and comments any character is fine |

Division after an identifier, a number, `]` or a non-header `)` is read as division: `Math.round(budget.remaining()/1000)`, `done / total + '%' // progress` and `a / b + ' of ' + c / d` pass.

### Checking it

`python3 ~/.claude/hooks/subagent-model-guard.py --self-test` runs 384 regression cases and prints the env values it found. `lapbar doctor` runs that self-test and three probes (missing model, valid call, effort low) against the installed copy. The hidden-call shapes found so far are listed in `CHANGELOG.md`.

**What it does not see.** A member name that only exists at run time (`o['ag' + 'ent']`, `const k = 'constructor'; f[k]`, `Reflect.get(f, name)`), and a `workflow()` reached as a member of something else (`ctx.workflow(…)`), whose script is not read. The hook reads text with patterns; it is a net under a call that forgets its model, not a sandbox.

</details>

<details>
<summary><strong>The push guard in detail</strong></summary>

`git-push-guard.py` denies a push that goes to `develop`, `main`, `master` or `dev`. The whole destination name is compared, so `feat/dev-tools`, a remote named `dev` and a redirect to `/dev/null` pass.

### More protected names

They go in the `env` block of `settings.json` (the hook reads its own environment, not variables typed in front of a command):

| Key | Value | Meaning |
|---|---|---|
| `PUSH_GUARD_EXTRA_BRANCHES` | comma-separated names, e.g. `staging,production` | these exact names are protected too |
| `PUSH_GUARD_EXTRA_PREFIXES` | comma-separated name heads, e.g. `release_` | every name that starts with one of them is protected (`release_2026` yes, `feat/release_x` no) |

Both are empty by default and only add names - the four built-in ones cannot be removed. Entries may be written as `refs/heads/staging` or `heads/staging`, and a prefix may end in one `*` (`release_*` means `release_`). An entry that cannot be a branch name (a blank, `*`, `?`, `[`, `~`, `^`, `:` or a backslash left in it) would protect nothing without a word, so it blocks every git push until it is fixed; the message names the variable and the entry. Other git commands are not affected.

### How a command is read

The guard reads a command the way a shell does. Comments, redirects (`git push origin 2>&1`), group ends (`(cd repo && git push origin develop)`, `{ git push origin }`) and background marks (`develop&`, `&!`) are not part of a branch name, and a symbol inside quotes is only a letter. Quoted words (`"git" push`), global options whose value contains a blank (`git -C "/a b" push`), `heads/develop` and shortened long options (`--mirr`, `--recurse-sub check`) are judged by where the push really goes. Pattern refspecs (`refs/heads/*`) and a matching push (`:`) are always denied.

**Expansions are denied.** A push whose remote, options or refspec contain a shell expansion (`$BRANCH`, `$(...)`, backticks, `<(...)`, `{a,b}`) is denied, even on a feature branch, because the guard cannot know what git will receive. Write the branch name out, or use `git push -u origin HEAD`. One exception: a refspec that is exactly `$(git branch --show-current)`, `$(git rev-parse --abbrev-ref HEAD)` or `$(git symbolic-ref --short HEAD)`, quoted or not, is read as the current branch.

**Quoted text.** A push inside a one-line quoted text (`bash -c 'git push origin feat/x'`, `eval '...'`, an ssh string, an array) is denied whatever its target: move it out into a top-level command. A quoted text of several lines is read as a script of its own, quotes and comments included, and each push in it is judged by where it goes. A push there has to name its destination: one that depends on the current branch (`git push`, `HEAD`) is denied, because the script may run somewhere else. The same holds for the words that `eval` and `ssh` join into a command.

**Heredocs.** A heredoc body is read the same way, as a script of its own, because it may be fed to a shell. An apostrophe in a commit message or a note does not block the command by itself; a body that cannot be read as a script is checked line by line, and a line there that still shows a push is denied. A script line such as `git push origin "$BRANCH"` is denied as an expansion: write such files with the editor tool instead. `git "$@"` or `git $X` in a body is denied as well, also in a script that is only written to a file: the guard cannot tell a body that is stored from one that is run (`bash <<'EOF'`, `cat <<'EOF' | sh`, a file that is written and run), so such a file is written with the editor tool too.

**Settings in front of git.** `--config-env`, `-c alias.*`, `-c include.*` and a variable that can change which repository, config or git program a push uses (`GIT_CONFIG*`, `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_NAMESPACE`, `GIT_EXEC_PATH`, `HOME`, `XDG_CONFIG_HOME`) block every git command they stand in, because an alias or a config from somewhere else can turn any subcommand into a push. Any other `GIT_*` variable (`GIT_EDITOR`, `GIT_PAGER`) blocks only a command with the word push in it.

**Shell aliases and functions.** Claude Code starts its Bash tool from a snapshot of your shell, so an alias such as `gp` (`git push`) works there although the word git is nowhere in the command. The guard reads the aliases and functions of that snapshot (`shell-snapshots/` in the Claude config folder). An alias that stands where a command starts is replaced by its value and judged like the written command: `gp origin develop` is denied, `gp origin feat/x` passes. That also holds inside `if`, a loop, a group, a function body defined in the same command, the words written after `eval`, and after an `alias` line in the same command. A call of a shell function whose body holds a push is denied wherever it goes. A name that is only an argument or part of a text (`echo gp`, a commit message, a file written with a heredoc) is left alone.

**git config in the same command.** `git config` that writes an alias or an include is denied like `-c alias.*`. A key that decides where a push goes (`push.default`, `remote.pushdefault`, `remote.<name>.push`, `remote.<name>.mirror`, `branch.<name>.remote`, `.pushremote`, `.merge`) counts as if it had been given with `-c`, for every push of that command: `git config push.default matching && git push` is denied. Three of them can also send a branch that is named without a `:` somewhere else: `remote.<name>.push`, `branch.<name>.merge`, and a `push.default` other than `nothing`, `matching`, `simple` or `current`. Next to one of those, `git push origin feat/x` is denied too. Any other key (`remote.origin.url`, `user.name`) and reading a key (`git config --get remote.origin.url`) change nothing.

**A subcommand that is not written.** `git $cmd`, `git "$@"` and `git ${OPTS} status` are denied, in a command and in a heredoc body: an expansion where git reads its options or its subcommand may be a push.

**Where shells disagree.** A `#` glued to a symbol is a comment in one place and part of a pattern in another (`[[ x =~ (^|#) ]]`, zsh `(a)#b`), so such a command is read both ways and denied when either reading shows a protected push. A `$'...'` text with an escape in it counts as an expansion. Escapes that some shell may read as a letter, a digit or the end of the word (`\x74`, `\x{74}`, `\164`, `\0`, `\C-@`, `\u0074`) are counted where they are written and not decoded, because shells do not agree on them: one of them next to git or push, or two of them anywhere in the command (added up over the depths of wrapping), and it is refused. A color code (`\x1b`, `\033`) or a non-ASCII `\u00b7` is not one of them. A command that takes more than 10 seconds to judge is refused as well: a hook that runs out of time would let it through.

**What it does not see.** A push whose words only exist at run time (`$GIT push`, `bash -c "git $SUB"`, `printf 'git %s origin develop\n' push | sh`, `echo push | sh -c 'read x; git $x origin develop'`, `bash -c 'x=pu; git ${x}sh origin develop'`), a list with commas when no tool the guard knows splits it and no command of the line is a shell, `eval` or `source` (`$(echo git,push,origin,develop | lua split.lua)`, the same output run by `find . -exec sh -c`), a text that only becomes a command when `eval` reads it a second time (`eval \$\'gi\\x74\' ...`), a folder or branch that changes inside the same command (`cd other-repo && git push`, `git checkout develop && git push origin HEAD` are judged by the folder and branch from before the command), a heredoc fed to a shell somewhere else (judged by the local folder and branch), a script that is written in one command and run in a later one, a git program called by another name (`git-push`), and `push.default=upstream`, which can send a named feature branch to a protected upstream. `git config --get alias.x` is denied like a definition of an alias.

The same holds for shell names. An alias or a function that is only named at run time is not seen: `X=gp; $X origin develop`, `eval $X`, a `trap` text, a file that is written and then sourced, a new shell (`zsh -ic 'gp origin develop'`). Neither is what the repository already holds before the command: an alias in the git config, an upstream that is a protected branch, a `.git/config` edited as a file. The guard is a net under an AI that pushes by accident, not a sandbox.

### Denied on purpose: what to write instead

These are the denials that come up in everyday use. Each row was run against this version.

| Denied | Why | Write this |
|---|---|---|
| `git push origin $BRANCH` | the guard cannot know what git receives | `git push origin feat/x`, `git push -u origin HEAD`, or `"$(git branch --show-current)"` as the whole refspec |
| `bash -c 'git push origin feat/x'`, `echo "next: git push origin feat/x"`, `grep -rn 'git push' docs/` | a one-line quoted text that holds both words is not judged | run the push as a top-level command; search for one word (`grep -rn 'push'`) or for `'git.push'`; print the note without the word git |
| `git commit -m "docs: git push origin develop is denied"` | same rule | write the message to a file with the editor tool, then `git commit -F msg.txt` |
| a commit message or a PR body in a heredoc or a quoted text of several lines that has a line such as `2. git push`, or a symbol like `(#41)` next to those words | a body is read as a script, and a push there must name its destination | `git commit -F msg.txt`, `gh pr create --body-file body.md` |
| `GIT_SHA=$(git rev-parse --short HEAD) && docker push "app:${GIT_SHA}"` | a variable named `GIT_*` next to the word push | another name: `IMAGE_SHA=...` |
| `GIT_DIR=/x/.git git status`, `HOME=/tmp/h git status` | they change which repository or config git uses | `git -C /x status` |
| `sub=status; git $sub`, `f() { git "$@"; }; f status` | the subcommand is not written | write the subcommand |
| `zsh run.sh; echo "tools: git, push, merge"`, `echo "git, push" \| sed s/a/b/` | a list with commas that reads as a push once the commas are gone, next to a command that runs a shell or a tool that rewrites text | take the list out of that command; a message of `git commit -m` is not counted, a longer one goes in with `git commit -F msg.txt` |
| `cat > g.sh <<'EOF'` with a line `git "$@"` in the body | a heredoc body is read as a script, and nothing tells one that is stored from one that is run | write the file with the editor tool |
| `cd ../worktree && git push` from a checkout of `develop` | the branch is taken from the folder the command starts in | name it: `git push origin feat/x` |
| `git push --dry-run origin develop`, `gp origin develop` | a protected branch, also as a dry run and through an alias | pushes of protected branches are the owner's |

A deny is the hook's answer, not an error: the message says which rule fired. Do not work around it; hand the push to a person.

### Checking it

`python3 ~/.claude/hooks/git-push-guard.py --self-test` runs 1,180 regression cases in a temporary repository. `lapbar doctor` runs it and four probes (protected push, feature push, push to `dev`, a feature branch with `dev` in its name).

</details>

## Upgrading

Run `lapbar install --force` after every upgrade, so hooks, rules, procedures and scripts move together. A plain `lapbar install` keeps every file that differs from the package, and `lapbar doctor` then fails the new probes. Overwritten files are backed up, so re-apply your own edits (an owner name, for example) from the backup.

**From 0.4.1 to 0.4.2**

- Model guard: a session started with `CLAUDE_CONFIG_DIR` has the saved workflows of that folder (`$CLAUDE_CONFIG_DIR/workflows/`) read too, so `Workflow({name: …})` of a script saved there can be denied now (`effort: 'low'`, a missing model, an untagged `fable`). Sessions without the variable see no change.
- `lapbar install`, `lapbar doctor`: a target that is a symlink (`~/.claude` linked into a dotfiles folder) is written under its own name and no longer as the folder it points at. If 0.4.1 or older installed into such a home, the rows of the skills, agents and hook wiring that still name that folder say so, and `lapbar install --force` rewrites them; `settings.json` is backed up first. A hook line that names a folder the link no longer points at is left for you to remove.
- Memory lint: an `allow_ip` entry that is neither an IP nor a CIDR ends the script with exit code 2 and a reason (it was a traceback and exit code 1), and the hook reports it as `[check failed]` with the same reason. A wrapper that tells 1 (problems found) from 2 (could not check) now sees 2 here.

**From 0.4.0 to 0.4.1**

- push guard: a shell alias or function that pushes is judged like the written command, so `gp origin develop` is denied. `git $cmd` and `git "$@"` are denied, also as a line of a heredoc body (write a script that holds such a line with the editor tool). `git config` of a key that decides where a push goes is denied next to a push in the same command. A hook input that cannot be read is denied.
- Model guard: `agent()` takes its opts as the second of exactly two plain arguments. A script with the word `this`, a `with` block, `.constructor`, a hashbang line, or a character outside ASCII that is no letter or digit in code position is denied. None of the author's 780 saved workflow scripts was newly denied.
- `scout-git`: `git status -v` is denied (it prints a diff through the configured textconv program). Glued option values such as `-n5` are accepted now.
- Memory lint: `MEMORY_LINT_SKIP_DIRS` compares whole path components. An entry that relied on a piece of a name (`/.priv` for `/.private`) no longer matches: write the whole name. Without `allow_ip` in `memory-lint.json` both the hook and the script allow 8.8.8.8 and 8.8.4.4 (the hook used to allow only the first, the script run by hand both). The hook reads its script, config and state from the Claude home it is installed in, so an install with `--target` no longer looks at `~/.claude`.
- `lapbar report`: sessions on Fable 5.2, Opus 5.6 and Sonnet 5.6 are priced now (they were `$0 [unpriced]`), and the Sonnet 5.5 cache-read rate is corrected, so a report over the same period can differ from one made with 0.4.0.
- `lapbar doctor` can print `WARN` lines. They are counted in the last line and do not change the exit code.

**From 0.3.0 to 0.4.0**

- `dev` is a protected branch now. A push of a branch called `dev` from Claude is denied.
- A push written as `git push origin $BRANCH` is denied, also on a feature branch: write the name out or use `HEAD`.
- A memory with no router and no type folders that keeps `feedback_*.md` or `reference_*.md` at its root gets `STRAY` and exit code 1: move those files into `feedback/` and `reference/` and update their links in `MEMORY.md`.

**From 0.2.0**

- `--only hooks --force` updates the hook alone, after which the 0.2.0 collect lane (`effort: 'low'`) is denied; update `scripts/lane-workflow.js`, `commands/lane.md` and `rules/subagent-review.md` with it.
- Grep your own saved workflows for `effort: 'low'`.

## What `lapbar report` measures

`lapbar report` reads the transcripts (jsonl) under `~/.claude/projects/`, collects per-request model and tokens (input, output, cache read / write) and prices them at list price. The saving it shows is a **counterfactual: the same subagent requests, same tokens, re-priced at the head model's rate**. It needs no before / after setup, so numbers show up on day one.

```bash
lapbar report                          # whole history
lapbar report --since <install date>   # since you turned the hooks on
lapbar report --head claude-opus-5-5   # if the inferred head model is not yours
lapbar report --json                   # the same report as JSON
```

What it does and does not say:

- The saving is the price gap between your head model and the models your subagents ran on. The gap depends on the pair. Fable 5.1 over Opus 5.5 (the author's ten days below) is 2.5x on input and output and 1.25x on cache reads. Fable 5.2 over Opus 5.6 is 2x on input and output and nothing on cache reads, so a subagent load that is mostly cache reads saves far less there. An opus head with opus subagents is a gap of zero. A sonnet head with opus subagents comes out negative (the report then says `cost $X more`).
- It does not claim you would have made the same calls without the harness. Each subagent starts its own context, so "everything on the head model, inline" would use fewer tokens than this counterfactual. Read it as what the tier split is worth, not as a savings guarantee.
- Rates are public list price (`src/lapbar/prices.json`, 16 models as of 2026-12-22) × tokens, so they are an **estimate**, not an invoice. Models missing from the table count as $0 on both sides and are marked `[unpriced]`. Cache writes at 1-hour TTL are priced at input × 2 (an estimate). Haiku 5.5 has two price tiers by prompt size and the report only has sums per model, so it is priced at the higher tier: an upper estimate. An id of another platform (`us.anthropic.claude-opus-5-5-20261001-v1:0`, `claude-opus-5-5@20261001`) is priced as the plain model. Override with `--prices <file>`; when two keys of that file mean the same model, the later one wins.
- Each requestId is counted once (one response leaves a record per content block; the record with the largest output is kept). `<synthetic>` is excluded. Head vs subagent is classified by file path (`<session>.jsonl` vs `subagents/`), which assumes the post-2026-10 transcript layout.
- Give the head model with `--head`, or it is inferred as the costliest model on the head side (shown as `inferred` in the output).

### One data point: the author's

Head model Fable 5.1, subagents 97% Opus 5.5, heavy Workflow use, the 10 days after turning the hooks on (2026-10-13 to 2026-10-22, one run of `lapbar report --since 2026-10-13 --until 2026-10-22` at the end of that period, with the price table of that release; part of those transcripts has been cleaned up since, so the numbers stand as recorded):

| Metric | Value |
|---|---|
| Requests | 17,432 (head 6,852, subagent 10,580, of which workflow 8,031) |
| Actual cost (list-price estimate) | $3,100.75 |
| Total with the same subagent requests at the head rate | $4,299.48 |
| **Saving** | **$1,198.73** - 27.9% of the counterfactual |

Head-side cost ($1,930) is the same on both sides, so the subagent share alone went from $2,369 to $1,171 (× 0.49). 94% of subagent tokens were cache reads, where the Fable 5.1 / Opus 5.5 gap is only 1.25x; that is why it is not 2.5x cheaper.

<details>
<summary><strong>Troubleshooting</strong></summary>

| Problem | Solution |
|---------|----------|
| A subagent call is denied | The message names what is missing. Write `model` and `effort` as string literals in that call (`model: 'opus'`, `effort: 'high'`); `low` is denied, fable needs a tag |
| A push of a feature branch is denied with `a shell symbol` | The remote, an option or the refspec holds an expansion (`$BRANCH`, `$(...)`). Write the branch name out, or use `git push -u origin HEAD` |
| A command is denied with `a git push inside quotes` | The push is inside `bash -c`, `eval`, an ssh string or another quoted text (in a text of several lines, a push that does not name its branch): run it as a top-level command. If it is a commit message that mentions a push, pass the message with `git commit -F <file>` |
| `gp origin develop` (or another alias of yours) is denied | The guard reads the aliases and functions of your shell snapshot and judges what they stand for. A protected branch stays the owner's, with or without an alias |
| `git $cmd` or `git "$@"` is denied | The subcommand is not written, so it may be a push. Write the subcommand. A script that holds such a line is written with the editor tool, not with a heredoc |
| A git command with no push in it is denied with `git config injection` | A variable in front of it can change which repository or config git uses (`GIT_DIR`, `GIT_CONFIG_*`, `HOME` ...). Use `git -C <folder>` or a config file instead |
| Every `git push` is denied and the message names `PUSH_GUARD_EXTRA_BRANCHES` or `PUSH_GUARD_EXTRA_PREFIXES` | An entry of that variable cannot be a branch name. Fix it in the `env` block of `settings.json` |
| `lapbar doctor` fails a probe after an upgrade | A plain `lapbar install` kept the older hook. Run `lapbar install --force` |
| `lapbar doctor` prints `WARN` for a hook command | An unknown flag hides which word of that command is the script, so the file was not checked. Nothing is wrong by itself; the line is there so that it is not read as checked |
| `lapbar report` shows `$0 [unpriced]` | That model is not in the price table of this version. Upgrade, or pass a table of your own with `--prices <file>` |
| `SECRET?` on an English sentence at session start | A key word such as `token:` followed by a word of 6 or more letters looks like a lowercase secret. Drop the colon or reorder the words |
| `[check failed]` at session start | The memory check could not run (a missing script, a broken `memory-lint.json`, a crash); the line says which. `python3 ~/.claude/scripts/memory-lint.py <memory dir>` shows the full output |
| `STRAY` after upgrading to 0.4.0 | A `feedback_` or `reference_` file sits outside its type folder. Move it into `feedback/` or `reference/` and update its link in `MEMORY.md` |

</details>

## What was removed from the public release

The rules, lane procedures and the `review-readonly` agent in this repo were extracted from one person's live `~/.claude` with **`lapbar bundle`**; the hooks and the `scout-git` agent are authored here (marked `keep` in the manifest, so `bundle` never overwrites them). The substitution table (`scrub_map.json`) holds the originals, so it lives only outside the repo (`$LAPBAR_SCRUB_MAP`) and the public code carries only digests. The extraction substituted or dropped terms of address, real names, accounts, home paths, project and company names, vendors, wrapper names, IPs and token patterns. `lapbar bundle --check` is the gate: in CI it looks only at generic patterns (home paths, IPs, JWTs, credential assignments, memory file names), while proper nouns (kept as digests) and terms of address are checked locally by the maintainer with `--require-map`. The external-access ledger hook (trust-ledger) is tightly coupled to a company wrapper table, so it is coming in a later release.

## Development

```bash
git clone https://github.com/mysoul7306/lapbar && cd lapbar
python3 -m unittest discover -s tests
PYTHONPATH=src python3 -m lapbar.cli --help
```

Zero dependencies (Python 3.11+ standard library only).

## License

[MIT](https://github.com/mysoul7306/lapbar/blob/main/LICENSE) - use, modify, share and sell it freely; keep the copyright notice.

**Why it is public** - using an expensive model for thinking and cheap models for the legwork is just sensible spending, and a sensible habit should be something anyone can pick up without asking. So it is public, under MIT.

## Credits

- Author and copyright: **rok_root** (license: MIT)
- Built with [Claude Code](https://claude.ai/code) - the hooks, rules and this tool were made in Claude Code sessions.
