"""入室の操作の間、窓を最大にして、終わったら元へ戻す（WindowOperator.maximize_window・restore_placement と
mainGUI の入室の worker）。窓・OSC・撮影・スレッドは全部偽物にする（実際の窓は触らない）"""
from tests.support import *  # noqa: F401,F403

import win32con

HWND = 0x1234
OTHER = 0x5678
RECT = (100, 80, 1380, 800)             # 元の位置と大きさ（rcNormalPosition）


class _FakeGui:
    """win32gui の代わり。窓の placement（flags, showCmd, ptMin, ptMax, normal）を持ち、SetWindowPlacement を記録する"""

    def __init__(self, show=win32con.SW_SHOWNORMAL, fail_get=False, fail_set=False):
        self.placement = (0, show, (-1, -1), (-1, -1), RECT)
        self.sets = []
        self.fail_get = fail_get
        self.fail_set = fail_set

    def GetWindowPlacement(self, hwnd):
        if self.fail_get:
            raise RuntimeError("no window")
        return self.placement

    def SetWindowPlacement(self, hwnd, placement):
        if self.fail_set:
            raise RuntimeError("cannot set")
        self.sets.append(placement)
        self.placement = placement


class TestMaximizeAndRestore(unittest.TestCase):
    def _rig(self, **kwargs):
        gui = _FakeGui(**kwargs)
        self.foreground = [HWND]
        self.focused = []
        for target, name, fake in (
                (WindowOperator, "win32gui", gui),
                (WindowOperator, "foreground_hwnd", lambda: self.foreground[0]),
                (WindowOperator, "focus_window", lambda h: self.focused.append(h) or True),
                (WindowOperator.DebugLog, "write", lambda m: None),
                (WindowOperator.DebugLog, "exception", lambda *a: None)):
            p = patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)
        return gui

    def test_maximizes_and_returns_the_previous_state(self):
        gui = self._rig()
        before = gui.placement
        self.assertEqual(WindowOperator.maximize_window(HWND), before)
        self.assertEqual(gui.placement[1], win32con.SW_SHOWMAXIMIZED)
        self.assertEqual(gui.placement[4], RECT, "元の位置と大きさは保つ")

    def test_restore_returns_to_the_normal_rect_without_activating(self):
        gui = self._rig()
        placement = WindowOperator.maximize_window(HWND)
        self.assertTrue(WindowOperator.restore_placement(HWND, placement))
        self.assertEqual(gui.placement[1], win32con.SW_SHOWNOACTIVATE)
        self.assertEqual(gui.placement[4], RECT)
        self.assertEqual(self.focused, [], "前面は奪っていないので返さない")

    def test_a_window_that_was_maximized_stays_maximized(self):
        gui = self._rig(show=win32con.SW_SHOWMAXIMIZED)
        placement = WindowOperator.maximize_window(HWND)
        self.assertEqual(gui.sets, [], "最大化されていれば何もしない")
        self.assertTrue(WindowOperator.restore_placement(HWND, placement))
        self.assertEqual(gui.sets, [])
        self.assertEqual(gui.placement[1], win32con.SW_SHOWMAXIMIZED)

    def test_a_maximized_window_that_was_changed_goes_back_to_maximized(self):
        gui = self._rig(show=win32con.SW_SHOWMAXIMIZED)
        placement = WindowOperator.maximize_window(HWND)
        gui.placement = (0, win32con.SW_SHOWNORMAL, (-1, -1), (-1, -1), RECT)
        self.assertTrue(WindowOperator.restore_placement(HWND, placement))
        self.assertEqual(gui.placement[1], win32con.SW_SHOWMAXIMIZED)

    def test_a_minimized_window_goes_back_minimized_without_activating(self):
        gui = self._rig(show=win32con.SW_SHOWMINIMIZED)
        placement = WindowOperator.maximize_window(HWND)
        self.assertEqual(gui.placement[1], win32con.SW_SHOWMAXIMIZED)
        self.assertTrue(WindowOperator.restore_placement(HWND, placement))
        self.assertEqual(gui.placement[1], win32con.SW_SHOWMINNOACTIVE)

    def test_foreground_taken_by_maximizing_is_given_back(self):
        gui = self._rig()
        self.foreground[0] = OTHER

        def set_and_steal(hwnd, placement):
            gui.sets.append(placement)
            gui.placement = placement
            self.foreground[0] = HWND          # 最大にしたら前面になった
        gui.SetWindowPlacement = set_and_steal
        WindowOperator.maximize_window(HWND)
        self.assertEqual(self.focused, [OTHER])

    def test_foreground_taken_by_restoring_is_given_back(self):
        gui = self._rig()
        placement = WindowOperator.maximize_window(HWND)
        self.foreground[0] = OTHER

        def set_and_steal(hwnd, new):
            gui.sets.append(new)
            gui.placement = new
            self.foreground[0] = HWND
        gui.SetWindowPlacement = set_and_steal
        WindowOperator.restore_placement(HWND, placement)
        self.assertEqual(self.focused, [OTHER])

    def test_failures_do_not_raise(self):
        self._rig(fail_get=True)
        self.assertIsNone(WindowOperator.maximize_window(HWND))
        self._rig(fail_set=True)
        self.assertIsNone(WindowOperator.maximize_window(HWND))
        placement = (0, win32con.SW_SHOWNORMAL, (-1, -1), (-1, -1), RECT)
        self.assertFalse(WindowOperator.restore_placement(HWND, placement))

    def test_restore_of_nothing_does_nothing(self):
        gui = self._rig()
        self.assertTrue(WindowOperator.restore_placement(HWND, None))
        self.assertEqual(gui.sets, [])


class _Entry:
    """入室の偽物。呼ばれた順を共有の events に残す"""
    events = None
    behaviour = {}

    def __init__(self, hwnd, osc_port=None, log=None, is_running=None, can_operate=None,
                 flavor=None, music=None):
        self.hwnd = hwnd

    def _note(self, name):
        _Entry.events.append((name, self.hwnd))
        action = _Entry.behaviour.get(name)
        if callable(action):
            return action(self.hwnd)
        return True if action is None else action

    def run(self):
        return self._note("run")

    def load_code(self, code, log_path):
        self._note("load_code")
        return "loaded"

    def press_begin(self):
        return self._note("press_begin")

    def close(self):
        self._note("close")


class _Started:
    def __init__(self, events, name, args):
        self.events, self.name, self.args = events, name, args

    def start(self):
        self.events.append((self.name, self.args[1]))       # (名前, hwnd)


class TestWorkerOrder(unittest.TestCase):
    def _app(self, begin=True, plush=True, n=1):
        app = type("FakeApp", (), {})()
        app.v_join_world = MagicMock(get=lambda: True)
        app.v_ton_entry = MagicMock(get=lambda: True)
        app.v_ton_begin = MagicMock(get=lambda: begin)
        app.v_ton_entry_plush = MagicMock(get=lambda: plush)
        app.v_emergency_key = MagicMock(get=lambda: "p")
        app._launched_tab_indices = None
        app.tabs = []
        for i in range(n):
            tab = MagicMock()
            tab.idx = i
            tab.osc_in = 9000 + 10 * i
            tab._get_selected_hwnd.return_value = 0x100 + i
            tab.v_log.get.return_value = f"C:/logs/output_log_{i}.txt"
            app.tabs.append(tab)
        app._entry_stop = threading.Event()
        app.btn_stop_entry = MagicMock()
        app.logs = []
        app._log = app.logs.append
        app.after = lambda _ms, fn, *a: fn(*a)

        def plush_after(*a):
            pass
        plush_after.__name__ = "_plush_after_entry"
        app._plush_after_entry = plush_after
        return app

    def _go(self, app, behaviour=None):
        events = []
        _Entry.events, _Entry.behaviour = events, behaviour or {}
        self.placements = {}

        def maximize(hwnd):
            events.append(("maximize", hwnd))
            placement = ("placement", hwnd)
            self.placements[hwnd] = placement
            return placement

        def restore(hwnd, placement):
            events.append(("restore", hwnd))
            events.append(("restore_got", placement))
            return True

        def thread(name, target, *args, daemon=True, **kwargs):
            if name == "mainGUI._run_ton_entry":
                return type("T", (), {"start": staticmethod(target)})()
            return _Started(events, "plush_thread", args)

        for target, name, value in ((WindowOperator, "maximize_window", maximize),
                                    (WindowOperator, "restore_placement", restore),
                                    (ToNEntry, "ToNEntry", _Entry),
                                    (mainGUI.TaskStats, "thread", thread),
                                    (SaveLoad, "log_size", lambda p: 1234),
                                    (SaveLoad, "read_clipboard", lambda: "code")):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        mainGUI.App._run_ton_entry(app)
        return [e for e in events if e[0] != "restore_got"], events

    def test_maximize_then_run_then_restore_after_press_begin_then_plush(self):
        names, _ = self._go(self._app())
        self.assertEqual([n for n, _h in names],
                         ["maximize", "run", "load_code", "press_begin", "restore", "close", "plush_thread"])

    def test_restore_is_given_what_maximize_returned(self):
        _, events = self._go(self._app())
        self.assertIn(("restore_got", ("placement", 0x100)), events)

    def test_restore_before_the_plush_thread_starts(self):
        names, _ = self._go(self._app())
        order = [n for n, _h in names]
        self.assertLess(order.index("press_begin"), order.index("restore"))
        self.assertLess(order.index("restore"), order.index("plush_thread"))

    def test_restores_when_run_stops_midway(self):
        names, _ = self._go(self._app(), {"run": False})
        self.assertEqual([n for n, _h in names], ["maximize", "run", "restore", "close"])

    def test_restores_when_run_raises(self):
        def boom(hwnd):
            raise RuntimeError("boom")
        app = self._app()
        names, _ = self._go(app, {"run": boom})
        self.assertEqual([n for n, _h in names], ["maximize", "run", "restore", "close"])
        self.assertTrue(any("入室操作でエラー" in m for m in app.logs))

    def test_restores_when_press_begin_raises_and_no_plush(self):
        def boom(hwnd):
            raise RuntimeError("boom")
        names, _ = self._go(self._app(), {"press_begin": boom})
        order = [n for n, _h in names]
        self.assertEqual(order, ["maximize", "run", "load_code", "press_begin", "restore", "close"])

    def test_restores_when_cancelled_after_run(self):
        app = self._app()

        def cancel(hwnd):
            app._entry_stop.set()
            return True
        names, _ = self._go(app, {"run": cancel})
        self.assertEqual([n for n, _h in names], ["maximize", "run", "restore", "close"])

    def test_restores_when_cancelled_after_loading_the_code(self):
        app = self._app()

        def cancel(hwnd):
            app._entry_stop.set()
        names, _ = self._go(app, {"load_code": cancel})
        self.assertEqual([n for n, _h in names], ["maximize", "run", "load_code", "restore", "close"])

    def test_begin_off_restores_after_run(self):
        names, _ = self._go(self._app(begin=False, plush=False))
        self.assertEqual([n for n, _h in names], ["maximize", "run", "restore", "close"])

    def test_failed_begin_press_restores_and_starts_no_plush(self):
        names, _ = self._go(self._app(), {"press_begin": False})
        self.assertEqual([n for n, _h in names],
                         ["maximize", "run", "load_code", "press_begin", "restore", "close"])

    def test_plush_off_still_restores(self):
        names, _ = self._go(self._app(plush=False))
        self.assertEqual([n for n, _h in names],
                         ["maximize", "run", "load_code", "press_begin", "restore", "close"])

    def test_each_window_is_restored_before_the_next_is_maximized(self):
        names, _ = self._go(self._app(n=2))
        per_window = [(n, h) for n, h in names if n in ("maximize", "restore")]
        self.assertEqual(per_window, [("maximize", 0x100), ("restore", 0x100),
                                      ("maximize", 0x101), ("restore", 0x101)])

    def test_a_restore_that_raises_does_not_stop_the_plush_thread(self):
        app = self._app()

        def boom(hwnd, placement):
            raise RuntimeError("boom")
        events = []
        _Entry.events, _Entry.behaviour = events, {}

        def thread(name, target, *args, daemon=True, **kwargs):
            if name == "mainGUI._run_ton_entry":
                return type("T", (), {"start": staticmethod(target)})()
            return _Started(events, "plush_thread", args)
        for target, name, value in ((WindowOperator, "maximize_window", lambda h: None),
                                    (WindowOperator, "restore_placement", boom),
                                    (ToNEntry, "ToNEntry", _Entry),
                                    (mainGUI.TaskStats, "thread", thread),
                                    (SaveLoad, "log_size", lambda p: 1234),
                                    (SaveLoad, "read_clipboard", lambda: "")):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        mainGUI.App._run_ton_entry(app)
        self.assertIn(("plush_thread", 0x100), events)
        self.assertIn(("close", 0x100), events)
