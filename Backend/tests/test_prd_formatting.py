"""需求原稿的排版差异不影响业务引用，歧义仍在原文位置报错。"""

import unittest

from app.workspace.prd_documents import compile_prd
from tests.test_merged_prd import MARKDOWN, TABLE


class PrdFormattingTest(unittest.TestCase):
    """使用完整的需求、产品投影检查原文和解析结果。"""

    def test_sections_start_at_level_one_without_app_name(self):
        """文档仅包含正文，应用名只属于下游视图，换行方式不影响行号。"""
        for newline in ("\n", "\r\n"):
            text = MARKDOWN.replace("\n", newline)
            with self.subTest(newline=newline):
                bundle = compile_prd(text, app_name="家庭账本")
                self.assertEqual(bundle.text, text)
                self.assertTrue(text.startswith("# 产品概述"))
                self.assertNotIn("家庭账本", text)
                self.assertEqual(bundle.spec["app_info"]["name"], "家庭账本")
                self.assertEqual(bundle.plan["app"]["name"], "家庭账本")
                self.assertEqual(bundle.spec["summary"], "家庭成员记账并查看账单。")
                start = text.splitlines().index("### 功能 `add_bill` 新增账单") + 1
                self.assertEqual(bundle.index["features"][0]["sourceRef"], f"L{start}-L{start + 3}")
        for before, after in (("# 产品概述", "## 产品概述"), ("## 模块", "### 模块"),
                              ("## 页面", "### 页面"), ("### 功能", "#### 功能")):
            with self.subTest(heading=before), self.assertRaises(ValueError):
                compile_prd(MARKDOWN.replace(before, after))

    def test_navigation_preserves_notes_and_raw_markdown(self):
        """目标后的句号不进入名称，取消说明、组合步骤及原始换行完整保留。"""
        text = (MARKDOWN.replace("进入表单 → `form_page`", "点击取消→ `form_page`，不保存任何修改。")
                .replace("→ `list_page`", "->`list_page`。").replace("\n", "\r\n"))
        bundle = compile_prd(text)
        self.assertEqual(bundle.text, text)
        first, second = bundle.plan["pages"]
        action = first["actions"][0]
        self.assertEqual(action["name"], "点击取消")
        self.assertEqual(action["description"], "点击取消，不保存任何修改。")
        self.assertEqual(action["behavior"]["targetPageId"], "form_page")
        back = second["actions"][0]["behavior"]["steps"][1]
        self.assertEqual(back["targetPageId"], "list_page")
        self.assertEqual(back["expectedResult"], "仅成功后返回")
        self.assertIn("点击取消，不保存任何修改。", bundle.spec["features"][0]["links"][0]["actions"][0])

    def test_navigation_punctuation_and_path(self):
        """正文中可以描述操作路径，目标后的标点不改变页面绑定或操作说明。"""
        for suffix in ("。", ".", " ；", "！", " （保留筛选条件）", "，返回时保留筛选。", "，保留筛选字段 `month`。"):
            with self.subTest(suffix=suffix):
                text = MARKDOWN.replace("进入表单 → `form_page`", "菜单 → 表单 → `form_page`" + suffix)
                action = compile_prd(text).plan["pages"][0]["actions"][0]
                self.assertEqual(action["behavior"]["targetPageId"], "form_page")
                self.assertEqual(action["description"], "菜单 → 表单" + (suffix if "筛选" in suffix else ""))

    def test_navigation_errors_identify_action_or_step(self):
        """区分缺失、格式不对、多目标和未知页面，禁止用补充说明绕过操作约束。"""
        for replacement, error in (
            ("进入表单", "缺少跳转目标"),
            ("进入表单 → ", "缺少跳转目标"),
            ("进入表单 → form_page 或 → `list_page`", "跳转目标不唯一"),
            ("进入表单 → `form_page`、list_page", "跳转目标不唯一"),
            ("进入表单 → `FormPage`", "跳转目标格式无效"),
            ("进入表单 → `form_page` 或 → `list_page`", "跳转目标不唯一"),
            ("进入表单 → `form_page`、`list_page`", "跳转目标不唯一"),
            ("进入表单 → `missing`。", "跳转目标不存在：missing"),
            ("进入表单 → `form_page`，成功后执行。", "有先后依赖"),
            ("进入表单 → `form_page`，需确认。", "需二次确认"),
            ("→ `form_page`。", "操作说明不能为空"),
        ):
            text = MARKDOWN.replace("进入表单 → `form_page`", replacement)
            line = next(n for n, row in enumerate(text.splitlines(), 1) if "`open_form`" in row)
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, f"^L{line}: {error}"):
                compile_prd(text)
        line = next(n for n, row in enumerate(MARKDOWN.splitlines(), 1) if "`back`" in row)
        with self.assertRaisesRegex(ValueError, f"^L{line}: 跳转目标不存在：missing"):
            compile_prd(MARKDOWN.replace("→ `list_page`", "→ `missing`，不保存。"))

    def test_structural_formatting_keeps_same_views(self):
        """标题、清单和权限表允许常见的标点、加粗及间距，字段内容与行号不漂移。"""
        original = MARKDOWN.replace("无", TABLE)
        text = (original.replace("# 页面规划", "# **页面规划**：")
                .replace("模块 `bills` ", "模块：`bills`：")
                .replace("功能 `add_bill` ", "**功能**`add_bill`: ")
                .replace("页面 `form_page` ", "页面`form_page`")
                .replace("页面目标：", "页面目标 : ")
                .replace("- `member` ", "1. `member`：")
                .replace("验收项\n", "**验收项：**\n", 1).replace("验收项\n", "验收项: \n")
                .replace("- `positive` ", "1. `positive`：")
                .replace("- `find_bill` ", "1. `find_bill`")
                .replace("信息 `records` ", "信息：`records`：")
                .replace("组合操作 `save`", "组合操作`save`：")
                .replace("页面跳转 `back` ", "页面跳转：`back`：")
                .replace("功能或页面 ID", "**功能或页面ID**")
                .replace("默认授权角色 ID", "默认授权角色  ID")
                .replace("`add_bill` → `save`", "`add_bill`->`save`"))
        expected, actual = compile_prd(original), compile_prd(text)
        self.assertEqual(actual.text, text)
        for key in ("roles", "features", "pages", "permissionRules", "productAcceptance", "authorizationTargets"):
            self.assertEqual(actual.index[key], expected.index[key])
        for key in ("features", "feature_modules", "user_roles", "authorization_requirements"):
            self.assertEqual(actual.spec[key], expected.spec[key])
        self.assertEqual(actual.plan["pages"], expected.plan["pages"])

    def test_explicit_confirmation_and_empty_lists(self):
        """二次确认必须显式保留，空清单只接受单独的无。"""
        for marker in ("无.", "- 无。", "**无**"):
            text = MARKDOWN.replace("无", marker).replace("- `find_bill` 成功后列表能看到新增账单。", marker)
            text = text.replace("`submit` 保存", "`submit`：需确认：保存")
            with self.subTest(marker=marker):
                bundle = compile_prd(text)
                self.assertFalse(bundle.index["permissionRules"])
                self.assertFalse(bundle.index["productAcceptance"])
                step = bundle.index["pages"][1]["actions"][0]["steps"][0]
                self.assertTrue(step["requiresConfirmation"])

    def test_equivalent_plain_ids_and_headings(self):
        """裸标识、编号列表、加粗标记和重排权限表不改变业务视图或授权对象。"""
        original = MARKDOWN.replace("无", TABLE).replace("`submit` 保存", "`submit` 需确认 保存")
        permission = ("| 默认授权角色 ID | 受控类型 | 功能或页面 ID |\n"
                      "| --- | --- | --- |\n| member | 功能操作 | add_bill -> save |")
        text = (original.replace(TABLE, permission).replace("`", "")
                .replace("页面目标：", "**页面目标**：").replace("需确认 ", "**需确认：** ")
                .replace("验收项\n", "#### 验收项：\n").replace("- 信息", "1. 信息")
                .replace("- 页面跳转", "1. 页面跳转").replace("- 组合操作", "2. 组合操作")
                .replace("\n  1.", "\n   1.").replace("\n  2.", "\n   2.").replace("\n", "\r\n"))
        expected, actual = compile_prd(original), compile_prd(text)
        self.assertEqual(actual.text, text)
        for key in ("roles", "pages", "features", "permissionRules", "authorizationTargets", "productAcceptance"):
            self.assertEqual(actual.index[key], expected.index[key])
        self.assertEqual(actual.plan["pages"], expected.plan["pages"])
        self.assertEqual(actual.spec["authorization_requirements"], expected.spec["authorization_requirements"])

    def test_module_intro_and_unique_acceptance_list(self):
        """模块介绍进入下游，唯一验收列表和跨页验收的连续正文保留换行及真实行号。"""
        text = (MARKDOWN.replace("账单管理\n", "账单管理\n负责家庭收支记录。\n")
                .replace("验收项\n", "").replace("0，失败", "0，\n  失败")
                .replace("能看到新增", "能看到\n  新增").replace("\n", "\r\n"))
        result = compile_prd(text)
        self.assertEqual(result.spec["feature_modules"][0]["description"], "负责家庭收支记录。")
        self.assertEqual(result.index["features"][0]["acceptance"][0]["text"], "金额必须大于 0，\n失败保留输入。")
        self.assertEqual(result.index["productAcceptance"][0]["text"], "成功后列表能看到\n新增账单。")
        self.assertEqual(result.index["features"][0]["sourceRef"], "L8-L11")

    def test_plain_id_and_implicit_list_guards(self):
        """未标记的多清单、非法裸 ID、重复列、悬空权限和伪装成说明的步骤均须失败。"""
        for old, new in (
            ("验收项", "- `other` 另一项\n\n说明如下"),
            ("验收项", "业务规则如下："),
            ("验收项", "#### 其他"),
            ("验收项", "#### 验收项\n验收项"),
            ("验收项\n- `positive`", "- 金额说明\n- `positive`"),
            ("`positive`", "positive-bad"),
            ("`positive`", "positive__bad"),
            ("`positive`", "positive 同名校验\n- positive"),
            ("`member`", "Member"),
            ("`form_page`", "form_page-extra"),
            ("无", TABLE.replace("受控类型", "功能或页面 ID")),
            ("无", TABLE.replace("`member`", "member、member")),
            ("无", TABLE.replace("`member`", "other")),
            ("无", TABLE.replace("`save`", "submit")),
            ("无", TABLE + "\n\nadd_bill -> save"),
            ("无", TABLE + "\n| 功能操作 | add_bill -> save | member |"),
        ):
            with self.subTest(new=new), self.assertRaises(ValueError):
                compile_prd(MARKDOWN.replace(old, new, 1))

    def test_structural_ambiguity_is_rejected(self):
        """空名称、重复标记、非法授权或多义结构不能因格式容错而被忽略。"""
        for old, new in (
            ("验收项", "验收项：\n**验收项**"),
            ("验收项", "验收项：另有说明"),
            ("模块 `bills` 账单管理", "模块：`bills`："),
            ("`records` 账单明细", "`records`："),
            ("`positive` 金额必须大于 0，失败保留输入。", "`positive`："),
            ("1. 业务操作", "- 业务操作"),
            ("无", "- 无\n  - 另有限制"),
            ("无", "无.\n\n" + TABLE),
            ("无", TABLE + "\n\n`add_bill` -> `save`"),
            ("无", TABLE.replace("默认授权角色 ID", "禁止角色 ID")),
            ("无", TABLE.replace("`member`", "`member` 除外")),
        ):
            with self.subTest(new=new), self.assertRaises(ValueError):
                compile_prd(MARKDOWN.replace(old, new))
