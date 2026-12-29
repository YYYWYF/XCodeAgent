"""分别回归共享依据投影、提示词契约和可选的真实模型设计。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from langsmith import tracing_context

from app.agents.main.frontend_design_prompt import FRONTEND_DESIGN_PROMPT
from app.config import Settings
from app.services.frontend_design_contracts import compile_design
from app.services.frontend_design_sharing import sharing_prompt_context
from app.services.frontend_implementation_design import _facts, prepare_frontend_design
from app.services.page_identity import canonical_page_entry_path
from app.workspace.frontend_design_documents import parse_design, render_design, replace_design_on_commit
from tests.test_build_task_reuse_workspace import _template_state_context


def _scenario(workspace, *selected):
    """提供当前正式投影形状的合成页面，无生产数据及模型输出。"""
    pages = [
        {"pageId": "schedule", "name": "资源排期甘特图", "goal": "资源排期甘特图与任务管理列表共用一份内置任务数据。",
         "information_items": [{"description": "按资源折叠行，构建可见行和平铺甘特条；计算缩放刻度下的条块几何。"}]},
        {"pageId": "tasks", "name": "任务管理列表", "goal": "按状态筛选并展示资源排期甘特图所用的同一份任务数据。"},
        {"pageId": "form", "name": "费率申请", "goal": "维护多区域费率申请。",
         "information_items": [{"description": "独立的申请人编辑区、阶梯费率交互表和费用预览区。"},
                               {"description": "编辑、保存中、回退与确认多个阶段联动，切换申请人须处理异步响应过期。"},
                               {"description": "费用按分段费率和舍入边界计算，生效日期按日历区间另行推算。"}]},
        {"pageId": "people", "name": "人员列表", "goal": "简单只读人员列表，使用人员分页查询接口、useRequest 和受控分页。"},
    ]
    card_pages = {
        "stations": {"name": "工位巡检", "goal": "在同页的不同分组展示多组可操作的工位卡片。",
                     "information_items": [{"description": "每张卡片采用相同的故障数、巡检进度、确认按钮与展开操作，只有工位数据不同。现有通用卡片只提供容器，其他页面没有该交互。"}]},
        "metrics": {"name": "指标概览", "goal": "用标准 ProCard 映射展示三个只读指标。",
                    "information_items": [{"description": "仅标题和值不同，无特殊行为、布局与交互。标准组件已经满足展示需求。"}]},
    }
    pages.extend({"pageId": key, **card_pages[key]} for key in selected if key in card_pages)
    feature = {"id": "task-catalog", "description": "工期按包含起止日的自然日规则计算。两页共用同一内置任务目录。",
               "links": [{"pageId": "schedule", "items": ["时间轴显示工期"]},
                         {"pageId": "tasks", "items": ["任务表显示工期"]}],
               "acceptance": [{"id": "dates", "text": "单日任务的工期为一天。"}]}
    contracts = [{"pageId": page["pageId"], "requiredEndpointIds": ["people.list"] if page["pageId"] == "people" else []}
                 for page in pages]
    endpoint = {"id": "people.list", "method": "GET", "path": "/api/people", "summary": "分页查询人员"}
    return SimpleNamespace(
        workspace=workspace, workspace_snapshot={}, confirmed_plan=None,
        scope={"type": "page", "targetId": selected[0]} if len(selected) == 1 else {"type": "application", "targetId": "application"},
        formal_state={"requirement_spec": {"features": [feature], "crossPageAcceptance": []}, "product_plan": {"pages": pages}},
        build_context={"required_unit_ids": [f"page:{page_id}" for page_id in selected], "template_context": {}},
        project_plan={"confirmation_status": "confirmed", "page_implementation_contracts": contracts, "pages": pages,
                      "api_contracts": [{"id": "people", "entity_ids": ["person"], "endpoints": [endpoint]}]},
    )


def _existing_design(workspace):
    """准备已落地的人工设计输入及源码，供测试增量范围和兼容性。"""
    entry = canonical_page_entry_path("schedule")
    module = "frontend/src/constants/taskCatalog.ts"
    page_source = (
        "import { TASKS, getDurationDays } from '../../constants/taskCatalog';\n"
        "export default function Schedule() { return TASKS.map(task => getDurationDays(task.start, task.end)).join(', '); }\n"
    )
    module_source = (
        "export const TASKS = [{ id: 't1', status: 'planned', start: '2026-01-01', end: '2026-01-02' }] as const;\n"
        "export function getDurationDays(start: string, end: string) { return (Date.parse(end) - Date.parse(start)) / 86400000 + 1; }\n"
    )
    for path, source in ((entry, page_source), (module, module_source)):
        target = Path(workspace, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    sections = {
        ("Page", "schedule"): {"Files": f"| {entry} | modify | 时间轴与折叠控制 |", "Dependencies": "| task-catalog |",
                               "Technical Decisions": "只在本页控制折叠。", "State and Data Flow": "任务目录 → 时间轴派生行。",
                               "Verification": "展开行不会写入目录。"},
        ("Shared Module", "task-catalog"): {"Files": f"| {module} | modify | 内置任务目录 |", "Dependencies": "none",
                                          "Contract": (
                                              f"只读任务目录与工期规则。\n- 公开接口：`{module}` → `TASKS` — 包含 id、status、start、end。\n"
                                              f"- 公开接口：`{module}` → `getDurationDays` — 含起止日的自然日工期。"
                                          )},
    }
    return sections


class FormalSharingTests(unittest.TestCase):
    """验证确定性投影、范围隔离、预算及共享依据指纹。"""

    def test_function_and_page_requirements_reach_related_pages_without_api_or_cross_acceptance(self):
        """共同功能覆盖和页面描述足以传出无 API 的跨页约束。"""
        with TemporaryDirectory() as workspace:
            context = _scenario(workspace, "tasks", "form")
            data = _facts(context)[1]
        sharing = data["sharingContext"]
        requirements = sharing["tasks"]["requirements"]
        self.assertTrue(any(item["source"] == "feature" and "内置任务目录" in item["text"] for item in requirements))
        self.assertTrue(any(item["source"] == "pageRequirement" and "共用一份内置任务数据" in item["text"]
                            and item["pageIds"] == ["schedule", "tasks"] for item in requirements))
        self.assertTrue(any(item.get("ownerPageId") == "schedule" for item in requirements))
        self.assertNotIn("schedule", data["pages"])
        self.assertNotIn("内置任务", json.dumps(sharing["form"], ensure_ascii=False))

    def test_formal_changes_invalidate_related_page_fingerprints_before_prompt_truncation(self):
        """改动超过发送预算的规则尾部仍失效，无关页面的指纹保持稳定。"""
        with TemporaryDirectory() as workspace:
            context = _scenario(workspace, "tasks", "form")
            feature = context.formal_state["requirement_spec"]["features"][0]
            feature["description"] = "共用目录。" + "额外说明" * 150 + "日期含结束日。"
            _, before, fingerprints, _, _ = _facts(context)
            feature["description"] = feature["description"].replace("日期含结束日", "日期不含结束日")
            _, after, changed, _, _ = _facts(context)
        self.assertEqual(sharing_prompt_context(before["sharingContext"], {}, None),
                         sharing_prompt_context(after["sharingContext"], {}, None))
        self.assertNotEqual(fingerprints["tasks"], changed["tasks"])
        self.assertEqual(fingerprints["form"], changed["form"])

    def test_cross_acceptance_and_technical_relations_with_bounded_history(self):
        """技术关系只提供共同实体与接口线索，旧页只投影能追溯的设计摘要。"""
        with TemporaryDirectory() as workspace:
            context = _scenario(workspace, "tasks")
            context.formal_state["requirement_spec"]["crossPageAcceptance"] = [
                {"id": "consistency", "text": "任务管理列表和资源排期甘特图的任务编号一致。"},
            ]
            context.project_plan["api_contracts"][0]["endpoints"].append({"id": "people.summary"})
            for page, endpoint in zip(context.project_plan["page_implementation_contracts"],
                                      ["people.summary", "people.list", "people.summary", "people.list"], strict=True):
                page["requiredEndpointIds"] = [endpoint]
            data = _facts(context)[1]
            prior = _existing_design(workspace)
        compact = sharing_prompt_context(data["sharingContext"], prior, {
            "task_registry": {"page:schedule::page": {"status": "completed"}},
        })["tasks"]
        self.assertTrue(any(item["source"] == "crossPageAcceptance" for item in compact["requirements"]))
        relations = {item["pageId"]: item for item in compact["technicalRelations"]}
        self.assertEqual(relations["schedule"]["sharedEndpointIds"], [])
        self.assertEqual(relations["schedule"]["sharedEntityIdsViaApiContracts"], ["person"])
        self.assertEqual(relations["people"]["sharedEndpointIds"], ["people.list"])
        self.assertEqual([item["pageId"] for item in compact["relatedPageDesigns"]], ["schedule"])
        history = compact["relatedPageDesigns"][0]
        self.assertIn("任务目录", history["dataFlow"])
        self.assertIn("折叠控制", history["fileResponsibilities"])
        self.assertEqual(history["taskStatus"], "completed")
        self.assertNotIn("export default", json.dumps(compact))
        self.assertLess(len(json.dumps(compact, ensure_ascii=False)), 5600)


class FrontendDesignPromptTests(unittest.TestCase):
    """约束提示词中的决策要求和现有 Markdown 格式，不评价模型输出。"""

    def test_prompt_requires_shared_source_and_scope_aware_split(self):
        """检查三个决策层及增量的授权措辞，示例继续能被现有解析器读取。"""
        for requirement in ("唯一公共数据来源", "共享静态数据", "共同实体不等于共享状态", "提取纯函数",
                            "业务公共模块与全局通用模块", "应评估统一组件", "不重复封装", "由本页任务交付",
                            "简单页面允许单文件", "不机械拆分", "保护范围外页面的直接和间接依赖",
                            "不要求逐个设计 Props", "影响模块边界或跨任务协作",
                            "每行只声明一个公开导出（包括类型）", "正式共享要求", "有明确页面和业务场景",
                            "优先放在页面目录", "仅有未来复用的设想", "消费者数量不决定模块归属"):
            self.assertIn(requirement, FRONTEND_DESIGN_PROMPT)
        example = FRONTEND_DESIGN_PROMPT[FRONTEND_DESIGN_PROMPT.index("## 公共模块：stable-module-id"):]
        sections = parse_design(example)
        self.assertEqual(set(sections["Shared Module", "stable-module-id"]), {"Files", "Dependencies", "Contract"})
        self.assertEqual(set(sections["Page", "current-page-id"]),
                         {"Files", "Dependencies", "Technical Decisions", "State and Data Flow", "Verification"})


class FrontendDesignMessageTests(unittest.IsolatedAsyncioTestCase):
    """在模型调用边界检查实际消息，同时避免构造任何模型输出。"""

    async def test_message_includes_history_summary_but_not_history_source(self):
        """单页请求传入相关页面摘要、保留思考关闭参数，并隔离旧页源码。"""
        with TemporaryDirectory() as workspace:
            previous = _existing_design(workspace)
            with replace_design_on_commit(workspace, render_design(previous)):
                pass
            context = _scenario(workspace, "tasks")
            policy = SimpleNamespace(model_max_tokens=8192, model_max_retries=0, request_timeout=10,
                                     unit_session_timeout=20)
            model = AsyncMock()
            model.ainvoke.side_effect = RuntimeError("已捕获模型请求")
            with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model) as create:
                with self.assertRaisesRegex(RuntimeError, "已捕获模型请求"):
                    await prepare_frontend_design(context, None, policy)
        messages = model.ainvoke.await_args.args[0]
        data = json.loads(messages[1].content)
        self.assertEqual(set(data["pages"]), {"tasks"})
        self.assertIn("任务目录", data["sharingContext"]["tasks"]["relatedPageDesigns"][0]["dataFlow"])
        self.assertNotIn(canonical_page_entry_path("schedule"), data["existingSource"])
        self.assertEqual(create.call_args.kwargs["extra_model_kwargs"],
                         {"thinking": {"type": "disabled"}, "reasoning_effort": "none"})


@unittest.skipUnless(os.getenv("XCODEAGENT_LIVE_FRONTEND_DESIGN") == "1", "需显式启用真实模型验收")
class LiveFrontendDesignTests(unittest.IsolatedAsyncioTestCase):
    """用真实模型调用检查合成场景的设计结果。"""

    async def _generate(self, context):
        """沿用详细设计服务及模型工厂，产生候选供回归断言和人工审阅。"""
        policy = SimpleNamespace(model_max_tokens=8192, model_max_retries=0, request_timeout=80,
                                 unit_session_timeout=120)
        context.build_context["template_context"] = _template_state_context(Path(context.workspace))
        with tracing_context(enabled=False):
            result = await prepare_frontend_design(context, Settings.from_env(), policy)
        print(result.markdown)
        return result.slices

    async def test_shared_task_source(self):
        """不存在公共模块时，由模型让两个页面依赖同一新增模块。"""
        with TemporaryDirectory() as workspace:
            slices = await self._generate(_scenario(workspace, "schedule", "tasks"))
        shared = set(slices["page:schedule"]["dependencies"]) & set(slices["page:tasks"]["dependencies"])
        self.assertTrue(any(f"frontend:shared:{key}" in slices for key in shared))

    async def test_complex_form_split(self):
        """复杂页面按职责设计多个页面内部文件。"""
        with TemporaryDirectory() as workspace:
            slices = await self._generate(_scenario(workspace, "form"))
        self.assertGreater(len(slices["page:form"]["files"]), 1)
        self.assertEqual(set(slices), {"page:form"})

    async def test_simple_people_list(self):
        """简单页面只保留页面入口与正式分页接口。"""
        with TemporaryDirectory() as workspace:
            slices = await self._generate(_scenario(workspace, "people"))
        self.assertEqual(set(slices), {"page:people"})
        self.assertEqual(len(slices["page:people"]["files"]), 1)

    async def test_repeated_domain_cards_stay_private(self):
        """多组重复业务卡片应提取本页组件，不生成公共模块。"""
        with TemporaryDirectory() as workspace:
            slices = await self._generate(_scenario(workspace, "stations"))
        self.assertEqual(set(slices), {"page:stations"})
        entry = canonical_page_entry_path("stations")
        self.assertTrue(any(item["path"].endswith(".tsx") and item["path"] != entry
                            for item in slices["page:stations"]["files"]))

    async def test_standard_cards_need_no_wrapper(self):
        """标准 ProCard 映射场景无需新增包装组件或公共模块。"""
        with TemporaryDirectory() as workspace:
            slices = await self._generate(_scenario(workspace, "metrics"))
        self.assertEqual(set(slices), {"page:metrics"})
        entry = canonical_page_entry_path("metrics")
        self.assertEqual([item["path"] for item in slices["page:metrics"]["files"]
                          if item["path"].endswith(".tsx")], [entry])

    async def test_incremental_reuse(self):
        """将任务列表接入现有模块，保留范围外页面和消费者契约。"""
        with TemporaryDirectory() as workspace:
            previous = _existing_design(workspace)
            with replace_design_on_commit(workspace, render_design(previous)):
                pass
            context = _scenario(workspace, "tasks")
            completed = compile_design(workspace, previous, page_ids=["schedule"], page_api_keys={"schedule": [], "tasks": []}, api_keys=[])
            context.confirmed_plan = {"task_registry": {
                "page:schedule::page": {"status": "completed"},
                "frontend:shared:task-catalog::implementation": {
                    "status": "completed", "frontend_design": completed["frontend:shared:task-catalog"],
                },
            }}
            entry = Path(workspace, canonical_page_entry_path("schedule"))
            before = entry.read_bytes()
            slices = await self._generate(context)
            self.assertEqual(entry.read_bytes(), before)
        self.assertEqual(set(slices), {"page:tasks", "frontend:shared:task-catalog"})
        module = slices["frontend:shared:task-catalog"]
        self.assertIn("task-catalog", slices["page:tasks"]["dependencies"])
        self.assertEqual(module["technical_decisions"], previous["Shared Module", "task-catalog"]["Contract"])
        self.assertEqual([item["operation"] for item in module["files"]], ["reuse"])
