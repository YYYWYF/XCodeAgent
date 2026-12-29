"""建表 Agent 只读目录、复用及关联核对。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.services.planning_table_actions import table_action
from app.services.planning_tables import reviewed_plans


REUSE = """## 数据表
| 表名 | 名称 | 操作 | 说明 |
| --- | --- | --- | --- |
| app_orders | 订单 | 复用表 | 查询订单 |

## 接口使用关系
| 接口 | 使用表 |
| --- | --- |
| 读取订单 | app_orders |"""


class TableDesignTests(TestCase):
    """覆盖从设计动作到抽屉返回数据的读取边界。"""

    def setUp(self):
        """准备一个没有手选表的接口和一张模拟表。"""
        item = {"name": "读取订单", "pageId": "list", "purpose": "按编号查询订单"}
        self.state = {"workspace": "workspace", "technical_planning_inputs": {"items": [item], "sources": [None]}}
        self.request = SimpleNamespace(action="designTables", target=item["name"], coveredTargets=[item["name"]],
                                       source={"kind": "table", "sourceId": "application-database"},
                                       proposal=None, feedback="")
        database = ({"builtin": True, "sourceId": "application-database"}, {"app_orders": "订单"})
        self.enterContext(patch("app.services.planning_table_actions.catalog", return_value=database))
        self.agent = self.enterContext(patch("app.agents.main.planning_source_agent.run_structure_agent"))
        self.columns = self.enterContext(patch("app.services.managed_database_metadata.read_managed_columns",
            return_value={"columns": [{"name": "order_code", "type": "varchar(255)", "sample": "private"}]}))

    def test_reuse_requires_real_columns(self):
        """仅靠目录猜表被拒绝，读过真实结构后才可返回纯复用结果。"""
        result = REUSE
        self.agent.return_value = result
        with self.assertRaisesRegex(ValueError, "未核对"):
            table_action(self.state, self.request, {})

        def read_table(name, rules, prompt, read_table_structure):
            """同一编号只访问一次数据源，未授权表名不能直接调用工具。"""
            self.assertIn("app_orders", prompt)
            self.assertNotIn("order_code", prompt)
            self.assertNotIn("order_code", read_table_structure("app_orders"))
            fields = read_table_structure("T1")
            self.assertIn("order_code", fields)
            self.assertNotIn("private", fields)
            self.assertEqual(fields, read_table_structure("T1"))
            return result

        self.agent.side_effect = read_table
        response = table_action(self.state, self.request, {})
        self.columns.assert_called_once()
        self.assertNotIn("proposal", response)
        self.assertEqual(response["tableUsage"], [{"target": "读取订单", "tables": ["app_orders"]}])

    def test_repair_reuses_verified_structure(self):
        """修复接口遗漏时沿用只读缓存，第二次不能绕过真实列核对。"""
        def design(name, rules, prompt, read_table_structure):
            """第一次写错接口名，收到校验信息后按原名返回。"""
            self.assertIn("order_code", read_table_structure("T1"))
            if "接口使用关系须按原名" in prompt:
                return REUSE.splitlines()[-1]
            return REUSE.replace("读取订单", "其他接口")

        self.agent.side_effect = design
        response = table_action(self.state, self.request, {})
        self.assertEqual(response["tableUsage"], [{"target": "读取订单", "tables": ["app_orders"]}])
        self.assertEqual(self.agent.call_count, 2)
        self.columns.assert_called_once()

    def test_repair_one_column_preserves_other_rows(self):
        """字段行按实际位置替换，未涉及的表、主键、接口关系和 CRLF 保持不变。"""
        self.request.source = {"kind": "table"}
        markdown = (REUSE.replace("复用表", "新建表") + """

## 字段 app_orders
| 字段 | 名称 | 类型 | 非空 | 主键 | 说明 |
| --- | --- | --- | --- | --- | --- |
| code | 编号 | text | 是 | 是 | 订单唯一编码 |
| status | 状态 | enum | 是 | 否 | 已支付、待支付 |""").replace("\n", "\r\n")
        for old, wrong, index in (("| enum |", "| wrong |", -1), ("| 是 | 是 |", "| 否 | 是 |", -2)):
            with self.subTest(index=index):
                self.agent.reset_mock()
                self.agent.side_effect = [markdown.replace(old, wrong), markdown.splitlines()[index]]
                result = table_action(self.state, self.request, {})
                self.assertEqual(result["proposal"]["markdown"], markdown)
                self.assertEqual(self.agent.call_count, 2)
                self.assertNotIn(markdown.splitlines()[-3-index], self.agent.call_args.args[2])

    def test_table_answer_validation(self):
        """原始要求达到上限时仍能提交独立回答，拒绝空答案和模型建议字段。"""
        from pydantic import ValidationError
        from app.protocols.technical_planning_configuration import TechnicalPlanningConfigurationAction

        data = dict(workspaceRoot="workspace", applicationId="app", gateId="gate", action="designTables",
                    feedback="要" * 4000)
        row = {"question": "编码多长？", "answer": " 48 位 "}
        request = TechnicalPlanningConfigurationAction(**data, tableAnswers=[row])
        self.assertEqual(request.tableAnswers[0].answer, "48 位")
        for invalid in ({**row, "answer": "  "}, {**row, "suggestion": "48 位"}):
            with self.assertRaises(ValidationError):
                TechnicalPlanningConfigurationAction(**data, tableAnswers=[invalid])

    def test_questions_and_unknown_relations(self):
        """追问使用业务名称，拒绝没有实际字段依据的关联。"""
        self.agent.return_value = """## 待确认问题
| 问题 | 原因 | 建议 |
| --- | --- | --- |
| T1 的编码是否唯一？ | 用于去重 | T1 编码唯一 |
| 由谁赋值？ | | |"""
        self.assertEqual(table_action(self.state, self.request, {}), {"tableQuestions": [
            {"question": "订单 的编码是否唯一？", "reason": "用于去重", "suggestion": "订单 编码唯一"},
            {"question": "由谁赋值？", "reason": "", "suggestion": ""},
        ]})
        self.agent.assert_called_once()
        self.agent.return_value = REUSE + """

## 表关联关系
| 来源表 | 来源字段 | 关联表 | 关联字段 | 关系 |
| --- | --- | --- | --- | --- |
| app_orders | missing | app_orders | id | 多对一 |"""
        with self.assertRaisesRegex(ValueError, "未核对的列"):
            table_action(self.state, self.request, {})

    def test_external_script_without_connection(self):
        """外部库空目录也能生成建表脚本，全程不读取连接、不登记或绑定提案。"""
        self.request.source = {"kind": "table"}
        self.agent.return_value = REUSE.replace("复用表", "新建表") + """

## 字段 app_orders
| 字段 | 名称 | 类型 | 非空 | 主键 | 说明 |
| --- | --- | --- | --- | --- | --- |
| code | 编号 | text | 是 | 是 | 订单唯一编码 |"""
        sql = ("CREATE TABLE `app_orders` (`code` VARCHAR(48) NOT NULL COMMENT '编号', PRIMARY KEY (`code`)) "
               "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='订单';")
        with patch("app.services.planning_table_actions.catalog") as catalog, patch(
                "app.services.planning_table_design.public_catalog") as directory:
            result = table_action(self.state, self.request, {})
            self.request.proposal = result["proposal"]
            self.assertEqual(self.request.proposal["sourceId"], "")
            self.request.action = "generateTableSql"
            self.request.table = "app_orders"
            self.agent.return_value = "```sql\n" + sql + "\n```"
            self.assertEqual(table_action(self.state, self.request, {}), {"sql": sql})
            catalog.assert_not_called()
            directory.assert_not_called()
        self.assertEqual(self.state["technical_planning_inputs"]["sources"], [None])

    def test_sql_uses_design_and_preserves_length(self):
        """设计只给字段原文，SQL 由第二次调用生成，拒绝未生成或夹带额外语句的提案。"""
        from app.services.planning_table_design import parse_design

        markdown = REUSE.replace("复用表", "新建表") + """

## 字段 app_orders
| 字段 | 名称 | 类型 | 非空 | 主键 | 说明 |
| --- | --- | --- | --- | --- | --- |
| code | 编号 | text | 是 | 是 | 订单唯一编码 |
| status | 状态 | enum | 是 | 否 | 待支付、已支付 |"""
        db = {"builtin": False, "schema": "orders", "sourceId": "store", "sourceName": "业务库"}
        database = (db, {})
        plan = {**parse_design(markdown).changes[0].model_dump(), **db, "operation": "create", "sql": ""}
        proposal = {"markdown": markdown, "sourceId": "store", "changes": [plan]}
        with self.assertRaises(ValueError):
            reviewed_plans(proposal, database)
        self.request.action = "generateTableSql"
        self.request.table = "app_orders"
        self.request.proposal = proposal
        self.request.source["sourceId"] = "store"
        sql = ("CREATE TABLE `app_orders` (`code` VARCHAR(48) NOT NULL COMMENT '编号', "
               "`status` VARCHAR(12) NOT NULL COMMENT '状态', PRIMARY KEY (`code`)) "
               "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='订单';")
        self.agent.return_value = "## 待确认问题\n| 问题 | 原因 | 建议 |\n| --- | --- | --- |\n| 编码多长？ | | 48 位 |"
        with patch("app.services.planning_table_actions.catalog", return_value=database):
            self.assertEqual(table_action(self.state, self.request, {}), {"tableQuestions": [
                {"question": "编码多长？", "reason": "", "suggestion": "48 位"},
            ]})
        self.agent.return_value = "```sql\n" + sql + "\n```"
        with patch("app.services.planning_table_actions.catalog", return_value=database):
            self.assertEqual(table_action(self.state, self.request, {}), {"sql": sql})
        self.assertIn("| status | 状态 | enum | 是 | 否 | 待支付、已支付 |", self.agent.call_args.args[2])
        plan["sql"] = sql + " SELECT 1;"
        with self.assertRaises(ValueError):
            reviewed_plans(proposal, database)
