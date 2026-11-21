# ToNAutoBeginner 技術仕様書

対象: `src/` 以下の実装（develop、2026-10-12 時点。コミット 2ef96aa ＋ 置き場所の整理）。
利用者向けの説明は `README.md`。本書は開発者向けに、モジュールの責務・スレッド・状態・データの流れを書く。
関数シグネチャの網羅は目的としない。細かい理由や実測値は各モジュールの docstring・コメントにある。
コードにもコミットにも理由が残っていない決めごとは、§13 に短く書く。

## 1. 全体像

VRChat ワールド「Terrors of Nowhere (ToN)」向けのデスクトップ支援ツール（Windows 専用、Tkinter GUI）。
VRChat のログを窓ごとに tail してラウンドの進行を追い、自爆・Begin・全窓フリーズ・音声アナウンス・
統計の送信などを行う。複数の VRChat の窓（マルチアカウント／マルチクライアント）を同時に扱う。

```
main.py ──▶ mainGUI.App (Tkinter。Tk のスレッド)
              ├─ 窓ごとに LogMonitor（1窓=1スレッド。ログを読んで判定する）
              │     ├─ LogParser          : ログ1行 → LogEvent
              │     ├─ VerifiedTracker    : `Verified` が Begin の受理か定期シグナルか
              │     ├─ RoundDecision / GroupRound / RoundSequence / TerrorReplacement : 判定
              │     ├─ FogEarlyRead       : 霧の看破
              │     ├─ UtilsWatch         : ToN Utils の続行・自爆の判定を読む（設定で ON のとき）
              │     ├─ ActionExecutor     : 自爆・Begin・AFK 対策・速度検知・チェイス・アイテム自動取得・Run リスポーン（実操作）
              │     │     ├─ WindowOperator : 前面に出す・キー・クリック・カーソル・窓の矩形（Win32）
              │     │     ├─ OSCClient / OSCReceiver / OSCQuery : OSC の送信・速度の受信
              │     │     └─ BeginDetect / ItemFetch / RespawnButton / RunFace : 撮影から絵で探す（OpenCV）
              │     ├─ PlaySound / Recorder : 音声・OBS 録画
              │     └─ ConnectDB          : 統計の送信（Supabase）
              ├─ SharedState   : 窓をまたぐ状態（操作のロック・全窓フリーズ・全窓共通の設定）
              ├─ MatchTNL      : 続行リスト（.tnl・ToN ListTool の主催リスト）の読み込み
              ├─ VRChatLauncher / VRChatDiscovery / ToNEntry / SaveLoad : VRChat の起動・窓とログの対応・入室操作・セーブコード
              ├─ WindowArrange : 窓の整列（升の計算）
              ├─ WindowVolume / ToolLauncher / BugReport / AutoUpdate / Migration
              └─ StatisticsGUI → RoundStore / Statistics / ConnectDB : 統計画面
```

## 2. モジュール一覧

`src/` の全モジュール（`tests/` を除く）。

### 画面・設定
| モジュール | 責務 |
|---|---|
| `main.py` | 入口。起動中の目印（ミューテックス）を持ち、`mainGUI.App` を作って `mainloop()`。先頭に Nuitka の参考のコマンド（build.py の `BASE_ARGS` と同じ）。 |
| `mainGUI.py` | 画面。窓タブ・設定の保存（settings.json）・監視の開始/停止（1つのボタン）・VRChat の起動 UI と入室操作・主催リストの追従・キー（停止・開始・自爆キャンセル・チェイス。キーの設定の画面）・窓の整列と配置を覚える・外部ツール・OBS・音量・不具合の報告・自動アップデート。主催リストの `user_save.json` は時刻ではなく中身（`last_active`・`accounts`）のダイジェストで変化を見る。画面のログは行をためて 1 回の差し込みでまとめて流す。 |
| `UiInbox.py` | 別のスレッドから Tk のスレッドへ関数を渡す受付箱（`call_soon`）。別のスレッドは Python の queue に入れるだけで、Tk のスレッドが 50ms ごとに取り出して実行する。Tk のスレッドでないスレッドが Tk を呼ぶと、スレッド 1 本ごとに Tcl の Event とスレッドごとのデータ（約 17KB）が残るため（FC）。閉じるときは残りを実行してから。 |
| `ProcStats.py` | このプロセスの WS・Private・ハンドル数・スレッド数（ctypes）。debug.log に 10 分ごと（`MEMORY_LOG_SEC`）と起動時に 1 行。 |
| `TaskStats.py` | CPU の使い道を仕事ごとに記録する（FI）。スレッドを立てる所は `TaskStats.thread(名前, target, …)` で、終わるときにそのスレッドの CPU を名前ごとに足す（長生きのスレッドは立っている間の CPU を `ProcStats.thread_cpu` で読んだ前回との差）。`mainGUI._log_memory` が 10 分ごとに `snapshot()` で前回からの差（プロセス全体・画面のスレッド・終わった仕事・生きているスレッド・最大 WS の増え）をまとめ、`line()` が debug.log に `[CPU]` の 1 行を書く（上位 `MEMORY_LOG_TOP` 個）。画面のスレッドの内訳（FO）は、UiInbox が取り出して実行した関数と、`@TaskStats.tk_timed` を付けた定期の関数（`_poll_host_save`・`_poll_tool_buttons`・`_log_memory`・`_refresh_cooldown`・`_draw_round_chart`）を、名前ごとに `time.thread_time()` の差で `tk_account` へ足し、`[CPU]` の行の「画面 n秒」の後ろに「（上位: 名前 ×回数 n秒 / …）」で出す（ユーザー操作のコールバックは対象外）。行の末尾に、本体の CPU から画面・終わった・生きている・ほかのスレッドを引いた「未計上 n秒」と、TaskStats が知らない Python のスレッド（zeroconf など。メインスレッド＝画面は除く）の CPU を `Thread.name` ごとに出す「ほかのスレッド: …」を足す（FS）。急増の見張り用に、いま Tk のスレッドで走っている関数の名前の目印（`tk_enter`／`tk_exit`／`current_tk`。`tk_timed` と UiInbox の実行が入れ子でも外側に戻す）と、`snapshot()` とは別の「終わった回数」の累計（`finished_since(mark)` が mark からの差だけを返す）、いま生きているスレッドの名前（`alive_names()`。CPU は読まない）を持つ。 |
| `MemoryWatch.py` | 最大 WS の急な増えの見張り。`MEMORY_JUMP_CHECK_SEC`（5 秒）ごとに `ProcStats.peak_working_set()` を読み、前回から `MEMORY_JUMP_MB`（100MB）以上増えていたら、debug.log に `[メモリ] 急増 +nMB（最大 WS a→bMB）・WS・Private・動いている:・この間に終わった:・ほかのスレッド:・画面:（Tk のスレッドで走っていた関数）` の 1 行を書く（`MEMORY_LOG_TOP` 個まで）。増えていなければ書かず、最初の 1 回は土台を覚えるだけ。`mainGUI.App.__init__` が `start()` で daemon スレッド 1 本（`MemoryWatch`）を立てる（2 回目は何もしない）。監視が止まっていても動き、debug.log だけに書く（画面のログには出さない・Tk は呼ばない）。 |
| `config.py` | 定数（パス・GUI の色・待ち時間・ID・ラウンドの集合など）。`resource_path()` で開発実行と Nuitka の exe の両方から同梱データ（`assets/…`）を引く。 |
| `State.py` | `WindowConfig`（窓ごとの設定）と `WindowState`（窓ごとの実行時の状態）。ロジックは持たない。 |
| `SharedState.py` | 窓をまたぐ状態。`_GLOBAL_ACTION_LOCK`・全窓フリーズ4種（`_Freeze`）・全窓共通の設定（`_Setting`）・前面の貸し借り・掴んでいる窓の一覧。 |
| `HotKey.py` | キー名の検証・表記・捕捉。 |
| `UIFont.py` | 日本語を持つフォントを PC にあるものから選ぶ。 |
| `SecretStore.py` | OBS のパスワードを DPAPI で暗号化して保存する。 |
| `AccessCheck.py` | 動かしてよいかをサーバー（Supabase の `rpc/check_access`。`supabase/check_access.sql`）に聞く。送るのは自分の UID（読めなければ null）と版だけ。答えは `{"allowed": bool}` だけ（ほかのキーが付いていても無視する）。聞くのは、起動時（`enforce_startup`。画面を出す前・待ちは `ACCESS_STARTUP_TIMEOUT_SEC`）、マクロを始めた各窓（`LogMonitor._verify_access`）、動作中のログインの行（`enforce`）、以後 `ACCESS_MEMORY_SEC`（1 時間）ごと（`recheck_async`）。締め出し（`allowed` が偽）なら何も出さずにプロセスを終える（`_TERMINATE`＝`os._exit`）。サーバーに聞けないときは、手元の記録（`%APPDATA%\ToNAutoBeginner\access.dat`。UID の SHA-256 ごとの最後の OK の時刻と締め出しの印。DPAPI で包む）で決める: 締め出しの印があれば締め出し、最後の OK から `ACCESS_GRACE_SEC`（3 日）未満なら動かす、それ以外は動かさない（窓は画面のログに 1 行出して待ち、`ACCESS_RETRY_SEC` ごとに聞き直す）。UID が読めない窓は、サーバーに聞かず常に動かさない（`NO_UID`。ログインの行を待つ）。聞く先（URL と鍵）は exe に同梱した `.env` だけ（環境変数・exe の隣の `.env` では変えられない）。 |
| `ToolLauncher.py` / `ProcessCheck.py` | 外部ツールの起動、プロセスの生死（ToolHelp スナップショット）。一覧は `RunningNamesCache`（App が 1 つ持ち、主催リストの元とツールのボタンで共有。FO）で取る: `names()` は前回から `PROCESS_LIST_MIN_SEC`（10 秒）以内なら前回の一覧、`watch(名前)` は前回の一覧で見つけた PID の生死だけを `is_pid_alive` （PID を開いて終了コードと exe 名を見る。数 µs）で見て、消えた・未発見のときだけ（10 秒に 1 回まで）一覧を取り直す。 |
| `WindowArrange.py` | 窓の整列の升の割り方と矩形の計算だけ（Win32 は呼ばない。動かすのは `WindowOperator`）。 |

### ログと判定
| モジュール | 責務 |
|---|---|
| `LogMonitor.py` | 1窓を1スレッドで監視する中心。ログを読み、`WindowState` を更新し、判定して `ActionExecutor` に操作を頼む。イベントの種類ごとに `_HANDLERS` からメソッドを引く。 |
| `LogParser.py` | ログ1行を `LogEvent`（種類＋付帯情報）にする。状態を持たない。 |
| `VerifiedTracker.py` | `Verified` の行が Begin の受理か、約300秒ごとの定期シグナルかを、ログの時刻で見分ける。 |
| `TerrorIds.py` | ツール独自のテラー番号（`assets/data/terror_ids.json`。0〜999 Classic・1000〜 Alternate・2000〜 Unbound・3000〜 8 Pages・4000〜 固定の表）の表と、番号の入口・出口。`from_log`（ログの番号 → 独自の番号。Alternate の枠は 1000＋、Unbound は 2000＋、8 Pages は 3000＋ページ。**この 1 か所だけが足す**。`LogMonitor._own_killer_ids` が呼ぶ）・`from_listtool`／`to_listtool`／`list_from_listtool`／`list_to_listtool`（.tnl・.tnnl・主催リストとの境）・`own_from_legacy`／`own_from_legacy_round`／`migrate_legacy`（前の版のファイルと無印の `ToNRounds` を移すときだけ）・`statistics_id`／`statistics_ids`（8 Pages の行を通常の同じテラーに足す）・`name`／`icon`／`game_id`。表にない番号は `#番号` と名前を出し、debug.log に 1 回だけ残す。import するのは `config` だけ。表が読めなければ例外（番号が引けないまま動かさない）。 |
| `MatchTNL.py` | .tnl と ToN ListTool の主催リスト（`host_state.sqlite3`）の読み込み。ToN ListTool の番号 → 独自の番号の変換はここ（`TerrorIds.list_from_listtool`。主催リストは人ごと・`once=True` で debug.log を重ねない）。`slots()`（`continue_slots.json` v2: ラウンドごとの枠と `listtool.variants`・`moon_keys`）・`placements`・`distribute_special_moon`（ToN ListTool の Special/Moon・Mystic Moon・Blood Moon を、ツールの「Special/Moon」1 つへ振り分ける）・`drop_not_appearing`（出ないテラーを取り込まない）・`own_list_from_listtool`・`listtool_moon_content`（書き出しで ToN ListTool の 3 つのキーを作り直す）。ログのラウンド → 続行リストのキーは `LOG_TO_TNL`（Mystic Moon・Blood Moon・Twilight・Solstice・Special・Cold Night は全部 `Special/Moon`）。全窓で共有する `SharedLists`。ビット列 → ID の集合の変換は同じビット列なら覚えた結果を使う。 |
| `RoundDecision.py` | 続行するか・3クラ解放（DTM/Waldo）の対象かの判定。`list_continues` は続行リストだけで見た判定（`decide_killers` と続行表のラベルが使う）。続行リストのそのラウンドのキーだけを見る（Special/Moon の予備の判定はない。ラウンドがもう `Special/Moon` を指す）。 |
| `ContinueList.py` | ツールの中の続行リスト（`continue_list.json` version 2。独自の番号）。全窓が共有する今の中身・保存・生存したら外す（`remove_survived`）。前の版（ToN ListTool の番号）のファイルは初回の読み込みで直して保存し直し、直す前を `continue_list.json.listtool.bak` に残す（すでにあれば上書きしない。.bak が書けなければ直さない。直すものがない空のデータは書き換えない）。 |
| `ContinueTable.py` | 続行表（GH・GR）。窓ごとの続行無効・デフォ続行の表（`WindowTable`: `disabled`／`default`／`disabled_from`／`default_from`／`item_switch`。`Store.windows` の窓の番号 → `WindowTable`）と、名前を付けたひな形のプリセット（`Store.disabled_presets`／`default_presets`。最初は 0 個）。プリセットを選ぶと中身を窓の表に**適用する**（`with_applied_preset`。以後は別もの）。窓のドロップダウンの表示は `display_name`（空なら「なし」・最後に適用したプリセットの中身が同じならその名前・違えば中身が同じ先頭のプリセット・なければ「-」）。プリセットの操作は `with_saved_preset`（上書きもここ）・`with_renamed_preset`・`with_deleted_preset`（窓の表は変えない）。判定は `table_for(store, 窓の番号, 持っているアイテム)`: その窓の `item_switch` が ON でアイテムごとの設定が当てはまれば、種類ごとにその設定のプリセットの中身（`override`・`effective_body`）。続行リストへ重ねる `apply`、判定の行に付ける `overlay_label`、.tnl／.tnnl の取り込み（`from_tnnl` も ToN ListTool の番号を直して Special/Moon を振り分ける）、保存・読み込み（`continue_table.json` version 5。一時ファイルに書いて置き換える。v1〜v4 は初回の読み込みで今の形に直し（`from_v4`）、直す前を `continue_table.json.v4.bak`（番号を直したときは `.listtool.bak`）に残す。すでにあれば上書きしない・残せなければ書き換えない。v3 までの「既定」は同じ読み込みで片づける（`drop_legacy_preset`））。今の表は `current()`／`set_current()` で全窓・画面が共有し、中身は書き換えず差し替える。 |
| `ContinueTableGUI.py` | 続行リスト・窓の表の編集画面（`ContinueTableWindow`）。`window_idx` がなければ続行リストだけの画面（切り替え・プリセット・アイテムごとの設定は出さない。下に .tnl の読み込み・書き出しの呼び出し側の関数）、あれば窓の表の画面（`kind` はその種類。題名「窓N の続行無効」。上の段にプリセットの操作の対象のドロップダウンと「プリセットとして保存…」「名前変更」「削除」、下に「アイテムで切り替え（全窓共通）」の欄と、その種類の読み込みのボタン。押す・全選択・全解除・読み込みはその窓の表に効く。`refresh_tables` は画面の外で表・プリセットが変わったときの見た目の直し）。ラウンドは左の一覧で選ぶ（`assets/data/continue_slots.json`。Special/Moon は 1 つのタブ）・テラーのアイコンの格子は `tk.Canvas` に直接描く（`layout_for` が Classic 134・Alternate 36（逆三角）・Unbound 84 の全部を描き、8 Pages・Special/Moon の特別のブロックとバリアントの段（4000 番台）を決める。そのラウンドに出ないテラーは `LEVELS["gone"]` の「選べないマス」: 暗い絵・枠なし・押しても何も起きない・全選択／全解除の対象外・ツールチップ「（このラウンドには出ません）」。選べる番号の集合は `_available`）。`assets/icons` のシートを OpenCV で切り出して 40px に拡大し、明るさ 3 種の PNG を `tk.PhotoImage` にして持つ（`TerrorIds.icon`）。絵がない番号は名前の札。押したセルだけ `itemconfigure` し、`set_current` はその場で・保存は `after(300)` でまとめ、閉じるときに残りを保存。 |
| `GroupRound.py` | 干し芋／焼き芋のインスタンスのルール（と、プライベートの Sabotage）。 |
| `RoundSequence.py` | ラウンドの並び（通常・特殊）から Moon の解放状況を推定する。 |
| `TerrorReplacement.py` | 置き換えテラー（Atrached・Hungry Home Invader・Bloodthirsty・Evil Purple Foxy・Glorbo・Gigabytes など）の合図の行（`SIGNALS`）と差し替えの表（`TABLE`）。 |
| `FogEarlyRead.py` | 霧の看破（`[NetworkProcessing]` のオブジェクト名から公開前にテラーを特定）の許可と、名前ごとの答え合わせの記録。 |
| `UtilsWatch.py` | ToN Utils のログ（`ton-utils.log`）の press・hold・許可の変化を読み、Utils の source を窓に対応づける（`save-history.sqlite` の `logs` の source・started だけを読み取り専用で読む）。全窓で1つ（`shared()`）。 |
| `ReadJson.py` / `ItemCatalog.py` | terrors.json・item.json の読み込みと引き方。terrors.json の番号は独自の番号（8 Pages の行の `id` はページ番号そのもので `list_id` はない。ツールの中の番号は 3000＋`id`）。 |

### 操作
| モジュール | 責務 |
|---|---|
| `ActionExecutor.py` | 実際の操作。自爆（背面へキー）、Begin（移動・押し方・押し直し・位置合わせ）、DTM/Waldo の AFK 対策、速度検知、チェイス、アイテム自動取得、アイテムロスト時に窓を前面に出すことと音声、死んだ・生き残ったときにアイテムを落とす、Run のリスポーン。移動の実測（`MotionSampler`）。 |
| `WindowOperator.py` | Win32 の操作。前面に出す・背面へのキー・クリック・カーソル・窓の矩形と移動・前面の貸し借り（`FrontLoan`）。VRChat を前に出すたびに `config.CURSOR_LOCK_KEY`（Tab）を押して離し、カーソルを中央に固定する（`lock_cursor`。依頼者の実測。浮いているかは見ない。その窓が前面のときだけ押す）。 |
| `OSCClient.py` / `OSCReceiver.py` | VRChat への OSC 送信（移動・視点・UseRight・Drop）と、速度（VelocityMagnitude）の受信。受け方は窓ごとに「OSCQuery → 届かなければ固定ポート」（固定ポートで 1 通も受けていない間に OSCQuery で届いたら OSCQuery に切り替える）。固定ポートの受信（`_run`）は、先頭が `/avatar/parameters/VelocityMagnitude` か `/avatar/parameters/Grounded`（NUL 終端込み）でないデータを `parse_message` せずに捨てる（FO）。 |
| `OSCQuery.py` | ツールに1つの OSCQuery のサービス（HTTP＋mDNS）。VRChat が送ってきた値を、送り元のポート → プロセス → 窓で振り分ける。 |
| `BeginAdjustShots.py` | Begin の位置合わせの各段の撮影を、見つかった四角と照準を描いて残す（1/2 の JPEG。新しい 10 組）。 |
| `BeginDetect.py` / `BeginMiss.py` / `ScreenCapture.py` | 画像で `[ BEGIN ]` を探す（PrintWindow で背面の窓も撮る）、見つからなかった撮影を残す。 |
| `ItemFetch.py` | アイテム自動取得。OSC で店へ移動し（Begin の位置から: 柵は速度で当たったのを見て跳び、跳んだ後の着地 2 回で越えた。速度を受け取れない窓は決め打ち。ツールが Begin を押さない回はリスポーン位置から: 左 → 0.4 秒後に左前へ歩き、接地が 0.20 秒以上外れて戻った着地で止まって左へ 90 度。`move_to_shop_from_spawn`）、SIFT＋ホモグラフィで店のボタンを見つけ、視点を回してクリックする。HUD に掛かるなら店の画面を真ん中へ寄せる。 |
| `FetchMiss.py` | アイテム取得で「店の画面」「Have Plush の行」が見つからなかったとき、と Guidance Plush の装備を確かめられなかったとき（行を押す前と Equip を待った後の 2 枚）の撮影を残す（不具合の報告には撮影のチェックがあるときだけ）。 |
| `RespawnButton.py` | Esc のメニューの「リスポーン」のボタンを撮影から絵で探す（Run のリスポーン）。 |
| `RunFace.py` | Run のリスポーンの後、玉座＋階段の切り出し（`assets/templates/run/throne.png`）を特徴点（SIFT＋ホモグラフィ）で撮影から探し、玉座の軸の x（真正面からのずれ）と大きさ（倍率）を測る（FOV・解像度が違っても見つかる。閾値の根拠は `config.RUN_FACE_FEATURE_*`）。受け入れなかったときだけ、階段の上の構造の絵の照合（倍率 0.85〜1.15）を保険に使う。 |
| `RunPos.py` | Run の位置合わせのためのデータ集め（撮って残すだけ）。止まっているときの基準の撮影と、Run の後の撮影を等倍の PNG で残す。 |
| `ToNEntry.py` | 入室直後の選択画面を自動で進める（OSC の横移動＋クリック）。セーブコードを貼る流れ（`load_code`）。 |
| `SaveLoad.py` | Save/Load のコード欄・入力欄を絵で探す所と、クリップボード。コード欄は最初に特徴点（SIFT＋ホモグラフィ）で板を探して欄の左寄りを押し、受け入れられなければ今の照合（0.8）。見つからなければ 3 秒（0.5 秒おき）撮り直し、数字だけを debug.log に。セーブコードはどこにも書き出さない（コード欄が写る撮影も残さない）。 |

### 起動・外部連携・統計
| モジュール | 責務 |
|---|---|
| `VRChatLauncher.py` / `VRChatDiscovery.py` | Steam から `launch.exe` を探して窓ごとに `--profile=N`・`--osc=` で起動、窓とログの対応付け（プロセスの起動時刻とログの作成時刻）。 |
| `AutoUpdate.py` | GitHub Releases の最新版と比べて exe を差し替える。古い展開先も消す。開発実行では無効。 |
| `Migration.py` | exe 単体で動いている人をインストーラー版へ移す（Setup を落として画面なしで実行。入れる場所は元の exe のフォルダ）。開発実行では無効。 |
| `PlaySound.py` | MCI（winmm）で音声を鳴らす。 |
| `WindowVolume.py` | Windows のアプリごとの音量で、窓の状態ごとに VRChat の音量を変える。見張りのスレッドが Core Audio を使い、止めると元の音量に戻す。 |
| `Recorder.py` / `OBSClient.py` | 続行ラウンドと突入フリーズのラウンドを OBS（obs-websocket v5）で録る。スイッチは別々（続行は `obs_record`・突入フリーズは `obs_record_freeze`。どちらもデフォルト OFF）。開始は続行と決まった瞬間（`on_continue_start`）と、窓が突入フリーズに入った瞬間（`on_round_freeze_start`。`LogMonitor._enter_round_freeze` の `round_freeze_start(st)` の直後の 1 か所。放置モードは `_enter_round_freeze` が先に返すので録らない）。終了はどちらも最後の窓の RoundOver から `OBS_RECORD_TAIL_SEC` 秒後（フリーズの解除では止めない）。1 本を全窓で共有し、手動の録画には触らない。`on_round_over` はどちらかが ON なら受ける。両方 OFF にしたときだけ GUI がこのツールの録画を止める。通信は専用のスレッド。 |
| `ConnectDB.py` | Supabase との通信。ラウンドの送信（`rpc/register_round_v2`。独自の番号と `p_players`）、transformed_uid の取得（`rpc/get_transformed_uid`）、統計画面の差分取得（`fetch_rounds(..., table=)`。既定は `ToNRounds_v2`）。`.env` がなければ何もしない。 |
| `RoundStore.py` / `Statistics.py` / `StatisticsGUI.py` | 統計画面。DB の差分を手元の SQLite に取り込み、手元で集計する。二項分布の検定。`RoundStore` は取り込み元（`Source`。今は v2 だけ）ごとに取り込んだ位置を別に覚え（meta の `initial_done:v2`・`synced_to:v2` など。404 でも巻き戻さない）、`sync_all()` で全部を取り込む。`rounds` の列 `players` はラウンド開始時の人数（自分を含む・不明は NULL）。前の版の rounds.sqlite は初回に独自の番号へ直し（1 つのトランザクション）、直す前を `rounds.sqlite.listtool.bak` に残す。8 Pages の行は 3000 番台のまま貯め、集計のときだけ通常の同じテラーに足す（`TerrorIds.statistics_id`）。 |
| `DebugLog.py` / `BugReport.py` | debug.log（秘密・ユーザー名を伏せる）と、不具合の報告（Discord の Webhook。窓を複数・全部選べる）。 |
| `UnitTest.py` | テストを回す入口（`tests/test_*.py`）。 |

## 3. スレッド

| スレッド | 何をするか |
|---|---|
| Tk のスレッド | 画面。ほかのスレッドからは `after(0, …)` で渡す。重い処理（プロセスの一覧・SQLite・窓の整列）は置かない。 |
| 主催リスト・外部ツールの確認 | 3秒ごとに裏のスレッドで読み、結果だけを Tk のスレッドで当てる（`_poll_host_save`・`_poll_tool_buttons`）。 |
| keyboard のフック | 停止・開始・自爆キャンセル・チェイスのキー。押した・離した通知のたびに見る（ポーリングしない）。 |
| LogMonitor（窓ごと） | `LOG_POLL_INTERVAL`（0.3秒）ごとにログの追記を読み、行ごとに `_process`。 |
| 操作のデーモン | 自爆・Begin・AFK 対策（DTM/Waldo・Glorbo のループと、ラウンド開始ごとの AFK 回避の見張り `do_afk_watch`）・フリーズの遅延解除・Utils の判定待ち（`_wait_utils`）・Run のリスポーンなど（§5.1）。`LogMonitor._start_daemon`。UtilsWatch は自分のスレッドを持たず、ここから読む。 |
| OSC の受信（窓ごと） | 速度を受け続ける（監視中ずっと）。OSCQuery で届かなければ固定ポートへ切り替える待ちのスレッドもある。 |
| OSCQuery のサービス | HTTP・UDP の受け口・mDNS での公開（ツールに1つ。最初の監視か VRChat の起動で立て、ツールを閉じるまで出したまま）。 |
| 音量の見張り | `WindowVolume`。窓の状態に合わせて音量を変え続け、止めると元に戻して COM を片付ける。 |
| 移動の実測 | `MotionSampler`。移動の間に速度と接地を読み、離してから少し後に debug.log へ1行。 |
| チェイス・UseRight の連打・視点の戻し | `ActionExecutor` が必要な間だけ立てる。 |
| 入室操作 | VRChat の起動の後、窓ごとの入室（選択画面・セーブコード・Begin）と、Begin の受理の後の Guidance Plush（窓ごと）。 |
| 窓の整列 | 「窓を整列」で裏のスレッド（全画面・最小化の窓を戻すのに待つため）。 |
| Recorder のワーカー | OBS との通信。LogMonitor はキューに入れるだけで待たない。 |

## 4. 状態

### 4.1 `WindowConfig`（窓ごとの設定）
`hwnd`・`log_path`・自動 Begin・自動自爆・DTM/Waldo 続行・OSC のポート・ラウンドごとの自爆/続行の指定（`skip_rounds`・`continue_rounds`。インスタンスが変わると外す）・全窓フリーズの選択（`freeze_8pages`・`freeze_punish`・`freeze_rounds`。窓ごとに持ち、settings.json の `window_freezes` に保存する）・音声のパス。
窓数を変えて窓タブを作り直しても、各窓の設定と割り当ては引き継ぐ（`WindowTab.snapshot`/`restore`。減らした窓の分も、ツールを閉じるまで覚えておく）。

### 4.2 `WindowState`（窓ごとの実行時の状態）
LogMonitor が1窓に1つ持つ。主なもの:
- ラウンド: `in_round`・`round_type`・`terror_ids`・`map_id`・`round_seq`（ラウンドごとに増える。遅れて動くタスクが自分のラウンドかを見る）
- インスタンス: `instance_type`・`instance_access`・`instance_id`・`players`・`players_known`
- Begin: `begin_done`・`round_end_seen`・`begin_move_done`・`last_begin_press_at`・`pending_verified_time`
- アイテム: `item_id`（ロストの判定用）・`held_item_id`（所持の表示と自動取得用）・`last_lost_item_id`・`waiting_for_equip`
- フリーズの保持: `equip_freeze_held`・`continue_freeze_held`・`speed_freeze_held`・`round_freeze_held`・`front_loan`
- 置き換えの合図: `TerrorReplacement.flags()` の属性（ラウンド開始で落とす）
- Utils: `utils_anchor_time`・`utils_anchor_seq`（起点の行）・`utils_wait_seq`・`utils_reason`
- 霧の看破・3クラ・自爆の流れ（`suicide_seq`・`suicide_cancelled_round`）・開始した回（`run_id`）など

### 4.3 `SharedState`（全窓で共通）
- `_GLOBAL_ACTION_LOCK`: 前面を切り替える操作（前面に出す・クリック・カーソルの差し込み・リスポーンのメニュー）は必ずこれを取る。1度に1窓だけ。
- 全窓フリーズ4種（§5）。
- 全窓共通の設定（`_Setting`）: インスタンスタイプ・自爆キー・放置モード・速度検知（ON/OFF のボタン）・続行リストの供給元（`"host"`/`"tnl"`）・アイテム自動取得とその感度・アイテム取得→Begin モード・アイテムを落とす（`continue_drop_item`）・続行ラウンドの後に窓を戻す（`continue_restore_window`）・フリーズと窓位置はラウンド終了まで（`continue_restore_at_round_end`。既定 ON。続行フリーズの解除と窓位置リセットを RoundOver から数える。OFF なら死亡から数え、窓位置は続行フリーズが外れた瞬間から数える）・続行の後は自動Beginしない（`no_begin_after_continue`。既定 OFF）・2, 3枠目のBloodthirstyを待つ（`wait_bloodthirsty`。既定 ON）・チェイスを使う（`chase_enabled`）・Utils の判定に従う（`follow_utils`）・待機列に入れるようになったら知らせる（`queue_notify`。既定 ON。OFF なら待機列の見張りを止める）・Run リスポーン（`run_respawn`）・ログのオーバーレイの位置・大きさ・透明度・開いていたか（`log_overlay` = `{"rect": [x, y, w, h] か null, "alpha": 0.2〜1.0, "open": 真偽}`。位置・大きさはドラッグとつまみを離したとき、透明度はつまみを動かしたとき、開いていたかは開閉したときに保存。保存した位置の中心がどのモニターの上にもなければ位置だけ左上 `+10+10` に戻す。無い・壊れた値は左上・520x320・0.75・閉じている。開いたままツールを閉じると、次の起動で開く）・開始した回・ツールの窓を隠しているか。
- 掴んでいる VRChat の窓・当ツール自身の窓。

### 4.4 続行リスト（`MatchTNL.SharedLists`）
続行リスト・参加者別の希望・参加者・タブを、画面と全窓の LogMonitor が同じ1つで持つ。
**中の dict は書き換えず、新しい dict を代入して差し替える**（`clear()`→`update()` の途中で判定した窓が空のリストを見て自爆しないように）。

## 5. 全窓フリーズ

| 種類 | 開始 | 解く |
|---|---|---|
| 続行 | 続行ラウンド（アナウンスが鳴るもの）が決まったとき。DTM/Waldo の続行は開始しない | `continue_restore_at_round_end` が ON（既定）の窓は RoundOver から猶予の後、OFF の窓は死亡から猶予の後（どちらも `_release_continue_freeze_after_delay`。DTM/Waldo は常に死亡から）／次のラウンド開始 |
| 装備待ち | アイテムロストの窓。自動で取りに行かない窓は Begin が通ったとき（通らなければ開始しない）、取りに行く窓は店で一時的に前面にしてボタンを押す間だけ、アイテム取得→Begin モードは Begin の前（ロストした回はツールは移動もしないし押さない。装備も Begin も利用者がして、その Begin の受理で解く。FY・FZ）。開始した順に並び、先頭の窓だけが前面に出る＋音声 | 装備＋Begin の受理から猶予の後（Begin を押さない窓は装備から猶予の後）・取りに行く窓は店の操作の後（取れた・取れない・時間切れとも）／ラウンド開始 |
| 速度検知 | 速度で 8 Pages / Punished と分かったとき（その窓の設定で選ぶ） | 8 Pages はアイテムを取ったら猶予の後／ラウンド開始で必ず |
| 突入 | その窓で選んだ種類のラウンドに入ったとき（Sabotage は Sus player の行で murder／star に分ける。行は開始の行より前に来る） | 死亡から猶予の後／ラウンド開始で必ず |

- 続行フリーズの死亡による解除は、待っている間に猫（Maxwell）で復活した（「LOL JK, REBORN!」の行）ら、死亡を取り消してしない（復活の後に本当に死んだら、その死亡から数え直す）。`continue_restore_at_round_end` が ON の窓は死亡からは予約しないので、取り消す対象が無く、フリーズは RoundOver から猶予の後まで保たれる。突入フリーズの死亡による解除も同じ。
- どれも `_Freeze`: フリーズ中の窓の数で管理し、0 になったら解除。窓ごとの保持（`*_held`）で多重登録・多重解除を防ぐ（足していない窓が引くと、別の窓の本物のフリーズを解いてしまう）。
- 前面を要する操作（Begin のクリックなど）の前に `ActionExecutor._wait_other_windows()` で待つ。自分が開始した分は待たない。移動（OSC・背面のキー）は前面を奪わないので待たない。自爆も背面送信なので待たない。
- フリーズのために前面にした窓は、その窓のフリーズが全部解けたら元の窓に戻す（`FrontLoan`）。
- 画面の「フリーズ」の枠に、フリーズ中の種類と窓を出す。
- 停止（`mainGUI.App._stop`）と開始で4種とも強制的に解除する（`SharedState.begin_run`）。停止の順番は:
  1. 入室操作を止める・掴んでいる窓の記録を消す
  2. **監視を全部止める**（`LogMonitor.stop`）
  3. 音量を元に戻す（見張りが「戻し終えた」まで最大 `WINDOW_VOLUME_STOP_WAIT_SEC` 1秒。COM の片付けは待たない。前はスレッドの終わりを3秒待っていて、停止が毎回3秒かかった）
  4. フリーズを解く（`begin_run`）など
  監視を先に止めるのは、ほかの窓のフリーズ明けを待っていた窓が止まる前に起きて自分のフリーズを開始し、次の開始まで全窓が止まったままになるのを防ぐため。音量を待っている間に、止めたはずの窓が Begin の移動を始めることもあった。
  さらに窓は開始した回（`WindowState.run_id`）を持ち、前の回の窓は開始できない・解けない（止めた後も動き終わっていないスレッドのため）。
- 押している最中の移動（OSC の長押し・背面のキー）は、停止でその場で離す（`stop` を渡す）。
- インスタンスを抜けた（入室の行 Joining）・VRChat の窓が消えた（`WindowOperator.window_exists` を `WINDOW_ALIVE_CHECK_SEC` ごとに見る。`window_alive` が渡された監視だけ）とき、`LogMonitor._abandon_round` がその窓のラウンドを「終わった」として片づける: `in_round` を落として `round_seq` を進める（番号を見ている遅れた予約・Begin の待ち・押し直し・取得・連打がこれで止まる）・まだ送っていない統計は送らない（Killers の行で送り済みの分は取り消さない）・ラウンドと Begin の受理の印を戻す・続行・突入・速度検知・装備待ちのフリーズを外す（Begin を押す窓の装備待ちも）・続行・突入で始めた録画を止める。何も無いとき（最初の入室など）は行を出さず、2 回続けて呼んでも二重にならない。
- ToN 以外のワールド（入室の行の wrld が `TON_WORLD_ID` と違う）に入った窓は、`WindowState.in_ton_world` が偽になり、`ActionExecutor.can_operate` が偽（操作しない。判定・音・自爆のキー・手で押す移動は今のまま）。ToN に戻ると再開する。入室の行を見るまでは真。監視開始の遡りも最後の入室の行で決める。

### 5.1 非同期タスクの寿命

`_start_daemon()` で起動するタスクは寿命が3種類ある。停止・中断・キャンセルの仕組みを足すときは、この表に従うこと。

| タスク | 起動元 | 寿命 | ラウンド開始で |
|---|---|---|---|
| `ActionExecutor.do_skip` | 判定・放置モード・グループ・指定ラウンド・Utils の hold | そのラウンド中 | 起動される側。`round_seq` で自己判定 |
| `ActionExecutor.do_open_special_round_loop` | DTM/Waldo・Glorbo の続行 | そのラウンド中 | 起動される側。ラウンド終了で自己停止 |
| `LogMonitor._delayed_decision` | テラー確定（置き換えの合図待ち。通常 0.3 秒、枠で待つときは最大 11 秒） | 通常は数百ミリ秒、枠で待つときは最大 11 秒 | 起動される側。`round_seq` で自己判定 |
| `LogMonitor._wait_utils` | Utils の判定に従う窓のテラー確定 | そのラウンド中（最大 `UTILS_WAIT_SEC`） | `round_seq` で自己判定 |
| `ActionExecutor.do_run_respawn` | Run のラウンドの開始 | そのラウンド中 | ラウンドが変わったら移動をやめる |
| `ActionExecutor.do_after_round` / `do_begin_again` | RoundOver ／ 定期の Verified と分かったとき | ラウンド**間** | **畳んでよい** |
| `ActionExecutor.do_speed_detect` / `do_speed_strafe` | Verified Round End ／ 受理した Verified | ラウンド**間** | **畳んでよい**。`in_round`/`round_seq` で自己停止 |
| `LogMonitor._release_equip_wait_after_delay` | Begin の受理・装備 | **後始末** | **畳んではいけない** |
| `LogMonitor._release_continue_freeze_after_delay` | 死亡・RoundOver | **後始末** | **畳んではいけない** |
| `LogMonitor._release_round_freeze_after_delay` / `_release_speed_freeze_after_delay` / `_release_equip_freeze_after_equip` | 死亡・アイテム取得・装備 | 後始末 | `round_seq` が変わっていれば何もしない（ラウンド開始側が解除済み） |

**後始末を畳んではいけない理由**: Begin の受理の直後にラウンドが始まるのが正常な流れなので、「ラウンド開始でその窓のタスクを畳む」を素朴に作ると、
`_release_equip_wait_after_delay` が `equip_freeze_end()` を呼ばずに終わり、装備待ちフリーズが解けずに**全窓が止まり続ける**。
受理の時点で `waiting_for_equip` は落としてあるので、ラウンド開始側の解除は効かない。この遅延タスクが唯一の解除者。

## 6. 1行の流れ

```
VRChat のログ（追記）
   │ LogMonitor._run: 0.3秒ごとに追記を読む
   ▼
LogMonitor._process(line)
   ├ ログの時刻を st.log_now に（判定はログの時刻で行う）
   ├ LogParser.parse(line) → LogEvent
   ├ [NetworkProcessing] → 霧の看破（_on_network_object）
   └ LogMonitor._HANDLERS[event.kind] のメソッド（_on_round_start・_on_killers_set・_on_verified …）
```

主なイベント:
- **ラウンド開始**: ラウンドごとの状態を落とす。Moon の何回目か（`RoundSequence`）、突入フリーズ（開始した瞬間に録画の開始も知らせる。上の `Recorder.py`）、ラウンド開始でのアイテムロスト、Run ならリスポーン（§9）。テラーを持たないラウンド（Moon・Run・Special）はここで統計を送る。
- **テラー確定**（Killers set / revealed・Enrage・Stunned・Joy・Evil Purple Foxy・看破）→ `_on_killers` → `_plan()` で手順を決めて `_decide()`。置き換えで結論が変わるときだけ合図を待つ。Utils の判定に従う窓は Utils を待つ（§9）。
- **置き換えの合図**（`EVENT_REPLACEMENT`）: 知らせる → `TerrorReplacement.TABLE` で差し替える。
- **RoundOver**: チェイス停止・録画の終了予約・続行フリーズの解除予約・アイテムロストの案内・`do_after_round`。
- **死亡（You died.）・生存（Lived in round.）**: そのラウンドで先に来た方で 1 回、アイテムを落とす（`_drop_when_round_ends`）。
- **Verified Round End**: Begin を押せる合図。アイテムロストの判定・速度検知の開始。
- **Verified**: `VerifiedTracker` で受理か定期かを見分ける（予定は「最後の定期 + 300 秒」、許容 ±2.0 秒。倍数では追わない）。受理なら `begin_done`。15秒以内にラウンドが始まらなければ定期だったとして押し直す（15 秒はログの時刻と、受理した時点の壁時計 `begin_accepted_at` の両方で測り、どちらかが過ぎれば進む。その窓のログに次の行が来なくても進むため。`_run` は行を処理してから確認するので、読み取りが遅れているだけで定期と決めることはない。そのラウンドにアイテム取得で店へ行っていたら、Run の後と同じくリスポーン → Begin 前の移動から。押し直しの流れであきらめても、あきらめた窓のやり直し（§8）に入る）。

## 7. ラウンドの判定

1. 続行リストの供給元: ToN ListTool が動いていて、参加者・待機の誰かが続行リストを持っていれば主催リスト（`host_state.sqlite3`）、それ以外は .tnl。取れない状態（ListTool が見えない・ファイルが無い・読み込みの失敗）が `HOST_LIST_LOSS_GRACE_SEC` 続いたら、ツールの続行リストへ切り替える（画面に `[続行リスト] ツールの続行リストへ切替（理由）`。読み込みの失敗が続いたときの理由は `主催リストを N 秒読めません: …`）。猶予の間は前の主催リストのまま使い、画面には出さない（debug.log に `[主催リスト] 一時的に取れません（猶予中）` / `読み込み失敗（猶予中）`、読めたら `読み込みが戻りました（N 秒）` の 1 行ずつ）。主催リストを使っていないときの読み込みの失敗は、画面にも debug.log にも出さない。切り替えた後は、ほかの人がいる窓（自動自爆 ON）は主催リストが無いので自爆を止める（`LogMonitor._host_list_missing`）。
   主催リストの判定は、全種類の窓（公開・その他のグループ・Emerald City・焼き芋・干し芋・private 相当）で、ToN ListTool のタブを使わず、その窓にいる人の表示名で引く（`LogMonitor._effective_wishes`・`_keep_on_base`。ListTool はタブの番号に中身を固定せず、別のインスタンスのタブへ対応づけて自爆の誤爆が起きたため。焼き芋・干し芋・private 相当は依頼者 2026-11-19、全種類は依頼者 2026-11-20）。タブの対応づけ（`LogMonitor._window_tab`・`MatchTNL.tab_for_window`・`tab_match_detail`）はコードに残してあるが、判定は呼ばない。ToN ListTool の保存ファイルのタブの参加者には主催者自身（このPCのアカウント）が入らないので、読み込み側で全タブの参加者に足す（`meta["participants"]` の人数には数えない。`tab_for_window` は主催者を重なりに数えない）。
   名前ごとの希望は 1 人 1 行だけ使う（`MatchTNL.load_host_local_state`。依頼者 2026-11-20）。ListTool は登録した人を各タブの待機に残し続け、行はその人のリストの登録時点の写しなので、同じ名前の行が複数あって中身が違うことがある。全部を和集合にすると ListTool が判定に使う行に無い続行まで拾う（2026-11-20 の実例: 参加者の行は Midnight に Signus が無いのに、古い待機の行の Signus を拾って続行と判定し、ListTool は続行と出さなかった）。そのため、その名前が参加者にいればその行（参加者の行が複数なら created_at がいちばん新しい行）、いなければ待機の行のうち created_at がいちばん新しい行を使う。created_at が無い・読めない行は最も古い扱いで、同点はファイルで先に出てくる行（タブ順・参加者が先・並び順）。選んだ行が全部 OFF の人は「リストはあるが続行希望なし」。中身の違う行を持つ名前があったときは、その人数を debug.log に 1 回書く（`[主催リスト] 同じ名前で中身の違うリストが N 人 → …`）。タブごとの内訳（`tabs_data`）と畳んだ続行リスト（`keepOn_set`）は従来どおり全行から作る。
   在室者の名前で、全タブ・待機を含む全員ぶんの希望（`host_wishes`）から引き、その和集合を続行リストにする（`_effective_wishes`）。自分以外の人がいるときは、ToN ListTool の user_save で last_active の主催者（`meta["host_self"]`。`SharedLists.host_self`）のリストを、主催者がその場にいなくても足す（ソロの窓は足さない。いる主催者は二重にしない。`host_self` が無い・希望に無いときは足さない）。誰がいるか分からない窓は、従来どおり共有の続行リスト。「この窓にいる誰もリストを持っていない」ときの停止（`_wishes_missing`）は、足した主催者のリストを数えずに見る。判定の行の後ろに根拠を付ける（主催リストのときだけ・全種類の窓。`_list_plan` が判定を作った時点で控える）: `（在室19人・リストあり17人・続行希望: A、B）`。続行を希望した人（そのラウンドの枠に判定したテラーを入れている人）の名前だけを出し、いなければ人数だけ。いない主催者のリストを足したときは `・主催者を足す`、主催者が希望者なら名前の後に `（主催者）`。誰がいるか分からず共有リストで判定したときは `（共有リスト）`。.tnl のときは付けない。
   主催リストは `HOST_SAVE_IGNORED_KEYS`（Fog (Alternate)・Ghost (Alternate) の枠）を読み飛ばす（ログの Fog (Alternate) は通常の Fog の枠で照合するため、畳むと判定が変わる）。tnl の読み込みでも同じ 2 つの枠を読み飛ばす（件数が主催リストと一致する。FV）。2026-11-14 に畳む形を試して戻した: 主催リストの実データでは、この 2 つのキーの中身は 713 行すべて「ListTool の番号 0〜133（Classic 全部）が ON」という固定の塊で、人の希望ではなかった（ListTool が機械的に書いている）。畳むと通常の Fog/霧 の続行対象に Classic が 81 件、Ghost/ゴースト に 5 件、誤って増えて、自爆するはずのラウンドが続行になる。オルタネイトのテラーの希望は Fog/霧 のタブ（ListTool の番号 134〜169）に入っていて、畳まなくても読めている。
   監視開始の遡り（`_detect_instance_from_log`）は、今のインスタンスで出た moon の印だけを `RoundSequence.mark_moons_seen` で立て（並びの推定には混ぜない）、次に同じ moon が来たら 2 回目として扱う。所持アイテムが分かったら `item_id`・`item_id_at_round_start` も `held_item_id` に合わせる（入室の行が見つからなければ何も変えない）。
   ログが縮んだ（前の位置より小さくなった）ときは、先頭から読み直さず末尾へ飛び、状態（インスタンス・人数・所持アイテム・moon）だけ遡って取り戻す（`LogMonitor._run`。過去のラウンドを「今起きたこと」として処理し直さない）。
2. ログのテラーIDを独自の番号へ（`LogMonitor._own_killer_ids` → `TerrorIds.from_log`: Alternate 枠は 1000＋、Unbound は 2000＋、8 Pages は 3000＋ページ。**この 1 か所だけ**。以後の判定・続行リスト・続行表・統計・DB は全部この番号。ToN ListTool の番号に直すのは .tnl・.tnnl・主催リストの出入りだけ）。
3. インスタンスの種類で分ける:
   - private（Invite・Invite+・Friends・Friends+）: 自爆・Begin・放置モード・ラウンドごとの指定を使う。ラウンド指定の自爆は、その窓のデフォ続行にそのテラーがあれば続行リストの判定へ回す（7.1）。Run は判定を通らず、全続行で選んでいればラウンド開始の時点で全続行（リスポーンしない）として扱う。移動・クリック・カーソル・チェイスなどの操作（OSC・マウス）は private の窓だけ（`ActionExecutor.can_operate`。種類が分からない窓もしない）。前面に出すこと・音・判定・グループの自爆（キー）は見ない。
   - 実績・アイテム集会（`config.INSTANCE_ACHIEVEMENT`。グループ `ACHIEVEMENT_GROUP_ID` の Group+（`plus`）・グループオンリー（`members`）。公開・分からないは「その他のグループ」。`LogMonitor._parse_instance_type`。GT）: 判定だけ private と同じ（続行リスト・窓ごとの表・ラウンド指定の全続行/自爆・3クラ DTM/Waldo・Self Inserts・Glorbo・Variant 待ち・Sabotage・主催リストがないときの停止。`config.JUDGE_LIKE_INSTANCES` を見る箇所: `LogMonitor._plan` ほか・`GroupRound`）。実操作は自動自爆（`do_skip`。`cfg.do_skip`・自爆キャンセルのキーも効く）に加えて、アイテムを落とす（`config.DROP_ITEM_INSTANCES`）と AFK 回避の歩き（`config.AFK_MOVE_INSTANCES`。`ActionExecutor.can_afk_move` / `move_for_afk`。`do_afk_watch` の微移動・3クラ DTM/Waldo と Glorbo の AFK 解除ループ。依頼者 2026-11-20）。Begin・入室・アイテム取得・Run のリスポーン・チェイス・完全放置モード・霧の看破（`FogEarlyRead.early_read_allowed` が False）はしない（`config.PRIVATE_LIKE_INSTANCES` / `ActionExecutor.can_operate_in` を見る箇所は private 系のまま）。続行の判定になったときのアナウンス・判定の行・ほかの窓のフリーズ・統計は干し芋と同じ。`GroupRound.GROUP_INSTANCES` には入れない。
   - 干し芋・焼き芋: `GroupRound.decide`（Classic・Bloodbath など問答無用の自爆【ただし Bloodbath（EX を除く）の 1 枠目が Bloodthirsty のときだけ、その窓の続行リスト（`_keep_on()`。続行表は重ねない）の Bloodbath の枠に Bloodthirsty があれば `WANTED`（アナウンス・ほかの窓のフリーズも通常の続行と同じ）、なければ `SKIP`。1 枠目が Bloodthirsty 以外なら 2・3 枠目にいても `SKIP`。引数 `bloodthirsty_listed`＝`LogMonitor._bloodthirsty_listed`】、Moon（焼き芋の Twilight は `YAKIIMO_OPT_IN_MOONS`: 引数 `continue_moons`＝その窓の全続行 `cfg.continue_rounds` の moon 名に Twilight があるときだけ、1 回目も 2 回目以降も `CONTINUE`、なければ 1 回目から `SKIP`。`is_all_continue_regardless_of_terror` も同じ引数で同じに見る。`LogMonitor` が `_group_rule_decision`・`_apply_all_continue_while_unknown` から渡す）、Fog、Sabotage。焼き芋の Sabotage は `_decide_sabotage` を呼ばず全部 SKIP。干し芋とプラベ系は `_decide_sabotage`）。`NORMAL` なら続行リストへ。焼き芋の 8 Pages は `NORMAL`（続行リストにそのテラーがあれば続行ラウンド、なければ自爆。`YAKIIMO_LIST_ROUNDS`。テラーは最初のページ＝`killers_set` で分かる。干し芋の 8 Pages は全続行のまま）。`CONTINUE`（全続行: 干し芋の 8 Pages・Run・Bloodbath EX・1 回目の Moon・干し芋の Fog）は、`LogMonitor._group_decision` がその窓の続行リスト（`RoundDecision.list_continues`。続行表は重ねない）でそのテラーが続行になるかを見て、なれば `GroupRound.CONTINUE_LISTED`（扱いは `WANTED` と同じ。ログは「グループ判定: … 【全続行 → 続行リストで続行】」）に上げる。ならない・テラーが分からない（Run・Moon の 0 0 0・Fog の公開前）ときは全続行のまま。全続行と決まっているラウンド（干し芋・焼き芋の `GroupRound.is_all_continue_regardless_of_terror`: ALWAYS_CONTINUE（焼き芋の 8 Pages は除く）・1 回目の Moon・干し芋の Fog・全続行を指定した焼き芋の Twilight。焼き芋の Fog・8 Pages は含めない）と、private 系の窓の `continue_rounds` のラウンドは、`_on_killers_unknown`（放置モードを除く）が Killers is unknown の時点で全続行の状態にする（`all_continue_round = True`・`all_continue_early_seq`。ログ「グループ判定: … 【全続行】」「ラウンド指定で続行: …」は 1 ラウンド 1 回で、テラーが分かった後の判定では出し直さない）。テラーが分かって `_on_killers` をもう一度通ると、そこでもう一度見る（アナウンスは 1 ラウンド 1 回）。焼き芋の Fog で判定が自爆になるとき（クラシックの霧の SKIP と、オルタネイトで続行リストにないとき）、テラーが前倒し（Enrage・スタン・Joy・Evil Purple Foxy・看破・DTM 推定。`_identify_fog_terror`・`_foxy_in_fog` が `State.fog_early_seq` を立てる）で分かっただけなら、`_apply_group_decision`・`_run_plan` が呼ぶ `_defer_yakiimo_fog_skip` は自爆せず、ログ「霧: 公開の行で自爆します」を 1 ラウンド 1 回出して待つ（`fog_skip_deferred_seq`。新しい予約・タイマーはない）。`Killers have been set/revealed` の行（`_on_killers_set`・`_on_killers_revealed`）が `fog_early_seq` を落とし、公開の行では前倒し済みの早期 return をせず判定を通し直して、そこで自爆する。続行になる判定（オルタネイトで続行リストにあるなど）は分かった時点で行う。
   - 置き換え待ち（Variant 判定待ち。`LogMonitor._on_killers` → `_delayed_decision`）の上限は、対象ラウンド（`config.BLOODTHIRSTY_SLOT_ROUNDS`: Bloodbath・Midnight・Double Trouble）で Curious がいる枠に応じて変える（`config.BLOODTHIRSTY_SLOT_WAIT_SEC`＝1 枠目 `TERROR_VARIANT_WAIT_SEC`（0.3 秒）・2 枠目 6 秒・3 枠目 11 秒。Bloodthirsty の合図は 2 枠目が約 5 秒・3 枠目が約 10 秒後に出る。依頼者 2026-11-10）。長く待つのは、Curious が Bloodthirsty に置き換わると判定の結果が変わるときだけ（`LogMonitor._bloodthirsty_changes_decision`。Evil Purple Foxy・Neo Pilot など別の置き換えだけで待つときは 0.3 秒のまま）。合図が来たら残り時間を待たずに判定し、来なければ上限で Curious のまま判定する。待つ間に死んだら（`died_this_round`）判定も自爆もしない。干し芋・焼き芋の Bloodbath は 1 枠目で Bloodthirsty が続行リストにある窓だけが 0.3 秒待つ（2・3 枠目は判定が変わらないので待たない）。さらに Midnight の 3 枠目（Alternate）が Sanic・Fusion Pilot で、Evil Purple Foxy / Neo Pilot に置き換わると判定が変わるときだけ `config.MIDNIGHT_ALTERNATE_WAIT_SEC`（11 秒。合図は約 10 秒後。依頼者 2026-11-10。`LogMonitor._midnight_alternate_changes_decision`）待つ（Curious の待ちと両方当たるときは長いほう。干し芋・焼き芋の Midnight も同じ。Alternate・Fog の Evil Purple Foxy / Neo Pilot は 1 枠なので 0.3 秒のまま）。放置モードは待たない。
   - それ以外: 操作しない（判定のログだけ）。
   - private と干し芋・焼き芋で、他の人がいるのに主催リストがない窓・その窓にいる誰も続行リストを持っていない窓は、自爆を止める（他人の周回を自分のリストで裁かない）。
4. `RoundDecision.decide_killers`: 続行リスト（Mystic Moon・Blood Moon・Twilight・Solstice・Special・Cold Night はツールの `Special/Moon` のキーで見る）・3クラ解放（DTM/Waldo）・Self Inserts の Bloodthirsty（リストで表せないので必ず続行）。
   DTM/Waldo は3勝まで（窓の設定 `cancel_afk_after_unlock` で3勝の後も）。窓の設定 `cancel_afk_two`（「DTM/Waldo続行 (2クラまで)」。既定 OFF）が ON なら目標は 2 勝（`config.OPEN_SPECIAL_ROUND_TWO_TARGET_WINS`・`RoundDecision.unlock_target`。`cancel_afk` が OFF でもこれだけで続行は有効。両方 ON なら 2 勝、`cancel_afk_after_unlock` が ON なら止まらない）。内部の勝利数は 3 まで数え、ログ（生存数・達成・放置モードの「N クラ済み」）だけが窓の目標を使う（3/2 とは出さない）。判定の関数 `open_special_active`・`is_open_special_round_target`・`decide_killers` は引数 `target`（None なら 3）で受ける。Waldo は Guidance Plush を持っているときだけ（番号は item.json の名前から。分からなければ前と同じく続行）。
   テラーが複数体出るラウンド（`config.OPEN_SPECIAL_ROUND_EXCLUDED_ROUNDS`: Double Trouble・Bloodbath・Midnight）では DTM/Waldo でも続行しない。Bloodbath EX・Cracked などほかの特殊ラウンドは続行する（完全放置モードも同じ）。完全放置モードの private の窓では、Glorbo・Bloodbath EX の 3 体 DTM・Guidance Plush を持っているときの Bloodbath EX の 3 体 Waldo は、3 クラの状態・「DTM/Waldo続行」・続行リストに関係なく続行する（`LogMonitor._hands_free_keep_reason` → plan `hands_free_keep` → `_start_glorbo_continue`。ほかの窓のフリーズ・AFK 解除ループ `glorbo=True`。アナウンス・録画なし。FX）。
   Bloodbath EX はラウンド開始の行では「Bloodbath」と出る。`LogParser` が Killers 行で3つの番号がそろった Bloodbath を「Bloodbath EX」に読み替える（「EX」とだけ出た場合も同じ名前にそろえる。実ログでは未確認）。判断はすべて Killers 行の後なので、続行リスト・ラウンド指定・DTM/Waldo・統計（番号 8）は EX として扱う。干し芋/焼き芋では自爆しない（`GroupRound.ALWAYS_CONTINUE_ROUNDS`。Run と同じ。8 Pages も同じだが、焼き芋の 8 Pages だけは続行リストで決める）。
5. 選んだ Fog・Ghost・8 Pages のラウンド（音声・突入フリーズ）は、`(Alternate)` の付いた Killers 行でも同じラウンドとして扱う。

### 7.1 続行表（GH・GR）
`LogMonitor._keep_on()`（窓の続行リスト）が、tnl・主催リストのタブ・参加者別の希望を畳んだ**あと**に `ContinueTable.apply(リスト, ContinueTable.table_for(current(), 窓の番号, 持っているアイテム))` を重ねる（`LogMonitor._continue_table`）。
結果 ＝ (下のリスト − その窓の続行無効) ∪ その窓のデフォ続行。下のリストにあったキーは空になっても残す（「リストがあって続行なし」を保つ）。表が空のときは下のリストをそのまま返す。
- **窓の表**: 窓ごとに自分の表（`WindowTable`）を持つ。窓のドロップダウンでプリセットを選ぶと中身を窓の表へ適用する（以後は別もの。`ContinueTable.with_applied_preset`）。「なし」は空にする。
- **アイテムで切り替える**（`WindowTable.item_switch`。最初は OFF）: ON の窓だけ、`item_rules` の上から最初に当てはまる設定が、種類ごとに窓の表の代わりになる（`ContinueTable.override`: 窓の設定のまま→窓の表・なし→空・プリセット名→その中身・消えたプリセット→窓の表）。窓の表は書き換えない。`LogMonitor` は持っているアイテムとインスタンスの種類が変わるたびに `on_held_item_changed` を呼び、GUI（`App._on_held_item_changed`）が受付箱（`UiInbox`）経由で Tk のスレッドの `_refresh_continue_choices` を呼んで窓の行の表示（灰色）を直す。
- **重ならない所**: 干し芋・焼き芋（`GroupRound.GROUP_INSTANCES`）は下のリストのまま（表もアイテムごとの設定も重ねない。窓の行の表示も変えない）。「リストがないので止める」（`_wishes_missing`・`_shared_list_empty`・`_host_list_missing`）は重ねる前の希望で見る。
- **重なるのはリストの dict だけ**: 3 クラ済みの完全放置モード・全続行・Glorbo/EX の問答無用・3 クラ解放（DTM/Waldo）は、それぞれの判定が先に（または別に）決める。その判定で自爆するなら、デフォ続行にあっても自爆する。private 系の窓のラウンド指定自爆（`cfg.skip_rounds`）だけは、`_plan` が `("round_skip",)` を返す前に `LogMonitor._default_continue_hits` で窓の表（アイテムで切り替え込み）のデフォ続行を見る（GS）。そのラウンドのキー（`MatchTNL.LOG_TO_TNL`。Sabotage は `Sabotage star` だけ）に今のテラーのどれかがあれば自爆せず、`_plan_by_lists` へ流して重ねた表で続行にする（Sabotage は主催の希望も「Sabotage」の枠も表を見ないので、`("list", True, False)` で続行にする）。判定の行には `（デフォ続行）`（`_round_skip_overridden`）。ids が空・干し芋/焼き芋・`_should_skip_by_round` が False（3 クラ解放・Variant・Self Inserts の例外）のときは見ない。続行無効は見ない。private 系（`config.JUDGE_LIKE_INSTANCES`）の Sabotage は、`_plan_by_lists` が参加者の希望（`GroupRound._decide_sabotage`）より先に窓の表（アイテムで切り替え込み）の `Sabotage star` を見る: デフォ続行にあれば `_default_continue_hits` で `("list", True, False)`（選出者の希望にも勝つ）、続行無効にあれば `LogMonitor._without_disabled_sabotage` が `_group_decision` の入口で ids から外す（`_apply_group_decision` も同じ入口なので、`_plan` と実行が食い違わない）。両方にあればデフォ続行が勝つ。「自爆する」・完全放置の即自爆は先、全続行の窓は自爆しない（デフォ続行にあれば続行リストで続行）、参加者の希望が使えず `_list_plan` に来た private 系の Sabotage は、ラウンド名 `Sabotage star` で読む: 続行リスト（`_keep_on()`）の Star の枠から、表を重ねる前のリスト（`_keep_on_base()`）の Murder の枠にあるテラーを引いた新しい dict で決める（Star にもあっても続行しない。窓の表の Murder の枠は見ない。ids は外さないので DTM/Waldo はそのまま）。判定の行・`overlay_label` が見る `st.round_type` は `Sabotage` のまま。干し芋・焼き芋は表を使わない。Self Inserts（Bloodthirsty）の必ず続行は、アイテムごとの設定を含めたその窓の続行無効の 4013 で外す（`_self_inserts_table_disabled`）。
- **ログ**: `_decide_with_keep_on_set` の判定の行の後ろに `（デフォ続行）`／`（続行無効）`。重ねる前後の `RoundDecision.list_continues` が変わり、かつ最終の結果がその向きのときだけ（`LogMonitor._overlay_label`）。アイテムごとの設定が窓の表と中身の違う表になるときは、その後ろに `〔アイテム名 での続行設定〕`（持っていないときは `〔持っていないときの続行設定〕`）。
- **メイン画面**: 「① 続行リスト」の「続行リスト」ボタンは続行リストだけの画面。窓の行は `□アイテムで切り替える [続行無効] (▼) [デフォ続行] (▼)`（`WindowTab.refresh_continue_choices`）。

## 8. Begin

- RoundOver から `BEGIN_WAIT_SEC` 待って、前進＋左（OSC は同時押し）で Begin の前へ（通常 2.08 秒・Punished の後は 3.2 秒）。
- 押している時間は「動き出し」（受信した速度が `MOTION_START_SPEED` を超えた時）から数える。離すのは 押し始め ＋ 秒数 ＋ 延び（延び ＝ 動き出しまで − `BEGIN_USUAL_START_SEC` 0.08。上限 `BEGIN_EXTEND_MAX_SEC` 0.5 ＋ 押し直しで失った時間）。重い窓で動き出しが遅れ、距離が足りなかったため。
- 速度を受け取れているのに `BEGIN_START_WAIT_SEC`（0.6秒）動き出さなければ、いったん離して 0.1 秒後に押し直す（`MOVE_REPRESS_MAX` 2回まで）。それでも動かなければ押し始めから数えた時間で離し、debug.log に書く。速度を受け取れない窓は今までどおり時間で押す。
- debug.log の「前進 … 秒＋左 … 秒（OSC）」の行に、「通常」の行から押し始めるまでの遅れ（秒）を書く。
- OSC の窓は UseRight を細かく連打しておき、Verified Round End でカーソルを窓の Begin の上へ一瞬だけ差し込む（前面に出さない）。だめなら前面に出してクリック。
- 受理されなければ、画像で BEGIN を探して横・前後に寄せてから押し直す（最大 `BEGIN_RETRY_MAX` 回）。前後は文字の幅（高さ比）が `BEGIN_ADJUST_DEPTH_OK`（0.11〜0.33）の外なら寄せる。横・前後が済んだ後、その窓が前面のときだけ、BEGIN の中心が照準より縦に `BEGIN_PITCH_TOL`（0.25）× 文字幅を超えて外れていれば、マウスの相対移動（`ItemFetch.split_move` の刻み・1 回 `ItemFetch.MOVE_CAP` まで）で視点の高さを合わせる（`ActionExecutor._pitch_to_begin`。最大 `BEGIN_PITCH_MAX_STEPS` 3 歩。縦の感度は保存値、なければ 1 歩目を `BEGIN_PITCH_PROBE_UNITS` 24 動かして撮り直し、動いた px から感度と向きを測る（保存しない）。向きが逆なら符号を反転して 1 度だけやり直す。動かす直前に毎回前面かを確かめる。合わせた視点は戻さない）。横の位置合わせは 1 歩目を `BEGIN_ADJUST_PROBE_SEC` 0.1 秒押して横の速度（文字幅/秒）を見積もり、2 歩目以降は 1 歩を `BEGIN_ADJUST_MAX_SEC` 0.10 秒（1 歩目と同じ長さ）までにする（長く押すと一定の速度の分が増えて見積もりより行き過ぎるため）。見積もった速度には下限 `BEGIN_ADJUST_RATE_MIN` 8.0 文字幅/秒を置く（遅く見積もるほど長く押して行き過ぎるため。実測は debug.log に 1 行）。BEGIN が見えなければ、後ろへ `BEGIN_SEARCH_BACK_SEC` 0.15 秒 → 戻して前へ `BEGIN_SEARCH_FORWARD_SEC` 0.3 秒 × `BEGIN_SEARCH_FORWARD_TRIES` 4 回の順に探す。前へ動いた量は速度の受信の積分（Begin 前の移動の実測と同じ。`MotionSampler.distance_so_far`）で測る。0.3 秒押して `BEGIN_SEARCH_BLOCKED_DIST` 0.3 未満しか動けなければ壁（台座など）で、前へ探すのをやめて後ろへ `BEGIN_SEARCH_BLOCKED_BACK_SEC` 0.3 秒動いて見る（なければあきらめる。さらに戻さない）。壁でなく見つからなければ、最後に後ろへ戻すのは測った前への移動量だけ（`BEGIN_SEARCH_RETURN_MIN` 0.5 未満なら戻さない）。速度を受け取れない窓は押した秒数で戻す。実測は debug.log に 1 行。見つからなければ窓を前に出してあきらめる。あきらめた窓（BEGIN が見つからない・`BEGIN_RETRY_MAX` 回押して受理されない）は、30 秒後（`BEGIN_GIVE_UP_RETRY_SEC`）に「リスポーン → Begin 前の移動 → 押す」をやり直し（Run リスポーンの設定が OFF でもリスポーンする。3 回押して受理されなかった窓の 1 回目だけは押し直しのみ）、通らなければ 3 分おき（`BEGIN_GIVE_UP_REPEAT_SEC`）に繰り返す。回数の上限はなく、ラウンドが始まる・止める・Begin が通るまで続ける（1 窓だとほかにラウンドを始める窓がなく、止まり続けるため）。

## 9. そのほかの機能

- **霧の看破**: `--enable-sdk-log-levels` 付きで起動した窓だけ。画面のボタンが ON で Invite・Invite+・Friends のときだけ判定・表示に使う。それ以外は DB にだけ黙って送る。名前ごとに公開と答え合わせし、一度でも食い違った名前は使わない。看破できる起動で5秒たってもオブジェクトの名前が出なければ DTM と判断する。「Transferred ownership of … to 0」の行は持ち主の移動で、看破には使わない。
- **速度検知**: OSC で VelocityMagnitude を受ける窓だけ。Verified Round End から速度を見て、張り付いた値で 8 Pages（6.5）・Punished（4.0）を先読みする。入室時の Guidance Plush のやり直しが控えている窓（`_plush_retries > 0`）では、アイテムロスト後と同じく横移動をしない（やり直しの移動が横移動と重なって柵を越えられないため。速度の受信は今どおり）。
- **速度の受信**: まずツールに1つの OSCQuery のサービス（mDNS で公開）で待つ。`OSCQUERY_CONNECT_WAIT_SEC` たってもその窓から届かなければ、固定ポート（VRChat の送信ポート）を開く。固定ポートは先に開いたアプリだけが受け取れるので、ほかのアプリ（ToN Utils など）と取り合わないように OSCQuery を先にする。VRChat はサービスを見つけた直後に値をまとめて送るが、サービスはツールの起動から出しっぱなしなので、監視を始める前（受信器が 0 個）に届くことがある。その値は捨てるが、送ってきたプロセスの PID はサービスが覚えておき（`has_sent`）、あとから監視を始めた窓はその PID が覚えにあれば 15 秒待たずに OSCQuery に決める。固定ポートへ落ちた窓も、固定ポートで速度・接地を 1 通も受けていない間に OSCQuery で届いたら、固定ポートを閉じて OSCQuery に切り替える（アバターが止まっていて 15 秒届かなかっただけの窓のため）。固定ポートで受け取れなかった窓（ほかのアプリが使用中）もあとから OSCQuery で届けば受ける。固定ポートで 1 通でも受けた窓は変えない（二重に受けない）。VRChat が HTTP（`/?HOST_INFO`）を読みに来たかは、ログのためだけに覚える（判定には使わない）。mDNS は全インターフェースで開く（`OSCQUERY_MDNS_LOOPBACK_ONLY = False`）。127.0.0.1 だけにすると（GB、2026-10-18）VRChat のマルチキャストの問い合わせが届かず、VRChat がツールを見つけられなかった（2026-11-08 に確認）ので戻した。ファイアウォールはアップデートごと（onefile の展開先がビルドごとに変わるため）に 1 回確認を出し、キャンセルされたら固定ポートを使う。True にすると今までの 127.0.0.1 だけの動きになる。OSCQuery のサービスは、受け取る窓（受信器）がないときは届いたものを数えず・送ってきた PID を覚える以外は何もせずに捨てて（対応表（netstat）の取り直しは `PORTS_REFRESH_SEC` の間引きを守る。0 になるたびに 1 行だけログ）、窓の分からない送り元のログは最初の 1 件と `UNKNOWN_LOG_SEC`（60 秒）に 1 行にまとめ、先頭が速度・接地のデータだけを解析する（FS）。
- **アイテム**: `item_id`（ロストの判定）と `held_item_id`（所持）を別に持つ。ロストの理由は、リスポーン・Run 死亡・Sabotage マーダー・ページ取得・ラウンド開始・猫消費（猫で復活した。死亡は取り消す）・インスタンス移動。8 Pages でページを取ったとき、持ち込めないアイテム（item.json の 0）をなくす。アイテム自動取得は Begin が通った後、最後にロストしたアイテムを店で装備する（OSC・自動 Begin の窓だけ。完全放置モードでは Guidance Plush だけ（`RoundDecision.guidance_plush_id`）。合計 `ITEM_FETCH_LIMIT_SEC` まで）。ツールが Begin を押さない回（自動 Begin OFF・続行の後は自動 Begin しない）の private の窓は、速度の受信（接地）があれば、同じ設定・同じ店の操作・同じ上限で「spawn の道」（`item_fetch_target("spawn")`・`_fetch_item(route="spawn")`）でも取る（2026-11-20。完全放置モード・アイテム取得→Begin モードは取らない）。起点は 2 つ。(1) RoundOver（`LogMonitor._on_round_over`）: 前面化・音声・全窓フリーズの案内をせず、`ActionExecutor.fetch_after_round_without_begin` が RoundOver + `BEGIN_WAIT_SEC` まで待ち、音（`announce_item_lost_once`）だけ鳴らして取りに行く（条件が外れたら今の案内）。(2) ロビーのリスポーンでアイテムが外れた後の opted in の行（`_on_opted_in`）: `fetch_after_lobby_respawn` が、リスポーンは済んでいるので押さずに Run のリスポーンの後半（`_after_respawn_and_face`: 後ろへ → 左へ → 向きの直し。続けてよいかは `_lobby_still`）をして正面を向き、そこから取りに行く。向けなければ今の案内。取りに行って失敗・時間切れ・ほかの窓のフリーズなら何もしない（次のラウンドでまた）。移動 `move_to_shop_from_spawn` は 2026-11-20 の実機の測り（降りるのは左を押してから 1.9〜2.9 秒後・空中 0.28〜0.47 秒・歩く途中の接地の浮き 0.05〜0.13 秒）から、`SPAWN_MIN_AIR_SEC` 0.20 以上の空中の後の接地を着地とし、`SPAWN_LEAVE_LIMIT_SEC` 5.0・`SPAWN_LAND_LIMIT_SEC` 1.5 を過ぎたら失敗とする。Verified Round End のログは、この道が使える回は「店へ取りに行きます（Begin は押しません）」と出す。8 Pages・Punished（`config.ITEM_SWAP_ROUNDS`）の後は元のアイテムを取る（2026-11-21）。`st.origin_item_id` は差し替えのないラウンドの Verified Round End（`LogMonitor._remember_origin_item`）で持っていたアイテム（持っていなければ取りに行く予定の `last_lost_item_id`。ただし持ち込んだものは除く）、`st.brought_item_ids` は元が決まってから 8 Pages・Punished の開始で持っていたアイテム（`_on_round_start`。元が決まるたびに空に戻る）。最後にロストしたのが持ち込んだアイテムで元と別のとき（`ActionExecutor._origin_for_lost`）、`item_fetch_target` は元を返す。元が店に無い・持ち込んだアイテムと同じ店なら None（店は最後に選んだアイテムを開くため。`_origin_skip_reason` が 1 ラウンドに 1 回、理由を画面のログに出す。「条件を満たさない」は自動取得 ON の窓だけ）。元を取るとき `_fetch_item` は `Fetcher.stop_on_other_item` を立て、Equip の直前に `st.origin_equip_pressed` を立てる（`before_equip_click`）。Equip で元以外の番号が来たら `LogMonitor._on_item_equip` は装備の記録を変えず（所持だけ更新）、`Fetcher.equip` が `Stopped("wrong_item")` で止まる。`_fetch_stopped(origin=)` は元を持てば equipped、ほかを持てば other_item。失敗（failed・timeout・frozen・front_lost・wrong_item）は `_notice_after_origin_fetch` がいつもの案内に回す。`origin_item_id`・`brought_item_ids`・`origin_equip_pressed` はインスタンスに入るたびに消す。Guidance Plush は、鍵を取った時点で Connecting から `ITEM_FETCH_FRONT_LATEST_SEC` を超えていればその回は見送る（"late"。やり直しの回数は減らさない。FR）。Guidance Plush の一覧では、Have Plush の行の点が HUD に隠れる位置（照準から横 −0.080 より左・縦が HUD の範囲）なら、視点を横にずらして行を右へ寄せてから押す（`PLUSH_ROW_HUD_X_MAX`・`PLUSH_ROW_SAFE_X`。ふつうの取得は見ない）。緑の行は、上が赤（Paradise Lost）・下が黄（Joyous Orb）の並びのときだけ Have Plush と認める（Jailbird など別の行を押さない。`row_order_ok`）。取得で動かした縦の視点は、どの終わり方でも戻す。前面を取られて戻せなかった分は、裏で見張って、この窓が前面になったら・ほかの窓が誰もフリーズしていなければ一時的に前面にして戻す（`_restore_view_soon`）。
  - 押す文字（店のボタン・Equip）が照準の左下の HUD に掛かるなら、店の画面の真ん中を照準へ寄せてから押す。重なりは「横は押す点・縦は文字の箱（`GREEN_WINDOW` の縦 × 倍率）の上下」で見る（`ItemFetch.button_box`）。範囲 `HUD_X`・`HUD_Y` は照準からの位置を高さで割った割合。
- **アイテムを落とす**（「アイテムを落とす」）: 死んだ・生き残った行が来たとき、ラウンドごとに 1 回 `/input/DropRight` を押して離す（送る窓は OSC が使える窓で `config.DROP_ITEM_INSTANCES`: private 相当・干し芋・焼き芋・実績・アイテム集会）（続行ラウンドも同じ。RoundOver・続行の終わりでは落とさない。死んだ・生き残った行が来ない Run のリスポーンでは落とさない。落としたことはログの出来事にならないので、アイテムロストと数えない）。
- **続行ラウンドの後に窓を戻す**（「窓位置リセット」）: 続行フリーズを開始したときに窓の矩形を覚え（最大化なら通常の矩形。全画面・最小化は覚えない）、解いたら位置を戻す（全画面は一時的に前面にして Alt+Enter で窓に、最大化は前面を取らずに戻す）。設定で切れる。
- **チェイス**: キー（デフォルト F1 時計回り・F2 反時計回り）で前面の窓が回り続ける（OSC の移動＋視点）。同じキーでもう一度押すと止まり、反対のキーで向きを変える。設定で使わないようにできる（キーを拾わない）。private の窓だけ。
- **Run のリスポーン**（「Runリスポーン」）: Run のラウンドに入ったら、ほかの窓のフリーズがないときに一時的に前面にして Esc のメニューからリスポーンし（`RespawnButton`。鍵と前面を持つのは「メニューを開く → ボタンを探す → 押す」の間だけで、「Player respawned」の行は前面を元の窓に戻してから鍵の外で待つ。来なければ一時的に前面にし直して 1 回押し直す）、背面の OSC で後ろへ 2.85 秒（動き出しから数える。上限 `RUN_EXTEND_MAX_SEC` 1.0 秒・押し直しは Begin と同じ。Punished の後は足が遅い＝最高速度 4.0 ので 3.85 秒＝`RUN_RESPAWN_BACK_SEC_LATER`）→ 左へ 0.9 秒 → 撮影で目印（`RunFace`）を探して向きを直す（`RUN_FACE_TRIES` まで。ずれが大きくなったら戻して止める）。目印が真ん中から撮影の幅の 1%（`RUN_FACE_TOL`）以内なら正面とし、3% 以下の細かいずれはボタンでは 1 回 1.45% 刻みで詰められないので軸 `/input/LookHorizontal` の ±0.55（0.5 以下は回らない。0.02・0.05・0.10 秒で幅の 0.16%・0.47%・0.90%＝2026-10-22 の実機の測り）で回し、3% より大きいずれは今までのボタンで回す。**前後の位置は直さない**（`RUN_DEPTH_ENABLED = False`。目印の倍率は debug.log に書くだけ。理由は §13）。全続行（ラウンド指定 `continue_rounds`）で Run を選んだ private 系の窓は、Run でリスポーンしない（`LogMonitor._on_round_start` が判定より前に決める。ログは「Round: Run 【全続行（リスポーンしない）】」・`all_continue_round = True`。音量は Run のまま「その他」（`WindowVolume._live_category` が Run を先に返す）。アナウンス・ほかの窓のフリーズ・録画はなし。Run は続行リストの対象外）。「Runリスポーン」が OFF の窓は全続行に関係なくリスポーンしない。
- **ToN Utils の判定に従う**（「Utilsの判定に従う」）: Utils が判定している窓では、このツールは自爆の判定をせず、Utils の press（自爆する）・hold（その窓では自爆しない → このツールが判定）・何もない（続行）に従う。起点は VRChat のログの killers_set・killers_revealed の行の時刻。数えるのは Utils の行の時刻が 起点 − `UTILS_EARLY_SEC` 以後のもの（理由は §13）。待つ上限は `UTILS_WAIT_SEC`。Utils が動いていない・窓が対応づかないときは、このツールが判定する（理由を画面に1回）。
- **VRChat の起動**: 窓ごとに `--profile=N`・`--osc=<受信>:127.0.0.1:<送信>`（空いている組を選ぶ（HK）。候補は 9000 から 10 刻みで 9990 まで・送信は受信+1。使用中は netstat の全 UDP ポート・全タブの `osc_in`/`osc_out`・今回選んだ組。`assign_windows` が受信ポートの昇順で窓を並べるので、探し始めは全タブの `osc_in` の最大+10で、上に空きがないときだけ 9000 から探し直す。netstat が失敗・空きが足りないときは、タブ番号の決め打ち（窓 i は 9000+10i と +1）にしてログに 1 行）。窓が出てから `LAUNCH_STAGGER_SEC` 置いて次を起動する（VRChat API の 429 を避けるため）。
- **入室操作**（`ToNEntry`）: 入室後の選択画面を自動で進める。OSC はその窓の実際のポート（タブの `osc_in`、0 ならログの `--osc` の受信。どちらも分からない窓は飛ばして 1 行ログ）へ送る（HK）。設定で、Begin の前に Save/Load のコード欄へクリップボードのセーブコードを貼る（`SaveLoad`。貼った後 1 秒置いて Enter、入力欄が開いたままなら Enter を押し直す）。Begin の受理の後に Guidance Plush を取りに行く（窓ごとのスレッド）。「入室後の選択画面を自動で進める」と「自動でBeginを押す」が両方 ON でマクロが止まっていれば、ログを割り当てた後・入室の前にマクロを自動で開始する（Guidance Plush の取得にマクロの速度の受信が要るため。開始したばかりの監視は入室の Begin の Verified を受理と扱わない）。**セーブコードは画面のログ・debug.log・撮影・テストの出力のどこにも出さない（長さも出さない）。**
- **窓の整列**（「窓を整列」「配置を覚える」「✕」）: 掴んでいる VRChat の窓を作業領域に升で並べる（`WindowArrange`。全画面・最小化の窓も戻してから並べる）。覚えた配置（`window_layout`）があればその窓はそこへ。
- **不具合の報告**: 本文と zip（画面のログ・debug.log の末尾・選んだ窓の VRChat のログの末尾・設定）を Discord の Webhook へ送る。窓は1つ・複数・全部を選べる（収まらないときは先に撮影を外し、それでも収まらなければ VRChat のログを全部の窓で同じ長さずつ削る）。撮影（Begin・Run）はチェックがあるときだけ添付する（ほかのプレイヤーの名前が写りうるため）。
- **自動アップデート**: 起動時に GitHub Releases の最新タグと `config.APP_VERSION` を比べ、新しければダウンロードして実行中の exe を `.old` にして差し替える。

## 10. 統計

- 送る: ラウンドごとに1回、`rpc/register_round_v2`（開始の時刻・ラウンドの番号・マップ・テラー3体まで（**独自の番号**）・transformed_uid・インスタンスの番号・`p_players`）。送り先のテーブルは `ToNRounds_v2`。`p_players` はラウンド開始時の人数（自分を含む。分からなければ null）。ラウンドの途中で起動したときは、監視開始の遡り（`_detect_instance_from_log` → `_restore_running_round`）が、最後のラウンド開始の行の後に RoundOver がなければその行の時刻と、その行より前の入退室だけを積んだ人数を `st.round_start_time`・`st.round_players` に入れる（この 2 つを読むのは DB へ送る 3 か所だけ）。前の `rpc/register_round`（ToN ListTool の番号）は使わない。SQL は `supabase/migrate_terror_ids_v2.sql`（A。番号の対応表 `terror_id_map` は生成した値。`register_round` の本体・`ToNRounds` の定義に依存する部分は [依存]／TODO のコメントで、現物を見て書き足す）と `supabase/migrate_legacy_rounds_b.sql`（B。無印を v2 へ写して閉じた。2026-11-01 流し済み）。インスタンスの番号はインスタンスIDの SHA-256 の先頭8バイトで、DB 側で同じインスタンスの同じラウンドを1行にまとめる（ソロなら送らない）。
- 途中から起動したラウンドの遡り（`_restore_running_round`）は、時刻・人数のほかに、最後のラウンド開始の行のマップ番号も `st.map_id` に戻す（戻さないと、そのラウンドの `Killers` で map 0 の統計が送られる）。ラウンド名（`st.round_type`）は戻さない。判定（続行／自爆・ラウンド指定自爆・続行表）でも見る欄なので、開始の行を見ていないラウンドに判定を効かせないため。通常のラウンドでは `Killers` の行が `st.round_type` を埋める。`st.in_round` などラウンド開始の副作用も戻さない。
- 「1 回だけ」の送信（統計 3 か所・スマホ通知）は、窓ごとの鍵 `LogMonitor._once_lock` の中で確認と印を立てる（`_claim_statistics`・`_claim_phone_notice`）。ログを読むスレッドと待ってから送るスレッドが重なっても二重に送らない。送信そのもの（`register_round`・通知の POST）は鍵の外。
- 置き換えの候補（`TerrorReplacement`）があるラウンドの統計は、合図の行が来た時点で置き換えた番号で送る。来なければ Killers の行から最大 `config.TERROR_STAT_WAIT_SEC`（1 秒）待って元の番号で送る（`LogMonitor._send_statistics_after_wait`。待つ間にラウンドが終わったら送らず、RoundOver・Verified Round End の送信が取りこぼしの保険）。
- transformed_uid: `rpc/get_transformed_uid` で VRChat uid から int2 の番号をもらう（なければ DB が割り当てる）。`Users` の表は直接読まない（`supabase/get_transformed_uid.sql`）。表示名 `p_name` も添え、DB 側が `Users.name` に入れる（最新だけ。ツールはログに出さない）。取りに行くのは裏のスレッド（`LogMonitor._fetch_transformed_uid`）。通信に失敗（例外）したら、`TRANSFORMED_UID_RETRY_SEC`（30・60・120 秒）の間隔で 3 回までやり直す（待ちは `_stop_event.wait`。止めたらすぐ終わる）。やり直しの前と結果を入れる前に、この窓の UID が取りに行った UID のままで監視が動いていることを確かめ、違えば捨てる（古い結果で上書きしない）。画面のログは最初の失敗で 1 行と、最後（成功かあきらめ）の 1 行だけ（途中は debug.log）。`send_Users` が例外なしで `None` を返すとき（設定なし・関数がない・割り当てられない）はやり直さない。動作中のログインの行で UID が前と違えば（前が空だった場合を含む。`LogMonitor._on_user_auth`）、番号を `None` に戻して取り直す（同じ UID なら何もしない）。取りに行くのは `AccessCheck.enforce` が `ALLOWED` のときだけ（ほかは `None` のまま）。
- 統計画面: `RoundStore`（%APPDATA%\ToNAutoBeginner\rounds.sqlite）に DB の差分だけを取り込み、手元で集計する。取り込み元は `ToNRounds_v2`（独自の番号・人数あり）。元ごとに取り込んだ位置を別に覚える。自分が送った行は、DB が受け取ってから手元にも書く（送れなかった行は書かない）。8 Pages の行（3000 番台）は手元ではそのまま貯め、集計のときだけ通常の同じテラーに足す。Unbound の Pack of Wild Yet Curious（2065）が Bloodthirsty 化したときは、判定・画面・続行表では 4002（`TerrorReplacement` の行）で、DB と手元の統計には 4014 で記録する。Unbound の Self Inserts（2083）も、合図の行が来ていれば統計には 4013 で記録する（判定・画面は 2083＋フラグのまま）。どちらも `ConnectDB.stat_terror_ids` が `register_round` の入口で行う（LogMonitor は `bloodthirsty=` で合図を渡す）。過去の分はさかのぼらない）。
- 統計画面の集計条件: 範囲（全体／自分の分）の行に人数の条件（ちょうど・以上・以下の選択欄・1〜22 の数・「人数不明（NULL）を含める」のチェック。開くたびに既定の「以上・1・NULL を含める」に戻り、保存しない）がある。期間・ラウンド・「自分の分」と AND で、変えると 0.3 秒待って集計し直す（`RoundStore.Filter` の `players_min`・`players_max`・`include_null`）。数が整数でない・1〜22 の外なら「人数エラー」を出して集計しない。開始の既定は固定の 2026/10/01 00:00（`config.STATISTICS_DEFAULT_START`。手で変えた開始は「更新」で戻らない）。タブはラウンド／テラー／時間帯で、時間帯の日ごと・時間帯（0〜23時）は、そのタブを開いているときだけ集計する（条件か選んだテラーが変わったら引き直し、同じなら開き直しても引かない）。

## 11. 置き場所

| ファイル | 中身 |
|---|---|
| `%APPDATA%\ToNAutoBeginner\settings.json` | 設定（OBS のパスワードは DPAPI で暗号化）。新しめの名前: `obs_record_freeze`・`window_layout`・`follow_utils`・`ton_entry`・`ton_entry_plush`・`ton_begin`・`chase_enabled`・`chase_cw_key`・`chase_ccw_key`・`start_key`・`suicide_cancel_key`・`continue_drop_item`・`continue_restore_window`・`continue_restore_at_round_end`・`no_begin_after_continue`・`queue_notify`・`wait_bloodthirsty`・`run_respawn`・`log_overlay` |
| `%APPDATA%\ToNAutoBeginner\debug.log`（.1〜.3） | デバッグログ。20MB で世代を回す |
| `%APPDATA%\ToNAutoBeginner\rounds.sqlite`（`.listtool.bak`） | 統計画面の手元の保存（独自の番号。列 `players` あり）。前の版のものは初回に直し、直す前を `rounds.sqlite.listtool.bak` に残す |
| `%APPDATA%\ToNAutoBeginner\continue_list.json`（`.listtool.bak`） | ツールの中の続行リスト（`{"version": 2, …}`。独自の番号。前の版のものは初回に直し、直す前を `continue_list.json.listtool.bak` に残す） |
| `%APPDATA%\ToNAutoBeginner\fog_object_names.json` | 看破の名前ごとの答え合わせ |
| `%APPDATA%\ToNAutoBeginner\continue_table.json` | 続行無効・デフォ続行の窓ごとの表とプリセット（`{"version": 5, "disabled_presets": {名前: {ラウンドのキー: [番号]}}, "default_presets": {…}, "windows": {窓: {"disabled": {キー: [番号]}, "default": {…}, "disabled_from": 名前|null, "default_from": …, "item_switch": false}}, "item_rules": […]}`。独自の番号。v1〜v4 は初回に直し、直す前を `continue_table.json.v4.bak`（番号を直したときは `continue_table.json.listtool.bak`）に残す。壊れていたらプリセット 0 個・窓の表は空で始める） |
| `%APPDATA%\ToNAutoBeginner\begin_miss\` | BEGIN が見つからなかった撮影（窓ごとに2枚） |
| `%APPDATA%\ToNAutoBeginner\begin_adjust\` | Begin の位置合わせの各段の撮影（1 回ごとに「時刻_窓N」の組。見つかった段は四角と照準を描く。1/2 の JPEG。新しい 10 組。不具合の報告には撮影のチェックがあるときだけ） |
| `%APPDATA%\ToNAutoBeginner\run_face\` | Run の向き・前後でうまくいかなかったときの撮影（1/2 の JPEG。最新 `SHOT_KEEP` 枚） |
| `%APPDATA%\ToNAutoBeginner\run_pos\` | Run の位置合わせのためのデータ（等倍の PNG。基準は窓ごとに 3 枚（暗い画面は基準にしない）・Run の後は 30 枚。不具合の報告には入れない） |
| `%APPDATA%\ToNAutoBeginner\fetch_miss\` | アイテム取得で見つからなかった・Guidance Plush の装備を確かめられなかったときの撮影（1/2 の JPEG。最新 20 枚。不具合の報告には撮影のチェックがあるときだけ） |
| `%APPDATA%\ToN ListTool\state\host_state.sqlite3` | ToN ListTool の主催リスト（読むだけ。2.17 より前は直下の `host_state.sqlite3`——新しい場所になければそちらを読む） |
| `%APPDATA%\ton-syncskip\ton-utils.log`・`save-history.sqlite` | ToN Utils のログと記録（読むだけ。sqlite は `file:…?mode=ro` で開き、`logs` の source・started だけを読む。写しも取らない） |
| リポジトリの `assets/` | exe に同梱するデータ（exe の中も同じ形）。`assets/data/terrors.json`（独自の番号）・`terror_ids.json`（独自の番号の表。生成物。ツールの中の番号・名前・ToN ListTool の番号・アイコンの位置・前の版の番号）・`maps.json`・`item.json`・`continue_slots.json`（version 2。続行表の枠と、そのラウンドの ToN ListTool の変種・Moon のキー）、`assets/icons/`（続行表のテラーのアイコンのシートと `icons.json`（シートの大きさ・メモだけ）・`layout.json`）、`assets/voice/*.mp3`、`assets/templates/begin/`・`shop/`・`respawn/`・`run/`・`saveload/`（絵の見本）、`assets/ToNAutoBeginnerIcon.ico` |
| `maps.json` の各マップ | `id`・`name` と印 `normal`（通常ラウンドで出る）・`8pages`（8 Pages で選ばれる）・`run`（Run のマップ）。1 か 0。同じ番号は 1 だけ（Dring King's Citadel と Sewers）で、統計の名前はラウンドに合う印で選ぶ（`Statistics.map_name_for_id`） |
| `src/tests/data/` | テストの資料（撮影の切り出しなど。exe には入れない） |

## 12. ビルド・テスト

- ビルド: リポジトリの直下で `python build.py`（Nuitka の onefile）。引数は `build.BASE_ARGS`（`src/main.py` の先頭の参考の行と同じ。テストで確かめている）。同梱データは `assets/…` を同じ置き場所で入れる（`.env`・`assets/ToNAutoBeginnerIcon.ico`・`assets/data/*.json`・`assets/voice`・`assets/templates`・`assets/icons`）。`win32clipboard`（セーブコード）・`zeroconf`/`ifaddr`（OSCQuery）・`cv2` を含める。zeroconf は `--recompile-extension-modules` で全部ソースから組む（Cython 製の .pyd と混ざると mDNS での公開が `KeyError: '__pyx_vtable__'` で失敗する）。展開先は `%LOCALAPPDATA%\ToNAutoBeginner\<版>-<ビルドの印>`。
  exe ができたら続けてインストーラー `dist/ToNAutoBeginner-Setup.exe` を作る（Inno Setup 7 か 6 の ISCC。`installer/ToNAutoBeginner.iss`。見つからなければ exe だけ）。
- インストーラー: ユーザー単位（管理者権限なし）で `%LOCALAPPDATA%\Programs\ToNAutoBeginner` に入れる。自動更新は exe の横で差し替えるので、書き込める場所に入れる。
  起動中かは `config.APP_MUTEX_NAME` のミューテックス（`main.hold_running_mutex`。.iss の AppMutex と同じ名前）で見る。
  アップデート（自動更新・Setup の上書き）ではアンインストールは走らずデータは残る。アンインストールはインストール先・`%APPDATA%\ToNAutoBeginner`・`%LOCALAPPDATA%\ToNAutoBeginner` を全部消す。
  `AppId` は変えない（変えると別アプリ扱いになる）。
- 新しく入れる人はインストール先を選ぶ（`DisableDirPage=auto`。上書きでは聞かない）。Program Files など管理者権限が要る場所は選べない（.iss の `NextButtonClick`）。
- exe 単体からの移行（`Migration.py`）: exe 単体（Inno Setup のアンインストール情報 `InstallLocation` の外）で起動したら、最新リリースの `ToNAutoBeginner-Setup.exe` を落とし、元の exe の場所を settings.json（`migrated_from`）に書いて、PowerShell の係を裏で起こしてツールを終える。係は起動中の目印が消えるのを待ち（最大60秒）、Setup を `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /launch=1` で動かす。入れる場所は元の exe のフォルダ（`/DIR="…"`。まだインストールしていない人だけ）。Program Files などの管理者権限が要る場所（Setup の NextButtonClick と同じ判定）・書き込めない場所・ドライブの直下なら `/DIR` を付けず Setup のデフォルトへ（`Migration.target_dir`）。Setup は終わるとツールを起動する。Setup が成功したら（終了コード 0）係が元の exe（と `.old`）を消す。同じフォルダに同じ名前（`ToNAutoBeginner.exe`）で入れたときは Setup が上書きしたので、exe は消さず `.old` だけ消す。消せなかったときはインストール版が最初の起動で消す。失敗したらその回は今のまま動き、次の起動でやり直す。移行するときは更新の確認はしない。
- リリース: `ToNAutoBeginner.exe`（自動更新が探すのはこの名前）と `ToNAutoBeginner-Setup.exe`（移行が探す）の両方を、`APP_VERSION` と同じタグのリリースに置く。
- テスト: `src` で `python UnitTest.py`（全部）／`python UnitTest.py test_freezes`（1ファイル）。本体は `src/tests/test_*.py`、共通の準備は `src/tests/support.py`（Windows 専用モジュールの差し替え・本物の OSC / 設定 / DB / クリップボードに触らない安全装置）。テストは本物の OSC・キー・マウス・カーソル・窓・ポート、Utils のログ・sqlite を使わない。
  `src/tests/input_guard.py`（support がいちばん最初に入れる）が、本物の入力に届いたら本物は呼ばずにそのテストを失敗にする: OSC（127.0.0.1:9000〜9100）・SendInput・keybd_event・mouse_event・SetCursorPos・ClipCursor・BlockInput・クリップボード・MCI／PlaySound・AttachThreadInput・ほかのプロセスの窓へのメッセージと前面に出す操作（ctypes のどの WinDLL からでも・pywin32 も・別のスレッドからも。テストの外で届いた分はモジュールの終わりで失敗）。外すのは `@allow_real_input("理由")` を付けたテストだけ（今はない）。
  全部通る状態を保つ（落ちたままのテストを「既知」として残さない。退行に気づけなくなる）。

## 13. 理由がほかに残っていない決めごと

- **Run の前後を目印の大きさで直さない**（2026-10-12）: 目印（階段の上の構造）が遠く、数 m の違いが大きさにほとんど出ず、測りのぶれ（一致 0.8〜0.9）に埋もれる。13:53 の窓1 は正しい位置で倍率 1.12 と出て、後ろへ直して数 m ずれた。円が数 m 先に見える撮影でも 0.98 だった。コードと `RUN_DEPTH_*` はスイッチで止めて残してある。
- **Utils の press・hold を Utils の行の時刻で数える**: このツールが行を読んだ時刻で比べると、読むのが遅れたとき、起点を処理した時にはもう press がファイルにあり、それを「前の行」として捨てて自爆を続行と取り違えた。
- **HUD は 16:9 の全画面で大きい**: VRChat の画面に貼り付く UI は窓の縦横比で大きさの決まり方が変わる。小さい窓（851×663）だけで測った範囲では、全画面で上と右にはみ出した。入力欄の矢印（`SaveLoad`）が min(幅/1280, 高さ/720) で決まるのも同じ理由。
- **HUD の重なりの横は押す点で見る**: 横も文字の箱で見ると、店の画面を真ん中へ寄せた後も Equip の箱の左の端（照準から −0.037）が HUD に入り、押せなくなる。
- **押し直しの後の延びの上限に、失った時間を足す**: 上限を最初の押し始めから数えると、押し直しの後に動き出したとき、左（0.15 秒）や短い押しが動き出す前に離されてしまう。
- **OSCQuery のサービスを出しっぱなしにする**: 監視の開始・停止のたびに名乗りを出し入れすると、VRChat が見つけなくなった疑いがあった。
