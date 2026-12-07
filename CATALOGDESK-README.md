# catalogdesk：离线展册签收凭件与阅览终端核验

仅使用 Python 标准库的可运行模拟，回答题目核心问题：

> 两份离线展册同名（《灯市图录》，称号 `dengshi-tulu` 沿用数期），
> 阅览终端如何证明自己打开的就是**馆方已验收的那一版**，而不是同名的另一期、
> 先到的校对建议或被改动过的字节？

答案不是“看书名”，而是一条**字节绑定的证据链**：

```
编录服务编制正式馆册字节（EXHCAT/1 整卷 + 章界 + 逐章 SHA-256）
   → 编录经办人签名编制 attestation
   → 馆方验收签收人对“精确字节”签署离线版签收凭件（bundle/manifest/body/章指纹 + 批准链）
   → 借出机按联络轮搬运凭件、整卷分块与按章导出件
   → 阅览终端用自己的信任锚验签凭件 → 逐章核对字节指纹/章界 → 校验本终端馆别与章节许可
   → 通过的章才进入可读范围；不符的章进“待核查”；真正打开时出具终端签名的真实读取回执并写入开放史
```

书名/称号只用于把多期串成同一条线；**身份由 `release_id + 整卷指纹 + 凭件 ID + 签名批准链` 共同确定**。

## 运行

```bash
# 端到端四个场景、30 项检查（无需第三方依赖）
python3 -m catalogdesk demo --state /tmp/catalogdesk-demo --fresh

# 只跑 catalogdesk 的 11 个测试（含两个基线短测的子进程回归）
python3 -m catalogdesk test

# 或跑仓库全部 21 个测试（proofdesk 10 + catalogdesk 11）
python3 -m unittest discover -s tests -v

# 查看某个终端持久化后的状态/可查范围/等待代价
python3 -m catalogdesk status  --terminal /tmp/catalogdesk-demo/04-old-terminal-cache/terminal
python3 -m catalogdesk history --terminal /tmp/catalogdesk-demo/04-old-terminal-cache/terminal
python3 -m catalogdesk receipts --terminal /tmp/catalogdesk-demo/04-old-terminal-cache/terminal
```

最近一次完整运行结果：**30/30 项检查通过**，报告在
`/tmp/catalogdesk-demo/CATALOGDESK-DEMO-REPORT.txt`（仓库内另存一份
`CATALOGDESK-DEMO-REPORT.txt`）。

## 题目验证点与系统行为对照

| 题目要求 | 实现位置 | 验证场景/测试中的证据 |
|---|---|---|
| Git 基线检出后跑「稿件候审」「经办留名」短测，看最终正文版本与实际交件人 | `baseline_checks/pending.py`、`actor.py`；报告 `BASELINE-FINDINGS.md`；回归 `tests/test_catalogdesk.py::BaselineProbeTests` | 基线 worktree `/tmp/catalog-task/baseline` 两测 EXIT=0；最终正文=作者 `rev-0001`（鼎沸），陈墨旧建议在 `merge-001/pending_merge(stale_base_revision)`；重启后 `actual_operator=chenmo 陈墨` 可查 |
| 编录服务增加对应具体字节的离线版签收凭件 | `catalogdesk/service.py`、`receipts.py::build_signoff_receipt` | 凭件含 `bundle_sha256/bundle_length/manifest_sha256/body_sha256`、每章 `absolute_offset/length/sha256` |
| 从正式签收的正文实际导出需要的章节 | `bundle.py` 按章界切片；`service.accept_release` 写 `exports/<ch>.bin`；`kiosk` 发 `chapters/<ch>.bin` | 导出字节 `sha256` 与凭件章指纹逐一相等；场景四第 2 天只传变化的 ch2（273 字节） |
| 记录与发行版相符的内容指纹、章界、可复核批准来路 | `bundle.py`、`receipts.py` | 批准链 `陆蘅(编录)→顾衡(验收签收)`，内嵌编录签名 attestation，凭件由验收人 HMAC 签名；终端用信任锚验签 |
| 阅览端独立维护真实接收文件、获准馆别、阅读权限、缓存空间 | `terminal.py`（自有目录 `bundles/ receipts/ cache/blobs/ grants 在 terminal.json/ trust-anchors.json/`） | 每个场景独立终端目录；`terminal.json` 存馆别与许可；`cache/index` 内容寻址；配额 `cache_quota_bytes` |
| 取件后先内容一致性核验，再开放已确认作品或待核查 | `ReaderTerminal.verify_release` / `open_chapter` | 调包终端把 R2 字节放到 R1 凭件下 → 判定 `binding_mismatch_pending_check`，`open_chapter` 抛 `chapter_pending_check`；单字节篡改被 `check_bundle` 捕获 |
| 给出真实读取回执 | `receipts.py::build_read_receipt`；`terminal.py` 写 `read-receipts.jsonl` + `opens.jsonl` | 每次 `open_chapter` 成功才出回执，绑定章指纹/来源/许可/凭件；回执由终端密钥签名，重启后可验真 |
| 同名但合法版本不同的两份完整馆册 | `catalogs.py` R1 第壹期·春灯 / R2 第贰期·秋灯；`demo.scenario_identity` | 书名/称号相同，`release_id/receipt_id/bundle_sha256/manifest_sha256` 全不同；两册各 3 章完整取件（`assembled=True, verdict=confirmed`）并各出 3 张回执；交叉调包双向被拒 |
| 一次正常中断重领 | `kiosk.py` 分块+检查点；`demo.scenario_interrupt` | 128B 分块共 15 块；第 1 轮交收据+3 块后断线，检查点落盘、当天二轮被日程拒绝；次日第 2 轮只补块 3–14，重组指纹通过，开 ch2 成功 |
| 单变书库正式版改变该验的内容；冻结同份凭件；接入端换获准章节得不同可读范围 | R1.1（仅 ch2 `顶沸→鼎沸`）；`demo.scenario_byte_bound` | R1/R1.1 的 ch1、ch3 指纹逐字相同，ch2 改变；冻结 R1 凭件（文件 sha 前后不变）验 R1.1 字节报 `bundle/manifest_digest_mismatch + receipt_chapter_claim_mismatch:ch2`；同凭件同字节下许可 `{ch1,ch2}`→可读 `[ch1,ch2]`，换发 `{ch2,ch3}`→可读 `[ch2,ch3]`，ch1 被 `permission_denied` |
| 旧终端只多落盘变化小部分；未变且继续获准章按同一可信指纹重用 | `terminal._build_plan` 指纹命中跳过；`demo.scenario_old_cache` | 第 2 天交付仅新凭件+ch2（正文 273 字节）；ch1 命中 R1 缓存同指纹（`chapter_fingerprint_reused` 事件），跨版正文逐字相同；缓存 3 个去重块共 852 字节 |
| 老馆阅读许可仍有效；借出机每天只接一轮 | `receipts.build_reading_license`（有效期约百年）；`kiosk.ContactSchedule` | 许可到期 `2126-*`，当前校验通过；三个场景都演示同日第二轮抛 `NoContactRoundToday`，中断/升级须 `advance_day()` |
| 二选一的核验路线，并把先可查范围、补齐等待代价、过往开放记录做进系统 | **选择逐章核对、陆续开放（路线 B）**；`ReaderTerminal.readable_overview/status_report/status_text` | 每章独立 `verified` 即进 `queryable_now`；`wait_cost` 给剩余字节与按轮预算估算的 `additional_contact_rounds_estimate`；`opens.jsonl`/`opened_index` 持久化“过往确已开放过”，换权后 ch1 历史仍在 |

## 馆册字节格式（EXHCAT/1）

```
MAGIC            b"EXHCAT1\n"                 (8 B)
长度字段          20 位十进制 manifest 长度 + "\n" (21 B)
manifest 字节     canonical JSON（sort_keys、紧凑、UTF-8）
正文区           各章 payload 顺序拼接
```

章 payload 本身是 canonical JSON：`{"v":1,"chapter_id","ordinal","title","text"}`。
它**不含发行期次**，所以同一章在单变新版里字节不变 → 指纹不变 → 旧缓存可直接重用。
manifest 每章记录 `body_offset`（相对正文区）、`length`、`sha256`；签收凭件再记录
绝对偏移、整卷 `bundle_sha256`、`manifest_sha256`、正文区 `body_sha256`。

终端核验分三层，逐层增强：

1. **凭件可信**：凭件与内嵌编制 attestation 的 HMAC 签名用终端预置信任锚验证，批准链完整；
2. **逐章可信**：每章实际字节（整卷切片或缓存块）重算 SHA-256，与签名凭件的章指纹/章界一致；
   全章齐备时重组正文区并核对 `body_sha256`；
3. **整卷可信**：完整 `catalog.bin` 到达后核对 `bundle_sha256` 与 `manifest_sha256`，
   这是“真实接收的那一份文件”的端到端证明。

采用路线 B 后，第 2 层通过的章立即可查，不必等第 3 层或整卷补齐；这正好匹配旧终端
小落盘、每日一轮联络和缓存重用的约束。若任何一层不符，章节/发行版状态为
`mismatch` / `binding_mismatch_pending_check`，只进**待核查**，不会被当作已确认作品开放。

## 权限模型（终端独立维护）

- 终端身份：`terminal.json` 中的 `terminal_id` 与 `hall_id`（馆别，如 `hall-old` 老馆、`hall-main` 综合馆）。
- 阅读许可 `reading_license` 由馆方权限主体（如 `hall-old-authority` 老馆借阅委员会）签名，
  绑定终端、馆别、称号 `designation_id`、发行范围 `release_ids` 与章节 `chapter_ids`（支持 `"*"`），
  带有效期；终端用信任锚验签并逐次校验。
- **凭件描述“这一版里有什么、指纹是什么”；许可决定“这台终端此刻能读哪些章”**。
  二者独立：同一份冻结凭件与同一批字节，换发章节许可后实际可读范围立即改变。
- 开放史（`opens.jsonl`、`opened_index`）只增不改；它是“曾经确已开放”的证据，
  不构成当前权限——每次开章仍重新校验许可与指纹。

## 传输与中断语义

- `LendingKiosk.publish_package` 从编录服务已签收的 `catalog.bin` 切固定块（演示用 128/512/2048B），
  并把按章导出件、凭件、`package-manifest.json`（每块哈希）放入机内包。
- `ReaderTerminal.fetch_from_kiosk` 每次调用占 `ContactSchedule` 的一轮；
  逐项入库并写 `transfers/<release>/checkpoint.json`（块/章/收据检查点）。
- 中断（`TransferInterrupted`）后已收项不丢；重领时按检查点与指纹跳过已得项：
  块按索引+哈希续传，章块按内容指纹命中缓存则零传输（跨版本重用）。
- `ContactSchedule(rounds_per_day=1)` 把“借出机每天只接得上一轮联络”做成硬约束；
  跨天用 `advance_day()`。等待代价在 `status_report()["releases"][*]["wait_cost"]` 中量化。

## 代码地图

- `catalogdesk/util.py`：canonical JSON、原子写、JSONL、SHA-256、时间。
- `catalogdesk/trust.py`：HMAC 签名/验签与终端信任锚集合（模拟信任边界，非生产 PKI）。
- `catalogdesk/bundle.py`：EXHCAT/1 整卷格式、章界、逐章/整卷指纹、`check_bundle`、切片导出。
- `catalogdesk/receipts.py`：签收凭件、编制 attestation、阅读许可、读取回执的构造与核验。
- `catalogdesk/catalogs.py`：同名两期 R1/R2 与单变 R1.1 的样例馆册、人物与馆别。
- `catalogdesk/service.py`：`CatalogService.accept_release`（编制→签收→导出→登记）。
- `catalogdesk/kiosk.py`：`LendingKiosk`、`ContactSchedule`、分块包、中断异常。
- `catalogdesk/terminal.py`：`ReaderTerminal`（状态/锚/许可/缓存/检查点/核验管线/开章/回执/历史/看板）。
- `catalogdesk/demo.py`：四个场景与 30 项检查、中文报告排版。
- `catalogdesk/cli.py`、`catalogdesk/__main__.py`：`demo/status/history/receipts/test`。
- `tests/test_catalogdesk.py`：11 个测试（含全故事 30 检查、字节/凭件/许可/终端/中断/篡改、基线短测回归）。

## 与既有 proofdesk 的关系

`proofdesk` 回答“修订件凭什么落稿、实际交件人是谁”；`catalogdesk` 是同一模拟世界在
**离线展册分发**上的延伸：把“只接受经核验依据的版本”和“人/件/版本可回溯”两条原则
落到不可变字节与签收凭件上。两者都只用标准库、都用 HMAC 模拟本地信任锚；
生产替换点与 `proofdesk` 相同：HMAC 可换非对称签名、许可可接标准令牌/吊销列表、
传输可换真实离线介质与断点续传协议。
