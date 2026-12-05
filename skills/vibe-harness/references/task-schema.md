# Task schema — direct JSON editing

> Reference for the `vibe-harness` skill. Load when you need it — not at session start.

## Recording Work — Direct JSON Editing (default path)

The default path for an agent is to read and edit `vibe-harness/kanban.json` and `vibe-harness/decisions.json` directly. The commands and API are conveniences over the same edits.

### kanban.json shape

```json
{
  "version": 1,
  "next_id": 7,
  "tasks": [
    {
      "id": 6,
      "title": "Add scope-guard hook",
      "description": "Block edits outside CURRENT_PHASE Do NOT touch list",
      "details": "",
      "status": "in_progress",
      "priority": "medium",
      "category": "infra",
      "phase": "PHASE_MVP02",
      "target_date": null,
      "started_at": "2026-05-21T10:14:00",
      "completed_at": null,
      "lines_added": 0,
      "lines_removed": 0,
      "tokens_used": 0,
      "position": 0,
      "created_by": "hoarchi",
      "assigned_to": "hoarchi",
      "created_at": "2026-05-21T10:12:00",
      "updated_at": "2026-05-21T10:14:00"
    }
  ]
}
```

### Rules when editing kanban.json directly

- **`next_id` consistency**: When creating a new task, use the current `next_id` as the new task's `id`, then increment `next_id` by 1. Never reuse an id; never let two tasks share an id. (Single-file boards only — on a task-file board ids are minted by `kanban_edit.py add`; see "Task-file storage" below.)
- **`status` enum**: One of `backlog | todo | in_progress | review | done`. Nothing else.
- **One `in_progress` at a time** (per user): Before moving a task to `in_progress`, scan tasks and move any other `in_progress` task **owned by the same user** back to `todo`. Do not touch other users' tasks.
- **Timestamps** (ISO-8601, seconds precision is fine):
  - `created_at`: set on creation, never modified.
  - `updated_at`: bump on every field change.
  - `started_at`: set when status first transitions to `in_progress`. Leave alone on subsequent transitions back into `in_progress` unless you're explicitly restarting.
  - `completed_at`: set when status transitions to `done`. Clear it if a done task is reopened.
- **Required fields on creation**: `id`, `title`, `status`, `category`, `created_at`, `updated_at`, `created_by`. Everything else can default to empty/0/null.
- **Owner fields are ALWAYS required — including direct-to-done records**: `created_by` and `assigned_to` hold the **human** user (`git config user.name`), never an agent name (`claude`, `codex`, …) — agent attribution lives in `runs.json` `agent`. When a task is recorded retroactively as `done` in one step (wrap-up style), the start-transition trigger never fires, so set `assigned_to` explicitly at that moment. An unassigned done task is a recording bug.
- **On completion (`status: "done"`)**: also record:
  - `lines_added`, `lines_removed` — from `git diff --numstat` for files changed in this task.
  - `details` — work report: changed files, key decisions, follow-ups.
  - `tokens_used` — sum of this task's runs in `runs.json` if logged, else a rough integer estimate (see Token Estimation below).
  - `models` — which models did the work, recorded automatically when the task moves to
    `done`. Read from the session transcripts for the window between `started_at` and
    `completed_at`; empty when that window is unknown or no transcript is readable.
    Set it yourself and the automatic value will not overwrite it.

    This exists to answer a question the board could not: *which model was this task done
    with, and how did it go.* `runs.json` carries `model` but its `task_id` is populated
    on about 5% of rows, and its `ts` is a file mtime rather than a span, so a session
    that ran for hours leaves one point — joining after the fact recovers almost nothing.
  - **Append a run to `runs.json`** — `{agent, model, tokens, time_seconds, commit, ts}` for the agent that did the work (see runs.json section). Agent-agnostic: record it whether the work was done by Codex, Claude, Gemini, or any other agent.
  - Any verification notes (tests run, manual checks) belong in `details`.
- **Atomic writes**: Write to `kanban.json.tmp` first, then rename over `kanban.json`. The server does this; agents editing directly should do the same to avoid leaving the file half-written.

### Task-file storage (opt-in, per project)

A board is stored one of two ways. Every tool reads and writes through
`scripts/kanban_store.py`, so commands, the API, search, archive, `stats` and remote sync
return the same board either way.

| | single file (default) | task files |
|---|---|---|
| Active tasks | `kanban.json` → `tasks` array | `tasks/<id>.json`, one task object per file |
| `kanban.json` | the whole board | `{"version", "storage": "task-files", "next_id", "tasks": []}` |
| New ids | `431` / `hg431` | `431kqz` / `hg431kqz` |

**Why it exists.** In a single file every new task is appended at the same place and bumps
the same `next_id`, so two branches that each add a task conflict on every merge. Splitting
the file alone does not fix it — both branches mint the same number and collide on the same
file name. So on a task-file board a new id is the next number **plus a three-letter random
tail**. The number is a reading aid; the tail is what keeps ids and file names apart.
Existing ids are never rewritten — `431` stays `431`, in `tasks/431.json`.

```bash
python3 scripts/kanban_edit.py migrate --to task-files     # switch this project
python3 scripts/kanban_edit.py migrate --to single-file    # switch back, lossless
```

Rules on a task-file board:

- **Do not append to `kanban.json`.** Its `tasks` stays `[]`. A task that does land there is
  still read, and moved to its own file on the next write — but it was minted without a
  tail, which is the collision this layout removes.
- **Create with `kanban_edit.py add`** (or the API). Minting a tail by hand is how two
  sessions end up with the same one.
- **Editing one task = editing one file.** Direct edits to `tasks/<id>.json` are fine; keep
  the same field rules and write atomically.
- **`next_id` in `kanban.json` is a floor, not a counter.** It moves only when a task leaves
  the active set (archive, delete), so an archived number is not handed out again. Adding a
  task does not touch `kanban.json` at all — if it did, the conflict would come straight back.
- **Read order is by number, then id.** There is no array to keep in order.
- **A task file that does not parse is an error**, not a skipped task. A leftover merge
  marker would otherwise make a task vanish from the board without a word.
- **Cite the full id** (`#431kqz`). Two branches can both hold a `431…`.
- **Every machine that touches the project needs the updated tool first.** An older copy
  reads `kanban.json`, sees an empty board, and appends there.

Still shared, and therefore still able to conflict: `archive/YYYY-MM.json` (two branches
archiving the same month), `decisions.json`, `runs.json`.

### Task ids and the prefix

`sync.json`'s `id_prefix` is prepended to every id this machine mints (`hgB99`). The
number after it is one shared sequence — prefixed and bare ids are counted together when
the next id is chosen.

**The prefix must be unique per person *and* per machine.** Distinguishing people is not
enough: one person working from two checkouts mints from the same `next_id` in a
git-tracked file, so both machines hand out the same number. With distinct prefixes those
become `hg99` and `hgB99` — different ids, no collision. With the same prefix they are the
same id, and the board has two tasks claiming it.

```
hgA   mac-studio      hgB   macbook
```

Two things this does **not** solve, both known:

- The number itself is still minted twice, so the two boards drift on `next_id` until
  they merge. Ids stay unique, which is the invariant that matters.
- Changing a prefix does not rename past ids, and it should not. Commit messages, decision
  records and reviews cite ids by their exact text; renaming breaks those links silently.
  mac-studio minted bare `hg*` ids before 2026-09-08, so `hg92` and `hgA99` coexist on that
  board. Both are that machine's; only the prefix changed. `id_number()` reads the trailing
  number either way, so they share one sequence.

- **`depends_on`** (optional, `[id, ...]`): tasks that must be done first. The board is a
  flat list, so before this the relation could only be written in prose — 22 of 484 tasks
  across the fleet did exactly that, which people read and the board did not.

  The point is not the notation, it is the distinction: without it a blocked task and a task
  you can start right now look identical. `/context` returns a `dependencies` block with
  `blocked` (id → the deps still outstanding), `ready` (todo/backlog with nothing pending),
  `unknown_refs`, and `cycles`.

  - An **archived** dependency counts as done — archive membership is the evidence, not the
    `status` field. Skip this and every task in an old project looks blocked.
  - A **cycle** (`A → B → A`) can never finish, and a flat board says nothing about it.
    It is reported rather than enforced away.
  - An **unknown id** is reported but does *not* block. Waiting forever on something that
    does not exist is a silent stop; saying so is better than enforcing it.
- **`share`** (optional, bool): promote this task to a GitHub issue. The board is the
  record; GitHub is the public surface, and only what a person marks goes there. Absent
  means not shared — the field is never written by tooling.
- **`share_note`** (optional, str): the text published as the issue body. **A person writes
  this, for the person who will read it.** `details` is never published — it is an internal
  work report (files touched, technical decisions, follow-up notes), and publishing it
  repeats a leak this repo already caught once. But dropping it left a body carrying only
  id, phase, category and status, which tells the reader nothing about what to do; the first
  real promotion produced two such issues and they were rejected on sight. `share` says
  *whether*; this says *what*. Absent is allowed and does not block — the dry-run names the
  tasks that lack it rather than shipping a hollow issue quietly.
- **`issue`** (optional, int): the issue number this task was promoted to. Present means
  update, absent means create. Without it the same task becomes two issues.
- **Concurrent edits**: atomicity alone is not enough. Two agents that each read, modify, and
  write will have the later one silently overwrite the earlier, and both may take the same
  `next_id` — that is how ids 409 and 410 ended up on two tasks each. Git makes it worse, not
  better: two tasks at different offsets merge cleanly and one disappears from the board with
  no error. Hold a lock across the whole read-modify-write, or use the helper that does:

  ```bash
  python3 scripts/kanban_edit.py add "제목" --category infra   # 서버 없이도 안전
  python3 scripts/kanban_edit.py set 42 --status done
  ```

  It reuses the server's id allocation (prefix handling and `next_id` self-correction), reads
  the archive so an archived id is never reissued, and takes a `kanban.lock` for the duration.
  On platforms without `fcntl` the lock degrades to a no-op — pass `--require-lock` to fail
  instead of proceeding unprotected.
- **Don't reorder the file just to reorder it.** Append new tasks; sort only via `position` if needed.

### decisions.json shape and rules

```json
{
  "version": 1,
  "next_id": 3,
  "decisions": [
    {
      "id": 2,
      "title": "...",
      "why": "...",
      "revisit": "...",
      "task_id": 6,
      "phase": "PHASE_MVP02",
      "tags": [],
      "created_at": "2026-05-21T10:30:00",
      "updated_at": "2026-05-21T10:30:00"
    }
  ]
}
```

Record a decision in `decisions.json` (not in a task's `details`) when the choice is **durable** — it will outlive the task and affect future work. Rule of thumb: would a future agent reading the codebase six months from now need to know *why* this was done? If yes, it's a decision.

- Same `next_id` / `id` discipline as kanban.json.
- `task_id` links back to the kanban task that spawned the decision (nullable).
- `revisit` should describe a concrete condition that would make this decision worth re-opening.

### runs.json shape and rules (agent run usage log)

Append-only log of **who ran what, at what cost**. Agent-agnostic — any tool (Codex, Claude Code, Gemini, Cursor, …) records into the same file. `kanban.json` stays a status board; per-run usage lives here so a single task can accumulate multiple runs from different agents without overwriting.

```json
{
  "version": 1,
  "runs": [
    {
      "task_id": 6,
      "agent": "claude",
      "model": "claude-opus-4-8",
      "tokens": 4628627,
      "input_tokens": 46438,
      "output_tokens": 79449,
      "cache_read_tokens": 4111339,
      "cache_write_tokens": 391401,
      "time_seconds": null,
      "commit": "59675cc",
      "session_id": "d87cee14-...",
      "ts": "2026-06-20T14:02:00"
    }
  ]
}
```

- **Append-only.** Add a run object; never edit or delete existing entries. No `next_id` — entries are not addressed by id.
- **Required per run**: `agent` (free string: `codex` / `claude` / `gemini` / …), `tokens` (integer), `ts` (ISO-8601).
- **Optional**: `task_id` (links to a kanban task, nullable for ad-hoc runs), `model` (specific model id), token breakdown (`input_tokens` / `output_tokens` / `cache_read_tokens` / `cache_write_tokens`, else `null`), `time_seconds`, `commit` (git short SHA), `session_id` (for idempotent auto-collection).
- **`agent` is the recording dimension** — cost rates differ per agent/model, so always set it. Don't assume Claude.
- **Token breakdown drives accurate cost.** Claude runs are cache-dominated (cache reads cost ~10% of input), so a flat sum overstates cost ~7×. When the breakdown is present, cost is computed per-component (`COMPONENT_RATES` in server.py); otherwise it falls back to a blended flat rate on `tokens` (fine for Codex/Gemini single-number usage).
- **Atomic writes**: same `.tmp` + rename discipline as kanban.json.
- **Relationship to `tokens_used`**: when a task has runs logged here, set the task's `kanban.json` `tokens_used` to the **sum of that task's runs**. If no run is logged, `tokens_used` falls back to a rough estimate.

#### Auto-collection (PHASE_PMF03) — preferred over manual estimates

Real usage is captured automatically; you rarely set `tokens_used` by hand anymore.

- **Claude Code**: the `SessionEnd` hook (`vibe-harness-token-collector.sh`) parses the session transcript, sums real usage, and records one run via the shared recorder. Idempotent by `session_id`.
- **Codex / Gemini / any agent**: call the shared recorder directly with the agent's reported usage:
  ```bash
  python3 ~/.claude/hooks/vibe-harness-record-run.py \
    --agent codex --model gpt-5-codex --tokens 297469 \
    --time-seconds 737 --cwd "$PWD"
  ```
- The recorder resolves the project (cwd → git root → `projects.json`), the current `in_progress` task, and the git commit automatically; posts to the server if up, else appends to `runs.json` directly.

**Server path (optional convenience):** if `localhost:4242` is running:
- `GET  /api/{project}/runs` — list runs (`?task_id=N` to filter).
- `POST /api/{project}/runs` — append a run (`agent` required; breakdown/`session_id`/`commit`/etc. optional). Appends to `runs.json` **and** auto-syncs the linked task's `tokens_used`.
- The 📊 Stats tab shows per-agent and per-model token + cost breakdown.

Editing `runs.json` directly stays the canonical path — the server and recorder are just wrappers.

### When the user requests work

1. If a matching task isn't in kanban → create one as `todo` (or `in_progress` if starting immediately).
2. On start → set `status: "in_progress"`, set `started_at`, bump `updated_at`. Move any prior `in_progress` task owned by the current user back to `todo`.
3. On completion → record stats + details, set `status: "done"`, set `completed_at`, bump `updated_at`.

### Token estimation (for `tokens_used` on completion)

Prefer **actual** usage: if you logged a run in `runs.json`, set `tokens_used` to the sum of that task's runs. Estimate only as a fallback when no real number is available — accuracy within 2× is acceptable.

- Tool calls (Read/Edit/Bash) ≈ 2K–5K each
- Diff lines ≈ 10–20 tokens each
- Conversation turns ≈ 800 tokens each
- Quick bands: tiny (≤5 tool calls, <30 diff lines) ≈ 20K; small ≈ 50K; medium ≈ 150K; large (>30 tool calls) ≈ 400K

### On `qq` (daily wrap-up)

See **Shorthand Commands** above — `ss` / `qq` / `cc` procedures are defined there.

---
