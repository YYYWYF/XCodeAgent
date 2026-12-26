"""开发阶段接口删除的回归，覆盖确认、精确清理与残留阻断。"""

import json
import tempfile
import unittest
from pathlib import Path

from app.workspace.technical_plan_documents import read_technical
from tests.deletion_workspace import apply_files, write_product, write_technical

from app.services.endpoint_deletion import (
    _camel,
    _endpoint_function_name,
    deleted_endpoint_targets,
    preview_endpoint_deletion,
)

_TECHNICAL_PLAN = {
    "confirmation_status": "confirmed",
    "artifact_type": "technical-plan",
    "entities": [],
    "pages": [{"pageId": "card_return"}, {"pageId": "home"}],
    "api_contracts": [
        {
            "id": "greeting_contract",
            "name": "问候",
            "endpoints": [
                {"id": "greeting_contract.getGreeting", "method": "GET", "path": "/api/greetings",
                 "summary": "返回问候语"},
            ],
        },
        {
            "id": "access_card_contract",
            "name": "门禁卡",
            "endpoints": [
                {"id": "access_card_contract.listAccessCards", "method": "GET",
                 "path": "/api/access-cards", "summary": "查询门禁卡列表"},
                {"id": "access_card_contract.applyCancellation", "method": "PATCH",
                 "path": "/api/access-cards/cancellation", "summary": "发起离职注销"},
            ],
        },
    ],
}

_CONTROLLER = """package com.example.backend.modules.greeting.adapter.web;

@RestController
@RequestMapping("/api/greetings")
public class GreetingController {
}
"""


class EndpointDeletionTests(unittest.TestCase):
    """以真实目录结构验证预演与删除，不触碰其它接口的产物。"""

    def setUp(self) -> None:
        """准备前后端接口产物、技术规划与变更快照。"""

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "frontend/src/apis").mkdir(parents=True)
        (self.root / "frontend/src/pages/CardReturn").mkdir(parents=True)
        (self.root / ".devagentstudio/plans").mkdir(parents=True)
        (self.root / "frontend/src/apis/greetingContractApi.ts").write_text(
            "export function getGreeting() { return service.get('/api/greetings') }\n",
            encoding="utf-8",
        )
        (self.root / "frontend/src/apis/accessCardContractApi.ts").write_text(
            "export function listAccessCards() { return service.get('/api/access-cards') }\n"
            "export function applyCancellation() { return service.patch('/api/access-cards/cancellation') }\n",
            encoding="utf-8",
        )
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text(
            "import { getGreeting } from '@/apis/greetingContractApi'\n", encoding="utf-8",
        )
        module = self.root / "backend/src/main/java/com/example/backend/modules/greeting"
        (module / "adapter/web").mkdir(parents=True)
        (module / "adapter/web/GreetingController.java").write_text(_CONTROLLER, encoding="utf-8")
        write_technical(self.root, _TECHNICAL_PLAN)

    def _snapshot(self, endpoints: dict[str, dict[str, str]]) -> None:
        """写入本轮接口变更快照。"""

        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({"pages": {}, "endpoints": endpoints}), encoding="utf-8",
        )

    def test_contract_id_maps_to_api_file_name(self) -> None:
        """契约 id 转驼峰与前端产物文件名一致。"""

        self.assertEqual(_camel("access_card_contract"), "accessCardContract")
        self.assertEqual(_camel("greeting_contract"), "greetingContract")

    def test_endpoint_function_name_converts_snake_case_to_camel_case(self) -> None:
        """snake_case Endpoint ID 必须能定位生成代码里的 lowerCamelCase 函数。"""

        self.assertEqual(
            _endpoint_function_name("greeting_message_contract.get_good_evening"),
            "getGoodEvening",
        )

    def test_only_deleted_endpoints_are_listed(self) -> None:
        """待删除接口只包含快照里显式删除的项。"""

        self._snapshot({"access_card_contract": {
            "access_card_contract.listAccessCards": "deleted",
            "access_card_contract.applyCancellation": "unchanged",
        }})
        targets = deleted_endpoint_targets(self.root)
        self.assertEqual(list(targets), ["access_card_contract::access_card_contract.listAccessCards"])

    def test_removed_group_uses_only_declared_iteration_target(self) -> None:
        """整组已退出当前技术规划时，用迭代交接原稿核实路由，不恢复其它目标。"""
        from app.services.technical_plan_carryover import write_technical_plan_carryover
        path = self.root / ".devagentstudio/plans/technical-plan.json"
        write_technical_plan_carryover(self.root, source_branch="v1", plan=read_technical(path).plan,
                                       markdown=path.with_suffix(".md").read_text(encoding="utf-8"))
        write_technical(self.root, {**_TECHNICAL_PLAN, "api_contracts": []})
        self._snapshot({"greeting_contract": {"greeting_contract.getGreeting": "deleted"}})
        preview = preview_endpoint_deletion(self.root, "greeting_contract", "greeting_contract.getGreeting")
        self.assertTrue(preview.contract_removed)
        self.assertTrue(preview.backend_module.endswith("/greeting"))
        self.assertEqual(list(deleted_endpoint_targets(self.root)), ["greeting_contract::greeting_contract.getGreeting"])

    def test_preview_is_read_only_while_contract_has_survivors(self) -> None:
        """契约内仍有存活接口时预演不动文件，且报告仍在引用它的地方。"""

        self._snapshot({"access_card_contract": {
            "access_card_contract.listAccessCards": "deleted",
            "access_card_contract.applyCancellation": "unchanged",
        }})
        preview = preview_endpoint_deletion(
            self.root, "access_card_contract", "access_card_contract.listAccessCards"
        )
        self.assertFalse(preview.contract_removed)
        self.assertEqual(preview.files, ["frontend/src/apis/accessCardContractApi.ts"])
        self.assertTrue(preview.removable)
        # 预演只读：即使列出了可精确部分删除的文件，也不能在执行前修改它。
        self.assertTrue((self.root / "frontend/src/apis/accessCardContractApi.ts").is_file())

    def test_fully_deleted_contract_removes_client_and_module(self) -> None:
        """契约内全部接口都删除后，前端客户端与后端模块整组清理。"""

        self._snapshot({"greeting_contract": {"greeting_contract.getGreeting": "deleted"}})
        preview = preview_endpoint_deletion(
            self.root, "greeting_contract", "greeting_contract.getGreeting"
        )
        self.assertTrue(preview.contract_removed)
        self.assertIn("frontend/src/apis/greetingContractApi.ts", preview.files)
        self.assertEqual(
            preview.backend_module, "backend/src/main/java/com/example/backend/modules/greeting"
        )
        # 预演只读。
        self.assertTrue((self.root / "frontend/src/apis/greetingContractApi.ts").is_file())

        with self.assertRaisesRegex(ValueError, "引用"):
            apply_files(self.root, "greeting_contract.getGreeting", "greeting_contract")
        self.assertTrue((self.root / "frontend/src/apis/greetingContractApi.ts").is_file())
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text("export default () => null", encoding="utf-8")
        result = apply_files(self.root, "greeting_contract.getGreeting", "greeting_contract")
        self.assertTrue(result["contractRemoved"])
        self.assertFalse((self.root / "frontend/src/apis/greetingContractApi.ts").exists())
        self.assertFalse(
            (self.root / "backend/src/main/java/com/example/backend/modules/greeting").exists()
        )
        # 其它契约的产物必须完好。
        self.assertTrue((self.root / "frontend/src/apis/accessCardContractApi.ts").is_file())

    def test_partial_deletion_removes_target_java_methods_only(self) -> None:
        """Controller 与 Service 只移除目标方法，保留同模块其它接口。"""

        plan_path = self.root / ".devagentstudio/plans/technical-plan.json"
        plan = read_technical(plan_path).plan
        plan["api_contracts"][0]["endpoints"].append({
            "id": "greeting_contract.getOtherGreeting",
            "method": "GET",
            "path": "/api/greetings/other",
            "summary": "其它存活接口",
        })
        write_technical(self.root, plan)
        self._snapshot({
            "greeting_contract": {
                "greeting_contract.getGreeting": "deleted",
                "greeting_contract.getOtherGreeting": "unchanged",
            }
        })
        (self.root / "frontend/src/apis/greetingContractApi.ts").write_text(
            "export function getGreeting() { return service.get('/api/greetings') }\nexport function getOtherGreeting() {}\n",
            encoding="utf-8",
        )
        controller = self.root / "backend/src/main/java/com/example/backend/modules/greeting/adapter/web/GreetingController.java"
        controller.write_text(
            "package com.example.backend.modules.greeting.adapter.web;\n"
            "public class GreetingController {\n"
            "  private GreetingApplicationService greetingApplicationService;\n"
            "  /** 目标接口。 */\n"
            "  @GetMapping(\"/api/greetings\")\n"
            "  public String getGreeting() { return greetingApplicationService.getGreeting(); }\n"
            "  /** 保留接口。 */\n"
            "  @GetMapping(\"/api/greetings/other\")\n"
            "  public String getOtherGreeting() { return greetingApplicationService.getOtherGreeting(); }\n"
            "}\n",
            encoding="utf-8",
        )
        service = self.root / "backend/src/main/java/com/example/backend/modules/greeting/application/service/GreetingApplicationService.java"
        service.parent.mkdir(parents=True, exist_ok=True)
        service.write_text(
            "package com.example.backend.modules.greeting.application.service;\n"
            "public class GreetingApplicationService {\n"
            "  /** 目标方法。 */\n"
            "  public String getGreeting() { return \"hello\"; }\n"
            "  /** 保留方法。 */\n"
            "  public String getOtherGreeting() { return \"other\"; }\n"
            "}\n",
            encoding="utf-8",
        )

        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text(
            "import { getOtherGreeting } from '@/apis/greetingContractApi'\n",
            encoding="utf-8",
        )
        result = apply_files(self.root, "greeting_contract.getGreeting", "greeting_contract")

        self.assertIn("frontend/src/apis/greetingContractApi.ts", result["files"])
        for path in (controller, service):
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("getGreeting()", content)
            self.assertIn("getOtherGreeting()", content)
        remaining = preview_endpoint_deletion(
            self.root, "greeting_contract", "greeting_contract.getGreeting"
        )
        self.assertEqual(remaining.referenced_by, [])

    def test_partial_deletion_preserves_other_mapper_and_shared_types(self) -> None:
        """精确清理同一路由的 Java、XML 与独占类型，保留同名旁支、共享类型及 CRLF。"""
        contract, endpoint = "access_card_contract", "access_card_contract.applyCancellation"
        self._snapshot({contract: {endpoint: "deleted"}})
        module = self.root / "backend/src/main/java/com/example/cards"
        xml = self.root / "backend/src/main/resources/mappers"
        (module / "adapter/web").mkdir(parents=True)
        (module / "dto").mkdir()
        xml.mkdir(parents=True)
        controller = module / "adapter/web/CardController.java"
        controller.write_bytes((
            "import com.example.cards.dto.ApplyCancellationRequest;\r\n"
            "import com.example.cards.dto.Shared;\r\n"
            "import org.springframework.web.bind.annotation.PatchMapping;\r\n"
            "class CardController {\r\n  private CardMapper mapper;\r\n"
            "  @PatchMapping(\"/api/access-cards/cancellation\")\r\n"
            "  public Shared applyCancellation(ApplyCancellationRequest request) { return mapper.applyCancellation(); }\r\n"
            "  @GetMapping(\"/api/access-cards\") public Shared listAccessCards() { return null; }\r\n}\r\n"
        ).encode())
        for symbol in ("ApplyCancellationRequest", "Shared"):
            (module / "dto" / f"{symbol}.java").write_text(f"class {symbol} {{}}", encoding="utf-8")
        for name in ("CardMapper", "OtherMapper"):
            (module / f"{name}.java").write_text(
                f"interface {name} {{ Shared applyCancellation(); Shared list(); }}", encoding="utf-8")
            (xml / f"{name}.xml").write_text(
                f'<mapper namespace="com.example.cards.{name}"><update id="applyCancellation">UPDATE cards</update>'
                '<select id="list">SELECT 1</select></mapper>', encoding="utf-8")
        client = self.root / "frontend/src/apis/accessCardContractApi.ts"
        client.write_bytes(b"export const applyCancellation = () => service.patch('/api/access-cards/cancellation')\r\n"
                           b"export function listAccessCards() {}\r\n")
        other = module.parent / "RelatedService.java"
        other.write_text("import com.example.cards.CardMapper; class RelatedService { CardMapper mapper; "
                         "void run() { mapper.applyCancellation(); } }", encoding="utf-8")
        shared = preview_endpoint_deletion(self.root, contract, endpoint)
        self.assertIn(other.relative_to(self.root).as_posix(), shared.referenced_by)
        self.assertNotIn(controller.relative_to(self.root).as_posix(), shared.files)
        other.write_text("class RelatedService {}", encoding="utf-8")
        apply_files(self.root, endpoint, contract)
        self.assertEqual(client.read_bytes(), b"export function listAccessCards() {}\r\n")
        self.assertNotIn(b"PatchMapping", controller.read_bytes())
        self.assertNotIn(b"ApplyCancellationRequest", controller.read_bytes())
        self.assertIn(b"Shared listAccessCards", controller.read_bytes())
        self.assertNotIn(b"\n", controller.read_bytes().replace(b"\r\n", b""))
        self.assertFalse((module / "dto/ApplyCancellationRequest.java").exists())
        self.assertTrue((module / "dto/Shared.java").exists())
        for path in (module / "CardMapper.java", xml / "CardMapper.xml"):
            self.assertNotIn(b"applyCancellation", path.read_bytes())
            self.assertIn(b"list", path.read_bytes())
        for path in (module / "OtherMapper.java", xml / "OtherMapper.xml"):
            self.assertIn(b"applyCancellation", path.read_bytes())
        again = preview_endpoint_deletion(self.root, contract, endpoint)
        self.assertFalse(again.removable)
        self.assertEqual(again.referenced_by, [])

    def test_cleanup_follows_calls_and_keeps_shared_methods(self) -> None:
        """方法异名时沿实际调用清理接口、实现及 SQL，保留另一个路由共用的查询。"""
        contract, endpoint = "access_card_contract", "access_card_contract.applyCancellation"
        self._snapshot({contract: {endpoint: "deleted"}})
        module = self.root / "backend/src/main/java/com/example/cards"
        (module / "adapter/web").mkdir(parents=True)
        sources = {
            "adapter/web/CardController": 'class CardController { CardService service; '
                '@PatchMapping("/api/access-cards/cancellation") void cancel() { service.revoke(); } '
                '@GetMapping("/api/access-cards") void list() { service.lookup(); } }',
            "CardService": "class CardService { CardRepository repo; void revoke() { lookup(); repo.save(); } "
                           "void lookup() { repo.find(); } }",
            "CardRepository": "interface CardRepository { void save(); void find(); }",
            "CardRepositoryImpl": "class CardRepositoryImpl implements CardRepository { CardMapper store; "
                                  "public void save() { store.invalidate(); } public void find() { store.read(); } }",
            "CardMapper": "interface CardMapper { void invalidate(); void read(); }",
        }
        for key, text in sources.items():
            (module / f"{key}.java").write_text(text, encoding="utf-8")
        xml = self.root / "backend/src/main/resources/mappers/CardMapper.xml"
        xml.parent.mkdir(parents=True)
        xml.write_text('<mapper namespace="com.example.cards.CardMapper"><update id="invalidate">UPDATE cards</update>'
                       '<select id="read">SELECT 1</select></mapper>', encoding="utf-8")
        client = self.root / "frontend/src/apis/accessCardContractApi.ts"
        client.write_bytes(b"export function revokeCard() { return service.patch('/api/access-cards/cancellation') }\n"
                           b"export const shared = 1\n")
        caller = self.root / "frontend/src/pages/CardReturn/index.tsx"
        caller.write_bytes(b"import { revokeCard } from '@/apis/accessCardContractApi'")
        with self.assertRaisesRegex(ValueError, "引用"):
            apply_files(self.root, endpoint, contract)
        self.assertIn(b"revokeCard", client.read_bytes())
        self.assertIn(b"invalidate", xml.read_bytes())
        caller.write_bytes(b"export default () => null")
        apply_files(self.root, endpoint, contract)
        self.assertEqual(client.read_bytes(), b"export const shared = 1\n")
        code = " ".join(p.read_text(encoding="utf-8") for p in module.rglob("*.java"))
        for removed in ("cancel", "revoke", "save", "invalidate"):
            self.assertNotIn(removed, code)
        for kept in ("list", "lookup", "find", "read"):
            self.assertIn(kept, code)
        self.assertIn(b"SELECT", xml.read_bytes())
        self.assertNotIn(b"UPDATE", xml.read_bytes())

    def test_whole_contract_preserves_unrelated_files_and_rejects_unclear_clients(self) -> None:
        """整个契约退出时也要保护旁支文件，不能仅按同名函数删代码。"""
        contract, endpoint = "greeting_contract", "greeting_contract.getGreeting"
        self._snapshot({contract: {endpoint: "deleted"}})
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_bytes(b"export default () => null")
        module = self.root / "backend/src/main/java/com/example/backend/modules/greeting"
        extra = module / "Utility.java"
        extra.write_bytes(b"class Utility {}")
        client = self.root / "frontend/src/apis/greetingContractApi.ts"
        original = client.read_bytes()
        client.write_bytes(b"export function getGreeting() { return unrelated() }")
        with self.assertRaisesRegex(ValueError, "同名函数"):
            apply_files(self.root, endpoint, contract)
        self.assertIn(b"unrelated", client.read_bytes())
        client.write_bytes(original + b"export const shared = 1")
        apply_files(self.root, endpoint, contract)
        self.assertEqual(extra.read_bytes(), b"class Utility {}")
        self.assertEqual(client.read_bytes(), b"export const shared = 1")

    def test_repeat_delete_is_idempotent(self) -> None:
        """已清理过的接口再次预演时不可删，避免空操作被当成成功。"""

        self._snapshot({"greeting_contract": {"greeting_contract.getGreeting": "deleted"}})
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text("export default () => null", encoding="utf-8")
        apply_files(self.root, "greeting_contract.getGreeting", "greeting_contract")
        preview = preview_endpoint_deletion(
            self.root, "greeting_contract", "greeting_contract.getGreeting"
        )
        self.assertFalse(preview.removable)


class DeleteEndpointNodeTests(unittest.TestCase):
    """已删除接口应转入删除节点，而不是常规开发门禁。"""

    def setUp(self) -> None:
        """准备最小工作区与生命周期快照。"""

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "frontend/src/apis").mkdir(parents=True)
        (self.root / ".devagentstudio/plans").mkdir(parents=True)
        (self.root / "frontend/src/apis/greetingContractApi.ts").write_text(
            "export function getGreeting() { return service.get('/api/greetings') }\n", encoding="utf-8")
        write_product(self.root, {"home": "欢迎页"})
        write_technical(self.root, {**_TECHNICAL_PLAN, "api_contracts": [_TECHNICAL_PLAN["api_contracts"][0]]})
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({
                "pages": {"home": "unchanged"},
                "endpoints": {"greeting_contract": {"greeting_contract.getGreeting": "deleted"}},
            }),
            encoding="utf-8",
        )
        from app.domain.application_lifecycle import ApplicationLifecycleStage, ApplicationLifecycleStatus
        from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle

        lifecycle = create_application_lifecycle(application_id="test", application_name="测试")
        write_application_lifecycle(self.root, lifecycle)

    def _state(self, endpoint_id: str) -> dict:
        """构造一次接口开发请求的最小状态。"""

        from app.services.development_deletion import deletion_preview
        return {
            "workspace": str(self.root),
            "deletion_digest": deletion_preview(self.root, endpoint_id, "greeting_contract")["digest"],
            "active_run_id": "delete-run", "active_thread_id": "delete-thread",
            "selected_api_contract_id": "greeting_contract",
            "selected_endpoint_id": endpoint_id,
            "build_execution_scope": {
                "type": "endpoint", "targetId": endpoint_id, "apiContractId": "greeting_contract",
            },
        }

    def test_route_sends_deleted_endpoint_to_delete_node(self) -> None:
        """已删除接口走删除节点。"""

        from app.graph.workflow import route_workflow_start

        self.assertEqual(
            route_workflow_start(self._state("greeting_contract.getGreeting")),
            "delete_development_endpoint",
        )

    def test_endpoint_confirmation_is_bound_to_target_and_content(self) -> None:
        """旧确认、普通开发和跨分组提交均不能触发接口删除。"""
        from app.graph.nodes.development_readiness import delete_development_endpoint
        from app.services.page_development_request import page_development_inputs
        state = self._state("greeting_contract.getGreeting")
        target = {"endpointId": state["selected_endpoint_id"], "apiContractId": "greeting_contract"}
        with self.assertRaisesRegex(ValueError, "删除范围"):
            page_development_inputs(str(self.root), {**target, "action": "generate"})
        with self.assertRaisesRegex(ValueError, "执行范围"):
            delete_development_endpoint({**state, "selected_api_contract_id": "other"})
        client = self.root / "frontend/src/apis/greetingContractApi.ts"
        client.write_text("export function getGreeting() { return service.get('/api/greetings') }", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "删除范围已变化"):
            delete_development_endpoint(state)
        self.assertTrue(client.exists())

    def test_delete_node_reports_cleanup(self) -> None:
        """删除节点清理产物，并在门禁未通过时结束本轮开发。"""

        from app.graph.nodes.development_readiness import delete_development_endpoint

        update = delete_development_endpoint(self._state("greeting_contract.getGreeting"))

        self.assertEqual(update["status"], "completed")
        self.assertTrue(update["build_summary"]["status"] == "completed")
        self.assertFalse((self.root / "frontend/src/apis/greetingContractApi.ts").exists())


    def test_partial_deletion_removes_only_target_typescript_function(self) -> None:
        """共享 API 文件只删除目标函数，保留其它接口并判定清理完成。"""

        plan_path = self.root / ".devagentstudio/plans/technical-plan.json"
        plan = read_technical(plan_path).plan
        plan["api_contracts"][0]["endpoints"].append({
            "id": "greeting_contract.getOtherGreeting",
            "method": "GET",
            "path": "/api/greetings/other",
            "summary": "其它存活接口",
        })
        write_technical(self.root, plan)
        api_path = self.root / "frontend/src/apis/greetingContractApi.ts"
        api_path.write_text(
            "export function getGreeting() { return service.get('/api/greetings') }\nexport function getOtherGreeting() {}\n",
            encoding="utf-8",
        )
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({
                "pages": {"home": "unchanged"},
                "endpoints": {
                    "greeting_contract": {
                        "greeting_contract.getGreeting": "deleted",
                        "greeting_contract.getOtherGreeting": "unchanged",
                    }
                },
            }),
            encoding="utf-8",
        )
        from app.graph.nodes.development_readiness import delete_development_endpoint

        update = delete_development_endpoint(self._state("greeting_contract.getGreeting"))

        self.assertTrue(update["deleted_endpoint_result"]["completed"])
        self.assertIn("frontend/src/apis/greetingContractApi.ts", update["deleted_endpoint_result"]["files"])
        remaining = api_path.read_text(encoding="utf-8")
        self.assertNotIn("function getGreeting", remaining)
        self.assertIn("function getOtherGreeting", remaining)
        self.assertEqual(update["deleted_endpoint_result"]["referencedBy"], [])

    def test_incomplete_deletion_returns_continue_development_selection(self) -> None:
        """残留引用阻断删除时结束本轮并展示继续开发，而不是卡在通用确认页。"""

        plan_path = self.root / ".devagentstudio/plans/technical-plan.json"
        plan = read_technical(plan_path).plan
        plan["api_contracts"][0]["endpoints"].append({
            "id": "greeting_contract.getOtherGreeting",
            "method": "GET",
            "path": "/api/greetings/other",
            "summary": "其它存活接口",
        })
        write_technical(self.root, plan)
        (self.root / "frontend/src/apis/greetingContractApi.ts").write_text(
            "export function getGreeting() { return service.get('/api/greetings') }\nexport function getOtherGreeting() {}\n",
            encoding="utf-8",
        )
        (self.root / ".devagentstudio/development-change-snapshot.json").write_text(
            json.dumps({
                "pages": {"home": "unchanged"},
                "endpoints": {
                    "greeting_contract": {
                        "greeting_contract.getGreeting": "deleted",
                        "greeting_contract.getOtherGreeting": "unchanged",
                    }
                },
            }),
            encoding="utf-8",
        )
        from app.graph.nodes.development_readiness import delete_development_endpoint

        # 页面仍在调用接口时，共享 API 文件必须保持原样。
        (self.root / "frontend/src/pages/CardReturn").mkdir(parents=True, exist_ok=True)
        (self.root / "frontend/src/pages/CardReturn/index.tsx").write_text(
            "import { getGreeting } from '@/apis/greetingContractApi'\n",
            encoding="utf-8",
        )
        update = delete_development_endpoint(self._state("greeting_contract.getGreeting"))

        self.assertEqual(update["status"], "completed")
        self.assertEqual(update["integration_next_action"], "end")
        self.assertEqual(update["clarification"]["mode"], "development_target_selection")
        self.assertNotEqual(update["clarification"]["mode"], "test_phase_confirmation")
        self.assertFalse(update["deleted_endpoint_result"]["completed"])
        self.assertIn(b"getGreeting()", (self.root / "frontend/src/apis/greetingContractApi.ts").read_bytes())
        self.assertTrue(update["deleted_endpoint_result"]["referencedBy"])
        blockers = update["clarification"]["testEntryGate"]["blockers"]
        self.assertTrue(any(
            target.get("endpointId") == "greeting_contract.getGreeting"
            for target in blockers
        ))


if __name__ == "__main__":
    unittest.main()
