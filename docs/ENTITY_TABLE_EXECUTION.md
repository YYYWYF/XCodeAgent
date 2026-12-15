# 实体建表接入

模拟数据库应用与普通实体共用“开发产物 → 实体”的标题、说明、字段设计与建表语句。建表语句页签生成 CREATE TABLE，供用户审阅并确认保存。模拟数据表有结构差异时，可选择“保留数据更新表结构”。AI 根据模拟数据库的当前建表语句与已保存的目标建表语句生成 ALTER，用户审阅确认后通过专用接口提交。

“模拟数据表”和“建表 DDL”共用结构差异清单，红色标记缺少字段，绿色标记多余字段。模拟数据表将实际字段与实体字段设计比较，建表 DDL 将当前展示的建表语句与实体字段设计比较。模拟数据表首次打开直接调用 refresh，先读取已有表结构，再校验目标 SQL。表已存在且实际字段读取成功后，页面按字段标识比对实际列和当前设计，目标 SQL 有问题时展示具体错误并禁止变更表结构。“刷新结果”位于表名工具栏。创建、重建或升级请求需要先确认当前 DDL。DDL 保存后返回页签会自动检查完整 SQL 结构，检查结果仍用于判断数据表操作。实际字段始终通过 database_columns AG-UI 读取。表未列出、操作在途、结果未知或读取失败时不展示实际字段。

模拟数据表的「当前建表语句」默认折叠。数据库管理服务通过 `GET /managed-database/datasources/{datasourceKey}/tables/{tableName}/ddl` 返回 `SHOW CREATE TABLE` 的实际定义。Studio 在共用读取入口省略列定义中直接声明的 `COLLATE`，保留表级 `COLLATE`、注释、主键和索引。支持实体 DDL 格式时，类型用大写，可空列用 `NULL` 表示。无表时隐藏，刷新时读取数据库最新结果。建表和重建提交时只返回操作回执。

字段从已确认的 `plans/technical-plan.json` 读取。平台重新核对 application.json 中的 REGISTERED 绑定与 `entities[].table_name`，不在详情入口给旧产物补前缀。字段需要修改时，走原有技术规划修订与确认，再刷新设计。

模拟数据表提交的目标结构唯一来源是已确认 DDL。后端直接核对 SQL 的完整物理表名、字段和约束。只有明确标注为唯一标识的正式字段才用作单列主键。正式规划中显式的 `id` 按业务字段处理，保持已确认的类型和约束。

仅内置数据库应用的实体 `name`、`description` 及字段 `label`、`description` 必须是非空中文文案，可包含 ID、API 等技术缩写，不能使用纯英文说明。技术规划提示词、生成及确认校验、正式修订提交校验均从 application.json 判断模式，外置数据库不增加此约束。表 COMMENT 取实体 description，字段 COMMENT 优先取字段 label；实体 ID、物理表名和字段名保持原有技术命名规则。不会自动翻译或改写已确认产物与已建表注释；需要通过技术规划修订、重新确认后再明确更新数据库。

点击“创建表”后展示确认提示，用户点击“确认创建”才提交。后端用正式 DDL 记录和当前注册绑定重新计算 previewHash，必须与预览一致且 confirmed=true 才调用 SaaS。技术规划和 DDL 各自经过明确确认。

Studio 使用独立 `/entity-tables/run` AG-UI 流，forwardedProps.entityTables 包含 action、workspaceRoot、entityId；模拟数据表创建和重建额外传 previewHash 和 confirmed，重建还必须明确传 allowDataLoss=true。各动作通过现有标准流发送消息、结果、状态快照、成功或失败和结束事件。密钥仅由后端使用。

- read_ddl：优先显示待确认草稿，否则直接展示已保存的 DDL 原文并返回 `confirmed`。首次无记录返回 `empty`。查看已保存记录不校验 SQL 是否符合当前设计，执行和交付时按各自入口校验。
- `import_ddl_from_database` 仅用于模拟数据库应用。点击「从模拟数据表导入」时读取实际表的 CREATE，作为目标建表语句的待确认草稿。导入标记是进程内布尔值。点击「确认并保存」后，正式记录保存实体 ID、表名、草稿 ID 和 SQL，允许保留实际表与实体设计之间的差异。
- DDL 动作从当前展示的 CREATE 表体提取列名，并通过 `ddlPreview.fieldDifferences` 返回相对实体设计缺少或多余的字段。每项含 `kind`（`missing` 或 `extra`）和字段 `name`。无法获得列名时返回空清单，原 SQL 仍可查看。
- `generate_ddl` 根据已确认的技术规划和需求重新生成 CREATE 草稿。「基于现有语句生成」提供同步实体字段和按意见调整两种操作。`generate_ddl_from_current` 使用已保存的 CREATE，传入 `draftId` 时使用对应的待确认稿。无 `feedback` 时仅在当前语句缺少实体字段时允许同步，有 `feedback` 时可按意见调整。模型默认保留多余字段。生成校验允许额外字段，要求新 CREATE 包含全部已确认字段，成功后签发草稿 ID。
- `revise_ddl` 携带当前 `draftId` 和 `feedback`，以审阅中的 CREATE 为修改对象。生成失败时保留现有草稿，成功后签发新的 `draftId`。
- `confirm_ddl` 携带当前 `draftId` 和 `confirmed=true`。核对用户确认的草稿 ID 和目标表后，生成的草稿还需校验 SQL。正式记录以原子方式保存到 `.devagentstudio/plans/entity-ddl/<实体ID>_ddl.json`。草稿中的上一版 CREATE 仅用于审阅。发起迭代时保留记录，实际使用时按当前设计检查 SQL。确认只保存工作区产物。
- prepare：读取正式实体和数据库绑定。本版正式 DDL 通过模拟数据库校验后签发执行指纹。待确认或校验失败时只返回表身份与 `ddlIssue`。

- execute：一次 `POST /managed-database/datasources/{datasourceKey}/table-operations`，只提交 `{mode: "CREATE", sql}`，HTTP 200 的 operationId/RUNNING 只表示受理。
- preview_upgrade：重新查询数据库当前建表语句，与已保存的目标建表语句一起交给 AI 生成 ALTER。提示词要求字符列继承表级配置，省略列级字符集和排序规则。读取失败时停止生成。生成结果等待用户审阅。
- 仅在实际表存在目标 DDL 未定义的字段时，升级弹窗提供字段勾选，默认全部保留。`preview_upgrade` 携带 `removeColumns` 时先核对实时差异。还有缺列或其他待同步差异时，先让 AI 生成普通变更，再将所选字段的 `DROP COLUMN` 追加到同一条 ALTER。仅有多余字段时直接生成所选删列子句。`upgradePreview.removeColumns` 返回本次选择，移除会永久删除所选列的数据。
- execute_upgrade：用户确认后，通过数据库服务的 `POST /managed-database/datasources/{datasourceKey}/table-alters` 以普通 JSON 提交展示的 SQL。接口接受一条属于当前应用已有表的 ALTER，支持新增列、修改列和新增索引。勾选移除字段时，Studio 按实时差异核对待同步字段以及预览语句中的删列子句，再附带 `allowColumnRemoval: true` 提交。数据库服务仅在此授权标记为真时接受 `DROP COLUMN`。受理后返回 JSON 操作回执，刷新结果时通过原操作记录查询最终执行状态并比对实际结构。
- 保留数据更新只通过专用 ALTER 接口提交。已有 `UPGRADE` 类型的操作仍可在历史记录中查询。
- rebuild：通过弹窗展示表名、删除全部数据的影响及确认勾选；每次打开确认均重置勾选。后端复核 SQL 指纹与数据丢弃确认，与标准预览启动共用启动锁，检查受控预览 PID 已停止后再次核对当前设计，再提交一次 `{mode: "REBUILD", sql, allowDataLoss: true}`。SaaS 负责表归属、外键引用、逐步删除/创建及应用占用检查。本地不会自动停服务、生成 DROP SQL 或把 CREATE 失败自动转换成 REBUILD。
- refresh：读取 SaaS 最近最多 100 条历史，使用当前表最新操作判断是否仍在执行或结果待核对。无在途或未知操作时先查已建表目录及实际 CREATE，再解析已保存的目标 SQL。目标语句必须显式声明 PRIMARY KEY，单独的 id 列不满足要求。校验通过后才调用 tables/check。目标未确认、无效或数据库服务明确拒绝目标语句时，返回 `preview.ddlIssue` 和 `tablePresence`，不提供执行指纹，禁止创建、重建、预览升级和提交升级。实际表存在且没有待核对操作时，通过 `actualCreateSql` 返回当前建表语句，读取失败时通过 `actualCreateSqlWarning` 提示。返回数据源必须与已注册挂载一致，检查期间上游设计变化时丢弃结果。

AI 预览按已确认的字段类型选择 MySQL 类型。文本和枚举使用 `VARCHAR(n)`，长文本使用 `VARCHAR(512)`，整数默认使用 `INT`，设计明确要求 64 位整数或超出有符号 `INT` 的取值范围时使用 `BIGINT`。小数使用 `DECIMAL(p,s)`，日期和时间点均使用 `TIMESTAMP`，布尔使用 `TINYINT(1)`。用于主键或普通索引的 `VARCHAR` 上限为 255 个字符。提示词也约定列声明顺序、审计时间表达式、单列索引写法和模型 JSON 输出格式。整数范围、查询用途和审计时间语义由模型根据已确认设计判断。

提交执行并收到 RUNNING 受理回执后，前端等待 10 秒自动刷新一次结果；无论该次查询成功、失败或仍在执行，都不再自动查询。提前手动刷新、刷新设计、切换实体或离开面板会取消未触发的定时器；同一实体内切换字段设计、模拟数据表和 DDL 页签会保留组件及原定时器。响应丢失或执行失败提示后仍由用户手动刷新，不自动重发建表请求；RUNNING/UNKNOWN 不再提交。刷新会读取应用占用，因此其他实体的在途操作也会阻止新提交。SaaS 应用占用与 CREATE 自身校验负责服务端并发保护，不依赖前端按钮状态。历史查询有条数上限，未找到原记录不证明请求未受理；结构检查才反映本次目标和应用占用。重新进入实体界面先只读检查，不缓存永久绿色同步标记。

重建受理后也复用 10 秒单次刷新。模拟数据表使用状态栏显示执行中、结果待核对和结构检查结果。操作记录可在数据源页查看。

实体刷新与数据源操作记录共用只读历史合同，接受 CREATE、CREATE_BATCH、REBUILD、UPGRADE、DROP、RELEASE。按 tableName 或 tableNames 的精确成员筛选当前表。已知操作类型时，标签展示对应类型和状态。只有受理回执时仍只展示状态。

SaaS 拒绝请求时，由 Studio 经 AG-UI `issue` 返回已知故障及建议动作。CREATE 收到 HTTP 409 / STRUCTURE_MISMATCH 时，引导用户刷新并查看数据保留升级方案。资源占用、归属冲突、异常响应或网络错误均先核对原操作或当前结构。新提交会清除上次结构检查展示。部署 `springboot-template` 的新版 `engine-service` 后，将 Studio 后端的 `DEVAGENTSTUDIO_MANAGED_DATABASE_BASE_URL` 指向该服务地址。本地组合服务默认监听 `http://127.0.0.1:18080`。

重建仅在提交时检查平台管理的标准预览进程，不探测用户从终端或其他机器启动的应用。全应用启动检查会拒绝存在未完成操作的资源，本地启动锁与 SaaS 操作占用不构成跨机器运行租约。缺少表归属、跨应用或外键引用等拒绝由 SaaS 返回，响应丢失后不自动重发 REBUILD。

启动流程读取全部实体的正式 DDL 并提交全应用结构检查。任一实体缺少正式 DDL 或已保存 SQL 无法用于当前设计时，提示前往该实体确认。Java 启动前复核结构和正式工件，并注入运行时连接。前端沿用现有 Ant Design 和工作台主题。见 [整体方案](BUILTIN_DATASOURCE_OVERALL_REVIEW.md)。

建表回执、操作历史和详情、结构检查及表元数据使用 SaaS 的统一 JSON 响应。后端先核对接口预期的 HTTP 状态及 `returnCode: "SUC0000"`、空字符串或 null 的 `errorMsg`，再将 `body` 交给各业务模型校验。历史数组为空时正常返回空历史。非成功响应按 HTTP 状态和 `returnCode` 映射提示。

## 版本交付 SQL

用户明确通过项目验收后，既有 `finalize_project` 节点为内置数据库应用生成：

```text
backend/db/v1_0/create.sql
backend/db/v1_0/alter.sql
```

目录取权威 application.json 的 branchName，带斜杠的合法分支保留目录层级。create.sql 直接汇集全部实体的正式建表原文，缺少正式 DDL 时停止交付。首个已交付版本的 alter.sql 为零字节空文件。后续版本与上一交付版本比较，输出增删表、字段、字段顺序、默认值、主键、索引和注释变更，无差异时为空。

增量不读取 SaaS 调试库，不以目录名称排序推断上一版。内部 `.devagentstudio/database-deliveries.json` 保存已交付版本链、业务表正式 SQL 和文件摘要，随工程提交，发起新迭代时保留。该 JSON 是平台内部基线，不作为用户编辑产物。同一版本重新验收时继续相对原上一版生成累计增量；后续版本已依赖的旧版脚本不允许重写。

基线缺失、损坏，脚本被手工修改，资源身份改变，或输出路径越界时均明确停止，不覆盖用户文件、不从真实数据库猜测结构。写入 SQL 和快照前完成全部校验，正常写入异常回滚本次已替换内容；失败通过现有工作流消息返回，不能标记项目交付完成。外部数据源和非数据库应用保持原有交付行为。

仅生成文件，不执行 CREATE、ALTER 或 DROP。字段和表改名按删除加新增表达，不推断数据搬迁；删列、删表及类型变更需要在执行前评估数据影响，新增非空字段需评估存量数据回填。单表的键和列变更汇总为一条 ALTER；加入新主键前需核对存量数据的非空性与唯一性。

代码：`services/entity_tables.py`、`services/entity_ddl.py`、`services/entity_ddl_validation.py`、`services/database_delivery.py`、`services/database_delivery_sql.py`、`domain/database_delivery.py`、`services/managed_table_client.py`、`domain/entity_tables.py`、`protocols/entity_tables.py`、`routes/entity_tables.py`；前端 `service/entityTables.ts` 和 `AiChatPanel/components/EntityTablePanel/`。聚焦验证：`python -m unittest tests.test_database_delivery tests.test_entity_tables`，使用临时工程和 HTTP 替身，不创建真实表。
