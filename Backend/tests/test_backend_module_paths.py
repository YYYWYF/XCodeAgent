"""覆盖批次路径核对及只重试错误批次的真实生成入口。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.services.backend_module_paths import BackendModulePaths, PlanningPaths
from app.services.build_scheduler import select_ready_build_batch
from app.services.build_task_planner import compile_build_task_plan_scope
from app.services.build_unit_compiler import apply_unit_compilation
from app.services.unit_generation import generate_unit_candidate_once
from app.services.unit_generation_contracts import AttemptIdentity, UnitAttemptJob, UnitGenerationContext
from app.services.workspace_inspector import _backend_facts, _entrypoints, _list_workspace_files
from tests.test_backend_module_feedback import DTO, ROOT, SERVICE, context_payload, draft, parse
from tests.test_unit_generation import FakeAsyncModel, _settings
from tests.test_unit_generation_contracts import _policy_payload


class BackendModuleDependencyTests(unittest.TestCase):
    """核对模块候选、任务组装和最终文件检查使用同一创建顺序。"""

    def test_shared_files_depend_on_creator_after_assembly(self):
        """三个接口共用新 Service 和 DTO，逆序组装仍只依赖唯一创建者。"""
        tasks = parse(draft())
        creator, detail, complete, controller = [task["id"] for task in tasks]
        context = {"endpoint_designs": [
            {"apiContractId": "todo_api", "endpointId": item["target_id"]}
            for item in tasks[-1]["deliverables"]
        ]}
        skeleton = {"build_units": {tasks[0]["unit_id"]: {"kind": "backend"}}, "unit_graph": {"edges": []}}
        paths = PlanningPaths({}, None)
        self.assertFalse(paths.issues(tasks))
        plan = compile_build_task_plan_scope(skeleton, list(reversed(tasks)), context, validate_task_scope=False)
        registry = plan["task_registry"]
        self.assertFalse(paths.issues(list(registry.values()), assembled=True))
        self.assertTrue(plan["task_graph"]["validation"]["is_valid"])
        self.assertEqual(registry[creator]["dependencies"], [])
        self.assertEqual(select_ready_build_batch(list(registry.values()))["ready_task_ids"], [creator])
        for modifier in (detail, complete):
            self.assertEqual(registry[modifier]["dependencies"], [creator])
            self.assertIn({"from": creator, "to": modifier, "type": "depends_on"}, plan["task_graph"]["edges"])
        self.assertCountEqual(registry[controller]["dependencies"], [creator, detail, complete])

    def test_shared_files_keep_foundation_and_all_distinct_creators(self):
        """两个文件分别由不同任务创建，修改者同时保留原有基础依赖。"""
        first, second, modifier, _ = parse(draft())
        first["change_scope"] = [first["change_scope"][0]]
        second["change_scope"] = [{"path": SERVICE, "operation": "add"}]
        foundation = {
            "id": "base", "unit_id": first["unit_id"],
            "deliverables": [{"kind": "backend.foundation", "target_id": "todo_api.mark_complete"}],
        }
        compiled = apply_unit_compilation({}, [modifier, second, first, foundation], {})
        self.assertCountEqual(compiled[0]["dependencies"], ["base", first["id"], second["id"]])
        self.assertFalse(PlanningPaths({}, None).issues(compiled, assembled=True))

    def test_missing_ambiguous_or_unrelated_creators_still_fail(self):
        """不猜测大小写别名、重复创建、范围外任务或已完成任务的文件归属。"""
        first, second, modifier, _ = parse(draft())
        first["change_scope"] = [{"path": SERVICE, "operation": "add"}]
        modifier["change_scope"] = [{"path": SERVICE, "operation": "modify"}]
        for creators in (
            [], [dict(first, status="completed")], [dict(first, kind="repair")],
            [dict(first, unit_id="backend:module:other")],
            [dict(first, change_scope=[{"path": SERVICE.lower(), "operation": "add"}])],
            [first, dict(second, change_scope=[{"path": SERVICE.lower(), "operation": "add"}])],
            [first, dict(second, change_scope=first["change_scope"])],
        ):
            with self.subTest(creators=[item["id"] for item in creators]):
                compiled = apply_unit_compilation({}, [modifier, *creators], {})
                self.assertEqual(compiled[0]["dependencies"], [])
                self.assertTrue(PlanningPaths({}, None).issues(compiled, assembled=True))


class BackendModulePathTests(unittest.IsolatedAsyncioTestCase):
    """核对现有文件、计划创建文件和不存在的路径。"""

    def setUp(self):
        """使用带空格和中文的临时工作区及真实扫描器。"""
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="任务 测试"))).resolve()
        for path in (ROOT + "/Application.java", SERVICE):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).touch()
        files = _list_workspace_files(self.root)
        self.context = UnitGenerationContext.model_validate({
            **context_payload(), "workspace_context": {
                "backend": _backend_facts(self.root, files), "entrypoints": _entrypoints(files),
            },
        })

    def test_operation_and_package(self):
        """文件存在性、包目录和大小写均精确匹配，允许合法新文件及跨批复用。"""
        index = BackendModulePaths(self.context, self.root)
        for operation, path, valid in [
            ("modify", SERVICE, True), ("add", SERVICE, False), ("modify", DTO, False),
            ("add", DTO, True), ("add", DTO.replace("/example/", "/"), False),
            ("modify", SERVICE.lower(), False), ("add", SERVICE.lower(), False),
        ]:
            with self.subTest(path=path, operation=operation):
                changes = [{"operation": operation, "path": path}]
                self.assertEqual(not index.validate([{"change_scope": changes}], []), valid)

    def test_redirected_directory_and_ambiguous_paths_are_not_repaired_automatically(self):
        """多个候选均只作提示，不权宜地选择第一个或允许链接目录绕过。"""
        alias = self.root / ROOT / "linked"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("当前系统不允许创建目录符号链接")
        index = BackendModulePaths(self.context, self.root)
        change = {"path": ROOT + "/linked/Service.java", "operation": "add"}
        self.assertTrue(index.validate([{"change_scope": [change]}], []))
        missing = {"path": SERVICE.replace("/application/", "/"), "operation": "modify"}
        another = SERVICE.replace("/application/", "/internal/")
        issues = index.validate([{"change_scope": [missing]}], [{"files": [{"path": another, "operation": "add"}]}])
        self.assertEqual(set(issues[0].details["files"][0]["same_name_paths"]), {SERVICE, another})

    def test_unit_paths_follow_real_files_and_dependencies(self):
        """普通任务、平台任务和共享任务都按磁盘检查；只有前置创建才能满足修改。"""
        paths = PlanningPaths(self.context.workspace_context, self.root)
        for unit in ("backend:bootstrap", "backend:auth-resources", "frontend:api-client",
                     "frontend:data:static", "frontend:shared:common", "page:orders"):
            name = SERVICE if unit.startswith("backend:") else "frontend/src/apis/orders.ts"
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            task = {"id": "task", "unit_id": unit, "change_scope": [{"path": name, "operation": "add"}]}
            with self.subTest(unit=unit):
                self.assertEqual(paths.issues([task])[0].retry_unit_ids, (unit,))
                task["change_scope"][0].update(operation="modify")
                self.assertFalse(paths.issues([task]))
                task["change_scope"][0].update(path=name + ".missing")
                self.assertTrue(paths.issues([task]))
                task["change_scope"][0].update(operation="delete")
                self.assertTrue(paths.issues([task]))
        creator = {"id": "first", "unit_id": "backend:module:orders",
                   "change_scope": [{"path": DTO, "operation": "add"}]}
        user = {**creator, "id": "last", "change_scope": [{"path": DTO, "operation": "modify"}]}
        self.assertTrue(paths.issues([creator, user], assembled=True))
        user["dependencies"] = ["middle"]
        middle = {**creator, "id": "middle", "dependencies": ["first"], "change_scope": []}
        self.assertFalse(paths.issues([user, middle, creator], assembled=True))
        self.assertTrue(paths.issues([creator, {**creator, "id": "another"}], assembled=True))
        self.assertTrue(paths.issues([user, middle, {**creator, "status": "completed"}], assembled=True))

    def test_virtual_paths_reject_host_aliases(self):
        """真实文件探测前拒绝 Windows 设备名、驱动器、点段、大小写别名与尾点。"""
        paths = PlanningPaths({}, self.root)
        for name in ("C:/new.ts", "frontend/src/NUL.ts", "frontend/../new.ts", "frontend/src/X.",
                     "frontend\\src\\new.ts", "frontend/src/COM1", SERVICE.upper()):
            with self.subTest(name=name):
                self.assertTrue(paths.check(name, "add"))

    async def test_bad_batch_does_not_pollute_following_batches(self):
        """错误路径只返回给当批修正，已通过的首批保留且可被后续 modify。"""
        source = draft()["tasks"]
        for item in source[:-1]:
            item["files"][1]["operation"] = "modify"
        source[1]["files"][0]["operation"] = "modify"
        invalid = json.loads(json.dumps(source[1]))
        wrong = SERVICE.replace("/example/", "/")
        invalid["files"][1]["path"] = wrong
        models = [FakeAsyncModel(json.dumps({"tasks": [item]})) for item in [source[0], invalid, *source[1:]]]
        prefixes, issues = {}, ()
        with patch("app.services.unit_generation.create_chat_model", side_effect=models):
            for number in (1, 2):
                identity = AttemptIdentity.allocate(planning_run_id=self.context.planning_run_id,
                    unit_id=self.context.unit_id, generation_round=1, attempt_in_round=number)
                job = UnitAttemptJob(identity=identity, context=self.context, policy=_policy_payload())
                result = await generate_unit_candidate_once(job, settings=_settings(), workspace=self.root,
                                                           batch_prefixes=prefixes, local_feedback=issues)
                issues = result.validation_issues
                if number == 1:
                    self.assertFalse(result.tasks)
                    self.assertEqual(issues[0].details["files"][0]["same_name_paths"], (SERVICE,))
                    self.assertTrue(issues[0].retryable)
                    self.assertFalse(models[2].prompts)
        self.assertFalse(issues)
        self.assertEqual(result.generation_metadata["reused_batch_count"], 1)
        self.assertIn(wrong, str(models[2].prompts))
        self.assertNotIn(wrong, str(models[3].prompts))
        self.assertNotIn(wrong, result.raw_response)
