"""依頼者 2026-11-20: 実績・アイテム集会（Group+・グループオンリー。config.INSTANCE_ACHIEVEMENT）でも、
アイテムを落とす・AFK 回避の歩き（do_afk_watch の微移動・DTM/Waldo の AFK 解除ループ・Glorbo の AFK 解除ループ）をする。
公開・その他のグループ・干し芋（歩きのみ）などは今までどおり。本物の OSC・音・入力・窓は使わない（偽物・偽の時計）"""
from tests.support import *  # noqa: F401,F403
from tests.test_drop_every_round import _Case, DIED, LIVED, ROUND_OVER
from tests.test_afk_freeze_volume import _Afk
from tests.test_achievement_group import _AchCase, ACH, KEY

NOT_AFK_MOVE = (config.INSTANCE_PUBLIC, config.INSTANCE_OTHER_GROUP, config.INSTANCE_EMERALD_CITY,
                config.INSTANCE_HOSHIIMO, config.INSTANCE_YAKIIMO, "", None)


class TestTheSets(unittest.TestCase):
    def test_afk_move_instances(self):
        self.assertEqual(config.AFK_MOVE_INSTANCES, config.PRIVATE_LIKE_INSTANCES | {ACH})
        self.assertIn(ACH, config.DROP_ITEM_INSTANCES)
        self.assertNotIn(ACH, config.PRIVATE_LIKE_INSTANCES, "ほかの実操作は今までどおり")
        for itype in NOT_AFK_MOVE:
            self.assertNotIn(itype, config.AFK_MOVE_INSTANCES, itype)

    def test_can_afk_move_is_wider_than_can_operate_only_for_achievement(self):
        for itype in config.PRIVATE_LIKE_INSTANCES | {ACH} | set(NOT_AFK_MOVE):
            ex = ActionExecutor.ActionExecutor(WindowConfig(hwnd=1), WindowState(instance_type=itype),
                                               lambda: True, lambda _m: None)
            self.assertEqual(ex.can_afk_move(), itype in config.AFK_MOVE_INSTANCES, itype)
            self.assertEqual(ex.can_operate(), itype in config.PRIVATE_LIKE_INSTANCES, itype)
        ex = ActionExecutor.ActionExecutor(WindowConfig(hwnd=1), WindowState(instance_type=ACH, in_ton_world=False),
                                           lambda: True, lambda _m: None)
        self.assertFalse(ex.can_afk_move(), "ToN のワールドの外では歩かない")


class TestDropInAchievement(_Case):
    def test_dying_and_living_drop_once_a_round(self):
        for line, why in ((DIED, "死んだ"), (LIVED, "生き残った")):
            monitor = self._monitor(itype=ACH)
            monitor._process(line)
            self.assertEqual(self.osc.sent, [("/input/DropRight", config.CONTINUE_DROP_PRESS_SEC)], why)
            self.assertIn(f"{why}ので、アイテムを落としました", monitor.logs)
            for again in (DIED, LIVED, ROUND_OVER):
                monitor._process(again)
            self.assertEqual(len(self._drops()), 1, why)

    def test_the_next_round_drops_again(self):
        monitor = self._monitor(itype=ACH)
        monitor._process(DIED)
        monitor.st.round_seq += 1
        monitor._process(LIVED)
        self.assertEqual(len(self._drops()), 2)

    def test_the_press_is_not_cut_short_but_stops_with_the_macro(self):
        monitor = self._monitor(itype=ACH)
        self.assertFalse(monitor._action.can_operate())
        monitor._process(DIED)
        stop = self.osc.stops[0]
        self.assertFalse(stop(), "can_operate が偽でも押し続ける")
        monitor._action._is_running = lambda: False
        self.assertTrue(stop())

    def test_without_osc_it_does_not_drop(self):
        monitor = self._monitor(itype=ACH, osc=False)
        monitor._process(DIED)
        self.assertEqual(self.osc.sent, [])
        self.assertTrue(any("OSC が使えない窓" in m for m in self.written), self.written)

    def test_public_and_other_group_still_do_not_drop(self):
        for itype in (config.INSTANCE_PUBLIC, config.INSTANCE_OTHER_GROUP, config.INSTANCE_EMERALD_CITY):
            self.written.clear()
            monitor = self._monitor(itype=itype)
            monitor._process(DIED)
            self.assertEqual(self.osc.sent, [], itype)
            self.assertTrue(any("private・干し芋・焼き芋・実績集会のどれでもない" in m for m in self.written),
                            (itype, self.written))


class TestAfkWatchInAchievement(_Afk):
    def test_achievement_moves_instead_of_the_warning_sound(self):
        moves, sounds, logs = self._watch(itype=ACH)
        self.assertEqual([round(t) for t, *_ in moves], [70, 140])
        self.assertEqual(moves[0][1:], ("forward", config.OPERATOR_WAIT_SEC))
        self.assertEqual(sounds, [])
        self.assertEqual(logs.count("AFK 回避: 70 秒動いていません → 微移動"), 2)
        self.assertNotIn("AFK 回避: 70 秒動いていません → 警告音", logs)

    def test_the_move_really_goes_out_through_move_for_afk(self):
        """move_for_afk を偽物にしない: OSC の前進が送られる（achievement は can_operate が偽でも）"""
        sent = {}

        def real(st, ex):
            del ex.move_for_afk                        # 本物へ戻す
            sent["osc"] = ex._osc
        moves, sounds, _logs = self._watch(itype=ACH, setup=real)
        self.assertEqual(moves, [])
        self.assertEqual(sounds, [])
        presses = [c for c in sent["osc"].press.call_args_list]
        self.assertEqual([c.args[0] for c in presses], ["/input/MoveForward"] * 2)
        stop = presses[0].kwargs["stop"]
        self.assertTrue(callable(stop))

    def test_hoshiimo_public_and_other_group_still_play_the_warning(self):
        for itype in (config.INSTANCE_HOSHIIMO, config.INSTANCE_YAKIIMO, config.INSTANCE_PUBLIC,
                      config.INSTANCE_OTHER_GROUP, config.INSTANCE_EMERALD_CITY):
            moves, sounds, logs = self._watch(itype=itype)
            self.assertEqual(moves, [], itype)
            self.assertEqual([(round(t), p, k) for t, p, k in sounds],
                             [(70, "afk.mp3", "afk"), (140, "afk.mp3", "afk")], itype)
            self.assertIn("AFK 回避: 70 秒動いていません → 警告音", logs, itype)

    def test_a_window_that_never_got_a_speed_still_does_nothing(self):
        moves, sounds, _logs = self._watch(itype=ACH, speed="none")
        self.assertEqual((moves, sounds), ([], []))


class _Osc:
    """press・stop_all を記録する偽の OSC"""

    def __init__(self):
        self.presses = []

    def press(self, address, sec, stop=None, wake=None):
        self.presses.append((address, sec, stop, wake))
        return True

    def stop_all(self, repeat=1):
        pass


class TestMoveForAfk(unittest.TestCase):
    def _ex(self, itype, osc=True):
        st = WindowState(instance_type=itype, in_round=True)
        ex = ActionExecutor.ActionExecutor(WindowConfig(hwnd=0x10, osc_port=9000 if osc else None), st,
                                           lambda: True, lambda _m: None)
        ex._osc = _Osc() if osc else None
        return st, ex

    def test_it_sends_in_achievement_and_private(self):
        for itype in (ACH, config.INSTANCE_PRIVATE, config.INSTANCE_SEER):
            _st, ex = self._ex(itype)
            self.assertTrue(ex.move_for_afk("forward", 0.5), itype)
            self.assertEqual([(a, s) for a, s, _st_, _w in ex._osc.presses], [("/input/MoveForward", 0.5)], itype)

    def test_it_refuses_in_the_others(self):
        for itype in NOT_AFK_MOVE:
            _st, ex = self._ex(itype)
            self.assertFalse(ex.move_for_afk("forward", 0.5), itype)
            self.assertEqual(ex._osc.presses, [], itype)

    def test_it_refuses_outside_the_ton_world(self):
        st, ex = self._ex(ACH)
        st.in_ton_world = False
        self.assertFalse(ex.move_for_afk("forward", 0.5))
        self.assertEqual(ex._osc.presses, [])

    def test_a_window_without_osc_uses_the_background_key(self):
        _st, ex = self._ex(ACH, osc=False)
        with patch.object(WindowOperator, "hold_key_background", return_value=True) as hold:
            self.assertTrue(ex.move_for_afk("forward", 0.5))
        self.assertEqual(hold.call_args.args[1:3], ("w", 0.5))
        _st, ex = self._ex(config.INSTANCE_PUBLIC, osc=False)
        with patch.object(WindowOperator, "hold_key_background", return_value=True) as hold:
            self.assertFalse(ex.move_for_afk("forward", 0.5))
        hold.assert_not_called()

    def test_the_stop_ends_the_press_when_not_allowed_any_more_or_stopped(self):
        st, ex = self._ex(ACH)
        ex.move_for_afk("forward", 0.5)
        _a, _s, stop, wake = ex._osc.presses[0]
        self.assertFalse(stop(), "実績集会では押し続ける（can_operate が偽でも）")
        self.assertFalse(wake.is_set(), "目覚ましが立ちっぱなしだと待たずに回り続ける")
        st.instance_type = config.INSTANCE_PUBLIC
        self.assertTrue(stop())
        st.instance_type = ACH
        ex._is_running = lambda: False
        self.assertTrue(stop())

    def test_the_wake_follows_the_condition(self):
        st, ex = self._ex(ACH)
        ex.refresh_hold_blocks()
        self.assertFalse(ex._afk_move_wake.is_set())
        self.assertTrue(ex._move_wake.is_set(), "move 用は今までどおり（実績集会は can_operate が偽）")
        st.instance_type = config.INSTANCE_PUBLIC
        ex.refresh_hold_blocks()
        self.assertTrue(ex._afk_move_wake.is_set())

    def test_move_itself_still_refuses_in_achievement(self):
        _st, ex = self._ex(ACH)
        self.assertFalse(ex.move("forward", 0.5))
        self.assertEqual(ex._osc.presses, [])
        _st, ex = self._ex(config.INSTANCE_PRIVATE)
        self.assertTrue(ex.move("forward", 0.5))
        self.assertEqual(len(ex._osc.presses), 1)
        _a, _s, stop, wake = ex._osc.presses[0]
        self.assertIs(wake, ex._move_wake, "move は今までの合図を使う")


class TestTheLoops(unittest.TestCase):
    """DTM/Waldo・Glorbo の AFK 解除ループ（偽の時計で 60 秒を数える。本物の待ちはしない）"""

    def _run(self, itype, glorbo, stop_after=None):
        interval = config.OPEN_SPECIAL_ROUND_INTERVAL_SEC
        st = WindowState(instance_type=itype, in_round=True, open_special_round_wins=0,
                         is_open_special_round_round=not glorbo, glorbo_afk=glorbo)
        ex = ActionExecutor.ActionExecutor(WindowConfig(hwnd=1, osc_port=9000), st, lambda: True, lambda _m: None)
        ex._osc = _Osc()
        naps = []

        def nap(sec):
            naps.append(sec)
            if len(naps) >= (stop_after or 2 * interval + 5):
                st.in_round = False
        with patch.object(ActionExecutor.time, "sleep", side_effect=nap):
            ex.do_open_special_round_loop(glorbo=glorbo)
        return ex._osc.presses

    def test_the_loop_sends_in_achievement(self):
        for glorbo in (False, True):
            presses = self._run(ACH, glorbo)
            self.assertEqual([p[0] for p in presses], ["/input/MoveForward"] * 2, glorbo)

    def test_the_loop_sends_in_private_as_before(self):
        for glorbo in (False, True):
            self.assertEqual(len(self._run(config.INSTANCE_PRIVATE, glorbo)), 2, glorbo)

    def test_the_loop_sends_nothing_elsewhere(self):
        for itype in (config.INSTANCE_OTHER_GROUP, config.INSTANCE_PUBLIC, config.INSTANCE_HOSHIIMO,
                      config.INSTANCE_YAKIIMO, config.INSTANCE_EMERALD_CITY):
            for glorbo in (False, True):
                self.assertEqual(self._run(itype, glorbo), [], (itype, glorbo))


class TestTheLoopsStart(_AchCase):
    """判定から始める（LogMonitor）。_AchCase は始めたスレッドの仕事の名前を集める"""

    def test_dtm_starts_the_loop_in_achievement_only_among_the_group_types(self):
        for itype, expected in ((ACH, True), (config.INSTANCE_PRIVATE, True), (config.INSTANCE_SEER, True),
                                (config.INSTANCE_OTHER_GROUP, False), (config.INSTANCE_PUBLIC, False),
                                (config.INSTANCE_HOSHIIMO, False)):
            self.started.clear()
            monitor = self._ach({KEY: {1}}, itype=itype, ids=(config.DTM_ID,))
            monitor.cfg.cancel_afk_wins = 3
            monitor.st.round_type = "Classic"
            with patch.object(PlaySound, "play_sound"):
                monitor._decide_with_keep_on_set("Classic", ("list", True, True))
            self.assertEqual("do_open_special_round_loop" in self.started, expected, itype)
            if not expected:
                self.assertIn("[窓1] DTM/WaldoラウンドだがAFK解除はprivate・実績集会のみ", monitor.logs, itype)

    def test_the_judgement_of_dtm_in_achievement_is_unchanged(self):
        """歩きだけ増えた: 続行の判定・自爆はそのまま"""
        monitor = self._ach({KEY: {1}}, ids=(config.DTM_ID,))
        monitor.cfg.cancel_afk_wins = 3
        with patch.object(PlaySound, "play_sound"):
            monitor._decide_with_keep_on_set("Classic", ("list", True, True))
        self.assertTrue(monitor.st.is_continue_round)
        self.assertNotIn("do_skip", self.started)
        self.started.clear()
        monitor = self._ach({KEY: {7}}, ids=(1,))
        with patch.object(PlaySound, "play_sound"):
            monitor._decide_with_keep_on_set("Classic", ("list", False, False))
        self.assertEqual(self.started, ["do_skip"], "自爆は今までどおり")

    def test_glorbo_starts_the_loop_in_achievement(self):
        for itype, expected in ((ACH, True), (config.INSTANCE_PRIVATE, True)):
            self.started.clear()
            monitor = self._ach({KEY: {config.GLORBO_ID}}, itype=itype, ids=(config.GLORBO_ID,))
            with patch.object(PlaySound, "play_sound"):
                monitor._start_glorbo_continue("Classic")
            self.assertEqual(self.started, ["do_open_special_round_loop"], itype)
            self.assertTrue(monitor.st.glorbo_afk, itype)

    def test_glorbo_does_not_start_twice_or_after_death(self):
        monitor = self._ach({}, ids=(config.GLORBO_ID,))
        monitor.st.glorbo_afk = True
        with patch.object(PlaySound, "play_sound"):
            monitor._start_glorbo_continue("Classic")
        self.assertEqual(self.started, [])
        monitor = self._ach({}, ids=(config.GLORBO_ID,))
        monitor.st.died_this_round = True
        with patch.object(PlaySound, "play_sound"):
            monitor._start_glorbo_continue("Classic")
        self.assertEqual(self.started, [])
