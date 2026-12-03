"""窓タブ・入退室・ほかの人の数え方"""
from tests.support import *  # noqa: F401,F403
import ContinueList


class _FakeVar:
    def __init__(self, value):
        self._v = value

    def get(self):
        return self._v




class TestWindowTabHwndChoices(unittest.TestCase):
    def test_set_hwnd_choices_selects_requested_hwnd_without_discovery(self):
        class FakeVar:
            def __init__(self):
                self.value = "未選択"

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        class FakeCombo(dict):
            pass

        tab = type("FakeTab", (), {})()
        tab._hwnd_map = {}
        tab.cb_hwnd = FakeCombo()
        tab.v_hwnd_sel = FakeVar()
        tab._get_selected_hwnd = lambda: mainGUI.WindowTab._get_selected_hwnd(tab)

        with patch.object(VRChatDiscovery, "get_vrchat_windows_by_start_time") as mock_discover:
            mainGUI.WindowTab.set_hwnd_choices(tab, [0x1111, 0x2222], selected_hwnd=0x2222)

        mock_discover.assert_not_called()
        self.assertEqual(tab.cb_hwnd["values"], ["[1] HWND=0x00001111", "[2] HWND=0x00002222"])
        self.assertEqual(tab.v_hwnd_sel.get(), "[2] HWND=0x00002222")

    @staticmethod
    def _tab(selected_label="未選択", hwnd_map=None):
        class FakeVar:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        tab = type("FakeTab", (), {})()
        tab._hwnd_map = dict(hwnd_map or {})
        tab.cb_hwnd = {}
        tab.v_hwnd_sel = FakeVar(selected_label)
        tab._get_selected_hwnd = lambda: mainGUI.WindowTab._get_selected_hwnd(tab)
        tab.set_hwnd_choices = lambda hwnds, selected_hwnd=None: mainGUI.WindowTab.set_hwnd_choices(
            tab, hwnds, selected_hwnd)
        return tab

    def test_the_current_window_is_kept_when_the_list_is_replaced(self):
        """一覧を置き換えても、選んでいた窓が一覧にあればその行のまま（番号が変わっても）。
        前は表示の文字だけ残って対応表から消え、開始時に HWND が 0 になっていた"""
        tab = self._tab("[3] HWND=0x00003333", {"[3] HWND=0x00003333": 0x3333})
        tab.set_hwnd_choices([0x1111, 0x3333])
        self.assertEqual(tab.v_hwnd_sel.get(), "[2] HWND=0x00003333")
        self.assertEqual(tab._get_selected_hwnd(), 0x3333)

    def test_a_window_that_is_gone_falls_to_the_first_then_to_none(self):
        tab = self._tab("[3] HWND=0x00003333", {"[3] HWND=0x00003333": 0x3333})
        tab.set_hwnd_choices([0x1111])
        self.assertEqual((tab.v_hwnd_sel.get(), tab._get_selected_hwnd()), ("[1] HWND=0x00001111", 0x1111))
        tab.set_hwnd_choices([])
        self.assertEqual((tab.v_hwnd_sel.get(), tab._get_selected_hwnd()), ("未選択", 0))

    def test_refresh_lists_every_window_and_selects_the_front_one(self):
        """🔄 更新: 全部の窓を一覧にして、最前面の VRChat の窓を選ぶ（1 件に絞らない）"""
        tab = self._tab()
        mainGUI.WindowTab._refresh_hwnds(tab, discover=lambda: [0x1111, 0x2222, 0x3333], foreground=lambda: 0x2222)
        self.assertEqual(tab.cb_hwnd["values"], ["[1] HWND=0x00001111", "[2] HWND=0x00002222", "[3] HWND=0x00003333"])
        self.assertEqual(tab._get_selected_hwnd(), 0x2222)

    def test_refresh_keeps_the_choice_when_the_front_is_not_vrchat(self):
        tab = self._tab("[1] HWND=0x00003333", {"[1] HWND=0x00003333": 0x3333})
        mainGUI.WindowTab._refresh_hwnds(tab, discover=lambda: [0x1111, 0x3333], foreground=lambda: 0x9999)
        self.assertEqual(tab._get_selected_hwnd(), 0x3333)
        self.assertEqual(len(tab.cb_hwnd["values"]), 2, "他の窓も選べる")




class TestAppTabLifecycle(unittest.TestCase):
    def test_rebuild_tabs_destroys_old_tabs(self):
        class FakeNotebook:
            def __init__(self):
                self.forgot = []
                self.added = []

            def forget(self, tab):
                self.forgot.append(tab)

            def add(self, tab, text):
                self.added.append((tab, text))

        class OldTab:
            def __init__(self, idx):
                self.idx = idx
                self.destroyed = False

            def snapshot(self):
                return {"idx": self.idx}

            def freeze_values(self):
                return {"from": self.idx}

            def destroy(self):
                self.destroyed = True

        class NewTab:
            def __init__(self, parent, idx, on_log_selected=None, on_settings_changed=None,
                         section_collapsed=None, on_section_toggled=None, on_continue_choice=None,
                         on_open_window_table=None, on_item_switch=None, on_broadcast=None,
                         on_freeze_changed=None):
                self.parent = parent
                self.idx = idx
                self.on_log_selected = on_log_selected
                self.destroyed = False
                self.restored = None
                self.freeze_set = None

            def set_freeze_values(self, values):
                self.freeze_set = values

            def restore(self, saved):
                self.restored = saved

            def destroy(self):
                self.destroyed = True

        app = type("FakeApp", (), {})()
        app.nb = FakeNotebook()
        app._on_tab_log_selected = lambda tab: None
        app._apply_tab_settings_live = lambda tab: None
        app._apply_saved_window_settings = lambda: None
        app._on_continue_choice = lambda tab, which, name: None
        app._open_window_table = lambda tab, which: None
        app._on_item_switch = lambda tab, on: None
        app._broadcast_tab_setting = lambda tab, kind, key, value: None
        app._tab_sections = {}
        app._on_tab_section_toggled = lambda _key, _collapsed: None
        app._schedule_settings_save = lambda: None
        app._window_freezes = {}
        app._update_ctrl_hint = lambda: None
        app.after_idle = lambda func: None     # 作り直しの後の案内の判定（Ctrl＋クリック）は見ない
        app.tabs = [OldTab(0), OldTab(1)]
        old_tabs = list(app.tabs)

        with patch.object(mainGUI, "WindowTab", NewTab):
            mainGUI.App._rebuild_tabs(app, 3)

        self.assertEqual(app.nb.forgot, old_tabs)
        self.assertTrue(all(tab.destroyed for tab in old_tabs))
        self.assertEqual(len(app.tabs), 3)
        self.assertEqual([tab.idx for tab in app.tabs], [0, 1, 2])
        self.assertEqual(len(app.nb.added), 3)
        self.assertEqual([tab.restored for tab in app.tabs], [{"idx": 0}, {"idx": 1}, None],
                         "残った窓は前の設定のまま。増えた窓は既定")
        self.assertEqual([tab.freeze_set for tab in app.tabs], [{"from": 0}, {"from": 1}, {}],
                         "全窓フリーズの値は窓の番号で渡す（増えた窓は既定）")

    def test_win_count_change_skips_rebuild_when_count_is_unchanged(self):
        class FakeVar:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        app = type("FakeApp", (), {})()
        app._running = False
        app.v_win_count = FakeVar(2)
        app.tabs = [object(), object()]
        app._rebuild_tabs = MagicMock()
        app._sync_launch_count = MagicMock()

        mainGUI.App._on_win_count_change(app)

        app._rebuild_tabs.assert_not_called()
        app._sync_launch_count.assert_called_once()


class TestWindowTabAlwaysActive(unittest.TestCase):
    """「この窓を有効化」を廃止した。窓タブの窓はすべて対象になる"""

    def _source(self):
        return Path("mainGUI.py").read_text(encoding="utf-8")

    def test_the_checkbox_and_its_variable_are_gone(self):
        self.assertNotIn("v_active", self._source())

    def test_a_tab_without_a_log_reports_the_error(self):
        """以前は無効化して (None, None) で黙って飛ばせた。その経路が消えたこと"""
        tab = type("FakeTab", (), {})()
        tab.v_log = _FakeVar("   ")

        cfg, err = mainGUI.WindowTab.get_config(tab)

        self.assertIsNone(cfg)
        self.assertEqual(err, "ログファイルが未設定です")

    def test_no_tab_is_filtered_out_any_more(self):
        """フィルタを外して list(self.tabs) になっていること"""
        source = self._source()

        self.assertNotIn("if tab.v_active", source)
        self.assertEqual(source.count("active_tabs = list(self.tabs)"), 2)




class TestFollowHostSettingRemoved(unittest.TestCase):
    """廃止した follow_host_save キーの後始末"""

    def test_a_legacy_settings_file_still_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(json.dumps({"tnl_path": "C:/list/my.tnl",
                                        "follow_host_save": False}),
                            encoding="utf-8")

            with patch.object(config, "SETTINGS_PATH", path):
                data = mainGUI.load_settings()

            self.assertEqual(data.get("tnl_path"), "C:/list/my.tnl")

    def test_the_key_is_no_longer_saved(self):
        app = type("FakeApp", (), {})()
        app.keepOn_set = {}
        app.logs = []
        app._log = app.logs.append
        app.lbl_tnl = MagicMock()
        app._apply_keep_on = lambda new: mainGUI.App._apply_keep_on(app, new)
        app._apply_own_list = lambda log=False: mainGUI.App._apply_own_list(app, log)
        app._refresh_continue_table_list = lambda: None
        with tempfile.TemporaryDirectory() as tmp:
            tnl = Path(tmp) / "list.tnl"
            tnl.write_text(json.dumps({"list_name": "L", "creator": "",
                                       "created_at": "", "data": {}}),
                           encoding="utf-8")
            app.v_tnl = MagicMock()
            saved = {}
            with patch.object(mainGUI, "save_settings", saved.update), \
                 patch.object(mainGUI, "load_settings", return_value={}), \
                 patch.object(mainGUI.filedialog, "askopenfilename", return_value=str(tnl)), \
                 patch.object(mainGUI.messagebox, "askyesno", return_value=True), \
                 patch.object(ContinueList, "save_current"):
                mainGUI.App._import_tnl(app)

        self.assertNotIn("follow_host_save", saved)

    def test_the_app_has_no_follow_switch(self):
        self.assertFalse(hasattr(mainGUI.App, "_on_follow_host_toggled"))
        self.assertFalse(hasattr(mainGUI.App, "_refresh_host_save"))


class TestPlayerLines(unittest.TestCase):
    """入退室の行。[Behaviour] の方だけを拾う"""

    PREFIX = "2026.09.18 16:56:57 Debug      -  "
    ME = "usr_0e01408a-ac26-4b08-be43-4ee6db08c6c3"

    def _parse(self, body):
        return LogParser.parse(self.PREFIX + body)

    def test_a_join_is_read(self):
        event = self._parse(f"[Behaviour] OnPlayerJoined serim01 ({self.ME})")

        self.assertEqual(event.kind, LogParser.EVENT_PLAYER_JOINED)
        self.assertEqual(event.user_id, self.ME)
        self.assertEqual(event.player_name, "serim01")

    def test_a_leave_is_read(self):
        event = self._parse(f"[Behaviour] OnPlayerLeft serim01 ({self.ME})")

        self.assertEqual(event.kind, LogParser.EVENT_PLAYER_LEFT)
        self.assertEqual(event.user_id, self.ME)

    def test_a_japanese_name_is_read(self):
        event = self._parse("[Behaviour] OnPlayerJoined しゅんかしゅうとう "
                            "(usr_f651fb3b-9ea3-4136-aa53-2d3e11aebff4)")

        self.assertEqual(event.player_name, "しゅんかしゅうとう")

    def test_a_name_with_brackets_is_read(self):
        event = self._parse("[Behaviour] OnPlayerJoined a (b) c "
                            "(usr_f651fb3b-9ea3-4136-aa53-2d3e11aebff4)")

        self.assertEqual(event.player_name, "a (b) c")
        self.assertEqual(event.user_id, "usr_f651fb3b-9ea3-4136-aa53-2d3e11aebff4")

    def test_the_playerlog_form_is_not_counted(self):
        """同じ入室が2行出る。両方拾うと二重に数える"""
        self.assertIsNone(self._parse("[PlayerLog] OnPlayerJoined: serim01 (VR=False)"))

    def test_similar_lines_are_not_counted(self):
        for body in ("[Behaviour] OnPlayerLeftRoom",
                     f"[Behaviour] OnPlayerJoinComplete serim01",
                     "[Behaviour] OnPlayerLeft VRCPlayer[Remote] 63939541 21 ()"):
            event = self._parse(body)
            self.assertFalse(
                event is not None and event.kind in (
                    LogParser.EVENT_PLAYER_JOINED, LogParser.EVENT_PLAYER_LEFT),
                body)




class TestHostListNeedsOthers(unittest.TestCase):
    """人数の数え方（入退室の行・復元できないときは「いる」扱い）"""

    ME = "usr_0e01408a"
    PREFIX = "2026.09.18 16:56:57 Debug      -  "
    JOIN = (PREFIX + "[Behaviour] Joining wrld_1234:5678~private(usr_me)")

    def setUp(self):
        SharedState.set_instance_type(config.INSTANCE_PUBLIC)
        SharedState.continue_round_reset()
        SharedState.set_hands_free(False)
        self._stats = patch.object(ConnectDB, "register_round")
        self._stats.start()

    def tearDown(self):
        self._stats.stop()
        SharedState.set_instance_type(config.INSTANCE_PUBLIC)
        SharedState.continue_round_reset()

    def _monitor(self, *, others=(), do_skip=True, known=True,
                 instance_type=config.INSTANCE_PRIVATE, keep_on=None):
        cfg = WindowConfig(do_skip=do_skip, voice_continue="continue.mp3")
        monitor = LogMonitor.LogMonitor(cfg, keep_on or {}, lambda _m: None,
                                        window_idx=1)
        monitor.st.instance_type = instance_type
        monitor.st.in_round = True
        monitor.st.round_type = "Bloodbath"
        monitor.st.local_user_id = self.ME
        monitor.st.players = {self.ME, *others}
        monitor.st.players_known = known
        monitor.logs = []
        monitor.logger = monitor.logs.append
        return monitor

    def _killers(self, monitor, ids=(1, 2, 3)):
        with patch.object(LogMonitor.threading, "Thread") as mock_thread, \
             patch.object(PlaySound, "play_sound"):
            monitor._on_killers(list(ids), monitor.st.round_type, revealed=False)
        return [c.kwargs["target"].__func__.__name__
                for c in mock_thread.call_args_list if "target" in c.kwargs]

    def _warned(self, monitor):
        return any("ほかの人がいます" in m for m in monitor.logs)

    def _line(self, monitor, body):
        with patch.object(LogMonitor.threading, "Thread"):
            monitor._process(self.PREFIX + body)

    # ── 依頼者の表（止めずに判定する。ほかの人がいれば警告する）──────────────
    def test_solo_with_the_tnl_decides(self):
        monitor = self._monitor()

        started = self._killers(monitor)

        self.assertFalse(self._warned(monitor), monitor.logs)
        self.assertIn("do_skip", started)

    def test_others_with_skip_on_decides_and_warns(self):
        monitor = self._monitor(others={"usr_f00d"})

        started = self._killers(monitor)

        self.assertTrue(self._warned(monitor), monitor.logs)
        self.assertIn("do_skip", started)

    def test_others_with_skip_off_does_not_warn(self):
        monitor = self._monitor(others={"usr_f00d"}, do_skip=False,
                                keep_on={"Bloodbath/ブラッドバス": {1}})

        self._killers(monitor, [1])

        self.assertFalse(self._warned(monitor), monitor.logs)
        self.assertTrue(monitor.st.is_continue_round, "tnl で判定している")

    def test_it_applies_to_group_windows_the_same_way(self):
        for itype in (config.INSTANCE_HOSHIIMO, config.INSTANCE_YAKIIMO):
            solo = self._monitor(instance_type=itype)
            crowd = self._monitor(instance_type=itype, others={"usr_f00d"})

            self.assertFalse(bool(solo._others_warning_text()), itype)
            self.assertTrue(bool(crowd._others_warning_text()), itype)

    def test_a_public_window_never_warns(self):
        """public は判定そのものをしない。警告しても意味が無い"""
        monitor = self._monitor(instance_type=config.INSTANCE_PUBLIC,
                                others={"usr_a", "usr_b"})

        self.assertEqual(monitor._others_warning_text(), "")

    # ── 人数の数え方 ─────────────────────────
    def test_i_am_not_one_of_the_others(self):
        monitor = self._monitor()

        self._line(monitor, f"[Behaviour] OnPlayerJoined serim01 ({self.ME})")

        self.assertFalse(monitor._others_present())

    def test_a_join_and_a_leave_move_the_count(self):
        monitor = self._monitor()

        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_f00d)")
        self.assertTrue(monitor._others_present())

        self._line(monitor, "[Behaviour] OnPlayerLeft friend (usr_f00d)")
        self.assertFalse(monitor._others_present())

    def test_the_playerlog_line_does_not_double_count(self):
        monitor = self._monitor()
        self._line(monitor, "[Behaviour] OnPlayerJoined friend (usr_f00d)")
        self._line(monitor, "[PlayerLog] OnPlayerJoined: friend (VR=False)")

        self._line(monitor, "[Behaviour] OnPlayerLeft friend (usr_f00d)")

        self.assertFalse(monitor._others_present(), "1回の退室で0人に戻る")

    def test_joining_an_instance_clears_the_count(self):
        monitor = self._monitor(others={"usr_f00d"})

        self._line(monitor, "[Behaviour] Joining wrld_1234:5678~private(usr_me)")

        self.assertEqual(monitor.st.players, set())
        self.assertTrue(monitor.st.players_known,
                        "入室の瞬間から見ているので信用してよい")

    def test_an_unknown_count_means_others_are_present(self):
        """復元できないときは「いる」扱い（警告の文は「いるか分かりません」）"""
        monitor = self._monitor(known=False)

        self.assertTrue(monitor._others_present())
        self.assertIn("分かりません", monitor._others_warning_text())

    def test_a_fresh_window_starts_unknown(self):
        self.assertFalse(WindowState().players_known)

    def test_my_own_id_comes_from_the_auth_line(self):
        monitor = self._monitor()
        monitor.st.local_user_id = ""

        self._line(monitor, "User Authenticated: serim01 (usr_0e01408a-ac26)")

        self.assertEqual(monitor.st.local_user_id, "usr_0e01408a-ac26")

    # ── 周期チェックと一致していること ──────────────
    def test_the_periodic_check_and_the_judgement_warn_in_the_same_cases(self):
        cases = [
            dict(),                                         # ソロ
            dict(others={"usr_f00d"}),                     # 他の人・自爆ON
            dict(others={"usr_f00d"}, do_skip=False),      # 他の人・自爆OFF
            dict(known=False),                               # 不明
            dict(instance_type=config.INSTANCE_PUBLIC, others={"usr_a"}),
        ]
        for case in cases:
            polled = self._monitor(**case)
            decided = self._monitor(**case)

            polled._check_others_warning()
            self._killers(decided)

            self.assertEqual(self._warned(polled) or any("分かりません" in m for m in polled.logs),
                             self._warned(decided) or any("分かりません" in m for m in decided.logs), case)


class TestPlayersRestoredOnStart(unittest.TestCase):
    """マクロを途中で始めても、いまのインスタンスの人数が分かること"""

    ME = "usr_0e01408a"

    def _log_file(self, lines):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                          encoding="utf-8")
        prefix = "2026.09.18 16:56:57 Debug      -  "
        tmp.write("\n".join(prefix + line for line in lines) + "\n")
        tmp.close()
        self.addCleanup(os.unlink, tmp.name)
        return Path(tmp.name)

    def _restore(self, lines):
        cfg = WindowConfig(log_path=self._log_file(lines))
        monitor = LogMonitor.LogMonitor(cfg, {}, lambda _m: None, window_idx=1)
        monitor.logs = []
        monitor.logger = monitor.logs.append
        with patch.object(ConnectDB, "send_Users", return_value=1), \
             patch.object(monitor, "_start_daemon", side_effect=lambda f, *a: f(*a)):
            monitor._detect_instance_from_log()
        return monitor

    def test_the_players_since_the_last_join_are_restored(self):
        monitor = self._restore([
            f"User Authenticated: serim01 ({self.ME})",
            "[Behaviour] Joining wrld_old:1~private(usr_me)",
            "[Behaviour] OnPlayerJoined ghost (usr_9057)",   # 前のインスタンス
            f"[Behaviour] OnPlayerLeft serim01 ({self.ME})",
            "[Behaviour] Joining wrld_now:2~group(grp_x)~groupAccessType(plus)",
            "[Behaviour] OnPlayerJoined a (usr_a)",
            "[Behaviour] OnPlayerJoined b (usr_b)",
            f"[Behaviour] OnPlayerJoined serim01 ({self.ME})",
            "[Behaviour] OnPlayerLeft b (usr_b)",
        ])

        self.assertTrue(monitor.st.players_known)
        self.assertEqual(monitor.st.players, {"usr_a", self.ME})
        self.assertEqual(monitor._other_players(), {"usr_a"})
        self.assertTrue(any("自分以外 1人" in m for m in monitor.logs),
                        monitor.logs)

    def test_a_solo_instance_is_restored_as_solo(self):
        monitor = self._restore([
            f"User Authenticated: serim01 ({self.ME})",
            "[Behaviour] Joining wrld_now:2~private(usr_me)",
            f"[Behaviour] OnPlayerJoined serim01 ({self.ME})",
            "[PlayerLog] OnPlayerJoined: serim01 (VR=False)",
        ])

        self.assertTrue(monitor.st.players_known)
        self.assertFalse(monitor._others_present())

    def test_everyone_left_is_solo(self):
        monitor = self._restore([
            f"User Authenticated: serim01 ({self.ME})",
            "[Behaviour] Joining wrld_now:2~private(usr_me)",
            f"[Behaviour] OnPlayerJoined serim01 ({self.ME})",
            "[Behaviour] OnPlayerJoined a (usr_a)",
            "[Behaviour] OnPlayerLeft a (usr_a)",
        ])

        self.assertFalse(monitor._others_present())

    def test_no_join_line_means_others_are_present(self):
        """復元できない。安全側に倒す"""
        monitor = self._restore([
            f"User Authenticated: serim01 ({self.ME})",
            "[Behaviour] OnPlayerJoined a (usr_a)",
        ])

        self.assertFalse(monitor.st.players_known)
        self.assertTrue(monitor._others_present())
        self.assertTrue(any("復元できません" in m for m in monitor.logs),
                        monitor.logs)

    def test_a_read_error_means_others_are_present(self):
        cfg = WindowConfig(log_path=self._log_file(["x"]))
        monitor = LogMonitor.LogMonitor(cfg, {}, lambda _m: None, window_idx=1)
        monitor.logger = lambda _m: None

        with patch.object(LogMonitor.LogMonitor, "_iter_log_lines_reversed",
                          side_effect=OSError("locked")):
            monitor._detect_instance_from_log()

        self.assertFalse(monitor.st.players_known)
        self.assertTrue(monitor._others_present())

    def test_my_id_is_restored_too(self):
        monitor = self._restore([
            f"User Authenticated: serim01 ({self.ME})",
            "[Behaviour] Joining wrld_now:2~private(usr_me)",
        ])

        self.assertEqual(monitor.st.local_user_id, self.ME)

