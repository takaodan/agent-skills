# agent-skills

複数のコーディングエージェント（OpenAI Codex / Antigravity 等）で共通利用する汎用 Agent Skills リポジトリです。

常時読み込まれる `AGENTS.md` を最小限に保ちつつ、コンテキスト監査や日本語技術文書の校閲・推敲をオンデマンドで呼び出せる構成にしています。

## 収録スキルと使い分け

| スキル名 | 主な対象（読み手） | 解決する課題 | 主なアプローチ |
| --- | --- | --- | --- |
| [`context-audit`](skills/context-audit/SKILL.md) | AIエージェントが読む指示・仕様<br>（`AGENTS.md`、ルール、スキル等） | コンテキストコスト（注入トークン）の肥大化、実装の言い換え重複、口頭ルールの放置 | 棚卸し → 型・lint・テストへの移行 → 条件別（A/B/C）比較実験で不要な指示を削除 |
| [`doc-review`](skills/doc-review/SKILL.md) | 人間が読む日本語の技術文書<br>（`README.md`、手順書、仕様書、検証記録、PR文） | AI特有の直訳調や過剰装飾、要約時の条件脱落、手順書での作業順の逆転、固有パス混入・リンク切れ | 機械スキャン（`scan_docs.py`）＋ 原文の意味を保存した構造・作業順・文体の校閲と推敲 |

- **エージェント向けの指示ファイルが増えてきたとき**は `context-audit` で注入コストを計測し、自動検証できるルールは lint やテストへ移行します。
- **人間向けのドキュメントを執筆・更新したとき**は `doc-review` で事実整合性と日本語の読みやすさを整えます。

## 各スキルの概要

### 1. `context-audit`（エージェント指示のコンテキスト監査・最適化）

既定ではファイルを書き換えない読み取り専用の診断として動作します。リポジトリ内の全指示を「実装の言い換え」「機械的に強制可能」「判断が必要」の3種に分類し、バイト数・注入トークン数・明示的読み取り量を分けて計上します。

最適化まで依頼された場合は、強制可能なルールを先に lint やテストへ移したうえで、事前に評価基準を固定した3反復の比較実験によって根拠のある削減のみを反映します。

※ 本スキルの手順構成は [backnotprop/pstack の `no-prose`](https://github.com/backnotprop/pstack/tree/main/skills/no-prose)（MIT License）をベースに再構成しています。

### 2. `doc-review`（日本語技術文書の校閲・推敲）

AIエージェントに個別の指示を与えず日本語ドキュメントを書かせたり校正させたりしたときに起きやすい「直訳構文や過度に圧縮された複合語・過剰な太字装飾」「要約による例外条件の脱落」「手順の順序逆転」を防ぐスキルです。

- **原文の意味保存を最優先**: 推測による数値・主語・理由の補完を禁じ、不足情報を補う場合は実装コードや一次記録の出典確認を必須としています。
- **機械検査と文脈判断の分業**: [`scan_docs.py`](skills/doc-review/scripts/scan_docs.py)（Python 3.9以降・標準ライブラリのみ）が固有パス混入・リンク切れ・コメント文末違反・長文候補を行番号付きで抽出します。エージェントは情報構造と作業順の判断に集中します。
- **セクション役割別の文体基準**: [`japanese-style.md`](skills/doc-review/references/japanese-style.md) に基づき、概要（敬体／常体）、特徴・表セル（体言止め）、運用手順（作業順の番号付きリスト）、注意事項（明確な動詞の言い切り）、コードコメント（句点なしの体言止め）を使い分けます。
- **直訳語・圧縮複合語の文脈判断**: 語感だけで定着した専門用語を誤検出せず、不自然な直訳語や過度な圧縮で関係が曖昧になった表現を文脈に応じて推敲します（[設計記録と境界ケース](docs/doc-review-compound-terms.md)）。

## `doc-review` 適用効果の実例（Before / After）

実際のプロジェクト文書に `doc-review` を適用して抽出・整理した抜粋です。

### 実例1：1段落に詰め込まれた設定仕様の構造化（README）

文末の「〜ます。」が5文連続していた箇所です。語尾を変えるだけでなく、実装コードと照合してコマンド別の引数条件を1つも落とさずに一覧表へ整理します。

**Before**

> 対話・解説 CLI、ワーカー、`scripts/check_ollama.py`、通常の解説ベンチマークは、既定で `gemma4:e4b-it-qat` と 16,384 トークンを使用します。モデルは `--model`（対応するコマンドのみ）、`OLLAMA_MODEL`、既定値の順に優先します。長さは `OLLAMA_NUM_CTX`、接続先は `OLLAMA_URL` で変更できます。対話 CLI の `--base-url` と解説 CLI・ワーカーの `--ollama-url` は環境変数より優先されます。空白のみの環境変数には既定値を使います。

**After**

> 対話・解説 CLI、ワーカー、`scripts/check_ollama.py`、通常の解説ベンチマークの既定値と環境変数は次のとおりです。
>
> | 項目 | 既定値 | 環境変数 | CLI引数（優先） |
> | --- | --- | --- | --- |
> | モデル | `gemma4:e4b-it-qat` | `OLLAMA_MODEL` | `--model`（`check_ollama.py` を除く） |
> | コンテキスト長 | 16,384 トークン | `OLLAMA_NUM_CTX` | — |
> | 接続先 | `http://127.0.0.1:11434` | `OLLAMA_URL` | 対話 CLI は `--base-url`、解説 CLI・ワーカーは `--ollama-url` |
>
> CLI引数、環境変数、既定値の順に優先します。環境変数が空白のみの場合は既定値を使います。

### 実例2：作業順序の逆転の解消（運用手順書）

機械スキャンで「121文字の長文」として抽出された箇所です。文字数の削減ではなく、「設定変更前に必要な検証が再起動コマンドの後ろに書かれている」という手順上のリスクを解消します。

**Before**

> モデル変更時は対象環境の設定ファイルだけを編集し、開発は `./scripts/manage-worker.sh dev restart`、本番は `sudo ./scripts/manage-worker.sh prod restart` で反映。取得・スキャン・品質検証は設定変更前に実施する。異なるモデルを使うとロード切り替えやメモリ消費が増えるため、小容量GPUでは同じモデルを基本とする。

**After**

> モデル変更は次の順で実施する。
>
> 1. 変更先モデルの取得・スキャン・品質検証を実施
> 2. 対象環境の設定ファイルのみを編集
> 3. ワーカーを再起動して反映（開発: `./scripts/manage-worker.sh dev restart`、本番: `sudo ./scripts/manage-worker.sh prod restart`）
>
> 開発と本番で異なるモデルを指定するとロード切り替えやメモリ消費が増えるため、小容量GPUでは同一モデルの使用を基本とする。

### 実例3：過剰校正の抑止（直さなくてよい文章の維持）

機械スキャンのP2候補は確認のきっかけにとどめ、自然な文章を無理に体言止めや太字ラベル付き箇条書きへ書き換えない判断もルール化しています。

**抽出箇所（常体動詞終止の3文連続として機械抽出）**

> ログは `./scripts/manage-worker.sh dev logs` と `sudo ./scripts/manage-worker.sh prod logs` で分けて確認する。GPUは共有のため、ブラウザからの生成依頼は順番に行う。モデルも同じものを指定するとロード切り替えを減らせる。

**スキルの判定**

> 文末の修正は不要。運用上の注意事項として言い切りが明確で誤読の恐れもないため、無理に体言止めへ変更しない（手を入れる場合もログ確認とGPU共有の段落を分ける程度にとどめる）。

## セットアップ（マルチエージェント共通配置）

ファイルをコピーせず、`~/.agents/skills/` へシンボリックリンクを張ることで、複数プロジェクト・複数エージェントから単一の実体を共有できます。

```bash
# 取得（配置先は任意のディレクトリ）
git clone https://github.com/takaodan/agent-skills.git ~/projects/agent-skills

# 共通スキルディレクトリへシンボリックリンクを作成
mkdir -p ~/.agents/skills
ln -sfn ~/projects/agent-skills/skills/context-audit ~/.agents/skills/context-audit
ln -sfn ~/projects/agent-skills/skills/doc-review ~/.agents/skills/doc-review
```

- **OpenAI Codex**: `~/.agents/skills/` を標準で自動認識するため追加設定は不要です。
- **Antigravity**: `~/.gemini/config/skills.json` に以下を設定すると同じディレクトリを共有できます。

```json
{
  "entries": [
    {
      "path": "~/.agents/skills"
    }
  ]
}
```

非公開の `dotfiles` リポジトリと併用する場合は、`dotfiles` 側にスキル本体を重複保持せず、セットアップスクリプトから上記リンクを作成する構成にすると二重管理を防げます。

## 開発フローと検証

スキルやスタイルガイドを更新する際は作業ブランチを作成し、コミット・PR作成前に以下の検証を実行します（外部パッケージ不要、Python 3.9以降対応）。

```bash
# 単体テストの実行
python3 -m unittest discover -s tests -v

# リポジトリ内Markdownの固有パス混入・リンク切れ・コメント文末検査
python3 skills/doc-review/scripts/scan_docs.py . --fail-on P0,P1
```

GitHub Actions（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）でも同じ検査を自動実行し、ローカル固有パスやリンク切れが混入した変更のマージを防止します。

## ライセンス

[MIT License](LICENSE)
