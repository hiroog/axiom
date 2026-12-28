# v0.98 自動選択の理由を確認する

Python 版の `check` は、整数範囲を使う `i32` 関数の `auto` モードで、計算方法を選ぶ根拠を表示できます。集計自体は実行しません。

| 確認したいこと | オプション |
| --- | --- |
| 入力に応じた切り替え条件 | `--explain` |
| 特定の入力で選ぶ処理 | `--input 37` |
| 表示中の `%5` などに対応する式 | `--ir --explain` または `--ir --input 37` |

`--input` は `--explain` を兼ねます。指定できる値は −2147483648 から2147483647までの整数です。実行結果や空の範囲でのエラーは `run`、処理時間は `bench` で確認してください。

## 37と38で選択が変わる理由

```sh
python axiom.py check examples/shared_stats.ax --explain
python axiom.py check examples/shared_stats.ax --input 37
python axiom.py check examples/shared_stats.ax --input 38
```

[shared_stats.ax](../examples/shared_stats.ax) は同じ範囲に対する5つの集計を1回の走査にまとめられます。数式による処理の推定コストは5800、1件を走査する推定コストは155です。整数除算で `5800 // 155 = 37` となるため、上限は37件です。コストは相対的な重みで、実行時間の単位はありません。上限は最大128件です。

この例では2件飛ばして50件取得するために、条件に合う値が52件必要です。37件の走査で必ずそろうとは言えないので、入力の長さによって処理を切り替えます。

| 入力 | 最後の表示 | 実行時の処理 |
| ---: | --- | --- |
| 37 | `Selected: fused loop` | 1本のループで5つの集計を更新 |
| 38 | `Selected: range formulas` | 数式と順位探索を使い、集計間で計算を共有 |

冒頭の `strategy` は大まかな処理の分類です。個別の入力での選択は `Selected` を見てください。入力値と走査件数が異なる場合もあります。例えば [stepped_sum.ax](../examples/stepped_sum.ax) の `range(1,n,5)` は入力21で4件なので、事前計算した合計を使います。降順でも元の刻み幅を考慮します。

## 大きい入力でもループを選ぶ理由

```sh
python axiom.py check examples/branched_stats.ax --ir --input 1000000
```

[branched_stats.ax](../examples/branched_stats.ax) の走査上限は43件です。先頭43件が存在する場合、コンパイラは各分岐について次の下限を保証できます。

| 分岐 | 飛ばす分を含む必要件数 | 条件を通る件数の下限 |
| --- | ---: | ---: |
| `%5` | 5 | 21 |
| `%7` | 6 | 23 |

どちらも必要件数に届くので、入力が100万でも `Selected: fused loop for every input` になります。43件は保証に使う上限で、実際にはこの例は11件で終了します。短い入力では末尾で止まります。

## 単独の合計での優先順位

[adaptive_map.ax](../examples/adaptive_map.ax) では次の順で判定します。

1. 元の範囲が2件以下なら、2件を飛ばすと必ず空なので `return zero` を選びます。
2. それ以外で32件以下なら `sequential scan` を選び、切り出した値に簡約後の式を適用します。
3. 33件以上では `range formulas` を選びます。

選択の表示にはコード生成と同じ走査コスト、切り出し条件、通過件数の下限を使います。コンパイラの見積もりを確認する機能なので、実測で最速の方法と一致しない場合があります。
