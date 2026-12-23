#!/bin/bash
# vibe-harness-ui-copy-guard.sh — PreToolUse hook (Edit|Write|MultiEdit)
# Blocks developer meta-copy ("다음 단계에서 이 자리에 붙습니다", "coming soon") in UI source.
# 판단은 vibe-harness-ui-copy-guard.py 가 한다. 이 파일은 파이썬을 찾아 넘기기만 한다.
# Exit 2 = block (stderr goes to the agent), Exit 0 = allow.

# python3 를 그냥 부르면 Windows 에서 깨진다 (session-start.sh 와 같은 이유).
# 파이썬을 못 찾으면 통과시킨다 — 가드가 없어서 편집이 멈추면 안 된다.
vibe_python() {
  local c
  for c in python3 python py; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c "" >/dev/null 2>&1; then
      printf '%s\n' "$c"
      return 0
    fi
  done
  return 1
}

GUARD="$(dirname "$0")/vibe-harness-ui-copy-guard.py"
[[ -f "$GUARD" ]] || exit 0
PY_BIN=$(vibe_python) || exit 0
exec "$PY_BIN" -X utf8 "$GUARD"
