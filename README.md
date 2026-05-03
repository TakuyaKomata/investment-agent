# investment-agent

> **ミッション**: 1万円を預かって、1ヶ月後にできれば増やす。最低でも減らさない。
> 嘘をつかず、わからないことは「わからない」と正直に言う合議制 AI 投資チーム。

---

## 🎯 このプロジェクトは何か

複数の「人格」を持った AI エージェントを合議させて、SBI 証券で買える資産（個別株 / 金 / 銀 / プラチナ / ETF / 投資信託）に対する売買判断を出す実験リポジトリです。

**重要な前提：**

- これは投資助言ではありません。実弾を入れるかは人間の最終責任。
- AI の判断は「適当に買うよりはマシ」を目指すものであって、「儲かる保証」は一切ありません。
- 過去データの分析は得意でも、未来は誰にも分かりません。

---

## 🧠 設計思想

### 1. 合議制（アンサンブル）
単独の AI より複数の異なる視点を合議させた方が精度が上がる、という機械学習のアンサンブル理論をそのまま組織図に落とし込みます。

### 2. 強気派 vs 弱気派の対立構造
意図的に「買い派」と「売り派」を別人格として用意し、議論させます。これは Ray Dalio の Bridgewater が実践している "radical transparency" や、悪魔の代弁者（Devil's Advocate）の思想に近いものです。

### 3. リスク守護者の拒否権
最終判断には「絶対に元本を守る」専門のエージェントが拒否権を持ちます。損失回避バイアスを意図的に組織化したもの。

### 4. **誠実さ最優先**
- データが取れなかったら「取れなかった」と書く
- 自信がないなら「自信がない」と書く
- 推測なら「推測」とラベルする
- **嘘をベースに判断すると負けるので、わからないものはわからないと言う**

---

## 🏛️ 組織図

```
                    ┌──────────────────┐
                    │   Risk Guardian  │  ← 1万円を守る守護者（拒否権あり）
                    └────────▲─────────┘
                             │ veto可能
                    ┌────────┴─────────┐
                    │  Chief Officer   │  ← 議長・最終判断
                    └────────▲─────────┘
                             │
        ┌──────────┬─────────┼─────────┬──────────┐
   ┌────▼───┐ ┌───▼───┐ ┌───▼───┐ ┌───▼────┐ ┌───▼────┐
   │ Bull   │ │ Bear  │ │Techni │ │Funda   │ │Macro   │
   │Analyst │ │Analyst│ │ cal   │ │mental  │ │Sentiment│
   │(強気派)│ │(弱気派)│ │(チャート)│(財務) │ │(マクロ) │
   └────────┘ └───────┘ └───────┘ └────────┘ └────────┘
```

| エージェント | 役割 |
|---|---|
| **Bull Analyst** | 買う理由を全力で探す楽観派 |
| **Bear Analyst** | 売る理由・リスクを暴く懐疑派（悪魔の代弁者）|
| **Technical** | チャート・出来高・テクニカル指標専門 |
| **Fundamental** | 財務（PER/PBR/ROE）・決算専門 |
| **Macro / Sentiment** | 金利・為替・ニュース・市場心理 |
| **Chief Officer** | 5者の意見を統合し推奨を出す議長 |
| **Risk Guardian** | 元本を守る守護者。NO-GO 拒否権を持つ |

各エージェントの詳細プロンプトは [`prompts/`](./prompts/) を参照。

---

## 📁 ディレクトリ構成

```
investment-agent/
├── README.md                  # ← このファイル
├── requirements.txt
├── .gitignore
├── config/
│   ├── instruments.json       # SBI で取れる対象資産リスト
│   └── risk_limits.json       # 1万円下限など制約
├── prompts/                   # 各エージェントのシステムプロンプト
│   ├── bull_analyst.md
│   ├── bear_analyst.md
│   ├── technical.md
│   ├── fundamental.md
│   ├── macro_sentiment.md
│   ├── chief_officer.md
│   └── risk_guardian.md
├── data/
│   └── fetcher.py             # Yahoo Finance 等からデータ取得
├── committee/
│   └── meeting.py             # 合議プロセスの実行
├── reports/
│   └── YYYYMMDD-decision.md   # 議事録 + 最終判断（毎回追記）
└── main.py                    # CLI エントリポイント
```

---

## 🚀 使い方（予定）

```powershell
# 環境準備
pip install -r requirements.txt

# 候補銘柄について合議を実行
python main.py --ticker 7203.T --horizon 30d

# → reports/ に議事録と最終判断が出力される
```

---

## 🛣️ ロードマップ

- [x] **Phase 1**: リポジトリ骨組み + プロンプト群
- [x] **Phase 2**: データ取得モジュール（yfinance + テクニカル指標）
- [x] **Phase 3a**: 銘柄選定スクリーニング（B案本格版・5ステージパイプライン）
- [x] **Phase 3b**: 合議オーケストレータ（GitHub Models LLM自動連携、Comparator/Portfolio対応）
- [ ] **Phase 4**: 過去データでバックテスト
- [ ] **Phase 5**: 実弾 1 万円で実験（自己責任）

---

## 🤖 LLM プラガブル設計（Phase 3b）

### モデル選択
すべてのモデルは [`config/llm.json`](./config/llm.json) で定義。新モデル追加は1行足すだけ、廃止モデルは `fallback_chain` で自動的に次候補へ移行。

現在の対応モデル（GitHub Models 経由）:
- OpenAI: gpt-4o / gpt-4o-mini / gpt-5 / gpt-5-mini / gpt-5-nano / o3 / o4-mini
- xAI: grok-3
- Meta: llama-4-maverick
- DeepSeek: r1
- Microsoft: phi-4

役割別の割当（`agent_model_assignment`）:
- Chief Officer: `gpt-4o`（中量級）
- Risk Guardian: `gpt-5`（フロンティア。最終判断）
- 他5アナリスト: `gpt-4o-mini`（速く安く）

⚠️ **Anthropic Claude は GitHub Models カタログに存在しません**。Claude を使いたい場合は `llm/providers/anthropic.py` を追加して `ANTHROPIC_API_KEY` 経由で叩く必要があります。

### セットアップ
1. https://github.com/settings/tokens で classic PAT 発行（スコープ不要）
2. `secrets/llm.env` を作成（`secrets/llm.env.sample` 参照）:
   ```
   GITHUB_TOKEN=ghp_xxxxxxxxxxxx
   ```
3. `secrets/` は `.gitignore` 済みなのでリモートにコミットされません

### 合議実行
```powershell
$env:PYTHONIOENCODING='utf-8'  # 日本語表示用

# 単一銘柄
python -m scripts.run_meeting --ticker 9432.T --horizon 90

# 複数銘柄 → Comparator → Portfolio Manager
python -m scripts.run_meeting --tickers 9432.T,8306.T,7203.T

# watchlist の上位3銘柄を自動投入
python -m scripts.run_meeting --from-watchlist 3

# モデル指定（全エージェント単一モデル）
python -m scripts.run_meeting --ticker 9432.T --model gpt-5

# Bull↔Bear 対話ラウンド付き
python -m scripts.run_meeting --ticker 9432.T --dialog
```

議事録は `reports/<日時>_<ticker>.md` に出力されます。

---

## 🔍 銘柄選定スクリーニング（Phase 3a）

### 5 ステージパイプライン
1. **Stage 1 ユニバース**: 日経公式CSVで Nikkei225 + Wikipedia から S&P500（合計 約700銘柄）
2. **Stage 2 機械的フィルタ**: 売買代金 / 1株予算 / 決算バッファ / 時価総額
3. **Stage 3 ファクタースコアリング**: モメンタム0.30 / バリュー0.20 / クオリティ0.20 / 配当0.15 / 低ボラ0.15（z-score合成）
4. **Stage 4 テクニカル確認**: RSI / 200MA / 出来高（上位候補のみ）
5. **Stage 5 上位 N 銘柄**を `config/watchlist.json` に保存

### 使い方（月1回程度オフライン実行を想定）

```powershell
# 全部入り（700銘柄、15分前後）
python -m scripts.build_watchlist --top 30

# 東証のみ
python -m scripts.build_watchlist --jp-only --top 20

# 高速モード（テクニカル確認スキップ）
python -m scripts.build_watchlist --skip-tech

# テスト用（ユニバース上限）
python -m scripts.build_watchlist --jp-only --limit 30 --skip-tech
```

合議実行時は `config/watchlist.json` から候補を読み出して `instruments.json` に追加するワークフローを想定。

---

## ⚖️ 免責事項

このリポジトリのコードと分析結果は学術的・実験的なものであり、特定の金融商品の購入・売却を推奨するものではありません。投資判断と結果は全て利用者の自己責任で行ってください。
