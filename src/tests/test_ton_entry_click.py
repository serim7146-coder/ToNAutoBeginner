"""入室の選択画面を、四角を探して Tab を押したままクリックし、画面が進んだと確かめるまで Tab を離さない流れ
（ToNEntry.run・_click_point・_wait_advanced）。
OSC・窓・マウス・キー・撮影・待ちは全部差し替える（実入力・実窓操作はしない）"""
from tests.support import *  # noqa: F401,F403
import numpy as np

import EntryPanel

HWND = 0x1234
ORIGIN = (100, 50)
BOX = (100, 100, 500, 300)           # 押したボタンの組の四角（撮影の中の座標）


def _shot(level):
    """明るさ level で一面を塗った撮影"""
    return np.full((1080, 1920, 3), level, dtype=np.uint8)


class _Rig:
    """偽の窓の周り。呼ばれた順を events に残す"""

    def __init__(self, test, flavor=None, music=None, running=None):
        self.events = []
        self.picks = []                 # (expect, index)
        self.cursor = (5, 5)
        self.running = [True] if running is None else running
        self.pick_result = lambda n, expect, index: (10.0, 20.0)
        self.logs = []
        self.debug = []
        self.clock = [0.0]
        self.tab_down = False
        self.arrow = False              # True なら、Tab を押している間、組の四角の中にカーソルの矢印が写る
        self.screen = 0                 # 今の画面の番号。押して進むたびに増え、撮影の明るさが変わる
        self.clicks = 0
        # n 回目（全体の通し番号。1 から）のクリックで画面が進むか
        self.advances = lambda n: True

        def pick(bgr, height, expect, index):
            self.picks.append((expect, index))
            return self.pick_result(len(self.picks), expect, index)

        def set_cursor(point):
            self.cursor = tuple(point)
            self.events.append(("set_cursor", tuple(point)))
            return True

        def ev(name):
            return lambda *a, **k: self.events.append((name,))

        def click(sec, pause=False):
            self.clicks += 1
            self.events.append(("click", sec))
            if self.advances(self.clicks):
                self.screen += 1

        def capture():
            self.events.append(("capture",))
            img = _shot(self.screen * 60)
            if self.arrow and self.tab_down:
                img[150:250, 150:450] = 200
            return img

        def press_tab():
            self.tab_down = True
            self.events.append(("press_tab",))

        def release_tab():
            self.tab_down = False
            self.events.append(("release_tab",))

        def sleep(sec=0, *a):
            self.clock[0] += sec
            self.events.append(("sleep", sec))

        fake_time = type(sys)("time_for_test")
        fake_time.time = fake_time.monotonic = lambda: self.clock[0]
        fake_time.sleep = sleep

        for target, name, fake in (
                (EntryPanel, "pick", pick),
                (EntryPanel, "available", lambda: True),
                (WindowOperator, "client_size", lambda h: (1920, 1080)),
                (WindowOperator, "window_origin", lambda h: ORIGIN),
                (WindowOperator, "foreground_hwnd", lambda: HWND),
                (WindowOperator, "cursor_position", lambda: self.cursor),
                (WindowOperator, "set_cursor_position", set_cursor),
                (WindowOperator, "borrow_front", lambda h: (True, "loan")),
                (WindowOperator, "return_front", lambda loan: self.events.append(("return_front",))),
                (WindowOperator, "press_tab", press_tab),
                (WindowOperator, "release_tab", release_tab),
                (EntryPanel, "group_box", lambda bgr, height, expect: BOX),
                (WindowOperator, "mouse_click", click),
                (ToNEntry.DebugLog, "write", self.debug.append),
                (ToNEntry.DebugLog, "exception", lambda *a: None),
        ):
            p = patch.object(target, name, side_effect=fake)
            p.start()
            test.addCleanup(p.stop)
        p = patch.object(ToNEntry, "time", fake_time)
        p.start()
        test.addCleanup(p.stop)
        self.entry = ToNEntry.ToNEntry(
            HWND, osc_port=19990, log=self.logs.append, is_running=lambda: self.running[0],
            can_operate=lambda: True, flavor=flavor, music=music)
        self.entry._osc = MagicMock()
        test.addCleanup(self.entry.close)
        self.entry._capture_bgr = capture
        self.panel = True               # wait_for_panel の答え
        self.move_ok = True             # move の答え

        def wait_for_panel(timeout=None):
            self.events.append(("wait_for_panel",))
            return self.panel

        def move(direction, seconds):
            self.events.append(("move", direction, seconds))
            return self.move_ok

        self.entry.wait_for_panel = wait_for_panel
        self.entry.move = MagicMock(side_effect=move)

    def names(self):
        return [e[0] for e in self.events]


class TestRun(unittest.TestCase):
    def test_four_steps_pick_with_the_table(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry.run())
        self.assertEqual(rig.picks, [(None, 0), (3, 0), (2, 1), (2, 1)])
        self.assertEqual(rig.names().count("click"), 4)

    def test_click_point_is_screen_point(self):
        rig = _Rig(self)
        rig.entry.run()
        placed = [e[1] for e in rig.events if e[0] == "set_cursor"]
        self.assertIn((10 + ORIGIN[0], 20 + ORIGIN[1]), placed)

    def test_missing_button_stops_without_clicking(self):
        rig = _Rig(self)
        rig.pick_result = lambda n, expect, index: None if n >= 2 else (10.0, 20.0)
        with patch.object(config, "TON_ENTRY_STEP_FIND_SEC", 0.0):
            self.assertFalse(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 1, "2 手順目は押さない")
        self.assertEqual(len(rig.picks), 2)
        rig.entry._osc.stop_all.assert_called()

    def test_run_only_walks_forward_once(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry.run())
        rig.entry.move.assert_called_once_with("forward", config.TON_ENTRY_APPROACH_FORWARD_SEC)
        rig.entry._osc.press.assert_not_called()

    def test_flavor_and_music_choose_the_index(self):
        rig = _Rig(self, flavor=2, music=0)
        self.assertTrue(rig.entry.run())
        self.assertEqual(rig.picks[1], (3, 2))
        self.assertEqual(rig.picks[2], (2, 0))

    def test_stops_when_cancelled_midway(self):
        rig = _Rig(self)

        def click_then_cancel(sec, pause=False):
            rig.events.append(("click", sec))
            rig.running[0] = False
            rig.screen += 1
        with patch.object(WindowOperator, "mouse_click", side_effect=click_then_cancel):
            self.assertFalse(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 1)
        rig.entry._osc.stop_all.assert_called()


class TestClickPoint(unittest.TestCase):
    def test_always_releases_tab_and_returns_front_on_error(self):
        rig = _Rig(self)
        with patch.object(WindowOperator, "mouse_click", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                rig.entry._click_point((300, 400), "テスト", _shot(0), BOX)
        names = rig.names()
        self.assertIn("release_tab", names)
        self.assertIn("return_front", names)
        self.assertEqual(rig.events[-1], ("set_cursor", (5, 5)), "カーソルも元へ")

    def test_no_tab_without_focus(self):
        rig = _Rig(self)
        with patch.object(WindowOperator, "borrow_front", return_value=(False, None)):
            self.assertFalse(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        self.assertNotIn("press_tab", rig.names())
        self.assertNotIn("release_tab", rig.names())
        self.assertTrue(any("フォーカス取得失敗" in m for m in rig.logs))

    def test_cursor_is_placed_after_tab(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        names = rig.names()
        self.assertLess(names.index("press_tab"), names.index("set_cursor"))
        self.assertEqual(rig.events[names.index("set_cursor")], ("set_cursor", (300, 400)))
        self.assertLess(names.index("set_cursor"), names.index("click"))
        self.assertLess(names.index("click"), names.index("release_tab"))

    def test_waits_settle_after_tab_before_placing_cursor(self):
        """Tab → TON_ENTRY_TAB_SETTLE_SEC 待つ → カーソルを置く → クリック。
        待ちが短い（CLICK_TAB_LEAD_SEC）と、置いた後に VRChat がカーソルを真ん中へ戻す"""
        rig = _Rig(self)
        self.assertEqual(config.TON_ENTRY_TAB_SETTLE_SEC, 0.1)
        self.assertNotEqual(config.TON_ENTRY_TAB_SETTLE_SEC, config.CLICK_TAB_LEAD_SEC)
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        ev = rig.events
        tab = ev.index(("press_tab",))
        self.assertEqual(ev[tab + 1], ("sleep", config.TON_ENTRY_TAB_SETTLE_SEC))
        self.assertEqual(ev[tab + 2], ("set_cursor", (300, 400)))
        self.assertLess(tab + 2, ev.index(("click", config.TON_ENTRY_CLICK_SEC)))
        self.assertNotIn(("sleep", config.CLICK_TAB_LEAD_SEC), ev)

    def test_takes_the_global_lock(self):
        rig = _Rig(self)
        held = []
        with patch.object(WindowOperator, "mouse_click",
                          side_effect=lambda sec, pause=False: held.append(
                              SharedState._GLOBAL_ACTION_LOCK.locked())):
            rig.entry._click_point((300, 400), "テスト", _shot(0), BOX)
        self.assertTrue(held and all(held))
        self.assertFalse(SharedState._GLOBAL_ACTION_LOCK.locked())


def _index_after(events, name, start):
    """events の start 番より後で、最初に name が出る番号"""
    return next(i for i in range(start + 1, len(events)) if events[i][0] == name)


class TestHoldTabUntilAdvanced(unittest.TestCase):
    """押した後、Tab を離す前に、画面が進んだかを撮って確かめる（左ボタンを離した直後に Tab を離すと届かない）"""

    def test_tab_is_released_only_after_the_check(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        ev = rig.events
        click = ev.index(("click", config.TON_ENTRY_CLICK_SEC))
        shot = _index_after(ev, "capture", click)
        release = ev.index(("release_tab",))
        self.assertLess(click, shot, "押した後に撮る")
        self.assertLess(shot, release, "撮って進んだと分かってから Tab を離す")
        self.assertEqual(rig.names().count("release_tab"), 1)
        self.assertEqual(ev[click + 1], ("sleep", config.TON_ENTRY_ADVANCE_POLL_SEC), "押してすぐ離さず、間を置いて撮る")

    def test_click_length_and_values(self):
        self.assertEqual(config.TON_ENTRY_CLICK_SEC, 0.04)
        self.assertEqual(config.TON_ENTRY_ADVANCE_TIMEOUT_SEC, 1.0)
        self.assertEqual(config.TON_ENTRY_ADVANCE_POLL_SEC, 0.1)
        self.assertEqual(config.TON_ENTRY_CLICK_RETRIES, 2)
        self.assertEqual(config.TON_ENTRY_STEP_WAIT_SEC, 1.0)

    def test_advance_is_logged_with_seconds(self):
        rig = _Rig(self)
        rig.entry._click_point((300, 400), "テスト", _shot(0), BOX)
        self.assertTrue(any("テスト: 押した → 進んだ（" in m and "秒）" in m for m in rig.debug), rig.debug)

    def test_wait_advanced_returns_the_seconds_or_none(self):
        rig = _Rig(self)
        rig.screen = 1                         # 撮影は変わっている
        self.assertAlmostEqual(rig.entry._wait_advanced(_shot(0), BOX), config.TON_ENTRY_ADVANCE_POLL_SEC)
        rig = _Rig(self)                       # 変わらない
        self.assertIsNone(rig.entry._wait_advanced(_shot(0), BOX))
        polls = rig.names().count("capture")
        self.assertIn(polls, (10, 11), "1.0 秒を 0.1 秒ごと（足し算の丸めで 1 回多いことがある）")

    def test_a_change_outside_the_box_is_not_an_advance(self):
        rig = _Rig(self)
        outside = _shot(0)
        rig.entry._capture_bgr = lambda: outside
        before = _shot(0)
        outside[900:1000, 1500:1800] = 255       # 組の四角の外だけ変わる
        self.assertIsNone(rig.entry._wait_advanced(before, BOX))


class TestRetries(unittest.TestCase):
    def test_first_click_advances(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 4)
        self.assertEqual(rig.names().count("press_tab"), 4)
        self.assertFalse(any("押し直し" in m for m in rig.logs))

    def test_second_click_advances(self):
        rig = _Rig(self)
        rig.advances = lambda n: n != 1            # 1 画面目の 1 回目だけ効かない
        self.assertTrue(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 5)
        self.assertEqual(rig.names().count("press_tab"), 4, "押し直しでも Tab は押したまま（押し直さない）")
        self.assertEqual(rig.names().count("release_tab"), 4)
        self.assertTrue(any("警告の了解: 画面が進みません → 押し直し 1 回目" in m for m in rig.logs))
        self.assertEqual(sum("押し直し" in m for m in rig.debug), 1)
        # 押し直しの前に Tab を離さない・カーソルを置き直す
        ev = rig.events
        first_click = ev.index(("click", config.TON_ENTRY_CLICK_SEC))
        second_click = _index_after(ev, "click", first_click)
        self.assertNotIn(("release_tab",), ev[first_click:second_click])
        self.assertEqual(sum(e[0] == "set_cursor" for e in ev[first_click:second_click]), 1)

    def test_third_click_advances(self):
        rig = _Rig(self)
        rig.advances = lambda n: n >= 3
        self.assertTrue(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 6)
        self.assertEqual(sum("押し直し" in m for m in rig.logs), 2)

    def test_three_clicks_without_advance_stop(self):
        rig = _Rig(self)
        rig.advances = lambda n: False
        self.assertFalse(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 3, "合わせて 3 回まで")
        self.assertEqual(rig.picks, [(None, 0)], "次の画面へ進まない")
        self.assertEqual(rig.names().count("press_tab"), 1)
        self.assertEqual(rig.names().count("release_tab"), 1)
        self.assertTrue(any("⚠ 警告の了解を押しても画面が進みません" in m for m in rig.logs), rig.logs)
        self.assertFalse(any("✅ 入室時の選択画面を進めました" in m for m in rig.logs))
        rig.entry._osc.stop_all.assert_called()
        # 止める時も Tab・前面・カーソルを返す
        self.assertIn("return_front", rig.names())
        self.assertEqual(rig.events[-1][0], "set_cursor")

    def test_music_that_does_not_advance_never_presses_let_me_play(self):
        """音楽と LET ME PLAY はどちらも四角が 2 個。音楽が進まないまま LET ME PLAY を押さない"""
        rig = _Rig(self)
        rig.advances = lambda n: n not in (3, 4, 5)   # 3 画面目（音楽）の 3 回とも効かない
        self.assertFalse(rig.entry.run())
        self.assertEqual(rig.names().count("click"), 5)
        self.assertEqual(rig.picks, [(None, 0), (3, 0), (2, 1)], "LET ME PLAY の探し直し・押しは無い")
        self.assertTrue(any("音楽を押しても画面が進みません" in m for m in rig.logs))

    def test_stopping_during_the_check_is_not_reported_as_stuck(self):
        rig = _Rig(self)

        def click_then_cancel(sec, pause=False):
            rig.events.append(("click", sec))
            rig.running[0] = False
        with patch.object(WindowOperator, "mouse_click", side_effect=click_then_cancel):
            self.assertFalse(rig.entry.run())
        self.assertFalse(any("進みません" in m for m in rig.logs))
        self.assertEqual(rig.names().count("release_tab"), 1)

    def test_tab_is_released_even_when_a_retry_raises(self):
        rig = _Rig(self)
        rig.advances = lambda n: False
        with patch.object(WindowOperator, "mouse_click",
                          side_effect=[None, RuntimeError("boom")]):
            with self.assertRaises(RuntimeError):
                rig.entry._click_point((300, 400), "テスト", _shot(0), BOX)
        self.assertIn("release_tab", rig.names())
        self.assertIn("return_front", rig.names())

    def test_wait_after_an_advance_is_one_second(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry.run())
        after_walk = rig.events[rig.names().index("move") + 2:]      # 歩いた後の待ち（TON_ENTRY_SETTLE_SEC）は数えない
        self.assertEqual(after_walk.count(("sleep", config.TON_ENTRY_STEP_WAIT_SEC)), 4, "進んだ画面ごとに 1 回")
        self.assertEqual(config.TON_ENTRY_STEP_WAIT_SEC, 1.0)


class TestFindButtonReturnsTheBeforeShot(unittest.TestCase):
    def test_returns_point_shot_and_box(self):
        rig = _Rig(self)
        point, shot, box = rig.entry._find_button({"label": "難易度", "expect": 3, "pick": 0})
        self.assertEqual(point, (10 + ORIGIN[0], 20 + ORIGIN[1]))
        self.assertEqual(shot.shape, (1080, 1920, 3))
        self.assertEqual(box, BOX)

    def test_the_shot_is_taken_before_tab(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry.run())
        names = rig.names()
        self.assertLess(names.index("capture"), names.index("press_tab"))


class TestBaselineIsTakenJustBeforeTheClick(unittest.TestCase):
    """比べる「押す前」は、Tab を押して置いた後・押す直前の撮影。Tab の前の撮影ではない"""

    def test_a_shot_is_taken_between_placing_the_cursor_and_the_click(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        ev = rig.events
        tab = ev.index(("press_tab",))
        cursor = ev.index(("set_cursor", (300, 400)))
        click = ev.index(("click", config.TON_ENTRY_CLICK_SEC))
        shots = [i for i, e in enumerate(ev) if e == ("capture",)]
        self.assertLess(tab, cursor)
        self.assertTrue(any(cursor < i < click for i in shots), "置いた後・押す前に撮る")
        self.assertFalse(any(i < cursor for i in shots), "Tab を押した後に置く前の撮影は無い")
        self.assertTrue(any(i > click for i in shots), "押した後にも撮る")

    def test_an_arrow_that_appears_with_tab_is_not_an_advance(self):
        """Tab の前の撮影と押す直前の撮影は違う（矢印が写る）。押した後が押す直前と同じなら「進まない」"""
        rig = _Rig(self)
        rig.arrow = True
        rig.advances = lambda n: False
        before_tab = _shot(0)                       # Tab の前の撮影（矢印なし）
        self.assertFalse(rig.entry._click_point((300, 400), "テスト", before_tab, BOX))
        self.assertEqual(rig.names().count("click"), 3)
        self.assertTrue(any("画面が進みません" in m for m in rig.logs))
        # Tab の前の撮影と比べていたら、矢印だけで「変わった」になる（この前提が成り立つこと）
        self.assertTrue(EntryPanel.region_changed(before_tab, _arrow_shot(), BOX))

    def test_an_arrow_with_a_real_advance_is_an_advance(self):
        rig = _Rig(self)
        rig.arrow = True
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        self.assertEqual(rig.names().count("click"), 1)

    def test_the_shot_is_taken_again_for_every_retry(self):
        rig = _Rig(self)
        rig.advances = lambda n: n >= 3
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        ev = rig.events
        clicks = [i for i, e in enumerate(ev) if e[0] == "click"]
        cursors = [i for i, e in enumerate(ev) if e[0] == "set_cursor" and e[1] == (300, 400)]
        self.assertEqual(len(clicks), 3)
        self.assertEqual(len(cursors), 3, "押し直しのたびに置き直す")
        for cursor, click in zip(cursors, clicks):
            self.assertTrue(any(e == ("capture",) for e in ev[cursor:click]), "置き直した後・押す前に撮り直す")
        self.assertEqual(rig.names().count("press_tab"), 1)

    def test_the_before_tab_shot_is_used_only_when_the_shot_fails(self):
        rig = _Rig(self)
        real = rig.entry._capture_bgr
        # 押す前の撮影だけ撮れない（押した後は撮れる）
        rig.entry._capture_bgr = lambda: None if "click" not in rig.names() else real()
        self.assertTrue(rig.entry._click_point((300, 400), "テスト", _shot(0), BOX))
        self.assertEqual(rig.names().count("click"), 1)


def _arrow_shot():
    img = _shot(0)
    img[150:250, 150:450] = 200
    return img


if __name__ == "__main__":
    unittest.main()


class TestApproachWalk(unittest.TestCase):
    """パネルを確かめた後・最初のボタンを探す前に、前へ歩いて止める（警告の画面のボタンを大きく写す）"""

    def test_value_is_one_second(self):
        self.assertEqual(config.TON_ENTRY_APPROACH_FORWARD_SEC, 1.0)

    def test_walks_after_the_panel_and_before_the_first_search(self):
        rig = _Rig(self)
        self.assertTrue(rig.entry.run())
        names = rig.names()
        walk = names.index("move")
        self.assertEqual(rig.events[walk], ("move", "forward", config.TON_ENTRY_APPROACH_FORWARD_SEC))
        self.assertLess(names.index("wait_for_panel"), walk)
        self.assertLess(walk, names.index("capture"), "最初のボタンを探す（撮影）より前")
        self.assertLess(walk, names.index("press_tab"))
        self.assertEqual(names.count("move"), 1)

    def test_waits_settle_after_the_walk_before_anything_else(self):
        rig = _Rig(self)
        rig.entry.run()
        walk = rig.names().index("move")
        self.assertEqual(rig.events[walk + 1], ("sleep", config.TON_ENTRY_SETTLE_SEC))

    def test_osc_is_stopped_after_walking(self):
        """move は歩いた後に必ず入力を解除する（ToNEntry.move）。run は move の後に探し始める"""
        rig = _Rig(self)
        rig.entry.run()
        self.assertTrue(rig.entry.move.called)

    def test_no_walk_when_the_panel_never_appears(self):
        rig = _Rig(self)
        rig.panel = False
        self.assertFalse(rig.entry.run())
        self.assertNotIn("move", rig.names())
        self.assertNotIn("click", rig.names())

    def test_no_walk_when_not_allowed(self):
        rig = _Rig(self)
        rig.entry._can_operate = lambda: False
        self.assertFalse(rig.entry.run())
        self.assertNotIn("move", rig.names())

    def test_failed_walk_stops_before_searching_or_clicking(self):
        rig = _Rig(self)
        rig.move_ok = False
        self.assertFalse(rig.entry.run())
        self.assertEqual(rig.picks, [])
        self.assertNotIn("click", rig.names())
        self.assertNotIn("press_tab", rig.names())
        rig.entry._osc.stop_all.assert_called()
        self.assertTrue(any("前へ歩けません" in m for m in rig.logs))

    def test_cancelled_before_the_walk_does_not_walk(self):
        rig = _Rig(self)
        rig.running[0] = False
        self.assertFalse(rig.entry.run())
        self.assertNotIn("move", rig.names())
        self.assertEqual(rig.picks, [])
        self.assertTrue(any("中止" in m for m in rig.logs))

    def test_cancelled_during_the_walk_stops_without_clicking(self):
        rig = _Rig(self)

        def cancel_while_walking(direction, seconds):
            rig.events.append(("move", direction, seconds))
            rig.running[0] = False
            return False
        rig.entry.move = MagicMock(side_effect=cancel_while_walking)
        self.assertFalse(rig.entry.run())
        self.assertEqual(rig.picks, [])
        self.assertNotIn("click", rig.names())
        self.assertTrue(any("中止" in m for m in rig.logs))
        self.assertFalse(any("前へ歩けません" in m for m in rig.logs))

    def test_real_move_sends_forward_and_stops_all(self):
        """本物の move（OSC だけ偽物）: /input/MoveForward を押して、必ず解除する"""
        rig = _Rig(self)
        entry = ToNEntry.ToNEntry(HWND, osc_port=19990, can_operate=lambda: True)
        entry._osc = MagicMock()
        entry._osc.press.return_value = True
        self.assertTrue(entry.move("forward", 1.0))
        self.assertEqual(entry._osc.press.call_args[0][:2], ("/input/MoveForward", 1.0))
        entry._osc.stop_all.assert_called()
