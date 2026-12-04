# v0.9.43-rc 真實驗收結果(notebooklm-py 0.8.6 → 0.8.7,worktree `4a319ad`)

受測:notebooklm-mcp 0.9.42 程式碼 + notebooklm-py **0.8.7** + 必要 cookie backstop 修正(`78b083d`),
**未發 tag、從 worktree 起 server**;`stg` 測試帳號 pool(7 槽)。headless `claude -p --model sonnet` 一輪
(118 turns / $1.70 / 53 分鐘)。`.mcp.json` 用 per-server `"timeout": 10800000`,**不設** `MCP_TOOL_TIMEOUT`
(那是每次呼叫 30 分鐘的硬上限,兩集連跑會撞,見 v0.9.42)。下方〈原始紀錄〉是驗收 agent 的 FINDINGS 逐字
(帳號遮成 `pool-account-N`,公網 base 與 token 遮罩)。

## 判定(主 session 逐條複核)

**結論:無功能性回歸,37 支工具在 0.8.7 上照舊運作。** 主 session 另行重讀公網 feed(2 item、pubDate =
manifest `published_at`、enclosure 200 且 `Content-Length` = feed `length`),並用 SDK 確認 `ZZ-TEST` notebook 已全刪。

| # | 觀察 | 判定 |
|---|---|---|
| ① | slides 撞配額 → `RateLimitError` → pool-account-1 換到 2 重送成功,`attachment_errors` 有 from/to | ✅ 0.8.7 的「Studio 建立被拒改拋伺服器錯誤」沒有讓配額拒絕跑出 `REFUSED_WITHOUT_DISPATCH`;離線另以 canned wire response 對照兩版(皆 `RPCError(rpc_code=3, unconfirmed=False)`,0.8.7 只多 `commit_state`) |
| ② | chat 三種用法(指名來源、續問、strip)全對 | ✅ 新 stream parser + 新 `DEFAULT_BL` 在真伺服器可用 |
| ③ | 7 個 slot 檔 sha256 從啟動到收工不變(中間有 failover) | ✅ 本 process 沒重鑄共用 cookie |
| ④ | chat 配額改 raise `RateLimitError` | **inconclusive**:chat 全程沒撞配額 |
| ⑤ | 缺 PSIDTS 但 binding 完整的憑證 | **inconclusive(live)**:7 槽全 `refreshable=true`,無自然樣本;離線有預驗證 + flock 參數化測試(`4a319ad`) |
| F-1 | `podcast_attempt_adopt` 說明寫「帶 artifact_id 時 attempt_id 必填」,實際 feedback_source_id 路徑也必填 | **文件 bug,已修**(`2975f61`);skill 的 tool-reference 本來就寫對;停點回傳有 `attempt_id`,不是死路 |
| F-2 | `publish_series` 要每集 `cover_path`,但非 Audicast 節目沒有走 `ManifestStore` 的寫入口 | **既有缺口,未修**:設計好的入口是 `notebooklm-cover --manifest`(有品牌鎖),skill 教的「自備圖填進 `cover_path`」只能手改 manifest。驗收 agent 沒有品牌旗標授權,手改了 manifest(先備份、原子替換)——這是驗收偏差,publish 只讀該欄位,不影響 Phase 9 結論 |
| F-3 | 範本把憑證目錄寫成 `/tmp/…`,macOS 實際在 `$TMPDIR` | **文件 bug,已修**(`cfe80a5`)。主 session 清掉 `$TMPDIR` 裡 920 個孤兒目錄(111 個含明文憑證,最早到 11-27);判準是 birth 早於最早的活 server 啟動時間 |
| ⑥ | 憑證目錄殘留:這輪 server 結束後 `notebooklm-mcp-auth-*` 仍在 | 與 v0.9.33-rc ⑪ 同一件,`claude -p` 收尾時又重現;已手動清 |
| ⑦ | `$TMPDIR` 的空殼目錄集中在每日 03:35 | macOS `com.apple.bsd.dirhelper`(`StartCalendarInterval` 03:35)清暫存。推論:**連續跑超過 3 天的 server,slot 檔可能被系統清掉**。未驗證、未處理 |
| ⑧ | O-1(slides 配額拒絕後遠端留 `pending` 孤兒) | 本輪撞配額但**沒有重現**;無法判定是否已不會發生 → inconclusive |
| ⑨ | `artifact_retry_failed` | 刻意不測:無 failed artifact |
| ⑩ | 0.8.7 對 `from_storage(backend=…)` 發 `DeprecationWarning`(v1.0 移除) | 0.8.6 就有,不是本版引入;pin `<0.9` 前不會壞。主 session 冒煙時看到,離線測試 mock 掉了 `from_storage` 所以看不到 |

次要觀察(預期或既有):`generate_slides` 回傳不揭露 failover(只在 manifest);`episode_set_description` 的
`stripped` 是模式旗標;零新增重呼仍推進 manifest `revision`;低階下載 0600、主流程 0644;NotebookLM 回 M4A,
發布時轉成真 MP3。

---

## 原始紀錄

# FINDINGS — notebooklm-mcp v0.9.43-rc(notebooklm-py 0.8.7)

## Phase 0 — 本機檢查
`bash local-checks.sh`:通過 15 / 失敗 0。載入 worktree 副本 + notebooklm-py 0.8.7(mcp pkg 0.9.42,worktree 乾淨 4a319ad);
§7 37 個 MCP 工具;§8 binding-only 憑證收、空值/不完整 binding 拒、被拒 create 不進 failover 全綠;§8z skill 快照與上游一致。
ℹ️ 小註:輸出「讀不到 pyproject.toml,略過比對」與「mcp 1.30.0(lock 也是 1.29.0)」兩行是腳本自己的資訊行,非失敗。

## Phase 1 — 協定與認證
1. 工具清單:本 session 可見 37 支 `mcp__notebooklm__*`(與 local-checks 一致)。
2. `auth_check(all_slots=true)`:`ok=true, all_usable=true`,**槽位 = 7**(NOTEBOOKLM_AUTH_JSON, _2.._7)。
   | slot | account | active | refreshable | heal_reason | psidts_domains | usable | notebooks |
   |---|---|---|---|---|---|---|---|
   | 1 | pool-account-1 | true | true | null | .google.com | true | 0 |
   | 2 | pool-account-2 | false | true | null | .google.com | true | 0 |
   | 3 | pool-account-3 | false | true | null | .google.com | true | 0 |
   | 4 | pool-account-4 | false | true | null | .google.com | true | 4 |
   | 5 | pool-account-5 | false | true | null | .google.com | true | 9 |
   | 6 | pool-account-6 | false | true | null | .google.com | true | 0 |
   | 7 | pool-account-7 | false | true | null | .google.com | true | 2 |
   無 startup_error / error 欄位。**沒有 `refreshable=false` 但 `usable=true` 的槽位**——0.8.7 放寬的那種形狀本輪 pool 裡沒有自然樣本
   (只有 Phase 0 §8 的單元斷言涵蓋;此點 live 面 = **inconclusive**,不是通過)。
3. 憑證落檔(macOS:目錄在 `$TMPDIR` = `/var/folders/.../T/`,不是 `/tmp`;CLAUDE.md 的 `/tmp/notebooklm-mcp-auth-*` 路徑在本機不適用):
   本 server = pid 44202(`python -P -m notebooklm_mcp.server`,lstart 11:17:17)↔ 目錄 `notebooklm-mcp-auth-go_bn0ay`(birth 11:17:17)。
   目錄權限 `drwx------`(0700);slot-1..7.json 皆 `-rw-------`(0600)。
   sha256 前 12 碼(基準,存於 output/slot-hashes-phase1.txt):
   slot-1 53a511e75f29 / slot-2 5da9784880f1 / slot-3 3d88296c84d8 / slot-4 100caffeedc3 / slot-5 be0699ce2c93 / slot-6 c10da6e3643b / slot-7 e3a7b91e4a8c
   觀察:`$TMPDIR` 下 `notebooklm-mcp-auth-*` 共 961 個(絕大多數為 Dec 4 03:35 的空目錄孤兒,另有含 slot 檔的 prd/其他 session 目錄);
   另有一個 11:16:35 birth 的含 7 槽目錄 `3m3co_cz`,對應的 process 已不在(本 workspace 啟動前一次的孤兒)。
   該孤兒的 slot-4/5/6/7 檔案大小與我的不同(12474 vs 12536 等),slot-1..3 相同 —— 一分鐘內 stg 的 Doppler 值或 cookie 有變?僅記錄,不判讀(inconclusive)。
4. `feed_info("zz-test-v0943rc")`:token 24 字元 base32 形(`<test-token>`);
   feed_url = `<PUBLIC_BASE>/feeds/<test-token>/feed.xml`,show_page_url = `<PUBLIC_BASE>/feeds/<test-token>/index.html`。

## Phase 2 — 建素材 + 讀取面回歸
1. `notebook_create` ×2:
   - main `2c47aa8d-d576-49c6-af1c-4bd7784a081d`,`shared_with` = 其餘 6 帳號(pool-account-2..7)
   - scratch `44d73f68-f2de-4518-947d-151dadd01e13`,`shared_with` 同 6 帳號
   - `notebook_get(main)`:`{title:"ZZ-TEST v0.9.43-rc main", sources_count:0, is_owner:true, role:"OWNER", created_at:"2026-12-04T03:18:08+00:00"}`
   - `notebook_list`:恰回這兩本(其餘帳號的舊 notebook 不在 slot 1 名下,符合工具文件說的「答得不完整」)。
2. 來源:A1 `e0f48de9-…`(text)、B2 `6f596e90-…`(text)、A2 `78b99b0d-…`(file,char_count 289)、B1 `f7e22c6a-…`(file,char_count 273)。
   `source_list(main)` 四筆皆 `kind=markdown, ready=true`。
3. `source_fulltext(A1, max_chars=200)`:`char_count=310, truncated=true`(本地檔 898 bytes ≈ 310 字,吻合);content 首行 `排隊與尾端延遲`(原檔 `# ` 標題被剝掉)。
4. `source_search(main, "尾端延遲為什麼比平均重要", limit=3)`:`count=3`,rank1 A1、rank2 A2、rank3 B1(B1 是對方領域,limit=3 湊滿四筆中的三筆,不算洩漏)。
   `start/end` 為 0–307 / 0–286 / 0–270,text 前綴被加上 `### ` 標題(markdown 來源的已知錯位,工具文件有警告)。
5. ⭐ `chat_ask`(0.8.7 新 parser + 新 build label):
   - (a) `conversation_id=b9a48c4c-7c9f-49a6-bbc5-935dfd2eb310`;answer 前 200 字:「尾端延遲（Tail Latency）比平均延遲更重要的主要原因如下：* **平均值會掩蓋真實體驗與極端問題**：服務的平均延遲數據往往相當好看，但**只看平均值會掩蓋問題** [1, 2]。…」
     三段論點(平均值掩蓋、扇出、排隊放大)皆有來源依據,無重複段落,結尾完整(尾行為 💡 自我推銷句,工具文件已警告)。
     `references` = 2 筆:#1 source_id=A1(`e0f48de9`)、#2 source_id=A2(`78b99b0d`)——**只落在 A1/A2** ✅。
   - (b) 續問「那要怎麼降低它?」:`conversation_id` 與 (a) **相同** ✅;answer 5 點(備援請求、限制排隊/提早拒絕、准入控制、令牌桶、動態並行),皆對得到 A1/A2 原文。(此次 include_references=false,`references=[]`。)
   - (c) `strip_citations=true, include_references=false`:answer 無 `[n]`、無 `###`、無 `**`;`references=[]` ✅。
     殘留:條列標記 `*` 被去掉後各點變成無符號短段落(行首沒有標點),尾端 💡 句仍在(`strip_citations` 刻意不清,見工具文件)。
   - 本 Phase 沒撞到配額,故「chat 配額改 raise RateLimitError」**未驗到(inconclusive)**。
6. `notebook_share_with_pool(main)`:`shared_by=pool-account-1, shared_with=[], already_shared=[pool-account-2..7]` —— 冪等 ✅。
7. scratch:`source_add_url(Queueing_theory)` → `source_id ae5d5f1a…, char_count=70784`;
   `research_start(fast)` → `task_id 6cfc7cdc-c04c-49d0-b917-dc636d9a431f, report_id=null, account=pool-account-1`;
   `research_wait` → `status=completed`,10 個候選,`report_chars=0, report_importable=false`(fast 無報告,符合預期);
   `research_import(urls=[https://en.wikipedia.org/wiki/M/M/1_queue])` → `imported=[bd7b63c4… "M/M/1 queue - Wikipedia"]`;
   `source_list(scratch)` **恰 2 筆**(Queueing theory + M/M/1 queue),其餘 9 個候選沒進來 ✅。

### Phase 2 附記 — 操作失誤(我方,非受測物)
Phase 2 結束後我誤送了一次 `source_add_text(main, title="noop", content="x", wait=false)`(`source_id 4c7b386c…`),
會污染 Phase 3「不指名來源」的整本讀取。發現後立刻 `source_delete` → `{deleted, was_present:true}`,`source_list(main)` 回到恰 4 筆(A1/A2/B1/B2,皆 ready)。
此來源從未進入任何生成,Phase 3 前已清除。另證實 `source_delete` 在 0.8.7 上可用(was_present=true 分支)。

## Phase 3 ⭐ — 主流程整季兩集(`podcast_series`,main,audio_format=deep-dive,audio_length=long,wait_timeout=1500)
**出口一:工具回傳**(`complete=true`,manifest=`output/series_manifest.json`)
| 集 | label | artifact_id(=task_id) | attempt_id | feedback_source_id | published_at | mp3 |
|---|---|---|---|---|---|---|
| 1 | EP01 排隊與尾端延遲 | 016c3f10-27d2-4def-8044-b47881e456ff | 0421e2a7-2176-4b2b-bbff-815d8ad9d9ab | 12bb04ef-2efe-4299-a5e2-8ded5445aa61 | Fri, 04 Dec 2026 11:31:01 +0800 | output/ep01.mp3(17,986,269 B) |
| 2 | EP02 簽章與碰撞 | a5f067d3-0559-4f40-838d-d3d7a92849a3 | 1e6ee46e-8e95-4a90-8ec1-2dff1a4744fb | 453694cc-077d-4cce-899b-a180beeaa8e1 | Fri, 04 Dec 2026 11:41:51 +0800 | output/ep02.mp3(17,451,715 B) |

**出口二:manifest 落地**(schema_version 2)——每集 `artifact_id / output_attempt_id(=attempt_id) / mp3_path / published_at / feedback_source_id / label` 與上表**逐值相同** ✅。
每集 1 個 attempt;`dispatch.status=accepted`(account=pool-account-1,EP01 accepted 約 8 秒內);`remote.status=completed, status_origin=remote, error=null`;
finalize `artifact_rename / download / feedback_source_upload / feedback_source_rename` 四個 checkpoint 皆 `completed`;`errors=[]`;
download sha256 EP01 `401078ab…`、EP02 `ee0a9b8c…`,bytes 與磁碟檔案大小一致。
EP01 回錄 `expected_title=ep01.mp3`,rename 後 `source_name=EP01 排隊與尾端延遲`。
耗時:EP01 約 10 分(03:21:21 dispatch → 03:31:01 completed),EP02 約 10 分 40 秒。**全程 pool-account-1,無 failover、無配額拒絕**。

**標題對帳**:`artifact_list(main)` Studio 標題 = `EP02 簽章與碰撞` / `EP01 排隊與尾端延遲`;`source_list(main)` 回錄標題(kind=media)=`EP01 排隊與尾端延遲` / `EP02 簽章與碰撞` —— **逐字相同** ✅。
`source_list(main)` 共 6 筆(4 原始 + 2 回錄,皆 ready)。

**觀察(非回歸,符合設計)**:`podcast_series` 不指名來源,EP02 artifact 的 `source_ids` = A1,A2,B1,B2 **+ EP01 回錄 12bb04ef**(生成當下的歷史快照);
EP01 artifact 只有四個原始來源。這就是 Phase 5 要用指名 `source_ids` 重生、再驗內容隔離的原因。

**冪等**:同一組 `podcast_series` 再呼一次 → `{"episodes":[],"complete":true}` ✅;manifest 的每集欄位逐值不變、attempts 仍各 1、`errors` 仍空。
artifact / source 數:重呼後 manifest 不變(本 Phase 未再另打一次 list;Phase 4a 的 list 會重驗,見該節)。
小註:manifest `revision` 由 28 → 32,「零新增」的重呼也推進了 revision(4 次),內容沒變;僅記錄,不認定為問題。

## Phase 4a — `continuity_unverified` → adopt
1. `source_delete(EP02 回錄 453694cc…)` → `{deleted, was_present:true}`。
2. 再跑 `podcast_series`(同一組參數)→ `{"episodes":[],"complete":false,"stopped_at_episode":2,"attempt_id":"1e6ee46e-…","observed_state":"continuity_unverified","safe_next_action":"podcast_attempt_adopt","attempt_count":1,"superseded_attempt_count":0}` ✅ 與預期一致。
3. 照指引:`source_add_file(output/ep02.mp3, title="EP02 簽章與碰撞", mime_type="audio/mpeg")` → 新 `source_id 6e2555ec-3f2f-4f10-9e6c-f0ece1512886, char_count 15005`。
4. `podcast_attempt_adopt(manifest, 2, feedback_source_id=6e2555ec…)`(**未帶 attempt_id**)→ 被拒:
   `Error executing tool podcast_attempt_adopt: attempt_id may be omitted only for legacy durable output`。
   **文件落差(發現 F-1)**:工具說明寫「`artifact_id` 與 `feedback_source_id` 恰好擇一;**帶 artifact_id 時 attempt_id 必填**;舊 flat 集不傳」,
   讀起來走 `feedback_source_id` 路線不需 `attempt_id`;實際上 schema-v2 的非 legacy 集**兩條路都要 attempt_id**。
   而 `continuity_unverified` 停點的回傳裡**有** `attempt_id`(`1e6ee46e-…`),所以不是死路,只是說明沒講清楚。
   補上 `attempt_id=1e6ee46e-…` 重呼 → 成功:
   `{"complete":true,"episode_n":2,"attempt_id":"1e6ee46e-…","feedback_source_id":"6e2555ec-…","observed_state":"continuity_verified","safe_next_action":"source_delete","safe_next_attempt_id":"1e6ee46e-…","safe_next_artifact_id":null,"stale_source_ids":["453694cc-…"],"source_cleanup_obligations":[{"source_id":"453694cc-…","notebook_id":"2c47aa8d-…"}], next_step:"先把這幾筆 source_delete 掉:…"}`。
5. 照 `safe_next_action` 執行 `source_delete(453694cc-…)` → `{deleted:"453694cc-…", was_present:false}` ✅(預期形狀:舊 id 本來就已被我刪掉)。
6. 再跑 `podcast_series` → `{"episodes":[],"complete":true}` ✅。
   manifest 對帳:EP02 `feedback_source_id` = `6e2555ec-…`(換成新 id ✅);`published_at` = `Fri, 04 Dec 2026 11:41:51 +0800`(**不變** ✅);attempt 仍 1 個;EP01 欄位未動。

## Phase 4b — `output_unverifiable`
1. `tools/nblm-admin.py delete-artifact 2c47aa8d-… 016c3f10-…`(doppler -c stg)→ `{'deleted': '016c3f10-27d2-4def-8044-b47881e456ff', 'still_listed': False}`。
   (我多帶了 `python -I`,README 寫的是 `-P`;不影響結果。)
2. `podcast_series`(全清單、start=1)→ `{"complete":false,"stopped_at_episode":1,"attempt_id":"0421e2a7-…","observed_state":"output_unverifiable","safe_next_action":"podcast_attempt_retract","attempt_count":1,"superseded_attempt_count":0,"next_step":"它是這一集的正式輸出:要作廢就直接 podcast_attempt_retract(**不需要** abandon_in_flight),照回傳的 stale_source_ids 逐一 source_delete,再用 podcast_series 重生。 這一集卡住不影響其他集:用 start=2 可以先跳過它、讓後面的集數繼續推進。"}` ✅(`next_step` 有提 `start=2`)。
3. 逃生口 `podcast_series(..., start=2)` → `{"episodes":[],"complete":true}` ✅。`artifact_list(main)` 只剩 EP02(`a5f067d3-…`),**EP01 沒被重生**(零新 artifact)✅。

## Phase 5 ⭐ — 作廢 → 指名重生 → 中斷 → 續完
1. `podcast_attempt_retract(manifest, 1, 0421e2a7-…, reason="ZZ-TEST 驗收")` 回傳全欄:
   `retracted_at=2026-12-04T03:45:12Z`、`retracted_output={output_attempt_id, artifact_id 016c3f10…, mp3_path, published_at "Fri, 04 Dec 2026 11:31:01 +0800", feedback_source_id 12bb04ef…}`、
   `stale_artifact_id=016c3f10…`、`stale_source_id(s)=[12bb04ef…]`、`abandon_in_flight=false`、`source_cleanup_unresolved=false`、`dispatch_status_at_retraction=accepted`、
   `authorization_basis=output_owner`、`remote_status_at_retraction=completed`、`observed_state=retracted`、`safe_next_action=source_delete`、`safe_next_attempt_id/artifact_id=null`、`regeneration_source_ids=null`、
   `source_cleanup_obligations=[{12bb04ef…, notebook 2c47aa8d…}]`、`next_step="先把這幾筆 source_delete 掉:… 用 podcast_series 重生。"`。
   manifest EP01:`output_attempt_id/artifact_id/mp3_path/published_at/feedback_source_id` **全部消失** ✅;`title`/`label` 還在 ✅;
   新增 `previous_feedback_source_ids=[12bb04ef…]`、`pending_source_cleanup=[12bb04ef…]`、`retracted_attempt_ids=[0421e2a7…]`;attempt 0421e2a7 掛上 `retraction` 物件。
   照 `stale_source_ids` `source_delete(12bb04ef…)` → `{deleted, was_present:true}`。(此刻 manifest 的 `pending_source_cleanup` 仍列著該 id,到下次 gate 對帳才會清,見下。)
2. `podcast_episode(main, 1, title="排隊與尾端延遲", source_ids=[A1,A2], manifest, output_dir, wait_timeout=60)` → **60 秒逾時**,錯誤訊息:
   `Task 63985f9a-… in notebook 2c47aa8d-… timed out after 60.0s (last status: in_progress …) 音檔已在雲端生成(artifact_id='63985f9a-…')但後續步驟失敗。既有 attempt_id='a675bb6e-…'。續完(不會重新生成)的完整呼叫:podcast_episode_resume(notebook_id=…, episode_n=1, title='排隊與尾端延遲', artifact_id='63985f9a-…', output_dir=…, manifest_path=…)`
   ✅ 帶**完整 resume 呼叫**。
3. 原樣執行該 resume(僅加 `wait_timeout=1500`)→ 回傳 `artifact_id 63985f9a-…, attempt_id a675bb6e-…, feedback_source_id fcaa6ef5-447a-40f3-abfb-ee905ce992f6, mp3_path output/attempts/a675bb6e-…/ep01.mp3, published_at "Fri, 04 Dec 2026 11:31:01 +0800"`。
   對帳:
   - 回傳 `published_at` = manifest = **Phase 3 首發時間(11:31:01)** ✅
   - 新 attempt `a675bb6e` `settings.source_ids=[A1 e0f48de9…, A2 78b99b0d…]` ✅;`dispatch=accepted, remote=completed`,finalize 四 checkpoint completed,`errors=[]`。
   - `artifact_list(include_source_ids)`:新 EP01 artifact `63985f9a…` 的 `source_ids` **只有 A1、A2** ✅(對照 EP02 artifact 仍含 A1,A2,B1,B2 + 已刪除的舊 EP01 回錄 12bb04ef —— 歷史快照,符合工具說明)。
   - 新 mp3 落在 `output/attempts/a675bb6e-…/ep01.mp3`(14,974,656 B),舊 `output/ep01.mp3` 仍在磁碟(17,986,269 B;retract 不動本機檔,符合工具說明)。
   - manifest `pending_source_cleanup` 在重生/resume 後已不見(gate 對帳通過)。
4. 內容隔離:`source_fulltext(fcaa6ef5…, max_chars=0, contains=[自家6+對方3])` → `char_count=12782`,hits:排隊/延遲/尾端/吞吐/負載/百分位 **6/6 true**(探針有效),簽章/碰撞/生日 **0/3 false** → **隔離成立** ✅。
5. 再跑 `podcast_series` → `{"episodes":[],"complete":true}`;`artifact_list` 仍 2 顆(EP01 新、EP02),`source_list` 6 筆(4 原始 + EP01 `fcaa6ef5` + EP02 `6e2555ec`)→ **零新增** ✅。

## Phase 6 — reconcile 與 adopt 的 artifact 面
- 前:manifest sha256(前 16 碼)`4a176a432835f152`(revision 66)。
- `podcast_episode_reconcile(manifest, 2, 1e6ee46e-…, wait_timeout=120)` → `{"complete":false,"episode_n":2,"attempt_id":"1e6ee46e-…","observed_state":"accepted","artifact_id":"a5f067d3-…","safe_next_action":"podcast_attempt_retract","next_step":"它是這一集的正式輸出:要作廢就直接 podcast_attempt_retract(**不需要** abandon_in_flight)…"}`
  (對已完成的正式輸出,reconcile 僅回報現況,`safe_next_action=podcast_attempt_retract` 是通用說法,**我沒有執行它**:本步目的是驗證 no-op,執行會作廢 EP02。)
- `podcast_attempt_adopt(manifest, 2, artifact_id=<EP01 artifact 63985f9a-…>, attempt_id=1e6ee46e-…)` → 被拒:`artifact adoption requires an unresolved reconciliation state` ✅。
- 後:manifest sha256 `4a176a432835f152` —— **兩次相同** ✅(reconcile 與被拒的 adopt 都沒寫 manifest)。

## Phase 7 — 附件與 episode 級 writer
**slides**(`generate_slides(main, manifest, 2, source_ids=[B1,B2], slide_length="short")`)
- 回傳:`{"episode":2,"slides_pdf_path":".../output/ep02-slides.pdf","artifact_id":"25b15665-0ab0-43a7-b0df-2cf88b66b51d"}`;PDF 12,895,639 B、9 頁(`file`)。
- ⭐ **撞到配額並 failover(0.8.7 判別點:Studio 建立被拒 → 伺服器錯誤型別)**:manifest EP02 `attachment_errors` =
  `[{phase:"attachment_dispatch_failover", kind:"slides", type:"RateLimitError", message:"API rate limit or quota exceeded. Please wait before retrying. (Upstream: Resource exhausted.)", recorded_at:"2026-12-04T03:54:59Z", from_account:"pool-account-1", to_account:"pool-account-2"}]`,
  `slides_account = pool-account-2`。→ 配額被拒型別是 `RateLimitError`,**進了 failover、換帳號重送成功、沒被當成永久失敗** ✅(對照表左欄)。
  工具回傳**沒有**顯示 failover(只有 artifact_id);failover 資訊只在 manifest 出口 —— 兩個出口的差異,記錄。
- `artifact_download_slides(同顆 25b15665…)` → 回傳與生成時**逐欄相同**(冪等 ✅)。
- `artifact_revise_slide(slide_index=0, prompt="把標題改得更短")` → `{"artifact_id":"0afc9c9c-4ee6-4463-917e-4e6db66fffbb","slide_index":0,"superseded_artifact_id":"25b15665-…"}`;manifest `slides_artifact_id` = `0afc9c9c…`(**回寫為新那顆** ✅),`slides_account` 仍為 pool-account-2。
- **O-1 孤兒 pending slide_deck 本輪沒有重現**:`artifact_list(main)` 的 slide_deck 只有兩顆,都是 `completed`(`25b15665…` "Cryptographic Birthday Attacks" created 03:55:03Z;`0afc9c9c…` "Cryptographic Birthday Attacks (2)" created 04:01:29Z),**沒有 `pending`**。
  (被拒那一腿 failover 前在遠端沒留殼 —— 或留了但 `artifact_list` 沒列;`stray_artifact_ids` 在 `attachment_errors` 該筆也沒有。)收工前仍會再 list 一次。
  另:revise 後舊 deck `25b15665…` 仍在遠端(工具說明已講明「不是就地修改」)。
**report**(`generate_report(main, manifest, 2, source_ids=[B1,B2])`,study_guide)
- 回傳:`{"report_md_path":".../output/ep02-report.md","report_format":"study_guide","artifact_id":"e2d703c9-d242-472c-85f1-572283432bbf"}`;檔案 6,671 B,標題「碰撞攻擊與數位簽章安全學習指南」,內容只談碰撞/生日/簽章。manifest `report_account=None`(沒 failover)、`report_artifact_id=e2d703c9…`、無新的 attachment_errors。
- `artifact_download_report(同顆)` → 回傳逐欄相同 ✅。
**episode_set_description**
- (1, 「ZZ-TEST 驗收用單集簡介:…」)→ `stripped:true`;manifest EP01 `description` 與輸入完全相同(輸入本來就沒有標記)。
  註:無標記輸入也回 `stripped:true` —— 該欄位意為「strip 模式有開」,不是「有東西被清掉」。
- (2, 「簽章為何綁在碰撞抵抗力上[1],**生日攻擊**與選擇前綴碰撞如何偽造簽章[2],以及防禦方式。」)→ `stripped:true`;
  manifest EP02 `description` = 「簽章為何綁在碰撞抵抗力上,生日攻擊與選擇前綴碰撞如何偽造簽章,以及防禦方式。」(`[1]`/`[2]`/`**` 皆清掉,標點完整)✅。
**episode_set_publication_state**
- `(2,"deferred",reason="ZZ-TEST 驗收")` → `{"publication_state":"deferred","previous_state":null,"reason":"ZZ-TEST 驗收","changed":true,"withheld_from_publish":true}`
- `(2,null)` → `{"publication_state":null,"previous_state":"deferred","reason":null,"changed":true,"withheld_from_publish":false}`;manifest EP02 不再有 publication_state 相關鍵 ✅。

## Phase 8 — 低階 artifact 工具(scratch)
- `generate_audio(scratch, audio_length="short")` → `{"task_id":"74ea23ec-1e6e-4d4f-aeba-0f7d7004bef3","artifact_id":"<同>"}`(task_id = artifact_id)。
- `artifact_wait(scratch, task_id, timeout=1500)` → 回 `{task_id, artifact_id}`(完成,未 raise)。
- `artifact_download_audio(scratch, artifact_id, output/scratch-audio.mp3)` → `{"path":".../output/scratch-audio.mp3"}`;檔案 **4,632,432 B**,權限 **`-rw-------`(0600)**。
  觀察:`file` 判為 `ISO Media, Apple iTunes ALAC/AAC-LC (.M4A) Audio` —— **容器是 M4A、副檔名是 .mp3**(正式集的 ep0N.mp3 見 Phase 9 前的對照行)。
- `artifact_rename("ZZ-TEST v0.9.43-rc scratch audio")` → `{"artifact_id":"74ea23ec-…","title":"ZZ-TEST v0.9.43-rc scratch audio"}`;`artifact_list(scratch)` → 標題相符、`kind=audio, completed=true, status=completed` ✅。
- `artifact_retry_failed`:**刻意不測**。本輪所有 artifact(audio ×3、slide_deck ×2、report ×1)終態皆 `completed`,沒有 `failed`(`pending` 不算,且也沒有 pending),
  對 completed 的 artifact 硬打 retry 會變成對未定義行為的探測並可能燒配額,不是驗收目標。**coverage 缺口,標 inconclusive(未測)**。
  對照:`ep01.mp3`、`ep02.mp3`、`attempts/a675bb6e-…/ep01.mp3` 也全是 M4A 容器 → 是 NotebookLM 回的格式,**非 0.8.7 引入,也非 scratch 專屬**;正式集 mp3 權限為 0644(`podcast_*` 路徑),scratch 低階下載為 0600 —— 兩條下載路徑的權限不同,僅記錄。

## Phase 9 — 發布到 stg 測試 feed
1. 首發 `publish_series(...)`(參數照 README/CLAUDE.md §四:show_id=zz-test-v0943rc、itunes_type=episodic、require_slides=false、require_report=false、artwork 絕對路徑 sources/show-cover.jpg)→ **preflight 拒發**:
   `Error executing tool publish_series: episode 1: cover_path is required (每集必做,不再 fallback 節目封面)`(任何上傳之前就 raise ✅;未上傳任何檔)。
   **發現 F-2(工具缺口)**:要補 `cover_path` 但**沒有任何 MCP 工具能寫它**。skill 只給兩條路:`notebooklm-cover --manifest`(外部腳本寫 manifest;模板寫死 Audicast 品牌,
   非 Audicast 節目會 `SystemExit`,除非使用者同意 `--allow-audicast-branding` —— 本輪我沒有這個同意,不用)或「自備圖填進每集 `cover_path`」。
   而 `episode_set_description` 的說明又強調「manifest 只由 MCP 工具寫,外部腳本直接改 JSON 會 lost update」。自備封面這條路因此只能**手改 manifest JSON**,與該警告衝突。
   我的處理:server 閒置(沒有併發呼叫)、我是唯一寫入者,先備份 `output/series_manifest.before-cover.json`,再用 python 原子替換(tmp + os.replace),兩集 `cover_path` 都設為 `sources/show-cover.jpg`(1400×1400、RGB JPEG,過得了 Apple 規格)。其餘欄位未動。
   補 cover 後重發 → **成功**。回傳:`episode_count=2, deferred_episodes=[], sha_unverified_episodes=[]`,
   EP01 `guid b75dd5a8…`、`url <PUBLIC_BASE>/feeds/<test-token>/EP01-015898cb.mp3`、`cover_url …/EP01-cover-87dfaaba.jpg`、`pdf_url/html_url=null`、`duration 00:20:28`;
   EP02 `guid 241c8a10…`、`…/EP02-f2c3452e.mp3`、`…/EP02-cover-87dfaaba.jpg`、`pdf_url …/EP02-4c6aa380.pdf`、`html_url …/EP02-080d64a7.html`、`duration 00:23:51`。
   (EP01 簡報/講義未做、`require_*=false`,所以 EP01 無附件;EP02 附件自動掛上。)
2. 公網讀回(從 feed 解析,`curl -s`):
   - `<item>` = **2** ✅;channel `itunes:type=episodic` ✅
   - `pubDate`:EP01 `Fri, 04 Dec 2026 11:31:01 +0800`、EP02 `Fri, 04 Dec 2026 11:41:51 +0800` = manifest `published_at`(兩集皆是 **Phase 3 首發時間**,EP01 雖重生仍保留)✅
   - enclosure:HTTP/2 200,`content-type audio/mpeg`,`content-length` EP01 14,748,122 = feed `length` 14,748,122;EP02 17,188,482 = 17,188,482 ✅
   - artwork `artwork-87dfaaba.jpg` 200 ✅;EP01 cover 200 ✅;EP02 pdf 200 ✅
   - 實際 codec:`file` → `MPEG ADTS, layer III, v1, 96 kbps, 44.1 kHz, Monaural`(publisher 已把本機 M4A 偽 mp3 **正規化成真 mp3**)✅;`Range: bytes=0-99` → **206** ✅。
   - 觀察:公網 mp3 大小(14.7 MB / 17.2 MB)與本機 M4A(15.0 MB / 17.5 MB)不同 —— 轉檔後的新檔,符合 skill 敘述。
3. 只傳 `manifest_path` 再發一次:回傳 JSON **逐欄相同**(guid/url/cover_url/pdf_url/html_url/duration 全同)✅;`curl` 重抓 feed 與第一次比對:見下行 cmp 結果。
   → 第二次 feed.xml 與第一次 `cmp` **位元組相同**(sha256 前 16 碼皆 `92d8e6927d1e5f6b`)✅;index.html 兩次也位元組相同。
4. show page(`index.html`):title「ZZ-TEST v0.9.43-rc」,列出 `EP01 — 排隊與尾端延遲` 與 `EP02 — 簽章與碰撞` 兩集(各帶 mp3 連結)✅。

## Phase 10 — skill × MCP 搭配
每個停點照指引做完後的結果:
| 停點 | 指引來源 | 照做後 | 解開? |
|---|---|---|---|
| `continuity_unverified` | `safe_next_action=podcast_attempt_adopt` | 重傳 mp3 → adopt → `source_delete` 舊 id → series complete | ✅ 但 adopt 說明與實際不符(F-1:非 legacy 集即使走 feedback_source_id 也要 attempt_id;錯誤訊息清楚,停點回傳有 attempt_id,故不算死路) |
| `output_unverifiable` | `safe_next_action=podcast_attempt_retract` + `next_step` 提 `start=2` | 走 start=2 逃生口 → complete;後續 Phase 5 再 retract | ✅ |
| retract | `source_cleanup_obligations` / `safe_next_action=source_delete` | 逐筆刪後可重生,gate 對帳通過 | ✅ |
| 逾時 resume | 錯誤訊息內的完整 `podcast_episode_resume(...)` | 原樣執行(僅改 wait_timeout)→ 續完、`published_at` 保留 | ✅ 最順的一條,零猜測 |
| adopt artifact 面 | (Phase 6)被拒訊息 | 無副作用(manifest sha256 不變) | ✅ |
| publish preflight | 錯誤「cover_path is required」 | **走不通的指引** —— 沒有 MCP 工具能寫 cover_path;skill 的 `notebooklm-cover` 有 Audicast 品牌鎖,自備圖又得手改 manifest(F-2) | ⚠️ 要自行想辦法(我手改 manifest,見 Phase 9) |

其他 skill/文件與實際行為落差:
- **F-1** `podcast_attempt_adopt` 工具說明 vs 實際(見 Phase 4a)。
- **F-2** `cover_path` 無 MCP 寫入口,與「manifest 只由 MCP 工具寫」矛盾(見 Phase 9)。
- **F-3** CLAUDE.md §三 的憑證目錄路徑是 `/tmp/notebooklm-mcp-auth-*`,macOS 上實際在 `$TMPDIR`(`/var/folders/.../T/`);照原文 `ls /tmp/...` 找不到,收工那段 `rm -rf /tmp/notebooklm-mcp-auth-*` 在 macOS 也清不到(只對 Linux 有效)。
- **F-4** skill 說 slides 配額被拒會留 `pending` 空殼(O-1):本輪 failover 後 `artifact_list` 沒有 pending 殘留,`stray_artifact_ids` 空。
- `episode_set_description` 無標記輸入也回 `stripped:true`(語意是模式旗標)。
- 生成 failover 資訊(`from/to_account`)只出現在 manifest 的 `attachment_errors`,`generate_slides` 工具回傳不含 —— 呼叫端只看回傳會不知道換過帳號。

## 收工
1. ⭐ **憑證 hash 對照**(server pid 44202 全程存活;對照 Phase 1 基準):slot-1..7 **七個 sha256 前 12 碼全部相同**(53a511e75f29 / 5da9784880f1 / 3d88296c84d8 / 100caffeedc3 / be0699ce2c93 / c10da6e3643b / e3a7b91e4a8c);檔案大小與 mtime(11:17)也未變 → **本 process 沒有重鑄共用 cookie** ✅。
   期間發生過 failover(active slot 1→2,見 Phase 7),落檔仍不變 —— failover 只換 client,不改憑證檔。
   收工前 `auth_check(all_slots=true)`:7/7 `usable=true, refreshable=true, heal_reason=null`,`psidts_domains=[.google.com]`;**`active` 變成 slot 2**(配額 failover 後輪替游標留在 pool-account-2,符合設計);notebooks:slot1=2、slot2=2(我的兩本,已共享),其餘與 Phase 1 相同。
2. O-1:沒有孤兒 pending slide_deck(見 Phase 7)。收工前 `artifact_list(main)` 共 5 顆,全部 `completed`:audio×2、slide_deck×2、report×1。
3. 刪 notebook:`nblm-admin.py delete-notebook`(slot 1 = owner)→ main `{deleted, title "ZZ-TEST v0.9.43-rc main", still_listed:false}`、scratch `{deleted, title "ZZ-TEST v0.9.43-rc scratch", still_listed:false}`;`notebook_list` → `{"notebooks":[]}` ✅。
4. 憑證目錄(**未自行刪除**):`$TMPDIR` 下 `notebooklm-mcp-auth-*` 共 965 個,其中非空(含 slot 檔)157 個;我的 server 的目錄是 `notebooklm-mcp-auth-go_bn0ay`(0700,slot 0600,仍在使用)。其餘(Dec 4 03:35 的大批空目錄、含 slot 的舊目錄、11:16 的 `3m3co_cz`)是別的 session/孤兒。
   同機還有 6 個 `doppler -c prd -- nblm-mcp` 的正式 process 在跑(非本工作區,未碰)。
   遠端 Studio 產物隨 notebook 一併刪除;公網 feed/mp3/封面/PDF **不刪**(uploader 設計如此,show_id=zz-test-v0943rc,CLAUDE.md §四核可)。

0. **覆蓋自檢**:README 收工第 0 步的 grep 迴圈跑完,**無「未記錄」輸出**;37 支工具都出現在本檔。其中 `artifact_retry_failed` 只有「刻意不測」的記載(Phase 8),不算實測。

## 總結
**功能性回歸:無。** 37 支工具在 notebooklm-py 0.8.7 上全部照舊運作(`artifact_retry_failed` 除外,無 failed artifact 可測)。
整季兩集、四種停點(`continuity_unverified` / `output_unverifiable` / retract / 逾時 resume)、附件、發布、冪等重發全部符合預期。

**0.8.7 專屬判別點**
| 判別點 | 結果 |
|---|---|
| decoder null-status 重寫(每個 RPC 都過) | ✅ 全程數十次 RPC 無正常回應被誤判為錯誤、無錯誤被吞成空結果 |
| chat 串流 parser 重寫 + 新 `DEFAULT_BL` | ✅ (a)(b)(c) 皆過:references 只落在指名來源、續問 conversation_id 不變、strip 後無 `[n]`/`###`/`**`,無重複段落/半句截斷 |
| chat 配額改 raise `RateLimitError` | **inconclusive** —— chat 全程沒撞到配額 |
| Studio 建立被拒 → 伺服器錯誤 / 配額 failover | ✅ **live 命中一次**:slides 撞配額,`RateLimitError` 進 failover、pool-account-1 → pool-account-2 重送成功,`attachment_errors` 有 from/to 與原訊息(僅 manifest 出口有) |
| 認證:缺 PSIDTS 但 binding 完整的憑證放寬 | **inconclusive(live)** —— 7 槽全是 `refreshable=true`,沒有自然樣本;只有 local-checks §8 的單元斷言通過 |
| 憑證落檔不被重鑄(hash 對照) | ✅ 7 槽 sha256 全程不變,即使發生過 failover |
| 傳遞依賴升級 / `tools/list` | ✅ 37 支,MCP 協定層正常 |

**發現(非阻擋)**
- F-1 `podcast_attempt_adopt` 說明與實際不符(`attempt_id` 在 feedback_source_id 路徑也必填)。
- F-2 `cover_path` 沒有 MCP 寫入口;skill 的唯一工具有 Audicast 品牌鎖;自備封面要手改 manifest(與「manifest 只由 MCP 寫」警告衝突)。發布這一關在非 Audicast 節目上**需要人工介入**。
- F-3 CLAUDE.md §三 的 `/tmp/notebooklm-mcp-auth-*` 在 macOS 不是真實路徑(`$TMPDIR`)。
- 次要:`generate_slides` 回傳不揭露 failover;`episode_set_description` 的 `stripped` 恆為 true;`series` 的 manifest `revision` 在零新增重呼也會推進;scratch 低階下載 0600 vs 正式集 0644;NotebookLM 回 M4A 偽 mp3(publisher 正規化成真 mp3,公網驗證通過)。

**我方失誤(已更正)**:Phase 2 誤送一個 `noop` 來源到 main,於 Phase 3 前刪除並以 `source_list` 確認(見 Phase 2 附記),未影響任何生成。

**未結案項**
- O-1:本輪 slides 雖撞配額,未產生 pending 孤兒 —— 沒有重現,無法判定上一輪現象是否已被修掉(**inconclusive**)。
- 憑證目錄殘留:`$TMPDIR` 下 965 個(含 157 個非空),絕大多數非本輪造成;本 server 的 `go_bn0ay` 待主 session 於結束後清理。
- 公網 feed `zz-test-v0943rc` 上有 2 集測試內容(uploader 不刪檔,屬核可範圍)。
- 本機 `/tmp/zz-readback-*`、`output/series_manifest.before-cover.json`、`output/ep0*.mp3` 等產物留著無妨。
