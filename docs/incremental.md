# 関数単位の差分コンパイル

v0.46 では Python 版 auto のソースを同じプロセスで繰り返しコンパイルできます。通常の build は引き続き単発で動作します。

## Python から使う

```python
from pathlib import Path
from incremental import Session

session = Session()
src = Path('functions.ax').read_text(encoding='utf-8')
first = session.compile(src)
second = session.compile(src.replace('* 2', '* 3'))
print(second.rebuilt)  # ('doubled', 'main')
print(second.reused)   # ('positives', 'total')
print(second.emitted)  # True
```

[functions.ax](../functions.ax) では total と doubled が共通の positives を呼びます。doubled だけの編集なら上の2関数を再解析します。positives を変更すると total、doubled、それらを呼ぶ main にも影響するため全4関数を再解析します。

## 標準入力から使う

`python incremental.py` に、1行につき1つの JSON オブジェクトを渡します。source には編集後のソース全文を入れ、ソース内の改行は JSON の `\n` として表します。

```json
{"source":"fn f(n:int){n+1} fn main(n:int){f(n)}","code":false}
{"source":"fn f(n:int){n+1} fn main(n:int){f(n)+2}","code":false}
```

2行目の結果は次のようになります。

```json
{"ok":true,"rebuilt":["main"],"reused":["f"],"removed":[],"emitted":true}
```

既定では code に単独実行可能な Python ソースも返します。`"code":false` は送信だけを省きます。emitted は今回コード生成を行ったかを示します。未使用の関数だけが変わった場合、その関数も検査しますが、前回の出力を利用できます。removed は直前の成功時から削除された関数です。

エラー時は ok が false となり、error に理由を返します。以降の入力は最後に成功した版と比較します。セッションはメモリ上で直近の成功した1版だけを保持します。別のプロジェクトには新しい Session を使ってください。

## 再利用の範囲

- ソース全文が一致すれば解析とコード生成を省きます。変更があれば字句と宣言は全体を読み直します。
- 関数名、引数、型、効果宣言、本体の文字列、単一関数か複数関数かを比較します。改行の意味を守るため、本体内の空白の編集でも再解析することがあります。
- 変更や削除を呼び出し元へ再帰的に伝えます。文字分類の map から参照する関数も対象です。変更の影響を受けない関数は型検査済みの中間表現を再利用し、展開回数と呼び出しの深さの制限を維持します。
- 入口に影響する変更では最適化と Python コード生成をやり直します。現時点ではネイティブ版、ディスクへの永続化、ファイル監視には対応していません。

## 測定例

`python bench_incremental.py` は64個の補助関数と main を含むソースを用意し、2版を交互に31回コンパイルします。全体コンパイルと差分コンパイルの実行順も入れ替え、各回の出力を照合します。Linux、CPython 3.12.16 で、プロセス起動・初期ビルド・通信を除いた中央値です。

| 変更箇所 | 通常 ms | 差分 ms | 再解析 | 再利用 |
|---|---:|---:|---:|---:|
| 変更なし | 4.566 | 0.005 | 0 | 65 |
| 補助関数1個 | 4.274 | 3.085 | 2 | 63 |
| main のみ | 4.537 | 3.184 | 1 | 64 |
| 全関数 | 4.424 | 4.633 | 65 | 0 |

補助関数1個の変更では約28%の短縮でした。全関数を変更すると差分の判定が追加の費用になります。別途、乱数シード46で11関数を編集・並べ替えた5,000版を検査し、成功3,829版の生成コードと失敗1,171版の診断が通常版と一致しました。
