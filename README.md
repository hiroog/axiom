# Axiom 1.0 ｜ 配列と整数範囲を最適化するコンパイラ

**人が計算の目的と守るべき条件を書く。Axiomはその意味を保ちながら、必要な計算そのものを減らす。**

Axiom は、配列や整数の範囲に対する処理を `.ax` ファイルに書き、JSON を入力して使う小さな言語です。集計の条件に応じて、数式で答えを求めたり、複数の処理を1回の走査にまとめたりします。

[v1.0 のダウンロード](https://github.com/hiro512/axiom/releases/tag/v1.0) ・ [導入手順](docs/install.md) ・ [言語仕様](docs/language.md) ・ [リリースノート](CHANGELOG.md) ・ [設計目標](VISION.md)

## 最初の実行

Python 3.10 以降の標準ライブラリで動作します。ZIP を展開し、`axiom.py` のあるフォルダで実行してください。環境に応じて `python` を `python3` または `py` に読み替えます。

```sh
python axiom.py --version
echo "[-2,0,3,4]" | python axiom.py run examples/positive.ax
```

バージョンは `Axiom 1.0`、計算結果は `14` です。[positive.ax](examples/positive.ax) では正の数だけを2倍して足します。

```axiom
fn double_positive(data: [i32]) -> int {
    data.filter(x => x > 0).map(x => x * 2).sum()
}
```

| 次に試すこと | ガイド |
| --- | --- |
| 自分の関数を書いて実行する | [型・構文・入出力](docs/language.md) |
| 最適化の選択理由を調べる | [実行前のプレビュー](docs/range-v098.md) |
| 単独の Python ファイルや実行ファイルを作る | [ビルド手順](docs/install.md) |
| 検証結果と制限を確認する | [v1.0 リリースノート](CHANGELOG.md) ・ [v0.99 の性能比較](docs/release-v099.md) |

## v0.99 の総合検証

[検証結果と再現手順](docs/release-v099.md) に、全サンプルの動作確認、整数範囲の性能比較、未検証のネイティブ機能をまとめました。日本語 Windows で Python 版のビルド出力をファイルに保存したときに、文字コードの違いで起動できない問題も修正しました。

## 整数範囲から始める

v0.98 では、集計を実行せずに `auto` の選択理由を確認できます。`--explain` で切り替え条件を、`--input` で指定した入力に対する選択を表示します。

```sh
python axiom.py check examples/shared_stats.ax --explain
python axiom.py check examples/shared_stats.ax --input 37
python axiom.py check examples/shared_stats.ax --input 38
```

この例では37でループ融合、38で数式を使います。[表示の読み方と適用範囲](docs/range-v098.md) に、走査上限と早期終了の根拠をまとめました。

Python 版では、`range` の要素を配列に展開せずに集計できます。v0.97 の `auto` は同じ範囲から異なる条件で絞り込んだり、別々の位置を切り出したりする集計も、走査が短く済む場合に1本のループで処理します。[範囲式の仕様](docs/ranges.md) と [v0.97 の性能比較](docs/range-v097.md) に条件とコストをまとめました。

| やりたいこと | サンプル |
| --- | --- |
| 条件に合う整数を合計する | [偶数](examples/even_sum.ax) ・ [3の倍数を除外](examples/exclude_threes.ax) |
| 刻み幅や順序を変える | [正の刻み](examples/stepped_sum.ax) ・ [降順](examples/countdown.ax) |
| 件数や最大値を求める | [count](examples/count_threes.ax) ・ [max](examples/max_seven.ax) |
| 同じ範囲で複数の集計を行う | [合計・件数・最小値・最大値・先頭の値](examples/shared_stats.ax) |
| 変換した値を1回の走査で集計する | [二次式とループ融合](examples/fused_stats.ax) |
| 複数の条件で絞り込んで集計する | [異なる filter と skip・take](examples/branched_stats.ax) |
| 指定位置の値や部分範囲を取り出す | [nth](examples/nth_seven.ax) ・ [skip と take](examples/slice_sevens.ax) |
| 入力に応じた切り替えを確認する | [短い範囲の合計](examples/adaptive_sum.ax) ・ [三次式の合計](examples/adaptive_map.ax) ・ [map の合成](examples/fused_scan.ax) |

## 配列の並べ替えとテスト

```sh
echo "[12,3,1,-5,8,7,0,4,3,6,2,11]" | python3 axiom.py run examples/smallest.ax
python3 -m unittest
python3 bootstrap.py --check
python3 benchmarks/check_examples.py
```

最初のコマンドは小さい順に10件を返します。期待値は `[-5, 0, 1, 2, 3, 3, 4, 6, 7, 8]` です。

`check_examples.py` は各サンプルの Python コードを一時ディレクトリに書き出し、単独実行の結果を参照実装と照合します。C 版に対応するサンプルではソース生成も確認します。

### Ubuntu 24.04 でネイティブ機能もテストする

`cc` が Clang 18 の環境では、次のコマンドで開発用ライブラリを追加して全テストを実行できます。

```sh
sudo apt install libgmp-dev libomp-18-dev python3-dev
python3 -m unittest -v
```

スカラー整数の演算には GMP、並列処理には OpenMP、CPython 拡張のビルドには Python の開発用ヘッダーを使います。必要なライブラリやヘッダーがない場合は、該当するテストがスキップされます。

## リポジトリの構成

- ルートに [CLI](axiom.py) とビルド・計測用のスクリプトがあります。
- [src/](src/) にコンパイラ本体と生成済みの Python モジュールがあります。
- [examples/](examples/) に Axiom のサンプルと生成例 [compiled.py](examples/compiled.py) があります。
- [bootstrap/](bootstrap/) の6つのソースからコンパイラの一部を生成します。`python3 bootstrap.py --check` で[再生成結果を検証](docs/bootstrap.md)できます。
- [c_templates/](c_templates/) にネイティブコード生成用の C ファイルがあります。
- [tests/](tests/) のテストは `python3 -m unittest tests.test_lexer` のように個別に実行できます。
- [benchmarks/](benchmarks/) の計測は `python3 -m benchmarks.bench_incremental` のように実行します。[過去の計測結果](benchmarks/results/) は CSV で保存しています。
- [docs/](docs/) に言語仕様と最適化の解説があります。

## 関数をまたぐ最適化

v0.80 は複数の処理で共有する戻り値の重複計算を抑えます。[v0.75 との統合評価](docs/caller-v080.md) では、6プログラム・24条件で実行時間を比較し、コンパイル時間とメモリ使用量も測定しました。

v0.79 では [到達不能な枝の除去](docs/incremental.md#到達不能な枝の除去) を拡張しました。呼び出し先の最初の条件が未確定でも、その奥で実行されないと証明できる処理を省けます。

v0.78 では [関数をまたぐ値域の推論](docs/incremental.md#関数をまたぐ値域の推論) に対応しました。`x > 10` の枝だけで使う戻り値を計算するとき、呼び出し先の `x > 0` の判定を省けます。

v0.77 では [関数をまたぐ推移律](docs/incremental.md#関数をまたぐ推移律) に対応しました。呼び出し側で `a > b` と `b > c` が確定した枝では、呼び出し先の `a > c` の判定を省けます。

v0.76 では [関数をまたぐ不等式の伝播](docs/incremental.md#関数をまたぐ不等式の伝播) に対応しました。例えば、呼び出し側で `x > y` と分かる枝では、呼び出し先の `y < x` の再判定を省けます。

v0.75 では [関数をまたぐ等式の伝播](docs/incremental.md#関数をまたぐ等式の伝播) に対応しました。戻り値を使う枝で引数が等しいと分かれば、呼び出し先での再比較や不要な計算を省けます。

## 編集しながら差分コンパイルする

v0.74 では [分岐内の多項式の簡約](docs/incremental.md#分岐内の多項式の簡約) に対応しました。等式を使って一変数にまとめた式をホーナー法で計算し、両方の枝が同じ式になれば比較も省きます。

v0.73 では [分岐内への等式の伝播](docs/incremental.md#分岐内への等式の伝播) に対応しました。差の平方和が0のときだけ x、y、z が等しいと分かれば、その枝の `x*x+y*y+z*z` を `x*x*3` に簡約できます。

v0.72 では [平方の和のゼロ判定](docs/incremental.md#平方の和のゼロ判定) を変数同士の比較に置き換えます。3変数の差の平方がすべて0かどうかは、2回の等値比較で判定できます。

v0.71 では [多変数の平方完成](docs/incremental.md#多変数の平方完成) に対応しました。`x*x+y*y+z*z` が `x*y+y*z+z*x` 以上だと証明できるので、この比較を省けます。

v0.70 では [交差項を含む二変数の平方完成](docs/incremental.md#交差項を含む二変数の平方完成) に対応しました。`x*x+y*y+1` と `2*x*y` の差は `(x-y)*(x-y)+1` なので、前者が常に大きいと判定できます。

v0.69 では [平方完成による比較の簡約](docs/incremental.md#平方完成による比較の簡約) を行います。`x*x-6*x+10` は `(x-3)*(x-3)+1` に等しいため、0より大きいかどうかの比較を省けます。

v0.68 では [平方の符号を使った比較](docs/incremental.md#平方の符号を使った比較) を簡約します。`x*x+1 > 0` は常に真です。`x*x > 0` は x が0のときだけ偽なので比較を残します。

v0.67 では [多項式の比較](docs/incremental.md#多項式の比較) を簡約します。`(x+1)*(x+1)` は `x*x+2*x` より常に1大きいため、大小の比較を省けます。

v0.66 では [定数倍を含む比較](docs/incremental.md#定数倍を含む比較) を簡約します。`2*x+3` と `x+x+5` の係数はともに2なので、後者が常に2大きいと判定できます。

v0.65 では [変数間の一定の差](docs/incremental.md#変数間の一定の差) を追跡します。`y = x + 1` なら任意精度の x に対して `y > x` が成立するため、比較を省けます。関数をまたぐ差分コンパイルにも使います。

v0.64 では [関数をまたぐ範囲推論](docs/incremental.md#関数をまたぐ範囲推論) を差分コンパイルに使います。`pick(abs(n))` を呼ぶ補助関数では、pick の負数用の枝を変えても、その先の再解析を省けます。

v0.63 では [到達できない分岐の編集](docs/incremental.md#到達できない分岐の編集) でも呼び出し元を再利用できます。例えば `x > 10` の内側では `x > 5` が必ず成立するので、内側の else の値を変えても再生成を省けます。

v0.62 では [条件分岐の書き換え](docs/incremental.md#条件分岐の書き換え) を検出します。例えば整数の絶対値を求める式で、`x < 0` を `x >= 0` に反転して分岐を入れ替えても、呼び出し元を再利用できます。

v0.61 では [複数箇所の一括編集](docs/incremental.md#複数箇所の一括編集) ができます。複数の関数の変更が合流先で打ち消されると、その先の再解析とコード生成を省けます。Python の `Session.edit_many` と JSON の `edits` に対応しています。

v0.60 では [途中の関数で再解析を止める](docs/incremental.md#途中の関数で再解析を止める) ことができます。例えば `shift(x) = x + 1` の定数を変えても `shift(x+1) - shift(x)` の値は1です。この差を返す関数で変更の影響が消えるため、その呼び出し元を再利用できます。

v0.59 では [関数の境界を越えた書き換え](docs/incremental.md#関数の境界を越えた書き換え) に対応しました。整数を二乗する関数を使って `x*x+2*x*y+y*y` を `square(x+y)` に変更しても、計算が同じなら呼び出し元を再利用し、新しい依存関係を記録します。

v0.58 では [複数の引数を含む多項式](docs/incremental.md#複数の引数を含む多項式) に対応しました。`(x+y)*(x+y)` から `x*x+2*x*y+y*y` に書き換えても、呼び出し元を再利用できます。

v0.57 では [let を含む多項式](docs/incremental.md#let-を含む多項式) を正規化できます。例えば `(x+1)*(x+1)` を `let y=x+1; y*y` に書き換えても、呼び出し元の再解析とコード生成を省けます。

v0.56 では [多項式の書き換え](docs/incremental.md#多項式の書き換え) も検出します。例えば `(x+1)*(x+1)` と `x*x+2*x+1` は同じ中間表現になり、補助関数の編集時に呼び出し元を再利用できます。

v0.55 では [同じ計算への書き換え](docs/incremental.md#同じ計算への書き換え) を検出します。例えば純粋な整数の補助関数で `x * 2` を `x + x` に変えても、中間表現が一致すれば呼び出し元の再解析と再出力を省けます。

v0.54 では [呼び出し元を含む範囲編集](docs/incremental.md#呼び出し元を含む範囲編集) に対応しました。補助関数を修正すると、影響を受ける呼び出し元までたどって再解析します。無関係な関数の行を読み直す処理を省けます。

v0.53 では [複数行の関数の編集](docs/incremental.md#複数行の関数の編集) にも対応しました。呼び出し元がなく、行をほかの関数と共有しない小さな関数では、本体に行を追加・削除しても、その関数の範囲だけで解析できます。

v0.52 では [1行だけで完結する編集](docs/incremental.md#1行だけで完結する編集) に対応しました。ほかから呼ばれていない1行の関数で式を書き換えると、全文の組み立てと他の行のキャッシュ更新を省けます。

v0.51 では [範囲編集](docs/incremental.md#範囲編集) に対応しました。初回にソースを渡すと、次からは `session.edit(start, end, text)` で変更箇所だけを指定できます。比較は `python -m benchmarks.bench_incremental --edit` で実行できます。

v0.50 では [関数本体のトークン収集](docs/incremental.md#関数本体のトークン収集) を再解析が必要になるまで保留します。省略できたトークン数は `skipped_body_tokens` で確認できます。

v0.49 では [関数宣言の再利用](docs/incremental.md#関数宣言の再利用) に対応しました。式だけを編集すると、引数や戻り値の型の解析結果を引き継ぎます。再利用した宣言の名前は `reused_declarations` で確認できます。

v0.48 では [行内の相対位置](docs/incremental.md#行内の相対位置) を使い、行が移動したときもトークンをそのまま再利用します。`python -m benchmarks.bench_incremental` で、先頭に1文字追加する場合を含めて測定できます。

v0.47 では [字句解析も行単位で再利用](docs/incremental.md#行単位の字句解析) します。lexed_lines は読み直した行数、reused_lines は再利用した行数です。

v0.46 の [差分コンパイル](docs/incremental.md) は、Python 版 auto で変更した関数とその呼び出し元を再解析します。`python incremental.py` を起動し、標準入力に1行ずつソースを送ると、再解析した関数名と再利用した関数名が返ります。

```json
{"source":"fn f(n:int){n+1} fn main(n:int){f(n)}","code":false}
{"source":"fn f(n:int){n+1} fn main(n:int){f(n)+2}","code":false}
```

## コンパイル時間を調べる

v0.45 では、同じ関数内で引数の値が同じ純粋な関数呼び出しを繰り返すと、最初の展開結果を再利用します。`python -m benchmarks.bench_bodies` で [関数本体の解析とコンパイル全体](docs/compiler_profile.md#関数本体の解析と展開) を比較できます。

v0.44 の `python profile_compiler.py --split-declarations examples/*.ax bootstrap/*.ax` は字句解析と関数宣言の読み取りを個別に測ります。[測定方法と旧版との比較](docs/compiler_profile.md#字句解析と宣言の分離計測)

v0.43 では Python 版 auto の [工程別の計測](docs/compiler_profile.md) ができます。各ファイルと全体について最も時間のかかった工程を表示します。共通の入出力処理は1プロセスで一度だけ読み込んで再利用します。

```sh
python profile_compiler.py bootstrap/search_budget.ax bootstrap/count_policy.ax bootstrap/endpoint.ax
python profile_compiler.py --json --repeat 15 examples/*.ax bootstrap/*.ax
```

## Axiom でコンパイラの一部を作る

v0.42 では [端点計算の直接呼び出し](docs/bootstrap.md#端点計算の直接呼び出し) を比較対象に加えました。`python self_tune.py` は、関数1回とコンパイル全体の時間を別々に表示します。直接呼び出しには64ビット Linux の CPython 開発ヘッダーが必要です。

v0.41 では [コンパイラ自身のビルドで学習する実験](docs/bootstrap.md#端点計算を実際のビルドで学習する) を追加しました。`python self_tune.py` で、端点計算を学習・再コンパイルし、生成物とコンパイル時間を比較できます。Linux の cc と GMP が必要です。既定のコンパイラは変更しません。

v0.35 では [変数間の値域伝播](docs/conditions.md#値域の伝播) に対応しました。`python axiom.py check examples/value_ranges.ax --ir` で、[サンプル](examples/value_ranges.ax) の最後の比較が消える理由を確認できます。

v0.34 では [比較の推移律](docs/conditions.md#比較の推移律) を使います。`a < b` と `b <= c` が成立する枝で、`a < c` の再判定を省きます。

v0.33 では [整数変数どうしの比較](docs/interval_fit.md) に対応しました。[Axiom で書いた区間判定](bootstrap/interval_fit.ax) が、各演算で64ビットの桁あふれ検査が必要かを判定します。

v0.32 では [複数の int 引数](docs/endpoint.md) に対応しました。[演算後の下限と上限を求める関数](bootstrap/endpoint.ax) を Axiom で書き、コンパイラ自身の値域解析で使います。

v0.31 では、合計を件数から求められるかを [Axiom で書いた最適化規則](bootstrap/count_policy.ax) が判断します。規則自体の8組の集計も、Axiom が1つのループにまとめます。[判断の仕組み](docs/count_policy.md)

```sh
python axiom.py check examples/inverse.ax --ir
python bootstrap.py --check
```

[文字分類・記号分類・端点計算・区間判定・件数への変換・探索方針の6部品](docs/bootstrap.md) を2回生成し、生成物、端点計算1,960ケース、区間の全75通りの大小関係、件数の判断全256通りを照合します。

## int は任意精度、表現はコンパイラが選ぶ

v0.40 では [実行履歴を使った再コンパイル](docs/scalar_native.md#履歴を使って再コンパイルする) ができます。`--use-profile` で入力サイズ別の選択を組み込むと、完成した実行ファイルは履歴ファイルなしで動きます。

```sh
python axiom.py build examples/feedback.ax --target native --mode learn -o trainer
python -c 'print("3\n"*256+"4611686018427387904\n"*256, end="")' | ./trainer --stream --stats --profile score.axprof > /dev/null
python axiom.py build examples/feedback.ax --target native --use-profile score.axprof -o tuned
echo 3 | ./tuned --stats
```

v0.39 では [スカラー版の学習履歴](docs/scalar_native.md#履歴を次の起動に引き継ぐ) を保存できます。計測途中でも、次回は続きから始められます。

```sh
python axiom.py build examples/exact.ax --target native --mode learn -o adaptive
echo 3 | ./adaptive --profile exact.axprof --stats
echo 4 | ./adaptive --profile exact.axprof --stats
```

v0.38 のスカラー版 `--mode learn` は入力の大きさごとに2つの実行方法を計測し、中央値を比較して次の入力の処理方法を選びます。[学習方法と測定結果](docs/scalar_native.md#実測による選択)

v0.37 では静的に幅が決まらない加減乗算にも、桁あふれを検出できる64ビット演算を試します。失敗した入力だけ元の引数から正確に計算し直します。[動かし方と測定方法](docs/scalar_native.md#実行時の整数幅選択)

v0.36 の [スカラー整数のネイティブ版](docs/scalar_native.md) は、値域の証明に応じて int32_t、int64_t、任意精度の GMP を使い分けます。

```sh
python axiom.py build examples/value_ranges.ax --target native -o score
echo '[98,99]' | ./score
```

結果は197です。入力は任意精度で受け取り、条件で範囲が絞れた後の乗算と加算は32ビットで実行します。

```sh
echo 1000000000000000000000000000000 | python axiom.py run examples/exact.ax
python axiom.py check examples/exact.ax --ir
```

[連続する二乗の差](examples/exact.ax) を関数と let に分けて書いても、Python 版 auto は (n + 1)² − n² を 2n + 1 に簡約します。i32 入力の範囲は変わりません。[整数の仕様・実測と制限](docs/integers.md)

## 配列の合計がどこまで簡単になるか

```sh
python axiom.py check examples/reconcile.ax --ir
python axiom.py build examples/squared_fee.ax
echo '[-5,0,9]' | python axiom.py run examples/squared_fee.ax
```

3件に対する最後の例の答えは225です。集計コードでは長さだけを使います。入力時の型と範囲は引き続き検証します。

| サンプル | コンパイラが導いた計算 | 解説 |
| --- | --- | --- |
| [examples/reconcile.ax](examples/reconcile.ax) | 2組を合わせた合計と全体の合計を照合した結果は常に0 | [積の簡約](docs/identities.md) |
| [examples/squared_fee.ax](examples/squared_fee.ax) | 合計同士の積を含む式が 25 × 件数² になる | [適用条件と実測](docs/identities.md) |
| [examples/balance.ax](examples/balance.ax) ・ [examples/split.ax](examples/split.ax) | 5 × 件数、または全体の合計 × 2 | [複数の合計](docs/segments.md) |
| [examples/affine.ax](examples/affine.ax) ・ [examples/adjusted.ax](examples/adjusted.ax) | 対象要素の合計と件数から答えを出す | [ループ外への移動](docs/aggregate.md) |
| [examples/inverse.ax](examples/inverse.ax) | 0の個数を数える | [条件の逆算](docs/pushdown.md) ・ [件数への変換](docs/counting.md) |
| [examples/bounded.ax](examples/bounded.ax) | 重複する比較と乗算の桁あふれ検査を省く | [値域の証明](docs/bounds.md) |

[ネイティブ逐次版](docs/blocks.md) の入力配列用バッファは最大64 KiB です。件数だけで済む場合は配列を確保しません。

## 変数と計算式を組み合わせる

```sh
echo '[-2,3,4]' | python axiom.py run examples/expressions.ax
python axiom.py check examples/expressions.ax --ir
```

[サンプル](examples/expressions.ax) の `total + 2 * bonus` は19になります。括弧を付けた `(total + 2) * bonus` は49です。[演算の優先順位・計算の共有・制限](docs/expressions.md)

## 関数名・引数・型を取り出す

```sh
echo 'fn double(x: i32)' | python axiom.py signatures -
python axiom.py signatures examples/functions.ax
```

1行目では関数名 double、引数名 x、型 i32 を取得できます。2行目はファイル内の全関数の宣言と位置を JSON で返します。[見出しの解析とエラーの読み方](docs/signatures.md)

## ソースを単語や記号に分ける

```sh
echo 'fn double(x: i32)' | python axiom.py tokens -
python axiom.py tokens bootstrap/lexer.ax
```

1行目は7個のトークンを、種類・元の文字列・位置とともに JSON で返します。2行目では [Axiom で書いた文字分類器](bootstrap/lexer.ax) 自身を読みます。[字句解析の仕様と検証方法](docs/lexer.md)

## Axiom で自分のソースを読む（Python版）

```sh
python axiom.py run examples/classify.ax --text-file examples/classify.ax
```

[分類器](examples/classify.ax) が自身のソースを読み、その他・数字・英字・空白の順に個数を返します。LF 改行での結果は [79, 15, 133, 136] です。既定では文字の分類と集計を1回の走査にまとめます。[文字列の仕様・使い方・メモリの比較](docs/text.md)

## 条件から不要な判定を消す（Python版）

```sh
echo 4 | python axiom.py run examples/conditions.ax
python axiom.py check examples/conditions.ax --ir
```

[条件分岐の例](examples/conditions.ax) では、n が正だと分かった後の「n は0以下か」という判定を省きます。4を入力すると16になります。[if・else if・else の使い方と制限](docs/conditions.md)

## 関数を分けて書く

```sh
echo '[-2,3,4]' | python axiom.py run examples/functions.ax
python axiom.py check examples/functions.ax --ir
```

[4つの関数を使う例](examples/functions.ax) は、正の数の合計とその2倍を足して21を返します。2か所から同じ関数を呼んでも、生成したコードでは配列を1回だけ読みます。[関数の書き方・生成コード・制限](docs/functions.md)

## Axiom でコンパイラの一部を書く

[探索回数を決める関数](bootstrap/search_budget.ax)を Axiom で書き、コンパイラに組み込みました。直近の探索結果に応じて、試す組み合わせの上限を4〜28組に調整します。[実行例・再生成・測定結果・規則ファイルの互換性](docs/budget.md) ・ [セルフホスティングへの道筋](VISION.md)

## 覚えた2つの式を組み合わせる（Python版・実験機能）

普通の和と二乗の和を保存しておくと、初めて見る [examples/weighted.ax](examples/weighted.ax) の合計を2例から推定できます。入力範囲全体で正しいことを確かめてから採用します。[試し方・推定を誤る例・コンパイル時間](docs/generalization.md)

## 見つけた式を別のプログラムで使う（Python版・実験機能）

```sh
python axiom.py check examples/pattern.ax --mode discover --rules demo.axiom-rules.json
python axiom.py check examples/pattern_alt.ax --mode discover --rules demo.axiom-rules.json
```

2つの例は、開始位置を変えて同じ奇数列を足します。2回目は保存した式を新しいプログラムに照らして検証し、正しければサンプルの生成を省きます。[仕組みとコンパイル時間の比較](docs/rules.md)

## 例から式を見つけ、反例を探す（Python版・実験機能）

```sh
python axiom.py check examples/pattern.ax --mode discover --ir
python axiom.py check examples/misleading.ax --mode discover
python axiom.py build examples/cancellation.ax --mode discover
```

3、8、15、24、35 から n² + 2n を推定し、元の式と一致する入力範囲を検査します。2番目の例では、最初の5点だけだと誤る候補を入力6で棄却します。コンパイル時間と実行時間の両方を [検証手順と実測結果](docs/discovery.md) に記載しています。

## 多項式の和を自動で導く（Python版）

```axiom
fn squares(n: i32) -> int {
    range(1, n + 1).map(x => x * x).sum()
}
```

```sh
python axiom.py check examples/squares.ax --ir
echo 10 | python axiom.py run examples/squares.ax
python axiom.py bench examples/polynomial.ax
```

二乗和の結果は385。整数多項式の係数から和の式を導き、実行前に差の恒等式を検査します。例、数式、制限は [多項式の和](docs/polynomials.md) にまとめています。

## 条件に合う範囲の一部を集計する（Python版）

v0.89 の `skip(100).take(50)` は、先頭の100件を飛ばして次の最大50件を使います。以下の例で n が1050以上なら、707から1050までの7の倍数の合計は43,925です。

```axiom
fn slice_sevens(n: i32) -> int {
    range(1, n + 1)
        .filter(x => x % 7 == 0)
        .skip(100)
        .take(50)
        .sum()
}
```

```sh
echo 1000000000 | python axiom.py run examples/slice_sevens.ax
python axiom.py check examples/slice_sevens.ax --ir
python axiom.py bench examples/slice_sevens.ax
```

[順序、空の範囲、除外条件の扱いと測定結果](docs/ranges.md#範囲の一部を使う)

## 指定位置の整数を取り出す（Python版）

v0.88 の `nth(index)` は絞り込み後の先頭を0として数えます。次の例では7の倍数の101番目、つまり707を取り出します。

```axiom
fn nth_seven(n: i32) -> int {
    range(1, n + 1).filter(x => x % 7 == 0).nth(100)
}
```

```sh
echo 1000000000 | python axiom.py run examples/nth_seven.ax
python axiom.py check examples/nth_seven.ax --ir
python axiom.py bench examples/nth_seven.ax
```

n が706以下の場合は範囲外エラーです。[逆順・除外条件の扱いと測定結果](docs/ranges.md#指定位置の値を取得する)

## 範囲の最小値と最大値（Python版）

v0.87 では、`range` の候補から `min()` と `max()` を求められます。例えば、1から n までの7の倍数の最大値は次のように書けます。

```axiom
fn max_seven(n: i32) -> int {
    range(1, n + 1).filter(x => x % 7 == 0).max()
}
```

```sh
echo 1000000000 | python axiom.py run examples/max_seven.ax
python axiom.py check examples/max_seven.ax --ir
python axiom.py bench examples/max_seven.ax
```

結果は `999999994` です。n が7未満なら候補がないためエラーになります。[除外条件や二次式への対応と実測結果](docs/ranges.md#最小値と最大値)

## 条件を満たす整数の件数（Python版）

v0.86 では、`range` に対する `count()` で件数を直接求められます。次の例では3の倍数の件数から15の倍数の件数を引きます。

```axiom
fn count_threes(n: i32) -> int {
    range(1, n + 1)
        .filter(x => x % 3 == 0)
        .filter(x => x % 5 != 0)
        .count()
}
```

```sh
echo 1000000000 | python axiom.py run examples/count_threes.ax
python axiom.py check examples/count_threes.ax --ir
python axiom.py bench examples/count_threes.ax
```

結果は `266666667` です。[件数と合計の併用、制約、実測結果](docs/ranges.md#条件を満たす整数の件数)

## 刻み幅を指定した範囲の合計（Python版）

v0.85 では、5刻みの範囲や逆順の範囲をループなしで合計できます。

```axiom
fn stepped_sum(n: i32) -> int {
    range(1, n, 5).sum()
}
```

```sh
echo 12 | python axiom.py run examples/stepped_sum.ax
echo 10 | python axiom.py run examples/countdown.ax
```

最初の例は `1 + 6 + 11 = 18`、次の例は `range(10, 0, -1)` の合計で55です。刻み幅には0以外の符号付き32ビット整数リテラルを指定します。[絞り込みとの組み合わせと実測結果](docs/ranges.md#正負の刻み幅)

## 除外条件のある合計（Python版）

v0.84 では、3の倍数を除いた合計を、全体の和から3の倍数の和を引いて求めます。

```axiom
fn exclude_threes(n: i32) -> int {
    range(1, n + 1).filter(x => x % 3 != 0).sum()
}
```

```sh
echo 1000000000 | python axiom.py run examples/exclude_threes.ax
python axiom.py check examples/exclude_threes.ax --ir
python axiom.py bench examples/exclude_threes.ax
```

`x != 5` のように1つの値も除外できます。[条件が重なる場合の計算と展開上限](docs/ranges.md#除外条件のある合計)

## 複数の余り条件をまとめる（Python版）

v0.83 では、2の倍数かつ3の倍数を選ぶ次の式を、6の倍数の和に変換します。

```axiom
fn multiples_of_six(n: i32) -> int {
    range(1, n + 1).filter(x => x % 2 == 0).filter(x => x % 3 == 0).sum()
}
```

```sh
echo 1000000000 | python axiom.py run examples/multiples_of_six.ax
python axiom.py check examples/multiples_of_six.ax --ir
python axiom.py bench examples/multiples_of_six.ax
```

余りが0以外でも使えます。条件が両立しなければ合計は0です。[変換の仕組みと測定結果](docs/ranges.md#複数の余り条件をまとめる)

## 比較で範囲を絞り込む（Python版）

v0.82 では、次の式を101から n までの等差数列の和に変換します。n が100以下なら結果は0です。

```axiom
fn above_100(n: i32) -> int {
    range(1, n + 1).filter(x => x > 100).sum()
}
```

```sh
echo 1000000000 | python axiom.py run examples/above_100.ax
python axiom.py check examples/above_100.ax --ir
python axiom.py bench examples/above_100.ax
```

[比較条件の組み合わせと実測結果](docs/ranges.md#比較で上下限を絞り込む)

## 余りで絞り込んだ整数の合計（Python版）

v0.81 では、例えば1から n までの偶数の合計をループなしで計算できます。

```axiom
fn even_sum(n: i32) -> int {
    range(1, n + 1).filter(x => x % 2 == 0).sum()
}
```

```sh
echo 1000000000 | python axiom.py run examples/even_sum.ax
python axiom.py check examples/even_sum.ax --ir
python axiom.py bench examples/even_sum.ax
```

結果は `250000000500000000` です。余りで絞り込んだ後に多項式の `map` も使えます。[変換の条件と実測結果](docs/ranges.md#余りで絞り込む)

## 連続整数の合計からループを消す（Python版）

```axiom
fn triangular(n: i32) -> int {
    range(1, n + 1).sum()
}
```

```sh
echo 1000000000 | python axiom.py run examples/triangular.ax
python axiom.py check examples/range_shared.ax --ir
python axiom.py build examples/range_shared.ax
```

最初の結果は `500000000500000000`。範囲の全要素を作らず、両端と件数から直接計算します。[変換の条件と比較結果](docs/ranges.md)

## let で処理を分けて書く

```axiom
fn calculate(data: [i32]) {
    let positive = data.filter(x => x > 0)
    let doubled = positive.map(x => x * 2)
    let result = doubled.sum()

    result
}
```

```sh
echo '[-1,2,3]' | python axiom.py run examples/bindings.ax
python axiom.py check examples/bindings.ax --ir
python axiom.py build examples/shared.ax
python axiom.py bench examples/shared.ax
```

最初の結果は10。変数を挟んでも1回のループにまとめます。中間表現（IR）は各値の型と依存関係を表示します。複数の集計が同じ入力を共有する場合、Python版では条件が合えば合計も再利用します。[構文と最適化の例](docs/bindings.md)

## ネイティブ実行ファイルを作る（Linux）

```sh
python axiom.py build examples/positive.ax --target native -o positive
echo '[-2,0,3,4]' | ./positive
```

結果は `14`。実行時にPythonは不要です。`--target c` ならCソースを標準出力に書き出します。この配列版は副作用のない集約式を対象とし、途中の値や合計が符号付き64ビットを超えたときに、その入力を多倍長で再計算します。

[ビルド方法・最適化の条件・実測結果](docs/native.md)

## 大きい入力で自動並列化を試す

```sh
python axiom.py build examples/positive.ax --target native --parallel -o positive-omp
echo '[-2,0,3,4]' | ./positive-omp
python -m benchmarks.bench_parallel
```

OpenMP対応の cc が必要です。小さい入力は逐次処理し、加算順を変えても安全な大規模入力は最大4スレッドで集約します。従来のビルドは引き続き逐次実行です。[並列化の条件と実測結果](docs/parallel.md)

## ネイティブ版で実行方式を学習する（実験機能）

```sh
python axiom.py build examples/positive.ax --target native --parallel --mode learn -o positive-learn
python -c 'import json; row=json.dumps([3,-1]*262144); print((row+"\n")*12,end="")' | ./positive-learn --stream --stats
python -m benchmarks.bench_learning
```

通常ループ、SIMD、並列集約を実測して方式を選びます。安定すると探索を止め、遅延が続くと再学習します。結果は標準出力、判断の内訳は標準エラーに出ます。

生成した学習版に `--profile demo.axprof` を渡すと、次回も履歴を利用できます。短い実行では保存の負担もあるため、既定ではファイルに書き込みません。[再開手順、判断式、固定ルールとの比較](docs/native-profile.md)

## 実行前に型と最適化を確認する

```sh
python axiom.py check examples/positive.ax
python axiom.py check examples/trace.ax
python axiom.py check examples/smallest.ax --mode learn
```

戻り値の型は省略できます。集約の途中で値を表示するには関数に `!io` を宣言します。

```axiom
fn inspect_values(data: [i32]) !io {
    data.trace()
        .map(x => x * 2)
        .trace()
        .sum()
}
```

この例では表示順を守るため段階別に処理します。出力のない examples/positive.ax は融合します。[型推論と副作用の検査](docs/analysis.md) で、2つの実行方式の違いを確認できます。

## ループ融合を試す

```axiom
fn double_positive(data: [i32]) -> int {
    data
        .filter(x => x > 0)
        .map(x => x * 2)
        .sum()
}
```

```sh
echo "[-2,0,3,4]" | python axiom.py run examples/positive.ax
python axiom.py build examples/positive.ax > my_program.py
python axiom.py bench examples/positive.ax
```

実行結果は `14`。既定では1回のループで合計します。各段階で配列を作る場合は `--mode staged` を指定します。[構文と性能比較](docs/fusion.md) に対応範囲と計測方法をまとめています。

## 最小の10件を取り出す

```sh
echo "[12,3,1,-5,8,7,0,4,3,6,2,11]" | python axiom.py run examples/smallest.ax
```

期待値は `[-5, 0, 1, 2, 3, 3, 4, 6, 7, 8]` です。examples/smallest.ax の take(10) を take(3) に変更すると先頭3件だけ返ります。

```sh
python axiom.py build examples/smallest.ax > my_program.py
echo "[4,2,2,1]" | python my_program.py
python axiom.py bench examples/smallest.ax
python -m unittest -v
```

### sort/take の仕様と実装

最小値の抽出には次の形の関数を使います。名前と引数名、件数は変更できます。件数は0以上2147483647以下の整数リテラルに限定します。

```axiom
fn smallest(data: [i32]) -> [i32] {
    data.sort().take(10)
}
```

入力は符号付き32ビット整数のJSON配列です。重複を保ち、指定件数に満たなければ全要素を昇順で返します。コンパイラは構文全体を照合し、件数を定数に埋め込んだPythonコードを生成します。examples/compiled.py は learn で生成した例です。

run と build で以下のオプションを使えます。

- `--mode sort` は全件を sorted で昇順に並べて切り出します。
- `--mode heap` は heapq.nsmallest を使います。件数によってPython内部で最小値取得やソートも使います。
- `--mode auto` が既定です。要求件数が0なら空配列を返します。入力が1024件以上かつ要求件数の16倍を超えたとき、先頭16件が昇順でも降順でもなければヒープ方式を選びます。それ以外は全件ソートです。1024は `--threshold 512` などで変更できます。
- `--mode learn` は実測で方式を選びます。初回の選択には auto と同じ条件を使います。

## Python版で sort/take のオンライン学習を試す

```sh
printf '[4,1,9,2,3,5,6,7,8,10,11]\n[4,1,9,2,3,5,6,7,8,10,12]\n' | python axiom.py run examples/smallest.ax --mode learn --stream
python axiom.py build examples/smallest.ax --mode learn > my_program.py
python -m benchmarks.bench_online
```

`--stream` では1行につき1配列を読み、結果を1行ずつ返します。生成したプログラムにも `--stream` を渡せます。入力に誤りがあるとその行で停止します。履歴は既定でメモリ内だけに保持します。次の例では同じファイルを指定して別プロセスから学習を再開します。

```sh
echo "[4,1,9,2,3,5,6,7,8,10,11]" | python axiom.py run examples/smallest.ax --mode learn --profile demo.axiom-profile.json
echo "[4,1,9,2,3,5,6,7,8,10,12]" | python examples/compiled.py --profile demo.axiom-profile.json
```

[履歴の扱いと探索コストの実験](docs/profile.md) ・ [比較結果](benchmarks/results/adaptive_results.csv)

学習の様子をPythonから確認する例です。実行環境によって選択は変わります。

```python
from axiom import compile_fn
import random

fn = compile_fn(10, 'learn')
xs = list(range(8192))
random.Random(42).shuffle(xs)
xs[:16] = sorted(xs[:16])
for i in range(40):
    result = fn(xs)
    print(i + 1, fn.last, result)
```

[旧版 v0.2 の学習方式と実験](docs/online.md) ・ [計測結果](benchmarks/results/online_results.csv)

## 固定ルールの計測と限界

benchmarks/results/results.csv は Python 3.12.16 での参考値です。bench は固定シードの乱数列と、それを昇順・降順にした列で3方式の一致を確認し、順番を交代して9回測定します。単位は1回あたりのマイクロ秒の中央値です。入力生成、JSON処理、型検査、コンパイルは除外します。auto の選択時間は含みます。実行環境や測定の揺れにより結果は変わります。

先頭だけが整列していると選択を誤る場合があります。正しい結果を保ったまま速度がどう変わるかを試すための仮ルールです。形式検証は未実装です。

## ライセンス

Axiom は [MIT ライセンス](LICENSE) のもとで配布しています。
