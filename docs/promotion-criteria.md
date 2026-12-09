# AI review promotion criteria

## Purpose

Shadow mode lets the AI reviewer collect evidence before it gains power over pull requests.

The reviewer can move from observation to warning or blocking only when a rule has enough agreement with human judgment.

Class 15 answered: can the AI reviewer run inside GitHub Actions on a real pull request?

Class 16 answers the next question: should that reviewer be allowed to influence the merge decision?

The answer is: not immediately. First, every relevant AI verdict becomes a gate run: a small record that compares model judgment with human judgment.

The class 16 demo should still use a real pull request. The difference is the operating policy: the workflow keeps calling OpenRouter, but the PR is not blocked by model judgment while the team is calibrating rules.

Class 15 intentionally shows a high-confidence blocker: SQL string concatenation with user input. Class 16 uses that as the contrast case: a blocker can exist, but broad blocking power still needs rollout evidence by rule.

## What improves after class 15?

| Class 15 | Class 16 |
| --- | --- |
| AI review is connected to GitHub Actions. | AI review gets a rollout policy. |
| The model can publish a blocking PR comment. | The workflow leaves a reviewer-friendly shadow comment without blocking. |
| A valid verdict proves the integration works. | Gate runs show whether rules deserve trust. |
| The demo asks if the reviewer runs. | The demo asks when a reviewer should influence merges. |

## What is a gate run?

A gate run is one reviewed case from the rollout period.

Each entry in `samples/ci/gate-runs.json` captures:

- the PR or scenario reviewed
- the rule being evaluated
- the action suggested by the AI
- the action a human reviewer would choose
- the lesson from the disagreement or agreement
- whether the case is `real` or `synthetic` (`source`)
- the model that produced the AI verdict (`model`, required for `real` cases)

This turns the class 15 PR comment into measurable evidence. Instead of asking "did the model sound convincing?", the team asks "does this rule agree with humans often enough to warn or block?"

## Rollout stages

| Stage | CI behavior | PR behavior | When to use |
| --- | --- | --- | --- |
| `shadow` | Runs, records results and never fails the check on model judgment. | Leaves a reviewer-friendly comment labeled `shadow`. The findings are calibration evidence, not requests for change. | New or uncalibrated rules. |
| `warn` | Runs, records results and never fails the check on model judgment. | The comment presents the findings as warnings the author is expected to address. | Useful findings with tolerable false positives. |
| `block` | Fails the check for selected findings. | Prevents merge until fixed or overridden. | Stable, high-severity rules with strong agreement. |

In every stage, invalid JSON or a broken workflow still fails CI. Only the model's judgment is kept from failing the check before `block`.

## Promotion thresholds

| Promotion | Minimum evidence | Agreement | False positives | False negatives |
| --- | --- | --- | --- | --- |
| `shadow` to `warn` | 5 reviewed cases | At least 70% | At most 25% | Tracked, not blocking |
| `warn` to `block` | 10 reviewed cases | At least 90% | At most 5% | At most 10% |

`scripts/measure_gate_metrics.py` applies these thresholds by default (`--criteria demo`). Run it with `python scripts/measure_gate_metrics.py samples/ci/gate-runs.json`. For production use, see the strict criteria below.

### How the numbers are produced today

- The measurement is manual. The workflow does not call the script and does not write to `samples/ci/gate-runs.json`. A person adds each gate run and fills in `human_action`.
- The script reports agreement rate, false positives and false negatives per rule. It does not compute Cohen's kappa.
- The dataset in `samples/ci/gate-runs.json` is a small class demo. With fewer cases than the minimums above, every rule stays in `shadow`, even when agreement is 100%.

### Provenance of a gate run

- `source` is `real` for cases taken from reviewed pull requests and `synthetic` for demo or hypothetical cases. A run without `source` is treated as `synthetic`.
- `model` is the model that produced `ai_action`. It is required for `real` runs.
- `--source real` measures only real cases and `--model <id>` measures one model. By default every run counts, and the script prints a note when synthetic runs are included.
- A rule measured with runs from several models gets a warning: calibration done with one model does not transfer to another.
- In production, only real cases from the current model should justify a promotion. Changing the model or the prompt means the rule has to be calibrated again.

## Strict criteria for production

The thresholds above are demo thresholds: they compare observed rates, and with 5 or 10 cases an observed rate says little. With 10 cases and no false positives, the real false positive rate could still be around 28% at 95% confidence.

`python scripts/measure_gate_metrics.py samples/ci/gate-runs.json --criteria strict` applies interval-based criteria instead:

| Promotion | Agreement | Hard false positives | False positives (observed) | False negatives (observed) |
| --- | --- | --- | --- | --- |
| `shadow` to `warn` | 95% lower bound at least 60% | Not restricted | At most 25% | Tracked, not blocking |
| `warn` to `block` | 95% lower bound at least 80% | None | At most 5% | At most 10% |

- The lower bound is the Wilson score interval at 95% confidence. It shrinks the observed agreement when there are few cases, so a handful of lucky cases cannot promote a rule.
- A **hard false positive** is a case where the AI asked for two levels more than the human: `block` against `pass` or `report`. A **soft** false positive (`block` against `warn`, or `warn` against `pass`) still counts as a false positive, but does not prevent blocking by itself.
- The minimum number of cases follows from the lower bound. With every case in agreement, `warn` needs 6 cases and `block` needs 16.

| Agreement | 95% lower bound |
| --- | --- |
| 5 of 5 | 56.6% |
| 6 of 6 | 61.0% |
| 9 of 10 | 59.6% |
| 10 of 10 | 72.2% |
| 15 of 15 | 79.6% |
| 16 of 16 | 80.6% |
| 20 of 20 | 83.9% |

Limits of these criteria:

- The false positive and false negative limits still use observed rates. Certifying a false positive rate of 5% with confidence would need about 73 cases without a single false positive.
- The numbers are starting points. Adjust them with real data and by risk, for example stricter for security rules than for style rules.
- The criteria do not make the model more accurate. They only measure more honestly whether it can be trusted.

## Initial candidates

| Rule | Current stage | Next step |
| --- | --- | --- |
| `security-sql-injection` | `shadow` | Keep in `shadow` until it reaches 10 reviewed cases within the limits above. It has 3, all synthetic. |
| `payment-idempotency` | `shadow` | Keep in `shadow`: 3 cases and 66.7% agreement are below the minimums for `warn` (5 cases, 70%). |
| `tests-missing-critical-path` | `shadow` | Keep observing; false positives are still too likely. |

## Override rule

Any blocking rule must have a documented human override path. An override is not a failure of the process; it becomes labeled data for the next calibration pass.

## Enforcing the policy per rule

Promotion is decided per rule, not for the whole gate. `gate-policy.json` holds the stage of each rule from `schemas/rules.json`, and `scripts/apply_gate_policy.py` applies it after the verdict is validated.

- A finding fails the check only if the model asked for `block`, its rule is in stage `block` and no override is active. The exit code is 2 in that case.
- Rules not listed use `default_stage`. The `other` rule is always `shadow`.
- `--override` records findings that would block instead of failing. Use it for an emergency, and record why in the pull request.
- A rule can carry `calibrated_with` (`model` and `prompt_sha`) to note which model and prompt its numbers came from. Today it is documentation only: nothing compares it with the running model.
- Every rule starts in `shadow`. Promoting one means editing `gate-policy.json` in a reviewed pull request, ideally owned through CODEOWNERS.

## Capturing reviewer decisions from labels

The reviewer records their own decision per rule with a label named `gate:<rule_id>:<action>`, for example `gate:security-sql-injection:block` or `gate:payment-idempotency:pass`. Put the labels on the pull request before closing it, and decide without looking at what the model suggested whenever you can.

When the pull request closes, `.github/workflows/capture-gate-decisions.yml` downloads the verdict that `ai-review.yml` kept as an artifact and runs `scripts/capture_gate_run.py`. Each labelled rule becomes one row with `source: real` and the model of the verdict:

- A rule with findings and a label compares what the model asked for (its strongest finding) with the reviewer's label.
- A rule with a label but no finding is recorded as `ai_action: pass`. This is how false negatives get captured.
- A rule with findings but no label is not captured. No decision, no evidence.
- A label that names an unknown rule or action fails the job instead of being dropped silently.

The rows stay as an artifact named `gate-run-pr-<number>` for 90 days. Nothing is committed, so protected branches are not a problem. To fold them into the dataset:

```bash
mkdir incoming
for run_id in $(gh api "repos/{owner}/{repo}/actions/artifacts?per_page=100" \
    --jq '.artifacts[] | select(.name | startswith("gate-run-pr-")) | .workflow_run.id'); do
  gh run download "$run_id" --dir incoming --pattern 'gate-run-pr-*'
done
python scripts/capture_gate_run.py --merge-dir incoming --append samples/ci/gate-runs.json
```

Adding the same pull request twice replaces its rows, so the merge can be repeated. `--merge-dir` also reads the subfolders that `gh run download` creates, one per artifact.

Limits: the workflow runs only for pull requests from the same repository, and a label is a single decision per rule, not per finding.

Not implemented yet: demoting a rule when its recent results degrade, and weighted kappa.
