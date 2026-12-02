"""Synthetic databases only. Never opens the user's WorkBuddy data."""
import importlib.util
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import time
import unittest

spec = importlib.util.spec_from_file_location("wb_collector", Path(__file__).parents[1] / "app" / "collector.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-pet-tests-")
        self.root = Path(self.tmp.name)
        c.DB_PATH = self.root / "with space # 中文.db"
        c.OUT_DIR = self.root
        c.CACHE_PATH = self.root / "cache.json"
        c.CREDITS_PATH = self.root / "credits.json"
        c.AUDIT_DIR = self.root / "audit"
        c.PROJECTS_DIR = self.root / "projects"
        c.PROMPT_MAX_CHARS = 200
        c.ACCOUNT_ROOT = self.root / "accounts"
        c.ACCOUNT_SNAPSHOT = c.ACCOUNT_ROOT / "snapshot.json"
        c.PLUGIN_ACCOUNT_DIR = c.ACCOUNT_ROOT / "plugins"
        c._audit_state.clear()
        c._audit_day = ""
        c._prompt_state.clear()
        self.now = int(time.time() * 1000)
        with closing(sqlite3.connect(c.DB_PATH)) as db, db:
            db.executescript("""
                CREATE TABLE sessions(id TEXT, title TEXT, custom_title TEXT, status TEXT,
                    unread INT, cwd TEXT, model TEXT, created_at INT, updated_at INT,
                    last_activity_at INT, deleted_at INT, is_playground INT);
                CREATE TABLE session_usage(session_id TEXT, used INT, size INT,
                    updated_at INT, credit_json TEXT);
            """)
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("s1", "synthetic task", None, "working", 0, "", "", self.now,
                        self.now, self.now, None, 0))
            db.execute("INSERT INTO session_usage VALUES(?,?,?,?,?)", ("s1", 100, 1000, self.now, "{}"))

    def tearDown(self):
        self.tmp.cleanup()

    def change_status(self, value):
        with closing(sqlite3.connect(c.DB_PATH)) as db, db:
            db.execute("UPDATE sessions SET status=?,updated_at=?", (value, self.now + 1))

    def test_readonly_uri_with_spaces_hash_and_unicode(self):
        db = c._ro_connect(c.DB_PATH)
        try:
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM sessions")
        finally:
            db.close()

    def test_workbuddy_process_names_old_and_new(self):
        original = c._processes
        try:
            for name in ("WorkBuddy.exe", "workbuddy.exe", "WorkBuddy-app.exe", "WORKBUDDY-APP.EXE"):
                c._processes = lambda n=name: {100: n}
                self.assertTrue(c._workbuddy_running(), name)
            c._processes = lambda: {100: "WorkBuddyUpdateService.exe", 101: "explorer.exe"}
            self.assertFalse(c._workbuddy_running())
        finally:
            c._processes = original

    def test_latest_user_prompt_filters_reminder_and_increments(self):
        proj = c.PROJECTS_DIR / "e-proj"          # cwd "E:/proj" 推出的项目目录
        proj.mkdir(parents=True, exist_ok=True)
        path = proj / "s1.jsonl"
        first = {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text":
             '<system-reminder data-role="user-context">注入的上下文</system-reminder>\n'
             '<user_query>帮我改个 bug</user_query>'}]}
        path.write_text(json.dumps(first, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(c.latest_user_prompt("s1", "E:/proj"), "帮我改个 bug")

        def append(entry):
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        append({"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "助手回复不该覆盖"}]})
        self.assertEqual(c.latest_user_prompt("s1", "E:/proj"), "帮我改个 bug")
        append({"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "第二条\n用户消息"}]})
        self.assertEqual(c.latest_user_prompt("s1", "E:/proj"), "第二条 用户消息")

    def test_collect_exposes_prompt_without_session_file(self):
        state = c.collect()
        self.assertEqual(state["active"]["prompt"], "")

    def test_legacy_database_keeps_unattributed_credits_visible(self):
        c.update_daily_credits({"unknown": {"s1": 0}}, "unknown")
        ledger = json.loads(c.CREDITS_PATH.read_text(encoding="utf-8"))
        ledger["accounts"]["unknown"]["today"] = 3.5
        c.CREDITS_PATH.write_text(json.dumps(ledger), encoding="utf-8")
        c.ACCOUNT_SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        c.ACCOUNT_SNAPSHOT.write_text(json.dumps({"primary": {"uid": "signed-in"}}), encoding="utf-8")
        usage = c.collect()["usage"]
        self.assertEqual(usage["credits_today"], 3.5)
        self.assertEqual(usage["account_id"], "unknown")
        self.assertEqual(usage["account_label"], "")

    def test_collect_uses_latest_user_prompt(self):
        proj = c.PROJECTS_DIR / "p"
        proj.mkdir(parents=True, exist_ok=True)
        (proj / "s1.jsonl").write_text(
            json.dumps({"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "<user_query>桌宠显示这个</user_query>"}
            ]}, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(c.collect()["active"]["prompt"], "桌宠显示这个")

    def test_missing_database_not_created(self):
        missing = self.root / "missing.db"
        with self.assertRaises(sqlite3.OperationalError):
            c._ro_connect(missing)
        self.assertFalse(missing.exists())

    def test_missing_database_is_not_empty_success(self):
        c.DB_PATH = self.root / "missing.db"
        with self.assertRaises(FileNotFoundError):
            c.collect()

    def test_first_poll_does_not_replay_history(self):
        self.change_status("completed")
        self.assertIsNone(c.collect()["event"])

    def test_completion_survives_a_missed_ui_poll(self):
        c.collect()
        self.change_status("completed")
        event = c.collect()["event"]
        self.assertEqual(event["type"], "done")
        self.assertEqual(c.collect()["event"], event)
        self.assertEqual(c.collect()["event"]["seq"], 1)

    def test_error_event_is_distinct(self):
        c.collect()
        self.change_status("error")
        self.assertEqual(c.collect()["event"]["type"], "error")

    def test_unchanged_poll_does_not_rewrite_caches(self):
        c.collect()
        before = [p.stat().st_mtime_ns for p in (c.CACHE_PATH, c.CREDITS_PATH)]
        c.collect()
        self.assertEqual(before, [p.stat().st_mtime_ns for p in (c.CACHE_PATH, c.CREDITS_PATH)])

    def test_daily_credit_increment_and_reset(self):
        self.assertEqual(c.update_daily_credits({"acc1": {"s1": 10}}, "acc1")[0], 0)
        self.assertEqual(c.update_daily_credits({"acc1": {"s1": 12}}, "acc1")[0], 2)
        self.assertEqual(c.update_daily_credits({"acc1": {"s1": 2}}, "acc1")[0], 2)
        self.assertEqual(c.update_daily_credits({"acc1": {"s1": 3}}, "acc1")[0], 3)

    def test_daily_credits_are_separate_per_account(self):
        c.update_daily_credits({"a": {"s1": 10}, "b": {"s2": 100}}, "a")
        self.assertEqual(c.update_daily_credits({"a": {"s1": 15}, "b": {"s2": 100}}, "a")[0], 5)
        self.assertEqual(c.update_daily_credits({"a": {"s1": 15}, "b": {"s2": 100}}, "b")[0], 0)
        c.update_daily_credits({"a": {"s1": 15}, "b": {"s2": 130}}, "b")
        result = c.update_daily_credits({"a": {"s1": 15}, "b": {"s2": 130}}, "b")
        self.assertEqual(result[0], 30)
        self.assertEqual(result[2]["a"]["today"], 5)
        # 切回 a 时不受 b 的消耗影响
        self.assertEqual(c.update_daily_credits({"a": {"s1": 15}, "b": {"s2": 130}}, "a")[0], 5)

    def test_legacy_single_ledger_is_rebuilt_not_attributed(self):
        from datetime import date
        c.CREDITS_PATH.write_text(json.dumps({"date": date.today().isoformat(),
                                              "base": {"s1": 10}, "today": 999.0,
                                              "since": "旧账本"}), encoding="utf-8")
        self.assertEqual(c.update_daily_credits({"a": {"s1": 10}}, "a")[0], 0)
        saved = json.loads(c.CREDITS_PATH.read_text(encoding="utf-8"))
        self.assertIn("accounts", saved)
        self.assertNotIn("today", saved)

    def test_current_account_from_snapshot(self):
        c.ACCOUNT_ROOT.mkdir(parents=True, exist_ok=True)
        c.ACCOUNT_SNAPSHOT.write_text(json.dumps({"primary": {
            "uid": "a", "enterpriseName": "WorkBuddy教育公益版"}}), encoding="utf-8")
        self.assertEqual(c.current_account({"s1": "a"}, ["s1"])[0], "a")
        self.assertEqual(c.account_label("a", c._read_account_snapshot()), "教育公益版")

    def test_current_account_falls_back_to_recent_session(self):
        self.assertEqual(c.current_account({"s1": "b"}, ["s1"])[0], "b")

    def test_account_label_from_user_directory(self):
        (c.ACCOUNT_ROOT / "user-x-personal").mkdir(parents=True, exist_ok=True)
        (c.ACCOUNT_ROOT / "user-y-fysxmvfpz6dc").mkdir(parents=True, exist_ok=True)
        self.assertEqual(c.account_label("x", {}), "个人版")
        self.assertEqual(c.account_label("y", {}), "企业版")

    def test_collect_groups_credits_by_account(self):
        with closing(sqlite3.connect(c.DB_PATH)) as db, db:
            db.execute("ALTER TABLE sessions ADD COLUMN user_id TEXT")
            db.execute("UPDATE sessions SET user_id=?", ("acct-a",))
        c.ACCOUNT_ROOT.mkdir(parents=True, exist_ok=True)
        c.ACCOUNT_SNAPSHOT.write_text(json.dumps({"primary": {
            "uid": "acct-a", "enterpriseName": "WorkBuddy教育公益版"}}), encoding="utf-8")
        state = c.collect()
        self.assertEqual(state["usage"]["account_id"], "acct-a")
        self.assertEqual(state["usage"]["account_label"], "教育公益版")
        self.assertIn("acct-a", state["usage"]["accounts"])

    def test_approval_incomplete_line_and_later_decision(self):
        from datetime import date
        c.AUDIT_DIR.mkdir()
        path = c.AUDIT_DIR / (date.today().isoformat() + ".jsonl")
        event = {"toolCallId": "t1", "eventType": "file.needs-approval", "timestamp": self.now}
        raw = json.dumps(event).encode()
        path.write_bytes(raw[:20])
        self.assertEqual(c.pending_approvals(self.now), [])
        with path.open("ab") as f:
            f.write(raw[20:] + b"\n")
        self.assertEqual(len(c.pending_approvals(self.now)), 1)
        with path.open("ab") as f:
            f.write(json.dumps({"toolCallId": "t1", "eventType": "file.approved", "decision": "allow"}).encode() + b"\n")
        self.assertEqual(c.pending_approvals(self.now), [])

    # ---- 待确认提醒：别再无声消失 -------------------------------------------

    def append_audit(self, entries, day_file=None, spool_name=None):
        c.AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        if day_file is None:
            from datetime import date
            day_file = f"{date.today().isoformat()}.jsonl"
        directory = c.AUDIT_DIR
        if spool_name:
            directory = c.AUDIT_DIR / "spool"
            directory.mkdir(parents=True, exist_ok=True)
            day_file = spool_name
        path = directory / day_file
        with path.open("ab") as f:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False).encode() + b"\n")
        return path

    def test_pending_outlives_the_old_fifteen_minute_window(self):
        """挂起 40 分钟的确认仍然要提醒，旧版 15 分钟 TTL 会直接吞掉。"""
        late = self.now - 40 * 60 * 1000
        self.append_audit([{"toolCallId": "t1", "eventType": "file.needs-approval",
                            "timestamp": late, "decision": "info",
                            "messageParams": {"paths": "C:/a/报告.docx"}}])
        pending = c.pending_approvals(self.now)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["label"], "报告.docx")

    def test_allowed_event_does_not_clear_pending(self):
        """allow-listed / sandbox-executed 只是放行记录，不是用户点了确认。"""
        self.append_audit([
            {"toolCallId": "t1", "eventType": "file-safety.needs-approval",
             "timestamp": self.now, "decision": "info", "messageParams": {"paths": "C:/a/x.txt"}},
            {"toolCallId": "t1", "eventType": "file-safety.allow-listed",
             "timestamp": self.now + 1, "decision": "allowed"},
            {"toolCallId": "t1", "eventType": "command-safety.sandbox-executed",
             "timestamp": self.now + 2, "decision": "allowed"},
        ])
        self.assertEqual(len(c.pending_approvals(self.now)), 1)

    def test_denied_event_clears_pending(self):
        self.append_audit([
            {"toolCallId": "t1", "eventType": "file-safety.needs-approval",
             "timestamp": self.now, "decision": "info", "messageParams": {"paths": "C:/a/x.txt"}},
            {"toolCallId": "t1", "eventType": "file-safety.denied",
             "timestamp": self.now + 1, "decision": "denied"},
        ])
        self.assertEqual(c.pending_approvals(self.now), [])

    def test_network_ask_matched_is_a_pending_prompt(self):
        """联网确认的事件名叫 ask-matched，不是 needs-approval，旧版完全没认。"""
        self.append_audit([
            {"toolCallId": "n1", "eventType": "network.ask-matched",
             "timestamp": self.now, "decision": "info",
             "messageParams": {"target": "python123.io"}},
        ])
        pending = c.pending_approvals(self.now)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["label"], "python123.io")
        self.assertEqual(pending[0]["kind"], "network")
        self.append_audit([{"toolCallId": "n1", "eventType": "network.approved",
                            "timestamp": self.now + 5, "decision": "approved"}])
        self.assertEqual(c.pending_approvals(self.now), [])

    def test_sensitive_protection_detected_waits_for_resolution(self):
        self.append_audit([{"toolCallId": "p1", "eventType": "sensitive-protection.detected",
                            "timestamp": self.now, "decision": "info",
                            "messageParams": {"contentPreview": "JSJX****2589"}}])
        self.assertEqual(len(c.pending_approvals(self.now)), 1)
        self.append_audit([{"toolCallId": "p1",
                            "eventType": "sensitive-protection.approval-resolved",
                            "timestamp": self.now + 3, "decision": "approved"}])
        self.assertEqual(c.pending_approvals(self.now), [])

    def test_bulk_delete_pending_is_recognised(self):
        self.append_audit([{"toolCallId": "b1",
                            "eventType": "file-safety.bulk-delete.needs-approval",
                            "timestamp": self.now, "decision": "info",
                            "messageParams": {"targets": "C:/tmp/_tmp_wdp", "count": 62}}])
        pending = c.pending_approvals(self.now)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["label"], "_tmp_wdp")

    def test_finished_session_drops_stale_pending(self):
        """客户端崩溃留下的孤儿确认：会话已结束就不再提醒。"""
        self.append_audit([{"toolCallId": "t1", "eventType": "file-safety.needs-approval",
                            "timestamp": self.now, "decision": "info",
                            "sessionId": "s1", "messageParams": {"paths": "C:/a/x.txt"}}])
        self.assertEqual(len(c.pending_approvals(self.now, {"s1": "working"})), 1)
        self.assertEqual(c.pending_approvals(self.now, {"s1": "completed"}), [])
        self.assertEqual(c.pending_approvals(self.now, {"s1": "archived"}), [])
        self.assertEqual(c.pending_approvals(self.now, {}), [])

    def test_pending_is_read_from_spool_segment(self):
        """客户端重启后事件写进带进程号的 spool 段，别漏。"""
        self.append_audit([{"toolCallId": "t1", "eventType": "file-safety.needs-approval",
                            "timestamp": self.now, "decision": "info",
                            "messageParams": {"paths": "C:/a/x.txt"}}],
                          spool_name="audit-spool-4242-" + __import__("datetime").date.today().isoformat() + ".jsonl")
        self.assertEqual(len(c.pending_approvals(self.now)), 1)

    def test_collect_reports_pending_for_working_session(self):
        with closing(sqlite3.connect(c.DB_PATH)) as db, db:
            db.execute("UPDATE sessions SET status='working'")
        self.append_audit([{"toolCallId": "t1", "eventType": "file-safety.needs-approval",
                            "timestamp": self.now, "decision": "info",
                            "sessionId": "s1", "messageParams": {"paths": "C:/a/x.txt"}}])
        state = c.collect()
        self.assertEqual(state["pending"]["count"], 1)
        self.assertEqual(state["pending"]["kind"], "file-safety")


if __name__ == "__main__":
    unittest.main()
