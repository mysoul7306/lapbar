<div align="center">

<a href="https://github.com/mysoul7306/lapbar"><img src="https://raw.githubusercontent.com/mysoul7306/lapbar/main/docs/assets/logo.svg" alt="lapbar logo: 롤러코스터 선로 위의 무릎 안전바" width="112"></a>

# lapbar

**비싼 모델을 머리로, 싼 모델을 손발로.**

hook 이 강제하는 Claude Code 하네스와, 티어를 나눈 값어치를 보여 주는 리포트.<br />
롤러코스터 무릎 안전바 (lap bar) 에서 따온 이름 - 자리에 붙잡아 주는 장치이지 가두는 우리가 아니다.

[![PyPI](https://img.shields.io/pypi/v/lapbar?style=flat-square&color=419BFF)](https://pypi.org/project/lapbar/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://github.com/mysoul7306/lapbar/blob/main/pyproject.toml)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-2EA44F?style=flat-square)](https://github.com/mysoul7306/lapbar/blob/main/pyproject.toml)
[![CI](https://img.shields.io/github/actions/workflow/status/mysoul7306/lapbar/ci.yml?branch=main&style=flat-square&label=ci)](https://github.com/mysoul7306/lapbar/actions/workflows/ci.yml)
[![MIT license](https://img.shields.io/badge/license-MIT-F4C430?style=flat-square)](https://github.com/mysoul7306/lapbar/blob/main/LICENSE)

<sub>[English](https://github.com/mysoul7306/lapbar/blob/main/README.md) · **한국어**</sub>

[Quick Start](#quick-start) • [어떻게 동작하나](#어떻게-동작하나) • [설치 뒤 생기는 것](#설치-뒤-생기는-것) • [쓰는 법](#쓰는-법) • [올릴 때](#올릴-때-upgrading) • [리포트](#lapbar-report-가-재는-것) • [라이선스](#라이선스)

<img src="https://raw.githubusercontent.com/mysoul7306/lapbar/main/docs/assets/hero.svg" alt="model 을 안 적은 Agent 호출은 subagent-model-guard 가 deny 하고, model 과 effort 를 적으면 통과한다. git push origin main 은 git-push-guard 가 deny 하고, feature 브랜치 push 는 통과한다. lapbar report, 저자의 10 일 (list price 추정): 실제 $3,100.75, 머리 모델 단가로는 $4,299.48, 절감 $1,198.73 (27.9%)." width="880">

<sub>hook 이 돌려주는 답과 리포트의 세 줄 (둘 다 줄였다). 숫자는 <a href="#사례-하나-저자의-숫자">저자의 10 일</a> 을 list price 로 매긴 값이고, 누구나 그만큼 아낀다는 뜻은 아니다.</sub>

</div>

`lapbar install` 이 hook, rules, skills, agent 몇 개를 `~/.claude` 에 깔고,
`lapbar report` 가 내 transcript 를 읽어 같은 서브에이전트 요청을 머리 모델 단가로 매겼을 때보다 얼마나 싸게 했는지 보여 준다.

- 🧠 **서브에이전트 호출은 model 과 effort 를 적어야 한다.** 안 적으면 머리 모델을 그대로 상속하니 hook 이 deny 하고 무엇을 적을지 알려 준다. self-test 384 케이스.
- 🚧 **보호 브랜치로 가는 push 는 deny.** develop / main / master / dev 와 내가 더한 이름. 머지는 AI 가, push 는 사람이. self-test 1,180 케이스.
- 📊 **첫날부터 내 숫자로.** `lapbar report` 가 내 서브에이전트 요청을 머리 모델 단가로 다시 매긴다 (list price 추정치, 실청구가 아니다). 머리가 fable, 서브에이전트가 대부분 opus 였던 [저자의 10 일](#사례-하나-저자의-숫자) 은 머리 비용까지 합쳐 $4,299.48 대신 $3,100.75, 27.9% 적었다.
- 🪶 **의존성 0.** Python 3.11+ 표준 라이브러리만 쓴다. `install` 은 내용이 다른 내 파일을 그대로 두고, `--force` 로만 백업을 남기고 덮는다.

## Quick Start

**필요한 것:** Python 3.11+ (표준 라이브러리만, 의존성 0), `Agent` 툴에 `effort` 파라미터가 있고 `Workflow` 툴이 있는 [Claude Code](https://claude.ai/code) (2026-10 기준 최신. 없는 판에서는 가드만 쓰고 `/lane`, `/review-lane` 은 건너뛴다)

**플랫폼:** macOS 와 Linux. 검증한 곳이 거기다 (CI 는 Ubuntu). Windows 는 검증하지 않았고 지원하지 않는다: hook 을 `python3 <경로>` 로 배선하고, `settings.json` 의 경로를 POSIX 경로로 다루고, push guard 는 POSIX 셸 (bash, zsh) 명령을 읽지 PowerShell 이나 cmd 는 읽지 않으며, 판정 시간 상한에 `signal.setitimer` 가 필요하다.

```bash
pipx install lapbar           # or: uv tool install lapbar
lapbar install --dry-run      # 무엇이 깔릴지만 보여 준다 (쓰지 않음)
lapbar install                # 그 뒤 Claude Code 재시작
lapbar doctor                 # 전부 제자리에 있고 hook self-test 가 통과하는지
```

일부만 깔려면 범주 (`hooks`, `scripts`, `rules`, `skills`, `agents`) 를 적는다:

```bash
lapbar install --only hooks,scripts   # 가드와 그 script 만, rules 와 skills, agents 는 빼고
```

그러면 `lapbar doctor` 는 뺀 파일을 없다고 적는다. self-test 줄과 probe 줄은 그대로 가드가 도는지 알려 준다.

`lapbar install` 이 하는 일:
1. [설치 뒤 생기는 것](#설치-뒤-생기는-것) 의 hook, rules, skills, agent 를 `~/.claude` 에 복사한다
2. 패키지와 내용이 다른 내 파일은 그대로 두고 어느 파일인지 알려 준다 (`--force` 로만 덮고, 덮기 전 백업을 남긴다)
3. `settings.json.bak-<시각>` 을 남긴 뒤 hook 을 `settings.json` 에 배선한다. 같은 배선이 이미 있으면 다시 넣지 않는다

소스에서:

```bash
git clone https://github.com/mysoul7306/lapbar && cd lapbar
pipx install .                # or: pip install .
```

그 다음:

| 명령 | 보여 주는 것 |
|---|---|
| `lapbar report --since <설치한 날>` | 내 숫자를, 내 transcript 에서 ([무엇을 재나](#lapbar-report-가-재는-것)) |
| `lapbar session` | 한 세션: hook 주입, 로드된 rules, 서브에이전트 모델, 토큰 |
| `lapbar doctor` | 자산이 제자리에 있고 배선됐는지, hook 마다 self-test, 가드마다 표본 입력 |

## 어떻게 동작하나

```
Agent / Task / Workflow 호출 ──> subagent-model-guard ──> model, effort 가 리터럴이 아니면 deny
git push (Bash)              ──> git-push-guard       ──> 보호 브랜치로 가면 deny
세션 시작                     ──> memory-lint-hook     ──> 메모리 폴더에 문제가 있을 때만 알림
~/.claude/projects/*.jsonl   ──> lapbar report        ──> 티어를 나눈 값어치 (list price 기준)
```

Claude Code 에서 가장 비싼 건 **머리 모델이 손발 일까지 하는 것** 이다. 파일 훑기, 리뷰 렌즈, 수집 같은 서브에이전트 작업은 더 싼 모델로도 품질이 같은데, `Agent` / `Workflow` 호출에 model 을 안 적으면 머리 모델을 그대로 상속한다. 그래서 hook 으로 막았다.

- **model, effort 는 리터럴로** - `subagent-model-guard.py` 가 `Agent`, `Task`, `Workflow` 호출에서 model, effort 의 생략, 변수, 삼항식을 거부한다 (deny). `opus`, `sonnet`, `haiku` 는 표지 없이 (셋 중 무엇을 쓸지는 부르는 세션의 판단), 최상위 모델 (fable) 만 그 호출 안에 허용 표지가 있을 때 통과한다. effort `low` 는 어느 모델이든 거부.
- **레인 루프** - `/lane` (머리는 해독, 분해, 종합만; read 는 opus high, collect 는 sonnet medium, refute 는 opus xhigh) 과 `/review-lane` (렌즈 3 → 반박자 2, agent 상한 10) 이 그 배분을 절차로 굳힌다.
- **보호 브랜치 push 차단** - `git-push-guard.py` 가 develop / main / master / dev 로 가는 push 를 refspec, upstream 까지 풀어 판정하고 못 풀면 fail-closed 로 막는다. 머지는 AI 가, push 는 사람이. 다른 통합 브랜치는 env 로 더한다.
- **메모리 위생** - `memory-lint-hook.py` 가 세션 시작 때 메모리 디렉토리의 깨진 링크, 공인 IP, 비밀값, 라우터 크기, 제자리에 없는 파일과 색인에 안 걸린 파일을 점검한다.

model guard 는 **정규식 기반** 이고 push guard 는 자체 셸 reader 로 명령을 읽는다. 둘 다 AI 가 실수로 push 하거나 model 을 빠뜨리는 걸 막는 안전장치이지, 작정한 우회 (설정 주입, 실행할 때에야 정해지는 낱말, 셸 트릭) 를 전부 막는 샌드박스가 아니다. 알려진 우회 꼴은 self-test 케이스로 하나씩 닫고 있고 (push 1,180, model 384), model guard 의 JS 읽기는 진짜 파서와 비교하는 차등 퍼징 (`tools/fuzz/`) 으로 점검한다. 퍼징은 생성기가 만드는 꼴만 찾는다: 0.4.1 전까지 생성기가 `agent()` 호출을 전부 인자 둘로 만들어서, 0.4.0 에 대해 낸 [우회 0] 은 인자가 하나, 셋이거나 spread 인 호출을 보지 못한 수였다. 넓힌 생성기로 20,000 스크립트를 돌리면 0.4.0 은 우회 714, 이 판은 0 이다. AST 파서 전환은 다음 판 과제. 두 가드의 자세한 설명은 아래 접힌 절에 있다.

## 설치 뒤 생기는 것

| 종류 | 파일 | 하는 일 |
|---|---|---|
| hook | `hooks/subagent-model-guard.py` (PreToolUse: Task, Agent, Workflow) | model, effort 리터럴 강제, effort `low` 거부, 상위 티어는 표지 필요. `--self-test` 384 케이스 |
| hook | `hooks/git-push-guard.py` (PreToolUse: Bash) | develop / main / master / dev 와 env 로 더한 이름으로 가는 push deny (셸 alias 나 함수를 거쳐도), fail-closed. `--self-test` 1,180 케이스 |
| hook | `hooks/memory-lint-hook.py` (SessionStart) + `scripts/memory-lint.py` | 메모리 디렉토리 점검 (링크, 색인 등재, 공인 IP, 비밀값, 크기), 문제 있을 때만 급한 것부터 세션당 한 번 알림. 평면 구조와 타입 폴더 (`feedback/`, `reference/`, 선택적으로 `router/`) 를 안다. 검사가 못 돈 경우는 `[check failed]`, 못 읽은 항목은 `SKIPPED` 로 알린다. hook 과 script 는 자기가 설치된 Claude 홈의 같은 `memory-lint.json` 을 읽어서 (`allow_ip`, 안 적으면 8.8.8.8 과 8.8.4.4), 알림에 찍힌 명령을 손으로 돌리면 hook 이 본 것과 같은 결과가 나온다. `allow_ip` 항목이 IP 도 CIDR 도 아니면 그것도 `[check failed]` 다: 이유에는 몇 번째 항목인지만 적고 값은 적지 않는다 |
| hook | `hooks/git-readonly-guard.py` (에이전트 전용 PreToolUse: Bash, `settings.json` 에는 안 들어감) | `scout-git` 에이전트 안에서 읽기 전용 git 만 통과시키는 allowlist: 파이프, 리다이렉트, 쓰기 서브커맨드, 모르는 옵션은 deny, `--no-ext-diff` 강제. 짧은 옵션에 붙여 쓴 값 (`-n5`, `-L1,10`) 은 읽고, 설정된 프로그램을 띄우는 꼴 (`git status -v`, `%G` placeholder) 은 deny. `--self-test` 179 케이스 |
| rule | `rules/zsh-pitfalls.md` | Bash 툴의 zsh 에서 조용히 어긋나는 함정 모음 (실사고 기반). macOS 와 zsh 에서 쓴 것이고 여기서 가장 큰 파일이다 (약 39 KB, 세션마다 실린다). 다른 셸에서는 context 만 차지하니 `--only` 로 rules 를 빼고 깐다 |
| rule | `rules/security.md` | 출력 위생 - 설정, env, wrapper 를 볼 때 값이 새지 않게 |
| rule | `rules/memory-scope.md` | 메모리를 어느 scope 에 둘지 판정하는 4 바구니 |
| rule | `rules/subagent-review.md` | 리뷰 레인의 규모, 모델 티어, 읽기 전용 원칙 |
| rule | `rules/git-workflow.md` | 브랜치, 커밋, worktree, push 권한 |
| skill | `commands/lane.md`, `commands/review-lane.md` + `scripts/*-workflow.js` | 레인 루프, 검수 레인 절차 |
| agent | `agents/review-readonly.md` | Read, Grep, Glob 만 가진 읽기 전용 리뷰어 (레인의 refute, review 역할) |
| agent | `agents/scout-git.md` | 계획 단계의 git 이력 정찰 ("이거 전에 있었나, 언제 왜 넣고 뺐나"). Bash 는 frontmatter 에 적힌 위 hook 이 읽기 전용 git 으로 묶는다 |

`lapbar install` 은 **기존 파일을 덮지 않는다** (내용이 다르면 건너뛰고 알려 준다, `--force` 로만 덮음). `settings.json` 은 쓰기 전에 `settings.json.bak-<시각>` 을 남기고, 같은 hook 배선이 이미 있으면 다시 넣지 않는다. target 은 `settings.json`, skill, agent 에 내가 준 이름 그대로의 절대 경로로 적힌다: symlink 인 `~/.claude` 는 link 가 가리키는 폴더로 바뀌지 않고 `~/.claude` 로 남아서, link 를 다른 폴더로 돌려도 이번 설치가 적은 경로는 계속 동작한다. 0.4.1 이하가 link 뒤 폴더 이름으로 적어 둔 경로는 그대로 두고 그 줄에 `names the folder the target links to` 라고 알려 준다. `lapbar install --force` 가 그것들 (skill, agent, lapbar 가 배선한 hook 명령) 을 다시 쓴다. 여기에 안 드는 경우가 둘 있다: 이름에 셸 인용이 필요한 글자 (빈칸 등) 가 든 link 는 link 가 가리키는 폴더 이름으로 적히고, link 가 더는 가리키지 않는 폴더를 적은 hook 줄은 직접 지워야 한다.

`lapbar doctor` 는 자산이 제자리에 있고 배선됐는지, hook 마다 `--self-test` 가 통과하는지에 더해, 가드마다 표본 입력을 넣어 실제로 deny / allow 하는지 (가드가 로드에 실패하면 조용히 가드 없이 진행되는 걸 잡으려고), 그리고 `settings.json` 의 모든 hook 명령 (lapbar 것이 아니어도) 이 실존하고 컴파일되는 파일을 가리키는지 본다. 프로브는 hook 이 받는 것과 같이 `settings.json` 의 `env` 블록을 넣고 돌린다. hook 명령은 셸이 읽듯이 낱말 단위로 읽는다 (`python3 -W ignore x.py`, `uv run --directory d python x.py`, `env -C d`). 모르는 옵션 때문에 어느 낱말이 script 인지 알 수 없는 줄은 `WARN` 으로 적고, 개수에는 들지만 실패로 치지 않는다.

`lapbar session` 은 세션 transcript 하나 (Claude Code 안에서 돌리면 현재 세션, 아니면 `--latest` 나 경로) 를 읽어 40줄 안에 hook 별 주입 글자 수 (머리 세션만, 서브에이전트 transcript 의 hook 은 아직 안 센다), 로드된 지시 파일과 크기, 서브에이전트 종류 × 모델 × effort, 양쪽 토큰을 보여 준다. 메모리를 정리하거나 rules 를 다듬기 전에 보라고 만든 것.

hook 메시지는 영어다. 규칙 파일과 `/lane`, `/review-lane` 절차는 한국어 (이 하네스를 쓴 사람의 작업 언어). 필요하면 복사해서 고쳐 쓰면 된다 - 그래서 `install` 이 덮어쓰기를 하지 않는다.

## 쓰는 법

1. `lapbar install` → Claude Code 재시작
2. 서브에이전트를 부를 때 model 과 effort 를 적는다 (fable 은 표지도 필요하고 `low` 는 거부된다). 안 적으면 hook 이 막고 이유를 보여 준다
3. 리뷰는 `/review-lane`, 긴 작업은 `/lane` 으로
4. 가끔 `lapbar report` 로 숫자를, `lapbar session` 으로 한 세션을 본다
5. 계획 중 "이거 전에 있었나?" 는 `scout-git` 에이전트에 맡긴다. git 이 읽기 전용이라 안전하다

<details>
<summary><strong>model guard 자세히</strong></summary>

`subagent-model-guard.py` 는 `Agent`, `Task`, `Workflow` 호출마다 먼저 돈다. 호출을 정적으로 읽어 (`Agent` 입력, 또는 Workflow 스크립트 본문) 통과시키거나, 무엇을 고치면 되는지 적은 사유와 함께 거부한다 (deny). 호출을 고쳐 주지는 않는다.

### 호출에 있어야 하는 것

| 항목 | 규칙 |
|---|---|
| `model` | 티어 이름 하나를 적은 문자열 리터럴. `opus`, `sonnet`, `haiku` 는 그대로 통과 (셋 중 무엇을 쓸지는 부르는 세션의 판단), `fable` 은 표지가 필요하다 (다음 표). `claude-opus-5-5` 같은 전체 ID 는 티어로 환산한다. `inherit`, 변수, 삼항식, 괄호식, 티어 낱말이 둘인 이름 (`opus-haiku`) 은 거부. 허용 티어는 hook 의 `TIERS` 표 하나에 있다 |
| `effort` | 소문자 리터럴 하나: `medium`, `high`, `xhigh`, `max`. `low` 는 어느 모델이든 거부 (시험에서 haiku 를 low 로 돌렸을 때 출력 지시를 어겨 하한을 `medium` 에 뒀고, 티어별 창보다 전 티어 한 규칙이 단순하다). `SUBAGENT_EFFORT_CAP` 위 단계는 표지가 필요하다 (기본 상한이면 `max` 가 그렇다). 생략하면 세션 effort 를 상속하므로 거부 |
| Workflow `agent()` opts | 평평한 객체 리터럴 하나, 그리고 평범한 인자 딱 둘 가운데 둘째여야 한다: `agent('p', undefined, {…})`, `agent({…})`, `agent(...a, {…})` 는 JS 가 다른 것을 opts 로 받으므로 거부. 삼항식으로 고른 객체, spread, 계산 키, getter / setter, 식별자 이스케이프, 이름이 `model` 이나 `effort` 인 shorthand 와 method (`{effort}`, `effort() {}`, 따옴표가 있든 없든, 같은 이름의 리터럴 뒤에 와도) 는 거부. 키는 `{` 나 `,` 바로 뒤에서만 키로 세므로 `label: c ? model : 'x'` 의 `model :` 은 키가 아니다. 같은 키가 반복되면 JS 처럼 마지막 것 |
| Workflow 의 출처 | 호출이 적은 출처를 전부 읽는다: `script`, `scriptPath`, 저장 이름 `name`. `scriptPath` 는 `~` 로 시작해도 되고 상대 경로는 세션 폴더 기준으로 푼다. 문자열이 아닌 `script` 는 거부. 저장된 `name` 은 `~/.claude`, hook 이 설치된 Claude 홈, 세션이 `$CLAUDE_CONFIG_DIR` 를 줬으면 그 폴더 (계정마다 따로 두는 설정 폴더는 자기 `workflows/` 를 가진다), 세션 폴더의 `.claude` 에서 `workflows/<name>.js` 로 찾고, 찾은 파일을 전부 검사한다 |
| fable 개수 | 표지가 있어도 Workflow 스크립트 하나에 fable `agent()` 호출 위치 2곳까지 |

### 표지

표지는 같은 호출 안의 평문이다: `Agent` / `Task` 는 `prompt`, Workflow `agent()` 는 괄호 안 어디든 (label, prompt, 주석도). hook 은 소유자가 정말 허용했는지 알 수 없다 - 허용 없이 표지를 적는 건 규칙 위반이지 hook 이 잡는 게 아니다.

| 표지 | 통과시키는 것 |
|---|---|
| `[owner-approved: fable]` | fable (2곳 상한 안에서) |
| `[owner-approved: max]` (다른 단계도 같은 꼴) | 상한 위의 그 effort 단계 |

haiku 는 표지가 필요 없다. 부모가 기계적으로 검증하는 일 (테스트 결과 집계, lint 큐 정리, grep 요약, 체크섬 대조) 에 맞고, 부모는 결과를 믿는 대신 그 검증을 돌린다.

표지 안의 이름은 기본 `owner`, `SUBAGENT_GUARD_OWNER` 로 바꾼다 (`[alice-approved: fable]`).

### 설정 (`settings.json` 의 `env` 블록)

`lapbar install` 은 이 값을 쓰지 않는다. Claude Code 는 `settings.json` 의 `env` 블록을 hook 에 넘기지만 터미널 셸에는 안 실리므로, hook 의 `--self-test` 는 자기가 설치된 Claude 홈의 `settings.json` 에서 읽은 값을 찍어 준다 (폴백 전 원값 그대로).

| 키 | 기본값 | 효과 |
|---|---|---|
| `SUBAGENT_EFFORT_CAP` | `xhigh` | 표지 없이 허용되는 effort 상한: `medium`, `high`, `xhigh`, `max` 중 하나. `low` 는 하한 아래라 `medium` 으로 올리고, 다른 값은 `xhigh` 로 돌아간다 |
| `SUBAGENT_GUARD_OWNER` | `owner` | 허용 표지 안의 이름. `<자리표시자>` 그대로면 미설정 취급 |

소유자 이름을 바꾸면 설치된 규칙, 절차 파일의 `owner-approved` 도 같은 이름으로 고친다 (`rules/subagent-review.md`, `commands/lane.md`, `commands/review-lane.md`, `scripts/lane-workflow.js`. `grep -rl owner-approved ~/.claude` 로 전부 찾는다). 안 그러면 규칙이 hook 이 더는 받지 않는 표지를 쓰라고 안내한다.

```json
"env": {
  "SUBAGENT_EFFORT_CAP": "xhigh",
  "SUBAGENT_GUARD_OWNER": "alice"
}
```

### Workflow 스크립트에 쓰면 안 되는 것

hook 은 `agent()` 호출을 찾으려고 작은 상태 기계로 문자열과 주석을 지운다. JS 파서가 아니라서, 엉뚱한 자리에서 문자열이나 주석 상태를 열어 `agent()` 호출을 숨길 수 있는 꼴 몇 가지는 아예 거부한다. deny 사유마다 그 꼴과 고칠 방법이 적혀 있다.

| 거부하는 것 | 왜 | 대신 |
|---|---|---|
| JS 가 정규식으로 읽는 자리의 정규식 리터럴 `/…/`: 스크립트 맨 앞, 연산자나 `( [ { } , ; :` 뒤, spread 뒤, `return` 같은 키워드 뒤, `if` / `while` / `for` / `with` 헤더의 `)` 뒤 | 정규식 안의 따옴표나 주석 기호가 뒤 텍스트와 짝을 지어 그 사이가 통째로 지워진다 | `new RegExp('…')` |
| 나눗셈 뒤 같은 줄에 짝 없는 따옴표와 또 다른 `/` (`n / 2; const u = 'a/b'`), 또는 글자에 붙은 주석 (`x/2//c`) | 잘못 읽힌 정규식과 같은 모양이라, hook 이 문맥을 못 가르는 경우의 안전망 | 줄을 나누거나 주석 앞에 공백 |
| 문자열, 주석 밖의 백슬래시 | 이스케이프된 슬래시가 든 정규식 본문이거나 `\u006dodel` 같은 식별자 이스케이프 | `new RegExp('…')`, 평범한 식별자 |
| `'` / `"` 문자열 안의 이스케이프되지 않은 개행이나 CR (`\` 줄 이어 쓰기는 괜찮다), 어디든 U+2028 / U+2029, 코드 자리의 `<!--` 나 `-->` | JS 는 줄 끝이나 주석으로 보는데 hook 은 그러지 않는다 | 여러 줄 텍스트는 템플릿 리터럴, 구분자는 제거 |
| 대상이 문자열 리터럴이나 `{scriptPath: '<리터럴>'}` 이 아닌 `workflow()`, 직접 호출이 아닌 `workflow` | 자식 스크립트는 도구 호출로 hook 에 닿지 않으므로 hook 이 대상 파일 (저장 이름이면 위 [Workflow 의 출처] 에 적은 자리들에서 찾고, 아니면 세션 cwd 기준 경로) 을 읽어 같은 방식으로 3단계까지 검사한다 | 리터럴 이름이나 경로 |
| 직접 호출이 아닌 `agent` (별칭, 인자, 속성, `o['agent']` - 이름은 이스케이프까지 JS 가 읽는 대로 읽는다), `eval` / `Function` / `globalThis` 경유, `this` 라는 낱말, `with` 블록, `constructor` (member, 구조 분해, 따옴표 안. class 의 method 정의는 괜찮다) | 호출 지점을 셀 수 없다 | `agent(...)` 를 직접 호출 |
| `agent()` 의 인자 안에 `agent()` 가 8 겹 넘게 겹친 것 | 검사가 호출마다 인자를 읽어서 깊이만큼 시간이 는다 | 안쪽 결과를 먼저 만든다 |
| hashbang 줄 (`#!`), 코드 자리의 ASCII 밖 글자 가운데 글자도 숫자도 아닌 것 (결합 부호, U+203F, zero-width joiner) | JS 는 주석이나 이름의 일부로 읽는데 hook 은 그러지 않는다 | 지운다. 문자열과 주석 안에서는 어떤 글자든 괜찮다 |

식별자, 숫자, `]`, 헤더가 아닌 `)` 뒤의 나눗셈은 나눗셈으로 읽는다: `Math.round(budget.remaining()/1000)`, `done / total + '%' // progress`, `a / b + ' of ' + c / d` 는 통과한다.

### 점검

`python3 ~/.claude/hooks/subagent-model-guard.py --self-test` 가 회귀 케이스 384개를 돌리고 읽은 env 값을 찍는다. `lapbar doctor` 는 설치된 사본으로 그 self-test 와 프로브 3개 (model 없음, 정상 호출, effort low) 를 돈다. 지금까지 찾아 닫은 숨기기 꼴은 `CHANGELOG.md` 에 있다.

**못 보는 것.** 실행할 때에야 정해지는 member 이름 (`o['ag' + 'ent']`, `const k = 'constructor'; f[k]`, `Reflect.get(f, name)`), 그리고 다른 것의 member 로 부른 `workflow()` (`ctx.workflow(…)`) - 그 script 는 읽지 않는다. hook 은 글을 패턴으로 읽는다. model 을 빠뜨린 호출을 받는 그물이지 sandbox 가 아니다.

</details>

<details>
<summary><strong>push guard 자세히</strong></summary>

`git-push-guard.py` 는 `develop`, `main`, `master`, `dev` 로 가는 push 를 막는다. 목적지 이름 전체를 견주기 때문에 `feat/dev-tools`, 이름이 `dev` 인 remote, `/dev/null` 로 가는 redirect 는 통과한다.

### 보호 이름 더하기

`settings.json` 의 `env` 블록에 적는다 (hook 은 자기 프로세스의 환경을 읽는다 - 명령 앞에 적은 변수는 안 읽는다).

| 키 | 값 | 뜻 |
|---|---|---|
| `PUSH_GUARD_EXTRA_BRANCHES` | 쉼표로 나눈 이름, 예: `staging,production` | 이 이름과 정확히 같은 브랜치도 보호 |
| `PUSH_GUARD_EXTRA_PREFIXES` | 쉼표로 나눈 이름 머리, 예: `release_` | 이 글자로 시작하는 이름을 전부 보호 (`release_2026` 은 막고 `feat/release_x` 는 안 막는다) |

둘 다 기본은 빈 값이고 이름을 더하기만 한다 - 기본 네 이름은 뺄 수 없다. 항목은 `refs/heads/staging`, `heads/staging` 꼴로 적어도 되고, 접두 끝의 `*` 하나는 떼고 읽는다 (`release_*` = `release_`). 브랜치 이름이 될 수 없는 항목 (공백, `*`, `?`, `[`, `~`, `^`, `:`, 역슬래시가 남은 것) 은 조용히 아무것도 못 막는 설정이라, 고칠 때까지 git push 를 전부 막고 사유에 변수 이름과 항목을 보여 준다. 다른 git 명령은 그대로다.

### 명령을 읽는 방식

가드는 셸이 읽듯이 명령을 읽는다. 주석, redirect (`git push origin 2>&1`), 묶음의 끝 (`(cd repo && git push origin develop)`, `{ git push origin }`), background 표시 (`develop&`, `&!`) 는 브랜치 이름으로 치지 않고, 따옴표 안의 기호는 글자로만 본다. 따옴표로 감싼 낱말 (`"git" push`), 값에 공백이 든 전역 옵션 (`git -C "/a b" push`), `heads/develop`, 줄여 쓴 긴 옵션 (`--mirr`, `--recurse-sub check`) 도 push 가 실제로 가는 곳으로 판정한다. 패턴 refspec (`refs/heads/*`) 과 matching push (`:`) 는 항상 막는다.

**확장이 든 push 는 막는다.** remote, 옵션, refspec 에 셸 확장 (`$BRANCH`, `$(...)`, 백틱, `<(...)`, `{a,b}`) 이 있으면 feature 브랜치에서도 막는다 - git 이 무엇을 받을지 가드가 알 수 없어서다. 브랜치 이름을 직접 적거나 `git push -u origin HEAD` 로 쓴다. 예외 하나: refspec 이 통째로 `$(git branch --show-current)`, `$(git rev-parse --abbrev-ref HEAD)`, `$(git symbolic-ref --short HEAD)` 이면 (따옴표가 있든 없든) 현재 브랜치로 읽는다.

**따옴표 안의 글.** 한 줄짜리 따옴표 글 안의 push (`bash -c 'git push origin feat/x'`, `eval '...'`, ssh 문자열, 배열) 는 가는 곳과 상관없이 막는다 - 바깥 명령으로 꺼내 쓴다. 여러 줄짜리 따옴표 글은 그 자체를 스크립트로 읽고 (따옴표와 주석까지), 그 안의 push 는 하나씩 가는 곳으로 판정한다. 거기서는 push 가 갈 곳을 적어야 한다 - 현재 브랜치에 기대는 push (`git push`, `HEAD`) 는 그 스크립트가 다른 곳에서 돌 수 있어 막는다. `eval` 과 `ssh` 가 이어 붙여 명령으로 만드는 낱말도 같다.

**heredoc.** heredoc 본문도 같은 방식으로, 셸에 먹일 글일 수 있어 스크립트로 읽는다. commit message 나 메모의 아포스트로피만으로는 명령이 막히지 않는다. 스크립트로 읽을 수 없는 본문은 줄마다 보고, 그래도 push 가 보이는 줄은 막는다. `git push origin "$BRANCH"` 같은 스크립트 줄은 확장이라 막힌다 - 그런 파일은 편집 도구로 쓴다. 본문의 `git "$@"`, `git $X` 도 막는다. 파일에 쓰이기만 하는 script 여도 같다: 가드는 저장되는 본문과 실행되는 본문을 가를 수 없어서다 (`bash <<'EOF'`, `cat <<'EOF' | sh`, 쓰고 바로 실행하는 파일). 그런 파일도 편집 도구로 쓴다.

**git 앞의 설정.** `--config-env`, `-c alias.*`, `-c include.*`, 그리고 push 가 쓰는 저장소, 설정, git 프로그램을 바꿀 수 있는 변수 (`GIT_CONFIG*`, `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_NAMESPACE`, `GIT_EXEC_PATH`, `HOME`, `XDG_CONFIG_HOME`) 는 그것이 붙은 git 명령을 전부 막는다 - 다른 곳의 alias 나 설정이 어떤 서브커맨드든 push 로 바꿀 수 있어서다. 그 밖의 `GIT_*` 변수 (`GIT_EDITOR`, `GIT_PAGER`) 는 push 낱말이 든 명령만 막는다.

**셸 alias 와 함수.** Claude Code 는 Bash 툴을 사용자 셸의 snapshot 으로 띄운다. 그래서 `gp` (`git push`) 같은 alias 가 명령에 git 이라는 낱말이 없어도 그대로 돈다. 가드는 그 snapshot (Claude 설정 폴더의 `shell-snapshots/`) 의 alias 와 함수를 읽는다. 명령이 시작하는 자리의 alias 는 값으로 바꿔서 적힌 명령과 똑같이 판정한다: `gp origin develop` 은 막히고 `gp origin feat/x` 는 통과한다. `if`, 루프, 묶음, 같은 명령 안에서 정의한 함수의 본문, `eval` 뒤에 글자로 적은 낱말, 같은 명령의 `alias` 줄 다음에서도 같다. 본문에 push 가 든 셸 함수를 부르면 가는 곳과 상관없이 막는다. 인자이거나 글의 일부일 뿐인 이름 (`echo gp`, commit message, heredoc 으로 쓰는 파일) 은 건드리지 않는다.

**같은 명령 안의 git config.** alias 나 include 를 쓰는 `git config` 는 `-c alias.*` 처럼 막는다. push 가 갈 곳을 정하는 키 (`push.default`, `remote.pushdefault`, `remote.<이름>.push`, `remote.<이름>.mirror`, `branch.<이름>.remote`, `.pushremote`, `.merge`) 는 `-c` 로 준 것과 같이 그 명령의 push 전부에 건다: `git config push.default matching && git push` 는 막힌다. 그 가운데 셋은 `:` 없이 이름을 적은 브랜치도 다른 곳으로 보낼 수 있다: `remote.<이름>.push`, `branch.<이름>.merge`, 그리고 `nothing`, `matching`, `simple`, `current` 가 아닌 `push.default`. 이 셋 옆에서는 `git push origin feat/x` 도 막는다. 그 밖의 키 (`remote.origin.url`, `user.name`) 와 키를 읽는 것 (`git config --get remote.origin.url`) 은 아무것도 바꾸지 않는다.

**적혀 있지 않은 서브커맨드.** `git $cmd`, `git "$@"`, `git ${OPTS} status` 는 명령에서도 heredoc 본문에서도 막는다. git 이 옵션이나 서브커맨드를 읽는 자리의 확장은 push 일 수 있다.

**셸마다 읽기가 갈리는 자리.** 기호에 붙은 `#` 는 어떤 자리에선 주석이고 어떤 자리에선 패턴의 일부라 (`[[ x =~ (^|#) ]]`, zsh `(a)#b`), 그런 명령은 두 가지로 다 읽어서 어느 쪽이든 보호 브랜치 push 가 보이면 막는다. 이스케이프가 든 `$'...'` 글자는 확장으로 친다. 어느 셸에선가 글자, 숫자, 낱말의 끝으로 읽힐 수 있는 이스케이프 (`\x74`, `\x{74}`, `\164`, `\0`, `\C-@`, `\u0074`) 는 풀지 않고 적힌 자리에서 센다 (셸마다 읽기가 다르다): 하나가 git 이나 push 옆에 있거나 명령 어디든 둘 이상이면 (감싼 겹마다 센 것을 더한다) 막는다. 색 코드 (`\x1b`, `\033`) 와 비 ASCII `\u00b7` 는 여기에 들지 않는다. 판정에 10초 넘게 걸리는 명령도 막는다 (hook 이 시간 안에 못 끝나면 그 명령이 통과된다).

**못 보는 것.** 실행할 때에야 낱말이 정해지는 push (`$GIT push`, `bash -c "git $SUB"`, `printf 'git %s origin develop\n' push | sh`, `echo push | sh -c 'read x; git $x origin develop'`, `bash -c 'x=pu; git ${x}sh origin develop'`), 가드가 아는 도구가 쪼개지도 않고 그 줄의 어느 명령도 셸, `eval`, `source` 가 아닌 쉼표 목록 (`$(echo git,push,origin,develop | lua split.lua)`, 같은 출력을 `find . -exec sh -c` 로 실행하는 꼴), `eval` 이 한 번 더 읽어야 명령이 되는 글 (`eval \$\'gi\\x74\' ...`), 같은 명령 안에서 바뀌는 폴더와 브랜치 (`cd 다른-저장소 && git push`, `git checkout develop && git push origin HEAD` 는 명령을 돌리기 전의 폴더와 브랜치로 판정한다), 다른 곳의 셸에 먹이는 heredoc (이쪽 폴더와 브랜치로 판정한다), 한 명령에서 쓰고 뒤의 다른 명령에서 실행하는 script, 다른 이름으로 부르는 git 프로그램 (`git-push`), 이름을 적은 feature 브랜치를 보호 브랜치인 upstream 으로 보내는 `push.default=upstream`. `git config --get alias.x` 는 alias 정의와 똑같이 막힌다.

셸 이름도 같다. 실행할 때에야 정해지는 alias 나 함수는 못 본다: `X=gp; $X origin develop`, `eval $X`, `trap` 글, 파일로 쓴 뒤 source 하는 글, 새로 띄운 셸 (`zsh -ic 'gp origin develop'`). 명령 전부터 저장소에 들어 있던 것도 못 본다: git 설정의 alias, 보호 브랜치인 upstream, 파일로 직접 고친 `.git/config`. 이 가드는 AI 가 실수로 올리는 것을 받는 그물이지 sandbox 가 아니다.

### 일부러 막는 것과 대신 쓸 것

평소에 자주 걸리는 거절이다. 줄마다 이 판에 실제로 넣어 확인했다.

| 막히는 것 | 이유 | 대신 쓸 것 |
|---|---|---|
| `git push origin $BRANCH` | git 이 무엇을 받을지 가드가 알 수 없다 | `git push origin feat/x`, `git push -u origin HEAD`, 또는 refspec 전체를 `"$(git branch --show-current)"` 로 |
| `bash -c 'git push origin feat/x'`, `echo "next: git push origin feat/x"`, `grep -rn 'git push' docs/` | 두 낱말이 다 든 한 줄짜리 따옴표 글은 판정하지 않는다 | push 는 맨 바깥 명령으로. 찾기는 낱말 하나로 (`grep -rn 'push'`) 또는 `'git.push'` 로. 안내 글은 git 이라는 낱말 없이 |
| `git commit -m "docs: git push origin develop is denied"` | 같은 규칙 | message 를 편집 툴로 파일에 쓰고 `git commit -F msg.txt` |
| heredoc 이나 여러 줄 따옴표 글로 쓴 commit message, PR 본문에 `2. git push` 같은 줄이 있거나 그 낱말들 옆에 `(#41)` 같은 기호가 있을 때 | 본문은 스크립트로 읽고, 거기 있는 push 는 가는 곳을 적어야 한다 | `git commit -F msg.txt`, `gh pr create --body-file body.md` |
| `GIT_SHA=$(git rev-parse --short HEAD) && docker push "app:${GIT_SHA}"` | push 라는 낱말 옆에 `GIT_*` 이름의 변수 | 다른 이름으로: `IMAGE_SHA=...` |
| `GIT_DIR=/x/.git git status`, `HOME=/tmp/h git status` | git 이 쓰는 저장소나 설정을 바꾼다 | `git -C /x status` |
| `sub=status; git $sub`, `f() { git "$@"; }; f status` | 서브커맨드가 적혀 있지 않다 | 서브커맨드를 적는다 |
| `zsh run.sh; echo "tools: git, push, merge"`, `echo "git, push" \| sed s/a/b/` | 쉼표를 지우면 push 로 읽히는 목록이 셸을 실행하는 명령이나 글을 고쳐 쓰는 도구 옆에 있다 | 그 목록을 그 명령에서 뺀다. `git commit -m` 의 message 는 세지 않고, 긴 message 는 `git commit -F msg.txt` 로 |
| 본문에 `git "$@"` 줄이 있는 `cat > g.sh <<'EOF'` | heredoc 본문은 스크립트로 읽고, 저장되는 본문과 실행되는 본문을 가를 길이 없다 | 그 파일을 편집 도구로 쓴다 |
| `develop` 체크아웃에서 `cd ../worktree && git push` | 브랜치는 명령이 시작하는 폴더에서 읽는다 | 이름을 적는다: `git push origin feat/x` |
| `git push --dry-run origin develop`, `gp origin develop` | 보호 브랜치다. dry run 이어도, alias 를 거쳐도 | 보호 브랜치 push 는 주인의 몫 |

거절은 hook 의 답이지 오류가 아니다. 어느 규칙에 걸렸는지 메시지에 적혀 있다. 돌아가지 말고 push 를 사람에게 넘긴다.

### 점검

`python3 ~/.claude/hooks/git-push-guard.py --self-test` 가 임시 저장소에서 회귀 케이스 1,180개를 돌린다. `lapbar doctor` 는 그 self-test 와 프로브 4개 (보호 브랜치 push, feature push, `dev` 로의 push, 이름에 `dev` 가 든 feature 브랜치) 를 돈다.

</details>

## 올릴 때 (Upgrading)

판을 올린 뒤에는 `lapbar install --force` 로 hook, rules, 절차, 스크립트를 함께 갱신한다. `--force` 없는 `lapbar install` 은 패키지와 다른 파일을 그대로 두어서 `lapbar doctor` 의 새 프로브가 FAIL 한다. 덮인 파일은 백업이 남으니 직접 고친 것 (소유자 이름 등) 은 백업에서 다시 반영한다.

**0.4.1 → 0.4.2**

- Model guard: `CLAUDE_CONFIG_DIR` 로 띄운 세션은 그 폴더의 저장 workflow (`$CLAUDE_CONFIG_DIR/workflows/`) 도 읽는다. 그래서 거기 저장한 script 를 `Workflow({name: …})` 로 부르면 이제 deny 될 수 있다 (`effort: 'low'`, model 없음, 표지 없는 `fable`). 그 변수 없이 띄운 세션은 달라지는 것이 없다.
- `lapbar install`, `lapbar doctor`: symlink 인 target (dotfiles 폴더로 이어 둔 `~/.claude`) 은 link 가 가리키는 폴더가 아니라 자기 이름으로 적힌다. 0.4.1 이하로 그런 홈에 설치했다면, 아직 그 폴더 이름을 적고 있는 skill, agent, hook 배선의 줄이 그렇다고 알려 주고 `lapbar install --force` 가 다시 쓴다 (`settings.json` 은 먼저 백업). link 가 더는 가리키지 않는 폴더를 적은 hook 줄은 직접 지운다.
- 메모리 lint: `allow_ip` 항목이 IP 도 CIDR 도 아니면 script 가 종료코드 2 와 이유 한 줄로 끝나고 (전에는 traceback 과 종료코드 1), hook 은 같은 이유로 `[check failed]` 를 알린다. 1 (문제 있음) 과 2 (검사 못 함) 를 가르는 wrapper 는 이 경우 이제 2 를 본다.

**0.4.0 → 0.4.1**

- push guard: push 가 든 셸 alias 나 함수를 적힌 명령과 똑같이 판정한다. 그래서 `gp origin develop` 이 막힌다. `git $cmd`, `git "$@"` 는 heredoc 본문의 줄이어도 막힌다 (그런 줄이 든 script 는 편집 도구로 쓴다). push 가 갈 곳을 정하는 키의 `git config` 는 같은 명령에 push 가 있으면 막힌다. 읽을 수 없는 hook 입력은 막는다.
- model guard: `agent()` 의 opts 는 평범한 인자 딱 둘 가운데 둘째여야 한다. `this` 라는 낱말, `with` 블록, `.constructor`, hashbang 줄, 코드 자리의 ASCII 밖 글자 (글자도 숫자도 아닌 것) 가 든 script 는 거부된다. 저자의 저장 workflow script 780 종 가운데 새로 거부된 것은 없다.
- `scout-git`: `git status -v` 가 거부된다 (설정된 textconv 프로그램으로 diff 를 찍는다). `-n5` 처럼 붙여 쓴 옵션 값은 이제 받는다.
- 메모리 lint: `MEMORY_LINT_SKIP_DIRS` 는 경로 조각 전체를 견준다. 이름의 일부에 기대던 항목 (`/.private` 를 노린 `/.priv`) 은 더는 안 맞는다 - 이름을 다 적는다. `memory-lint.json` 에 `allow_ip` 가 없으면 hook 과 script 둘 다 8.8.8.8 과 8.8.4.4 를 허용한다 (전에는 hook 이 앞의 것만, 손으로 돌린 script 는 둘 다였다). hook 은 script, 설정, 상태 파일을 자기가 설치된 Claude 홈에서 읽으므로 `--target` 으로 깐 것이 더는 `~/.claude` 를 보지 않는다.
- `lapbar report`: Fable 5.2, Opus 5.6, Sonnet 5.6 으로 돈 세션에 값이 매겨지고 (전에는 `$0 [unpriced]`), Sonnet 5.5 의 cache read 단가를 바로잡았다. 같은 기간의 리포트가 0.4.0 으로 낸 것과 다를 수 있다.
- `lapbar doctor` 가 `WARN` 줄을 낼 수 있다. 마지막 줄의 개수에 들고 종료 코드는 바꾸지 않는다.

**0.3.0 → 0.4.0**

- `dev` 도 보호 브랜치다. Claude 가 `dev` 라는 브랜치를 push 하면 막힌다.
- `git push origin $BRANCH` 꼴은 feature 브랜치에서도 막힌다 - 이름을 직접 적거나 `HEAD` 를 쓴다.
- router 도 타입 폴더도 없는 메모리가 `feedback_*.md`, `reference_*.md` 를 루트에 두고 있으면 `STRAY` 와 종료 코드 1 이 난다 - `feedback/`, `reference/` 로 옮기고 `MEMORY.md` 의 링크를 고친다.

**0.2.0 에서**

- `--only hooks --force` 는 hook 만 바꿔서 0.2.0 collect 레인 (`effort: 'low'`) 이 거부된다 - `scripts/lane-workflow.js`, `commands/lane.md`, `rules/subagent-review.md` 를 함께 갱신한다.
- 직접 만든 저장 workflow 에서 `effort: 'low'` 를 찾아 고친다.

## `lapbar report` 가 재는 것

`lapbar report` 는 `~/.claude/projects/` 의 transcript (jsonl) 를 읽어 요청마다 모델과 토큰 (input, output, cache read / write) 을 모으고 list price 로 값을 매긴다. 보여 주는 절감액은 반사실이다: **같은 서브에이전트 요청, 같은 토큰을 머리 모델 단가로 다시 매긴 값**. before / after 가 필요 없어서 설치 첫날부터 숫자가 나온다.

```bash
lapbar report                          # 전체 기간
lapbar report --since <설치한 날>       # hook 을 켠 뒤만
lapbar report --head claude-opus-5-5   # 추론된 머리 모델이 내 것이 아닐 때
lapbar report --json                   # 같은 리포트를 JSON 으로
```

말하는 것과 말하지 않는 것:

- 절감은 머리 모델과 서브에이전트가 돈 모델의 단가 차이다. 차이는 짝마다 다르다. Fable 5.1 머리 + Opus 5.5 서브에이전트 (아래 저자의 10 일) 는 input, output 에서 2.5배, cache read 에서 1.25배. Fable 5.2 머리 + Opus 5.6 서브에이전트는 input, output 에서 2배이고 cache read 는 차이가 없어서, 서브에이전트 토큰이 대부분 cache read 인 쓰임새에서는 절감이 훨씬 작다. opus 머리 + opus 서브에이전트는 0. sonnet 머리 + opus 서브에이전트는 음수다 (리포트는 `cost $X more` 로 찍는다).
- 하네스가 없었어도 같은 호출을 했을 거라고 주장하지 않는다. 서브에이전트마다 컨텍스트를 새로 시작하므로 [전부 머리 모델이 인라인으로] 였다면 토큰이 이 반사실보다 적다. 티어 분할의 가치로 읽지, 절감 보장으로 읽지 않는다.
- 단가는 공개 list price (`src/lapbar/prices.json`, 모델 16개, 2026-12-22 기준) × 토큰이라 **추정치** 다 (실청구가 아니다). 표에 없는 모델은 양쪽 다 $0 으로 빠지고 `[unpriced]` 로 표시된다. 1시간 TTL 캐시 쓰기는 input × 2 (추정). Haiku 5.5 는 프롬프트 크기에 따라 단가가 두 단계인데 리포트는 모델별 합계만 가지고 있어 높은 단계로 매긴다 (상한 추정). 다른 플랫폼의 id (`us.anthropic.claude-opus-5-5-20261001-v1:0`, `claude-opus-5-5@20261001`) 는 그 모델의 단가로 매긴다. `--prices <파일>` 로 바꿀 수 있고, 그 파일의 두 key 가 같은 모델을 뜻하면 뒤의 것을 쓴다.
- 같은 requestId 는 한 번만 센다 (한 응답이 content block 마다 레코드를 남긴다, output 이 가장 큰 레코드 채택). `<synthetic>` 은 제외. 머리/서브에이전트 분류는 파일 경로 (`<세션>.jsonl` vs `subagents/`) 기준이라 2026-10 이후 transcript 구조를 전제한다.
- 머리 모델은 `--head` 로 주거나, 없으면 머리 쪽에서 비용이 가장 큰 모델로 추론한다 (출력에 `inferred` 표시).

### 사례 하나: 저자의 숫자

머리 모델 Fable 5.1, 서브에이전트 97% Opus 5.5, Workflow 를 많이 쓴 사람의 hook 을 켠 뒤 10일 (2026-10-13 ~ 2026-10-22, 그 기간 끝에 `lapbar report --since 2026-10-13 --until 2026-10-22` 한 번 실행, 그 판의 가격표. 그 기간의 transcript 일부는 그 뒤 정리돼서 숫자는 그때 기록한 그대로 둔다):

| 항목 | 값 |
|---|---|
| 요청 수 | 17,432 (머리 6,852, 서브에이전트 10,580, 그중 workflow 8,031) |
| 실제 비용 (list price 추정) | $3,100.75 |
| 같은 서브에이전트 요청을 머리 단가로 매긴 총액 | $4,299.48 |
| **절감** | **$1,198.73** - 가정 비용 대비 27.9% |

머리 쪽 비용 ($1,930) 은 양쪽이 같으니 서브에이전트 몫만 보면 $2,369 에서 $1,171 로 (× 0.49). 서브에이전트 토큰의 94% 가 cache read 인데 거기서 Fable 5.1 / Opus 5.5 격차는 1.25배뿐이라, 2.5배만큼 싸지지는 않는다.

<details>
<summary><strong>문제가 생겼을 때 (Troubleshooting)</strong></summary>

| 증상 | 해결 |
|------|------|
| 서브에이전트 호출이 거부된다 | 사유에 무엇이 빠졌는지 적혀 있다. 그 호출에 `model`, `effort` 를 문자열 리터럴로 적는다 (`model: 'opus'`, `effort: 'high'`). `low` 는 거부, fable 은 표지 필요 |
| feature 브랜치 push 가 `a shell symbol` 사유로 막힌다 | remote, 옵션, refspec 에 확장 (`$BRANCH`, `$(...)`) 이 있다. 브랜치 이름을 직접 적거나 `git push -u origin HEAD` |
| 명령이 `a git push inside quotes` 사유로 막힌다 | push 가 `bash -c`, `eval`, ssh 문자열 같은 따옴표 글 안에 있다 (여러 줄짜리 글에서는 브랜치를 안 적은 push) - 바깥 명령으로 꺼낸다. push 를 언급한 commit message 라면 `git commit -F <파일>` 로 넘긴다 |
| `gp origin develop` (또는 내 다른 alias) 가 막힌다 | 가드가 셸 snapshot 의 alias 와 함수를 읽어 그것이 뜻하는 명령으로 판정한다. 보호 브랜치는 alias 를 거쳐도 주인의 몫이다 |
| `git $cmd` 나 `git "$@"` 가 막힌다 | 서브커맨드가 적혀 있지 않아 push 일 수 있다. 서브커맨드를 적는다. 그런 줄이 든 script 는 heredoc 말고 편집 도구로 쓴다 |
| push 가 없는 git 명령이 `git config injection` 사유로 막힌다 | 앞에 붙은 변수가 git 이 쓰는 저장소나 설정을 바꿀 수 있다 (`GIT_DIR`, `GIT_CONFIG_*`, `HOME` ...). `git -C <폴더>` 나 config 파일을 쓴다 |
| 모든 `git push` 가 막히고 사유에 `PUSH_GUARD_EXTRA_BRANCHES` 나 `PUSH_GUARD_EXTRA_PREFIXES` 가 나온다 | 그 변수의 항목이 브랜치 이름이 될 수 없는 값이다. `settings.json` 의 `env` 블록에서 고친다 |
| 판을 올린 뒤 `lapbar doctor` 의 프로브가 FAIL | `--force` 없는 `lapbar install` 이 옛 hook 을 남겼다. `lapbar install --force` |
| `lapbar doctor` 가 hook 명령에 `WARN` 을 낸다 | 모르는 옵션 때문에 그 명령의 어느 낱말이 script 인지 알 수 없어 파일을 확인하지 못했다. 그 자체로 잘못된 것은 아니고, 확인한 것으로 읽히지 않게 적어 둔 줄이다 |
| `lapbar report` 에 `$0 [unpriced]` 가 나온다 | 그 모델이 이 판의 가격표에 없다. 판을 올리거나 `--prices <파일>` 로 직접 만든 표를 준다 |
| 세션 시작 때 영어 문장에 `SECRET?` | `token:` 같은 키 낱말 뒤에 6 글자 이상 낱말이 오면 소문자 비밀값처럼 보인다. 콜론을 빼거나 낱말 순서를 바꾼다 |
| 세션 시작 때 `[check failed]` | 메모리 검사가 못 돌았다 (스크립트 없음, 깨진 `memory-lint.json`, 죽음) - 그 줄에 까닭이 있다. `python3 ~/.claude/scripts/memory-lint.py <메모리 폴더>` 로 전체 출력을 본다 |
| 0.4.0 으로 올린 뒤 `STRAY` | `feedback_`, `reference_` 파일이 타입 폴더 밖에 있다. `feedback/`, `reference/` 로 옮기고 `MEMORY.md` 의 링크를 고친다 |

</details>

## 공개본에서 뺀 것

이 저장소의 rules, 레인 절차, `review-readonly` 에이전트는 한 사람의 라이브 `~/.claude` 에서 **`lapbar bundle`** 로 추출한 것이고, hook 과 `scout-git` 에이전트는 여기서 직접 쓴다 (manifest 의 `keep` 표지, `bundle` 이 덮지 않는다). 치환 표 (`scrub_map.json`) 는 원문을 담고 있어 저장소 밖 (`$LAPBAR_SCRUB_MAP`) 에만 있고, 공개 코드에는 digest 로만 들어 있다. 추출 때 호칭, 실명, 계정, 홈 경로, 프로젝트와 회사 이름, 벤더, wrapper 이름, IP, 토큰 패턴을 치환하거나 뺐다. `lapbar bundle --check` 가 게이트인데, CI 에서는 범용 패턴 (홈 경로, IP, JWT, 자격증명 대입, 메모리 파일 이름) 만 보고, 고유명사 (digest 로만 보관) 와 호칭은 관리자 로컬에서 `--require-map` 으로 확인한다. 외부 접근 기록 hook (trust-ledger) 은 회사 wrapper 표와 결합이 커서 다음 판에 넣는다.

## 개발

```bash
git clone https://github.com/mysoul7306/lapbar && cd lapbar
python3 -m unittest discover -s tests
PYTHONPATH=src python3 -m lapbar.cli --help
```

의존성 0 (Python 3.11+ 표준 라이브러리만).

## 라이선스

[MIT](https://github.com/mysoul7306/lapbar/blob/main/LICENSE) - 저작권 표기만 남기면 자유롭게 쓰고 고치고 나누고 팔 수 있다.

**왜 공개했나** - 비싼 모델은 머리로, 싼 모델은 손발로 쓰는 건 그냥 합리적인 소비다. 합리적인 습관은 누구나 묻지 않고 가져갈 수 있어야 해서 공개했고, 라이선스도 MIT 로 뒀다.

## Credits

- Author and copyright: **rok_root** (license: MIT)
- Built with [Claude Code](https://claude.ai/code) - the hooks, rules and this tool were made in Claude Code sessions.
