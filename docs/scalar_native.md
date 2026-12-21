# v0.36 スカラー整数のネイティブ実行

Linux で long が64ビットの環境を対象にしています。C11 コンパイラと GMP の開発用ヘッダーおよびライブラリが必要です。Debian 系のパッケージ名は libgmp-dev です。配列の集約処理には従来どおり GMP は不要です。

```sh
python axiom.py check value_ranges.ax --ir
python axiom.py build value_ranges.ax --target native -o score
echo '[98,99]' | ./score
printf '[98,99]\n[99,100]\n' | ./score --stream
```

1回目は197、ストリームでは197と0が出ます。引数が1つなら JSON 整数、複数なら宣言順の整数配列を渡します。入力が i32 の場合は範囲を検査します。C を直接確認するには以下を実行します。

```sh
python axiom.py build value_ranges.ax --target c > score.c
cc -std=c11 -O3 score.c -lgmp -o score_c
```

## 表現の選び方

[値域解析](conditions.md#値域の伝播)で得た各値の両端を、[Axiom 製の区間判定](../interval_fit.ax)で32ビット、64ビットの順に調べます。両端が収まる最小の型を使い、証明できない値には GMP の mpz_t を使います。

- [value_ranges.ax](../value_ranges.ax) の入力は任意精度です。条件を通った値を取り出す時点で x は0〜98に収まります。以降の乗算と加算は int32_t で実行できます。
- i32 の二乗は演算前に両辺を int64_t に広げます。演算の幅は両オペランドと結果のうち最も広い型です。
- 任意精度の値に0を掛ける場合、結果は0とわかっても入力を切り詰めません。GMP で計算してから結果を取り出します。分岐では選んだ枝だけを実行します。

対象は auto のスカラー入力（int 引数1個以上、または i32 引数1個）で、整数定数、let、展開済みの関数、比較、if、加減乗算に対応します。range 集約、学習、並列化はこの経路では扱いません。Python 版の多項式簡約はこの経路には適用しません。GMP での入出力や型変換にも費用がかかるため、実行時間の改善は個別に測定する必要があります。

`python -m unittest test_scalar_native` で境界値や不正入力を確認できます。cc または GMP がない環境では実行ファイルを使うテストをスキップします。
