"""用内联历史格式样例验证排版容错与冻结契约隔离。"""

from copy import deepcopy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from app.graph.nodes.task_planning_adapter import _assemble_planning_context
from app.services.frontend_design_contracts import compile_design
from app.services.frontend_implementation_design import _merge, prepare_frontend_design
from app.workspace.frontend_design_documents import parse_design, render_design
from tests.dag_planning_baseline_fixtures import execution_scope
from tests.frontend_design_fixtures import page_design_fields
from tests.test_async_workflow_planning_adapter import PlanningAdapterFixture
from tests.test_build_task_reuse_workspace import _ready_template

PAGE = "employee_list_page"
ENTRY = "frontend/src/pages/EmployeeListPage/index.tsx"
API = "frontend/src/apis/employeeApi.ts"
API_KEY = ("employee", "employee.list")


def legacy_output(number):
    """构造三个历史格式边界场景；这些是合成样例，不是原始模型响应。"""
    imports = f"| {ENTRY} | frontend/src/apis/wrongApi.ts |" if number == 2 else "none"
    return f"""# Frontend Implementation Design
## Page: {PAGE}
### Files
| {ENTRY} | modify | 人员管理列表页入口，加载并展示只读人员明细表格 |
### Imports
{imports}
### Exports
none
### Technical Decisions
使用 ProTable 的受控分页。
### State and Data Flow
查询事件更新页面 query。
### Verification
核对受控分页及查询结果归属。
### Input Fingerprint
{'a' * 64}
"""


class FrontendDesignMarkdownTests(unittest.TestCase):
    """分别断言格式解析成功、内容错误拒绝和模板往返稳定。"""

    def test_global_intro_and_dependency_notes_keep_only_verified_identity(self):
        """兼容分组导语和具名说明列，保留结构化章节并严格校验依赖身份。"""
        fields = page_design_fields(ENTRY)
        fields.pop("Imports")
        fields["Dependencies"] = "| employee-status |"
        path = "frontend/src/constants/status.ts"
        sections = {("Page", PAGE): fields, ("Shared Module", "employee-status"): {
            "Files": f"| {path} | add | 状态字典 |", "Dependencies": "none",
            "Contract": f"- 公开接口：`{path}` → `STATUS`",
        }}
        canonical = render_design(sections)
        self.assertIn("## 公共模块：employee-status\n\n### 文件", canonical)
        self.assertIn("### 契约", canonical)
        for header, row in (
            ("| 依赖 | 用途 |", "| employee-status | 通过正式模块查询 |"),
            ("| 说明 | 依赖 |", "| | employee-status |"),
        ):
            response = canonical.replace("## 全局设计", "## 全局设计\n\n规范状态显示。")
            response = response.replace("| 依赖标识 |\n| --- |\n| employee-status |",
                                        f"{header}\n| --- | --- |\n{row}\n{row}")
            with self.subTest(header=header), TemporaryDirectory() as directory:
                self.assertEqual(parse_design(response), sections)
                options = dict(page_ids=[PAGE], page_api_keys={PAGE: [API_KEY]}, api_keys=[API_KEY])
                compile_design(directory, parse_design(response), **options)
                with self.assertRaisesRegex(ValueError, "未知前端公共模块"):
                    compile_design(directory, parse_design(response.replace(row, row.replace("employee-status", "unknown"))),
                                   **options)
                with self.assertRaisesRegex(ValueError, "表格列无效"):
                    parse_design(response.replace(header, "| 依赖 | 未知列 |"))

    def test_legacy_outputs_normalize_and_keep_content_errors(self):
        """历史引用和指纹重排后不可见，但其错误路径及断边仍被强校验拒绝。"""
        with TemporaryDirectory() as directory:
            for number in (1, 2, 3):
                with self.subTest(output=number):
                    sections = parse_design(legacy_output(number))
                    fields = sections[("Page", PAGE)]
                    self.assertIn("ProTable", fields["Technical Decisions"])
                    rendered = render_design(sections)
                    self.assertTrue(rendered.startswith("# 前端详细设计\n"))
                    self.assertIn("| 文件路径 | 操作 | 文件职责 |", rendered)
                    self.assertIn(f"## 全局设计\n\n无\n\n## 页面：{PAGE}", rendered)
                    for field in ("技术决策", "状态与数据流", "验证"):
                        self.assertIn(f"### {field}\n", rendered)
                    for field in ("Imports", "Exports", "Input Fingerprint"):
                        self.assertNotIn(f"### {field}", rendered)
                    self.assertEqual(parse_design(rendered), sections)
                    error = "跨越工程权限" if number == 2 else "无法从入口/导出到达"
                    with self.assertRaisesRegex(ValueError, error):
                        compile_design(directory, sections, page_ids=[PAGE], page_api_keys={PAGE: [API_KEY]},
                                       api_keys=[API_KEY])
                    # 单独修正真实内容问题，验证标题及可选章节缺失不阻断编译。
                    corrected = deepcopy(sections)
                    corrected[("Page", PAGE)]["Imports"] = f"| {ENTRY} | {API} |"
                    result = compile_design(directory, corrected, page_ids=[PAGE], page_api_keys={PAGE: [API_KEY]},
                                            api_keys=[API_KEY])
                    self.assertIn("page:" + PAGE, result)

    def test_bilingual_levels_fences_tables_and_order(self):
        """中英文、不同标题层级、CRLF、外层代码块及列顺序均不改变契约。"""
        baseline = parse_design(legacy_output(2))
        original = baseline[("Page", PAGE)]
        variants = [
            "```markdown\r\n" + legacy_output(2).replace("\n", "\r\n") + "\r\n```",
            legacy_output(2).replace("## Page:", "# 页面：").replace("### Files", "###### 文件清单")
            .replace("### Technical Decisions", "## 技术决策（Technical Decisions）")
            .replace("### State and Data Flow", "#### 状态与数据流")
            .replace("### Verification", "# 验收要求"),
            "## 全局设计\n无变更\n# Page: employee_list_page\n" + "\n".join(
                f"## {name}\n{value}" for name, value in reversed(list(original.items()))),
            legacy_output(2).replace(original["Files"],
                "职责 | 操作 | 文件路径\n:--- | ---: | ---\n人员管理列表页入口，加载并展示只读人员明细表格 | modify | `" + ENTRY + "`"),
        ]
        for index, text in enumerate(variants):
            with self.subTest(variant=index):
                self.assertEqual(parse_design(text), baseline)

    def test_optional_lists_default_but_required_content_does_not(self):
        """空列表可补齐，必需设计内容、错误路径和重复行不能自动修复。"""
        baseline = parse_design(legacy_output(3))
        with TemporaryDirectory() as directory:
            kwargs = dict(page_ids=[PAGE], page_api_keys={PAGE: []}, api_keys=[])
            valid = deepcopy(baseline)
            valid[("Page", PAGE)]["Dependencies"] = "none"
            for field in ("Technical Decisions", "State and Data Flow", "Verification"):
                candidate = deepcopy(valid)
                del candidate[("Page", PAGE)][field]
                normalized = parse_design(render_design(candidate))
                self.assertNotIn(field, normalized[("Page", PAGE)])
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "必需设计内容"):
                    compile_design(directory, normalized, **kwargs)
            for files, error in (
                (f"| frontend/src/pages/Other/index.tsx | add | 越权 |", "超出职责"),
                (valid[("Page", PAGE)]["Files"] + "\n" + valid[("Page", PAGE)]["Files"], "重复行"),
                (f"| frontend/src/pages/EmployeeListPage/../index.tsx | add | 越界 |", "路径不规范"),
            ):
                candidate = deepcopy(valid)
                candidate[("Page", PAGE)]["Files"] = files
                with self.subTest(files=files), self.assertRaisesRegex(ValueError, error):
                    compile_design(directory, parse_design(render_design(candidate)), **kwargs)
            missing = legacy_output(3).replace("### Imports\nnone\n### Exports\nnone\n", "")
            self.assertNotIn("Imports", parse_design(missing)[("Page", PAGE)])

    def test_missing_global_container_preserves_existing_modules(self):
        """没有 Global Design 或模块增量时，现有共享模块与其他页面原样保留。"""
        existing = {("Shared Module", "employee-status"): {
            "Files": "| frontend/src/constants/status.ts | add | 状态字典 |",
            "Dependencies": "none", "Imports": "none", "Exports": "| frontend/src/constants/status.ts | STATUS |",
            "Contract": "员工状态字典。",
        }, ("Page", "employee_detail_page"): page_design_fields("frontend/src/pages/EmployeeDetailPage/index.tsx")}
        changed = parse_design(legacy_output(3))
        merged = _merge(existing, changed, {PAGE: "current-input"})
        for key, fields in existing.items():
            self.assertEqual(merged[key], fields)

    def test_ambiguous_tables_and_duplicate_sections_are_rejected(self):
        """列缺失、未知数据、重复身份仍需明确报错，不吞掉可执行声明。"""
        for text in (
            legacy_output(3).replace("### Imports\nnone", "### Imports\n| source | |"),
            legacy_output(3) + "\n" + legacy_output(3),
            "```markdown\n" + legacy_output(3),
        ):
            with self.subTest(text=text[:30]), self.assertRaises(ValueError):
                parse_design(text)

    def test_decision_headings_tables_and_mermaid_remain_prose(self):
        """嵌套标题、状态表和图不被识别为额外的机器字段。"""
        fields = page_design_fields(ENTRY)
        fields.pop("Imports")
        fields["Technical Decisions"] = "#### Dependencies\n保留列表的单次查询触发。"
        fields["State and Data Flow"] = ("| 所有者 | 状态 |\n| --- | --- |\n| 页面 | query |\n\n"
                                         "```mermaid\nflowchart LR\nA --> B\n## Page: not-a-section\n```")
        sections = {("Page", PAGE): fields}
        self.assertEqual(parse_design("````md\n" + render_design(sections) + "````"), sections)


class FrontendDesignMarkdownServiceTests(PlanningAdapterFixture):
    """通过原服务证明确定性格式修复不会消耗模型重试。"""

    async def test_repairable_format_calls_model_once(self):
        """只注入一份内容合法但排版变化的 Markdown，使用现有完整生成链。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state(execution_scope()))
        entry = "frontend/src/pages/Orders/index.tsx"
        fields = page_design_fields(entry)
        text = "~~~md\n# 页面：orders\n" + "\n".join(
            f"###### {name}\n{value}" for name, value in reversed(list(fields.items()))
            if name not in {"Dependencies", "Imports"}
        ) + "\n~~~"
        model = AsyncMock()
        model.ainvoke.return_value.content = text
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            result = await prepare_frontend_design(context, None, self.policy)
        self.assertIn("page:orders", result.slices)
        self.assertEqual(result.slices["page:orders"]["design_version"], 2)
        self.assertNotIn("### Input Fingerprint", result.markdown)
        self.assertIn("Input Fingerprint", parse_design(result.markdown)[("Page", "orders")])
        self.assertEqual(model.ainvoke.await_count, 1)
