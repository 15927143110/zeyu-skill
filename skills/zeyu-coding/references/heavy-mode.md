# 重型开发：执行细则

判为重型后、开工前读本文件。角色按模式区分：在 heavy-subagent 中，主 agent 只拆解、派发、裁决、验收、记账，不写产品代码、不做独立审查；在 heavy-inline 中，主 agent 同时承担实施职责，但必须明确声明自审弱于独立审查。计划、简报、ledger 在任何模式下都由主 agent 维护（编排工件，不是实现）。

## 1 开工准备

1. 读取配置：`<repo>/.vibe-coding/config.yaml`（固定路径，不从 workspace_dir 推导）；不存在则按 configuration.md 走向导。
2. 能力预检（见 SKILL.md §5），确定路径：heavy-subagent / heavy-inline，记入 ledger 第一行。
3. 技能供给：流程技能缺失时按配置 `skills_setup` 处理（ask 问一次 / local 从 `skills_source` 复制 / native 走 harness 安装 / off 用降级）；只装项目级，不动全局，不联网下载；安装后提醒提交与否由用户定。
4. worktree：`worktree=auto` 时，git 仓库且当前在 main/master 就建工作分支；已在功能分支则不动。已处于宿主管理的 worktree 或 detached HEAD 时跳过。`always` 强制建，`off` 不动。
5. 建工作区 `<repo>/<workspace_dir>/<plan-slug>/`（`workspace_dir` 来自配置，默认 `.vibe-coding/runs`）。工作区必须被 .gitignore 覆盖，或用 `_temp/` 作为落点。
6. 每阶段派发前记 `BASE=$(git rev-parse HEAD)`；无 git 时记文件清单与内容哈希。

## 2 工作区与 ledger

```
<repo>/<workspace_dir>/<plan-slug>/
├── progress.md                    # ledger，唯一事实源
├── plan.md                        # 单文件计划（≤3 阶段）
│  或 plan/README.md + P<N>-xxx.md # 目录形式（≥4 阶段或 >30KB）
├── task-N-brief.md                # 本阶段：目标/允许文件/验收命令/BASE/报告格式
├── task-N-report.md               # 实施 agent 写，正文随意
├── task-N-progress.txt            # 心跳：子 agent 每完成子任务追加一行
└── review-<base>..<head>.diff     # 审查包
```

ledger 行格式：

```
Path: heavy-subagent (subagent: yes, git: yes, native-wait: yes)
Plan: AIDocs/xxx-实施计划.md (2026-12-12)
Task 1: complete (commits a1b2c3d..d4e5f6a; tests: go test ./... → ok)
Task 2: complete (commits ..., 2 deferred)
Task 3: replanning (round 1/2: 原做法导致迁移冲突，改为先建迁移再改代码)
Ruling: 阶段 3 迁移编号用 00060 — 方案未指定且 00059 已占用 — 错了需重排迁移
Restart: agent-xxx ctx=520k → 续接 agent-yyy（断点 task-3-brief.md:1-40）
Deferred: task-2 建议级 2 条（见 report 第 N 段）
```

规则：

- BASE..HEAD 写进 diff 文件名，不让 reviewer 猜 `HEAD~1`。
- 主 agent 的记忆不可靠（compaction 会清），ledger 是恢复的唯一依据。
- 续接简报从 ledger 生成，三部分：已完成 / 未完成 / 断点文件与下一步。

## 3 计划

输入：设计方案路径（入口状态 C 时为用户确认过的验收摘要）、仓库事实源、工作区路径。

每阶段必须含：动作（补差 / 仅验证 / 跳过）、目标、涉及文件、验收命令、依赖前置阶段（depends_on）；阶段间接口（契约、迁移编号、权限点）写死。

分级：

- ≤3 阶段：单文件 `plan.md`。
- ≥4 阶段或预估 >30KB：目录形式 `plan/README.md`（总览、阶段索引、阶段间接口）+ 每阶段一份 `plan/P<N>-xxx.md` + 按需 `plan/续接-P<N>.md`。派发时 brief 引用对应阶段文件，子 agent 不读整份计划目录。

方案缺失或与代码严重不符时，计划 agent 第一步做只读差距审计：任务清单 → 已实现 / 部分 / 缺失 + `文件:行` 证据，再裁剪阶段。不臆造需求，不重做已实现功能。

## 4 计划审查

计划 agent 产出后，派计划审查 agent，只依据 plan 与方案提修改建议（**不改文件**）。主 agent 应用修改并记 `Ruling`。审查口径见 references/review.md 的「计划审查」一节（不要套用代码 diff 审查）。

## 5 阶段循环（连续执行）

默认不在阶段间停；`stage_gate=on` 或用户要求时每阶段停。

1. 写 `task-N-brief.md`：只抽本阶段内容 + BASE + 工作区路径 + 允许改的文件 + 验收命令 + 报告格式 + 心跳要求。brief 必须从 plan 的最新版本生成；plan 在审查后变更时，尚未消费的 brief 要重新生成，避免 brief 残留旧契约（实测中两个独立 run 都遇到过此类污染）。
2. 派实施 agent（heavy-subagent）或主 agent 自己执行（heavy-inline）。派发时按配置 `models` 指定模型：`inherit` 沿用会话模型，否则用配置的型号字符串；计划取 planner、审查取 reviewer、实施取 implementer；verifier 用于收尾阶段派发的验证 agent（见「收尾」一节）。
   - 加载 test-driven-development（不可用按简报内最小要求）；遇 bug 用 systematic-debugging。
   - 不要要求子 agent 加载 using-superpowers（其 SUBAGENT-STOP 让子 agent 忽略自身）。
   - 设计级前端阶段加载配置中的一个设计技能；纯文案/样式微调不加载。
   - 每完成一个子任务，向 `task-N-progress.txt` 追加 `<ISO 时间戳> <状态>`。
3. 实施 agent：实施、跑验收命令、本地 commit（不 push）、更新受影响文档，写 `task-N-report.md`，只回四行：
   ```
   STATUS: DONE | DONE_WITH_CONCERNS | BLOCKED
   COMMITS: <hashes>
   TESTS: <命令> → <结果>
   CONCERNS: <一句话；没有写 none>
   ```
4. 生成审查包：`git log --oneline BASE..HEAD` + `git diff -U10 BASE..HEAD` 落到 diff 文件；无 git 时生成改动文件清单与内容哈希。派阶段审查 agent，给 brief、report、diff 三个路径作为最小输入，允许其定向读取仓库规则、契约文件、调用方和目标测试，禁止读完整历史方案。
5. 审查结论分三级：阻断 / 应修 / 建议。阻断与应修进回流；建议记 ledger deferred。
6. 回流：缺陷清单（编号、位置、现象、期望）交回实施 agent 修，修完交回原审查 agent 复验同一清单。复验是封闭检查：只逐条核对原清单是否已解决、有无修复引入的回归，不重新审全阶段、不扩清单。但**修复引入的新回归保留原严重度**——阻断级回归照样是阻断，继续按 `fix_rounds` 计数回流，不得降级为建议。与本次清单无关、且不影响验收的新问题才记 suggested/deferred。每轮回流算一轮；达到 `fix_rounds` 仍未干净则转重规划。
7. 阶段完成写 ledger：`Task N: complete (...; tests: ...; deferred: ...)`。

## 6 缺陷回流与重规划

- 第 1 到 `fix_rounds` 轮：同一实施/审查对修到干净。
- 达到 `fix_rounds` 后仍未收敛：判上游方案有问题。主 agent 停止代码级修复，重写该阶段简报（缩范围 / 换做法 / 拆阶段），记 `Ruling: 原因 — 新做法 — 错了的代价`，换新实施 agent 执行，再给 `replan_rounds` 轮。
- 仍不收敛：安全停止，向用户报告僵局与选项（缩范围 / 接受已知缺陷 / 放弃该阶段）。

## 7 并行

按配置 `parallel_stages` 处理：`off` 不并行；`ask` 且计划中存在满足以下全部条件的阶段对时，问用户一次是否并行（答案只作用本次；用户说「以后都这样」才写 config）；`on` 时满足条件即并行，不问。

- 允许改的文件列表零重叠
- 无接口依赖（B 不引用 A 的产出）
- 各自有独立验收命令

开启时：

- 每并行阶段独立 worktree/分支，遵循 using-git-worktrees；不可用时退化为预建普通分支。
- 派发遵循 dispatching-parallel-agents 规范；子 agent 仍只加载 TDD 或审查 rubric。
- 完成后按 depends_on 顺序串行合并；合并后跑一次合并点测试。
- 最终全分支审查兜底。

## 8 巡检（三层）

1. **宿主原生长等待**（优先）：有「等 agent 结束」的原生工具就用它；无则进入下一层。
2. **心跳文件**：主 agent 定时读取 `task-N-progress.txt` 的修改时间，超过 `silence_seconds` 无更新且 agent 未结束即视为疑似卡死。跨 harness 通用。
3. **patrol.py**（仅 Claude Code，补充细节）：读转录统计 context 用量与重复工具调用。

巡检间隔取配置 `patrol_interval_minutes`（默认 10，应不大于 silence_seconds/60）。每次派发后挂一次，直到所有 agent 结束。

重启判据（任一条命中即停止该 agent 并新建续接；宿主无停止 agent 能力时记录并继续）：

- context 超过 `restart_context_limit`（默认 500k，仅 patrol.py 层可测）
- 同一工具 + 完全相同的参数在最近 40 次调用里出现 ≥3 次
- 转录/心跳静默超过 `silence_seconds`（默认 600 秒）而 agent 未结束
- 最后一条 assistant 输出出现重复段落

续接简报从 ledger 生成。重启与续接记入 ledger。

**主 agent 不得以「挂后台等待」结束回合。** 派发后必须同步等到子 agent 返回再继续；宿主的长等待工具在 agent 结束时返回，用它；不能用「我挂了后台、回头再说」收尾——那会让流程静默中断。若确实要等待很长时间，在 ledger 记 `Waiting: agent-<id> (since <时间>)`，并在同一回合内继续轮询到返回或超时；超时按重启判据处理。

## 9 无 git 降级协议

git 不可用时，不只 ledger 变，以下 6 处一起替换，缺一不可：

| 原本依赖 git | 无 git 时 |
|---|---|
| `BASE=$(git rev-parse HEAD)` | 派发前对所有允许改的文件做 `sha256`，记入 brief：`BASE: <file>=<hash>, ...` |
| commit | 不 commit；改为每阶段结束把改动后文件复制到 `snapshots/P<N>/` 作为回退点 |
| 审查包 `review-<base>..<head>.diff` | 生成 `review-stage<N>.txt`：改动文件清单 + 各文件 sha256 前后对比 + Python `difflib` 生成的统一 diff |
| 最终全分支审查 `git diff <merge-base>..HEAD` | 对全部阶段快照中最先的 BASE 与当前文件用 Python `difflib` 做逐文件 diff，落 `review-final.txt` |
| worktree 隔离 | 跳过；在就地目录执行，汇报里注明「无隔离」 |
| 分支/合并 | 无；收尾报告列出改动文件与快照位置 |

无 git 也无「仓库根」时，工作区落 `<当前目录>/<workspace_dir>/`；当前目录不可写时询问用户提供可写目录，不默认使用系统临时目录。

ledger 中追加固定行：`Final review: <结论> (…; 全量测试 …)`，与 `Task N: complete` 并列。

## 10 子 agent 遗留物

实施/审查 agent 在仓库里留下的临时文件（`_temp/`、调试输出、中间截图）应在阶段收尾时列出。删除属于不可逆操作，列清单后由用户决定；不删就把清单写进 ledger 的 `Note:` 行。

## 11 收尾

默认 `final_review=on`：

1. 全分支审查：`git diff -U10 <merge-base>..HEAD` 的完整 diff（无 git 按 §9 用快照 diff）+ 方案 + 计划 + ledger 中的 rulings + 全量测试输出，派审查 agent（用 `models.reviewer`）按 references/review.md 的「最终审查」一节审。只允许一轮有上限修复（严重度阻断/应修），修完重跑全量测试。
2. 全量测试：派验证 agent（用 `models.verifier`；heavy-inline 下主 agent 自跑）执行项目定义的完整检查链，贴真实输出。
3. `final_review=off` 时只做第 2 步。
4. ledger 追加 `Final review: <结论> (...)` 行，与 `Task N: complete` 并列。

用了分支/worktree 时不自动合并；报告分支名、commit 列表（或无 git 时的快照位置）与合并方式，由用户决定。

## 12 常见失守点

- 在 heavy-subagent 中主 agent 亲自改产品代码或跑实现命令（验收类动作——看提交记录、看改动统计、读 report——是允许的；heavy-inline 下主 agent 实施是规则内行为，但自审弱于独立审查这一点必须写入 ledger 与最终汇报）。
- 巡检挂了不读，或只挂一次不重挂。
- 缺陷回流跳过复验直接进下一阶段；或把建议级问题拉进修复循环。
- 达到 `fix_rounds` 后仍硬修，而不再审视方案。
- 把已实现（仅验证 / 跳过）的阶段也派实施 agent，为「有产出」而过度修改。
- 计划审查套用代码 diff review 的契约。
