"""验证全局目录所有权、局部恢复、全局冲突及原子完整发布。"""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.agents.main.technical_plan_catalog_markdown import parse_fields, parse_registry
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_catalog_parts_validation import validate_backend_registry
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from tests.technical_plan_catalog_fixture import catalog_response, catalog_responses
from tests.technical_plan_markdown_fixture import model_text
from tests.test_technical_plan_modular_generation import modular_fixture, fragment_outputs


class CatalogModel:
    """根据目录阶段选择受控对象，后续 Contract 与页面仍走真实生成编排。"""

    def __init__(self, catalog, contracts, pages):
        """保存预期业务事实和逐次请求，便于注入单个目录片段错误。"""

        self.catalog = catalog
        self.calls = []
        self.remaining = iter(fragment_outputs(catalog, contracts, pages)[len(catalog_responses(catalog)):])

    def __call__(self, prompt):
        """目录响应按实际阶段裁剪，其他阶段按既有完整片段响应。"""

        self.calls.append(prompt)
        if prompt.startswith("技术规划局部修复"):
            if "字段重复" in prompt:
                rows = self.catalog["entities"][1]["fields"]
                return model_text({"fields": rows}).splitlines()[-1] if len(rows) == 1 else "无效回复"
            return model_text({"action_bindings": self.catalog["action_bindings"][-1:]}).splitlines()[-1]
        if "catalog_joint_repair" in prompt.splitlines()[0]:
            return model_text({"contracts": self.catalog["contracts"]})
        if "catalog_" in prompt.splitlines()[0]:
            return model_text(catalog_response(prompt, self.catalog))
        return next(self.remaining)


class TechnicalPlanCatalogPartsTests(TestCase):
    """不替换目录校验或存储，检查跨片段约束及恢复后真正发起的模型请求。"""

    def setUp(self):
        """创建两个共享实体、两个业务 Contract、三个页面及组合业务步骤。"""

        self.requirement, self.catalog, self.contracts, self.pages = modular_fixture()
        self.model = CatalogModel(self.catalog, self.contracts, self.pages)

    def test_catalog_is_split_by_ownership_and_publishes_only_complete_result(self):
        """全局只输出身份，实体、接口及动作映射各归一个局部请求。"""

        progress = {}
        result = generate_technical_plan_sections(self.requirement, invoke=self.model, fragments=progress)
        self.assertEqual(result["entities"], self.catalog["entities"])
        self.assertEqual(result["api_contracts"], self.contracts)
        stages = [prompt.splitlines()[0] for prompt in self.model.calls]
        for stage, count in (("catalog_registry", 1), ("catalog_entity", 2), ("catalog_endpoints", 2), ("catalog_bindings", 3)):
            self.assertEqual(sum(stage in item for item in stages), count)
        for prompt in self.model.calls:
            if "catalog_endpoints" in prompt.splitlines()[0]:
                self.assertIn("默认只返回操作是否成功，并在 summary 中写明", prompt)
                self.assertIn("只有已确认需求明确要求由该接口返回记录标识或其他数据时", prompt)
        contexts = [json.loads(prompt.splitlines()[-1]) for prompt in self.model.calls[:8]]
        self.assertNotIn("fields", catalog_response(self.model.calls[0], self.catalog)["entities"][0])
        self.assertEqual({page["pageId"] for page in contexts[1]["pages"]}, {"orders", "order_detail"})
        self.assertNotIn("SECRET-DO-NOT-PROMPT", "".join(self.model.calls))
        self.assertFalse(any(key.startswith("catalog-part:") for key in progress["completed"]))
        self.assertEqual(progress["completed"]["catalog"], self.catalog)

    def test_truncation_switches_to_markdown_and_rejects_unlocatable_json(self):
        """整篇被截断后转为分段，目录误回 JSON 时无可定位行，保留原稿并停止。"""
        self.requirement["technical_plan_generation_mode"] = "whole"
        calls = []

        def invoke(prompt):
            """显式截断之后只允许一次目录调用。"""
            calls.append(prompt)
            self.assertIn("不输出 JSON", prompt)
            if len(calls) == 1:
                raise PlanningOutputTruncated("length")
            return json.dumps(catalog_response(prompt, self.catalog), ensure_ascii=False)

        progress = {}
        with self.assertRaisesRegex(ValueError, "无法准确"):
            generate_technical_plan_sections(self.requirement, invoke=invoke, fragments=progress)
        self.assertEqual(len(calls), 2)
        self.assertIn("catalog_registry", calls[1].splitlines()[0])
        self.assertEqual(json.loads(progress["pending"]["text"]), catalog_responses(self.catalog)[0])

    def test_markdown_preserves_enums_and_rejects_extra_sections(self):
        """原文换行、中文逗号、转义符与整篇一致，目录不能吞掉额外章节。"""
        fields = parse_fields("## 实体字段\r\n| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |\r\n"
                              "| --- | --- | --- | --- | --- | --- |\r\n"
                              "| state | 状态 | enum | 否 | open，closed | 启用&#124;关闭 |")
        self.assertEqual(fields["fields"][0], {"name": "state", "label": "状态", "type": "enum",
                         "required": False, "enum_values": ["open", "closed"], "description": "启用|关闭"})
        with self.assertRaisesRegex(ValueError, "未知章节"):
            parse_registry("## 实体\n无\n\n## 接口分组\n无\n\n## 其他\n无")

    def test_registry_rejects_unknown_ownership_and_old_bulk_response(self):
        """旧的整目录包络及未知实体归属不能作为当前全局身份响应。"""

        registry = catalog_responses(self.catalog)[0]
        for value in (self.catalog, {"contracts": []}, {"entities": []},
                {**registry, "contracts": [{**registry["contracts"][0], "entity_ids": ["unknown"]}]}):
            with self.subTest(value=list(value)), self.assertRaises(ValueError):
                validate_backend_registry(value, self.requirement["confirmed_product_plan"])

    def test_cross_contract_route_conflict_uses_bounded_joint_repair(self):
        """跨组路由冲突改用联合片段，耗尽后保留原分组及成功接口。"""

        self.catalog["contracts"][0]["endpoints"][0]["path"] = "/api/shared/{first}"
        self.catalog["contracts"][1]["endpoints"][0]["path"] = "/api/shared/{second}"
        for spec, contract in zip(self.catalog["contracts"], self.contracts):
            # 两个能力可共享路径范围，但仍不得重复占用同一规范化 HTTP 路由。
            spec["base_path"] = contract["base_path"] = "/api/shared"
        progress, joint_prompts = {}, []

        def invoke(prompt):
            """联合响应保留冲突，以验证有界失败及未修改原候选。"""

            if "catalog_joint_repair" in prompt.splitlines()[0]:
                joint_prompts.append(prompt)
                return model_text({"contracts": self.catalog["contracts"]})
            return self.model(prompt)

        with self.assertRaisesRegex(ValueError, "method/path"):
            generate_technical_plan_sections(self.requirement, invoke=invoke, fragments=progress)
        self.assertEqual(len(joint_prompts), 3)
        self.assertNotIn("catalog", progress["completed"])
        self.contracts[1]["endpoints"][0]["path"] = "/api/shared/customers"
        self.catalog["contracts"][0]["endpoints"][0]["path"] = self.contracts[0]["endpoints"][0]["path"]
        self.catalog["contracts"][1]["endpoints"][0]["path"] = self.contracts[1]["endpoints"][0]["path"]
        # 已完成第一目录的内容不会悄悄被外部夹具修改；恢复时保持其冻结路由。
        self.contracts[0]["endpoints"][0]["path"] = "/api/shared/{first}"
        self.contracts[0]["endpoints"][0]["parameters"] = [{"name": "first", "in": "path", "required": True, "schema": {"type": "string"}}]
        self.catalog["contracts"][0]["endpoints"][0]["path"] = "/api/shared/{first}"
        resumed = CatalogModel(self.catalog, self.contracts, self.pages)
        result = generate_technical_plan_sections(self.requirement, invoke=resumed, fragments=progress)
        self.assertEqual(result["api_contracts"], self.contracts)
        self.assertEqual(sum("catalog_" in prompt.splitlines()[0] for prompt in resumed.calls), 4)
        self.assertIn("catalog_joint_repair", resumed.calls[0].splitlines()[0])

    def test_invalid_entity_fields_preserve_other_completed_entity(self):
        """第二实体重复字段时只撤下该响应，恢复不会重生成全局身份和第一实体。"""

        progress = {}
        self.catalog["entities"][1]["fields"].append(deepcopy(self.catalog["entities"][1]["fields"][0]))
        with self.assertRaisesRegex(ValueError, "重复"):
            generate_technical_plan_sections(self.requirement, invoke=self.model, fragments=progress)
        self.catalog["entities"][1]["fields"].pop()
        resumed = CatalogModel(self.catalog, self.contracts, self.pages)
        generate_technical_plan_sections(self.requirement, invoke=resumed, fragments=progress)
        self.assertTrue(resumed.calls[0].startswith("技术规划局部修复"))
        self.assertIn("客户编号", resumed.calls[0])
        self.assertFalse(any("catalog_entity" in prompt.splitlines()[0] for prompt in resumed.calls))

    def test_bad_binding_retries_same_page_without_replanning_apis(self):
        """动作映射引用未知接口时，不重复全局身份、实体字段或接口目录。"""

        progress = {}
        binding = self.catalog["action_bindings"][-1]
        endpoint_id = binding["endpointId"]
        binding["endpointId"] = "missing.read"
        with self.assertRaisesRegex(ValueError, "未知接口"):
            generate_technical_plan_sections(self.requirement, invoke=self.model, fragments=progress)
        binding["endpointId"] = endpoint_id
        resumed = CatalogModel(self.catalog, self.contracts, self.pages)
        result = generate_technical_plan_sections(self.requirement, invoke=resumed, fragments=progress)
        self.assertEqual(result["pages"], self.pages)
        self.assertFalse(any("catalog_" in prompt.splitlines()[0] for prompt in resumed.calls))
        self.assertIn("missing.read", resumed.calls[0])

    def test_process_exit_resumes_entity_parts_before_catalog_publication(self):
        """身份与首实体持久化后直接退出，父进程从第二实体继续且此前不发布完整目录。"""

        with tempfile.TemporaryDirectory() as workspace:
            requirement = {**self.requirement, "technical_plan_generation_workspace": workspace}
            path = Path(workspace) / "inputs.json"
            path.write_text(json.dumps([requirement, self.catalog]))
            script = '''
import json,os,sys
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from tests.technical_plan_catalog_fixture import catalog_response
from tests.technical_plan_markdown_fixture import model_text
req,catalog=json.load(open(sys.argv[1]))
count=0
def invoke(prompt):
    """联合目录及首实体同步成功后，模拟测试进程立即结束。"""
    global count
    count+=1
    if count>2:os._exit(73)
    return model_text(catalog_response(prompt,catalog))
generate_technical_plan_sections(req,invoke=invoke)
'''
            process = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True, timeout=30)
            self.assertEqual(process.returncode, 73, process.stderr.decode())
            store = TechnicalPlanFragmentStore(workspace)
            directory = json.loads(store.path.read_text())
            self.assertNotIn("catalog", directory["completed"])
            self.assertEqual(len(directory["completed"]), 2)
            resumed = CatalogModel(self.catalog, self.contracts, self.pages)
            result = generate_technical_plan_sections(requirement, invoke=resumed)
            self.assertEqual(result["api_contracts"], self.contracts)
            self.assertEqual(json.loads(resumed.calls[0].splitlines()[-1])["entity"]["id"], "Customer")

    def test_failed_complete_publication_preserves_durable_children(self):
        """完整目录原子发布失败时不泄露半目录，重试无需重新请求任何目录片段。"""

        with tempfile.TemporaryDirectory() as workspace:
            requirement = {**self.requirement, "technical_plan_generation_workspace": workspace}
            with patch.object(TechnicalPlanFragmentStore, "replace", side_effect=OSError("目录发布失败")):
                with self.assertRaisesRegex(OSError, "目录发布失败"):
                    generate_technical_plan_sections(requirement, invoke=self.model)
            directory = json.loads(TechnicalPlanFragmentStore(workspace).path.read_text())
            self.assertNotIn("catalog", directory["completed"])
            self.assertEqual(len(directory["completed"]), 8)
            resumed = CatalogModel(self.catalog, self.contracts, self.pages)
            generate_technical_plan_sections(requirement, invoke=resumed)
            self.assertFalse(any("catalog_" in prompt.splitlines()[0] for prompt in resumed.calls))
