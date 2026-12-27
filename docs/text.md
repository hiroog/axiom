# Axiom でソースコードの文字を分類する

[分類器 examples/classify.ax](../examples/classify.ax) と、読み込むソースに同じファイルを指定できます。

```sh
python axiom.py run examples/classify.ax --text-file examples/classify.ax
python axiom.py run examples/classify.ax --text-file bootstrap/search_budget.ax
echo '"A9 あ!"' | python axiom.py run examples/classify.ax
```

出力の順序は **[その他, 数字, 英字, 空白]** です。リポジトリの LF 改行で次の結果になります。

| 入力 | その他 | 数字 | 英字 | 空白 | 計 |
| --- | ---: | ---: | ---: | ---: | ---: |
| examples/classify.ax | 79 | 15 | 133 | 136 | 363 |
| bootstrap/search_budget.ax | 37 | 6 | 81 | 33 | 157 |
| A9 あ! | 2 | 1 | 1 | 1 | 5 |

## 何を計算しているか

```axiom
fn main(source: str) -> [int] {
    source.chars().map(category).histogram(4)
}
```

1. `chars()` が文字列を Unicode コードポイントの列として扱います。例えば「A9」は 65 と 57 です。
2. `map(category)` が各値を Axiom の条件式で分類します。数字は 0〜9、英字は A〜Z と a〜z、空白は半角スペースとコード9〜13です。日本語・全角数字・絵文字はその他に含めます。この区分はサンプル側で変更できます。
3. `histogram(4)` が分類番号ごとの個数を返します。この末尾を削ると、各位置の分類番号をそのまま取得できます。「A9」の分類番号は [2, 1] です。

文字単位の分類ができるところまで進みました。例えば fn がキーワードか識別子の一部かを判定するには、連続する文字をまとめる次の工程が必要です。

## 使える範囲

- Python 版の入口で str を受け取れます。標準入力は JSON 文字列で、`--stream` は1行につき1つの JSON 文字列です。孤立したサロゲートは拒否します。
- `--text-file PATH` は UTF-8 ファイルを一度に読み込み、改行を保持します。CRLF は2文字です。生成した Python プログラムでも指定できます。`--stream` との併用はできません。
- 単一引用符の文字定数は条件式と文字列処理の filter に書けます。例えば `s.chars().filter(c => c >= '0').filter(c => c <= '9')` は数字のコードだけを残します。バックスラッシュによる表記は下記のとおりです。
- `map(category)` のように関数名を渡す場合、入力列は [i32]、関数は i32 の引数だけを参照する if 式を返す副作用のない分類器に限ります。文字列を受け取る関数では、整数列や合計も返せます。
- `histogram(k)` は文字列処理の末尾で使います。k は1〜65536、範囲外の値は数えません。0以上 k 未満の値をバケツ番号として使います。

```text
'\n'  '\r'  '\t'  '\v'  '\f'  '\0'  '\''  '\\'
```

## 最適化の確認

```sh
python axiom.py check examples/classify.ax --ir
python axiom.py build examples/classify.ax --mode staged
python axiom.py build examples/classify.ax --mode auto
python -m unittest tests.test_text
```

staged はコードポイントと分類番号の配列を作ります。auto は1つのループで読み取り、分類、集計を行います。Python 3.12.16 で 363,000 文字を処理した際、計算中に tracemalloc が記録した追加メモリのピークは staged が 5,853,680 バイト、auto が 240 バイトでした。入力文字列・コンパイル・ファイル読み込みは測定外です。プロセス全体のメモリ使用量はこれより大きくなります。

次のコードをリポジトリのルートで実行すると比較できます。

```python
from pathlib import Path
import tracemalloc
from axiom import compile_fn, parse

source = Path('examples/classify.ax').read_text(encoding='utf-8')
text = source * 1000
graph = parse(source)
for mode in ('staged', 'auto'):
    fn = compile_fn(graph, mode)
    tracemalloc.start()
    result = fn(text)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(mode, len(text), result, peak)
```
