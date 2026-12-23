#!/usr/bin/env python3
"""
Vibe Engineering Setup — Copy server files to ~/.claude/skills/vibe-harness/ and install launchd agent
"""
import os
import re
import shutil
import stat
import subprocess
import sys

import json

# Force UTF-8 console I/O so non-ASCII output (em-dash, Korean) survives on
# Windows cp949 terminals. No-op where reconfigure is unavailable/unneeded.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


DEST = os.path.expanduser("~/.claude/skills/vibe-harness")
SRC = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
PLIST_NAME = "com.vibe-harness.server.plist"
LAUNCH_AGENTS = os.path.expanduser("~/Library/LaunchAgents")
WINDOWS_SERVER_TASK = "VibeHarnessServer"
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SETTINGS_PATH = os.path.expanduser("~/.claude/settings.json")
HOOKS_DIR = os.path.expanduser("~/.claude/hooks")
REPO_URL = "https://raw.githubusercontent.com/ZEST-im/vibe-engineering/main"

SKILLS_ROOT = os.path.expanduser("~/.claude/skills")
CODEX_SKILLS_ROOT = os.path.expanduser("~/.codex/skills")

# 설치본이 갖춰야 할 런타임 파일. **이 목록이 정본이다.**
# 같은 목록이 세 군데(로컬 복사·원격 업그레이드·enroll --update-skill)에 흩어져 있었고
# 서로 달랐다. 로컬 복사에서 reconcile_runs.py 가 빠져 있어, setup.py 로만 설치한
# 머신은 수집기가 아예 없는 채로 남았다 — 실제로 그 상태를 만났다.
# tests/test_skill_claims.py 가 세 목록의 일치를 강제한다.
SKILL_RUNTIME_FILES = (
    "server.py",
    "vibe_runtime.py",
    "kanban_store.py",
    "worker.py",
    "kanban.html",
    "reconcile_runs.py",
    "kanban_edit.py",
    "search.py",
    "review_sync.py",
    "enroll.py",
    "gh_surface.py",
    "setup.py",
)

# 설치 대상 스킬 디렉토리 — repo skills/<name>/SKILL.md 가 원본
SKILLS = ["vibe-harness", "vibe-planning", "vibe-design", "vibe-review", "vibe-debug",
          "vibe-architect", "vibe-sa", "vibe-aa", "vibe-da", "vibe-ta"]
# 언인스톨 시 디렉토리째 지워도 되는 스킬
# (vibe-harness 는 projects.json/server.log 가 함께 살아서 제외)
# **`SKILLS` 에서 파생한다.** 손으로 적힌 두 번째 목록이었고, 스킬을 하나 더하면
# 설치는 되는데 제거는 안 되는 상태가 조용히 생긴다 — 설치 파일 목록이 세 군데로
# 갈렸던 것과 같은 사고다. `vibe-harness` 만 뺀다: 거기에 `projects.json` 과
# 서버 로그가 같이 살아서, 제거하면 사용자의 프로젝트 등록이 함께 사라진다.
REMOVABLE_SKILLS = [name for name in SKILLS if name != "vibe-harness"]

def hook_cmd(name):
    """settings.json 에 적을 훅 명령 경로.

    Claude Code 는 Windows 에서도 훅 명령을 bash 에 넘긴다. bash 에서 역슬래시는
    이스케이프라 역슬래시 경로가 `C:Userskimyh...` 로 먹히고, 훅 5개가
    전부 "No such file or directory" 로 죽었다. 슬래시는 Windows API 도 받으므로
    양쪽에서 그대로 통한다.
    """
    return os.path.join(HOOKS_DIR, name).replace("\\", "/")


# Hook definitions: (src_name, event, entry_dict)
HOOKS = [
    (
        "vibe-harness-scope-guard.sh",
        "PreToolUse",
        {
            "matcher": "Edit|Write",
            "hooks": [{"type": "command", "command": hook_cmd("vibe-harness-scope-guard.sh")}],
            "_id": "vibe-harness-scope-guard",
        },
    ),
    (
        "vibe-harness-ui-copy-guard.sh",
        "PreToolUse",
        {
            "matcher": "Edit|Write|MultiEdit",
            "hooks": [{"type": "command", "command": hook_cmd("vibe-harness-ui-copy-guard.sh")}],
            "_id": "vibe-harness-ui-copy-guard",
        },
    ),
    (
        "vibe-harness-review.sh",
        "PostToolUse",
        {
            "matcher": "Bash",
            "hooks": [{"type": "command", "command": hook_cmd("vibe-harness-review.sh")}],
            "_id": "vibe-harness-code-review",
        },
    ),
    (
        "vibe-harness-session-start.sh",
        "SessionStart",
        {
            "hooks": [{"type": "command", "command": hook_cmd("vibe-harness-session-start.sh")}],
            "_id": "vibe-harness-session-start",
        },
    ),
    (
        "vibe-harness-stop-gate.sh",
        "Stop",
        {
            "hooks": [{"type": "command", "command": hook_cmd("vibe-harness-stop-gate.sh")}],
            "_id": "vibe-harness-stop-gate",
        },
    ),
    (
        "vibe-harness-token-collector.sh",
        "SessionEnd",
        {
            "hooks": [{"type": "command", "command": hook_cmd("vibe-harness-token-collector.sh")}],
            "_id": "vibe-harness-token-collector",
        },
    ),
]

# `_id` 는 여전히 적지만 **그것에 기대지 않는다** — 아래 `is_owned_command` 참고.
# 적는 이유는 이 키로만 알아보는 예전 setup.py 가 다른 머신에 남아 있어서다.
HOOK_IDS = {entry["_id"] for _, _, entry in HOOKS}

# 예전 버전이 설치했고 지금은 안 쓰는 훅. 재설치·제거가 등록과 파일을 함께 걷어낸다.
# `vibekanban-review.sh` 는 2026-03 첫 리뷰 훅이다. 리네이밍 뒤에도 등록이 남아
# push 할 때마다 `vibe-harness-review.sh` 와 함께 리뷰 지시가 두 번 나왔다.
LEGACY_HOOK_SCRIPTS = ("vibekanban-review.sh",)

OWNED_HOOK_SCRIPTS = tuple(name for name, _, _ in HOOKS) + LEGACY_HOOK_SCRIPTS
_OWNED_COMMAND = re.compile(
    r"(?:^|/)(?:%s)(?=$|[\s\"'])" % "|".join(re.escape(n) for n in OWNED_HOOK_SCRIPTS))


def is_owned_command(command):
    """이 훅 명령이 우리 스크립트를 부르는가.

    **`_id` 로 알아보지 않는다.** `settings.json` 은 공유 파일이라 다른 도구도 다시
    쓰고, 그중 무언가가 모르는 키 `_id` 를 버렸다. 그 뒤 재설치는 옛 항목을 못 알아봐
    **덧붙였고** 제거는 아무것도 못 지웠다 — 훅 5종이 각각 3번 등록된 채로 발견됐다.
    명령은 훅이 돌려면 살아 있어야 하므로 그것으로 알아본다.

    경로 구분자(또는 시작) 바로 뒤에 정확한 파일 이름이 오고 그 뒤가 끝·공백·따옴표일
    때만 우리 것이다. `not-vibe-harness-review.sh` 나 `...review.sh.disabled` 는 남의 것이다.
    역슬래시 경로(예전 Windows 설치)도 같은 규칙으로 본다.
    """
    if not isinstance(command, str):
        return False
    return bool(_OWNED_COMMAND.search(command.replace("\\", "/")))


def strip_owned_hooks(groups):
    """훅 그룹 목록에서 우리 것만 걷어낸다.

    지우는 단위는 **그룹이 아니라 명령**이다. 사람이 손으로 합친 그룹에 남의 훅이
    같이 있으면, 그룹째 지울 때 그 도구가 조용히 멈춘다. 우리 명령만 있던 그룹은
    통째로 빠진다.
    """
    if not isinstance(groups, list):
        return groups
    kept = []
    for group in groups:
        if not isinstance(group, dict):
            kept.append(group)
            continue
        if group.get("_id") in HOOK_IDS:
            continue
        hooks = group.get("hooks")
        if isinstance(hooks, list) and hooks:
            rest = [h for h in hooks
                    if not (isinstance(h, dict) and is_owned_command(h.get("command")))]
            if not rest:
                continue
            if len(rest) != len(hooks):
                group = dict(group, hooks=rest)
        kept.append(group)
    return kept


def remove_legacy_hook_files():
    for name in LEGACY_HOOK_SCRIPTS:
        path = os.path.join(HOOKS_DIR, name)
        if os.path.exists(path):
            os.remove(path)
            print(f"  REMOVED legacy {path}")

# Helper scripts copied alongside hooks (not registered as hooks themselves).
HOOK_HELPERS = ["vibe-harness-record-run.py", "vibe-harness-worktree-guard.py",
                "vibe-harness-ui-copy-guard.py"]


# 스킬 디렉토리를 복사할 때 따라가면 안 되는 것들
SKILL_COPY_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.bak", ".DS_Store", ".git",
)


def force_rmtree(path):
    """읽기 전용 파일이 섞여 있어도 디렉토리를 지운다.

    Windows 의 shutil.rmtree 는 읽기 전용 비트가 켜진 파일에서 PermissionError
    (WinError 5) 로 멈춘다 — 스킬 재설치가 거기서 죽는다.

    POSIX 에서는 파일 모드가 아니라 **부모 디렉토리 권한**으로 지워지므로 이
    전처리가 필요 없다. 그리고 필요 없는 정도가 아니라 해롭다 — 여기서 모드를
    건드리면 디렉토리 진입 권한(+x)까지 날려 rmtree 가 오히려 실패한다.
    그래서 Windows 에서만 돈다.
    """
    if os.name == "nt":
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    os.chmod(os.path.join(root, name), stat.S_IWRITE)
                except OSError:
                    pass
    shutil.rmtree(path)


def make_codex_skill_compatible(skill_md):
    """Codex 가 거부하는 Claude 전용 frontmatter 를 복사본에서 걷어낸다.

    **못 걷어내면 말한다.** 예전에는 frontmatter 를 못 찾으면 조용히 return 했다.
    그러면 `user-invocable:` 이 남은 채로 복사가 끝나고, 설치는 "COPIED" 라고
    출력하는데 Codex 는 그 스킬을 거부한다 — 사용자에게는 성공으로 보이고
    스킬만 없다. 이 함수가 존재하는 이유가 바로 그 상태를 막는 것이다.

    BOM 이 붙었거나 닫는 fence 가 개행 없이 끝나면 실제로 여기 걸린다.
    """
    with open(skill_md, encoding="utf-8") as fh:
        text = fh.read()
    if not text.startswith("---\n"):
        print(f"  WARN {skill_md}: frontmatter 를 찾지 못했다 — "
              "Codex 복사본을 손대지 않았다. Codex 가 이 스킬을 거부할 수 있다")
        return
    end = text.find("\n---\n", 4)
    if end == -1:
        print(f"  WARN {skill_md}: frontmatter 가 닫히지 않았다 — "
              "Codex 복사본을 손대지 않았다. Codex 가 이 스킬을 거부할 수 있다")
        return
    header = text[4:end].splitlines()
    portable = [line for line in header if not line.startswith("user-invocable:")]
    updated = "---\n" + "\n".join(portable) + text[end:]
    with open(skill_md, "w", encoding="utf-8") as fh:
        fh.write(updated)


def copy_skill_files():
    """skills/<name>/ 전체를 Claude Code와 Codex 스킬 경로로 복사.

    스킬은 SKILL.md 외에 references/ 같은 부속 파일을 가질 수 있으므로
    디렉토리째 옮긴다. 단 빌드 찌꺼기와 백업은 제외한다.
    """
    for name in SKILLS:
        src_dir = os.path.join(SRC, "..", "skills", name)
        if not os.path.exists(os.path.join(src_dir, "SKILL.md")):
            print(f"  SKIP {name} (SKILL.md not found)")
            continue
        for skills_root in (SKILLS_ROOT, CODEX_SKILLS_ROOT):
            dest_dir = os.path.join(skills_root, name)
            os.makedirs(dest_dir, exist_ok=True)

            # 부속 파일은 레포와 동기화한다. copytree 는 덮어쓰기만 하므로,
            # 레포에서 지운 문서가 설치본에 남아 "레포에 없는 지침"이 되는 것을 막는다.
            # 스킬 디렉토리 최상위는 지우지 않는다 — Claude 설치본의 vibe-harness 는
            # server.py·projects.json·로그가 같은 자리에 살기 때문이다.
            for sub in os.listdir(src_dir):
                src_sub = os.path.join(src_dir, sub)
                if not os.path.isdir(src_sub) or sub in ("__pycache__",):
                    continue
                stale = os.path.join(dest_dir, sub)
                if os.path.isdir(stale):
                    force_rmtree(stale)

            shutil.copytree(src_dir, dest_dir, dirs_exist_ok=True,
                            ignore=SKILL_COPY_IGNORE)
            if skills_root == CODEX_SKILLS_ROOT:
                make_codex_skill_compatible(os.path.join(dest_dir, "SKILL.md"))
            # 원본 기준으로 센다. 대상 기준으로 세면 vibe-harness 처럼
            # server.py·로그가 함께 사는 디렉토리에서 숫자가 거짓말을 한다.
            copied = sum(len(files) for _, _, files in os.walk(src_dir))
            suffix = f" (+{copied - 1} support files)" if copied > 1 else ""
            print(f"  COPIED {name}/SKILL.md{suffix} → {dest_dir}")


def remove_added_skills():
    """PHASE_PMF06 에서 추가된 스킬 디렉토리만 제거 (vibe-harness 는 보존)"""
    for name in REMOVABLE_SKILLS:
        d = os.path.join(SKILLS_ROOT, name)
        if os.path.isdir(d):
            force_rmtree(d)
            print(f"  REMOVED {d}")
    # Codex 설치본은 런타임 상태를 함께 보관하지 않으므로 네 스킬 모두 제거한다.
    for name in SKILLS:
        d = os.path.join(CODEX_SKILLS_ROOT, name)
        if os.path.isdir(d):
            force_rmtree(d)
            print(f"  REMOVED {d}")


def copy_server_files():
    """Copy server.py and kanban.html to ~/.claude/skills/vibe-harness/"""
    os.makedirs(DEST, exist_ok=True)

    copy_skill_files()

    files = list(SKILL_RUNTIME_FILES)
    for f in files:
        src = os.path.join(SRC, f)
        dst = os.path.join(DEST, f)
        if not os.path.exists(src):
            print(f"  SKIP {f} (not found in plugin)")
            continue
        if os.path.exists(dst):
            bak = dst + ".bak"
            shutil.copy2(dst, bak)
            print(f"  BACKUP {f} → {f}.bak")
        shutil.copy2(src, dst)
        print(f"  COPIED {f} → {dst}")

    # Clean up old ~/.claude/kanban/ directory if it exists
    old_dir = os.path.expanduser("~/.claude/kanban")
    if os.path.isdir(old_dir):
        print(f"  NOTE: Old directory {old_dir} still exists. You can remove it manually.")


def _windowless_python():
    """pythonw.exe runs without a console window. A server that pops a
    terminal at every logon is a server people uninstall."""
    cand = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return cand if os.path.exists(cand) else sys.executable


def build_server_schtasks_argv(python=None, task_name=WINDOWS_SERVER_TASK):
    """Register the kanban server to start at logon on Windows.

    Mirrors the discipline in enroll.py: /F overwrites the same fixed task
    name so re-running setup never leaves two tasks behind, and every path
    is quoted because spaces in paths are the norm on Windows.
    """
    py = python or _windowless_python()
    run = '"%s" "%s" serve' % (py, os.path.join(DEST, "server.py"))
    return ["schtasks", "/Create", "/F", "/SC", "ONLOGON",
            "/TN", task_name, "/TR", run]


def server_run_command():
    return '"%s" "%s" serve' % (_windowless_python(),
                                 os.path.join(DEST, "server.py"))


def install_windows_run_key():
    """Per-user logon autostart via HKCU Run.

    schtasks /SC ONLOGON needs elevation, so on a normal account the task
    cannot be created at all. The Run key is the per-user equivalent that
    needs no admin rights, and it stays visible to the user in Task
    Manager's Startup tab - which matters for something that starts a
    server on every login.
    """
    import winreg

    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY,
                                0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, WINDOWS_SERVER_TASK, 0, winreg.REG_SZ,
                              server_run_command())
    except OSError as exc:
        print(f"  WARN could not write the HKCU Run key ({exc})")
        return False
    print(f"  REGISTERED HKCU Run\\{WINDOWS_SERVER_TASK}"
          " - server starts at logon")
    return True


def remove_windows_run_key():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, WINDOWS_SERVER_TASK)
    except FileNotFoundError:
        return False
    except OSError as exc:
        print(f"  WARN could not remove the HKCU Run key ({exc})")
        return False
    print(f"  REMOVED HKCU Run\\{WINDOWS_SERVER_TASK}")
    return True


def install_windows_server_task():
    argv = build_server_schtasks_argv()
    try:
        done = subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              check=False)
    except OSError as exc:
        print(f"  schtasks unavailable ({exc}) - trying the HKCU Run key")
        return install_windows_run_key()
    if done.returncode != 0:
        # The usual reason is that /SC ONLOGON requires elevation. Fall back
        # rather than telling the user to run a command they would need an
        # admin shell for.
        detail = (done.stderr or done.stdout or "").strip()[-200:]
        print(f"  schtasks refused ({detail}) - using the HKCU Run key")
        return install_windows_run_key()
    remove_windows_run_key()   # 두 경로가 동시에 서버를 띄우지 않게 한다
    print(f"  REGISTERED {WINDOWS_SERVER_TASK} - server starts at logon")
    return True


def install_launchd():
    """Install an auto-start agent for the kanban server.

    launchd is macOS-only. This used to call launchctl unconditionally, and
    on Windows subprocess raises FileNotFoundError rather than returning a
    non-zero code - which aborted main() before step 4, so the hooks were
    never installed and token collection silently never ran.
    """
    if sys.platform != "darwin":
        if os.name == "nt":
            return install_windows_server_task()
        print(f"  SKIP auto-start ({sys.platform} has no supported agent)")
        print(f"       run it manually: {sys.executable} {DEST}/server.py serve")
        return False
    os.makedirs(LAUNCH_AGENTS, exist_ok=True)

    # Read template and expand __HOME__
    template_path = os.path.join(SRC, PLIST_NAME)
    if not os.path.exists(template_path):
        print(f"  SKIP launchd (template {PLIST_NAME} not found)")
        return False

    with open(template_path, encoding="utf-8") as f:
        content = f.read().replace("__HOME__", HOME)

    dst = os.path.join(LAUNCH_AGENTS, PLIST_NAME)

    # Unload existing agent if present
    if os.path.exists(dst):
        subprocess.run(["launchctl", "unload", dst], capture_output=True)
        print(f"  UNLOADED existing {PLIST_NAME}")

    with open(dst, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"  INSTALLED {dst}")

    # Load the agent
    result = subprocess.run(["launchctl", "load", dst], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode == 0:
        print(f"  LOADED {PLIST_NAME} — server will auto-start on login")
        return True
    else:
        print(f"  WARN: launchctl load failed: {result.stderr.strip()}")
        return False


def install_hooks():
    """Copy all hook scripts to ~/.claude/hooks/ and register them in settings.json"""
    os.makedirs(HOOKS_DIR, exist_ok=True)
    hooks_src_dir = os.path.join(SRC, "hooks")

    # Copy hook scripts
    for script_name, _, _ in HOOKS:
        src = os.path.join(hooks_src_dir, script_name)
        dst = os.path.join(HOOKS_DIR, script_name)
        if not os.path.exists(src):
            print(f"  SKIP {script_name} (not found in hooks/)")
            continue
        shutil.copy2(src, dst)
        os.chmod(dst, 0o755)
        print(f"  INSTALLED {script_name} → {dst}")

    # Copy helper scripts (recorder used by the token-collector hook)
    for helper in HOOK_HELPERS:
        src = os.path.join(hooks_src_dir, helper)
        dst = os.path.join(HOOKS_DIR, helper)
        if os.path.exists(src):
            shutil.copy2(src, dst)
            os.chmod(dst, 0o755)
            print(f"  INSTALLED {helper} → {dst}")

    # Register in settings.json
    settings = {}
    if os.path.exists(SETTINGS_PATH):
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            settings = json.load(f)

    hooks_cfg = settings.setdefault("hooks", {})

    # 우리 항목을 **모든 이벤트에서** 걷어낸다 — 이벤트 다섯 개만 보면 다른 자리에
    # 등록된 옛 항목(예: 이벤트가 바뀐 훅)이 영영 남는다.
    for event in list(hooks_cfg):
        hooks_cfg[event] = strip_owned_hooks(hooks_cfg[event])
    remove_legacy_hook_files()

    # Insert new entries
    for _, event, entry in HOOKS:
        hooks_cfg.setdefault(event, []).append(entry)

    # Clean up empty lists
    for event in list(hooks_cfg.keys()):
        if not hooks_cfg[event]:
            del hooks_cfg[event]

    settings["hooks"] = hooks_cfg

    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
    print(f"  REGISTERED all hooks in {SETTINGS_PATH}")


def uninstall_hooks():
    """Remove all vibe-harness hook scripts and their settings.json entries"""
    # Remove scripts
    for script_name, _, _ in HOOKS:
        dst = os.path.join(HOOKS_DIR, script_name)
        if os.path.exists(dst):
            os.remove(dst)
            print(f"  REMOVED {dst}")
    for helper in HOOK_HELPERS:
        dst = os.path.join(HOOKS_DIR, helper)
        if os.path.exists(dst):
            os.remove(dst)
            print(f"  REMOVED {dst}")
    remove_legacy_hook_files()

    # Remove from settings.json
    if not os.path.exists(SETTINGS_PATH):
        print("  No settings.json found")
        return

    with open(SETTINGS_PATH, encoding="utf-8") as f:
        settings = json.load(f)

    hooks_cfg = settings.get("hooks", {})
    changed = False
    for event in list(hooks_cfg):
        before = hooks_cfg[event]
        after = strip_owned_hooks(before)
        # 개수가 아니라 내용으로 본다 — 남의 훅과 섞인 그룹은 개수가 그대로다.
        if after != before:
            changed = True
            if after:
                hooks_cfg[event] = after
            else:
                hooks_cfg.pop(event, None)

    if changed:
        if hooks_cfg:
            settings["hooks"] = hooks_cfg
        else:
            settings.pop("hooks", None)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
        print(f"  REMOVED vibe-harness hooks from {SETTINGS_PATH}")
    else:
        print("  No vibe-harness hooks found in settings")


def uninstall_launchd():
    """Uninstall the auto-start agent (launchd on macOS, a task on Windows)"""
    if os.name == "nt":
        try:
            done = subprocess.run(
                ["schtasks", "/Delete", "/F", "/TN", WINDOWS_SERVER_TASK],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", check=False)
        except OSError:
            print(f"  {WINDOWS_SERVER_TASK} not removed (schtasks unavailable)")
            return
        if done.returncode == 0:
            print(f"  REMOVED {WINDOWS_SERVER_TASK}")
        elif not remove_windows_run_key():
            print(f"  {WINDOWS_SERVER_TASK} not installed")
        return
    dst = os.path.join(LAUNCH_AGENTS, PLIST_NAME)
    if os.path.exists(dst):
        subprocess.run(["launchctl", "unload", dst], capture_output=True)
        os.remove(dst)
        print(f"  REMOVED {dst}")
    else:
        print(f"  {PLIST_NAME} not installed")


def migrate_projects_json():
    """Migrate projects.json from old db_path format to new kanban_dir format"""
    config_path = os.path.join(DEST, "projects.json")
    if not os.path.exists(config_path):
        return

    with open(config_path, encoding="utf-8") as f:
        projects = json.load(f)

    changed = False
    for key, info in projects.items():
        if "db_path" in info and "kanban_dir" not in info:
            db_path = info["db_path"]
            info["kanban_dir"] = os.path.dirname(db_path)
            del info["db_path"]
            changed = True
            print(f"  MIGRATED {key}: db_path → kanban_dir ({info['kanban_dir']})")

    if changed:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(projects, f, indent=2, ensure_ascii=False)


def upgrade():
    """Download latest files from GitHub and reinstall"""
    import urllib.request

    print("Upgrading Vibe Engineering from GitHub...")
    print()

    # enroll.py 의 SKILL_CODE_FILES 와 같은 집합이어야 한다. 두 목록이 갈라져 있어
    # reconcile_runs.py 가 여기서 빠져 있었고, 그 결과 `setup.py upgrade` 만 돌린
    # 머신은 단가표·수집기 수정이 반영되지 않은 채로 남았다.
    files = {f: f"{REPO_URL}/scripts/{f}" for f in SKILL_RUNTIME_FILES}

    os.makedirs(DEST, exist_ok=True)
    downloaded = 0

    for fname, url in files.items():
        dst = os.path.join(DEST, fname)
        try:
            print(f"  Downloading {fname}...")
            req = urllib.request.Request(url, headers={"User-Agent": "Vibe-Engineering-Setup"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                content = resp.read()
            # Backup existing
            if os.path.exists(dst):
                shutil.copy2(dst, dst + ".bak")
            with open(dst, "wb") as f:
                f.write(content)
            downloaded += 1
            print(f"  OK {fname} ({len(content)} bytes)")
        except Exception as e:
            print(f"  FAIL {fname}: {e}")

    # 스킬은 Claude Code와 Codex가 각각 발견하는 경로로 내려받는다.
    for name in SKILLS:
        try:
            print(f"  Downloading {name}/SKILL.md...")
            req = urllib.request.Request(f"{REPO_URL}/skills/{name}/SKILL.md",
                                         headers={"User-Agent": "Vibe-Engineering-Setup"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                content = resp.read()
            for skills_root in (SKILLS_ROOT, CODEX_SKILLS_ROOT):
                dest_dir = os.path.join(skills_root, name)
                dst = os.path.join(dest_dir, "SKILL.md")
                os.makedirs(dest_dir, exist_ok=True)
                if os.path.exists(dst):
                    shutil.copy2(dst, dst + ".bak")
                with open(dst, "wb") as f:
                    f.write(content)
                if skills_root == CODEX_SKILLS_ROOT:
                    make_codex_skill_compatible(dst)
                print(f"  OK {name}/SKILL.md ({len(content)} bytes) → {dest_dir}")
            downloaded += 1
        except Exception as e:
            print(f"  FAIL {name}/SKILL.md: {e}")

    print()
    if downloaded == 0:
        print("No files downloaded. Check your network connection.")
        return

    print(f"Updated {downloaded}/{len(files) + len(SKILLS)} files.")

    restart_server()

    # **`restart_server()` 안이 아니라 여기가 자리다.** 추출할 때 이 두 줄이 같이
    # 딸려 들어가 재시작 갈래 하나에서만 출력됐다 — 나머지 갈래는 전부 그 앞에서
    # return 한다. 기본 macOS 설치(launchd plist 있음)는 "RESTARTED server via
    # launchd." 로 끝나고 완료 메시지 없이 조용히 멈춘 것처럼 보였다.
    # 업그레이드가 끝났다는 사실은 재시작이 어느 갈래로 갔는지와 무관하다.
    print()
    print("Upgrade complete!")


SERVER_PORT = 4242


def server_pids(port=SERVER_PORT):
    """포트를 듣고 있는 프로세스 id.

    `lsof` 는 Windows 에 없다. 예전에는 그걸 그냥 부르고 바깥의
    `except Exception: pass` 가 FileNotFoundError 를 삼켰다 — 그래서 Windows 에서는
    업그레이드 후에도 **구버전 서버가 계속 돌았고 아무 말도 나오지 않았다.**
    조용한 무동작이라 재시작했다고 믿게 된다.
    """
    if os.name == "nt":
        try:
            done = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", check=False)
        except OSError:
            return []
        found = []
        for line in done.stdout.splitlines():
            parts = line.split()
            # TCP  127.0.0.1:4242  0.0.0.0:0  LISTENING  8092
            if len(parts) >= 5 and parts[-2] == "LISTENING" and \
                    parts[1].rsplit(":", 1)[-1] == str(port):
                found.append(parts[-1])
        return sorted(set(found))
    try:
        done = subprocess.run(["lsof", "-ti:%d" % port], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", check=False)
    except OSError:
        return []
    return [p.strip() for p in done.stdout.split("\n") if p.strip()]


def stop_server(pids):
    """서버 프로세스를 멈춘다. 멈춘 개수를 돌려준다."""
    argv = (lambda pid: ["taskkill", "/F", "/PID", pid]) if os.name == "nt" \
        else (lambda pid: ["kill", pid])
    stopped = 0
    for pid in pids:
        try:
            done = subprocess.run(argv(pid), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", check=False)
        except OSError:
            continue
        if done.returncode == 0:
            stopped += 1
    return stopped


def restart_server():
    """업그레이드된 파일로 서버를 다시 띄운다.

    재시작하지 않으면 디스크의 코드와 도는 코드가 갈라진다. 실제로 그 상태가
    오래갔다 — 설치본이 구버전이라 sync 설정을 읽지 못하는데, 재시작해도 같은
    구버전이 다시 떠서 원인이 보이지 않았다.
    """
    pids = server_pids()
    if not pids:
        print("  No running server on port %d." % SERVER_PORT)
        return
    if not stop_server(pids):
        print("  WARN could not stop the server (pid %s) - restart it yourself"
              % ", ".join(pids))
        return
    print("  STOPPED server (pid %s)" % ", ".join(pids))

    if os.name == "nt":
        try:
            done = subprocess.run(["schtasks", "/Run", "/TN", WINDOWS_SERVER_TASK],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", check=False)
        except OSError:
            done = None
        if done is not None and done.returncode == 0:
            print("  RESTARTED server via %s" % WINDOWS_SERVER_TASK)
            return
        print("  Restart the server manually: %s %s\\server.py serve"
              % (sys.executable, DEST))
        return

    plist = os.path.join(LAUNCH_AGENTS, PLIST_NAME)
    if os.path.exists(plist):
        subprocess.run(["launchctl", "unload", plist], capture_output=True)
        subprocess.run(["launchctl", "load", plist], capture_output=True)
        print("  RESTARTED server via launchd.")
        return
    print("  Restart the server manually: %s %s/server.py serve &"
          % (sys.executable, DEST))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "uninstall":
        print("Uninstalling Vibe Engineering...")
        uninstall_launchd()
        uninstall_hooks()
        remove_added_skills()
        return

    if len(sys.argv) > 1 and sys.argv[1] == "upgrade":
        upgrade()
        return

    print("Setting up Vibe Engineering...")
    print()

    # Step 1: Copy server files
    print("[1/4] Copying server files...")
    copy_server_files()
    print()

    # Step 2: Migrate projects.json if needed
    print("[2/4] Migrating project registry...")
    migrate_projects_json()
    print()

    # Step 3: Install the auto-start agent
    print("[3/4] Installing auto-start agent (server on login)...")
    try:
        install_launchd()
    except Exception as exc:
        # Never let auto-start take the hooks down with it. The hooks are the
        # part that collects tokens; auto-start is a convenience.
        print(f"  WARN auto-start step failed ({exc}) - continuing")
    print()

    # Step 4: Install hooks (scope guard, session start, stop gate, code review)
    print("[4/4] Installing hooks...")
    install_hooks()
    print()

    print("Setup complete!")
    print(f"  Server: {DEST}/server.py")
    print(f"  UI:     {DEST}/kanban.html")
    print(f"  Log:    {DEST}/server.log")
    print()
    print("Hooks installed:")
    print("  PreToolUse  → vibe-harness-scope-guard.sh   (blocks Do NOT touch file edits)")
    print("  PreToolUse  → vibe-harness-ui-copy-guard.sh (blocks developer meta-copy in UI files)")
    print("  PostToolUse → vibe-harness-review.sh         (code review gate on git push)")
    print("  SessionStart→ vibe-harness-session-start.sh  (loads CURRENT_PHASE.md)")
    print("  Stop        → vibe-harness-stop-gate.sh      (warns on in_progress tasks)")
    print()
    print("The server will auto-start on login (port 4242).")
    print("Open: http://localhost:4242/kanban")
    print()
    print("Storage: JSON files (git-friendly)")
    print("  Active tasks: {project}/vibe-harness/kanban.json")
    print("    (or tasks/<id>.json after `kanban_edit.py migrate --to task-files`)")
    print("  Archives:     {project}/vibe-harness/archive/YYYY-MM.json")
    print()
    print("To uninstall:")
    print(f"  python3 {os.path.abspath(__file__)} uninstall")


if __name__ == "__main__":
    main()
