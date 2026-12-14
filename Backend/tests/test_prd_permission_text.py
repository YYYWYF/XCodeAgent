"""从新需求文档到内置权限初始化的文本约束回归。"""

import json
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase

from app.graph.nodes.merged_prd import review_document
from app.services.application_config import read_application_config
from app.services.authorization_manifest import compile_authorization_manifest, compile_authorization_resources
from app.services.builtin_authorization_seed import compile_builtin_authorization_seed
from app.workspace.prd_documents import PRD, persist_prd, prepare_prd, read_prd
from tests.authorization_seed_fixture import KEY
from tests.test_merged_prd import MARKDOWN, TABLE, setup_workspace


RESTRICTED = MARKDOWN.replace("无", TABLE + "\n| 页面访问 | `list_page` | `member` |")


class PrdPermissionTextTests(TestCase):
    """使用独立工作区，验证权限预览、联合确认和正式清单的文字一致。"""

    def setUp(self):
        """为每个用例创建开启权限的新应用。"""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = setup_workspace(folder.name, authorized=True)
        path = self.root / "application.json"
        config = json.loads(path.read_bytes())
        config["authorization"]["initialAdministratorSubjects"] = ["00000001/测试管理员"]
        path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.config = read_application_config(self.root.parent)

    def confirm(self, text):
        """确认真实保存的草稿，并返回节点给出的结果。"""
        fields = persist_prd(self.root, prepare_prd(self.root, text))
        return review_document({**fields, "workspace": str(self.root.parent),
                                "application_planning_interaction": {"action": "confirm"}})

    def test_permission_projection_preserves_prd_and_grants(self):
        """完整保留原文及业务视图，仅在权限清单中清理换行、首尾空格、超长文本。"""
        title = "账" * 33
        role = "成员" * 20
        action = "保存" * 18
        text = (RESTRICTED.replace("账单列表", title)
                .replace("页面目标：查看当月账单。", "展示本月账单。\n按金额排序。")
                .replace("成员：管理账单", role + "： " + "管" * 129)
                .replace("组合操作 `save`", "组合操作 `save` " + action)
                .replace("保存，失败保留输入", "存" * 129)
                .replace("\n", "\r\n"))
        draft = prepare_prd(self.root, text)
        original = deepcopy(draft)
        preview = compile_authorization_resources(draft.spec, draft.plan, application_config=self.config)
        self.assertEqual(draft, original)
        self.assertTrue(self.confirm(text)["requirements_confirmed"])
        self.assertEqual((self.root / PRD).read_bytes(), text.encode("utf-8"))
        saved = read_prd(self.root)
        self.assertEqual(saved.spec["user_roles"][0]["name"], role)
        self.assertIn("管" * 129, saved.spec["user_roles"][0]["description"])
        self.assertEqual(saved.plan["pages"][0]["name"], title)
        self.assertEqual(saved.plan["pages"][1]["actions"][0]["name"], action)
        pages = [{"pageId": "form_page", "references": {"action_implementations": [
            {"actionId": "save", "stepBindings": [{"endpointId": "bill.add"}]},
        ]}}]
        manifest = compile_authorization_manifest(saved.spec, saved.plan, [], pages, application_config=self.config)
        for key in ("resources", "defaultRoleAuthorization"):
            self.assertEqual(manifest[key], preview[key])
        resources = {item["resourceKey"]: item for item in manifest["resources"]}
        self.assertEqual(resources["list_page"]["name"], "账" * 31 + "…")
        self.assertEqual(resources["list_page"]["description"], "展示本月账单。 按金额排序。")
        self.assertEqual(resources["form_page_save"]["name"], action[:31] + "…")
        self.assertEqual(resources["form_page_save"]["description"], "存" * 127 + "…")
        self.assertEqual(manifest["bindings"]["endpoints"], [
            {"endpointId": "bill.add", "operationResourceKeys": ["form_page_save"]}])
        self.assertEqual(manifest["defaultRoleAuthorization"], {
            "roles": [{"roleSeedKey": "member", "name": role[:31] + "…", "description": "管" * 127 + "…"}],
            "roleResourceGrants": [{"roleSeedKey": "member", "resourceKeys": ["form_page_save", "list_page"]}],
        })
        self.compile_seed(manifest)

    def compile_seed(self, manifest):
        """只替代数据库注册结果，实际运行初始化数据编译及指纹校验。"""
        config = {**self.config, "datasource": {"type": "database", "db": {"useBuiltin": True}},
                  "managedDatabase": {"status": "REGISTERED", "datasourceKey": KEY, "datasourceId": 2}}
        plan = {"artifact_type": "technical-plan", "confirmation_status": "confirmed",
                "authorization_manifest": manifest}
        self.assertTrue(compile_builtin_authorization_seed(config, plan, datasource_key=KEY)["request"])

    def test_utf16_boundaries_and_role_spacing(self):
        """恰好达到上限时不缩短，超限时不切开补充平面字符。"""
        for extra in ("", "甲"):
            with self.subTest(extra=extra):
                title = "页" * 30 + "📖"
                goal = "说" * 126 + "📖"
                text = (RESTRICTED.replace("账单列表", title + extra)
                        .replace("页面目标：查看当月账单。", goal + extra)
                        .replace("成员：管理账单", "成员： 管理\t账单"))
                bundle = prepare_prd(self.root, text)
                manifest = compile_authorization_resources(bundle.spec, bundle.plan, application_config=self.config)
                page = next(item for item in manifest["resources"] if item["type"] == "page")
                self.assertEqual(page["name"], "页" * 30 + "…" if extra else title)
                self.assertEqual(page["description"], "说" * 126 + "…" if extra else goal)
                self.assertEqual(manifest["defaultRoleAuthorization"]["roles"][0]["description"], "管理 账单")
                self.compile_seed(manifest)

    def test_conflicting_names_and_invalid_role_ids_stay_in_review(self):
        """无法安全推断的名称冲突和非法 ID 留给用户处理，草稿不被覆盖。"""
        prefix = "共同前缀" * 9
        pages = RESTRICTED.replace("# 业务流程", "| 页面访问 | `form_page` | `member` |\n# 业务流程")
        for text, expected in (
            (pages.replace("账单列表", prefix + "甲").replace("账单表单", prefix + "乙"), "list_page.*form_page"),
            (RESTRICTED.replace("账单列表", prefix + "甲").replace("组合操作 `save`", "组合操作 `save` " + prefix + "乙"),
             "list_page.*form_page/save"),
            (RESTRICTED.replace("成员：管理账单", prefix + "甲：管理\n- `other` " + prefix + "乙：查看"),
             "member.*other"),
            (RESTRICTED.replace("member", "m" * 65), "角色.*64"),
            (RESTRICTED.replace("member", "system_admin"), "system_admin.*系统角色"),
        ):
            with self.subTest(expected=expected):
                result = self.confirm(text)
                self.assertFalse(result["requirements_confirmed"])
                self.assertRegex(result["clarification"]["message"], expected)
                self.assertFalse((self.root / PRD).exists())
                self.assertEqual(read_prd(self.root / "drafts").text, text)
        self.assertTrue(self.confirm(RESTRICTED)["requirements_confirmed"])

    def test_authorization_off_preserves_business_roles(self):
        """未启用授权时，角色文本不受权限初始化限制。"""
        setup_workspace(self.root.parent, authorized=False)
        text = MARKDOWN.replace("成员：管理账单", "成员： " + "职" * 150)
        self.assertTrue(self.confirm(text)["requirements_confirmed"])
        self.assertIn("职" * 150, read_prd(self.root).spec["user_roles"][0]["description"])
