"""验证未生成需求文档时补齐表单基线，文档出现后停止追加初始描述。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.graph.nodes.requirements import requirements
from app.protocols.workflow.request import workflow_run_inputs
from tests.test_requirement_clarification import ModelInputCaptured
from tests.test_template_capability_reconcile import _application


class InitialRequirementRequestTests(unittest.TestCase):
    """经过实际 AG-UI 输入适配器，并在真实需求节点的模型调用处检查输入。"""

    def setUp(self):
        """建立只有初始表单的工程，模拟首次生成被停止且没有需求文档。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.workspace = Path(self.directory.name)
        self.root = self.workspace / ".devagentstudio"
        self.root.mkdir()
        application = _application(False, False)
        application.update(appName="蛋糕册", senario="展示蛋糕的图片和价格，静态网站就可以",
                           terminal="PC", layout={"type": "side", "useHeader": True, "useFooter": False})
        (self.root / "application.json").write_text(json.dumps(application, ensure_ascii=False))
        self.original = "请生成蛋糕册，展示蛋糕的图片和价格，静态网站就可以"
        self.latest = "增加按价格从低到高排序的功能"

    def parse(self, request, *, original=True, answers=None):
        """提交当前生产使用的同 Thread AG-UI 新请求，不提供客户端执行快照。"""
        return workflow_run_inputs({
            "threadId": "stopped-thread", "runId": "new-request", "workflowScope": "application_planning",
            "messages": [{"id": "new-message", "role": "user", "content": request}],
            "forwardedProps": {
                "workspaceRoot": str(self.workspace),
                "application": {"id": "cake", "senario": "客户端旧快照不作为基线"},
                "originalRequest": self.original if original else None,
                "workflowDebug": {"enabled": True, "resumeFrom": "requirements"},
                "clarificationAnswers": answers,
            },
        })

    def test_stopped_request_reaches_model_with_form_and_latest_input(self):
        """停止后的补充实际进入模型时仍带蛋糕场景和静态约束，且不写业务文件。"""
        inputs = self.parse(self.latest)
        before = (self.root / "application.json").read_bytes()
        with patch("app.graph.nodes.merged_prd.generate_prd",
                   side_effect=ModelInputCaptured) as model:
            with self.assertRaises(ModelInputCaptured):
                requirements({"workspace": str(self.workspace), "workflow_scope": "application_planning",
                              "request": inputs["request"], "requirement_spec": {}})
        text = model.call_args.args[0]
        for value in ("蛋糕册", "展示蛋糕的图片和价格，静态网站就可以", self.latest,
                      "PC", "side", "启用认证", "涉及权限控制"):
            self.assertIn(value, text)
        self.assertNotIn("客户端旧快照", text)
        self.assertNotIn("privateKey", text)
        self.assertEqual((self.root / "application.json").read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.root / "application.json"])

    def test_new_computer_without_original_request_also_uses_application_file(self):
        """没有本机 checkpoint 或原请求字段时，工程表单仍提供首次需求基线。"""
        text = self.parse(self.latest, original=False)["request"]
        self.assertIn("展示蛋糕的图片和价格，静态网站就可以", text)
        self.assertIn(self.latest, text)

    def assert_document_replaces_form_baseline(self, relative):
        """分别建立独立文档现场，避免正式文件遮住草稿分支的验证。"""
        from app.workspace.prd_documents import persist_prd, prepare_prd
        from tests.test_merged_prd import MARKDOWN
        formal = not relative.startswith("drafts/")
        persist_prd(self.root, prepare_prd(self.root, MARKDOWN, confirmed=formal), promote=formal)
        self.assertEqual(self.parse(self.latest)["request"], self.latest)

    def test_existing_formal_document_does_not_append_form(self):
        """正式需求出现后，新输入不再追加初始表单描述。"""
        self.assert_document_replaces_form_baseline("specs/product.json")

    def test_existing_draft_document_does_not_append_form(self):
        """尚未确认的修订草稿也是文档基线，不重新追加初始表单。"""
        self.assert_document_replaces_form_baseline("drafts/specs/product.json")

    def test_first_full_form_request_is_not_duplicated(self):
        """首次生成已经携带完整表单请求时保持原文，不重复添加相同基线。"""
        self.assertEqual(self.parse(self.original)["request"], self.original)

    def test_clarification_answers_keep_existing_context_envelope(self):
        """澄清回答继续使用原需求与答案合并，不再叠加第二份表单信封。"""
        text = self.parse("澄清回答", answers={"terminal": "仅电脑使用"})["request"]
        self.assertIn(self.original, text)
        self.assertIn("仅电脑使用", text)
        self.assertNotIn("初始应用表单", text)
