# Differential fuzz for the model guard

Maintainer tool, not part of the package. It checks the hook's hand-written JS reader against a real parser: node ships acorn
internally, so no npm install is needed.

```
cd tools/fuzz
python3 -I gen.py 20000 1 > corpus.jsonl                      # random scripts built from tricky lexical pieces + known attack seeds
node --expose-internals oracle.js < corpus.jsonl > oracle.jsonl   # acorn: does JS really see an agent() call, and with which model / effort?
python3 -I compare.py ../../src/lapbar/assets/hooks/subagent-model-guard.py corpus.jsonl oracle.jsonl run
```

`compare.py` prints `BYPASS` (JS executes a call the hook must deny, hook passes - the number that has to stay 0), `fp` (JS sees nothing
to deny, hook denies - the fail-closed constructs listed in the README), `syntax` (acorn rejects the script, so it would not run anyway)
and writes the examples to `run-bypass.json`, `run-fp.json`, `run-syntaxpass.json`. Run it against an older hook as a control: the
harness is only trusted when it finds the shapes that older version was known to miss.

A result covers only the shapes `gen.py` builds. Up to 0.4.0 every generated `agent()` call had exactly two arguments and nothing after the
literals, so opts in another position, a spread argument, a shorthand or a method after the literal, `x['agent']` and a `globalThis` alias
were never tried (issue #8). `random_call()` builds them now, and `oracle.js` accepts an opts object only as the second of exactly two
plain arguments. The regex literals had the same kind of gap: every body held a single quote character, so a regex read as a division was always
caught by the quote count. `misread_around()` builds regexes with paired quotes, brackets or a trailing blank in the places a hand-written reader
takes for a division (after two signs or a prefix `++`, below `let x`, after `...typeof`, a keyword glued to a comment), with the bad call right
after them. `workflow()` targets, `.constructor(...)` and `scriptPath` handling are outside the fuzz (the self-test covers the first and the last).

2026-10-28, 60,000 scripts (seeds 1 and 2): 0 bypasses on 0.2.0, 1,364 on 0.1.1.
2026-11-02, 20,000 scripts (seed 1): 0 bypasses on 0.3.0, 246 on 0.2.0 (all `effort: 'low'`, the rule 0.3.0 added).
2026-12-22, 20,000 scripts (seed 7) from the wider generator: 0 bypasses on 0.4.1, 714 on 0.4.0; `fp` 2,266 and 2,336. Seed 8: 0 and 682; `fp` 2,340 and 2,419.
