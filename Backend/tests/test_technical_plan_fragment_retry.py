"""验证独立片段预算、反馈隔离及外层不得放大模型尝试次数。"""

from collections import Counter
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.main import planner
from app.agents.main.technical_plan_catalog_markdown import parse_registry
from app.agents.main.technical_plan_line_errors import PlanLineError
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed, generate_fragment
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.graph.nodes import planning
from app.services.run_workers import bind_run_workers
from app.services.workspace_process_registry import workspace_process_registry
from tests.technical_plan_markdown_fixture import formal_contracts
from tests.test_technical_plan_modular_generation import modular_fixture, fragment_outputs
from tests.test_technical_plan_contract_batches import batch_fixture, BatchModel, batch_context, truncate_whole_order


class TechnicalPlanFragmentRetryTests(TestCase):
    """只替换模型响应，执行生产片段解析、局部校验、拼接与外层错误收口。"""

    def _generate(self, requirement, invoke, *, progress=None):
        """共用真实外层生成入口，全量校验在专项 Workflow 回归中验证。"""

        with patch.object(planner, "_invoke_prompt_with_chat_model", side_effect=invoke), patch.object(
            planning, "_project_plan_validation_errors", return_value=[],
        ), patch.object(planning, "_planning_token_callback"):
            return planning._generate_valid_technical_plan({}, requirement, None, generation_fragments=progress)

    def test_section_retry_rebuilds_only_failed_fragment(self):
        """已通过的片段不得再次请求模型，只有失败片段在主动升级后重建。"""
        cache = {"page:ok": {"name": "已完成"}}
        pending = {"pending": {"key": "page:bad", "original": "错误", "text": "仍然错误"}}
        invoke, save = Mock(return_value="正确"), Mock()
        options = dict(invoke=invoke, validate=dict, save=save, label="页面", parse=lambda text: {"name": text},
                       progress=pending, requirement={"technical_retry_section": True})
        self.assertEqual(generate_fragment(cache, "page:ok", "正确片段", **options), {"name": "已完成"})
        invoke.assert_not_called()
        self.assertEqual(generate_fragment(cache, "page:bad", "错误片段", **options), {"name": "正确"})
        self.assertIn("重新生成该片段", invoke.call_args.args[0])
        invoke.assert_called_once()
        save.assert_called_once_with("page:bad", {"name": "正确"})
        self.assertNotIn("pending", pending)

    def test_every_catalog_contract_and_page_gets_three_independent_attempts(self):
        """所有片段都前两次格式错误、第三次成功，不共享三次总预算或重复已成功片段。"""

        requirement, catalog, contracts, pages = modular_fixture()
        outputs = fragment_outputs(catalog, contracts, pages)
        responses = []
        for output in outputs:
            line = next(row for row in output.splitlines() if row.startswith("|") and "---" not in row)
            # 每个目录或契约都带表格，改坏第一条数据的列数。
            row = output.split(line, 1)[1].strip().splitlines()[1]
            responses.extend([output.replace(row, row + " 多余列 |", 1), "错误回复", row])
        responses = iter(responses)
        prompts = []

        def invoke(prompt, **kwargs):
            """记录三次尝试的真实上下文，不用统一成功假结果跳过片段校验。"""

            prompts.append(prompt)
            return next(responses)

        plan, errors, _ = self._generate(requirement, invoke)
        self.assertIsNotNone(plan, errors)
        self.assertEqual(plan["api_contracts"], formal_contracts(contracts))
        self.assertEqual(plan["pages"], pages)
        self.assertEqual(len(prompts), len(outputs) * 3)
        for index in range(0, len(prompts), 3):
            self.assertTrue(prompts[index].startswith("生成阶段"))
            for prompt in prompts[index+1:index+3]:
                self.assertTrue(prompt.startswith("技术规划局部修复"))
                self.assertIn("多余列", prompt)
                self.assertNotIn(requirement["planning_adjustment_request"], prompt)
            self.assertIn("上次替换未采用", prompts[index+2])

    def test_schema_plan_field_groups_and_endpoint_batches_have_independent_budgets(self):
        """大 Contract 的目录、各字段组和各接口批次分别三次后成功，邻居不受影响。"""

        requirement, catalog, contract, page, schema_plan = batch_fixture(fields=70)
        model = BatchModel(catalog, contract, page, schema_plan)
        calls = Counter()
        replies = []

        def invoke(prompt, **kwargs):
            """按实际 Schema 或接口组身份注入两次格式错误，随后返回当前组真实内容。"""

            if prompt.startswith("技术规划局部修复"):
                calls[next(reversed(calls))] += 1
                return replies.pop(0)
            truncate_whole_order(prompt)
            stage = prompt.splitlines()[0]
            if "contract_schema_fields" in stage:
                context = batch_context(prompt)
                identity = (stage, context["schema"]["name"], tuple(context["fields"]))
            elif "contract_endpoints" in stage:
                identity = (stage, tuple(e["id"] for e in batch_context(prompt)["endpoints"]))
            elif "contract_schema_plan" in stage:
                identity = (stage,)
            else:
                return model(prompt)
            calls[identity] += 1
            original = model(prompt)
            if "contract_endpoints" in stage:
                row = original.splitlines()[0]
                broken = row + "错误"
            else:
                row = next(r for r in original.splitlines() if r.startswith("| Output |"))
                broken = row + " 多余列 |"
            replies.extend(["错误回复", row])
            return original.replace(row, broken, 1)

        plan, errors, _ = self._generate(requirement, invoke)
        self.assertIsNotNone(plan, errors)
        self.assertEqual(plan["api_contracts"], formal_contracts([contract]))
        self.assertGreater(len(calls), 3)
        self.assertEqual(set(calls.values()), {3})
        self.assertEqual(sum(map(len, model.field_groups)), 70)
        self.assertEqual(sum(map(len, model.endpoint_groups)), len(contract["endpoints"]))

    def test_exhaustion_after_another_module_retried_does_not_replay_outer_loop(self):
        """前一模块第三次成功后，后一模块仍有三次；耗尽即停，不开始页面或重放外层。"""

        requirement, catalog, contracts, pages = modular_fixture()
        outputs = fragment_outputs(catalog, contracts, pages)
        catalog_count = len(outputs) - len(contracts)
        first, second = outputs[-2:]
        first_row, second_row = first.splitlines()[-1], second.splitlines()[-1]
        queue = iter(outputs[:catalog_count] + [first + " 多余 |", "无效", first_row, second + " 多余 |"] + ["无效"] * 3)
        calls = []

        def invoke(prompt, **kwargs):
            """响应队列耗尽将直接使测试失败，暴露任何额外自动调用。"""

            calls.append(prompt)
            return next(queue)

        progress = {}
        plan, errors, _ = self._generate(requirement, invoke, progress=progress)
        self.assertIsNone(plan)
        self.assertIn("contract:customers_api", errors[0])
        self.assertIn("已尝试 4 次", errors[0])
        self.assertEqual(len(calls), catalog_count + 7)
        self.assertEqual(set(progress["completed"]), {"catalog", "contract:orders_api"})
        remaining = iter([second_row])
        resumed = generate_technical_plan_sections(requirement, invoke=lambda prompt: next(remaining), fragments=progress)
        self.assertEqual(resumed["pages"], pages)

    def test_only_latest_validation_feedback_is_used(self):
        """当前片段每次只收到最新诊断，成功后其他片段没有这份错误。"""

        prompts, cache = [], {}
        responses = iter(["| 名称 |\n| --- |\n| 第一次专属诊断 |", "| 第二次专属诊断 |", "| 通过 |"])

        def invoke(prompt):
            """收集提示词并返回连续两种校验问题。"""

            prompts.append(prompt)
            return next(responses)

        def validate(value):
            """模拟业务校验，以验证诊断来自本次错误而非累计历史。"""

            if "error" in value:
                raise PlanLineError(value["error"], 3)
            return value

        def parse(text):
            """仅将受控文本转为校验所需的数据。"""
            return {} if "通过" in text else {"error": text.splitlines()[-1]}

        save = Mock()
        events = []
        with patch("app.services.technical_planning_output.get_stream_writer", return_value=events.append):
            generate_fragment(cache, "page:first", "阶段\n原始业务要求", invoke, validate, save, label="首页接口绑定", parse=parse)
        results = events[1::2]
        self.assertEqual([event["step"] for event in results],
                         ["generate", "validate", "repair", "validate", "repair", "validate"])
        self.assertEqual([event["status"] for event in results],
                         ["completed", "failed", "completed", "failed", "completed", "completed"])
        self.assertEqual([event["detail"] for event in results if "detail" in event],
                         ["第 3 行：| 第一次专属诊断 |", "第 3 行：| 第二次专属诊断 |"])
        self.assertIn("第一次专属诊断", prompts[1])
        self.assertNotIn("第一次专属诊断", prompts[2])
        self.assertIn("第二次专属诊断", prompts[2])
        neighbor = Mock(return_value="通过")
        generate_fragment(cache, "page:next", "阶段\n原始业务要求", neighbor, validate, save, label="详情页接口绑定", parse=parse)
        neighbor.assert_called_once_with("阶段\n原始业务要求")

    def test_storage_and_model_boundary_errors_do_not_retry_generation(self):
        """保存拒绝或模型配置失败都不反复生成，未保存候选不能进入成功缓存。"""

        for phase in ("save", "model"):
            with self.subTest(phase=phase):
                invoke = Mock(return_value="## 实体\n无\n\n## 接口分组\n无")
                save = Mock()
                if phase == "save":
                    save.side_effect = ValueError("输入已变化")
                else:
                    invoke.side_effect = ValueError("模型配置错误")
                cache = {}
                with self.assertRaises(PlanningFragmentFailed) as caught:
                    generate_fragment(cache, "page:test", "阶段\n原始业务要求", invoke, dict, save, label="测试目录", parse=parse_registry)
                self.assertEqual(caught.exception.attempts, 1)
                self.assertEqual(invoke.call_count, 1)
                self.assertEqual(cache, {})

    def test_cancel_after_invalid_output_prevents_next_attempt(self):
        """模型输出错误同时收到停止时，局部重试也必须在下一请求前退出。"""

        run_id = "fragment-retry-cancellation"
        calls = []

        def invoke(prompt):
            """首轮无效输出后模拟用户停止，确认不会发出第二轮模型请求。"""

            calls.append(prompt)
            workspace_process_registry.cancel_run(run_id)
            return '{"broken":'

        try:
            with bind_run_workers(run_id, ""), self.assertRaisesRegex(RuntimeError, "当前运行已停止"):
                generate_fragment({}, "page:test", "阶段\n要求", invoke, dict, Mock(), label="测试目录", parse=parse_registry)
        finally:
            workspace_process_registry.allow_run(run_id)
        self.assertEqual(len(calls), 1)
