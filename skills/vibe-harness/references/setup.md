# First-time setup

> Reference for the `vibe-harness` skill. Load when you need it — not at session start.

## Setup (First Time)

After installing the plugin, run the setup script to copy server files (only needed if you want the Board UI / auto-start):

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/setup.py
```

This will:
1. Copy `server.py`, `vibe_runtime.py`, `kanban_store.py`, `worker.py`, `kanban.html`, `reconcile_runs.py`, `kanban_edit.py`, `search.py`, `review_sync.py`, `enroll.py`, `gh_surface.py`, `setup.py` to `~/.claude/skills/vibe-harness/`, and copy all four skill directories to both `~/.claude/skills/` and `~/.codex/skills/`
2. Install a macOS LaunchAgent (`com.vibe-harness.server`) that auto-starts the server on login
3. Register six hooks in `~/.claude/settings.json` and copy three helper scripts to `~/.claude/hooks/`

To uninstall auto-start:
```bash
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/setup.py uninstall
```

You can skip setup entirely if you only want to edit the JSON files directly — the kanban data still lives in `{project}/vibe-harness/kanban.json` regardless.

## Moving or renaming a project directory

Background jobs hold **absolute paths** and fail silently when the directory moves.
Nothing surfaces the failure — the board keeps working, so the loss is invisible.
After a move or rename, check all four:

```bash
# 1. Server project registration (the key is derived from the directory name)
curl -X POST localhost:4242/api/projects \
  -d '{"key":"...","name":"...","kanban_dir":"<abs>/vibe-harness"}'

# 2. Periodic token reconciliation — the plist stores the old script path.
#    Re-run from the NEW location; install_reconcile.py derives the path from its own
#    file, so it repairs itself.
python3 scripts/install_reconcile.py

# 3. Confirm every job actually succeeded. A crash-looping job looks identical to a
#    healthy one in `launchctl list` unless you read the exit status.
launchctl list | grep vibe          # column 2 is the last exit status; 0 is healthy
tail -20 ~/.claude/skills/vibe-harness/reconcile.log

# 4. Redeploy, then restart — in that order. Restarting first makes launchd
#    reload the OLD code before the new files land.
python3 scripts/setup.py
launchctl kickstart -k gui/$(id -u)/com.vibe-harness.server
```

Watch for **stale jobs from an earlier install name**. A LaunchAgent whose target no
longer exists but has `KeepAlive` set will restart forever, appending the same error to
its log — one such job reached 104 MB before anyone noticed. `launchctl bootout` it and
move the plist aside.

## Detecting a project's data directory

A directory named `vibe-harness/` is not proof it belongs to this tool — the name
collides with hand-rolled coordination folders. Check for the **file**, not the
directory: `{project}/vibe-harness/kanban.json`. Registering a look-alike drops an
empty board into someone else's folder.

That file is present in both storage layouts. A board switched to task files keeps
`kanban.json` as its marker and puts the tasks in `{project}/vibe-harness/tasks/`.

## Switching a project to task-file storage

Do this when branches or parallel sessions keep conflicting on `kanban.json`. It is per
project; projects you do not switch behave exactly as before.

```bash
# 1. Every machine that works on the project: update the tool first. An older copy does
#    not know the layout and reads the switched board as empty.
python3 scripts/enroll.py --update-skill

# 2. On a clean branch of the project, with no other session mid-edit on the board:
python3 scripts/kanban_edit.py --kanban-dir <project>/vibe-harness migrate --to task-files

# 3. Check, then commit kanban.json and tasks/ together.
python3 scripts/kanban_edit.py --kanban-dir <project>/vibe-harness show <an existing id>
git -C <project> status --short vibe-harness/
```

Merge the switch before other branches add tasks. A branch cut before the switch that
appends to `kanban.json` will conflict once more when it merges; resolve by keeping the
switched `kanban.json` and re-adding that branch's tasks with `kanban_edit.py add`.

`migrate --to single-file` reverses it without loss.

## After rewriting history

A rewrite is only as complete as the refs it reached. Verify from outside, not inside:

```bash
# 1. Local refs the rewrite could not touch. Tools leave refs of their own —
#    a checkpoint ref pointing straight at a tree is skipped, not rewritten,
#    and it keeps the old blobs reachable.
git for-each-ref | grep -v refs/heads/main

# 2. Remote refs the rewrite never saw. A merged pull-request branch still
#    holds the entire pre-rewrite history until it is deleted.
git ls-remote origin

# 3. Prove it from a fresh clone. Checking the repo you rewrote in tells you
#    about that repo, not about what the world can fetch.
git clone <url> /tmp/verify && cd /tmp/verify && <your search>
```

Deleting a branch is not enough on GitHub: `refs/pull/N/head` survives branch
deletion and keeps the old commits fetchable with one command. Purging those
requires recreating the repository (or asking the host to garbage-collect).

## Running the same checks CI runs

The test suite is not the whole gate. CI also lints, and a green local `unittest` run says
nothing about that half — a lint-only failure looks exactly like a passing build until you
open the run. It happened: four commits went in with a red pipeline because ruff was not
installed locally and only the aggregate status of an *older* run was checked.

Run all of it with one command:

```bash
python3 scripts/check.py            # compile, tests, private-free, lint, coverage + floor
python3 scripts/check.py --fast     # tests only — says so, and says not to push
```

It reads the pinned tool versions **out of the workflow** rather than carrying its own, so
the two cannot drift; if the workflow is missing or its format changed it refuses instead of
guessing. Guessing would produce the one outcome worse than no check: green locally, red in
CI. Tools land in `.check-venv/` (gitignored) and are reinstalled only when the pins move.

And after pushing, check the run **for that commit** — `gh run list` shows the newest run
first, which is not necessarily yours yet.

## Project keys come from the remote, not the directory

The key is how the central store identifies a project. Directory names are not — they differ
per person and per machine, and the same repo was registered as `pante` on one machine and
`pante_bde` on another. Central de-duplication runs *within* a project while per-person totals
sum *across* projects, so the same rows under two keys are counted twice. Merging four such
pairs removed 4.69B tokens of double counting in one pass.

Fixing the central store alone does not hold: the next push recreates the stale key. The key
is minted here.

```bash
python3 scripts/enroll.py --add-project ~/dev/some-repo   # key derived from origin
python3 scripts/enroll.py --add-project chosen=~/dev/repo # explicit, when you must
python3 scripts/enroll.py --check-keys                    # report drift, change nothing
```

Two rules the tooling enforces:

- **Drift is reported, never auto-corrected.** Renaming a key severs the central history at
  that point with no way back. `--check-keys` prints and exits non-zero; a human decides.
- **One key may not point at two directories.** Worktrees share a remote, so they derive the
  same key; registering one would silently replace the main checkout and drop it from
  collection. Registration refuses instead. Register the main checkout only.

Where there is no remote (a local-only repo), the directory name is the fallback.

### What a local check still cannot tell you

`scripts/check.py` runs what CI runs, on the machine you are on. It cannot run three Python
versions, and it cannot give you a different `git config`. A test that quietly depends on the
host — `init.defaultBranch` being `main` rather than `master`, a locale, a tool on `$PATH` —
passes locally and fails there, and the local green is not wrong so much as narrow.

One such gap is closed rather than stated. `private/` is gitignored, so it exists here and
never in CI; a check that read it without a skip guard passed locally and broke all three
CI versions (2026-09-11). The `private-free` step copies the working tree without `private/`
and runs the suite again there, so that environment is reproduced instead of assumed. It is
skipped by `--fast`, which says so. The step tests the property — is the suite green without
`private/` — rather than counting guard idioms; three are already in use here, and a rule
that has to enumerate them is a rule a fourth one walks past.

That gap cannot be closed, so the check **states it every run**, under `여기서 확인하지
못한 것`, and it prints on success too — a caveat you only see when something already failed
is a caveat you never see, and the accidents happen on green. It reads the matrix and the
runner out of the workflow rather than carrying its own copy, for the same reason the pins
are read: a caveat that has drifted is not a caveat, it is a false statement. What it names:

- the Python versions CI runs that this run did not, and *your* version that CI never sees
- the runner OS, when it differs from yours
- uncommitted changes — **CI only ever sees the committed tree**, so a green local run is not
  a statement about what you are about to push
- `private/` being absent in CI, which makes some local checks skip there
- a clone that is not `aligned`. The check only *fails* on rewritten/diverged, so `behind`
  and `no-upstream` pass — green says "not diverged", never "up to date"

When a test drives `git`, set the branch name explicitly rather than inheriting the host
default; `tests/test_host_assumptions.py` enforces that one. When it drives any other tool,
ask what the host is supplying that CI will not.
