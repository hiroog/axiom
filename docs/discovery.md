# v0.12　実行例から式を提案し、全入力で検査する

Python版の `i32` 引数で表した範囲の和を対象に、関数全体を入力区間ごとの多項式へ簡約する。既定の `auto` は従来どおり。試すにはリポジトリのルートで以下を実行する。

```sh
python axiom.py check examples/pattern.ax --mode discover --ir
python axiom.py check examples/misleading.ax --mode discover
python axiom.py build examples/cancellation.ax --mode discover
echo 1000000000 | python axiom.py run examples/cancellation.ax --mode discover
```

## 見つかる式

[examples/pattern.ax](../examples/pattern.ax) は 1 から n までの整数をそれぞれ2倍して1を加え、合計する。n が1から5のとき出力は3、8、15、24、35。隣り合う値の差は5、7、9、11で、その差は2、2、2になる。これらの値からニュートンの前進差分で候補 n² + 2n を組み立てる。

n が0以下なら範囲は空になり、この候補をそのまま全域に広げると誤る。コンパイラは各範囲について上端が下端を超える境界を求め、符号付き32ビット整数の全域を分割する。負の入力を含むこの区間の答えは0になる。

[examples/cancellation.ax](../examples/cancellation.ax) では、1〜n の二乗和から 0〜n−1 の二乗和を引く。各和を別々に計算する代わりに、結果全体から次の式を得る。

```python
def main(data):
    if data < 1:
        return 0
    return data * data
```

## 観測と検証を分ける

1. 各区間から連続する最大5点を選び、既存の auto 版をコンパイル時に実行する。大きな範囲を逐次走査しない。候補生成器に渡す情報は開始点と出力列のみ。
2. 別経路で型付き中間表現をたどる。[v0.11の差の恒等式](polynomials.md) と端点の代入から各和の係数を求め、区間内で空になる和は0とする。最後の加減乗算まで有理数で計算し、関数全体の参照多項式を得る。
3. 候補と参照式の全係数が一致すれば、その区間で恒等的に等しい。係数が異なる場合、差の次数を d として最大 d+1 個の異なる整数を調べる。ゼロでない d 次多項式の根は最大 d 個なので、長い区間では反例が必ずある。短い区間では全入力を調べ、一致すればその区間に限って採用できる。
4. 反例が出たら参照式の次数に応じて観測点を増やし、1回だけ再提案する。再検査で不一致が残れば、関数全体を従来の auto に戻す。

[examples/misleading.ax](../examples/misleading.ax) の最初の5点はすべて0。それでも入力6で実際の答えは120になる。検査は最初の定数候補を棄却し、6点から5次式を再提案する。check の `rejected first candidate` 行で反例を確認できる。

## 制約

- v0.11が扱える純粋な整数範囲の式だけが対象。任意の外部関数や配列、浮動小数点、ネイティブ版の探索には対応しない。
- 候補生成と検証には共通の構文解析・多項式演算を使う。検査はこの中間表現と既存の和の導出が正しいことを前提とし、コンパイラ全体を形式検証するものではない。
- 探索には中間表現256値、32区間、結果や途中の多項式32次、係数の分子・分母各8192ビットの上限を設けた。超えた場合は auto に戻す。個々の式の従来の制約も引き続き適用する。
- 一致検査は速度を保証しない。単発の処理では追加のコンパイル時間を回収できない場合がある。

## 実測

`python -m benchmarks.bench_discovery` で [測定値](../benchmarks/results/discovery_results.csv) を再計測できる。Python 3.12.16 で7組の中央値を使用。コンパイルは構文解析済みの中間表現から関数を作る処理を各組10回、呼び出しは入力100万で各組10万回測り、1回あたりに換算した。プロセス起動とJSON処理は含まない。

| サンプル | コンパイル auto → discover | 呼び出し auto → discover |
| --- | ---: | ---: |
| examples/pattern.ax | 615 → 1,534 µs | 281 → 100 ns |
| examples/squares.ax | 821 → 1,830 µs | 298 → 175 ns |
| examples/cancellation.ax | 776 → 1,593 µs | 572 → 78 ns |
| examples/misleading.ax | 887 → 2,026 µs | 346 → 223 ns |

examples/cancellation.ax の場合、この測定値では約1,650回の呼び出しで追加コンパイル時間を回収する計算になる。機器、入力、呼び出し方で変わる。
