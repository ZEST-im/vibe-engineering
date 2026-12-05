"""보드 저장 방식 둘 — 한 파일과 작업별 파일 — 이 같은 보드를 돌려주는지 고정한다.

## 무엇을 막으려는가

한 파일 방식은 새 태스크를 `tasks` 배열 끝에 붙이고 `next_id` 를 올린다. 두 브랜치가
각자 태스크를 더하면 같은 줄과 같은 번호를 건드려 **병합할 때마다 충돌한다.**
작업별 파일 방식은 태스크마다 파일을 따로 두고, 새 id 에 무작위 꼬리를 붙여
파일 이름까지 겹치지 않게 한다.

## 이 파일의 중심

`GitMergeTest` 다. 임시 저장소에서 실제로 브랜치 둘을 갈라 태스크를 하나씩 더하고
`git merge` 를 돌린다. **같은 시나리오를 한 파일 방식으로 돌리면 실제로 충돌한다는 것**
을 나란히 둔다 — 그게 없으면 작업별 파일 쪽이 통과해도 이 테스트가 무언가를
재고 있는지 알 수 없다.

나머지는 "켜지 않은 보드는 예전 그대로" 와 "켠 보드는 같은 답" 이다. 이 도구는
여러 프로젝트가 같이 쓰므로 앞의 것이 깨지면 전부가 깨진다.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
HOOKS = os.path.join(SCRIPTS, "hooks")
CLI = os.path.join(SCRIPTS, "kanban_edit.py")

# id 발급이 실제 sync.json 의 id_prefix 를 읽는다. 없는 경로로 못 박아 정수 발급으로 고정한다.
NO_SYNC = os.path.join(tempfile.gettempdir(), "vibe-harness-tests-no-sync.json")
os.environ["VIBE_HARNESS_SYNC_CONFIG"] = NO_SYNC

sys.path.insert(0, SCRIPTS)


def _load(name, path):
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


server = _load("vh_server_store", os.path.join(SCRIPTS, "server.py"))
store = server._STORE
kanban_edit = _load("vh_kanban_edit_store", CLI)
search = _load("vh_search_store", os.path.join(SCRIPTS, "search.py"))

SUFFIXED = re.compile(r"^(?:[a-z]+)?\d+[%s]{%d}$" % (store.SUFFIX_ALPHABET, store.SUFFIX_LEN))


def sample_board():
    """상태가 섞인 보드. id 는 정수·접두어·대소문자가 섞여 있다 — 실제 보드가 그렇다."""
    tasks = []
    for n, status in ((1, "done"), (2, "todo"), (3, "in_progress"), (4, "done"), (5, "review")):
        tasks.append({
            "id": n, "title": "작업 %d — 이중 계상 정리" % n, "status": status,
            "details": "세부 %d" % n, "category": "qa", "priority": "medium",
            "created_at": "2026-11-0%dT09:00:00+09:00" % n,
            "updated_at": "2026-11-0%dT10:00:00+09:00" % n,
            "completed_at": "2026-11-0%dT10:00:00+09:00" % n if status == "done" else "",
            "created_by": "tester", "assigned_to": "tester", "position": 0,
        })
    tasks.append({"id": "hg6", "title": "접두어 작업", "status": "todo", "details": "",
                  "created_by": "tester", "assigned_to": "tester"})
    return {"version": 1, "next_id": 7, "tasks": tasks}


def new_dir(board=None):
    d = os.path.join(tempfile.mkdtemp(prefix="vh-store-"), "vibe-harness")
    os.makedirs(d)
    if board is not None:
        with open(os.path.join(d, "kanban.json"), "w", encoding="utf-8") as fh:
            json.dump(board, fh, indent=2, ensure_ascii=False)
    return d


def raw(kdir, *parts):
    with open(os.path.join(kdir, *parts), "rb") as fh:
        return fh.read()


def task_files(kdir):
    tdir = os.path.join(kdir, "tasks")
    return sorted(os.listdir(tdir)) if os.path.isdir(tdir) else []


def pair():
    """같은 보드를 두 방식으로. (한 파일, 작업별 파일)"""
    one = new_dir(sample_board())
    split = new_dir(sample_board())
    store.migrate(split, store.TASK_FILES)
    return one, split


class SingleFileIsUnchangedTest(unittest.TestCase):
    """전환하지 않은 보드는 예전과 똑같다. 이게 깨지면 모든 프로젝트가 깨진다."""

    def test_a_board_without_tasks_dir_is_single_file(self):
        kdir = new_dir(sample_board())
        self.assertEqual(store.SINGLE_FILE, store.layout(kdir))
        self.assertEqual(sample_board(), server._read_kanban(kdir))
        self.assertNotIn(store.STORAGE_KEY, server._read_kanban(kdir))

    def test_writing_produces_the_same_bytes_as_before(self):
        kdir = new_dir(sample_board())
        data = server._read_kanban(kdir)
        server._write_kanban(kdir, data)
        # 예전 구현: json.dump(data, f, indent=2, ensure_ascii=False), 끝 개행 없음.
        self.assertEqual(json.dumps(sample_board(), indent=2, ensure_ascii=False).encode("utf-8"),
                         raw(kdir, "kanban.json"))
        self.assertEqual([], task_files(kdir), "켜지 않았는데 tasks/ 가 생겼다")

    def test_new_ids_are_still_plain_integers(self):
        kdir = new_dir(sample_board())
        task = kanban_edit.add_task(kdir, {"title": "새 작업"})
        self.assertEqual(7, task["id"])
        self.assertEqual(8, server._read_kanban(kdir)["next_id"])

    def test_a_missing_board_reads_as_empty(self):
        kdir = new_dir()
        self.assertEqual({"version": 1, "next_id": 1, "tasks": []}, server._read_kanban(kdir))

    def test_a_missing_next_id_is_derived(self):
        kdir = new_dir({"version": 1, "tasks": [{"id": 4}, {"id": "hg9"}]})
        self.assertEqual(10, server._read_kanban(kdir)["next_id"])


class SameBoardTest(unittest.TestCase):
    """두 방식이 같은 태스크를, 같은 순서로, 같은 번호 하한과 함께 돌려준다."""

    def setUp(self):
        self.one, self.split = pair()

    def test_layout_is_detected(self):
        self.assertEqual(store.SINGLE_FILE, store.layout(self.one))
        self.assertEqual(store.TASK_FILES, store.layout(self.split))

    def test_tasks_and_next_id_are_equal(self):
        a, b = server._read_kanban(self.one), server._read_kanban(self.split)
        self.assertEqual(a["tasks"], b["tasks"])
        self.assertEqual(a["next_id"], b["next_id"])
        self.assertEqual(a["version"], b["version"])

    def test_one_file_per_task(self):
        self.assertEqual(["1.json", "2.json", "3.json", "4.json", "5.json", "hg6.json"],
                         task_files(self.split))
        self.assertEqual([], json.loads(raw(self.split, "kanban.json"))["tasks"])

    def test_search_finds_the_same_records(self):
        def hits(kdir):
            out = search.search(kdir, "이중 계상", 20)
            return out["total"], [(h.get("kind"), h.get("id")) for h in out["hits"]]
        self.assertEqual(hits(self.one), hits(self.split))
        self.assertGreater(hits(self.split)[0], 0, "작업별 파일 보드에서 검색이 0건이다")

    def test_search_records_are_equal(self):
        strip = lambda recs: [(k, r) for k, r in recs]
        self.assertEqual(strip(search.records(self.one, include_docs=False, include_commits=False)),
                         strip(search.records(self.split, include_docs=False, include_commits=False)))

    def test_remote_sync_bundle_is_equal(self):
        a = server._snapshot_source("demo", {"name": "Demo", "kanban_dir": self.one})
        b = server._snapshot_source("demo", {"name": "Demo", "kanban_dir": self.split})
        self.assertEqual(a["tasks"], b["tasks"])
        self.assertEqual(sorted(a), sorted(b), "묶음의 모양이 달라졌다")
        for task in b["tasks"]:
            self.assertNotIn(store.STORAGE_KEY, task)

    def test_archive_hint_measures_task_files(self):
        big = sample_board()
        for task in big["tasks"]:
            task["details"] = "x" * 12000
        one, split = new_dir(big), new_dir(big)
        store.migrate(split, store.TASK_FILES)
        a = server._archive_hint(one, server._read_kanban(one)["tasks"])
        b = server._archive_hint(split, server._read_kanban(split)["tasks"])
        self.assertIsNotNone(a)
        # 작업별 파일 보드의 kanban.json 은 표식뿐이라 늘 작다. 그걸 재면 경고가 영영 안 뜬다.
        self.assertIsNotNone(b, "작업별 파일 보드에서 아카이브 권고가 꺼졌다")
        self.assertEqual(a["done_in_hot"], b["done_in_hot"])

    def test_show_and_set_work_on_both(self):
        for kdir in (self.one, self.split):
            kanban_edit.set_task(kdir, "2", {"status": "done", "details": "끝"})
            self.assertEqual("done", kanban_edit.show_task(kdir, "2", with_links=False)["status"])
            self.assertEqual("접두어 작업",
                             kanban_edit.show_task(kdir, "hg6", with_links=False)["title"])
        self.assertEqual(server._read_kanban(self.one)["tasks"][1]["details"],
                         server._read_kanban(self.split)["tasks"][1]["details"])


class MigrateRoundTripTest(unittest.TestCase):

    def test_round_trip_is_byte_identical(self):
        kdir = new_dir(sample_board())
        before = raw(kdir, "kanban.json")
        self.assertTrue(store.migrate(kdir, store.TASK_FILES)["changed"])
        self.assertTrue(store.migrate(kdir, store.SINGLE_FILE)["changed"])
        self.assertEqual(before, raw(kdir, "kanban.json"))
        self.assertFalse(os.path.isdir(os.path.join(kdir, "tasks")), "tasks/ 가 남았다")

    def test_extra_top_level_keys_survive(self):
        board = sample_board()
        board["columns"] = ["todo", "done"]
        kdir = new_dir(board)
        store.migrate(kdir, store.TASK_FILES)
        self.assertEqual(["todo", "done"], server._read_kanban(kdir)["columns"])
        store.migrate(kdir, store.SINGLE_FILE)
        self.assertEqual(board, json.loads(raw(kdir, "kanban.json")))

    def test_migrating_twice_changes_nothing(self):
        kdir = new_dir(sample_board())
        store.migrate(kdir, store.TASK_FILES)
        snap = {n: raw(kdir, "tasks", n) for n in task_files(kdir)}
        meta = raw(kdir, "kanban.json")
        self.assertFalse(store.migrate(kdir, store.TASK_FILES)["changed"])
        self.assertEqual(snap, {n: raw(kdir, "tasks", n) for n in task_files(kdir)})
        self.assertEqual(meta, raw(kdir, "kanban.json"))

    def test_duplicate_and_case_colliding_ids_are_not_lost(self):
        """옛 보드에는 같은 id 가 둘인 경우가 있고, macOS 는 대소문자만 다른 이름을
        같은 파일로 본다. 이름이 겹치면 뒤의 것이 앞의 것을 덮어 조용히 사라진다."""
        board = {"version": 1, "next_id": 100, "tasks": [
            {"id": 9, "title": "먼저"}, {"id": 9, "title": "나중"},
            {"id": "hgB99", "title": "대문자"}, {"id": "hgb99", "title": "소문자"},
            {"id": "a/b c", "title": "경로 문자"},
        ]}
        kdir = new_dir(board)
        store.migrate(kdir, store.TASK_FILES)
        self.assertEqual(5, len(task_files(kdir)))
        self.assertEqual(5, len({n.casefold() for n in task_files(kdir)}))
        self.assertTrue(all("/" not in n and " " not in n for n in task_files(kdir)))
        titles = sorted(t["title"] for t in server._read_kanban(kdir)["tasks"])
        self.assertEqual(sorted(t["title"] for t in board["tasks"]), titles)
        # 한 번 더 써도 그대로다 — 이름 배정이 흔들리면 여기서 태스크가 섞인다.
        server._write_kanban(kdir, server._read_kanban(kdir))
        self.assertEqual(titles, sorted(t["title"] for t in server._read_kanban(kdir)["tasks"]))
        store.migrate(kdir, store.SINGLE_FILE)
        self.assertEqual(titles, sorted(t["title"] for t in json.loads(raw(kdir, "kanban.json"))["tasks"]))

    def test_cli_migrates_and_reports(self):
        kdir = new_dir(sample_board())
        out = subprocess.run([sys.executable, CLI, "--kanban-dir", kdir, "migrate",
                              "--to", "task-files"], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(0, out.returncode, out.stderr)
        report = json.loads(out.stdout)
        self.assertEqual({"from": "single-file", "to": "task-files", "tasks": 6, "changed": True},
                         report)
        self.assertEqual(6, len(task_files(kdir)))

    def test_an_interrupted_migration_loses_and_duplicates_nothing(self):
        """새 자리에 쓰고 옛 자리를 지우기 전에 멈춘 상태 — 태스크가 두 곳에 다 있다."""
        kdir = new_dir(sample_board())
        tdir = os.path.join(kdir, "tasks")
        os.makedirs(tdir)
        for task in sample_board()["tasks"]:
            with open(os.path.join(tdir, "%s.json" % task["id"]), "w", encoding="utf-8") as fh:
                json.dump(task, fh, ensure_ascii=False)
        self.assertEqual(sample_board()["tasks"], server._read_kanban(kdir)["tasks"])

    def test_a_board_that_does_not_exist_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            store.migrate(new_dir(), store.TASK_FILES)


class TaskFilesWriteTest(unittest.TestCase):

    def setUp(self):
        self.kdir = new_dir(sample_board())
        store.migrate(self.kdir, store.TASK_FILES)

    def snapshot(self):
        return {n: raw(self.kdir, "tasks", n) for n in task_files(self.kdir)}

    def test_adding_a_task_touches_one_new_file_and_nothing_else(self):
        """충돌이 사라지는 이유 그 자체다. kanban.json 이 한 바이트라도 바뀌면
        두 브랜치가 같은 파일을 고친 것이 되어 충돌이 그대로 돌아온다."""
        meta, files = raw(self.kdir, "kanban.json"), self.snapshot()
        task = kanban_edit.add_task(self.kdir, {"title": "새 작업", "created_by": "tester"})
        self.assertEqual(meta, raw(self.kdir, "kanban.json"), "태스크 추가가 kanban.json 을 건드렸다")
        after = self.snapshot()
        self.assertEqual(files, {n: after[n] for n in files}, "다른 태스크 파일이 다시 쓰였다")
        self.assertEqual(["%s.json" % task["id"]], sorted(set(after) - set(files)))

    def test_editing_a_task_touches_only_its_file(self):
        meta, files = raw(self.kdir, "kanban.json"), self.snapshot()
        kanban_edit.set_task(self.kdir, "3", {"details": "고침"})
        after = self.snapshot()
        self.assertEqual(meta, raw(self.kdir, "kanban.json"))
        self.assertEqual(["3.json"], sorted(n for n in after if after[n] != files[n]))

    def test_new_ids_carry_a_random_tail_and_keep_counting(self):
        a = kanban_edit.add_task(self.kdir, {"title": "하나"})
        b = kanban_edit.add_task(self.kdir, {"title": "둘"})
        for task in (a, b):
            self.assertIsInstance(task["id"], str)
            self.assertRegex(task["id"], SUFFIXED)
        self.assertEqual([7, 8], [store.id_number(a["id"]), store.id_number(b["id"])])
        self.assertEqual(9, server._read_kanban(self.kdir)["next_id"])

    def test_two_mints_from_the_same_state_differ(self):
        """두 브랜치가 같은 상태에서 각자 발급하는 상황. 번호는 같고 id 는 달라야 한다."""
        data = server._read_kanban(self.kdir)
        ids = {server._mint_id(dict(data), None)[0] for _ in range(40)}
        self.assertGreater(len(ids), 30, "꼬리가 무작위가 아니다")
        self.assertEqual({7}, {store.id_number(i) for i in ids})

    def test_the_prefix_still_applies(self):
        tid, nxt = server._mint_id(server._read_kanban(self.kdir), "hg")
        self.assertRegex(tid, r"^hg7[%s]{3}$" % store.SUFFIX_ALPHABET)
        self.assertEqual(8, nxt)

    def test_id_number_reads_through_the_tail(self):
        self.assertEqual(431, store.id_number("431kqz"))
        self.assertEqual(431, store.id_number("hg431kqz"))
        self.assertEqual(431, store.id_number("hg431"))
        self.assertEqual(431, store.id_number(431))
        self.assertIsNone(store.id_number("no-digits"))
        self.assertIs(server.id_number, store.id_number)

    def test_existing_integer_ids_are_untouched(self):
        ids = [t["id"] for t in server._read_kanban(self.kdir)["tasks"]]
        self.assertEqual([1, 2, 3, 4, 5, "hg6"], ids)

    def test_archived_numbers_are_not_reissued(self):
        """파일이 사라지면 번호를 알 길이 없다. 하한을 kanban.json 에 적어 둔다."""
        kanban_edit.add_task(self.kdir, {"title": "곧 끝날 작업", "status": "done"})
        data = server._read_kanban(self.kdir)
        self.assertEqual(8, data["next_id"])
        done = [t for t in data["tasks"] if t.get("status") == "done"]
        server._archive_tasks(self.kdir, done)
        data["tasks"] = [t for t in data["tasks"] if t.get("status") != "done"]
        server._write_kanban(self.kdir, data)
        self.assertEqual(8, json.loads(raw(self.kdir, "kanban.json"))["next_id"])
        self.assertEqual(8, server._read_kanban(self.kdir)["next_id"])
        self.assertEqual(8, store.id_number(server._new_task(server._read_kanban(self.kdir),
                                                             {"title": "다음"})[1]["id"]))
        self.assertEqual(["2.json", "3.json", "5.json", "hg6.json"], task_files(self.kdir),
                         "아카이브한 태스크의 파일이 남았다")

    def test_a_task_an_old_tool_appended_to_kanban_json_is_kept(self):
        """전환을 모르는 옛 버전이 kanban.json 에 직접 붙인 태스크. 버리면 조용한 유실이다."""
        meta = json.loads(raw(self.kdir, "kanban.json"))
        meta["tasks"].append({"id": 50, "title": "옛 도구가 붙임"})
        with open(os.path.join(self.kdir, "kanban.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        self.assertIn(50, [t["id"] for t in server._read_kanban(self.kdir)["tasks"]])
        server._write_kanban(self.kdir, server._read_kanban(self.kdir))
        self.assertIn("50.json", task_files(self.kdir))
        self.assertEqual([], json.loads(raw(self.kdir, "kanban.json"))["tasks"])

    def test_a_broken_task_file_is_an_error_not_a_missing_task(self):
        """병합 표식이 남은 파일을 건너뛰면 그 태스크가 보드에서 에러 없이 사라진다."""
        with open(os.path.join(self.kdir, "tasks", "3.json"), "w", encoding="utf-8") as fh:
            fh.write("<<<<<<< HEAD\n{}\n")
        with self.assertRaises(ValueError) as ctx:
            server._read_kanban(self.kdir)
        self.assertIn("3.json", str(ctx.exception))

    def test_an_emptied_board_stays_task_files_after_a_clone(self):
        """git 은 빈 디렉터리를 추적하지 않는다. 표식이 디렉터리뿐이면 클론한 쪽에서
        한 파일 방식으로 되돌아가 다음 태스크가 정수 id 로 kanban.json 에 붙는다."""
        data = server._read_kanban(self.kdir)
        data["tasks"] = []
        server._write_kanban(self.kdir, data)
        os.rmdir(os.path.join(self.kdir, "tasks"))          # 클론이 하는 일
        self.assertEqual(store.TASK_FILES, store.layout(self.kdir))
        task = kanban_edit.add_task(self.kdir, {"title": "다시 시작"})
        self.assertRegex(task["id"], SUFFIXED)
        self.assertEqual(["%s.json" % task["id"]], task_files(self.kdir))

    def test_a_stale_single_file_dict_cannot_undo_the_migration(self):
        """전환 전에 읽어 둔 dict 를 전환 뒤에 쓴다. 방식은 디스크를 따라야 한다."""
        kdir = new_dir(sample_board())
        stale = server._read_kanban(kdir)
        store.migrate(kdir, store.TASK_FILES)
        server._write_kanban(kdir, stale)
        self.assertEqual(store.TASK_FILES, store.layout(kdir))
        self.assertEqual([], json.loads(raw(kdir, "kanban.json"))["tasks"])
        self.assertEqual(6, len(task_files(kdir)))


class OverHttpTest(unittest.TestCase):
    """서버 API 가 두 방식에서 같은 답을 낸다 — 보드 화면(kanban.html)은 API 만 읽는다."""

    @classmethod
    def setUpClass(cls):
        cls.one, cls.split = pair()
        cls._projects = server.load_projects
        server.load_projects = lambda: {"one": {"name": "One", "kanban_dir": cls.one},
                                        "split": {"name": "Split", "kanban_dir": cls.split}}
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_port

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=3)
        server.load_projects = cls._projects

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_1_reads_agree(self):
        self.assertEqual(self.call("GET", "/api/one/tasks"), self.call("GET", "/api/split/tasks"))
        self.assertEqual(self.call("GET", "/api/one/stats"), self.call("GET", "/api/split/stats"))
        self.assertEqual(self.call("GET", "/api/one/export")["tasks"],
                         self.call("GET", "/api/split/export")["tasks"])
        both = {p["key"]: p["exists"] for p in self.call("GET", "/api/projects")}
        self.assertEqual({"one": True, "split": True}, both)

    def test_2_archive_agrees(self):
        a = self.call("POST", "/api/one/archive", {})
        b = self.call("POST", "/api/split/archive", {})
        self.assertEqual(a, b)
        self.assertEqual(2, b["archived"])
        self.assertEqual(self.call("GET", "/api/one/stats"), self.call("GET", "/api/split/stats"))
        self.assertEqual(self.call("GET", "/api/one/tasks"), self.call("GET", "/api/split/tasks"))
        self.assertEqual(raw(self.one, "archive", "2026-11.json"),
                         raw(self.split, "archive", "2026-11.json"))
        self.assertEqual(["2.json", "3.json", "5.json", "hg6.json"], task_files(self.split))

    def test_3_a_posted_task_lands_in_its_own_file(self):
        meta = raw(self.split, "kanban.json")
        task = self.call("POST", "/api/split/tasks", {"title": "HTTP 로 추가", "created_by": "tester"})
        self.assertRegex(task["id"], SUFFIXED)
        self.assertEqual(7, store.id_number(task["id"]))
        self.assertIn("%s.json" % task["id"], task_files(self.split))
        self.assertEqual(meta, raw(self.split, "kanban.json"))
        got = {t["id"]: t["title"] for t in self.call("GET", "/api/split/tasks")}
        self.assertEqual("HTTP 로 추가", got[task["id"]])
        # 꼬리 붙은 id 로도 수정 경로가 닿는다.
        self.call("PUT", "/api/split/tasks/%s" % task["id"], {"details": "고침"})
        saved = json.loads(raw(self.split, "tasks", "%s.json" % task["id"]))
        self.assertEqual("고침", saved["details"])


def git(cwd, *args, check=True):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="tester", GIT_AUTHOR_EMAIL="tester@example.invalid",
               GIT_COMMITTER_NAME="tester", GIT_COMMITTER_EMAIL="tester@example.invalid")
    out = subprocess.run(["git", "-c", "commit.gpgsign=false"] + list(args), cwd=cwd, env=env,
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    if check and out.returncode != 0:
        raise AssertionError("git %s 실패:\n%s\n%s" % (" ".join(args), out.stdout, out.stderr))
    return out


@unittest.skipUnless(shutil.which("git"), "git 이 없다")
class GitMergeTest(unittest.TestCase):
    """같은 기준 커밋에서 갈라진 두 브랜치가 태스크를 하나씩 더하고 병합한다."""

    def make_repo(self, split):
        repo = tempfile.mkdtemp(prefix="vh-merge-")
        kdir = os.path.join(repo, "vibe-harness")
        os.makedirs(kdir)
        with open(os.path.join(kdir, "kanban.json"), "w", encoding="utf-8") as fh:
            json.dump(sample_board(), fh, indent=2, ensure_ascii=False)
        git(repo, "init", "-q", "-b", "main")
        if split:
            self.cli(kdir, "migrate", "--to", "task-files")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        return repo, kdir

    def cli(self, kdir, *args):
        out = subprocess.run([sys.executable, CLI, "--kanban-dir", kdir] + list(args),
                             capture_output=True, text=True, encoding="utf-8", timeout=60,
                             env=dict(os.environ, VIBE_HARNESS_SYNC_CONFIG=NO_SYNC))
        self.assertEqual(0, out.returncode, out.stderr)
        return json.loads(out.stdout)

    def add_on_branch(self, repo, kdir, branch, title):
        git(repo, "checkout", "-q", "-b", branch, "main")
        task = self.cli(kdir, "add", title, "--created-by", "tester")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", title)
        return task["id"]

    def test_task_files_merge_without_conflict_and_keep_both(self):
        repo, kdir = self.make_repo(split=True)
        a = self.add_on_branch(repo, kdir, "feat/a", "브랜치 A 의 작업")
        b = self.add_on_branch(repo, kdir, "feat/b", "브랜치 B 의 작업")
        # 둘 다 같은 번호를 집는다 — 이 테스트가 재려는 바로 그 상황이다.
        self.assertEqual(store.id_number(a), store.id_number(b))
        self.assertNotEqual(a, b)

        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge a", "feat/a")
        merged = git(repo, "merge", "--no-ff", "-m", "merge b", "feat/b", check=False)
        self.assertEqual(0, merged.returncode, "병합이 충돌했다:\n" + merged.stdout + merged.stderr)
        self.assertEqual("", git(repo, "status", "--porcelain").stdout)

        board = server._read_kanban(kdir)
        by_id = {t["id"]: t["title"] for t in board["tasks"]}
        self.assertEqual("브랜치 A 의 작업", by_id[a])
        self.assertEqual("브랜치 B 의 작업", by_id[b])
        self.assertEqual(8, len(board["tasks"]))
        self.assertEqual(len(board["tasks"]), len(by_id), "병합 뒤 id 가 겹친다")
        # 기존 번호는 그대로다 — 커밋·PR 에 적힌 번호가 다른 태스크를 가리키면 안 된다.
        self.assertEqual([1, 2, 3, 4, 5, "hg6"], [t["id"] for t in board["tasks"]][:6])
        # 다음 발급은 두 작업 뒤 번호다.
        self.assertEqual(store.id_number(a) + 1, board["next_id"])

    def test_rebasing_one_branch_onto_the_other_also_works(self):
        repo, kdir = self.make_repo(split=True)
        a = self.add_on_branch(repo, kdir, "feat/a", "A")
        b = self.add_on_branch(repo, kdir, "feat/b", "B")
        out = git(repo, "rebase", "-q", "feat/a", check=False)
        self.assertEqual(0, out.returncode, out.stdout + out.stderr)
        self.assertEqual({a, b}, {t["id"] for t in server._read_kanban(kdir)["tasks"]} - {1, 2, 3, 4, 5, "hg6"})

    def test_the_same_scenario_conflicts_in_a_single_file(self):
        """대조군. 이게 충돌하지 않으면 위 테스트는 아무것도 재고 있지 않다."""
        repo, kdir = self.make_repo(split=False)
        a = self.add_on_branch(repo, kdir, "feat/a", "브랜치 A 의 작업")
        b = self.add_on_branch(repo, kdir, "feat/b", "브랜치 B 의 작업")
        self.assertEqual(a, b, "한 파일 방식은 두 브랜치가 같은 id 를 발급한다")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge a", "feat/a")
        merged = git(repo, "merge", "--no-ff", "-m", "merge b", "feat/b", check=False)
        self.assertNotEqual(0, merged.returncode, "한 파일 방식이 충돌 없이 병합됐다")
        self.assertIn("kanban.json", merged.stdout + merged.stderr)


class HooksReadBothLayoutsTest(unittest.TestCase):
    """훅은 스킬 디렉토리와 떨어져 살고 예전에는 kanban.json 을 직접 열었다."""

    @classmethod
    def setUpClass(cls):
        cls.hook = _load("vh_record_run_store", os.path.join(HOOKS, "vibe-harness-record-run.py"))

    def test_the_run_recorder_finds_the_in_progress_task(self):
        one, split = pair()
        self.assertEqual(3, self.hook.resolve_task_id(one, "tester"))
        self.assertEqual(3, self.hook.resolve_task_id(split, "tester"))

    def test_the_run_recorder_syncs_tokens_into_the_task_file(self):
        one, split = pair()
        for kdir in (one, split):
            self.assertTrue(self.hook.append_direct(kdir, {"task_id": 3, "tokens": 1200,
                                                           "session_id": "s", "agent": "a"}))
            task = next(t for t in server._read_kanban(kdir)["tasks"] if t["id"] == 3)
            self.assertEqual(1200, task["tokens_used"])
        self.assertEqual([], json.loads(raw(split, "kanban.json"))["tasks"])

    def test_the_session_start_hint_counts_task_files(self):
        big = sample_board()
        for n in range(10, 45):
            big["tasks"].append({"id": n, "title": "끝난 작업", "status": "done"})
        one, split = new_dir(big), new_dir(big)
        store.migrate(split, store.TASK_FILES)
        outs = []
        for kdir in (one, split):
            out = subprocess.run([sys.executable, os.path.join(SCRIPTS, "kanban_store.py"),
                                  "hint", kdir], capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(0, out.returncode, out.stderr)
            outs.append(out.stdout.strip().split("|")[0])
        self.assertEqual(["37", "37"], outs)

    def test_the_session_start_hook_asks_the_store(self):
        with open(os.path.join(HOOKS, "vibe-harness-session-start.sh"), encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn('"$store" hint', body)
        self.assertIn('"$KSTORE" count', body)


class OneImplementationTest(unittest.TestCase):
    """`kanban.json` 을 직접 여는 코드는 `kanban_store.py` 뿐이다.

    읽는 곳이 여럿이면 저장 방식을 바꿀 때 하나가 빠지고, 빠진 쪽은 작업별 파일
    보드를 **빈 보드로** 읽는다 — 검색은 0건, 승격은 '올릴 것 없음', 훅은 태스크 없음.
    전부 에러 없이 틀린 답이다.
    """

    # 파일 이름만 따로 떼어 쓴 문자열 — 경로를 조립할 때의 형태다. 메시지·주석 속의
    # `vibe-harness/kanban.json` 은 잡지 않는다.
    OPENS = re.compile(r"""["']kanban\.json["']""")
    # 옛 설치본 옆에서 도는 훅의 폴백. 정본을 못 찾았을 때만 탄다.
    FALLBACKS = {"hooks/vibe-harness-record-run.py": 2}

    def sources(self):
        for base, _dirs, names in os.walk(SCRIPTS):
            for name in sorted(names):
                if name.endswith((".py", ".sh")):
                    full = os.path.join(base, name)
                    yield os.path.relpath(full, SCRIPTS).replace(os.sep, "/"), full

    def test_nothing_else_builds_the_board_path(self):
        offenders = {}
        for rel, full in self.sources():
            if rel == "kanban_store.py":
                continue
            with open(full, encoding="utf-8") as fh:
                hits = len(self.OPENS.findall(fh.read()))
            if hits > self.FALLBACKS.get(rel, 0):
                offenders[rel] = hits
        self.assertEqual({}, offenders,
                         "kanban.json 경로를 직접 만든다 — kanban_store 를 불러야 한다")

    def test_the_pattern_catches_the_old_code(self):
        """검사가 실제로 무언가를 잡는지. 고치기 전 코드의 형태 그대로다."""
        old = ('kp = os.path.join(kanban_dir, "kanban.json")',
               'board = _load_json(os.path.join(kanban_dir, "kanban.json")) or {}',
               'with open(os.path.join(os.path.expanduser(kdir), "kanban.json"),')
        for line in old:
            self.assertTrue(self.OPENS.search(line), line)

    def test_the_store_is_installed_everywhere_the_server_is(self):
        setup = _load("vh_setup_store", os.path.join(SCRIPTS, "setup.py"))
        enroll = _load("vh_enroll_store", os.path.join(SCRIPTS, "enroll.py"))
        self.assertIn("kanban_store.py", setup.SKILL_RUNTIME_FILES)
        self.assertIn(("scripts/kanban_store.py", "kanban_store.py"), enroll.SKILL_CODE_FILES)


if __name__ == "__main__":
    unittest.main()
