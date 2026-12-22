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

- 🧠 **A subagent call has to name its model and effort.** A call that names none inherits the head model, so a hook denies it and says what to write. 149 self-test cases.
- 🚧 **A push to a protected branch is denied.** develop / main / master / dev, plus the names you add. Merges by the AI, pushes by a human. 569 self-test cases.
- 📊 **Your own numbers, from day one.** `lapbar report` re-prices your subagent requests at the head model's rate, at list price (an estimate, not an invoice). [The author's ten days](#one-data-point-the-authors), with a fable head and mostly opus subagents: $3,100.75 in total instead of $4,299.48, 27.9% less.
- 🪶 **Zero dependencies.** Python 3.11+ standard library only. `install` keeps any file of yours that differs; only `--force` overwrites it, and it leaves a backup.

## Quick Start

**Requirements:** Python 3.11+ (standard library only, zero dependencies), [Claude Code](https://claude.ai/code) whose `Agent` tool has an `effort` parameter and which has the `Workflow` tool (latest as of 2026-10; without those, use the guards alone and skip `/lane` and `/review-lane`)

```bash
pipx install lapbar           # or: uv tool install lapbar
lapbar install --dry-run      # what would be installed, nothing written
lapbar install                # then restart Claude Code
lapbar doctor                 # everything in place, hook self-tests pass
```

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

The model guard is **regex-based** and the push guard reads a command with a small shell reader of its own. Both are a safety net against the AI accidentally pushing or forgetting a model, not a sandbox against deliberate evasion (config injection, words that only exist at run time, shell tricks). Known evasion shapes are closed one by one as self-test cases (push 569, model 149). The model guard's JS reader is checked against a real parser by a differential fuzz (`tools/fuzz/`, 0 bypasses in 20,000 scripts on this version, 60,000 on 0.2.0), and an AST-parser rewrite is the next milestone. The two guards are described in full in the folded sections below.

## What gets installed

| Kind | File | What it does |
|---|---|---|
| hook | `hooks/subagent-model-guard.py` (PreToolUse: Task, Agent, Workflow) | forces model and effort literals, denies effort `low`, the top tier needs a tag. `--self-test` 149 cases |
| hook | `hooks/git-push-guard.py` (PreToolUse: Bash) | denies develop / main / master / dev push plus names added by env, fail-closed. `--self-test` 569 cases |
| hook | `hooks/memory-lint-hook.py` (SessionStart) + `scripts/memory-lint.py` | checks the memory directory (links, index listing, public IPs, secrets, size) and notifies only on problems, most urgent first, once per session. Knows the flat layout and type folders (`feedback/`, `reference/`, an optional `router/`). A check that could not run is reported as `[check failed]`, entries it could not read as `SKIPPED` |
| hook | `hooks/git-readonly-guard.py` (agent-scoped PreToolUse: Bash, not wired into `settings.json`) | allowlist for read-only git inside the `scout-git` agent: pipes, redirects, write subcommands and unknown options are denied, `--no-ext-diff` is forced. `--self-test` 76 cases |
| rule | `rules/zsh-pitfalls.md` | silent-failure traps in the Bash tool's zsh (incident-based) |
| rule | `rules/security.md` | output hygiene - keep values from leaking when you read config, env, wrappers |
| rule | `rules/memory-scope.md` | four buckets for deciding which scope a memory belongs in |
| rule | `rules/subagent-review.md` | review-lane size, model tiers, the read-only principle |
| rule | `rules/git-workflow.md` | branches, commits, worktrees, push permissions |
| skill | `commands/lane.md`, `commands/review-lane.md` + `scripts/*-workflow.js` | the lane loop and review-lane procedures |
| agent | `agents/review-readonly.md` | a read-only reviewer with only Read, Grep, Glob (the lane's refute / review role) |
| agent | `agents/scout-git.md` | a git history scout for planning ("did this exist before, when and why") whose Bash is limited to read-only git by the hook above, declared in its own frontmatter |

`lapbar install` **never overwrites your files** (if contents differ it skips and tells you; use `--force` to overwrite). Before writing `settings.json` it keeps a `settings.json.bak-<time>`, and it won't re-add a hook wiring that is already there.

`lapbar doctor` checks that every asset is in place and wired, runs each hook's `--self-test`, feeds each guard a sample input and checks that it really denies or allows (a guard that fails to load is otherwise silent), and verifies that every hook command in `settings.json` (lapbar's or not) points at a file that exists and compiles.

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
| Workflow `agent()` opts | one flat object literal. An object chosen by a ternary, spread, computed keys, getters / setters, identifier escapes and shorthand (`{effort}`) are denied. A key counts only right after `{` or `,`, so `label: c ? model : 'x'` is not a `model` key. If a key repeats, the last one wins, as in JS |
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
| `workflow()` whose target is not a string literal or `{scriptPath: '<literal>'}`, or `workflow` used other than as a direct call | the child script never reaches the hook as a tool call, so the hook reads the target file (a saved name under `.claude/workflows/`, or a path relative to the session cwd) and checks it the same way, up to 3 levels | a literal name or path |
| `agent` used other than as a direct call (alias, argument, property), or reached through `eval`, `Function`, `globalThis` | call sites cannot be counted | call `agent(...)` directly |

Division after an identifier, a number, `]` or a non-header `)` is read as division: `Math.round(budget.remaining()/1000)`, `done / total + '%' // progress` and `a / b + ' of ' + c / d` pass.

### Checking it

`python3 ~/.claude/hooks/subagent-model-guard.py --self-test` runs 149 regression cases and prints the env values it found. `lapbar doctor` runs that self-test and three probes (missing model, valid call, effort low) against the installed copy. The hidden-call shapes found so far are listed in `CHANGELOG.md`.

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

**Heredocs.** A heredoc body is read the same way, as a script of its own, because it may be fed to a shell. An apostrophe in a commit message or a note does not block the command by itself; a body that cannot be read as a script is checked line by line, and a line there that still shows a push is denied. A script line such as `git push origin "$BRANCH"` is denied as an expansion: write such files with the editor tool instead.

**Settings in front of git.** `--config-env`, `-c alias.*`, `-c include.*` and a variable that can change which repository, config or git program a push uses (`GIT_CONFIG*`, `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_NAMESPACE`, `GIT_EXEC_PATH`, `HOME`, `XDG_CONFIG_HOME`) block every git command they stand in, because an alias or a config from somewhere else can turn any subcommand into a push. Any other `GIT_*` variable (`GIT_EDITOR`, `GIT_PAGER`) blocks only a command with the word push in it.

**Where shells disagree.** A `#` glued to a symbol is a comment in one place and part of a pattern in another (`[[ x =~ (^|#) ]]`, zsh `(a)#b`), so such a command is read both ways and denied when either reading shows a protected push. A `$'...'` text with an escape in it counts as an expansion. Escapes that some shell may read as a letter, a digit or the end of the word (`\x74`, `\x{74}`, `\164`, `\0`, `\C-@`, `\u0074`) are counted where they are written and not decoded, because shells do not agree on them: one of them next to git or push, or two of them anywhere in the command (added up over the depths of wrapping), and it is refused. A color code (`\x1b`, `\033`) or a non-ASCII `\u00b7` is not one of them. A command that takes more than 10 seconds to judge is refused as well: a hook that runs out of time would let it through.

**What it does not see.** A push whose words only exist at run time (`xargs git push`, `$GIT push`, `bash -c "git $SUB"`), a text that only becomes a command when `eval` reads it a second time (`eval \$\'gi\\x74\' ...`), a folder or branch that changes inside the same command (`cd other-repo && git push`, `git checkout develop && git push origin HEAD` are judged by the folder and branch from before the command), a heredoc fed to a shell somewhere else (judged by the local folder and branch), a git program called by another name (`git-push`), and `push.default=upstream`, which can send a named feature branch to a protected upstream. `git config --get alias.x` is denied like a definition of an alias.

### Checking it

`python3 ~/.claude/hooks/git-push-guard.py --self-test` runs 569 regression cases in a temporary repository. `lapbar doctor` runs it and four probes (protected push, feature push, push to `dev`, a feature branch with `dev` in its name).

</details>

## Upgrading

Run `lapbar install --force` after every upgrade, so hooks, rules, procedures and scripts move together. A plain `lapbar install` keeps every file that differs from the package, and `lapbar doctor` then fails the new probes. Overwritten files are backed up, so re-apply your own edits (an owner name, for example) from the backup.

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

- The saving is the price gap between your head model and the models your subagents ran on. A fable head with opus subagents is a 2.5x gap on input and output and 1.25x on cache reads. An opus head with opus subagents is a gap of zero. A sonnet head with opus subagents comes out negative (the report then says `cost $X more`).
- It does not claim you would have made the same calls without the harness. Each subagent starts its own context, so "everything on the head model, inline" would use fewer tokens than this counterfactual. Read it as what the tier split is worth, not as a savings guarantee.
- Rates are public list price (`src/lapbar/prices.json`, 7 models, dated) × tokens, so they are an **estimate**, not an invoice. Models missing from the table count as $0 on both sides. Cache writes at 1-hour TTL are priced at input × 2 (an estimate). Override with `--prices`.
- Each requestId is counted once (one response leaves a record per content block; the record with the largest output is kept). `<synthetic>` is excluded. Head vs subagent is classified by file path (`<session>.jsonl` vs `subagents/`), which assumes the post-2026-10 transcript layout.
- Give the head model with `--head`, or it is inferred as the costliest model on the head side (shown as `inferred` in the output).

### One data point: the author's

Head model fable, subagents 97% opus, heavy Workflow use, the 10 days after turning the hooks on (2026-10-13 to 2026-10-22, one run of `lapbar report --since 2026-10-13 --until 2026-10-22`):

| Metric | Value |
|---|---|
| Requests | 17,432 (head 6,852, subagent 10,580, of which workflow 8,031) |
| Actual cost (list-price estimate) | $3,100.75 |
| Total with the same subagent requests at the head rate | $4,299.48 |
| **Saving** | **$1,198.73** - 27.9% of the counterfactual |

Head-side cost ($1,930) is the same on both sides, so the subagent share alone went from $2,369 to $1,171 (× 0.49). 94% of subagent tokens were cache reads, where the fable / opus gap is only 1.25x; that is why it is not 2.5x cheaper.

<details>
<summary><strong>Troubleshooting</strong></summary>

| Problem | Solution |
|---------|----------|
| A subagent call is denied | The message names what is missing. Write `model` and `effort` as string literals in that call (`model: 'opus'`, `effort: 'high'`); `low` is denied, fable needs a tag |
| A push of a feature branch is denied with `a shell symbol` | The remote, an option or the refspec holds an expansion (`$BRANCH`, `$(...)`). Write the branch name out, or use `git push -u origin HEAD` |
| A command is denied with `a git push inside quotes` | The push is inside `bash -c`, `eval`, an ssh string or another quoted text (in a text of several lines, a push that does not name its branch): run it as a top-level command. If it is a commit message that mentions a push, pass the message with `git commit -F <file>` |
| A git command with no push in it is denied with `git config injection` | A variable in front of it can change which repository or config git uses (`GIT_DIR`, `GIT_CONFIG_*`, `HOME` ...). Use `git -C <folder>` or a config file instead |
| Every `git push` is denied and the message names `PUSH_GUARD_EXTRA_BRANCHES` or `PUSH_GUARD_EXTRA_PREFIXES` | An entry of that variable cannot be a branch name. Fix it in the `env` block of `settings.json` |
| `lapbar doctor` fails a probe after an upgrade | A plain `lapbar install` kept the older hook. Run `lapbar install --force` |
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
