# v0.31　件数への変換を Axiom で判断する

```sh
python axiom.py check examples/inverse.ax --ir
python axiom.py build bootstrap/count_policy.ax
python bootstrap.py --check
```

[examples/inverse.ax](../examples/inverse.ax) では、元の入力が0のときだけ条件を通り、合計に加える値は1です。診断には次の2行が含まれます。

```text
bootstrap/count_policy.ax: count_value [single_input, filtered]
constant contribution: count(x == 0)
```

[規則のソース](../bootstrap/count_policy.ax) は、入力値を直接読みません。コンパイル時に [逆算](pushdown.md) と [値域解析](bounds.md) が得た事実を受け取り、変換方法を選びます。実際のデータに対する処理は各バックエンドが生成します。

## 事実と判断

事実を重複のない整数タグの配列で渡します。タグは [bounds.py](../src/bounds.py) の Fact に対応します。たとえば上の例の規則だけを動かすには `echo '[7,8]' | python axiom.py run bootstrap/count_policy.ax` を使います。結果の3は特定値の個数を使う指示です。

| タグ | 診断名 | 意味 |
| --- | --- | --- |
| 1 | may_overflow | 途中で64ビットを超える可能性が残る |
| 2 | too_wide | 各項の絶対値の上限が 2⁶³ − 1 を超える |
| 3 | no_steps | 入力から合計までの段階がない |
| 4 | zero | 寄与が0、または条件を通る要素がない |
| 5 | varies | 各項が複数の値を取り得る |
| 6 | late_filter | 入力側に移していない比較が演算後にある |
| 7 | single_input | 条件を通る入力が1種類に絞られた |
| 8 | filtered | 入力に対して判定すべき条件が残る |

| 返り値 | 選ぶ処理 |
| --- | --- |
| 0 keep | 件数への変換を見送り、後続の最適化や通常の実行に任せる |
| 1 return_zero | 直接0を返す |
| 2 use_length | 配列長 × 1件の寄与 |
| 3 count_value | 特定の値の個数 × 1件の寄与 |
| 4 count_matches | 条件を満たす個数 × 1件の寄与 |

途中で桁あふれの可能性があれば、最後に0を掛ける場合もこの規則では変換を見送ります。値域の証明と変換の優先順位は分かれています。対象は Python の auto・fused と C の単一集約です。複数区間の式をまとめる処理や、staged・trace の実行は別経路です。

## コンパイラが自分の規則を最適化する

8つの事実を調べるため、規則には filter と sum が8組あります。Axiom のループ融合により、[生成された判定関数](../src/_count_policy.py) は事実の配列を1回走査します。変換の判断はコンパイル時に実行されます。生成プログラムの入力1件ごとにこの規則を呼ぶ必要はありません。

初回生成は Python の参照規則を使い、次の生成は新しい Axiom 版の規則を使います。8つの事実の有無は全256通りです。通常は現れない組み合わせも含め、全てが参照規則と一致してから4部品を再生成・比較します。規則を意図的に変更する場合は参照規則とテストも合わせて見直してください。
