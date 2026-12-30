# AGENTS.md — notebooklm-mcp

自建薄 MCP server(建在 `notebooklm-py` 之上)+ 確定性續集 podcast 工具。**本 repo 只含 MCP 程式碼**,
發布成公開 repo `github.com/audichuang/notebooklm-mcp`(舊的完整歷史在私有的 `notebooklm-mcp-archive`),靠 `uv tool install` 裝成 console 命令
`nblm-mcp`(server)/ `notebooklm-cover`(封面 CLI)。薄 `SKILL.md` 路由層 + `references/` **在 skill repo
`audi-skill/notebooklm`(docs-only)**;兩者是一組配置,同步規則見 [docs/release-checklist.md](docs/release-checklist.md)。
完整設計理由與 live 驗證踩坑見 `docs/superpowers/notebooklm-mcp-findings.md`(經驗庫,值得先讀)。

## Commands

```bash
# 本 repo 開發(Python 鎖在 pyproject `>=3.12,<3.13`,uv 自己選)。
# 別用 `uv pip install -e`:它不會把 venv 拉到 lock 的版本,測的跟鎖的不同版。
uv sync

# 全套離線測試(mock client,不需網路/認證)
uv run pytest -q
#   ⚠️ 不要同時跑兩個 `uv run pytest`:`uv run` 會 uninstall/reinstall 共用 venv 裡的 editable 套件,
#   並行時另一邊會撞到套件消失的瞬間,產生與程式碼無關的假紅。
#   同一機制也會悄悄把 `uv pip install X==版本` 換上的套件拉回 lock 版——對特定版本跑測試見 release-checklist。

# lint / format(ruff 精確 pin 在 pyproject 的 dev group;--no-sync 避免觸發共用 venv 重裝)
uv run --no-sync ruff check --fix . && uv run --no-sync ruff format .
# CI 同款測試:覆蓋率門檻 + 「整支測試全 skip 就紅」守門(需要 ffmpeg/ffprobe 在 PATH)
NBLM_STRICT_SKIPS=1 uv run --no-sync pytest -q -ra --cov --cov-report=term-missing:skip-covered
# 每個 clone 做一次
uv tool install pre-commit && pre-commit install && git config blame.ignoreRevsFile .git-blame-ignore-revs

# 消費端安裝(@latest = 最新發版,不追 master)
uv tool install --python 3.12 --force --reinstall "git+https://github.com/audichuang/notebooklm-mcp.git@latest"

# 跑 MCP server(認證由 doppler 注入 NOTEBOOKLM_AUTH_JSON);repo 內開發用 uv run python -m notebooklm_mcp.server(直接起完整 server)
nblm-mcp --via doppler run -p notebooklm -c prd --
#   HTTP 模式:--transport streamable-http --host 127.0.0.1 --port 8484
#   ⚠️ streamable-http / sse「無認證」——勿綁非 loopback host(同網段可驅動帳號);
#      **且只能給單一 client**(每 session 一個 lifespan 會互相換掉 process 全域 pool,
#      見 gotchas-pool)。生產全走 stdio。
#   註冊進 Claude Code 見 docs/mcp-setup.md。
```

### 認證與發版(按需)

| 要做什麼 | 讀 |
|---|---|
| 設定帳號 / 換憑證 / 加 pool 槽位 / 搭測試環境 | [docs/auth-and-config.md](docs/auth-and-config.md) |
| 發 tag / 改工具契約 / 同步 skill repo / 對帳依賴版本 | [docs/release-checklist.md](docs/release-checklist.md) |

兩條不可逆的先講:①`prd` 的 `PODCAST_TOKEN_SALT` 必須**逐字等於** `dev` 的(換 salt = 已發布節目全部換 URL、訂閱者掉光);
②認證一律 `doppler secrets set --raw`,**絕不用 `secrets upload`**(它會吃掉 cookie 裡的 `$`,而指令回報成功)。

## Architecture

**結構問 codegraph**(`codegraph explore "<符號或問題>"`)或直接讀 code,那裡永遠最新;下面只給**角色導覽**與
**動之前要知道的紅線**,每個模組的設計決策在 [docs/design-notes.md](docs/design-notes.md)。

| 模組 | 角色 | 動之前 |
|---|---|---|
| `app.py` | FastMCP app + 工具註冊 + lifespan(多帳號 client pool)+ 多 transport main | 憑證落檔與重鑄護欄見 [gotchas-pool](docs/gotchas-pool.md) —— **這一區破功不會當場出錯**(cookie 被本 process 重鑄是另外兩台 VM 下次啟動才掛;帳號記錯是兩邊都成功);決策推導 [ADR-0010](docs/adr/0010-quota-failover-rides-the-zero-side-effect-refusal.md) |
| `lazy.py` | `nblm-mcp` 的 stdio 入口:閒置時換身成約 2 MiB 的 perl 等輸入,用到工具才啟動 `server.py`,閒置 10 分鐘回收 | **只准 stdlib**(import 套件內模組 = 記憶體長回來,`tests/test_lazy.py` 鎖著);回收一律走 stdin EOF 不送 signal(否則憑證目錄殘留);後端死掉不自動重送;讀 stdin 只准單執行緒 `os.read`(換身是 exec,先讀進記憶體的請求會消失)。後端 process 內的狀態活不過回收,要跨呼叫的一律進 manifest |
| `server.py` | 完整 server 的 thin launcher(`lazy.py` 的後端;可當 `__main__` 跑) | — |
| `tools_basic.py` | notebook / source / artifact / `chat_ask` 的薄包 + 讀取觀測面 | — |
| `tools_podcast.py` | manifest-backed audio attempt:durable generate / reconcile / adopt / finalize / retract | **先讀 [ADR-0009](docs/adr/0009-retracted-attempts-are-tombstones.md)** —— 四個不變式各自被真實事故驗證過,而踩過的坑是**只補一條路徑**(attempt 建立有兩個分支、清理義務有三個入口)。**寫任何狀態相關的指引訊息前先讀 [gotchas-attempt.md](docs/gotchas-attempt.md) 的紅線**——一律由 `attempt_guidance` 的 `attempt_capabilities()` / `attempt_next_step()` 產生,不准手寫 if/else,這個根因已現形七次。**series 的自動轉換表(re-arm / supersede / 直接送)唯一來源是 `_series_redispatch_kind`**,別在 active 分支再比 dispatch/remote 字面值。**收尾(finalize → promote)只走 `_complete_attempt`**,呼叫點依 `CompletionStopped.kind` 分流;finalize checkpoint 的形狀只在 `audio_finalize`(`feedback_upload` / `adopt_feedback_source`),別在這裡再長 `.get()` 鏈,也別讓收尾呼叫點各排一串 except |
| `attempt_guidance.py` | 狀態相關指引的**唯一合法來源**:`attempt_capabilities()`(→ `safe_next_action` 等結論)/ `attempt_next_step()`(→ 可執行的一句話)/ `retract_hint()` / `cleanup_sentence()` / `regeneration_entry_point()`,以及 `ACTION_*` / `SAFE_NEXT_ACTIONS` 字面值。純函式,不 import `tools_podcast` | 先讀 [gotchas-attempt.md](docs/gotchas-attempt.md) 的紅線;`attempt_next_step()` 的分支順序必須與 `safe_next_action` 優先序逐字對齊(`tests/test_attempt_capabilities.py` 笛卡爾積鎖著);`attempt_admission` 的指引仍由 `tools_podcast._admission_next_step` 注入,別讓它直接 import 本模組 |
| `attempt_state.py` | attempt 的 dispatch 狀態轉換(claim/reset/綁定/標記/failover 稽核/tombstone 落筆)集中處:套在 manifest dict 上的函式 + store-bound 的單一入口 `AttemptRef(store, episode_n, attempt_id)`(`read`/`mutate`/同名轉換方法;`tools_podcast` 與 `audio_finalize` 共用)+ `find_attempt`(tombstone default-deny,所有路徑都經它)。綁定 artifact 的 origin(`remote`/`sdk_heuristic`/`caller_verified`)是參數 | 各轉換的**守門刻意各自原樣**(來源狀態白名單、只有 adopt 清 error 欄位、reconcile 升級 unknown 不留 errors[]),要統一是行為變更;指引訊息與鎖內算 caps(F7,放在 `mutate` 的 callback 裡)留在 `tools_podcast`;finalize 的 remote 終態與 checkpoint 形狀、retract 的 tombstone 組裝、active 指標、建立骨架仍在模組外 |
| `output_projection.py` | GLOSSARY「Output 投影」的單一處:鍵集合(投影 / 集的身分 / 硬證據子集)、`apply_promotion`、retract 的 pop、各入口的「既有輸出」述詞 | pop 不設 None(ADR-0009);述詞各入口**刻意不同**,集中命名不是統一;硬證據 ⊆ 投影由 `test_attempt_state` 鎖住 |
| `attempt_admission.py` | 「這個請求能不能建立/沿用 attempt」的單一純決策:`decide(manifest, Request(origin…), next_step)` 回 `Admit` 或 `Refusal`(例外型別+訊息);generate / resume-claimed / resume-new / frozen-reuse 各自的守門**順序與述詞**列在 `_GUARDS` 表;另收 series 的 title/brief 自檢與兩種新 attempt 紀錄 literal | 守門差異是資料不是 bug(generate 標題不可變只在 retract 後擋、resume 永遠擋;output 述詞各入口不同),統一是行為變更;指引仍由呼叫端傳入的 `attempt_next_step(attempt_capabilities())`(注入是真 seam:`test_attempt_admission` 用 stub,別為了解循環 import 拆掉);`is_resendable_same_request` 與 capabilities `can_resend` 刻意分開 |
| `cleanup_obligation.py` | ADR-0009 清理義務的單一模組:`list_obligations` / `record_cleanup_obligation` / `drop_cleanup_obligations` / `queue_pending_source_cleanup` 擁有 `pending_source_cleanup` 的形狀(每筆帶 notebook 身分);`assert_generation_allowed(list_sources, store, notebook_id, episode_n)` 是生成前的四階段 gate(驗身分 → 一次 list → CAS 寫入 → 寫完才 raise),`settle_cleanup_state` 是衝突處置 | 階段順序本身是安全性質,先讀 [gotchas-attempt](docs/gotchas-attempt.md);候選判準仍只有 `audio_finalize.unresolved_upload_candidates`;gate 的遠端依賴只有 `list_sources`,別讓它再長出別的 client 呼叫 |
| `naming.py` | Studio / 回錄鐵律 vs serial RSS 標題:剝掉匹配的 `EP{NN}. `/`EP{NN} ` 再套 `EP{NN} 正文`(鐵律正本在 skill §Episodic) | 改命名只動這裡(`tools_podcast._episode_label` 是別名);cover `__TITLE__` 與 finalize label 都走它,別各處自己拼字串 |
| `tools_artifacts.py` | 簡報 PDF / 研讀 Markdown 按需生,路徑回寫 manifest;三支生成都走共用配額 failover。也放兩支 episode 級 manifest writer(`episode_set_description` / `episode_set_publication_state`) | [gotchas-publish](docs/gotchas-publish.md);稽核面是 episode 級不是 attempt,見 [ADR-0011](docs/adr/0011-attachment-failover-buys-audit-with-an-episode-field-not-an-attempt.md) |
| `_param_docs.py` | 全部 MCP 參數的 schema 描述(集中一張表,`app.py` 註冊後套用,並拿掉自動 `title`);同一個 hook 也把工具描述去縮排、dict 回傳改成緊湊 JSON | 新增參數要在這裡補一句;算進 `tools/list` 預算,`tests/test_tool_schema_docs.py` 鎖不漏不孤兒 |
| `_failover.py` | 配額 failover 的**唯一**迴圈(音檔 `_dispatch_audio_with_failover` 與附件三支共用) | 五條紅線在它的模組 docstring,各是一次事故 —— 改分類/終止性要在那裡改,別在呼叫端加分支。家族差異用三個 callback 表達(`record_failover=None` = 沒稽核面 = 不換帳號),**別為了防半接線併成一個** —— v0.9.17 做過又退掉,理由在 ADR-0011 末段 |
| `tools_research.py` | Web / Deep Research 的薄包,**三支分開**(start / wait / import) | [gotchas-research](docs/gotchas-research.md);分開是為了對齊 ADR-0001 的 attempt/resume 紀律,不是為了彈性 |
| `tools_publish.py` + `publish/` | 整季發布成 Apple 合規 RSS;`publish/` 是純邏輯(離線可測)。`publish/state.py` = 發布層 manifest 欄位閘的正本(`publication_state` 白名單、`retired`;讀它的 publish 與寫它的 artifacts 共用) | [gotchas-publish](docs/gotchas-publish.md);**白名單別搬回 `tools_publish`** —— 會炸循環 import,實測踩過 |
| `canonical_audio.py` | 發布端讀「某集 canonical 音檔」的唯一唯讀查詢(sha / 路徑 / artifact / notebook,或型別化 `Unverifiable`);不 raise,擋或標註由 `tools_publish` 決定 | 讀 attempt 形狀的解讀只在這裡;發布仍不寫 attempt(ADR-0002),retired 閘留 `publish/state.py`(ADR-0013) |
| `generation_input.py` | frozen generation-input bundle + `attempt-binding.json` sidecar | 驗證與綁定都在**第一個遠端副作用之前**(ADR-0001);圍籬由 host 的 `workspace_root` 宣告(ADR-0012) |
| `_sources.py` | caller 指名的 `source_ids` 驗證與對帳 | **重生某一集不指名,後面各集的回錄會洩進那一集**;選哪幾筆的政策留 host(ADR-0007) |
| `_heartbeat.py` | 每個工具呼叫期間每 `INTERVAL` 秒送一次 progress,免得慢但活著的呼叫被 client 的閒置窗(Claude Code stdio 預設 30 分鐘)砍掉;Codex 的 `tool_timeout_sec` 是硬截止,心跳救不了;`app.py` 註冊完把每支 `tool.fn` 包一層 | 心跳的失敗/卡住/取消**絕不**取消、延遲或改變工具本體與結果 —— 獨立 asyncio task、只 `cancel()` 不 `await`,別換成 anyio TaskGroup;沒 progressToken 就不送 |
| `_errors.py` | `NotebookAccessDenied` / `is_permission_denied`(`tools_basic` 與 `tools_podcast` 共用) | 各寫一份 = 上游改 `rpc_code` 時只有一處被改到 |
| `_status.py` `_atomic.py` `_text.py` `runtime.py` `languages.py` `enums.py` | generation-status 防護 / 原子寫入 / 文字正規化 / client holder / 白名單 / enum 映射 | `_atomic` 見 [gotchas-files](docs/gotchas-files.md) |
| `auth_probe.py` `auth_cli.py` `cover_cli.py` `assets/` | 認證預檢 / headless 建檔備援 / 封面 CLI + 凍結的 HTML template | 封面見 [gotchas-publish](docs/gotchas-publish.md) |
| `tests/test_contracts.py` | 用 `inspect.signature` 鎖住 `notebooklm-py` 公開 API 的離線 tripwire | 對**實裝版本**跑,別信 `_research/` 的 HEAD clone。**讀 body 的 `getsource` 斷言一律對 `notebooklm._web.*`**——0.8.2 起公開 facade 是 ABC(另一半是 android backend),對 ABC 抓原始碼不會爆、只會靜默恆真;簽名斷言(`_params`)留在 facade |
| `scripts/` | CI 硬檢查(`check_skill_sync.py`)、認證/測試環境腳本、`published_at` 的兩支一次性修復、`eval_harness/`(routing eval:真 schema + dry-run stub,不碰帳號) | backfill = 重生漂移、reorder = 亂序生成造成的集序錯位;都 dry-run 預設、走 `ManifestStore` |

**文件的分工**:[CHANGELOG](CHANGELOG.md) = 各版本改了什麼/為什麼/踩到什麼事故(**版本敘事只寫在那裡,不要回填進本檔**);
[docs/adr/](docs/adr/) = 能力邊界決策(**砍掉已規劃的 scope 也要留一支** —— research namespace 曾因此隱形 38 集);
[docs/design-notes.md](docs/design-notes.md) = 模組設計細節;`docs/gotchas-*.md` = 按需載入的雷區(路由表見 §Gotchas 末尾);
`docs/superpowers/` = 設計/計畫/findings。**SKILL.md 路由層 + references 不在本 repo**,在 `audi-skill/notebooklm`。

## Gotchas(notebooklm-py 0.8.7,pin `>=0.8.7,<0.9`;以**實裝版本**為準,不是 GitHub HEAD)

- **`mcp[cli]` 必須有上界(`>=1.28.1,<2`)**:`uv tool install git+…` **不讀 `uv.lock`**,消費端每次安裝都自由解析成當下
  最新 —— 上界擋 2.0 被靜默吃進去。lock 與實裝之間的漂移會自己長回來(已量到三次,且曾帶行為差異),
  發版時照 release-checklist 對帳。
- **server 命令叫 `nblm-mcp`,不是 `notebooklm-mcp`**:`notebooklm-py` 自己宣告了同名 script,同一個 tool venv 只留
  最後寫入的那份、實測上游贏(見 [docs/notebooklm-py-0.8-upgrade.md](docs/notebooklm-py-0.8-upgrade.md) §撞名)。
  **別裝 `notebooklm-py[mcp]`**。
- **上游/NotebookLM 行為突變時的情報站**:`_research/notebooklm-mcp-cli`(jacob-bd)的 CHANGELOG.md 與
  docs/KNOWN_ISSUES.md —— bl 漂移、cookie 語意、RPC schema 變動幾乎都最先出現在那;再對照 notebooklm-py 的 GitHub issues。
- **文字清理一律走 `_text`**(`strip_inline_emphasis` / `_CITATION_RE` / `norm`),新程式碼別自己寫 regex。
  `chat_ask` 的 `strip_citations` 預設 **False**(`episode_set_description` 預設 True)——上游三種靜默
  行為與各自的緩解在 [gotchas-sdk](docs/gotchas-sdk.md)。
- **`Artifact.source_ids` 是生成當下的歷史快照**:可以看「這顆用哪些來源生的」,**不可反查現存 source**(會查到已刪除的 id)。
- **`source_delete` 查無此 id 就不發 destructive RPC、也不 raise**(回 `was_present=False`):retract 的清理迴圈要能在
  response 遺失後重放。刪除後 `source_fulltext` 仍讀得回全文是預期,清理義務仍有效 —— 前提由 `tests/test_contracts.py`
  釘住,它紅就要重新論證(見 [gotchas-attempt](docs/gotchas-attempt.md))。
- **遠端 mutation 前用 `artifacts.get_or_none` 做便宜 preflight**(RPC 只靠 `artifact_id` 定位,錯配 ID 伺服器不擋),但那
  不是 durable attempt:slides/report 家族的**重入**是共有架構債,修法是 attachment attempt、不是替單支拆 kickoff/finalize
  (ADR-0011;見 [gotchas-publish](docs/gotchas-publish.md))。

### 按需載入的 gotchas(只在動到那一塊時讀)

| 動到什麼 | 先讀 |
|---|---|
| research 三支工具 | [docs/gotchas-research.md](docs/gotchas-research.md) |
| 發布 / 附件 / 封面 | [docs/gotchas-publish.md](docs/gotchas-publish.md) |
| 多帳號 pool 的憑證 / lifespan / dispatch(`_cookies.py`) | [docs/gotchas-pool.md](docs/gotchas-pool.md) |
| 直接呼叫 notebooklm-py(含文字/來源/probe 的行為差異) | [docs/gotchas-sdk.md](docs/gotchas-sdk.md) |
| attempt 狀態機 / manifest / 清理義務(`manifest_store.py` / `audio_finalize.py`) | [docs/gotchas-attempt.md](docs/gotchas-attempt.md) |
| 寫檔 / 上傳來源(`audio_finalize.py`) | [docs/gotchas-files.md](docs/gotchas-files.md) |

## Conventions

- 全程繁體中文註解/文件。TDD:測試先紅再綠,每任務一 commit,**在實作階段達成,不要事後切 patch**:
  `git apply --cached --unidiff-zero` 實測把一整個 helper 插進另一個函式的註解中間、三個 commit 全錯,而 `uv run pytest`
  跑的是 working tree 所以照樣全綠。派 agent 做多條修正時逐條做完逐條 commit;混在一起就寧可一個 commit。
  **commit 的內容 = 驗證過的內容,比 commit 粒度重要。**
- lint/format 修正與語意修正分開 commit;新的 noqa 必須附理由(`# noqa: CODE —— 為何`);不為了 lint 改執行期行為。
- `ci.yml` 是 latest 的閘(lint + 測試 + 覆蓋率 + wheel 冒煙),任何會隨日期或上游發版變動的檢查放 `deps-watch.yml`,不准放進 `ci.yml`。
- 🔴 **這是公開 repo,而 git 歷史一旦公開就收不回**:不得提交真實帳號 email、區網 IP、家目錄絕對路徑、cookie/token、
  真實 notebook 內容。驗收紀錄裡的 pool 帳號一律寫 `pool-account-N`,路徑用 `$HOME`/`Path.home()`。
  commit 作者用 GitHub noreply。2026-10-02 轉公開前已用 `git filter-repo` 洗過一次歷史——不要讓它再髒回去。
- commit 訊息寫清楚「症狀 + 根因 + 為何這樣修」(commit 與 docs 是團隊經驗庫)。
- **驗收分三層,而且三層都自己跑 —— 不要產出「可貼的啟動 prompt」叫使用者開 session。**
  headless `claude -p --model sonnet` 每題約 $0.2,所以跑得起「每題 n 次取平均 + 盲評 + 每次改完重跑」;
  交 prompt 只跑得到一次、拿不到數字,而且改一次就要再麻煩人一次。手段與**會讓數字說謊的坑**見
  [docs/acceptance-testing.md](docs/acceptance-testing.md),實跑紀錄見
  [docs/acceptance-v0.9.26-eval.md](docs/acceptance-v0.9.26-eval.md)。
  1. **沒碰遠端副作用** → 離線測試 + 用既有實測前提推導結案(`source_delete` 的清理義務、v0.9.2 的 owner
     定位都是這樣結的)。**推導要逐條指出前提在哪次實測被證明**,不能只說「應該沒事」。
  2. **改到呼叫端讀得到的那一面**(工具描述 / `_INSTRUCTIONS` / skill 文字)→ `claude -p` + dry-run stub
     (`scripts/eval_harness/`):供應**真實** schema 但不執行任何呼叫,零帳號風險、零配額。
     **工具回傳文字不在這層**(stub 只回 DRY RUN):回傳指引的可執行性由 gotchas-attempt 的 E2E 紅線在離線測試驗。
  3. **碰到 `generate` / `add_user` / `delete`** 這類會在雲端留下東西的呼叫 → 真帳號,同樣自己跑
     (`doppler run -p notebooklm -c stg -- claude -p …`,`stg` 是獨立測試帳號 pool),跑完自己清測試產物。**只有不可逆的才停下來問**:
     發布到公網 feed、刪既有 notebook/source、動到別人已訂閱得到的東西。
- 🔴 **「push 了」不等於「出貨了」。** 消費端裝的是 **tag**,而 `retag-latest.sh` 只把 `latest` 指到
  **最高的 semver** —— 發版後才修的東西不再發一版,等於只修給自己看。
  收工前**從中性目錄**驗實裝的那一份並印 `module.__file__`:cwd 排在 `sys.path` 最前面,在 repo 目錄下
  驗會載到 repo 副本,行為看起來全對。詳見 [docs/release-checklist.md](docs/release-checklist.md)。
- **tripwire 要驗「我們真的做得到什麼」,不是「上游宣告了什麼」。** 實例:
  `test_every_sdk_enum_member_…` 問「每個 SDK enum 成員有沒有被交代」,於是「加進白名單」看起來
  就是讓它變綠的正解 —— 但 enum 是 backend-neutral、能力是 backend-specific,那個白名單開出一個
  伺服器生不出來的死選項,真實驗收才擋下。**一條問錯問題的 tripwire 比沒有更糟:它會把人推向錯答案。**
  寫 contract test 時先問「這條紅了,正確的反應是什麼」——如果答案是「照它說的加一筆」就重寫它。
- **大型修復輪派 agent:實作 → 獨立審查 → 主迴圈裁決**,操作紀律(各是一次事故)見
  [docs/agent-review-playbook.md](docs/agent-review-playbook.md);修正輪之後再派一輪**只看成品、不看原 findings**的複審。
