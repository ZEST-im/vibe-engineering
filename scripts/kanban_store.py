#!/usr/bin/env python3
"""kanban_store.py — 보드를 디스크에서 읽고 쓰는 **유일한** 구현.

## 왜 한 곳인가

`kanban.json` 을 여는 코드가 서버·편집기·검색·이슈 승격·훅 다섯 군데에 따로 있었다.
저장 방식을 하나 더하려면 다섯 곳을 같이 고쳐야 하고, 하나를 빠뜨리면 그쪽만 조용히
빈 보드를 본다. 그래서 경로·읽기·쓰기를 여기로 모으고 나머지는 이것을 부른다.

## 저장 방식 둘

| | 한 파일 (기본) | 작업별 파일 |
|---|---|---|
| 태스크 | `kanban.json` 의 `tasks` 배열 | `tasks/<id>.json` 하나에 태스크 하나 |
| `kanban.json` | 보드 전체 | 표식(`"storage": "task-files"`)과 번호 하한만. `tasks` 는 빈 배열 |
| 새 id | `431` / `hg431` | `431kqz` / `hg431kqz` (번호 + 무작위 꼬리) |

**전환하지 않은 보드는 예전과 바이트까지 똑같이 동작한다.** 이 도구는 여러 프로젝트가
같이 쓰고, 켜는 것은 프로젝트마다 `kanban_edit.py migrate` 로 한다.

## 작업별 파일이 푸는 문제

한 파일 방식은 새 태스크를 배열 끝에 붙이고 `next_id` 를 올린다. 두 브랜치가 각자
태스크를 더하면 **같은 줄과 같은 번호**를 건드려 병합할 때마다 충돌한다.

파일만 나누면 반만 풀린다 — 두 브랜치가 같은 번호를 발급해 같은 파일 이름으로 다시
부딪힌다. 그래서 작업별 파일 보드의 새 id 에는 무작위 꼬리가 붙는다(`mint_suffix`).
번호는 사람이 읽는 순서 힌트이고, 겹치지 않게 하는 것은 꼬리다.

읽는 쪽이 겹친 번호를 다시 매기는 방식은 버렸다. 이미 커밋·PR 에 적힌 번호가 병합
뒤에 다른 태스크를 가리키게 되고, 그건 에러 없이 일어난다.

## 작업별 파일 보드에서 `kanban.json` 을 남기는 이유

- 보드가 여기 있다는 표식이다. 훅·검색·레지스트리가 전부 이 파일의 존재로 보드를 찾는다.
- git 은 빈 디렉터리를 추적하지 않는다. 태스크를 전부 아카이브하면 `tasks/` 가 사라지고,
  표식이 디렉터리뿐이면 그 보드는 클론한 쪽에서 한 파일 방식으로 되돌아간다.
- 번호 하한(`next_id`)을 둔다. 아카이브로 빠진 번호를 다시 발급하지 않기 위해서다.
  **태스크를 더할 때는 이 파일을 건드리지 않는다** — 건드리면 충돌이 그대로 돌아온다.

## 잠금

여기는 파일 하나하나를 원자적으로 바꿀 뿐이다. 읽기-수정-쓰기 전 구간의 잠금은
부르는 쪽(`kanban_edit.kanban_lock`)이 건다. 여기서 또 걸면 같은 프로세스가 같은
잠금 파일을 두 번 잡아 멈춘다.

의존: 표준 라이브러리 + (있으면) 같은 디렉터리의 `vibe_runtime.py`.
"""
import json
import os
import re
import secrets
import sys

# `hint`·`count` 로 직접 실행된다. Windows cp949 콘솔에서 한글·대시 출력이 죽지 않게 한다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

BOARD_NAME = "kanban.json"
TASKS_DIRNAME = "tasks"
STORAGE_KEY = "storage"
SINGLE_FILE = "single-file"
TASK_FILES = "task-files"
LAYOUTS = (SINGLE_FILE, TASK_FILES)

# 꼬리에 쓰는 글자. 모음을 빼서 우연히 단어가 되지 않게 하고, 숫자와 헷갈리는 l·o 를 뺀다.
SUFFIX_ALPHABET = "bcdfghjkmnpqrstvwxz"
SUFFIX_LEN = 3

# id 끝의 번호. `hg67`·`hgB99` 처럼 접두어가 붙어도, `431kqz` 처럼 꼬리가 붙어도
# 같은 수열이다. 꼬리를 못 읽으면 `next_id` 보정이 꼬리 붙은 id 를 통째로 건너뛰어
# 이미 쓴 번호를 다시 발급한다 — 접두어에서 한 번 겪은 고장과 같은 형태다.
ID_TAIL = re.compile(r"(\d+)(?:[%s]{%d})?$" % (SUFFIX_ALPHABET, SUFFIX_LEN))


def _runtime():
    """같은 디렉터리의 vibe_runtime. 못 읽으면 None — 표준 동작으로 간다."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vibe_runtime.py")
    if not os.path.isfile(path):
        return None
    try:
        spec = importlib.util.spec_from_file_location("vh_store_runtime", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


_VR = _runtime()
# Windows 의 os.replace 는 대상이 열려 있으면 거부된다. 재시도가 있는 구현을 쓰고,
# 못 찾으면(훅만 새 것이고 설치본이 옛 것인 상태) 표준 동작으로 간다.
_tmp_name = getattr(_VR, "tmp_name", None) or (lambda path: "%s.tmp.%d" % (path, os.getpid()))
_atomic_replace = getattr(_VR, "atomic_replace", None) or os.replace


# ── 경로 ───────────────────────────────────────────

def kanban_path(kanban_dir):
    return os.path.join(kanban_dir or "", BOARD_NAME)


def tasks_dir(kanban_dir):
    return os.path.join(kanban_dir or "", TASKS_DIRNAME)


def has_board(kanban_dir):
    """여기에 보드가 있는가. 두 방식 모두 `kanban.json` 이 표식이다."""
    return os.path.isfile(kanban_path(kanban_dir))


def find_board_dir(start=None, depth=6):
    """`start` 에서 위로 올라가며 `vibe-harness/kanban.json` 을 찾는다. 없으면 None."""
    here = os.path.abspath(start or os.getcwd())
    for _ in range(depth):
        cand = os.path.join(here, "vibe-harness")
        if has_board(cand):
            return cand
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return None


# ── id ─────────────────────────────────────────────

def id_number(task_id):
    """id 에서 번호만 뽑는다. 읽을 수 없으면 None."""
    if isinstance(task_id, bool):
        return None
    if isinstance(task_id, int):
        return task_id
    match = ID_TAIL.search(str(task_id or ""))
    return int(match.group(1)) if match else None


def mint_suffix(taken=()):
    """작업별 파일 보드의 새 id 에 붙는 꼬리.

    두 브랜치가 같은 번호를 집어도 꼬리가 달라 id 와 파일 이름이 겹치지 않는다.
    둘 다 같은 꼬리를 뽑을 확률은 1/6,859 이고, 그때는 같은 파일 이름이라 git 이
    **충돌로 멈춘다** — 조용히 하나가 사라지는 쪽이 아니다.
    """
    taken = set(taken)
    while True:
        suffix = "".join(secrets.choice(SUFFIX_ALPHABET) for _ in range(SUFFIX_LEN))
        if suffix not in taken:
            return suffix


def _order_key(task):
    """디스크에 순서가 없으므로 읽을 때 정한다 — 번호, 그다음 id 문자열."""
    tid = task.get("id") if isinstance(task, dict) else None
    num = id_number(tid)
    return (0, num, str(tid)) if num is not None else (1, 0, str(tid))


def _file_stem(task_id):
    """id 를 어느 파일 시스템에서도 안전한 이름으로. 영숫자·`_`·`-` 외에는 %XX."""
    raw = "" if task_id is None else str(task_id)
    stem = re.sub(r"[^A-Za-z0-9_-]", lambda m: "%%%02X" % ord(m.group()), raw)
    return stem or "_"


def _assign_names(tasks):
    """태스크마다 파일 이름 하나. **같은 이름이 둘 나오면 뒤쪽에 `~2` 를 붙인다.**

    옛 보드에는 같은 id 가 둘인 경우가 실제로 있고, macOS·Windows 는 대소문자만
    다른 이름을 같은 파일로 본다. 그대로 쓰면 뒤의 것이 앞의 것을 덮어 태스크가
    에러 없이 사라진다.
    """
    used, out = set(), []
    for task in tasks:
        stem = _file_stem(task.get("id") if isinstance(task, dict) else None)
        name, n = stem, 1
        while name.casefold() in used:
            n += 1
            name = "%s~%d" % (stem, n)
        used.add(name.casefold())
        out.append((name + ".json", task))
    return out


# ── 디스크 ─────────────────────────────────────────

def _read_json(path):
    # 읽기까지만 열어 둔다 — Windows 에서 파싱하는 동안 상대의 교체가 거부된다.
    with open(path, "rb") as fh:
        raw = fh.read()
    return json.loads(raw.decode("utf-8"))


def _dump(doc, newline=False):
    text = json.dumps(doc, indent=2, ensure_ascii=False)
    return text + "\n" if newline else text


def _write_text(path, text):
    tmp = _tmp_name(path)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    _atomic_replace(tmp, path)


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _task_file_names(kanban_dir):
    tdir = tasks_dir(kanban_dir)
    if not os.path.isdir(tdir):
        return []
    return sorted(n for n in os.listdir(tdir)
                  if n.endswith(".json") and not n.startswith("."))


def empty_board():
    return {"version": 1, "next_id": 1, "tasks": []}


def _load_meta(kanban_dir):
    """`kanban.json` 그대로. 없으면 None."""
    path = kanban_path(kanban_dir)
    if not os.path.exists(path):
        return None
    doc = _read_json(path)
    if not isinstance(doc, dict):
        raise ValueError("%s: 보드는 JSON 객체여야 한다" % path)
    return doc


def _is_task_files(kanban_dir, meta):
    return ((meta or {}).get(STORAGE_KEY) == TASK_FILES
            or os.path.isdir(tasks_dir(kanban_dir)))


def layout(kanban_dir):
    """이 보드의 저장 방식. 표식이 있거나 `tasks/` 가 있으면 작업별 파일이다."""
    try:
        meta = _load_meta(kanban_dir)
    except (OSError, ValueError):
        meta = None
    return TASK_FILES if _is_task_files(kanban_dir, meta) else SINGLE_FILE


def _max_number(tasks):
    nums = [n for n in (id_number((t or {}).get("id")) for t in tasks or []) if n is not None]
    return max(nums) if nums else 0


def _as_int(value, default=1):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _read_task_files(kanban_dir, meta):
    tdir = tasks_dir(kanban_dir)
    tasks = []
    for name in _task_file_names(kanban_dir):
        path = os.path.join(tdir, name)
        try:
            task = _read_json(path)
        except ValueError as exc:
            # 병합 표식이 남은 파일일 수 있다. 건너뛰면 그 태스크가 조용히 사라진다.
            raise ValueError("%s: 태스크 파일을 읽지 못했다 (%s)" % (path, exc)) from exc
        if not isinstance(task, dict):
            raise ValueError("%s: 태스크 파일은 JSON 객체 하나여야 한다" % path)
        tasks.append(task)
    # 옛 버전 도구가 `kanban.json` 에 직접 붙인 태스크. 버리지 않고 함께 돌려주고,
    # 다음 쓰기에서 파일로 옮겨진다. 전환 도중에 멈춘 흔적(같은 내용)은 한 번만 센다.
    for task in (meta or {}).get("tasks") or []:
        if task not in tasks:
            tasks.append(task)
    tasks.sort(key=_order_key)

    board = {k: v for k, v in (meta or {"version": 1}).items()
             if k not in ("tasks", "next_id", STORAGE_KEY)}
    out = {}
    for key, value in board.items():
        out[key] = value
        if key == "version":
            out["next_id"] = None
    out.setdefault("version", 1)
    out[STORAGE_KEY] = TASK_FILES
    out["next_id"] = max(_as_int((meta or {}).get("next_id")), _max_number(tasks) + 1)
    out["tasks"] = tasks
    return out


def read_board(kanban_dir):
    """보드 하나. 어느 방식이든 `{"version", "next_id", "tasks", …}` 를 돌려준다.

    작업별 파일 보드에는 `"storage": "task-files"` 가 함께 온다 — id 발급이 이것을
    보고 꼬리를 붙인다. 깨진 파일은 예외로 올린다. 빈 보드로 바꿔 돌려주면 부르는
    쪽이 그것을 그대로 덮어써 기록 전체가 사라진다.
    """
    meta = _load_meta(kanban_dir)
    if _is_task_files(kanban_dir, meta):
        return _read_task_files(kanban_dir, meta)
    if meta is None:
        return empty_board()
    if "next_id" not in meta:
        meta["next_id"] = _max_number(meta.get("tasks")) + 1
    return meta


def _write_task_files(kanban_dir, data):
    tdir = tasks_dir(kanban_dir)
    os.makedirs(tdir, exist_ok=True)
    tasks = sorted(data.get("tasks") or [], key=_order_key)

    wanted = {name: _dump(task, newline=True) for name, task in _assign_names(tasks)}
    # **바뀐 파일만 쓴다.** 전부 다시 쓰면 내용이 같아도 mtime 이 움직이고, 한 태스크를
    # 고치는 동안 다른 프로세스가 고친 다른 태스크를 옛 내용으로 되돌린다.
    for name, text in wanted.items():
        path = os.path.join(tdir, name)
        if _read_text(path) != text:
            _write_text(path, text)

    # 표식과 번호 하한. **태스크를 더하는 쓰기에서는 바뀌지 않아야 한다.**
    try:
        old = _load_meta(kanban_dir)
    except ValueError:
        old = None
    floor = _as_int((old or {}).get("next_id"))
    want = _as_int(data.get("next_id"), floor)
    if want > max(floor, _max_number(tasks) + 1) or want < floor:
        # 올라가는 경우: 태스크가 아카이브로 빠져 파일만으로는 번호를 알 수 없다.
        # 내려가는 경우: 부르는 쪽이 일부러 되돌렸다(import 의 replace).
        floor = want
    meta = {}
    for key, value in data.items():
        if key in ("tasks", "next_id", STORAGE_KEY):
            continue
        meta[key] = value
        if key == "version":
            meta[STORAGE_KEY] = TASK_FILES
            meta["next_id"] = floor
    meta.setdefault("version", 1)
    meta.setdefault(STORAGE_KEY, TASK_FILES)
    meta.setdefault("next_id", floor)
    # 옛 버전 도구가 이 파일을 읽어도 죽지 않게 빈 배열을 둔다.
    meta["tasks"] = []
    text = _dump(meta, newline=True)
    if _read_text(kanban_path(kanban_dir)) != text:
        _write_text(kanban_path(kanban_dir), text)

    # 지우는 것은 맨 마지막이다. 도중에 멈춰도 태스크가 두 곳에 있을 뿐 사라지지 않는다.
    for name in _task_file_names(kanban_dir):
        if name not in wanted:
            try:
                os.remove(os.path.join(tdir, name))
            except OSError:
                pass


def write_board(kanban_dir, data):
    """보드 하나를 쓴다. 방식은 **디스크에 있는 것**을 따른다 — `data` 가 아니다.

    `data` 의 표식을 따르면, 한 파일 보드에서 읽은 dict 를 들고 있던 프로세스가
    그 사이 전환된 보드를 통째로 되돌려 쓴다.
    """
    os.makedirs(kanban_dir, exist_ok=True)
    try:
        meta = _load_meta(kanban_dir)
    except ValueError:
        meta = None
    if _is_task_files(kanban_dir, meta):
        _write_task_files(kanban_dir, data)
        return
    doc = {k: v for k, v in data.items() if k != STORAGE_KEY}
    _write_text(kanban_path(kanban_dir), _dump(doc))


def hot_bytes(kanban_dir):
    """세션마다 읽히는 태스크의 크기. 아카이브 권고가 이것을 본다."""
    if layout(kanban_dir) == TASK_FILES:
        tdir, total = tasks_dir(kanban_dir), 0
        for name in _task_file_names(kanban_dir):
            try:
                total += os.path.getsize(os.path.join(tdir, name))
            except OSError:
                pass
        return total
    try:
        return os.path.getsize(kanban_path(kanban_dir))
    except OSError:
        return 0


# ── 전환 ───────────────────────────────────────────

def migrate(kanban_dir, to):
    """저장 방식을 바꾼다. 태스크·id·번호 하한·그 밖의 최상위 키를 그대로 옮긴다.

    **잠금은 부르는 쪽이 건다**(`kanban_edit.py migrate`). 돌려주는 것은
    `{"from", "to", "tasks", "changed"}` 이다.

    도중에 멈춰도 태스크가 사라지는 순서로는 쓰지 않는다 — 새 자리에 먼저 쓰고
    옛 자리를 나중에 지운다. 그 사이에는 같은 태스크가 두 곳에 있고, 읽기는
    그것을 한 번만 센다.
    """
    if to not in LAYOUTS:
        raise ValueError("모르는 저장 방식: %r (가능: %s)" % (to, ", ".join(LAYOUTS)))
    if not has_board(kanban_dir):
        raise FileNotFoundError("kanban.json 이 없다: %s" % kanban_path(kanban_dir))
    before = layout(kanban_dir)
    data = read_board(kanban_dir)
    report = {"from": before, "to": to, "tasks": len(data.get("tasks") or []),
              "changed": before != to}
    if before == to:
        return report

    if to == TASK_FILES:
        os.makedirs(tasks_dir(kanban_dir), exist_ok=True)   # 이 순간부터 작업별 파일이다
        _write_task_files(kanban_dir, data)
        return report

    doc = {k: v for k, v in data.items() if k != STORAGE_KEY}
    _write_text(kanban_path(kanban_dir), _dump(doc))
    tdir = tasks_dir(kanban_dir)
    for name in _task_file_names(kanban_dir):
        os.remove(os.path.join(tdir, name))
    try:
        os.rmdir(tdir)
    except OSError:
        # 우리가 만들지 않은 파일이 남아 있다. 지우지 않는다 — 대신 말한다.
        # 디렉터리가 남으면 이 보드는 계속 작업별 파일로 읽힌다.
        report["leftover"] = sorted(os.listdir(tdir))
    return report


def main(argv=None):
    """`kanban_store.py hint <kanban_dir>` — 세션 시작 훅이 부른다.

    완료 태스크가 쌓였으면 `<건수>|<KB>` 한 줄, 아니면 아무것도 찍지 않는다.
    `kanban_store.py count <kanban_dir>` 는 hot 태스크 수.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] not in ("hint", "count"):
        print("usage: kanban_store.py hint|count <kanban_dir>", file=sys.stderr)
        return 2
    try:
        tasks = read_board(argv[1]).get("tasks") or []
    except (OSError, ValueError):
        return 0
    if argv[0] == "count":
        print(len(tasks))
        return 0
    done = sum(1 for t in tasks if t.get("status") == "done")
    size = hot_bytes(argv[1])
    if done >= ARCHIVE_HINT_DONE or size >= ARCHIVE_HINT_BYTES:
        print("%d|%d" % (done, size // 1024))
    return 0


# 아카이브 권고 기준. 서버(`_archive_hint`)와 세션 시작 훅이 같은 숫자를 본다.
ARCHIVE_HINT_DONE = 30
ARCHIVE_HINT_BYTES = 50 * 1024


if __name__ == "__main__":
    sys.exit(main())
