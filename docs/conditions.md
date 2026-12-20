# if と else で整数を選ぶ

[conditions.ax](../conditions.ax) は正の入力を二乗し、0以下なら0を返します。最適化を観察するため、内側に矛盾した判定を一つ入れました。

```axiom
fn positive_square(n: i32) -> int {
    if n > 0 {
        if n <= 0 { -1 } else { n * n }
    } else {
        0
    }
}
```

```sh
echo 4 | python axiom.py run conditions.ax
python axiom.py check conditions.ax --ir
python axiom.py build conditions.ax --mode staged
python axiom.py build conditions.ax --mode auto
```

答えは16です。`staged` では2つの条件をそのまま残します。`auto` では外側の条件が真なら n は1以上なので、内側の `n <= 0` を省けます。生成された Python の計算部分は次のとおりです。

```python
def main(data):
    v1 = ((data * data) if data > 0 else 0)
    return v1
```

## 配列の合計にも使う

```axiom
fn sign(xs: [i32]) -> int {
    let s = xs.sum()
    if s < 0 { -1 } else if s == 0 { 0 } else { 1 }
}
```

整数入力の i32 は −2,147,483,648 から 2,147,483,647 までです。合計 s の型は int で、その範囲を超えることがあります。例えば入力が [2147483647, 1] のとき、`s > 2147483647` は真になります。コンパイラはこの違いを保ちます。

## v0.17 の仕様

- Python 版で、関数の戻り値や let の右辺に使えます。条件には整数変数と i32 定数の比較、または [整数変数どうしの比較](interval_fit.md) を使えます。`<`、`<=`、`>`、`>=`、`==`、`!=` に対応します。最後の else が必要です。
- 各分岐には整数の変数、i32 定数、二項演算1つ（+、−、*）、または別の条件式を書けます。結果は int で、実行時に選ばれた枝の式だけを評価します。入れ子は最大48段です。
- 枝の中での関数呼び出し、配列処理、let、trace は未対応です。先に let で計算した値は利用できます。先行する trace は判定が省かれても実行されます。到達しない枝も名前と型を検査します。
- auto は同じ値について、通過した条件から下限・上限・除外された整数を記録します。必ず真か偽になる条件と、両側で同じ式を返す条件を消します。別の変数についての条件は混ぜません。
- discover は i32 入力への比較を境界として区間を分け、元の条件に従って各区間の式を検証します。隣接する区間の検証済み係数が等しければ、生成時に境界を省きます。例えば `if n < 0 { n + n } else { 2 * n }` は全域で 2n です。変数どうしの比較や、合計などの計算結果が条件の場合は通常の auto に戻ります。

`python -m unittest test_conditions` で、6種類の比較の組み合わせ、i32 の両端、合計値、関数展開、表示順序、到達しない枝のエラーを検査できます。
