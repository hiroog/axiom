# v0.26　要素ごとの計算を集計の外に出す

```sh
python axiom.py check examples/affine.ax --ir
python axiom.py build examples/affine.ax
python axiom.py check examples/adjusted.ax --ir
echo '[3,4,7]' | python axiom.py run examples/adjusted.ax
```

[examples/affine.ax](../examples/affine.ax) は `data.map(x => x * 3 + 5).sum()` を `sum(data) * 3 + len(data) * 5` に変換します。入力が空ならどちらも0です。Python で生成する sum と len は実装上の関数です。

[examples/adjusted.ax](../examples/adjusted.ax) では、2倍して7以上になる元の入力は4以上です。その合計と件数を一度の走査で集め、最後に「合計 × 6 − 件数 × 5」を求めます。[3,4,7] なら 11 × 6 − 2 × 5 = 56 です。定数項が0なら件数の集計は要りません。

## どこまで適用するか

配列の map にも括弧、加減算、乗算を含む式を書けます。既存の多項式パーサーで a × x + b に整理でき、係数 a と b が i32 に収まる式が対象です。従来どおり複数の map をつなげれば、合成後の係数は i32 を超えられます。係数が4096ビットを超える場合は集計の書き換えを見送ります。

元の入力条件に逆算した後で、各項が定数なら [件数の最適化](counting.md) を優先します。trace の順序と staged の個別計算は維持します。コンパイラ自身の [探索量の計算](../bootstrap/search_budget.ax) にも適用され、[再生成した関数](../src/_search_budget.py) は履歴の合計と長さだけを使います。

C 版では、選ばれた入力の絶対値上限を B、配列長を n として、n × max(B, |a| × B + |b|, 1) が符号付き64ビットの最大値以下であることを確認します。変換前の安全条件も維持します。上限外は元の検査付き経路を使い、必要なら多倍長で再計算します。並列・学習モードも対象です。

## 集計部分の測定例

入力は100万件で0始まりの i に対して i % 257 − 128。両版に同じ単純な map の列を渡しました。Python 3.12.16 の auto は1回、GCC 14.2.0 の逐次版（-O3 -shared -fPIC）は ctypes 経由20回の平均を1試行としました。順番を交互に変えた10試行の中央値です。各試行の結果を別に算出した参照値と照合しました。コンパイルや JSON 入出力は除きます。

| 例 | Python v0.25 → v0.26 | C v0.25 → v0.26 |
| --- | ---: | ---: |
| examples/affine.ax | 51.05 → 6.16 ms | 0.623 → 0.159 ms |
| examples/adjusted.ax | 42.65 → 28.76 ms | 0.588 → 0.381 ms |
| examples/positive.ax | 24.45 → 18.50 ms | 0.216 → 0.220 ms |

条件や CPU により効果は変わります。既にベクトル化されていた examples/positive.ax の C 版では改善を確認できませんでした。
