"""Unit tests for ci_policy.py. Run from semgrep/ci: python3 -m unittest -v

The end-to-end test needs semgrep on PATH (it is in the semgrep image) and
skips otherwise.
"""

import contextlib
import datetime
import io
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from unittest import mock

import ci_policy

TODAY = datetime.date(2027, 1, 4)


def setUpModule():
    # CI runs these tests inside a GitHub Actions job. Its GITHUB_* env would
    # change what the check logs and send summaries to the real job summary.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    patcher = mock.patch.dict(os.environ, env, clear=True)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
RULES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rules")


def finding(rule="frozen-installs.npx", path=".github/workflows/a.yml", line=1, text="npx", sev="HIGH"):
    return {
        "check_id": "ci-policy.semgrep.rules." + rule,
        "path": path,
        "start": {"line": line},
        "end": {"line": line},
        "extra": {"severity": sev, "metadata": {"pack": rule.split(".")[0]}, "message": "m"},
        "_text": text,
    }


class ShortIdTest(unittest.TestCase):
    def test_strips_config_path_prefix(self):
        r = finding()
        r["check_id"] = "security-github-actions.semgrep.rules.frozen-installs.npx-local-bin"
        self.assertEqual(ci_policy.short_id(r), "frozen-installs.npx-local-bin")

    def test_without_pack_keeps_check_id(self):
        r = finding()
        r["extra"]["metadata"] = {}
        self.assertEqual(ci_policy.short_id(r), r["check_id"])


class NewFindingsTest(unittest.TestCase):
    def test_legacy_finding_moved_is_not_new(self):
        base = [finding(line=3, text="npm install")]
        head = [finding(line=10, text="npm install")]
        self.assertEqual(ci_policy.new_findings(head, base), [])

    def test_reindented_or_continued_is_not_new(self):
        base = [finding(text="npm \\\n    install")]
        head = [finding(text="npm install")]
        self.assertEqual(ci_policy.new_findings(head, base), [])

    def test_second_copy_is_new_and_reports_the_added_line(self):
        base = [finding(line=3, text="npm install")]
        head = [finding(line=3, text="npm install"), finding(line=8, text="npm install")]
        new = ci_policy.new_findings(head, base)
        self.assertEqual([r["start"]["line"] for r in new], [8])

    def test_changed_command_is_new(self):
        base = [dict(finding(text="npm install"), _cmd="npm install")]
        head = [dict(finding(text="npm install"), _cmd="npm install left-pad")]
        self.assertEqual(len(ci_policy.new_findings(head, base)), 1)

    def test_other_rule_or_path_is_new(self):
        base = [finding(text="npx")]
        head = [finding(text="npx", path=".github/workflows/b.yml"), finding(rule="frozen-installs.npx-local-bin")]
        self.assertEqual(len(ci_policy.new_findings(head, base)), 2)


class WaiverValidationTest(unittest.TestCase):
    def good(self, **kw):
        w = dict(
            rule="frozen-installs.npx",
            path=".github/workflows/a.yml",
            reason="Vercel CLI has to match the deploy API version.",
            owner="@grafana/some-team",
            expires="2027-03-01",
        )
        w.update(kw)
        return w

    def test_valid(self):
        valid, problems = ci_policy.validate_waivers({"waivers": [self.good()]}, TODAY)
        self.assertEqual(problems, [])
        self.assertEqual(valid[0]["expires"], datetime.date(2027, 3, 1))

    def test_yaml_date_object(self):
        valid, _ = ci_policy.validate_waivers({"waivers": [self.good(expires=datetime.date(2027, 2, 1))]}, TODAY)
        self.assertEqual(len(valid), 1)

    def test_rejections(self):
        cases = {
            "expired": self.good(expires="2027-01-03"),
            "too far": self.good(expires="2027-04-05"),
            "not a date": self.good(expires="soon"),
            "short id": self.good(rule="npx"),
            "no reason": self.good(reason=""),
            "short reason": self.good(reason="because"),
            "no owner": self.good(owner=None),
            "misspelled match": self.good(macth="npx vercel"),
        }
        for name, w in cases.items():
            with self.subTest(name):
                valid, problems = ci_policy.validate_waivers({"waivers": [w]}, TODAY)
                self.assertEqual(valid, [])
                self.assertEqual(len(problems), 1)

    def test_ninety_days_is_allowed(self):
        w = self.good(expires=(TODAY + datetime.timedelta(days=90)).isoformat())
        valid, _ = ci_policy.validate_waivers({"waivers": [w]}, TODAY)
        self.assertEqual(len(valid), 1)

    def test_bad_shapes(self):
        self.assertEqual(ci_policy.validate_waivers({}, TODAY), ([], []))
        self.assertEqual(len(ci_policy.validate_waivers({"waivers": "x"}, TODAY)[1]), 1)
        self.assertEqual(len(ci_policy.validate_waivers({"other": 1}, TODAY)[1]), 1)
        self.assertEqual(len(ci_policy.validate_waivers({"waivers": ["x"]}, TODAY)[1]), 1)


class WaiverMatchTest(unittest.TestCase):
    def w(self, **kw):
        w = dict(rule="frozen-installs.npx", path=".github/workflows/a.yml")
        w.update(kw)
        return w

    def test_rule_and_path(self):
        self.assertIsNotNone(ci_policy.waiver_for(finding(), [self.w()]))
        self.assertIsNone(ci_policy.waiver_for(finding(rule="frozen-installs.npx-local-bin"), [self.w()]))
        self.assertIsNone(ci_policy.waiver_for(finding(path="action.yml"), [self.w()]))

    def test_match_checks_the_line(self):
        r = finding(text="npx")
        r["_line"] = "  url=$(npx vercel@latest deploy)"
        self.assertIsNotNone(ci_policy.waiver_for(r, [self.w(match="npx vercel@latest")]))
        self.assertIsNone(ci_policy.waiver_for(r, [self.w(match="npx netlify")]))


class AnnotationTest(unittest.TestCase):
    def test_levels_and_escaping(self):
        r = finding(path=".github/workflows/a,b.yml", sev="HIGH")
        r["extra"]["message"] = "line one\nline two 100%"
        a = ci_policy.annotation(r)
        self.assertTrue(a.startswith("::error file=.github/workflows/a%2Cb.yml,line=1,"))
        self.assertIn("line one line two 100%25", a)
        self.assertTrue(ci_policy.annotation(finding(sev="MEDIUM")).startswith("::warning "))


class DocsTest(unittest.TestCase):
    """Every rule's doc_url must point at a heading in docs/ci-policy/."""

    DOCS_BASE = "https://github.com/grafana/security-github-actions/blob/main/"
    REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")

    def test_doc_urls_resolve(self):
        try:
            from ruamel.yaml import YAML
        except ImportError:
            self.skipTest("ruamel.yaml not installed")
        headings = {}
        for name in sorted(os.listdir(RULES)):
            if not name.endswith(".yaml"):
                continue
            with open(os.path.join(RULES, name)) as f:
                rules = YAML(typ="safe").load(f)["rules"]
            for rule in rules:
                with self.subTest(rule["id"]):
                    url = rule.get("metadata", {}).get("doc_url", "")
                    self.assertTrue(url.startswith(self.DOCS_BASE), url)
                    path, _, anchor = url[len(self.DOCS_BASE) :].partition("#")
                    if path not in headings:
                        with open(os.path.join(self.REPO, path)) as f:
                            headings[path] = {
                                line.lstrip("#").strip().lower()
                                for line in f
                                if line.startswith("#")
                            }
                    self.assertIn(anchor, headings[path], f"no heading for #{anchor} in {path}")
                    self.assertEqual(anchor, rule["id"].split(".", 1)[1])
                    with open(os.path.join(self.REPO, path)) as f:
                        self.assertIn(f"| [{anchor}](#{anchor}) | {rule['severity']} |", f.read(), "missing or wrong in the rule table")


class LogEventTest(unittest.TestCase):
    def capture(self, env):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False), contextlib.redirect_stdout(out):
            for k in ("GITHUB_ACTOR", "GITHUB_EVENT_NAME"):
                if k not in env:
                    os.environ.pop(k, None)
            ci_policy.pr_number.cache_clear()
            ci_policy.log_event("finding", rule="frozen-installs.npx")
            ci_policy.pr_number.cache_clear()
        line = out.getvalue().strip()
        self.assertTrue(line.startswith("ci-policy "))
        return json.loads(line[len("ci-policy ") :])

    def test_includes_actor_and_event_when_set(self):
        rec = self.capture({"GITHUB_ACTOR": "renovate[bot]", "GITHUB_EVENT_NAME": "pull_request"})
        self.assertEqual(rec["gh_actor"], "renovate[bot]")
        self.assertEqual(rec["gh_event"], "pull_request")
        self.assertEqual(rec["event"], "finding")

    def test_context_fields_are_null_outside_actions(self):
        # Always present, so a query filtering on them never drops events.
        rec = self.capture({})
        for field in ("gh_actor", "gh_event", "repo", "pr", "sha", "run_id", "run_attempt", "policy_sha"):
            self.assertIn(field, rec)
            self.assertIsNone(rec[field])
        self.assertEqual(rec["schema"], ci_policy.LOG_SCHEMA)

    def test_pr_number_and_run_ids(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"pull_request": {"number": 42}}, f)
        self.addCleanup(os.remove, f.name)
        rec = self.capture({"GITHUB_EVENT_PATH": f.name, "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_REPOSITORY": "o/r"})
        self.assertEqual((rec["pr"], rec["run_id"], rec["run_attempt"], rec["repo"]), (42, 123, 2, "o/r"))

    def test_policy_sha(self):
        self.assertEqual(self.capture({"CI_POLICY_SHA": "abc123"})["policy_sha"], "abc123")

    def test_bad_event_file_gives_no_pr(self):
        for body in ("not json", "[1, 2]", '{"pull_request": {"number": "42"}}'):
            with self.subTest(body=body):
                with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                    f.write(body)
                self.addCleanup(os.remove, f.name)
                self.assertIsNone(self.capture({"GITHUB_EVENT_PATH": f.name})["pr"])


class MarkdownTest(unittest.TestCase):
    def test_path_cannot_add_a_link_or_break_the_table(self):
        md = ci_policy.md_code(".github/workflows/x` [Fix](http://evil.example) `.yml|x\n## Passed")
        self.assertEqual(md.count("`"), 2)
        self.assertNotIn("\n", md)
        self.assertIn("\\|", md)

    def test_text_cannot_add_markup(self):
        self.assertEqual(ci_policy.md_text("[a](b) *c*\n# d"), "\\[a\\](b) \\*c\\* \\# d")


class CappedTest(unittest.TestCase):
    def test_under_the_limit_is_unchanged(self):
        self.assertEqual(ci_policy.capped(["a", "b"], "error", 9, "finding"), ["a", "b"])

    def test_over_the_limit_ends_with_a_note(self):
        out = ci_policy.capped([f"c{i}" for i in range(12)], "error", 9, "finding")
        self.assertEqual(len(out), 9)
        self.assertEqual(out[:8], [f"c{i}" for i in range(8)])
        self.assertTrue(out[8].startswith("::error title=CI policy%3A more findings::More findings not annotated here: 4."))

    def test_exactly_at_the_limit_is_unchanged(self):
        self.assertEqual(len(ci_policy.capped(list("abcdefghi"), "error", 9, "finding")), 9)
        self.assertNotIn("more", "".join(ci_policy.capped(list("abcdefghi"), "error", 9, "finding")))


class FailOpenTest(unittest.TestCase):
    def test_check_error_warns_and_passes(self):
        out = io.StringIO()
        with mock.patch.object(ci_policy, "main", side_effect=RuntimeError("semgrep exited 2")), contextlib.redirect_stdout(out):
            self.assertEqual(ci_policy.run([]), 0)
        self.assertIn("::warning title=CI policy couldn't run::This change wasn't checked.", out.getvalue())
        self.assertIn("Error: RuntimeError: semgrep exited 2", out.getvalue())
        self.assertIn('"event": "error"', out.getvalue())
        # Without GITHUB_STEP_SUMMARY the summary goes to stdout.
        self.assertIn("The check couldn't run, so this change wasn't checked.", out.getvalue())

    def test_findings_still_block(self):
        with mock.patch.object(ci_policy, "main", return_value=1):
            self.assertEqual(ci_policy.run([]), 1)


class EnvFlagTest(unittest.TestCase):
    WF = """\
        env:
          UV_LOCKED: 1
        jobs:
          a:
            steps:
              - run: uv sync
          b:
            env:
              UV_LOCKED: "0"
            steps:
              - run: uv sync
              - env:
                  UV_LOCKED: true
                run: |
                  uv sync
          c:
            steps:
            - name: same-indent sequence
              env: {UV_LOCKED: 1}
              run: uv sync
        """

    def setUp(self):
        try:
            import ruamel.yaml  # noqa: F401
        except ImportError:
            self.skipTest("ruamel.yaml not installed")

    def check(self, body, line, flags=("UV_LOCKED",), action=False):
        text = textwrap.dedent(body)
        self.assertIn("uv sync", text.splitlines()[line - 1])
        return ci_policy.flag_set_for_step(ci_policy.load_yaml(text), text, line - 1, list(flags), action)

    def test_scopes_and_nearest_wins(self):
        self.assertEqual(self.check(self.WF, 6), "UV_LOCKED")  # workflow env
        self.assertIsNone(self.check(self.WF, 11))  # job env "0" overrides it
        self.assertEqual(self.check(self.WF, 15), "UV_LOCKED")  # step env, block scalar
        self.assertEqual(self.check(self.WF, 20), "UV_LOCKED")  # flow style

    def test_values(self):
        for value, ok in [("1", True), ("'true'", True), ("True", True), ("yes", False),
                          ("${{ vars.LOCKED }}", False), ("", False)]:
            with self.subTest(value):
                body = f"jobs:\n  a:\n    env:\n      UV_LOCKED: {value}\n    steps:\n      - run: uv sync\n"
                self.assertEqual(self.check(body, 6) == "UV_LOCKED", ok)

    def test_other_job_and_container_env_do_not_apply(self):
        body = """\
            jobs:
              a:
                env:
                  UV_LOCKED: 1
                steps:
                  - run: echo
              b:
                container:
                  image: x
                  env:
                    UV_LOCKED: 1
                steps:
                  - run: uv sync
            """
        self.assertIsNone(self.check(body, 13))

    def test_script_text_is_not_yaml(self):
        body = """\
            jobs:
              a:
                steps:
                  - run: |
                      env:
                        UV_LOCKED: 1
                      if true; then
                        uv sync
                      fi
            """
        self.assertIsNone(self.check(body, 8))

    def test_shell_override_disables_it(self):
        for cmd in ("export UV_LOCKED=0", "unset UV_LOCKED", 'echo "UV_LOCKED=0" >> "$GITHUB_ENV"'):
            with self.subTest(cmd):
                body = f"env:\n  UV_LOCKED: 1\njobs:\n  a:\n    steps:\n      - run: {cmd}\n      - run: uv sync\n"
                self.assertIsNone(self.check(body, 7))

    def test_action_root_env_is_ignored_but_step_env_counts(self):
        body = """\
            env:
              UV_LOCKED: 1
            runs:
              using: composite
              steps:
                - run: uv sync
                  shell: bash
                - env:
                    UV_FROZEN: 1
                  run: uv sync
                  shell: bash
            """
        self.assertIsNone(self.check(body, 6, action=True))
        self.assertEqual(self.check(body, 10, ("UV_LOCKED", "UV_FROZEN"), action=True), "UV_FROZEN")

    def test_merge_key_stops_the_lookup(self):
        body = """\
            x: &d
              UV_LOCKED: 1
            jobs:
              a:
                env:
                  <<: *d
                steps:
                  - run: uv sync
            """
        self.assertIsNone(self.check(body, 8))

    def test_merge_key_in_a_job_keeps_the_finding_without_crashing(self):
        body = """\
            x: &d
              runs-on: ubuntu-latest
              env:
                UV_LOCKED: 1
            jobs:
              a:
                <<: *d
                steps:
                  - run: uv sync
            """
        self.assertIsNone(self.check(body, 9))

    def test_internal_error_keeps_the_finding(self):
        r = {"path": "a.yml", "start": {"line": 1}, "extra": {"metadata": {"env_flags": ["UV_LOCKED"]}}}
        with mock.patch.object(ci_policy, "flag_set_for_step", side_effect=KeyError("boom")):
            self.assertIsNone(ci_policy.covering_env_var("/nonexistent", r, {}))

    def test_alias_is_resolved(self):
        body = """\
            x: &d
              UV_LOCKED: 1
            jobs:
              a:
                env: *d
                steps:
                  - run: uv sync
            """
        self.assertEqual(self.check(body, 7), "UV_LOCKED")

    def test_flow_steps_on_one_line_are_ambiguous(self):
        body = "jobs:\n  a:\n    steps: [{run: uv sync}, {env: {UV_LOCKED: 1}, run: echo}]\n"
        self.assertIsNone(self.check(body, 3))

    def test_keys_after_steps_are_not_the_last_step(self):
        body = """\
            jobs:
              a:
                steps:
                  - env:
                      UV_LOCKED: 1
                    run: echo
                outputs:
                  x: uv sync
            """
        self.assertIsNone(self.check(body, 8))

    def test_unparseable_file_keeps_the_finding(self):
        r = {"path": "a.yml", "start": {"line": 1}, "extra": {"metadata": {"env_flags": ["UV_LOCKED"]}}}
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "a.yml"), "w") as f:
            f.write("env: {UV_LOCKED: 1\njobs: [\n")
        self.assertIsNone(ci_policy.covering_env_var(d, r, {}))

    def test_unknown_shape_keeps_the_finding(self):
        self.assertIsNone(self.check("on: push\nsteps:\n  - run: uv sync\n", 3))


@unittest.skipUnless(shutil.which("semgrep") and shutil.which("git"), "needs semgrep and git")
class EndToEndTest(unittest.TestCase):
    """Real semgrep, real rules, two throwaway checkouts."""

    def repo(self, files):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for rel, body in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(textwrap.dedent(body))
        subprocess.run(["git", "init", "-q", d], check=True)
        return d

    def run_policy(self, head, base):
        return ci_policy.main(["--config", RULES, "--head", head, "--base", base, "--today", TODAY.isoformat()])

    WF = """\
        jobs:
          a:
            steps:
              - run: npm ci
        """

    def test_legacy_passes_new_blocks_waiver_allows(self):
        legacy = self.WF.replace("npm ci", "npm install")
        base = self.repo({".github/workflows/a.yml": legacy})
        # Legacy finding only: passes.
        head = self.repo({".github/workflows/a.yml": legacy})
        self.assertEqual(self.run_policy(head, base), 0)
        # New HIGH finding: blocks.
        head = self.repo({".github/workflows/a.yml": legacy + "      - run: npx cowsay@latest\n"})
        self.assertEqual(self.run_policy(head, base), 1)
        # New MEDIUM finding only: warns, passes.
        head = self.repo({".github/workflows/a.yml": legacy + "      - run: npx tsc\n"})
        self.assertEqual(self.run_policy(head, base), 0)
        # Waiver on base covers the new HIGH finding.
        waivers = """\
            waivers:
              - rule: frozen-installs.npx
                path: .github/workflows/a.yml
                match: cowsay@latest
                reason: Demo of a waived run-time fetch (npx cowsay@latest).
                owner: "@grafana/some-team"
                expires: 2027-02-01
            """
        base = self.repo({".github/workflows/a.yml": legacy, ".github/ci-policy-waivers.yaml": waivers})
        head = self.repo({".github/workflows/a.yml": legacy + "      - run: npx cowsay@latest\n"})
        self.assertEqual(self.run_policy(head, base), 0)

    def test_unreadable_waiver_file_applies_no_waivers(self):
        # Duplicate keys make ruamel raise. That must not reach run(), which
        # passes on errors.
        waivers = """\
            waivers:
              - rule: frozen-installs.npx
                rule: frozen-installs.npx
                path: .github/workflows/a.yml
                reason: Duplicate key makes the whole file unreadable.
                owner: "@grafana/some-team"
                expires: 2027-02-01
            """
        base = self.repo({".github/workflows/a.yml": self.WF, ".github/ci-policy-waivers.yaml": waivers})
        head = self.repo({".github/workflows/a.yml": self.WF + "      - run: npx cowsay@latest\n"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ci_policy.run(["--config", RULES, "--head", head, "--base", base, "--today", TODAY.isoformat()])
        self.assertEqual(code, 1)
        self.assertIn("::warning file=.github/ci-policy-waivers.yaml,line=3,title=CI policy waiver ignored::can't read the file at line 3", out.getvalue())

    def test_many_findings_stay_under_the_annotation_limit(self):
        steps = "".join(f"      - run: npm install pkg-{i}\n" for i in range(12))
        base = self.repo({".github/workflows/a.yml": self.WF})
        head = self.repo({".github/workflows/a.yml": self.WF + steps})
        out = io.StringIO()
        env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7"}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            self.assertEqual(ci_policy.main(["--config", RULES, "--head", head, "--base", base, "--today", TODAY.isoformat(), "--docs-url", "https://d"]), 1)
        log = out.getvalue()
        errors = [line for line in log.splitlines() if line.startswith("::error ")]
        self.assertEqual(len(errors), ci_policy.ANNOTATION_LIMIT)
        self.assertIn("More findings not annotated here: 4.", errors[-2])
        self.assertIn("New blocking findings: 12.", errors[-1])
        self.assertIn("https://github.com/o/r/actions/runs/7", errors[-1])
        # The summary still lists every finding, and says how to waive.
        self.assertEqual(log.count("| `frozen-installs.npm-install` |"), 12)
        self.assertIn("waivers are read from the target branch", log)

    def test_reporting_error_does_not_turn_a_block_into_a_pass(self):
        base = self.repo({".github/workflows/a.yml": self.WF})
        head = self.repo({".github/workflows/a.yml": self.WF + "      - run: npx cowsay@latest\n"})
        out = io.StringIO()
        with mock.patch.object(ci_policy, "write_summary", side_effect=OSError("disk full")), contextlib.redirect_stdout(out):
            self.assertEqual(ci_policy.run(["--config", RULES, "--head", head, "--base", base, "--today", TODAY.isoformat()]), 1)
        self.assertIn("title=CI policy report incomplete::OSError: disk full", out.getvalue())

    def test_annotation_limit_boundaries(self):
        base = self.repo({".github/workflows/a.yml": self.WF})

        def errors_for(blocking, medium=0):
            steps = "".join(f"      - run: npm install pkg-{i}\n" for i in range(blocking))
            steps += "".join(f"      - run: npx tool{i}\n" for i in range(medium))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.run_policy(self.repo({".github/workflows/a.yml": self.WF + steps}), base)
            lines = out.getvalue().splitlines()
            return [l for l in lines if l.startswith("::error ")], [l for l in lines if l.startswith("::warning ")]

        # 9 findings and the verdict fit; 10 need the note.
        errs, _ = errors_for(9)
        self.assertEqual(len(errs), 10)
        self.assertFalse(any("more findings" in e for e in errs))
        errs, _ = errors_for(10)
        self.assertEqual(len(errs), 10)
        self.assertIn("More findings not annotated here: 2.", errs[-2])
        # Warnings have their own limit.
        _, warns = errors_for(0, medium=12)
        self.assertEqual(len(warns), 10)
        self.assertIn("More warnings not annotated here: 3.", warns[-1])

    def test_editing_the_flagged_command_counts_but_other_commands_do_not(self):
        legacy = self.WF.replace("npm ci", "npm install && echo one")
        base = self.repo({".github/workflows/a.yml": legacy})
        # Adding a package to the legacy command makes it new.
        head = self.repo({".github/workflows/a.yml": legacy.replace("npm install", "npm install left-pad")})
        self.assertEqual(self.run_policy(head, base), 1)
        # Editing a different command on the same line doesn't.
        head = self.repo({".github/workflows/a.yml": legacy.replace("echo one", "echo two")})
        self.assertEqual(self.run_policy(head, base), 0)
        # Nor does a trailing comment on the flagged command.
        base = self.repo({".github/workflows/a.yml": self.WF.replace("npm ci", "npm install")})
        head = self.repo({".github/workflows/a.yml": self.WF.replace("npm ci", "npm install  # TODO npm ci")})
        self.assertEqual(self.run_policy(head, base), 0)

    def test_waiver_added_in_same_change_does_not_count(self):
        waivers = """\
            waivers:
              - rule: frozen-installs.npx
                path: .github/workflows/a.yml
                reason: Added together with the violation, so it must not apply.
                owner: "@grafana/some-team"
                expires: 2027-02-01
            """
        base = self.repo({".github/workflows/a.yml": self.WF})
        head = self.repo(
            {
                ".github/workflows/a.yml": self.WF + "      - run: npx cowsay@latest\n",
                ".github/ci-policy-waivers.yaml": waivers,
            }
        )
        self.assertEqual(self.run_policy(head, base), 1)

    def test_nosemgrep_and_semgrepignore_do_not_hide_findings(self):
        base = self.repo({".github/workflows/a.yml": self.WF})
        head = self.repo(
            {
                ".github/workflows/a.yml": self.WF + "      - run: npx cowsay@latest # nosemgrep\n",
                ".semgrepignore": ".github/\n",
            }
        )
        self.assertEqual(self.run_policy(head, base), 1)

    def test_composite_action_in_tests_dir_is_scanned(self):
        action = """\
            runs:
              using: composite
              steps:
                - shell: bash
                  run: npx cowsay@latest
            """
        base = self.repo({"README.md": "x\n"})
        head = self.repo({"tests/fixtures/action.yml": action})
        self.assertEqual(self.run_policy(head, base), 1)

    def test_env_setting_covers_a_finding_until_it_is_removed(self):
        covered = """\
            jobs:
              a:
                env:
                  UV_LOCKED: 1
                steps:
                  - run: uv sync
            """
        bare = self.WF.replace("npm ci", "uv sync")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_policy(self.repo({".github/workflows/a.yml": covered}),
                                             self.repo({".github/workflows/a.yml": self.WF})), 0)
        self.assertIn('"event": "env"', out.getvalue())
        # Removing the setting turns the covered finding into a new one.
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_policy(self.repo({".github/workflows/a.yml": bare}),
                                             self.repo({".github/workflows/a.yml": covered})), 1)

    def test_pip_and_uv_read_their_own_hash_setting(self):
        def wf(var, cmd):
            return f"""\
                jobs:
                  a:
                    env:
                      {var}: 1
                    steps:
                      - run: {cmd}
                """
        base = self.repo({".github/workflows/a.yml": self.WF})
        cases = [
            ("PIP_REQUIRE_HASHES", "pip install -r r.txt", 0),
            ("UV_REQUIRE_HASHES", "uv pip install -r r.txt", 0),
            ("UV_REQUIRE_HASHES", "uv pip sync r.txt", 0),
            # uv ignores PIP_REQUIRE_HASHES, and pip ignores UV_REQUIRE_HASHES.
            ("PIP_REQUIRE_HASHES", "uv pip install -r r.txt", 1),
            ("UV_REQUIRE_HASHES", "pip install -r r.txt", 1),
        ]
        with contextlib.redirect_stdout(io.StringIO()):
            for var, cmd, want in cases:
                with self.subTest(var=var, cmd=cmd):
                    self.assertEqual(self.run_policy(self.repo({".github/workflows/a.yml": wf(var, cmd)}), base), want)

    def test_invalid_utf8_file_is_reported(self):
        head = self.repo({".github/workflows/a.yml": self.WF})
        with open(os.path.join(head, ".github/workflows/b.yml"), "wb") as f:
            f.write(b"jobs:\n  a:\n    steps:\n      - run: npx cowsay@latest  # \xff\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            # The skipped file's finding is invisible, so the check passes.
            self.assertEqual(self.run_policy(head, self.repo({".github/workflows/a.yml": self.WF})), 0)
        self.assertIn("::warning file=.github/workflows/b.yml,title=CI policy can't check this file::The file is not valid UTF-8", out.getvalue())
        self.assertIn("### Not fully checked", out.getvalue())

    def test_symlink_and_oversized_files_are_reported_not_read(self):
        head = self.repo({".github/workflows/a.yml": self.WF + "      - run: npx cowsay@latest\n"})
        os.symlink("/dev/zero", os.path.join(head, ".github/workflows/z.yml"))
        with open(os.path.join(head, ".github/workflows/big.yml"), "w") as f:
            f.write("#" * (ci_policy.MAX_TARGET_BYTES + 1))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            # Still blocks on the real finding: reading /dev/zero would have
            # crashed the check, and run() passes on errors.
            code = ci_policy.run(["--config", RULES, "--head", head, "--base", self.repo({".github/workflows/a.yml": self.WF}), "--today", TODAY.isoformat()])
        self.assertEqual(code, 1)
        self.assertIn("z.yml,title=CI policy can't check this file::The file is a symlink", out.getvalue())
        self.assertIn("big.yml,title=CI policy can't check this file::The file is larger than", out.getvalue())

    def test_crafted_path_cannot_add_a_link_to_the_summary(self):
        name = ".github/workflows/x` [Fix](http://evil.example) `.yml"
        head = self.repo({name: self.WF + "      - run: npx cowsay@latest\n"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run_policy(head, self.repo({".github/workflows/a.yml": self.WF}))
        table = [l for l in out.getvalue().splitlines() if l.startswith("| `frozen-installs.npx`")]
        self.assertEqual(len(table), 1)
        self.assertEqual(table[0].count("`"), 4)

    def test_no_targets(self):
        empty = self.repo({"README.md": "x\n"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_policy(empty, empty), 0)
        events = [json.loads(l[len("ci-policy ") :]) for l in out.getvalue().splitlines() if l.startswith("ci-policy ")]
        self.assertEqual([e["event"] for e in events], ["skipped"])


if __name__ == "__main__":
    unittest.main()
