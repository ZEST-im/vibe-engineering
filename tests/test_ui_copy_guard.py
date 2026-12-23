"""화면 문구에 개발자 메타 발언이 들어가는 것을 편집 시점에 막는다.

실제로 화면에 나갔던 문장들이 이 파일의 출발점이다 — 다음 단계 예고, 빈 자리 안내,
"준비되면 열립니다". 규칙으로 적었는데 계속 샜다. 그래서 훅이 막는다.

이 파일이 지키는 것:

1. **실제로 샜던 문장은 막힌다.** 위반을 주입해 확인한다.
2. **정상 문구는 통과한다.** "다음 단계로"(마법사 버튼), "배송 준비 중입니다",
   "발송 예정입니다" 처럼 겉보기만 닮은 문구까지. 넓게 잡은 규칙은 꺼진다.
3. **새로 쓰는 줄만 본다.** 이미 있던 줄 때문에 다른 편집이 막히면 안 된다.
4. **주석·테스트·UI 가 아닌 파일은 보지 않는다.**
5. **탈출구는 프로젝트 파일 하나뿐이다.** 환경 변수로는 꺼지지 않는다.
6. **가드가 죽으면 통과다.** 가드의 버그로 작업이 멈추면 안 된다.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(ROOT, "scripts", "hooks")
GUARD = os.path.join(HOOKS, "vibe-harness-ui-copy-guard.py")
WRAPPER = os.path.join(HOOKS, "vibe-harness-ui-copy-guard.sh")

_spec = importlib.util.spec_from_file_location("ui_copy_guard", GUARD)
g = importlib.util.module_from_spec(_spec)
sys.modules["ui_copy_guard"] = g
_spec.loader.exec_module(g)


# 실제로 제품 화면에 나갔던 문장 (고유명사만 일반화)
LEAKED = [
    "파일 추가와 제목·본문 고치기는 다음 단계에서 이 자리에 붙습니다",
    "문서의 이메일 발행은 서명 설정이 준비되면 열립니다",
    "이 기능은 아직 준비 중입니다",
    "추후 지원됩니다",
    "엑셀 내보내기는 곧 제공됩니다",
    "알림 연동 예정입니다",
    "결제 (임시)",
    "Export is coming soon",
    "Attachments will be added in a later step.",
    "This is a placeholder for the chart",
]

# 정상 문구 — 겉보기만 닮은 것을 일부러 넣는다
NORMAL = [
    "메일을 보냈습니다.",
    "아직 받은 문서가 없습니다.",
    "다음 단계로",
    "다음 단계에서 주소를 입력합니다",
    "배송 준비 중입니다",
    "3일 후 발송 예정입니다",
    "임시 저장되었습니다",
    "서명 자동 작성됨",
    "Save changes",
]


class _Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, ".git"))
        os.makedirs(os.path.join(self.root, "src"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write_payload(self, rel, content):
        return {"tool_name": "Write",
                "tool_input": {"file_path": self.path(rel), "content": content}}

    def edit_payload(self, rel, old, new):
        return {"tool_name": "Edit",
                "tool_input": {"file_path": self.path(rel), "old_string": old, "new_string": new}}

    def config(self, cfg):
        os.makedirs(self.path("vibe-harness"), exist_ok=True)
        with open(self.path("vibe-harness/ui-copy-guard.json"), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False)


class BlocksLeakedCopyTest(_Base):
    def test_every_leaked_sentence_is_blocked(self):
        for text in LEAKED:
            with self.subTest(phrase=text):
                hits = g.findings(self.write_payload("src/Page.tsx", "<p>%s</p>\n" % text))
                self.assertTrue(hits, "샜던 문장이 통과했다: " + text)

    def test_edit_and_multiedit_are_checked(self):
        self.assertTrue(g.findings(self.edit_payload(
            "src/Page.vue", "<p>a</p>", "<p>추후 지원됩니다</p>")))
        payload = {"tool_name": "MultiEdit", "tool_input": {
            "file_path": self.path("src/Page.svelte"),
            "edits": [{"old_string": "a", "new_string": "<span>ok</span>"},
                      {"old_string": "b", "new_string": "<span>coming soon</span>"}]}}
        self.assertTrue(g.findings(payload))

    def test_every_default_extension_is_ui(self):
        for ext in (".tsx", ".jsx", ".vue", ".svelte", ".html", ".erb", ".astro"):
            with self.subTest(ext=ext):
                self.assertTrue(g.findings(self.write_payload("src/a" + ext, "<p>추후 지원됩니다</p>")))


class AllowsNormalCopyTest(_Base):
    def test_normal_copy_passes(self):
        for text in NORMAL:
            with self.subTest(phrase=text):
                hits = g.findings(self.write_payload("src/Page.tsx", "<p>%s</p>\n" % text))
                self.assertEqual([], hits, "정상 문구가 막혔다: " + text)

    def test_comment_lines_pass(self):
        content = "\n".join([
            "// 다음 단계에서 이 자리에 붙습니다",
            "/* coming soon */",
            " * 추후 지원 예정",
            "{/* 준비되면 열립니다 */}",
            "<!-- placeholder for chart -->",
            "<p>저장했습니다</p> {/* 추후 지원 */}",
        ])
        self.assertEqual([], g.findings(self.write_payload("src/Page.tsx", content)))

    def test_non_ui_and_test_files_are_ignored(self):
        for rel in ("src/api.py", "README.md", "src/Page.test.tsx",
                    "src/__tests__/Page.tsx", "src/Page.stories.tsx"):
            with self.subTest(rel=rel):
                self.assertEqual([], g.findings(self.write_payload(rel, "<p>coming soon</p>")))

    def test_project_living_under_a_test_directory_is_still_checked(self):
        """테스트 폴더 판정은 프로젝트 기준이다. `~/test/myapp/` 아래라고 전부 빠지면 안 된다."""
        nested = os.path.join(self.root, "test", "myapp")
        os.makedirs(os.path.join(nested, ".git"))
        payload = {"tool_name": "Write", "tool_input": {
            "file_path": os.path.join(nested, "src", "Page.tsx"), "content": "<p>미구현</p>"}}
        self.assertTrue(g.findings(payload))

    def test_other_tools_are_ignored(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "echo coming soon"}}
        self.assertEqual([], g.findings(payload))


class OnlyNewLinesTest(_Base):
    def test_existing_lines_in_edit_context_do_not_block(self):
        old = "<p>추후 지원됩니다</p>\n<p>a</p>"
        new = "<p>추후 지원됩니다</p>\n<p>저장했습니다</p>"
        self.assertEqual([], g.findings(self.edit_payload("src/Page.tsx", old, new)))

    def test_rewriting_a_file_does_not_block_on_lines_already_there(self):
        with open(self.path("src/Page.tsx"), "w", encoding="utf-8") as fh:
            fh.write("<p>추후 지원됩니다</p>\n")
        content = "<p>추후 지원됩니다</p>\n<p>저장했습니다</p>\n"
        self.assertEqual([], g.findings(self.write_payload("src/Page.tsx", content)))
        content += "<p>곧 제공됩니다</p>\n"
        self.assertTrue(g.findings(self.write_payload("src/Page.tsx", content)))


class ProjectOverrideTest(_Base):
    def test_allow_pattern_lets_a_line_through(self):
        self.config({"allow_patterns": ["coming soon"]})
        self.assertEqual([], g.findings(self.write_payload("src/Landing.tsx", "<h1>coming soon</h1>")))

    def test_skip_paths(self):
        self.config({"skip_paths": ["src/dev/*"]})
        self.assertEqual([], g.findings(self.write_payload("src/dev/Debug.tsx", "<p>미구현</p>")))
        self.assertTrue(g.findings(self.write_payload("src/Page.tsx", "<p>미구현</p>")))

    def test_extra_patterns_and_extensions(self):
        self.config({"extra_patterns": ["베타 기능"], "extra_extensions": [".mdx"]})
        self.assertTrue(g.findings(self.write_payload("src/Page.tsx", "<p>베타 기능</p>")))
        self.assertTrue(g.findings(self.write_payload("src/doc.mdx", "추후 지원됩니다")))

    def test_disabled_only_via_file(self):
        self.config({"enabled": False})
        self.assertEqual([], g.findings(self.write_payload("src/Page.tsx", "<p>미구현</p>")))

    def test_broken_config_does_not_disable_the_guard(self):
        os.makedirs(self.path("vibe-harness"))
        with open(self.path("vibe-harness/ui-copy-guard.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertTrue(g.findings(self.write_payload("src/Page.tsx", "<p>미구현</p>")))

    def test_no_environment_variable_bypass(self):
        with open(GUARD, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("os.environ", src, "에이전트가 스스로 켤 수 있는 탈출구가 생겼다")
        self.assertNotIn("getenv", src)


@unittest.skipIf(shutil.which("bash") is None, "bash 없음")
class WrapperExitCodeTest(_Base):
    """Claude Code 는 PreToolUse 의 exit 2 만 차단으로 받는다. 배선까지 본다."""

    def run_hook(self, payload):
        return subprocess.run(["bash", WRAPPER], input=json.dumps(payload),
                              capture_output=True, text=True, encoding="utf-8", timeout=30)

    def test_blocks_with_exit_2_and_reason_on_stderr(self):
        done = self.run_hook(self.write_payload("src/Page.tsx", "<p>다음 단계에서 이 자리에 붙습니다</p>"))
        self.assertEqual(2, done.returncode, done.stderr)
        self.assertIn("UI COPY GUARD", done.stderr)
        self.assertIn("ui-copy-guard.json", done.stderr)

    def test_allows_with_exit_0(self):
        done = self.run_hook(self.write_payload("src/Page.tsx", "<p>메일을 보냈습니다.</p>"))
        self.assertEqual(0, done.returncode, done.stderr)

    def test_garbage_input_fails_open(self):
        done = subprocess.run(["bash", WRAPPER], input="not json", capture_output=True,
                              text=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, done.returncode)


class RegisteredTest(unittest.TestCase):
    def test_setup_registers_and_copies_the_guard(self):
        spec = importlib.util.spec_from_file_location(
            "setup_for_copy_guard", os.path.join(ROOT, "scripts", "setup.py"))
        setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup)
        entry = [e for name, event, e in setup.HOOKS
                 if name == "vibe-harness-ui-copy-guard.sh" and event == "PreToolUse"]
        self.assertTrue(entry, "PreToolUse 에 등록되지 않았다")
        self.assertIn("Edit", entry[0]["matcher"])
        self.assertIn("Write", entry[0]["matcher"])
        self.assertIn("vibe-harness-ui-copy-guard.py", setup.HOOK_HELPERS,
                      "판정 스크립트가 설치되지 않으면 래퍼가 조용히 통과시킨다")


if __name__ == "__main__":
    unittest.main()
