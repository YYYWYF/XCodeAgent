# 统一分析埋点、DAG 规划与 Build Baseline

## 配置与输出

在后端的当前环境文件中配置，重启后端生效。Electron 在启动时复用现有 `/health` 响应里的 `tools.telemetry.enabled`，重新启动客户端后读取新的开关。

| 模式 | 配置与行为 |
| --- | --- |
| `off` | 默认。前端跳过 `/telemetry/run` 提交，后端不创建分析队列、线程、客户端或文件，DAG 和 Build 不注册 Usage 回调，也不扫描 Prompt 或工具输出。 |
| `local` | 设置 `DEVAGENTSTUDIO_OBSERVABILITY_MODE=local`。后台将嵌套 snake_case JSONL 写到 `<项目根目录>/.devagentstudio/observability/<experiment>/events-*.jsonl`。 |
| `http` | 设置 `DEVAGENTSTUDIO_OBSERVABILITY_MODE=http` 和 `DEVAGENTSTUDIO_OBSERVABILITY_URL`，使用完整 HTTP(S) POST 地址。记录从内存直接进入 camelCase 批次。HTTP 失败只增加进程内计数。 |

显式 MODE 优先。未设置 MODE 且 `DEVAGENTSTUDIO_TELEMETRY_URL` 非空时，按旧设置使用 HTTP，并保留旧接收端的缺省 `userId`。显式 `http` 使用新 URL；仅在新 URL 变量未设置时读取旧 URL。任一启用模式只建立一条队列与一个 Sink。已有 `backend.log` 继续独立用于本地排障。

前端保持独立标准 AG-UI `/telemetry/run` 的 `emit_event` / `emit_trace` 动作。后端业务事实或片段终态可调用 `emit_telemetry_event(record)`、`emit_telemetry_trace(record)` 或 `publish(record, record_type)`，入口同步返回，无需 `await`。普通字典会在入队时冻结，字段校验和编码在后台完成。AG-UI 路由在边界校验外部结构，返回完整生命周期，提交成功表示调用完成。

当前严格字段以 [telemetry_models.py](../../../Backend/app/observability/telemetry_models.py) 为准。共有 `execution_trace`、`telemetry_event` 两类记录，省略值和显式 `null` 分开保留。默认 `occurred_at`、HTTP 批次 `sentAt` 采用固定 UTC+08:00 的 `YYYY-MM-DD HH:mm:ss`。片段耗时取单调时钟。HTTP 批次沿用 `{schemaVersion, batchId, sentAt, records}`，每批最多 16 条。字段平铺仅属于模型服务的 ES 写入方式。

每进程队列最多积压 128 条，每个提交限制为 2048 个结构成员和 16384 个字符。满载时丢弃最新提交。内存诊断可通过 `telemetry.diagnostics()` 读取 `accepted/written/sent/dropped/validation_failed/project_resolution_failed/local_write_failed/http_failed/pending`。后台不重试 HTTP。正常进程退出最多等待 250 毫秒清空，强制退出可能丢失在途数据。只有稳定标识、时间、大小、状态及真实用量属于 Build 分析数据。

## LOCAL 项目归属

后端片段沿当前工作流绑定的工作区落盘。前端的应用和会话创建事件通过原 AG-UI 请求提交项目根路径，由后台核对项目生命周期中的应用 ID。路径只参与路由。所有记录共用进程内一条有界队列和后台线程，每批最多 16 条，按项目目录分组写入。缺少可信项目归属增加 `project_resolution_failed`，项目目录写入出错增加 `local_write_failed`。失败记录在该次尝试终止，其他项目与业务正常执行。

工程扫描、模型工具和 Git 发布将 `.devagentstudio/observability` 排除在外，日志不参与 DAG 输入或摘要。历史公共目录中的 JSONL 原样保留。既有统计脚本可直接读取具体项目的实验目录，JSONL 字段和清单格式沿用原合同。

## 同一需求下的 DAG 与 Build 实验

在后端环境文件设置以下三个已有变量并重启。一次开启即可采集 DAG 和 Build 的性能数据，`FRONTEND_AGENT_TRACE_ENABLED` 和模型正文日志均可关闭。

```bash
DEVAGENTSTUDIO_OBSERVABILITY_MODE=local
DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT=baseline
DEVAGENTSTUDIO_OBSERVABILITY_SCENARIO=frontend-module-design
```

先在相同初始工程、已确认需求和技术契约、模型及参数、模板、工具和缓存条件下生成 DAG，按原流程确认并执行 Build。复跑时改用独立实验标签，场景保持一致。开发环境保留各自的 `<项目根目录>/.devagentstudio/observability/<experiment>/events-*.jsonl`、版本、实际 DAG 摘要、工作流 Run、PlanningRun、BuildRun 和重试清单。两个版本可生成不同任务和文件，按同一功能验收与代码质量标准判断。原 Build 报表仅处理 Build 记录，固定 DAG 的 compare 不能用于这类跨 DAG 实验。

| 记录 | 字段来源和统计方法 |
| --- | --- |
| 规划入口 | 选择 `context.business_stage=planning`、`data.span_kind=workflow`、`data.run_name=prepare_build_tasks`。每次调用独立计时，含正式输入装配、恢复、生成、校验、编译、Pending 写入和投影，排除入口外的工作区扫描、用户等待及后续 Build。 |
| 实际动作 | `context.extra.planning_action` 的 `generate`、`regenerate` 计入生成，包含失败、取消和过期确认触发的重生成。新草稿等待确认时为 `awaiting_user`。普通确认 `confirm`、前置阻塞或无效动作 `blocked`、幂等回读 `reuse` 单列，均不分配新规划身份。 |
| 关联 | 用 `identity.project_id/run_id/thread_id/operation_id` 和实验清单界定样本。规划服务分配 `extra.planning_run_id`，Build 从实际消费计划的 `confirmed_from.planning_run_id` 取得同一值，缺失时不推断。最终确认仅指向一次规划，需另计已失败、被放弃或被替换的各次生成。 |
| 编排和尝试 | 按 `trace_id`、`parent_span_id` 追踪 `plan_dag_sequential → unit_attempt → model_inference`。平台提供 `unit_id/attempt_id/generation_round/attempt_in_round`。本轮第 2 次起为 retry，全局第 2 轮起为 repair，两类可重叠，按唯一尝试计数。无效候选记 failed，即使后续重试成功。 |
| 消息和合同 | 每次实际会话在首轮前统计 `initial_prompt_chars/bytes`，按消息正文直接合计 UTF-8 大小，含预读注入，不含传输封装。无法拆分的分项留空。`contract_prefetch` 节点和实际补读工具分别记录 Reader 的 `contract_reads/contract_bytes` 增量，预读不计工具次数。后端每个新批次独立统计首轮，复用前缀不重复计费。 |
| 模型 | `model_round` 在一次尝试内跨批次递增。只汇总唯一模型片段的 input/output/total_tokens，含失败、截断、超时及取消。确定性任务和恢复候选不补造调用。供应商未单独暴露的 SDK 重发无法拆分。缺失用量与零分开，报告 complete/partial/unavailable 数量及完整覆盖率，部分小计不能代表总量。 |
| 完整性 | 逐 Trace 核对根 `metrics.model_spans` 开始数与唯一模型终态数，核对 `tool_spans/node_spans`、父链、坏行和管道丢弃诊断。节点数包含首轮大小记录。仅在取得首增量时统计 TTFT 配对，检查 `duration_ms = ttft_ms + output_duration_ms`，无配对保留 null。 |

开发活跃时间按生成和关联 Build 调度根耗时计算。区间重叠时取并集，边界不完整时只报告累计活跃耗时。并发尝试、模型和已包含的子阶段不再加到根耗时。旧版本没有的阶段标为不适用。单次配对只能说明本次样本。

以下为离线测试 `test_local_adapter_and_parent_chain` 的 JSONL 节选，省略部分字段。模拟模型共调用 4 次，每次输入 5、输出 2、合计 7 Token，非流式调用没有 TTFT。耗时仅用于核对记录结构。

```jsonl
{"context":{"business_stage":"planning","extra":{"planning_run_id":"planning-4284e65d11594b4bbf6257db5b6d04dc","planning_action":"generate","unit_id":"page:orders","model_round":1}},"data":{"trace_id":"3c8aee8d16594458a086cab5516d7bf2","span_id":"3b24ff1769a54022a5141affcd5ce934","parent_span_id":"c461edac33c54dc98041c7d71d06d3bf","span_kind":"model","run_name":"model_inference","duration_ms":3,"status":"completed","model":{"input_tokens":5,"output_tokens":2,"total_tokens":7,"usage_status":"complete","ttft_ms":null,"output_duration_ms":null}}}
{"context":{"business_stage":"planning","extra":{"planning_run_id":"planning-4284e65d11594b4bbf6257db5b6d04dc","planning_action":"generate"}},"data":{"trace_id":"3c8aee8d16594458a086cab5516d7bf2","span_id":"ad8810704c0a40ad9c8e38451415e57e","span_kind":"workflow","run_name":"prepare_build_tasks","duration_ms":403,"status":"awaiting_user","metrics":{"model_spans":4,"tool_spans":0,"node_spans":5}}}
```

## Build 采集口径

- Build 根片段采用实际 `build_run_id` 和确认 DAG 摘要。每次调度调用有自己的 `trace_id`。任务按实际执行分配 `attempt_id`，重试和修复都有标记。工作流缺少独立 `operation_id` 时保留 `null`。现行调度器逐任务调用 Agent，`task_ids` 留给未来确有多任务同批调用的生产者。
- 前端记录实际注入的任务级 ProjectPlan 视图及任务列表文本，范围无法确定时记录所注入的完整 ProjectPlan 的大小。后端记录实际 WorkspaceSnapshot 投影和序列化任务包，其中包含分型实现契约。两边都记录拼接完成的初始 Prompt。每项分别统计字符和 UTF-8 字节。
- 模型耗时覆盖一次 LangChain 调用。用量来自 Provider Usage 或 LangChain 的标准用量字段，累计流式尾帧采用最后一个有效快照。每个模型调用只有一个终态，SDK 内部重发若未产出独立用量则无法单列。失败和取消有片段，缺失的用量保留 `null`。工具统计已返回的文本字节，未知结构保留 `null`，工具次数仍计入。
- 任务完成率分母为首次执行切片中的原 DAG 任务数，分子分别取首轮完成和最终完成任务。验收通过率同样使用原 DAG 任务作分母，另列验收覆盖率，跳过和无证据任务不计通过。修复规划、修复执行和重试的模型用量可沿父片段追溯，重试与修复子集允许重叠。多个调度调用组成一个 BuildRun 时，报告显示调度耗时合计，跨暂停墙钟保留 `N/A`。

## 前端页面上下文视图与归因

本地回归只验证请求视图、统计口径和报告输出。实际缓存命中、累计 Token 及交付耗时需按下文的配对 Build 方法测量。

页面任务的初始用户消息在模型边界按当前活动页重新派生，摘要预算和摘要后的恢复使用同一入口。原批次初始消息、任务包、正式结果及审计保持不变。执行指引和该页重试参考来自可信构造边界，不切割自由文本。API、公共模块与静态任务沿用原路径。状态仅省略其他待办任务 ID；完成事实、跨页自由文本证据、失败和平台有效检查仍保留。

两份核心规范继续完整读取、精确授权、版本复验和带行号完整性校验；模型使用原文视图。普通页面允许多个独立参考目录，例如 `<!-- frontend-context:reference steps=1,2,3 -->` 与 `<!-- /frontend-context:reference -->`。步骤取 1 至 4 的升序无重复子集，当前步骤不在列表时省略该段。内置目录前三步保持一致。标记只支持相对 `references/*.md` 的链接列表，正文、规则、验收或格式异常使整份文档回退。用户模板未标记时完整保留，不修改模板工程。修订、Repair、未解决错误和轻量任务不启用参考目录投影。所有业务字段、Schema、权限、导航及各步验收仍全程保留；当前没有可证明安全延迟的业务字段，不能把步骤名称作为删除依据。

普通页面第一步只读分析，第二步聚焦布局，第三步聚焦业务接入，第四步只读验收。第四步仅在标准对象与任务编译器完全相同时省略 example_refs。任务包缓存以完整输入快照和是否进入最终核对为键，规范视图按已复验版本、原文、步骤和回退模式复用。权限、错误状态及历史版本链仍逐轮核验。

历史裁剪需要闭合工具组和可信调用/返回/元数据指纹。先识别真实推进边界，再核对活动页步骤证据原文。有权威状态、单独成功推进且返回仅含步骤和权限清单时，仅去重更早的控制；最近一次成功推进仍完整保留，防止模型因缺少对话轨迹而重复推进。独立正文、未知协议、延期修复、告警、未解决错误、修订、Repair 及其他页面的控制消息继续保留。写入前版本必须同时匹配授权边界采样和实际写入校验，再以结果 digest 与文件身份绑定后版本。连续成功链只能证明物理版本的后继关系，不能单独证明模型不再需要旧正文。页面第 2 至 4 步保留实际可见的完整源码基线及之后的成功编辑；完整同版读取或完整写入可以替代更早的源码链，分段缺口、摘要丢失和版本不确定时保留可用交换。框架先行工具参数截断也保护同一工作集，不改变摘要索引。该保护计入 `blocked_reason_counts.active_source_dependency`，不是投影失败；严格采集合同同步接纳该原因。业务工具的默认范围直接使用框架常量（当前为 0 起始、100 行），账本不能按 2000 行误判 EOF，核心规范的显式 2000 行读取不变。失败、修订和 Repair 中任务参考继续完整保留，执行指引仍按真实步骤生成。当前步骤无合法恢复路径、修订/Repair、独立 AI 正文、未知元数据及混合调用继续保留。读取复用继续要求当前物理版本及完整可见正文，不继承旧版本。

普通页面第 2、3 步内，仅当后续完整写入交换匹配当前物理版本、旧版本可信可达且目标可重读时，移除过期读取并将旧写入替换为成功事实。最新写入仍保留。正式完成并切页后，独占目标的当前版本和可信前序版本均可裁剪，每轮重新核对，不永久删除原历史。

普通页面正式新增目标的读取由文件后端确认缺失后，保留工具错误返回和创建提示，单独记录预期缺失，不消耗失败重试。排他创建与落盘验证通过后仅关闭同任务同路径的记录。活动页或已成功完成页的独占目标读取失败不阻断其他已完成页独占源码的裁剪。当前页仍要求其他失败页成功完成、目标独占且文件身份可验证。写入冲突、同页失败、结构错误、未知目标及调用级失败继续保护。grep/Code Graph、唯一读取及无法判定语义的结果保留。工具配对损坏时恢复原历史并撤销本轮裁剪统计；原历史也不合法时沿原门禁终止。

scoped Build 的固定工具集合来自整批正式授权并集，图注册和最终请求一致；不再注册 execute、ls、glob、task、write_todos。文件工具原参数模型、权限、卸载、摘要和取消职责保留；System 取消通用 BASE/TODO/委派说明，使用受控文件说明，保留显式模型规则、用户 Skills 和独有 Memory。非 scoped 工厂不受影响。来源只通过构造点指纹识别，未知块不按关键词删除。

启用原观测开关后，最终模型门禁通过、调用 handler 前采集一次 `data.model.frontend_context`。调用级 ContextVar 只保存数值、身份和进程内指纹，回调必须匹配实际消息且只能领取一次，finally 解除绑定；摘要和其他 Agent 不领取主调用快照。观测关闭时不序列化或计数；统计失败不影响请求。不额外生成 Span、正文日志或模型调用。

| 字段 | 当前口径 |
| --- | --- |
| `context.extra.frontend_active_task_id/frontend_active_step_id` | 最终主模型边界的真实活动任务与步骤，原批次 `task_ids` 和父链保持不变。 |
| `frontend_context.categories` | 固定互斥一级来源，分别记录紧凑 UTF-8 JSON 字节与既有本地计数器估算 Token。无可靠来源的摘要、Memory、Skills 不按正文猜测，归入已知角色或 `history_other`。 |
| `frontend_context.sources` | 工程规范、模板 AGENTS、AI 正文、写入/编辑参数、其他调用参数，以及有回执的读取、grep、Code Graph、错误与其他返回的二级说明。二级不重复累加到一级合计。 |
| `estimated_total_input_tokens/classified_estimated_tokens/estimation_difference` | 分别计量整份 Agent JSON 结构和各分类；独立估算不要求可加和，差额可为负。沿用本地估算器，不调用远程计数接口。 |
| `coverage_status/unclassified_estimated_tokens` | 当前为 partial/null：供应商适配层附加、包装和无法定位的框架来源仍未知，不把未知填零。真实 SDK 体积继续使用既有 `request_*_bytes`。 |
| `projection.before_estimated_tokens/after_estimated_tokens` | 同一次最终边界投影前后，以相同 JSON 结构及计数器计量；摘要以前或早期构造阶段的节省不混入本次差额。 |
| `projection.removed_groups/reason_counts/conservative_fallback_count` | 最终请求视图中实际裁剪的工具组、固定枚举原因与保守回退。规范参考目录单独按文档计数。 |
| `projection.restore_reads/reused_reads` | 运行内累计的已知投影导致同任务、同文件、同版本真实重读及实际复用次数，不能跨模型轮次简单相加。 |
| `tool_count/tool_sources` | 实际最终工具数量、已知工具名称、构造来源、Schema JSON 字节与本地估算 Token；不记录描述或参数正文。 |
| `system_sources` | 按构造点区分 Build/显式模型规则、文件说明、Skills、Memory 和 unknown。来源独立片段估算不保证可加和为 SDK payload 大小。 |
| `projection.candidates/removed_kind_counts` | 本轮候选组包含保留组。实际移除按组互斥计入 write_arguments、stale_read、duplicate_read、same_step_stale_read、same_step_stale_write、completed_page_successor、redundant_step_control 或 other。redundant_step_control 是本轮省略的推进交换组数，同一组可在多个请求中被省略，不能累加为减少的模型调用次数。completed_page_successor 指已完成页依靠后继链裁剪的组，已完成页当前版本计入 other。 |
| `projection.expected_missing_count/expected_missing_resolved_count` | 本次运行累计预期缺失读取次数和已验证的对应创建次数。重复探测可对应一次创建，不能相减推算待创建文件数，也不能跨请求累加。 |
| `projection.isolated_failure_count` | 本轮实际裁剪时已证明与被裁剪组独立的失败键数，每键最多一次。无裁剪或回退时为零，原失败仍保留。 |
| `projection.blocked_reason_counts/blocked_estimated_tokens` | 每组一个互斥主阻断原因；被阻断 Token 沿用本地计数器，不代表可保证节省量；未知为 null。关闭观测时不额外计数。 |
| `projection.elapsed_ms` | 最终请求历史投影耗时，不含任务包、规范组装和模型耗时。context-analysis 按有效样本展示 P50、P95 和最大值，回退为 null 时不计入。 |
| `projection.context_rebuild_count/context_rebuild_reason/retired_tool_call_count` | 本次 Agent 累计交接次数、最近触发原因和已退出请求协议的工具 ID 数。原因是 step_boundary、round_budget、provider_budget；不代表删除了审计历史，也不是节省的 Token 数。 |

### 工具 ID 推理恢复与步骤交接（2026-12-26）

DeepSeek 可以在工具调用过程中通过原 ID 恢复客户端未显式回传的推理。Trace 或本地估算中没有 reasoning 正文不能证明供应商上下文不含历史推理。受控前端在全部工具回执闭合后重建请求视图；保留原始图审计，历史观察转为不含协议 ID 的交接数据，源码以当前授权和同版本验证后的完整快照交付。不会改写工具 ID 或关闭思考。

`context_rebuild.py` 在切换上下文阶段、页面或进入收尾时记录 step_boundary。Step 1 集中分析，Step 2/3 连续编码，Step 4 独立验收。Step 2 → 3 不主动重建或重置预算。段内达到 8 轮触发 round_budget，供应商输入达到 48000 Token 或高于本地完整请求估算至少 8192 Token 时触发 provider_budget。推理用量仅用于观测。阈值是收敛策略，不是供应商上下文上限；估算误差也可能触发交接。源码快照归入 `history_other`，现有 AI/Tool 分类仅计仍保留的原始交换；`removed_kind_counts` 不包含已转换的交换，交接次数及退休 ID 数应读取新增字段。详细 Trace 另有 `frontend_context_rebuilt` 安全计数事件。

本轮仅执行离线功能、语法和后端 health 检查，不运行真实模型、性能实验或生成工程复跑；实际 Token、耗时与业务结果由用户手动验证。Windows 的 stat/fstat ctime 差异、句柄期间变更及 CRLF 已由离线回归覆盖，仍需 Windows 主机验证。

固定开销和历史优化的离线功能证据在 `tests.test_frontend_fixed_history`：PAGE/API/SHARED 与非 scoped 工具注册、最终绑定及 OpenAI SDK 离线 payload 对照；同步/异步在完整新源码替代后移除旧参数；原始消息及严格读取复用不变；额外元数据推进、相关/未知失败及配对回退均受保护。`tests.test_frontend_active_source` 另覆盖活动源码链、真实默认读取上限和框架先行参数截断。离线证据自身不能证明线上收益。2026-12-26 的 04 工程真实配对见下方报告。Windows 文件身份差异由现有模拟元数据用例覆盖，仍需 Windows 主机运行验证。

严格子合同为 `Backend/app/observability/frontend_context_models.py`，嵌入现有 `TelemetryModelUsage`；Local 保留 snake_case，HTTP 沿原 Sink 对所有字典键转换为 camelCase（包括分类和原因键），枚举值保持原值。外部接收端需接受新增可选 `frontendContext` 及活动任务/步骤字段；本次未连接外部接收端验证。不改变既有 Usage 归一化、管道大小上限或丢弃策略。

原 `reports/context-analysis.md` 增加分类累计估算和加权占比、活动页/步骤首次与末次及平均/P50/P95/最大实际输入、首轮固定项、实际 Usage 配对误差、逐调用裁剪/回退/重读及最大输入身份；原 compare 同时包含此明细。缺字段显示 N/A，不把估算当作供应商实测，也不由字节推算实际 Token。04 工程已使用同一确认 DAG 真实复跑，保留了未达标中间版本、最后版本、逐轮源码/控制轨迹和质量结果，见 [完整报告](../../../artifacts/build-comparison-20261226-04-source-fix/REPORT.md)。该实验没有虚构原始 manifest 或缓存冷热条件，最新代码只有一次最终样本，不能宣称统计稳定收益。

### 本次实现验证（2026-12-24）

功能回归使用 Backend 的 `.venv/bin/python`，在 `langsmith.tracing_context(enabled=False)` 内通过 `unittest` 加载，避免测试向外部追踪服务提交。没有调用真实业务模型。

| 修改范围 | 文件（相对仓库根目录） |
| --- | --- |
| 请求与执行视图 | `Backend/app/agents/frontend/` 下 `context_guard.py`、`core_documents.py`、`execution_scope.py`、`generator.py`、`request_history.py`、新增 `model_step_context.py` 与 `scoped_prompt.py`。 |
| 工程规范 | `Backend/app/builtin_skills/frontend-engineering-standards/SKILL.md`，仅增加纯参考目录的投影标记。 |
| 原观测体系 | `Backend/app/observability/` 下 `build_performance_report.py`、`model_usage_callback.py`、`performance_report_sections.py`、`telemetry_models.py`，新增 `frontend_context_models.py`、`frontend_context_observation.py` 与 `frontend_context_report.py`。 |
| 功能测试与文档 | 新增 `Backend/tests/test_frontend_context_projection.py`；更新 `docs/CODEBASE_INDEX.md` 与本文。原实施方案文件未修改。 |

- 99 项通过：`test_frontend_context_projection`、`test_frontend_model_context`、`test_frontend_request_history`、`test_frontend_core_docs`、`test_frontend_context_guard_edges`、`test_frontend_build_harness`、`test_frontend_build_execution`、`test_frontend_file_versions`、`test_frontend_step_convergence`、`test_frontend_project_plan_context`、`test_frontend_design_execution`、`test_small_task_tool_recovery`、`test_frontend_skill_loading_prompt`。新增投影组另行复查 8 项通过。
- `test_business_acceptance_verifier` 的其余 30 项通过。全套扩展检查仍有两项既有失败：`test_all_phase_two_verifiers_have_positive_and_non_false_positive_paths` 因夹具缺少 `backend.foundation_contract` 抛出 KeyError；`test_upstream_conversion_verifier_supports_root_array_path` 期望 passed、实际 failed。二者均在临时目录解出的原始 HEAD 上独立复现，未改动相关业务验收实现或放宽断言。
- 改动的 14 个 Python 源文件执行 `python -m py_compile` 通过；`git diff --check` 通过；`curl -sS http://127.0.0.1:8000/health` 最终返回 `status=ok`。
- 前述离线批次本身没有性能结论。后续 04 工程真实 Build、88 项功能回归、5 项报告测试及生成前端的构建/行为对照已记录在上述报告。未改 Studio Frontend 产品代码，未运行 Studio 自身的 pnpm 构建或 Electron UI 检查。没有 Windows 主机，原有模拟 Windows 文件元数据回归通过，但不代表 Windows 原生运行验证。未验证外部 HTTP 接收端的新增字段。

## 记录和复跑

1. 选择可从同一起点恢复的真实项目。冻结已确认 DAG、需求版本、起始工程快照、Provider/模型、参数、模板、权限与工具环境、冷热缓存、验收套件和质量阈值。为每次运行恢复一份相同快照，冷热缓存分别设 Scenario。建议每个 Scenario 重复 3–5 次。
2. 配置 `DEVAGENTSTUDIO_OBSERVABILITY_MODE=local`、`DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT=baseline`、`DEVAGENTSTUDIO_OBSERVABILITY_SCENARIO=crud-query`，沿现有 Build 路径运行。根据根片段的真实 `build_run_id` 填写实验目录的 `manifest.json`。每次使用独立 BuildRun ID，每个进程会生成独立 JSONL 文件。
3. 在实验目录记录清单。下面的值是填写示例，质量门禁先于实验确定。复测时换实验标签和代码版本，验证其余字段与原始条件相同。模型中记录真实名称、供应商、转发方式和有效参数。工具环境可用稳定的配置指纹，验收套件可列实际命令与门禁。清单只供离线比较，存放于对应的分析目录。

```json
[
  {
    "build_run_id": "<根片段的 build_run_id>",
    "experiment_tag": "baseline",
    "scenario_id": "crud-query",
    "project_id": "<真实应用标识>",
    "requirement_revision": "<确认需求的版本或摘要>",
    "workspace_snapshot": "<相同起始工程的快照或提交摘要>",
    "task_plan_sha256": "<根片段的 task_plan_sha256>",
    "model": {
      "name": "<模型>",
      "provider": "<供应商>",
      "transport": "direct",
      "parameters": {"temperature": 0, "max_tokens": 16384}
    },
    "template_version": "<模板版本>",
    "code_revision": "<XCodeAgent 代码提交>",
    "tool_environment": "<工具版本、依赖和权限的可核对记录>",
    "validation_suite": ["<同一验收套件及命令>"],
    "cache_condition": "cold",
    "repetitions": 1,
    "quality_gate": {
      "minimum_final_rate": 1.0,
      "minimum_acceptance_rate": 0.9,
      "wall_time_tolerance": 0.05,
      "repair_count_tolerance": 0
    }
  }
]
```

从 `Backend` 运行：

```bash
.venv/bin/python -m app.observability.build_baseline_report summary \
  --input /path/to/project/.devagentstudio/observability/baseline --output baseline-summary.md

.venv/bin/python -m app.observability.build_baseline_report compare \
  --baseline /path/to/project/.devagentstudio/observability/baseline \
  --after /path/to/project/.devagentstudio/observability/optimized-v1 \
  --output build-baseline-comparison.md
```

报告固定分为 Prompt、整体 Token、交付效率与质量三部分。数值按 BuildRun 展示样本数、均值和中位数，逐片段展示 Task/Attempt 与 Span 父链。After 缺失时显示 `N/A`。数据损坏、Span 数目不符、模型用量缺失或条件不同会限制比较结论。质量通过需要最终完成、验收通过及覆盖率至少保持 Baseline 水平，并达到预设阈值；耗时和修复成本也须在预设容差内，才可根据 Token 下降判定该场景有效。

## 模型流式观测

`model_inference` 终态使用模型 Span 的单调时钟起点。`ttft_ms` 和 `output_duration_ms` 沿用既有 Callback 口径。角色、空帧、用量帧、合成帧和有效内容分别处理。单帧可以同时包含多个类别，各类别计数及跨度可能重叠。

| 覆盖维度 | 字段与单位 | 生产边界及关联 | 可见性限制 |
| --- | --- | --- | --- |
| 模型传输 | `transport_*_ms`、`transport_attempt_count` | OpenAI HTTP 请求和响应钩子、Anthropic SDK 创建及读取、Transmit HTTP/SSE；模型 Span 与 Callback Run ID | Anthropic 可能有 SDK 内部重试，Transmit 上游重试不可见。OpenAI 多次可见尝试保留最后一次原始帧及传输时钟，标为不可用于跨层配对。 |
| 原始流与 Callback | `raw_*`、`callback_*` 和原 `ttft_ms`，时间为 ms、参数为 UTF-8 字节 | OpenAI Chat Completions（含结构化流的底层 Chunk）、Anthropic Messages、Transmit 首候选 SSE；Callback 沿现有 LangChain 回调 | OpenAI Responses 原始协议数据为 N/A。已进入可观测流但没有帧时保留 0。非流式 TTFT 为 N/A。 |
| 模型配置和用量 | `requested_*`、`input_tokens`、`output_tokens`、`reasoning_tokens`、`finish_reason` | 实际 SDK payload 和 Provider Usage，带运行、任务、尝试、步骤及模型轮次 | 网关实际选项只在它回传时可核对。总 Token 代表供应商用量，不折算价格。 |
| 上下文 | 请求消息数与 `request_*_bytes`，已装配来源的 `*_prompt_bytes`、`task_context_bytes`、`project_plan_bytes`、`workspace_context_bytes` | 前后端 Agent 装配和实际 SDK 请求边界 | 字节使用紧凑 UTF-8 JSON 或原文 UTF-8。嵌入任务包的设计、规划及 Repair 不能独立分摊。消息比较最多检查 256 条。 |
| 缓存 | `cached_input_tokens`、`cached_write_input_tokens`、`uncached_input_tokens` 和 `cache_usage_status` | OpenAI/DeepSeek/Transmit 输入计数包含缓存；Anthropic 原始输入排除读写，规范化时各加入一次 | 读取率按规范化总输入。Anthropic 的未命中保留为原生普通输入，缓存写入单列。同进程 HMAC 前缀摘要可核对请求一致性，服务端是否命中以用量为准。 |
| 工具 | 参数字节及摘要、返回字节、`request_tool_results` 中的实际注入字节、权限及重复读取事实 | 工具执行中间件和前端实际授权，按同一 Trace 和 `tool_call_id` 关联 | 逐请求和模型终态的工具身份各保留最多 16 项。缺失注入证据显示 N/A。 |
| 执行和质量 | `dependency_wait_ms`、`dependency_ready_offset_ms`、`ready_wait_ms`、`start/end_offset_ms`、步骤与原验收计数 | 调度器在文件锁与容量过滤前登记就绪，任务执行包装器、真实前端步骤和文件事件记录其余边界 | 依赖等待从首次观察 Pending 计。关键路径要求同次完整 DAG 和唯一成功尝试，不含调度等待。API 任务无步骤。 |
| 详细 Trace | `agent_trace_file`、`callback_run_id`、`tool_call_id` | 既有 Trace 目录下的相对文件路径及原日志中的 `runId`、`toolCallId` | 关闭前端或 Data Source Trace 后量化仍可采集。历史记录没有对应键时不可精确关联。 |

Local 和 HTTP 都延用原 Schema 及 Sink。新增聚合字段可选，列缺失和显式 `null` 保持区别。采集关闭时沿原 Provider 类执行。摘要使用进程随机密钥，报告禁止把摘要当作跨进程的缓存匹配凭据。详细 Trace 继续使用原有消息引用、脱敏、文件权限和独立开关。

### DeepSeek 直连单次实测

同步工具请求显式请求供应商 Usage，在关闭详细 Trace 时采集到响应头 425 ms、首协议帧 477 ms、思考区间 478–616 ms、首工具增量及 Callback TTFT 均为 638 ms。输入为 302 Token，缓存读取 0 Token。此样本用于核对客户端口径。服务端排队、Prefill、实际 GPU 计算和网关缓冲仍需要对应服务端的时钟。

## 五维性能报告

在 `Backend` 执行。Windows 将 `.venv/bin/python` 替换为 `.venv\Scripts\python.exe`。

```bash
.venv/bin/python -m app.observability.build_performance_report summary \
  --input /path/to/project/.devagentstudio/observability/baseline

.venv/bin/python -m app.observability.build_performance_report compare \
  --baseline /path/to/project/.devagentstudio/observability/baseline \
  --after /path/to/project/.devagentstudio/observability/optimized-v1
```

`summary` 输出 `performance-summary.md`、`model-calls.md`、`context-analysis.md`、`cache-analysis.md`、`tool-analysis.md` 和 `task-analysis.md`。`--output` 指定目录。未指定时写入实验的 `reports/`，筛选或单文件输入使用独立子目录。参数包括 `--run`、`--build-run`、`--stage`、`--owner`、`--task-kind`、`--model` 和 `--step`，精确匹配实际字段，例如 `--owner frontend --step step_2`。

`compare` 的 `--output` 是 Markdown 文件。两个实验位于同一 `observability/` 时可省略，输出到 `comparisons/<baseline>-vs-<after>.md`。已有报告拒绝覆盖。跨项目和直接使用导出文件时传显式输出路径。输入支持 Local 实验目录、单独 JSONL 和显式导出的 HTTP JSON 批次。HTTP 仍仅使用内存队列。

完整性先检查坏行、重复 Span、父链、终态、根计数和模型用量覆盖。进程内丢弃或落盘失败需对应进程的 `telemetry.diagnostics()`。用量缺失显示 N/A。报告按需生成，原 Baseline CLI 仍可直接使用。跨 DAG 按 manifest 条件和真实质量结果并排展示，固定 DAG 增加原 Baseline 质量与成本判定。样本不足时以描述性结果为准。

## 开发单测对照回放

开发单测采用同一观测开关。按 `context.business_stage=unit_test` 和 `identity.run_id` 聚合 `unit_test`、`unit_test_repair` 根片段，并沿父链关联 `generate_unit_tests`、`unit_test.mapping_cache_hit`、`repair_planning`、`unit_test_repair_task` 及平台命令。模型片段的 `attempt_id` 和 `model_round` 关联本次 Agent 调用。首轮记录实际文字消息的长度及字节数，模型用量取供应商回包。命令片段记录实际子进程耗时，未跨入命令的环境错误仍由检查报告提供。

对照测量从同一工程快照开始，冷生成、缓存命中和失败修复各自配对。按唯一模型片段统计输入和输出 token、轮次及用量缺失数。阶段时间取根片段区间并集，跨确认的等待单列。把同一失败类型的修复规划、Agent 执行和平台命令耗时分别比较，并同时核对实际运行用例、门禁及重新确认结果。

## 集成修复对照回放

- 启用 `DEVAGENTSTUDIO_OBSERVABILITY_MODE=local`，用独立实验标签记录两批运行。在对照清单中为每个固定失败样本登记版本、同一起始工作区快照、实际模型及参数、缓存条件、检查命令、Run ID。对 `be2140e6` 基线从原模型服务取得逐次用量和调用状态，从原 AG-UI 运行与真实检查结果取得时间和质量门禁。前后的同一个样本应从两份相同快照各执行一次。
- 后端本地 `integration_test` Trace 按 `identity.run_id` 聚合初次检查、规划、修复和复测。按 `context.extra.attempt_id` 区分节点内的独立计划或任务，`repair_round` 关联修复轮次，`model_round` 记录该尝试实际开始的第几次模型调用。首轮 Prompt 大小来自 `initial_prompt`，工具返回大小来自工具片段，`repair_close_reason` 记录固定收尾原因。统计数据只含大小、状态和标识。
- 两个操作的 Token 和模型耗时只聚合 `span_kind=model` 的唯一片段。阶段墙钟用外层集成节点及不重叠的修复节点区间，跨确认的 Run 用清单关联，等待用户的时间单列。最终通过以平台检查和 `metrics.quality_gate_passed=true` 为据。缺失模型用量单列。至少完成 30 对可比运行后再判定合计 Token 降低 70%、修复链路墙钟 P50 降低 50% 和复测通过率保持。
- 后端执行扩展以变更前的提交为基线，按同一模型、参数、命令和起始快照配对。单独统计 `repair_backend_integration_code` 的编码与收尾调用、Token、墙钟 P50/P95，以及平台实际复测通过率和确认行为。至少完成 30 对后再核验 Token 和墙钟是否下降、既有可修复样本及确认行为是否有回退。


## 前端步骤收敛复测

同一份待 Build 工程、未改动的源码及正式任务计划分别复制到两个隔离工作区。在上一版和本版后端上分别执行同一批准任务，保持模型、模板、输入、技能和观测配置一致。每轮从初始快照恢复，按上面的 Baseline compare 命令比较模型用量、Prompt/工具返回字节、耗时、完成率和 Repair。使用 `FRONTEND_AGENT_TRACE_ENABLED=true` 记录相同 Task ID 的步骤明细，并按文件与步骤汇总以下字段。

| 事件 | 对照字段 |
| --- | --- |
| `frontend_file_mutation` | `frontend_step_edit_count`、`frontend_step_no_change_edit_count`、`frontend_step_revert_count` |
| `frontend_tool_permission` | `duplicate_read`、`duplicate_read_kind`、`frontend_read_repeated_covered_count` |
| `frontend_acceptance_rule_result` | `rule_id`、`status`、`file_path`、`line`、`file_version` |

本地同快照工具对照从 `Backend` 运行 `.venv/bin/python -m unittest -q tests.test_frontend_step_convergence.FrontendStepConvergenceTests.test_same_snapshot_write_comparison`。两边使用相同四次工具调用与相同初始字节，检查旧写入路径落盘四次，收敛路径落盘两次，最终字节相同。模型侧用量、耗时与成功率由真实 Build 对照独立衡量。

API 模块默认采用任务级执行，不再设置快速路径开关。前端本地日志继续记录 `frontend_tool_permission`、`frontend_file_mutation` 和模型/工具消息；API 权限事件含当前 `run_id`、`task_id`、`task_kind`，`step_id` 为 `null`，不产生 `frontend_step_transition`。页面仍记录四步切换，`source` 为 `agent`。通过 BuildRun、Task ID 和 Attempt 关联标准 Build 验收及 Repair 决策。对固定样本统计初始 Prompt 字节、累计输入/输出 Token、模型轮次、步骤工具次数、业务工具次数及返回量、总耗时、Repair 次数、验收通过率和最终完成率。离线脚本只能验证时序、权限和验收；真实模型用量、耗时及质量必须在相同项目、需求、模型和模板条件下独立复测。
