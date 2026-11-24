"""干し芋/焼き芋インスタンスのラウンド判定。

private（私用）インスタンスの判定には一切関わらない。呼び出し側で
インスタンス種別を確かめてから使うこと。

副作用なし。入力（インスタンス種別・ラウンド種別・テラーID・選出者名・
参加者別の続行希望・moonの解放状況）だけで決まる純粋関数。
"""

import config
import MatchTNL

# 判定結果
CONTINUE = "continue"   # 全続行 = 自爆しないだけ。続行アナウンスもフリーズもしない（続行リストにそのテラーがあれば、LogMonitor が CONTINUE_LISTED に上げる）
WANTED   = "wanted"     # 誰かがそのテラーを欲しがっている続行。アナウンスとフリーズを出す
# 全続行のラウンドで、その窓の続行リストにもそのテラーがあった続行。decide() は返さず、LogMonitor が CONTINUE の後に
# 続行リストを見て上げる（private の全続行と同じ見方）。扱いは WANTED と同じ（アナウンスとフリーズを出す）
CONTINUE_LISTED = "continue_listed"
SKIP     = "skip"       # 問答無用スキップ（グループ自動自爆）
NORMAL   = "normal"     # 通常判定（RoundDecision.decide_killers）へ委譲

# 問答無用スキップ（Variant例外なし）
ALWAYS_SKIP_ROUNDS = frozenset({"Bloodbath", "Classic.exe", "Randomizer"})

# 全続行（自爆しないだけ）。Bloodbath EX は芋では自爆しない（依頼者 2026-10-04）
ALWAYS_CONTINUE_ROUNDS = frozenset({"8 Pages", "Run", "Bloodbath EX"})

# 焼き芋だけ、全続行にせず続行リストで決めるラウンド（依頼者 2026-10-25）。
# リストにそのテラーがあれば続行ラウンド、無ければ自爆。干し芋の 8 Pages は全続行のまま
YAKIIMO_LIST_ROUNDS = frozenset({"8 Pages"})

# 焼き芋では1回目でもスキップするmoon
YAKIIMO_SKIP_FIRST_MOONS = frozenset({"Mystic Moon", "Solstice"})

# 焼き芋では、その窓の「全続行」にチェックを入れた回だけ続行するmoon。チェックが無ければ1回目でも自爆する（依頼者 2026-11-06）
YAKIIMO_OPT_IN_MOONS = frozenset({"Twilight"})

MOONS = frozenset({"Mystic Moon", "Blood Moon", "Twilight", "Solstice"})

SABOTAGE_STAR_KEY   = MatchTNL.LOG_TO_TNL["Sabotage star"]
SABOTAGE_MURDER_KEY = MatchTNL.LOG_TO_TNL["Sabotage murder"]
BLOODBATH_KEY       = MatchTNL.LOG_TO_TNL["Bloodbath"]

# 焼き芋 Fog でオルタネイト枠とみなす、Killers 行の round_type
FOG_ALTERNATE_ROUND_TYPE = "Fog (Alternate)"

# Killers 行の round_type は "Fog (Alternate)" のことがある（revealed、または
# Enrage / Evil Purple Foxy の前倒しが引数で渡す）。両方を Fog 行として扱う
FOG_ROUND_TYPES = frozenset({"Fog", FOG_ALTERNATE_ROUND_TYPE})

GROUP_INSTANCES = frozenset({config.INSTANCE_HOSHIIMO, config.INSTANCE_YAKIIMO})


def is_variant(terror_ids) -> bool:
    """Classicで通常判定に回すVariantテラーがいるか"""
    return any(tid in config.VARIANT_TERROR_IDS for tid in terror_ids)


def is_fog_alternate(killers_round_type: str) -> bool:
    """オルタネイト枠のFogか。

    入口（LogMonitor._own_killer_ids）が round_type を見て 1000＋ログの番号にしているので、
    ID範囲(1000〜1999)で見ても同じ情報になる。直接的なほうを使う。
    """
    return killers_round_type == FOG_ALTERNATE_ROUND_TYPE


def is_first_time_only_moon(instance_type: str, round_type: str) -> bool:
    """このラウンドの続行（CONTINUE）が「1 回目だけ」のものか（画面の文言を選ぶためだけに使う。
    判定そのものは decide が決める）。moon のうち、焼き芋の YAKIIMO_OPT_IN_MOONS（Twilight。
    指定があれば 2 回目以降も続行する）だけが外れる"""
    if instance_type not in GROUP_INSTANCES or round_type not in MOONS:
        return False
    return not (instance_type == config.INSTANCE_YAKIIMO
                and round_type in YAKIIMO_OPT_IN_MOONS)


SETTING_SKIP = "skip"
SETTING_CONTINUE = "continue"


def setting_applies(instance_type: str, which: str, round_name: str) -> bool:
    """窓ごとの全自爆（which="skip"）・全続行（which="continue"）の指定が、このインスタンスで効くか。
    画面がチェックを押せなくするのに使う。

    グループでは、判定そのもの（decide）を「指定あり」「指定なし」で呼び比べて、
    結果が変わるかどうかで決める。手書きの表を持たないので、decide を変えても
    画面の表示が勝手に追従する（2026-11-17: 手書きだったときに実際にずれていた）。
    1 回目（moon_repeat=False）で見る。2 回目以降はどの moon も自爆固定で、
    どの指定も効かないため。

    private 相当（JUDGE_LIKE_INSTANCES）は decide を通らない（LogMonitor の
    ラウンド指定が直に効く）ので、全部効く。
    """
    if instance_type in config.JUDGE_LIKE_INSTANCES:
        return True
    if instance_type not in GROUP_INSTANCES:
        return False
    key = "skip_moons" if which == SETTING_SKIP else "continue_moons"
    without = decide(instance_type, round_name, (), moon_repeat=False)
    with_it = decide(instance_type, round_name, (), moon_repeat=False,
                     **{key: {round_name}})
    return without != with_it


def decide(
    instance_type: str,
    round_type: str,
    terror_ids,
    *,
    killers_round_type: str = "",
    moon_repeat: bool = False,
    skip_moons=(),
    continue_moons=(),
    sus_players=(),
    host_wishes: dict | None = None,
    follow_host: bool = False,
    bloodthirsty_listed: bool = False,
) -> str:
    """CONTINUE / WANTED / SKIP / NORMAL のいずれかを返す。

    `killers_round_type` は `Killers have been set/revealed` 行に出るラウンド種別。
    焼き芋 Fog のオルタネイト判定に使う。
    `moon_repeat` はこのmoonが2回目以降か（`RoundSequence.is_moon_repeat()`）。
    `skip_moons` は窓ごとに自爆指定された moon 名。指定されていれば1回目でも
    自爆する（消化済み扱いにはしない——ラウンド並びの推定に影響させないため）。
    `continue_moons` は窓ごとに全続行を指定された moon 名。焼き芋の YAKIIMO_OPT_IN_MOONS
    （Twilight）だけがこれを見て、指定があれば1回目も2回目以降も CONTINUE、無ければ1回目から SKIP
    （skip_moons や moon_repeat より先に決める）。ほかの moon・干し芋は見ない。
    `sus_players` は Sabotage で選出されたマーダーの表示名。
    `host_wishes` は `{vrc_name: {round_key: set(ids)}}`。LogMonitor は `{自分の表示名: ツールの続行リスト}` を渡す。
    `follow_host` が False のときは参加者別の情報が無いので Sabotage は
    従来どおり通常判定へ落とす。
    `bloodthirsty_listed` はその窓の続行リストの Bloodbath の枠に Bloodthirsty があるか。
    Bloodbath の 1 枠目が Bloodthirsty のときだけ見て、あれば WANTED・無ければ SKIP。
    """
    if instance_type not in GROUP_INSTANCES:
        # プラベ系の Sabotage だけは焼き芋と同じ判定を通す（依頼者の決定）。
        # 続行リストには `Sabotage star` と `Sabotage murder` の枠しかなく、
        # `Sabotage` の枠が無いので、リストに落とすと毎回自爆になる
        if round_type == "Sabotage" and instance_type in config.JUDGE_LIKE_INSTANCES:
            return _decide_sabotage(instance_type, terror_ids, sus_players,
                                    host_wishes, follow_host)
        return NORMAL

    if round_type == "Classic":
        # Variant確定を待たずに呼ぶと取り逃がす。呼び出し側で待つこと
        return NORMAL if is_variant(terror_ids) else SKIP

    if round_type == "Bloodbath" and list(terror_ids)[:1] == [config.BLOODTHIRSTY_CREATURE_ID]:
        return WANTED if bloodthirsty_listed else SKIP     # 1 枠目の Bloodthirsty だけ、続行リストの Bloodbath の枠で決める

    if round_type in ALWAYS_SKIP_ROUNDS:
        return SKIP

    if round_type in ALWAYS_CONTINUE_ROUNDS:
        if (instance_type == config.INSTANCE_YAKIIMO
                and round_type in YAKIIMO_LIST_ROUNDS):
            return NORMAL        # 続行リストにあれば続行、無ければ自爆（テラーが出てから）
        return CONTINUE

    if round_type in MOONS:
        if (instance_type == config.INSTANCE_YAKIIMO
                and round_type in YAKIIMO_OPT_IN_MOONS):
            return CONTINUE if round_type in continue_moons else SKIP
        if round_type in skip_moons:
            return SKIP          # 自爆指定。1回目かどうかを問わない
        if moon_repeat:
            return SKIP
        if (instance_type == config.INSTANCE_YAKIIMO
                and round_type in YAKIIMO_SKIP_FIRST_MOONS):
            return SKIP
        return CONTINUE

    if round_type in FOG_ROUND_TYPES:
        if instance_type == config.INSTANCE_HOSHIIMO:
            return CONTINUE
        if not killers_round_type:
            # Killers行を見ていない。判定材料が無いときは自爆しない側へ倒す
            # （通常の経路では `Killers is unknown` のまま _on_killers を
            # 通らないので、ここには来ない）
            return CONTINUE
        # 焼き芋: オルタネイト枠のFogだけが対象。あとは続行リスト次第
        return NORMAL if is_fog_alternate(killers_round_type) else SKIP

    if round_type == "Sabotage":
        if instance_type == config.INSTANCE_YAKIIMO:
            return SKIP          # 焼き芋の Sabotage は全自爆（依頼者 2026-10-25）。選出者・続行希望は見ない
        return _decide_sabotage(instance_type, terror_ids, sus_players,
                                host_wishes, follow_host)

    return NORMAL


def is_all_continue_regardless_of_terror(
    instance_type: str,
    round_type: str,
    *,
    moon_repeat: bool = False,
    skip_moons=(),
    continue_moons=(),
) -> bool:
    """テラーが分からなくても、`decide` が必ず CONTINUE（全続行）を返すラウンドか。

    霧や 8 Pages はテラーが出るまで時間がかかる（8 Pages は最初のページまで）。そのあいだ音量を
    「全続行」にするために、テラー不明の時点で使う。決まりは `decide` と同じ:
    ALWAYS_CONTINUE_ROUNDS（焼き芋の 8 Pages は除く）・1回目の moon（自爆指定・2回目・焼き芋の
    Mystic Moon/Solstice は除く）・干し芋の Fog・焼き芋の Twilight（全続行を指定された `continue_moons` にあるときだけ。
    1回目でも2回目以降でも）。焼き芋の Fog は Killers 行の種別で決まる（SKIP になりうる）、
    焼き芋の 8 Pages は続行リスト次第（自爆になりうる）ので含めない。
    """
    if instance_type not in GROUP_INSTANCES:
        return False
    if round_type in ALWAYS_CONTINUE_ROUNDS:
        return not (instance_type == config.INSTANCE_YAKIIMO
                    and round_type in YAKIIMO_LIST_ROUNDS)
    if round_type in MOONS:
        if (instance_type == config.INSTANCE_YAKIIMO
                and round_type in YAKIIMO_OPT_IN_MOONS):
            return round_type in continue_moons
        if round_type in skip_moons or moon_repeat:
            return False
        return not (instance_type == config.INSTANCE_YAKIIMO
                    and round_type in YAKIIMO_SKIP_FIRST_MOONS)
    if round_type in FOG_ROUND_TYPES:
        return instance_type == config.INSTANCE_HOSHIIMO
    return False


def _decide_sabotage(instance_type, terror_ids, sus_players, host_wishes,
                     follow_host) -> str:
    if not follow_host or not host_wishes:
        # 参加者別の希望が無い。誰の希望かを分けられないので通常判定に落とす
        return NORMAL

    murderers = set(sus_players)
    ids = set(terror_ids)

    if instance_type in (config.INSTANCE_YAKIIMO, *config.JUDGE_LIKE_INSTANCES):
        # 選出されたマーダーがマーダー枠で続行を希望している → 自爆
        # （自分以外のマーダーは「希望なし」扱い。LogMonitor は自分のリストだけを渡す）
        for name in murderers:
            if ids & host_wishes.get(name, {}).get(SABOTAGE_MURDER_KEY, set()):
                return SKIP

    # マーダー以外の参加者が star 枠で続行を希望している → 続行。
    # 「誰かが欲しがっている」続行なので、全続行ではなく WANTED。
    # マーダー本人が star を持っていてもここでは数えない
    for name, wishes in host_wishes.items():
        if name in murderers:
            continue
        if ids & wishes.get(SABOTAGE_STAR_KEY, set()):
            return WANTED

    return SKIP
