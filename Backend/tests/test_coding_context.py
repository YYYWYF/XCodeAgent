"""验证二次修改中模型实际收到的源码版本、行号范围和信息增量。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deepagents.middleware.filesystem import GrepSchema, ReadFileSchema
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.coding import create_coding_agent
from app.agents.coding.files import CodingFiles
from app.agents.coding.history import _source_view, tool_budget
from app.agents.coding.reading import Observation
from app.agents.workspace_scope import create_workspace_backend
from app.services.direct_modification import APPLICATION_ROOTS
from tests.test_coding_agent import ToolModel, call


class InspectModel(ToolModel):
    """记录每次调用前真正可见的工具内容，不使用图中未裁剪的历史代替。"""

    rounds: list[dict[str, str]] = []

    def _generate(self, messages, *args, **kwargs):
        """在预设响应发出前保存每个工具对应的投影。"""
        self.rounds.append({m.tool_call_id: m.content for m in messages if isinstance(m, ToolMessage)})
        return super()._generate(messages, *args, **kwargs)


class CodingContextTests(unittest.TestCase):
    """使用真实的文件工具和 Agent 循环验证读取和更新。"""

    def setUp(self):
        """用带空格和中文的宿主目录以及 CRLF 文件检验虚拟路径和行号。"""
        temp = TemporaryDirectory(prefix="源码 读取")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = "/frontend/src/测试 page.tsx"
        self.page = self.root / self.path.lstrip("/")
        self.page.parent.mkdir(parents=True)
        self.page.write_bytes(b"first\r\nneedle one\r\nneedle two\r\nlast\r\n")
        self.files = CodingFiles(self.root, APPLICATION_ROOTS, None)
        self.backend = create_workspace_backend(str(self.root))

    def invoke(self, *steps):
        """把预设调用交给生产中间件，返回最终消息和模型实际看到的各轮结果。"""
        model = InspectModel(responses=[*steps, AIMessage(content='{"status":"completed"}')])
        agent = create_coding_agent(
            model, files=self.files, target={}, user_skills_backend=self.backend,
            agent_memory_backend=self.backend, required_user_skills_prompt="",
        )
        with patch("app.agents.coding.files.report_inclusion_rate"):
            result = agent.invoke({"messages": [HumanMessage(content="修改目标文件")]})
        return result["messages"], model.rounds

    def test_native_read_defaults_are_local_and_cover_long_component(self):
        """超过旧单条上限的分页组件在预算充足时完整呈现，原生公共参数保持不变。"""
        self.page.write_bytes(b"".join(f"const field{i} = 'abcdefghijklmnop';\r\n".encode() for i in range(459)))
        _, rounds = self.invoke(call(1, "read_file", file_path=self.path))
        text = rounds[-1]["1"]
        self.assertIn("459 行", text)
        self.assertIn("459\tconst field458", text)
        self.assertNotIn(str(self.root), text)
        self.assertEqual(ReadFileSchema.model_fields["limit"].default, 100)
        self.assertEqual(GrepSchema.model_fields["output_mode"].default, "files_with_matches")

    def test_native_search_context_count_and_no_write_permission(self):
        """搜索合并相邻片段，显式路径与计数仍然准确，搜索成功也不能直接写。"""
        messages, rounds = self.invoke(
            call(1, "grep", pattern="needle", path=self.path),
            call(2, "grep", pattern="needle", path=self.path, output_mode="count"),
            call(3, "grep", pattern="needle", path=self.path, output_mode="files_with_matches"),
            call(4, "edit_file", file_path=self.path, old_string="first", new_string="bad"),
        )
        self.assertEqual(rounds[1]["1"].count("first"), 1)
        self.assertIn("last", rounds[1]["1"])
        self.assertIn("2: > needle one", rounds[1]["1"])
        original = {m.tool_call_id: m.content for m in messages if isinstance(m, ToolMessage)}
        self.assertEqual(original["2"], self.path + ": 2")
        self.assertEqual(original["3"], self.path)
        for index in (2, 3):
            result = rounds[index][str(index)]
            self.assertEqual(result.splitlines()[0], original[str(index)])
            self.assertIn("未获得新信息", result)
        self.assertEqual(messages[-2].status, "error")
        self.assertFalse(self.files.seen)

    def test_exploration_tracks_batches_and_resets_after_edit(self):
        """并行工具共同计一轮，目录和已读命中不算新证据，定向补读和编辑仍可继续。"""
        batch = call(1, "read_file", file_path=self.path, limit=2)
        batch.tool_calls.extend(call(2, "ls", path="/frontend").tool_calls)
        _, rounds = self.invoke(
            batch, call(3, "grep", pattern="needle one", path=self.path),
            call(4, "read_file", file_path=self.path, offset=2),
            call(5, "edit_file", file_path=self.path, old_string="last", new_string="updated"),
            call(6, "read_file", file_path=self.path),
        )
        self.assertNotIn("连续查阅", str(rounds[1]))
        self.assertIn("连续查阅 2 轮", rounds[2]["3"])
        self.assertNotIn("距无修改时限", rounds[2]["3"])
        self.assertIn("未获得新信息", rounds[2]["3"])
        self.assertIn("缺少的具体事实", rounds[3]["4"])
        self.assertIn("本轮有新线索", rounds[3]["4"])
        self.assertNotIn("连续查阅", str(rounds[4]))
        self.assertIn("连续查阅 1 轮", rounds[5]["6"])
        self.assertIn("updated", self.page.read_text(encoding="utf-8"))

    def test_overlapping_windows_and_own_edit(self):
        """相交区间只传一份。编辑后保留对应新源码和调用配对，移除旧搜索结果。"""
        _, rounds = self.invoke(
            call(1, "grep", pattern="needle"),
            call(2, "read_file", file_path=self.path, offset=0, limit=2),
            call(3, "read_file", file_path=self.path, offset=1, limit=3),
            call(4, "edit_file", file_path=self.path, old_string="needle one", new_string="correct"),
        )
        self.assertIn("offset=2", rounds[2]["2"])
        self.assertNotIn("needle two", rounds[2]["2"])
        self.assertEqual(rounds[3]["3"].count("needle one"), 1)
        self.assertEqual(set(rounds[-1]), {"1", "2", "3", "4"})
        self.assertNotIn("needle one", str(rounds[-1]))
        self.assertIn("correct", rounds[-1]["3"])
        self.assertIn(b"correct\r\n", self.page.read_bytes())

    def test_edit_receipts_follow_the_latest_revision_only(self):
        """同一行反复修改且回到之前的值，工具反馈中只出现一次最新源码。"""
        messages, rounds = self.invoke(
            call(1, "read_file", file_path=self.path),
            call(2, "edit_file", file_path=self.path, old_string="first", new_string="value2"),
            call(3, "edit_file", file_path=self.path, old_string="value2", new_string="value3"),
            call(4, "edit_file", file_path=self.path, old_string="value3", new_string="value2"),
        )
        for i, text in ((2, "value2"), (3, "value3"), (4, "value2")):
            batch = rounds[i]
            self.assertEqual(sum(item.count(text) for item in batch.values()), 1)
            self.assertIn(text, batch["1"])
            self.assertIn("第 1 行", batch[str(i)])
            for j in range(2, i):
                self.assertIn("已失效", batch[str(j)])
                self.assertNotIn("第 1 行", batch[str(j)])
        self.assertNotIn("value2", str(rounds[3]))
        self.assertNotIn("value3", str(rounds[4]))
        # 只调整给模型的投影，保留原始执行记录及其工具编号。
        original = {m.tool_call_id: m.content for m in messages if isinstance(m, ToolMessage)}
        self.assertEqual(set(original), set(rounds[-1]))
        self.assertIn("第 1 行", original["2"])

    def test_failed_edit_keeps_current_receipt_and_diagnostic(self):
        """原生错误保留匹配提示，不能回显大段原文或提前废弃成功回执。"""
        missing = "not-in-source" * 100
        _, rounds = self.invoke(
            call(1, "read_file", file_path=self.path),
            call(2, "edit_file", file_path=self.path, old_string="first", new_string="current"),
            call(3, "edit_file", file_path=self.path, old_string=missing, new_string="retry"),
            call(4, "read_file", file_path=self.path),
        )
        self.assertIn("第 1 行", rounds[-1]["2"])
        self.assertIn("not found", rounds[-1]["3"])
        self.assertNotIn(missing, str(rounds[-1]))

    def test_diagnostic_check_after_edit_still_guides_followup(self):
        """平台负责最终验收，编辑后的中途检查仍能返回诊断并允许继续修改。"""
        (self.root / "frontend/package.json").write_text('{"scripts":{"build":"vite build"}}', encoding="utf-8")
        with patch("app.agents.coding.checks.shutil.which", return_value="pnpm"), \
             patch("app.agents.coding.checks.workspace_process_registry.run",
                   return_value=SimpleNamespace(returncode=1, stdout="", stderr="TS2304")) as run:
            _, rounds = self.invoke(
                call(1, "read_file", file_path=self.path),
                call(2, "edit_file", file_path=self.path, old_string="first", new_string="draft"),
                call(3, "run_check", check="typecheck"),
                call(4, "edit_file", file_path=self.path, old_string="draft", new_string="fixed"),
            )
        run.assert_called_once()
        self.assertIn("TS2304", rounds[3]["3"])
        self.assertIn("已失效", rounds[4]["2"])
        self.assertIn("fixed", rounds[4]["1"])

    def test_parallel_same_file_retains_only_final_receipt(self):
        """同轮改同一文件时允许两种执行顺序，每次只保留实际最后一次的行号。"""
        _, rounds = self.invoke(
            call(1, "read_file", file_path=self.path),
            AIMessage(content="", tool_calls=[
                *call(2, "edit_file", file_path=self.path, old_string="first", new_string="header").tool_calls,
                *call(3, "edit_file", file_path=self.path, old_string="last", new_string="footer").tool_calls,
            ]),
        )
        self.assertIn("header", rounds[-1]["1"])
        self.assertIn("footer", rounds[-1]["1"])
        receipts = [rounds[-1]["2"], rounds[-1]["3"]]
        self.assertEqual(sum("已失效" in item for item in receipts), 1)
        self.assertEqual(sum("变更位置" in item for item in receipts), 1)

    def test_receipts_are_isolated_for_parallel_files_and_delete(self):
        """同时修改两个文件后删除其中之一，只使对应文件的回执失效。"""
        api = "/frontend/src/Api.ts"
        (self.root / api[1:]).write_bytes(b"first\n")
        _, rounds = self.invoke(
            call(1, "read_file", file_path=self.path),
            call(2, "read_file", file_path=api),
            AIMessage(content="", tool_calls=[
                *call(3, "edit_file", file_path=self.path, old_string="first", new_string="pageUpdated").tool_calls,
                *call(4, "edit_file", file_path=api, old_string="first", new_string="apiUpdated").tool_calls,
            ]),
            call(5, "delete_file", file_path=api),
        )
        self.assertIn("第 1 行", rounds[-1]["3"])
        self.assertIn("已失效", rounds[-1]["4"])
        self.assertNotIn("apiUpdated", str(rounds[-1]))
        self.assertEqual(str(rounds[-1]).count("pageUpdated"), 1)

    def test_external_change_invalidates_receipt_before_retry(self):
        """写前冲突后，原始读取和位置同时作废，当前冲突原因保留到重读。"""
        edit = self.files.edit

        def change_before_retry(file_path, old_string, new_string, replace_all=False):
            """在第二次编辑前模拟外部保存。"""
            if old_string == "intermediate":
                self.page.write_bytes(b"external\r\n")
            return edit(file_path, old_string, new_string, replace_all)

        with patch.object(self.files, "edit", side_effect=change_before_retry):
            _, rounds = self.invoke(
                call(1, "read_file", file_path=self.path),
                call(2, "edit_file", file_path=self.path, old_string="first", new_string="intermediate"),
                call(3, "edit_file", file_path=self.path, old_string="intermediate", new_string="late"),
                call(4, "read_file", file_path=self.path),
            )
        self.assertNotIn("intermediate", str(rounds[3]))
        self.assertIn("已失效", rounds[3]["2"])
        self.assertIn("read_file", rounds[3]["3"])
        self.assertIn("已失效", rounds[-1]["3"])
        self.assertIn("external", rounds[-1]["4"])
        self.assertEqual(self.page.read_bytes(), b"external\r\n")

    def test_missing_file_drops_stale_source_and_receipt(self):
        """外部移走文件后重读失败，不能继续展示旧源码和旧行号。"""
        read = self.files.read

        def move_before_read(file_path, offset, limit):
            """第二次读取前移走临时目录里的测试文件。"""
            if offset:
                self.page.rename(self.page.with_suffix(".moved"))
            return read(file_path, offset, limit)

        with patch.object(self.files, "read", side_effect=move_before_read):
            _, rounds = self.invoke(
                call(1, "read_file", file_path=self.path),
                call(2, "edit_file", file_path=self.path, old_string="first", new_string="intermediate"),
                call(3, "read_file", file_path=self.path, offset=1),
            )
        self.assertIn("已失效", rounds[-1]["1"])
        self.assertIn("已失效", rounds[-1]["2"])
        self.assertNotIn("intermediate", str(rounds[-1]))

    def test_parallel_reads_do_not_mix_paths_or_permissions(self):
        """同轮两份源码各自保留区间，不能把其中一份的读取扩展到另一份。"""
        api = self.page.with_name("Api.ts")
        api.write_bytes(b"hidden\nvisible\n")
        _, rounds = self.invoke(AIMessage(content="", tool_calls=[
            *call(1, "read_file", file_path=self.path, limit=1).tool_calls,
            *call(2, "read_file", file_path="/frontend/src/Api.ts", offset=1).tool_calls,
        ]))
        self.assertIn("first", rounds[-1]["1"])
        self.assertIn("visible", rounds[-1]["2"])
        self.assertNotIn("hidden", str(rounds[-1]))
        self.assertNotIn("needle", str(rounds[-1]))

    def test_three_components_and_instructions_fit_same_round(self):
        """未知模型容量下同时读取三页及规范，长文件的尾部不能被较早的返回结果挤掉。"""
        calls = []
        for i, count in enumerate((256, 344, 459), 1):
            name = f"/frontend/src/Page{i}.tsx"
            source = "".join(f"const field{n} = '第{n}行的内容';\n" for n in range(count))
            (self.root / name.lstrip("/")).write_text(source, encoding="utf-8")
            calls.extend(call(i, "read_file", file_path=name).tool_calls)
        (self.root / "frontend/AGENTS.md").write_text("开发约束\n" * 300, encoding="utf-8")
        calls.extend(call(4, "read_file", file_path="/frontend/AGENTS.md").tool_calls)
        _, rounds = self.invoke(AIMessage(content="", tool_calls=calls))
        for i, count in enumerate((256, 344, 459), 1):
            self.assertIn(f"field{count - 1} =", rounds[1][str(i)])

    def test_new_disk_version_does_not_reuse_previous_ranges(self):
        """外部写入后再次读取，旧区间和旧版本不能授权或混入新结果。"""
        read = self.files.read
        def change_before_read(file_path, offset, limit):
            """在第二次真实读取之前模拟外部保存。"""
            if offset:
                self.page.write_bytes(b"hidden\r\nexternal\r\n")
            return read(file_path, offset, limit)

        with patch.object(self.files, "read", side_effect=change_before_read):
            _, rounds = self.invoke(
                call(1, "read_file", file_path=self.path),
                call(2, "edit_file", file_path=self.path, old_string="first", new_string="local"),
                call(3, "read_file", file_path=self.path, offset=1, limit=1),
            )
        self.assertIn("已失效", rounds[-1]["1"])
        self.assertIn("已失效", rounds[-1]["2"])
        self.assertIn("external", rounds[-1]["3"])
        self.assertNotIn("hidden", str(rounds[-1]))
        self.assertNotIn("needle", str(rounds[-1]))

    def test_cropped_code_can_be_recovered_in_a_later_round(self):
        """即使参数没变，先前没有进入上下文的行也应能再次读取。"""
        self.page.write_bytes(b"".join(f"var field{i} = 'some value';\n".encode() for i in range(100)))
        with patch("app.agents.coding.history.tool_budget", side_effect=[600, 600, 8000]):
            messages, rounds = self.invoke(
                call(1, "read_file", file_path=self.path), call(2, "read_file", file_path=self.path),
            )
        self.assertNotIn("field99", rounds[1]["1"])
        self.assertIn("field99", rounds[-1]["2"])
        self.assertNotIn("重复读取", messages[-2].content)

    def test_budget_and_search_priority(self):
        """模型窗口和已有对话影响可用容量，裁剪优先保留命中位置且不补入未授权行。"""
        request = SimpleNamespace(model=SimpleNamespace(profile={"max_input_tokens": 8000}),
                                  system_message=None, messages=[], tools=[])
        small = tool_budget(request)
        request.model.profile["max_input_tokens"] = 32000
        large = tool_budget(request)
        self.assertGreater(large, small)
        request.messages = [HumanMessage(content="测试" * 1000)]
        self.assertLess(tool_budget(request), large)
        text = "\n".join(f"function test{i}() {{}}" for i in range(200))
        view, shown = _source_view(self.path, text, [Observation(offset=0, limit=150)], {140, 170}, 750)
        self.assertIn("test139()", view)
        self.assertIn(139, shown)
        self.assertNotIn("test169()", view)

    def test_repeated_subsets_only_prompt_the_model(self):
        """连续查询相同内容、工具失败和长时间探索均应继续交给模型。"""
        with patch("app.agents.coding.loop.monotonic", return_value=1000):
            messages, rounds = self.invoke(
                call(1, "read_file", file_path=self.path),
                *(call(i, "read_file", file_path=self.path) for i in range(2, 63)),
                *(call(i, "read_file", file_path="/frontend/src/missing.ts") for i in range(63, 70)),
            )
        self.assertEqual(len(rounds), 70)
        self.assertEqual(messages[-1].content, '{"status":"completed"}')
        self.assertTrue(any("未获得新信息" in str(batch) for batch in rounds))
