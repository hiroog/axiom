# 関数に分けても、配列は一度だけ読む

[examples/functions.ax](../examples/functions.ax) では、正の数の合計と、正の数を2倍した合計を足します。

```axiom
fn positives(xs: [i32]) -> [i32] {
    xs.filter(x => x > 0)
}

fn total(xs: [i32]) -> int {
    positives(xs).sum()
}

fn doubled(xs: [i32]) -> int {
    positives(xs).map(x => x * 2).sum()
}

fn main(data: [i32]) -> int {
    total(data) + doubled(data)
}
```

```sh
echo '[-2,3,4]' | python axiom.py run examples/functions.ax
python axiom.py check examples/functions.ax --ir
python axiom.py build examples/functions.ax
```

答えは 7 + 14 = 21 です。中間表現では `filter` が1つだけになり、2つの合計が同じ値を参照します。Python の auto が出力する計算部分は次のとおりです。

```python
def main(data):
    v2 = 0
    for x in data:
        if not (x > 0): continue
        v2 += x
    v4 = v2 * 2
    v5 = v2 + v4
    return v5
```

各要素で比較と加算を最大1回ずつ行い、最後に合計を2倍します。[単一関数で書いた例](../examples/shared.ax) と生成コードが一致します。この変換は、Python 版で整数演算が厳密であることを利用しています。

## 書き方と制限

- 1ファイルに複数の関数を定義する場合は `main` から実行します。定義の順番は自由です。関数が1つなら従来どおり任意の名前を使えます。複数定義では `range` は予約名です。
- v0.32 からは全ての引数が int なら[複数の引数](endpoint.md)を指定できます。それ以外の型は1引数です。変数や別の呼び出しを渡せます。例えば `square(total(xs))` と書けます。v0.21 以降は[計算式やパイプラインの結果](expressions.md)も直接渡せます。呼び出し結果にも `.sum()` などを続けられます。
- v0.22 の入口には `[i32]`、`i32`、`str`、[任意精度の int](integers.md) を指定できます。補助関数の引数には `[i32]`、`i32`、`[int]`、`int` が使えます。型は完全一致が必要です。配列の `map` の結果は `[int]`、合計は `int` です。配列を扱う補助関数は途中の配列を返せます。入口の戻り値は従来どおり整数の計算結果か `sort().take(k)` の結果です。
- `i32` 引数の関数は従来の範囲計算用です。`range` で作る配列は関数内で合計し、整数の結果を渡してください。
- 関数ごとに名前を解決し、呼び出し先の中間表現を呼び出し位置に展開します。同じ入力に対する同じ純粋な演算を共有します。`trace()` は共有せず、結果が未使用でも実行順を守ります。`!io` の関数を呼ぶ側にも `!io` が必要です。
- 未使用の関数も検査します。直接再帰と相互再帰には未対応です。解析中の関数の深さは64、複数関数の呼び出しと中間表現の追加処理は合計65,536回までです。
- C とネイティブの対象は、展開後に従来対応していた形式へ簡約できるものに限ります。上の複数集計の例は Python 版で実行します。

## コンパイラ自身での使用

[探索上限の計算](../bootstrap/search_budget.ax) を、成功に点を付ける award と、各回の点を調整して合計する main に分けました。`python bootstrap.py --check` で、分割前から使っている生成ファイルと再生成結果が一致することを確認できます。`python -m unittest tests.test_functions tests.test_budget` では関数展開と探索上限の両方を検査します。
