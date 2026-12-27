# 関数の見出しをトークンから読む

```sh
echo 'fn double(x: i32)' | python axiom.py signatures -
python axiom.py signatures examples/functions.ax
```

最初の例では、[字句解析](lexer.md)で得た7個のトークンをまとめて、1つの関数として出力します。標準入力を使うときはファイル名に `-` を指定します。

```json
[{
  "name": "double",
  "argument": "x",
  "input": "i32",
  "result": null,
  "io": false,
  "line": 1,
  "column": 1,
  "body_start": null,
  "body_end": null
}]
```

| 項目 | 意味 |
| --- | --- |
| name / argument | 関数名と最初の引数名 |
| extra | 複数の int 引数があるときだけ、2個目以降の名前を順に格納した配列 |
| input / result | 引数の型と宣言された戻り値の型。戻り値が省略されていれば null |
| io | 見出しに `!io` があれば true |
| line / column | fn の位置。行と列は1始まり |
| body_start / body_end | 開き括弧の後の空白を飛ばした位置と閉じ括弧の位置。0始まりの Unicode コードポイント数。見出し単独では両方 null |

2番目の例は [examples/functions.ax](../examples/functions.ax) の positives、total、doubled、main を定義順に返します。元の文字列を改行変換せずに読み、Python で `source[body_start:body_end]` とすると、コンパイラが式の解析に使う範囲を取得できます。

## エラーの読み方

```sh
echo 'fn double(x i32)' | python axiom.py signatures -
```

`1:13: expected ':', got 'i32'` は、1行13列の i32 の前にコロンが必要という意味です。同名の関数がある場合は、重複した宣言と最初の宣言の位置を表示します。

`signatures` は単独の見出し1つ、または本体付きの関数を1つ以上受け付けます。全ての引数が int なら[複数の引数](endpoint.md)を指定できます。本体の字句エラーと波括弧の対応も調べます。関数の中身や戻り値の型が正しいかを調べるには、完全なソースに対して `python axiom.py check examples/functions.ax` を実行します。

## コンパイラ内での利用

通常の check、run、build も [signatures.py](../src/signatures.py) を通ります。字句解析器は見出しと本体の外側の波括弧を渡し、本体の中では入れ子、改行、文字定数、未知の文字を検査します。v0.21 では通常のコンパイル時に[変数と式](expressions.md)のトークンも保持します。生成済みの文字分類器がなくても再ビルドできるよう、再生成用には従来の正規表現を残しました。

```sh
python -m unittest tests.test_signatures tests.test_lexer
python bootstrap.py --check
```

v0.20 の19本にある計24関数について、見出しの情報、本体の範囲、中間表現、auto の生成コードが再生成用の解析器と一致しました。v0.19 と比較しても、生成した Python は先頭行のバージョン表記を除いて一致しました。

Python 3.12.16 で読み込み済みの19本をまとめて解析した一例では、v0.19 は1.22 ms、v0.20 は1.16 ms でした。各100回の平均を7組測った中央値です。差が小さく、読み込みや起動を含まないため、一般的な速度向上までは判断できません。
