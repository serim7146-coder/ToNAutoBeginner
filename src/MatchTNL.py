import functools
import json
from dataclasses import dataclass

import config
import DebugLog
import TerrorIds


# ═══════════════════════════════════════════════
#  全窓で共有する続行リスト一式
# ═══════════════════════════════════════════════
class SharedLists:
    """続行リスト（判定の下のリスト）。画面（mainGUI）と全窓の LogMonitor が同じ1つを持つ。

    中の dict は書き換えない。差し替えるときは新しい dict を作って属性へ代入する。
    clear() → update() で入れ替えると、その間に判定した窓が空のリスト（＝続行なし→自爆）を
    見てしまう。代入なら、読む側はいつも古いか新しいかのどちらか一方の完全なものを見る
    """

    def __init__(self, keep_on=None):
        self.keep_on: dict = keep_on if keep_on is not None else {}


# ═══════════════════════════════════════════════
#  ラウンドタイプ → TNLキー
# ═══════════════════════════════════════════════
# ToN ListTool は Variant と Moon を、ラウンド別ではなくこの13枠にまとめて記録する（190/191/192/196〜199/312〜317）。
# ツールの中では、Mystic Moon・Blood Moon・Twilight・Solstice・Special・Cold Night の 6 つのラウンドが
# この 1 つのキー（Special/Moon）を使う。ListTool のキーとの行き来（読むとき配る・書くとき作り直す）は
# distribute_special_moon・listtool_moon_content
SPECIAL_MOON_KEY = "Special/Moon"
# ListTool にだけあるキー（Mystic Moon・Blood Moon）と、前の版のツールが持っていた Moon のキー（Twilight・Solstice）。
# ツールの中には持たない。読み込むときに Special/Moon へ寄せる
LISTTOOL_MOON_KEYS = ("Mystic Moon/ミスティックムーン", "Blood Moon/ブラッドムーン")
LEGACY_MOON_KEYS = LISTTOOL_MOON_KEYS + ("Twilight/トワイライト", "Solstice/ソルスティス")

# Killers の行の「Ghost (Alternate)」の接尾。日本語表示でも英語のまま（前に半角スペース 1 つ）
ALTERNATE_SUFFIX = " (Alternate)"

LOG_TO_TNL = {
    "Classic":           "Classic/クラシック",
    "Classic.exe":       "Classic.exe/Classic.exe",
    "Randomizer":        "Randomizer/Randomizer",
    "8 Pages":           "8 Pages/8ページ",
    "Fog":               "Fog/霧",
    "Ghost":             "Ghost/ゴースト",
    "Punished":          "Punished/パニッシュ",
    "Sabotage":          "Sabotage/サボタージュ",
    "Bloodbath":         "Bloodbath/ブラッドバス",
    "Double Trouble":    "Double Trouble/ダブルトラブル",
    "Bloodbath EX":      "Bloodbath EX/ブラッドバスEX",
    "Cracked":           "Cracked/狂気",
    "Alternate":         "Alternate/オルタネイト",
    "Midnight":          "Midnight/ミッドナイト",
    "Unbound":           "Unbound/アンバウンド",
    "Run":               "Run/走れ！",
    "Mystic Moon":       SPECIAL_MOON_KEY,
    "Blood Moon":        SPECIAL_MOON_KEY,
    "Twilight":          SPECIAL_MOON_KEY,
    "Solstice":          SPECIAL_MOON_KEY,
    "Fog (Alternate)":   "Fog/霧",             # tnl照合は通常Fogスロット
    "Ghost (Alternate)": "Ghost/ゴースト",     # tnl照合は通常Ghostスロット
    "Sabotage star":     "Sabotage star/サボタージュスター",
    "Sabotage murder":   "Sabotage murder/サボタージュマーダー",
    "Special":           SPECIAL_MOON_KEY,
    "Cold Night":        SPECIAL_MOON_KEY,
}


# ═══════════════════════════════════════════════
#  ツールの枠（assets/data/continue_slots.json）
# ═══════════════════════════════════════════════
SLOTS_FILE = "assets/data/continue_slots.json"
CLASSIC_KEY = LOG_TO_TNL["Classic"]
UNBOUND_KEY = LOG_TO_TNL["Unbound"]


@dataclass(frozen=True)
class Slots:
    """ラウンドごとの枠（ツールの独自の番号）。そのラウンドに出ないテラーは外してある"""
    rounds: tuple          # ((キー, (番号, ...)), ...)。画面の並び。Special/Moon もここ
    by_key: dict           # {キー: frozenset(番号)}
    variants: dict         # {番号: frozenset(キー)}: 4000 番台のうち、ListTool のそのキーにも枠があるもの
    moon_keys: tuple       # ((ListTool のキー, (番号, ...)), ...): ListTool にだけあるキーの枠（書き出すときだけ使う）


_NO_SLOTS = Slots((), {}, {}, ())


@functools.lru_cache(maxsize=1)
def slots() -> Slots:
    """枠の表。読めなければ空（debug.log に例外）"""
    try:
        raw = json.loads(config.resource_path(SLOTS_FILE).read_text(encoding="utf-8"))
        rounds = tuple((str(key), tuple(int(i) for i in ids)) for key, ids in raw["rounds"])
        listtool = raw.get("listtool") or {}
        variants = {int(own): frozenset(str(k) for k in keys)
                    for own, keys in (listtool.get("variants") or {}).items()}
        moon_keys = tuple((str(key), tuple(int(i) for i in ids)) for key, ids in (listtool.get("moon_keys") or ()))
        return Slots(rounds, {key: frozenset(ids) for key, ids in rounds}, variants, moon_keys)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        DebugLog.exception("MatchTNL.slots")
        return _NO_SLOTS


def placements(own: int) -> tuple:
    """4000 番台のテラーが枠にあるキー（ツールの置き場所。Special/Moon も含む）"""
    if own < TerrorIds.FIXED_BASE:
        return ()
    return tuple(key for key, ids in slots().rounds if own in ids)


def listtool_has_slot(key: str, own: int) -> bool:
    """ListTool のそのキーにも、そのテラーの枠があるか（.tnl に書いてよいか）。4000 番台のうち、ListTool の
    ラウンドのキーに枠があるのは 192（Bloodthirsty）と Fog・Midnight の 315・316 だけ"""
    return own < TerrorIds.FIXED_BASE or key in slots().variants.get(own, ())


# ═══════════════════════════════════════════════
#  ListTool のリスト → ツールの独自の番号
# ═══════════════════════════════════════════════
def _moon_targets(source: str, own: int) -> tuple:
    """ListTool の Special/Moon（source）・Mystic Moon・Blood Moon の番号 1 つの行き先のキー。
    - Special/Moon: 4000 番台は置き場所のすべてのキーへ（Moon 4 体・Rift Monsters・Meatball Man は Special/Moon、
      Gigabytes は Special/Moon と Classic、Neo Pilot・Evil Purple Foxy は Alternate・Fog・Midnight、Glorbo は Punished）。
      Bloodthirsty（192）だけは Classic のみ（前の版が Special/Moon を見たのは Classic と Moon で、Moon に
      Bloodthirsty は出ない。各ラウンドの Bloodthirsty は各ラウンドのキー）
    - Mystic Moon・Blood Moon（と前の版の Twilight・Solstice）: Moon の中身なので Special/Moon だけ"""
    if source != SPECIAL_MOON_KEY:
        return (SPECIAL_MOON_KEY,) if own in slots().by_key.get(SPECIAL_MOON_KEY, ()) else ()
    if own < TerrorIds.FIXED_BASE:
        return ()
    if own == TerrorIds.BLOODTHIRSTY_CREATURE:
        return (CLASSIC_KEY,)
    return placements(own)


def distribute_special_moon(data: dict) -> dict:
    """ListTool（と前の版のツール）の Special/Moon・Mystic Moon・Blood Moon（と Twilight・Solstice）の中身を、
    ツールの置き場所へ配る。ほかのキーはそのまま。入力は独自の番号の {キー: 集合}。
    ツールの中のリスト（continue_list.json）には使わない——ツールの Special/Moon は ListTool の同じ名前のキーと
    中身が違う（ListTool のはツールの置き場所 4000 番台の寄せ集め）"""
    sources = (SPECIAL_MOON_KEY,) + LEGACY_MOON_KEYS
    out = {key: set(ids) for key, ids in data.items() if key not in sources}
    for source in sources:
        for own in data.get(source, ()):
            for target in _moon_targets(source, own):
                out.setdefault(target, set()).add(own)
    return {key: frozenset(ids) for key, ids in out.items() if ids}


def drop_not_appearing(data: dict, source: str = "", once: bool = False) -> dict:
    """そのキーの枠に無い番号（そのラウンドに出ないテラー）を外す。枠の表に無いキーはそのまま。
    外した件数は debug.log に 1 行（読み込みごと。once なら同じ件数の行は 1 回だけ）。空になったキーは持たない"""
    by_key = slots().by_key
    out: dict = {}
    dropped = 0
    for key, ids in data.items():
        allowed = by_key.get(key)
        kept = frozenset(ids) if allowed is None else frozenset(i for i in ids if i in allowed)
        dropped += len(ids) - len(kept)
        if kept:
            out[key] = kept
    if dropped:
        message = f"{source or 'リスト'} の、そのラウンドに出ないテラー {dropped} 件を外しました"
        if once:
            TerrorIds._report_once("dropped", (source, dropped), message)
        else:
            DebugLog.write(f"[続行リスト] {message}")
    return out


def own_list_from_listtool(data: dict, source: str = "", once: bool = False) -> dict:
    """ListTool の {キー: ListTool の番号の集合} → ツールの {キー: frozenset(独自の番号)}。
    ListTool の番号を独自の番号に直し（8 Pages のキーは 8 Pages の索引・表に無い番号は捨てる）、
    Special/Moon・Mystic Moon・Blood Moon の中身を置き場所へ配り、そのラウンドに出ないテラーを外す"""
    own = TerrorIds.list_from_listtool(data, source, once=once)
    return drop_not_appearing(distribute_special_moon(own), source, once=once)


def listtool_moon_content(data: dict) -> dict:
    """ツールのリストから、ListTool の Special/Moon・Mystic Moon・Blood Moon に書く中身（独自の番号）を作る:
    ツールの Special/Moon の中身と、ほかのキーに置いてある 4000 番台（どこか 1 つでも入っていれば。Bloodthirsty は
    Classic に入っているときだけ）のうち、そのキーの ListTool の枠にあるもの"""
    mine = set(data.get(SPECIAL_MOON_KEY, ()))
    for key, ids in data.items():
        if key == SPECIAL_MOON_KEY:
            continue
        for own in ids:
            if own >= TerrorIds.FIXED_BASE and key in placements(own) and own not in mine:
                if own != TerrorIds.BLOODTHIRSTY_CREATURE or key == CLASSIC_KEY:
                    mine.add(own)
    return {key: {own for own in ids if own in mine} for key, ids in slots().moon_keys}


# ═══════════════════════════════════════════════
#  TNLデータ
# ═══════════════════════════════════════════════
def _listtool_ids(slot_values) -> set:
    """tnl の 1 ラウンドの {"番号": 0/1} → ON の ListTool の番号の集合"""
    return {int(k) for k, v in slot_values.items() if isinstance(v, int) and v != 0}


def load_tnl(path: str) -> tuple[dict[str, set[int]], dict]:
    """.tnl を読む。番号は独自の番号に直す（own_list_from_listtool）"""
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    data = raw.get("data", {})
    listed: dict[str, set[int]] = {}
    for round_key, slot_values in data.items():
        round_key = HOST_SAVE_KEY_ALIASES.get(round_key, round_key)
        if not isinstance(slot_values, dict) or round_key in HOST_SAVE_IGNORED_KEYS:
            continue
        ids = _listtool_ids(slot_values)
        if ids:
            listed[round_key] = ids
    keepOn_set = {key: set(ids) for key, ids in own_list_from_listtool(listed, ".tnl").items()}
    meta = {k: raw.get(k, "") for k in ("list_name", "creator", "created_at")}
    return keepOn_set, meta


# .tnl の読み込みで読み飛ばすラウンドキー。ログ側は LOG_TO_TNL で通常の Fog/Ghost に寄せているので、
# ここで畳むと既存の判定が変わる。無視する（FV）。
# 2026-11-14 に通常の Fog/Ghost へ畳む形を試したが、ListTool がこの 2 つの枠に機械的に
# Classic 全部を書いていて希望が入っていなかったため戻した。
# オルタネイトの希望は Fog/霧 のタブ（134〜169）に入っている。
HOST_SAVE_IGNORED_KEYS = frozenset({
    "Fog (Alternate)/霧 (Alternate)",
    "Ghost (Alternate)/ゴースト (Alternate)",
})


# 2.21.3 の wish_bits はラウンド名の日本語側が変わっているものがある。
# 枠の表（continue_slots.json）は従来のキーなので、読むときに寄せる
HOST_SAVE_KEY_ALIASES = {
    "Randomizer/ランダマイザー": "Randomizer/Randomizer",
}


# ToN が日本語表示のとき、ラウンドの種類だけが訳されて出る（ほかの印は英語のまま。
# 実ログ 29,683 行で確認）。日本語 → 英語の逆引きは、同じ表を 2 つ持たないために
# LOG_TO_TNL・moon のキー・2.21.3 の別名から組み立てる。
# ⚠ ListTool の日本語と ToN の日本語は別物（Run は ListTool が「走れ！」、ToN は「Run」）。
# ListTool 側が言い方を変えると判定が黙って変わるので、tests/test_japanese_round_names.py に
# 組み立てた結果を丸ごと書き写してある
JP_ROUND_TYPES_EXTRA = {
    # ListTool のキーが Special/Moon なので日本語名が入っていない 2 つ（依頼者 2026-11-17）
    "コールドナイト": "Cold Night",
    "スペシャル": "Special",
}
JP_ROUND_TYPES_SKIP = frozenset({"Moon"})   # Special/Moon の日本語側。6 ラウンドが共有する枠の名前


def _build_jp_round_types() -> dict:
    """日本語のラウンド名 → 英語のラウンド名。LOG_TO_TNL ほかから組み立てる"""
    out = {}

    def add(english: str, japanese: str):
        if (japanese and japanese not in JP_ROUND_TYPES_SKIP
                and ALTERNATE_SUFFIX not in english and japanese not in out):
            out[japanese] = english

    for english, key in LOG_TO_TNL.items():
        half = key.split("/")
        if len(half) == 2:
            add(english, half[1])
    for key in LISTTOOL_MOON_KEYS + LEGACY_MOON_KEYS + tuple(HOST_SAVE_KEY_ALIASES):
        half = key.split("/")
        if len(half) == 2:
            add(half[0], half[1])
    out.update(JP_ROUND_TYPES_EXTRA)
    return out


JP_ROUND_TYPES = _build_jp_round_types()


def should_continue(keepOn_set: dict, tnl_key: str, terror_ids: list[int]) -> bool:
    if tnl_key not in keepOn_set:
        return False
    return any(t in keepOn_set[tnl_key] for t in terror_ids)

def parse_terror_ids(a: str, b: str, c: str, round_type: str = "") -> list[int]:
    ids = [int(x) for x in (a, b, c)]
    if round_type in ("Midnight", "Bloodbath"):
        return ids[:3]
    elif round_type == "Double Trouble":
        return ids[:2]
    elif round_type == "8 Pages":
        # A だけでテラーが決まる。B は別物（マップIDでもない）
        return ids[:1]
    else:
        return ids[:1]
