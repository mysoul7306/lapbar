"""Tests for the memory lint script and the SessionStart hook that runs it.

Each case builds a small memory folder in a temporary directory and runs the packaged
script as a subprocess. The hook cases copy the hook and the lint into a temporary install
root and use a temporary HOME, so neither the real ~/.claude nor the hook's state file is
touched. Under that HOME python always starts as sys.executable: a version manager's shim
would set itself up again in the empty folder. No network.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "src" / "lapbar" / "assets"
LINT = ASSETS / "scripts" / "memory-lint.py"
HOOK = ASSETS / "hooks" / "memory-lint-hook.py"

FRONTMATTER = "---\nname: {name}\ndescription: d\nmetadata:\n  type: {kind}\n---\n"
LEVEL1 = "# G\n- [env](router/environment.md) - environment\n"
LEVEL1_TWO = LEVEL1 + "- [sec](router/security.md) - security\n"
LEVEL1_TYPED = "# G\n- env: [f](feedback/router/environment.md) [r](reference/router/environment.md)\n"
DOC_IP = "198.51.100.7"  # TEST-NET-2, reserved for documentation
DNS_IP = "8.8.4.4"  # allowed by default, like 8.8.8.8
# The Korean marks the lint also reads, as escapes (same as in the script).
STUB_MARKS = ("> Moved:", "> \uc774\ub3d9:")
AUX_HEADINGS = ("## Neighbor chapter lessons (names only)", "## \uc774\uc6c3 \uc7a5 \uad50\ud6c8 (names only)")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def note(folder, name, body="body", kind="feedback"):
    write(folder / f"{name}.md", FRONTMATTER.format(name=name, kind=kind) + body)


def chapter(memory, rel, body):
    name = "router_" + rel.replace("/router/", "_").replace("router/", "")
    write(memory / f"{rel}.md", FRONTMATTER.format(name=name, kind="reference") + body)


def run_lint(memory, *extra, days="0"):
    done = subprocess.run([sys.executable, str(LINT), str(memory), "--days", days, *extra],
                          capture_output=True, text=True, encoding="utf-8")
    return done.returncode, done.stdout


def install(root):
    """Copy the hook and the lint to where `lapbar install --target <root>` puts them. Returns the hook."""
    for source, folder in ((HOOK, "hooks"), (LINT, "scripts")):
        (root / folder).mkdir(parents=True, exist_ok=True)
        shutil.copy(source, root / folder / source.name)
    return root / "hooks" / HOOK.name


def encoded(path):
    """The folder name Claude Code uses for a project path."""
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in str(path))


def flat(root):
    """Flat layout with a root router: one lesson, listed in one chapter."""
    memory = root / "memory"
    (memory / "archive").mkdir(parents=True)
    write(memory / "MEMORY.md", LEVEL1)
    chapter(memory, "router/environment", "- [a](../feedback_a.md) - x\n")
    note(memory, "feedback_a")
    return memory


def typed(root):
    """Type folders, each with its own router/ and archive/."""
    memory = root / "memory"
    for kind in ("feedback", "reference"):
        (memory / kind / "archive").mkdir(parents=True)
    write(memory / "MEMORY.md", LEVEL1_TYPED)
    chapter(memory, "feedback/router/environment", "- [a](../feedback_a.md) - x\n")
    chapter(memory, "reference/router/environment", "- [r](../reference_r.md) - y\n")
    note(memory / "feedback", "feedback_a")
    note(memory / "reference", "reference_r", kind="reference")
    return memory


def typed_root_router(root):
    """Type folders for storage, one root router/ for the topic index."""
    memory = root / "memory"
    for kind in ("feedback", "reference"):
        (memory / kind / "archive").mkdir(parents=True)
    write(memory / "MEMORY.md", LEVEL1)
    chapter(memory, "router/environment",
            "- [a](../feedback/feedback_a.md) - x\n- [r](../reference/reference_r.md) - y\n")
    note(memory / "feedback", "feedback_a")
    note(memory / "reference", "reference_r", kind="reference")
    return memory


class LintCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name).resolve()

    def check(self, memory, code, *present, absent=(), extra=(), days="0"):
        rc, out = run_lint(memory, *extra, days=days)
        self.assertEqual(rc, code, out)
        for text in present:
            self.assertIn(text, out)
        for text in absent:
            self.assertNotIn(text, out)
        return out


class FlatRouterCase(LintCase):
    def test_file_without_a_router_line_is_unlisted(self):
        memory = flat(self.tmp)
        self.check(memory, 0, "=== result: links, IP, secrets: 0 ===")
        note(memory, "feedback_b")
        write(memory / "archive/old.md", "- [b](../feedback_b.md)\n")  # an archive link does not count
        self.check(memory, 1, "  UNLISTED feedback_b.md", "=== result: 1 issue(s)")

    def test_level1_pointer_alone_is_not_a_listing(self):
        memory = flat(self.tmp)
        note(memory, "feedback_b")
        write(memory / "MEMORY.md", LEVEL1 + "- [b](feedback_b.md) recent\n")
        self.check(memory, 1, "  UNLISTED feedback_b.md")

    def test_level1_pointer_is_not_a_second_main_link(self):
        memory = flat(self.tmp)
        write(memory / "MEMORY.md", LEVEL1 + "- [a](feedback_a.md) recent\n")
        self.check(memory, 0, absent=["DUP"])

    def test_main_link_in_two_chapters_warns(self):
        memory = flat(self.tmp)
        chapter(memory, "router/security", "- [a](../feedback_a.md) - y\n")
        write(memory / "MEMORY.md", LEVEL1_TWO)
        self.check(memory, 0, "  DUP feedback_a.md router/environment,router/security")

    def test_redirect_stub_is_exempt_in_both_languages(self):
        for mark in STUB_MARKS:
            with self.subTest(mark=mark):
                memory = flat(self.tmp / str(STUB_MARKS.index(mark)))
                note(memory, "reference_old", body=f"\n{mark} router/environment.md", kind="reference")
                self.check(memory, 0, absent=["  UNLISTED "])
                note(memory, "reference_old", body=f"text first\n{mark} x", kind="reference")
                self.check(memory, 1, "  UNLISTED reference_old.md")

    def test_router_not_named_in_level1_is_hard(self):
        memory = flat(self.tmp)
        chapter(memory, "router/extra", "\n")
        self.check(memory, 1, "  ROUTER-UNLISTED router/extra.md")

    def test_broken_links_are_hard_in_level1_and_router(self):
        memory = flat(self.tmp)
        chapter(memory, "router/environment", "- [a](../feedback_a.md)\n- [n](../feedback_none.md)\n")
        self.check(memory, 1, "  BROKEN router/environment.md: ../feedback_none.md")
        write(memory / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
        self.check(memory, 1, "  BROKEN gone.md", "=== result: 2 issue(s)")

    def test_router_chapter_is_scanned_for_ips_and_wikilinks(self):
        memory = flat(self.tmp)
        chapter(memory, "router/environment", f"- [a](../feedback_a.md) - {DOC_IP} [[router_nope]] [[router_environment]]\n")
        out = self.check(memory, 1, "  IP ", "  WIKI? router/environment.md -> router_nope", days="1")
        self.assertEqual(out.count("WIKI?"), 1, out)
        self.assertNotIn(DOC_IP, out)

    def test_secret_assignment_and_jwt_are_hard_and_masked(self):
        memory = flat(self.tmp)
        value = "abc" + "123xyz"
        note(memory, "feedback_a", body="pass" + f"word={value}\n" + "ey" + "J" + "a" * 20 + "." + "b" * 12 + "\n")
        out = self.check(memory, 1, "  SECRET? ", "  JWT ", "=<len 9>")
        self.assertNotIn(value, out)

    def test_lowercase_value_with_an_english_note_is_reported(self):
        memory = flat(self.tmp)
        long16, long20 = "abcdefghijkl" + "mnop", "qwhzkvbnmt" + "rplsdfgxcv"
        for line, size in ((f"app secret: {long16} for gmail smtp", 16), (f"token: {long20} used by ci", 20),
                           (f"api_key: {long16}", 16), (f"db_pw: {long20} old", 20), ("access-key: abcdefgh user: bob", 8)):
            with self.subTest(line=line):
                note(memory, "feedback_a", body=line + "\n")
                out = self.check(memory, 1, f"=<len {size}>", "=== result: 1 issue(s)")
                self.assertNotIn(long16, out)
                self.assertNotIn(long20, out)

    def test_english_prose_after_a_key_and_colon_is_reported_too(self):
        # A known limit: a miss is worse than a false positive. Dropping the colon avoids the line.
        memory = flat(self.tmp)
        for key in ("token", "secret", "api_key", "access-key", "pass" + "word"):
            with self.subTest(key=key):
                note(memory, "feedback_a", body=f"{key}: refresh fails after an hour\n")
                self.check(memory, 1, "  SECRET? ", "=== result: 1 issue(s)")
                note(memory, "feedback_a", body=f"{key} refresh fails after an hour\n")
                self.check(memory, 0, absent=["SECRET?"])

    def test_korean_prose_after_a_colon_is_not_a_secret(self):
        memory = flat(self.tmp)
        note(memory, "feedback_a", body="token: refresh \uc911\ub2e8\n")
        self.check(memory, 0, absent=["SECRET?"])
        note(memory, "feedback_a", body="token=refresh \uc911\ub2e8\n")
        self.check(memory, 1, "  SECRET? ")

    def test_undecodable_level1_is_still_checked(self):
        memory = flat(self.tmp)
        (memory / "MEMORY.md").write_bytes(LEVEL1.encode() + b"\xff\xfe\n- [n](gone.md)\n")
        self.check(memory, 1, "  BROKEN gone.md", "=== result: 1 issue(s)")

    def test_unreadable_file_is_skipped_with_a_line(self):
        memory = flat(self.tmp)
        (memory / "feedback_gone.md").symlink_to(memory / "nowhere.md")
        note(memory, "feedback_b", body=f"host {DOC_IP}")
        self.check(memory, 1, "  SKIPPED feedback_gone.md (FileNotFoundError - not checked)", "  IP ",
                   "=== result: 2 issue(s) (links/IP/secrets), skipped 1 (not checked) ===", absent=["UNLISTED feedback_gone.md"])
        (memory / "MEMORY.md").unlink()
        (memory / "MEMORY.md").symlink_to(memory / "nowhere.md")
        self.check(memory, 1, "  SKIPPED MEMORY.md (FileNotFoundError - not checked)", ", skipped 2 (not checked) ===")

    def test_symlinked_folder_is_skipped_with_a_line(self):
        memory = flat(self.tmp)
        outside = self.tmp / "outside"
        note(outside, "project_x", body=f"host {DOC_IP}", kind="project")
        (memory / "linked").symlink_to(outside, target_is_directory=True)
        self.check(memory, 0, "(live 2 files)", "  SKIPPED linked (symlinked folder - not checked)",
                   "=== result: links, IP, secrets: 0, skipped 1 (not checked) ===", absent=["  IP "])
        alias = self.tmp / "alias"  # the memory folder itself may be a symlink
        (memory / "linked").unlink()
        alias.symlink_to(memory, target_is_directory=True)
        self.check(alias, 0, "(live 2 files)", absent=["SKIPPED", "skipped"])

    @unittest.skipIf(getattr(os, "geteuid", lambda: 0)() == 0, "root reads everything")
    def test_file_or_folder_without_permission_is_skipped_with_a_line(self):
        memory = flat(self.tmp)
        folder = memory / "misc"
        note(folder, "project_x", kind="project")
        for path in (memory / "MEMORY.md", folder):
            path.chmod(0)
            self.addCleanup(path.chmod, 0o700)
        # an index that cannot be read names nothing either way: its chapters are not reported, and skipped entries keep the exit code
        self.check(memory, 0, "  SKIPPED MEMORY.md (PermissionError", "  SKIPPED misc (PermissionError", "=== result: ",
                   absent=["ROUTER-UNLISTED"])

    def test_public_ip_at_the_end_of_a_sentence_is_hard(self):
        memory = flat(self.tmp)
        note(memory, "feedback_a", body=f"The host is {DOC_IP}.\n")
        out = self.check(memory, 1, "  IP ")
        self.assertNotIn(DOC_IP, out)
        for harmless in ("version 1.2.3.4.5 of the tool", "the gateway is 10.0.0.5.", "see 192.168.0.9, then retry"):
            with self.subTest(text=harmless):
                note(memory, "feedback_a", body=harmless + "\n")
                self.check(memory, 0, absent=["  IP "])
        note(memory, "feedback_a", body=f"The host is {DOC_IP}.\n")
        self.check(memory, 0, absent=["  IP "], extra=["--allow-ip", DOC_IP])

    def test_secret_shapes_around_the_key_and_the_value(self):
        memory = flat(self.tmp)
        key, value = "pass" + "word", "hunter" + "2abc"  # a sample, not a credential
        shapes = (f"{key}: Pa$$w0rd" + "99", f"{key}: `{value}`", '{"%s": "%s"}' % (key, value), f"**{key}**: {value}", f"**{key}:** {value}")
        for body in shapes:
            with self.subTest(shape=body.replace(value, "<value>")):
                note(memory, "feedback_a", body=body + "\n")
                out = self.check(memory, 1, "  SECRET? ")
                self.assertNotIn(value, out)
        prose = (f"{key}: $DB_" + "PASSWORD", f"**{key}**: stored in the keychain", f"{key}=`Keychain` item", f"`{key}`: see the wrapper")
        for body in prose:
            with self.subTest(prose=body):
                note(memory, "feedback_a", body=body + "\n")
                self.check(memory, 0, absent=["SECRET?"])

    def test_chapter_path_is_matched_whole_and_http_names_are_local(self):
        memory = flat(self.tmp)
        write(memory / "MEMORY.md", "# G\n- [other](feedback/router/environment.md)\n")
        self.check(memory, 1, "  ROUTER-UNLISTED router/environment.md", "  BROKEN feedback/router/environment.md")
        write(memory / "MEMORY.md", "# G\n- [env](./router/environment.md)\n- [n](http_notes.md)\n- [w](https://example.org/x.md)\n")
        self.check(memory, 1, "  BROKEN http_notes.md", "=== result: 1 issue(s)", absent=["ROUTER-UNLISTED"])

    def test_two_lines_for_one_file_in_one_chapter_warn(self):
        memory = flat(self.tmp)
        chapter(memory, "router/environment", "- [a](../feedback_a.md) - first\n- [a again](../feedback_a.md) - second\n")
        self.check(memory, 0, "  DUP feedback_a.md router/environment,router/environment")

    def test_file_name_stored_decomposed_is_found_by_a_composed_link(self):
        memory = flat(self.tmp)
        composed = "feedback_\ud55c\uae00.md"
        decomposed = unicodedata.normalize("NFD", composed)
        write(memory / decomposed, FRONTMATTER.format(name="feedback_k", kind="feedback") + "body")
        if not (memory / composed).exists() or composed in os.listdir(memory):
            self.skipTest("this file system does not keep a decomposed name next to a composed lookup")
        chapter(memory, "router/environment", f"- [a](../feedback_a.md) - x\n- [k](../{composed}) - y\n")
        self.check(memory, 0, absent=["UNLISTED", "BROKEN"])

    def test_description_date_of_another_year_is_compared(self):
        memory = flat(self.tmp)
        last_year = time.localtime().tm_year - 1
        write(memory / "feedback_a.md", f"---\nname: feedback_a\ndescription: state as of {last_year}-12-30\nmetadata:\n  type: feedback\n---\n"
              f"{last_year + 1}-01-01 changed again\n")
        self.check(memory, 0, f"  DESC-STALE feedback_a.md description latest 12/30 < body latest 1/1", extra=["--desc-dates"], days="1")

    def test_size_lines(self):
        memory = flat(self.tmp)
        for size, line, code in ((10_100, None, 0), (22_100, "WARN over 22,000B", 0), (24_100, "WARN over 24,000B", 1)):
            with self.subTest(kind="Local", size=size):
                write(memory / "MEMORY.md", LEVEL1 + "#" * size + "\n")
                self.check(memory, code, *([line] if line else []), absent=[] if line else ["WARN"])
        write(memory / "IDENTITY.md", "# identity\n")
        write(memory / "MEMORY.md", LEVEL1 + "#" * 10_100 + "\n")
        chapter(memory, "router/environment", "- [a](../feedback_a.md)\n" + "#" * 20_100 + "\n")
        self.check(memory, 0, "WARN over 10,000B", "WARN over 20,000B")


class TypeFolderCase(LintCase):
    def test_clean_layouts_pass_and_count_subfolder_files(self):
        for build in (typed, typed_root_router):
            with self.subTest(layout=build.__name__):
                self.check(build(self.tmp / build.__name__), 0, "(live 3 files)",
                           absent=["UNLISTED", "STRAY", "BROKEN", "not listed"])

    def test_file_in_type_folder_needs_a_router_line(self):
        memory = typed_root_router(self.tmp)
        note(memory / "reference", "reference_new", kind="reference")
        self.check(memory, 1, "  UNLISTED reference/reference_new.md")
        write(memory / "MEMORY.md", LEVEL1 + "- [n](reference/reference_new.md) recent\n")
        self.check(memory, 1, "  UNLISTED reference/reference_new.md")

    def test_root_file_needs_level1_or_router(self):
        memory = typed(self.tmp)
        note(memory, "todo_x", kind="project")
        self.check(memory, 1, "  UNLISTED todo_x.md")
        write(memory / "MEMORY.md", LEVEL1_TYPED + "- [x](todo_x.md)\n")
        self.check(memory, 0, absent=["UNLISTED"])
        write(memory / "MEMORY.md", LEVEL1_TYPED)
        chapter(memory, "feedback/router/environment", "- [a](../feedback_a.md) - x\n- [t](../../todo_x.md) - y\n")
        self.check(memory, 0, absent=["UNLISTED"])

    def test_archive_is_skipped_unless_asked(self):
        memory = typed(self.tmp)
        write(memory / "feedback/archive/z.md", f"host {DOC_IP}\n")
        write(memory / "archive/bundle/y.md", f"host {DOC_IP}\n")
        self.check(memory, 0)
        out = self.check(memory, 1, extra=["--archive"])
        self.assertEqual(out.count("  IP "), 2, out)

    def test_router_in_one_type_folder_still_lists_the_other(self):
        memory = self.tmp / "memory"
        write(memory / "MEMORY.md", "# G\n- [f](feedback/router/environment.md)\n")
        chapter(memory, "feedback/router/environment", "- [a](../feedback_a.md) - x\n")
        note(memory / "feedback", "feedback_a")
        note(memory / "reference", "reference_new", kind="reference")
        self.check(memory, 1, "  UNLISTED reference/reference_new.md", "=== result: 1 issue(s)")
        chapter(memory, "feedback/router/environment", "- [a](../feedback_a.md) - x\n- [n](../../reference/reference_new.md) - y\n")
        self.check(memory, 0, absent=["UNLISTED"])

    def test_public_ip_in_type_folder_is_hard(self):
        memory = typed(self.tmp)
        note(memory / "feedback", "feedback_a", body=f"host {DOC_IP}")
        self.check(memory, 1, "  IP ")

    def test_router_inside_type_folder_is_checked(self):
        memory = typed(self.tmp)
        chapter(memory, "feedback/router/extra", "\n")
        chapter(memory, "reference/router/environment", "- [r](../reference_r.md)\n- [n](../reference_none.md)\n")
        self.check(memory, 1, "  ROUTER-UNLISTED feedback/router/extra.md",
                   "  BROKEN reference/router/environment.md: ../reference_none.md")

    def test_wikilink_names_come_from_subfolders(self):
        memory = typed(self.tmp)
        note(memory / "feedback", "feedback_a",
             body="[[reference_r]] [[router_environment]] [[router_feedback_environment]] [[nope_zzz]]")
        out = self.check(memory, 0, "  WIKI? feedback/feedback_a.md -> nope_zzz", days="1")
        self.assertEqual(out.count("WIKI?"), 1, out)

    def test_stray_by_prefix_and_place(self):
        cases = (("", "feedback_s", "  STRAY feedback_s.md (move it to feedback/ and add a router line)"),
                 ("feedback", "reference_w", "  STRAY feedback/reference_w.md (move it to reference/"),
                 ("misc", "feedback_lost", "  STRAY misc/feedback_lost.md"),
                 ("feedback", "todo_y", "  STRAY feedback/todo_y.md (prefix is not feedback_)"))
        for place, name, line in cases:
            with self.subTest(name=name):
                memory = typed(self.tmp / name)
                note(memory / place, name)
                self.check(memory, 1, line, "=== result: 1 issue(s)")


class SmallLocalCase(LintCase):
    """Local memories without a router."""

    def test_no_listing_check_without_router_and_type_folders(self):
        memory = self.tmp / "local"
        write(memory / "MEMORY.md", "# L\n")
        note(memory, "project_z", kind="project")
        note(memory / "release", "v1", kind="project")
        self.check(memory, 0, absent=["UNLISTED", "STRAY", "not listed"])

    def test_first_typed_file_goes_into_its_folder(self):
        memory = self.tmp / "local"
        write(memory / "MEMORY.md", "# L\n")
        note(memory, "feedback_z")
        note(memory / "release", "reference_deep", kind="reference")
        self.check(memory, 1, "  STRAY feedback_z.md (move it to feedback/", "create the folder if it is missing",
                   "  STRAY release/reference_deep.md (move it to reference/", absent=["UNLISTED"])

    def test_type_folders_without_router_only_summarize(self):
        memory = self.tmp / "local"
        write(memory / "MEMORY.md", "# L\n- [a](feedback/feedback_a.md)\n")
        note(memory / "feedback", "feedback_a")
        note(memory / "feedback", "feedback_b")
        note(memory, "todo_x", kind="project")
        self.check(memory, 0, "- not listed 2 file(s)", absent=["UNLISTED"])
        note(memory, "reference_new", kind="reference")  # one type folder is enough to enforce both prefixes
        self.check(memory, 1, "  STRAY reference_new.md (move it to reference/ and add a MEMORY.md line)")


class RouterHygieneCase(LintCase):
    """Soft warnings: main link lines under the neighbor section, copied trailing descriptions."""

    def test_main_link_under_neighbor_section_warns_in_both_languages(self):
        for heading in AUX_HEADINGS:
            with self.subTest(heading=heading):
                memory = flat(self.tmp / str(AUX_HEADINGS.index(heading)))
                note(memory, "feedback_b")
                body = f"## Topic\n- [a](../feedback_a.md) - one\n\n{heading}\n"
                chapter(memory, "router/environment", body + "- [b](../feedback_b.md) - appended\n- [[feedback_zzz]] - name line\n")
                out = self.check(memory, 0, "  AUX-MAIN router/environment.md:11 feedback_b.md")
                self.assertEqual(out.count("AUX-MAIN"), 1, out)

    def test_same_tail_in_two_chapters_warns(self):
        memory = flat(self.tmp)
        note(memory, "feedback_b")
        note(memory, "feedback_c")
        tail = "the same words copied from a grouped line"
        chapter(memory, "router/environment",
                f"## Topic\n- [a](../feedback_a.md) - {tail} [[router_security]]\n- [c](../feedback_c.md) - its own words here\n")
        chapter(memory, "router/security", f"## Topic\n- [b](../feedback_b.md) - {tail}\n")
        write(memory / "MEMORY.md", LEVEL1_TWO)
        out = self.check(memory, 0, "  DUP-TAIL router/environment:8, router/security:8")
        self.assertEqual(out.count("DUP-TAIL"), 1, out)

    def test_source_mark_or_short_tail_is_not_a_duplicate(self):
        # "myapps ...": 15 characters, 6 left once the Korean counter goes, 8 (a description) if it stayed.
        # "shortwords": 10 characters with nothing to strip, so only the minimum tail length exempts it.
        for tail in ("(myapp once 2026-11-03)", "more", "myapps 10/27 1\ud68c", "shortwords"):
            with self.subTest(tail=tail):
                memory = flat(self.tmp / str(len(tail)))
                note(memory, "feedback_b")
                chapter(memory, "router/environment", f"- [a](../feedback_a.md) - {tail}\n- [b](../feedback_b.md) - {tail}\n")
                self.check(memory, 0, absent=["DUP-TAIL"])


class HookSetup(LintCase):
    """The default install: hook and lint in ~/.claude of a temporary HOME."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.project = self.tmp / "project"
        self.project.mkdir()
        self.hook = install(self.home / ".claude")

    def env(self, **more):
        kept = {k: v for k, v in os.environ.items() if k != "MEMORY_LINT_SKIP_DIRS"}
        return {**kept, "HOME": str(self.home), **more}

    def context(self, session, hook=None, cwd=None, **env):
        payload = json.dumps({"cwd": str(cwd or self.project), "session_id": session})
        done = subprocess.run([sys.executable, str(hook or self.hook)], input=payload, capture_output=True, text=True,
                              encoding="utf-8", env=self.env(**env))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout else ""

    def broken_memory(self):
        """A Global memory with one broken link, which the hook must report."""
        memory = flat(self.home / ".claude")
        write(memory / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
        return memory

    def configure(self, **values):
        write(self.home / ".claude/memory-lint.json", json.dumps(values))


class HookCase(HookSetup):
    def test_listing_problems_reach_the_session_once(self):
        memory = typed_root_router(self.home / ".claude")
        self.assertEqual(self.context("s1"), "")
        note(memory, "feedback_s")
        note(memory / "reference", "reference_new", kind="reference")
        chapter(memory, "router/extra", "\n")
        text = self.context("s1")
        for part in ("3 issue(s)", "STRAY feedback_s.md", "UNLISTED reference/reference_new.md", "ROUTER-UNLISTED router/extra.md"):
            self.assertIn(part, text)
        self.assertEqual(self.context("s1"), "")
        self.assertIn("STRAY", self.context("s2"))

    def test_local_memory_and_size_line(self):
        local = self.home / ".claude/projects" / encoded(self.project) / "memory"
        write(local / "MEMORY.md", "# L\n" + "#" * 24_100 + "\n")
        self.assertIn("WARN over 24,000B", self.context("s1"))
        write(local / "MEMORY.md", "# L\n" + "#" * 22_100 + "\n")  # soft lines stay out of the session
        self.assertEqual(self.context("s1"), "")

    def test_allow_ip_may_be_one_string(self):
        self.broken_memory()
        for session, value in (("s1", "8.8.8.8"), ("s2", ["8.8.8.8"])):
            with self.subTest(allow_ip=value):
                self.configure(allow_ip=value)
                self.assertIn("BROKEN gone.md", self.context(session))

    def test_bad_config_value_is_a_failed_check(self):
        self.broken_memory()
        cases = (({"allow_ip": ["8.8.8.8", 5]}, "allow_ip must be"), ({"allow_ip": None}, "allow_ip must be"),
                 ({"max_bytes": "lots"}, "max_bytes must be"), ({"max_bytes": None}, "max_bytes must be"),
                 ({"allow_ip": ["not-an-ip"]}, "memory-lint.json: allow_ip entry 1 is not an IP or a CIDR"),
                 ({"allow_ip": ["8.8.8.8", "203."]}, "memory-lint.json: allow_ip entry 2 is not an IP or a CIDR"),
                 ({"allow_ip": "8.8.8.8, 8.8.4.4/33"}, "memory-lint.json: allow_ip entry 2 is not an IP or a CIDR"))
        for values, reason in cases:
            with self.subTest(values=values):
                self.configure(**values)
                text = self.context(f"s{cases.index((values, reason))}")
                self.assertIn("[check failed]", text)
                self.assertIn(reason, text)
                for value in ("not-an-ip", "203.", "8.8.4.4/33"):  # the place of the entry is told, never its value
                    self.assertNotIn(value, text)
        for text, reason in (("[]", "must be an object"), ('{"allow_ip": ["192.0.2.9"],}', "is not valid JSON"), ("", "is not valid JSON")):
            with self.subTest(config=text):
                write(self.home / ".claude/memory-lint.json", text)
                self.assertEqual(self.context(f"broken {text}"), f"memory-lint (SessionStart): [check failed] memory-lint.json: {reason}")
        (self.home / ".claude/memory-lint.json").unlink()  # no file = defaults
        self.assertIn("BROKEN gone.md", self.context("s1"))

    def test_most_urgent_line_is_kept_when_the_notice_is_short(self):
        memory = self.broken_memory()
        note(memory, "feedback_a", body="pass" + "word=abc" + "123xyz\n")
        self.configure(max_bytes=1)
        lines = self.context("s1").splitlines()
        self.assertTrue(lines[1].startswith("SECRET? "), lines)
        self.assertEqual(lines[2:], ["(+1 more)"])

    def test_odd_settings_never_end_the_hook_with_a_traceback(self):
        self.broken_memory()
        config = self.home / ".claude/memory-lint.json"
        for i, text in enumerate(("5", "null", '"8.8.8.8"', '{"max_bytes": 1e999}', '{"allow_ip": {"a": 1}}', "[" * 100_000)):
            with self.subTest(config=text[:30]):
                write(config, text)
                self.assertIn("[check failed]", self.context(f"config {i}"))
        config.unlink()
        config.mkdir()
        self.assertIn("[check failed] memory-lint.json: cannot be read", self.context("folder"))
        config.rmdir()
        for i, entries in enumerate((",,,", "~", "\udcff,/\udcfe", "/x\n/y", "*[(", "x" * 5000, "/" + "y/" * 2000)):
            with self.subTest(entries=entries[:20]):
                self.assertIn("gone.md", self.context(f"env {i}", MEMORY_LINT_SKIP_DIRS=entries))

    def test_undecodable_level1_reaches_the_session(self):
        memory = self.broken_memory()
        with open(memory / "MEMORY.md", "ab") as f:
            f.write(b"\xff\n")
        self.assertIn("BROKEN gone.md", self.context("s1"))

    def test_lint_that_dies_is_a_failed_check(self):
        self.broken_memory()
        fake = self.home / ".claude/scripts/memory-lint.py"
        for body, reason in (("print('### memory')\nraise KeyError('/private/place')\n", "rc=1 KeyError"),
                             ("raise SystemExit(0)\n", "rc=0 -"), ("raise SystemExit(3)\n", "rc=3 -")):
            with self.subTest(reason=reason):
                write(fake, body)
                text = self.context(reason)
                self.assertIn(f"[check failed] {reason}", text)
                self.assertNotIn("/private/place", text)
                self.assertEqual(len(text.splitlines()), 1, text)

    def test_lines_printed_before_the_lint_died_are_kept(self):
        self.broken_memory()
        fake = self.home / ".claude/scripts/memory-lint.py"
        stray = "".join(f"print('  STRAY feedback_{i}.md')\n" for i in range(6))
        write(fake, stray + "print('  LONG MEMORY.md:3 400B')\nprint('  SECRET? memory/a.md:3 token=<len 9>')\nraise KeyError('x')\n")
        lines = self.context("s1").splitlines()
        self.assertIn("[check failed] rc=1 KeyError", lines[0])
        self.assertEqual(lines[1:], ["SECRET? memory/a.md:3 token=<len 9>", *(f"STRAY feedback_{i}.md" for i in range(4)), "(+2 more)"])

    def test_lines_printed_before_a_timeout_are_kept(self):
        self.broken_memory()
        source = HOOK.read_text(encoding="utf-8")
        self.assertEqual(source.count("TIMEOUT = 4 "), 1)
        write(self.hook, source.replace("TIMEOUT = 4 ", "TIMEOUT = 1 "))
        # no flush: the hook runs the lint unbuffered, so these lines must not wait in a pipe buffer
        write(self.home / ".claude/scripts/memory-lint.py",
              "import time\nprint('  IP memory/a.md:3 198.x.x.x\\n  IP memory/b.m', end='')\ntime.sleep(30)\n")
        lines = self.context("s1").splitlines()
        self.assertIn("[check failed] timeout 1s", lines[0])
        self.assertEqual(lines[1:], ["IP memory/a.md:3 198.x.x.x"])  # the line cut in the middle is dropped

    def test_allowed_ip_from_the_config_reaches_the_lint(self):
        memory = flat(self.home / ".claude")
        note(memory, "feedback_a", body=f"The host is {DOC_IP} today\n")
        self.assertIn("IP .claude/memory/feedback_a.md", self.context("s1"))
        self.configure(allow_ip=[DOC_IP])
        self.assertEqual(self.context("s2"), "")

    def test_without_a_session_id_the_problem_is_told_every_time(self):
        self.broken_memory()
        for payload in (json.dumps({"cwd": str(self.project)}), "not json"):
            for _ in range(2):
                with self.subTest(payload=payload[:12]):
                    done = subprocess.run([sys.executable, str(self.hook)], input=payload, capture_output=True, text=True,
                                          encoding="utf-8", env=self.env(), cwd=self.project)
                    self.assertIn("BROKEN gone.md", done.stdout)

    def test_missing_lint_is_a_failed_check_only_with_a_memory(self):
        (self.home / ".claude/scripts/memory-lint.py").unlink()
        self.assertEqual(self.context("s1"), "")
        flat(self.home / ".claude")
        self.assertIn("[check failed] ~/.claude/scripts/memory-lint.py is missing", self.context("s1"))

    def test_same_failure_reaches_the_session_once(self):
        self.broken_memory()
        fake = self.home / ".claude/scripts/memory-lint.py"
        for name, setup in (("died", lambda: write(fake, "raise KeyError('x')\n")), ("missing", fake.unlink),
                            ("config", lambda: (write(fake, ""), self.configure(max_bytes="lots")))):
            with self.subTest(failure=name):
                setup()
                self.assertIn("[check failed]", self.context("s1"))
                self.assertEqual(self.context("s1"), "")
                self.assertIn("[check failed]", self.context("s2"))

    def test_unexpected_error_is_a_failed_check_once(self):
        payload = json.dumps({"cwd": 5, "session_id": "s1"})
        flat(self.home / ".claude")
        outs = [subprocess.run([sys.executable, str(self.hook)], input=payload, capture_output=True, text=True, encoding="utf-8",
                               env=self.env()) for _ in range(2)]
        self.assertEqual([done.returncode for done in outs], [0, 0])
        self.assertIn("[check failed] AttributeError", outs[0].stdout)
        self.assertEqual(outs[1].stdout, "")

    def test_unreadable_file_reaches_the_session(self):
        memory = flat(self.home / ".claude")
        (memory / "feedback_gone.md").symlink_to(memory / "nowhere.md")
        self.assertIn("SKIPPED feedback_gone.md", self.context("s1"))

    def test_urgent_lines_come_before_listing_lines(self):
        memory = typed_root_router(self.home / ".claude")
        for i in range(1, 7):
            note(memory, f"feedback_{i}")
        value = "abc" + "123xyz"
        note(memory / "feedback", "feedback_a", body=f"host {DOC_IP}\npass" + f"word={value}\n" + "ey" + "J" + "a" * 20 + "." + "b" * 12 + "\n")
        write(memory / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n" + "#" * 24_100 + "\n")
        chapter(memory, "router/extra", "\n")
        lines = self.context("s1").splitlines()
        self.assertEqual([re.search(r"SECRET\?|JWT|IP|over 24,000B|BROKEN|$", line).group(0) for line in lines[1:6]],
                         ["SECRET?", "JWT", "IP", "over 24,000B", "BROKEN"], lines)
        self.assertEqual(lines[6], "(+7 more)")
        self.assertNotIn(value, "\n".join(lines))

    def test_skipped_comes_before_stray(self):
        memory = typed_root_router(self.home / ".claude")
        for i in range(1, 7):
            note(memory, f"feedback_{i}")
        (memory / "todo_gone.md").symlink_to(memory / "nowhere.md")
        kinds = [line.split()[0] for line in self.context("s1").splitlines()[1:]]
        self.assertEqual(kinds, ["SKIPPED", "STRAY", "STRAY", "STRAY", "STRAY", "(+2"])

    def test_secret_in_global_comes_before_stray_in_local(self):
        local = self.home / ".claude/projects" / encoded(self.project) / "memory"
        write(local / "MEMORY.md", "# L\n")
        for i in range(1, 7):
            note(local, f"feedback_{i}")
        memory = flat(self.home / ".claude")
        note(memory, "feedback_a", body="pass" + "word=abc" + "123xyz\n")
        lines = self.context("s1").splitlines()
        self.assertIn("7 issue(s)", lines[0])
        self.assertTrue(lines[1].startswith("SECRET? "), lines)
        self.assertTrue(lines[2].startswith("STRAY "), lines)

    def test_listing_lines_keep_their_order(self):
        memory = typed_root_router(self.home / ".claude")
        note(memory, "feedback_s")
        note(memory / "reference", "reference_new", kind="reference")
        chapter(memory, "router/extra", "\n")
        kinds = [line.split()[0] for line in self.context("s1").splitlines()[1:]]
        self.assertEqual(kinds, ["ROUTER-UNLISTED", "UNLISTED", "STRAY"])


class TargetInstallCase(HookSetup):
    """`lapbar install --target <folder>`: script, config and state belong to the folder the hook sits in."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(self.home / ".claude")
        self.target = self.tmp / "my target"
        self.hook = install(self.target)

    def test_problem_in_the_target_memory_is_reported(self):
        write(flat(self.target) / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
        text = self.context("s1")
        self.assertIn("1 issue(s)", text)
        self.assertIn("BROKEN gone.md", text)
        self.assertEqual(self.context("s1"), "")
        self.assertTrue((self.target / "logs/memory-lint-hook.state").is_file())
        self.assertFalse((self.home / ".claude").exists())

    def test_local_memory_of_the_target_is_checked(self):
        write(self.target / "projects" / encoded(self.project) / "memory/MEMORY.md", "# L\n- [n](gone.md)\n")
        self.assertIn("BROKEN gone.md", self.context("s1"))

    def test_memory_in_the_user_home_is_checked_too(self):
        write(flat(self.target) / "MEMORY.md", LEVEL1 + "- [n](gone_target.md)\n")
        write(flat(self.home / ".claude") / "MEMORY.md", LEVEL1 + "- [n](gone_home.md)\n")
        write(self.home / ".claude/projects" / encoded(self.project) / "memory/MEMORY.md", "# L\n- [n](gone_local.md)\n")
        text = self.context("s1")
        for part in ("3 issue(s)", "gone_target.md", "gone_home.md", "gone_local.md"):
            self.assertIn(part, text)

    def test_config_of_the_target_is_used(self):
        note(flat(self.target), "feedback_a", body=f"The host is {DOC_IP} today\n")
        write(self.home / ".claude/memory-lint.json", json.dumps({"allow_ip": [DOC_IP]}))
        self.assertIn("1 issue(s)", self.context("s1"))
        write(self.target / "memory-lint.json", json.dumps({"allow_ip": [DOC_IP]}))
        self.assertEqual(self.context("s2"), "")

    def test_missing_lint_names_its_real_place(self):
        flat(self.target)
        (self.target / "scripts/memory-lint.py").unlink()
        self.assertIn(f"[check failed] {shlex.quote(str(self.target / 'scripts/memory-lint.py'))} is missing", self.context("s1"))

    def test_one_folder_reached_by_two_names_is_checked_once(self):
        install(self.home / ".claude")
        write(flat(self.home / ".claude") / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
        alias = self.tmp / "alias"
        alias.symlink_to(self.home / ".claude", target_is_directory=True)
        self.assertIn("1 issue(s)", self.context("s1", alias / "hooks" / HOOK.name))

    def test_one_folder_reached_by_another_letter_case_is_checked_once(self):
        install(self.home / ".claude")
        write(flat(self.home / ".claude") / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
        other_case = self.home / ".Claude/hooks" / HOOK.name
        if not other_case.exists():
            self.skipTest("the disk tells upper and lower case apart")
        self.assertIn("1 issue(s)", self.context("s1", other_case))

    def test_symlinked_hook_belongs_to_the_folder_of_the_link(self):
        elsewhere = install(self.tmp / "checkout")
        self.hook.unlink()
        self.hook.symlink_to(elsewhere)
        write(flat(self.target) / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
        self.assertIn("BROKEN gone.md", self.context("s1"))
        self.assertFalse((self.tmp / "checkout/logs").exists())


class SameResultByHandCase(HookSetup):
    """The command in the notice, run as printed, finds what the hook found."""

    def by_hand(self, notice):
        command = shlex.split(notice.splitlines()[0].split("Full report = ")[1])
        self.assertEqual(command[0], "python3")
        argv = [str(self.home) + part[1:] if part.startswith("~/") else part for part in command[1:]]
        return self.run_script(*argv)

    def run_script(self, *argv):
        return subprocess.run([sys.executable, *argv], capture_output=True, text=True, encoding="utf-8", env=self.env())

    def test_printed_command_gives_the_same_problems(self):
        configs = (None, {}, {"allow_ip": [DOC_IP]}, {"allow_ip": DNS_IP}, {"allow_ip": []})
        for i, root in enumerate((self.home / ".claude", self.tmp / "my target")):
            hook = install(root)
            memory = flat(root)
            write(memory / "MEMORY.md", LEVEL1 + "- [n](gone.md)\n")
            note(memory, "feedback_a", body=f"{DOC_IP} today\n{DNS_IP} today\n8.8.8.8 today\n")
            for config in configs:
                with self.subTest(root=root.name, config=config):
                    if config is not None:
                        write(root / "memory-lint.json", json.dumps(config))
                    notice = self.context(f"{i} {config}", hook)
                    done = self.by_hand(notice)
                    count = re.search(r"(\d+) issue\(s\)", notice).group(1)
                    self.assertIn(f"=== result: {count} issue(s)", done.stdout)
                    for line in [text for text in notice.splitlines()[1:] if not text.startswith("(+")]:
                        self.assertIn(f"  {line}\n", done.stdout)

    def test_default_allow_list_is_the_same(self):
        note(flat(self.home / ".claude"), "feedback_a", body=f"{DNS_IP} today\n8.8.8.8 today\n")
        self.assertEqual(self.context("s1"), "")
        done = self.run_script(str(self.home / ".claude/scripts/memory-lint.py"), str(self.home / ".claude/memory"))
        self.assertIn("=== result: links, IP, secrets: 0 ===", done.stdout)

    def test_allow_ip_option_wins_over_the_config(self):
        memory = flat(self.home / ".claude")
        note(memory, "feedback_a", body=f"{DOC_IP} today\n")
        self.configure(allow_ip=[DOC_IP])
        lint = str(self.home / ".claude/scripts/memory-lint.py")
        self.assertEqual(self.run_script(lint, str(memory)).returncode, 0)
        self.assertEqual(self.run_script(lint, str(memory), "--allow-ip", "8.8.8.8").returncode, 1)
        write(self.home / ".claude/memory-lint.json", "{")  # not read at all when the option is given
        self.assertEqual(self.run_script(lint, str(memory), "--allow-ip", DOC_IP).returncode, 0)

    def test_broken_config_fails_by_hand_for_the_same_reason(self):
        memory = self.broken_memory()
        for text, reason in (("[]", "must be an object"), ("{", "is not valid JSON"), ('{"allow_ip": 5}', "allow_ip must be a string or a list of strings"),
                             ('{"allow_ip": ["8.8.8.8", "203."]}', "allow_ip entry 2 is not an IP or a CIDR"),
                             ('{"allow_ip": "8.8.4.4/33"}', "allow_ip entry 1 is not an IP or a CIDR"),
                             ('{"allow_ip": ["", " ", "203."]}', "allow_ip entry 3 is not an IP or a CIDR"),  # the place in the list as written
                             ('{"allow_ip": ["8.8.8.8,8.8.4.4", "203."]}', "allow_ip entry 3 is not an IP or a CIDR")):  # counted after the split at commas
            with self.subTest(config=text):
                write(self.home / ".claude/memory-lint.json", text)
                self.assertIn(f"[check failed] memory-lint.json: {reason}", self.context(text))
                done = self.run_script(str(self.home / ".claude/scripts/memory-lint.py"), str(memory))
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn(f"memory-lint.json: {reason}", done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                for value in ("203.", "8.8.4.4/33"):
                    self.assertNotIn(value, done.stderr)

    def test_allow_ip_option_that_is_no_ip_fails_with_the_reason(self):
        memory = self.broken_memory()
        lint = str(self.home / ".claude/scripts/memory-lint.py")
        write(self.home / ".claude/memory-lint.json", "{")  # the option wins: the file is not what failed
        for value, nth in (("203.", 1), ("8.8.8.8,not-an-ip", 2), ("8.8.8.8, ,10.0.0.0/40", 3), (",203.", 2)):  # a blank entry keeps its place
            with self.subTest(value=value):
                done = self.run_script(lint, str(memory), "--allow-ip", value)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertEqual(done.stderr, f"memory-lint: [check failed] --allow-ip: allow_ip entry {nth} is not an IP or a CIDR\n")
        done = self.run_script(lint, str(memory), "--allow-ip", " 8.8.8.8 , 192.0.2.0/24 ,")
        self.assertEqual(done.returncode, 1, "a list that can be read still runs the lint (the broken link is a hard problem)")
        self.assertIn("=== result: ", done.stdout)


class SkipDirsCase(HookSetup):
    """MEMORY_LINT_SKIP_DIRS: whole path components, never a piece of a name."""

    def is_skipped(self, entries, cwd):
        """True when the broken link in the Local memory of cwd stays unreported. The folder of cwd itself need not exist."""
        write(self.home / ".claude/projects" / encoded(cwd) / "memory/MEMORY.md", "# L\n- [n](gone.md)\n")
        return "BROKEN gone.md" not in self.context(f"{entries} {cwd}", cwd=cwd, MEMORY_LINT_SKIP_DIRS=entries)

    def check_all(self, cases, expected):
        for entries, cwd in cases:
            with self.subTest(entries=entries, cwd=str(cwd)):
                self.assertEqual(self.is_skipped(entries, cwd), expected)

    def test_a_piece_of_a_name_does_not_match(self):
        self.check_all((("/tmp", "/data/alice/tmp_repo"), ("/tmp", "/data/alice/x/tmp/y"), ("/x/repo", "/x/repo-2"),
                        (".keep-out", "/w/.keep-out-2/p"), ("/.keep-out", "/w/.keep-out-2/p"),
                        ("work/notes", "/w/homework/notes/p")), False)

    def test_folder_and_everything_below_it_match(self):
        self.check_all((("/x/repo", "/x/repo"), ("/x/repo/", "/x/repo/sub"), ("~/scratch", self.home / "scratch/p"),
                        ("/other, /path", "/path/p"), ("/tmp", "/tmp/p"), ("/tmp", os.path.realpath("/tmp") + "/p")), True)
        self.check_all((("/x/repo", "/x"), ("~/scratch", self.home / "scratch-2")), False)

    def test_folder_name_matches_anywhere(self):
        self.check_all(((".keep-out", "/w/.keep-out/p"), ("node_modules", "/w/a/node_modules"), ("work/notes", "/w/work/notes/p")), True)

    def test_old_fragment_with_a_leading_slash_still_matches_anywhere(self):
        # "/name" was matched as text, so it meant "a folder of that name, wherever it is"
        self.check_all((("/.keep-out", "/w/.keep-out/p"), ("/.keep-out/", "/w/.keep-out"),
                        ("/w2/.keep-out", "/data/w2/.keep-out/p")), True)

    def test_symlink_matches_by_either_name(self):
        real = self.tmp / "real/kept"
        real.mkdir(parents=True)
        (self.tmp / "link").symlink_to(self.tmp / "real", target_is_directory=True)
        self.check_all(((str(self.tmp / "link"), real), (str(self.tmp / "real"), self.tmp / "link/kept"), ("link", self.tmp / "link/kept")), True)

    def test_link_under_a_skipped_folder_is_skipped_wherever_it_points(self):
        kept, elsewhere = self.tmp / "kept", self.tmp / "elsewhere/p"
        for folder in (kept, elsewhere):
            folder.mkdir(parents=True)
        (kept / "link").symlink_to(elsewhere, target_is_directory=True)
        (self.tmp / "alias").symlink_to(kept, target_is_directory=True)
        self.check_all(((str(kept), kept / "link"), (str(kept), kept / "link/sub"), (str(self.tmp / "alias"), self.tmp / "alias/link"),
                        (str(self.tmp / "alias"), kept), (str(kept), self.tmp / "alias")), True)
        self.check_all(((str(kept), elsewhere), (str(kept / "link"), kept)), False)

    def test_empty_and_odd_entries_are_ignored(self):
        self.check_all((("", "/x/repo"), (" , ,", "/x/repo"), (".", "/x/repo"), ("~nobody-here/x", "/x/repo"), ("\udcff\udcfe", "/x/repo")), False)


if __name__ == "__main__":
    unittest.main()
