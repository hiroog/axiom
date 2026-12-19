# Axiom 0.2 ｜ 実行時間から学ぶコンパイラ

Python 3.10 以降の標準ライブラリだけで動きます。リポジトリのルートで実行します。環境に応じて python を python3 または py に読み替えてください。

[設計構想](docs/Axiom.md) ・ [サンプル](smallest.ax) ・ [実測結果](results.csv)

## 試す

```sh
echo "[12,3,1,-5,8,7,0,4,3,6,2,11]" | python axiom.py run smallest.ax
```

期待値は `[-5, 0, 1, 2, 3, 3, 4, 6, 7, 8]` です。smallest.ax の take(10) を take(3) に変更すると先頭3件だけ返ります。

```sh
python axiom.py build smallest.ax > my_program.py
echo "[4,2,2,1]" | python my_program.py
python axiom.py bench smallest.ax
python -m unittest -v
```

## 仕様と実装

対応するのは次の形の関数1個です。名前と引数名、件数は変更できます。件数は0以上2147483647以下の整数リテラルに限定します。

```axiom
fn smallest(data: [i32]) -> [i32] {
    data.sort().take(10)
}
```

入力は符号付き32ビット整数のJSON配列です。重複を保ち、指定件数に満たなければ全要素を昇順で返します。コンパイラは構文全体を照合し、件数を定数に埋め込んだPythonコードを生成します。compiled.py は learn で生成した例です。

run と build で以下のオプションを使えます。

- `--mode sort` は全件を sorted で昇順に並べて切り出します。
- `--mode heap` は heapq.nsmallest を使います。件数によってPython内部で最小値取得やソートも使います。
- `--mode auto` が既定です。要求件数が0なら空配列を返します。入力が1024件以上かつ要求件数の16倍を超えたとき、先頭16件が昇順でも降順でもなければヒープ方式を選びます。それ以外は全件ソートです。1024は `--threshold 512` などで変更できます。
- `--mode learn` は実測で方式を選びます。初回の選択には auto と同じ条件を使います。

## オンライン学習を試す

```sh
printf '[4,1,9,2,3,5,6,7,8,10,11]\n[4,1,9,2,3,5,6,7,8,10,12]\n' | python axiom.py run smallest.ax --mode learn --stream
python axiom.py build smallest.ax --mode learn > my_program.py
python bench_online.py
```

`--stream` では1行につき1配列を読み、結果を1行ずつ返します。生成したプログラムにも `--stream` を渡せます。入力に誤りがあるとその行で停止します。学習履歴は同じ関数を繰り返し呼ぶ間だけ有効です。通常の単発実行では引き継ぎません。

学習の様子をPythonから確認する例です。実行環境によって選択は変わります。

```python
from axiom import compile_fn
import random

fn = compile_fn(10, 'learn')
xs = list(range(8192))
random.Random(42).shuffle(xs)
xs[:16] = sorted(xs[:16])
for i in range(40):
    result = fn(xs)
    print(i + 1, fn.last, result)
```

[学習の仕組みと比較実験](docs/online.md) ・ [計測結果](online_results.csv)

## 固定ルールの計測と限界

results.csv は Python 3.12.16 での参考値です。bench は固定シードの乱数列と、それを昇順・降順にした列で3方式の一致を確認し、順番を交代して9回測定します。単位は1回あたりのマイクロ秒の中央値です。入力生成、JSON処理、型検査、コンパイルは除外します。auto の選択時間は含みます。実行環境や測定の揺れにより結果は変わります。

先頭だけが整列していると選択を誤る場合があります。正しい結果を保ったまま速度がどう変わるかを試すための仮ルールです。形式検証は未実装です。
