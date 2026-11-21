from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class WindowConfig:
    hwnd: int = 0
    log_path: Optional[Path] = None
    active: bool = True
    auto_begin: bool = True
    do_skip: bool = True
    # DTM/Waldo 続行の目標勝数。0=続行しない / 2 / 3 / OPEN_SPECIAL_ROUND_UNLIMITED_WINS=解放後も
    cancel_afk_wins: int = 3
    osc_port: int = 0       # 0 = OSC不可（従来のキーボード操作にフォールバック）
    # VRChatが値を送ってくるポート。0なら従来どおり osc_port+1 を使う
    # （--osc= の送信ポートは受信+1とは限らない）
    osc_out_port: int = 0
    voice_intermission: str = ""
    announce_intermission: bool = False
    # 問答無用で自爆するラウンド（privateのみ）。続行リストより優先する
    skip_rounds: set = field(default_factory=set)
    # 続行リストを見ずに自爆しない（privateのみ。焼き芋の Twilight だけはグループでも効く）。skip_rounds より優先する
    continue_rounds: set = field(default_factory=set)
    # 全窓フリーズ（この窓が当たったらほかの窓を止める）。速度検知の 8 Pages・Punished と、突入で止めるラウンド
    freeze_8pages: bool = False
    freeze_punish: bool = False
    freeze_rounds: set = field(default_factory=set)
    voice_continue: str = ""
    voice_fog: str = ""
    voice_item_lost: str = ""
    voice_foxy: str = ""
    voice_8pages: str = ""
    voice_punish: str = ""
    voice_list_lost: str = ""
    voice_unbound: str = ""
    voice_midnight: str = ""
    voice_alternate: str = ""
    voice_ghost: str = ""
    voice_murder: str = ""            # ラウンド突入フリーズ（EZ）
    voice_sabotage: str = ""
    voice_cracked: str = ""
    voice_double_trouble: str = ""
    voice_afk: str = ""               # AFK 回避の警告音（EZ）


@dataclass
class WindowState:
    instance_type: str = "public"
    # 今いるワールドが ToN か。入室の行を見るまでは True（今までの動き）。False の間はこの窓を操作しない（can_operate）
    in_ton_world: bool = True
    # Joining 行の公開範囲（LogParser.ACCESS_*）。空＝判定できない（看破は NG 扱い）
    instance_access: str = ""
    # ── 霧の看破（ラウンドごと） ──
    fog_reading: bool = False             # Killers is unknown から公開/RoundOver まで
    early_read_hits: dict = field(default_factory=dict)   # 正規化した名前 → ID
    early_read_tid: Optional[int] = None  # 看破で使ったID
    early_read_void: bool = False         # 2種類以上のIDが出た → このラウンドは使わない
    # 看破の期間に objects の名前が1つでも当たったか（信用・void に関係なく）。DTM の否定
    fog_object_seen: bool = False
    # オブジェクトなし → DTM を確かめるログの時刻（0 = 確かめない）。1回だけ
    fog_no_object_deadline: float = 0.0
    fog_no_object_dtm: bool = False       # このラウンドでオブジェクトなし → DTM と判断した
    statistics_quiet: bool = False        # 看破の結果で送る統計は黙って送る
    log_pos: int = 0
    in_round: bool = False
    round_type: str = ""
    terror_ids: list[int] = field(default_factory=list)
    map_id: int = 0
    map_name: str = ""             # ラウンド開始の行のマップの名前（番号なし。スマホ通知の文に使う）
    round_seq: int = 0
    # スマホ通知（続行・全続行）を出した（出さないと決めた）ラウンドの round_seq。ラウンドに 1 回だけ（-1 = 無し）
    phone_notified_seq: int = -1
    round_over_time: float = 0.0   # RoundOverを受けた時刻（Begin移動の起点）
    # マクロの回（SharedState.begin_run）。前の回の窓がフリーズを張ったり解いたりしないため。
    # None は回を問わない（監視だけで使うとき・テスト）
    run_id: Optional[int] = field(default=None, compare=False)
    # 窓の番号（debug.log の行に付けるため。判定には使わない）
    window_idx: int = field(default=0, compare=False)
    # このラウンドで Begin 前の移動を最後までやったか（押し直しで2回動かさないため）。
    # ラウンド開始・RoundOver で False
    begin_move_done: bool = False
    round_end_seen: bool = False   # Verified Round End を受けたか（クリック可の合図）
    # 定期シグナル（約300秒周期のVerified）の追跡。ラウンドをまたぐのでROUND_STARTでは消さない
    # 時刻はどれもログの時刻（壁時計ではない。負荷で処理が遅れてもずれないため）
    log_now: float = 0.0                # 最後に読んだ行の時刻
    last_begin_press_at: float = 0.0    # ツールが Begin を実際に押した時刻（壁時計）
    pending_verified_time: float = 0.0  # 本物として採用したVerifiedの時刻（ラウンド開始待ち）
    statistics_sent: bool = False
    # ラウンド開始の瞬間のインスタンスの人数（自分を含む）。分からなければ None（DB・統計の players）
    round_players: int | None = None
    transformed_uid: int | None = None
    local_player_name: str = ""
    local_user_id: str = ""
    # インスタンス内のプレイヤー（usr_ID。表示名は変わりうる）。自分も入る
    players: set = field(default_factory=set)
    # players を信用できるか。起動時に復元できなければ False のまま——
    # 「他の人がいる」側に倒す（他人の周回を自分の tnl で裁かないため）
    players_known: bool = False
    # 入室者の表示名（usr_ID → 名前）。主催リストの希望は表示名で持っている
    player_names: dict = field(default_factory=dict)
    # 希望が見つからなかった入室者（ログを1回だけ出すため）
    unmatched_logged: set = field(default_factory=set)
    fog: bool = False
    is_continue_round: bool = False
    # DTM/Waldo による続行か（is_continue_round と一緒に落とす）。音量では通常扱い
    open_special_continue: bool = False
    # 全続行（private のラウンド指定 cfg.continue_rounds で続行）のラウンドか。音量の「全続行」（EZ）
    all_continue_round: bool = False
    # テラー不明の時点で全続行の状態にしたラウンドの round_seq（-1 = 無し）。テラーが分かったときの判定で同じ行を二度出さない
    all_continue_early_seq: int = -1
    # 窓の音量の分類をそのラウンドの RoundOver まで保つ（FH）。(分類, round_seq)。WindowVolume.category_of が持つ
    volume_hold: Optional[tuple] = None
    # RoundOver の後（次のラウンド開始まで）か。続行・全続行・突入フリーズの音量は RoundOver で戻す（FH）
    after_round_over: bool = False
    instance_id: str = ""                  # 今のインスタンスの ID（DB v1 でまとめる目印の元）
    round_start_time: Optional[float] = None   # そのラウンドの開始の行の時刻（送る時刻ではない）
    # この窓が「他窓フリーズ」を張っているか。is_continue_round とは別物で、
    # DTM/Waldo の窓は is_continue_round=True でもこちらは False（他窓を止めない）
    continue_freeze_held: bool = False
    # 続行フリーズを張ったラウンドの round_seq。そのラウンドのアイテムは続行の終わり
    # （after_continue_round）で落とすので、RoundOver では落とさない（DW: 二重にしない）
    continue_freeze_round: int = -1
    # ToN Utils の判定に従う（EB）: 起点（killers_set・killers_revealed）が来たラウンド・待ち始めたラウンド・
    # 看破などで先に分かって明かされるのを待っているラウンド。最後に画面へ出した「読めない理由」・窓の対応
    utils_anchor_seq: int = -1
    utils_anchor_time: float = 0.0      # 起点の行の時刻（epoch 秒。VRChat のログはローカル時刻・秒まで。EB2）
    utils_wait_seq: int = -1
    utils_deferred_seq: int = -1
    utils_reason: object = None
    utils_source_logged: str = ""
    # RoundOver で落とすと決めたラウンドの round_seq（-1 = 無し）と、落としたラウンドの round_seq
    dropped_round_seq: int = -1         # アイテムを落としたラウンド（死んだ・生き残ったときに 1 回。EU）
    # 続行の後なので Begin を押さないと決めたラウンドの round_seq（-1 = 無し）。
    # RoundOver の頭で決めて、同じラウンドの装備の行でも見る
    begin_skipped_seq: int = -1
    # 続行フリーズを張った・外した瞬間に呼ぶ（引数 True / False。LogMonitor が入れる）
    continue_hook: object = field(default=None, compare=False, repr=False)
    _skip_time: float = 0.0
    begin_done: bool = False
    begin_accepted_at: float = 0.0  # 自分の Begin が受理された（Connecting）壁時計の時刻（FR。店の操作の見送りの判定）
    speed_round_kind: str = ""   # 速度から先読みしたラウンド種別（通知済みのもの）
    speed_probe_done: bool = False  # このラウンドで速度検知を起動したか
    speed_strafe_done: bool = False  # このラウンドで速度検知の横移動をしたか
    # 自爆（リトライ込み）が走っているラウンドの round_seq。流れを1本にするため
    suicide_seq: int = -1
    # 自爆キャンセルのキーを押したラウンドの round_seq。そのラウンドはもう自爆しない
    suicide_cancelled_round: int = -1
    # 入室のたびに進める。インスタンスをまたいで動き続けるものを止めるため
    instance_seq: int = 0
    speed_freeze_held: bool = False  # この窓が速度検知フリーズを張っているか
    round_freeze_held: bool = False  # この窓がラウンド突入フリーズを張っているか
    speed_freeze_kind: str = ""      # "8pages" / "punish"。解除条件を覚えるため
    is_open_special_round_round: bool = False
    open_special_round_wins: int = 0
    # 今のインスタンスで経験した Twilight（OPEN_SPECIAL_ROUND_NOT_PROOF）の回数。
    # 1回目は3クラ前にも起こりうるので数えない。2回目で3勝扱い
    twilight_count: int = 0
    twilight_round_seq: int = -1          # 数えたラウンド（KILLERS_SET が2回来ても1回）
    item_id: int = 1
    item_id_at_round_start: int = 1
    # 所持アイテム（0 = 持っていない）。item_id はロスト判定の都合（8 Pages の開始で
    # 0 になるなど）を含むので、別に持つ。ログの表示と今後の判定用
    held_item_id: int = 0
    # 最後にロストしたアイテム（アイテム自動取得が取りに行くもの）。装備したとき・インスタンスが
    # 変わったときに 0 にする。それまでの「アイテム未回収」のラウンドでも取りに行く
    last_lost_item_id: int = 0
    # 8 Pages・Punished の後に取りに行く元のアイテム（差し替えのないラウンドの Verified Round End で持っていたもの。
    # 持っていなければ取りに行く予定だったもの）。0 = 分からない
    origin_item_id: int = 0
    # 元が決まってから、8 Pages・Punished の開始で持っていた（差し替えて持ち込んだ）アイテムの番号
    brought_item_ids: list = field(default_factory=list)
    # ツールが元のアイテムを取りに行って Equip を押したときの、その元の番号（0 = 押していない）。
    # 違う番号の Equipping を、ツールが押した結果として見分けるため
    origin_equip_pressed: int = 0
    # Equipping <id> を受けた回数と最後の id（アイテム自動取得が Equip の結果を待つ）
    equip_seen_seq: int = 0
    # 「Player respawned」を受けた回数（Run のリスポーンが押せたかを待つ）
    respawn_seen_seq: int = 0
    equip_seen_id: int = 0
    waiting_for_equip: bool = False
    equip_freeze_held: bool = False
    # フリーズの理由で前面を借りたときの札（WindowOperator.FrontLoan）。最初の1枚だけ
    # 持ち、この窓のフリーズが全部解けたら返す（SharedState.keep_front_loan）
    front_loan: object = field(default=None, compare=False, repr=False)
    # 手に持ったアイテムの使用の判定（ItemUse.UseTracker。LogMonitor が作る）。持っているかを書き換えるのは LogMonitor だけ
    item_use: object = field(default=None, compare=False, repr=False)
    # アイテム取得→Begin モードの装備待ちなら、この窓の hwnd（0 = 前面を引き継がない）。
    # 列の先頭にいるあいだ、ほかの窓が返そうとした札を引き継ぐ（SharedState）
    equip_front_hwnd: int = 0
    item_lost_announced: bool = False
    item_lost_this_round: bool = False
    randomizer_item_changed: bool = False
    died_this_round: bool = False
    # 参加していないラウンド（「Not opted in. Not joining this round.」の次のラウンド。依頼者 2026-11-19）。
    # pending は「Not opted in」を読んでから次のラウンド開始までの印。not_joined_seq はそのラウンドの round_seq
    # （round_seq が進めば外れる）。respawn_item_pending はラウンドの外でリスポーンしてアイテムが外れ、opted in
    # の行で案内するまでの印。respawn_notice_seq は opted in で案内したラウンドの番号（RoundOver と二重にしない）
    not_opted_in_pending: bool = False
    not_joined_seq: int = -1
    respawn_item_pending: bool = False
    respawn_notice_seq: int = -1
    reborn_seq: int = 0                 # 猫で復活した通し番号（死亡で予約した解除が、起きたときに見比べる）
    lived_this_round: bool = False
    item_equipped_after_death: bool = False
    pending_sabotage_murder: bool = False
    sabotage_murder_this_round: bool = False
    bloodthirsty_creature_variant: bool = False
    hungry_home_invader_variant: bool = False
    atrached_variant: bool = False
    gigabytes: bool = False
    glorbo: bool = False           # Punished の Arkus が Glorbo に置き換わった
    glorbo_afk: bool = False       # Glorbo の続行で AFK 対策のループを回している（ラウンド開始で戻す）
    # 置き換えの合図（TerrorReplacement.TABLE の flag）
    foxy: bool = False
    neo_pilot: bool = False
    # Sabotageで選出されたマーダーの表示名（Sus player / Sus player 2）。
    # Verified Round End でクリアする——ROUND_START と同じ秒に積まれるため
    sus_players: list[str] = field(default_factory=list)
    moon_repeat: bool = False   # このmoonが2回目以降か（ROUND_STARTで確定）
    # Enrage のログから前倒しで判明させたテラーID。ラウンドごとに落とす
    enrage_identified: int | None = None
    # 霧のテラーを前倒し（Enrage・スタン・Joy・Evil Purple Foxy・看破・DTM 推定）で判明させ、まだ Killers の行が来ていないラウンドの round_seq
    # （-1 = 無し）。焼き芋の霧の自爆はこの間は公開の行まで待つ。待っているラウンドの round_seq が fog_skip_deferred_seq
    fog_early_seq: int = -1
    fog_skip_deferred_seq: int = -1
    # 主催リスト喪失を知らせたか。ラウンドごとに鳴らさないための抑制
    list_lost_notified: bool = False
    list_lost_reason: str = ""      # "host"（主催リスト無し）/ "wishes"（希望無し）
