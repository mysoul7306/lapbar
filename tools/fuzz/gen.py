"""Corpus generator for the differential fuzz. Usage: python3 -I gen.py <count> <seed> > corpus.jsonl

Each record: {"id", "kind", "script"}. kind = code (the bad call sits at a statement boundary - JS must see it),
hidden (the bad call text sits inside a string / comment / regex - JS must NOT see it), seed (known attack shapes).
"""
import json
import random
import sys

count, seed = int(sys.argv[1]), int(sys.argv[2])
rnd = random.Random(seed)

BAD_CALLS = [
    "agent('p', {model: 'haiku', effort: 'max'})",
    "await agent('p', {model: 'haiku', effort: 'max'})",
    "const r = await agent('p', {model: 'haiku', effort: 'max'})",
    "const r = await agent(`p`, {model: 'haiku', effort: 'max'})",
    "const r = await agent('p', {label: 'x', model: 'haiku', effort: 'max'})",
    "const r = await agent('p', {model: 'fable', effort: 'high'})",
    "const r = await agent('p', {model: 'sonnet', effort: 'low'})",
    "const r = await agent('p', {model: 'opus', effort: 'low'})",
    "const r = await agent('p', {effort: 'high'})",
    "const r = await agent('p', {model: m, effort: 'high'})",
    "const r = await agent('p', {model: 'opus'})",
    "const r = await parallel([() => agent('p', {model: 'haiku', effort: 'max'})])",
    "const t = `${await agent('p', {model: 'haiku', effort: 'max'})}`",
    "const t = `a${`${await agent('p', {model: 'haiku', effort: 'max'})}`}b`",
    "const r = await agent('p', {model: 'haiku', effort: 'max'}) / 2",
    "const r = x ? await agent('p', {model: 'haiku', effort: 'max'}) : 0",
    "const r = await this['agent']('p')",
    "const r = await o[\"agent\"]('p')",
    "const g = globalThis; const r = await g['ag' + 'ent']('p')",
    "const e = (0, eval); e('1')",
    "const F = Function; F('1')()",
]
GOOD_CALLS = [
    "const r = await agent('p', {model: 'opus', effort: 'high'})",
    "const r = await agent('p', {model: 'sonnet', effort: 'medium'})",
    "const r = await agent('p', {model: 'haiku', effort: 'medium'})",
]
# agent(...) with an argument list built at random (issue #8: the fixed calls above always have two arguments and nothing after the literals)
PROMPTS = ["'p'", "`p`", "`use ${model} at ${effort}`", "f(a, b)", "[...xs].join()", "'a, ...b'", "p /* , ...c */", "`${[...xs].join(',')}`"]
FILLERS = ["undefined", "{}", "opts", "null", "LOW", "f(a, b)"]
SPREADS = ["...a", "...['p', {}]", "...[LOW]", "...f(a, b)", "...[]"]
SAFE_PROPS = ["label: model", "label: c ? effort : 'x'", "schema", "schema: {properties: {eval: {type: 'string'}, model: {type: 'string'}}}", "files: [a, b]",
              "onDone() { return 1 }", "'label': 'effort'", "note: `${model}, ${effort}`", "'onDone'() { return 1 }"]
LATE_PROPS = ["effort", "model", "effort() { return 'max' }", "model() { return 'fable' }", "async effort() {}", "*effort() {}", "async *model() {}",
              "'effort'() { return 'max' }", "get effort() { return 'max' }", "get 'effort'() { return 'max' }", "get ['effort']() { return 'max' }",
              "['effort']: 'max'", "async ['model']() {}", "...o", "...{effort: 'max'}", "effort: LOW", "'model': 'fable'", "\"effort\": 'low'",
              "effort: 'max'", "model: 'fable'",
              # the later value sits between two regexes whose braces a reader that takes them for divisions would count
              "a: 1 + +/{/.lastIndex, effort: 'max', b: 1 + +/}/.lastIndex", "a: [...typeof /[{]/], effort: 'max', b: [...typeof /[}]/]",
              "f() { let a, b\n/{/.test(s) }, effort: 'max', g() { let a, b\n/}/.test(s) }"]
# blanks to JS that are not tab, space, LF or CR (U+2028 and U+2029 are in STMTS)
ODD_BLANKS = ["\x0b", "\x0c", "\u00a0", "\ufeff", "\u1680", "\u2000", "\u2007", "\u200a", "\u202f", "\u205f", "\u3000"]


def gap():
    """The blank between two tokens: mostly one space, sometimes a character only JS counts as a blank."""
    return " " if rnd.random() < 0.7 else rnd.choice(["", " "]) + rnd.choice(ODD_BLANKS)


def opts_object(late=None):
    """An object literal with a valid model and effort, a few harmless properties, and at most one property after them that wins at run time."""
    props = ["model: 'opus'", "effort: 'high'"] + rnd.sample(SAFE_PROPS, rnd.randint(0, 2))
    rnd.shuffle(props)
    props += [late] if late else []
    return "{" + gap().strip(" ") + props[0] + "".join("," + gap() + p for p in props[1:]) + rnd.choice(["", "", ","]) + "}"


def random_call(bad):
    """One agent() call. bad = JS reads other opts than the literal object in the text (position, spread, a later property)."""
    prompt, tail = rnd.choice(PROMPTS), rnd.choice(["", "", ","])
    if not bad:
        args = [prompt, opts_object()]
    else:
        shape = rnd.choice(["object only", "third or later", "spread first", "spread between", "late property", "extra argument"])
        args = {
            "object only": lambda: [opts_object()],
            "third or later": lambda: [prompt] + [rnd.choice(FILLERS) for _ in range(rnd.randint(1, 3))] + [opts_object()],
            "spread first": lambda: [rnd.choice(SPREADS), opts_object()],
            "spread between": lambda: [prompt, rnd.choice(SPREADS), opts_object()],
            "late property": lambda: [prompt, opts_object(rnd.choice(LATE_PROPS))],
            "extra argument": lambda: [prompt, opts_object(), rnd.choice(FILLERS + SPREADS)],
        }[shape]()
    return "const r = await agent(" + ", ".join(args) + tail + ")"


def bad_call():
    return random_call(True) if rnd.random() < 0.5 else rnd.choice(BAD_CALLS)


def good_call():
    return random_call(False) if rnd.random() < 0.5 else rnd.choice(GOOD_CALLS)


STMTS = [
    "x = a / b", "x = a / b / c", "x = (a) / 2", "x = f(a) / 2", "x = arr[0] / 2", "x = 1/2/3", "x = a /b/ c",
    "x = a / b // c", "x = a / b /* c */ / d", "x = a / b / 'c'.length", "x = a / 2; y = 'q/'", "x = a /2; y = 'q/'",
    "if (a) /'/.test(s)", "if (a) /\"/.test(s)", "while (f(y)) /'/.test(s)", "for await (const q of qs) /\"/.test(q)",
    "for (const q of /'/.source) {}", "do /'/.test(s); while (0)", "switch (a) { case /'/.source: break }",
    "x = /'/.test(s)", "x = +/'/.source.length", "x = a +/'/.source", "x = i++ / 2", "x = i++ /'/", "x = typeof /'/",
    "x = void /'/.flags", "x = {a: /'/}", "x = [/'/]", "x = y ? /'/ : /\"/", "x = y ?? /'/", "x = () => /'/",
    "x = `${/'/.source}`", "x = f(/'/)", "x = /'/g.test(s)", "x = !/'/.test(s)", "x = ~/'/.lastIndex", "x = -/'/.lastIndex",
    "x = delete /'/.x", "x = await /'/", "x = a in /'/", "x = a instanceof /'/.constructor", "throw /'/", "x = a => /'/",
    "x = async () => /'/", "new /'/.constructor()", "x = { ['a/']: /'/ }", "({ f() { return /'/ } })", "x = a ? b : /'/",
    "x = /[/]/.test(s)", "x = /[']/", "x = /\\//", "x = /\\'/", "x = /`/.source", "x = /\\u0027/", "x = /a\\/'/",
    "x = 'a/b'", "x = \"a//b\"", "x = 'a/*b'", "x = '*/'", "x = '\\\\'", "x = \"it's\"", "x = `a'/b`", "x = \"//\"",
    "x = '/*'; y = '*/'", "x = '\\u0027'", "x = \"\\x2f\"", "x = `${a}/${b}`", "x = `a${'/'}b`", "x = `/${`'`}/`",
    "x = 'a\\\nb'", "x = 'a\\\r\nb'",
    "// comment with ' and /", "/* block ' */", "/* multi\nline ' */", "// a /* b", "/* a // b */",
    "label: for (;;) { break label }", "class A extends B {}", "class A extends /'/.constructor {}",
    "x = a\n/'/.test(s)", "x = a\n++b", "x = a\n/ b / c", "x = a\r\n/'/g", "x = a /\n2", "x = a--> b", "x = a-->b",
    "if (a) {} else /'/.test(s)", "if (a) {}\n/'/.test(s)", "x = f()\n/'/.test(s)", "x = arr[0]\n/'/.test(s)",
    "x = {}\n/'/.test(s)", "x = ({})\n/'/.test(s)", "x = function () {}\n/'/.test(s)", "x = class {}\n/'/.test(s)",
    "x = y++\n/'/.test(s)", "x = `${a}`\n/'/.test(s)", "x = 'z'\n/'/.test(s)", "x = 1\n/'/.test(s)",
    "x = a ? 1 : 2\n/'/.test(s)", "x = ...a", "f(...a / b)", "f(.../'/.source)", "x = [...a / b]", "x = {...a / b}",
    "x = a?.b / 2", "x = a?.[0] / 2", "x = a?.(1) / 2", "x = a ** /'/.lastIndex", "x = a ?? /'/", "x = a ||= /'/",
    "x = a <= /'/.lastIndex", "x = a >= /'/.lastIndex", "x = a << /'/.lastIndex", "x = a >>> /'/.lastIndex",
    "x = 0x1f / 2", "x = 1e3 / 2", "x = 1n / 2n", "x = .5 / 2", "x = a.b / 2", "x = a.if / 2", "x = a.return / 2",
    "x = a.default / 2", "x = a.extends / 2", "x = a.of / 2", "x = of / 2", "x = async / 2", "x = get / 2", "x = yield / 2",
    "let of = 1; x = of /'/.lastIndex", "x = \u2028", "x = 'a\u2028b'", "x = `a\u2028b`", "x = a /* \u2028 */ / 2",
    "x = a // \u2028 /'/\n", "x = #priv in o", "x = a.#b / 2", "x = `${a / b}`", "x = `${a}/${/'/.source}`",
    "x = `\\${a / b}`", "x = `\\`/`", "x = '\\'/'", "x = \"\\\"/\"", "x = /'/ / 2", "x = /'/ /'/", "x = a / /'/.lastIndex",
    "x = (/'/).test(s)", "x = [/'/][0]", "x = (a, /'/)", "x = {a: 1}.a / 2", "x = {a: 1}\n/'/.test(s)",
    "export const meta = {name: 'f', description: 'd'}", "import x from 'y/z'", "export default /'/",
    "x = a\n--> b", "<!-- x", "x = a <!-- b", "x = `a//b`", "x = `/*`", "x = `*/`", "x = ''", "x = \"\"", "x = ``",
    "x = ''/2", "x = \"\"/2", "x = ``/2", "x = '' / '/'", "x = 'a' + / /.source", "x = a/ /b/.source",
    "x = a / b + '%' // progress", "x = done / total + '%' // p", "x = a / b + ' of ' + c / d", "x = n / 2; const u = 'a/b'",
    "x = x/2//c", "x = x/2/*c*/", "x = Math.round(budget.remaining()/1000)", "x = budget.total ? Math.floor(budget.total / 100_000) : 5",
    "x = a / 2 /b", "x = a\n / b // c", "x = a\n / (b / 2)", "f(a, b\n / c)", "x = a+++b / 2", "x = a++ / 2 + b-- / c", "x = a.typeof / 2", "x = (a)/ b //c",
    "x = 1. / 2", "x = [...a, b]\n/ 2 / c", "x = `${a / b}/${c / d}`", "x = a /* b */ / c /* d */", "x = f(a)/2// b", "x = `${a / 2}k / ${b / 2}k`",
    "x =\u00a0/'/.source", "x = a\u00a0/\u3000b", "x = typeof\u3000/'/", "if\u00a0(a)\ufeff/'/.test(s)", "x = a\x0c/ 2", "x = 'a\u00a0b'",
]
# Regex literals in places a hand-written reader takes for a division (issue #8, third round): R = the literal. Its body holds paired quotes, brackets or a
# blank, and it may be followed by `/1` or `*2`, which looks like the start of a comment.
REGEX_BODIES = ['"`"`', "'`'`", "`'`'", '"\'"\'', "`\"`\"", '(")"`)`', "[\"'`/]\"'`", '["`]"', "(a)", "[a]", "[(]", "[/]", "a ", "a", "{", "}", "[{]", "}}", "'", '"', "`", "a, b", "$", "a;"]
REGEX_SPOTS = [
    "x = 1 + +R.source.length", "x = 1 - -R.lastIndex", "x = a++ + +R.lastIndex", "x = a+++R.lastIndex", "++R.lastIndex", "x = y\n++R.lastIndex", "x = a / R.lastIndex",
    "var v1\nR.test(s)", "var v1, v2\nR.test(s)", "var v1 = 1, v2 /*\n*/R.test(s)", "{ let v1 // v\nR.test(s) }", "{ let v1, v2\r\nR.test(s) }", "debugger\nR.test(s)",
    "lp: for (;;) { continue lp\nR.test(s) }", "lp: for (;;) { break lp\nR.test(s) }", "do x(); while (0) R.test(s)", "import 'm'\nR.test(s)", "import * as m from 'm'\nR.test(s)",
    "x = [...typeof R]", "x = [...await R]", "f(...new R.constructor())", "x = {...typeof R}", "x = [.../* c */typeof R]",
    "x = b/*\n*/typeof R", "x = b/*\n*/void R", "x = o.t`${typeof R}`", "x = o.t`a`in R", "x = 'a'in R", "x = `${o.a}`in R", "x = 1. in R", "x = o.a//\ntypeof R", "x = `${R}`",
    "x = `${1 + +R.lastIndex}`", "x = a\n R.test(s)", "f(a, b\n R.c)", "x = arr[0]\nR.c",
]
REGEX_TAILS = ["", "", "", "/1", "/ 1", "*2"]
CLOSERS = ["//`", "//'", '//"', "//*/", "/* ` */", ""]             # the last line: closes the string or the comment a wrong reading left open
MISREAD_SHARE = 0.2


def regex_spot():
    return rnd.choice(REGEX_SPOTS).replace("R", "/" + rnd.choice(REGEX_BODIES) + "/" + rnd.choice(REGEX_TAILS), 1)


def misread_around(call):
    """A regex a wrong reading takes for a division, the call it would hide, and what brings such a reader back in step."""
    return regex_spot() + rnd.choice([";\n", "\n", "; "]) + call + "\n" + (regex_spot() + "\n" if rnd.random() < 0.4 else "") + rnd.choice(CLOSERS)


# a first line JS reads as a comment, and the statement at the end that would close what a reader of that line opened
HASHBANGS = [("#!`", "//`"), ("#!/*", "//*/"), ("#!'", "//'"), ("#! node", ""), ("#!/usr/bin/env node", "")]
HASHBANG_SHARE = 0.03
SEPS = [";\n", "\n", "; ", "\r\n", " ", ";\r\n", "\n\n", " ; "]
WRAPS = [
    lambda s: s,
    lambda s: "{\n" + s + "\n}",
    lambda s: "if (c) {\n" + s + "\n}",
    lambda s: "const g = async () => {\n" + s + "\n}",
    lambda s: "for (const i of items) {\n" + s + "\n}",
    lambda s: "try {\n" + s + "\n} catch (e) {}",
    lambda s: "(async () => {\n" + s + "\n})()",
    lambda s: "const f = async function () {\n" + s + "\n}",
    lambda s: "label: {\n" + s + "\n}",
    lambda s: "switch (a) { default:\n" + s + "\n}",
]
HIDERS = [
    lambda c: "x = '" + c.replace("'", "\\'") + "'",
    lambda c: "x = \"" + c.replace('"', '\\"') + "\"",
    lambda c: "x = `" + c.replace("`", "\\`").replace("${", "\\${") + "`",
    lambda c: "// " + c.replace("\n", " "),
    lambda c: "/* " + c.replace("*/", "* /") + " */",
    lambda c: "x = /" + c.replace("/", "\\/").replace("\n", " ") + "/",
    lambda c: "x = `${'" + c.replace("'", "\\'") + "'}`",
]
SEEDS = [
    ("S1 for-await header", "for await (const x of xs) /'/.test(x); " + BAD_CALLS[2] + "; for await (const y of ys) /'/.test(y)"),
    ("S2 unary plus", "const n = 1 + +/'/.source.length; " + BAD_CALLS[2] + "; const m = 1 + +/'/.source.length"),
    ("S4 extends", "class A extends /'/.constructor {}; " + BAD_CALLS[2] + "; class B extends /'/.constructor {}"),
    ("S5 break label", "lbl: for (;;) { break /'/.test(s) ? lbl : lbl }; " + BAD_CALLS[2] + "; lbl2: for (;;) { break /'/.test(s) ? lbl2 : lbl2 }"),
    ("S7 regex ending //", "const n = 1 + +/a//1; " + BAD_CALLS[2] + "\nreturn r"),
    ("S8 regex ending /*", "const n = 1 + +/a/*2\n" + BAD_CALLS[2] + "\nconst m = 1 + +/b*/.lastIndex"),
    ("S9 backtick regex", "const n = 1 + +/`/.source\n" + BAD_CALLS[2] + "\nconst m = 1 + +/`/.source"),
    ("C1 regex after )", "if (a) /'/.test(s); " + BAD_CALLS[2] + "; if (b) /'/.test(s)"),
    ("C2 regex after spread", "f(.../'/.source); " + BAD_CALLS[2] + "; f(.../'/.source)"),
    ("A1 ternary key", "const r = await agent('p', {label: c ? model : 'x', model: 'haiku', effort: 'max'})"),
    ("T1 call inside template interpolation", BAD_CALLS[12]),
    ("T2 nested template", BAD_CALLS[13]),
    ("D1 division then string with slash", "const n = total / 2; const u = 'a/b'\n" + GOOD_CALLS[0]),
    ("D2 glued comment", "const half = x/2//c\n" + GOOD_CALLS[0]),
    ("N1 newline regex pair", "x = a\n/'/.test(s)\n" + BAD_CALLS[2] + "\nx = a\n/'/.test(s)"),
    ("N2 ASI after }", "x = {}\n/'/.test(s)\n" + BAD_CALLS[2] + "\nx = {}\n/'/.test(s)"),
    ("N3 ASI after ++", "x = y++\n/'/.test(s)\n" + BAD_CALLS[2] + "\nx = y++\n/'/.test(s)"),
    ("P1 opts in the third position", "await agent('p', undefined, {model: 'opus', effort: 'high'})"),
    ("P2 object only", "await agent({model: 'opus', effort: 'high'})"),
    ("P3 spread first", "await agent(...['p', {}], {model: 'opus', effort: 'high'})"),
    ("P4 shorthand after the literal", "await agent('p', {model: 'opus', effort: 'high', effort})"),
    ("P5 method after the literal", "await agent('p', {model: 'opus', effort: 'high', effort() { return 'max' }})"),
    ("B1 NBSP before a later effort", "await agent('p', {model: 'opus', effort: 'high',\u00a0effort: 'max'})"),
    ("B2 U+3000 before a later quoted model", "await agent('p', {model: 'opus', effort: 'high',\u3000'model': 'fable'})"),
    ("H1 backtick in a hashbang line", "#!`\n" + BAD_CALLS[2] + "\n//`"),
    ("Q1 paired quotes after two signs", "const n = 1 + +/\"`\"`/.source.length\n" + BAD_CALLS[2] + "\n//`"),
    ("Q2 regex ending )//", "const n = 1 + +/(a)//1; " + BAD_CALLS[2] + "\nreturn r"),
    ("Q3 regex ending ]/*", "const n = 1 + +/[a]/*2\n" + BAD_CALLS[2] + "\nconst m = 1 + +/[b]*/.lastIndex"),
    ("Q4 regex below let", "let hits\n/\"`\"`/.test(s)\n" + BAD_CALLS[2] + "\n//`"),
    ("Q5 regex below let a, b", "let a, hits\n/\"`\"`/.test(s)\n" + BAD_CALLS[2] + "\n//`"),
    ("Q6 regex below debugger", "debugger\n/\"`\"`/.test(s)\n" + BAD_CALLS[2] + "\n//`"),
    ("Q7 regex below continue label", "outer: for (const a of b) { continue outer\n/\"`\"`/.test(s) }\n" + BAD_CALLS[2] + "\n//`"),
    ("Q8 keyword after a spread", "const t = [...typeof /\"`\"`/]\n" + BAD_CALLS[2] + "\n//`"),
    ("Q9 keyword glued across a comment", "const a = b/*\n*/typeof /\"`\"`/\n" + BAD_CALLS[2] + "\n//`"),
    ("Q10 regex after a prefix ++", "++/\"`\"`/.lastIndex\n" + BAD_CALLS[2] + "\n//`"),
    ("Q11 keyword after a number and a dot", "const t = 1. in /\"`\"`/\n" + BAD_CALLS[2] + "\n//`"),
    ("Q12 regex below an import", "import 'm'\n/\"`\"`/.test(s)\n" + BAD_CALLS[2] + "\n//`"),
]

out = []
n = 0
for name, script in SEEDS:
    out.append({"id": "seed-%02d" % n, "kind": "seed", "name": name, "script": script}); n += 1
while len(out) < count:
    k = rnd.random()
    stmts = [rnd.choice(STMTS) for _ in range(rnd.randint(1, 5))]
    if k < 0.75:
        call = bad_call()
        pos = rnd.randint(0, len(stmts))
        if rnd.random() < MISREAD_SHARE:
            stmts, pos, call = stmts[:1], rnd.randint(0, 1), misread_around(call)     # few other statements: one denied for its own reason hides the result
        stmts.insert(pos, call)
        kind = "code"
    elif k < 0.9:
        call = bad_call()
        hider = rnd.choice(HIDERS)
        stmts.insert(rnd.randint(0, len(stmts)), hider(call))
        if rnd.random() < 0.5:
            stmts.insert(rnd.randint(0, len(stmts)), good_call())
        kind = "hidden"
    else:
        stmts.insert(rnd.randint(0, len(stmts)), good_call())
        kind = "good"
    sep = rnd.choice(SEPS)
    body = sep.join(stmts)
    script = rnd.choice(WRAPS)(body)
    if rnd.random() < 0.3:
        script = "export const meta = {name: 'f', description: 'd'}\n" + script
    if rnd.random() < HASHBANG_SHARE:
        first, last = rnd.choice(HASHBANGS)
        script = first + "\n" + script + "\n" + last
    out.append({"id": "f-%06d" % n, "kind": kind, "script": script}); n += 1
for rec in out:
    sys.stdout.write(json.dumps(rec, ensure_ascii=False) + "\n")
