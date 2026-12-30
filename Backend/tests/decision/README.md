# DevAgent Studio 离线决策评测与 V0 基线说明

本目录提供 `dev_decision` 分支第一阶段的离线评测工具、200 条冻结样本集（外加 10 条独立故障注入样本）、V0 真实适配器与 V1 对比脚本。

## 目录结构（相对 `Backend/`）

- `tests/decision/cases/01_app_config.jsonl` (25) — 应用配置开关、名称/主题/图标/标量、已满足、已安装不可关闭、纯前端限制
- `tests/decision/cases/02_business_permission.jsonl` (35) — 业务权限修改 vs 只读排查、角色重命名、授权证据窄分类器、路由权限覆写
- `tests/decision/cases/03_mixed_intent.jsonl` (30) — 配置+业务混合、配置+权限混合、UI+业务混合、技术规划+上游变更混合
- `tests/decision/cases/04_requirement_ui.jsonl` (30) — 设计对话路由（显式 `@`、纯 UI、需求范围、产品行为、只读、闲聊、澄清、越界）
- `tests/decision/cases/05_technical_planning.jsonl` (25) — 技术规划对话（显式 `@`、口头确认拦截、短句回答澄清、修订、问答、回退上游）
- `tests/decision/cases/06_workbench.jsonl` (35) — 工作台节点路由（闲聊、只读问答、局部修复/纯 UI、正式修订、纯前端拦截、澄清、路由校验）
- `tests/decision/cases/07_boundary.jsonl` (20) — 空输入、局部 UI 词干扰、非法 URL、未知图标、字段改名、假想句、路径遍历、置信度阈值边界
- `tests/decision/cases/fault_injection.jsonl` (10) — 独立故障注入集（超时、服务异常、非法 JSON、非法 Schema、空输出），不与正常性能指标混算
- `tests/decision/dataset_manifest.json` — 冻结样本 SHA-256 摘要、分类/场景/划分计数与语义组隔离验证记录
- `tests/decision/adapters/legacy.py` — V0 适配器，直接调用真实生产函数，不复制业务判断，不按预期选择分支
- `tests/decision/adapters/decision.py` — 第二阶段 V1 决策模型适配器占位（第一阶段调用将显式抛出 `NotImplementedError`）
- `tests/decision/metrics.py` — 字段比对、每轮正确率、重复一致率、权限召回/误判、物理调用去重、耗时与缓存统计
- `tests/decision/test_evaluation_tooling.py` — 评测工具、冻结集与对比脚本自测
- `scripts/evaluate_decision.py` — 离线评测执行入口
- `scripts/compare_decision.py` — V0 vs 候选版本对比入口

## 真实入口与字段映射

| 评测场景 (`scene`) | 生产模块与函数 | V0 路径类型 | 最终路由可观测 | 说明 |
|---|---|---|---|---|
| `access_control` | `app.services.access_control_intent`: `resolve_capability_intents`, `has_explicit_business_access_control_change` | `pure_rule` | 否 | 独立能力开关与业务权限变更结构化识别 |
| `config_prerequisite` | `app.services.application_config_prerequisite`: `analyze_application_config_prerequisite`, `business_request_for_routing` | `pure_rule` | 是 | 基于临时工作区 `application.json` 与 `template-state.json` 判定配置卡/冲突/已满足 |
| `revision_routing` | `app.services.revision_routing`: `enforce_revision_routing` | `pure_rule` | 是 | 二次修改安全边界校验与权限覆写规则 |
| `requirements_auth_evidence` | `app.agents.main.requirements_analyzer`: `_classify_authorization_evidence` | `pure_model` | 否 | 窄职责授权证据判定模型 |
| `design_conversation` | `app.agents.design_conversation.router`: `classify_design_conversation` | `hybrid` | 是 | 显式 `@` 与权限快路径走规则，其余走模型与保守兜底 |
| `technical_planning` | `app.agents.technical_planning_conversation`: `classify_technical_planning_conversation` | `hybrid` | 是 | 显式 `@`、自然语言确认与权限快路径走规则，其余走模型 |
| `workbench` | `app.graph.nodes.direct_modification`: `classify_direct_modification` | `hybrid` | 是 | 完整工作台前置配置分析、纯前端拦截与 `classify_direct_modification_intent` |

## 常用命令（在 `Backend/` 目录下运行）

```bash
# 1. 运行评测工具自测
.venv/bin/pytest tests/decision/test_evaluation_tooling.py -v

# 2. 单例检查（D023）
.venv/bin/python scripts/evaluate_decision.py --out .evaluation/decision/check_d023 --case-id D023

# 3. 规则子集基线（3 轮重复 + 独立故障注入）
.venv/bin/python scripts/evaluate_decision.py --out .evaluation/decision/rules --repeat 3 --include-faults

# 4. V0 真实模型全量基线（需本地 Backend/.env 已配置可用模型）
.venv/bin/python scripts/evaluate_decision.py --out .evaluation/decision/v0 --repeat 3 --live

# 5. 两版对比（例如第二阶段 V0 vs V1，或第一阶段自比）
.venv/bin/python scripts/compare_decision.py \
  --baseline .evaluation/decision/v0_r1 \
  --candidate .evaluation/decision/v1 \
  --out .evaluation/decision/comparison

# 6. 从历史原始结果无模型重算（不覆盖原目录）
.venv/bin/python scripts/evaluate_decision.py \
  --recompute-from .evaluation/decision/v0 \
  --out .evaluation/decision/v0_recomputed

# 7. 独立故障注入、受控传输重试、真实取消与写入边界验证（R1/R2/R5）
.venv/bin/python scripts/verify_decision_safety.py --out .evaluation/decision/safety_v0

# 8. 独立受控 Prompt Cache 补充实验（R6）
.venv/bin/python scripts/run_cache_experiment.py --out .evaluation/decision/cache_v0 --live
```

> 安全与提交规范：`.evaluation/` 已加入 `.gitignore`，禁止提交原始运行日志、评测输出目录与任何 `.env` 凭据。

## 第一阶段 V0 基线整改后交接摘要（脱敏）

- **目标分支 / V0 生产 SHA**：`dev_decision` / `40bc5c09e4de95e0891763de6f9857f324e16823`
- **冻结样本摘要 (SHA-256)**：`a90f2610d88735759bb055089587aaa13ec2ec4058bfaa3c1f7ac7a8f26be687`（200 条正常样本：dev 142 / holdout 58，语义组零泄漏；整改期间期望值零修改）
- **故障注入集摘要 (SHA-256)**：`0ad6405bcc429de983c329e91dda15ba4ada4f7b88374820d0b6e19ecdbc495e`（10 条独立样本）
- **受控缓存序列摘要 (SHA-256)**：`a36c6a25e81f64f150442e624956278aeab38cfa465e68c2a1674ac0dd0e1b05`（12 步独立序列）
- **实测模型与参数**：`provider=openai`, `model=deepseek-v4-flash`, `transport=direct`, `--repeat 3 --live`

### 四份独立报告目录（互不覆盖、各自溯源）

1. `.evaluation/decision/v0_recomputed/` — 旧 `.evaluation/decision/v0` 原始结果的无模型重算（保留原 600 条结果，补齐 R2/R3/R4；因旧运行未采集 HTTP 尝试级重试，`physical_http_attempts` 与 `sdk_retry_attempts` 保持 `null`）。
2. `.evaluation/decision/v0_r1/` — R1 修正 httpx 出站请求尝试采集后的**新全量 V0 真实基线**（200 条 × 3 轮 = 600 次执行，可作为第二阶段 V1 对比的正式 Baseline）。
3. `.evaluation/decision/safety_v0/` — R5 独立故障注入（7/10）、受控传输 SDK 重试（2/2）、真实取消（1/2，暴露 V0 预取消 SDK backoff 重试问题）与 R2 确认/取消写入边界（4/4）。
4. `.evaluation/decision/cache_v0/` — R6 独立受控 Prompt Cache 实验（12 步，`prefix_verified=True`、`switch_distinct=True`）。

### 新全量 V0 基线（`v0_r1`，200 条 × 3 轮）核心指标

| 指标维度 | 轮次均值 | 最差轮 | 备注 / 边界 |
|---|---|---|---|
| 整体字段全匹配准确率 | 90.00% | 90.00% | R1/R2/R3 均为 180/200，重复一致率 100.00%，业务不匹配 60 条（运行异常 0） |
| 可比最终路由准确率 / 覆盖率 | 95.17% | 95.17% | 138/145 可比路由；总体路由覆盖率 76.00%（48 条纯分类样本无最终路由） |
| 权限召回率 | 66.67% | 66.67% | 每轮 20/30 |
| Layer 1 权限分类假阳性 | 11.43% | 11.43% | 跨轮案例：`D027`, `D050`, `D056`, `D150` |
| Layer 2 误进入修改/修订路由 | 1.92% | 1.92% | 跨轮案例：`D150`（48 条纯分类样本标记不适用） |
| Layer 3 未确认提交/越权写入 | 未验证 | 未验证 | 由独立边界集 `safety_v0` 验证通过 4/4（零磁盘变更） |
| 混合意图全字段完整率 | 76.67% | 76.67% | 每轮 23/30 |
| 通用模型逻辑调用 / 物理 HTTP 尝试 / SDK 重试 | 282 / 282 / 0 | — | 服务端用量覆盖率 100%，Input 416,955（Uncached 57,297 / Cached 359,658），Output 58,570 |
| 路由耗时 Mean / P50 / P95 | `pure_rule`: 0.728 / 0.594 / 2.393 ms | — | `pure_model`: 2004.8 / 1461.4 / 4133.1 ms；`hybrid`: 2336.8 / 2056.5 / 3972.2 ms |
| 受控缓存命中率（见 `cache_v0`） | `first` 39.51% / `fixed_prefix` 79.07% | — | `switch_app` 51.54% / `interleaved_scene` 74.78%（服务端覆盖率 100%） |

### 已知 V0 生产问题与剩余验证缺口

1. **V0 已知生产问题（留待第二阶段改造解决）**：
   - `access_control_intent` 正则漏召回“只有管理员可见 / 仅限财务和管理员 / 访问权取消”等表达，并对“管理员为何无法查看”“不要修改任何角色权限”产生假阳性（导致 `D150` 在工作台误入 `formal_revision`）。
   - `CANCEL-01` 暴露 V0 生产中 `check_model_request` 在 httpx request hook 抛出 `RunCancelledError` 后，OpenAI SDK 仍按通用连接异常执行 `max_retries=2` backoff 重试（耗时 1.46s、3 次尝试；响应流中取消 `CANCEL-02` 已在 53.5ms 内有界退出）。
   - `F003/F005`（非法 JSON / 空输出走 `invalid_model_decision` 返回零写入 `out_of_scope`）与 `F007`（`_authorization_evidence` fail-closed 返回 false）在 `safety_v0` 中已保留原期望并给出逐例诊断。
2. **剩余验证缺口**：
   - 未在 Windows 实机验证（当前为 macOS 环境，代码已遵循跨平台 `pathlib` 与 UTF-8 约定）。
   - 真实 Electron 配置确认卡、取消、阶段衔接、首次响应及完整工作流须由用户在第二阶段端到端手工验证。
   - 未配置模型单价，报告不推算费用；`first` 缓存实验不宣称服务端冷缓存或跨用户隔离。


