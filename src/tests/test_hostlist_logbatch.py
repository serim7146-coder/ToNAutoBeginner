"""FT: 画面のログをまとめて差し込む。

画面のログは 1 行ごとに受付箱へ入れず、ためて 1 回の差し込み・削除・スクロール・オーバーレイ更新で流す。
偽の Tk（本物の窓は出さない）。
"""
from tests.support import *  # noqa: F401,F403
import types
import UiInbox


class _FakeLogText:
    def __init__(self):
        self.lines, self.state, self.inserts, self.deletes, self.sees = [], None, [], [], []
        self.at_bottom = True           # False なら遡って読んでいる（yview の下端が 1 未満）

    def config(self, **kwargs):
        self.state = kwargs.get("state", self.state)

    def insert(self, index, text):
        self.inserts.append(text)
        for part in text.splitlines(keepends=True):
            self.lines.append(part)

    def delete(self, start, end):
        self.deletes.append((start, end))
        del self.lines[:int(end.split(".", 1)[0]) - 1]

    def see(self, index):
        self.sees.append(index)

    def yview(self):
        return (0.0, 1.0 if self.at_bottom else 0.5)


class _FakeOverlay:
    def __init__(self):
        self._closed = False
        self.many, self.single = [], []

    def append_many(self, msgs):
        self.many.append(list(msgs))


class _FakeApp:
    _log = mainGUI.App._log
    _flush_log_lines = mainGUI.App._flush_log_lines
    _append_log_lines = mainGUI.App._append_log_lines
    _log_at_bottom = mainGUI.App._log_at_bottom
    _append_log_text = mainGUI.App._append_log_text

    def __init__(self):
        self.log_text = _FakeLogText()
        self._log_line_count = 0
        self._log_pending, self._log_pending_lock, self._log_flush_queued = [], threading.Lock(), False
        self._overlay = None
        self.afters = []                # after(0, func) の依頼

    def after(self, ms, func, *args):
        self.afters.append(func)


class TestLogBatching(unittest.TestCase):
    def setUp(self):
        self.written = []
        p = patch.object(DebugLog, "write", side_effect=self.written.append)
        p.start()
        self.addCleanup(p.stop)
        self.app = _FakeApp()

    def test_five_lines_make_one_request_and_one_insert(self):
        app = self.app
        for i in range(5):
            app._log(f"行{i}")
        self.assertEqual(len(app.afters), 1, "流す依頼は 1 件だけ")
        self.assertEqual(app.log_text.inserts, [], "流すまでは表示しない")
        app.afters[0]()
        self.assertEqual(len(app.log_text.inserts), 1)
        text = app.log_text.inserts[0]
        positions = [text.index(f"行{i}") for i in range(5)]
        self.assertEqual(positions, sorted(positions), "入れた順")
        self.assertEqual(text.count("\n"), 5)
        self.assertEqual(app.log_text.sees, ["end"])
        self.assertEqual(app.log_text.state, "disabled")
        self.assertEqual(app._log_line_count, 5)

    def test_after_a_flush_the_next_log_queues_again(self):
        app = self.app
        app._log("a")
        app._log("b")
        app.afters.pop()()
        self.assertFalse(app._log_flush_queued)
        app._log("c")
        self.assertEqual(len(app.afters), 1, "また 1 件")
        app.afters.pop()()
        self.assertEqual(len(app.log_text.inserts), 2)
        self.assertEqual(len(app.log_text.lines), 3)

    def test_the_inbox_gets_one_request_and_it_runs_on_the_tk_thread(self):
        """別のスレッドから 5 回 _log → 受付箱に 1 件。名前は _flush_log_lines（CPU の記録の名前）"""
        app = self.app
        inbox = UiInbox.UiInbox(types.SimpleNamespace(after=lambda *a, **k: None))
        app._inbox = inbox
        t = threading.Thread(target=lambda: [app._log(f"w{i}") for i in range(5)])
        t.start()
        t.join(5)
        self.assertEqual(inbox._queue.qsize(), 1)
        self.assertEqual(app.afters, [], "別のスレッドは Tk を呼ばない")
        func, _args = inbox._queue.get_nowait()
        self.assertEqual(func.__name__, "_flush_log_lines")
        func()
        self.assertEqual(len(app.log_text.inserts), 1)

    def test_a_tcl_error_on_queueing_resets_the_flag_and_does_not_raise(self):
        app = self.app
        with patch.object(UiInbox, "call_soon", side_effect=tk.TclError("gone")):
            app._log("閉じた後")
        self.assertFalse(app._log_flush_queued)
        app._log("次")
        self.assertEqual(len(app.afters), 1, "旗が戻っているのでまた依頼できる")

    def test_a_tcl_error_while_flushing_is_dropped(self):
        app = self.app
        app._log("x")
        with patch.object(app.log_text, "insert", side_effect=tk.TclError("gone")):
            app.afters.pop()()                       # 落ちない
        self.assertEqual(app._log_pending, [])
        self.assertFalse(app._log_flush_queued)

    def test_append_log_text_still_works_for_one_line(self):
        app = self.app
        app._append_log_text("one\n")
        self.assertEqual(app.log_text.inserts, ["one\n"])
        self.assertEqual(app._log_line_count, 1)

    def test_old_lines_beyond_the_limit_are_dropped_in_one_delete(self):
        app = self.app
        with patch.object(config, "GUI_LOG_MAX_LINES", 3):
            for i in range(5):
                app._log(f"L{i}")
            app.afters.pop()()
        self.assertEqual(len(app.log_text.deletes), 1)
        self.assertEqual(app.log_text.deletes[0], ("1.0", "3.0"))
        self.assertEqual(app._log_line_count, 3)
        self.assertEqual(len(app.log_text.lines), 3)
        self.assertIn("L2", app.log_text.lines[0])
        self.assertIn("L4", app.log_text.lines[2])

    def _add_lines(self, count, prefix="L"):
        app = self.app
        for i in range(count):
            app._log(f"{prefix}{i}")
        app.afters.pop()()

    def test_at_the_bottom_it_follows_and_cuts_at_the_normal_limit(self):
        app = self.app
        with patch.object(config, "GUI_LOG_MAX_LINES", 3), patch.object(config, "GUI_LOG_MAX_LINES_SCROLLED", 6):
            self._add_lines(5)
        self.assertEqual(app.log_text.sees, ["end"])
        self.assertEqual(app._log_line_count, 3)

    def test_scrolled_up_it_does_not_jump_and_keeps_more_than_the_normal_limit(self):
        app = self.app
        app.log_text.at_bottom = False
        with patch.object(config, "GUI_LOG_MAX_LINES", 3), patch.object(config, "GUI_LOG_MAX_LINES_SCROLLED", 6):
            self._add_lines(5)
        self.assertEqual(app.log_text.sees, [], "遡っている間は一番下へ飛ばさない")
        self.assertEqual(app.log_text.deletes, [], "普通の上限を超えても消さない")
        self.assertEqual(app._log_line_count, 5)
        self.assertEqual(len(app.log_text.lines), 5)

    def test_scrolled_up_it_still_cuts_at_the_scrolled_limit(self):
        app = self.app
        app.log_text.at_bottom = False
        with patch.object(config, "GUI_LOG_MAX_LINES", 3), patch.object(config, "GUI_LOG_MAX_LINES_SCROLLED", 6):
            self._add_lines(8)
        self.assertEqual(app.log_text.sees, [])
        self.assertEqual(app._log_line_count, 6)
        self.assertEqual(len(app.log_text.lines), 6)
        self.assertIn("L7", app.log_text.lines[-1])

    def test_back_at_the_bottom_the_next_add_cuts_to_the_normal_limit_and_follows(self):
        app = self.app
        app.log_text.at_bottom = False
        with patch.object(config, "GUI_LOG_MAX_LINES", 3), patch.object(config, "GUI_LOG_MAX_LINES_SCROLLED", 6):
            self._add_lines(5)
            app.log_text.at_bottom = True
            self._add_lines(1, "N")
        self.assertEqual(app._log_line_count, 3)
        self.assertEqual(len(app.log_text.lines), 3)
        self.assertEqual(app.log_text.sees, ["end"])

    def test_a_tcl_error_from_yview_counts_as_the_bottom(self):
        app = self.app
        with patch.object(app.log_text, "yview", side_effect=tk.TclError("gone")):
            self.assertTrue(app._log_at_bottom())

    def test_the_scrolled_limit_is_larger_than_the_normal_one(self):
        self.assertEqual((config.GUI_LOG_MAX_LINES, config.GUI_LOG_MAX_LINES_SCROLLED), (1000, 5000))

    def test_the_overlay_is_updated_once_with_every_line(self):
        app = self.app
        app._overlay = _FakeOverlay()
        for i in range(5):
            app._log(f"o{i}")
        app.afters.pop()()
        self.assertEqual(len(app._overlay.many), 1)
        rows = app._overlay.many[0]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(not r.endswith("\n") for r in rows))
        self.assertTrue(rows[0].endswith("o0") and rows[4].endswith("o4"))

    def test_a_closed_overlay_is_skipped(self):
        app = self.app
        app._overlay = _FakeOverlay()
        app._overlay._closed = True
        app._log("z")
        app.afters.pop()()
        self.assertEqual(app._overlay.many, [])
        self.assertEqual(len(app.log_text.inserts), 1)

    def test_debug_log_is_written_at_log_time_not_at_flush(self):
        app = self.app
        app._log("すぐ書く")
        app._log("[画面] もう付いている")
        self.assertEqual(self.written, ["[画面] すぐ書く", "[画面] もう付いている"])
        self.assertEqual(app.log_text.inserts, [], "まだ流していない")

    def test_a_flush_with_nothing_pending_does_nothing(self):
        self.app._flush_log_lines()
        self.assertEqual(self.app.log_text.inserts, [])


class TestLogOverlayAppendMany(unittest.TestCase):
    class _Text:
        def __init__(self):
            self.calls = []

        def config(self, **kw):
            self.calls.append(("config", kw))

        def delete(self, a, b):
            self.calls.append(("delete", a, b))

        def insert(self, i, text):
            self.calls.append(("insert", text))

        def see(self, i):
            self.calls.append(("see", i))

    def _overlay(self):
        o = type("O", (), {})()
        o._closed = False
        o._lines = []
        o.MAX_LINES = 4
        o.text = self._Text()
        o.append_many = lambda msgs: mainGUI.LogOverlay.append_many(o, msgs)
        return o

    def test_many_lines_rewrite_the_text_once_and_keep_the_newest(self):
        o = self._overlay()
        mainGUI.LogOverlay.append_many(o, [f"m{i}" for i in range(7)])
        self.assertEqual(o._lines, ["m3", "m4", "m5", "m6"])
        inserts = [c for c in o.text.calls if c[0] == "insert"]
        self.assertEqual(inserts, [("insert", "m3\nm4\nm5\nm6")])
        self.assertEqual(len([c for c in o.text.calls if c[0] == "delete"]), 1)

    def test_append_is_append_many_of_one(self):
        o = self._overlay()
        mainGUI.LogOverlay.append(o, "only")
        self.assertEqual(o._lines, ["only"])
        self.assertEqual([c for c in o.text.calls if c[0] == "insert"], [("insert", "only")])

    def test_a_closed_overlay_does_nothing(self):
        o = self._overlay()
        o._closed = True
        mainGUI.LogOverlay.append_many(o, ["a"])
        self.assertEqual((o._lines, o.text.calls), ([], []))


if __name__ == "__main__":
    unittest.main()
