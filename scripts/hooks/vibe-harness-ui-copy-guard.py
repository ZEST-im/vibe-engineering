#!/usr/bin/env python3
"""vibe-harness-ui-copy-guard.py — 화면 문구에 개발자 메타 발언이 들어가는 것을 막는다.

## 무엇이 실제로 났던 일인가

에이전트가 제품 화면에 이런 문장을 썼다. 사용자가 읽는 자리에.

    파일 추가와 제목·본문 고치기는 다음 단계에서 이 자리에 붙습니다
    이메일 발행은 … 준비되면 열립니다

로드맵 예고, 빈 자리 안내, 구현 설명이다. 화면 문구는 **지금 할 수 있는 것과 그 결과**만
말한다. 규칙으로 여러 번 적었는데 계속 샜다 — 그래서 편집 시점에 막는다.

## 무엇을 보는가

- UI 소스 파일만 (`.tsx .jsx .vue .svelte .html .erb .astro` 등). 테스트·스토리는 뺀다.
- **새로 쓰는 줄만.** Edit 은 `old_string` 에 없던 줄, Write 는 디스크의 현재 파일에
  없던 줄. 이미 있던 줄 때문에 다른 편집이 막히면 안 된다.
- 주석 줄은 건너뛴다. 주석은 사용자가 읽지 않는다.

## 어떻게 끄는가

프로젝트의 `vibe-harness/ui-copy-guard.json` 하나로만. 환경 변수는 받지 않는다 —
에이전트가 스스로 설정하고 지나갈 수 있는 탈출구는 탈출구가 아니라 구멍이다.
파일은 커밋되고 리뷰에 보인다.

    {
      "enabled": true,
      "extra_patterns": ["정규식", ...],
      "allow_patterns": ["이 정규식에 맞는 줄은 통과", ...],
      "skip_paths": ["src/dev/*", ...],
      "extra_extensions": [".mdx", ...]
    }

## 종료 코드

0 = 통과, 2 = 차단(Claude Code PreToolUse 규약 — stderr 가 에이전트에게 간다).
이 검사 자체가 죽으면 0 이다. 가드의 버그로 작업이 멈추면 안 된다.
"""
import fnmatch
import json
import os
import re
import sys


UI_EXTENSIONS = (".tsx", ".jsx", ".vue", ".svelte", ".html", ".htm", ".erb",
                 ".astro", ".hbs", ".handlebars", ".mustache", ".njk", ".liquid")

CONFIG_REL = os.path.join("vibe-harness", "ui-copy-guard.json")

# 정규식마다 이유를 붙인다 — 막힌 쪽이 무엇을 고쳐야 하는지 알아야 한다.
# 넓게 잡으면 꺼진다. "다음 단계로"(마법사 버튼), "배송 준비 중입니다"(주문 상태),
# "발송 예정입니다"(예약 메일), "임시 저장"(초안) 은 정상 문구라 일부러 피한다.
DEFAULT_PATTERNS = [
    (r"(다음|이후|나중)\s*(단계|버전|릴리스)에서\s*.{0,30}?(붙|추가|열리|열립|제공|지원|구현|들어|생기|생깁|연결)",
     "로드맵 예고 / roadmap teaser"),
    (r"다음\s*버전", "로드맵 예고 / roadmap teaser"),
    (r"이\s*자리에\s*(붙|들어|생기|생깁|추가|표시될)", "빈 자리 안내 / placeholder-slot announcement"),
    (r"준비되면\s*\S*\s*(열|제공|지원|추가|붙|사용|오픈)", "출시 예고 / coming-soon teaser"),
    (r"(기능|화면|메뉴|서비스|페이지)(은|는|이|가)?\s*(아직\s*)?준비\s*중", "출시 예고 / coming-soon teaser"),
    (r"추후\s*\S*\s*(지원|제공|추가|오픈|구현|업데이트|열|붙|연결)", "출시 예고 / coming-soon teaser"),
    (r"(지원|제공|추가|오픈|구현|출시|연결|연동)\s*(될\s*)?예정", "출시 예고 / coming-soon teaser"),
    (r"곧\s*(열|제공|지원|추가|오픈|출시|붙)", "출시 예고 / coming-soon teaser"),
    (r"나중에\s*(붙|열|추가|지원|제공|연결)", "출시 예고 / coming-soon teaser"),
    (r"\(임시\)|미구현|구현\s*예정|아직\s*구현", "구현 설명 / implementation note"),
    (r"(?i)\bcoming\s+soon\b", "coming-soon teaser"),
    (r"(?i)\b(will|to)\s+be\s+(added|available|enabled|supported|implemented|wired)"
     r"\s+(in|with)\s+(a|the)\s+(later|next|future|following)\s+(step|phase|version|release|iteration)\b",
     "roadmap teaser"),
    (r"(?i)\b(in|for)\s+a\s+(later|future)\s+(step|phase|version|release|iteration)\b", "roadmap teaser"),
    (r"(?i)\bplaceholder\s+for\b", "placeholder-slot announcement"),
    (r"(?i)\bnot\s+(yet\s+)?implemented\b", "implementation note"),
]

RULE = ("화면 문구는 사용자가 지금 할 수 있는 것과 그 결과만 말합니다. 다음 단계 예고, "
        "'준비 중/추후/예정', '이 자리에 붙습니다' 같은 빈 자리 안내, 구현 설명, 에이전트 의견은 "
        "넣지 않습니다. 자동으로 처리되는 것은 짧은 사실 한 줄로 (예: '서명 자동 입력됨').\n"
        "UI copy states only what the user can do now and the result. No next-step or roadmap "
        "teasers, 'coming soon', placeholder-slot announcements, implementation notes, or agent "
        "opinions. If a feature is not there yet, leave it out of the screen.")

TEST_MARKERS = (".test.", ".spec.", ".stories.", ".story.")
TEST_DIRS = ("__tests__", "__mocks__", "tests", "test", "spec", "e2e", "cypress", "storybook")

COMMENT_PREFIXES = ("//", "/*", "*", "{/*", "<!--", "-->", "<%#", "#", "{{!", "{#")
INLINE_COMMENTS = re.compile(r"\{/\*.*?\*/\}|/\*.*?\*/|<!--.*?-->|<%#.*?%>|(?<![:\w])//.*$")


def is_test_path(rel):
    """`rel` 은 프로젝트 루트 기준이다. 절대 경로로 보면 `~/test/myapp/` 아래 전부가 빠진다."""
    base = os.path.basename(rel)
    if any(m in base for m in TEST_MARKERS):
        return True
    parts = rel.replace("\\", "/").split("/")
    return any(p in TEST_DIRS for p in parts[:-1])


def find_config(path):
    """편집 대상에서 위로 올라가며 `vibe-harness/ui-copy-guard.json` 을 찾는다."""
    d = os.path.dirname(os.path.abspath(path))
    for _ in range(12):
        cand = os.path.join(d, CONFIG_REL)
        if os.path.isfile(cand):
            return cand, d
        if os.path.isdir(os.path.join(d, ".git")) or os.path.isfile(os.path.join(d, ".git")):
            return None, d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None, None


def load_config(path):
    cfg_path, root = find_config(path)
    cfg = {}
    if cfg_path:
        try:
            with open(cfg_path, encoding="utf-8") as fh:
                cfg = json.load(fh) or {}
        except (OSError, ValueError):
            cfg = {}
    return cfg, root


def strip_comment(line):
    s = line.strip()
    if not s or s.startswith(COMMENT_PREFIXES):
        return ""
    return INLINE_COMMENTS.sub("", line)


def new_lines(tool_name, tool_input, path):
    """이번 편집이 새로 들이는 줄. 이미 있던 줄은 다시 따지지 않는다."""
    pieces = []
    if tool_name == "Write":
        old = ""
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                old = fh.read()
        except OSError:
            pass
        pieces.append((old, tool_input.get("content") or ""))
    elif tool_name == "Edit":
        pieces.append((tool_input.get("old_string") or "", tool_input.get("new_string") or ""))
    elif tool_name == "MultiEdit":
        for e in tool_input.get("edits") or []:
            if isinstance(e, dict):
                pieces.append((e.get("old_string") or "", e.get("new_string") or ""))
    out = []
    for old, new in pieces:
        seen = set(l.strip() for l in old.splitlines())
        out.extend(l for l in new.splitlines() if l.strip() not in seen)
    return out


def compile_patterns(cfg):
    pats = [(re.compile(p), why) for p, why in DEFAULT_PATTERNS]
    for p in cfg.get("extra_patterns") or []:
        try:
            pats.append((re.compile(p), "프로젝트 규칙 / project rule"))
        except re.error:
            continue
    allow = []
    for p in cfg.get("allow_patterns") or []:
        try:
            allow.append(re.compile(p))
        except re.error:
            continue
    return pats, allow


def findings(payload):
    tool_name = payload.get("tool_name") or ""
    if tool_name not in ("Edit", "Write", "MultiEdit"):
        return []
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path") or ""
    if not path:
        return []

    cfg, root = load_config(path)
    if cfg.get("enabled") is False:
        return []
    exts = UI_EXTENSIONS + tuple(cfg.get("extra_extensions") or ())
    if not path.lower().endswith(exts):
        return []
    rel = os.path.basename(path)
    if root:
        rel = os.path.relpath(os.path.abspath(path), root).replace("\\", "/")
    if is_test_path(rel):
        return []
    if any(fnmatch.fnmatch(rel, g) for g in cfg.get("skip_paths") or []):
        return []

    pats, allow = compile_patterns(cfg)
    hits = []
    for line in new_lines(tool_name, tool_input, path):
        text = strip_comment(line)
        if not text.strip() or any(a.search(line) for a in allow):
            continue
        for rx, why in pats:
            m = rx.search(text)
            if m:
                hits.append((line.strip(), m.group(0), why))
                break
    return hits


def report(path, hits):
    lines = ["", "🚫 UI COPY GUARD — 화면 문구에 개발자 메타 발언 / developer meta-copy in UI text",
             "   File: %s" % path]
    for line, phrase, why in hits[:5]:
        lines.append("   - 「%s」 (%s)" % (phrase, why))
        lines.append("     %s" % (line if len(line) <= 160 else line[:157] + "..."))
    if len(hits) > 5:
        lines.append("   ... 외 %d건 / %d more" % (len(hits) - 5, len(hits) - 5))
    lines += ["", RULE, "",
              "고칠 것: 그 문장을 지우거나, 지금 되는 것만 말하도록 바꾸세요.",
              "Fix: delete the sentence, or rewrite it to say only what works now.",
              "오탐이면 / false positive: add an allow_patterns or skip_paths entry to "
              "%s in the project (commit it so reviewers see it)." % CONFIG_REL.replace("\\", "/")]
    return "\n".join(lines)


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        hits = findings(payload)
    except Exception:
        return 0
    if not hits:
        return 0
    path = (payload.get("tool_input") or {}).get("file_path") or ""
    sys.stderr.write(report(path, hits) + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
