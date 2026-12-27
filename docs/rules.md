# 一度見つけた式を、別のプログラムで使う

例えば、次の2通りで奇数を足します。

| 入力が3のとき | 足す数 | 合計 |
| --- | --- | --- |
| [examples/pattern.ax](../examples/pattern.ax) は 1, 2, 3 をそれぞれ 2倍して1を加える | 3, 5, 7 | 15 |
| [examples/pattern_alt.ax](../examples/pattern_alt.ax) は 0, 1, 2 をそれぞれ 2倍して3を加える | 3, 5, 7 | 15 |

どちらも入力が正なら n² + 2n、0以下なら空の和で0です。Axiom はこの2つの式を保存できます。

## 試す

リポジトリのルートで、未使用のファイル名を指定します。

```sh
python axiom.py check examples/pattern.ax --mode discover --rules demo.axiom-rules.json
python axiom.py check examples/pattern_alt.ax --mode discover --rules demo.axiom-rules.json
echo 10 | python axiom.py run examples/pattern_alt.ax --mode discover --rules demo.axiom-rules.json
```

初回は各区間で5点ずつ調べます。2回目は両区間に `reused rule (0 samples)` と `verified (identity)` が表示されます。最後の結果は120です。`build` でも同じ指定ができ、生成した Python ファイルは単独で動きます。

## 何を信用するか

- 式は多項式の係数で保存します。v0.15 では[探索履歴](budget.md)も記録します。例えば n² + 2n は定数項から順に 0, 2, 1 で、それぞれを整数の分子・分母で表します。
- 毎回、新しいプログラムから区間の境界と照合用の式を計算します。係数が一致するか、ごく短い区間なら全入力で値が一致した場合だけ採用します。前回の証明や適用範囲は引き継ぎません。
- v0.14 以降、一致しない区間では[2つの式の組み合わせ](generalization.md)も試し、候補が見つからなければ[従来の推定と検証](discovery.md)を実施します。全区間で成功した後に新しい式を追記し、ファイルを一括で置き換えます。すべて再利用できれば書き込みもサンプル用の関数生成も省きます。
- `--rules` は Python の `--mode discover` 専用です。無指定なら読み書きしません。JSON は最大128式、256 KiB で、上限を超えたら保存順の先頭から削除します。組み合わせに成功した元の式は末尾に移動します。形式が不正なファイルはエラーで停止し、上書きしません。同時書き込みの統合は未対応なので、並列ビルドでは別々のファイルを使ってください。

## どれだけ時間が変わるか（v0.13 で測定）

`python -m benchmarks.bench_rules` で計測できます。Python 3.12.16、解析済みのプログラムを関数にする時間です。ファイルの読み書きを含み、Python の起動とソースの解析は含みません。20回の平均を7組取り、中央値を示します。単位はミリ秒です。

| 対象 | auto | discover 保存なし | 初回保存 | 再利用 |
| --- | ---: | ---: | ---: | ---: |
| examples/pattern_alt.ax | 0.77 | 1.53 | 1.68 | 1.01 |
| examples/squares.ax | 0.73 | 1.67 | 1.84 | 0.93 |
| examples/cancellation.ax | 0.92 | 1.99 | 2.12 | 1.02 |
| examples/misleading.ax | 0.80 | 1.99 | 2.32 | 0.98 |

1行目は examples/pattern.ax から再利用し、他の行は同じプログラムから再利用しました。[実測値のCSV](../benchmarks/results/rules_results.csv) も参照してください。

今回は保存なしの discover に比べて再利用時に約34〜51%短縮しました。初回保存には追加の時間がかかり、4例とも通常の auto が最短です。検証時点で照合用の式は導出済みなので、今後はその式を直接出力する方法とも比較する必要があります。今回の短縮はコンパイル時に限られます。
