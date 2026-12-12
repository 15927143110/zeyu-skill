---
name: zeyu-coding
description: 开发任务编排入口。仅在用户显式调用本技能时使用（输入 /zeyu-coding、$zeyu-coding，或明确说「用 zeyu-coding」）；不做隐式触发，不与 brainstorming、test-driven-development、review 等专项技能竞争。负责认入口状态、判轻重、检能力、按配置派发，不负责需求分析与具体实现。
compatibility: 支持文件读写与命令执行的任意 agent harness。重型子 agent 路径需子 agent 派发能力；无子 agent 时走 heavy-inline，无 git 时 ledger 改用文件清单。宿主工具映射见 references/portability.md。
license: MIT
---

# zeyu-coding：开发任务编排入口

这是编排器，不是开发生命周期的实现者。它决定「做什么、多大、交给谁、什么时候停」，具体实现纪律交给 TDD、调试、审查等专项技能。

## 加载表

| 文件 | 何时读 |
|---|---|
| references/heavy-mode.md | 判定为重型后，开工前 |
| references/review.md | 任何审查前（计划 / 阶段 / 最终，读对应小节） |
| references/configuration.md | 首次进入重型需要落配置、或读取配置时 |
| references/portability.md | 运行重型、需要映射宿主工具时 |

轻型流程全部在本文件内，不加载参考。

## 1 入口状态

- **A 需求已确认**：有需求/方案文档，或用户给出明确验收标准 → 进判档。
- **B 已有实施计划**：用户给了计划文件 → 校验计划是否合格（每阶段有动作、涉及文件、验收命令、依赖）；缺项补齐后跳过计划步骤。
- **C 都没有**：不臆造需求。轻型：一句话验收标准由用户给出即算确认。重型：停下问一次「有需求文档给路径，还是你口述我整理成一页验收摘要请你确认」。确认不了就搁置，建议另开会话用 brainstorming。需求确认不是本技能的工作。

## 2 判档

判档只读配置项 `tier_policy`（默认 auto）；判档结束后进入轻型就不再读任何配置。

- `auto`：按信号自主判定。重型信号 = 新增页面/接口/数据表、跨 ≥2 服务或 ≥3 模块、改契约/权限/schema、需要先写方案、>3 文件或超过半天、用户说「按方案/按计划/分阶段」；轻型信号 = 单点 bug、文案/样式微调、单文件小改、改法已明确、≤3 文件无需方案。信号一致直接开工并一句话说明理由；信号冲突或过于模糊时提问一次，推荐项置首并引用具体信号。
- `always_ask`：每次显式调用都问一次。
- `light_only`：只做轻型，遇重型信号停下建议切档。

用户点名档位时照办，不判不问。

**入口护栏（两档都适用）**：开工第一步核对用户前提与代码事实是否一致。现象记错、阈值/版本不对、目标不存在时，不按错误前提动手，也不代用户补建缺失的文件；给证据（`文件:行`）和两三个选项让用户定方向。「按现状验证、不改代码」是合法结论，按下面的「零改动结论」格式报告。

## 3 模式表

| 模式 | 规划 | 实施 | 审查 | 限制 |
|---|---|---|---|---|
| light | 主 agent | 主 agent | 自检 | 不派子 agent，不写计划文件 |
| heavy-subagent | 主 agent 维护计划 | 实施子 agent | 独立审查子 agent | 常规形态；主 agent 只派发与验收，不写产品代码 |
| heavy-inline | 主 agent 维护计划 | 主 agent | 主 agent 自审 | 仅当无子 agent 能力时；必须在汇报中声明自审弱于独立审查 |

重型默认走 heavy-subagent。heavy-inline 是能力缺失时的降级，不是平级选项。

## 4 两张停止表

**安全停止**（任何模式都打断，不得自行决定）：

| 触发 | 例子 |
|---|---|
| 不可逆或破坏性操作 | 删数据、删文件、重置 git 历史 |
| 安全敏感 | 动密钥、证书、权限模型、CI 配置 |
| 工作树外副作用 | push、部署、发布、动生产环境 |
| 计划彻底失效 | 达到 `fix_rounds` 后仍未收敛、再经 `replan_rounds` 仍不收敛 |

**流程决策点**（按配置问或自行决定后记录，不算擅自打断）：

| 决策点 | 处理 |
|---|---|
| 需求来源不明（入口状态 C + 重型） | 问一次 |
| 判档信号冲突 | 问一次 |
| 首次进入重型需落配置 | 按 configuration.md 走向导 |
| `stage_gate=on` 或用户要求 | 每阶段停 |
| 存在可并行阶段对（`parallel_stages`） | 问一次是否并行 |
| 最终合并/PR 方式 | 做完后由用户决定 |

## 5 能力预检（重型开工前）

检测四项能力，决定路径并记入 ledger：

| 能力 | 缺失时 |
|---|---|
| 子 agent 派发 | heavy-inline（见模式表） |
| git | ledger 改记文件清单+SHA256；审查包用快照 diff；不要求 BASE/commit |
| 宿主原生长等待 | 巡检降到心跳文件层 |
| 流程技能（§6 映射） | 按 `skills_setup`：ask 问一次 / local 从 `skills_source` 复制 / native 走 harness 安装 / off 用内置降级。选择写入配置，以后沿用 |

技能供给边界：只装项目级（`<repo>/.claude/skills/` 或 harness 对应位置），不碰全局；不联网下载第三方代码；安装后提醒「这些文件提交与否由你定，我不自动 git add」。用户选 off 或回答不了，按 §6 降级执行，不阻塞。

## 6 技能映射

| 职能 | 技能 | 不可用时 |
|---|---|---|
| 计划 | writing-plans | 按 heavy-mode 的阶段字段直接产出 |
| 实施纪律 | test-driven-development | 简报内最小要求：先写失败用例 → 实现 → 跑通 |
| 排障 | systematic-debugging | 复现 → 根因 → 最小修复 → 回归，禁止盲改 |
| 代码审查 | review 技能 | references/review.md |
| 并行派发 | dispatching-parallel-agents | 依次派发但预建各自 worktree |
| 隔离 | using-git-worktrees | 普通分支 |
| 分支收尾 | finishing-a-development-branch | 报告分支名与合并方式，交由用户 |
| 需求引导 | brainstorming | 建议用户另开会话，不代做需求 |

技能映射是给主 agent 的；子 agent 只需 TDD、systematic-debugging 或审查 rubric，不要要求子 agent 加载 using-superpowers。

## 7 轻型流程

1. 多步任务先列 1-5 条步骤与验证条件；一句话能说清的直接改。
2. 最小改动：只动必须动的地方，匹配现有风格，不引入未要求的抽象，自己引入的未用内容自己清掉。
3. 跑项目已有检查（测试 / typecheck / lint / build），能跑哪个跑哪个。
4. 报告：行为层改动 + 验证命令与真实输出 + 未验证项。

边界：

- 范围变大（schema/权限/契约/跨 ≥2 服务）→ 说明并切重型；需要用户拍板才问。
- 同一现象第二次修不好 → 立即转系统排查，不盲改第三次。
- 前提与代码不符 → 按入口护栏执行，不代建文件。
- 轻型除判档读 `tier_policy` 外，不读不写其他配置，全部用默认值；用户显式要求保存配置时才落盘。

**零改动结论的汇报格式**（排查后确认「不该改」也算完成）：

```
## 结论：未改代码
## 依据
- <文件:行> — 事实 — 与用户描述哪里不符
## 验证
- <跑过的只读命令/测试> → <真实输出>
## 可选项
- A …（推荐）/ B … / C 按现状验证
```

## 8 重型要点

完整流程在 references/heavy-mode.md，此处只记不可省略的硬门禁：

- 工作区 `<repo>/<workspace_dir>/<plan-slug>/`（`workspace_dir` 来自配置，默认 `.vibe-coding/runs`），ledger `progress.md` 是唯一事实源。
- 计划分级：≤3 阶段单文件 plan.md；≥4 阶段或预估 >30KB 用目录（README 总览 + 每阶段一份 + 按需续接文件）。
- 计划文件写权：计划 agent 产出 → 计划审查 agent 只提建议 → 主 agent 应用并记 ruling。
- 三套审查口径分开用，不复用代码审查审计划；读 references/review.md 对应小节。
- 只有「阻断 / 应修」进回流；「建议」记 ledger deferred，不拖住流程。
- 缺陷回流：达到 `fix_rounds` 后进入重规划，达到 `replan_rounds` 后安全停止。
- 巡检三层：宿主原生长等待优先；子 agent 心跳文件次之；转录巡检脚本只在 Claude Code 下补充。心跳：简报要求子 agent 每完成子任务向 `task-N-progress.txt` 追加一行时间戳状态。
- 最终收尾默认全分支审查 + 全量测试，一轮有上限修复后重跑。
- 并行：仅当 `parallel_stages` 允许且存在文件不相交、无接口依赖、可独立验收的阶段对时问一次；开启时每阶段独立 worktree，派发遵循 dispatching-parallel-agents。

## 9 汇报

- 轻型：行为层改动 + 验证命令与真实输出 + 未验证项。
- 重型：ledger 摘要、rulings、deferred 项、走了哪些降级与并行、分支与合并方式、遗留风险。heavy-inline 必须声明自审弱于独立审查。失败如实贴输出。
