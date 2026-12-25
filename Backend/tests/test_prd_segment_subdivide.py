"""需求文档 4 段中单段仍触发输出截断时的二级细分单测与端到端回归。"""

import tempfile
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from app.agents.main.prd_segment_subdivide import parse_page_catalog
from app.agents.main.prd_segments import SegmentProgress, TruncatedPrd, generate_segments
from app.graph.nodes.merged_prd import generate_document
from app.workspace.prd_documents import read_prd
from tests.test_merged_prd import MARKDOWN, setup_workspace


def _chunk(text: str, reason: str = "stop"):
    """构造单帧模型流式输出，可显式携带 length/max_tokens 截断信号。"""
    return [AIMessageChunk(content=text, response_metadata={"finish_reason": reason})]


class PrdSegmentSubdivideTests(unittest.TestCase):
    """验证第 2/3/4 段在单段超限时的按需细分、严格校验与终止边界。"""

    def test_segment2_splits_by_module_and_recursively_by_feature_without_duplicate_module_heading(self) -> None:
        """第 2 段截断后先按模块二分，同模块仍截断则继续按功能二分并去重合并模块标题。"""
        part1 = (
            "# 产品概述\n支持家庭记账与统计。\n"
            "# 业务参与者\n- `member` 成员：管理账单\n"
            "# 功能目录\r\n"
            "## 模块 `ledger` 账本\r\n"
            "### 功能 `list_bill` 查看账单\r\n"
            "## 模块 `report` 统计\r\n"
            "### 功能 `month_sum` 月度汇总\r\n"
            "### 功能 `export_csv` 导出账单\r\n"
        )
        part3 = (
            "# 页面规划\n## 页面 `home_page` 首页\n展示账单与统计。\n"
            "### 功能 `list_bill`\n- 信息 账单列表：展示当月账单\n"
            "### 功能 `month_sum`\n- 信息 月度汇总：展示收支合计\n"
            "### 功能 `export_csv`\n- 操作 `export` 导出：下载账单明细\n"
        )
        part4 = "# 权限要求\n无\n# 业务流程\n查看账单并导出统计。\n# 跨页验收\n无\n"

        prompts: list[str] = []
        responses = [
            part1,
            # 第 2 段整段截断
            TruncatedPrd("半截功能需求"),
            # 前半部分（仅 ledger 模块）成功
            "```markdown\n# 功能需求\n## 模块 `ledger` 账本\n### 功能 `list_bill` 查看账单\n按月查看。\n验收项\n- 验收 展示当月账单\n```",
            # 后半部分（report 模块含 2 个功能）仍截断，触发同模块内按功能二分
            TruncatedPrd("半截统计模块"),
            # report 前半功能（month_sum）
            "# 功能需求\r\n## 模块 `report` 统计\r\n### 功能 `month_sum` 月度汇总\r\n按月统计。\r\n验收项\r\n- 验收 显示合计金额",
            # report 后半功能（export_csv）
            "# 功能需求\r\n## 模块 `report` 统计\r\n### 功能 `export_csv` 导出账单\r\n导出当月账单。\r\n验收项\r\n- 验收 下载成功",
            part3,
            part4,
        ]

        def fake_invoke(req: str) -> str:
            prompts.append(req)
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        accepted = SegmentProgress()
        doc = generate_segments("基础输入", fake_invoke, "原始截断", accepted)
        self.assertEqual(responses, [])
        self.assertEqual(len(accepted), 4)
        self.assertEqual(doc.count("## 模块 `report` 统计"), 1, "同模块二分合并后不能重复输出模块标题")
        self.assertIn("### 功能 `list_bill` 查看账单", doc)
        self.assertIn("### 功能 `month_sum` 月度汇总", doc)
        self.assertIn("### 功能 `export_csv` 导出账单", doc)
        # 确认每个子批请求都收到完整只读目录与指定范围。
        self.assertIn("完整功能目录", prompts[2])
        self.assertIn("`month_sum`", prompts[4])
        self.assertNotIn("本次仅输出一级章节「功能需求」，且**只展开**以下指定模块与功能：\n## 模块 `ledger`", prompts[4])

    def test_segment2_stops_cleanly_when_single_feature_still_truncates(self) -> None:
        """不可再分的单个功能仍截断时立即终止，保留第 1 段供续传而不死循环。"""
        part1 = (
            "# 产品概述\n简短概述。\n# 业务参与者\n- `user` 用户：使用系统\n"
            "# 功能目录\n## 模块 `core` 核心\n### 功能 `only_one` 唯一功能\n"
        )
        calls = 0

        def fake_invoke(_req: str) -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                return part1
            raise TruncatedPrd("依然截断")

        accepted = SegmentProgress()
        with self.assertRaisesRegex(TruncatedPrd, "仅剩单个功能"):
            generate_segments("基础输入", fake_invoke, "首稿截断", accepted)
        self.assertEqual(calls, 2, "单功能无法再拆，不应发起多余重试")
        self.assertEqual(len(accepted), 1, "已完成的第 1 段必须保留")

    def test_segment3_generates_page_catalog_and_splits_batches_down_to_single_page(self) -> None:
        """第 3 段截断后先生成页面目录，再按页分批展开并在单批仍截断时二分至单页。"""
        part1 = (
            "# 产品概述\n记账应用。\n# 业务参与者\n- `member` 成员：记账\n"
            "# 功能目录\n## 模块 `bill` 账单\n### 功能 `list_bill` 列表\n"
            "### 功能 `add_bill` 新增\n### 功能 `audit_bill` 审计\n"
        )
        part2 = (
            "# 功能需求\n## 模块 `bill` 账单\n"
            "### 功能 `list_bill` 列表\n查看账单。\n验收项\n- 验收 显示列表\n"
            "### 功能 `add_bill` 新增\n新增账单。\n验收项\n- 验收 金额大于 0\n"
            "### 功能 `audit_bill` 审计\n查看变更记录。\n验收项\n- 验收 按时间倒序\n"
        )
        page_catalog = (
            "# 页面目录\n"
            "## 页面 `list_page` 账单列表页\n浏览账单并跳转新增。\n- 承接功能：`list_bill`\n"
            "## 页面 `form_page` 账单表单页\n填写并保存账单。\n- 承接功能：`add_bill`\n"
            "## 页面 `audit_page` 审计页\n查看审计日志。\n- 承接功能：`audit_bill`\n"
        )
        part4 = "# 权限要求\n无\n# 业务流程\n列表新建并查看审计。\n# 跨页验收\n无\n"

        prompts: list[str] = []
        responses = [
            part1,
            part2,
            # 第 3 段整段截断
            TruncatedPrd("半截页面规划"),
            # Step 3a：输出页面目录（3 页）
            page_catalog,
            # Step 3b 第 1 批（list_page + form_page）仍截断，触发二分到单页
            TruncatedPrd("两页批次仍截断"),
            # 二分左半（list_page）
            "# 页面规划\n## 页面 `list_page` 账单列表页\n浏览账单。\n### 功能 `list_bill`\n- 信息 列表：展示账单\n- 跳转 `to_add` 新增 → `form_page`",
            # 二分右半（form_page）
            "# 页面规划\n## 页面 `form_page` 账单表单页\n新增账单。\n### 功能 `add_bill`\n- 信息 金额：填写金额\n- 操作 `save` 保存：提交账单",
            # Step 3b 第 2 批（audit_page 单页）
            "# 页面规划\n## 页面 `audit_page` 审计页\n查看审计。\n### 功能 `audit_bill`\n- 信息 日志列表：展示操作记录",
            part4,
        ]

        def fake_invoke(req: str) -> str:
            prompts.append(req)
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        accepted = SegmentProgress()
        doc = generate_segments("基础输入", fake_invoke, "首稿截断", accepted)
        self.assertEqual(responses, [])
        self.assertEqual(len(accepted), 4)
        self.assertEqual(doc.count("# 页面规划"), 1)
        # 按页展开时携带全局页面目录（保证跨页跳转 ID 一致），并只裁剪相关功能需求。
        list_page_prompt = prompts[5]
        self.assertIn("完整页面目录", list_page_prompt)
        self.assertIn("`form_page`", list_page_prompt)
        self.assertIn("### 功能 `list_bill`", list_page_prompt)
        self.assertNotIn("### 功能 `audit_bill`", list_page_prompt)

    def test_parse_page_catalog_validates_completeness_and_supports_heading_style(self) -> None:
        """页面目录校验缺漏功能、未知功能与重复页面，同时兼容 ### 功能 写法。"""
        heading_style = (
            "# 页面目录\n"
            "## 页面 `home` 首页\n查看列表。\n### 功能 `f1`\n### 功能 `f2`\n"
        )
        entries = parse_page_catalog(heading_style, {"f1", "f2"})
        self.assertEqual([(e.page_id, e.feature_ids) for e in entries], [("home", ("f1", "f2"))])

        with self.assertRaisesRegex(ValueError, "未承接功能"):
            parse_page_catalog("# 页面目录\n## 页面 `home` 首页\n- 承接功能：`f1`\n", {"f1", "f2"})

        with self.assertRaisesRegex(ValueError, "未定义的功能 ID"):
            parse_page_catalog("# 页面目录\n## 页面 `home` 首页\n- 承接功能：`f1`、`ghost`\n", {"f1"})

        with self.assertRaisesRegex(ValueError, "重复页面 ID"):
            parse_page_catalog(
                "# 页面目录\n## 页面 `home` 一\n- 承接功能：`f1`\n## 页面 `home` 二\n- 承接功能：`f2`\n",
                {"f1", "f2"},
            )

    def test_segment4_falls_back_to_single_section_calls_on_truncation(self) -> None:
        """第 4 段整段截断后，按权限要求、业务流程、跨页验收拆为 3 次独立调用并合并。"""
        overview, body = MARKDOWN.split("# 功能需求")
        features, pages_tail = body.split("# 页面规划")
        pages, _tail = pages_tail.split("# 权限要求")
        catalog = "\n".join(line for line in features.splitlines() if line.startswith("##"))

        responses = [
            overview + "# 功能目录\n" + catalog,
            "# 功能需求" + features,
            "# 页面规划" + pages,
            TruncatedPrd("收尾段截断"),
            "# 权限要求\n无",
            "# 业务流程\n成员在列表页查看账单并新建账单。",
            "# 跨页验收\n无",
        ]

        def fake_invoke(_req: str) -> str:
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        accepted = SegmentProgress()
        doc = generate_segments("基础输入", fake_invoke, "首稿截断", accepted)
        self.assertEqual(responses, [])
        self.assertEqual(len(accepted), 4)
        self.assertIn("# 权限要求\n无", doc)
        self.assertIn("# 业务流程\n成员在列表页查看账单并新建账单。", doc)
        self.assertIn("# 跨页验收\n无", doc)

    def test_end_to_end_generate_document_recovers_when_segments_2_3_4_all_truncate(self) -> None:
        """真实 generate_document 入口下，整稿与第 2/3/4 段均截断后经二级细分仍可编译落盘。"""
        with tempfile.TemporaryDirectory(prefix="prd_subdivide_") as folder:
            root = setup_workspace(folder, authorized=True)
            state = {
                "workspace": folder,
                "workflow_scope": "application_planning",
                "request": "家庭记账",
                "active_thread_id": "subdivide-thread",
                "active_run_id": "subdivide-run",
            }
            overview, body = MARKDOWN.split("# 功能需求")
            features, pages_tail = body.split("# 页面规划")
            pages_body, tail = pages_tail.split("# 权限要求")
            # 拆出两个功能段和两个页面段（使用 MARKDOWN 真实的 bills / add_bill / view_bills）
            mod_head, rest = features.split("### 功能 `add_bill`")
            feat_add, feat_view = rest.split("### 功能 `view_bills`")
            page_list, page_form = pages_body.split("## 页面 `form_page`")
            perm_sec, flow_tail = tail.split("# 业务流程")
            flow_sec, cross_sec = flow_tail.split("# 跨页验收")
            catalog = "\n".join(line for line in features.splitlines() if line.startswith("##"))
            page_catalog = (
                "# 页面目录\n"
                "## 页面 `list_page` 账单列表\n查看当月账单。\n- 承接功能：`view_bills`、`add_bill`\n"
                "## 页面 `form_page` 账单表单\n填写金额。\n- 承接功能：`add_bill`\n"
            )

            with patch("app.agents.main.merged_prd.create_chat_model") as factory:
                model = factory.return_value
                # 整稿调用触发截断
                model.bind_tools.return_value.stream.return_value = _chunk("整稿截断", "max_tokens")
                # 分段调用依次经历：第 1 段成功 -> 第 2 段截断并按功能二分 -> 第 3 段截断并走页面目录+逐页 -> 第 4 段截断并拆 3 章
                model.stream.side_effect = [
                    _chunk(overview + "# 功能目录\n" + catalog),
                    _chunk("第2段截断", "length"),
                    _chunk("# 功能需求" + mod_head + "### 功能 `add_bill`" + feat_add),
                    _chunk("# 功能需求" + mod_head + "### 功能 `view_bills`" + feat_view),
                    _chunk("第3段截断", "max_tokens"),
                    _chunk(page_catalog),
                    _chunk("# 页面规划" + page_list),
                    _chunk("# 页面规划\n## 页面 `form_page`" + page_form),
                    _chunk("第4段截断", "length"),
                    _chunk("# 权限要求" + perm_sec),
                    _chunk("# 业务流程" + flow_sec),
                    _chunk("# 跨页验收" + cross_sec),
                ]
                result = generate_document(state)

            self.assertFalse(result["requirements_confirmed"])
            persisted = read_prd(root / "drafts").text
            self.assertIn("### 功能 `add_bill`", persisted)
            self.assertIn("### 功能 `view_bills`", persisted)
            self.assertIn("## 页面 `list_page`", persisted)
            self.assertIn("## 页面 `form_page`", persisted)
            self.assertEqual(persisted.count("## 模块 `bills`"), 1)
            self.assertNotIn("# 功能目录", persisted)
            self.assertNotIn("# 页面目录", persisted)


if __name__ == "__main__":
    unittest.main()
