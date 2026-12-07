# 基线检出短测结果（Git baseline checkout）

任务第一步要求：**在 Git 开一处基线检出后，跑其工作树里的「稿件候审」和「经办留名」短测**，
分别确认最终正文用的是哪一版、实际交件人能否查到。

## 基线检出方式

仓库是浅克隆，唯一基线提交为 `3925a3e`（`Initial task materials 2446`，即当前 detached HEAD）。
用 Git worktree 开了一处**独立基线检出**（主工作树 `/workspace` 保留给新系统开发，互不污染）：

```bash
git worktree add --detach /tmp/catalog-task/baseline 3925a3e441dc27811a9d82e0fae306a08de4cb5a
git worktree list
# /workspace                  3925a3e (detached HEAD)
# /tmp/catalog-task/baseline  3925a3e (detached HEAD)
```

在该检出的工作树中运行（脚本自行把检出根加入 `sys.path`，导入的是**基线工作树里的 proofdesk**）：

```bash
cd /tmp/catalog-task/baseline
python3 baseline_checks/pending.py   # 稿件候审
python3 baseline_checks/actor.py     # 经办留名
python3 -m unittest discover -s tests # 基线全套 10 个回归测试
```

结果：两个短测均 `EXIT=0` 并打印成功句；全套 `Ran 10 tests ... OK`。

## 一、稿件候审 `baseline_checks/pending.py`：最终正文用的是哪一版

取证脚本在同一基线工作树内复现并打印落稿链（临时状态目录）：

- 初始 `ch1`：`青灯亮起时，阿苓穿过灯市。灯市如昼，人声顶沸。她在桥头停住，听见卖灯人说：“今夜的灯，只照归人。”`
- 作者**林岚**本人基于 `rev-0000` 提交 `人声顶沸 → 人声鼎沸`，交付书库后落为 **`rev-0001`（mode=`author_self`，操作者=林岚）**。
- 外包校录员**陈墨**持授权/凭据提交的校对建议是 `穿过灯市 → 走过灯市`，但它的 `base_rev_id` 仍是 `rev-0000`，
  晚于作者版、底本陈旧。书库把它收为 **`merge-001`，status=`pending_merge`，reasons=`['stale_base_revision']`**，
  原建议字节完整保存在 `pending_merges[0].package` 中，**没有覆盖现稿**。
- 最终第一章 `head_rev_id = rev-0001`，正文为作者已确认版：
  `……灯市如昼，人声鼎沸。她在桥头停住……`
  - 含作者版订正 `人声鼎沸`：**True**
  - 含校对建议措辞 `走过灯市`：**False**（仍为 `穿过灯市`）
  - 残留错词 `人声顶沸`：**False**

**结论**：先进入流程的校对建议不等于正式底本；最终正文用的是**作者已签字落库的 `rev-0001`**，
陈墨那一笔只是候审待合并件。系统以「实际落稿版本号 + 底本一致性」而非「谁先到达」决定正文。

## 二、经办留名 `baseline_checks/actor.py`：实际交件人可否查到

该短测走编辑站托管通道：陈墨在终端发起 hosted 请求 → 周砚的编辑站以责编权限封装并签发
`hosted_receipt`（其中 `actual_operator_id=chenmo`）→ 书库落稿 → **重启进程、从磁盘重新加载**后断言仍成立。

取证结果（重启后 `Library.revision_report()` 唯一一条修订）：

```
rev_id   = rev-0001
mode     = hosted_station
代表作者 = {'id': 'alin', 'name': '林岚'}
实际交件/操作者 = {'id': 'chenmo', 'name': '陈墨'}
经过的手 = 林岚(作者/授权源头) → 周砚(责任编辑) → 周砚的编辑站(编辑站/办理和留痕主体) → 陈墨(校录终端前实际操作者)
```

持久化留痕三处可交叉查到实际交件人：

1. `<state>/library.json` 的 `revisions[].actual_operator`（= `chenmo 陈墨`）与 `chain`；
2. `<state>/editor-station-state.json` 的 `actual_operator_log`
   （`actual_operator_id=chenmo, represented_editor=ezhou, represented_author=alin, chapter_id=ch1`）；
3. `<state>/audit.jsonl` 的 `revision_landed` 事件。

短测断言 `revision["actual_operator"]["id"] == desk.terminal.person.id` 通过。
**结论**：托管模式下「实际交件人」在重启后仍可查到——终端前操作的是陈墨，办理主体是周砚的编辑站，
代表的作者是林岚，三层身份各自留痕、互不冒充。

## 三、对新展册系统的直接启示

基线证明了既有校录系统的两条原则：**正文只接受经核验依据落定的版本**，且**人/件/版本必须可回溯**。
但离线展册场景里，同名称号跨期复用、终端与编录服务断联，仅凭书名或口头「这是验收版」无法证明身份。
因此新增 `catalogdesk` 子系统，把同样的原则落到**具体字节**上：

- 编录服务签发与整卷字节、逐章指纹、章界和批准来路绑定的**离线版签收凭件**；
- 阅览终端独立持有真实接收文件、获准馆别/章节许可与内容寻址缓存，**先核验后开放**，并出具真实读取回执；
- 采用**逐章核对、陆续开放**路线（见 `catalogdesk/` 与 `CATALOGDESK-README.md`）。
