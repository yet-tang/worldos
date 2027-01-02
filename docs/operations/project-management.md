# WorldOS 项目手册

**让世界先运行，让人物自己做选择，让小说忠于已经发生的历史。** 每位居民都有自己的认知和生活。作者定义起点与规则，角色的选择改变彼此的未来。设计依据见 [ADR 0001](../adr/0001-emergent-world-and-delivery.md)。

[阶段与进度](https://github.com/yet-tang/worldos/milestones) · [全部任务](https://github.com/yet-tang/worldos/issues?q=is%3Aissue) · [候选改动](https://github.com/yet-tang/worldos/pulls) · [项目约束](../../AGENTS.md)

## 第一次接手

1. 先读 [《沙洲 · 一升米》及其两本账](https://github.com/yet-tang/worldos/blob/14307707337a31f66bb63ac70a47e1fa45d7a7c8/examples/shared_granary.md)。这是固定候选版本的样本。看完故事再查第 2 至 6 回合，辨别共同账本、各自所知和作者补写。
2. 在 GitHub 查看对应阶段、父项、原生子项和阻塞关系。先核实目标分支、实际提交和最新评论。[Phase K 的验收](https://github.com/yet-tang/worldos/issues/46) 只覆盖当时的版本。判断生产状态须另查该版本的部署与验收证据。
3. 在具有仓库读取权限、已登录 GitHub CLI 的环境，用 Python 3.11 以上版本从仓库根目录核对关系。

```sh
python3 scripts/check_project.py
python -m pytest -q tests/test_project_check.py
```

第一条只读 GitHub，第二条使用离线样例，测试需先安装开发依赖。检查通过仅表示所查结构一致。审核者还须核实需求是否漏项、必要的边是否存在、人员是否独立、证据是否真实、是否有授权。读取不完整、关系矛盾或无法写回时，暂停派工，恢复后重新读取和去重。禁止用本地副本继续调度。

## 从需求到验收

以下编号用于定位设计和验收依据。**实时状态只在 GitHub Issues 维护。** G 编号是交付分组，保留原有 Phase 名称和代码历史。

| 分组 | 要回答的问题 | 验收依据 |
| --- | --- | --- |
| [G0 · 项目治理](https://github.com/yet-tang/worldos/issues/60) | R0 下一位接手者能否分辨已交付、待审和受阻的工作？ | [设计](https://github.com/yet-tang/worldos/issues/59)、任务关系、独审、可复现检查 |
| [G1 · 实验与行为证据](https://github.com/yet-tang/worldos/issues/64) | R1–R2 冲突真的发生了吗？行为是怎样一步步改变的？ | 逐事件核对统计、跨分支比较和 Phase L 机制顺序 |
| [G2 · 居民与共同生活](https://github.com/yet-tang/worldos/issues/66) | R3–R7 个人选择、秘密、人生目标、教训、有限机会和共同资产如何彼此影响？ | 从两人视角追踪长期后果，核对账目及 [R6a 实验资格](https://github.com/yet-tang/worldos/issues/68) |
| [G3 · 世界到小说](https://github.com/yet-tang/worldos/issues/69) | R8–R10 组合后还可信吗？读者能读懂人物吗？ | [组合独审](https://github.com/yet-tang/worldos/issues/70) → [同版本集成](https://github.com/yet-tang/worldos/issues/71) → [样章体验](https://github.com/yet-tang/worldos/issues/72) |

在分层 PR 中，验证每层的实际基线等于上一层交付版本。底层修正后重新核对受影响的每一层。只在栈顶修正一个问题，不能自动证明较早的独立版本也已安全。组合审查检查跨层影响，集成任务直接依赖全部必需交付与组合审查，阅读体验使用同一验证版本。

## 建卡和认领

- 用[任务模板](../../.github/ISSUE_TEMPLATE/task.md)先查稳定键，含已关闭项。每阶段对应一个 Milestone，功能用父 Issue，设计、实现、返工、独审和验收用可独立核验的子项。根规划可以独立存在。父项只汇总。
- 属于哪个功能用 **Sub-issue** 表达。若 B 必须等 A 验收，在 B 中设置 **Blocked by A**，并回读 A 的 **Blocking B**。正文引用、PR 链接和排列顺序都无法替代原生关系。先建节点，再连边，检查漏项和环。
- 每轮读取全部相关 Issue、评论、标签、负责人、里程碑、关系和 PR，核对分页完整性。使用项目经理技能时，只从当次回读临时生成调度输入，执行该技能的 `scripts/plan.py`，用完即弃。建议批次仍须按人员、资源锁、预算和授权复核。
- 每张执行卡只有一个负责人。先确认所有上游已经验收，再由主控更新标签、追加认领评论并回读，确认无人竞争后开工。角色分别遵循[本机开发协议](local-development-agent-protocol.md)与 [VPS 协议](vps-github-agent-protocol.md)。独审者不能是实现者。
- 分支上提交，用 [PR 模板](../../.github/pull_request_template.md) 关联原卡。PR 只引用，不自动关单。GitHub Actions 负责代码检查，不能代替架构、用户体验或生产验收。

## 哪些状态可以继续

每次状态变化只保留一个 `status:*` 标签，另发首行为 `STATUS: <STATE>` 的评论并回读。历史关闭记录保留原样，不从旧的 READY 标签恢复执行。

| 状态 | 处理 |
| --- | --- |
| PLANNED / BLOCKED / ESCALATED | 记录规划、缺少的条件或升级原因。不得开工 |
| READY / RUNNING | 前置、权限、负责人、预算和锁均已核实才可认领。回读独占认领后启动 |
| LOCAL_TESTED / REVIEW / CHANGES_REQUESTED | 记录候选、审查或返修。已存在的待审候选可以有未通过的前置，不能据此放行 |
| ACCEPTANCE | 等待独立验证或用户体验判断 |
| FAILED / CANCELLED | 记录最小复现或取消原因。取消不满足依赖。失败和阻塞等待明确恢复指令 |
| PASSED | 仅在验收证据成立后关闭为 completed，父项还须验证全部子项和总体目标 |

通过评论示例，方括号内容须用实际记录替换。

```text
STATUS: PASSED

验收人 [独立验收者及职责]
验收依据 [提交或镜像、测试命令和结果、可复现证据链接、审批结论]
范围 [已验证的交付、未覆盖内容、风险、实际用量和成本]
```

关闭后回读状态、关闭原因、标签和证据。上游重开、换版或证据失效时，撤回受到影响的验收，重开下游并标记阻塞。连续两次同因失败先诊断，累计三次升级。写入超时先核对远端结果，避免重复写入。

### 审查记录

审查结论写成结构化记录，不只写在评论散文里。记录放在**任务卡的评论**中，形式为一段隐藏的
HTML 注释，渲染后不可见，解析时按字段读取而不是猜测。

放在卡上而不是 PR 上，是因为核查工具读取的是 GraphQL 的 `repository.issues`，它不返回 Pull
Request；而 `PullRequest` 类型本身没有 `subIssues`、`blockedBy`、`blocking` 字段，无法并入同一张
关系图。写在 PR 评论里的记录核查读不到，等于没写。PR 仍可保留给人读的审查叙述。

```text
<!-- worldos-review-record:v1
reviewer: architect
reviewed_sha: 85a1920c38f8fe4fbc1bb213597dc7fe66eebe82
verdict: PASS
finding: P1 | src/worldos_core/experimental_state.py:65 | 共享存粮未纳入等价性校验 | accepted
-->
```

- 每次审查都必须留下一条记录。即使没有发现问题，也要写 `verdict: PASS` 且不含 accepted 发现。
  空结论本身是数据，否则算不出误报率。
- `verdict: PASS` 不允许包含 `accepted` 发现，两者矛盾属于记录错误。
- 每条 `finding` 固定四段：`严重度 | 位置 | 说明 | 裁定`。严重度取 P1/P2/P3，
  位置取 `路径:行` 或 `-`，裁定取 accepted/rejected/duplicate/invalid。
- 字段未知、重复、缺失或格式不符时视为记录无效，核查会报错，不会静默跳过。
- `STATUS: PASSED` 的验收时间在 2027-01-03T00:00:00Z 之后，且没有任何有效审查记录时，核查报错。
  此前已关闭的卡不追溯。
- 最新一条审查记录仍为 `CHANGES_REQUESTED` 的任务卡不得验收。
- `python3 scripts/check_project.py --report` 汇总每位审查者的审查次数、各级发现数、
  采纳与驳回数及误报率。误报率 = 驳回 / (采纳 + 驳回)。

## 生产边界

治理、实现、合并和生产验收分别记录。生产由单独的 VPS 合同指定提交、镜像摘要、临时世界、清理及零污染核对。保护 `First Living World` 和 `临安新镇`。禁止直接改数据库、绕过 Control / MCP、暴露令牌或改写历史。重大变更按 [AGENTS.md](../../AGENTS.md) 的人工授权规则执行。
