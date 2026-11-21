"""8 Pages・Punished の後は、差し替えたアイテムではなく、前に持っていた元のアイテムを取りに行く（依頼者了承 2026-11-21）。

8 Pages・Punished では、特別なアイテムに持ち替えて入ることが多く、そのアイテムは必ずロストする（Punished は開始、
8 Pages はページ取得）。終わった後に差し替えたアイテムをもう一度取るのではなく、前に持っていたアイテムを取りに行く。
店は最後に選んだアイテムを開くので、元のアイテムが差し替えたアイテムと別の店にあるときだけ取れる。
同じ店・店に無い（Others など）ときは取りに行かず、いつもの案内を出す。
時計・スレッド・窓・音・OSC・撮影は偽物で、本物の入力は送らない。
"""
from tests.support import *  # noqa: F401,F403
from tests.test_fetch_without_begin import _ExecutorCase, _SpawnMonitorCase, _World  # noqa: F401
from tests.test_opted_in_item_notice import T, ROUND_OVER, VERIFIED_END, OPTED_IN  # noqa: F401

ITEMS = {
    2: ItemCatalog.Item("Regen Coil", "Enkephalin", False),
    3: ItemCatalog.Item("Glow Coil", "Enkephalin", True),
    5: ItemCatalog.Item("Radar", "Enkephalin", True),
    10: ItemCatalog.Item("Pot Of Greed", "Survival", False),
    29: ItemCatalog.Item("Emerald Coil", "Survival", False),
    36: ItemCatalog.Item("Burger", "Survival", True),
    65: ItemCatalog.Item("Torch of Obsession", "Others", True),
    70: ItemCatalog.Item("Guidance Plush", "Event", True),
}
START_8P = T + "This round is taking place at Sewers (12) and the round type is 8 Pages"
START_PUNISHED = T + "This round is taking place at Sewers (12) and the round type is Punished"
START_CLASSIC = T + "This round is taking place at Sewers (12) and the round type is Classic"
PAGE = T + "Page Collected - 6/8"
JOINING = T + "[Behaviour] Joining wrld_now:2~private(usr_me)~region(jp)"


def equip(item_id):
    return T + f"Equipping {item_id}."


def reason_origin_not_in_shop(name):
    return f"元のアイテム（{name}）は店に無いので取りに行きません"


def reason_same_shop(origin, lost):
    return f"元のアイテム（{origin}）は {lost} と同じ店なので取りに行きません"


def reason_conditions(name):
    return f"元のアイテム（{name}）は自動取得の条件を満たさないので取りに行きません"


class _OriginMonitorCase(_SpawnMonitorCase):
    def setUp(self):
        super().setUp()
        patch.object(config, "ITEMS", ITEMS).start()

    def _after_normal_round(self, held, **kwargs):
        """差し替えのない（Classic の）ラウンドを、held を持ったまま終える（Verified Round End まで）"""
        monitor = self._monitor(item=held, **kwargs)
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        return monitor

    def _swap_round(self, monitor, brought, start=START_8P):
        """brought を装備してから差し替えのラウンドを始める"""
        monitor._process(equip(brought))
        monitor._process(start)
        self.debug_lines = list(self.debug)


# ── 元のアイテムの覚え方（LogMonitor）──────────────────
class TestRememberTheOrigin(_OriginMonitorCase):
    def test_the_held_item_at_the_verified_end_is_the_origin(self):
        monitor = self._after_normal_round(2)
        self.assertEqual(monitor.st.origin_item_id, 2)
        self.assertEqual(monitor.st.brought_item_ids, [])
        self.assertTrue(any("[状態] 元のアイテム: Regen Coil" in m for m in self.debug), self.debug)

    def test_an_unknown_item_is_written_by_number(self):
        monitor = self._after_normal_round(77)
        self.assertEqual(monitor.st.origin_item_id, 77)
        self.assertTrue(any("[状態] 元のアイテム: #77" in m for m in self.debug), self.debug)

    def test_nothing_held_uses_the_item_that_would_be_fetched(self):
        monitor = self._monitor(item=0)
        monitor.st.last_lost_item_id = 2
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        self.assertEqual(monitor.st.origin_item_id, 2)

    def test_nothing_held_and_the_item_to_fetch_is_a_brought_one_keeps_the_origin(self):
        monitor = self._monitor(item=0)
        monitor.st.origin_item_id = 2
        monitor.st.last_lost_item_id = 29
        monitor.st.brought_item_ids = [29]
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        self.assertEqual(monitor.st.origin_item_id, 2, "持ち込んだ 29 は元ではない")
        self.assertEqual(monitor.st.brought_item_ids, [29], "元が決まっていないので記録は残す")

    def test_nothing_held_and_nothing_to_fetch_leaves_it_as_it_was(self):
        monitor = self._monitor(item=0)
        monitor.st.origin_item_id = 2
        monitor.st.brought_item_ids = [29]
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        self.assertEqual((monitor.st.origin_item_id, monitor.st.brought_item_ids), (2, [29]))

    def test_the_verified_end_of_a_swap_round_does_not_change_the_origin(self):
        for start in (START_8P, START_PUNISHED):
            with self.subTest(start):
                monitor = self._after_normal_round(2)
                self._swap_round(monitor, 29, start)
                monitor._process(ROUND_OVER)
                monitor._process(equip(36))         # ラウンドの後にロビーで別のアイテムを持った
                monitor._process(VERIFIED_END)
                self.assertEqual(monitor.st.origin_item_id, 2)
                self.assertEqual(monitor.st.brought_item_ids, [29])

    def test_a_new_origin_clears_the_brought_items(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        self.assertEqual(monitor.st.brought_item_ids, [29])
        monitor._process(ROUND_OVER)
        monitor._process(equip(36))
        monitor._process(START_CLASSIC)
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        self.assertEqual(monitor.st.origin_item_id, 36)
        self.assertEqual(monitor.st.brought_item_ids, [])

    def test_the_start_items_of_8_pages_then_punished_are_both_brought(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29, START_8P)
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        monitor._process(equip(36))
        monitor._process(START_PUNISHED)
        self.assertEqual(monitor.st.brought_item_ids, [29, 36])
        self.assertEqual(monitor.st.origin_item_id, 2)
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Enkephalin", 2))

    def test_the_same_item_is_not_listed_twice(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29, START_8P)
        monitor._process(ROUND_OVER)
        monitor._process(VERIFIED_END)
        self._swap_round(monitor, 29, START_PUNISHED)
        self.assertEqual(monitor.st.brought_item_ids, [29])

    def test_a_round_the_window_does_not_join_does_not_list_it(self):
        monitor = self._after_normal_round(2)
        monitor._process(equip(29))
        monitor._process(T + "Not opted in. Not joining this round.")
        monitor._process(START_8P)
        self.assertEqual(monitor.st.brought_item_ids, [])

    def test_equipping_the_origin_again_clears_the_brought_items(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        monitor._process(equip(2))
        self.assertEqual(monitor.st.brought_item_ids, [])
        self.assertEqual(monitor.st.origin_item_id, 2)

    def test_joining_an_instance_forgets_the_origin(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        monitor.st.origin_equip_pressed = 2
        monitor._process(JOINING)
        self.assertEqual((monitor.st.origin_item_id, monitor.st.brought_item_ids, monitor.st.origin_equip_pressed),
                         (0, [], 0))


# ── どれを取りに行くか ──────────────────────────
class TestTheTarget(_OriginMonitorCase):
    def test_the_repro_of_2026_11_21_11_26(self):
        """元（Regen Coil）を持っていて、8 Pages に Survival のアイテムを持ち込んでロスト → 元の店（Enkephalin）の元を取る"""
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        st = monitor.st
        self.assertEqual((st.last_lost_item_id, st.item_id), (29, 0))
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Enkephalin", 2))
        monitor._process(ROUND_OVER)
        self.assertEqual(self._count(monitor, "RoundOver 【⚠ アイテムロスト → 取りに行きます】"), 1, monitor.logs)
        self.assertEqual(self._booked(monitor).count("fetch_after_round_without_begin"), 1)
        self.assertEqual(self._announced(), (0, 0), "案内は出さない")

    def test_the_begin_route_gives_the_origin_too(self):
        monitor = self._after_normal_round(2, auto_begin=True)
        self._swap_round(monitor, 29)
        self.assertEqual(monitor._action.item_fetch_target(), ("Enkephalin", 2))

    def test_punished_loses_the_brought_item_at_the_start(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 36, START_PUNISHED)
        self.assertEqual(monitor.st.brought_item_ids, [36])
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Enkephalin", 2))

    def test_a_round_without_a_swap_is_as_before(self):
        monitor = self._after_normal_round(2)
        monitor._process(equip(29))
        monitor._process(START_CLASSIC)
        monitor.st.last_lost_item_id = 29               # このラウンドの死亡などでロスト
        self.assertEqual(monitor.st.brought_item_ids, [])
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Survival", 29))

    def test_an_item_equipped_after_the_start_and_lost_at_the_page_is_fetched_itself(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 36)                   # 持ち込んだのは 36
        monitor._process(equip(10))                     # 開始の後に持ち替えた Pot Of Greed は 8 Pages に持ち込めない
        monitor._process(PAGE)
        st = monitor.st
        self.assertEqual(st.last_lost_item_id, 10)
        self.assertEqual(st.brought_item_ids, [36])
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Survival", 10))

    def test_losing_the_origin_itself_in_a_swap_round_fetches_it_as_before(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 2)                    # 元のアイテムのまま入って、ロスト
        self.assertEqual(monitor.st.last_lost_item_id, 2)
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Enkephalin", 2))
        self.assertEqual(monitor._action._origin_for_lost(), 0)

    def test_no_origin_yet_fetches_the_lost_item(self):
        monitor = self._monitor(item=29, in_round=False)
        monitor._process(START_8P)
        self.assertEqual(monitor.st.origin_item_id, 0)
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Survival", 29))

    def test_an_item_lost_before_the_start_is_as_before(self):
        """ロビーのリスポーンで外れたアイテム（持ち込んだ記録に入っていない）は、そのアイテムを探す"""
        monitor = self._after_normal_round(2)
        monitor._process(equip(29))
        monitor._process(T + "Player respawned, opted out!")
        self.assertEqual(monitor.st.last_lost_item_id, 29)
        self.assertEqual(monitor._action.item_fetch_target("spawn"), ("Survival", 29))


# ── 取りに行かない（同じ店・店に無い）──────────────────
class TestSkipped(_OriginMonitorCase):
    def _at_round_over(self, origin, brought, **kwargs):
        monitor = self._after_normal_round(origin, **kwargs)
        self._swap_round(monitor, brought)
        monitor._process(ROUND_OVER)
        return monitor

    def test_the_same_shop_gives_the_usual_notice_and_one_reason_line(self):
        monitor = self._at_round_over(3, 5)
        self.assertIsNone(monitor._action.item_fetch_target("spawn"))
        self.assertEqual(self._count(monitor, reason_same_shop("Glow Coil", "Radar")), 1, monitor.logs)
        self.assertEqual(self._count(monitor, "RoundOver 【⚠ アイテムロスト → 全窓フリーズ（装備かラウンド開始で解除）】"), 1)
        self.assertNotIn("fetch_after_round_without_begin", self._booked(monitor))
        self.assertEqual(self._announced(), (1, 1), "いつもの案内（前面化・音声）")

    def test_an_origin_not_in_a_shop_gives_the_usual_notice_and_one_reason_line(self):
        monitor = self._at_round_over(65, 29)
        self.assertIsNone(monitor._action.item_fetch_target("spawn"))
        self.assertEqual(self._count(monitor, reason_origin_not_in_shop("Torch of Obsession")), 1, monitor.logs)
        self.assertEqual(self._announced(), (1, 1))
        self.assertNotIn("fetch_after_round_without_begin", self._booked(monitor))

    def test_the_reason_is_shown_once_per_round(self):
        monitor = self._at_round_over(3, 5)
        action = monitor._action
        action._attend_to_item_loss()
        action._attend_to_item_loss()
        self.assertEqual(self._count(monitor, reason_same_shop("Glow Coil", "Radar")), 1, monitor.logs)
        monitor.st.round_seq += 1
        action._attend_to_item_loss()
        self.assertEqual(self._count(monitor, reason_same_shop("Glow Coil", "Radar")), 2, "次のラウンドでは、また 1 回")
        action._attend_to_item_loss()
        self.assertEqual(self._count(monitor, reason_same_shop("Glow Coil", "Radar")), 2)

    def test_conditions_not_met_with_the_setting_on_shows_that_reason(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        monitor._action._receiver = None                # 接地を受け取れない窓は、Begin を押さない回に取りに行けない
        monitor._process(ROUND_OVER)
        self.assertEqual(self._count(monitor, reason_conditions("Regen Coil")), 1, monitor.logs)
        self.assertEqual(self._announced(), (1, 1))

    def test_conditions_not_met_with_the_setting_off_shows_nothing(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        SharedState.set_item_fetch(False)
        monitor._process(ROUND_OVER)
        self.assertEqual(self._count(monitor, "取りに行きません"), 0, monitor.logs)
        self.assertEqual(self._announced(), (1, 1), "案内はいつもどおり")

    def test_no_reason_line_when_the_lost_item_is_not_a_brought_one(self):
        monitor = self._after_normal_round(3)
        monitor._process(equip(5))
        monitor._process(START_CLASSIC)
        monitor.st.last_lost_item_id = 5
        monitor.st.item_id = 0
        monitor._action._attend_to_item_loss()
        self.assertEqual(self._count(monitor, "取りに行きません"), 0)

    def test_hands_free_shows_no_reason_line(self):
        SharedState.set_hands_free(True)
        monitor = self._after_normal_round(3)
        self._swap_round(monitor, 5)
        monitor._action._attend_to_item_loss()
        self.assertEqual(self._count(monitor, "取りに行きません"), 0)


class TestHandsFree(_ExecutorCase):
    def _origin_executor(self, lost, origin=2, brought=(29,), **kwargs):
        patch.object(config, "ITEMS", ITEMS).start()
        ex, st = self._executor(auto_begin=True, **kwargs)
        st.last_lost_item_id = lost
        st.origin_item_id = origin
        st.brought_item_ids = list(brought)
        SharedState.set_hands_free(True)
        return ex, st

    def test_hands_free_fetches_only_the_guidance_plush_as_before(self):
        ex, _st = self._origin_executor(lost=29, origin=0, brought=())
        self.assertIsNone(ex.item_fetch_target(), "Guidance Plush 以外は行かない（今まで）")
        ex, _st = self._origin_executor(lost=70, origin=0, brought=())
        self.assertEqual(ex.item_fetch_target(), ("Event", 70), "Guidance Plush は行く（今まで）")

    def test_hands_free_with_a_swapped_item_and_an_origin_that_is_not_the_plush_does_not_fetch(self):
        ex, _st = self._origin_executor(lost=70, origin=2, brought=(70,))
        self.assertIsNone(ex.item_fetch_target(), "元のアイテムが Guidance Plush でなければ取らない")

    def test_hands_free_with_the_plush_as_the_origin_fetches_it(self):
        ex, _st = self._origin_executor(lost=29, origin=70, brought=(29,))
        self.assertEqual(ex.item_fetch_target(), ("Event", 70))


# ── 取りに行くとき（_fetch_stopped・_fetch_item）──────────────
class TestFetchStopped(_ExecutorCase):
    def setUp(self):
        super().setUp()
        patch.object(config, "ITEMS", ITEMS).start()

    def test_with_an_origin_the_origin_is_equipped_and_another_is_other_item(self):
        ex, st = self._executor(auto_begin=True)
        deadline = time.time() + 100
        self.assertIsNone(ex._fetch_stopped(7, deadline, origin=2), "まだ何も持っていない")
        st.item_id = 2
        self.assertEqual(ex._fetch_stopped(7, deadline, origin=2), "equipped")
        st.waiting_for_equip = False
        self.assertEqual(ex._fetch_stopped(7, deadline, origin=2), "equipped")
        st.item_id = 36
        self.assertEqual(ex._fetch_stopped(7, deadline, origin=2), "other_item")
        st.waiting_for_equip = True
        self.assertEqual(ex._fetch_stopped(7, deadline, origin=2), "other_item", "装備待ちのままでも、別のアイテムを持てば")

    def test_without_an_origin_it_is_as_before(self):
        ex, st = self._executor(auto_begin=True)
        deadline = time.time() + 100
        st.item_id = 29
        self.assertIsNone(ex._fetch_stopped(7, deadline), "装備待ちのままなら続ける")
        st.waiting_for_equip = False
        self.assertEqual(ex._fetch_stopped(7, deadline), "equipped")
        st.waiting_for_equip = True
        self.assertEqual(ex._fetch_stopped(7, deadline, want=70), None)
        st.item_id = 70
        self.assertEqual(ex._fetch_stopped(7, deadline, want=70), "equipped")

    def test_the_other_stop_reasons_still_win(self):
        ex, st = self._executor(auto_begin=True)
        deadline = time.time() + 100
        st.item_id = 36
        st.in_round = True
        self.assertEqual(ex._fetch_stopped(7, deadline, origin=2), "round")
        st.in_round = False
        self.assertEqual(ex._fetch_stopped(7, time.time() - 1, origin=2), "other_item")
        st.item_id = 0
        self.assertEqual(ex._fetch_stopped(7, time.time() - 1, origin=2), "timeout")


class TestFetchItem(_ExecutorCase):
    def setUp(self):
        super().setUp()
        patch.object(config, "ITEMS", ITEMS).start()

    def _fetcher(self):
        fetcher = MagicMock()
        fetcher.stop_on_other_item = False
        fetcher.before_equip_click = None
        fetcher.other_item_id = 0
        fetcher.move_to_shop_from_spawn.return_value = True
        return fetcher

    def _origin_executor(self):
        ex, st = self._executor(auto_begin=False)
        st.last_lost_item_id = 29
        st.origin_item_id = 2
        st.brought_item_ids = [29]
        return ex, st

    def test_an_origin_fetch_sets_the_fetcher_and_clears_the_mark_after(self):
        ex, st = self._origin_executor()
        fetcher = self._fetcher()
        seen = {}

        def front(f, shop, item_id, plush):
            f.before_equip_click()
            seen["pressed"] = st.origin_equip_pressed
            return "ok"
        with patch.object(ActionExecutor.ItemFetch, "Fetcher", return_value=fetcher), \
             patch.object(ex, "_fetch_in_front", side_effect=front):
            ex._fetch_item(st.round_seq, "Enkephalin", 2, route="spawn")
        self.assertTrue(fetcher.stop_on_other_item)
        self.assertEqual(seen["pressed"], 2, "Equip を押す直前に、元の番号を LogMonitor へ知らせる")
        self.assertEqual(st.origin_equip_pressed, 0, "終わったら戻す")
        self.assertTrue(ex._origin_fetching)

    def test_the_mark_is_cleared_even_when_it_stops(self):
        ex, st = self._origin_executor()
        fetcher = self._fetcher()

        def front(f, shop, item_id, plush):
            f.before_equip_click()
            raise ItemFetch.Stopped("wrong_item")
        with patch.object(ActionExecutor.ItemFetch, "Fetcher", return_value=fetcher), \
             patch.object(ex, "_fetch_in_front", side_effect=front):
            self.assertEqual(ex._fetch_item(st.round_seq, "Enkephalin", 2, route="spawn"), "wrong_item")
        self.assertEqual(st.origin_equip_pressed, 0)

    def test_the_fetcher_constructor_gets_a_stopped_that_knows_the_origin(self):
        ex, st = self._origin_executor()
        fetcher = self._fetcher()
        with patch.object(ActionExecutor.ItemFetch, "Fetcher", return_value=fetcher) as ctor, \
             patch.object(ex, "_fetch_in_front", return_value="ok"):
            ex._fetch_item(st.round_seq, "Enkephalin", 2, route="spawn")
        stopped = ctor.call_args.kwargs["stopped"]
        st.item_id = 36
        self.assertEqual(stopped(), "other_item")
        st.item_id = 2
        self.assertEqual(stopped(), "equipped")

    def test_a_fetch_of_the_lost_item_itself_does_not_set_the_origin_things(self):
        ex, st = self._executor(auto_begin=False)
        fetcher = self._fetcher()
        with patch.object(ActionExecutor.ItemFetch, "Fetcher", return_value=fetcher), \
             patch.object(ex, "_fetch_in_front", return_value="ok"):
            ex._fetch_item(st.round_seq, "Survival", 29, route="spawn")
        self.assertFalse(fetcher.stop_on_other_item)
        self.assertIsNone(fetcher.before_equip_click)
        self.assertFalse(ex._origin_fetching)

    def test_the_wrong_item_line(self):
        ex, st = self._origin_executor()
        fetcher = self._fetcher()
        fetcher.other_item_id = 36
        with patch.object(ActionExecutor.ItemFetch, "Fetcher", return_value=fetcher), \
             patch.object(ex, "_fetch_in_front", side_effect=ItemFetch.Stopped("wrong_item")):
            self.assertEqual(ex._fetch_item(st.round_seq, "Enkephalin", 2, route="spawn"), "wrong_item")
        self.assertIn("⚠ 違うアイテム（Burger）が装備されました → やめます", self.logs)

    def test_the_other_item_line(self):
        ex, st = self._origin_executor()
        fetcher = self._fetcher()

        def front(f, shop, item_id, plush):
            st.item_id = 36
            raise ItemFetch.Stopped("other_item")
        with patch.object(ActionExecutor.ItemFetch, "Fetcher", return_value=fetcher), \
             patch.object(ex, "_fetch_in_front", side_effect=front):
            self.assertEqual(ex._fetch_item(st.round_seq, "Enkephalin", 2, route="spawn"), "other_item")
        self.assertIn("Burger を装備 → 取りに行くのをやめます", self.logs)
        self.assertFalse([m for m in self.logs if "やめます" in m and "⚠" in m], self.logs)


# ── 失敗したらいつもの案内 ──────────────────────
class TestNoticeAfterAFailure(_ExecutorCase):
    GIVE = ("failed", "timeout", "frozen", "front_lost", "wrong_item")
    QUIET = ("stopped", "round", "not_private", "other_item", "ok", "late")

    def setUp(self):
        super().setUp()
        patch.object(config, "ITEMS", ITEMS).start()
        self.w = _World(self)
        self.events = []

    def _origin_executor(self, **kwargs):
        ex, st = self._executor(auto_begin=kwargs.pop("auto_begin", False), **kwargs)
        st.last_lost_item_id = 29
        st.origin_item_id = 2
        st.brought_item_ids = [29]
        st.round_over_time = 100.0
        ex.announce_item_lost_once = lambda: self.events.append("sound")
        ex._attend_to_item_loss = lambda: self.events.append(("notice", st.item_lost_announced))
        return ex, st

    def _fake_fetch(self, ex, st, outcome, origin=True, mutate=None):
        def fetch(*a, **k):
            self.events.append("fetch")
            ex._origin_fetching = origin
            st.item_lost_announced = True       # 取りに行く前の音で立っている
            if mutate:
                mutate()
            return outcome
        ex._fetch_item = fetch

    # ── ユニット ──
    def test_the_failures_give_the_notice_and_the_voice_flag_is_reset(self):
        for outcome in self.GIVE:
            with self.subTest(outcome):
                ex, st = self._origin_executor()
                self.events.clear()
                ex._origin_fetching = True
                st.item_lost_announced = True
                ex._notice_after_origin_fetch(outcome, 7, lambda: self.events.append(("notice", st.item_lost_announced)))
                self.assertEqual(self.events, [("notice", False)])
                self.assertFalse(ex._origin_fetching)

    def test_the_other_outcomes_give_nothing(self):
        for outcome in self.QUIET:
            with self.subTest(outcome):
                ex, st = self._origin_executor()
                ex._origin_fetching = True
                ex._notice_after_origin_fetch(outcome, 7, lambda: self.events.append("notice"))
                self.assertEqual(self.events, [])

    def test_nothing_when_it_was_not_an_origin_fetch_the_round_changed_or_something_is_equipped(self):
        ex, st = self._origin_executor()
        ex._origin_fetching = False
        ex._notice_after_origin_fetch("failed", 7, lambda: self.events.append("notice"))
        ex._origin_fetching = True
        ex._notice_after_origin_fetch("failed", 8, lambda: self.events.append("notice"))
        ex._origin_fetching = True
        st.item_id = 36
        ex._notice_after_origin_fetch("failed", 7, lambda: self.events.append("notice"))
        self.assertEqual(self.events, [])

    # ── RoundOver の後 ──
    def test_after_the_round_over_a_failure_gives_the_notice(self):
        for outcome in self.GIVE:
            with self.subTest(outcome):
                self.events.clear()
                self.w.now[0] = 130.0
                ex, st = self._origin_executor()
                self._fake_fetch(ex, st, outcome)
                ex.fetch_after_round_without_begin(7)
                self.assertEqual(self.events, ["sound", "fetch", ("notice", False)])

    def test_after_the_round_over_the_others_give_nothing(self):
        for outcome in self.QUIET:
            with self.subTest(outcome):
                self.events.clear()
                self.w.now[0] = 130.0
                ex, st = self._origin_executor()
                self._fake_fetch(ex, st, outcome)
                ex.fetch_after_round_without_begin(7)
                self.assertEqual(self.events, ["sound", "fetch"])

    def test_after_the_round_over_the_lost_item_itself_failing_gives_nothing_as_before(self):
        self.w.now[0] = 130.0
        ex, st = self._origin_executor()
        self._fake_fetch(ex, st, "failed", origin=False)
        ex.fetch_after_round_without_begin(7)
        self.assertEqual(self.events, ["sound", "fetch"])

    def test_after_the_round_over_no_second_notice_when_the_respawn_notice_was_given(self):
        self.w.now[0] = 130.0
        ex, st = self._origin_executor()
        st.respawn_notice_seq = 7
        self._fake_fetch(ex, st, "failed")
        ex.fetch_after_round_without_begin(7)
        self.assertEqual(self.events, ["sound", "fetch"])

    def test_after_the_round_over_nothing_when_an_item_was_equipped_meanwhile(self):
        self.w.now[0] = 130.0
        ex, st = self._origin_executor()

        def equipped():
            st.item_id = 36
        self._fake_fetch(ex, st, "failed", mutate=equipped)
        ex.fetch_after_round_without_begin(7)
        self.assertEqual(self.events, ["sound", "fetch"])

    # ── ロビーのリスポーンの後 ──
    def _lobby(self, outcome, cannot=None, origin=True):
        ex, st = self._origin_executor()
        st.in_round = False
        st.begin_done = False
        ex._after_respawn_and_face = lambda seq, label: True
        self._fake_fetch(ex, st, outcome, origin=origin)
        ex.fetch_after_lobby_respawn(7, cannot)
        return ex, st

    def test_after_the_lobby_respawn_a_failure_gives_the_cannot_notice(self):
        for outcome in self.GIVE:
            with self.subTest(outcome):
                self.events.clear()
                self._lobby(outcome, cannot=lambda: self.events.append("cannot"))
                self.assertEqual(self.events, ["sound", "fetch", "cannot"])

    def test_after_the_lobby_respawn_a_failure_gives_the_usual_notice_without_a_callback(self):
        self._lobby("failed")
        self.assertEqual(self.events, ["sound", "fetch", ("notice", False)])

    def test_after_the_lobby_respawn_the_others_give_nothing(self):
        for outcome in self.QUIET:
            with self.subTest(outcome):
                self.events.clear()
                self._lobby(outcome, cannot=lambda: self.events.append("cannot"))
                self.assertEqual(self.events, ["sound", "fetch"])

    def test_after_the_lobby_respawn_the_lost_item_itself_gives_nothing_as_before(self):
        self._lobby("failed", cannot=lambda: self.events.append("cannot"), origin=False)
        self.assertEqual(self.events, ["sound", "fetch"])

    # ── Begin を押す窓（フェーズ 2）──
    def _after_round(self, ex, st, outcome, origin=True):
        """Begin が通った後の取りに行きを回して、何が起きるかを見る（test_item_fetch の _after_round と同じ組み立て）"""
        st.waiting_for_equip = True
        order = self.events

        def press(*_a, **_kw):
            order.append("press")
            st.begin_done = True
            return True

        def fetch(round_seq, shop, item_id):
            order.append(("fetch", shop, item_id))
            ex._origin_fetching = origin
            return outcome

        def attend():
            order.append("attend")
            st.waiting_for_equip = False

        def sleep(_sec):
            if "press" in order:
                st.waiting_for_equip = False
        with patch.object(config, "BEGIN_WAIT_SEC", 0), \
             patch.object(ex, "_begin_move"), \
             patch.object(ex, "_start_use_spam", return_value=None), \
             patch.object(ex, "_wait_round_end", return_value=True), \
             patch.object(ex, "_handle_item_lost", return_value=True), \
             patch.object(ex, "_wait_other_windows", return_value=True), \
             patch.object(ex, "_begin_precheck", return_value=True), \
             patch.object(ex, "_press_begin", side_effect=press), \
             patch.object(ex, "_confirm_begin"), \
             patch.object(ex, "_fetch_item", side_effect=fetch), \
             patch.object(ex, "_attend_to_item_loss", side_effect=attend), \
             patch.object(PlaySound, "play_sound", side_effect=lambda _p, **_kw: order.append("sound")), \
             patch.object(ActionExecutor.time, "sleep", side_effect=sleep):
            ex.do_after_round()
        return order

    def test_in_a_begin_window_a_failure_gives_the_notice(self):
        SharedState.set_item_fetch(True)
        for outcome in self.GIVE:
            with self.subTest(outcome):
                self.events.clear()
                ex, st = self._executor(auto_begin=True)
                st.last_lost_item_id, st.origin_item_id, st.brought_item_ids = 29, 2, [29]
                self.assertEqual(self._after_round(ex, st, outcome),
                                 ["press", "sound", ("fetch", "Enkephalin", 2), "attend"])

    def test_in_a_begin_window_the_others_give_nothing(self):
        SharedState.set_item_fetch(True)
        for outcome in ("round", "stopped", "other_item", "ok", "late"):
            with self.subTest(outcome):
                self.events.clear()
                ex, st = self._executor(auto_begin=True)
                st.last_lost_item_id, st.origin_item_id, st.brought_item_ids = 29, 2, [29]
                self.assertEqual(self._after_round(ex, st, outcome),
                                 ["press", "sound", ("fetch", "Enkephalin", 2)])

    def test_in_a_begin_window_the_lost_item_itself_failing_gives_nothing_as_before(self):
        SharedState.set_item_fetch(True)
        ex, st = self._executor(auto_begin=True)
        self.assertEqual(self._after_round(ex, st, "failed", origin=False),
                         ["press", "sound", ("fetch", "Survival", 29)])

    def test_in_a_begin_window_no_second_notice_when_the_respawn_notice_was_given(self):
        SharedState.set_item_fetch(True)
        ex, st = self._executor(auto_begin=True)
        st.last_lost_item_id, st.origin_item_id, st.brought_item_ids = 29, 2, [29]
        st.respawn_notice_seq = st.round_seq
        self.assertEqual(self._after_round(ex, st, "failed"),
                         ["press", "sound", ("fetch", "Enkephalin", 2)])


# ── 違うアイテムが装備されたとき（LogMonitor）──────────────
class TestWrongItemWhilePressing(_OriginMonitorCase):
    def _lost_the_swapped_item(self):
        monitor = self._after_normal_round(2)
        self._swap_round(monitor, 29)
        monitor._process(ROUND_OVER)
        return monitor

    def test_a_different_item_while_the_tool_pressed_equip_keeps_the_waiting(self):
        monitor = self._lost_the_swapped_item()
        st = monitor.st
        st.origin_equip_pressed = 2
        monitor._process(equip(29))             # 店が開いたのは最後に選んだ（持ち込んだ）アイテム
        self.assertEqual(st.item_id, 0, "ロストの記録は変えない")
        self.assertEqual(st.last_lost_item_id, 29)
        self.assertTrue(st.waiting_for_equip)
        self.assertEqual(st.held_item_id, 29, "持っているものとしては覚える")
        self.assertEqual(st.equip_seen_id, 29, "取りに行く側は Equipping の番号を見る")
        self.assertEqual(st.brought_item_ids, [29])

    def test_the_origin_while_the_tool_pressed_equip_is_the_usual_equip(self):
        monitor = self._lost_the_swapped_item()
        st = monitor.st
        st.origin_equip_pressed = 2
        monitor._process(equip(2))
        self.assertEqual(st.item_id, 2)
        self.assertEqual(st.last_lost_item_id, 0)
        self.assertFalse(st.waiting_for_equip)
        self.assertEqual(st.brought_item_ids, [], "元を持ち直した")

    def test_a_different_item_when_the_tool_did_not_press_is_the_usual_equip(self):
        monitor = self._lost_the_swapped_item()
        st = monitor.st
        self.assertEqual(st.origin_equip_pressed, 0)
        monitor._process(equip(36))
        self.assertEqual(st.item_id, 36)
        self.assertFalse(st.waiting_for_equip)
        self.assertEqual(st.last_lost_item_id, 0)

    def test_equipping_zero_while_the_tool_pressed_equip_is_not_a_wrong_item(self):
        monitor = self._lost_the_swapped_item()
        st = monitor.st
        st.origin_equip_pressed = 2
        monitor._process(equip(0))
        self.assertEqual(st.item_id, 0)
        self.assertTrue(st.waiting_for_equip)


# ── Fetcher.equip ──────────────────────────────
class TestFetcherEquip(unittest.TestCase):
    def setUp(self):
        self.now = [0.0]
        self.logs = []
        self.shots = []
        self.clicks = []

    def _fetcher(self, answers, on_miss=True):
        seen = {"seq": 0, "id": 0}
        answers = list(answers)

        class Mouse:
            def click_at(_self, x, y):
                self.clicks.append((x, y))
                got = answers.pop(0) if answers else None
                if got is not None:
                    seen["seq"] += 1
                    seen["id"] = got
                return True

        def sleep(sec):
            self.now[0] += sec
        f = ItemFetch.Fetcher(
            osc=MagicMock(), grounded=lambda: True, capture=lambda: ("shot", (960.0, 540.0)), mouse=Mouse(),
            equip_seen=lambda: (seen["seq"], seen["id"]), stopped=lambda: None, log=self.logs.append,
            locate_fn=lambda _i, _p: (960.0, 540.0), sleep=sleep, clock=lambda: self.now[0],
            on_miss=(lambda shot, why: self.shots.append((shot, why))) if on_miss else None)
        f.equip_point = ((960.0, 540.0), (1.0, 1.0))
        return f

    def test_the_defaults_change_nothing(self):
        f = self._fetcher([36, 2])
        self.assertFalse(f.stop_on_other_item)
        self.assertIsNone(f.before_equip_click)
        self.assertEqual(f.other_item_id, 0)
        self.assertTrue(f.equip(2), "今までどおり、違う番号ならもう 1 回押す")
        self.assertEqual(len(self.clicks), 2)

    def test_a_wrong_nonzero_item_stops_with_wrong_item_and_keeps_the_shot(self):
        f = self._fetcher([36, 2])
        f.stop_on_other_item = True
        with self.assertRaises(ItemFetch.Stopped) as caught:
            f.equip(2)
        self.assertEqual(caught.exception.args[0], "wrong_item")
        self.assertEqual(f.other_item_id, 36)
        self.assertEqual(len(self.clicks), 1, "やり直して押さない")
        self.assertEqual(self.shots, [("shot", "違うアイテム")])
        self.assertTrue(any("違うアイテム（36）" in m for m in self.logs), self.logs)

    def test_zero_or_nothing_is_retried_as_before(self):
        for answers in ([0, 2], [None, 2]):
            with self.subTest(answers):
                self.clicks.clear()
                f = self._fetcher(answers)
                f.stop_on_other_item = True
                self.assertTrue(f.equip(2))
                self.assertEqual(len(self.clicks), 2)
                self.assertEqual(f.other_item_id, 0)

    def test_the_target_succeeds_at_once(self):
        f = self._fetcher([2])
        f.stop_on_other_item = True
        self.assertTrue(f.equip(2))
        self.assertEqual(self.shots, [])

    def test_before_equip_click_is_called_before_each_click(self):
        f = self._fetcher([0, 0, 2])
        order = []
        f.before_equip_click = lambda: order.append(("before", len(self.clicks)))
        self.assertTrue(f.equip(2))
        self.assertEqual(order, [("before", 0), ("before", 1), ("before", 2)])

    def test_no_shot_function_still_stops(self):
        f = self._fetcher([36], on_miss=False)
        f.stop_on_other_item = True
        with self.assertRaises(ItemFetch.Stopped):
            f.equip(2)


# ── 文言 ───────────────────────────────────────
class TestWording(unittest.TestCase):
    BANNED = ("手" + "で", "利用" + "者")      # このファイル自身にその語を書かない（test_wording が全テストを走査するため）

    def test_the_new_screen_lines_do_not_use_the_banned_words(self):
        lines = [reason_origin_not_in_shop("X"), reason_same_shop("X", "Y"), reason_conditions("X"),
                 "⚠ 違うアイテム（X）が装備されました → やめます", "X を装備 → 取りに行くのをやめます"]
        for line in lines:
            for word in self.BANNED:
                self.assertNotIn(word, line)

    def test_the_sources_of_this_feature_do_not_use_them_in_new_screen_strings(self):
        src = (Path(ActionExecutor.__file__)).read_text(encoding="utf-8")
        for key in ("は店に無いので取りに行きません", "と同じ店なので取りに行きません",
                    "は自動取得の条件を満たさないので取りに行きません", "が装備されました → やめます",
                    "を装備 → 取りに行くのをやめます"):
            line = next(ln for ln in src.splitlines() if key in ln)
            for word in self.BANNED:
                self.assertNotIn(word, line)


if __name__ == "__main__":
    unittest.main()
