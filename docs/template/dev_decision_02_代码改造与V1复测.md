# 第二阶段｜Codex 实施决策模型改造并复测 V1

## 版本与分工

唯一目标分支为 YYYWYF/XCodeAgent 的 `dev_decision`，本轮核对提交为 `40bc5c09e4de95e0891763de6f9857f324e16823`。执行前读 AGENTS.md 和 docs/CODEBASE_INDEX.md，确认分支、HEAD 及未提交差异。若生产代码已变化，重新生成基线，不沿用旧分数。

1. 第一阶段由 Antigravity 或 Codex 负责评测。只修改评测代码、样本和说明。先运行实际 V0，再冻结样本摘要、预期标签、入口映射、报告、模型与运行参数。单独提交评测文件，禁止提交凭据与原始运行日志。
2. 第二阶段由 Codex 基于已含评测工具的同一分支实施生产改造。沿用冻结集复测，必要时只改测试适配器以匹配真实业务接口。不能修改期望值来消除回归。由用户完成端到端验证。
3. **分场景准入**：未取得有效 V0 的场景不启动生产替换。确认实际决策模型协议、可用配置与评测覆盖后才接入。全部评测由同一个 Codex 执行时也分两个任务和提交。跨工具交接使用评测提交 SHA、V0 生产 SHA、数据摘要、运行命令、入口及字段映射、脱敏报告和未测项。无需共享会话或本地绝对路径。

## 1. 前置核验

先核验 V0 交接单、真实模型协议及冻结样本，不把起步包的局部规则分数当成完整基线。若条件不齐，先补齐对应 V0。每个场景独立开关及验证，避免一次改造过大。建议依次接入权限和配置、设计与技术规划、工作台。暂不涉及 DAG 修改生成、Agent 路由及端到端测试。

## 2. 独立配置及调用层

沿用 Backend/app/config.py 的 Settings.from_env() 和现有环境选择逻辑。同步 Backend 下 .env.example、.env.st.example、.env.uat.example、.env.prd.example。

```ini
DECISION_MODEL_ENABLED=false
DECISION_MODEL_PROVIDER=jev
DECISION_MODEL_BASE_URL=
DECISION_MODEL_API_KEY=
DECISION_MODEL_NAME=
DECISION_MODEL_CUSTOM_HEADERS={}
DECISION_MODEL_TRUST_ENV=false
DECISION_MODEL_TIMEOUT_SECONDS=10
DECISION_MODEL_MAX_RETRIES=0
DECISION_MODEL_FALLBACK_ENABLED=true
DECISION_MODEL_SCENES=
```

- 上述为建议配置。关闭时不校验专属凭据、不初始化或调用决策模型。启用时校验协议、地址、认证、超时及场景白名单。场景逗号分隔，空值表示全部已接入场景。不得继承通用模型密钥、请求头或绕过现有转发限制。
- 在 Backend/app/decision/ 内按需组织 client、service、models，复用现有观测组件。统一调用、取消、超时、响应校验和异常处理。允许复用无状态连接池，禁止全局可变模型单例、全局业务 Prompt、跨请求会话及结果缓存。
- 按实际服务契约实现 Jev 适配。若缺少真实协议或样例，先完成接口、配置和可验证部分，保持未接入场景关闭，列出缺口。禁止猜测路径、认证、批量能力或虚构分数。
- 关闭或未灰度的场景维持兼容行为。启用场景不串行执行旧规则与新分类。模型失败时按配置最多降级一次至现有通用分类，仍不确定则只读澄清或提示重试。用户取消立即终止。保留必要兼容入口，不为 V0 评测复制旧生产实现。

## 3. 业务模块独立接入

每个业务模块独立定义问题、选项、判断标准、最小上下文和结果映射。固定内容在前，动态输入在后。关闭无关工具及历史注入。仅在服务支持且实测有益时合并相关问题。优先保持现有业务函数签名及返回对象。

| 位置（相对 Backend/app） | 修改要求 |
|---|---|
| services/access_control_intent.py | 区分显式开关、角色授权、咨询、故障及无关输入。替换 _explicit_switches、_business_access_control_clause_change 等语义正则，保留配置路径白名单。 |
| services/application_config_prerequisite.py、application_config_change_resolver.py | 用结构化字段替代 _has_config_request、_has_remaining_business_request、business_request_for_routing。保留完整原文和证据，保留值提取、冲突、安装状态及纯前端限制，不扩大埋点等原有支持范围。 |
| agents/main/requirements_analyzer.py | 替换 _classify_authorization_evidence，验证证据来自原文。保留权限事实抽取。区分本轮变更与完整需求已有授权，缺证据不能清空旧权限。 |
| agents/design_conversation/router.py、fallback.py | 区分咨询、需求、产品行为、纯 UI 和澄清。清理模型失败后仅凭关键词进入修改的路径，保留显式目标及 resolve_design_target。 |
| agents/technical_planning_conversation.py、protocols/technical_planning_conversation.py | 兼容 reply、revise、design_change。保留待澄清上下文、分步规划和版本校验。执行时核验有效动作及目标，禁止重跑同义正则或信任未校验的前端分类。 |
| graph/nodes/direct_modification.py、agents/direct_modification.py | 处理混合请求、问答、局部修改与正式修订。保留必要回复、流式体验及候选路径校验，避免简单问答强制串行调用两个模型。 |
| services/revision_routing.py、graph/application_planning_revision.py | 移除权限正则覆写和人为设定置信度 1.0。已验证的业务授权变更仍从需求开始修订。保留正式产物保护，混合业务修改不得降为纯 UI。 |

全仓检查 has_explicit_business_access_control_change、has_explicit_capability_change、resolve_capability_intents 调用方。将同一次处理中的结果用参数传递，禁止逐处改为模型调用。迁移完成后删除无引用的规则及 Prompt。兼容路径仍依赖的代码列入交接单，不提前删除。

## 4. 业务边界与观测

- 跨阶段读取最新有效产物，不新增 Graph State、checkpoint、复用键、本地决策文件。现有配置确认继续或取消流程仍依赖的状态单独保留，确认后不丢业务原文。不改变 AG-UI、写权限、用户确认、DAG、Build 及产物校验。
- 复用 agents/model_operations.py 和 observability/ 下的模型用量及计时机制。保留原业务操作标识，补充场景、实际 provider、规则版本、请求与物理调用关联、原始分类、最终路由、决策及路由耗时、降级原因。保留 Token、缓存、TTFT，未知为 null。禁止记录密钥及敏感正文。不要为测试新增产品 API。
- 运行受影响的既有单元测试和必要的局部自检。覆盖开关关闭、指定目标、权限误判、混合需求、超时取消、无效输出及确认边界。未连接真实模型须明确说明。按仓库要求更新受影响的代码索引。

## 5. 用第一阶段工具复测

在 Backend 下执行。切换到真实 V1 配置，保持其他条件一致，记录实际生效 provider、降级、取消和重试。不要在 V1 关闭开关后冒充旧版本。

```bash
python scripts/evaluate_decision.py --out .evaluation/decision/v1 --repeat 3 --live
python scripts/compare_decision.py --baseline .evaluation/decision/v0 --candidate .evaluation/decision/v1 --out .evaluation/decision/comparison
```

保持相同样本和测量边界，按需追加同时间窗口的 V0 复测。按场景列出准确率、权限召回、混合意图完整率、错误授权、全部模型调用数、Token、缓存、P50/P95 与失败降级。单列原纯规则路径的新增时延。参考目标为准确率≥95%、权限召回≥98%、错误修改授权为零。未观测项不判定通过。回归先修复再放量。交付变更清单、V1 SHA、报告、待修复项及用户手测清单（配置确认与取消、权限故障、阶段衔接、首次响应、异常恢复）。
