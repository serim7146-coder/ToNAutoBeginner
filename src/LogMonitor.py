import time
from datetime import datetime
import threading
from pathlib import Path
from typing import Optional

import config
import AccessCheck
import ContinueList
import ContinueTable
import SharedState
import WindowOperator
import PlaySound
import ConnectDB
import DebugLog
import ItemCatalog
import ItemUse
import Recorder
import TaskStats
import FogEarlyRead
import ReadJson
import VerifiedTracker
import LogParser
import MatchTNL
import PhoneNotify
import RoundDecision
import RoundSequence
import TerrorIds
import TerrorReplacement
import UtilsWatch
import GroupRound
from ActionExecutor import ActionExecutor
from State import WindowConfig, WindowState


_UNSET = object()       # 「まだ計算していない」を None（対応づけできない）と分ける


def format_terror_ids(ids: list[int]) -> str:
    """ログに出すテラーの名前（ツールの独自の番号 → 名前。名前が無ければ `#番号`）"""
    return ", ".join(TerrorIds.name(tid) for tid in ids)


# 所持アイテムをなくした理由（公開ログ）。Punished などのラウンド開始は「<種類> 開始」
HELD_LOST_PAGE = "ページ取得"
HELD_LOST_RESPAWN = "リスポーン"
HELD_LOST_RUN_DEATH = "Run 死亡"
HELD_LOST_SABOTAGE = "Sabotage マーダー"
HELD_LOST_INSTANCE = "インスタンス移動"
HELD_LOST_REBORN = "猫消費"
HELD_LOST_USED = "使用"
HELD_LOST_DEATH = "死亡"

# 参加していないラウンド（「Not opted in. Not joining this round.」の次のラウンド。依頼者 2026-11-19）と、
# リスポーンでアイテムが外れたときの案内の文言
NOT_JOINED_LINE = "このラウンドには参加していません（リスポーンの後）→ 死亡と同じ扱い"
NOT_JOINED_NOTE = "（参加していないラウンド）"
NOT_JOINED_SKIP_NOTE = "（参加していないラウンド → 自爆しません）"
NO_AFK_LOOP_AFTER_DEATH = "死亡・リスポーンの後なので、AFK 解除ループは回しません"
RESPAWN_ITEM_NOTICE = "リスポーンでアイテムが外れました → 全窓フリーズ（装備で解除）"

# サーバーに確認できず、この窓を始めないときの画面のログ（理由ごとに 1 回）
ACCESS_NOTICES = {
    AccessCheck.UNREACHABLE: "サーバーに確認できないため、この窓は操作しません",
    AccessCheck.NO_UID: "ログインの行が見つからないため、この窓は操作しません",
}


# ═══════════════════════════════════════════════
#  ログ監視ワーカー
#  ログ読み込み・イベント処理・ラウンド判定を担当する。
#  窓操作（自爆・Begin・AFK防止）は ActionExecutor に委譲する。
# ═══════════════════════════════════════════════
class LogMonitor:
    def __init__(self, cfg: WindowConfig, keepOn_set: dict | None, logger, window_idx: int = 0,
                 host_wishes: dict | None = None,
                 host_participants: set | None = None,
                 host_tabs: dict | None = None,
                 on_round_settings_cleared=None,
                 lists: MatchTNL.SharedLists | None = None,
                 on_list_changed=None,
                 on_held_item_changed=None,
                 window_alive=None,
                 on_instance_type=None):
        self.cfg = cfg
        # 続行リスト一式。全窓で共有する1つを持つ（mainGUI が中の dict を差し替える）。
        # 渡されなければ、ほかの引数からこの窓だけのものを作る（監視だけで使うとき・テスト）。
        # 参加者別の希望は、追従OFFのときは空（＝Sabotageは通常判定へ落ちる）。
        # 参加者（host_participants）が None なら希望の持ち主を参加者と待機で区別しない
        self.lists = lists if lists is not None else MatchTNL.SharedLists(
            keepOn_set if keepOn_set is not None else {}, host_wishes,
            host_participants, host_tabs)
        self._tab_key = None        # 対応づけを計算したときの (版, 在室者)
        self._tab_index = _UNSET    # 対応づいたタブ（_UNSET はまだ計算していない）
        # 判定の行に付ける「何を根拠にしたか」。(ラウンドの連番, ラウンド名, テラー番号, 文字)。
        # _list_plan が判定を作った時点のものを持つ（待っている間に主催リストが差し替わっても行が判定と合う）
        self._last_basis: tuple | None = None
        self.logger = logger
        self.window_idx = window_idx
        # インスタンスが変わってラウンド指定を解除したことをGUIへ伝える。
        # 渡さなければ何もしない（監視だけで使うときはこれで足りる）
        self._on_round_settings_cleared = on_round_settings_cleared
        # 入室でインスタンスタイプが分かったことをGUIへ伝える（窓ごとのスレッドから呼ぶ。効かない全自爆・全続行を押せなくするため。
        # GUI 側が画面のスレッドへ渡す）。渡さなければ何もしない
        self._on_instance_type = on_instance_type
        # 生存して続行リスト（ツールの中のもの）から外したことをGUIへ伝える（GN。窓ごとのスレッドから呼ぶ。
        # GUI 側が画面のスレッドで全窓へ反映・保存・件数の更新をする）。渡さなければ何もしない
        self._on_list_changed = on_list_changed
        # 持っているアイテム・インスタンスの種類が変わったことをGUIへ伝える（窓ごとのスレッドから呼ぶ。アイテムで切り替える
        # 窓のドロップダウンの表示を直すため。GUI 側が画面のスレッドへ渡す）。渡さなければ何もしない
        self._on_held_item_changed = on_held_item_changed
        # VRChat の窓がまだあるかを返す関数（引数なし。mainGUI が WindowOperator.window_exists を渡す）。
        # None なら窓を見ない（監視だけで使うとき・テスト）。消えたのを最初に見たとき 1 回だけ、そのラウンドを片づける
        self._window_alive = window_alive
        self._window_gone = False
        self._said_japanese = False         # 「日本語用に変更しました」をこの窓で言ったか（インスタンスに入り直すと下ろす）
        self._window_checked_at = None      # 最後に窓を確かめた time.monotonic()（config.WINDOW_ALIVE_CHECK_SEC ごと）
        # この窓のログが看破できる起動方法か（--enable-sdk-log-levels）。start() で読む
        self.early_read_capable = False
        self.st = WindowState()
        self.st.window_idx = window_idx
        # 手に持ったアイテムの使用の判定（ItemUse）。持っているかを書き換えるのはこの LogMonitor だけ
        self.st.item_use = ItemUse.UseTracker(window_idx)
        self.sequence = RoundSequence.RoundSequence()
        self._running = False
        # 「このラウンドで 1 回だけ」の確認と印を、ログのスレッドと待ってから送るスレッドで重ねないための鍵
        self._once_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._access_notices: set = set()       # 画面に出した「動かせない理由」（理由ごとに 1 回）
        self._thread: Optional[threading.Thread] = None
        # 定期の Verified を見分ける（窓ごと。起動時の遡りで位相を取り戻す）
        self._verified = VerifiedTracker.VerifiedTracker()
        # 定期として無視した Verified（ログの時刻, 覚える前の定期の時刻）。すぐラウンドが始まったら
        # 本物の Begin だったので、覚えた位相を元に戻す
        self._ignored_verified = None
        self._action = ActionExecutor(
            cfg=cfg,
            st=self.st,
            is_running=lambda: self._running,
            log=self._log,
            auto_begin_active=self._auto_begin_active,
        )

    # ── 続行リスト一式（self.lists）の窓口。読むたびにその時点の完全なものが返る ──
    @property
    def keepOn_set(self) -> dict:
        return self.lists.keep_on

    @keepOn_set.setter
    def keepOn_set(self, value: dict):
        self.lists.keep_on = value

    @property
    def host_wishes(self) -> dict:
        return self.lists.wishes

    @host_wishes.setter
    def host_wishes(self, value: dict):
        self.lists.wishes = value

    @property
    def host_participants(self):
        return self.lists.participants

    @host_participants.setter
    def host_participants(self, value):
        self.lists.participants = value

    @property
    def host_tabs(self) -> dict:
        return self.lists.tabs

    @host_tabs.setter
    def host_tabs(self, value: dict):
        self.lists.tabs = value

    @property
    def host_self(self):
        return self.lists.host_self

    @host_self.setter
    def host_self(self, value):
        self.lists.host_self = value

    def _on_continue_freeze(self, started: bool):
        """この窓の続行フリーズを張った（続行ラウンドの始まり）・外した（終わり）。
        始まりは窓の位置を覚えるだけ（すぐ終わる）。終わりは窓を戻す（待つので別スレッド）。
        「フリーズと窓位置はラウンド終了まで」が ON の窓では、終わりでは戻さず RoundOver から戻す（依頼者 2026-11-18）"""
        if started:
            self.st.continue_freeze_round = self.st.round_seq
            self._action.remember_continue_window()
        elif self._running:
            self._start_daemon(self._action.after_continue_round)

    def _auto_begin_active(self) -> bool:
        """ツールが Begin を押している窓か（自動 Begin が ON で private）。

        RoundOver のアイテムロスト通知の切り分けと、速度検知の音声の出し分けが
        同じ判定を使う。1か所に置き、ActionExecutor には関数として渡す
        """
        return bool(self.cfg.auto_begin
                    and self.st.instance_type in config.PRIVATE_LIKE_INSTANCES)

    def _skip_begin_after_continue(self) -> bool:
        """このラウンドの後、自動 Begin を押さないか（依頼者 2026-11-18）。

        対象は普通の続行（ほかの窓を止める続行＝continue_freeze_round）と全続行
        （all_continue_round。ラウンド指定・グループ判定・Run 全続行の 4 経路すべて）。
        DTM/Waldo 続行は対象外（ほかの窓を止めない続行で、よく起きるため）。
        完全放置モードの窓では止めない（人が見ていない前提なので、そこで進まなくなる）。
        ツールが Begin を押さない窓（自動Begin OFF・private 相当でない窓。焼き芋・干し芋・
        public など）では印を立てない（依頼者 2026-11-19。押さないのに案内のログだけ出ていた）。
        RoundOver の頭で 1 回だけ見る（全続行の印はそのすぐ下で消えるため）"""
        st = self.st
        if not self._auto_begin_active() or self._hands_free():
            return False
        if not SharedState.get_no_begin_after_continue():
            return False
        return st.continue_freeze_round == st.round_seq or st.all_continue_round

    def _begin_skipped(self) -> bool:
        """このラウンドの Begin を押さないと決めてあるか"""
        return self.st.begin_skipped_seq == self.st.round_seq

    def _item_begin_mode_active(self) -> bool:
        """アイテム取得→Begin モードが、この窓で効いているか。

        自動 Begin が機能していない窓では効かせない（モードが ON でも通常モードと
        同じ動き）。LogMonitor の中でモードを見るところは全部これを使う
        """
        return SharedState.get_item_begin_mode() and self._auto_begin_active()

    def start(self):
        self.st.run_id = SharedState.current_run()      # この回の窓（止めた後に張るフリーズは数えない）
        self.st.continue_hook = self._on_continue_freeze
        self._running = True
        self._action.refresh_hold_blocks()  # 前回の停止で立った合図を下ろす
        self._stop_event.clear()
        self.early_read_capable = bool(
            self.cfg.log_path
            and FogEarlyRead.launched_for_early_read(self.cfg.log_path))
        # 速度受信は監視中ずっと生かす（プローブごとに開き直すと取りこぼす）
        self._action.start_velocity_receiver()
        ItemUse.register(self.cfg.hwnd, self.st.item_use)
        self._thread = self._start_daemon(self._run)

    def stop(self):
        # 借りた前面は返さない（止めた瞬間に前面が飛ぶと驚くため）。札は捨てる
        SharedState.discard_front_loan(self.st)
        # 押しっぱなしのまま残さない（使っていた2つを離す）
        if self._action.chase_stop():
            self._log("チェイス停止（監視の停止）")
        self._action.move_keys_release_all()     # 移動のキーも離す（画面のログは出さない。debug.log だけ）
        self._running = False
        self._action.wake_skip_hold()       # 自爆の長押し
        self._action.refresh_hold_blocks()  # ジャンプ・移動の長押し
        self._stop_event.set()
        self._action.stop_velocity_receiver()
        ItemUse.unregister(self.cfg.hwnd, self.st.item_use)
        self.st.item_use.reset("監視の停止")
        self._flush_item_use_log()

    def on_chase_key(self, direction: str, key_label: str):
        """チェイスのキー（この窓が前面のときに押された）。private のラウンド中だけ"""
        if not self._action.can_operate():
            self._log("チェイスはプライベートのインスタンスだけで使えます")
            return
        if not self.st.in_round:
            self._log("チェイスはラウンド中だけ使えます")
            return
        name = "時計回り" if direction == "cw" else "反時計回り"
        result = self._action.chase_key(direction)
        if result == "denied":          # 見た直後にインスタンスが変わった
            self._log("チェイスはプライベートのインスタンスだけで使えます")
        elif result == "start":
            self._log(f"チェイス開始（{name}・{key_label}）")
        elif result == "stop":
            self._log(f"チェイス停止（{key_label}）")
        else:
            self._log(f"チェイスの向きを{name}に切り替え")

    def on_move_key(self, direction: str, down: bool):
        """移動のキー（前進・左・右）を押した・離した。インスタンスの種類もラウンドも問わない。
        画面のログには出さない（送れないときの ⚠ と、debug.log への記録は ActionExecutor）"""
        if down:
            self._action.move_key_down(direction)
        else:
            self._action.move_key_up(direction)

    def on_jump_key(self):
        """ジャンプのキーを 1 回押した"""
        self._action.jump()

    def cancel_suicide(self):
        """自爆キャンセルのキー。ActionExecutor.cancel_suicide() の結果を返す"""
        return self._action.cancel_suicide()

    def _log(self, msg: str):
        self.logger(f"[窓{self.window_idx}] {msg}")

    def _debug_event(self, event):
        """debug.log へ: 読んだイベントを1行。[NetworkProcessing] の名前は書かない
        （NG のインスタンスで看破の材料が漏れないように。呼ぶ側で外している）。
        入退室の名前・URL も書かない（必要な情報だけ）"""
        if event.kind == LogParser.EVENT_VERIFIED:
            return          # 受理か無視かが決まってから1行（_debug_verified）
        if event.kind in (LogParser.EVENT_PICKUP, LogParser.EVENT_DROP):
            return          # 持った・離したは ItemUse が溜め、_flush_item_use_log がまとめて書く
        parts = []
        if event.round_type:
            parts.append(f"種類={event.round_type}")
        if event.map_id:
            parts.append(f"マップ={event.map_id}")
        if event.terror_ids:
            # 独自の番号（ログの番号そのままではない）
            parts.append(f"テラー={TerrorIds.from_log(event.terror_ids, event.round_type, self.st.round_type)}")
        if event.kind == LogParser.EVENT_ITEM_EQUIP:
            parts.append(f"アイテム={event.item_id}")
        if event.kind == LogParser.EVENT_PAGE_COLLECTED:
            parts.append(f"ページ={event.page}")
        if event.kind == LogParser.EVENT_JOINING:
            parts.append(f"公開範囲={LogParser.instance_access(event.suffix)}")
        if event.kind == LogParser.EVENT_REPLACEMENT:
            parts.append(f"合図={event.flag}")
        if event.kind in (LogParser.EVENT_ENRAGE, LogParser.EVENT_STUNNED):
            parts.append(f"名前={event.player_name}")       # 通常のログに出る行（公開の情報）
        self._debug(f"[事象] {event.kind}" + (" " + " ".join(parts) if parts else ""))

    def _debug_verified(self, result: str):
        """debug.log へ: `Verified` の行を読んだ記録に、判定の結果を付ける"""
        self._debug(f"[事象] verified → {result}")

    def _debug(self, msg: str):
        """デバッグログへ（公開ログ＝logger には出さない）"""
        DebugLog.write(f"[窓{self.window_idx}] {msg}")

    def _flush_item_use_log(self):
        """ItemUse が溜めた持った・離した・持っていないの行を debug.log へ（フックの中では書かないため、ここでまとめて）"""
        try:
            for line in self.st.item_use.take_debug_lines():
                self._debug(f"[アイテム] {line}")
        except Exception:
            DebugLog.exception("LogMonitor._flush_item_use_log")

    def _check_item_used(self):
        """手に持っている間に利用者のクリックがあったら、消費系のアイテムを装備していればアイテムロストにする。
        クリックの印は 1 回分（ItemUse.take_use）。装備が消費系でないときのクリックは捨てる"""
        try:
            held_name = self.st.item_use.take_use()
            if held_name is None:
                return
            item_id = self.st.held_item_id
            if item_id not in config.CONSUMABLE_ITEM_IDS:
                return
            label = ItemCatalog.label(item_id, config.ITEMS)
            self._debug(f"[アイテム] 消費系を手に持って使用 → アイテムロスト: {label}（手に持っていた物: {held_name}）")
            self._mark_item_lost(f"{label} を{HELD_LOST_USED}: アイテムロスト")
            self._lose_held_item(HELD_LOST_USED)
        except Exception:
            DebugLog.exception("LogMonitor._check_item_used")

    @staticmethod
    def _parse_instance_type(suffix: str) -> str:
        suffix = suffix or ""
        if f"group({config.HOSHIIMO_GROUP_ID})" in suffix:
            return config.INSTANCE_HOSHIIMO
        if f"group({config.YAKIIMO_GROUP_ID})" in suffix:
            return config.INSTANCE_YAKIIMO
        # 一般の ~group( より前に置くこと。後ろだと「その他のグループ」に吸われる
        if f"group({config.EMERALD_CITY_GROUP_ID})" in suffix:
            return config.INSTANCE_EMERALD_CITY
        if f"group({config.SEER_GROUP_ID})" in suffix:
            # Seer's Apostle（FD）: メンバーのみなら private と同じ。グループ+・公開・分からないは全面禁止
            if LogParser.instance_access(suffix) == LogParser.ACCESS_GROUP_MEMBERS:
                return config.INSTANCE_SEER
            return config.INSTANCE_OTHER_GROUP
        if f"group({config.ACHIEVEMENT_GROUP_ID})" in suffix:
            # 実績・アイテム集会（GT）: Group+・グループオンリーだけ、判定・音声・統計＋自動自爆。公開・分からないは全面禁止
            if LogParser.instance_access(suffix) in (LogParser.ACCESS_GROUP_PLUS, LogParser.ACCESS_GROUP_MEMBERS):
                return config.INSTANCE_ACHIEVEMENT
            return config.INSTANCE_OTHER_GROUP
        if "~group(" in suffix:
            return config.INSTANCE_OTHER_GROUP
        if any(marker in suffix for marker in ("~private", "~friends", "~hidden", "~canRequestInvite")):
            return config.INSTANCE_PRIVATE
        return config.INSTANCE_PUBLIC

    @staticmethod
    def _instance_label(instance_type: str, suffix: str = "") -> str:
        """画面・debug.log のインスタンスの種類。Seer's Apostle は扱いも添える（FD）"""
        if instance_type == config.INSTANCE_SEER:
            return f"{instance_type}（グループオンリー → private と同じに扱う）"
        if instance_type == config.INSTANCE_ACHIEVEMENT:
            return f"{instance_type}（Group+／グループオンリー → 自動自爆だけ）"
        if f"group({config.SEER_GROUP_ID})" in (suffix or ""):
            return (f"{instance_type}（Seer's Apostle・グループオンリーでない → マクロ・霧の看破はしない）")
        return instance_type

    @staticmethod
    def _same_player_name(a: str, b: str) -> bool:
        return bool(a and b and a.strip() == b.strip())

    def _start_daemon(self, target, *args) -> threading.Thread:
        name = getattr(target, "__name__", type(target).__name__)      # partial には __name__ が無い
        if name == "_run":
            name = "LogMonitor._run"        # ほかのクラスにも _run がある
        thread = TaskStats.thread(name, target, *args, daemon=True)     # FI: CPU を仕事の名前ごとに数える
        thread.start()
        return thread

    def _focus_for_freeze(self, label: str):
        """フリーズを張る窓を前面化する。どの窓を操作すればよいか分かるように。

        速度検知フリーズ（ActionExecutor._focus_for_speed_freeze）と同じ扱い。
        付随機能なので、取れなくてもアナウンス・フリーズ・録画は続ける。
        label はログに出す名前（`続行ラウンド` / `ラウンド突入フリーズ`）。

        呼び出し側は自分がフリーズを張る**前**に呼ぶこと。後だと自分の分を
        数えてしまい、常に前面化しなくなる。

        死んだ後（ラウンド中のリスポーンを含む）に続行と分かったときは前面に出さない。
        霧などで判明が死亡より後になると、ほかの窓で操作している入力を奪っていた
        （依頼者 2026-11-19）。
        """
        if self._hands_free():
            # 人が見ていないので意味が無く、ほかの窓のカーソル方式 Begin の
            # 邪魔になる。アナウンスと録画と同じ扱い
            return
        if label == "続行ラウンド":
            if self.st.died_this_round:
                self._log("死亡の後に続行と分かったので、この窓を前面に出しません")
                return
            # 続行ラウンドは何よりも優先して前面化する（依頼者）。止めるのは、ほかの窓が続行ラウンドを
            # やっているときだけ（装備待ち・速度検知・突入のフリーズでは止めない。ほかの窓のアイテム取得は
            # 続行のフリーズを見て手を引く）。数える前に呼ぶので自分の分は入っていない
            if SharedState.get_continue_round_count() > 0:
                self._log("ほかの窓が続行ラウンド中なので前面に出しません")
                return
        elif not SharedState.nothing_frozen():
            # フリーズを張った窓を操作している最中に前面を奪わない。種別は
            # 問わない（依頼者の指摘。続行フリーズだけ見ると 8 Pages の最中に奪う）。
            # 自分が張っているときも、自分の分で False になる
            self._log("ほかの窓がフリーズ中なので前面に出しません")
            return
        self._start_daemon(self._focus_this_window_for, label)

    def _focus_this_window_for(self, label: str):
        with SharedState._GLOBAL_ACTION_LOCK:
            if not self._running:       # 鍵を待っている間に止まることがある
                return
            ok, loan = WindowOperator.borrow_front(self.cfg.hwnd)
            if ok:
                SharedState.keep_front_loan(self.st, loan)    # フリーズが解けたら返す
                self._log(f"この窓を前面に出しました（{label}）")
            else:
                self._log(f"⚠ 前面に出せませんでした（{label}は継続）")

    def _release_continue_freeze_after_delay(self, round_seq: int, reborn_seq=None, label: str = "死亡"):
        """死亡またはラウンド終了から一定時間後に、続行ラウンドのフリーズを解除する。

        label は何から数えたか（"死亡"・"リスポーン"・"ラウンド終了"。ログの文言だけに使う）。
        設定「フリーズと窓位置はラウンド終了まで」が ON の窓（続行フリーズを張っている窓）は、
        死亡からは予約せず、RoundOver から数える（依頼者 2026-11-19）。OFF の窓と、
        フリーズを張らない続行（DTM/Waldo）は、今までどおり死亡から数える。

        猶予を置くのは、解除前に利用者が操作する余地を残すため。
        テラーが分からないまま終わった霧ラウンドは猶予を短くする
        （続行ラウンドほど利用者が操作する用事がないため）。
        待機中に次のラウンドが始まったら（round_seqが変わったら）何もしない。
        reborn_seq は死亡からの予約だけが渡す。待機中に猫で復活していたら（番号が変わったら）
        その死亡は取り消されているので何もしない（RoundOver からの予約は渡さない）。
        """
        st = self.st
        # 眠っている間にテラーが判明する可能性があるので、待つ長さは先に決める
        delay = (config.FOG_FREEZE_RELEASE_DELAY_SEC if st.fog
                 else config.CONTINUE_FREEZE_RELEASE_DELAY_SEC)
        time.sleep(delay)
        if not self._running or st.round_seq != round_seq:
            return
        if reborn_seq is not None and st.reborn_seq != reborn_seq:
            self._debug("復活したので、死亡によるフリーズ解除はしません")
            return
        if st.is_continue_round:
            st.is_continue_round = False
            st.open_special_continue = False
            SharedState.continue_round_end(st)
            self._log(f"続行ラウンド終了 → ほかの窓のフリーズ解除（{label}から{delay}秒）")

    def _start_speed_probe(self):
        """次のラウンドの種別を速度で見始める（Verified Round End から）。

        Verified Round End はラウンドごとに1回で、誰が Begin を押しても出る。
        止めるのはラウンド突入（do_speed_detect 側）。横移動は本物の
        Verified で別に始まるので、必ずこの検知の最中に入る。
        速度を受け取れるのは OSC の窓だけ（受信が無ければ即座に抜ける）。
        """
        st = self.st
        if st.speed_probe_done or not SharedState.get_speed_detect():
            return
        if self._hands_free():
            return          # 完全放置モードの窓では速度検知を動かさない（ログも出さない）
        st.speed_probe_done = True
        if self._action.speed_receiving:        # 受け取れていない窓では言わない（DN）
            self._log("速度検知 開始")
        self._start_daemon(self._action.do_speed_detect)

    # ラウンド突入の音声の種類（PlaySound の声ごとの音量。EO）
    ROUND_ENTRY_VOICE_KINDS = {"Fog": "fog", "Unbound": "unbound", "Midnight": "midnight",
                               "Alternate": "alternate", "Ghost": "ghost",
                               "Sabotage murder": "murder", "Sabotage star": "sabotage", "Cracked": "cracked",
                               "Double Trouble": "double_trouble",
                               "8 Pages": "8pages", "Punished": "punish"}

    # 速度検知でも鳴る 2 つ。名前 → その種別の速度検知フリーズのチェック
    SPEED_FREEZE_FLAGS = {"8 Pages": "freeze_8pages", "Punished": "freeze_punish"}

    def _round_entry_voice(self, round_type: str) -> str:
        """ラウンド突入でフリーズを選んだラウンドに入ったときの音声。対象外なら空文字。

        8 Pages・Punished は速度検知でも鳴る（ラウンド開始より前）。速度検知が働いていて、
        その種別の速度検知フリーズのチェックが ON の窓では、ここでは鳴らさない
        （二重にしない。依頼者 2026-11-17）"""
        flag = self.SPEED_FREEZE_FLAGS.get(round_type)
        if flag and SharedState.get_speed_detect() and getattr(self.cfg, flag):
            return ""
        return {"Fog": self.cfg.voice_fog,
                "Unbound": self.cfg.voice_unbound,
                "Midnight": self.cfg.voice_midnight,
                "Alternate": self.cfg.voice_alternate,
                "Ghost": self.cfg.voice_ghost,
                "Sabotage murder": self.cfg.voice_murder,
                "Sabotage star": self.cfg.voice_sabotage,
                "Cracked": self.cfg.voice_cracked,
                "Double Trouble": self.cfg.voice_double_trouble,
                "8 Pages": self.cfg.voice_8pages,
                "Punished": self.cfg.voice_punish}.get(round_type, "")

    def _round_freeze_name(self) -> str:
        """ラウンド突入フリーズの名前。Sabotage は Sus player の行で murder／star に分ける（EZ。行はラウンド開始より
        前に来る）。ほかはログのラウンド名"""
        st = self.st
        if st.round_type == "Sabotage":
            return "Sabotage murder" if st.sabotage_murder_this_round else "Sabotage star"
        return st.round_type

    def _not_joined(self) -> bool:
        """今のラウンドは参加していないラウンド（直前に「Not opted in」を読んだ）か。round_seq が進めば外れる"""
        return self.st.not_joined_seq == self.st.round_seq

    def _enter_round_freeze(self, name: str):
        """選んだラウンドに入ったら全窓を止める（張っていなければ）。テラー判明は待たない。自窓の自爆は止めない。
        放置モード中は Fog に揃えて張らない"""
        st = self.st
        if (name not in self.cfg.freeze_rounds or self._hands_free()
                or st.round_freeze_held or self._not_joined()):     # 参加していないラウンドは止めない（依頼者 2026-11-19）
            return
        self._focus_for_freeze("ラウンド突入フリーズ")   # 数える前に見る
        SharedState.round_freeze_start(st)
        Recorder.on_round_freeze_start(self.window_idx)     # 録画は別スイッチ（RoundOver+tail で止まる）
        self._log(f"⏸ {name} 突入 → 全窓フリーズ"
                  f"（死亡・生存{config.FOG_FREEZE_RELEASE_DELAY_SEC}秒後に解除）")
        # 音声は選べるラウンドのもの。8 Pages / Punished は速度検知でも鳴るので、二重にならないよう
        # _round_entry_voice が止める（速度検知が働き、その種別のチェックが ON の窓では鳴らさない）
        voice = self._round_entry_voice(name)
        if voice:
            PlaySound.play_sound(voice, kind=self.ROUND_ENTRY_VOICE_KINDS[name])

    def _undo_ignored_verified(self):
        """ラウンド開始: 定期として無視した Verified の後 VERIFIED_ROUND_START_WAIT_SEC 以内なら、それは
        本物の Begin だった。定期として覚えた分を取り消す"""
        ignored, self._ignored_verified = self._ignored_verified, None
        if ignored is None or not self.st.log_now:
            return
        at, phase_before = ignored
        if 0 <= self.st.log_now - at <= config.VERIFIED_ROUND_START_WAIT_SEC:
            kept = phase_before == at           # 予定と重なった1回（定期も出ていた。EP）
            self._verified.last_periodic = phase_before
            self._debug(f"[状態] 無視した Verified の {self.st.log_now - at:.1f}秒後にラウンド開始"
                        f" → 本物の Begin でした。"
                        + ("予定と重なった1回なので定期のタイミングはそのまま" if kept else "定期のタイミングを戻します"))

    def _check_pending_verified(self):
        """採用したVerifiedにラウンド開始が続かなければ、定期シグナルだった。

        位相を掴む唯一の手段。定期と分かった時刻を覚えて、次からは無視できる
        ようにする（横移動はもう終わっているので、ここでは止めない）。
        受理と取り違えていたので、Begin は通っていない。begin_done を戻し、
        ツールが Begin を押す窓なら押し直す（戻さないと誰も押さずに止まる）
        """
        st = self.st
        if not st.pending_verified_time:
            return
        wait = config.VERIFIED_ROUND_START_WAIT_SEC
        log_over = bool(st.log_now) and st.log_now - st.pending_verified_time > wait
        # ログの時刻は、その窓のログに次の行が来ないと進まない（定期を受理と取り違えた窓は、次の行が来る
        # まで最長 300 秒 Begin を押し直さなかった）。受理した時点の壁時計（begin_accepted_at。pending を
        # 立てるのと同じ所で立つ）でも測る。ここに来る前に、その回に読めた行は処理済み（_run の順）なので、
        # 読み取りが遅れているだけで定期と決めることはない
        wall_over = bool(st.begin_accepted_at) and time.time() - st.begin_accepted_at > wait
        if not (log_over or wall_over):
            return
        if not log_over:
            self._debug(f"[状態] ログの時刻は進んでいませんが、受理から {wait:.0f} 秒たちました（壁時計）")
        self._verified.on_begin_not_followed(st.pending_verified_time)   # 保険
        st.pending_verified_time = 0.0
        self._log("直前の Verified は定期シグナルでした（ラウンド開始が来ない）")
        if not self._running or st.in_round or not st.begin_done:
            return
        st.begin_done = False
        st.begin_accepted_at = 0.0
        self._log("Begin が通っていませんでした（定期の Verified でした）→ 押し直します")
        if self._auto_begin_active():
            self._start_daemon(self._action.do_begin_again, st.round_seq)

    def _release_round_freeze_after_delay(self, round_seq: int, reborn_seq=None, label: str = "死亡"):
        """死亡・生存から一定時間後にラウンド突入フリーズを解除する。

        猶予は霧ラウンドと同じ。待機中に次のラウンドが始まっていたら何もしない
        （ROUND_START 側で解除済み）。待機中に猫で復活していたら（reborn_seq が変わったら）
        その死亡は取り消されているので何もしない（死亡からの予約だけが reborn_seq を渡す）。
        label は何から数えたか（"死亡" か "生存"）。生存で解除しないと、窓が生き残る
        ラウンド（8 Pages など）では次のラウンドまでフリーズが残り、RoundOver の
        アイテムロストの前面化＋音声が出なかった。
        """
        time.sleep(config.FOG_FREEZE_RELEASE_DELAY_SEC)
        st = self.st
        if not self._running or st.round_seq != round_seq:
            return
        if reborn_seq is not None and st.reborn_seq != reborn_seq:
            self._debug("復活したので、死亡によるフリーズ解除はしません")
            return
        if st.round_freeze_held:
            SharedState.round_freeze_end(st)
            self._log(f"ラウンド突入フリーズ解除（{label}から"
                      f"{config.FOG_FREEZE_RELEASE_DELAY_SEC}秒）")

    def _release_speed_freeze_after_delay(self, round_seq: int):
        """8 Pages でスキャナーを取れたあと、猶予を置いてフリーズを解除する。

        待つ長さはアイテムロストの装備解除と同じ定数（依頼者の「同様にして」）。
        片方を変えれば両方変わるので、別の定数は作らない。
        待っている間に次のラウンドが始まっていたら何もしない
        （ROUND_START の無条件解除が済ませている）
        """
        time.sleep(config.EQUIP_RELEASE_DELAY_SEC)
        if not self._running or self.st.round_seq != round_seq:
            return
        SharedState.speed_freeze_end(self.st)
        self._log("✅ アイテム取得 → 速度検知フリーズ解除"
                  f"（{config.EQUIP_RELEASE_DELAY_SEC}秒後）")

    def _release_equip_freeze_after_equip(self):
        """Begin を押さない窓で装備した: 猶予の後に装備待ちフリーズを外す（もう外れていれば何もしない）"""
        time.sleep(config.EQUIP_RELEASE_DELAY_SEC)
        if not self.st.equip_freeze_held:
            return
        SharedState.equip_freeze_end(self.st)
        self._log("✅ アイテム装備 → フリーズ解除")

    def _release_equip_wait_after_delay(self, round_seq=None):
        """round_seq を渡すと、待つ間に番号が変わった（インスタンスを抜けた・窓が消えた。_abandon_round が
        もう解いている）ら何もしない（ほかの窓が張った分にも触らない・何も出さない）"""
        time.sleep(config.EQUIP_RELEASE_DELAY_SEC)
        if not self._running:
            return
        if round_seq is not None and self.st.round_seq != round_seq:
            return
        SharedState.equip_freeze_end(self.st)
        if SharedState.get_equip_freeze_count() == 0:
            self._log("✅ 全窓フリーズ解除")
        else:
            self._log("✅ この窓の装備待ち解除（ほかの窓の装備待ちが残っています）")

    @staticmethod
    def _iter_log_lines_reversed(path, chunk_size: int, end: Optional[int] = None):
        """末尾（end を渡せばその位置）から先頭へ向かって1行ずつ返す"""
        if chunk_size <= 0:
            chunk_size = 256 * 1024

        with open(path, "rb") as f:
            pos = f.seek(0, 2)
            if end is not None:
                pos = min(pos, max(0, end))
            pending = b""
            while pos > 0:
                read_size = min(chunk_size, pos)
                pos -= read_size
                f.seek(pos)
                data = f.read(read_size) + pending
                lines = data.splitlines()

                if pos > 0:
                    if lines:
                        pending = lines[0]
                        lines = lines[1:]
                    else:
                        pending = data
                        lines = []
                else:
                    pending = b""

                for raw_line in reversed(lines):
                    yield raw_line.decode("utf-8", errors="replace")

            if pending:
                yield pending.decode("utf-8", errors="replace")

    @classmethod
    def detect_instance_type_from_log(cls, log_path) -> Optional[str]:
        """ログ末尾からインスタンスタイプを検出する（GUIのログ選択時用）。
        最初に見つかったJoining行（＝最新の入室）で打ち切るため軽量。
        見つからなければNone。"""
        try:
            path = Path(log_path)
            if not path.exists():
                return None
            lines = cls._iter_log_lines_reversed(path, config.LOG_START_SCAN_CHUNK_BYTES)
            for line in lines:
                if LogParser.JOINING_MARK not in line:
                    continue            # 前絞り（parse() は重い）
                event = LogParser.parse(line)
                if event and event.kind == LogParser.EVENT_JOINING:
                    return cls._parse_instance_type(event.suffix)
        except Exception:
            DebugLog.exception("LogMonitor.detect_instance_type_from_log")
            return None
        return None

    # 監視開始の遡りで探す行（ログイン・入室・入ってきた人・出ていった人・
    # ラウンド開始・生存・所持アイテムを取り戻すための行）
    _START_SCAN_MARKS = (LogParser.USER_AUTH_MARK, LogParser.POST_LOGIN_MARK,
                         LogParser.JOINING_MARK,
                         LogParser.PLAYER_JOINED_MARK, LogParser.PLAYER_LEFT_MARK,
                         LogParser.ROUND_START_MARK, LogParser.LIVED_MARK,
                         LogParser.VERIFIED_MARK, LogParser.ROUND_OVER_MARK,
                         LogParser.ITEM_EQUIP_MARK, LogParser.PAGE_COLLECTED_MARK,
                         LogParser.RESPAWN_MARK, LogParser.YOU_DIED_MARK,
                         LogParser.REBORN_MARK, LogParser.SUS_PLAYER_MARK,
                         LogParser.NOT_OPTED_IN_MARK)       # 参加していないラウンドの印（OPTED_IN_MARK は要らない）
    # 所持アイテムを取り戻すために、入室後の分を古い順に流す行
    _HELD_ITEM_REPLAY_KINDS = (LogParser.EVENT_ITEM_EQUIP, LogParser.EVENT_ROUND_START,
                               LogParser.EVENT_ROUND_OVER, LogParser.EVENT_PAGE_COLLECTED,
                               LogParser.EVENT_RESPAWN, LogParser.EVENT_YOU_DIED,
                               LogParser.EVENT_REBORN, LogParser.EVENT_SUS_PLAYER,
                               LogParser.EVENT_NOT_OPTED_IN)
    # 定期の Verified の位相を取り戻すために集める行
    _VERIFIED_LEARN_KINDS = (LogParser.EVENT_VERIFIED, LogParser.EVENT_ROUND_START,
                             LogParser.EVENT_ROUND_OVER, LogParser.EVENT_VERIFIED_END)

    def _detect_instance_from_log(self, end: Optional[int] = None):
        """監視開始の遡り。end は監視を始める位置（それより後の行は監視が読む）"""
        problem = ItemCatalog.take_load_problem()
        if problem:
            self._debug(problem)
        if not self.cfg.log_path or not self.cfg.log_path.exists():
            return
        try:
            # ログインの行はログの先頭にある。末尾から遡って探すと全部読むことになる（26 MB・27 万行で
            # 0.8 秒。6 窓同時だと起動時にその分の CPU）。先頭を読めば 1 ms。遡りの途中でもっと後の
            # ログインの行（入り直し）が見つかれば、そちらで上書きする（遡りで最初に見えた 1 行だけ）
            found_user     = self._user_from_log_head()
            auth_scanned   = False      # 遡りでログインの行を 1 つ見た（これより古いログインの行は使わない）
            found_instance = False
            past_learn     = False      # 定期の Verified の位相に使う範囲（VERIFIED_LEARN_BACK_SEC）より前まで遡った
            # 最後の Joining より後の、所持アイテムに関わる行（新しい順に溜まる）
            item_events = []
            # 最後の Joining より後の入退室。逆向きに読むので新しい順に溜まる
            player_events = []
            # 最後の Joining より後（今のインスタンス）の生存と特殊ラウンド（3クラ）
            lived = 0
            round_types = []
            # 今進んでいるラウンド（最後のラウンド開始の行のあとに RoundOver が無い）の開始の時刻と、
            # その行より新しい入退室の数（人数を開始の時点に戻すため。DB に送る人数と時刻だけに使う）
            round_checked = False
            running_round = None
            # 参加していないラウンド（依頼者 2026-11-19）。pending_not_opted: ラウンド開始・RoundOver より新しい
            # 「Not opted in」がある（次の開始が参加していないラウンド）。running_not_joined: 進行中のラウンドの
            # 開始の行のすぐ前（境界の行より新しい側）に「Not opted in」がある
            pending_not_opted = False
            pending_done = False
            running_not_joined = False
            running_done = True
            # 定期の Verified の位相用（新しい順に溜まる。入室をまたいでよい）
            verified_events = []
            newest = None
            lines = self._iter_log_lines_reversed(
                self.cfg.log_path,
                config.LOG_START_SCAN_CHUNK_BYTES,
                end,
            )
            for line in lines:
                if not any(mark in line for mark in self._START_SCAN_MARKS):
                    continue            # 前絞り（parse() は重い）
                event = LogParser.parse(line)
                if not event:
                    continue

                at = LogParser.log_time(line)
                if at is not None:
                    newest = at if newest is None else newest
                    past_learn = newest - at > config.VERIFIED_LEARN_BACK_SEC
                    if event.kind in self._VERIFIED_LEARN_KINDS and not past_learn:
                        verified_events.append((at, event.kind))

                if not found_instance and event.kind in (
                        LogParser.EVENT_PLAYER_JOINED,
                        LogParser.EVENT_PLAYER_LEFT):
                    player_events.append(event)
                if not found_instance and event.kind == LogParser.EVENT_LIVED:
                    lived += 1
                if not found_instance and event.kind in self._HELD_ITEM_REPLAY_KINDS:
                    item_events.append(event)
                if not found_instance and event.kind == LogParser.EVENT_ROUND_START:
                    round_types.append(event.round_type)    # 1ラウンド1回
                if not found_instance:
                    if not pending_done:
                        if event.kind == LogParser.EVENT_NOT_OPTED_IN:
                            pending_not_opted = pending_done = True
                        elif event.kind in (LogParser.EVENT_ROUND_START, LogParser.EVENT_ROUND_OVER):
                            pending_done = True
                    if not running_done:
                        # 進行中のラウンドの開始の行より古い側（今の行が、その開始の行の 1 つ前の行から遡る）
                        if event.kind == LogParser.EVENT_NOT_OPTED_IN:
                            running_not_joined = running_done = True
                        elif event.kind in (LogParser.EVENT_ROUND_OVER, LogParser.EVENT_VERIFIED_END,
                                            LogParser.EVENT_VERIFIED, LogParser.EVENT_ROUND_START,
                                            LogParser.EVENT_JOINING):
                            running_done = True
                if not found_instance and not round_checked and event.kind in (
                        LogParser.EVENT_ROUND_START, LogParser.EVENT_ROUND_OVER):
                    # 新しい順の最初の 1 つ。開始なら進行中、終わりならラウンドの間
                    round_checked = True
                    if event.kind == LogParser.EVENT_ROUND_START:
                        running_round = (at, len(player_events), event.map_id)
                        running_done = False

                if event.kind == LogParser.EVENT_USER_AUTH and not auth_scanned:
                    # 遡りで最初に見えたログインの行だけを使う（それが最新。先頭から読んだものと違えば入り直している）。
                    # より古いログインの行（先頭の行に当たるなど）で、新しい方を上書きしない
                    auth_scanned = True
                    if not found_user or event.user_id != self.st.local_user_id:
                        self._apply_user_auth(event)
                        found_user = True

                if not found_instance and event.kind == LogParser.EVENT_JOINING:
                    found_instance = True
                    self.st.instance_id = event.instance
                    self.st.instance_type = self._parse_instance_type(event.suffix)
                    self._action.refresh_hold_blocks()
                    self.st.instance_access = LogParser.instance_access(event.suffix)
                    self._log(f"インスタンスタイプ検出: {self._instance_label(self.st.instance_type, event.suffix)}")
                    if event.world:
                        self.st.in_ton_world = event.world == config.TON_WORLD_ID
                        self._action.refresh_hold_blocks()
                        if not self.st.in_ton_world:
                            self._log("ToN 以外のワールドにいます → この窓は操作しません")
                    # マクロを途中で始めても人数が分かるように。積み上げないと
                    # 空＝ソロ扱いになり、他人の周回を自分の tnl で裁く
                    self._restore_players(reversed(player_events))
                    self._restore_three_wins(lived, list(reversed(round_types)))
                    self.sequence.mark_moons_seen(round_types)      # すでに出た moon は 2 回目から自爆の対象

                if found_user and found_instance and past_learn:
                    break           # 要るものはそろった（これより前は位相にも使わない）
            self._learn_verified_phase(list(reversed(verified_events)))
            if found_instance:
                # 名前（Sabotage マーダーの判定）は入室より前の行で分かるので、最後に流す
                self.st.held_item_id = self._replay_held_item(reversed(item_events))
                # 遡りで所持が分かったら、判定に使う item_id も合わせる（初期値 1 のままだと
                # 「持っている」ことになり、未回収の通知・放置モード・アイテム自動取得が誤って進む）
                self.st.item_id = self.st.item_id_at_round_start = self.st.held_item_id
                self._log(f"所持アイテム（入室後のログから）: {self._held_item_text()}")
                self._notify_held_item_changed()
                self._restore_running_round(running_round, list(reversed(player_events)))
                self._restore_not_joined(running_not_joined, pending_not_opted)
        except Exception as e:
            DebugLog.exception("LogMonitor._detect_instance_from_log")
            self._log(f"検出エラー: {e}")
        if self.st.players_known:
            self._log(f"インスタンス内の人数を復元: 自分以外 "
                      f"{len(self._other_players())}人")
        else:
            self._log("インスタンス内の人数を復元できません → 他の人がいる扱い")

    def _user_from_log_head(self) -> bool:
        """ログの先頭（LOG_START_SCAN_CHUNK_BYTES）からログインの行を読む。見つけて反映したら True"""
        try:
            with open(self.cfg.log_path, "rb") as f:
                head = f.read(config.LOG_START_SCAN_CHUNK_BYTES)
        except OSError:
            return False
        for raw in head.split(b"\n"):
            line = raw.decode("utf-8", errors="replace")
            if (LogParser.USER_AUTH_MARK not in line
                    and LogParser.POST_LOGIN_MARK not in line):
                continue
            event = LogParser.parse(line)
            if event and event.kind == LogParser.EVENT_USER_AUTH:
                self._apply_user_auth(event)
                return True
        return False

    def _apply_user_auth(self, event):
        """ログインの行（自分の名前と usr_ID）を反映する。統計用の番号は、サーバーの確認（_verify_access）が
        通ってから取りに行く（_run）。UID を画面のログに出すのも、確認が通ってから（_start_transformed_uid_fetch）"""
        self.st.local_player_name = event.player_name
        self.st.local_user_id = event.user_id

    def _start_transformed_uid_fetch(self):
        """統計用の番号を取りに行く。統計用の通信（最大10秒）は待たない"""
        st = self.st
        if st.local_user_id:
            self._log(f"UserID検出: {st.local_user_id}")
            self._start_daemon(self._fetch_transformed_uid, st.local_user_id, st.local_player_name)

    def _verify_access(self) -> bool:
        """この窓が自分の UID でサーバーに確認して、動かしてよいか（監視のスレッドで呼ぶ。通信で待つ）。
        締め出しなら、ここで何も出さずにプロセスが終わる。動かせない理由は、理由ごとに 1 回だけ画面に出す"""
        result = AccessCheck.enforce(self.st.local_user_id)
        if result == AccessCheck.ALLOWED:
            return True
        if result in ACCESS_NOTICES and result not in self._access_notices:
            self._access_notices.add(result)
            self._log(ACCESS_NOTICES[result])
        return False

    def _wait_for_access(self) -> bool:
        """確認が通るまで待つ（_verify_access が False のあと）。待つ間は何も処理しない（ログからログインの行
        だけを拾う）。通れば True、止められたら False。ACCESS_RETRY_SEC ごと（とログインの行を拾った直後）に
        聞き直す"""
        cfg = self.cfg
        pos = self.st.log_pos
        rest = b""
        next_check = time.monotonic() + config.ACCESS_RETRY_SEC
        while self._running and not self._stop_event.is_set():
            login = False
            try:
                size = cfg.log_path.stat().st_size
                if size < pos:
                    pos = 0
                    rest = b""
                if size > pos:
                    with open(cfg.log_path, "rb") as f:
                        f.seek(pos)
                        chunk = f.read()
                    pos += len(chunk)
                    lines = (rest + chunk).split(b"\n")
                    rest = lines.pop()
                    for raw in lines:
                        line = raw.rstrip(b"\r").decode("utf-8", errors="replace")
                        if (LogParser.USER_AUTH_MARK not in line
                                and LogParser.POST_LOGIN_MARK not in line):
                            continue
                        event = LogParser.parse(line)
                        if event and event.kind == LogParser.EVENT_USER_AUTH:
                            self._apply_user_auth(event)
                            login = True
            except Exception:
                DebugLog.exception("LogMonitor._wait_for_access")
            if login or time.monotonic() >= next_check:
                if self._verify_access():
                    return True
                next_check = time.monotonic() + config.ACCESS_RETRY_SEC
            if self._stop_event.wait(config.LOG_POLL_INTERVAL):
                return False
        return False

    def _learn_verified_phase(self, events):
        """起動時: 過去の Verified・開始・RoundOver・Verified Round End を古い順に
        トラッカーへ流して、定期の位相を取り戻す（押した時刻はログに無いので False）。
        受理のあと15秒以内に開始が無ければ定期（監視中の保険と同じ）。結果は
        デバッグログにだけ書く"""
        tracker = self._verified
        pending = None
        last = None
        for at, kind in events:
            last = at
            if pending is not None and at - pending > config.VERIFIED_ROUND_START_WAIT_SEC:
                tracker.on_begin_not_followed(pending)
                pending = None
            if kind == LogParser.EVENT_ROUND_START:
                pending = None
                tracker.on_round_start(at)
            elif kind == LogParser.EVENT_ROUND_OVER:
                tracker.on_round_over(at)
            elif kind == LogParser.EVENT_VERIFIED_END:
                tracker.on_round_end_verified(at)
            elif tracker.on_verified(at, False) == VerifiedTracker.BEGIN:
                pending = at
        if (pending is not None and last is not None
                and last - pending > config.VERIFIED_ROUND_START_WAIT_SEC):
            tracker.on_begin_not_followed(pending)
        if tracker.last_periodic is None:
            self._debug("定期 Verified のタイミング: 過去のログに見つかりません")
        else:
            stamp = datetime.fromtimestamp(tracker.last_periodic).strftime("%H:%M:%S")
            self._debug(f"定期 Verified のタイミングを復元: 最後 {stamp}")

    def _restore_running_round(self, running_round, player_events: list):
        """監視開始の遡り: 途中から始めたときの今のラウンドの開始の時刻と、開始の行の時点の人数を
        st.round_start_time・st.round_players に、開始の行のマップ番号を st.map_id に入れる。
        どれも DB に送るときだけに使う。ラウンド名（st.round_type）は戻さない。判定（続行／自爆・ラウンド指定自爆・続行表）でも
        見る欄なので、開始の行を見ていないラウンドに判定を効かせないため（通常のラウンドでは Killers の行が埋める）。
        st.in_round などラウンド開始の副作用も戻さない。
        running_round は (開始の行の時刻, その行より新しい入退室の数, マップ番号)。
        進んでいるラウンドが無ければ None で何もしない。
        player_events は古い順の入退室。人数は開始の行より前の入退室だけを積んだもの（自分を含む）"""
        if running_round is None:
            return
        st = self.st
        at, newer, map_id = running_round
        players = set()
        for event in player_events[:len(player_events) - newer]:
            if event.kind == LogParser.EVENT_PLAYER_JOINED:
                players.add(event.user_id)
            elif event.kind == LogParser.EVENT_PLAYER_LEFT:
                players.discard(event.user_id)
        st.round_start_time = at
        st.round_players = max(1, len(players | ({st.local_user_id} if st.local_user_id else set())))
        st.map_id = map_id

    def _restore_not_joined(self, running_not_joined: bool, pending_not_opted: bool):
        """監視開始の遡り: 参加していないラウンドの印を戻す（依頼者 2026-11-19）。pending_not_opted は「Not opted in」を
        読んだあと、まだ開始の行が来ていない（次の開始が参加していないラウンド）。running_not_joined は進行中の
        ラウンドが参加していないラウンド（死亡と同じ扱い）。in_round は今までどおり戻さない"""
        st = self.st
        if pending_not_opted:
            st.not_opted_in_pending = True
        if running_not_joined:
            st.not_joined_seq = st.round_seq
            st.died_this_round = True
            self._log(NOT_JOINED_LINE + "（監視開始の時点で進んでいたラウンド）")

    def _restore_three_wins(self, lived: int, round_types: list):
        """監視開始の遡り: 今のインスタンスに入ってからの生存と特殊ラウンドで、
        3クラの勝利数を決める（再起動しても取り戻す。入り直すと0に戻るので
        最後の Joining より後だけ）。

        生存1回で1勝（3で打ち止め）。Twilight 以外の特殊ラウンドが1回でもあるか、
        Twilight が2回以上なら3勝扱い（生存数は自分で稼いだ前提なので、マルチでは
        足りないことがある）
        """
        st = self.st
        target = config.OPEN_SPECIAL_ROUND_TARGET_WINS      # 数えるのは窓によらず 3 まで
        shown = self._unlock_target()                       # ログに出すのはこの窓の目標（3/2 とは出さない）
        proofs = [t for t in round_types if t in config.SPECIAL_ROUND
                  and t not in config.OPEN_SPECIAL_ROUND_NOT_PROOF]
        twilights = [t for t in round_types if t in config.OPEN_SPECIAL_ROUND_NOT_PROOF]
        st.twilight_count = len(twilights)
        if proofs:
            st.open_special_round_wins = target
            said = f"入室後に {proofs[0]} → {shown}勝扱い"
        elif len(twilights) >= 2:
            st.open_special_round_wins = target
            said = f"入室後に {twilights[0]} {len(twilights)}回 → {shown}勝扱い"
        else:
            st.open_special_round_wins = min(lived, target)
            specials = f"{twilights[0]} 1回" if twilights else "特殊ラウンドなし"
            said = (f"入室後のログから 生存{lived}回・{specials}"
                    f" → {min(st.open_special_round_wins, shown)}/{shown}")
        if self._cancel_afk():
            self._log(f"{shown}クラ: {said}")

    def _fetch_transformed_uid(self, user_id, name=None):
        """統計用のIDを取りに行く（裏のスレッドで）。

        届く前にラウンドが終われば、その統計は transformed_uid = None で送られる
        （通信に失敗したときと同じ）

        通信に失敗（例外）したら、TRANSFORMED_UID_RETRY_SEC の間隔でやり直す（最初の 1 回＋その数）。
        send_Users が None を返すとき（設定なし・DB に関数がない・割り当てられない）は例外ではなく、
        やり直しても変わらないので、今までどおり None を入れて終わる。
        取りに行った UID が今の UID と違う・監視が止まっているときは、結果を入れない（古い結果で
        上書きしない）。画面のログは、最初の失敗で 1 行と、最後（成功かあきらめ）の 1 行だけ。
        途中のやり直しは debug.log
        """
        st = self.st
        waits = config.TRANSFORMED_UID_RETRY_SEC
        for attempt in range(len(waits) + 1):
            if attempt:
                if self._stop_event.wait(waits[attempt - 1]):
                    return
                if not self._transformed_uid_still_wanted(user_id):
                    return
            try:
                value = ConnectDB.send_Users(user_id, name)
            except Exception as e:
                DebugLog.exception("LogMonitor._fetch_transformed_uid")
                if not self._transformed_uid_still_wanted(user_id):
                    return
                if attempt == 0:
                    self._log(f"transformed_uid の取得に失敗: {e}"
                              f"（{len(waits)}回までやり直します）")
                else:
                    self._debug(f"transformed_uid の取得に失敗（{attempt}回目のやり直し）: {e}")
                continue
            if not self._transformed_uid_still_wanted(user_id):
                self._debug("transformed_uid: 取りに行った間に UID が変わった（または止めた）ので捨てます")
                return
            st.transformed_uid = value
            self._log(f"transformed_uid: {value}")
            return
        self._log("transformed_uid の取得をあきらめました（統計は番号なしで送ります）")

    def _transformed_uid_still_wanted(self, user_id) -> bool:
        """統計用の番号の取得を続けてよいか（監視が動いていて、この窓の UID が取りに行った UID のまま）"""
        return self._running and self.st.local_user_id == user_id

    def _restore_players(self, events):
        """Joining 以降の入退室を古い順に積み上げる"""
        st = self.st
        st.players = set()
        st.player_names = {}
        for event in events:
            self._apply_player_event(event)
        st.players_known = True

    def _apply_player_event(self, event):
        st = self.st
        if event.kind == LogParser.EVENT_PLAYER_JOINED:
            st.players.add(event.user_id)
            if event.player_name:
                st.player_names[event.user_id] = event.player_name
        elif event.kind == LogParser.EVENT_PLAYER_LEFT:
            st.players.discard(event.user_id)
            st.player_names.pop(event.user_id, None)

    def _present_names(self) -> set:
        """このインスタンスにいる人の表示名（自分を含む）"""
        st = self.st
        names = {st.player_names[uid] for uid in st.players if uid in st.player_names}
        if st.local_player_name:
            names.add(st.local_player_name)
        return names

    def _window_tab(self) -> dict | None:
        """この窓に対応するタブのデータ。対応づけできなければ None。
        判定（_effective_wishes・_keep_on_base）は、どの種類の窓もこれを呼ばず、在室者の名前で引く
        （依頼者 2026-11-20。ToN ListTool のタブは番号に中身が固定されず、別のインスタンスのタブへ
        対応づけて誤爆したため。焼き芋・干し芋・private 相当は 2026-11-19 から）。

        ToN ListTool の複窓対応では、窓ごとに別のタブへ参加者が振り分けられ、
        タブごとに続行リストの中身が違う。対応はどこにも記録されていないので、
        その窓にいる人の名前と、タブの参加者の名前の重なりで決める。
        在室者か主催リストが変わったときだけ計算し直す（毎ラウンド全タブを
        走査しない）
        """
        st = self.st
        host_tabs = self.host_tabs or {}        # 1回だけ読む（途中で差し替わっても版と中身が揃う）
        tabs = host_tabs.get("tabs") or {}
        if not tabs or SharedState.get_list_source() != "host":
            return None
        if not st.players_known:
            return None
        present = self._present_names()
        # ソロの窓（自分しかいない）は、参加者0人のタブと区別できない
        if not (present - {st.local_player_name}):
            return None
        key = (host_tabs.get("version"), frozenset(present))
        if key != self._tab_key:
            self._tab_key = key
            index = MatchTNL.tab_for_window(tabs, present)
            if index != self._tab_index:
                self._tab_index = index
                if index is None:
                    self._log("[主催リスト] ListTool のどのタブがどのインスタンスか特定できません"
                              f" → この窓の{len(present)}人の希望で判定します")
                    self._debug("[主催リスト] タブの対応づけに失敗: "
                                + MatchTNL.tab_match_detail(tabs, present))
                else:
                    hit = len(present & set(tabs[index].get("participants") or ()))
                    self._log(f"[主催リスト] タブ{index + 1} に対応"
                              f"（一致 {hit}/{len(present)}人）")
        if self._tab_index is None or self._tab_index is _UNSET:
            return None
        return tabs.get(self._tab_index)

    def _wishes_by_names(self, host_wishes: dict, include_host: bool) -> tuple:
        """在室者の名前で組む、参加者別の希望。(希望, 不在のまま足した主催者の名前 or None)。
        ToN ListTool の主催リストのときの、全種類の窓の判定に使う。

        在室者（自分を含む）を表示名で全員ぶんの希望（待機を含む）から引く。主催者自身のリストは、
        主催者がその場にいなくても、自分以外の人がいるときは足す（ソロの窓は足さない）。
        いる主催者は在室者として入っているので二重にならない。呼び出しごとに今の dict から作る
        （主催リストは 3 秒ごとに差し替わる）"""
        wishes = {name: host_wishes[name] for name in self._present_names() if name in host_wishes}
        added = None
        host = self.host_self
        if include_host and host and host in host_wishes and self._other_players() and host not in wishes:
            wishes.setdefault(host, host_wishes[host])
            added = host
        return wishes, added

    def _effective_wishes(self, include_host: bool = True) -> dict | None:
        """この窓の判定に使う、参加者別の希望。絞り込めなければ None。

        周回の参加者の希望は全窓で共有しているので、そのまま使うと焼き芋の窓の
        参加者の希望でソロの窓まで判定してしまう。この窓のインスタンスにいる人
        （自分のアカウントを含む）の希望だけにする。

        どの種類の窓も、タブを使わず在室者の名前で引く（依頼者 2026-11-20）。
        include_host=False なら、不在の主催者のリストを足さない（_wishes_missing 用）。

        None（＝従来どおり共有の続行リスト）になるのは、tnl のとき・参加者別の
        希望が無いとき・誰がいるか分からないとき（起動時に復元できなかった）。
        """
        host_wishes = self.host_wishes
        if SharedState.get_list_source() != "host" or not host_wishes:
            return None
        if not self.st.players_known:
            return None
        # 中身が空でもリストを持っている人は残す（全部 OFF＝全部自爆）
        return self._wishes_by_names(host_wishes, include_host)[0]

    def _continue_table(self):
        """この窓が重ねる続行表（GL）。窓ごとに選んだ 2 つのプリセット（「なし」の種類は空）に、
        今持っているアイテムの決まり（GM）を種類ごとに重ねたもの"""
        return ContinueTable.table_for(ContinueTable.current(), self.window_idx, self.st.held_item_id)

    def _keep_on(self) -> dict:
        """この窓の続行リスト。続行表（GH）を重ねたもの（その窓の 2 つのプリセット）。
        干し芋・焼き芋（グループのインスタンス）には重ねない。「リストが無いので止める」の判定は
        重ねる前のリスト（_keep_on_base / _effective_wishes）で見る"""
        base = self._keep_on_base()
        if self.st.instance_type in GroupRound.GROUP_INSTANCES:
            return base
        return ContinueTable.apply(base, self._continue_table())

    def _keep_on_base(self) -> dict:
        """この窓の続行リスト（続行表を重ねる前）"""
        # どの種類の窓もタブを見ない（在室者の名前で引く。依頼者 2026-11-20）
        wishes = self._effective_wishes()
        if wishes is None:
            return self.keepOn_set
        merged: dict = {}
        for wish in wishes.values():
            for round_key, ids in wish.items():
                merged.setdefault(round_key, set()).update(ids)
        return merged

    def _report_unmatched_players(self):
        """希望が見つからない入室者を1回だけ知らせる（表示名の食い違いに気づけるように）"""
        st = self.st
        if self._effective_wishes() is None:
            return
        others = {st.player_names[uid] for uid in self._other_players()
                  if uid in st.player_names}
        missing = sorted(name for name in others - st.unmatched_logged
                         if name not in self.host_wishes)
        if missing:
            st.unmatched_logged.update(missing)
            self._log(f"[主催リスト] 希望が見つからない入室者: {', '.join(missing)}")

    def _player_count(self) -> int | None:
        """今のインスタンスの人数（自分を含む）。入退室を信用できないとき（起動時に復元できなかった窓）は None。
        自分の入室の行が欠けていても自分は数える（自分は必ず 1 人）"""
        st = self.st
        if not st.players_known:
            return None
        return max(1, len(st.players | ({st.local_user_id} if st.local_user_id else set())))

    def _other_players(self) -> set:
        return {uid for uid in self.st.players if uid != self.st.local_user_id}

    def _others_present(self) -> bool:
        """このインスタンスに自分以外がいるか。分からなければ「いる」"""
        if not self.st.players_known:
            return True
        return bool(self._other_players())

    # ── メインループ ──────────────────────────
    def _run(self):
        cfg = self.cfg
        if not cfg.log_path or not cfg.log_path.exists():
            self._log(f"ログが見つかりません: {cfg.log_path}")
            return
        self.st.log_pos = cfg.log_path.stat().st_size
        # 過去ログからインスタンスタイプを検出（ワールド入室後の起動に対応）。
        # log_pos を確定させた後に行う。先に検出すると、その間にVRChatが追記した行が
        # 「起動前からあった行」として読み飛ばされる。
        self._detect_instance_from_log(end=self.st.log_pos)
        # サーバーに確認してから始める。確認できない間は何も処理しない（判定・操作・音・統計の送信をしない）。
        # 待った場合は、通った時点の末尾から状態を読み直す（待つ間のラウンド・入退室を取り込むため）
        if not self._verify_access():
            if not self._wait_for_access():
                return
            self.st.log_pos = cfg.log_path.stat().st_size
            self._detect_instance_from_log(end=self.st.log_pos)
        self._start_transformed_uid_fetch()
        self._log("監視開始")
        # 書きかけの行（まだ改行が来ていない末尾）。完全な行として読まず、次の読みに持ち越す
        # （UtilsWatch.refresh・ToNEntry.wait_verified と同じ）。VRChat が 1 行を書き終える前に読むと、
        # `Verified Round End` が `Verified` で切れて受理と取り違える。バイトで読むのは、
        # 日本語の名前の途中で切れた文字を次の読みとつなげるため
        rest = b""
        try:
            with open(cfg.log_path, "rb") as f:
                f.seek(self.st.log_pos)
                while self._running:
                    try:
                        current_size = cfg.log_path.stat().st_size
                        if current_size < self.st.log_pos:
                            # 縮んだぶんを「今起きたこと」として読み直すと、過去のラウンドを
                            # 全部やり直してしまう。末尾へ飛び、状態（インスタンス・人数・所持アイテム）
                            # だけ遡って取り戻す
                            self._log("ログが短くなりました → 読み直します")
                            self.st.log_pos = current_size
                            rest = b""
                            self._detect_instance_from_log(end=current_size)

                        f.seek(self.st.log_pos)
                        chunk = f.read()
                        self.st.log_pos = f.tell()
                        if chunk:
                            lines = (rest + chunk).split(b"\n")
                            rest = lines.pop()
                            self._process_lines(lines)
                    except Exception as e:
                        DebugLog.exception("LogMonitor._run")
                        self._log(f"読み取りエラー: {e}")
                    self._check_pending_verified()
                    self._flush_item_use_log()
                    self._check_item_used()
                    self._check_window_alive()
                    AccessCheck.recheck_async(self.st.local_user_id)       # 1 時間に 1 回（中で絞る）
                    try:
                        self._check_group_list_state()
                    except Exception as e:
                        DebugLog.exception("LogMonitor._run")
                        # 通知に失敗してもログ監視は続ける（通知は補助的なもの）
                        self._log(f"主催リストの確認に失敗: {e}")
                    if self._stop_event.wait(config.LOG_POLL_INTERVAL):
                        break
        except Exception as e:
            DebugLog.exception("LogMonitor._run")
            self._log(f"読み取りエラー: {e}")

    def _process_lines(self, lines):
        """読んだ行（bytes）を 1 行ずつ処理する。1 行の処理で例外が出ても、その行だけ飛ばして次へ進む
        （同じ読みの残りの行を捨てない。log_pos は先に進めてあるので、捨てると取り返せない）。

        画面のログは 1 回の読みにつき 1 行だけ（最初の例外の文言と、失敗した行数）。
        飛ばした行の中身は画面にも debug.log にも出さない（他人の名前が入りうる）"""
        first_error = None
        failed = 0
        for raw in lines:
            try:
                self._process(raw.rstrip(b"\r").decode("utf-8", errors="replace"))
            except Exception as e:
                DebugLog.exception("LogMonitor._run")
                failed += 1
                if first_error is None:
                    first_error = e
        if failed:
            count = f"（この読みで {failed} 行）" if failed > 1 else ""
            self._log(f"読み取りエラー: {first_error}{count}")

    def _mark_sabotage_murder(self):
        st = self.st
        if st.sabotage_murder_this_round:
            return
        st.sabotage_murder_this_round = True
        self._mark_item_lost("Sabotageマーダー判定: アイテムロスト")
        self._lose_held_item(HELD_LOST_SABOTAGE)

    # ── 所持アイテム（st.held_item_id）。今のロスト判定（st.item_id）とは別 ──
    def held_item(self) -> tuple:
        """今持っているアイテム (id, 名前 or None)。持っていなければ (0, None)"""
        held = self.st.held_item_id
        return held, (ItemCatalog.item_name(held, config.ITEMS) if held else None)

    def _held_item_text(self) -> str:
        held = self.st.held_item_id
        if not held:
            return "なし"
        name = ItemCatalog.item_name(held, config.ITEMS)
        return name if name else f"#{held}（表にない）"

    def _hold_item(self, item_id: int):
        """装備した。同じアイテムの装備が続いたときはログを出さない"""
        if item_id == self.st.held_item_id:
            return
        self.st.held_item_id = item_id
        if item_id:
            self._log(f"所持アイテム: {self._held_item_text()}")
        self._notify_held_item_changed()

    def _notify_held_item_changed(self):
        if self._on_held_item_changed is not None:
            self._on_held_item_changed()

    def _lose_held_item(self, reason: str):
        self.st.item_use.reset("アイテムロスト")      # 手に持っている記録（ItemUse）も外す。ツール側の所持が 0 でも
        held = self.st.held_item_id
        if not held:
            return
        self.st.held_item_id = 0
        self._notify_held_item_changed()
        if reason != HELD_LOST_INSTANCE:
            # アイテム自動取得が取りに行く。インスタンス移動は取りに行かない
            self.st.last_lost_item_id = held
        if reason == HELD_LOST_INSTANCE:
            self._log(f"所持アイテム: なし（{reason}）")
        else:
            self._log(f"所持アイテム: なし（{ItemCatalog.label(held, config.ITEMS)} を "
                      f"{reason} でロスト）")

    @staticmethod
    def _held_item_round_start_loss(round_type: str, sabotage_murder: bool):
        """ラウンド開始でなくす理由（なくさなければ None）。8 Pages の開始ではなくさない
        （持ち込めないアイテムはページを取ったときになくなる）"""
        if sabotage_murder:
            return HELD_LOST_SABOTAGE
        if round_type in config.ROUND_START_ITEM_LOSS_ROUNDS and round_type != "8 Pages":
            return f"{round_type} 開始"
        return None

    @staticmethod
    def _page_loses_held_item(round_type: str, held: int) -> bool:
        """8 Pages でページを取った: 表で 0 のアイテムだけなくす（1・表に無いはそのまま）"""
        return (round_type == "8 Pages" and bool(held)
                and ItemCatalog.eight_pages_allowed(held, config.ITEMS) is False)

    def _replay_held_item(self, events) -> int:
        """監視開始の遡り: 入室後の行（古い順）を監視中と同じ規則で流して、最後の所持を返す"""
        held = 0
        round_type = ""
        in_round = False
        pending_murder = False
        not_opted = False       # 「Not opted in」を読んだあと、次の開始の行まで（依頼者 2026-11-19）
        joined = True           # 進行中のラウンドに参加しているか。参加していないラウンドは失わない
        for event in events:
            kind = event.kind
            if kind == LogParser.EVENT_ITEM_EQUIP:
                held = event.item_id
            elif kind == LogParser.EVENT_NOT_OPTED_IN:
                not_opted = True
            elif kind == LogParser.EVENT_ROUND_START:
                in_round = True
                round_type = event.round_type
                joined = not not_opted
                not_opted = False
                murder = round_type == "Sabotage" and pending_murder and joined
                pending_murder = False
                if joined and self._held_item_round_start_loss(round_type, murder):
                    held = 0
            elif kind == LogParser.EVENT_ROUND_OVER:
                in_round = False
            elif kind == LogParser.EVENT_SUS_PLAYER:
                if self._same_player_name(event.player_name, self.st.local_player_name):
                    if in_round and round_type == "Sabotage":
                        if joined:
                            held = 0
                    else:
                        pending_murder = True
            elif kind == LogParser.EVENT_YOU_DIED:
                if round_type == "Run" and joined:
                    held = 0
            elif kind == LogParser.EVENT_RESPAWN:
                held = 0        # ラウンドの中でも外でも、リスポーンでアイテムは外れる
            elif kind == LogParser.EVENT_REBORN:
                if in_round and joined:
                    held = 0
            elif kind == LogParser.EVENT_PAGE_COLLECTED:
                if self._page_loses_held_item(round_type, held):
                    held = 0
        return held

    def _hands_free(self) -> bool:
        """この窓で放置モードが効いているか。

        放置モードは全窓共通のトグルだが、効くのはprivate系インスタンスに居る窓だけ。
        干し芋の窓とプラベの窓を同時に監視することがあるため、窓ごとに判定する。
        """
        return (SharedState.get_hands_free()
                and self.st.instance_type in config.PRIVATE_LIKE_INSTANCES)

    # ── スマホ通知（ntfy）─────────────────────
    def _notify_phone(self, kind: str, ids=None):
        """続行・全続行の通知。その窓のそのラウンドの最初の決定で 1 回だけ（テラーが分かっても、全続行が続行に
        変わっても、逆でも送り直さない）。通知が OFF・放置モードの窓は送らない。送れなくても判定は止めない
        （送信は裏のスレッド）。ids が None なら今のラウンドのテラー（無ければ「テラー: 不明」）"""
        try:
            st = self.st
            if not self._claim_phone_notice():
                return
            topic = self._phone_topic()
            if topic is None or self._hands_free():
                return
            terror_text = format_terror_ids(st.terror_ids if ids is None else ids)
            title, message = PhoneNotify.round_text(
                kind, self.window_idx, st.round_type, st.map_name, terror_text)
            PhoneNotify.send(topic, title, message, on_done=self._phone_done)
        except Exception:
            DebugLog.exception("LogMonitor._notify_phone")

    @staticmethod
    def _phone_topic():
        """通知してよいなら宛先。OFF・宛先が壊れているときは None"""
        if not SharedState.get_phone_notify():
            return None
        topic = SharedState.get_phone_topic()
        return topic if PhoneNotify.is_valid_topic(topic) else None

    def _phone_done(self, ok: bool, reason: str):
        """送信が終わった（裏のスレッドから）。失敗はログに出すだけ"""
        if not ok:
            self._log(f"スマホ通知: 送信に失敗しました（{reason}）")

    def _mark_item_lost(self, message: str = ""):
        """アイテムロストとして扱う。message は「<理由>: アイテムロスト」の形。
        もともと持っていなかった（前のロストから未回収）ときは、ロストとは書かず、そう書く"""
        st = self.st
        st.item_use.reset("アイテムロスト")
        already_lost = st.item_lost_this_round and st.item_id == 0
        had_item = bool(st.item_id)
        st.item_lost_this_round = True
        st.randomizer_item_changed = False
        st.item_id = 0
        if st.held_item_id:
            # 持っていたものが分かっていれば、自動取得はそれを取りに行く。8 Pages の開始は
            # 所持の記録ではまだ失わない（ページを取ったときに失う）ので、ここで覚えないと
            # ロストと判定したのに何も取りに行かなかった（依頼者 2026-10-05）
            st.last_lost_item_id = st.held_item_id
        if message and not already_lost:
            if not had_item:
                head = message.rsplit(": ", 1)[0]
                message = f"{head}: アイテムなし（前にロストしたものは未回収のまま）"
            self._log(message)

    def _round_start_loses_item(self) -> bool:
        return self.st.round_type in config.ROUND_START_ITEM_LOSS_ROUNDS

    def _round_lost_item(self) -> bool:
        st = self.st
        return st.item_lost_this_round and not st.item_id

    def _round_item_warning(self) -> bool:
        return self._round_lost_item() or self.st.randomizer_item_changed

    def _track_randomizer_item_change(self, event: LogParser.LogEvent):
        st = self.st
        if st.round_type != "Randomizer" or not st.in_round or not event.item_id:
            return

        was_changed = st.randomizer_item_changed
        original_item_id = st.item_id_at_round_start or event.previous_item_id
        if original_item_id and event.item_id == original_item_id:
            st.randomizer_item_changed = False
        elif original_item_id and event.item_id != original_item_id:
            st.randomizer_item_changed = True
        elif event.previous_item_id is not None and event.previous_item_id != event.item_id:
            st.randomizer_item_changed = True

        if st.randomizer_item_changed and not was_changed:
            self._log("Randomizer: アイテム差し替え警告")

    def _apply_replacements(self, ids: list[int], round_type: str) -> list[int]:
        """合図がもう来ている置き換えを Killers 行のIDに当てる"""
        for row in TerrorReplacement.TABLE:
            if (row.enabled and getattr(self.st, row.flag)
                    and row.matches_round(round_type)):
                ids = row.apply(ids)
        return ids

    def _pending_replacements(self, ids=None) -> list:
        """起こりうるのに、合図がまだ来ていない置き換え"""
        st = self.st
        ids = st.terror_ids if ids is None else ids
        return [row for row in TerrorReplacement.TABLE
                if not getattr(st, row.flag)
                and row.could_apply(ids, st.round_type)]

    def _glorbo_pending(self) -> bool:
        """Glorbo の置き換えが起こりうるのに、合図がまだ来ていない"""
        return any(row.flag == "glorbo" for row in self._pending_replacements())

    def _waiting_for_terror_replacement(self) -> bool:
        """テラーIDがまだ確定していないか。統計登録の待ち合わせに使う。

        IDが変わらない行でも、統計の番号が変わる Self Inserts（Bloodthirsty 化で 4013）は含める。
        Gigabytes は元IDが不定なので、Classicの1体構成は
        すべて候補になる。候補があるラウンドの統計は、合図の行が来るか、
        Killers から最大 TERROR_STAT_WAIT_SEC 秒（_send_statistics_after_wait）
        待ってから送る。RoundOver・Verified Round End は取りこぼしの保険。
        """
        return any(row.changes_stat_id for row in self._pending_replacements())

    def _replacement_changes_decision(self, round_type: str) -> bool:
        """置き換えが起きると結論が変わるか。変わるときだけ判定を待つ。

        比べるのは本番と同じ `_plan()`。置き換え後のIDと合図のフラグを
        当てた構成で引き直し、自爆するか・続行を知らせるかが変わるかを見る。
        """
        st = self.st
        pending = self._pending_replacements()
        if not pending:
            return False
        bloodthirsty = st.bloodthirsty_creature_variant
        before = self._outcome(self._plan(round_type, st.terror_ids, bloodthirsty))
        for row in pending:
            after_ids = row.apply(list(st.terror_ids))
            after_bt = bloodthirsty or row.flag == "bloodthirsty_creature_variant"
            after = self._outcome(self._plan(round_type, after_ids, after_bt))
            if after != before:
                return True
        return False

    def _mark_replacement(self, flag: str):
        """合図のログが来た。フラグを立て、判明済みのIDを差し替える"""
        st = self.st
        rows = [row for row in TerrorReplacement.rows_for_flag(flag)
                if row.matches_round(st.round_type)]
        if not rows:
            return          # 対象外のラウンド（Atrached などは Classic だけ）
        setattr(st, flag, True)
        changed = []
        for row in rows:
            if not row.changes_id or not st.terror_ids:
                continue
            if row.source is None and st.terror_ids == [row.target_id()]:
                continue
            replaced = row.apply(st.terror_ids)
            if replaced != st.terror_ids:
                st.terror_ids = replaced
                changed.append(row)
        if changed:
            for row in changed:
                self._log(f"{row.name} に差し替え")
        else:
            self._log(f"{' / '.join(row.name for row in rows)} の合図")
        # IDが変わらなくても統計の番号が変わる行（Unbound の Self Inserts）は、合図が来たので送る
        stat_only = any(row.changes_stat_id and not row.changes_id and row.source in st.terror_ids
                        for row in rows)
        if changed or stat_only:
            self._send_round_statistics_once()

    def _variant_wait_sec(self, round_type: str | None = None) -> float:
        """置き換え待ちの上限（秒）。普通は TERROR_VARIANT_WAIT_SEC。次は合図が遅れて出るので、判定が変わるときだけ長くする。
        - Bloodbath・Midnight・Double Trouble で Curious がいる枠の Bloodthirsty（枠に応じた秒数）
        Midnight の 3 枠目（Alternate）の Sanic・Fusion Pilot の Evil Purple Foxy / Neo Pilot の 11 秒待ち（MIDNIGHT_ALTERNATE_WAIT_SEC）は
        今は止めてある（MIDNIGHT_ALTERNATE_WAIT_ENABLED = False）。True にすると、Bloodthirsty と両方当たるときは長いほうになる"""
        st = self.st
        rt = round_type or st.round_type
        wait = config.TERROR_VARIANT_WAIT_SEC
        if (SharedState.get_wait_bloodthirsty()
                and st.round_type in config.BLOODTHIRSTY_SLOT_ROUNDS and config.CURIOUS_CREATURE_ID in st.terror_ids
                and self._bloodthirsty_changes_decision(rt)):
            slot = st.terror_ids.index(config.CURIOUS_CREATURE_ID)
            wait = config.BLOODTHIRSTY_SLOT_WAIT_SEC[min(slot, len(config.BLOODTHIRSTY_SLOT_WAIT_SEC) - 1)]
        if config.MIDNIGHT_ALTERNATE_WAIT_ENABLED and self._midnight_alternate_changes_decision(rt):
            wait = max(wait, config.MIDNIGHT_ALTERNATE_WAIT_SEC)
        return wait

    def _midnight_alternate_changes_decision(self, round_type: str) -> bool:
        """Midnight の 3 枠目が Evil Purple Foxy / Neo Pilot に置き換わると結論が変わるか"""
        st = self.st
        if st.round_type != "Midnight" or len(st.terror_ids) < 3:
            return False
        before = self._outcome(self._plan(round_type, st.terror_ids, st.bloodthirsty_creature_variant))
        for row in self._pending_replacements():
            if row.flag in ("foxy", "neo_pilot") and row.source == st.terror_ids[2]:
                after = self._outcome(self._plan(round_type, row.apply(list(st.terror_ids)),
                                                 st.bloodthirsty_creature_variant))
                if after != before:
                    return True
        return False

    def _bloodthirsty_changes_decision(self, round_type: str) -> bool:
        """Curious が Bloodthirsty に置き換わると結論が変わるか（_replacement_changes_decision の Bloodthirsty だけ版）"""
        st = self.st
        if st.bloodthirsty_creature_variant:
            return False
        before = self._outcome(self._plan(round_type, st.terror_ids, False))
        after_ids = [config.BLOODTHIRSTY_CREATURE_ID if tid == config.CURIOUS_CREATURE_ID else tid
                     for tid in st.terror_ids]
        return self._outcome(self._plan(round_type, after_ids, True)) != before

    def _stat_wait_sec(self) -> float:
        return config.TERROR_STAT_WAIT_SEC

    def _send_statistics_after_wait(self, round_seq: int):
        """置き換えの候補があるラウンドの統計を、合図が来なくても一定時間後に送る。

        待つ間に合図が来たら _mark_replacement がその場で送っている（_send_round_statistics_once は
        1回だけ）。待つ間にラウンドが終わった・次のラウンドになったら送らない
        （RoundOver・Verified Round End の送信がそのラウンドの分を送る）。
        """
        time.sleep(self._stat_wait_sec())
        if self._round_still_active(round_seq):
            self._send_round_statistics_once()

    def _round_still_active(self, round_seq: int) -> bool:
        return self._running and self.st.in_round and self.st.round_seq == round_seq

    def _clear_stale_continue_round(self):
        """問答無用スキップの前に、前のラウンドの続行状態を落とす"""
        st = self.st
        if st.is_continue_round:
            st.is_continue_round = False
            st.open_special_continue = False
            SharedState.continue_round_end(st)
            self._drop_volume_hold()

    def _drop_volume_hold(self):
        """判断のやり直しで続行でなくなった → 保っていた音量の分類をその場で外す（FH。死亡・生存・フリーズの解除
        では外さない＝RoundOver まで保つ）"""
        self.st.volume_hold = None

    def _start_group_skip(self):
        st = self.st
        self._log(f"グループ自動自爆: {st.round_type}")
        self._clear_stale_continue_round()
        # cfg.do_skip は全体スイッチ。OFFなら判定だけ出して自爆はしない
        if self.cfg.do_skip:
            self._start_daemon(self._action.do_skip)

    def _group_decision(self, killers_round_type: str, ids=None) -> str:
        """このラウンドをグループのルールでどう扱うか。干し芋・焼き芋の全続行（CONTINUE）は、その窓の続行リストが
        そのテラーを続行にするなら CONTINUE_LISTED に上げる（private の全続行が続行リストを先に見るのと同じ）"""
        st = self.st
        decision = self._group_rule_decision(killers_round_type, self._without_disabled_sabotage(ids))
        if (decision == GroupRound.CONTINUE and st.instance_type in GroupRound.GROUP_INSTANCES
                and RoundDecision.list_continues(self._keep_on(), st.terror_ids if ids is None else ids,
                                                 st.round_type)):
            return GroupRound.CONTINUE_LISTED
        return decision

    def _without_disabled_sabotage(self, ids):
        """private 系の Sabotage だけ、その窓の続行無効（アイテムで切り替え込み）の Sabotage star にあるテラーを ids から外す。
        参加者の希望（_decide_sabotage）がそのテラーで続行にならないようにする。ほかのラウンド・干し芋・焼き芋では ids のまま。
        本番の実行（_apply_group_decision）も同じ入口を通るので、_plan の判断と食い違わない"""
        st = self.st
        if st.round_type != "Sabotage" or st.instance_type not in config.JUDGE_LIKE_INSTANCES:
            return ids
        disabled = self._continue_table().disabled.get(GroupRound.SABOTAGE_STAR_KEY, ())
        return [tid for tid in (st.terror_ids if ids is None else ids) if tid not in disabled]

    def _group_rule_decision(self, killers_round_type: str, ids=None) -> str:
        st = self.st
        group_wishes = self._group_wishes()         # 1 回だけ読む（途中で主催リストが差し替わっても揃う）
        return GroupRound.decide(
            st.instance_type,
            st.round_type,
            st.terror_ids if ids is None else ids,
            killers_round_type=killers_round_type,
            moon_repeat=st.moon_repeat,
            # 自爆リストのうち moon だけがグループでも効く。他の項目
            # （Classic など）は private 限定のまま
            skip_moons={name for name in self.cfg.skip_rounds
                        if name in GroupRound.MOONS},
            # 全続行の指定のうち、焼き芋の Twilight だけがグループでも効く（GroupRound.YAKIIMO_OPT_IN_MOONS）
            continue_moons={name for name in self.cfg.continue_rounds
                            if name in GroupRound.MOONS},
            sus_players=st.sus_players,
            host_wishes=group_wishes,
            follow_host=bool(group_wishes),
            bloodthirsty_listed=self._bloodthirsty_listed(),
        )

    def _bloodthirsty_listed(self) -> bool:
        """干し芋・焼き芋の Bloodbath で、その窓の続行リストの Bloodbath の枠に Bloodthirsty があるか"""
        st = self.st
        return (st.instance_type in GroupRound.GROUP_INSTANCES and st.round_type == "Bloodbath"
                and config.BLOODTHIRSTY_CREATURE_ID in self._keep_on().get(GroupRound.BLOODBATH_KEY, ()))

    def _defer_yakiimo_fog_skip(self) -> bool:
        """焼き芋の霧の自爆は、`Killers have been revealed` の行まで待つ（待つなら True）。
        Enrage・看破・DTM 推定などの前倒しで分かっただけなら、まだ自爆しない（外れると、霧の間に自爆して
        公開の行を見ないまま終わるため）。公開の行で `_on_killers` が通り直すと、そこで自爆する。
        前倒しでないとき（Killers の行から決まった・fog_early_seq が立っていない）は待たない。新しい予約は作らない"""
        st = self.st
        if (st.instance_type != config.INSTANCE_YAKIIMO
                or st.round_type not in GroupRound.FOG_ROUND_TYPES
                or st.fog_early_seq != st.round_seq):
            return False
        if st.fog_skip_deferred_seq != st.round_seq:
            st.fog_skip_deferred_seq = st.round_seq
            self._log("霧: 公開の行で自爆します")
        return True

    def _apply_group_decision(self, killers_round_type: str) -> bool:
        """スキップ/全続行なら処理してTrueを返す。通常判定に回すならFalse。"""
        decision = self._group_decision(killers_round_type)
        if decision == GroupRound.SKIP:
            if self._defer_yakiimo_fog_skip():
                return True
            self._start_group_skip()
            return True
        if decision in (GroupRound.WANTED, GroupRound.CONTINUE_LISTED):
            # 誰かがそのテラーを欲しがっている（全続行のラウンドでも続行リストにある）。
            # 通常判定で続行になったときと同じ扱いにする（アナウンスと他窓フリーズを出す）
            st = self.st
            was_continue_round = st.is_continue_round
            st.is_continue_round = True
            st.open_special_continue = False     # グループの WANTED は普通の続行
            self._log(f"グループ判定: {st.round_type} "
                      + (f"【{self._all_continue_label()} → 続行リストで続行】"
                         if decision == GroupRound.CONTINUE_LISTED or self._is_all_continue_round() else "【プレイ】"))
            if not was_continue_round:
                if not self._hands_free():
                    PlaySound.play_sound(self.cfg.voice_continue, kind="continue")
                    self._log("🎙 続行アナウンス再生")
                self._focus_for_freeze("続行ラウンド")           # 数える前に見る
                SharedState.continue_round_start(st)
                self._notify_phone(PhoneNotify.KIND_CONTINUE)
                if not self._hands_free():          # 放置中は録らない
                    Recorder.on_continue_start(self.window_idx)
                self._log("⏸ 続行ラウンド中 → ほかの窓のフリーズ開始")
            return True
        if decision == GroupRound.CONTINUE:
            # 「全続行」は自爆しないだけ。続行アナウンスも他窓フリーズもしない。
            # 前のラウンドのフリーズが残っていたら落とす——通常は ROUND_START が
            # 落としているが、張りっぱなしは全窓が止まるので念のため
            self._clear_stale_continue_round()
            if self.st.all_continue_early_seq != self.st.round_seq:     # テラー不明の時点で出した行を二度出さない
                self._log(f"グループ判定: {self.st.round_type} 【{self._all_continue_label()}】")
            self.st.all_continue_round = True     # 音量「全続行」（FG: 干し芋の Mystic Moon など）
            self._notify_phone(PhoneNotify.KIND_ALL_CONTINUE)
            return True
        return False

    def _all_continue_label(self) -> str:
        """グループの全続行の表示。1 回目だけ続行する moon は「初回のみ続行」"""
        return ("初回のみ続行"
                if GroupRound.is_first_time_only_moon(self.st.instance_type, self.st.round_type)
                else "全続行")

    def _needs_host_list(self) -> bool:
        """主催リストが無いと判定してはいけない状態か。

        ソロなら自分の tnl で判定してよい。他の人がいるのに自分の tnl で
        裁くと、他人の周回を自分のリストで自爆させる。自動自爆OFFなら
        自爆しないので要らない。操作しないインスタンス（public など）は
        判定そのものをしないので、ここでも求めない。
        """
        if self.st.instance_type not in (*config.JUDGE_LIKE_INSTANCES,
                                         *GroupRound.GROUP_INSTANCES):
            return False
        return self.cfg.do_skip and self._others_present()

    def _host_list_missing(self) -> bool:
        return (self._needs_host_list()
                and SharedState.get_list_source() != "host")

    def _wishes_missing(self) -> bool:
        """主催リストはあるが、この窓にいる誰もリストを持っていないか。

        リストが空（全部 OFF）の人がいれば「続行したいものが無い」と分かって
        いるので止めない（全部自爆する）。誰もリストを持っていないときは、
        続行が無いのか分からないので止める。
        判定には、いない主催者のリストも足す（_effective_wishes）が、ここでは数えない。
        在室者の誰もリストを持っていない窓を、主催者のリストだけで動かさない（止める安全は従来どおり）。
        """
        if self.st.instance_type not in (*config.JUDGE_LIKE_INSTANCES,
                                         *GroupRound.GROUP_INSTANCES):
            return False
        if not self.cfg.do_skip:
            return False
        wishes = self._effective_wishes(include_host=False)
        return wishes is not None and not wishes

    def _group_wishes(self) -> dict:
        """Sabotage の参加者別判定に使う希望。

        在室者の希望と、自分以外の人がいるときは主催者のリスト（いなくても）。タブは使わない
        （_effective_wishes）。

        誰がいるか分からないときは、参加者（＋自分）の希望だけにする（従来どおり）。
        host_wishes には待機（その場にいない人）も入っているので、そのまま使うと
        いない人の希望で続行になる。
        """
        wishes = self._effective_wishes()
        if wishes is not None:
            return wishes
        host_wishes, participants = self.host_wishes, self.host_participants
        if participants is None:
            return host_wishes
        return {name: wish for name, wish in host_wishes.items()
                if name in participants}

    def _shared_list_empty(self) -> bool:
        """誰がいるか分からず、共有リストも空か。

        ToN ListTool が全員を待機へ移した瞬間は共有リスト（参加者だけ）が空に
        なる。人数を復元できなかった窓がそれで判定すると、全ラウンド自爆する。
        tnl のときは従来どおり（空の tnl で判定するのは利用者の選択）。
        """
        if self.st.instance_type not in (*config.JUDGE_LIKE_INSTANCES,
                                         *GroupRound.GROUP_INSTANCES):
            return False
        if not self.cfg.do_skip or SharedState.get_list_source() != "host":
            return False
        # 人ごとの希望はあるのに共有リストだけが空＝全員が待機へ移された。
        # 人ごとの希望も無いなら従来どおり（周回が無ければ GUI 側で tnl へ倒れる）
        return (self._effective_wishes() is None and bool(self.host_wishes)
                and not self.keepOn_set)

    def _list_block_reason(self) -> str:
        """判定してはいけない理由（"host" / "wishes"）。無ければ空文字"""
        if self._host_list_missing():
            return "host"
        if self._wishes_missing() or self._shared_list_empty():
            return "wishes"
        return ""

    def _check_group_list_state(self):
        """
        主催リストの喪失/復帰を拾う。`_on_killers()` と同じ条件で見る。
        """
        reason = self._list_block_reason()
        if reason:
            self._notify_group_list_lost(reason)
        else:
            self._notify_group_list_back()

    def _notify_group_list_lost(self, reason: str = "host"):
        """状態が変わったときだけ1回。ラウンドごとに鳴らさない"""
        st = self.st
        if st.list_lost_notified:
            return
        st.list_lost_notified = True
        st.list_lost_reason = reason
        if reason == "wishes":
            self._log("⚠ この窓にいる人の続行リストがありません → この窓の自爆を停止します")
        else:
            self._log("⚠ 主催リストが取れません → この窓の自爆を停止します")
        if not self._hands_free():
            PlaySound.play_sound(self.cfg.voice_list_lost, kind="list_lost")

    def _notify_group_list_back(self):
        st = self.st
        if not st.list_lost_notified:
            return
        st.list_lost_notified = False
        if st.list_lost_reason == "wishes":
            self._log("続行リストが見つかりました → 自爆を再開します")
        else:
            self._log("主催リストが戻りました → 自爆を再開します")
        st.list_lost_reason = ""

    def _self_inserts_table_disabled(self) -> bool:
        """この窓の続行無効のプリセットに Self Inserts (Bloodthirsty) があるか（あれば必ず続行をやめ、普通のリストの判定にする）。
        干し芋・焼き芋（グループのインスタンス）は続行表を使わないので、今までどおり必ず続行"""
        if self.st.instance_type in GroupRound.GROUP_INSTANCES:
            return False
        return ContinueTable.disables(self._continue_table(), MatchTNL.LOG_TO_TNL["Unbound"],
                                      config.SELF_INSERTS_BLOODTHIRSTY_ID)

    def _should_skip_by_round(self, ids=None, bloodthirsty=None) -> bool:
        """privateで「このラウンドは問答無用で自爆」に当たるか。

        続行リストより優先する。ただし自爆指定より上に来るものが3つある——
        3クラ解放（Classicを指定していると3クラ稼ぎが黙って壊れる）、
        Variant（置き換え後のテラーはいつもリストで判定する）、そして
        Self Inserts の Bloodthirsty（リストで表現できないので、リストにも
        自爆指定にも頼れない）。
        """
        st = self.st
        ids = st.terror_ids if ids is None else ids
        if bloodthirsty is None:
            bloodthirsty = st.bloodthirsty_creature_variant
        if RoundDecision.selectable_round_name(st.round_type) not in self.cfg.skip_rounds:
            return False
        if RoundDecision.is_open_special_round_target(
                ids, st.round_type, st.open_special_round_wins,
                target=self._afk_target(), holds_plush=self._holds_plush()):
            return False        # 3クラ解放が勝つ。通常判定へ落とす
        if GroupRound.is_variant(ids):
            return False        # Variantは自爆しない。通常判定へ落とす
        if RoundDecision.is_self_inserts_bloodthirsty(
                ids, st.round_type, bloodthirsty, self._self_inserts_table_disabled()):
            # リストで指定する手段が無いので、自爆指定より優先して続行する
            return False
        return True

    def _start_round_skip(self):
        st = self.st
        self._log(f"ラウンド指定自爆: {st.round_type}")
        self._clear_stale_continue_round()
        if self.cfg.do_skip:
            self._start_daemon(self._action.do_skip)

    def _delayed_decision(self, killers_round_type: str, wait_sec: float,
                          round_seq: int):
        """置き換えの合図を待ってから判定する。

        合図が来るか、もう結論が変わらなくなったら残り時間を待たずに進む。
        """
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            if not self._round_still_active(round_seq) or self.st.died_this_round:
                return
            if not self._replacement_changes_decision(killers_round_type):
                break
            time.sleep(config.TERROR_VARIANT_POLL_SEC)
        if not self._round_still_active(round_seq) or self.st.died_this_round:
            return
        self._decide(killers_round_type)

    # ── ログ行処理 ────────────────────────────
    # イベントの種類 → 受けるメソッドの名前。名前で引くので、テストが差し替えたものも効く
    _HANDLERS = {
        LogParser.EVENT_NOT_OPTED_IN: "_on_not_opted_in",
        LogParser.EVENT_OPTED_IN: "_on_opted_in",
        LogParser.EVENT_REPLACEMENT: "_on_replacement_signal",
        LogParser.EVENT_ENRAGE: "_on_enrage_event",
        LogParser.EVENT_STUNNED: "_on_stunned_event",
        LogParser.EVENT_JOY: "_on_joy",
        LogParser.EVENT_MASTER_SWITCHED: "_on_master_switched",
        LogParser.EVENT_USER_AUTH: "_on_user_auth",
        LogParser.EVENT_PLAYER_JOINED: "_apply_player_event",
        LogParser.EVENT_PLAYER_LEFT: "_apply_player_event",
        LogParser.EVENT_SUS_PLAYER: "_on_sus_player",
        LogParser.EVENT_VERIFIED: "_on_verified",
        LogParser.EVENT_ROUND_START: "_on_round_start",
        LogParser.EVENT_KILLERS_SET: "_on_killers_set",
        LogParser.EVENT_YOU_DIED: "_on_you_died",
        LogParser.EVENT_REBORN: "_on_reborn",
        LogParser.EVENT_RESPAWN: "_on_respawn",
        LogParser.EVENT_PAGE_COLLECTED: "_on_page_collected",
        LogParser.EVENT_ROUND_OVER: "_on_round_over",
        LogParser.EVENT_VERIFIED_END: "_on_verified_end",
        LogParser.EVENT_KILLERS_UNKNOWN: "_on_killers_unknown",
        LogParser.EVENT_KILLERS_REVEALED: "_on_killers_revealed",
        LogParser.EVENT_JOINING: "_on_joining",
        LogParser.EVENT_ITEM_EQUIP: "_on_item_equip",
        LogParser.EVENT_LIVED: "_on_lived",
        LogParser.EVENT_PICKUP: "_on_pickup",
        LogParser.EVENT_DROP: "_on_drop",
    }

    def _process(self, line: str):
        st = self.st
        at = LogParser.log_time(line)
        if at is not None:
            st.log_now = at         # 判定はすべてこのログの時刻で行う
            if st.fog_no_object_deadline and at >= st.fog_no_object_deadline:
                self._check_fog_no_object()     # この行を読む前に（5秒までに出た行だけで）
        event = LogParser.parse(line)
        if not event:
            return

        if event.kind == LogParser.EVENT_NETWORK_OBJECT:
            self._on_network_object(event.player_name)
            return
        self._debug_event(event)
        name = self._HANDLERS.get(event.kind)
        if name is not None:
            getattr(self, name)(event)
        if event.kind in self._ROUND_NAME_EVENTS:
            self._announce_japanese()

    # ラウンドの種類の名前を読む行（日本語表示かどうかが分かる所）
    _ROUND_NAME_EVENTS = frozenset({
        LogParser.EVENT_ROUND_START, LogParser.EVENT_KILLERS_SET,
        LogParser.EVENT_KILLERS_UNKNOWN, LogParser.EVENT_KILLERS_REVEALED,
    })

    def _announce_japanese(self):
        """ラウンド名が日本語で来ていたら、窓ごとに 1 回だけ知らせる（アイテム自動取得が日本語の見本を使う）"""
        if LogParser.japanese_seen() and not self._said_japanese:
            self._said_japanese = True
            self._log("処理を日本語用に変更しました")

    def _on_replacement_signal(self, event):
        """置き換えテラーの合図（TerrorReplacement.SIGNALS）。どれも 知らせる → 差し替える。
        Evil Purple Foxy だけは音声と、霧でテラー不明なときの確定が付く"""
        flag = event.flag
        self._log(TerrorReplacement.signal(flag).announce)
        if flag == "foxy" and not self._hands_free():
            PlaySound.play_sound(self.cfg.voice_foxy, kind="foxy")
        self._mark_replacement(flag)
        if flag == "foxy":
            self._foxy_in_fog()

    def _foxy_in_fog(self):
        st = self.st
        if (st.round_type in GroupRound.FOG_ROUND_TYPES and not st.terror_ids
                and st.enrage_identified is None):
            # 霧でテラー不明のまま Evil Purple Foxy が出た。Evil Purple Foxy で確定する。
            # st.round_type は書き換えない（「Fog」の自爆指定が効かなくなる）。
            # オルタ枠であることは引数で伝える（焼き芋の判定が見る）
            st.fog_early_seq = st.round_seq     # 前倒し。焼き芋の霧の自爆は公開の行まで待つ
            self._on_killers([config.FOXY_ID],
                             GroupRound.FOG_ALTERNATE_ROUND_TYPE,
                             revealed=True)
            # 後から revealed が来ても判定し直さない（二重に自爆する）
            st.enrage_identified = config.FOXY_ID

    def _on_enrage_event(self, event):
        self._on_enrage(event.player_name)

    def _on_stunned_event(self, event):
        self._on_stunned(event.player_name)

    def _on_joy(self, event):
        """Joy の行。霧でテラー不明なら Joy で確定する"""
        if self._fog_terror_unknown():
            self._identify_fog_terror(config.JOY_ID, "Joy",
                                      "JOY WILL SOON AWAKEN")

    def _on_master_switched(self, event):
        """マスターの切り替え（OnMasterClientSwitched）"""
        st = self.st
        # 次のラウンドは連続N数の制約を無視して強制的に特殊(S)になる
        self.sequence.on_master_switched()
        if (st.fog_reading and st.early_read_tid is None
                and not st.early_read_void):
            # マスターの切り替えで全オブジェクトの同期が走ることがある。
            # 保留しないので、その最初の名前でその場で決めてしまわないように
            if self._may_show_fog_info():
                self._log("看破: マスターが切り替わりました → このラウンドの看破は使いません")
            st.early_read_void = True

    def _on_user_auth(self, event):
        """ログイン（自分の名前と usr_ID）。締め出しなら何も出さずに終わる（確認できないだけなら、
        動いている窓は止めない）。

        UID が前と違うとき（同じ VRChat のままアカウントを替えた。前が空で今回読めたときも含む）は、
        統計用の番号を前のアカウントのものから取り直す。サーバーの確認が通った（ALLOWED）ときだけ取りに行く
        （確認が通らない UID で番号を取らない・UID を画面のログに出さない）。通らなければ None のまま。
        同じ UID なら何もしない"""
        result = AccessCheck.enforce(event.user_id)
        st = self.st
        changed = event.user_id != st.local_user_id
        st.local_player_name = event.player_name
        st.local_user_id = event.user_id
        if changed:
            st.transformed_uid = None
            if result == AccessCheck.ALLOWED:
                self._start_transformed_uid_fetch()

    def _on_sus_player(self, event):
        """Sabotage の選出者"""
        st = self.st
        # 選出者は全員ぶん貯める。ROUND_START と同じ秒に来るので、
        # クリアは Verified Round End 側（ROUND_START では消さない）
        if event.player_name not in st.sus_players:
            st.sus_players.append(event.player_name)
        if self._same_player_name(event.player_name, st.local_player_name):
            if st.in_round and st.round_type == "Sabotage":
                if not self._not_joined():      # 参加していないラウンドでは失わず、止めない（依頼者 2026-11-19）
                    self._mark_sabotage_murder()
                    self._enter_round_freeze("Sabotage murder")     # 開始の後に分かった（手元のログには無い。EZ）
            else:
                st.pending_sabotage_murder = True
            self._log(f"Sus player一致: {event.player_name}")

    def _on_verified(self, event):
        """`Verified`（Begin の受理か、定期シグナル）"""
        st = self.st
        # `Verified` はBegin受理専用のログではない。定期シグナルでも同じ行が出る
        # （後ろの行では見分けられない）。見分けは VerifiedTracker（ログの時刻と、
        # 予定と重なった1回だけツールが直前に押したか）
        now = st.log_now
        pressed = (st.last_begin_press_at > 0 and time.time() - st.last_begin_press_at
                   <= config.BEGIN_PRESS_RECENT_SEC)
        phase_before = self._verified.last_periodic
        kind = self._verified.on_verified(now, pressed)
        if kind == VerifiedTracker.PERIODIC:
            due = self._verified.schedule_due
            # 予定と重なった1回は、本物の受理が重なっていても定期は出ている。後でラウンド開始が続いて
            # 本物と分かっても、位相は戻さない（戻すと次の予定を見失う。EP）
            self._ignored_verified = (now, now if due is not None else phase_before)
            if due is not None:
                self._debug(f"Verified: 予定（{datetime.fromtimestamp(due).strftime('%H:%M:%S')}）と重なりました → 定期"
                            + ("（ツールが直前に押していた）" if pressed else ""))
            self._debug_verified("無視（定期）")
            self._log("Verified を無視（定期シグナル）")
            return
        if kind == VerifiedTracker.IGNORE:
            # Begin は Verified Round End の後にしか押せない
            self._debug_verified("無視（Verified Round End より前）")
            self._log("Verified を無視（Verified Round End より前）")
            return
        off_schedule = False
        if not pressed and self._auto_begin_active():
            if phase_before is None:
                # ツールが Begin を押す窓で、ツールがまだ押していないのに来た → 定期
                # （起動直後で定期の位相を知らないと、Verified Round End の直後の定期を受理と取り違える）
                self._verified.mark_periodic(now)
                self._ignored_verified = (now, phase_before)
                self._debug_verified("無視（ツールがまだ押していない）")
                self._log("Verified を無視（ツールがまだ押していない → 定期）")
                return
            # 位相を知っていて予定（±TOL）に重ならない。定期は300秒に1回なので Begin
            # （背面でカーソルも外でも、連打の UseRight で押せていることがある）
            off_schedule = True

        # 本物として採用。Everything recieved が続くかで事後確認する
        st.pending_verified_time = now
        st.begin_done = True
        st.begin_accepted_at = time.time()      # 壁時計（log_now は読み取りの遅れが乗る。FR）
        self._debug_verified("受理（予定の外）" if off_schedule else "受理")
        self._log("✅ Connecting")
        # アイテムロスト中のBegin確認：装備済みなら遅延フリーズ解除
        if st.waiting_for_equip and st.item_id:
            st.waiting_for_equip = False
            self._start_daemon(self._release_equip_wait_after_delay, st.round_seq)
        # 速度検知そのものは Verified Round End 側で始めている（Verified は
        # 自分が Begin を押したときしか出ないので、他人がインマスだと来ない）。
        # 横移動だけはここ。自分の Begin が通った後なので、ボタンから離れても
        # Begin を押し損ねない。インマスでなければ来ないので判定も要らない。
        # 装備待ちの印は上で先に落とす。アイテム取得→Begin モードでは利用者が装備して
        # Begin を押すので、後に落とすと横移動が「アイテムロスト後」と見なされて見送られる
        # （依頼者 2026-11-19）。未装備のときは印が立ったままなので、今までどおり動かない
        if (st.instance_type in config.PRIVATE_LIKE_INSTANCES
                and SharedState.get_speed_detect()
                and not self._hands_free()
                and not st.speed_strafe_done):
            st.speed_strafe_done = True
            self._start_daemon(self._action.do_speed_strafe)

    def _on_round_start(self, event):
        """ラウンド開始"""
        st = self.st
        # 採用した Verified にラウンド開始が続いた＝Begin 由来で確定。
        # 位相は動かさない（定期ではなかったため）
        st.pending_verified_time = 0.0
        self._undo_ignored_verified()
        if st.is_continue_round:
            st.is_continue_round = False
            st.open_special_continue = False
            SharedState.continue_round_end(st)
        st.in_round                    = True
        st.round_seq                  += 1
        self._verified.on_round_start(st.log_now)
        st.round_start_time            = st.log_now   # この行の時刻（DB v1 の time）
        st.round_end_seen              = False
        st.round_type                  = event.round_type
        # FW: 全続行で Run を選んだ窓は、Run でリスポーンしない（ラウンド開始の時点のチェックで決める）
        run_continue = st.round_type == "Run" and self._is_all_continue_round()
        # 参加していないラウンド（直前に「Not opted in」を読んだ）。印はこの開始で使って下ろす（依頼者 2026-11-19）
        not_joined = st.not_opted_in_pending
        st.not_opted_in_pending = False
        if not_joined:
            st.not_joined_seq = st.round_seq
        if (st.round_type == "Run" and SharedState.get_run_respawn() and not run_continue
                and not not_joined):
            # リスポーン → 後ろへ → 正面を向く。private・OSC の窓かは中で見る
            self._start_daemon(self._action.do_run_respawn, st.round_seq)
        # moonが2回目以降かは on_round() でフラグが立つ前に見ておく
        st.moon_repeat                 = self.sequence.is_moon_repeat(
            event.round_type)
        self.sequence.on_round(event.round_type)
        st.terror_ids                  = []
        st.enrage_identified           = None
        st.map_id                      = event.map_id
        st.map_name                    = PhoneNotify.map_name_from_raw(event.raw_map)
        st.statistics_sent             = False
        st.statistics_quiet            = False
        # 人数はラウンド開始の瞬間のもの（テラーが決まるころには入退室で変わっているため、ここで覚える）
        st.round_players               = self._player_count()
        # テラーを持たないラウンドは、この行（開始）でテラー無しで送る。後から
        # Killers の行（ムーンの 0 0 0 など）が来ても送り直さない（statistics_sent）
        if ConnectDB.round_type_id(event.round_type) in config.NULL_TERROR_ROUND_IDS:
            self._send_null_terror_round()
        st.fog_reading                 = False
        st.early_read_hits             = {}
        st.early_read_tid              = None
        st.early_read_void             = False
        st.fog_object_seen             = False
        st.fog_no_object_deadline      = 0.0
        st.fog_no_object_dtm           = False
        st.fog                         = False
        st.begin_done                  = False
        st.begin_accepted_at           = 0.0
        st.speed_round_kind            = ""
        st.speed_probe_done            = False
        st.speed_strafe_done           = False
        st.glorbo_afk                  = False
        st.begin_move_done             = False
        # 速度検知フリーズは種別に関わらずここで必ず解除する。
        # Punishedの正規の解除条件であると同時に、アイテムを取らないまま
        # ラウンドが始まった8 Pagesの保険でもある（無いと全窓が永久に止まる）。
        # ラウンド突入フリーズも、種別を判定する前に必ず解除する。
        # 死亡せずに終わった場合（生存・切断など）の永久フリーズを防ぐ保険。
        self._release_speed_and_round_freezes("ラウンド開始")
        st.is_open_special_round_round = False
        st.all_continue_round          = False
        st.after_round_over            = False     # 音量の分類（FH）
        st.item_id_at_round_start      = st.item_id
        st.item_lost_announced         = False
        st.item_lost_this_round        = False
        st.randomizer_item_changed     = False
        st.died_this_round             = not_joined
        st.lived_this_round            = False
        st.item_equipped_after_death   = False
        st.sabotage_murder_this_round  = (
            st.round_type == "Sabotage" and st.pending_sabotage_murder and not not_joined
        )
        st.pending_sabotage_murder     = False
        for flag in TerrorReplacement.flags():
            setattr(st, flag, False)
        # アイテムロスト中にラウンドが始まったらフリーズ解除
        # （has_item=Falseのまま → 次のVerified Round Endで再フリーズ）
        if not self._auto_begin_active() and (st.waiting_for_equip or st.equip_freeze_held):
            # ツールが Begin を押さない窓: 装備待ちのまま・装備後の猶予の間でもすぐ外す
            held = st.equip_freeze_held
            st.waiting_for_equip = False
            SharedState.equip_freeze_end(st)
            if held:
                self._log("ラウンド開始 → 装備待ちフリーズ解除")
        elif st.waiting_for_equip:
            st.waiting_for_equip = False
            SharedState.equip_freeze_end(st)
            self._log("一時的にアイテムロストフリーズを解除")

        # 参加していないラウンドはアイテムを失わない（所持の追跡も変えない）
        if not not_joined:
            if (st.round_type in config.ITEM_SWAP_ROUNDS and st.held_item_id
                    and st.held_item_id not in st.brought_item_ids):
                # 差し替えで持ち込んだアイテム（このラウンドで必ずロストする）。終わった後は元のアイテムを取りに行く
                st.brought_item_ids = st.brought_item_ids + [st.held_item_id]
            if st.sabotage_murder_this_round:
                self._mark_item_lost("Sabotageマーダー開始: アイテムロスト")
            elif self._round_start_loses_item():
                self._mark_item_lost(f"{st.round_type}: ラウンド開始時にアイテムロスト")
            held_reason = self._held_item_round_start_loss(st.round_type,
                                                           st.sabotage_murder_this_round)
            if held_reason:
                self._lose_held_item(held_reason)

        if not_joined:
            # 自爆・AFK 回避・突入フリーズ・Run の全続行・ラウンド開始のアイテムロストをしない
            self._log(f"開始: {st.round_type}")
            self._log(NOT_JOINED_LINE)
            self._debug("[状態] Not opted in の次のラウンド → 自爆・AFK 回避・突入フリーズ・ラウンド開始のアイテムロストをしない")
            return

        # 指定ラウンドに突入したら全窓を止める
        self._enter_round_freeze(self._round_freeze_name())
        # ツールが自爆しないラウンドの AFK 回避（EZ）。自爆するかはまだ分からないので、見張りの中で見る
        self._start_daemon(self._action.do_afk_watch, st.round_seq)

        if st.round_type == "Run":
            st.is_continue_round = False
            st.open_special_continue = False
            if run_continue:
                self._log("Round: Run 【全続行（リスポーンしない）】")
                self._clear_stale_continue_round()      # ("continue_rounds",) の経路と同じ後始末
                # 音量は Run のまま「その他」（WindowVolume が Run を先に返す。依頼者 2026-10-17）
                st.all_continue_round = True
                self._notify_phone(PhoneNotify.KIND_ALL_CONTINUE)
            else:
                self._log(f"Round: {st.round_type} 【死亡待ち・アイテム購入予定】")
            return

        if st.round_type == "Fog":
            # 既定では他窓を止めない。止めたいなら突入フリーズで Fog を選ぶ
            # （上の一般の経路で張られる）。
            # is_continue_round と continue_round_start(st) は必ずセットで外す。
            # 片方だけ残すと、判明時に continue_round_end(st) が自分の足して
            # いない分を引き、別の窓の本物の続行フリーズを解除してしまう
            # 突入フリーズで Fog を選んでいれば、上で鳴らしている（二重にしない）
            if (config.ANNOUNCE_FOG_ON_ENTRY and not self._hands_free()
                    and "Fog" not in self.cfg.freeze_rounds):
                PlaySound.play_sound(self.cfg.voice_fog, kind="fog")
            self._log(f"開始: {st.round_type}")
            return

        self._log(f"開始: {st.round_type}")

    def _on_killers_set(self, event):
        """テラーが決まった（Killers have been set）"""
        st = self.st
        # 特殊ラウンドを経験したら3勝扱い。3クラ前にも出る Twilight は1回目は
        # 数えず、2回目で（過去のログの1回と監視中の1回も2回目）
        proof = None
        if st.round_type in config.OPEN_SPECIAL_ROUND_NOT_PROOF:
            if st.twilight_round_seq != st.round_seq:
                st.twilight_round_seq = st.round_seq
                st.twilight_count += 1
                if st.twilight_count >= 2:
                    proof = f"{st.round_type} 2回目"
        elif st.round_type in config.SPECIAL_ROUND:
            proof = st.round_type
        if proof is not None:
            if (st.open_special_round_wins < self._unlock_target()
                    and self._cancel_afk()):
                self._log(f"特殊ラウンド（{proof}）を経験したので{self._unlock_target()}勝扱い"
                          f" → {self._after_unlock_text('以降のDTM/Waldoはスキップします')}")
            st.open_special_round_wins = config.OPEN_SPECIAL_ROUND_TARGET_WINS
        if not (st.round_type == "Alternate" and event.round_type == "Classic"):  # AF期間中は極まれに偽Classicがある
            st.round_type = event.round_type
        st.utils_anchor_seq = st.round_seq          # Utils の判定を待ち始めてよい（EB）
        st.fog_early_seq = -1                       # Killers の行が来た。前倒しの待ちは終わり
        st.utils_anchor_time = st.log_now or time.time()
        self._on_killers(self._own_killer_ids(event.terror_ids or [], st.round_type), st.round_type, revealed=False)

    def _own_killer_ids(self, log_ids, round_type: str) -> list[int]:
        """ゲームのログのテラーの番号 → ツールの独自の番号（入口はここだけ。ここから先はすべて独自の番号）。
        表に無い番号も落とさず流す（名前は `#番号`。統計・DB にも残る）。debug.log には番号ごとに 1 回だけ書く"""
        own = TerrorIds.from_log(log_ids, round_type, self.st.round_type)
        for tid in own:
            if TerrorIds.row(tid) is None:
                TerrorIds.report_unknown(tid)
        return own

    def _on_you_died(self, event):
        """死亡"""
        st = self.st
        # 長押しの終わり際の死亡も拾う（_skip_time は長押しの開始時）
        if st._skip_time > 0 and (time.time() - st._skip_time) <= (
                SharedState.get_suicide_hold_sec() + config.SUICIDE_CONFIRM_SEC):
            self._log("✅ 自爆成功")
            st._skip_time = 0.0
        # Maxwell は、手に持ったまま死ぬと無くなる（復活しても消費される）。自爆かどうかは見ない。
        # 自爆の前や最中に手放せば無くならないので、死亡の行を読んだ時点で手に持っているかで決める
        # （依頼者 2026-11-19。追跡がまだ無い間は何もしない）
        tracker = st.item_use
        if (st.in_round and tracker is not None
                and ItemUse.norm(tracker.held_name()) == config.MAXWELL_LOG_NAME):
            self._mark_item_lost("Maxwell を持って死亡: アイテムロスト")
            self._lose_held_item(HELD_LOST_DEATH)
        self._mark_out_of_round("死亡")
        if st.round_type == "Run":
            self._mark_item_lost("Run死亡: アイテムロスト")
            self._lose_held_item(HELD_LOST_RUN_DEATH)
        self._drop_when_round_ends("死んだ")

    def _mark_out_of_round(self, label: str):
        """このラウンドではもう生きて動いていない、の後始末（HA。死亡とラウンド中のリスポーンで共有する）。
        AFK 回避・DTM/Waldo と Glorbo の AFK 解除ループ・このラウンドの自爆が見る印を立て、
        続行フリーズとラウンド突入フリーズの解除を予約する。label は何から数えたか（"死亡" か "リスポーン"）"""
        st = self.st
        st.died_this_round = True
        self._action.wake_skip_hold()       # 自爆の長押しをその場で離す（2026-11-17）
        st.item_equipped_after_death = False
        st.is_open_special_round_round = False
        st.glorbo_afk = False
        # 続行ラウンドのフリーズは死亡から少し置いて解除する。
        # 猶予中に利用者が視点を合わせられるようにするため。
        # 死亡の予約の引数は今までどおり（番号・復活番号）。ラベルは死亡でないときだけ足す
        said = () if label == "死亡" else (label,)
        # 続行フリーズを張っている窓は、設定 ON なら RoundOver まで保つ（依頼者 2026-11-19）。
        # ほかの窓を止めない続行（DTM/Waldo）は、今までどおり死亡から数えて落とす
        hold_to_round_end = (st.continue_freeze_held
                             and SharedState.get_continue_restore_at_round_end())
        if st.is_continue_round and not hold_to_round_end:
            self._start_daemon(self._release_continue_freeze_after_delay,
                               st.round_seq, st.reborn_seq, *said)
        if st.round_freeze_held:
            self._start_daemon(self._release_round_freeze_after_delay,
                               st.round_seq, st.reborn_seq, *said)

    def _release_speed_and_round_freezes(self, label: str):
        """この窓が張っている速度検知フリーズ・ラウンド突入フリーズを外す（張っていなければ何もしない）。
        label は何から数えたか（ラウンド開始・インスタンス移動など。画面のログの頭になる）"""
        st = self.st
        if st.speed_freeze_held:
            st.speed_freeze_kind = ""
            SharedState.speed_freeze_end(st)
            self._log(f"{label} → 速度検知フリーズ解除")
        if st.round_freeze_held:
            SharedState.round_freeze_end(st)
            self._log(f"{label} → ラウンド突入フリーズ解除")

    def _abandon_round(self, label: str) -> bool:
        """この窓のラウンドを「終わった」として片づける（インスタンスを抜けた・VRChat の窓が消えた）。
        ログ監視のスレッドで呼ぶ。続行・突入・速度検知・装備待ちのフリーズを全部外して、ほかの窓を止め続けない。
        まだ送っていないそのラウンドの統計は送らない（Killers の行で送り済みの分は取り消さない）。
        何も無いとき（最初の入室など）は何も言わず、2 回続けて呼んでも二重にならない。
        label は何から数えたか。ラウンドの途中だった・フリーズを張っていたなら True"""
        st = self.st
        had_round = st.in_round
        held = bool(st.is_continue_round or st.continue_freeze_held or st.speed_freeze_held
                    or st.round_freeze_held or st.equip_freeze_held)
        # 自分の窓のスレッドを先に止める。番号を見ている遅れた予約・AFK 回避・連打・押し直し・取得などがこれで止まる
        st.in_round = False
        st.round_seq += 1
        # 参加していないラウンドの印・リスポーンのアイテムの案内待ちも外す（依頼者 2026-11-19）
        st.not_opted_in_pending = False
        st.respawn_item_pending = False
        # 統計: 送っていない分は送らない（遅れて送る予約・RoundOver・Verified Round End も、これで送らない）
        st.statistics_sent = True
        st.terror_ids = []
        # ラウンドの印
        st.round_type = ""
        st.sus_players = []
        st.pending_sabotage_murder = False
        st.sabotage_murder_this_round = False
        st.fog = False
        st.fog_reading = False
        st.early_read_hits = {}
        st.fog_no_object_deadline = 0.0
        st.all_continue_round = False
        st.after_round_over = True
        st.is_open_special_round_round = False
        st.glorbo_afk = False
        # Begin の受理の印
        st.begin_done = False
        st.begin_accepted_at = 0.0
        st.round_end_seen = False
        st.pending_verified_time = 0.0
        st.begin_move_done = False
        st.speed_probe_done = False
        st.speed_strafe_done = False
        st.speed_round_kind = ""
        self._ignored_verified = None
        if had_round:
            self._log(f"{label} → ラウンドの途中でした。終わったものとして片づけます"
                      "（このラウンドの統計は送りません）")
        if had_round or held:
            # 続行・突入で始めた録画は、ここで止める（RoundOver の処理と同じ呼び方）
            Recorder.on_round_over(self.window_idx)
        # フリーズを解く。ほかの窓を起こすのは最後（印を全部戻してから）
        # 続行: 解くと窓の位置を戻す処理（after_continue_round）も呼ばれる（SharedState の続行フリーズの終わりの合図）
        had_continue_freeze = st.continue_freeze_held
        self._clear_stale_continue_round()
        if had_continue_freeze:
            self._log(f"{label} → 続行ラウンドのフリーズ解除")
        # RoundOver が来ないまま終わった（インスタンス移動・窓が消えた）ので、窓はここで戻す
        if SharedState.get_continue_restore_at_round_end():
            self._start_daemon(self._action.restore_continue_window_now)
        self._release_speed_and_round_freezes(label)
        equip_held = st.equip_freeze_held
        st.waiting_for_equip = False
        SharedState.equip_freeze_end(st)
        if equip_held:
            self._log(f"{label} → 装備待ちフリーズ解除")
        return had_round or held

    def _check_window_alive(self):
        """VRChat の窓が消えた（落ちた・閉じた）かを、config.WINDOW_ALIVE_CHECK_SEC ごとに見る。消えたのを最初に
        見た 1 回だけ、そのラウンドを片づける。立ち上げ直した VRChat には付き直さない（今と同じ）。
        window_alive を渡されていない監視は何も見ない。調べて例外が出たら「ある」と見なす"""
        if self._window_alive is None or self._window_gone:
            return
        now = time.monotonic()
        if (self._window_checked_at is not None
                and now - self._window_checked_at < config.WINDOW_ALIVE_CHECK_SEC):
            return
        self._window_checked_at = now
        try:
            alive = bool(self._window_alive())
        except Exception:
            DebugLog.exception("LogMonitor._check_window_alive")
            return
        if alive:
            return
        self._window_gone = True
        try:
            self._abandon_round("VRChat の窓が消えた")
        except Exception:
            DebugLog.exception("LogMonitor._check_window_alive")        # 片づけに失敗しても監視のループは続ける
        self._log("⚠ VRChat の窓が見つかりません（落ちた・閉じた）→ この窓のラウンドを片づけました")

    def _on_reborn(self, event):
        """猫（Maxwell）で復活した。直前の死亡を取り消し、猫を消費したのでアイテムロストにする。

        死亡の行（You died.）と同じ秒に来る。ラウンドの外なら何もしない。
        """
        st = self.st
        if not st.in_round or self._not_joined():       # 参加していないラウンドは復活しない（依頼者 2026-11-19）
            return
        st.reborn_seq += 1      # 死亡で予約した解除（続行・ラウンド突入）がこれを見て、しないと決める
        st.died_this_round = False
        if st.dropped_round_seq == st.round_seq:
            st.dropped_round_seq = -1   # 死んだので落とす、をこのラウンドでもう一度使えるようにする
        self._debug("猫消費 → 死亡を取り消し")
        self._mark_item_lost(f"{HELD_LOST_REBORN}: アイテムロスト")
        self._lose_held_item(HELD_LOST_REBORN)

    def _on_respawn(self, event):
        """リスポーン（ラウンド中ならアイテムロスト＋死亡とほぼ同じ扱い。HA）。
        自爆成功の判定・Run のロストの二重書き・ラウンド終わりのアイテムを落とす処理は、死亡だけがする"""
        st = self.st
        st.respawn_seen_seq += 1        # Run のリスポーン（ActionExecutor.do_run_respawn）が待つ
        had_item = bool(st.item_id or st.held_item_id)
        if st.in_round and not self._not_joined():
            self._mark_item_lost("リスポーン: アイテムロスト")
            self._lose_held_item(HELD_LOST_RESPAWN)
            self._debug("リスポーン → 死亡と同じ扱い")
            self._mark_out_of_round("リスポーン")
        elif had_item:
            # ロビー・参加していないラウンドのリスポーン（依頼者 2026-11-19）。ツールが押した分（店の後・Begin のやり直し）も同じ。
            # アイテムが外れるので、ロストにして、次の「opted in」の行で案内する（ラウンドの外で来たときだけ。
            # ラウンドが始まってから来たら RoundOver の今の経路で案内する）
            self._mark_item_lost("リスポーン: アイテムロスト")
            self._lose_held_item(HELD_LOST_RESPAWN)
            if not self._hands_free():
                st.respawn_item_pending = True
                self._debug("[状態] リスポーンでアイテムが外れました → opted in の行で案内します")

    def _on_not_opted_in(self, event):
        """「Not opted in. Not joining this round.」: 次のラウンドに参加しない（開始の行の直前に出る）。
        開始の行（_on_round_start）で使って下ろす（依頼者 2026-11-19）"""
        self.st.not_opted_in_pending = True
        self._debug("[状態] Not opted in → 次のラウンドには参加しません")

    def _on_opted_in(self, event):
        """「opted in」（リスポーンの約 3 秒後。参加に戻る）。リスポーンでアイテムが外れていて、ラウンドの外で
        来たら、今のアイテムロストの案内（前面化・音声・全窓フリーズ。解除は装備）をここで出す。
        ラウンドが始まってから来たら何もしない（RoundOver の今の経路で案内する）。参加していないラウンドは
        取り消さない（依頼者 2026-11-19）。ツールが Begin を押さない回で自動取得できる窓は、案内せず
        取りに行く（2026-11-20。fetch_after_lobby_respawn）"""
        st = self.st
        if not st.respawn_item_pending or st.in_round:
            return
        st.respawn_item_pending = False
        if st.item_id or self._hands_free():
            return      # 先に装備した・放置モードは案内しない
        begin_target = self._action.item_fetch_target()
        if begin_target and not self._begin_skipped():
            return      # 自動取得の窓（Begin の後に取りに行く）は案内しない
        if st.waiting_for_equip and st.equip_freeze_held:
            return      # もう案内している（RoundOver・Verified Round End の経路が先に来た）
        if self._action.item_fetch_target("spawn"):
            # ツールが Begin を押さない回（2026-11-20）: 案内せず、後ろへ下がって正面を向いてから店へ取りに行く。
            # 向けない・条件が変わったときだけ、下の今の案内を出す（_give_respawn_item_notice）
            st.item_lost_announced = False      # 取りに行くときの音を鳴らす（同じラウンドの番号で前に鳴っていても）
            st.waiting_for_equip = True
            self._log("リスポーンでアイテムが外れました → 取りに行きます")
            self._start_daemon(self._action.fetch_after_lobby_respawn, st.round_seq,
                               self._give_respawn_item_notice)
            return
        if begin_target:
            return      # Begin を押さない回に当たったが、spawn の道が使えない窓は今までどおり案内しない
        self._give_respawn_item_notice()

    def _give_respawn_item_notice(self):
        """リスポーンでアイテムが外れたことの案内（前面化・音声・全窓フリーズ。解除は装備）"""
        st = self.st
        st.respawn_notice_seq = st.round_seq
        st.item_lost_announced = False      # 同じラウンドの番号で前に鳴っていても鳴らす
        st.waiting_for_equip = True
        self._log(RESPAWN_ITEM_NOTICE)
        self._action._attend_to_item_loss()

    def _on_page_collected(self, event):
        """8 Pages のページ取得"""
        st = self.st
        if self._page_loses_held_item(st.round_type, st.held_item_id):
            # 開始時にロスト扱いにした後でロビーで装備し直したアイテムも、ここでなくなる。
            # ロストの案内の記録（item_id）も合わせてロスト扱いにする（依頼者 2026-11-20。
            # 表示だけ「なし」になり、ラウンド終了の案内が出なかった）。
            # 装備し直していない（item_id が 0）ときは開始時のロストのままなので、何も足さない。
            # _mark_item_lost は所持の記録から last_lost_item_id を決めるので、先に呼ぶ
            if st.item_id:
                self._mark_item_lost(f"{st.round_type}: ページ取得でアイテムロスト")
            self._lose_held_item(HELD_LOST_PAGE)

    def _on_round_over(self, event):
        """RoundOver"""
        st = self.st
        if st.not_opted_in_pending:
            # 開始の行が来ないまま終わった（依頼者 2026-11-19）
            st.not_opted_in_pending = False
            self._debug("[状態] Not opted in の後にラウンド開始が来ませんでした → 印を下ろします")
        # 続行の後に Begin を押さないかは、印を消す前に決める（全続行の印はこの 4 行下で消える）
        if self._skip_begin_after_continue():
            st.begin_skipped_seq = st.round_seq
        st.in_round = False
        st.begin_move_done = False      # 次の Begin 前の移動はこれから
        # 音量の分類は RoundOver で今の決まりに戻す（FH）。全続行も Verified Round End まで待たない
        st.all_continue_round = False
        st.volume_hold = None
        st.after_round_over = True
        self._verified.on_round_over(st.log_now)
        if self._action.chase_stop():
            self._log("チェイス停止（ラウンド終了）")
        st.fog_reading = False          # 公開前に終わった霧は答え合わせできない
        st.early_read_hits = {}
        st.fog_no_object_deadline = 0.0
        # 録画は RoundOver から少し後で止める（続行中でなければ何もしない）
        Recorder.on_round_over(self.window_idx)
        # 続行ラウンドの窓位置リセットは RoundOver から数える（依頼者 2026-11-18。
        # OFF の窓は今まで通り、続行フリーズが外れた瞬間＝死亡から数えて戻す）
        if SharedState.get_continue_restore_at_round_end():
            self._start_daemon(self._action.restore_continue_window_at_round_end, st.round_seq)
        # Begin待ちの起点。実処理は Verified Round End 側で走るが、
        # 待ち時間はこの時刻から数える（RoundOver→Round End は実測約13秒）。
        st.round_over_time = time.time()
        # 続行フリーズの解除を予約する。
        # - RoundOver は死亡・生存のどちらでも来るので、ここで予約すれば取りこぼさない
        #   （生き残ったときに予約が無いと、Verified Round End の保険まで他窓が止まる）
        # - 設定「フリーズと窓位置はラウンド終了まで」が ON の窓では、死亡側は予約しないので、ここが本番になる
        #   （依頼者 2026-11-19）
        # - OFF の窓では死亡側が先に解除しているので、ここでは continue_freeze_held が偽になっていて何もしない
        if st.continue_freeze_held:
            self._start_daemon(self._release_continue_freeze_after_delay,
                               st.round_seq, None, "ラウンド終了")
        if self._waiting_for_terror_replacement():
            self._send_round_statistics_once()
        if RoundDecision.selectable_round_name(st.round_type) == "Fog":
            self._send_unknown_fog_round()
        # 押さないラウンドは、ツールが Begin を押さない窓（自動Begin OFF など）と同じ経路で案内する
        # （依頼者 2026-11-18。RoundOver で前面化・音声・全窓フリーズ、解除は装備だけ）
        announce_on_round_over = not self._auto_begin_active() or self._begin_skipped()
        if (announce_on_round_over and not self._hands_free()
                and not self._item_begin_mode_active()):
            round_lost_item = self._round_lost_item()
            if self._round_item_warning():
                if round_lost_item:
                    st.item_id = 0
                st.waiting_for_equip = True
            elif not st.item_id:
                st.waiting_for_equip = True
        # リスポーンでアイテムが外れたことを opted in の行で案内済みなら、ここでは案内しない（二重にしない。
        # 装備待ちは続ける。依頼者 2026-11-19）
        notice_given = st.respawn_notice_seq == st.round_seq
        if (st.waiting_for_equip and announce_on_round_over and not self._hands_free()
                and not self._item_begin_mode_active()):
            # ツールが Begin を押さない窓（グループ・public・自動Begin OFF・続行の後）でも装備待ちで
            # 全窓を止める（前面化・音声1回）。解除は装備（猶予の後）かラウンド開始の早い方
            st.respawn_item_pending = False
            if notice_given:
                self._log("RoundOver（リスポーンで外れたアイテムは案内済み・装備待ち）")
            elif self._action.item_fetch_target("spawn"):
                # ツールが Begin を押さない回の自動取得（2026-11-20）: 案内せず、Begin 前の移動を始める頃に
                # リスポーン位置から店へ取りに行く
                self._log("RoundOver 【⚠ アイテムロスト → 取りに行きます】")
                self._start_daemon(self._action.fetch_after_round_without_begin, st.round_seq)
            else:
                self._action._attend_to_item_loss()
                self._log("RoundOver 【⚠ アイテムロスト → 全窓フリーズ（装備かラウンド開始で解除）】")
        if (self._item_begin_mode_active()
                and self._round_item_warning() and not self._hands_free()):
            # アイテム取得→Begin モード。RoundOver の時点でもう分かっている
            # （ロストは死亡などラウンド中に立つ）ので、ここで済ませる
            if self._round_lost_item():
                st.item_id = 0
            st.waiting_for_equip = True
            st.respawn_item_pending = False
            if notice_given:
                self._log("RoundOver（リスポーンで外れたアイテムは案内済み・装備待ち）")
            else:
                # このモードでは自動取得を動かさない（item_fetch_target が None）
                self._action._attend_to_item_loss()
                self._log("RoundOver 【⚠ アイテムロスト → 全窓フリーズ開始】")
        # アイテムを落とすのは死んだ・生き残ったとき（EU。_drop_when_round_ends）。RoundOver では落とさない
        # Begin移動はここを起点に待つ。クリックとアイテムロスト通知は
        # Verified Round End を待ってから行う（RoundOver時点だと
        # 続行ラウンド中の可能性があり、音声が邪魔になるため）。
        if self.cfg.auto_begin and not self._begin_skipped():
            self._start_daemon(self._action.do_after_round)
        elif self._begin_skipped():
            self._log("続行ラウンドの後 → Begin は押しません（設定「続行の後は自動Beginしない」）")

    def _remember_origin_item(self):
        """8 Pages・Punished の後に取りに行く「元のアイテム」を覚える（Verified Round End の行で）。
        差し替えのないラウンドで持っていたアイテム。持っていなければ、取りに行く予定だったアイテム
        （ただし、差し替えで持ち込んだものは元ではない）。8 Pages・Punished の回では変えない。
        元が決まったら、持ち込んだアイテムの記録は空にする"""
        st = self.st
        if st.round_type in config.ITEM_SWAP_ROUNDS:
            return
        origin = 0
        if st.item_id and st.held_item_id:
            origin = st.held_item_id
        elif (not st.item_id and st.last_lost_item_id
              and st.last_lost_item_id not in st.brought_item_ids):
            origin = st.last_lost_item_id
        if not origin:
            return
        st.origin_item_id = origin
        st.brought_item_ids = []
        self._debug(f"[状態] 元のアイテム: {ItemCatalog.label(origin, config.ITEMS)}")

    def _on_verified_end(self, event):
        """Verified Round End（Begin を押せる）"""
        st = self.st
        self._verified.on_round_end_verified(st.log_now)
        self._remember_origin_item()
        # 選出者のクリアはここ。ROUND_START でやると、同じ秒に先に積まれた
        # Sus player を消してしまう（ログ上は Sus player の方が前に来る）
        st.sus_players = []
        st.all_continue_round = False       # 全続行の音量はここまで（EZ。続行の保険と同じ所）
        if self._waiting_for_terror_replacement():
            self._send_round_statistics_once()
        if st.is_continue_round:
            # 通常は RoundOver で解除済み。ここは取りこぼしの保険。
            st.is_continue_round = False
            st.open_special_continue = False
            SharedState.continue_round_end(st)
            self._log("続行ラウンド終了 → ほかの窓のフリーズ解除（保険）")
        round_lost_item = self._round_lost_item()
        round_item_warning = self._round_item_warning()
        # リスポーンでアイテムが外れたことを opted in の行で案内済みなら、ここでは案内しない（二重にしない。
        # 装備待ちは続ける。依頼者 2026-11-19）
        notice_given = st.respawn_notice_seq == st.round_seq
        if not self._hands_free():
            if notice_given and (round_item_warning or not st.item_id):
                if round_lost_item:
                    st.item_id = 0
                st.waiting_for_equip = True
                self._log("ラウンド終了（リスポーンで外れたアイテムは案内済み・装備待ち）")
            elif round_item_warning:
                if round_lost_item:
                    st.item_id = 0
                if not self.cfg.auto_begin and not st.waiting_for_equip:
                    self._log("ラウンド終了 【⚠ アイテムロスト → RoundOver時に通知予定】")
                elif self._item_begin_mode_active():
                    # アイテム取得→Begin モードの前面化・フリーズ・音声は
                    # RoundOver の _attend_to_item_loss() で済ませている。
                    # ここでは何も出さない（ログだけ）
                    st.waiting_for_equip = True
                    self._log("ラウンド終了 【⚠ アイテムロスト → 全窓フリーズ中】")
                else:
                    st.waiting_for_equip = True
                    if self._action.item_fetch_target("spawn"):
                        self._log("ラウンド終了 【⚠ アイテムロスト → 店へ取りに行きます（Begin は押しません）】")
                    else:
                        self._log("ラウンド終了 【⚠ アイテムロスト → Begin が通ったら"
                                  + ("取りに行く】" if self._action.item_fetch_target() else "フリーズ】"))
            elif not st.item_id:
                if not self.cfg.auto_begin and not st.waiting_for_equip:
                    self._log("ラウンド終了 【⚠ アイテム未回収 → RoundOver時に通知予定】")
                else:
                    st.waiting_for_equip = True
                    if self._action.item_fetch_target("spawn"):
                        self._log("ラウンド終了 【⚠ アイテム未回収 → 店へ取りに行きます（Begin は押しません）】")
                    else:
                        self._log("ラウンド終了 【⚠ アイテム未回収 → Begin が通ったら"
                                  + ("取りに行く】" if self._action.item_fetch_target() else "フリーズ】"))
            else:
                self._log("ラウンド終了")
        else:
            if round_item_warning:
                if round_lost_item:
                    st.item_id = 0
                if not self.cfg.auto_begin:
                    st.waiting_for_equip = True
                # auto_begin時の通知は ActionExecutor がBeginクリック直前に行う
            self._log("ラウンド終了")
        if st.waiting_for_equip:
            # ここまでの経路で案内する（案内は Begin が通った後など）ので、opted in の行では案内しない。
            # 案内を RoundOver に回した窓（自動Begin OFF で装備待ちが立っていない）は、まだ案内していないので
            # 立てたままにして、ロビーで opted in が来たら案内する（依頼者 2026-11-19）
            st.respawn_item_pending = False
        if self.cfg.announce_intermission and not self._hands_free():
            PlaySound.play_sound(self.cfg.voice_intermission, kind="intermission")
        st.round_end_seen = True   # Beginのクリック待ちを解除する合図
        self._start_speed_probe()

    def _on_killers_unknown(self, event):
        """テラー不明（霧など）"""
        st = self.st
        st.fog = True
        st.round_type = event.round_type or "Fog"
        # 看破の行を読むのはここから公開/RoundOver まで
        st.fog_reading = (config.FOG_EARLY_READ_ENABLED
                          and self.early_read_capable)
        # 看破できる起動なら、5秒たっても objects の名前が出なければ DTM（ログの時刻で見る）
        if st.fog_reading and config.FOG_NO_OBJECT_DTM_ENABLED and st.log_now:
            st.fog_no_object_deadline = st.log_now + config.FOG_NO_OBJECT_DTM_SEC
        self._log("テラー不明 → revealed待ち")
        if self._hands_free():
            if st.round_type == "8 Pages":
                # 8 Pages はテラーが出るまで自爆できない（debug.log: 開始時の3回は
                # 1度も死なず、テラーが出た後はほぼ成功）。出た後の判定で自爆する
                self._log(f"開始: {st.round_type} 【放置モード→テラーが出てから自爆】")
            elif self._not_joined():
                # 参加していないラウンドは自爆しない（依頼者 2026-11-19）
                self._log(f"開始: {st.round_type} 【放置モード→即自爆】{NOT_JOINED_SKIP_NOTE}")
            else:
                self._log(f"開始: {st.round_type} 【放置モード→即自爆】")
                self._start_daemon(self._action.do_skip)
        else:
            self._apply_all_continue_while_unknown()

    def _apply_all_continue_while_unknown(self):
        """テラー不明のうちに、全続行と決まっているラウンドは音量を「全続行」にする（干し芋の Fog・8 Pages など。
        テラーが分かるまで待つと、その間ずっと「その他」の音量になる）。決まりはテラーが分かったときの判定と
        同じで、続行リストにあるテラーなら、そのときに普通の続行ラウンドに上がる。放置モードは呼ばない（即自爆のまま）"""
        st = self.st
        if st.instance_type in GroupRound.GROUP_INSTANCES:
            if not GroupRound.is_all_continue_regardless_of_terror(
                    st.instance_type, st.round_type, moon_repeat=st.moon_repeat,
                    skip_moons={name for name in self.cfg.skip_rounds if name in GroupRound.MOONS},
                    continue_moons={name for name in self.cfg.continue_rounds if name in GroupRound.MOONS}):
                return
            text = f"グループ判定: {st.round_type} 【{self._all_continue_label()}】"
        elif self._is_all_continue_round():
            text = f"ラウンド指定で続行: {st.round_type}"
        else:
            return
        if self._not_joined():
            # 参加していないラウンド: 行だけ出し、後の判定で重ねて出さない。印・通知・続行の後始末はしない
            # （依頼者 2026-11-19）
            self._log(text + NOT_JOINED_NOTE)
            st.all_continue_early_seq = st.round_seq
            return
        self._clear_stale_continue_round()
        self._log(text)
        st.all_continue_round = True
        st.all_continue_early_seq = st.round_seq
        self._notify_phone(PhoneNotify.KIND_ALL_CONTINUE)

    def _on_killers_revealed(self, event):
        """霧のテラーが公開された"""
        st = self.st
        st.fog_reading = False
        st.fog_no_object_deadline = 0.0
        st.utils_anchor_seq = st.round_seq          # 本当に明かされた。Utils はここから判定する（EB）
        st.fog_early_seq = -1                       # 公開の行が来た。前倒しの待ちは終わり
        st.utils_anchor_time = st.log_now or time.time()
        own = self._own_killer_ids(event.terror_ids or [], event.round_type)
        self._on_killers(own, event.round_type, revealed=True)
        # 答え合わせは公開の後（食い違いの警告はもう出してよい）
        self._check_early_read(own)
        self._check_no_object_dtm(own)

    def _on_joining(self, event):
        """インスタンスに入った"""
        st = self.st
        # 表示言語はインスタンスを抜けないと変えられない。入り直したので、日本語かどうかを見直す
        LogParser.forget_japanese()
        self._said_japanese = False
        st.item_use.reset("インスタンス移動")
        # インスタンスを移動するとアイテムは消える（依頼者）
        self._lose_held_item(HELD_LOST_INSTANCE)
        st.last_lost_item_id = 0                # 前のインスタンスでロストした分は取りに行かない
        st.origin_item_id = 0                   # 元のアイテムも前のインスタンスのもの
        st.brought_item_ids = []
        st.origin_equip_pressed = 0
        # 移った先ではラウンド開始がすぐ来るとは限らない。ラウンドの途中だったなら終わったものとして片づけ、
        # 全窓を止め続けない（続行・突入・速度検知・装備待ちのフリーズを外す。Begin を押す窓の装備待ちも）
        self._abandon_round("インスタンス移動")
        st.instance_id = event.instance
        st.instance_type = self._parse_instance_type(event.suffix)
        st.instance_access = LogParser.instance_access(event.suffix)
        self._enter_world(event.world)
        self._action.refresh_hold_blocks()
        if not self._action.can_operate() and self._action.chase_stop():
            self._log("チェイス停止（プライベートのインスタンスではなくなりました）")
        # 別インスタンスに入った。ラウンドの並びもmoonの消化状況も分からない
        self.sequence.reset()
        # 3クラはインスタンスに入り直すと0に戻る
        if st.open_special_round_wins and self._cancel_afk():
            target = self._unlock_target()
            self._log(f"{target}クラ: 別のインスタンスに入ったので 0/"
                      f"{target} に戻します")
        st.open_special_round_wins = 0
        st.twilight_count = 0
        st.enrage_identified = None
        # 入室した瞬間からの入退室はすべて見えるので、ここからは信用できる
        st.players = set()
        st.player_names = {}
        st.unmatched_logged = set()
        st.players_known = True
        st.instance_seq += 1
        # 自爆設定の持ち越しは危ない。インスタンスが変わったら毎回外す
        if self.cfg.skip_rounds or self.cfg.continue_rounds:
            self.cfg.skip_rounds = set()
            self.cfg.continue_rounds = set()
            self._log("インスタンスが変わりました → ラウンド指定を解除しました")
        # GUIのチェックは監視開始後でも変えられるので、設定が空でも呼ぶ。
        # 片方だけ外れていると、表示と動きが食い違う
        if self._on_round_settings_cleared:
            self._on_round_settings_cleared(self.window_idx)
        if self._on_instance_type:
            self._on_instance_type(self.window_idx, st.instance_type)
        self._log(f"インスタンスタイプ: {self._instance_label(st.instance_type, event.suffix)}")
        self._notify_held_item_changed()        # 干し芋・焼き芋かどうかで、窓の表示が変わる

    def _enter_world(self, world: str):
        """入室したワールドが ToN か。ToN 以外の間は、この窓を操作しない（can_operate）。
        world が空（読めなかった）なら今の値を変えない。切り替わったときだけ画面に 1 行"""
        st = self.st
        if not world:
            return
        in_ton = world == config.TON_WORLD_ID
        if in_ton == st.in_ton_world:
            return
        st.in_ton_world = in_ton
        self._action.refresh_hold_blocks()
        if in_ton:
            self._log("ToN のワールドに入りました → この窓の操作を再開します")
        else:
            self._log("ToN 以外のワールドに入りました → この窓は操作しません")

    def _on_pickup(self, event):
        """アイテムを手に持った（Pickup object）。店の Equipping とは別。使用の判定の「持っている」"""
        self.st.item_use.pickup(event.pickup_name)

    def _on_drop(self, event):
        """アイテムを手から離した（Drop object）"""
        self.st.item_use.drop(event.pickup_name)

    def _on_item_equip(self, event):
        """アイテム装備"""
        st = self.st
        self._track_randomizer_item_change(event)
        st.equip_seen_id = event.item_id        # アイテム自動取得が Equip の結果を待つ
        st.equip_seen_seq += 1
        if (event.item_id and st.origin_equip_pressed
                and event.item_id != st.origin_equip_pressed):
            # ツールが元のアイテムのために Equip を押したのに、別のアイテムが装備された（店が最後に選んだアイテムを
            # 開いた）。取りに行く側（ItemFetch.Fetcher.equip）が違う番号を見て止める。装備待ちは続け、
            # ロストの記録（st.item_id・last_lost_item_id）は変えない
            self._hold_item(event.item_id)
            self._debug(f"[状態] 元のアイテム（{st.origin_equip_pressed}）の Equip で "
                        f"{ItemCatalog.label(event.item_id, config.ITEMS)} が装備されました")
            return
        if event.item_id and event.item_id == st.origin_item_id:
            st.brought_item_ids = []            # 元のアイテムを持ち直した。持ち込んだ記録は要らない
        if event.item_id:
            st.last_lost_item_id = 0            # 装備した（利用者が別のアイテムを装備しても）→ もう取りに行かない
        st.item_id = event.item_id
        if event.item_id:
            st.respawn_item_pending = False     # 先に装備したら、opted in の行で案内しない（依頼者 2026-11-19）
        self._hold_item(event.item_id)
        if st.speed_freeze_kind == "8pages":
            # 8 Pages はスキャナーを取れたら再開してよい。ただし即座に
            # 解除すると間が短すぎる（依頼者の指摘）。アイテムロスト側の
            # 装備解除と同じ猶予を置く。種別はその場で消す——2回
            # Equipping が来ても予約を二重にしないため
            st.speed_freeze_kind = ""
            self._start_daemon(self._release_speed_freeze_after_delay,
                               st.round_seq)
        if st.died_this_round and st.item_id:
            st.item_equipped_after_death = True
        if not st.item_id:
            # 「Equipping 0」は外しただけ。装備待ちは続ける
            self._log("アイテムを外しました")
            return
        self._log(f"✅ アイテム装備: {ItemCatalog.label(st.item_id, config.ITEMS)}")
        if ((not self._auto_begin_active() or self._begin_skipped()) and st.equip_freeze_held):
            # ツールが Begin を押さない窓: Begin の受理は来ないことがあるので待たない
            st.waiting_for_equip = False
            self._start_daemon(self._release_equip_freeze_after_equip)
        # 両条件（装備＋Begin）が揃ったら遅延フリーズ解除
        elif st.waiting_for_equip and st.begin_done:
            st.waiting_for_equip = False
            self._start_daemon(self._release_equip_wait_after_delay, st.round_seq)
        elif st.respawn_notice_seq == st.round_seq and st.equip_freeze_held:
            # リスポーンでアイテムが外れて、opted in の行で案内した窓: Begin が通ったかは見ずに、猶予の後に外す
            # （依頼者 2026-11-19）
            st.waiting_for_equip = False
            self._start_daemon(self._release_equip_freeze_after_equip)
        elif (not self._auto_begin_active() or self._begin_skipped()) and st.waiting_for_equip:
            # ツールが Begin を押さない窓で、まだフリーズを張っていない間（RoundOver の後の取りに行く待ち・歩いている途中）に
            # 装備した。装備待ちを残すと、取りに行く側が「装備済み」と見られず、ロストの案内が出てしまう（2026-11-21 11:38 ほか）
            st.waiting_for_equip = False

    def _on_lived(self, event):
        """生存"""
        st = self.st
        st.lived_this_round = True
        # ラウンド突入フリーズは生存からも少し置いて解除する（死亡と同じ猶予）。
        # 解除しないと次のラウンドまで残り、アイテムロストの前面化＋音声が出ない
        if st.round_freeze_held:
            self._start_daemon(self._release_round_freeze_after_delay,
                               st.round_seq, None, "生存")
        # どのラウンドでも生き残ったら1勝（3で打ち止め）
        if st.open_special_round_wins < config.OPEN_SPECIAL_ROUND_TARGET_WINS:
            st.open_special_round_wins += 1
            target = self._unlock_target()
            # 数えるのは3まで。2クラの窓は目標を超えた分（3/2）をログに出さない
            if self._cancel_afk() and st.open_special_round_wins <= target:
                self._log(f"生存数: {st.open_special_round_wins}/{target}")
                if st.open_special_round_wins == target:
                    self._log(f"🎉 {target}勝達成！" + self._after_unlock_text(
                        "以降のDTM/Waldoラウンドはスキップします"))
        st.is_open_special_round_round = False
        self._remove_survived_from_list()
        self._drop_when_round_ends("生き残った")

    def _remove_survived_from_list(self):
        """生存したので、ツールの続行リストから、このラウンドの種類の、判定に使ったテラーを外す（GN）。
        主催リストを使っている間も、干し芋・焼き芋でも、ツールの中の続行リストからは外す（判定に使う下の
        リストは主催リストや GroupRound のまま。GUI 側 _apply_own_list が差し替えない）。テラーが
        分からないときは外さない。続行無効・デフォ続行（重ねる表）は触らない。外したら GUI へ伝える
        （全窓へ反映・保存・件数は画面のスレッドで）"""
        st = self.st
        if not st.terror_ids or not st.round_type:
            return
        removed = ContinueList.remove_survived_current(st.round_type, st.terror_ids)
        if not removed:
            return
        names = format_terror_ids(list(dict.fromkeys(tid for _key, tid in removed)))
        self._log(f"[続行リスト] 生存したので外しました: {names} / {st.round_type}")
        if self._on_list_changed:
            self._on_list_changed()

    def _drop_when_round_ends(self, why: str):
        """死んだ・生き残った行が来たら、そのラウンドで 1 回だけアイテムを落とす（EU。依頼者 2026-10-13
        「デスした時か勝った時」）。続行ラウンドも同じ。RoundOver・続行の終わりでは落とさない。死んだ・
        生き残った行が来ないラウンド（Run のリスポーンなど）は落とさない。条件（設定・OSC・private）は
        ActionExecutor.drop_at_round_end が見る。落としたことはロストと数えない（ログの出来事にならない）"""
        st = self.st
        if self._not_joined():      # 参加していないラウンドは死んでも生き残ってもいない（依頼者 2026-11-19）
            return
        if st.dropped_round_seq == st.round_seq or not SharedState.get_continue_drop_item():
            return
        st.dropped_round_seq = st.round_seq
        self._start_daemon(self._action.drop_at_round_end, st.round_seq, why)

    # ── テラー確定処理 ────────────────────────
    def _on_enrage(self, name: str):
        """Fog のテラー不明中に、Enrage の名前からテラーを判明させる。

        名前が terrors.json に一意に一致したときだけ使う。個体名（Furnace
        など）は表に無いので、そのときは従来どおり revealed を待つ。
        """
        if not config.ENRAGE_IDENTIFY_ENABLED:
            return
        if not self._fog_terror_unknown():
            return
        tid = ReadJson.fog_terror_id_by_name(name, config.TERRORS)
        if tid is None:
            self._log(f"Enrage: {name}（テラー表になし→revealed待ち）")
            return
        self._identify_fog_terror(tid, "Enrage", name)
        
    def _on_stunned(self, name: str):
        """
        Fog のテラー不明中に、スタンされた名前からテラーを判明させる。
        名前が terrors.json に一意に一致したときだけ使う。表に無いものは、そのときは従来どおり revealed を待つ。
        """
        if not config.STUNNED_IDENTIFY_ENABLED:
            return
        if not self._fog_terror_unknown():
            return
        tid = ReadJson.fog_terror_id_by_name(name, config.TERRORS)
        if tid is None:
            self._log(f"Stunned: {name}（テラー表になし→revealed待ち）")
            return
        self._identify_fog_terror(tid, "Stunned", name)

    def _fog_terror_unknown(self) -> bool:
        """霧でテラーがまだ分からず、このラウンドで前倒しもしていないか"""
        st = self.st
        return (st.round_type in GroupRound.FOG_ROUND_TYPES   # 8 Pages は対象外
                and not st.terror_ids
                and st.enrage_identified is None)

    def _identify_fog_terror(self, tid: int, how: str, name: str,
                             early_read: bool = False):
        """霧のテラーを前倒しで判明させ、判定に回す（看破 / Enrage / Joy / スタン）。

        使い分けはここの入口だけで決める。
        - 通常のログに出る行（Enrage / Joy / スタン）: どのインスタンスでも
          表示して判定する。DB へも公開のときと同じく普通に送る
        - 看破（early_read。--enable-sdk-log-levels 由来の行）: 看破してよい
          インスタンス（Invite / Invite+ / Friends / Group Only）でなければ、
          判定には一切使わず DB に黙って送るだけ（公開まで何も出さない）
        """
        st = self.st
        if early_read:
            if not self._may_show_fog_info():
                self._send_early_statistics(tid)
                return
            # 判定＋DB。DB への送信は黙って行う（看破した情報なので）
            st.statistics_quiet = True
        # `Killers is unknown` の行には「Fog (Alternate)」が出ない。焼き芋は
        # オルタネイト枠のFogだけを続行リスト判定に回すので、枠を伝えないと
        # リストを見ずに自爆する。alternate のテラーが出た時点で枠は確定する
        round_type = st.round_type
        if (ReadJson.is_alternate_terror(tid, config.TERRORS)
                and round_type != GroupRound.FOG_ALTERNATE_ROUND_TYPE):
            self._log(f"オルタネイト確定: {round_type} → "
                      f"{GroupRound.FOG_ALTERNATE_ROUND_TYPE}")
            round_type = GroupRound.FOG_ALTERNATE_ROUND_TYPE
        # st.round_type は書き換えない。ラウンド指定自爆（cfg.skip_rounds）が
        # 「Fog」で持っているので、書き換えるとその指定が黙って効かなくなる
        self._log(f"🔎 テラー判明({how}): {name} → {format_terror_ids([tid])}")
        # 判定を通してからフラグを立てる。先に立てると、この呼び出し自身が
        # 「前倒し済み」と見なされて素通りしてしまう
        st.fog_early_seq = st.round_seq         # 公開の行ではなく前倒し。焼き芋の霧の自爆は公開の行まで待つ
        self._on_killers([tid], round_type, revealed=True)
        st.enrage_identified = tid

    def _on_killers(self, ids: list[int], round_type: str, revealed: bool):
        """テラーが決まった。ids はツールの独自の番号（_own_killer_ids で直したもの）。
        8 Pages の `Killers have been set - A B 0` は A だけでテラーが決まる（B は別物）ので、3000＋A の 1 つ。
        表に無いページもそのまま流す（名前は `#3000＋ページ`）——続行リストには入れる手段が無く、
        決まりのどれにも当たらないので、続行にはならない"""
        st = self.st
        st.fog = False

        ids = self._apply_replacements(ids, round_type)

        # テラーIDを累積（複数回Killers行が来るラウンド対応）
        for tid in ids:
            if tid not in st.terror_ids:
                st.terror_ids.append(tid)

        # 名前は判定より先に出す。この下には設定・インスタンス種別による
        # early return が5つあり、そこを通ると何が出たのか分からなくなるため。
        verb = "revealed" if revealed else "set"
        self._log(f"Terror {verb}: {format_terror_ids(st.terror_ids)} / {round_type}")

        if not self._waiting_for_terror_replacement():
            self._send_round_statistics_once()
        else:
            self._start_daemon(self._send_statistics_after_wait, st.round_seq)

        if (revealed and st.enrage_identified is not None
                and st.utils_deferred_seq != st.round_seq):   # Utils を待っているなら判定へ進む（EB）
            # Enrage で前倒し済み。やり直すと二重にアナウンスして二重に自爆する。
            # 食い違いは残す——前倒しの精度は半分なので、外したときに分かるように
            if st.enrage_identified not in ids:
                self._log(
                    f"⚠ Enrageの判明({format_terror_ids([st.enrage_identified])})と "
                    f"revealed({format_terror_ids(ids)})が食い違いました")
            if st.fog_skip_deferred_seq != st.round_seq:
                return
            # 焼き芋の霧の自爆を公開の行まで待っていた（_defer_yakiimo_fog_skip）。ここで判定を通し直して自爆する

        # 他の人がいるのに主催リストが取れない窓、この窓にいる誰の希望も
        # 無い窓はここで止める。
        reason = self._list_block_reason()
        if reason:
            self._notify_group_list_lost(reason)
            return
        self._notify_group_list_back()
        self._report_unmatched_players()

        # 置き換えで結論が変わるときだけ待つ（自爆指定の有無に関係なく）。
        # 放置モードは待たずに即自爆する。ただし Glorbo の合図を待つ間は自爆しない
        # （続行リストに Glorbo の続行があれば、放置モードでも続行するため）
        # 参加していないラウンドは待たない（待つと、死亡と同じ扱いで黙って抜けて、判定の行が出ない。依頼者 2026-11-19）
        if (not self._not_joined()
                and (not self._hands_free() or self._glorbo_pending())
                and self._replacement_changes_decision(round_type)):
            wait = self._variant_wait_sec(round_type)
            self._log(f"Variant判定待ち({wait}秒): {st.round_type}")
            self._start_daemon(self._delayed_decision, round_type,
                               wait, st.round_seq)
            return
        self._decide(round_type)

    # ── 判定 ──────────────────────────────
    def _plan(self, round_type: str, ids, bloodthirsty: bool) -> tuple:
        """このテラー構成をどう扱うかを決める。副作用なし。

        `_decide()` がこれをそのまま実行し、置き換え待ちの判断も
        これで前後を比べる。同じ関数なので、待つ判断と本番の判定が
        食い違わない。
        """
        st = self.st
        itype = st.instance_type
        # 判定を private と同じに通す種類（実績・アイテム集会を含む。実操作の可否は見ない）
        is_judge = itype in config.JUDGE_LIKE_INSTANCES
        is_group = itype in GroupRound.GROUP_INSTANCES
        # Glorbo（Punished の Arkus の置き換え）は、続行リストに Glorbo の続行があれば
        # 放置モードの即自爆・ラウンド指定の自爆より優先して続行する（依頼者の決定）
        if (is_judge and config.GLORBO_ID in ids
                and self._list_plan(ids, bloodthirsty)[1]):
            return ("glorbo",)
        if is_group:
            decision = self._group_decision(round_type, ids)
            if decision != GroupRound.NORMAL:
                return ("group", decision)
        # 通常操作はフレ/フレ+/招待/招待+のみ。干し芋では判定と音声だけ通す。
        if not (is_judge or is_group):
            return ("restricted",)
        # 放置モードの自動操作はprivateのみ（_hands_free が種別を見ている）。
        if self._hands_free():
            keep = self._hands_free_keep_reason(ids)
            if keep:
                return ("hands_free_keep", keep)        # 自爆の理由より前（FX）
            reason = self._hands_free_skip_reason(ids)
            if reason:
                return ("hands_free", reason)
        # privateのラウンド指定。全続行が先（自爆するラウンドの指定より前）。続行リストで続行になれば、
        # 普通の続行ラウンドとすべて同じ（FE: アナウンス・他窓フリーズ・音量「続行」・録画など）。ならなければ全続行
        if self._is_all_continue_round():
            listed = self._plan_by_lists(round_type, ids, bloodthirsty, is_judge)
            return listed if self._outcome(listed) in ("continue", "open_special") else ("continue_rounds",)
        # privateのラウンド指定自爆。続行リストより優先する。ただし、その窓のデフォ続行にそのテラーがあれば
        # 指定自爆をやめる（GS）。続行リストの判定へ流すと、重ねた表（デフォ続行）で続行になる
        if (is_judge and self.cfg.skip_rounds
                and self._should_skip_by_round(ids, bloodthirsty)):
            if not self._default_continue_hits(ids):
                return ("round_skip",)
            if st.round_type == "Sabotage":
                # 主催の希望（_decide_sabotage）もリストの「Sabotage」の枠も、デフォ続行の Sabotage star の枠を見ない。
                # 表で続行と決めたので、そのまま続行にする
                return ("list", True, False)
        return self._plan_by_lists(round_type, ids, bloodthirsty, is_judge)

    def _default_continue_hits(self, ids) -> bool:
        """その窓のデフォ続行（アイテムで切り替え込み）に、このラウンドのキーで ids のどれかがあるか（GS）。
        ラウンド指定自爆を続行の判定へ上書きするかを決める。Sabotage のキーは Sabotage star だけ（murder は見ない）。
        テラーが分からない間（ids が空）は False"""
        st = self.st
        key = (GroupRound.SABOTAGE_STAR_KEY if st.round_type == "Sabotage"
               else MatchTNL.LOG_TO_TNL.get(st.round_type, st.round_type))
        return bool(set(ids) & set(self._continue_table().default.get(key, ())))

    def _round_skip_overridden(self, ids, bloodthirsty) -> bool:
        """ラウンド指定自爆に当たっていたが、その窓のデフォ続行で上書きして続行の判定に流したラウンドか（GS）"""
        return bool(ids and self.st.instance_type in config.JUDGE_LIKE_INSTANCES and self.cfg.skip_rounds
                    and self._should_skip_by_round(ids, bloodthirsty) and self._default_continue_hits(ids))

    def _plan_by_lists(self, round_type: str, ids, bloodthirsty, is_judge: bool) -> tuple:
        """ラウンド指定（全続行・自爆）の後の判断: プラベ系の Sabotage は焼き芋と同じ判定、ほかは続行リスト"""
        # プラベ系の Sabotage は焼き芋と同じ判定にする（依頼者の決定）。ここへ
        # 置くのは、「自爆する」の指定と放置モードの即自爆を先に効かせるため
        if is_judge and self.st.round_type == "Sabotage":
            # その窓の表を、参加者の希望より先に見る。デフォ続行の Sabotage star にあれば続行（選出者の希望にも勝つ）。
            # 続行無効の Sabotage star にあるテラーは、参加者が希望しても続行にならない（_group_decision が ids から外す）
            if self._default_continue_hits(ids):
                return ("list", True, False)
            decision = self._group_decision(round_type, ids)
            if decision != GroupRound.NORMAL:
                return ("group", decision)
        return self._list_plan(ids, bloodthirsty)

    def _is_all_continue_round(self) -> bool:
        """private（と同じ扱い。実績・アイテム集会を含む）の窓で、このラウンドが全続行（ラウンド指定 cfg.continue_rounds）か"""
        st = self.st
        return (st.instance_type in config.JUDGE_LIKE_INSTANCES
                and RoundDecision.selectable_round_name(st.round_type) in self.cfg.continue_rounds)

    def _basis_label(self, ids) -> str:
        """判定の行に付ける、続行リストの根拠（主催リストのときだけ。.tnl のときは空文字。全種類の窓に付ける）。

        `（在室19人・リストあり17人・続行希望: A、B）`。続行を希望した人（そのラウンドの枠に、判定したテラーを
        入れている人）の名前だけを出す。希望した人がいなければ人数だけ。在室者のうち希望していない人の名前は
        出さない（依頼者 2026-11-19）。いない主催者のリストを足したときは `・主催者を足す`、主催者が希望者なら
        名前の後に `（主催者）`。誰がいるか分からず共有リストで判定したときは `（共有リスト）`"""
        st = self.st
        if SharedState.get_list_source() != "host":
            return ""
        host_wishes = self.host_wishes
        if not host_wishes or not st.players_known:
            return "（共有リスト）"
        present = self._present_names()
        wishes, added = self._wishes_by_names(host_wishes, True)
        if st.round_type == "Sabotage" and st.instance_type in config.JUDGE_LIKE_INSTANCES:
            # _list_plan と同じ: Murder の枠にもあるテラーは続行しない
            key = GroupRound.SABOTAGE_STAR_KEY
            murder = set().union(*(wish.get(GroupRound.SABOTAGE_MURDER_KEY, ()) for wish in wishes.values()))
            judged = set(ids) - murder
        else:
            key = ContinueList.round_keys(st.round_type)[0]
            judged = set(ids)
        host = self.host_self
        wishers = sorted(name for name, wish in wishes.items() if judged & set(wish.get(key, ())))
        parts = [f"在室{len(present)}人", f"リストあり{sum(1 for name in present if name in host_wishes)}人"]
        if wishers:
            parts.append("続行希望: " + "、".join(name + ("（主催者）" if name == host else "")
                                                   for name in wishers))
        if added:
            parts.append("主催者を足す")
        return "（" + "・".join(parts) + "）"

    def _basis_for_log(self, ids) -> str:
        """判定の行用。_list_plan が同じラウンド・同じテラーで作った根拠があればそれ、無ければ今の主催リストから"""
        st = self.st
        last = self._last_basis
        if last is not None and last[:3] == (st.round_seq, st.round_type, tuple(ids)):
            return last[3]
        return self._basis_label(ids)

    def _list_plan(self, ids, bloodthirsty) -> tuple:
        """続行リストでの判定"""
        st = self.st
        keep_on = self._keep_on()
        # 判定の行に出す根拠は、リストを組んだ今のうちに控える
        self._last_basis = (st.round_seq, st.round_type, tuple(ids), self._basis_label(ids))
        round_type = st.round_type
        if round_type == "Sabotage" and st.instance_type in config.JUDGE_LIKE_INSTANCES:
            # private 系の Sabotage は 1 つのラウンド。リストには「Sabotage」の枠が無く、Sabotage star と
            # Sabotage murder の 2 枠がある。参加者の希望が使えないここでは、リストの Star の枠で決める。
            # ただしリストの Murder の枠にもあるテラーは続行しない（Star にもあっても）。
            # 窓の表（デフォ続行・続行無効）の Murder の枠は見ない。Murder の枠は表を重ねる前のリストから読む。
            # テラーの番号は外さない（DTM/Waldo の判定にそのまま渡す）。どちらの元の dict も書き換えない
            star = GroupRound.SABOTAGE_STAR_KEY
            murder = self._keep_on_base().get(GroupRound.SABOTAGE_MURDER_KEY, ())
            keep_on = {**keep_on, star: set(keep_on.get(star, ())) - set(murder)}
            round_type = "Sabotage star"
        decision = RoundDecision.decide_killers(
            keep_on, ids, round_type,
            st.open_special_round_wins, target=self._afk_target(),
            bloodthirsty_variant=bloodthirsty, holds_plush=self._holds_plush(),
            self_inserts_table_disabled=self._self_inserts_table_disabled())
        return ("list", decision.is_continue_round,
                decision.is_open_special_round_target)

    @staticmethod
    def _outcome(plan: tuple) -> str:
        """手順から、利用者に見える結果だけを取り出す（待つかの比較用）"""
        kind = plan[0]
        if kind == "group":
            return {GroupRound.SKIP: "skip", GroupRound.CONTINUE: "quiet",
                    GroupRound.WANTED: "continue", GroupRound.CONTINUE_LISTED: "continue"}[plan[1]]
        if kind in ("hands_free", "round_skip"):
            return "skip"
        if kind in ("restricted", "continue_rounds"):
            return "quiet"
        if kind in ("glorbo", "hands_free_keep"):
            return "continue"
        _kind, is_continue, open_special = plan
        if not is_continue:
            return "skip"
        return "open_special" if open_special else "continue"

    def _afk_target(self) -> int:
        """この窓の DTM/Waldo 続行の目標勝数（0=しない / 2 / 3 / 999=解放後も）"""
        return int(getattr(self.cfg, "cancel_afk_wins", config.OPEN_SPECIAL_ROUND_TARGET_WINS))

    def _cancel_afk(self) -> bool:
        """DTM/Waldo の続行が有効な窓か"""
        return self._afk_target() > 0

    def _unlock_target(self) -> int:
        """画面に出す「Nクラ」の N"""
        return RoundDecision.shown_target(self._afk_target())

    def _active_target(self) -> int:
        """「まだ続行する時期か」を数えるときの目標。続行しない窓（0）は、今までどおり 3 として
        数える（放置モードの自爆の理由を「3クラ済み」のままにするため）。
        ここでしか使わない——判定の本筋は _afk_target() をそのまま使う"""
        return self._afk_target() or config.OPEN_SPECIAL_ROUND_TARGET_WINS

    def _after_unlock_text(self, otherwise: str) -> str:
        """3勝扱いになったときに出す続き（解放後も続行する窓なら、そう言う）"""
        return ("3クラ解放後も続行の設定なので、DTM/Waldoは続けます"
                if self._afk_target() > config.OPEN_SPECIAL_ROUND_TARGET_WINS else otherwise)

    def _holds_plush(self) -> bool | None:
        """Guidance Plush を持っているか。番号が分からなければ None（Waldo は前と同じく続行）"""
        plush = RoundDecision.guidance_plush_id()
        if not plush:
            return None
        return self.st.held_item_id == plush

    def _hands_free_keep_reason(self, ids) -> str | None:
        """放置モードで問答無用に続行するテラー（FX）。Glorbo／Bloodbath EX の 3 体 DTM／
        Bloodbath EX の 3 体 Waldo（Plush あり）。無ければ None"""
        st = self.st
        if config.GLORBO_ID in ids:
            return "Glorbo"
        if st.round_type == LogParser.BLOODBATH_EX and ids and all(t == config.DTM_ID for t in ids):
            return "EX の DTM"
        if (st.round_type == LogParser.BLOODBATH_EX and ids
                and all(t == config.WALDO_ID for t in ids)
                and self._holds_plush() is not False):
            return "EX の Waldo（Plush あり）"
        return None

    def _hands_free_skip_reason(self, ids) -> str | None:
        """放置モードで即自爆するならその理由。DTM/Waldo は例外"""
        st = self.st
        if not RoundDecision.open_special_active(st.open_special_round_wins, self._active_target()):
            return f"放置モード({self._unlock_target()}クラ済み): 即自爆 {format_terror_ids(ids)} / {st.round_type}"
        if not RoundDecision.open_special_round_type(st.round_type):
            return f"放置モード(複数体のラウンド): 即自爆 {format_terror_ids(ids)} / {st.round_type}"
        if not st.item_id:
            has_dtm = self._cancel_afk() and config.DTM_ID in ids
            if not has_dtm:
                return (f"放置モード(アイテムなし・DTM続行対象外): 即自爆 {format_terror_ids(ids)} / "
                        f"{st.round_type}")
        has_cancel_afk = bool(self._cancel_afk() and
                              RoundDecision.open_special_ids(ids, self._holds_plush()))
        if not has_cancel_afk:
            return f"放置モード(DTM/Waldo続行対象外): 即自爆 {format_terror_ids(ids)} / {st.round_type}"
        return None

    def _decide(self, round_type: str):
        """`_plan()` が決めた手順を実行する"""
        st = self.st
        plan = self._plan(round_type, st.terror_ids,
                          st.bloodthirsty_creature_variant)
        if self._not_joined():
            # 参加していないラウンド: 判定の行だけ出す。自爆・続行の印・フリーズ・音・録画・通知・ループ・Utils 待ちは
            # しない（_run_plan を呼ぶのは _decide と _wait_utils だけで、_wait_utils は _follow_utils からしか立たない。
            # 依頼者 2026-11-19）
            self._log_not_joined_decision(round_type, plan)
            return
        if plan[0] != "restricted" and self._follow_utils(round_type, plan):
            return
        self._run_plan(round_type, plan)

    def _log_not_joined_decision(self, round_type: str, plan: tuple):
        """参加していないラウンドの判定の行（各経路の今の 1 行目に注記を付けるだけ。印・フリーズ・音・録画・通知・
        自爆・ループは触らない。依頼者 2026-11-19）。霧のテラー不明の時点で出した行は二度出さない"""
        st = self.st
        kind = plan[0]
        early_done = st.all_continue_early_seq == st.round_seq
        if kind == "restricted":
            self._log(f"インスタンス制限: 操作スキップ ({st.instance_type}){NOT_JOINED_NOTE}")
        elif kind == "hands_free":
            self._log(f"{plan[1]}{NOT_JOINED_SKIP_NOTE}")
        elif kind == "continue_rounds":
            if not early_done:
                self._log(f"ラウンド指定で続行: {st.round_type}{NOT_JOINED_NOTE}")
        elif kind == "round_skip":
            self._log(f"ラウンド指定自爆: {st.round_type}{NOT_JOINED_SKIP_NOTE}")
        elif kind == "glorbo":
            self._log(f"判定: Glorbo / {round_type} 【プレイ(Glorbo)】{NOT_JOINED_NOTE}")
        elif kind == "hands_free_keep":
            self._log(f"判定: {plan[1]} / {round_type} 【プレイ(放置: 問答無用)】{NOT_JOINED_NOTE}")
        elif kind == "group":
            decision = plan[1]
            if decision == GroupRound.SKIP:
                self._log(f"グループ自動自爆: {st.round_type}{NOT_JOINED_SKIP_NOTE}")
            elif decision in (GroupRound.WANTED, GroupRound.CONTINUE_LISTED):
                self._log(f"グループ判定: {st.round_type} "
                          + (f"【{self._all_continue_label()} → 続行リストで続行】"
                             if decision == GroupRound.CONTINUE_LISTED or self._is_all_continue_round()
                             else "【プレイ】") + NOT_JOINED_NOTE)
            elif decision == GroupRound.CONTINUE and not early_done:
                self._log(f"グループ判定: {st.round_type} 【{self._all_continue_label()}】{NOT_JOINED_NOTE}")
        elif kind == "list":
            _kind, is_continue, open_special_target = plan
            all_ids = st.terror_ids
            self._log(f"判定: {format_terror_ids(all_ids)} / {round_type} "
                      f"{self._list_tag(is_continue, open_special_target)}"
                      + (NOT_JOINED_NOTE if is_continue else NOT_JOINED_SKIP_NOTE)
                      + self._basis_for_log(all_ids))

    def _run_plan(self, round_type: str, plan: tuple):
        """決まった手順（plan）を実行する"""
        st = self.st
        kind = plan[0]
        if kind == "group":
            self._apply_group_decision(round_type)
            return
        if kind == "restricted":
            if st.is_continue_round:
                st.is_continue_round = False
                st.open_special_continue = False
                SharedState.continue_round_end(st)
                self._drop_volume_hold()
            self._log(f"インスタンス制限: 操作スキップ ({st.instance_type})")
            return
        if kind == "hands_free":
            self._log(plan[1])
            if not st.is_continue_round and self.cfg.do_skip:
                self._start_daemon(self._action.do_skip)
            return
        if kind == "continue_rounds":
            if st.all_continue_early_seq != st.round_seq:       # テラー不明の時点で出した行を二度出さない
                self._log(f"ラウンド指定で続行: {st.round_type}")
            self._clear_stale_continue_round()
            st.all_continue_round = True        # 音量の「全続行」（EZ）
            self._notify_phone(PhoneNotify.KIND_ALL_CONTINUE)
            return
        if kind == "round_skip":
            self._start_round_skip()
            return
        if kind == "glorbo":
            self._start_glorbo_continue(round_type)
            return
        if kind == "hands_free_keep":
            self._start_glorbo_continue(round_type, label=plan[1], tag="【プレイ(放置: 問答無用)】")
            return
        if plan[0] == "list" and not plan[1] and self._defer_yakiimo_fog_skip():
            return              # 焼き芋の霧の自爆は公開の行まで（オルタネイトでリストに無いとき）
        self._decide_with_keep_on_set(round_type, plan)

    # ── ToN Utils の続行の判定に従う（EB）────────────────
    def _follow_utils(self, round_type: str, plan: tuple) -> bool:
        """Utils が判定する窓なら、その判定を待つ（True）。この窓はこのツールが判定するなら False。
        起点（killers_set・killers_revealed）の前に分かったとき（看破・Enrage・Joy・スタン・Evil Purple Foxy）は、
        自爆も続行フリーズもせずに明かされるのを待つ"""
        if not SharedState.get_follow_utils():
            return False
        st = self.st
        watch = UtilsWatch.shared()
        source, reason = watch.window_reason(self.cfg.log_path)
        if reason:
            if st.utils_reason != reason:
                st.utils_reason = reason
                self._log(f"Utils の判定が読めないため、このツールで判定します（{reason}）")
            return False
        st.utils_reason = None
        if st.utils_source_logged != source:
            st.utils_source_logged = source
            DebugLog.write(f"[Utils] 窓{self.window_idx} ↔ source {source[:8]}")
        if st.utils_anchor_seq != st.round_seq:
            if st.utils_deferred_seq != st.round_seq:
                st.utils_deferred_seq = st.round_seq
                self._log("Utils: 明かされるまで判定を待ちます")
            return True
        if st.utils_wait_seq == st.round_seq:
            return True                 # もう待っている
        st.utils_wait_seq = st.round_seq
        self._log(f"判定: {format_terror_ids(st.terror_ids)} / {round_type}"
                  f"（このツールの判定: {self._outcome(plan)}）→ Utils の判定を待ちます")
        # 数えるのは Utils の時刻が「起点の行の時刻 − UTILS_EARLY_SEC」以後の行（すでにファイルにある行も。EB2）
        anchor = st.utils_anchor_time or time.time()
        self._start_daemon(self._wait_utils, round_type, plan, st.round_seq, source,
                           anchor, time.monotonic())
        return True

    def _wait_utils(self, round_type: str, plan: tuple, round_seq: int, source: str,
                    anchor: float, started: float):
        """その窓の press・hold を待つ（上限は壁時計で UTILS_WAIT_SEC。数えるのは Utils の時刻が起点の
        行の時刻 − UTILS_EARLY_SEC 以後の行）。press → スキップ（このツールは押さない）。
        hold → このツールが今までどおり判定・自爆。何も無い → 続行（【プレイ】の流れ）。
        ラウンドが終わったら何もしない"""
        watch = UtilsWatch.shared()
        deadline = started + config.UTILS_WAIT_SEC
        since = anchor - config.UTILS_EARLY_SEC
        while True:
            if not self._round_still_active(round_seq):
                return
            watch.refresh()
            action, at = watch.action_since(source, since)
            if action or time.monotonic() >= deadline:
                break
            time.sleep(config.UTILS_POLL_SEC)
        if not self._round_still_active(round_seq):
            return
        DebugLog.write(f"[Utils] 窓{self.window_idx} Utils: "
                       + (f"{action} {at - anchor:.1f} 秒" if action
                          else f"なし（{config.UTILS_WAIT_SEC:.0f} 秒）"))
        if action == "press":
            self._clear_stale_continue_round()
            self._log("Utils: 自爆（スキップ）")
            return
        if action == "hold":
            self._log("Utils: 許可されていないため、このツールで判定")
            self._run_plan(round_type, plan)
            return
        self._log("Utils: 続行")
        if plan[0] == "glorbo":
            self._start_glorbo_continue(round_type)
        elif plan[0] == "hands_free_keep":
            self._start_glorbo_continue(round_type, label=plan[1], tag="【プレイ(放置: 問答無用)】")
        elif plan[0] == "list" and plan[1]:
            self._decide_with_keep_on_set(round_type, plan)     # DTM/Waldo の続行もそのまま
        else:
            self._decide_with_keep_on_set(round_type, ("list", True, False))

    def _start_glorbo_continue(self, round_type: str, label: str = "Glorbo",
                               tag: str = "【プレイ(Glorbo)】"):
        """Glorbo の続行: 普通の続行と同じくフリーズ・アナウンス・録画（放置モードでは
        アナウンスと録画なし）。AFK 対策の移動は 3 勝・cancel_afk に関係なく回す"""
        st = self.st
        was_continue_round = st.is_continue_round
        st.is_continue_round = True
        st.open_special_continue = False         # 音量は普通の続行
        self._log(f"判定: {label} / {round_type} {tag}")
        if not was_continue_round:
            if not self._hands_free():
                PlaySound.play_sound(self.cfg.voice_continue, kind="continue")
                self._log("🎙 続行アナウンス再生")
            self._focus_for_freeze("続行ラウンド")           # 数える前に見る
            SharedState.continue_round_start(st)
            self._notify_phone(PhoneNotify.KIND_CONTINUE)
            if not self._hands_free():          # 放置中は録らない
                Recorder.on_continue_start(self.window_idx)
            self._log("⏸ 続行ラウンド中 → ほかの窓のフリーズ開始")
        if not st.glorbo_afk:
            if st.died_this_round:
                # 死亡・リスポーンの後は動かない（依頼者 2026-11-19）。猫で生き返った後は died_this_round が戻るので回す
                self._log(NO_AFK_LOOP_AFTER_DEATH)
            else:
                st.glorbo_afk = True
                self._log("AFK解除ループ開始（Glorbo）")
                self._start_daemon(self._action.do_open_special_round_loop, True)

    # ── 通常判定（続行リスト照合） ──────────────
    def _decide_with_keep_on_set(self, round_type: str, plan: tuple | None = None):
        st = self.st
        is_afk_move = st.instance_type in config.AFK_MOVE_INSTANCES         # 3クラの AFK 解除（歩き）を許す種類
        is_judge = st.instance_type in config.JUDGE_LIKE_INSTANCES          # 判定と自爆だけ通す種類
        is_group = st.instance_type in GroupRound.GROUP_INSTANCES

        all_ids = st.terror_ids
        was_continue_round = st.is_continue_round
        if plan is None:        # 単体で呼ばれたとき（テスト・取りこぼしの保険）
            plan = self._list_plan(all_ids, st.bloodthirsty_creature_variant)
        # `_plan()` が決めたものをそのまま実行する。ここで判定し直すと、
        # 待つ判断（_plan）と本番が食い違う
        _kind, is_continue, is_open_special_round_target = plan
        st.is_continue_round = is_continue
        # DTM/Waldo による続行か（音量では通常扱い。WindowVolume.category_of）
        st.open_special_continue = bool(is_continue and is_open_special_round_target)

        if was_continue_round and not st.is_continue_round:
            SharedState.continue_round_end(st)
            self._drop_volume_hold()

        tag = self._list_tag(st.is_continue_round, is_open_special_round_target)
        self._log(f"判定: {format_terror_ids(all_ids)} / {round_type} {tag}"
                  + self._overlay_label(all_ids) + self._basis_for_log(all_ids))

        if st.is_continue_round:
            if not is_open_special_round_target and not was_continue_round:
                if not self._hands_free():
                    PlaySound.play_sound(self.cfg.voice_continue, kind="continue")
                    self._log("🎙 続行アナウンス再生")
                self._focus_for_freeze("続行ラウンド")           # 数える前に見る
                SharedState.continue_round_start(st)
                self._notify_phone(PhoneNotify.KIND_CONTINUE)
                # 録画も同じ瞬間に始める。霧の前倒し判明（Enrage など）も
                # ここへ流れ込むので、判明の経路ごとには足さない。放置中は録らない
                if not self._hands_free():
                    Recorder.on_continue_start(self.window_idx)
                self._log("⏸ 続行ラウンド中 → ほかの窓のフリーズ開始")
            if (is_open_special_round_target and is_afk_move
                    and RoundDecision.open_special_active(st.open_special_round_wins,
                                                          self._afk_target())):
                if st.died_this_round:
                    # 死亡・リスポーンの後は動かない（依頼者 2026-11-19）。猫で生き返った後は died_this_round が戻るので回す
                    self._log(NO_AFK_LOOP_AFTER_DEATH)
                elif not st.is_open_special_round_round:      # 判定が同じラウンドで 2 回通ってもループは 1 本
                    st.is_open_special_round_round = True
                    self._log(f"{self._unlock_target()}クラ解放ラウンド開始（勝利数: {st.open_special_round_wins}/{self._unlock_target()}）")
                    self._start_daemon(self._action.do_open_special_round_loop)
            elif is_open_special_round_target and not is_afk_move:
                self._log("DTM/WaldoラウンドだがAFK解除はprivate・実績集会のみ")
            elif is_open_special_round_target:
                self._log(f"DTM/Waldoラウンドだが{self._unlock_target()}勝達成済み→AFK解除なし")
        else:
            # 続行にならなければ自爆する。グループもここに含める
            if self.cfg.do_skip and (is_judge or is_group):
                self._start_daemon(self._action.do_skip)

    def _list_tag(self, is_continue: bool, is_open_special_round_target: bool) -> str:
        """続行リストの判定の行に付ける【…】（参加していないラウンドの行と共有する）"""
        tag = "【プレイ(DTM/Waldo)】" if is_open_special_round_target else (
              "【プレイ】" if is_continue else "【スキップ】")
        if is_continue and self._is_all_continue_round():
            tag = "【全続行 → 続行リストで続行】" + ("(DTM/Waldo)" if is_open_special_round_target else "")
        return tag

    def _overlay_label(self, ids) -> str:
        """判定の行の後ろに付ける文字。続行表を重ねて続行の判定が変わり、その結果になったときだけ
        （デフォ続行で続行にした／続行無効で続行をやめた）。グループのインスタンスは重ねない"""
        st = self.st
        if st.instance_type in GroupRound.GROUP_INSTANCES:
            return ""
        label = ContinueTable.overlay_label(self._keep_on_base(), self._keep_on(),
                                            st.round_type, ids)
        if st.is_continue_round and self._round_skip_overridden(ids, st.bloodthirsty_creature_variant):
            label = ContinueTable.LABEL_DEFAULT       # 指定自爆をデフォ続行で上書きして続行した（GS）
        wanted = {ContinueTable.LABEL_DEFAULT: True, ContinueTable.LABEL_DISABLED: False}
        if label and wanted[label] != st.is_continue_round:
            label = ""          # 3クラ解放などリスト以外の決まりで、結果が逆になった
        return label + self._item_rule_label()

    def _item_rule_label(self) -> str:
        """アイテムの決まり（GM）で、この窓の表が窓の選択から変わったとき、判定の行の最後に付ける
        〔アイテム名 の決まり〕（結果が変わらなくても付ける）。グループのインスタンスは重ねない"""
        st = self.st
        if st.instance_type in GroupRound.GROUP_INSTANCES:
            return ""
        if not ContinueTable.rule_changes_table(ContinueTable.current(), self.window_idx, st.held_item_id):
            return ""
        held = st.held_item_id
        if held:
            return f"〔{ItemCatalog.label(held, config.ITEMS)} での続行設定〕"
        return f"〔{ContinueTable.ITEM_NONE_LABEL}ときの続行設定〕"

    def _claim_statistics(self) -> bool:
        """この窓のこのラウンドの統計を送る権利を取る（取れたら True）。鍵の中で確認と印を立てる"""
        with self._once_lock:
            if self.st.statistics_sent:
                return False
            self.st.statistics_sent = True
            return True

    def _claim_phone_notice(self) -> bool:
        """この窓のこのラウンドのスマホ通知を送る権利を取る（取れたら True）"""
        with self._once_lock:
            if self.st.phone_notified_seq == self.st.round_seq:
                return False
            self.st.phone_notified_seq = self.st.round_seq
            return True

    def _send_round_statistics_once(self):
        st = self.st
        if not st.terror_ids or not self._claim_statistics():
            return
        ConnectDB.register_round(
            self._round_type_for_db(st.terror_ids),
            list(st.terror_ids),
            st.map_id,
            st.transformed_uid,
            quiet=st.statistics_quiet,
            instance_key=self._db_instance_key(),
            round_time=st.round_start_time,
            players=st.round_players,
            bloodthirsty=st.bloodthirsty_creature_variant,
        )

    def _send_null_terror_round(self):
        """テラーを持たないラウンド（config.NULL_TERROR_ROUND_IDS）を、テラー無しで1回だけ送る"""
        st = self.st
        if not self._claim_statistics():
            return
        ConnectDB.register_round(
            st.round_type,
            [],
            st.map_id,
            st.transformed_uid,
            instance_key=self._db_instance_key(),
            round_time=st.round_start_time,
            players=st.round_players,
            bloodthirsty=st.bloodthirsty_creature_variant,
        )

    def _send_unknown_fog_round(self):
        """霧のテラーが分からないまま終わった: テラー無しで 1 回だけ送る（依頼者 2026-11-17）。
        行が立たないと、そのラウンドが統計から丸ごと落ちる"""
        st = self.st
        if st.terror_ids or not self._claim_statistics():
            return
        ConnectDB.register_round(
            st.round_type,
            [],
            st.map_id,
            st.transformed_uid,
            quiet=st.statistics_quiet,
            instance_key=self._db_instance_key(),
            round_time=st.round_start_time,
            players=st.round_players,
            bloodthirsty=st.bloodthirsty_creature_variant,
        )

    def _round_type_for_db(self, terror_ids) -> str:
        """DB へ送るラウンド名。Fog / Ghost で、送るテラーが全部オルタネイトなら
        「Fog (Alternate)」「Ghost (Alternate)」にする（開始の行は常に Fog で、
        (Alternate) は判明の行にしか出ない。看破・Enrage で先に分かったときも正しく送る）。
        st.round_type は変えない（判定・ラウンド指定自爆が見ている）"""
        round_type = self.st.round_type
        ids = list(terror_ids or [])
        if (round_type in ("Fog", "Ghost") and ids
                and all(ReadJson.is_alternate_terror(tid, config.TERRORS) for tid in ids)):
            return f"{round_type} (Alternate)"
        return round_type

    def _db_instance_key(self):
        """DB v1 でまとめる目印。ソロ（自分以外がいないと分かっている）なら None。
        人数が分からないときは送る"""
        st = self.st
        if st.players_known and not self._other_players():
            return None
        return ConnectDB.instance_key(st.instance_id)

    # ── 霧の看破 ─────────────────────────────
    def _may_show_fog_info(self) -> bool:
        """公開前の霧の情報を判定・表示に使ってよいインスタンスか"""
        return FogEarlyRead.early_read_allowed(self.st.instance_access, self.st.instance_type)

    def _send_early_statistics(self, tid: int):
        """DB にだけ送る。判定には使わない。送信について何も出さない"""
        st = self.st
        if not self._claim_statistics():
            return
        ConnectDB.register_round(
            self._round_type_for_db([tid]), [tid], st.map_id, st.transformed_uid, quiet=True,
            instance_key=self._db_instance_key(), round_time=st.round_start_time,
            players=st.round_players, bloodthirsty=st.bloodthirsty_creature_variant)

    def _on_network_object(self, name: str):
        """看破: 霧の間に [NetworkProcessing] に出たオブジェクト名を照合する。

        最初に当たった名前で、その場で看破する（保留しない。理由と残るリスクは
        FogEarlyRead の冒頭）。その後に別のテラーの名前が見えたら void にし、
        そのラウンドの看破はそれ以上使わない（決めた判定は取り消さない）
        """
        st = self.st
        if not st.fog_reading:
            return
        key = ReadJson.normalize_object_name(name)
        if not key or key in st.early_read_hits:
            return
        tid = ReadJson.fog_terror_id_by_object_name(name, config.TERRORS)
        if tid is not None:
            st.fog_object_seen = True       # 信用・void に関係なく、テラーの名前が見えた
        if tid is None or not FogEarlyRead.trust.usable(key):
            return
        st.early_read_hits[key] = (tid, name)
        if len({t for t, _n in st.early_read_hits.values()}) > 1:
            # 取り違えを避けるため、このラウンドの看破は使わない
            if not st.early_read_void and self._may_show_fog_info():
                self._log("看破: 別々のテラー名が見えました → このラウンドの看破は使いません")
            st.early_read_void = True
            return
        if st.early_read_tid is not None or st.early_read_void:
            return          # もう決めた・void（二重に判定しない）
        if not self._fog_terror_unknown():
            return          # Enrage 系で先に決まった（二重に判定しない）
        st.early_read_tid = tid
        self._identify_fog_terror(tid, "看破", name, early_read=True)

    def _check_fog_no_object(self):
        """看破できる起動の霧で、Killers is unknown から5秒たっても objects の名前が
        1つも当たらなかった → DTM と判断する（1回だけ）。看破と同じ入口を通すので、
        許可が無ければ DB に黙って送るだけ"""
        st = self.st
        st.fog_no_object_deadline = 0.0
        if not (config.FOG_NO_OBJECT_DTM_ENABLED and st.fog_reading
                and not st.fog_object_seen and st.early_read_tid is None
                and not st.early_read_void and self._fog_terror_unknown()):
            return
        st.fog_no_object_dtm = True
        st.early_read_tid = config.DTM_ID       # 後から名前が見えても二重に判定しない
        self._identify_fog_terror(config.DTM_ID, "看破（オブジェクトなし）", "",
                                  early_read=True)

    def _check_no_object_dtm(self, ids: list[int]):
        """公開の後: オブジェクトなし → DTM が外れていたら知らせる（ids は独自の番号）"""
        st = self.st
        if not st.fog_no_object_dtm or not ids:
            return
        st.fog_no_object_dtm = False
        public = list(ids)[0]
        if public == config.DTM_ID:
            return
        message = f"看破（オブジェクトなし）が外れました（公開: {format_terror_ids([public])}）"
        if self._may_show_fog_info():
            self._log(f"⚠ {message}")
        self._debug(message)

    def _check_early_read(self, ids: list[int]):
        """答え合わせ。看破で見えた名前ごとに、公開と一致したかを記録する。

        公開の ID（ids は独自の番号。オルタネイトなら 1000＋ログの番号）と比べる（33 → 1033 Walpurgisnacht）。
        一度でも食い違った名前は以後使わない。
        """
        st = self.st
        hits, st.early_read_hits = st.early_read_hits, {}
        if not hits or not ids:
            return
        public = list(ids)[0]
        for key, (tid, name) in hits.items():
            matched = tid == public
            FogEarlyRead.trust.record(key, matched)
            if not matched:
                self._log(f"⚠ 看破の名前「{name}」が公開と食い違いました。"
                          "以後この名前は使いません")
