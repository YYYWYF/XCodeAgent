# 应用生命周期状态文件

## 设计边界

`developmentArtifacts.catalogError` 不是持久化字段。每次读取当前工作区时，按现有正式目录与变更快照实时计算诊断，只通过既有 AG-UI 响应展示；测试入口及开发操作继续使用相同判断。目录错误出现或消失本身不改写 lifecycle 或增加 revision，分支配置保存也不复制该字段。

- 生命周期文件保存应用身份、迭代身份、revision，以及开发执行的引用、待交互和短错误摘要；正式 Markdown/JSON、Build DAG、测试日志和会话记录按需从各自文件加载，不复制进生命周期或模型上下文。
- 阶段入口统一从磁盘读取当前正式产物，需求联合节点也读取已有草稿。开发前的恢复依次使用实时 Runtime、对应 Thread 的 checkpoint、现有工程文档；从实际节点带业务上下文继续，确认动作仍由用户明确提交。开发阶段的失败恢复保留现有合同。

## 权威边界

模板完成仍停在原“进入开发阶段”卡。只有本次明确进入开发的动作通过 `applicationPlanningRecovery.action=enter_development` 写入对应 Thread checkpoint 的 `planning_development_entered`；该动作不运行 Graph 或检查旧 Run/hash/lifecycle。重开只按当前 Runtime、该 checkpoint、当前文档恢复，不读取本地旧进入标记或 lifecycle 开发目录来隐藏计划卡。新 TechnicalPlan 确认后重置该事实。分支名在模板成功保存时以当前磁盘为准，磁盘空分支表不授权旧规划快照写回旧名称。

技术规划继续时，checkpoint 用于恢复这次修改要求、实际节点及中间上下文，修改基础使用当次读取的磁盘技术规划。创建新的 Run ID 后从该节点执行，不保存或比较请求／基线 hash，也不要求当前文档与上一次内容相同。新结果仍由原确认卡等待用户确认；生成失败保留技术规划节点归属，不自动切到开发阶段。

生命周期不保存结束任务归档或继续凭据。开发前（需求、UI、技术规划、模板生成与更新）的停止生成和结束任务统一等待后台真实退出；随后按实际节点显示输入框和既有“继续生成”入口。若已停在原生确认门，则继续显示原确认卡。应用重开也沿同一规则恢复。开发阶段的结束计划仍沿现有语义处理，不在本次修改范围内。

`/application-page-planning/run` 的 `applicationPlanningRecovery.action=resolve_thread|get|continue` 负责开发前恢复。冷打开先从本机会话元数据取得 Thread 候选，包括空阶段会话和二次修改的执行 Thread；`resolve_thread` 优先真实 Runtime，再按当前根 checkpoint 的阶段交接、修订来源和实际写入时间定位当前执行，不读取消息正文或按阶段高低选择。随后沿原 `get|continue` 读取节点与业务输入。没有本机现场时，只根据工程文档的内容和确认状态重建原审阅卡，或提供缺失节点的继续入口。继续请求只提交应用、工作区与 Thread，不提交恢复 hash、lifecycle revision、旧 Run 或恢复 token。原正式产物确认门和正常业务输入检查保持不变。

新电脑没有对应 checkpoint 时，lifecycle 中原电脑尚未写成文档的修改视为从未发生，不从元数据复活请求或修订；已经落盘的新草稿仍按文档状态审阅。停止后发送新的要求沿原输入流程处理，旧继续入口随新请求的执行事实替换。首次模板后台任务也接入停止动作，等下载、同步读取或原子提交退出后才返回；已经完成的文件保留。

TechnicalPlan 确认后固定进入模板处理。存在 `.devagentstudio/template-state.json` 就走模板更新，不存在就首次生成；不再以 `activeFormalRevision` 区分这两条路径，也不额外扫描目录来纠正分类。文件损坏沿现有读取错误处理。更新比较 `application.json` 的所需能力与 TemplateState 的已安装能力，一致就完成，有差异才调用模板引擎。没有原电脑修订身份也可完成更新并进入工作台；有本机 checkpoint 的正式修订保留原开发续接。完成后的导航复用现有回调，不再次启动 Bootstrap。

显式打开应用时，已有 Runtime 优先；冷进入先读取规划事实，再决定是否已完成，旧 `ready_for_workbench` 不能遮掉停止现场。UI 文档已确认而 TechnicalPlan 尚未生成时，文档恢复直接重建原“进入计划阶段”卡，不额外插入继续卡。已完成的规划 checkpoint 不复活已经消费或结束的开发续接。

执行恢复是可选能力，不是打开工作区或使用资产的前置条件。开发阶段只按当前线程实际存在的 checkpoint 恢复，没有现场时返回空执行恢复；开发前另按上面的文档规则恢复。两者均不从 lifecycle 的 Run 或运行状态补造执行。Lifecycle 的 `activeRunId` 不再与 checkpoint 的 Run 作恢复准入比对，交接期间由实际运行登记防止旧确认重开。应用身份和正式产物确认边界仍须核对。

显式 Workspace Attach 只释放无 checkpoint 且已退出的执行占用，保留资产正文和确认状态；规划阶段展示直接由文档或 checkpoint 提供，不回写 lifecycle；后续节点仍经过原有正式产物确认门。无可恢复执行的 Pending Build DAG 不占用新任务入口，文件仍保留。真实 Graph、Worker、子进程、已接受提交及 UI 生成不能被当作旧占用释放。恢复存储读取故障保留原占用并报告诊断，不阻断基础 Attach，也不冒充没有 checkpoint。

开发前没有 checkpoint 而文档待确认时，`applicationPlanningRecovery.action=get` 直接按文档重建原确认门；不调用模型、不重新生成、不自动确认。工作台开发会话仍使用 scoped Get 的 `extensions.documentReview` 和既有 `prepare_document_review` 动作。支持需求与产品联合文档、UI、TechnicalPlan、工作台 TechnicalPlan 修订草稿和 Pending Build DAG。当前草稿优先于旧正式版本；Attach 发现待确认草稿时不能将应用误标为已完成。没有待确认文档时保持空恢复，不要求补造生命周期字段或原电脑 checkpoint。

`checkpointAvailable` 表示当前线程实际存在 root 现场，不能以 Workflow 投影是否为空代替。已有普通现场时不提供文档重建；只有现场确实缺失，或带私有 `document_review` 绑定的既有重建稿已过期时，才发现文档重建候选。会话冷读取通过 scoped Workspace Attach 同时传入 `sessionId/sessionThreadId`，`session_checkpoint_reconciliation.py` 校验当前 root 的工作区、应用及 owner 后，只补原 Run 的执行索引和缺失归属；不运行 Graph、不改 checkpoint、不分配新 Run。其他会话、明确结束、更新的提交和真实在途工作均不能被旧现场接管。无作用域 Attach 不扫描历史会话，Get 不重建执行，仅允许清理已失效的结束任务继续凭据。

`protocols/workflow/resume_source.py` 对相同原 Run、相同确认内容使用当前 lifecycle 交互凭据，避免 Attach 重新签发归属后仍从 checkpoint 的旧镜像取不到或取错令牌；内容不同的旧确认继续沿原过期校验拒绝。已退出任务的 `running` 索引可按真实现场收口，不重新登记已经完成或明确停止的执行。

审阅配置摘要只包含 `auth.enable`、`authorization.enabled`、`datasource.type` 和内置数据库模式；仓库地址、显示名称、分支、配置 revision 及 JSON 序列化排版不使确认卡失效。正文和直接上游摘要继续保留。正常本机场景回归见 `tests.test_document_review_local_recovery`。

重建只读取当前路径和当前存储格式。文档缺失、损坏或直接上游未确认时明确提示并保留文件，不生成替代内容。新审阅绑定文档与上游摘要，重复请求复用同一现场；外部修改使旧卡片失效，再同步可审阅新内容。原电脑 Run 和会话凭据不作为新确认依据；已有本机 checkpoint 仍沿原恢复，真实在途工作不能被抢占。Pending DAG 只重绑本机执行归属，保留任务正文与规划依据。导入本地项目从持久化 lifecycle 读取应用身份，仅登记本机索引，不重写项目配置及资产。跨目录 Git 克隆回归见 `tests.test_document_review_cross_workspace`、`tests.test_document_review_workbench`，客户端 AG-UI 请求链回归见 `Frontend/tests/documentReviewRecovery.test.ts`。

`.devagentstudio/application-lifecycle.json` 保存应用身份、迭代身份、工作台开发执行和资源锁元数据。开发前的进度、恢复位置、继续入口和卡片展示均不读写该文件；Runtime、Thread checkpoint、工程文档直接驱动原界面。应用索引只负责统一列出和打开应用，不保存阶段准入事实；设计、计划或开发阶段均可进入工作台。`checkpoints.sqlite` 负责 LangGraph 技术断点；RequirementSpec、ProductPlan、UiDesign 和 TechnicalPlan 各自负责正式内容与确认状态；Build DAG、ExecutionRun 和 TestReport 继续负责执行和测试事实。

生命周期文件只承担冷启动、断线重连和显式校准，不作为渲染进程的实时轮询源。后端每次原子写入成功后，必须先通过主 Workflow AG-UI 流发送独立的 `application-lifecycle` 自定义事件，再继续投影对应节点或控制动作。工作台顶层 application store 按应用标识与单调 `revision` 合并冷启动读取、重连校准和实时事件；页面控制栏、应用大纲及 API 大纲只消费这一个 store。较旧的文件读取结果不得覆盖更新的实时 revision。

开发续接的 Run 可能已经完成并释放 active execution，但其“你想开发哪个页面或 API？”选择结果仍需恢复。`/application-lifecycle/run` 的 `get` 可同时携带 `sessionId`、`sessionThreadId`（缺一拒绝），仅在本次响应 `extensions.workbenchResult` 返回该会话最新已完成 Run 的标准 Workflow。投影由最新执行索引与当前 checkpoint 的 Run/Thread/owner/workspace/完成状态共同证明，只公开 `development_target_selection`；不扫描历史 checkpoint，不调用 Graph、不消费 continuation，不把该投影写入 lifecycle 文件。前端按会话隔离并发读取，断连收口、冷进入和显式状态同步时合并到原 assistant 回复并保存历史；新一轮正在执行、较新本地输入和跨会话迟到响应不能被旧结果覆盖。选择卡的可见性必须实际验收，后台 completed 不能代替前端完成。验收见 [结果恢复验证](WORKBENCH_RESULT_RECOVERY_VALIDATION_2026_11_03.md)。

## Schema 与一致性

顶层只保存 application 标识、UTC `updatedAt`、单调递增 `revision`、开发阶段活动 run 引用、按 runId 索引的 `activeExecutions`、按稳定业务标识索引的 `resourceLocks`、当前 revision impact/formal revision、错误和扩展容器，不保存 schema 版本字段。应用标识同时作为当前工作区业务身份，不再重复保存同值的 project 标识。不声明或保存 `initialization`、开发前 Thread、会话状态与 `iterationId`，读取仅接受当前模型字段，不将这些未声明字段带回响应或写盘。规划 Thread 由实时 Runtime 或本机历史定位；阶段交接只更新目标 checkpoint 和当前内存，不保存 Thread、stage、status 的元数据副本。工作台待交互与错误只嵌入各自 execution，避免一个页面的确认覆盖另一个页面。

写入使用同目录临时文件、文件 fsync、原子替换和目录 fsync。损坏或不符合当前结构的文件会显式拒绝读取，不根据旧索引、localStorage、checkpoint 或正式文档反向生成状态文件。所有状态文件和动作输入先经过 Pydantic 校验。

正式修订从开发工作台返回时，入口读取来源 Thread checkpoint 中已经展示并由用户确认的影响卡，冻结本次请求、目标和分支到目标 Thread。生成、修改和停止均只更新该 Thread 的执行事实；继续不比较 lifecycle revision、旧 Run 或 hash。模板更新完成后，既有开发续接事务仍在原开发边界建立，不把开发前进度写入 lifecycle。

本轮界面作用域 `planning_scope_id` 只保存在 Thread checkpoint，阶段交接时承接，供本机阶段选择和进入开发标记使用。它不进入 lifecycle，也不是继续资格。模板 Bootstrap 的状态和错误保存在对应 Thread 的 `template_bootstrap` 中；新迭代的初始输入卡以 `awaiting_initial_request` 保存在其 Thread。应用退出后若后台也已退出，运行中的 checkpoint 会显示原“继续生成”入口；已有原生 interrupt 则显示原确认卡。新电脑没有 checkpoint 时只按文档恢复，不复活原电脑未生成的修改。

## 新建应用界面阶段（由 Workflow 事实计算）

```text
collecting_requirement
  -> analyzing_requirement
  -> awaiting_requirement_clarification -> analyzing_requirement
  -> generating_requirement_document
  -> awaiting_requirement_document_confirmation
       ├─ revise -> analyzing_requirement
       └─ confirm -> generating_ui_designs
  -> generating_ui_designs
  -> awaiting_ui_design_confirmation -> generating_ui_designs
  -> awaiting_planning_stage_entry
       └─ enter_planning -> generating_technical_plan
  -> awaiting_technical_plan_confirmation -> generating_technical_plan
  -> generating_application_template_files
       ├─ success -> ready_for_workbench
       └─ failure -> application_template_generation_failed（原失败卡可重试）
```

UI 设计确认或明确跳过只会进入 `awaiting_planning_stage_entry`，不会自动执行 TechnicalPlan。只有交接到当前 PLAN 线程、通过 `gateId + artifactRevision` 校验的 `enter_planning` 动作才能进入 `generating_technical_plan`。用户确认 TechnicalPlan 后，有模板状态文件就进入 Graph 的模板更新节点，没有就由原确认回调启动首次 Bootstrap。模板停止或失败后沿原节点显式继续，不重放上游确认。失败、应用重启、再次打开和进入工作台都不会自动重新启动模板生成。

## 全应用生命周期与计划执行模式

创建流程与工作台开发执行分别记录。应用从创建开始就出现在统一首页列表并可进入工作台；开发前阶段取 Workflow 事实，lifecycle 不保存初始化进度，也不据此限制模板、开发或预览功能；
页面设计、代码生成、等待确认、失败、停止和验收记录在 `activeExecutions`，
不得反向把初始化改回待确认或运行中。不符合当前结构的阶段和字段不做迁移或兼容，
读取时直接拒绝。

每个 `WorkbenchExecution` 可选持久化 `ownerSessionId`，它是该 Workflow execution 所属可见 Chat Session 的稳定业务标识；旧 lifecycle 文件缺少该字段时按 `None` 兼容读取。`threadId` 仍只表示 Workflow/Graph execution thread，不等价于 Chat Session thread。DAG Planning application-level lock 的唯一 execution source 是 `phase=prepare_build_tasks` 且 `status=running/stopping`；PendingPlan 的 `awaiting_user` 归属由 Pending/DraftIdentity 的 `ownerSessionId` 投影负责，普通 Build、authorization bootstrap、Unit Test、Review、Acceptance 不因 active execution 或 `ownerSessionId` 产生 DAG lock。Confirm 接管、phase/status 更新必须保留原 `ownerSessionId`，不得重新猜测。

主 Workflow 获取范围登记时在 `activeExecutions` 中创建运行，并由后端从正式 ProjectPlan 计算资源集合。页面主目标、导航关联页、直接使用的 API 契约及其数据源，以及共享这些 API/数据源的其他页面和契约会原子写入 `resourceLocks`。当前阶段普通任务的 `resourceLocks` 作为可观测、可持久化的资源元数据，不参与普通启动门禁；同一资源键以最近一次运行记录为准。等待授权、修复确认、验收和停止仍保留登记；`finalize_project` 成功或用户明确“结束计划”清理该 run 当前拥有的登记。明确“结束计划”按当前 workspace、Workbench 类型与精确 runId 校验目标并清理 execution，不以原始 thread/session 拒绝；暂停仍保留 thread/session 归属校验。已停止的执行继续运行时，前端只提交旧 runId 作为同一执行的恢复令牌；后端仍验证同一 thread、scope 和 target，并在一次写入中转移旧 run 当前可见的资源记录。结构化测试阶段确认与审查阶段确认是仅有可跨 thread 转交 execution 的恢复动作，分别用于进入空白测试会话和审查会话；scope 与 target 校验不放宽。该令牌不参与 Graph 状态重建。

主 Workflow、创建规划与自由对话的异常或终止性业务失败，先按精确 Run 封锁后续 Agent/工具调用并终止受控命令及启动验收进程，再等待真实后台线程（含写盘和回滚）退出。清理不因 AG-UI 连接取消而中止；在途线程尚未退出时继续保留运行占用。退出后停止心跳、注销活动任务、释放工作区运行租约与规划线程锁。Workbench 的 `FAILED` execution、原始诊断、完整 `resourceKeys` 和 LangGraph checkpoint 保留用于显式重试，仅清除该 Run 当前拥有的 `resourceLocks`，不影响其他运行。Native Recovery 重试从失败记录的完整资源键重新申请恢复集合；若被后来的任务占用则拒绝覆盖，仍保留原失败与 checkpoint。重新生成的正式产物继续经过原确认门，不自动重试或确认。

用户点击停止或结束均终止真实后台工作。开发前通过 `end_planning_execution` 等待退出后释放占用并保留文件；随后 Runtime 重新读取 checkpoint 或文档，显示原确认卡或“继续生成”。继续不依赖 ended 记录，也不绕过正式确认门。开发阶段沿现有结束计划动作处理。后台尚未退出时保留占用并允许重试结束；网络错误不被当作停止成功。

普通启动不执行业务资源集合互斥，不放宽文件、命令、敏感操作或 Agent 工具权限。失败重试的资源重获单独检查后来 owner，防止旧恢复覆盖新任务；它不改变普通启动规则。`resourceLocks` 只保存稳定资源键和紧凑 owner 元数据，恢复全面业务互斥前应重新引入显式策略开关和冲突 UX。

资源登记成功产生的 lifecycle revision 必须立即到达 application store，因此当前页面控制栏在同一 React 提交中更新，不等待 Graph 首节点完成，也不通过重新读取文件猜测状态。页面与 API 目录暂不展示资源占用标识，后续统一设计只读取现有 `resourceLocks` 投影。

底部计划执行模式只按当前页面或当前 Workflow 身份读取 execution，并由 `execution.status + execution.pendingInteraction.type` 派生；`resourceLocks` 不参与输入或操作门禁，关联页面不会因资源登记进入只读状态。控制栏开放停止/结束、查看计划、Agent 授权、RepairPlanner 范围确认、失败后的重试/调整/结束，以及页面预览验收。最终 `page_acceptance=accepted` 是结构化动作；普通文本和澄清回答不能冒充验收通过。

Build 完成后，工作台 execution 会以 `pendingInteraction.type=test_phase_confirmation` 等待用户确认。该交互的 payload 携带 `mode=test_phase_confirmation` 和稳定 `testTarget`；前端创建新的测试会话/thread，并提交结构化 `clarificationAnswers.test_phase_confirmation={action:"confirm"}`，以 `resumeExecutionRunId` 替换原 execution。测试阶段构建检查完成后，`frontend_performance_confirmation` 作为独立的可恢复待交互类型承载执行或跳过选择；它只允许同一测试 thread、scope 和 target 恢复。集成质量门禁通过后，execution 会以 `pendingInteraction.type=review_phase_confirmation` 等待审查确认；前端创建新的审查会话/thread，并提交 `clarificationAnswers.review_phase_confirmation={action:"confirm"}`。确认节点完成后 execution 的 phase 立即更新为 `code_review`，顶部阶段与实际审查同步。

## 应用销毁边界

“删除本地项目”是独立于当前生命周期阶段的完整销毁事务，不再要求规划先自然停止。Electron 先调用 `/application-deletion/prepare`；后端按规范化 `workspaceRoot` 建立删除栅栏，拒绝新的 Workflow、独立 AG-UI 动作、模板写入、UI 设计生成和工作区命令，并取消已登记运行。同步命令使用独立进程组登记，删除时先终止、超时后强杀；前后端预览和 UI 设计预览也必须全部停止。已经进入同步模板线程或 UI 设计模型调用的工作会被等待到取消检查边界，确认不会再落盘后，接口才返回 `readyForTrash=true`。

停机后，后端按工作区正文、metadata 和已知 lifecycle thread 清理共享 SQLite 中的 checkpoint 行；工作区本地 checkpointer 还要关闭连接并逐项驱逐主 Workflow、创建规划和 Conversation Graph 缓存。进入不可逆 Stage B 后，后端还会清理当前工作区平铺的 `.devagentstudio/runtime/planning-recovery/*.json`；该附带清理失败只记录 warning，不阻断应用删除准备。单个 Session 删除先经 `/application-lifecycle/run` 的 `prepare_session_deletion` 动作：按可见 Session thread 和 `ownerSessionId` 对应的 execution thread 设置栅栏，停止其运行及受控子进程，收口 owned Pending、execution 与 Recovery，然后只删除这些 Graph thread 的 checkpoint/writes；成功后 Renderer 才删除本地 Session 文件。同工作区其他会话和 checkpoint 保留。应用删除随后释放 workspace lease、规划恢复锁和生命周期/模板锁，但继续保留阻止同路径新写入的删除栅栏。Electron 再终止仍在下载模板的 `git clone`，将环境级会话目录和整个受管项目目录依次移入系统回收站；因此项目源码以及 `.devagentstudio` 下的 lifecycle、正式文档、草稿、运行日志、报告、cache、UI 设计稿、模板 manifest、checkpoint SQLite/WAL/SHM 都随项目一起删除。项目目录成功移走后，Electron 调用 `/application-deletion/complete`；后端仅在确认 `applicationId` 与准备阶段绑定的身份一致且原路径已经不存在时，才释放 Workflow、模板、UI 设计和工作区命令四类删除栅栏，使同一路径可以创建新应用。最后才从应用索引移除条目，并清理 Chromium 中按应用、工作区、thread 和 change-set 保存的恢复键。

销毁默认不触碰平台级数据库加密私钥、用户 Skills、AGENTS.md、登录态、全局设置、外部 MySQL 数据、远程 trace 或 Git 远端。首页“仅移除索引”仍是另一项操作：它不停止运行、不删除会话，也不移动任何项目文件。

示意快照（省略无关字段）：

```json
{
  "revision": 27,
  "activeExecutions": {
    "run-orders-7": {
      "scope": "page",
      "targetId": "orders",
      "pageId": "orders",
      "threadId": "thread-orders",
      "ownerSessionId": "session-orders",
      "runId": "run-orders-7",
      "phase": "build",
      "status": "awaiting_user",
      "resourceKeys": [
        "page:orders",
        "page:order-detail",
        "api_contract:orders-api",
        "data_source:commerce-db"
      ],
      "pendingInteraction": {
        "id": "interaction-id",
        "type": "test_phase_confirmation",
        "basedOnRevision": 27,
        "payload": {
          "mode": "test_phase_confirmation",
          "testTarget": { "type": "page", "id": "orders", "label": "订单页" }
        },
        "artifactRefs": [],
        "createdAt": "2026-07-23T08:00:00Z"
      },
      "startedAt": "2026-07-23T07:50:00Z",
      "updatedAt": "2026-07-23T08:00:00Z"
    }
  },
  "resourceLocks": {
    "application": null,
    "pages": {
      "orders": {
        "runId": "run-orders-7",
        "ownerPageId": "orders",
        "mode": "exclusive",
        "role": "primary",
        "reason": "primary_target",
        "acquiredAt": "2026-07-23T07:50:00Z"
      },
      "order-detail": {
        "runId": "run-orders-7",
        "ownerPageId": "orders",
        "mode": "exclusive",
        "role": "dependency",
        "reason": "plan_dependency",
        "acquiredAt": "2026-07-23T07:50:00Z"
      }
    },
    "apiContracts": {
      "orders-api": {
        "runId": "run-orders-7",
        "ownerPageId": "orders",
        "mode": "exclusive",
        "role": "dependency",
        "reason": "plan_dependency",
        "acquiredAt": "2026-07-23T07:50:00Z"
      }
    },
    "dataSources": {
      "commerce-db": {
        "runId": "run-orders-7",
        "ownerPageId": "orders",
        "mode": "exclusive",
        "role": "dependency",
        "reason": "plan_dependency",
        "acquiredAt": "2026-07-23T07:50:00Z"
      }
    }
  }
}
```

RepairPlanner 若请求扩大业务资源范围，必须在确认载荷中给出 `requestedResources`，不能从文件路径猜测页面或 API。拒绝时不新增登记；批准时把新增资源与旧 run 当前记录一起写入，新资源与已有运行重叠也不阻断恢复。

参考架构映射：OpenCode 把 session 的 busy/idle 状态独立投影，不覆盖项目是否可打开的稳定事实；learn-coding-agent 的关键消息持久化与独立进度边界用于分离初始化门禁和执行恢复；Deep Agents 的 HITL 门禁只暂停对应执行。DevAgent Studio 因此把开发前运行事实保存在各自 Thread checkpoint，把产品级授权、RepairPlanner 确认和交付验收限定在 execution 投影中，以支持桌面端重启恢复；它不会把完整事件流、DAG 或工具结果复制进该文件，继续满足 128k 上下文预算。

初始化澄清与确认由对应 Thread 的原生 Graph interrupt 恢复，不在元数据重复保存。工作台开发 execution 的待处理交互继续沿既有 `id + basedOnRevision` 合同。

新应用通过现有 AG-UI 创建事务登记身份。TechnicalPlan 明确确认后，首次 Bootstrap 或模板更新沿现有交互执行；`template_bootstrap` 与 Graph 节点结果保存到对应 Thread，元数据不再接收初始化 stage/status/threadId。模板未完成时不自动重新生成，由用户使用原继续或失败重试入口。


### 正式规划修订的结束控制

设计/计划中的正式修订使用既有 `/application-lifecycle/run` AG-UI 动作 `end_planning_execution`，由请求 threadId 定位本轮规划，不另启业务 Graph。控制层等待本轮 Run、真实 worker 和命令退出，再将该 Thread 执行索引记录为停止并释放精确 Run 的运行租约，不改 lifecycle；读取 checkpoint 后显示原确认卡或“继续生成”。已经生成的文件保留，后续修改仍需重新生成并显式确认。等待退出超时保留修订及“重试结束任务”入口；不得把 End 失败转为 checkpoint 重试。工作台已经接管的开发执行仍沿原工作台 End 处理。

生成中 End 会使原返回设计请求断开。前端仅在后端确认 End 成功后，将这次断开作为正常结束收口；来源开发会话保留已交接记录，不显示取消引起的网络错误，也不撤销设计会话。真正的交接失败仍沿原错误处理。
