# Axiom 1.0 の導入とビルド

## ZIP から始める

1. [v1.0 の配布ページ](https://github.com/hiro512/axiom/releases/tag/v1.0) で `axiom-1.0.zip` を取得します。非公開リポジトリの閲覧権限が必要です。
2. ZIP を丸ごと展開します。`axiom-1.0` フォルダの中にある `axiom.py`、`src`、`c_templates` などは同じ配置で使います。
3. Python 3.10 以降で以下を実行します。Python 版に追加のパッケージは不要です。

### Windows PowerShell

ZIP を保存したフォルダで実行します。`py` がない場合は Python 3 を指す `python` を使います。

```powershell
Get-FileHash -Algorithm SHA256 .\axiom-1.0.zip
Expand-Archive -LiteralPath .\axiom-1.0.zip -DestinationPath .
Set-Location .\axiom-1.0
py -3 axiom.py --version
'[-2,0,3,4]' | py -3 axiom.py run examples/positive.ax
```

### Linux・macOS

```sh
python3 -m zipfile -e axiom-1.0.zip .
cd axiom-1.0
python3 axiom.py --version
echo '[-2,0,3,4]' | python3 axiom.py run examples/positive.ax
```

どちらも `Axiom 1.0` と `14` が出力されます。配布ファイルの SHA-256 は同梱のリリース資産 `SHA256SUMS.txt` と照合できます。以下では Python 3 を `python` と表記します。

## Git から取得する場合

GitHub へのアクセスを設定した環境で、v1.0 のソースを別フォルダに取得できます。過去の版と比較するベンチマークには Git 履歴が必要です。

```sh
git clone --branch v1.0 https://github.com/hiro512/axiom.git axiom-1.0
cd axiom-1.0
python axiom.py --version
```

## 実行と配布

```sh
python axiom.py check examples/shared_stats.ax --input 37
echo 10 | python axiom.py run examples/branched_stats.ax
python axiom.py build examples/positive.ax > positive.py
echo "[-2,0,3,4]" | python positive.py
```

2番目のコマンドの結果は `41`、最後は `14` です。生成した `positive.py` は Python だけで実行できます。Windows PowerShell 5.1 でファイルに保存する場合は、既定の UTF-16 出力を避けるため、次を使います。

```powershell
py -3 axiom.py build examples/positive.ax | Set-Content -Encoding utf8 positive.py
```

複数の入力を処理するには `run` または生成ファイルの起動時に `--stream` を指定し、1行ずつ JSON を渡します。

## ネイティブ版を使う場合

Ubuntu 24.04 で GCC を使う例です。対応範囲は [言語仕様](language.md) を参照してください。出力先には未使用のファイル名を指定します。

```sh
sudo apt-get update
sudo apt-get install build-essential libgmp-dev python3-dev
python3 axiom.py build examples/positive.ax --target c > positive.c
python3 axiom.py build examples/positive.ax --target native -o positive
echo '[-2,0,3,4]' | ./positive
```

実行ファイルの結果は `14` です。任意精度のスカラー整数には GMP、並列処理には OpenMP、CPython 拡張のテストには開発用ヘッダーを使います。生成したバイナリの実行には互換性のある OS、CPU、共有ライブラリが必要です。

## 動作を検証する

```sh
python -m unittest
python bootstrap.py --check
python benchmarks/check_examples.py
```

ネイティブ用のツールがない環境では関連テストがスキップされます。サンプルの検証は一時フォルダに Python ファイルを生成し、単独実行と参照実装の出力を比較します。
