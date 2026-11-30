# Academic RSS Digest｜學術期刊 RSS 自動追蹤與繁體中文摘要推播

這是一個專為研究者設計的輕量級自動化工具：透過 **GitHub Actions** 定期抓取各大資料庫與期刊的 RSS Feed，結合你的 **Zotero 近期收藏** 與 **研究關鍵字**，由 **Google Gemini** 進行相關度評分（1～5 星），並為達標文獻產生 **三點繁體中文研究摘要**，依照星等由高到低推播到 **Telegram**。

**免自架伺服器、免資料庫**，只要複製這個 Template 並設定好金鑰，就能每天自動在手機上快速掌握最新研究動態。

---

## 核心特色

- **多來源 RSS 與 DOI 摘要補全**：支援 ScienceDirect、Wiley、Taylor & Francis、Emerald、ACM 等 RSS；若 RSS 缺少摘要，自動以正規表達式擷取 DOI，透過 **CrossRef / Semantic Scholar API** 補抓摘要（不直接爬取出版社網頁，避免被 Cloudflare 阻擋）。
- **Zotero 興趣動態對齊（含自動退回機制）**：可選填 Zotero 公開文獻庫或特定 Collection 的 RSS，自動抓取近期收藏標題與標籤作為比對基準；未設定或讀取失敗時，自動退回僅使用 `config.yaml` 中的關鍵字清單。
- **高性價比 AI 批次評分與繁中摘要**：
  - 預設使用 **`gemini-3.5-flash-lite`**，並採**每批 5 篇**批次評分，大幅節省請求次數，免費額度即可穩定運作。
  - 僅針對分數 `>= min_score` 的文獻生成三點繁體中文摘要（研究主題、研究方法、核心發現，每點不超過 40 字）；無摘要文獻則依標題評分並標註 `（僅依標題推論）`。
- **星等排序推播與本地去重**：
  - Telegram 推播依相關度星等**由高到低**（5⭐ → 3⭐）發送，當次無達標文獻則靜默結束。
  - `seen_papers.json` 自動記錄所有已評估文獻（含低分過濾項目），確保不重複推播、不浪費 API 額度；首次執行每刊僅測試最新 5 篇，日常排程每刊最多掃描最新 10 篇。

---

## 快速開始（推薦：直接用 GitHub 雲端自動化）

### 步驟 1：複製本專案到你的 GitHub
1. 點擊本頁面右上角的 **`Use this template`**（或 **`Fork`**）。
2. Repository 建議設為 **Private（私人）**，避免暴露個人研究關鍵字或閱讀紀錄。

### 步驟 2：準備 3 個必要金鑰（與 1 個選填網址）

#### 1. Google Gemini API Key (`GEMINI_API_KEY`)
1. 前往 [Google AI Studio](https://aistudio.google.com/) 登入 Google 帳號。
2. 點選 **Get API key → Create API key** 並複製金鑰。
   > **模型與費用說明**：專案預設使用 **`gemini-3.5-flash-lite`**（速度快、免費額度較寬裕且無額外思考費用）。若想改用其他模型（如 `gemini-3.5-flash`），可在 Secrets 或 `.env` 新增 `GEMINI_MODEL` 指定。

#### 2. Telegram Bot Token 與 Chat ID (`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`)
1. **取得 Bot Token**：
   - 在 Telegram 搜尋 **`@BotFather`**，傳送 `/newbot` 依指示建立機器人。
   - 取得格式為 `123456789:ABCdef...` 的字串，即為 `TELEGRAM_BOT_TOKEN`（請直接貼上字串，**不要**在前面自己加 `bot`）。
   - **重要**：建立完成後，務必點開你自己的機器人並按下 **Start**，否則機器人無法主動傳訊給你。
2. **取得 Chat ID**：
   - 在 Telegram 搜尋 **`@userinfobot`** 並按 **Start**，它會回覆一串**純數字**的 `Id`（例如 `7652731658`），即為 `TELEGRAM_CHAT_ID`。

#### 3. （選填）Zotero RSS Feed 網址 (`ZOTERO_RSS_URL`)
1. 登入 [Zotero 網頁版](https://www.zotero.org/)，前往 **Settings → Feeds/API**，在頁面上方找到你的**純數字 User ID**（`Your userID for use in API calls is XXXXXXXX`）。
2. 前往 **Settings → Privacy** 勾選 **Publish entire library**（若不想公開個人庫，也可改用 Public Group）。
3. 網址格式如下（**不要**保留 `< >` 角括號，也**不要**填入 API Key）：
   ```text
   https://api.zotero.org/users/你的純數字UserID/items/top?format=atom
   ```
   > 若暫時不想公開 Zotero 文獻庫，此欄可完全留空，系統會正常使用 `config.yaml` 的關鍵字進行篩選。

### 步驟 3：自訂你的期刊 RSS 與關鍵字
直接在 GitHub 網頁編輯 **`config.yaml`**：
- `rss_feeds`：填入你想追蹤的期刊名稱與 RSS 網址。
- `research_interests`：填入你的核心研究關鍵字（中英文皆可）。
- `filter_settings.min_score`：設定推播門檻（1～5 分，預設 `3`；若希望只收高精準度文獻可調為 `4`）。

### 步驟 4：設定 GitHub Secrets 與 Actions 權限
1. 進入你的 Repository → **Settings → Secrets and variables → Actions**，點 **New repository secret** 新增：
   - `GEMINI_API_KEY`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `ZOTERO_RSS_URL`（選填）
   - `GEMINI_MODEL`（選填，預設為 `gemini-3.5-flash-lite`）
2. 進入 **Settings → Actions → General**，滑到最下方 **Workflow permissions**，勾選 **Read and write permissions** 並按 **Save**（讓排程能自動將更新的 `seen_papers.json` commit 回來）。

### 步驟 5：手動測試一次
前往 **Actions → Daily Academic RSS Digest → Run workflow** 手動執行一次。確認變成綠色勾勾且 Telegram 收到推播後，之後每天台灣時間 **09:00** 與 **21:00** 就會全自動執行！

---

## 本機安裝與測試（選填）

若想先在自己電腦測試或開發：

```bash
git clone https://github.com/你的帳號/你的Repo名稱.git
cd 你的Repo名稱

python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env        # 編輯 .env 填入各項金鑰
python main.py
```

---

## 常見問題

**Q1：有些期刊一兩個月才出一期，每天排程掃描會不會重複推播或一直花錢？**
不會。下載 RSS 清單是免費的，程式會先用 `seen_papers.json` 比對 Link 與 DOI，看過的文章會直接跳過、不會送給 Gemini。若當天所有訂閱都沒有新文章，程式會直接靜默結束（Gemini 呼叫次數為 0）。

**Q2：如何調整推播數量？**
在 `config.yaml` 中調整 `min_score`（例如從 `3` 改為 `4`），即可過濾掉中等相關的文章，只保留高度契合的研究。

---

## 授權

MIT License — 歡迎自由 Fork、Template 使用與客製化成各領域的文獻追蹤機器人。
