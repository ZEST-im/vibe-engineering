#!/usr/bin/env python3
"""enroll.py — 직원 머신을 토큰 사용량 수집에 등록한다.

한 사람이 여러 머신을 교차 사용하고, 여러 사람이 같은 프로젝트를 작업한다. 각 머신이
자기 transcript 를 중앙(zestim)으로 보내면 중앙에서 합산돼 대시보드에 뜬다. 이 스크립트는
그 "각 머신" 쪽 설정을 한 번에 세운다.

  python3 scripts/enroll.py --token <zestim에서 발급받은 토큰>
  python3 scripts/enroll.py --token <토큰> --machine studio-02
  python3 scripts/enroll.py --repair          # 토큰은 그대로, 에이전트 경로만 교정
  python3 scripts/enroll.py --dry-run --token t   # 무엇이 바뀌는지만 보기

owner(누가 썼는지)는 이 스크립트가 정하지 않는다. 클라이언트는 토큰만 제시하고, 중앙이
토큰으로 사람을 판정한다 — 그래서 남의 이름으로 보고할 수 없고, 퇴사 시 토큰 폐기로
즉시 끊긴다.

재실행해도 안전하다. 에이전트 Label 이 고정이라 두 번 실행해도 두 개가 되지 않고,
sync.json 의 기존 키(dashboards 등)는 보존한다.
"""
import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys

# Windows cp949 콘솔에서 '—' 같은 문자가 크래시를 낸다. 사용자가 PYTHONUTF8=1 을 손으로
# 붙여야 돌아가던 문제라 스크립트가 직접 보장한다. reconfigure 가 없으면 no-op.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

SKILL_DIR = os.path.expanduser("~/.claude/skills/vibe-harness")
SKILL_DIR_ROOT = os.path.dirname(SKILL_DIR)
# **설치 경로는 둘이다.** `setup.py` 가 `~/.claude/skills/` 와 `~/.codex/skills/`
# 양쪽에 깔기 시작했는데 여기는 Claude 쪽만 알고 있었다. 그래서 문서화된 빠른 경로
# (`--update-skill`)로 갱신하면 "N개 파일 반영" 이라고 출력되면서 **Codex 쪽은 조용히
# 낡는다.** `setup.py:36` 주석이 "같은 목록이 세 군데에 흩어져 서로 달랐다" 고 적어둔
# 바로 그 분기이며, `tests/test_skill_claims.py` 가 두 파일의 루트가 어긋나면 잡는다.
CODEX_SKILL_DIR = os.path.expanduser("~/.codex/skills/vibe-harness")
SYNC_CONFIG = os.path.join(SKILL_DIR, "sync.json")
PROJECTS_CONFIG = os.path.join(SKILL_DIR, "projects.json")
RECONCILE_LOG = os.path.join(SKILL_DIR, "reconcile.log")

AGENT_LABEL = "com.vibe-harness.reconcile"
WINDOWS_TASK_NAME = "VibeHarnessReconcile"
DEFAULT_INTERVAL = 10800          # 3시간
DEFAULT_ENDPOINT = "https://os.zest.im/api/internal/vibe-harness/sync"


# ── 설정 ─────────────────────────────────────────────

ID_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,7}$")


def merge_sync_config(existing, token, endpoint, machine=None, runs_schema=None,
                     shared_secret=None, id_prefix=None):
    """기존 sync.json 위에 등록 정보를 얹는다. 모르는 키는 건드리지 않는다.

    개인 토큰은 runs_token 에 넣는다. secret 은 스냅샷(/sync)용 프로젝트 공유 값이라
    건드리면 대시보드 동기화가 401 로 죽는다 — 실제로 한 번 깨뜨렸다.
    """
    token = str(token or "").strip()
    endpoint = str(endpoint or "").strip()
    if not token:
        raise ValueError("토큰이 비어 있다 — zestim에서 발급받은 값을 --token 으로 준다")
    if not endpoint:
        raise ValueError("endpoint 가 비어 있다")

    cfg = dict(existing or {})
    cfg["enabled"] = True
    cfg["endpoint"] = endpoint
    cfg["runs_token"] = token
    if shared_secret is not None:
        shared = str(shared_secret).strip()
        if shared:
            cfg["secret"] = shared
    if machine is not None:
        label = str(machine).strip()
        if label:
            cfg["machine"] = label
    if runs_schema is not None:
        cfg["runs_schema"] = int(runs_schema)
    if id_prefix is not None:
        prefix = str(id_prefix).strip()
        if prefix:
            # 숫자로 시작하거나 공백·구분자가 섞이면 정수 id 와 구분되지 않는다.
            if not ID_PREFIX_RE.match(prefix):
                raise ValueError(
                    "id_prefix 는 영문으로 시작하는 영숫자 1~8자다: %r" % prefix)
            cfg["id_prefix"] = prefix
    return cfg


# vibe_runtime.py 는 항상 이 파일 옆에 함께 배포된다 (SKILL_RUNTIME_FILES).
# 권한 강화 구현이 두 벌로 갈라지면 한쪽만 고쳐지고, 그게 시크릿 파일이다.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vibe_runtime import atomic_replace, restrict_to_owner, tmp_name  # noqa: E402


def write_sync_config(path, cfg):
    """시크릿이 들어가므로 소유자만 읽을 수 있게 쓴다."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = tmp_name(path)
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    # 결과를 여기서 보지 않는 것은 의도다 — `main()` 이 마지막에 **완성된 파일**로
    # 한 번 더 부르고 그 결과를 사람에게 말한다. 임시 파일의 성패를 여기서 보고해도
    # 사용자가 확인할 대상(`sync.json`)과 다르다.
    restrict_to_owner(tmp)
    atomic_replace(tmp, path)


DEFAULT_DASHBOARD = "ax-project"


def add_project_to_dashboard(sync_path, key, dashboard=DEFAULT_DASHBOARD):
    """프로젝트 키를 sync.json 의 dashboards 목록에 넣는다. 넣었으면 True.

    왜 projects.json 만으로는 안 되나 — 두 곳이 서로 다른 것을 켠다.
      projects.json          → 수집(reconcile_runs 가 훑는 대상). runs 가 중앙에 올라간다.
      sync.json.dashboards   → 대시보드 source 목록. 화면이 그 runs 를 읽는다.

    2026-09-04 실측: 박찬일의 pante_capture 는 projects.json 에만 등록돼 있어 runs
    13.7억 토큰이 중앙에 올라왔는데 sources 에 없어 통째로 안 읽혔다. 드롭다운에도 안
    나온다. 화면 어디에도 신호가 없어 본인도 관리자도 몰랐다.

    더 나쁜 건 순환이었다 — 중앙이 참가 프롬프트에 제안하는 키 목록은 sources 에서
    오므로 아직 등록되지 않은 신규 프로젝트는 그 목록에 아예 없다. 이 단계가 자동이
    아니면 신규 프로젝트는 참가 플로우로 등록될 수가 없다.

    dashboards 를 통째로 덮어쓰지 않는다(server.py configure-sync 는 덮어쓴다) —
    그 머신이 이미 밀고 있는 다른 키가 날아간다.
    """
    key = str(key or "").strip()
    if not key:
        return False
    try:
        cfg = read_json(sync_path) or {}
    except Exception as exc:
        raise SystemExit(f"sync.json 파싱 실패 — 덮어쓰지 않고 중단: {exc}") from exc
    if not isinstance(cfg, dict):
        raise SystemExit("sync.json 최상위가 object 가 아니다")

    dashboards = cfg.get("dashboards")
    if not isinstance(dashboards, dict):
        dashboards = {}
    keys = dashboards.get(dashboard)
    if not isinstance(keys, list):
        keys = []
    if key in keys:
        return False
    dashboards[dashboard] = keys + [key]
    cfg["dashboards"] = dashboards
    write_sync_config(sync_path, cfg)
    return True


def read_json(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def bootstrap_projects(path):
    """프로젝트 레지스트리가 없으면 빈 것으로 만든다. 있으면 절대 덮지 않는다."""
    if not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({}, fh, ensure_ascii=False, indent=2)
        return "created"
    try:
        read_json(path)
    except Exception as exc:
        raise SystemExit(f"projects.json 파싱 실패 — 덮어쓰지 않고 중단: {path} ({exc})") from exc
    return "kept"


def derive_project_key(repo_path):
    """프로젝트 키를 `git remote get-url origin` 의 리포 이름에서 뽑는다.

    **왜 디렉토리명이 아닌가.** 키는 중앙에서 프로젝트를 식별하는 값인데, 로컬
    디렉토리명은 사람과 머신마다 다르다. 같은 리포가 mac-studio 에서는 `pante`,
    macbook 에서는 `pante_bde` 로 등록돼 있었다. 중앙의 중복 제거는 프로젝트 **안에서만**
    돌고 인별 합계는 프로젝트를 가로질러 더하므로, 두 키에 같은 행이 있으면 그대로
    이중 계상된다. 2026-08-29 에 4쌍을 통합해 46.9억 토큰 / $8,476 을 걷어냈다.

    중앙만 고치면 다음 push 때 stale 키가 되살아난다. 키를 만드는 쪽이 여기다.

    remote 가 없으면(로컬 전용 리포, 초기화 직후) 디렉토리명으로 떨어진다.
    워크트리는 같은 remote 를 공유하므로 같은 키가 나온다 — 의도한 것이다.
    같은 리포의 워크트리는 같은 프로젝트다.
    """
    repo = os.path.abspath(os.path.expanduser(str(repo_path or "")))
    try:
        out = subprocess.run(["git", "-C", repo, "remote", "get-url", "origin"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        url = out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        url = ""
    if url:
        tail = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        name = re.sub(r"\.git$", "", tail).strip()
        if name:
            return name
    return os.path.basename(repo.rstrip(os.sep)) or None


def audit_project_keys(registry):
    """등록된 키와 remote 에서 뽑은 키가 어긋난 곳.

    **자동으로 바꾸지 않는다.** 키를 바꾸면 중앙의 이력이 그 지점에서 끊기고, 되돌릴
    방법이 없다. 알리기만 하고 판단은 사람에게 남긴다.
    """
    drift = []
    for key, meta in sorted((registry or {}).items()):
        kdir = meta.get("kanban_dir") if isinstance(meta, dict) else meta
        if not kdir:
            continue
        derived = derive_project_key(os.path.dirname(os.path.abspath(kdir)))
        if derived and derived != key:
            drift.append({"key": key, "derived": derived, "kanban_dir": kdir})
    return drift


def parse_project_arg(pair):
    """'<키>=<리포경로>' 를 쪼갠다."""
    text = str(pair or "").strip()
    if not text:
        raise ValueError("형식은 <리포경로> 또는 <키>=<리포경로> 다")
    if "=" not in text:
        # 키를 생략하면 remote 에서 뽑는다. 손으로 정하면 머신마다 갈라진다.
        derived = derive_project_key(text)
        if not derived:
            raise ValueError(f"키를 뽑지 못했다 — <키>=<리포경로> 로 지정한다: {text}")
        return derived, text
    key, path = text.split("=", 1)
    return key.strip(), path.strip()


def add_project(registry_path, key, repo_path, dry_run=False):
    """수집 대상 프로젝트를 등록한다. `dry_run` 이면 **검증만 하고 아무것도 쓰지 않는다.**

    dry_run 을 여기서 받는 이유: 호출부에서 "쓰기만 건너뛰자" 고 하면 경로 규칙
    (`<repo>/vibe-harness`, 구분자는 "/")과 검증(리포 존재, 키 중복)이 두 곳에
    갈라진다. 그러면 미리보기가 실제와 다른 값을 보여주거나, **실제 실행에서만
    나는 실패를 미리보기가 숨긴다** — 미리보기의 존재 이유와 정반대다.

    수집은 projects.json 에 등록된 프로젝트만 훑는다. 손으로 JSON 을 고치게 하면
    빠뜨리고, 빠뜨리면 조용히 0건이 된다. 키는 대시보드가 참조하는 공유 프로젝트 키를
    그대로 쓴다 — 머신마다 리포 경로는 달라도 키는 같아야 한 프로젝트로 합쳐진다.
    """
    key = str(key or "").strip()
    if not key:
        raise ValueError("프로젝트 키가 비어 있다")
    repo = os.path.abspath(os.path.expanduser(str(repo_path or "").strip()))
    if not os.path.isdir(repo):
        raise ValueError(f"리포 경로가 없다: {repo}")

    try:
        data = read_json(registry_path) or {}
    except Exception as exc:
        raise SystemExit(f"projects.json 파싱 실패 — 덮어쓰지 않고 중단: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("projects.json 최상위가 object 가 아니다")

    kdir = os.path.join(repo, "vibe-harness")
    existing = data.get(key)
    if isinstance(existing, dict):
        prev = os.path.abspath(existing.get("kanban_dir") or "")
        if prev and prev != os.path.abspath(kdir):
            # 같은 키가 다른 디렉토리를 가리키고 있다. 조용히 덮으면 앞의 프로젝트가
            # 수집에서 사라진다 — 워크트리는 remote 가 같아 같은 키가 나오므로
            # 실제로 일어나는 일이다.
            raise SystemExit(
                f"키 '{key}' 가 이미 다른 경로에 등록돼 있다.\n"
                f"  기존: {prev}\n  요청: {os.path.abspath(kdir)}\n"
                "  같은 리포의 워크트리라면 등록하지 않는다 — 본체 하나면 충분하다.\n"
                "  정말 옮기려면 projects.json 에서 기존 항목을 먼저 지운다.")
    # JSON 에는 항상 "/" 로 적는다. Windows 의 os.path.join 은 역슬래시를 주는데,
    # 그대로 넣으면 JSON 이스케이프가 필요해지고 같은 파일 안에서 머신마다 표기가
    # 갈린다. 읽는 쪽은 전부 os.path.abspath 를 거치므로 "/" 로 적어도 Windows 에서
    # 그대로 동작한다.
    entry = {"name": key, "kanban_dir": kdir.replace(os.sep, "/")}
    if dry_run:
        return entry

    data[key] = entry
    # **등록이 디렉토리를 만든다.** 예전에는 서버 시작 루프가 뒤에서 만들어 줬는데,
    # 그 루프가 지운 프로젝트까지 되살리고 있어서 없앴다(#9). 없앤 자리를 여기가
    # 받는다 — 등록은 사람이 명시적으로 하는 일이라 만들 자격이 있다.
    # 이걸 안 하면 `reconcile` 이 `runs.json` 을 쓸 때 FileNotFoundError 로 죽고,
    # 그 예외는 프로젝트 단위 가드(`except SystemExit`)에 안 걸려 **수집 전체**가 멈춘다.
    os.makedirs(kdir, exist_ok=True)
    parent = os.path.dirname(registry_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = tmp_name(registry_path)
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    atomic_replace(tmp, registry_path)
    return data[key]


# ── 스킬 설치본 갱신 ────────────────────────────────
# 서버는 레포가 아니라 설치본에서 돈다. `git pull` 만으로는 서버가 바뀌지 않는다.
#
# 설치 디렉토리에는 코드와 머신 로컬 상태가 같이 있다 — sync.json(개인 토큰),
# projects.json(수집 대상), users.json(실명 별칭), push-state.json(전송 이력). 통째로
# 덮으면 그게 날아간다. 그래서 복사는 화이트리스트다. 새 파일이 생기면 여기에 명시적으로
# 추가해야 하고, 모르는 파일은 건드리지 않는다.
#
# setup.py 는 넣지 않는다. 훅을 중복 등록한 이력이 있어 잠긴 파일이고, 설치본에 최신을
# 두면 누군가 그걸 실행하게 된다.
SKILL_CODE_FILES = (
    ("scripts/server.py", "server.py"),
    ("scripts/kanban.html", "kanban.html"),
    ("scripts/worker.py", "worker.py"),
    ("scripts/vibe_runtime.py", "vibe_runtime.py"),
    ("scripts/kanban_store.py", "kanban_store.py"),
    ("scripts/reconcile_runs.py", "reconcile_runs.py"),
    ("scripts/kanban_edit.py", "kanban_edit.py"),
    ("scripts/search.py", "search.py"),
    ("scripts/review_sync.py", "review_sync.py"),
    ("scripts/enroll.py", "enroll.py"),
    ("scripts/gh_surface.py", "gh_surface.py"),
    ("skills/vibe-harness/SKILL.md", "SKILL.md"),
)


# SKILL.md 가 `references/x.md` 꼴로 가리키는 조회 문서. 목록을 여기 손으로 또 적지
# 않는다 — SKILL.md 가 정본이고 설치가 그것을 따라간다. 두 곳에 적으면 갈라지고,
# 실제로 갈라져서 설치본에 references/ 가 통째로 없었다.
SKILL_POINTER_RE = re.compile(r"`(references/[A-Za-z0-9_./-]+)`")
SKILL_MD_REL = "skills/vibe-harness/SKILL.md"


def skill_reference_files(repo_root):
    """SKILL.md 가 가리키는 참조 문서의 상대경로. 정렬해 돌려준다."""
    md = os.path.join(repo_root, SKILL_MD_REL)
    try:
        with open(md, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return ()
    # 경로 이탈은 받지 않는다 — SKILL.md 는 신뢰하지만 규칙은 좁게 둔다.
    return tuple(sorted({rel for rel in SKILL_POINTER_RE.findall(text)
                         if ".." not in rel.split("/")}))


def _setup_module():
    """`setup.py` 를 **import 만** 한다. 실행하지 않는다.

    무엇을 설치할지는 거기 `SKILLS` 하나가 정한다. 여기 두 번째 목록을 두면 스킬을
    추가했을 때 **설치는 되는데 갱신은 안 되는** 상태가 조용히 생긴다 — 2026-09-29 에
    실제로 그랬다. 새 스킬 4종과 `vibe-debug` 가 설치본에 없는 채로 "16개 파일 반영"
    이라고만 나왔다.

    `setup.py` 는 최상위에 인코딩 설정 한 줄뿐이고 `main()` 은 `__main__` 에서만 돈다.
    그래서 import 는 훅도 자동시작도 건드리지 않는다 — 그 파일을 **실행**하면 훅이
    중복 등록된다(같은 날 실제로 그렇게 됐다).
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "vh_setup_for_enroll", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "setup.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def skill_dirs_to_install(setup_mod=None):
    """갱신 대상 스킬 디렉토리 이름. `setup.SKILLS` 가 정본이다."""
    try:
        return list((setup_mod or _setup_module()).SKILLS)
    except Exception:
        # 읽지 못하면 최소한 자기 자신은 갱신한다 — 아무것도 안 하는 것보다 낫다.
        return ["vibe-harness"]


def install_skill_dirs(repo_root, setup_mod=None):
    """스킬 디렉토리 전체를 Claude·Codex 양쪽에 반영한다.

    **`setup.py` 의 복사 함수를 그대로 쓴다.** 그것이 이미 두 가지를 정확히 한다 —
    양쪽 루트에 깔고, Codex 사본에서 `user-invocable:` 을 걷어낸다. 그게 남으면
    **Codex 가 그 스킬을 거부하는데 복사는 성공으로 출력된다.** 여기서 다시 구현하면
    그 두 가지가 조용히 빠진다.
    """
    mod = setup_mod or _setup_module()
    try:
        mod.copy_skill_files()
        return list(mod.SKILLS)
    except Exception as exc:
        print(f"  WARN 스킬 디렉토리 반영 실패: {exc}", file=sys.stderr)
        return []


def missing_installed_skills(skills_root=None, setup_mod=None):
    """설치본에 없는 스킬. "N개 반영" 만 말하고 빠진 것을 안 말하던 것이 사고의 근본이다."""
    root = skills_root or SKILL_DIR_ROOT
    out = []
    for name in skill_dirs_to_install(setup_mod):
        if not os.path.isfile(os.path.join(root, name, "SKILL.md")):
            out.append(name)
    return out


def skill_install_plan(repo_root, dest=SKILL_DIR):
    """(원본, 대상) 목록. 존재하는 것만 담는다."""
    plan = []
    for rel, name in SKILL_CODE_FILES:
        src = os.path.join(repo_root, rel)
        if os.path.exists(src):
            plan.append((src, os.path.join(dest, name)))
    skill_root = os.path.join(repo_root, os.path.dirname(SKILL_MD_REL))
    for rel in skill_reference_files(repo_root):
        src = os.path.join(skill_root, rel)
        if os.path.exists(src):
            # 경로를 유지한다. 평평하게 깔면 SKILL.md 의 경로와 어긋나 여전히 못 찾는다.
            plan.append((src, os.path.join(dest, *rel.split("/"))))
    return plan


def missing_installed_references(repo_root, dest=SKILL_DIR):
    """SKILL.md 가 가리키는데 설치본에 없는 것.

    화이트리스트를 고쳐도 이미 설치된 머신은 그대로고, 누가 파일을 지울 수도 있다.
    "N개 반영" 만 말하고 끝나면 그 상태를 알 방법이 없다.
    """
    return [rel for rel in skill_reference_files(repo_root)
            if not os.path.exists(os.path.join(dest, *rel.split("/")))]


def install_skill_files(repo_root, dest=SKILL_DIR):
    """레포의 코드를 설치본으로 반영한다. 머신 로컬 파일은 목록에 없으므로 보존된다."""
    os.makedirs(dest, exist_ok=True)
    copied = []
    for src, target in skill_install_plan(repo_root, dest):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(src, target)
        copied.append(target)
    return copied


def repo_root_of_this_script():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── 수집 에이전트 ────────────────────────────────────

def resolve_script_path():
    """이 파일 옆의 reconcile_runs.py 절대경로.

    리포 폴더명이 바뀌면 에이전트가 죽은 경로를 가리키게 된다(실제로 그렇게 터졌다).
    설치 시점의 실제 위치를 쓰고, --repair 로 언제든 다시 맞출 수 있게 한다.
    """
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "reconcile_runs.py")


def flush_dashboard_snapshot():
    """대시보드 스냅샷을 중앙으로 밀어 새 프로젝트가 source 로 올라가게 한다.

    스위치가 셋이었다. projects.json(수집) → sync.json.dashboards(대시보드 대상) →
    **실제 push**. 앞의 둘만 켜도 중앙 sources 는 그대로다 — 화면은 여전히 그 프로젝트를
    모른다. `--add-project` 는 파일만 고치고 push 를 트리거하지 않았다.

    2026-09-05 실측: 두 프로젝트를 등록했는데도 중앙 sources 가 22개 그대로여서 참가
    미완료 팝업이 계속 떴다. 수동 flush 후에야 24개가 되고 판정이 ok 로 바뀌었다.
    등록의 마지막 한 걸음을 사람이 기억해야 하면 그건 또 조용히 빠진다.

    설치본 server.py 의 `sync` 서브커맨드를 쓴다 — 서버는 리포가 아니라 설치본에서 돈다.
    실패는 치명적이지 않다(스케줄 sync 가 나중에 밀어준다). 그래서 예외를 올리지 않고
    무엇이 잘못됐는지만 알린다.
    """
    server = os.path.join(SKILL_DIR, "server.py")
    if not os.path.isfile(server):
        return False, f"설치본 server.py 를 찾지 못했다: {server}"
    try:
        out = subprocess.run([sys.executable, server, "sync"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"스냅샷 push 실행 실패: {exc}"
    if out.returncode != 0:
        return False, (out.stderr or out.stdout or "").strip() or "스냅샷 push 실패"
    return True, (out.stdout or "").strip()


SYSTEM_PYTHON = "/usr/bin/python3"


def default_agent_python(exists=os.path.exists):
    """에이전트가 쓸 인터프리터.

    reconcile_runs.py 는 stdlib 만 쓰므로 시스템 python 으로 충분하고, Homebrew python
    을 가리키면 그쪽이 업그레이드·제거될 때 수집이 조용히 멈춘다.
    """
    return SYSTEM_PYTHON if exists(SYSTEM_PYTHON) else sys.executable


def build_launchd_plist(script, log, interval=DEFAULT_INTERVAL, python=None):
    plist = {
        "Label": AGENT_LABEL,
        "ProgramArguments": [python or default_agent_python(), script, "--all", "--push"],
        "StartInterval": int(interval),
        "RunAtLoad": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }
    return plistlib.dumps(plist, sort_keys=True).decode("utf-8")


def build_schtasks_argv(script, python=None, interval=DEFAULT_INTERVAL,
                        task_name=WINDOWS_TASK_NAME):
    r"""Windows 작업 스케줄러 등록 명령.

    /F 로 같은 이름을 덮어쓴다 — launchd 의 고정 Label 과 같은 규율이라 재실행해도
    작업이 두 개가 되지 않는다. 경로에 공백이 흔하므로(C:\Program Files\...) /TR 안의
    실행 문자열은 각 경로를 따옴표로 감싼다.
    """
    py = python or default_agent_python()
    seconds = max(60, int(interval))
    if seconds % 3600 == 0:
        schedule, modifier = "HOURLY", seconds // 3600
    else:
        schedule, modifier = "MINUTE", max(1, seconds // 60)
    run = '"%s" "%s" --all --push' % (py, script)
    return ["schtasks", "/Create", "/F",
            "/SC", schedule, "/MO", str(modifier),
            "/TN", task_name, "/TR", run]


def install_windows_task(script, interval=DEFAULT_INTERVAL, dry_run=False):
    """작업 스케줄러에 수집 작업을 등록한다."""
    argv = build_schtasks_argv(script, interval=interval)
    if dry_run:
        return "would-install"
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()[-300:]
        return f"실패 — 직접 등록이 필요하다: {' '.join(argv)}\n            {detail}"
    return "installed"


def agent_needs_update(existing_text, expected_text):
    """설치된 에이전트가 원하는 것과 다른가. 없으면 당연히 다르다."""
    if existing_text is None:
        return True
    try:
        return (plistlib.loads(existing_text.encode("utf-8"))
                != plistlib.loads(expected_text.encode("utf-8")))
    except Exception:
        return existing_text.strip() != expected_text.strip()


def agent_plist_path():
    return os.path.expanduser(f"~/Library/LaunchAgents/{AGENT_LABEL}.plist")


def install_launch_agent(script, log, interval=DEFAULT_INTERVAL, dry_run=False):
    """launchd 에이전트를 설치하거나 경로를 교정한다. Label 고정이라 중복되지 않는다."""
    path = agent_plist_path()
    expected = build_launchd_plist(script, log, interval)
    existing = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            existing = fh.read()

    if not agent_needs_update(existing, expected):
        return "unchanged"
    if dry_run:
        return "would-install" if existing is None else "would-update"

    os.makedirs(os.path.dirname(path), exist_ok=True)
    if existing is not None:
        with open(path + ".bak", "w", encoding="utf-8") as fh:
            fh.write(existing)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(expected)

    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, path],
                   capture_output=True, check=False)
    loaded = subprocess.run(["launchctl", "bootstrap", domain, path],
                            capture_output=True, check=False)
    if loaded.returncode != 0:
        subprocess.run(["launchctl", "load", path], capture_output=True, check=False)
    return "installed" if existing is None else "updated"


# ── CLI ──────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(description="직원 머신을 토큰 사용량 수집에 등록")
    ap.add_argument("--token", help="zestim에서 발급받은 개인 토큰")
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--shared-secret",
                    help="스냅샷 동기화용 프로젝트 공유 secret (새 머신 최초 설정 시에만)")
    ap.add_argument("--machine", help="이 머신의 라벨 (기본: hostname)")
    ap.add_argument("--interval", type=int, default=DEFAULT_INTERVAL,
                    help="수집 주기(초). 기본 10800(3시간)")
    ap.add_argument("--runs-schema", type=int,
                    help="중앙이 일자별 스키마를 받을 준비가 된 뒤에만 2 로 켠다")
    ap.add_argument("--add-project", action="append", metavar="키=리포경로",
                    help="수집 대상 프로젝트 등록 (여러 번 지정 가능)")
    ap.add_argument("--id-prefix", metavar="접두어",
                    help="칸반 태스크 ID 접두어. **사람마다 그리고 머신마다 달라야 한다** "
                         "— 사람만 가르면 한 사람의 두 머신이 같은 id 를 발급한다 "
                         "(예: hgA = mac-studio, hgB = macbook)")
    ap.add_argument("--update-skill", action="store_true",
                    help="레포의 코드를 설치본으로 반영 (서버는 설치본에서 돈다)")
    ap.add_argument("--repair", action="store_true",
                    help="토큰 변경 없이 에이전트 경로만 교정")
    ap.add_argument("--check-keys", action="store_true",
                    help="등록된 키와 git remote 에서 뽑은 키가 어긋난 곳을 보고한다 "
                         "(바꾸지는 않는다 — 키는 되돌릴 수 없다)")
    ap.add_argument("--dry-run", action="store_true", help="변경 없이 계획만 출력")
    a = ap.parse_args(argv)

    if a.check_keys:
        try:
            registry = read_json(PROJECTS_CONFIG) or {}
        except Exception as exc:
            raise SystemExit(f"projects.json 파싱 실패: {exc}") from exc
        drift = audit_project_keys(registry)
        if not drift:
            print("키 드리프트 없음 — 등록 %d개 전부 remote 와 일치" % len(registry))
            return 0
        print("키 드리프트 %d건 — 머신마다 다른 키로 보내면 인별 합계가 이중 계상된다:"
              % len(drift))
        for row in drift:
            print(f"  등록 '{row['key']}'  vs  remote '{row['derived']}'")
            print(f"    {row['kanban_dir']}")
        print("\n자동으로 바꾸지 않는다 — 키를 바꾸면 중앙 이력이 끊기고 되돌릴 수 없다.")
        print("통합하려면 중앙에서 두 키의 run 을 합친 뒤 여기 등록을 정리한다.")
        return 1

    if not a.repair and not a.token and not a.add_project and not a.update_skill:
        ap.error("--token 이 필요하다 (또는 --repair / --add-project / "
                 "--update-skill / --check-keys)")

    # 코드 반영은 다른 단계와 독립이다. 서버가 최신이어야 나머지가 의미를 갖는다.
    if a.update_skill:
        repo = repo_root_of_this_script()
        if a.dry_run:
            plan = skill_install_plan(repo)
            print("skill     : %d개 파일 반영 예정" % len(plan))
            for _src, dest in plan:
                # basename 만 찍으면 references/ 하위가 평평해 보인다 — 그래서
                # 설치본에 그 디렉토리가 없는 것을 아무도 눈치채지 못했다.
                print("            %s" % os.path.relpath(dest, SKILL_DIR))
            print("            스킬 %d종: %s"
                  % (len(skill_dirs_to_install()), ", ".join(skill_dirs_to_install())))
        else:
            copied = install_skill_files(repo)
            print("skill     : %d개 파일 반영 → %s" % (len(copied), SKILL_DIR))
            # Codex 설치본이 있으면 같이 갱신한다. **없으면 만들지 않는다** —
            # Codex 를 안 쓰는 머신에 디렉토리를 만들어 두면 그것이 죽은 설치가 된다.
            if os.path.isdir(CODEX_SKILL_DIR):
                codex = install_skill_files(repo, dest=CODEX_SKILL_DIR)
                print("            %d개 파일 반영 → %s" % (len(codex), CODEX_SKILL_DIR))
            print("            머신 로컬(sync.json·projects.json·users.json)은 보존됐다")

            # **스킬 디렉토리도 반영한다.** 예전에는 `vibe-harness` 하나만 갱신해서,
            # 새로 머지한 스킬이 설치본에 없는 채로 "N개 파일 반영" 만 나왔다.
            # 그것들을 깔던 것은 `setup.py` 뿐인데 그 파일을 실행하면 훅이 중복 등록된다.
            names = install_skill_dirs(repo)
            if names:
                print("            스킬 %d종 반영 (Claude·Codex): %s"
                      % (len(names), ", ".join(names)))

            # 반영한 것만 말하고 끝내면 빠진 것을 알 방법이 없다.
            missing = missing_installed_references(repo)
            if missing:
                print("            ⚠ SKILL.md 가 가리키는데 설치본에 없다: %s"
                      % ", ".join(missing))
            absent = missing_installed_skills()
            if absent:
                print("            ⚠ 설치되지 않은 스킬: %s" % ", ".join(absent))

    if a.update_skill and not a.token and not a.repair and not a.add_project:
        print("\n확인:  python3 %s --all --dry-run" % resolve_script_path())
        return 0

    # 프로젝트 등록만 하는 경우 — 토큰 없이도 쓸 수 있다
    if a.add_project and not a.token and not a.repair:
        changed_dashboard = False
        for pair in a.add_project:
            key, repo = parse_project_arg(pair)
            info = add_project(PROJECTS_CONFIG, key, repo)
            print(f"projects  : {key} → {info['kanban_dir']}")
            # 수집(projects.json)과 대시보드 노출(sync.json)은 서로 다른 스위치다.
            # 둘 다 켜야 한다 — 하나만 켜면 사용량이 올라가는데 화면에는 없다.
            if add_project_to_dashboard(SYNC_CONFIG, key):
                changed_dashboard = True
                print(f"dashboard : {key} → {DEFAULT_DASHBOARD} 목록에 추가")
        if changed_dashboard:
            # 파일만 고치면 중앙 sources 는 그대로다 — 화면은 여전히 모른다.
            ok, detail = flush_dashboard_snapshot()
            print("snapshot  : %s" % ("중앙에 반영됨" if ok else f"push 실패 — {detail}"))
        print("\n확인:  python3 %s --all --dry-run" % resolve_script_path())
        return 0

    print(f"skill dir : {SKILL_DIR}")

    # 1) 프로젝트 레지스트리
    if a.dry_run:
        print(f"projects  : {'있음' if os.path.exists(PROJECTS_CONFIG) else '없음 → 생성 예정'}")
    else:
        print(f"projects  : {bootstrap_projects(PROJECTS_CONFIG)}")

    # 2) sync.json
    if a.repair and not a.token:
        print("sync.json : 유지 (--repair)")
    else:
        try:
            existing = read_json(SYNC_CONFIG) or {}
        except Exception as exc:
            raise SystemExit(f"sync.json 파싱 실패 — 덮어쓰지 않고 중단: {exc}") from exc
        cfg = merge_sync_config(existing, a.token, a.endpoint,
                                machine=a.machine, runs_schema=a.runs_schema,
                                shared_secret=a.shared_secret, id_prefix=a.id_prefix)
        if a.dry_run:
            preview = dict(cfg)
            for masked in ("secret", "runs_token"):
                if masked in preview:
                    preview[masked] = "***"
            print(f"sync.json : 예정 → {json.dumps(preview, ensure_ascii=False)}")
        else:
            write_sync_config(SYNC_CONFIG, cfg)
            print(f"sync.json : 기록 (0600) — machine={cfg.get('machine') or 'hostname'}"
                  f", id_prefix={cfg.get('id_prefix') or '(없음 → 정수 발급)'}")

    # 2.5) 프로젝트 등록 — 수집(projects.json) + 대시보드 노출(sync.json) 둘 다
    #
    # **이 절만 `--dry-run` 을 보지 않고 있었다.** main() 의 다른 단계는 전부 보는데
    # 여기만 빠져서, 미리보기라고 부른 실행이 파일 둘(projects.json·sync.json)을 쓰고
    # `flush_dashboard_snapshot()` 으로 **중앙 서버까지 밀었다.** 예상 못 한 쓰기보다
    # 예상 못 한 네트워크 전송이 더 나쁘다 — 되돌릴 자리가 이 머신이 아니다.
    dashboard_changed = False
    for pair in (a.add_project or []):
        key, repo = parse_project_arg(pair)
        info = add_project(PROJECTS_CONFIG, key, repo, dry_run=a.dry_run)
        if a.dry_run:
            print(f"projects  : 예정 → {key} = {info['kanban_dir']}")
            print(f"dashboard : 예정 → {key} 를 {DEFAULT_DASHBOARD} 목록에"
                  " (이미 있으면 그대로)")
            continue
        print(f"projects  : {key} → {info['kanban_dir']}")
        if add_project_to_dashboard(SYNC_CONFIG, key):
            dashboard_changed = True
            print(f"dashboard : {key} → {DEFAULT_DASHBOARD} 목록에 추가")
    if dashboard_changed:
        ok, detail = flush_dashboard_snapshot()
        print("snapshot  : %s" % ("중앙에 반영됨" if ok else f"push 실패 — {detail}"))

    # 3) 수집 에이전트
    script = resolve_script_path()
    if not os.path.isfile(script):
        raise SystemExit(f"reconcile_runs.py 를 찾지 못했다: {script}")
    if sys.platform == "darwin":
        result = install_launch_agent(script, RECONCILE_LOG, a.interval, dry_run=a.dry_run)
    elif os.name == "nt":
        result = install_windows_task(script, a.interval, dry_run=a.dry_run)
    else:
        result = (f"{sys.platform} 는 자동 등록 미지원 — "
                  f"`{sys.executable} {script} --all --push` 를 "
                  f"{a.interval}초 간격으로 직접 걸어야 한다")
    print(f"agent     : {result} → {script}")

    if os.name == "nt" and not a.dry_run and os.path.exists(SYNC_CONFIG):
        # **결과를 보고 적는다.** 예전에는 이 줄이 무조건 나왔다 — icacls 가 0 이
        # 아닌 코드로 끝나도, USERNAME/USER 가 비어 icacls 를 **아예 실행하지
        # 않아도** "남겼다" 고 말했다. 그 파일에는 개인 토큰이 들어 있다.
        # 잠기지 않았는데 잠갔다고 말하면 사용자가 확인할 이유를 잃는다.
        #
        # 여기서 한 번 더 부르는 이유: sync.json 을 쓰는 경로가 둘이라
        # (`--token` 갱신, `--add-project` 의 대시보드 등록) 어느 쪽이 돌았는지
        # 세는 것보다 지금 상태를 다시 확인하는 쪽이 짧고 정확하다. 멱등이다.
        if restrict_to_owner(SYNC_CONFIG):
            print("권한      : Windows 는 모드 비트가 없어 icacls 로 sync.json 의 상속을"
                  " 끊고 현재 계정만 남겼다. SYSTEM·Administrators 는 남는다(POSIX 의 root 와 같다).")
        else:
            print("권한      : WARN sync.json 의 ACL 을 좁히지 못했다 — 상속 권한 그대로다."
                  " 개인 토큰이 든 파일이니 직접 확인한다:")
            print('            icacls "%s"' % SYNC_CONFIG)

    print("\n확인:  python3 %s --all --dry-run" % script)
    return 0


if __name__ == "__main__":
    sys.exit(main())
