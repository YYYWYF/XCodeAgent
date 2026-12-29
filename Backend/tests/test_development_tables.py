"""无实体规划到编排建表、启动与交付的离线回归。"""

import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, Mock

from app.services.application_tables import current_tables, read_registry, registry_path
from app.services.database_delivery import export_database_scripts
from app.services.development_tables import DevelopmentTableAction, run_development_tables
from app.services.managed_database_runtime import prepare_managed_startup
from app.services.planning_tables import ReviewedTable
from app.workspace.endpoint_design_documents import technical_plan_path, technical_plan_sha256
from app.workspace.technical_plan_documents import persist_technical, read_technical

KEY = "12ab34cd56ef"
TABLE = KEY + "_orders"
SOURCE = {"kind": "table", "sourceId": "application-database", "tables": []}
DB = {"sourceId": SOURCE["sourceId"], "sourceName": "平台内置数据库", "builtin": True, "schema": ""}
SQL = ("CREATE TABLE `12ab34cd56ef_orders` (`code` VARCHAR(48) NOT NULL COMMENT '编号', PRIMARY KEY (`code`)) "
       "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='订单';")
PLAN = ReviewedTable.model_validate({**DB, "table": TABLE, "name": "订单", "description": "保存订单",
        "operation": "create", "sql": SQL, "fields": [{"name": "code", "label": "编号", "type": "text",
        "required": True, "primaryKey": True}]}).model_dump(by_alias=True)
COLS = [{"name": "code", "type": "varchar(48)", "primaryKey": True, "required": True}]


class TableFlowTests(TestCase):
    """真实文件与真实校验器，模拟服务端和模型边界。"""

    def setUp(self):
        """准备只包含业务编排的正式接口和当前内置挂载。"""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "backend").mkdir()
        self.path = technical_plan_path(self.root)
        self.path.parent.mkdir(parents=True)
        self.config = {"schemaVersion": 6, "configRevision": 1, "appName": "订单", "branchName": "v1",
            "auth": {"enable": False}, "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "datasource": {"type": "database", "db": {"useBuiltin": True}},
            "managedDatabase": {"datasourceKey": KEY, "datasourceId": 2, "status": "REGISTERED"}}
        self.config_path = self.path.parents[1] / "application.json"
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        ep = {"id": "orders.list", "name": "读取订单", "method": "GET", "path": "/orders",
              "summary": "查询订单", "parameters": [], "error_codes": [], "request_schema_ref": None,
              "response_schema_ref": None, "authentication": {"required": False}}
        group = {"id": "orders", "name": "订单", "base_path": "/orders", "entity_ids": [],
                 "endpoints": [ep], "authentication": {"required": False}, "schemas": {}}
        self.plan = {"artifact_type": "technical-plan", "confirmation_status": "confirmed", "entities": [],
                     "architecture": {}, "pages": [], "api_contracts": [group]}
        self.inputs = {"items": [{"name": ep["name"], "pageId": "orders", "purpose": ep["summary"]}],
                       "builtin": True, "verifiedResources": [],
                       "sources": [{"kind": "compose"}]}
        self.commit()
        self.agent = self.enterContext(patch("app.agents.main.planning_source_agent.run_structure_agent"))
        self.remote = self.enterContext(patch("app.services.planning_table_execution.ManagedDatabaseClient")).return_value
        self.enterContext(patch("app.services.planning_table_execution.Settings"))
        self.remote.list_table_operations.return_value = []
        self.remote.submit_table.return_value = {"operationId": "100", "status": "RUNNING"}
        self.database = (DB, {})
        for module in ("planning_table_actions", "planning_table_execution"):
            self.enterContext(patch("app.services." + module + ".catalog", return_value=self.database))
        self.enterContext(patch("app.services.planning_tables.read_columns", return_value=COLS))

    def commit(self):
        """通过正式规划的原子写入发布资源。"""
        persist_technical(self.path, self.plan, planning_inputs=self.inputs)

    def action(self, action, **args):
        """只发送开发面板实际拥有的接口标识和来源。"""
        return run_development_tables(DevelopmentTableAction(workspaceRoot=str(self.root), apiContractId="orders",
            endpointId="orders.list", technicalPlanHash=technical_plan_sha256(self.root), action=action,
            target="读取订单", source=SOURCE, **args))

    def preview(self):
        """通过设计和 SQL 两步真实流程取得可确认的表方案。"""
        from tests.test_planning_table_design import REUSE
        self.agent.return_value = REUSE.replace("复用表", "新建表").replace("app_orders", "orders") + """

## 字段 orders
| 字段 | 名称 | 类型 | 非空 | 主键 | 说明 |
| --- | --- | --- | --- | --- | --- |
| code | 编号 | text | 是 | 是 | 订单唯一编码 |"""
        proposal = self.action("designTables")["proposal"]
        self.agent.return_value = "```sql\n" + SQL + "\n```"
        sql = self.action("generateTableSql", proposal=proposal, table=TABLE)["sql"]
        proposal["changes"][0]["sql"] = sql
        return proposal

    def test_execute_recover_verify_deliver(self):
        """真实生成预览，替换 SQL、未确认及重复提交均不能写库。"""
        proposal = self.preview()
        row = proposal["changes"][0]
        sql = row["sql"]
        with self.assertRaises(ValueError):
            self.action("executeTable", proposal=proposal, table=TABLE)
        row["sql"] = sql.replace("48", "49")
        with self.assertRaisesRegex(ValueError, "预览"):
            self.action("executeTable", proposal=proposal, table=TABLE, confirmed=True)
        self.remote.submit_table.assert_not_called()
        row["sql"] = sql
        self.action("executeTable", proposal=proposal, table=TABLE, confirmed=True)
        self.assertEqual(self.action("readPending")["pending"][0]["operationId"], "100")
        with self.assertRaises(ValueError):
            self.action("executeTable", proposal=proposal, table=TABLE, confirmed=True)
        with self.assertRaisesRegex(ValueError, "核验"):
            export_database_scripts(self.root)
        self.database[1][TABLE] = "订单"
        for _ in range(2):
            self.assertEqual(self.action("verifyTables", proposal=proposal)["statuses"], ["结构已核验"])
        self.assertFalse(self.action("readPending")["pending"])
        self.remote.submit_table.assert_called_once_with(KEY, mode="CREATE", sql=SQL)
        self.assertEqual(read_registry(self.root)["tables"][TABLE]["sql"], SQL)
        self.assertEqual(read_technical(self.path).plan["entities"], [])
        export_database_scripts(self.root)
        self.assertEqual((self.root / "backend/db/v1/create.sql").read_text(encoding="utf-8"), SQL + "\n")

    def test_planned_table_and_reuse(self):
        """规划已建表只交付一次，普通接口不能从开发阶段提交变更。"""
        self.inputs.update(tablePlans=[PLAN], sources=[{"kind": "table", "tables": [{"sourceId": DB["sourceId"], "table": TABLE}]}],
                           verifiedResources=[{"kind": "table", "table": TABLE, "fields": COLS}])
        self.commit()
        self.commit()
        with self.assertRaisesRegex(ValueError, "业务编排"):
            self.action("designTables")
        self.assertEqual(list(current_tables(self.root, self.config, self.plan)[0]), [TABLE])
        self.remote.submit_table.assert_not_called()

    def test_reused_only(self):
        """无建表语句的实际表只读核验，字段漂移必须阻断启动。"""
        from app.services.managed_database_client import ManagedDatabaseStartupError
        self.inputs.update(sources=[{"kind": "table", "tables": [{"sourceId": DB["sourceId"], "table": TABLE}]}],
                           verifiedResources=[{"kind": "table", "table": TABLE, "fields": COLS}])
        self.commit()
        remote = Mock()
        remote.check_runtime_tables.return_value = {"ready": True, "tables": [], "datasourceId": 2}
        with patch("app.services.managed_database_metadata.read_managed_columns", return_value={"columns": COLS}) as cols:
            reports = []
            prepare_managed_startup(self.root, client=remote, on_readiness=reports.append)
            self.assertEqual(reports[-1]["tables"][0]["status"], "SYNCED")
            cols.return_value = {"columns": []}
            with self.assertRaises(ManagedDatabaseStartupError):
                prepare_managed_startup(self.root, client=remote)
        export_database_scripts(self.root)
        self.assertFalse((self.root / "backend/db/v1/create.sql").read_bytes())

    def test_reject_missing_or_changed_registry(self):
        """错误的规划指纹不能变成空交付。"""
        data = read_registry(self.root)
        data["planHash"] = "a" * 64
        registry_path(self.root).write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.action("readPending")

    def test_alter_existing_and_created(self):
        """没有初始建表语句时单独交付扩列，否则合并完整结构，不能重复追加。"""
        from app.services.application_tables import add_verified
        plan = {**PLAN, "operation": "alter",
                "fields": [{**PLAN["fields"][0], "name": "note", "label": "备注", "required": False, "primaryKey": False}],
                "sql": f"ALTER TABLE `{TABLE}` ADD COLUMN `note` VARCHAR(48) NULL COMMENT '备注';"}
        data = read_registry(self.root)
        add_verified(data, PLAN)
        add_verified(data, plan)
        add_verified(data, plan)
        self.assertEqual(data["tables"][TABLE]["sql"].count("`note`"), 1)
        self.inputs.update(tablePlans=[plan], sources=[{"kind": "table", "tables": [{"sourceId": DB["sourceId"], "table": TABLE}]}],
                           verifiedResources=[{"kind": "table", "table": TABLE, "fields": COLS}])
        self.commit()
        export_database_scripts(self.root)
        self.assertFalse((self.root / "backend/db/v1/create.sql").read_bytes())
        self.assertIn(plan["sql"], (self.root / "backend/db/v1/alter.sql").read_text(encoding="utf-8"))
        self.config["branchName"] = "v2"
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        export_database_scripts(self.root)
        self.assertFalse((self.root / "backend/db/v2/alter.sql").read_bytes())

    def test_retry_requires_matching_failure(self):
        """过期失败记录不能解锁新提交，真实失败才允许同一预览再次确认。"""
        proposal = self.preview()
        self.action("executeTable", proposal=proposal, table=TABLE, confirmed=True)
        operation = {"operationId": "99", "mode": "CREATE", "tableName": TABLE, "tableNames": [],
                     "status": "FAILED", "createdAt": "", "executionResult": {"recoveryState": ""}}
        self.remote.list_table_operations.return_value = [operation]
        self.assertEqual(self.action("verifyTables", proposal=proposal)["statuses"], ["结果待核对"])
        self.assertTrue(self.action("readPending")["pending"])
        operation["operationId"] = "100"
        self.assertEqual(self.action("verifyTables", proposal=proposal)["statuses"], ["执行失败 · 可重试"])
        self.assertFalse(self.action("readPending")["pending"])
        self.action("executeTable", proposal=proposal, table=TABLE, confirmed=True)
        self.assertEqual(self.remote.submit_table.call_count, 2)

    def test_revision_reuses_confirmed_bindings(self):
        """仅调整架构时更新目录版本，编排来源继续可用。"""
        persist_technical(self.path, {**self.plan, "architecture": {"data": "使用订单数据"}})
        self.assertEqual(self.action("readPending"), {"pending": []})

    def test_no_database_writes_for_external_and_frontend(self):
        """外部脚本不能提交到模拟库，纯前端不能发起设计。"""
        self.config["datasource"] = {"type": "database", "db": {}}
        self.config.pop("managedDatabase")
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.inputs["builtin"] = False
        self.commit()
        with self.assertRaisesRegex(ValueError, "外部数据库"):
            self.action("executeTable", table=TABLE, confirmed=True, proposal={"changes": [PLAN]})
        with patch("app.services.development_tables.ApplicationConfigRepository.load",
                   return_value={"engineering": {"type": "frontend"}}):
            with self.assertRaisesRegex(ValueError, "当前工程"):
                self.action("designTables")
        self.remote.submit_table.assert_not_called()

    def test_no_table_no_check_sql(self):
        """仅待配置编排时不向服务提交空 SQL 数组。"""
        client = Mock()
        snapshot = prepare_managed_startup(self.root, client=client)
        self.assertEqual(snapshot.table_names, ())
        client.check_runtime_tables.assert_not_called()
