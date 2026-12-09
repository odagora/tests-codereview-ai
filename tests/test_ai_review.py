import contextlib
import email.message
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

# Add 'scripts' directory to python path for importing the reviewer scripts
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import ai_review  # noqa: E402
import validate_ai_review  # noqa: E402


def make_diff(path: str, hunk_start: int, body: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -{hunk_start},1 +{hunk_start},6 @@\n"
        f"{body}"
    )


class IndexAddedLinesTests(unittest.TestCase):
    def test_context_and_added_lines_are_counted(self):
        diff = make_diff("a.py", 1, " x = 1\n+y = 2\n z = 3\n+w = 4\n")
        index = ai_review.index_added_lines(diff)
        self.assertEqual(index[("a.py", "y = 2")], [2])
        self.assertEqual(index[("a.py", "w = 4")], [4])

    def test_identical_lines_keep_every_position(self):
        diff = make_diff("a.py", 1, " x = 1\n+    return None\n y = 2\n+z = 3\n+    return None\n")
        index = ai_review.index_added_lines(diff)
        self.assertEqual(index[("a.py", "return None")], [2, 5])

    def test_no_newline_marker_does_not_shift_following_lines(self):
        diff = (
            "diff --git a/b.py b/b.py\n"
            "--- a/b.py\n"
            "+++ b/b.py\n"
            "@@ -1,1 +1,2 @@\n"
            "-old\n"
            "\\ No newline at end of file\n"
            "+new\n"
            "+after\n"
        )
        index = ai_review.index_added_lines(diff)
        self.assertEqual(index[("b.py", "new")], [1])
        self.assertEqual(index[("b.py", "after")], [2])

    def test_deleted_file_adds_nothing(self):
        diff = (
            "diff --git a/c.py b/c.py\n"
            "deleted file mode 100644\n"
            "--- a/c.py\n"
            "+++ /dev/null\n"
            "@@ -1,2 +0,0 @@\n"
            "-gone\n"
            "-gone2\n"
        )
        self.assertEqual(ai_review.index_added_lines(diff), {})

    def test_deleted_file_does_not_leak_into_next_file(self):
        diff = (
            "diff --git a/c.py b/c.py\n"
            "deleted file mode 100644\n"
            "--- a/c.py\n"
            "+++ /dev/null\n"
            "@@ -1,1 +0,0 @@\n"
            "-gone\n"
            + make_diff("d.py", 10, "+fresh\n")
        )
        index = ai_review.index_added_lines(diff)
        self.assertEqual(list(index), [("d.py", "fresh")])
        self.assertEqual(index[("d.py", "fresh")], [10])


class NormalizeFindingLinesTests(unittest.TestCase):
    def setUp(self):
        self.diff = make_diff("a.py", 1, " x = 1\n+    return None\n y = 2\n+z = 3\n+    return None\n")

    def finding(self, evidence, line):
        return {"file": "a.py", "evidence": evidence, "line": line}

    def test_exact_evidence_replaces_model_line(self):
        verdict = {"findings": [self.finding("z = 3", 99)]}
        ai_review.normalize_finding_lines(verdict, self.diff)
        self.assertEqual(verdict["findings"][0]["line"], 4)

    def test_duplicate_evidence_picks_the_line_closest_to_the_model(self):
        near_first = {"findings": [self.finding("return None", 1)]}
        near_last = {"findings": [self.finding("return None", 6)]}
        ai_review.normalize_finding_lines(near_first, self.diff)
        ai_review.normalize_finding_lines(near_last, self.diff)
        self.assertEqual(near_first["findings"][0]["line"], 2)
        self.assertEqual(near_last["findings"][0]["line"], 5)

    def test_non_exact_evidence_keeps_model_line(self):
        verdict = {"findings": [self.finding("return None interpolates input", 99)]}
        ai_review.normalize_finding_lines(verdict, self.diff)
        self.assertEqual(verdict["findings"][0]["line"], 99)

    def test_malformed_findings_are_ignored(self):
        verdict = {"findings": ["not a dict", {"file": 1, "evidence": None}]}
        ai_review.normalize_finding_lines(verdict, self.diff)
        self.assertEqual(verdict["findings"][0], "not a dict")


class NormalizeVerdictActionTests(unittest.TestCase):
    def action_for(self, finding_actions):
        verdict = {"action": "pass", "findings": [{"action": a} for a in finding_actions]}
        ai_review.normalize_verdict_action(verdict)
        return verdict["action"]

    def test_no_findings_is_pass(self):
        self.assertEqual(self.action_for([]), "pass")

    def test_any_block_wins(self):
        self.assertEqual(self.action_for(["report", "block", "warn"]), "block")

    def test_otherwise_warn(self):
        self.assertEqual(self.action_for(["report"]), "warn")
        self.assertEqual(self.action_for(["warn", "report"]), "warn")


class FilterDiffTests(unittest.TestCase):
    def test_sensitive_and_generated_files_are_excluded(self):
        diff = (
            make_diff("src/app.py", 1, "+print(1)\n")
            + make_diff("config/.env", 1, "+TOKEN=abc\n")
            + make_diff("poetry.lock", 1, "+lock\n")
            + make_diff("docs/Anexo.pdf", 1, "+pdf\n")
        )
        filtered, excluded = ai_review.filter_diff(diff)
        self.assertEqual(excluded, ["config/.env", "poetry.lock", "docs/Anexo.pdf"])
        self.assertIn("src/app.py", filtered)
        self.assertNotIn(".env", filtered)

    def test_binary_files_are_excluded(self):
        diff = (
            "diff --git a/logo.bin b/logo.bin\n"
            "index 111..222 100644\n"
            "Binary files a/logo.bin and b/logo.bin differ\n"
        )
        filtered, excluded = ai_review.filter_diff(diff)
        self.assertEqual(excluded, ["logo.bin"])
        self.assertEqual(filtered, "")

    def test_regular_source_files_are_kept(self):
        diff = make_diff("src/payments_svc/db.py", 1, "+x = 1\n")
        filtered, excluded = ai_review.filter_diff(diff)
        self.assertEqual(excluded, [])
        self.assertEqual(filtered, diff)


class RedactSecretsTests(unittest.TestCase):
    def test_known_token_formats_are_masked(self):
        diff = (
            "+aws = AKIAABCDEFGHIJKLMNOP\n"
            "+key = sk-or-v1-abcdefghijklmnopqrstuvwxyz0123\n"
            "+gh = ghp_" + "a" * 36 + "\n"
        )
        redacted, count = ai_review.redact_secrets(diff)
        self.assertEqual(count, 3)
        self.assertNotIn("AKIA", redacted)
        self.assertNotIn("sk-or", redacted)
        self.assertNotIn("ghp_", redacted)

    def test_assigned_secret_keeps_the_name_and_hides_the_value(self):
        redacted, count = ai_review.redact_secrets('+password = "hunter2hunter2"\n')
        self.assertEqual(count, 1)
        self.assertEqual(redacted, '+password = "[REDACTED]"\n')

    def test_private_key_block_keeps_the_line_count(self):
        diff = "+-----BEGIN PRIVATE KEY-----\n+MIIEvQ\n+abcd\n+-----END PRIVATE KEY-----\n+after = 1\n"
        redacted, count = ai_review.redact_secrets(diff)
        self.assertEqual(count, 1)
        self.assertNotIn("MIIEvQ", redacted)
        self.assertEqual(redacted.count("\n"), diff.count("\n"))
        self.assertIn("+after = 1", redacted)

    def test_ordinary_words_are_not_redacted(self):
        text = "+name = 'task-force-planning-guide'\n"
        self.assertEqual(ai_review.redact_secrets(text), (text, 0))

    def test_redaction_does_not_shift_line_numbers(self):
        diff = make_diff("a.py", 1, '+password = "hunter2hunter2"\n+after = 1\n')
        redacted, _ = ai_review.redact_secrets(diff)
        index = ai_review.index_added_lines(redacted)
        self.assertEqual(index[("a.py", "after = 1")], [2])


class PrepareDiffTests(unittest.TestCase):
    def test_diff_over_the_limit_raises(self):
        diff = make_diff("a.py", 1, "+" + "x" * 500 + "\n")
        with self.assertRaises(ai_review.DiffTooLargeError):
            ai_review.prepare_diff(diff, max_chars=100)

    def test_size_limit_applies_after_filtering(self):
        diff = make_diff("a.py", 1, "+ok\n") + make_diff("big.lock", 1, "+" + "x" * 5000 + "\n")
        prepared, excluded, _ = ai_review.prepare_diff(diff, max_chars=1000)
        self.assertEqual(excluded, ["big.lock"])
        self.assertIn("a.py", prepared)


def http_error(code, headers=None):
    message = email.message.Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return urllib.error.HTTPError("https://openrouter.ai", code, "error", message, io.BytesIO(b"{}"))


def ok_response(body):
    response = mock.MagicMock()
    response.read.return_value = json.dumps(body).encode("utf-8")
    response.__enter__.return_value = response
    return response


@mock.patch("ai_review.urllib.request.urlopen")
class CallOpenRouterTests(unittest.TestCase):
    def call(self, sleeps):
        return ai_review.call_openrouter({"model": "m"}, "key", sleep=sleeps.append)

    def test_retries_rate_limit_then_succeeds(self, urlopen):
        urlopen.side_effect = [http_error(429), ok_response({"ok": True})]
        sleeps = []
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.call(sleeps), {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(sleeps, [ai_review.BACKOFF_SECONDS])

    def test_persistent_server_error_raises_infra_error(self, urlopen):
        urlopen.side_effect = [http_error(503), http_error(503), http_error(503)]
        sleeps = []
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ai_review.InfraError):
            self.call(sleeps)
        self.assertEqual(urlopen.call_count, ai_review.MAX_ATTEMPTS)
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_network_errors_are_retried(self, urlopen):
        urlopen.side_effect = [urllib.error.URLError("down")] * 3
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ai_review.InfraError):
            self.call([])
        self.assertEqual(urlopen.call_count, 3)

    def test_timeouts_are_retried(self, urlopen):
        urlopen.side_effect = [TimeoutError("slow"), ok_response({"ok": True})]
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.call([]), {"ok": True})

    def test_client_errors_are_not_retried(self, urlopen):
        urlopen.side_effect = [http_error(401)]
        with self.assertRaises(SystemExit) as raised:
            self.call([])
        self.assertIn("HTTP 401", str(raised.exception))
        self.assertEqual(urlopen.call_count, 1)

    def test_retry_after_header_is_honored_and_capped(self, urlopen):
        urlopen.side_effect = [
            http_error(429, {"Retry-After": "5"}),
            http_error(429, {"Retry-After": "999"}),
            ok_response({"ok": True}),
        ]
        sleeps = []
        with contextlib.redirect_stderr(io.StringIO()):
            self.call(sleeps)
        self.assertEqual(sleeps, [5.0, ai_review.MAX_RETRY_AFTER_SECONDS])


class MainExitCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.out = root / "verdict.json"
        (root / "prompt.md").write_text("prompt", encoding="utf-8")
        (root / "schema.json").write_text("{}", encoding="utf-8")
        self.root = root
        env = mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "key", "OPENROUTER_MODEL": "m/x:free"})
        env.start()
        self.addCleanup(env.stop)

    def run_main(self, diff, *extra):
        diff_path = self.root / "pr.diff"
        diff_path.write_text(diff, encoding="utf-8")
        argv = [
            "ai_review.py", "--diff", str(diff_path), "--out", str(self.out),
            "--prompt", str(self.root / "prompt.md"), "--schema", str(self.root / "schema.json"),
            *extra,
        ]
        with mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            return ai_review.main()

    def test_service_outage_exits_with_infra_code_and_writes_no_verdict(self):
        with mock.patch.object(ai_review, "call_openrouter", side_effect=ai_review.InfraError("down")):
            code = self.run_main(make_diff("a.py", 1, "+x = 1\n"))
        self.assertEqual(code, ai_review.EXIT_INFRA)
        self.assertFalse(self.out.exists())

    def test_oversized_diff_exits_with_its_own_code(self):
        code = self.run_main(make_diff("a.py", 1, "+" + "x" * 500 + "\n"), "--max-diff-chars", "100")
        self.assertEqual(code, ai_review.EXIT_DIFF_TOO_LARGE)
        self.assertFalse(self.out.exists())

    def test_diff_with_only_excluded_files_passes_without_calling_the_model(self):
        with mock.patch.object(ai_review, "call_openrouter") as call:
            code = self.run_main(make_diff("poetry.lock", 1, "+lock\n"))
        call.assert_not_called()
        self.assertEqual(code, 0)
        verdict = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(verdict["action"], "pass")
        self.assertEqual(verdict["findings"], [])
        validate_ai_review.validate_verdict(verdict)

    def test_successful_review_normalizes_line_and_action(self):
        model_verdict = {
            "schema_version": "1.1",
            "review_mode": "pull_request",
            "model": "ignored",
            "diff_summary": "summary",
            "action": "pass",
            "findings": [{
                "id": "F-1", "rule_id": "security-sql-injection", "title": "t", "severity": "high", "category": "security",
                "file": "a.py", "line": 50, "evidence": "z = 3", "recommendation": "r", "action": "block",
            }],
        }
        response = {"choices": [{"message": {"content": json.dumps(model_verdict)}}]}
        with mock.patch.object(ai_review, "call_openrouter", return_value=response) as call:
            code = self.run_main(make_diff("a.py", 1, " x = 1\n+z = 3\n"))
        self.assertEqual(code, 0)
        verdict = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(verdict["model"], "m/x:free")
        self.assertEqual(verdict["action"], "block")
        self.assertEqual(verdict["findings"][0]["line"], 2)
        sent = call.call_args.args[0]["messages"][1]["content"]
        self.assertIn("z = 3", sent)

    def test_secrets_are_not_sent_to_the_model(self):
        response = {"choices": [{"message": {"content": json.dumps({"findings": []})}}]}
        diff = make_diff("a.py", 1, "+key = sk-or-v1-abcdefghijklmnopqrstuvwxyz0123\n")
        with mock.patch.object(ai_review, "call_openrouter", return_value=response) as call:
            self.run_main(diff)
        sent = call.call_args.args[0]["messages"][1]["content"]
        self.assertNotIn("sk-or-v1", sent)
        self.assertIn(ai_review.REDACTED, sent)


class ValidatorExitCodeTests(unittest.TestCase):
    def verdict(self, action, finding_actions=()):
        return {
            "schema_version": "1.1",
            "review_mode": "pull_request",
            "model": "m",
            "diff_summary": "s",
            "action": action,
            "findings": [
                {
                    "id": f"F-{i}", "rule_id": "other", "title": "t", "severity": "low", "category": "tests",
                    "file": "a.py", "line": 1, "evidence": "e", "recommendation": "r", "action": a,
                }
                for i, a in enumerate(finding_actions)
            ],
        }

    def exit_code(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "verdict.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with mock.patch.object(sys, "argv", ["validate_ai_review.py", str(path)]), \
                    contextlib.redirect_stdout(io.StringIO()):
                return validate_ai_review.main()

    def test_pass_and_warn_exit_zero(self):
        self.assertEqual(self.exit_code(self.verdict("pass")), 0)
        self.assertEqual(self.exit_code(self.verdict("warn", ["warn"])), 0)

    def test_block_exits_two(self):
        self.assertEqual(self.exit_code(self.verdict("block", ["block"])), 2)

    def test_invalid_verdict_exits_one(self):
        self.assertEqual(self.exit_code(self.verdict("pass", ["warn"])), 1)
        self.assertEqual(self.exit_code(self.verdict("warn", ["block"])), 1)
        self.assertEqual(self.exit_code({"schema_version": "9"}), 1)


if __name__ == "__main__":
    unittest.main()
