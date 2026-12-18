# Teacher assistant acceptance with Pi or DSH

## Local process tests

Run from the repository root with the backend dependencies installed. Provide the paths to Pi CLI 1.10.0 and DSH 0.3.0-rc.3. Each case starts a separate backend with a synthetic API key, a loopback Chat Completions gateway and a temporary home and database. It checks native history across process restarts, rename and archive operations, verified MCP references, idempotent retries, correction of an invalid draft, continuation after backup and restore, and a review without tools. No external model or browser is required. A case skips if its executable path is unset.

```sh
PI_BIN="$(command -v pi)" DSH_BIN="$(command -v dsh)" \
  backend/.venv/bin/python -m pytest -q -rs backend/tests/integration/test_harness_engines.py
```

## Browser acceptance

Run `backend/.venv/bin/python fixtures/teacher-agent/acceptance/run_acceptance.py --worktree --suite rpc` to test in-flight controls with the configured model. Chromium includes the degree filter in the initial question on both engines. It checks for a single composer, types the next question while the answer streams, and verifies the draft survives completion. It saves `running.png`. Both cases check the narrowed query and server-side receipts, stop the next turn, expect HTTP 409 with `TURN_CANCELLED`, and verify that only committed runs are stored. The runner saves `stopped.png`. It checks that tool calls stay hidden during generation and after completion, then saves `answer.png`. When public text arrives before completion, it captures `streaming.png`. The final two messages test ordinary conversation without tools, then reopen the saved chat and verify both replies in `chat.png`. The controls must be clicked before the model settles.

Install the backend dependencies in `backend/.venv`, the frontend dependencies in `frontend/node_modules`, the selected CLI, and Playwright with Chromium. The runner uses Playwright from `frontend/node_modules`. Set `PLAYWRIGHT_NODE_PATH` to use another installation.

Export the following variables in the shell that runs the test. Load the API key from your local secret store. The selected model gateway receives synthetic teacher questions and tool results.

| Variable | Value |
| --- | --- |
| `AI_MODE` | Select `pi` (default) or `dsh` before starting the backend. Start a new run to change engines. |
| `AI_BASE_URL` | Model gateway base URL |
| `AI_MODEL` | Model ID served by the gateway |
| `AI_API_KEY` | Gateway credential |
| `PI_BIN` | Optional Pi executable, defaults to `pi` |
| `DSH_BIN` | Optional DSH executable, defaults to `dsh` |
| `AI_API` | Use `openai-completions` (default) for the shared gateway |

Run from the repository root using a commit that includes the selected backend and A2UI frontend. The build excludes uncommitted changes.

```sh
backend/.venv/bin/python fixtures/teacher-agent/acceptance/run_acceptance.py --commit HEAD
```

The runner builds React and starts FastAPI with an isolated SQLite database. It points `TEACHER_AGENT_MCP_URL` at the test server's loopback port and leaves `TEACHER_AGENT_GRANT_DIR` unset. The runner removes inherited teacher-agent and model settings from the build and browser environments. `run-summary.json` records the selected `ai_mode`.

## Agent scenarios and presentation changes

To exercise uncommitted application changes, run the following commands from the repository root. Each invocation creates a new evidence directory and an isolated database. Use `--output` to name a directory that does not exist yet.

```sh
runner=fixtures/teacher-agent/acceptance/run_acceptance.py
backend/.venv/bin/python "$runner" --worktree --suite agent
backend/.venv/bin/python "$runner" --worktree --suite agent --cases 02,03,06,07,09,15,16,17,18,19,u2,v4
backend/.venv/bin/python "$runner" --worktree --suite paper
backend/.venv/bin/python "$runner" --worktree --invalid-receipt
```

The worktree build copies tracked and unignored application files, excluding symlinks and `.env*`. `source.json` gives the Git head and SHA-256 hashes of copied files. The `agent` build uses a Vite plugin to capture batches passed to the official A2UI message processor. It forwards the original arguments. The `paper` build runs without the observer.

To compare answer design, run the same model with each engine and both commands below. The control empties only the isolated copy of `teacher-answer-design/SKILL.md`. Both builds use the same query planner, AgentAnswer contract, binding checks and repair budget.

```sh
cases=01,03,s1,06,09,15,16,17,18,19,20,u2,v2,v4
backend/.venv/bin/python fixtures/teacher-agent/acceptance/run_acceptance.py --worktree --suite agent --cases "$cases" --without-answer-design
backend/.venv/bin/python fixtures/teacher-agent/acceptance/run_acceptance.py --worktree --suite agent --cases "$cases"
```

Compare the same 19 steps in `turns.jsonl`. The number of browser assertions depends on the generated components. For `s1`, inspect the written explanation alongside the chart. Counts by current status cannot establish a single paper's status history.

`agent_cases.cjs` specifies the questions, expectations and conversation boundaries. `--cases` includes the preceding turns in each selected conversation. Cases `01` through `20` cover facts, filters, grouping, date comparisons, cross-domain work, portraits, ambiguity, follow-ups, missing data, evidence, changes of view, replay, revocation, parameter repair and unsupported requests. Case `19` deliberately adds an invalid argument to the first MCP call. It requires a real retryable error followed by a successful query. `u1` through `u4` cover two phrasings about an out-of-scope student, a mobile paraphrase and a status distinction. `v1` through `v10` ask for different presentations of the same annual paper data. The driver records each failed check, continues with later questions and returns a nonzero exit status for failures. A passed structural check cannot establish the quality of free-form interpretation. Read the recorded answer and screenshot alongside its SQL evidence.

The extended fixture adds two students with the same name, a competition award and another teacher's paper. `sql-evidence.json` lists the authorized approved archives before revocation. SQL links each submission to its effective archive, version and approval decision. The driver compares records and distinct students by group. For an items-only projection it counts complete returned rows and checks pagination, identities and sources.

`turns.jsonl` contains the original question, request, response, ordered MCP events, raw A2UI batches, rendered component hierarchy, accessibility snapshot, check results and screenshot path. `latencyMs` measures the browser click through receipt of the HTTP body. `elapsedMs` also includes setup and screenshot capture. `workspace.png` and `assistant.png` show the initial workspace. Each turn has a screenshot named after its case. `07-detail.png`, `15-detail.png` and `u2.png` cover portrait, evidence and mobile views when those steps succeed. No screenshot masks are applied.

Point `AI_BASE_URL` at an authorized recording gateway for the model-visible context and usage. Keep credentials in the environment. The driver never records authentication requests or headers. Use the start and finish timestamps and synthetic run identifiers to correlate the two logs.

## Paper regression checks

The test clock is November 22, 2026 at 12:00 UTC. Before opening Chromium, the runner queries SQLite for effective supervision and approved paper archives. It computes annual groups, student counts and the full doctoral published roster. Two submissions share a title, owner and publication date.

The browser asks for the annual overview and a doctoral breakdown, then clicks the published group in the A2UI view. It compares the submission IDs, titles and owners in the API and UI with the roster, then repeats the comparison after page reload and reopening the conversation. It also checks the aggregate projection, material details, named student queries, access revocation, manager isolation and the student guide.

## Receipt evidence

The runner prints the evidence directory. Use `--output` to choose a new directory. `run-summary.json` reports the browser checks and MCP call count. Browser observations, logs and screenshots can contain synthetic fixture text.

`trace.jsonl` records MCP tool definitions, synthetic call arguments, structured results and turn outcomes. Match `run_tag` to `run_tags` to follow a query. The browser submits one turn at a time. For each natural-language turn, the runner compares the `query_run_id` values from successful MCP receipts with every result returned to the browser. Group clicks use a separate drilldown request. `trace-summary.json` reports the verification result. The old HTTP stream diagnostics, provider request counts, internal planner guard names and `failure.json` have been removed.

To test rejection of a malformed receipt, run

```sh
backend/.venv/bin/python fixtures/teacher-agent/acceptance/run_acceptance.py --commit HEAD --invalid-receipt
```

This mode empties both representations of the first successful MCP receipt and stops after the first question. It requires evidence of the injection and an HTTP 502 response with `INVALID_PLANNER_OUTPUT` in the browser.
