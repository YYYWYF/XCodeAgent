"""用完整编译后的业务对象比较 61 种首稿排版变体，忽略摘要、时间和原文行号。"""
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase

from app.agents.main.prd_generation_repair import inspect_candidate
from app.agents.main.prd_retry import section_range
from app.agents.main.prd_segment_subdivide import parse_feature_catalog, parse_page_catalog
from app.agents.main.prd_segments import generate_segments
from app.services.prd_diagnostics import clarification_reason
from app.services.prd_draft import assemble_prd
from app.services.prd_repair_draft import RepairDraft
from app.workspace.prd_documents import compile_prd
from tests.test_merged_prd import MARKDOWN, TABLE, setup_workspace

BRIEF = """# 产品概述
员工填报，主管查看。
# 业务参与者
- `employee` 员工：提交
- `leader` 主管：查看
# 功能需求
## 模块 `cost` 报销
### 功能 `fill` 填报
填写金额并保存。
验收项
- 验收 金额大于 0。
- 验收 金额超过 1000 元必须有凭证。
### 功能 `stats` 查看统计
显示汇总。
验收项
- 验收 主管可以查看汇总。
# 页面规划
## 页面 `expense` 报销单
填写报销。
### 功能 `fill`
- 信息 金额：报销金额
- 操作 `save` 保存报销：提交当前数据。
  - 需确认
  - 成功后：刷新列表
  - 失败后：保留输入
- 跳转 `view` 查看统计 → `reports`
## 页面 `reports` 统计页
查看报销汇总。
### 功能 `stats`
- 信息 汇总：报销总额
# 权限要求
无
# 业务流程
用户进入报销单并提交，主管查看统计。
# 跨页验收
- 场景 员工提交后，主管可以查看统计。"""

GRANT = "- 页面访问 `expense`：`employee`、`leader`"
RESTRICTED = BRIEF.replace("无", GRANT + "\n- 操作 `expense` → `save`：`employee`")
SEQUENCE = BRIEF.replace(
    "操作 `save` 保存报销：提交当前数据。\n  - 需确认\n  - 成功后：刷新列表\n  - 失败后：保留输入",
    "组合操作 `save` 提交后查看\n  1. 业务操作 保存报销，失败保留输入\n  2. 页面跳转 成功后进入统计页 → `reports`",
)
SCENE = "- 场景 员工提交后，主管可以查看统计。"


def variants():
    """每次只改变一类写法，基准正文与变体都经过同一首稿入口。"""
    groups = [
        (BRIEF, "# 产品概述", ["# **产品概述**：", "# 1. 产品概述", "\ufeff# 产品概述"]),
        (BRIEF, "# 业务流程", ["# **业务流程**：", "# 六、业务流程"]),
        (BRIEF, "# 页面规划", ["# 页面规划："]),
        (BRIEF, "- `employee` 员工：提交", [
            "- 角色 `employee` 员工：提交", "- 参与者 `employee` 员工：提交",
            "1. employee 员工：提交", "- **`employee`** 员工：提交",
        ]),
        (BRIEF, "验收项\n- 验收 金额大于 0。", [
            "#### 验收项\n- 验收 金额大于 0。", "#### 验收标准\n- 验收 金额大于 0。",
            "验收项\n- 金额大于 0。", "验收项\n- 验收项：金额大于 0。",
            "验收项\n- **验收**：金额大于 0。", "验收项\n- 验收：金额大于 0。",
        ]),
        (BRIEF, "填写报销。", ["- 页面目标：填写报销。", "**页面目标**：填写报销。"]),
        (BRIEF, "- 信息 金额：报销金额", [
            "- **信息** 金额：报销金额", "- 信息：金额：报销金额", "- 信息 金额：\n  报销金额",
        ]),
        (BRIEF, "- 操作 `save`", [
            "- 操作  `save`", "- **操作** `save`", "- 操作：`save`", "* 操作 `save`", "- 操作 **`save`**",
        ]),
        (BRIEF, "  - 需确认", [
            "  - 需确认。", "  - **需确认**", "  - 需要确认", "  - 需二次确认", "  - 需要二次确认", "  * 需确认",
        ]),
        (BRIEF, "  - 成功后：刷新列表", [
            "  - 成功后: 刷新列表", "  - 成功后 ：刷新列表", "  - **成功后**：刷新列表",
            "  - 成功时：刷新列表", "  - 成功后：刷新列表\n",
        ]),
        (BRIEF, "  - 失败后：保留输入", ["  - 失败时：保留输入"]),
        (BRIEF, "查看统计 → `reports`", ["查看统计 -> reports", "查看统计 → **`reports`**", "查看统计 → 统计页。"]),
        (RESTRICTED, GRANT, [
            GRANT + "。", "- 页面访问 `expense`：**`employee`**、**`leader`**",
            GRANT.replace("、", "，"), GRANT.replace("- ", "1. "),
        ]),
        (BRIEF, "无", ["**无。**", "1. 无", "无。"]),
        (MARKDOWN.replace("无", TABLE), "默认授权角色 ID", ["默认授权角色 Id", "默认授权角色ID"]),
        (BRIEF, SCENE, [
            "- 员工提交后，主管可以查看统计。", "1. 员工提交后，主管可以查看统计。", "* 员工提交后，主管可以查看统计。",
            "1. 场景 员工提交后，主管可以查看统计。", "- 场景：员工提交后，主管可以查看统计。",
        ]),
        (BRIEF.replace(SCENE, "无。"), "无。", ["- 无跨页场景", "无跨页场景。", "**无。**"]),
    ]
    for original, anchor, replacements in groups:
        for replacement in replacements:
            yield original, original.replace(anchor, replacement, 1), replacement
    yield SEQUENCE, SEQUENCE.replace("  1.", "    1.").replace("  2.", "    2."), "四格缩进"
    yield SEQUENCE, SEQUENCE.replace("  1.", "  1)").replace("  2.", "  2)"), "右括号序号"
    yield SEQUENCE, SEQUENCE.replace("1. 业务操作", "1. 操作").replace("2. 页面跳转", "2. 跳转"), "步骤简写"


def business(bundle):
    """比较索引、需求和产品规划的全部业务字段，保留每个 ID、确认位、授权和文字。"""
    fields = deepcopy([bundle.index, bundle.spec, bundle.plan])
    for obj in fields:
        for key in ("generated_at", "sourceSha256", "requirement_spec_sha256"):
            obj.pop(key, None)
        for key in ("features", "pages"):
            for part in obj.get(key, []):
                part.pop("sourceRef", None)
    return fields


class DraftFormatTest(TestCase):
    """每个变体都必须直接进入可审阅状态，重组和正式解析不能改变内容。"""

    def test_equivalent_drafts(self):
        """两种换行方式各跑完整矩阵，同时验证编译稳定性和文件末尾。"""
        cases = list(variants())
        self.assertEqual(len(cases), 61)
        with TemporaryDirectory() as workspace:
            root = setup_workspace(workspace, authorized=True)
            for ending in ("\n", "\r\n"):
                expected = {}
                for original, variant, label in cases:
                    with self.subTest(ending=ending, label=label):
                        self.assertNotEqual(original, variant)
                        if original not in expected:
                            text = original.replace("\n", ending)
                            base, errors = inspect_candidate(root, RepairDraft(text, text, ""))
                            self.assertEqual(errors, [])
                            expected[original] = business(base)
                        text = variant.replace("\n", ending)
                        result, errors = inspect_candidate(root, RepairDraft(text, text, ""))
                        self.assertEqual(errors, [])
                        self.assertEqual(business(result), expected[original])
                        self.assertEqual(assemble_prd(result.text), result.text)
                        self.assertNotIn("\n", result.text.replace(ending, ""))
                        reread = compile_prd(result.text, app_name="账单", menus=result.index["menus"])
                        self.assertEqual(business(reread), expected[original])

    def test_confirmation_notes_and_outcomes(self):
        """同一动作的提示、失败保留和成功结果同时存在时，不丢条件、不重复要求确认。"""
        for marker in ("需确认（先展示影响明细，确认后提交）", "需确认：先展示影响明细，确认后提交",
                       "**需确认：**先展示影响明细，确认后提交"):
            for result in ("刷新列表", "跳转至统计页"):
                with self.subTest(marker=marker, result=result):
                    text = RESTRICTED.replace("- 需确认", "* " + marker).replace("刷新列表", result)
                    text = text.replace("  - 失败后：保留输入", "\n  + 失败时：保留输入，\n    显示错误原因")
                    doc = compile_prd(assemble_prd(text))
                    action = doc.plan["pages"][0]["actions"][0]
                    self.assertEqual(action["actionId"], "save")
                    self.assertTrue(action["requiresConfirmation"])
                    self.assertIn("先展示影响明细，确认后提交", action["description"])
                    self.assertIn("失败后保留输入，显示错误原因", action["description"])
                    self.assertIn("成功后" + result, action["description"])
                    if result == "跳转至统计页":
                        steps = action["behavior"]["steps"]
                        self.assertEqual(steps[1]["targetPageId"], "reports")
                        self.assertFalse(any(step.get("requiresConfirmation") for step in steps))
                    self.assertEqual(doc.index["permissionRules"][1]["defaultGrantedRoleIds"], ["employee"])
                    self.assertEqual(doc.index["authorizationTargets"]["operationRules"][0]["actionId"], "save")

    def test_confirmation_polarity_and_conditions(self):
        """状态、否定、条件和冲突均不能变成无条件的二次确认。"""
        plain = BRIEF.replace("  - 需确认\n", "")
        for marker in ("无需确认", "不需要二次确认。"):
            text = BRIEF.replace("需确认", marker)
            operation = compile_prd(assemble_prd(text)).plan["pages"][0]["actions"][0]
            self.assertFalse(operation["requiresConfirmation"])
            self.assertIn(marker, operation["description"])
        for detail, expected in (("无需确认即可提交", False), ("不需要二次确认", False),
                                 ("显示“待二次确认”状态", False), ("只更新需要确认的订单", False),
                                 ("需要确认", True), ("需要确认后提交", True)):
            with self.subTest(detail=detail):
                text = plain.replace("提交当前数据。", detail)
                action = compile_prd(assemble_prd(text)).plan["pages"][0]["actions"][0]
                self.assertEqual(action["requiresConfirmation"], expected)
                self.assertIn(detail, action["description"])
                jump = compile_prd(assemble_prd(text.replace("刷新列表", "进入统计页")))
                operation = jump.index["pages"][0]["actions"][0]
                self.assertEqual(bool(operation.get("requiresConfirmation")), expected)
                self.assertFalse(any(step.get("requiresConfirmation") for step in operation["steps"]))
        with TemporaryDirectory() as workspace:
            root = setup_workspace(workspace)
            for text in (
                BRIEF.replace("需确认", "需确认（仅金额超过1000元时）"),
                BRIEF.replace("需确认", "需确认：超限时"),
                BRIEF.replace("需确认", "需确认：否"),
                BRIEF.replace("需确认", "需确认（可跳过）"),
                BRIEF.replace("需确认", "需确认（金额满1000元）"),
                BRIEF.replace("需确认", "需确认\n  - 无需确认"),
                BRIEF.replace("提交当前数据。", "无需确认即可提交。"),
                plain.replace("保存报销：提交当前数据。", "金额超过100元时：需要确认"),
                plain.replace("提交当前数据。", "需确认，金额超过100元时才弹窗"),
                plain.replace("提交当前数据。", "金额超过100元时需要确认"),
            ):
                doc, issues = inspect_candidate(root, RepairDraft(text, text, ""))
                self.assertIsNone(doc)
                self.assertIn("确认", clarification_reason(issues))

    def test_feedback_and_targets(self):
        """页内交互和状态值不缺目标，真实跨页需要可验证的唯一目的地。"""
        for effect in ("打开详情抽屉", "打开审批对话框", "打开本页详情侧栏", "打开提示框",
                       "进入编辑模式", "返回当前列表顶部", "状态由草稿 → 已提交"):
            with self.subTest(effect=effect):
                action = compile_prd(assemble_prd(BRIEF.replace("刷新列表", effect))).plan["pages"][0]["actions"][0]
                self.assertEqual(action["behavior"]["type"], "business")
                self.assertIn(effect, action["description"])
        for effect in ("跳转至统计页", "前往统计页，保留筛选", "进入统计页（保留筛选）"):
            action = compile_prd(assemble_prd(BRIEF.replace("刷新列表", effect))).plan["pages"][0]["actions"][0]
            self.assertEqual(action["behavior"]["steps"][1]["targetPageId"], "reports")
            self.assertIn(effect, action["description"])
        same_name = BRIEF.replace("统计页", "已提交").replace("刷新列表", "状态由草稿 → 已提交")
        action = compile_prd(assemble_prd(same_name)).plan["pages"][0]["actions"][0]
        self.assertEqual(action["behavior"]["type"], "business")
        for effect in ("跳转至未知页", "打开未声明页面", "进入统计页，或报销单", "打开弹窗后跳转至未知页",
                       "进入统计页，报销单", "进入未知页面的编辑模式", "打开未知页面详情抽屉"):
            with self.subTest(effect=effect), self.assertRaises(ValueError):
                compile_prd(assemble_prd(BRIEF.replace("刷新列表", effect)))

    def test_no_invented_identity_or_grants(self):
        """损坏标识、多义授权、混合空声明、真正子步骤和缺失结果不得降级为普通业务文字。"""
        for text in (
            BRIEF.replace("`save`", "save-bill"), BRIEF.replace("`save`", "`saveBill`"),
            RESTRICTED.replace(GRANT, GRANT + " 除外。"),
            RESTRICTED.replace("`employee`、", "**emp**loyee、"),
            RESTRICTED.replace(GRANT, GRANT + "、**`guest`**。"),
            RESTRICTED.replace(GRANT, GRANT + "、**`employee`**。"),
            RESTRICTED.replace(GRANT, "1. 无\n" + GRANT),
            BRIEF.replace("无", "无跨页场景。"), BRIEF.replace("无", "无..."),
            BRIEF.replace(SCENE, "- 场景："),
            BRIEF.replace(SCENE, "- 无跨页场景\n" + SCENE),
            BRIEF.replace("  - 需确认", "  - 业务操作 `check` 校验"),
            BRIEF.replace("刷新列表", ""), BRIEF.replace("  - 需确认", "  - 需确认\n  - 需确认"),
        ):
            with self.subTest(text=text[-220:]), self.assertRaises(ValueError):
                compile_prd(assemble_prd(text))
        # 修订允许沿用定义补回功能名称，但不分配清单 ID、折叠操作或把简写当正式文档。
        named = BRIEF.replace("`fill`\n", "`fill` 填报\n").replace("`stats`\n", "`stats` 查看统计\n")
        self.assertEqual(assemble_prd(BRIEF, first=False), named)
        with self.assertRaises(ValueError):
            compile_prd(named)

    def test_multiline_entries_keep_original_text(self):
        """显式验收和跨页场景的换行属于正文，不应因前缀归一化被去掉。"""
        text = BRIEF.replace("大于 0。", "大于 0，\n  且填写凭证。").replace("提交后，主管", "提交后，\n  主管")
        text = text.replace("- 场景 ", "- **场景：**")
        doc = compile_prd(assemble_prd(text))
        self.assertIn("金额大于 0，\n且填写凭证。", doc.index["features"][0]["acceptance"][0]["text"])
        self.assertIn("员工提交后，\n主管", doc.index["productAcceptance"][0]["text"])

    def test_segment_rules_and_rebuild_location(self):
        """模拟分段输出，验证整稿与分段共享章名、目录标识和承接规则，不调用模型。"""
        overview, content = BRIEF.split("# 功能需求")
        features, content = content.split("# 页面规划")
        pages, tail = content.split("# 权限要求")
        catalog = "\n".join(row for row in features.splitlines() if row.startswith("##"))
        parts = iter([overview + "# 功能目录\n" + catalog,
                      "# 三、功能需求" + features.replace("### 功能 ", "### **功能**："),
                      "# **页面规划**：" + pages, "# 权限要求" + tail])
        combined = generate_segments("", lambda _: next(parts), "截断片段")
        self.assertEqual(business(compile_prd(assemble_prd(combined))), business(compile_prd(assemble_prd(BRIEF))))
        source = BRIEF.replace("# 页面规划", "# **页面规划**：")
        start, end = section_range(source, "页面规划")
        self.assertEqual(source[start:end], "# **页面规划**：" + pages)
        self.assertIsNone(section_range(source + "\n# 页面规划", "页面规划"))
        directory = "# 页面目录\n## **页面**：`expense`：报销单\n1. 承接功能：`fill`、stats"
        self.assertEqual(parse_page_catalog(directory, {"fill", "stats"})[0].feature_ids, ("fill", "stats"))
        with self.assertRaisesRegex(ValueError, "未定义"):
            parse_page_catalog(directory + "、ghost", {"fill", "stats"})
        headings = "## **模块**：`cost`：报销\n### 功能：`fill`：填报"
        self.assertEqual(parse_feature_catalog(headings)[0].features[0].feature_id, "fill")
        with self.assertRaisesRegex(ValueError, "标识无效"):
            parse_feature_catalog(headings.replace("`fill`", "fill-bill"))
