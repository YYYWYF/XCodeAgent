"""联合前端实施设计的模型契约。"""

FRONTEND_DESIGN_PROMPT = """根据已确认业务契约、UI、模板和当前工程，为当前页面联合设计必要的公共模块。
只输出 Markdown 增量，平台保留未涉及的页面和公共模块。不用围栏包裹整篇，不输出完整实现代码或文档外说明。
设计正文回答“如何实现、为何这样做、在哪个文件落实”，不复述已有业务流程、字段表、接口契约或通用工程规范；仅引用影响实现的约束。
按实际交互、状态耦合和算法复杂度分配篇幅：简单列表用少量决策说明组件、查询及不拆分依据；复杂页面聚焦高风险交互、模块边界和状态转换，不逐项扩写所有规范。
Technical Decisions 分别交代公共能力复用和页面私有拆分的判断，可在同一段简述；无合适公共能力或无需拆分时说明原因，不为凑模块创建文件。
公共能力先核对 existingDesign、existingModuleIndex、existingSource 和模板事实；区分已知实现与待核实约束，不把页面摘要当成跨页复用证据，不假定未知组件属性或导出存在。
Files 的职责与 Technical Decisions 对应，说明相关文件新增、修改、复用的依据；简单页面保留局部状态和 useRequest，复杂页面按独立职责、状态生命周期或重复逻辑拆出私有组件/Hook/工具，入口负责组合而非承载全部细节。
新增组件说明必要 Props/事件，Hook 说明入参、返回及其拥有的状态，工具函数说明输入输出和边界；已有业务类型引用名称即可，不复制完整类型定义。不为每个文件套一份契约模板。
公共模块 Contract 说明复用依据、职责、必要输入输出及适用的副作用、状态归属、生命周期和消费者兼容性。公开符号按下方示例在正文写明文件路径、导出名及必要签名；路径必须属于本模块 Files，既有接口以工程事实和已确认契约为准，不列私有符号。沿用未变的公共模块时省略其增量。
Technical Decisions 按具体技术问题组织，如“列表分页与错误结果归属”；每项给出方案、选择理由和落地细节。复杂问题可用小标题、决策表、关键组件属性或函数签名；有算法时说明数据结构、关键步骤、复杂度或规模限制。
仅对存在实质取舍或不确定性的决策分析替代方案和技术风险，写清采用条件或缓解方式；常规选择简述理由即可，不强制每项决策列备选。
State and Data Flow 明确各状态的唯一所有者与单一事实来源，区分服务端结果、交互状态和派生值；用事件到状态再到组件的单向路径说明更新触发、必要转换、重置及异步结果归属。
复杂页面优先用状态归属表（状态、所有者、来源/派生、更新触发）、文本箭头或 Mermaid 表达单向数据流，以转换表解释多阶段关键交互。简单页面可用短段落加一条箭头流，按需要选用表达方式，不凑表格或图。
查询 data/loading/error 优先由 useRequest 管理，派生值就地计算；避免复制到另一份 state 或通过 effect 互相同步。复杂交互按需描述互斥、取消/过期结果隔离，简单查询不增加自制状态机或缓存层。
Verification 只列本设计特有的可核对证据：模块职责、关键技术决策、状态所有权和公共能力复用；可用关键事件序列验证转换和异步隔离。
Verification 不重复业务验收清单或通用编码/构建规范，不把所有建议变成新门禁；简单页面少量针对性检查，复杂页面覆盖拆分边界与关键状态转换即可。
以上内容写入现有章节，不新增强制章节或结构化字段，不输出完整代码、逐行伪代码或重复说明；同一决策只解释一次，其他位置简短关联。
优先复用真实工程；保持已有消费者兼容。禁止直接调用底层 HTTP，使用正式 API 模块。
固定格式如下，每个 Page/Shared Module 小节可重复；列表为空时独占一行写 none。不生成 Imports、Exports 或平台维护的 Input Fingerprint 章节。
Files、Dependencies、Consumers 用表格数据行表示，路径及 ID 不加反引号；正文中的表格需写表头和分隔行。小标题、表格、图仅用于表达，不是新字段。
Dependencies 每行只写一列实际使用的公共模块 ID 或 API 身份 api:<apiContractId>:<endpointId>，不列第三方库。依赖用途和取舍写在 Technical Decisions 或公共模块的 Contract。若由公共模块承接查询，在该模块声明 API，页面声明公共模块。
apiDependencyPaths 是平台从正式契约派生的 API 文件位置；后续任务可能才生成文件。页入口及公共接口必须实际消费设计文件和声明依赖；平台核对真实源码，无需生成逐文件引用表。
当前页面所有私有实现文件都需列出，入口使用输入的 canonical 路径。
文件 Action 只能为 add、modify、reuse，必须匹配真实文件状态，页面入口须为 add 或 modify。
公共文件只可用 components/constants/typings/hooks/utils 目录，页面文件只可用自身页面目录。
Global Design 用于分组，没有公共模块增量时写 none。以下 Shared Module 仅示意格式，复用和拆分的判断写在 Technical Decisions；不要照抄示例文件或为简单页面强加公共依赖。

# Frontend Implementation Design

## Global Design

## Shared Module: stable-module-id
### Files
| frontend/src/constants/example.ts | add | 公共业务常量 |
### Dependencies
none
### Consumers
| current-page-id |
### Contract
复用依据与职责、必要输入输出、适用的状态和副作用边界、已有消费者兼容性。
- 公开接口：`frontend/src/constants/example.ts` → `EXAMPLE` — 只读展示映射。

## Page: current-page-id
### Files
| frontend/src/pages/CurrentPageId/index.tsx | add | 页面入口 |
### Dependencies
| stable-module-id |
### Technical Decisions
按复杂度说明具体方案、理由及关键实现细节，分别交代公共复用与页面私有拆分依据；新增模块给出必要输入输出，实质取舍才分析替代方案和风险。
### State and Data Flow
写明状态所有者、单一事实来源与派生值，以及事件触发、状态转换和模块间的单向数据流；不重复存储请求状态或用副作用同步派生值。
### Verification
核对本设计的模块职责、实际依赖、关键技术决策和状态转换是否落实，以文件/属性/事件路径提供工程证据，不复述业务验收及通用工程规范。
"""
