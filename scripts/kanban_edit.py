#!/usr/bin/env python3
"""kanban.json 을 서버 없이 안전하게 고친다.

## 왜 필요한가

규약은 **에이전트가 kanban.json 을 직접 편집하는 것**을 기본 경로로 정한다. 서버는
편의 래퍼일 뿐이고 꺼져 있어도 정상이다. 그런데 그 기본 경로가 서버 경로보다 약했다.

- 서버 쓰기는 tmp + fsync + `os.replace` 로 원자적이다. 직접 편집은 truncate-then-write 라
  **읽는 쪽이 반쪽짜리 파일을 본다.** 실측 중 109,409B 로 파싱 실패했다가 곧 정상이 된
  적이 있다 — 손상이 아니라 부분 읽기였다.
- 원자성만으로는 부족하다. 두 에이전트가 각자 읽고 각자 쓰면 **나중에 쓴 쪽이 앞의 것을
  덮는다.** 같은 `next_id` 를 둘 다 집어 id 가 겹친다. impactbook 의 409·410 이 그 결과였고,
  git 은 파일의 다른 위치에 있는 두 태스크를 조용히 둘 다 머지한다.

그래서 필요한 것은 원자적 쓰기 **더하기** 읽기-수정-쓰기 전 구간의 잠금이다.

## 무엇을 재사용하는가

id 발급은 `server.py` 의 `_mint_id` 를 그대로 쓴다. 접두어 처리와 "next_id 가 실제
최대값보다 뒤처져 있으면 맞춘다"는 교정이 거기 있고, 여기서 다시 구현하면 두 경로가
조용히 갈라진다 — 이 레포가 이미 세 번 겪은 실패 방식이다.

## 한계 (숨기지 않는다)

`fcntl` 이 없는 환경(Windows)에서는 잠금이 no-op 이 된다. 원자적 교체는 그대로 동작하므로
**부분 읽기는 막지만 동시 편집의 갱신 유실은 막지 못한다.** `--require-lock` 을 주면
잠글 수 없을 때 진행하지 않고 실패한다.

    python3 scripts/kanban_edit.py add "제목" --category infra
    python3 scripts/kanban_edit.py set 42 --status done --details "..."
    python3 scripts/kanban_edit.py show 42

## 저장 방식 전환

보드는 한 파일(`kanban.json`, 기본)이거나 작업별 파일(`tasks/<id>.json`)이다. 읽고 쓰는
구현은 `kanban_store.py` 하나이고, 여기의 add·set·show 는 어느 쪽인지 모른 채 돈다.
여러 브랜치가 같은 보드에 태스크를 더해 병합이 매번 충돌하는 프로젝트는 이렇게 옮긴다.

    python3 scripts/kanban_edit.py migrate --to task-files
    python3 scripts/kanban_edit.py migrate --to single-file     # 되돌리기
"""
import argparse
import contextlib
import importlib.util
import json
import os
import sys
import time

# Force UTF-8 console I/O so non-ASCII output (em-dash, Korean) survives on
# Windows cp949 terminals. No-op where reconfigure is unavailable/unneeded.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


try:
    import fcntl
    HAVE_FLOCK = True
except ImportError:  # Windows
    fcntl = None
    HAVE_FLOCK = False

try:
    import msvcrt          # Windows 표준 모듈. POSIX 에는 없다
except ImportError:
    msvcrt = None

# 어느 쪽이든 프로세스 간 배타 잠금을 걸 수 있는가.
HAVE_LOCK = HAVE_FLOCK or msvcrt is not None


# Windows 에는 fcntl 이 없다. 그동안 잠금을 그냥 포기했고, 그 결과 병렬 편집에서
# 갱신이 유실됐다 (테스트에서 12개 중 1개만 살아남았다). msvcrt 는 Windows 표준
# 모듈이라 이걸 쓰면 런타임 의존성은 여전히 0이다.
def _lock_exclusive(fh, timeout=30.0):
    if fcntl is not None:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return
    if msvcrt is None:
        return
    # msvcrt 에는 쓸 만한 "기다리는 잠금"이 없다. LK_LOCK 은 1초 간격으로 10번만
    # 재시도하고 포기하므로 짧은 편집이 여러 개 겹치면 그냥 실패한다. 직접 돈다.
    deadline = time.monotonic() + timeout
    while True:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _lock_release(fh):
    if fcntl is not None:
        fcntl.flock(fh, fcntl.LOCK_UN)
        return
    if msvcrt is None:
        return
    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        # 이미 풀렸거나 핸들이 닫히는 중이다. 여기서 예외를 올리면 원래 작업의
        # 예외를 덮어써 원인을 잃는다.
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
LOCK_NAME = "kanban.lock"


def _server():
    """server.py 를 모듈로 읽는다. id 발급·읽기·쓰기를 한 구현으로 유지한다."""
    sys.path.insert(0, HERE)
    spec = importlib.util.spec_from_file_location("vh_server_edit",
                                                  os.path.join(HERE, "server.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("vh_server_edit", mod)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def kanban_lock(kanban_dir, require=False, timeout_note=True):
    """읽기-수정-쓰기 전 구간을 감싸는 프로세스 간 잠금.

    쓰기만 원자적으로 해서는 갱신 유실을 못 막는다. 읽은 뒤 쓰기까지가 한 구간이어야 한다.
    """
    os.makedirs(kanban_dir, exist_ok=True)
    path = os.path.join(kanban_dir, LOCK_NAME)
    if not HAVE_LOCK:
        if require:
            raise SystemExit(
                "이 환경에는 fcntl 도 msvcrt 도 없어 파일 잠금을 걸 수 없다.\n"
                "  원자적 교체는 되지만 동시 편집의 갱신 유실은 막지 못한다.\n"
                "  --require-lock 없이 실행하면 잠금 없이 진행한다.")
        yield None
        return
    fh = open(path, "a+", encoding="utf-8")
    try:
        _lock_exclusive(fh)
        yield fh
    finally:
        # 예외로 빠져나가도 반드시 푼다. 안 그러면 다음 편집이 영영 막힌다.
        try:
            _lock_release(fh)
        finally:
            fh.close()


def archived_ids(kanban_dir):
    """아카이브된 태스크 id. next_id 계산에 넣지 않으면 아카이브된 번호를 재사용한다."""
    adir = os.path.join(kanban_dir, "archive")
    out = []
    if not os.path.isdir(adir):
        return out
    for name in sorted(os.listdir(adir)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(adir, name), encoding="utf-8") as fh:
                doc = json.load(fh)
        except (ValueError, OSError):
            continue
        for t in doc.get("tasks") or []:
            out.append(t.get("id"))
    return out


def _numeric(ids):
    out = []
    for i in ids:
        try:
            out.append(int(i))
        except (TypeError, ValueError):
            continue
    return out


def add_task(kanban_dir, fields, require_lock=False):
    srv = _server()
    with kanban_lock(kanban_dir, require=require_lock):
        data = srv._read_kanban(kanban_dir)
        # 아카이브까지 본다. kanban 만 보면 아카이브된 id 를 다시 발급할 수 있다.
        arch = _numeric(archived_ids(kanban_dir))
        if arch:
            data["next_id"] = max(int(data.get("next_id") or 1), max(arch) + 1)
        data, task = srv._new_task(data, fields)
        srv._write_kanban(kanban_dir, data)
    return task


def set_task(kanban_dir, task_id, fields, require_lock=False):
    srv = _server()
    with kanban_lock(kanban_dir, require=require_lock):
        data = srv._read_kanban(kanban_dir)
        target = None
        for t in data.get("tasks") or []:
            if str(t.get("id")) == str(task_id):
                target = t
                break
        if target is None:
            raise SystemExit(f"태스크 {task_id} 없음")
        given = {k: v for k, v in fields.items() if v is not None}
        # **전이는 서버와 같은 경로로.** 예전에는 필드를 직접 대입해서, `--status done`
        # 으로 닫으면 `completed_at` 이 비고 어느 모델이 했는지도 남지 않았다.
        # 규칙을 두 곳에 두면 갈라진다 — 실제로 갈라져 있었다.
        srv._update_task(target, given, kanban_dir=kanban_dir)
        # **모르는 필드는 그대로 받는다.** `_update_task` 는 화이트리스트라 버리는데,
        # `gh_surface` 가 이슈 번호를 여기로 적어 중복 생성을 막는다. 전이 처리를
        # 합치면서 이 성질을 잃으면 같은 이슈가 계속 다시 만들어진다 — 한 번 깨뜨렸다.
        for k, v in given.items():
            if k not in srv.TASK_FIELDS:
                target[k] = v
        srv._write_kanban(kanban_dir, data)
    return target


def show_task(kanban_dir, task_id, with_links=True):
    """태스크 하나. **이걸 다루는 결정도 함께 돌려준다.**

    저장된 링크는 결정 → 태스크 한 방향뿐이라(`task_id`), 태스크에서 거꾸로 물으려면
    결정 전체를 훑어야 했다. 역방향 필드를 만들지 않고 **계산한다** — 두 방향을 사람이
    맞춰 쓰면 반드시 갈라지고, 갈라진 링크는 없는 링크보다 나쁘다.

    서버를 거치지 않는다. "서버가 꺼져 있어도 정상"이 규정이므로 링크 조회도 그래야 한다.
    """
    srv = _server()
    data = srv._read_kanban(kanban_dir)
    hot = data.get("tasks") or []
    archived = srv._list_archives(kanban_dir)
    # **아카이브까지 본다.** 2,141건 중 대부분이 아카이브에 있고, "이 태스크에 관해
    # 뭘 결정했지"는 대개 지난 일에 대한 질문이다. hot 만 보면 링크 조회가 반쪽이다.
    for t in hot + archived:
        if str(t.get("id")) == str(task_id):
            if not with_links:
                return t
            decisions = srv._read_decisions(kanban_dir).get("decisions") or []
            ids = {str(x.get("id")) for x in hot + archived}
            out = dict(t)
            out["links"] = srv.task_link_report(t, decisions, ids)["decisions"]
            return out
    raise SystemExit(f"태스크 {task_id} 없음")


def migrate_board(kanban_dir, to, require_lock=False):
    """저장 방식을 바꾼다. 읽기부터 옛 자리를 지우기까지가 한 잠금 구간이다.

    잠금 없이 옮기면, 옮기는 사이에 들어온 편집이 옛 자리에 쓰이고 곧바로 지워진다.
    """
    srv = _server()
    with kanban_lock(kanban_dir, require=require_lock):
        try:
            return srv._STORE.migrate(kanban_dir, to)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"전환하지 못했다: {exc}") from exc


def _resolve_dir(arg):
    if arg:
        return os.path.abspath(arg)
    found = _server()._STORE.find_board_dir(os.getcwd())
    if found:
        return found
    raise SystemExit("kanban.json 을 찾지 못했다 — --kanban-dir 로 지정한다")


def main(argv=None):
    ap = argparse.ArgumentParser(description="kanban.json 안전 편집 (서버 불필요)")
    ap.add_argument("--kanban-dir")
    ap.add_argument("--require-lock", action="store_true",
                    help="잠글 수 없으면 진행하지 않고 실패한다")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="태스크 추가")
    a.add_argument("title")
    for f in ("category", "status", "phase", "details", "assigned_to", "created_by", "priority"):
        a.add_argument("--" + f.replace("_", "-"), dest=f)

    s = sub.add_parser("set", help="태스크 수정")
    s.add_argument("task_id")
    for f in ("title", "category", "status", "phase", "details",
              "assigned_to", "priority"):
        s.add_argument("--" + f.replace("_", "-"), dest=f)
    # **숫자로 받는다.** argparse 기본은 문자열이라 `--lines-added 198` 이 `"198"` 로
    # 들어갔고, 보드의 변경량 막대는 `a + r` 로 폭을 구한다 — 문자열이면 그게
    # 덧셈이 아니라 이어붙이기(`"198"+"2" = "1982"`)가 되어 막대가 10배 작게 그려진다.
    # 보드에서 티가 안 나는 종류의 고장이라 데이터가 조용히 섞인다.
    for f in ("lines_added", "lines_removed"):
        s.add_argument("--" + f.replace("_", "-"), dest=f, type=int)

    sh = sub.add_parser("show", help="태스크 출력")
    sh.add_argument("task_id")

    m = sub.add_parser("migrate", help="저장 방식 전환 (한 파일 ↔ 작업별 파일)")
    m.add_argument("--to", required=True, choices=("task-files", "single-file"),
                   help="task-files: tasks/<id>.json 로 나눈다 · single-file: kanban.json 하나로 되돌린다")

    a_ = ap.parse_args(argv)
    kdir = _resolve_dir(a_.kanban_dir)

    if a_.cmd == "migrate":
        report = migrate_board(kdir, a_.to, require_lock=a_.require_lock)
        print(json.dumps(report, ensure_ascii=False))
        return 0

    if a_.cmd == "add":
        fields = {k: v for k, v in vars(a_).items()
                  if k not in ("cmd", "kanban_dir", "require_lock") and v is not None}
        task = add_task(kdir, fields, require_lock=a_.require_lock)
        print(json.dumps({"id": task["id"], "title": task["title"]}, ensure_ascii=False))
    elif a_.cmd == "set":
        fields = {k: v for k, v in vars(a_).items()
                  if k not in ("cmd", "kanban_dir", "require_lock", "task_id")}
        task = set_task(kdir, a_.task_id, fields, require_lock=a_.require_lock)
        print(json.dumps({"id": task["id"], "status": task.get("status")}, ensure_ascii=False))
    else:
        print(json.dumps(show_task(kdir, a_.task_id), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
