"""ほかの人がいるインスタンスの警告（依頼者 2026-11-24）。

ToN ListTool の主催リストは読まない。判定はツールの続行リストと窓ごとの続行表だけで進み、
自動自爆が ON の窓に自分以外の人がいる（またはいるか分からない）と、そのインスタンスで 1 回だけ警告する
（画面のログ・ポップアップ）。止めない。偽の VRChat のログの行と偽の窓だけを使う（本物のログ・ListTool のファイルは読まない）。
"""
from tests.support import *  # noqa: F401,F403
import types
import ContinueList
import UiInbox

ME = "usr_0e01408a"
PREFIX = "2026.09.18 16:56:57 Debug      -  "
TON_JOIN = f"[Behaviour] Joining {config.TON_WORLD_ID}:5678~private(usr_me)"
CLASSIC = MatchTNL.LOG_TO_TNL["Classic"]
BLOODBATH = MatchTNL.LOG_TO_TNL["Bloodbath"]
STAR = GroupRound.SABOTAGE_STAR_KEY
MURDER = GroupRound.SABOTAGE_MURDER_KEY


def _name(*parts):
    """消した名前を属性で確かめるための組み立て（名前をそのまま書くと、消したはずの文字が残って見える）"""
    return "".join(parts)


class _MonitorCase(unittest.TestCase):
    def setUp(self):
        SharedState.set_instance_type(config.INSTANCE_PUBLIC)
        SharedState.continue_round_reset()
        SharedState.set_hands_free(False)
        self.addCleanup(SharedState.set_instance_type, config.INSTANCE_PUBLIC)
        self.addCleanup(SharedState.continue_round_reset)
        self.addCleanup(SharedState.set_hands_free, False)
        stats = patch.object(ConnectDB, "register_round")
        stats.start()
        self.addCleanup(stats.stop)
        self.calls = []

    def _monitor(self, *, others=(), do_skip=True, known=True, instance_type=config.INSTANCE_PRIVATE,
                 keep_on=None, callback=True, own_names=None, me="じぶん", names=None):
        cfg = WindowConfig(do_skip=do_skip, voice_continue="continue.mp3")
        monitor = LogMonitor.LogMonitor(
            cfg, keep_on or {}, lambda m: monitor.logs.append(m), window_idx=1,
            on_others_warning=(lambda idx, text: self.calls.append((idx, text))) if callback else None,
            own_player_names=own_names)
        monitor.logs = []
        st = monitor.st
        st.instance_type = instance_type
        st.in_round = True
        st.round_type = "Bloodbath"
        st.local_user_id = ME
        st.local_player_name = me
        st.players = {ME, *others}
        st.player_names = dict(names or {})
        st.players_known = known
        return monitor

    def _warnings(self, monitor):
        return [m for m in monitor.logs if "⚠" in m and "ほか" in m]

    def _line(self, monitor, body):
        with patch.object(LogMonitor.threading, "Thread"):
            monitor._process(PREFIX + body)

    def _killers(self, monitor, ids=(1, 2, 3), round_type=None):
        with patch.object(LogMonitor.threading, "Thread") as mock_thread, \
             patch.object(PlaySound, "play_sound"):
            monitor._on_killers(list(ids), round_type or monitor.st.round_type, revealed=False)
        return [c.kwargs["target"].__func__.__name__
                for c in mock_thread.call_args_list if "target" in c.kwargs]


class TestWhenToWarn(_MonitorCase):
    def test_others_in_a_private_window_are_warned_once(self):
        monitor = self._monitor(others={"usr_f00d"})

        for _ in range(3):
            monitor._check_others_warning()

        self.assertEqual(self._warnings(monitor), [f"[窓1] {LogMonitor.OTHERS_WARNING}"])
        self.assertEqual(self.calls, [(1, LogMonitor.OTHERS_WARNING)])

    def test_an_unknown_roster_has_its_own_text(self):
        monitor = self._monitor(known=False)

        monitor._check_others_warning()

        self.assertEqual(self.calls, [(1, LogMonitor.OTHERS_UNKNOWN_WARNING)])
        self.assertIn("ほかの人がいるか分かりません", LogMonitor.OTHERS_UNKNOWN_WARNING)

    def test_leaving_and_coming_back_in_the_same_instance_is_silent(self):
        monitor = self._monitor(others={"usr_f00d"})
        monitor._check_others_warning()

        self._line(monitor, "[Behaviour] OnPlayerLeft friend (usr_f00d)")
        monitor._check_others_warning()
        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_f00d)")
        monitor._check_others_warning()

        self.assertEqual(len(self.calls), 1)

    def test_a_new_instance_warns_again(self):
        monitor = self._monitor(others={"usr_f00d"})
        monitor._check_others_warning()

        self._line(monitor, TON_JOIN)
        monitor._check_others_warning()
        self.assertEqual(len(self.calls), 1, "入った直後はソロ")
        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_beef)")
        monitor._check_others_warning()

        self.assertEqual(len(self.calls), 2)

    def test_coming_back_to_the_same_instance_id_warns_again(self):
        monitor = self._monitor(others={"usr_f00d"})
        self._line(monitor, TON_JOIN)
        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_f00d)")
        monitor._check_others_warning()

        self._line(monitor, TON_JOIN)                 # 同じインスタンスに入り直した
        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_f00d)")
        monitor._check_others_warning()

        self.assertEqual(len(self.calls), 2)

    def test_a_solo_window_is_not_warned_until_someone_joins(self):
        monitor = self._monitor()

        monitor._check_others_warning()
        self.assertEqual(self.calls, [])
        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_f00d)")
        monitor._check_others_warning()

        self.assertEqual(len(self.calls), 1)

    def test_skip_off_is_silent_and_turning_it_on_warns(self):
        monitor = self._monitor(others={"usr_f00d"}, do_skip=False)

        monitor._check_others_warning()
        self.assertEqual(self.calls, [])
        monitor.cfg.do_skip = True
        monitor._check_others_warning()
        monitor.cfg.do_skip = False
        monitor.cfg.do_skip = True
        monitor._check_others_warning()

        self.assertEqual(len(self.calls), 1, "入れ直しても同じインスタンスでは 2 回目が無い")

    def test_only_judging_instances_are_warned(self):
        warned = {config.INSTANCE_PRIVATE: True, config.INSTANCE_SEER: True, config.INSTANCE_ACHIEVEMENT: True,
                  config.INSTANCE_HOSHIIMO: True, config.INSTANCE_YAKIIMO: True,
                  config.INSTANCE_PUBLIC: False, config.INSTANCE_OTHER_GROUP: False,
                  config.INSTANCE_EMERALD_CITY: False}
        for itype, expected in warned.items():
            with self.subTest(instance=itype):
                monitor = self._monitor(others={"usr_f00d"}, instance_type=itype)
                self.assertEqual(bool(monitor._others_warning_text()), expected)

    def test_outside_the_ton_world_is_silent(self):
        monitor = self._monitor(others={"usr_f00d"})
        monitor.st.in_ton_world = False

        monitor._check_others_warning()

        self.assertEqual(self.calls, [])

    def test_a_gone_window_is_silent(self):
        monitor = self._monitor(others={"usr_f00d"})
        monitor._window_gone = True

        monitor._check_others_warning()

        self.assertEqual(self.calls, [])

    def test_without_a_callback_it_only_logs(self):
        monitor = self._monitor(others={"usr_f00d"}, callback=False)

        monitor._check_others_warning()

        self.assertEqual(len(self._warnings(monitor)), 1)
        self.assertEqual(self.calls, [])

    def test_two_threads_warn_once(self):
        monitor = self._monitor(others={"usr_f00d"})
        start = threading.Barrier(2)

        def work():
            start.wait()
            for _ in range(200):
                monitor._check_others_warning()

        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self._warnings(monitor)), 1)


class TestMyOtherWindows(_MonitorCase):
    """同じインスタンスにいる、このツールが見ている自分の別の窓のアカウントは「ほかの人」に数えない（依頼者 2026-11-24）"""

    def test_only_the_accounts_of_my_other_windows_do_not_warn(self):
        monitor = self._monitor(others={"usr_sub"}, names={"usr_sub": "さぶ"},
                                own_names=lambda: ["じぶん", "さぶ"])

        monitor._check_others_warning()

        self.assertEqual(self.calls, [])
        self.assertEqual(monitor._others_warning_text(), "")

    def test_my_other_window_and_someone_else_warn(self):
        monitor = self._monitor(others={"usr_sub", "usr_f00d"},
                                names={"usr_sub": "さぶ", "usr_f00d": "ほかのひと"},
                                own_names=lambda: ["じぶん", "さぶ"])

        monitor._check_others_warning()

        self.assertEqual(self.calls, [(1, LogMonitor.OTHERS_WARNING)])

    def test_the_names_are_compared_the_same_way_as_the_log_names(self):
        monitor = self._monitor(others={"usr_sub"}, names={"usr_sub": "さぶ "},
                                own_names=lambda: [" さぶ"])

        self.assertEqual(monitor._others_warning_text(), "")

    def test_a_person_whose_name_is_unknown_still_counts(self):
        monitor = self._monitor(others={"usr_sub"}, own_names=lambda: ["さぶ"])

        self.assertEqual(monitor._others_warning_text(), LogMonitor.OTHERS_WARNING)

    def test_empty_names_never_match(self):
        monitor = self._monitor(others={"usr_sub"}, names={"usr_sub": ""}, own_names=lambda: ["", "さぶ"])

        self.assertEqual(monitor._others_warning_text(), LogMonitor.OTHERS_WARNING)

    def test_an_unknown_roster_still_says_so(self):
        monitor = self._monitor(known=False, own_names=lambda: ["じぶん", "さぶ"])

        self.assertEqual(monitor._others_warning_text(), LogMonitor.OTHERS_UNKNOWN_WARNING)

    def test_a_failing_name_source_counts_everyone(self):
        def boom():
            raise RuntimeError("boom")

        monitor = self._monitor(others={"usr_sub"}, names={"usr_sub": "さぶ"}, own_names=boom)

        self.assertEqual(monitor._others_warning_text(), LogMonitor.OTHERS_WARNING)

    def test_the_other_checks_still_count_my_other_windows(self):
        """_other_players・_others_present は変えない（ほかの機能も使っている）"""
        monitor = self._monitor(others={"usr_sub"}, names={"usr_sub": "さぶ"},
                                own_names=lambda: ["じぶん", "さぶ"])

        self.assertEqual(monitor._other_players(), {"usr_sub"})
        self.assertTrue(monitor._others_present())

    def test_the_app_gives_the_names_of_every_window(self):
        app = types.SimpleNamespace(monitors=[
            types.SimpleNamespace(st=types.SimpleNamespace(local_player_name=name))
            for name in ("あ", "", "い")])

        self.assertEqual(mainGUI.App._own_player_names(app), ["あ", "い"])


class TestTheJudgementIsNotStopped(_MonitorCase):
    def test_the_judgement_still_runs_and_skips(self):
        monitor = self._monitor(others={"usr_f00d"})

        started = self._killers(monitor)

        self.assertIn("do_skip", started)
        self.assertEqual(len(self.calls), 1)

    def test_the_judgement_still_runs_and_continues(self):
        monitor = self._monitor(others={"usr_f00d"}, keep_on={BLOODBATH: {1}})

        started = self._killers(monitor, [1])

        self.assertNotIn("do_skip", started)
        self.assertTrue(monitor.st.is_continue_round)
        self.assertEqual(len(self.calls), 1)

    def test_the_warning_comes_before_the_judgement_line(self):
        monitor = self._monitor(others={"usr_f00d"}, keep_on={BLOODBATH: {1}})

        self._killers(monitor, [1])

        texts = monitor.logs
        warned = next(i for i, m in enumerate(texts) if LogMonitor.OTHERS_WARNING in m)
        judged = next(i for i, m in enumerate(texts) if "判定:" in m)
        self.assertLess(warned, judged, texts)

    def test_the_second_judgement_in_the_same_instance_does_not_warn_again(self):
        monitor = self._monitor(others={"usr_f00d"})

        self._killers(monitor)
        self._killers(monitor)

        self.assertEqual(len(self.calls), 1)

    def test_a_solo_window_judges_without_a_warning(self):
        monitor = self._monitor()

        started = self._killers(monitor)

        self.assertIn("do_skip", started)
        self.assertEqual(self.calls, [])

    def test_skip_off_judges_without_a_warning(self):
        monitor = self._monitor(others={"usr_f00d"}, do_skip=False, keep_on={BLOODBATH: {1}})

        self._killers(monitor, [1])

        self.assertEqual(self.calls, [])
        self.assertTrue(monitor.st.is_continue_round)


class TestTheLoopChecksIt(_MonitorCase):
    def _run_ticks(self, monitor, check, ticks=3):
        monitor._running = True
        monitor._stop_event = threading.Event()
        count = {"n": 0}

        def wrapped():
            count["n"] += 1
            if count["n"] >= ticks:
                monitor._running = False
            return check()

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "output_log.txt"
            log.write_text("", encoding="utf-8")
            monitor.cfg.log_path = log
            with patch.object(config, "LOG_POLL_INTERVAL", 0), \
                 patch.object(monitor, "_check_others_warning", wrapped), \
                 patch.object(monitor, "_verify_access", return_value=True), \
                 patch.object(monitor, "_detect_instance_from_log"):
                monitor._run()
        return count["n"]

    def test_the_loop_calls_it_every_tick(self):
        monitor = self._monitor()

        self.assertEqual(self._run_ticks(monitor, lambda: None), 3)

    def test_the_loop_survives_a_failure(self):
        monitor = self._monitor()

        def boom():
            raise RuntimeError("boom")

        self.assertGreaterEqual(self._run_ticks(monitor, boom), 3)
        self.assertTrue(any("ほかの人の確認に失敗" in m for m in monitor.logs), monitor.logs)

    def test_the_real_check_runs_in_the_loop(self):
        monitor = self._monitor(others={"usr_f00d"})
        monitor._running = True
        monitor._stop_event = threading.Event()
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "output_log.txt"
            log.write_text("", encoding="utf-8")
            monitor.cfg.log_path = log
            with patch.object(config, "LOG_POLL_INTERVAL", 0), \
                 patch.object(monitor, "_verify_access", return_value=True), \
                 patch.object(monitor, "_detect_instance_from_log"), \
                 patch.object(monitor, "_check_window_alive", side_effect=lambda: setattr(monitor, "_running", False)):
                monitor._run()

        self.assertEqual(len(self.calls), 1)


class TestSabotageWithMyListOnly(_MonitorCase):
    """Sabotage の参加者別判定の入力は、自分（この窓の表示名）のツールの続行リストだけ"""

    TERROR = 7

    def _sabotage(self, mine, *, murderer, me="じぶん", instance_type=config.INSTANCE_PRIVATE):
        monitor = self._monitor(keep_on=mine, instance_type=instance_type, me=me)
        monitor.st.round_type = "Sabotage"
        monitor.st.sus_players = [murderer]
        self.thread = patch.object(LogMonitor.threading, "Thread")
        mock_thread = self.thread.start()
        self.addCleanup(self.thread.stop)
        with patch.object(PlaySound, "play_sound") as play:
            monitor._process("Killers have been set - 7 0 0 // Round type is Sabotage")
        self.play = play
        started = [c.kwargs["target"].__func__.__name__
                   for c in mock_thread.call_args_list if "target" in c.kwargs]
        return monitor, started

    def test_the_wishes_are_only_mine(self):
        monitor = self._monitor(keep_on={STAR: {7}}, me="じぶん")
        self.assertEqual(monitor._group_wishes(), {"じぶん": {STAR: {7}}})
        monitor.st.local_player_name = ""
        self.assertEqual(monitor._group_wishes(), {})

    def test_sabotage_my_star_continues_when_someone_else_is_the_murderer(self):
        monitor, started = self._sabotage({STAR: {self.TERROR}}, murderer="ほかのひと")

        self.assertNotIn("do_skip", started)
        self.assertTrue(monitor.st.is_continue_round)
        self.play.assert_called_once_with("continue.mp3", kind="continue")

    def test_sabotage_i_am_the_murderer_and_my_murder_slot_skips(self):
        monitor, started = self._sabotage({MURDER: {self.TERROR}, STAR: {self.TERROR}},
                                          murderer="じぶん")

        self.assertIn("do_skip", started)
        self.assertFalse(monitor.st.is_continue_round)

    def test_sabotage_i_am_the_murderer_and_only_my_star_skips(self):
        monitor, started = self._sabotage({STAR: {self.TERROR}}, murderer="じぶん")

        self.assertIn("do_skip", started)

    def test_sabotage_without_my_name_uses_the_list(self):
        """名前が分からないときは _list_plan（Star から Murder を引く）"""
        monitor, started = self._sabotage({STAR: {self.TERROR}}, murderer="ほかのひと", me="")
        self.assertNotIn("do_skip", started)
        self.assertTrue(monitor.st.is_continue_round)

    def test_sabotage_without_my_name_skips_what_is_also_in_murder(self):
        monitor, started = self._sabotage({STAR: {self.TERROR}, MURDER: {self.TERROR}},
                                          murderer="ほかのひと", me="")
        self.assertIn("do_skip", started)

    def test_hoshiimo_sabotage_follows_my_star(self):
        monitor, started = self._sabotage({STAR: {self.TERROR}}, murderer="ほかのひと",
                                          instance_type=config.INSTANCE_HOSHIIMO)

        self.assertNotIn("do_skip", started)
        self.assertTrue(monitor.st.is_continue_round)
        self.play.assert_called_once_with("continue.mp3", kind="continue")

    def test_hoshiimo_sabotage_without_my_star_skips(self):
        monitor, started = self._sabotage({STAR: {99}}, murderer="ほかのひと",
                                          instance_type=config.INSTANCE_HOSHIIMO)

        self.assertIn("do_skip", started)


class TestThePopup(unittest.TestCase):
    """ポップアップ（画面のスレッド）。本物の App を隠して作る"""

    @classmethod
    def setUpClass(cls):
        cls.app = mainGUI.App()
        cls.app.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.app.destroy()

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)

    def _clean(self):
        window = self.app._others_window
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass
        self.app._others_window = None
        self.app._others_pending = []
        self.app._others_retry_queued = False

    def _lines(self):
        return self.app._others_window.text.get("1.0", "end").strip().split("\n")

    def test_a_worker_thread_only_puts_into_the_inbox(self):
        calls = []
        with patch.object(UiInbox.UiInbox, "put", side_effect=lambda f, *a: calls.append((f, a))), \
             patch.object(self.app, "after", side_effect=AssertionError("Tk を呼んだ")):
            worker = threading.Thread(target=self.app._on_others_warning, args=(2, "⚠ テスト"))
            worker.start()
            worker.join()

        self.assertEqual(len(calls), 1)
        func, args = calls[0]
        self.assertEqual(func.__name__, "_show_others_warning")
        self.assertEqual(args, (2, "⚠ テスト"))
        self.assertIsNone(self.app._others_window)

    def test_the_first_warning_opens_one_window_and_the_next_adds_a_line(self):
        self.app._show_others_warning(1, "⚠ ひとつめ")
        first = self.app._others_window
        self.app._show_others_warning(2, "⚠ ふたつめ")

        self.assertIs(self.app._others_window, first)
        lines = self._lines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].endswith("[窓1] ⚠ ひとつめ"), lines)
        self.assertTrue(lines[1].endswith("[窓2] ⚠ ふたつめ"), lines)
        self.assertRegex(lines[0], r"^\[\d\d:\d\d:\d\d\] ")

    def test_after_closing_a_new_window_is_made(self):
        self.app._show_others_warning(1, "⚠ ひとつめ")
        first = self.app._others_window
        first.destroy()

        self.app._show_others_warning(1, "⚠ ふたつめ")

        self.assertIsNot(self.app._others_window, first)
        self.assertEqual(len(self._lines()), 1)

    def test_the_window_is_not_modal_and_not_topmost(self):
        self.app._show_others_warning(1, "⚠ ひとつめ")
        window = self.app._others_window

        self.assertIsNone(window.grab_current())
        self.assertFalse(int(window.attributes("-topmost")))
        self.assertEqual(window.transient(), "")
        self.assertEqual(window.title(), "ほかの人がいるインスタンス")

    def test_a_busy_action_lock_puts_it_off(self):
        scheduled = []
        with patch.object(self.app, "after", side_effect=lambda ms, func: scheduled.append((ms, func))):
            with SharedState._GLOBAL_ACTION_LOCK:
                self.app._show_others_warning(1, "⚠ ひとつめ")
                self.app._show_others_warning(2, "⚠ ふたつめ")
                self.assertIsNone(self.app._others_window)
                self.assertEqual(len(self.app._others_pending), 2)
            self.assertEqual([ms for ms, _f in scheduled], [mainGUI.OTHERS_RETRY_MS], "予約は 1 つだけ")
            scheduled[0][1]()

        self.assertIsNotNone(self.app._others_window)
        self.assertEqual(len(self._lines()), 2)
        self.assertEqual(self.app._others_pending, [])
        self.assertFalse(self.app._others_retry_queued)

    def test_the_lock_is_released_after_the_window_is_made(self):
        self.app._show_others_warning(1, "⚠ ひとつめ")

        self.assertTrue(SharedState._GLOBAL_ACTION_LOCK.acquire(blocking=False))
        SharedState._GLOBAL_ACTION_LOCK.release()

    def test_old_lines_beyond_the_limit_are_dropped(self):
        for n in range(mainGUI.OthersWarningWindow.MAX_LINES + 1):
            self.app._show_others_warning(1, f"⚠ {n}")

        lines = self._lines()
        self.assertEqual(len(lines), mainGUI.OthersWarningWindow.MAX_LINES)
        self.assertTrue(lines[0].endswith("⚠ 1"), lines[0])
        self.assertTrue(lines[-1].endswith(f"⚠ {mainGUI.OthersWarningWindow.MAX_LINES}"))

    def test_the_close_button_closes_it(self):
        self.app._show_others_warning(1, "⚠ ひとつめ")
        window = self.app._others_window
        buttons = [w for w in window.winfo_children()[0].winfo_children() if w.winfo_class() == "TButton"]
        self.assertEqual([b.cget("text") for b in buttons], ["閉じる"])

        buttons[0].invoke()

        self.assertFalse(window.winfo_exists())

    def test_the_texts_avoid_the_banned_words(self):
        texts = [LogMonitor.OTHERS_WARNING, LogMonitor.OTHERS_UNKNOWN_WARNING,
                 mainGUI.OthersWarningWindow.TITLE, mainGUI.OthersWarningWindow.NOTE]
        for text in texts:
            for word in ("手" + "で", "利用" + "者", "相" + "手"):    # このファイル自身にその語を書かない
                self.assertNotIn(word, text)


class TestSettingsAndCleanup(unittest.TestCase):
    def test_old_voice_settings_with_list_lost_load_and_are_dropped_on_save(self):
        self.addCleanup(PlaySound.load_voice_volumes, {})
        self.addCleanup(PlaySound.load_voice_enabled, {})

        volumes = PlaySound.load_voice_volumes({"list_lost": 0.3, "continue": 0.5})
        enabled = PlaySound.load_voice_enabled({"list_lost": False})

        self.assertEqual(volumes["continue"], 0.5)
        self.assertNotIn("list_lost", volumes)
        self.assertNotIn("list_lost", enabled)
        self.assertNotIn("list_lost", PlaySound.voice_volumes_setting())
        self.assertNotIn("list_lost", PlaySound.voice_enabled_setting())
        self.assertEqual(PlaySound.voice_volumes_setting()["continue"], 0.5)

    def test_the_host_list_readers_are_gone(self):
        for name in (_name("load_host", "_state"), _name("load_host", "_local_state"), "tab_for_window",
                     "tab_match_detail", "_load_host_own_list"):
            self.assertFalse(hasattr(MatchTNL, name), name)
        for name in (_name("HOST", "_STATE_PATH"), _name("USER", "_SAVE_PATH"), _name("HOST_LOCAL", "_STATE_PATH"),
                     _name("HOST_SA", "VE_POLL_SEC"), "HOST_LIST_LOSS_GRACE_SEC", "TON_LISTTOOL_PROCESS",
                     "VOICE_LIST_LOST"):
            self.assertFalse(hasattr(config, name), name)
        self.assertFalse(hasattr(SharedState, "get_list_source"))
        self.assertFalse(hasattr(SharedState, "set_list_source"))
        for name in ("_poll_host_save", "_read_host_source", "_fall_back_to_tnl", "_start_host_save_polling"):
            self.assertFalse(hasattr(mainGUI.App, name), name)
        for name in ("_needs_host_list", "_list_block_reason", "_check_group_list_state", "_window_tab",
                     "_effective_wishes", "_basis_for_log"):
            self.assertFalse(hasattr(LogMonitor.LogMonitor, name), name)

    def test_the_own_list_is_always_applied(self):
        app = type("FakeApp", (), {})()
        app.lists, app.lbl_tnl, app.logs = MatchTNL.SharedLists(), MagicMock(), []
        app._shared_lists = lambda: app.lists
        app._log = app.logs.append
        type(app).keepOn_set = mainGUI.App.keepOn_set
        app._apply_keep_on = lambda new: mainGUI.App._apply_keep_on(app, new)
        with patch.object(ContinueList, "current", return_value={CLASSIC: frozenset({3, 7})}):
            mainGUI.App._apply_own_list(app, log=True)

        self.assertEqual(app.keepOn_set, {CLASSIC: {3, 7}})
        app.lbl_tnl.config.assert_called_once()
        self.assertEqual(app.lbl_tnl.config.call_args.kwargs["text"], "1ラウンド / 2件 続行対象")
        self.assertEqual(app.logs, ["[続行リスト] 1ラウンド / 2件 続行対象"])

    def test_the_shared_lists_hold_only_the_list(self):
        lists = MatchTNL.SharedLists()

        self.assertEqual(vars(lists), {"keep_on": {}})
        self.assertEqual(vars(MatchTNL.SharedLists({CLASSIC: {1}})), {"keep_on": {CLASSIC: {1}}})

    def test_the_window_state_has_the_warning_mark_only(self):
        st = WindowState()

        self.assertIsNone(st.others_warned_key)
        for name in ("list_lost_notified", "list_lost_reason", "unmatched_logged"):
            self.assertFalse(hasattr(st, name), name)
        self.assertFalse(hasattr(WindowConfig(), "voice_list_lost"))
        self.assertEqual(len(PlaySound.VOICE_KINDS), 17)


if __name__ == "__main__":
    unittest.main()
