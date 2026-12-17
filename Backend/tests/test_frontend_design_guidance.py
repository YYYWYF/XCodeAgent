"""回检简单与复杂设计样例能沿现有 Markdown 合同编译为任务切片。"""

from tempfile import TemporaryDirectory
import unittest

from app.services.frontend_design_contracts import compile_design
from app.services.frontend_design_verification import verify_frontend_design
from app.workspace.frontend_design_documents import parse_design, render_design


SIMPLE_LIST_DESIGN = """# Frontend Implementation Design

## Global Design
none

## Page: employee_list_page
### Files
| frontend/src/pages/EmployeeListPage/index.tsx | add | 组合只读列表、提交筛选和受控分页 |
### Dependencies
| api:employee:employee.list |
### Technical Decisions
#### 列表查询与分页
- 使用模板已有 ProTable，稳定 rowKey=id，以 dataSource/loading 和受控 pagination 消费 useRequest 结果；筛选通过 onSubmit/onReset 更新 query，避免另一路组件请求导致双重触发。
- 公共复用：当前索引没有匹配的业务模块，直接使用正式 employeeApi 和模板组件，无公共模块增量。页面私有拆分：单一查询、少量列且无独立生命周期，新增入口即可，列配置留在文件内，不新增 Hook 或工具包装。
- 请求失败用现有 Result 替换表格并以 refresh 重试，避免新页码配旧列表；无需为了这一简单查询引入缓存层或请求快照状态。
### State and Data Flow
入口拥有已提交 query（筛选、current、pageSize），表格搜索表单保留未提交输入；提交筛选或改变页大小将 current 置 1，仅 query 的依赖变化驱动 useRequest 查询，事件内不再重复 run。useRequest 独占 data/loading/error，rows 和 total 从 data 派生，不复制到 state。重试只调用 refresh，不修改 query；失败态不渲染上次成功列表，成功空结果由表格呈现。

筛选/分页事件 → query → useRequest → ProTable 或 Result
### Verification
- 入口直接引用正式 employeeApi，无额外 Hook/共享包装；ProTable 的受控分页与 query 对应，请求结果仅经 dataSource/loading 进入表格。
- 沿“提交筛选→query→一次查询→渲染”核对触发路径；失败后不出现旧行配新页码，重试沿同一 query；rows/total/loading/error 没有第二份 state 或同步 effect。
"""

COMPLEX_INTERACTION_DESIGN = """# Frontend Implementation Design

## Global Design

## Shared Module: employee-status
### Files
| frontend/src/constants/employeeStatus.ts | reuse | 已有员工状态展示字典 |
### Dependencies
none
### Consumers
| employee_management_page |
| employee_detail_page |
### Contract
已有源码与完成记录支持直接复用 EMPLOYEE_STATUS，只提供状态到展示配置的只读映射，不保存查询或编辑状态、不请求数据。管理页与详情页读取同一具名导出；不修改值域或导出，保持详情页消费者兼容。页面摘要本身不足以授权扩展此字典。
- 公开接口：`frontend/src/constants/employeeStatus.ts` → `EMPLOYEE_STATUS` — 状态到展示配置的只读映射。

## Page: employee_management_page
### Files
| frontend/src/pages/EmployeeManagementPage/index.tsx | modify | 标签与唯一编辑会话的组合入口 |
| frontend/src/pages/EmployeeManagementPage/components/EmployeeTab.tsx | add | 单个标签的查询、分页、选择及列表操作 |
| frontend/src/pages/EmployeeManagementPage/components/EmployeeEditor.tsx | add | 编辑表单草稿、校验与提交生命周期 |
| frontend/src/pages/EmployeeManagementPage/hooks/useDepartmentOptions.ts | add | 依赖组织身份的异步部门选项及过期隔离 |
| frontend/src/pages/EmployeeManagementPage/utils/departmentTree.ts | add | 扁平部门结果转树及非法父链检测 |
### Dependencies
| employee-status |
| api:employee:employee.list |
| api:employee:employee.detail |
| api:employee:employee.update |
| api:employee:employee.departments |
### Technical Decisions
#### 公共复用与页面私有边界
- 公共复用：沿用已核验的 employee-status，不新增通用 CRUD/弹窗框架。页面私有拆分：修改现有入口只组合 Tabs 和编辑会话；新增 EmployeeTab 隔离各标签查询实例，EmployeeEditor 内聚表单，级联异步选项和树变换分别有独立生命周期与纯计算边界，故拆为私有 Hook 和工具；列配置留在 EmployeeTab，不额外拆文件。

#### 标签查询和独立编辑会话
- EmployeeTab 输入 status、active、refreshEpoch、onEdit(id)，输出编辑事件，不暴露请求实例；拥有自己的查询与选择。Tabs 使用稳定 key、destroyInactiveTabPane=false，首次进入才挂载，切回保留状态；用模板支持的 ProTable dataSource/loading、rowKey 和受控分页呈现，不在标签切换回调重复发请求。
- EmployeeEditor 输入 employeeId、phase、onPhaseChange、onClose、onSaved，无返回值；使用 DrawerForm 与 Form 实例持有草稿，按 employeeId 重建编辑器，详情只在初始化成功时填入。提交阶段由入口会话 phase 统一控制，编辑器通过 onPhaseChange 通知转换，不另存 submitting；提交中禁用重复保存、关闭和记录切换，失败保留草稿。相比将所有表单字段提升到入口，局部所有权更容易保证关闭清理且不会与列表互相同步。

#### 级联选项与树变换
- useDepartmentOptions 输入 organizationId，返回 options/loading/error/retry，只拥有该身份下的请求状态；身份变化后停用旧选项、取消旧请求并拒绝迟到结果。消费 useRequest 的结果而非复制 data；不依赖取消一定能中断网络。EmployeeEditor 在组织变更事件内清空 departmentId，选项加载时禁用部门选择；重试使用当前组织身份。
- buildDepartmentTree 输入正式 API 的部门数组，输出 TreeSelect 所需节点或明确的结构错误，无副作用。用 ID Map 和父链三色标记检测重复 ID、悬空父节点与环，再连接子节点；时间/空间 O(n)，迭代遍历避免深层递归溢出。失败向 Hook 暴露错误，不静默丢弃节点；不重复展开 API 字段定义。技术约束：数据量超出现有 TreeSelect 可承受规模时需重新评估，当前无服务端懒加载契约，不虚构新接口。
### State and Data Flow
| 状态 | 唯一所有者 | 来源与更新 |
| --- | --- | --- |
| activeTab、editor、refreshEpoch | 入口 | 标签点击、编辑事件、保存成功 |
| query、selectedKeys | 每个 EmployeeTab | 筛选/分页先清选择再改 query；有效 IDs 从当前成功结果和选择派生 |
| 各标签请求结果 | 各标签 useRequest | query 变化或消费新的刷新信号时发起查询 |
| 编辑草稿 | EmployeeEditor 的 Form | 仅按 employeeId 初始化一次，详情刷新不覆盖 dirty 草稿 |
| 部门选项 | useDepartmentOptions | 从当前 organizationId 的有效结果派生，不另存 options |

组织变更 → Form 清部门值 → Hook 查询新组织 → 核实响应归属 → 转树 → TreeSelect.options。

| 当前阶段 | 事件 | 下一阶段与动作 |
| --- | --- | --- |
| 无会话 | 选择员工 | 进入编辑，按 ID 挂载并初始化草稿 |
| 编辑 | 校验通过 | 提交中，入口和抽屉使用同一 phase 派生锁 |
| 提交中 | 保存失败 | 回到编辑，保留草稿 |
| 提交中 | 保存成功 | 关闭并推进 refreshEpoch；活动标签刷新一次，其余在激活时消费信号 |
| 编辑 | 关闭 | 卸载表单，丢弃草稿 |
### Verification
- 核对入口仅组合 Tab/Editor；公共字典经公开接口复用，树工具不依赖 React 或 API。
- 核对 Tabs 的保留策略、ProTable 受控属性、编辑器 key 与表单初始化时机；useRequest/Form 各自是请求/草稿唯一来源，无 data/options/selectedRows 的重复 state 或双向同步 effect。
- 用“切换标签→保存→切回”检查刷新信号每实例只消费一次；用“打开 A→关闭→打开 B”和“组织 A→B→A 请求迟到”检查草稿清理、归属隔离及提交锁路径。
- 对树工具输入重复 ID、悬空父节点、环和深链，核对显式错误与迭代 O(n) 路径；Hook 将结构错误暴露给编辑器，不把它降为成功空选项。
"""


class FrontendDesignGuidanceTests(unittest.TestCase):
    """检查不同设计深度下的文件边界、公共复用和正文交付。"""

    def _compile_sample(self, markdown, page_id, endpoints, known_pages):
        """用生产解析和编译器回检人工样例，不模拟真实模型质量。"""
        sections = parse_design(markdown)
        self.assertEqual(parse_design(render_design(sections)), sections)
        with TemporaryDirectory() as directory:
            keys = [("employee", endpoint) for endpoint in endpoints]
            slices = compile_design(directory, sections, page_ids=[page_id], known_pages=known_pages,
                                    api_keys=keys, page_api_keys={page_id: keys})
        page = slices[f"page:{page_id}"]
        fields = sections[("Page", page_id)]
        for source, target in (("Technical Decisions", "technical_decisions"),
                               ("State and Data Flow", "state_and_data_flow"),
                               ("Verification", "verification")):
            self.assertEqual(page[target], fields[source])
        return slices, page

    def test_simple_list_keeps_one_file_and_direct_api_dependency(self):
        """简单列表无需公共增量或私有拆分，设计正文仍完整进入执行切片。"""
        slices, page = self._compile_sample(
            SIMPLE_LIST_DESIGN, "employee_list_page", ["employee.list"],
            ["employee_list_page"],
        )
        self.assertEqual(set(slices), {"page:employee_list_page"})
        self.assertEqual(len(page["files"]), 1)
        self.assertEqual(page["shared_dependencies"], [])
        self.assertEqual(page["required_imports"], [])
        self.assertEqual(page["api_dependencies"], [{
            "identity": "api:employee:employee.list", "path": "frontend/src/apis/employeeApi.ts",
        }])
        sources = {page["entry"]: "import { list } from '@/apis/employeeApi'; export default function Page() { return list(); }",
                   "frontend/src/apis/employeeApi.ts": "export function list() { return null; }"}
        self.assertEqual(verify_frontend_design(page, sources.__getitem__), [])
        sources[page["entry"]] = "export default function Page() { return null; }"
        self.assertTrue(any("employeeApi.ts" in issue for issue in verify_frontend_design(page, sources.__getitem__)))

    def test_complex_page_keeps_private_boundaries_and_shared_reuse(self):
        """复杂页面的全部私有文件可达，共享模块保持独立切片及消费者。"""
        slices, page = self._compile_sample(
            COMPLEX_INTERACTION_DESIGN, "employee_management_page",
            ["employee.list", "employee.detail", "employee.update", "employee.departments"],
            ["employee_management_page", "employee_detail_page"],
        )
        self.assertEqual(set(slices), {
            "page:employee_management_page", "frontend:shared:employee-status",
        })
        self.assertEqual(len(page["files"]), 5)
        shared = slices["frontend:shared:employee-status"]
        self.assertEqual(shared["files"][0]["operation"], "reuse")
        self.assertEqual(shared["consumers"], ["employee_management_page", "employee_detail_page"])
        self.assertEqual(page["shared_dependencies"][0]["exports"], shared["exports"])
        self.assertEqual(page["required_imports"], [])
        self.assertEqual(page["exports"], [{"path": page["entry"], "symbol": "default"}])
