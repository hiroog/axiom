# v0.33　Axiom で書いた6部品を再生成する

```sh
python bootstrap.py --check
python axiom.py check search_budget.ax --ir
echo '[1,0,1,0]' | python axiom.py run search_budget.ax
```

最初のコマンドは生成ファイルを書き換えずに検証します。最後の例は成功2回と失敗2回なので、探索の上限は 7 + 1 + 7 + 1 = 16 組です。

| Axiom ソース | 生成物 | 通常のコンパイルで使う処理 |
| --- | --- | --- |
| [lexer.ax](../lexer.ax) | [_lexer.py](../_lexer.py) | 数字・識別子の先頭・空白・引用符などを分類する |
| [symbols.ax](../symbols.ax) | [_symbols.py](../_symbols.py) | 単一記号を分類し、算術演算の優先順位を決める |
| [endpoint.ax](../endpoint.ax) | [_endpoint.py](../_endpoint.py) | [演算後の下限と上限](endpoint.md)を求める |
| [interval_fit.ax](../interval_fit.ax) | [_interval_fit.py](../_interval_fit.py) | [値域が許容範囲に収まるか](interval_fit.md)を判定する |
| [count_policy.ax](../count_policy.ax) | [_count_policy.py](../_count_policy.py) | [件数に変換できるかを判断する](count_policy.md) |
| [search_budget.ax](../search_budget.ax) | [_search_budget.py](../_search_budget.py) | 学習履歴から式の組み合わせを試す上限を決める |

## 自分の規則を使う例

[記号の規則](../symbols.ax) は + と − に1、* に2を割り当てます。大きい値ほど先に結合し、同じ優先順位では左から計算します。−1 はその他の演算子、−2 は区切り、0 は該当しない文字です。通常の式、配列と範囲の map が同じ優先順位表を参照します。表は ASCII 128文字について一度だけ計算します。2文字の演算子は従来どおり優先してまとめます。

[探索方針](../search_budget.ax) の `1 + hit * 6` は `1 + (hit * 6)` と解釈されます。Axiom の集計最適化により、生成した関数の本体は `return sum(data) * 6 + len(data)` になります。履歴を1件ずつ加工してから合計する必要はありません。

通常の解析では、記号規則自身が使う if と else if の内部も、位置情報付きのトークン列から直接読みます。例として未定義の名前があれば行と桁を示します。初回生成では従来の条件式パーサーを使うため、両方式を比較できます。

## 再生成と検証

1. Python で書いた初回用の文字・記号表と解析器で、既存の生成ファイルを読み込まずに6部品を生成します。
2. 一時ディレクトリに生成物を置き、別の Python プロセスで新しい2つの分類器を読み込みます。ASCII 全128文字を初回用の規則と照合します。端点の計算1,960ケース、区間の全75通りの大小関係、件数判定全256通りを初回用規則と照合します。
3. この表、端点計算、区間判定、件数判定と通常の解析器で同じ6ソースを再度コンパイルします。生成物が1バイトでも違えば、リポジトリのファイルを更新する前に停止します。
4. `--check` はさらにリポジトリの生成物と比較します。生成物を更新するときは `python bootstrap.py` を実行してから再検証してください。

`python -m unittest test_bootstrap test_interval_fit test_endpoint test_lexer test_budget test_count_policy` で、生成物がない状態からの復元、古いファイルの検出、規則の不一致、式の評価、全31通りの履歴を確認できます。文法を変更する場合は初回用の規則と Axiom 側の定義を両方更新します。

これは6部品の再生成が安定することの確認です。ソースの走査、構文木の構築、型検査、最適化、コード生成などには引き続き Python が必要です。文法を自動で変更する機能はありません。
