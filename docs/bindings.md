# v0.9　変数と中間表現

## 名前をつけてもループは一つ

[examples/bindings.ax](../examples/bindings.ax) は正の値を2倍して集計する。[examples/positive.ax](../examples/positive.ax) と同じ計算で、PythonとCのどちらでも変数を挟んだ版と直接つないだ版の生成コードが一致する。

```sh
python axiom.py check examples/bindings.ax --ir
python axiom.py build examples/bindings.ax --target native --parallel --mode learn -o bindings-demo
echo '[-1,2,3]' | ./bindings-demo
```

実行結果は10。ネイティブ学習版のビルドにはOpenMP対応のccが必要。check の出力冒頭では最適化前の各値に番号が付く。

```text
%0 = input() : [i32]  # data
%1 = filter(%0, x > 0) : [i32]  # positive
%2 = map(%1, x * 2) : [int]  # doubled
%3 = sum(%2) : int  # result
return %3
```

各値が参照する番号をたどって必要な計算を決める。使われない純粋な演算は検査後に除去し、表示には [dead] を付ける。trace は結果が未使用でも残し、実行順を維持する。変数名は生成コードへ埋め込まない。

## 構文

- 関数1個、入力は1個の [i32]。関数の中で `let 名前 = 式` を改行またはセミコロンで区切り、最後に返す式を書く。最後の式にはセミコロンを付けない。
- 値は不変。定義済みの値の別名を作れる。同名の再定義、引数の上書き、未定義の名前、定義前の参照はエラーになる。
- 既存の filter、map、trace、sum を使える。sort().take(k) は元の入力かその別名に対して使う。最後に返せるのは整数または sort().take(k) の結果。
- 整数の計算結果を名前で参照し、1文につき1回の加算、減算、乗算ができる。右辺のオペランドは定義済みの整数名。複雑な式は let で分ける。
- 分岐のある計算や複数の合計を組み合わせる式はPython出力で扱う。ネイティブ版は最適化後に1本の集約に戻せる式に限る。

## 集計を共有する例

```axiom
fn shared(data: [i32]) {
    let positive = data.filter(x => x > 0)
    let original = positive.sum()
    let doubled = positive.map(x => x * 2).sum()
    original + doubled
}
```

[examples/shared.ax](../examples/shared.ax) に `[-1,2,3]` を渡すと結果は15。正の要素の合計5を一度求め、ループの外で2倍して10を得る。整数計算が厳密なPython版で、同じ配列の合計が必要であり、定数倍の直後に集計する場合に適用する。別の処理で2倍後の各要素も使う場合、その処理に必要な乗算は残す。

複数の集計に異なる条件がある場合は、それぞれの条件に合う要素だけを加算する。共通のフィルタを通らなかった要素はまとめて飛ばせる。片方だけに必要な条件はもう片方に影響しない。trace や sort/take が残る分岐は段階別に実行する。

## 測定

`python axiom.py bench examples/shared.ax` をPython 3.12.16で実行した。[全9条件](../benchmarks/results/shared_results.csv) は [v0.3と同じ計測方法](fusion.md) で、入力準備や入出力を除いた10回の中央値。追加メモリは tracemalloc による別計測。

| 65,536件 | 段階別 | 融合・集計再利用 | 追加メモリ（段階別 → 最適化後） |
| --- | ---: | ---: | ---: |
| 正負混合 | 3.05 ms | 1.62 ms | 1,603,108 → 120 B |
| 正のみ | 4.48 ms | 1.75 ms | 3,222,116 → 120 B |
| 負のみ | 0.63 ms | 0.64 ms | 48 → 48 B |

全件を除外する場合は両方式とも中間リストがほぼ空で、今回の計測では短縮しなかった。
