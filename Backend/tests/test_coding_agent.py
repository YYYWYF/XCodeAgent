"""二次修改使用真实 Agent 循环、工具和文件，模型按预设步骤返回。"""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import ToolException

from app.agents.coding import create_coding_agent
from app.agents.coding.checks import verification_tool
from app.agents.coding.context import coding_prompt
from app.agents.coding.files import CodingFiles
from app.agents.tool_activity_stream import invoke_agent_with_tool_activity
from app.agents.workspace_scope import create_workspace_backend
from app.services.unit_task_manifest import backend_module_unit_id
from app.services.direct_modification import APPLICATION_ROOTS, coding_write_roots


class ToolModel(FakeMessagesListChatModel):
    """按工具序列驱动实际 Agent，不访问模型服务。"""

    def bind_tools(self, tools, **kwargs):
        """记录生产 Agent 传入的工具。"""
        self.names.update(tool.name for tool in tools)
        return self

    names: set[str] = set()


def call(index: int, name: str, **args) -> AIMessage:
    """构建一条带唯一编号的工具选择。"""
    return AIMessage(content="", tool_calls=[{"name": name, "id": str(index), "args": args}])


class CodingAgentTests(unittest.TestCase):
    """验证单个执行器的工作区能力及停止条件。"""

    def setUp(self):
        """构造带非 ASCII 名称、跨目录和 CRLF 的应用。"""
        temp = tempfile.TemporaryDirectory(prefix="应用 测试")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.page = self.root / "frontend/src/Page.tsx"
        self.api = self.root / "backend/src/Api.java"
        for path in (self.page, self.api):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"first\r\nsecond\r\n")
        self.files = CodingFiles(self.root, APPLICATION_ROOTS, None)
        self.backend = create_workspace_backend(str(self.root))
        stats = patch("app.agents.coding.files.report_inclusion_rate")
        stats.start()
        self.addCleanup(stats.stop)

    def agent(self, model):
        """装配实际技能、记忆和工具中间件。"""
        return create_coding_agent(
            model, files=self.files, target={}, user_skills_backend=self.backend,
            agent_memory_backend=self.backend, required_user_skills_prompt="",
        )

    def test_cross_directory_edits_and_tool_recovery(self):
        """同一轮按需搜索、修改两端，失败后能修正，无技术层交接。"""
        page = "/frontend/src/Page.tsx"
        api = "/backend/src/Api.java"
        model = ToolModel(responses=[
            call(1, "grep", pattern="first"),
            AIMessage(content="", tool_calls=[
                *call(2, "read_file", file_path=page).tool_calls,
                *call(3, "read_file", file_path=api).tool_calls,
            ]),
            call(4, "edit_file", file_path=page, old_string="missing", new_string="new"),
            AIMessage(content="", tool_calls=[
                *call(5, "edit_file", file_path=page, old_string="first\nsecond", new_string="changed\nnext").tool_calls,
                *call(6, "edit_file", file_path=api, old_string="first", new_string="updated").tool_calls,
            ]),
            AIMessage(content='{"status":"completed","summary":"已修改"}'),
        ])
        activity = []
        result = invoke_agent_with_tool_activity(
            self.agent(model), {"messages": [{"role": "user", "content": "联动修复"}]},
            workspace=str(self.root), on_tool_activity=activity.append,
        )
        self.assertEqual(json.loads(result)["status"], "completed")
        self.assertEqual(self.page.read_bytes(), b"changed\r\nnext\r\n")
        self.assertEqual(self.api.read_bytes(), b"updated\r\nsecond\r\n")
        self.assertIn("run_check", model.names)
        self.assertIn("code_graph_context", model.names)
        self.assertNotIn("execute", model.names)
        self.assertNotIn("apply_patch", model.names)
        self.assertTrue({"ls", "glob", "grep", "read_file", "write_file", "edit_file"} <= model.names)
        self.assertTrue(any(item["tool"] == "edit_file" and item["status"] == "failed" for item in activity))
        self.assertTrue(any(item["tool"] == "edit_file" and item["status"] == "completed" for item in activity))

    def test_native_read_edit_and_replace_all(self):
        """通过真实中间件检查原生行号、重名诊断、显式全量替换和 CRLF 保留。"""
        path = "/frontend/src/Page.tsx"
        self.page.write_bytes(b"  first\r\n  first\r\n")
        model = ToolModel(responses=[
            call(1, "read_file", file_path=path),
            call(2, "edit_file", file_path=path, old_string="first", new_string="bad"),
            call(3, "edit_file", file_path=path, old_string="first", new_string="next", replace_all=True),
            call(4, "edit_file", file_path=path, old_string="next\n  next", new_string="one\n  two"),
            AIMessage(content='{"status":"completed"}'),
        ])
        result = self.agent(model).invoke({"messages": [{"role": "user", "content": "修改两处"}]})
        messages = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)]
        self.assertIn("1\t  first", messages[0].content)
        self.assertEqual(messages[1].status, "error")
        self.assertIn("appears 2 times", messages[1].content)
        self.assertNotIn("first", messages[1].content)
        self.assertIn("replace_all", messages[1].content)
        self.assertIn("replaced 2", messages[2].content)
        self.assertIn("第 1 行、第 2 行", messages[2].content)
        self.assertNotIn("next", messages[2].content)
        self.assertEqual(self.page.read_bytes(), b"  one\r\n  two\r\n")

    def test_native_search_creation_and_repair_permissions(self):
        """原生搜索不泄漏受保护文件，新建、编辑和删除都遵循精确返修范围。"""
        self.files.repair = frozenset({"frontend/src/New.tsx"})
        (self.root / "frontend/.env.local").write_bytes(b"first")
        path = "/frontend/src/New.tsx"
        model = ToolModel(responses=[
            call(1, "ls", path="/frontend"),
            call(2, "glob", path="/frontend", pattern="**/*.tsx"),
            call(3, "grep", pattern="first", path="/frontend/src/Page.tsx", output_mode="content"),
            call(4, "write_file", file_path=path, content="initial"),
            call(5, "write_file", file_path=path, content="overwrite"),
            call(6, "read_file", file_path="/backend/src/Api.java"),
            call(7, "edit_file", file_path="/backend/src/Api.java", old_string="first", new_string="bad"),
            call(8, "delete_file", file_path="/backend/src/Api.java"),
            call(9, "write_file", file_path="/frontend/src/Other.tsx", content="bad"),
            AIMessage(content='{"status":"failed"}'),
        ])
        result = self.agent(model).invoke({"messages": [{"role": "user", "content": "修改文件"}]})
        messages = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)]
        self.assertNotIn(".env", messages[0].content)
        self.assertIn("/frontend/src/Page.tsx", messages[1].content)
        self.assertIn("first", messages[2].content)
        self.assertEqual([msg.status for msg in messages],
                         ["success"] * 4 + ["error", "success"] + ["error"] * 3)
        self.assertEqual(self.api.read_bytes(), b"first\r\nsecond\r\n")
        self.assertEqual(self.page.with_name("New.tsx").read_bytes(), b"initial")
        self.assertFalse(self.page.with_name("Other.tsx").exists())
        self.assertEqual(self.files.written, {"frontend/src/New.tsx"})

    def test_no_progress_stops_repeated_reads(self):
        """重复读取同一段代码必须有明确终态且零修改。"""
        model = ToolModel(responses=[call(i, "read_file", file_path="/frontend/src/Page.tsx") for i in range(12)])
        result = self.agent(model).invoke({"messages": [{"role": "user", "content": "修复页面"}]})
        tools = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)]
        self.assertLess(len(tools), 12)
        self.assertEqual(json.loads(result["messages"][-1].content)["status"], "failed")
        self.assertTrue(any("重复" in msg.content for msg in tools))
        self.assertFalse(self.files.written)

    def test_repair_scope_and_user_limits(self):
        """用户限制和精确返修范围同时生效，未限制时可以跨目录。"""
        for request in ("只改前端", "不要修改后端", "only edit frontend"):
            self.assertEqual(coding_write_roots(request, frontend_only=False), {"frontend"})
        self.assertEqual(coding_write_roots("更改页面样式", frontend_only=False), APPLICATION_ROOTS)
        scope = CodingFiles(self.root, frozenset({"frontend"}), ["frontend/src/Page.tsx", "backend/src/Api.java"])
        self.assertEqual(scope.resolve("frontend/src/Page.tsx", write=True), self.page)
        for path in ["frontend/src/other.tsx", "backend/src/Api.java"]:
            with self.assertRaises(ToolException):
                scope.resolve(path, write=True)

    def test_protected_paths_and_search(self):
        """敏感文件、链接、依赖和越界路径不能通过搜索或读写访问。"""
        (self.root / "frontend/.env.local").write_text("first", encoding="utf-8")
        (self.root / "frontend/node_modules").mkdir()
        (self.root / "frontend/node_modules/a.ts").write_text("first", encoding="utf-8")
        for path in ("frontend/.env.local", "../frontend/src/a", "backend/.git/config",
                     "frontend/package-lock.json", "frontend/node_modules/a.ts", "backend/db/migrations/a.sql",
                     "C:/outside", "//host/app/x", "frontend/src/Page.tsx:secret", "frontend/../backend/a", "frontend/NUL.txt",
                     "frontend/.devagentstudio/file", "frontend\\src\\Page.tsx"):
            with self.subTest(path=path), self.assertRaises(ToolException):
                self.files.resolve(path)
        self.assertEqual(len(self.files.grep("first").matches), 2)
        self.assertEqual(self.files.glob("**/*.tsx").matches, [{"path": "/frontend/src/Page.tsx", "is_dir": False}])
        link = self.root / "frontend/src/link.ts"
        try:
            link.symlink_to(self.api)
        except OSError:
            self.skipTest("本机无创建链接权限")
        with self.assertRaises(ToolException):
            self.files.resolve("frontend/src/link.ts", write=True)

    def test_edit_requires_read_and_fresh_content(self):
        """未读、匹配失败和先前版本已过期都不能改写文件。"""
        path = "frontend/src/Page.tsx"
        with self.assertRaises(ToolException):
            self.files.edit(path, "first", "next")
        self.files.read(path)
        self.assertIn("String not found", self.files.edit(path, "missing", "next").error)
        self.assertEqual(self.page.read_bytes(), b"first\r\nsecond\r\n")
        self.page.write_bytes(b"first changed")
        with self.assertRaises(ToolException):
            self.files.edit(path, "first", "next")
        self.assertEqual(self.page.read_bytes(), b"first changed")

    def test_file_tool_paths(self):
        """元素与工程说明可直接交给原生工具，不能改动原始状态或把额外前缀当成授权。"""
        (self.root / "frontend/AGENTS.md").write_text("说明", encoding="utf-8")
        element = {"workspacePath": "frontend/src/Page.tsx"}
        files = CodingFiles(self.root, frozenset({"frontend"}), None)
        data = json.loads(coding_prompt({"element_context": element}, files))
        self.assertEqual(data["可写目录"], ["/frontend"])
        self.assertEqual(data["工程说明"], ["/frontend/AGENTS.md"])
        self.assertEqual(data["优先查看"], [data["选中元素"]["workspacePath"]])
        self.assertEqual(files.resolve(data["优先查看"][0]), self.page)
        self.assertEqual(element["workspacePath"], "frontend/src/Page.tsx")
        self.assertFalse(files.seen)
        with self.assertRaisesRegex(ToolException, "去掉 /workspace"):
            files.resolve("/workspace/frontend/src/Page.tsx", write=True)

    def test_targeted_prompt(self):
        """页面绑定的记录只引导本页，修复直接附上前次真实失败信息。"""
        record = {"progress": {"build_results": []}}
        tasks = [{"id": "A", "unit_id": "page:A", "target_files": ["frontend/src/Page.tsx"]},
                 {"id": "B", "unit_id": "page:B", "target_files": ["backend/src/Api.java"]}]
        plan = {"unit_graph": {"nodes": ["page:A", "page:B"]}, "task_registry": {t["id"]: t for t in tasks}}
        with patch("app.agents.coding.context.page_build_record", return_value=(record, plan)) as lookup:
            text = coding_prompt({"request": "修复页面", "change_target": {"type": "page", "pageId": "A"},
                                  "workspace_snapshot_summary": {"files": ["unrelated"] * 100}},
                                 self.files)
            lookup.assert_called_once_with(self.root, "A", None)
        self.assertEqual(json.loads(text)["优先查看"], ["/frontend/src/Page.tsx"])
        self.assertNotIn("unrelated", text)
        self.assertEqual(text.count("修复页面"), 1)
        previous = {"summary": "上次修改", "changedFiles": ["frontend/src/Page.tsx"]}
        repair = coding_prompt({"request": "修复页面", "direct_stage_results": {"coding": previous},
                                "revision_requests": [{"failed_check": {"evidence": "TS2304"}}]},
                               CodingFiles(self.root, APPLICATION_ROOTS, ["frontend/src/Page.tsx"]))
        self.assertEqual(json.loads(repair)["本轮仅可返修"], ["/frontend/src/Page.tsx"])
        self.assertEqual(json.loads(repair)["之前的修改"][0]["实际改动"], ["/frontend/src/Page.tsx"])
        self.assertIn("TS2304", repair)
        self.assertIn("上次修改", repair)

    def test_endpoint_prompt_uses_contract_and_endpoint(self):
        """同一接口模块内只提供当前端点对应的实现文件。"""
        unit = backend_module_unit_id("module")
        self.api.with_name("Other.java").write_bytes(b"class Other {}")
        tasks = {
            name: {"id": name, "unit_id": unit, "deliverables": [{"target_id": name}],
                   "target_files": [f"backend/src/{name}.java"]}
            for name in ["Api", "Other"]
        }
        plan = {"unit_graph": {"nodes": [unit]}, "task_registry": tasks}
        with patch("app.agents.coding.context.page_build_record", return_value=({}, plan)) as lookup:
            text = coding_prompt({"change_target": {"type": "endpoint", "apiContractId": "module", "endpointId": "Api"}},
                                 self.files)
            lookup.assert_called_once_with(self.root, "Api", "module")
        self.assertEqual(json.loads(text)["优先查看"], ["/backend/src/Api.java"])

    def test_verification_is_fixed_and_rejects_shell(self):
        """验证命令只使用枚举和参数数组，保留真实退出码与超时。"""
        (self.root / "frontend/package.json").write_text('{"scripts":{"build":"vite build"}}', encoding="utf-8")
        check = verification_tool(self.files)
        with patch("app.agents.coding.checks.shutil.which", return_value="pnpm"), \
             patch("app.agents.coding.checks.workspace_process_registry.run",
                   return_value=subprocess.CompletedProcess([], 1, "", "TS2304")) as run:
            with self.assertRaises(ValueError):
                check.invoke({"check": "build && arbitrary"})
            with self.assertRaisesRegex(ToolException, "退出码 1"):
                check.invoke({"check": "build"})
            self.assertEqual(run.call_args.args[0], ["pnpm", "run", "build"])
            self.assertFalse(run.call_args.kwargs["shell"])
            self.assertEqual(run.call_args.kwargs["timeout"], 120)
