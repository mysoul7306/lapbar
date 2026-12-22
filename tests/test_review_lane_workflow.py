"""Behavior tests for the review-lane and lane workflow scripts, run by node with stub agents.

The scripts are Workflow templates: top-level await and return, with args, agent, parallel, phase and
log given by the runtime. The harness wraps the packaged file as is in an async function and passes stubs.
Skipped when node is not installed. No model call, no network."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "src" / "lapbar" / "assets" / "scripts"
REVIEW_LANE = SCRIPTS / "review-lane-workflow.js"
LANE = SCRIPTS / "lane-workflow.js"
NODE = shutil.which("node")
AGENT_LIMIT = 10

HARNESS = r"""
const fs = require('fs')
const input = JSON.parse(fs.readFileSync(0, 'utf8'))
const body = fs.readFileSync(input.script, 'utf8').replace('export const meta', 'const meta')
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const script = new AsyncFunction('args', 'agent', 'parallel', 'phase', 'log', body)
const calls = [], logs = []
const agent = async (prompt, options) => {
  calls.push({ label: options.label, prompt })
  if (input.dead.some(prefix => options.label.startsWith(prefix))) return null
  if (options.phase === 'Review') return { findings: input.findings[options.label.slice('lens:'.length)], coverage_note: 'n' }
  if (options.phase !== 'Verify') return { summary: 's', items: [], decisions_needed: [], coverage_note: 'n' }
  const ids = prompt.split('\n').filter(l => l.startsWith('- id ')).map(l => l.split(' ')[2])
  if (!input.byMark) return { verdicts: ids.map(id => ({ id, verdict: 'confirmed', reason: 'r' })) }
  // a verifier that answers with the id it reads next to each claim: one verdict per marked finding, the group id refuted
  const marks = [...new Set([...prompt.matchAll(/\[병합된 지적 ([^\]]+)\]/g)].map(m => m[1]))].filter(id => !ids.includes(id))
  return { verdicts: [...ids.map(id => ({ id, verdict: 'refuted', reason: 'r' })), ...marks.map(id => ({ id, verdict: 'confirmed', reason: 'r' }))] }
}
const parallel = jobs => Promise.all(jobs.map(job => job()))
script(input.args, agent, parallel, () => {}, message => logs.push(message))
  .then(out => process.stdout.write(JSON.stringify({ out, calls, logs })))
"""


def finding(severity, line, tag, file="a.py"):
    return {"severity": severity, "file": file, "line": line,
            "claim": "CLAIM-" + tag, "evidence": "EVID-" + tag, "fix": "FIX-" + tag}


def spread(severity, count, file="a.py"):
    """Findings far enough apart that none of them merge."""
    return [finding(severity, 100 * (i + 1), "%s%d" % (severity, i), file) for i in range(count)]


def run_script(script, args, findings=None, dead=(), by_mark=False):
    payload = {"script": str(script), "args": args, "findings": findings or {}, "dead": list(dead), "byMark": by_mark}
    result = subprocess.run([NODE, "-e", HARNESS], input=json.dumps(payload), capture_output=True, text=True,
                            timeout=60)
    if result.returncode != 0 or not result.stdout:
        raise AssertionError("node failed (%d): %s" % (result.returncode, result.stderr))
    return json.loads(result.stdout)


def review(findings, dead=(), by_mark=False, **extra):
    lenses = [{"key": key, "prompt": "p"} for key in findings]
    return run_script(REVIEW_LANE, {"target": "t", "context": "c", "lenses": lenses, **extra}, findings, dead, by_mark)


def verifiers(run):
    return [call for call in run["calls"] if call["label"].startswith("verify:")]


@unittest.skipUnless(NODE, "node is not installed")
class UnverifiedIdsTest(unittest.TestCase):
    def test_high_findings_over_budget_are_listed_once(self):
        run = review({"x": spread("high", 8), "y": spread("medium", 4, "b.py")}, verifierBudget=2)
        self.assertEqual([call["label"] for call in verifiers(run)], ["verify:high-a-1", "verify:high-b-1"])
        self.assertEqual(run["out"]["unverified_ids"], ["x-5", "x-6", "x-7", "x-8", "y-1", "y-2", "y-3", "y-4"])

    def test_budget_log_counts_a_high_batch_once(self):
        run = review({"x": spread("high", 8), "y": spread("medium", 4, "b.py")}, verifierBudget=2)
        over = [line for line in run["logs"] if "검증자 예산" in line]
        self.assertEqual(len(over), 1)
        self.assertIn("2 묶음 (지적 8)", over[0])

    def test_findings_of_a_dead_verifier_are_unverified(self):
        run = review({"x": spread("high", 2) + spread("medium", 1, "b.py")}, dead=("verify:high",))
        self.assertEqual(run["out"]["unverified_ids"], ["x-1", "x-2"])

    def test_one_answer_of_a_high_pair_is_enough(self):
        run = review({"x": spread("high", 2)}, dead=("verify:high-b",))
        self.assertEqual(run["out"]["unverified_ids"], [])
        self.assertEqual([len(f["verdicts"]) for f in run["out"]["findings"]], [1, 1])

    def test_nothing_is_unverified_within_budget_and_low_stays_apart(self):
        run = review({"x": spread("high", 2) + spread("low", 2, "b.py")})
        self.assertEqual(run["out"]["unverified_ids"], [])
        self.assertEqual(run["out"]["low_ids"], ["x-3", "x-4"])


@unittest.skipUnless(NODE, "node is not installed")
class MergeTest(unittest.TestCase):
    def _single(self, findings):
        run = review(findings)
        self.assertEqual(len(run["out"]["findings"]), 1)
        return run, run["out"]["findings"][0]

    def test_higher_severity_leads_and_nothing_is_lost_in_either_order(self):
        low, high = [finding("low", 10, "LOW")], [finding("high", 12, "HIGH")]
        for findings, first, second in (({"lo": low, "hi": high}, "lo-1", "hi-1"), ({"hi": high, "lo": low}, "hi-1", "lo-1")):
            with self.subTest(first=first):
                run, merged = self._single(findings)
                self.assertEqual((merged["id"], merged["dup_of"], merged["severity"]), (first, [second], "high"))
                self.assertEqual(merged["line"], findings[first[:2]][0]["line"])
                for field, tag in (("claim", "CLAIM"), ("evidence", "EVID"), ("fix", "FIX")):
                    self.assertEqual(merged[field], "%s-HIGH\n[병합된 지적 lo-1] %s-LOW" % (tag, tag))
                    self.assertIn(tag + "-HIGH", verifiers(run)[0]["prompt"])

    def test_equal_severity_keeps_the_first_as_the_lead(self):
        _, merged = self._single({"a": [finding("medium", 10, "ONE")], "b": [finding("medium", 11, "TWO")]})
        self.assertEqual(merged["fix"], "FIX-ONE\n[병합된 지적 b-1] FIX-TWO")

    def test_three_lenses_merge_into_one(self):
        _, merged = self._single({"a": [finding("low", 10, "A")], "b": [finding("medium", 11, "B")],
                                  "c": [finding("high", 12, "C")]})
        self.assertEqual((merged["id"], merged["dup_of"], merged["severity"]), ("a-1", ["b-1", "c-1"], "high"))
        self.assertEqual(merged["claim"], "CLAIM-C\n[병합된 지적 b-1] CLAIM-B\n[병합된 지적 a-1] CLAIM-A")

    def test_findings_of_one_lens_are_never_merged(self):
        run = review({"x": [finding("high", 12, "BUG1"), finding("high", 14, "BUG2")]})
        self.assertEqual([f["id"] for f in run["out"]["findings"]], ["x-1", "x-2"])

    def test_second_finding_of_a_lens_skips_the_group_its_lens_is_in(self):
        run = review({"x": [finding("high", 12, "X1"), finding("high", 14, "X2")],
                      "y": [finding("high", 13, "Y1"), finding("high", 13, "Y2")]})
        self.assertEqual([(f["id"], f["dup_of"]) for f in run["out"]["findings"]], [("x-1", ["y-1"]), ("x-2", ["y-2"])])

    def test_far_lines_and_other_files_stay_apart(self):
        run = review({"x": [finding("high", 10, "A")], "y": [finding("high", 14, "B")],
                      "z": [finding("high", 10, "C", "b.py")]})
        self.assertEqual([f["dup_of"] for f in run["out"]["findings"]], [[], [], []])


@unittest.skipUnless(NODE, "node is not installed")
class MergedVerdictTest(unittest.TestCase):
    """A verifier may answer a merged finding under the id of any of its parts."""

    def test_verdict_under_a_merged_id_is_kept_with_its_id(self):
        run = review({"a": [finding("medium", 10, "ONE")], "b": [finding("medium", 11, "TWO")]}, by_mark=True)
        verdicts = run["out"]["findings"][0]["verdicts"]
        self.assertEqual([(v["id"], v["verdict"], v["by"]) for v in verdicts],
                         [("a-1", "refuted", "medium-1"), ("b-1", "confirmed", "medium-1")])
        self.assertEqual(run["out"]["unverified_ids"], [])

    def test_prompt_names_the_id_of_every_claim_and_the_result_names_the_lead(self):
        run = review({"lo": [finding("low", 10, "LOW")], "hi": [finding("high", 12, "HIGH")]}, by_mark=True)
        prompt = verifiers(run)[0]["prompt"]
        for tag in ("CLAIM", "EVID", "FIX"):
            self.assertIn("[병합된 지적 hi-1] %s-HIGH\n[병합된 지적 lo-1] %s-LOW" % (tag, tag), prompt)
        merged = run["out"]["findings"][0]
        self.assertEqual((merged["id"], merged["lead_id"]), ("lo-1", "hi-1"))
        self.assertEqual(sorted({v["id"] for v in merged["verdicts"]}), ["hi-1", "lo-1"])

    def test_single_finding_carries_no_merge_mark(self):
        run = review({"a": [finding("medium", 10, "ONE")]})
        self.assertIn("주장: CLAIM-ONE", verifiers(run)[0]["prompt"])
        self.assertEqual(run["out"]["findings"][0]["lead_id"], "a-1")

    def test_verdict_for_an_unknown_id_is_logged(self):
        run = review({"a": [finding("medium", 10, "ONE [병합된 지적 ghost-9]")]}, by_mark=True)
        self.assertEqual([v["id"] for v in run["out"]["findings"][0]["verdicts"]], ["a-1"])
        self.assertTrue(any("ghost-9" in line for line in run["logs"]), run["logs"])

    def test_merged_finding_nobody_judged_is_unverified(self):
        run = review({"a": [finding("medium", 10, "ONE")], "b": [finding("medium", 11, "TWO")]}, dead=("verify:",))
        self.assertEqual(run["out"]["unverified_ids"], ["a-1"])


@unittest.skipUnless(NODE, "node is not installed")
class LensKeyTest(unittest.TestCase):
    def test_repeated_lens_key_stops_the_script_at_the_start(self):
        args = {"target": "t", "context": "c", "lenses": [{"key": key, "prompt": "p"} for key in ("same", "other", "same")]}
        with self.assertRaisesRegex(AssertionError, r"Error: .*겹.*same"):
            run_script(REVIEW_LANE, args, {"same": spread("high", 4), "other": []})


@unittest.skipUnless(NODE, "node is not installed")
class BudgetTest(unittest.TestCase):
    def test_budget_below_zero_means_no_verifier(self):
        findings = {key: spread("high", 8, key + ".py") for key in "xyz"}
        for budget in (-1, -2, -100, 0):
            with self.subTest(budget=budget):
                run = review(findings, verifierBudget=budget)
                self.assertEqual((len(verifiers(run)), len(run["calls"])), (0, 3))
                self.assertEqual(len(run["out"]["unverified_ids"]), 24)

    def test_default_and_oversized_budgets_stay_within_the_agent_limit(self):
        findings = {key: spread("high", 8, key + ".py") for key in "xyz"}
        for extra in ({}, {"verifierBudget": 50}):
            with self.subTest(extra=extra):
                self.assertLessEqual(len(review(findings, **extra)["calls"]), AGENT_LIMIT)


@unittest.skipUnless(NODE, "node is not installed")
class LaneTest(unittest.TestCase):
    LANES = {"approval": "a", "context": "c", "synth": True,
             "lanes": [{"key": "one", "kind": "read", "prompt": "p"}, {"key": "two", "kind": "collect", "prompt": "p"}]}

    def test_dead_lane_is_reported(self):
        run = run_script(LANE, self.LANES, dead=("lane:two",))
        self.assertEqual(run["out"]["missing"], ["two"])

    def test_dead_synth_is_logged(self):
        run = run_script(LANE, self.LANES, dead=("synth",))
        self.assertIsNone(run["out"]["synth"])
        self.assertTrue(any("취합" in line for line in run["logs"]), run["logs"])


if __name__ == "__main__":
    unittest.main()
