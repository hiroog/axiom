# 整数範囲の集計

[examples/triangular.ax](../examples/triangular.ax) は入力としてJSON整数を1個受け取る。従来の配列入力も引き続き使える。今回の範囲式は Python 版に限定し、符号付き32ビット整数を入力した後は多倍長整数で計算する。

```sh
echo 1000000000 | python axiom.py run examples/triangular.ax
echo 10 | python axiom.py run examples/triangular.ax --mode staged
python axiom.py check examples/range_shared.ax --ir
python axiom.py build examples/range_shared.ax
python axiom.py bench examples/triangular.ax
```

## 指定位置の値を取得する

v0.88 の Python 版では `range` に続く `nth(index)` で要素を1個取り出せます。index は0から2,147,483,647までの整数リテラルです。絞り込み後に残った要素を元の並び順で数え、先頭を0とします。空の範囲や、index が件数以上のときは `ValueError` になります。`--stream` では該当の入力番号を表示して停止します。

```axiom
fn second_square(n: i32) -> int {
    range(n, 0, -3).filter(x => x % 5 != 0).map(x => x*x).nth(1)
}
```

n が10なら降順の範囲は10、7、4、1です。5の倍数を除いて二乗すると49、16、1となり、`nth(1)` の結果は16です。変換後の値を並べ替える処理は入りません。

auto と discover は昇順の位置に換算して対象の x を求めます。負の刻み幅では `件数 - 1 - index` がその位置です。単一の等差数列では先頭と刻み幅から直接計算します。除外条件によって複数の等差数列を組み合わせる場合は、指定値以下の件数を使って最大33回の二分探索で求めます。多項式の `map` は選んだ x だけに適用します。staged は先頭から処理し、対象の要素に到達した時点で走査を止めます。

[7の倍数の101番目](../examples/nth_seven.ax) を Windows、CPython 3.12.16 で `python axiom.py bench examples/nth_seven.ax` により測定しました。n が100万のとき、1回あたり staged は27.6999 µs、auto は0.3643 µsでした。staged も707で停止するため、この例では n を増やしても走査量は増えません。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/nth_seven.csv)

## 最小値と最大値

v0.87 の Python 版では、範囲式の末尾に `min()` または `max()` を書けます。結果は任意精度整数です。空の範囲には最小値も最大値もないため、評価時に `ValueError` になります。`--stream` では該当する入力番号を表示して停止します。

単一の等差数列なら、順方向でも逆方向でも両端を直接求められます。[7の倍数の最大値](../examples/max_seven.ax) は n が7以上なら `7 * (n // 7)` と同じです。除外条件で複数の数列を足し引きする場合は、ある値以下の件数を使って目的の順位の整数を二分探索します。端点が取り得る範囲は33ビットに収まるため、1つの順位につき最大33回の判定で済みます。

```axiom
fn closest_square(n: i32) -> int {
    range(-10, n).filter(x => x % 3 == 1).map(x => x*x).min()
}
```

n が8なら候補は −8、−5、−2、1、4、7 で、二乗の最小値は1です。一次式では傾きから選ぶ端点を決めます。二次式では、上に開く放物線の最小値と下に開く放物線の最大値について、頂点の左右で最も近い候補を比較します。逆の極値は両端を比較します。

auto と discover は合成後の次数が2以下の多項式に対応します。3次以上には `--mode staged` を指定してください。staged は元の順序で全件を走査します。

Windows、CPython 3.12.16 で `python axiom.py bench examples/max_seven.ax` を実行しました。n が100万のとき、1回あたり staged は54,217.1 µs、auto は0.4000 µsでした。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/max_seven.csv)

## 条件を満たす整数の件数

v0.86 の Python 版では `range(...).count()` が要素数を任意精度の整数で返します。空なら0です。例えば `range(-2147483648, n+1).count()` に `2147483647` を入力すると、結果は `4294967296` です。通常の配列や文字列に対する `count()` は未対応です。

[3の倍数から5の倍数を除く例](../examples/count_threes.ax) では、n が15なら残るのは3、6、9、12の4個です。非負の n に対しては `n // 3 - n // 15` と同じ結果になります。逆順や刻み幅の指定、大小比較、複数の除外条件も合計と同じ規則で扱います。展開上限も同じく64項です。

```axiom
fn squares_plus_count(n: i32) -> int {
    let xs = range(n, 0, -1).filter(x => x % 2 == 0).map(x => x*x)
    let a = xs.count()
    let b = xs.sum()
    a + b
}
```

n が6なら、3個の要素の和は56なので結果は59です。auto では同じ範囲の端点と件数を共有します。値を変えるだけの `map` は件数に影響しないため、件数しか使わない場合は変換式の計算も省きます。staged は各要素の処理を順番に行って件数を1ずつ増やします。

Windows、CPython 3.12.16 で `python axiom.py bench examples/count_threes.ax` を実行しました。n が100万のとき、1回あたり staged は49,149.7 µs、auto は0.5233 µsでした。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/count_threes.csv)

## 正負の刻み幅

v0.85 の `range(start, stop, step)` は Python の整数範囲と同様に、開始値を含み、終了値を含みません。step は0以外の符号付き32ビット整数リテラルで、省略すると1です。正の刻みで開始値が終了値以上の場合と、負の刻みで開始値が終了値以下の場合は空になり、合計は0です。

```axiom
fn squares(n: i32) -> int {
    range(n, 0, -3).filter(x => x % 2 == 0).map(x => x*x).sum()
}
```

n が10なら範囲は10、7、4、1です。偶数だけを二乗して合計すると116になります。開始値が変われば選ばれる偶数も変わります。

合計は厳密な整数演算なので、降順の範囲を昇順に並べ替えても結果は同じです。負の刻みでは `[stop+1, start+1)` のうち、元の開始値から刻み幅の整数倍だけ離れた値を選びます。余り条件で得た `x = m*k + r` と両立する k がなければ、その項の合計は0です。両立する場合の k の刻み幅は `h = abs(step) // gcd(m, abs(step))` です。

多項式 P の和には、`Q(k+h) - Q(k) = d*P(k)` を満たす整数係数の多項式 Q と正の整数 d を使います。コンパイル時に係数ごとに等式を確認し、最初の k と最後の k の1刻み先で Q を評価します。auto と discover ではこの式を使い、staged では元の順序で走査します。

### 実測結果

Windows、CPython 3.12.16 で `python axiom.py bench examples/stepped_sum.ax` と `python axiom.py bench examples/countdown.ax` を実行しました。単位は1回あたりのマイクロ秒で、5回の中央値です。コンパイルと入出力は含みません。

| 範囲 | 入力 n | 要素数 | staged | auto |
|---|---:|---:|---:|---:|
| [1から5刻み](../benchmarks/results/stepped_sum.csv) | 10 | 2 | 0.2125 | 0.2581 |
| 1から5刻み | 1,000,000 | 200,000 | 6,702.0 | 0.4082 |
| [nから1まで降順](../benchmarks/results/countdown.csv) | 10 | 10 | 0.3487 | 0.2416 |
| nから1まで降順 | 1,000,000 | 1,000,000 | 33,920.3 | 0.3398 |

5刻みで2要素だけを足す場合は、端点と件数を計算するより逐次処理のほうが短時間でした。

## 除外条件のある合計

v0.84 では `range` の後、最初の `map` または `sum` より前に `filter(x => x % m != r)` と `filter(x => x != c)` を書けます。m と r には `0 <= r < m` を満たす整数リテラル、c には負数も含め、いずれも符号付き32ビットに収まる整数を指定します。大小比較や余りの一致条件も組み合わせられます。

```axiom
fn squares(n: i32) -> int {
    range(1, n + 1).filter(x => x % 2 != 0).filter(x => x % 3 != 0).map(x => x*x).sum()
}
```

この例では、1から n までの二乗和から、2の倍数と3の倍数の二乗和を引きます。6の倍数は2回引いたので、その二乗和を1回足し戻します。この方法を包除原理と呼びます。n が10なら残る値は1、5、7で、答えは75です。

auto と discover は各条件の適用後に同じ等差数列の係数をまとめ、空の項と係数0の項を取り除きます。生成コードの肥大化を抑えるため、途中で1つの範囲が64項を超えるとコンパイルを止めます。必要な場合は `--mode staged` を指定してください。元の範囲を全件走査するので、まず小さい入力で試してください。

[3の倍数を除く例](../examples/exclude_threes.ax) で n を10億にすると、合計は `333333333666666667` です。Windows、CPython 3.12.16 で `python axiom.py bench examples/exclude_threes.ax` を実行したところ、n が100万のとき、1回あたり staged は58,096.4 µs、auto は0.7379 µsでした。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/exclude_threes.csv)

## 複数の余り条件をまとめる

v0.83 では `range` の後、最初の `map` または `sum` の前に複数の余り条件と大小比較を任意の順で書けます。各条件は元の整数 x に対して判定します。

| 条件 | 合計の対象 |
|---|---|
| `x % 2 == 0` かつ `x % 3 == 0` | 6の倍数 |
| `x % 4 == 1` かつ `x % 6 == 3` | 12で割って9余る整数（−3、9、21など） |
| `x % 4 == 1` かつ `x % 6 == 2` | 奇数と偶数を同時に要求するため空集合 |

条件を満たす値を `x = m*k + r` と表します。次の条件が `x % d == a` なら、`a - r` が m と d の最大公約数で割り切れない場合、合計は常に0です。割り切れる場合は、両方を満たす値を m と d の最小公倍数を刻みとする等差数列にまとめます。入力と端点の取り得る範囲に候補が高々1つなら、その候補を含む区間に絞り、以後は刻みを大きくしません。

auto と discover はこの変換を使います。staged は各条件を順に判定するため、結果を照合できます。[6の倍数の合計](../examples/multiples_of_six.ax) は `h = max(0, n // 6)` とすると `3*h*(h+1)` です。

Windows、CPython 3.12.16 で `python axiom.py bench examples/multiples_of_six.ax` を実行しました。n が100万のとき、1回あたり staged は61,517.4 µs、auto は0.4601 µsでした。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/multiples_of_six.csv)

## 比較で上下限を絞り込む

v0.82 の Python 版では、`range` と最初の `map` の間で、変数と符号付き32ビット整数リテラルを比較する `filter` を複数回使えます。`map` を省いてそのまま `sum()` も使えます。

| 条件 | 対象となる区間（上端を含まない） |
|---|---|
| `x > c` | `[max(lo, c+1), hi)` |
| `x >= c` | `[max(lo, c), hi)` |
| `x < c` | `[lo, min(hi, c))` |
| `x <= c` | `[lo, min(hi, c+1))` |
| `x == c` | `[max(lo, c), min(hi, c+1))` |

区間が空なら合計は0です。端点の計算には多倍長整数を使います。`!=` は上記の除外条件として扱います。

```axiom
fn squares_above_100(n: i32) -> int {
    range(1, n + 1).filter(x => x % 2 == 0).filter(x => x > 100).map(x => x*x).sum()
}
```

余り条件は比較の前後どちらにも置けます。上の例では `x = 2*k` なので、`x > 100` は `k >= 51` になります。一般に `x = m*k + r` のとき、下端と上端をそれぞれ `ceil((端点 - r) / m)` に置き換えます。auto と discover は変換後の区間で和を直接計算し、staged は元の範囲で各条件を順番に判定します。

[101から n までの合計](../examples/above_100.ax) を Windows、CPython 3.12.16 で測定しました。`python axiom.py bench examples/above_100.ax` で n が100万のとき、1回あたり staged は41,457.6 µs、auto は0.4435 µsでした。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/above_100.csv)

## 余りで絞り込む

v0.81 では `range(lo, hi)` の直後に `.filter(x => x % m == r)` を1回書けます。m と r は整数リテラルで、`0 <= r < m <= 2147483647` が必要です。負の x でも余りは0以上です。例えば −5 を3で割った余りは1です。一般の式に対する剰余演算はまだ使えません。

```axiom
fn squares(n: i32) -> int {
    range(-5, n).filter(x => x % 3 == 1).map(x => x*x).sum()
}
```

条件を満たす整数は `x = m*k + r` と一意に表せます。次の両端を使うと、k は連続する整数になります。上端は含みません。

```python
start = (lo + m - 1 - r) // m
stop = (hi + m - 1 - r) // m
```

`start >= stop` なら合計は0です。それ以外では、各要素の式に `m*k + r` を代入し、[多項式の和](polynomials.md)を両端から計算します。上の例では `(3*k + 1)**2` を合計します。実験的な discover モードもこの変換を使います。staged モードは元の範囲を走査して各値の余りを判定します。

[偶数の合計](../examples/even_sum.ax) は `h = max(0, n // 2)` とすると `h*(h+1)` です。Windows、CPython 3.12.16 で `python axiom.py bench examples/even_sum.ax` を実行したところ、n が100万のとき、1回あたり staged は49,585.7 µs、auto は0.4495 µsでした。5回の計測の中央値で、コンパイルと入出力を含みません。[全4条件のCSV](../benchmarks/results/even_sum.csv)

## 何を省くか

`range(lo, hi)` は lo から始まり、hi を含まない。刻みは1。件数を `m = max(0, hi - lo)` とすると、空なら合計は0。空でなければ最初と最後から順に対を作ると各対の和は lo + hi − 1 になる。したがって全体の和は次の式で求まる。

```python
s = m * (lo + hi - 1) // 2
```

件数が奇数なら両端の和が偶数なので、必ず割り切れる。入力が i32 の最大値でも n + 1 は多倍長整数として計算する。

[examples/range_shared.ax](../examples/range_shared.ax) では同じ範囲を2倍した合計と3倍した合計を足す。各要素への処理を `a*x + b` の形で追跡すると、合計は `a*s + b*m` になる。同じ範囲に対する合計の加減算では係数をまとめられる。この例で生成される計算は以下の通り。

```python
def main(data):
    lo1 = 1
    hi1 = (data + 1)
    n1 = max(0, hi1 - lo1)
    s1 = n1 * (lo1 + hi1 - 1) // 2
    return (5 * s1)
```

## 適用条件

- 引数は i32 の1個。端点には整数定数、引数、引数の別名、またはその引数・別名に定数を足し引きした式を使える。定数は符号付き32ビットの範囲内。
- range から始め、必要に応じて filter と多項式の map をつなぎ、sum、count、min、max で集計するか、nth で1要素を取得する。let で同じ範囲を複数回参照できる。
- 範囲式では上記以外の filter、trace、実行時に決まる刻み幅、ネイティブ出力は未対応。途中の出力を省略してしまうような式は受け付けない。通常の配列の内容から連続性を推測する処理は行わない。
- auto は式で直接計算する。staged は比較用に各要素を順に計算する。大きな入力で staged を指定すると実行に時間がかかる。

## 検証と測定

負の始点、逆順、空の範囲、i32 の両端、異なる範囲の組み合わせ、ランダムに生成した80通りの map 列を検査した。10億件の例では生成コードと既知の合計を確認した。10億回の逐次実行は計測していない。

Python 3.12.16 で各方式の結果を照合した後、関数呼び出し1回あたりの時間を5組の中央値で比較した。起動、コンパイル、JSON入出力は含まない。直接計算は各組1万回の平均値で、短時間の差は環境に依存する。

| 100万件 | 要素ごとに計算 | 式で直接計算 |
| --- | ---: | ---: |
| [1からnまでの合計](../benchmarks/results/triangular_results.csv) | 35.08 ms | 0.240 µs |
| [2倍した合計と3倍した合計の和](../benchmarks/results/range_shared_results.csv) | 87.49 ms | 0.229 µs |

範囲の長さに比例していた反復が消える。固定の式で演算の回数は一定だが、多倍長整数の演算コストは値の桁数にも依存する。
