"""Run the CI AI reviewer against a pull request diff.

Exit codes:
    0  verdict written
    1  configuration, input or response error (needs a human to look at it)
    3  OpenRouter unavailable after retries (rate limit, 5xx, network, timeout)
    4  diff too large to send to the model
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-4o-mini"

EXIT_INFRA = 3
EXIT_DIFF_TOO_LARGE = 4

DEFAULT_MAX_DIFF_CHARS = 150_000
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 2.0
MAX_RETRY_AFTER_SECONDS = 30.0
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Files that should never leave the repository: secrets, binaries, generated
# artifacts and lockfiles. Matched against the full path and the file name.
EXCLUDED_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "id_rsa*",
    "*.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "*.min.js",
    "*.map",
    "*.pdf",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.zip",
    "*.gz",
    "*.sqlite",
    "*.db",
)

REDACTED = "[REDACTED]"
PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
SECRET_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9\-]{10,}"),
)
ASSIGNED_SECRET_PATTERN = re.compile(
    r"""(?P<head>(?:api[_-]?key|secret|token|passwd|password)["']?\s*[:=]\s*["'])"""
    r"""(?P<value>[^"'\s]{8,})(?P<tail>["'])""",
    re.IGNORECASE,
)


class InfraError(Exception):
    """OpenRouter could not be reached or kept failing after retries."""


class DiffTooLargeError(Exception):
    """The diff to review is bigger than the configured limit."""


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"Could not read {path}: {exc}") from exc


def load_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}") from exc


def split_diff_by_file(diff: str) -> list[str]:
    """Split a unified diff into one chunk per file, keeping any preamble."""
    chunks: list[list[str]] = [[]]
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git ") and chunks[-1]:
            chunks.append([])
        chunks[-1].append(line)
    return ["".join(chunk) for chunk in chunks if chunk]


def chunk_path(chunk: str) -> str | None:
    first_line = chunk.split("\n", 1)[0]
    if not first_line.startswith("diff --git "):
        return None
    return first_line.rsplit(" b/", 1)[-1].strip()


def is_excluded(path: str, chunk: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if any(
        fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(name, pattern)
        for pattern in EXCLUDED_PATTERNS
    ):
        return True
    return "\nBinary files " in chunk or "\nGIT binary patch" in chunk


def filter_diff(diff: str) -> tuple[str, list[str]]:
    """Drop files that must not be sent to the model. Returns (diff, excluded paths)."""
    kept: list[str] = []
    excluded: list[str] = []
    for chunk in split_diff_by_file(diff):
        path = chunk_path(chunk)
        if path is not None and is_excluded(path, chunk):
            excluded.append(path)
            continue
        kept.append(chunk)
    return "".join(kept), excluded


def redact_secrets(diff: str) -> tuple[str, int]:
    """Mask likely secrets. Line count is preserved so line numbers stay valid."""
    count = 0

    def mask_private_key(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return "[REDACTED PRIVATE KEY]" + "\n" * match.group(0).count("\n")

    def mask_assignment(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group('head')}{REDACTED}{match.group('tail')}"

    redacted = PRIVATE_KEY_PATTERN.sub(mask_private_key, diff)
    for pattern in SECRET_PATTERNS:
        redacted, hits = pattern.subn(REDACTED, redacted)
        count += hits
    redacted = ASSIGNED_SECRET_PATTERN.sub(mask_assignment, redacted)
    return redacted, count


def prepare_diff(diff: str, max_chars: int) -> tuple[str, list[str], int]:
    """Filter, redact and size-check the diff that will be sent to the model."""
    filtered, excluded = filter_diff(diff)
    redacted, redactions = redact_secrets(filtered)
    if len(redacted) > max_chars:
        raise DiffTooLargeError(
            f"Diff is {len(redacted)} characters after filtering; the limit is {max_chars}. "
            "Split the pull request or raise --max-diff-chars."
        )
    return redacted, excluded, redactions


def build_payload(prompt: str, diff: str, schema: dict[str, Any], model: str) -> dict[str, Any]:
    user_message = (
        "Review this pull request diff and return only JSON matching the schema.\n\n"
        "```diff\n"
        f"{diff}\n"
        "```"
    )
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_message},
        ],
        "temperature": 0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "tests_codereview_ai_review",
                "strict": True,
                "schema": schema,
            },
        },
    }


def retry_delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(float(retry_after), MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            pass
    return BACKOFF_SECONDS * (2 ** (attempt - 1))


def call_openrouter(
    payload: dict[str, Any],
    api_key: str,
    *,
    attempts: int = MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """POST to OpenRouter. Retries transient failures; raises InfraError if they persist.

    Non-transient HTTP errors (bad key, unsupported model or parameters) are
    configuration problems: they are not retried and exit with code 1.
    """
    body = json.dumps(payload).encode("utf-8")
    last_error = "unknown error"

    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(
            OPENROUTER_URL,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/odagora/tests-codereview-ai",
                "X-OpenRouter-Title": "tests-codereview-ai AI review",
            },
        )
        retry_after: str | None = None
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code not in RETRYABLE_STATUS:
                raise SystemExit(f"OpenRouter returned HTTP {exc.code}: {detail}") from exc
            last_error = f"HTTP {exc.code}: {detail[:200]}"
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = f"could not reach OpenRouter: {exc}"
        except json.JSONDecodeError as exc:
            raise SystemExit(f"OpenRouter returned non-JSON response: {exc}") from exc

        if attempt < attempts:
            delay = retry_delay(attempt, retry_after)
            print(
                f"OpenRouter attempt {attempt}/{attempts} failed ({last_error}); "
                f"retrying in {delay:g}s",
                file=sys.stderr,
            )
            sleep(delay)

    raise InfraError(f"OpenRouter unavailable after {attempts} attempts: {last_error}")


def extract_verdict(response: dict[str, Any]) -> dict[str, Any]:
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise SystemExit("OpenRouter response did not include choices[0].message.content") from exc
    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"AI reviewer returned invalid JSON: {exc}\nRaw content:\n{content}") from exc


def index_added_lines(diff: str) -> dict[tuple[str, str], list[int]]:
    """Map (file, stripped added line) to every line number where it was added."""
    line_index: dict[tuple[str, str], list[int]] = {}
    current_file: str | None = None
    new_line: int | None = None

    for raw_line in diff.splitlines():
        if raw_line.startswith("diff --git "):
            current_file = None
            new_line = None
            continue
        if raw_line.startswith("+++ b/"):
            current_file = raw_line.removeprefix("+++ b/")
            continue
        if raw_line.startswith("@@"):
            marker = raw_line.split(" ")[2]
            start = marker.removeprefix("+").split(",")[0]
            try:
                new_line = int(start)
            except ValueError:
                new_line = None
            continue
        if current_file is None or new_line is None:
            continue
        if raw_line.startswith("\\"):
            # "\ No newline at end of file" describes the previous line; it is not a line.
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            line_index.setdefault((current_file, raw_line[1:].strip()), []).append(new_line)
            new_line += 1
        elif raw_line.startswith("-") and not raw_line.startswith("---"):
            continue
        else:
            new_line += 1

    return line_index


def pick_line(candidates: list[int], model_line: Any) -> int:
    """Choose the candidate closest to the line the model reported, else the first."""
    if isinstance(model_line, int) and not isinstance(model_line, bool):
        return min(candidates, key=lambda candidate: abs(candidate - model_line))
    return candidates[0]


def normalize_finding_lines(verdict: dict[str, Any], diff: str) -> None:
    line_index = index_added_lines(diff)
    findings = verdict.get("findings", [])
    if not isinstance(findings, list):
        return

    for finding in findings:
        if not isinstance(finding, dict):
            continue
        file_name = finding.get("file")
        evidence = finding.get("evidence")
        if not isinstance(file_name, str) or not isinstance(evidence, str):
            continue
        candidates = line_index.get((file_name, evidence.strip()))
        if candidates:
            finding["line"] = pick_line(candidates, finding.get("line"))


def normalize_verdict_action(verdict: dict[str, Any]) -> None:
    findings = verdict.get("findings", [])
    if not isinstance(findings, list) or not findings:
        verdict["action"] = "pass"
        return

    actions = [
        finding.get("action")
        for finding in findings
        if isinstance(finding, dict)
    ]
    if "block" in actions:
        verdict["action"] = "block"
    elif "warn" in actions:
        verdict["action"] = "warn"
    else:
        verdict["action"] = "warn"


def empty_verdict(model: str, excluded: list[str]) -> dict[str, Any]:
    return {
        "schema_version": "1.1",
        "review_mode": "pull_request",
        "model": model,
        "diff_summary": (
            "No reviewable changes: every file in the diff was excluded from review "
            f"({', '.join(excluded)})."
        ),
        "action": "pass",
        "findings": [],
    }


def write_json(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"Could not write {path}: {exc}") from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the tests-codereview-ai AI reviewer.")
    parser.add_argument("--diff", required=True, type=Path, help="Path to the pull request diff.")
    parser.add_argument("--out", required=True, type=Path, help="Path to write the verdict JSON.")
    parser.add_argument("--prompt", default=Path("prompts/ci-review.md"), type=Path)
    parser.add_argument("--schema", default=Path("schemas/ai-review.schema.json"), type=Path)
    parser.add_argument(
        "--max-diff-chars",
        default=DEFAULT_MAX_DIFF_CHARS,
        type=int,
        help="Maximum diff size sent to the model, after filtering (default: %(default)s).",
    )
    return parser.parse_args()


def run(args: argparse.Namespace) -> int:
    raw_diff = read_text(args.diff)
    prompt = read_text(args.prompt)
    schema = load_json(args.schema)
    model = os.environ.get("OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise SystemExit("OPENROUTER_API_KEY is required.")

    diff, excluded, redactions = prepare_diff(raw_diff, args.max_diff_chars)
    if excluded:
        print(f"Excluded from review: {', '.join(excluded)}", file=sys.stderr)
    if redactions:
        print(f"Redacted {redactions} potential secret(s) before sending.", file=sys.stderr)

    if not diff.strip():
        write_json(args.out, empty_verdict(model, excluded))
        print(f"Nothing to review; wrote pass verdict to {args.out}")
        return 0

    print(f"Calling OpenRouter model: {model}", file=sys.stderr)
    response = call_openrouter(build_payload(prompt, diff, schema, model), api_key)
    verdict = extract_verdict(response)

    verdict["model"] = model
    normalize_finding_lines(verdict, diff)
    normalize_verdict_action(verdict)
    write_json(args.out, verdict)
    print(f"Wrote AI review verdict to {args.out}")
    return 0


def main() -> int:
    args = parse_args()
    try:
        return run(args)
    except InfraError as exc:
        print(f"AI review unavailable: {exc}", file=sys.stderr)
        return EXIT_INFRA
    except DiffTooLargeError as exc:
        print(f"AI review skipped: {exc}", file=sys.stderr)
        return EXIT_DIFF_TOO_LARGE


if __name__ == "__main__":
    raise SystemExit(main())
