#!/usr/bin/env python3
"""
vibe-harness-record-run.py — shared agent-run usage recorder (PHASE_PMF03)

Records one agent run into the project's runs.json (append-only). Agent-agnostic:
called by the Claude Code SessionEnd hook, or directly by a Codex/Gemini adapter.

Two input modes:
  1. --from-transcript <path>   parse a Claude Code transcript .jsonl, sum usage
  2. direct flags               --tokens / --input / --output / --cache-read / --cache-write

Resolution (shared):
  project  cwd → git root → projects.json kanban_dir match (longest match)
  task_id  the current in_progress task (this git user), else None
  commit   git rev-parse --short HEAD in cwd
  dedupe   skip if a run with the same (session_id, agent) already exists

Delivery: POST localhost:4242/api/{key}/runs if the server is up; otherwise append
to {kanban_dir}/runs.json directly (atomic) and sync the task's tokens_used. The
server is just a convenience wrapper — the JSON file is the source of record.
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.request
import urllib.error

try:
    import fcntl
except ImportError:
    # Windows has no fcntl. flock becomes a no-op - the atomic .tmp then
    # os.replace below is the real write guard, and this is a single-user
    # local file. A bare "import fcntl" here used to raise inside
    # append_direct(), which is the path taken whenever the localhost server
    # is down. The SessionEnd hook swallows stderr, so that crash recorded
    # nothing at all and said nothing: silent under-counting on every
    # Windows machine without a running server.
    class _FcntlShim:
        LOCK_EX = LOCK_UN = 0

        def flock(self, *args, **kwargs):
            pass

    fcntl = _FcntlShim()


def _runtime():
    """vibe_runtime 을 찾아 읽는다. 훅은 설치본에서 skills 디렉토리와 떨어져 산다.

    레포에서는 ../vibe_runtime.py, 설치본에서는 스킬 디렉토리에 있다. 못 찾으면
    표준 동작으로 떨어진다 — 훅이 import 하나 때문에 죽으면 수집이 통째로 멈춘다.
    """
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, os.pardir, "vibe_runtime.py"),
                 os.path.expanduser("~/.claude/skills/vibe-harness/vibe_runtime.py")):
        if os.path.isfile(cand):
            spec = importlib.util.spec_from_file_location("vh_runtime", cand)
            mod = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(mod)
            except Exception as exc:
                # 읽다 죽는 것은 없는 것과 같이 다룬다. 다음 후보로 넘어가고,
                # 없으면 아래 폴백으로 간다 — **import 하나로 수집 전체가
                # 멈추는 것보다 낫다.** 이 docstring 이 처음부터 그렇게 적혀
                # 있었는데 구현이 "파일 없음" 만 막고 있었다.
                # 조용히 떨어지면 진단이 안 된다. 폴백은 Windows 에서 원자
                # 교체가 약해지는 쪽이라, 무엇이 왜 안 잡혔는지는 남긴다.
                print(f"vibe_runtime 을 읽지 못해 표준 동작으로 간다: {cand} ({exc})",
                      file=sys.stderr)
                continue
            return mod
    return None


def _load_beside(filename, modname):
    """레포에서는 ../, 설치본에서는 스킬 디렉토리에 있는 모듈. 못 읽으면 None."""
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, os.pardir, filename),
                 os.path.join(os.path.expanduser("~/.claude/skills/vibe-harness"), filename)):
        if os.path.isfile(cand):
            try:
                spec = importlib.util.spec_from_file_location(modname, cand)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception as exc:
                print(f"{filename} 을 읽지 못했다: {cand} ({exc})", file=sys.stderr)
    return None


_VR = _runtime()
# 보드 읽기·쓰기의 정본. 훅이 `kanban.json` 을 직접 열면 작업별 파일 보드에서
# 진행 중 태스크를 못 찾아 run 이 태스크 없이 적힌다 — 토큰이 조용히 빠진다.
_STORE = _load_beside("kanban_store.py", "vh_hook_store")


def _read_board(kanban_dir):
    """보드 dict, 없거나 못 읽으면 None. 설치본이 옛 것이면 한 파일로만 읽는다."""
    try:
        if _STORE is not None:
            return _STORE.read_board(kanban_dir) if _STORE.has_board(kanban_dir) else None
        kp = os.path.join(kanban_dir, "kanban.json")
        if not os.path.exists(kp):
            return None
        with open(kp, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _write_board(kanban_dir, data):
    if _STORE is not None:
        _STORE.write_board(kanban_dir, data)
        return
    kp = os.path.join(kanban_dir, "kanban.json")
    tmp = tmp_name(kp)
    with open(tmp, "w", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
        fcntl.flock(f, fcntl.LOCK_UN)
    atomic_replace(tmp, kp)
# Windows 에서 os.replace 는 대상이 열려 있으면 거부된다. 재시도가 있는 구현을
# 쓰되, 못 찾으면 기존 동작 그대로 간다.
# **함수 없음도 파일 없음처럼 다룬다.** 훅은 `~/.claude/hooks/` 에 살고
# `vibe_runtime.py` 는 스킬 설치본으로 간다 — 갱신 경로가 둘로 갈려 있어 한쪽만
# 새 것인 상태가 정상적으로 생긴다. 옛 `vibe_runtime.py` 옆에서 `_VR.tmp_name`
# 은 AttributeError 로 죽었고, 그 자리는 import 단계라 훅이 통째로 멈췄다.
tmp_name = getattr(_VR, "tmp_name", None) or (lambda path: path + ".tmp")
atomic_replace = getattr(_VR, "atomic_replace", None) or os.replace


CONFIG_PATH = os.path.expanduser("~/.claude/skills/vibe-harness/projects.json")
SERVER = "http://localhost:4242"


def _now():
    # KST-aware ISO (…+09:00). datetime.now(KST) is correct on any host, so runs
    # recorded from a UTC cloud runner don't land in the wrong day's bucket.
    #
    # Fixed offset, not ZoneInfo("Asia/Seoul"): Windows ships no system tz database,
    # so ZoneInfo raises ZoneInfoNotFoundError unless the tzdata package happens to
    # be installed. The SessionEnd hook swallows stderr and exits 0, which turned
    # that crash into silent under-counting. KST has no DST, so nothing is lost.
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")


def _git(args, cwd):
    try:
        return subprocess.check_output(["git"] + args, cwd=cwd,
                                       stderr=subprocess.DEVNULL).decode().strip()
    except Exception:
        return ""


def _safe_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def parse_transcript(path):
    """Sum token usage across assistant messages; return (totals, model)."""
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    model = ""
    if not path or not os.path.exists(path):
        return totals, model
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            m = o.get("message") if isinstance(o, dict) else None
            if not isinstance(m, dict):
                continue
            u = m.get("usage")
            if not isinstance(u, dict):
                continue
            totals["input"] += _safe_int(u.get("input_tokens"))
            totals["output"] += _safe_int(u.get("output_tokens"))
            totals["cache_read"] += _safe_int(u.get("cache_read_input_tokens"))
            totals["cache_write"] += _safe_int(u.get("cache_creation_input_tokens"))
            if m.get("model"):
                model = m["model"]
    return totals, model


def load_projects():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def resolve_project(cwd):
    """Return (key, kanban_dir) for the project containing cwd, or (None, None)."""
    cwd = os.path.abspath(cwd or os.getcwd())
    git_root = _git(["rev-parse", "--show-toplevel"], cwd) or cwd
    best = (None, None, -1)
    for key, info in load_projects().items():
        kdir = info.get("kanban_dir", "")
        base = os.path.dirname(os.path.abspath(kdir))  # project root
        if not base:
            continue
        for cand in (git_root, cwd):
            if cand == base or cand.startswith(base + os.sep):
                if len(base) > best[2]:
                    best = (key, kdir, len(base))
    return best[0], best[1]


def resolve_task_id(kanban_dir, git_user):
    """Current in_progress task for this user (else None)."""
    data = _read_board(kanban_dir)
    if data is None:
        return None
    in_prog = [t for t in data.get("tasks", []) if t.get("status") == "in_progress"]
    if git_user:
        owned = [t for t in in_prog
                 if git_user in (t.get("assigned_to"), t.get("created_by"))]
        if owned:
            owned.sort(key=lambda t: t.get("started_at") or "", reverse=True)
            return owned[0].get("id")
    if len(in_prog) == 1:
        return in_prog[0].get("id")
    return None


def already_recorded(kanban_dir, session_id, agent):
    if not session_id:
        return False
    rp = os.path.join(kanban_dir, "runs.json")
    if not os.path.exists(rp):
        return False
    try:
        runs = json.load(open(rp, encoding="utf-8")).get("runs", [])
    except Exception:
        return False
    return any(r.get("session_id") == session_id and r.get("agent") == agent for r in runs)


def append_direct(kanban_dir, run):
    """Append run to runs.json (atomic) and sync the task's tokens_used.

    Returns True only if the run actually landed in runs.json. The caller
    prints "recorded ... via file", and that line must not appear when
    nothing was written — this hook exists to count tokens, so a silent
    over-report is worse than no line at all.
    """
    rp = os.path.join(kanban_dir, "runs.json")
    data = {"version": 1, "runs": []}
    if os.path.exists(rp):
        try:
            with open(rp, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as exc:
            # **읽기 실패에서 빈 기본값으로 이어가면 안 된다.** 아래는 이 dict 를
            # runs.json 위에 원자 교체로 덮는다 — 한 번의 읽기 실패로 기록 전체가
            # 사라진다. 이 파일은 모듈 docstring 이 "the source of record" 라고
            # 부르는 그 파일이고, 실패는 드물지 않다: 다른 프로세스가 교체 중이면
            # Windows 는 열려 있는 핸들에 PermissionError 를 낸다.
            # 두 줄 아래 kanban.json 쪽은 이미 같은 상황에서 return 한다 —
            # 같은 함수 안에서 처방이 갈라져 있었다. 한 run 을 잃는 것과
            # 전부를 잃는 것 중에서는 전자를 고른다.
            print(f"runs.json 을 읽지 못해 이번 run 을 적지 않는다: {exc}",
                  file=sys.stderr)
            return False
    data.setdefault("runs", []).append(run)
    tmp = tmp_name(rp)
    with open(tmp, "w", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
        fcntl.flock(f, fcntl.LOCK_UN)
    atomic_replace(tmp, rp)
    # sync task tokens_used = sum of its runs
    tid = run.get("task_id")
    if tid is not None:
        kd = _read_board(kanban_dir)
        if kd is None:
            # runs.json 은 이미 썼다 — 기록은 됐고 보드 합계만 못 맞춘 것이다.
            return True
        total = sum(_safe_int(r.get("tokens")) for r in data["runs"] if r.get("task_id") == tid)
        task = next((t for t in kd.get("tasks") or [] if t.get("id") == tid), None)
        if task is not None:
            task["tokens_used"] = total
            task["updated_at"] = _now()
            _write_board(kanban_dir, kd)
    return True


def post_server(key, run):
    """Try the running server first; return True on success."""
    try:
        req = urllib.request.Request(
            f"{SERVER}/api/{key}/runs", data=json.dumps(run).encode(),
            method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status in (200, 201)
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", required=True)
    ap.add_argument("--model", default="")
    ap.add_argument("--from-transcript", default="")
    ap.add_argument("--tokens", type=int, default=0)
    ap.add_argument("--input", type=int, default=0)
    ap.add_argument("--output", type=int, default=0)
    ap.add_argument("--cache-read", type=int, default=0)
    ap.add_argument("--cache-write", type=int, default=0)
    ap.add_argument("--time-seconds", type=int, default=0)
    ap.add_argument("--session-id", default="")
    ap.add_argument("--cwd", default="")
    ap.add_argument("--task-id", type=int, default=0)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    cwd = args.cwd or os.getcwd()

    breakdown = {"input": args.input, "output": args.output,
                 "cache_read": args.cache_read, "cache_write": args.cache_write}
    model = args.model
    if args.from_transcript:
        breakdown, tmodel = parse_transcript(args.from_transcript)
        model = model or tmodel
    tokens = args.tokens or (breakdown["input"] + breakdown["output"]
                             + breakdown["cache_read"] + breakdown["cache_write"])

    if tokens <= 0:
        if not args.quiet:
            print("vibe-harness: no tokens to record, skipping", file=sys.stderr)
        return 0

    key, kanban_dir = resolve_project(cwd)
    if not key:
        if not args.quiet:
            print(f"vibe-harness: no registered project for {cwd}, skipping", file=sys.stderr)
        return 0

    if already_recorded(kanban_dir, args.session_id, args.agent):
        if not args.quiet:
            print(f"vibe-harness: session {args.session_id} already recorded, skipping", file=sys.stderr)
        return 0

    git_user = _git(["config", "user.name"], cwd)
    task_id = args.task_id or resolve_task_id(kanban_dir, git_user)
    commit = _git(["rev-parse", "--short", "HEAD"], cwd)

    run = {
        "task_id": task_id,
        "agent": args.agent,
        "model": model,
        "tokens": tokens,
        "input_tokens": breakdown["input"] or None,
        "output_tokens": breakdown["output"] or None,
        "cache_read_tokens": breakdown["cache_read"] or None,
        "cache_write_tokens": breakdown["cache_write"] or None,
        "time_seconds": args.time_seconds or None,
        "commit": commit,
        "session_id": args.session_id,
        "ts": _now(),
    }

    via = "server" if post_server(key, run) else None
    if not via and append_direct(kanban_dir, run):
        via = "file"

    if not via:
        # **적지 못했으면 적었다고 말하지 않는다.** 왜 실패했는지는 append_direct 가
        # 이미 stderr 에 남겼다. 종료코드는 0 으로 둔다 — SessionEnd 훅이 0 이 아니면
        # 세션 종료가 시끄러워지고, 그러면 훅 자체가 꺼진다.
        if not args.quiet:
            print(f"vibe-harness: {args.agent} run NOT recorded "
                  f"({tokens:,} tokens) → {key}", file=sys.stderr)
        return 0

    if not args.quiet:
        print(f"vibe-harness: recorded {args.agent} run ({tokens:,} tokens) "
              f"→ {key} task={task_id} via {via}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
