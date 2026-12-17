"""新建应用事务中的文档、HTML 与静态资源落盘回归。"""

from __future__ import annotations

import base64
import asyncio
import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from app.services.application_creation import initialize_application
from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.services.requirement_document_parser import MaterialFileRequest


def _file(name: str, raw: bytes, kind: str = "document") -> MaterialFileRequest:
    """构造前端创建事务实际提交的文件字节。"""
    return MaterialFileRequest(
        kind=kind, name=name, mediaType="application/octet-stream",
        data=base64.b64encode(raw).decode("ascii"),
    )


class ApplicationCreationMaterialTests(unittest.TestCase):
    """所有文件都在隔离目录中合成，不调用模型或外部服务。"""

    def setUp(self) -> None:
        """准备空工作区和最小无数据库配置。"""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.target = self.root / "project"
        self.configuration = {
            "schemaVersion": 6, "configRevision": 1, "appName": "材料创建测试",
            "auth": {"enable": False, "yht": {
                "clientId": "", "privateKey": "", "publicKey": "", "centerPublicKey": "",
                "centerUri": "", "authorizeUri": "", "redirectUri": "", "endUrl": "", "logoutShareJs": "",
            }},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "datasource": {"type": "none"},
        }
        patcher = patch("app.services.application_creation.tempfile.gettempdir", return_value=str(self.root))
        patcher.start()
        self.addCleanup(patcher.stop)

    def create(self, files: list[MaterialFileRequest]):
        """通过生产创建入口保存配置和材料。"""
        return initialize_application(
            str(self.target), application_id="application-materials", application_name="材料创建测试",
            configuration=self.configuration, thread_id="thread-materials", requirement_files=files,
        )

    def test_creation_saves_original_documents_html_and_resources(self) -> None:
        """原始 DOC/Markdown、HTML 条目和 CSS 均按受控路径进入工作区。"""
        markdown = "# 学习规则\n\n完成当前阶段后解锁。\n".encode()
        output = BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("prototype/index.html", "<main>学习内容</main>")
            package.writestr("prototype/site.css", "main{display:block}")
        self.create([_file("规则.md", markdown), _file("原型.zip", output.getvalue(), "html")])
        metadata = self.target / ".devagentstudio"
        manifest = json.loads((metadata / "runtime/requirement-materials.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["thread_id"], "thread-materials")
        self.assertEqual(len(manifest["documents"]), 2)
        by_name = {item["name"]: item for item in manifest["documents"]}
        self.assertEqual((metadata / by_name["规则.md"]["relativePath"]).read_bytes(), markdown)
        self.assertIn("prototype/index.html", by_name)
        css = metadata / f"inputs/materials/{manifest['documents'][1]['relativePath'].split('/')[2]}/prototype/site.css"
        self.assertEqual(css.read_text(encoding="utf-8"), "main{display:block}")
        self.assertTrue(all(len(item["materialId"]) == 64 for item in manifest["documents"]))

    def test_ag_ui_create_accepts_original_requirement_files(self) -> None:
        """initialize_application 的当前 AG-UI 字段能把原文件传入同一创建事务。"""
        request = _file("规则.md", "# 学习规则\n".encode())

        async def collect() -> list[dict]:
            """收集真实生命周期事件，不替换配置或材料解析。"""
            return [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_application_lifecycle_ag_ui_stream(payload={
                    "threadId": "thread-materials", "runId": "create-materials",
                    "forwardedProps": {"applicationLifecycle": {
                        "action": "initialize_application", "workspaceRoot": str(self.target),
                        "application": {"id": "application-materials", "appName": "材料创建测试"},
                        "configuration": self.configuration,
                        "requirementFiles": [request.model_dump(by_alias=True)],
                    }},
                })
            ]

        events = asyncio.run(collect())
        result = events[-1]["result"]["applicationLifecycle"]
        self.assertEqual(result["status"], "completed")
        manifest = json.loads((self.target / ".devagentstudio/runtime/requirement-materials.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["documents"][0]["name"], "规则.md")

    def test_retry_after_commit_failure_materials_use_current_planning_thread(self) -> None:
        """提交失败后重开窗口重试，目录回滚干净且材料归属本次规划线程。"""
        request = _file("规则.md", b"# rules\n")
        with patch.object(Path, "rename", side_effect=OSError("提交失败")), self.assertRaises(OSError):
            self.create([request])
        self.assertFalse(self.target.exists())
        state, _ = initialize_application(
            str(self.target), application_id="new-window", application_name="材料创建测试",
            configuration=self.configuration, thread_id="current-thread", requirement_files=[request],
        )
        self.assertEqual(state.application.id, "new-window")
        manifest = json.loads((self.target / ".devagentstudio/runtime/requirement-materials.json").read_bytes())
        self.assertEqual(manifest["thread_id"], "current-thread")

    def test_empty_material_thread_fails_before_transaction(self) -> None:
        """材料没有明确线程时必须在创建任何事务或远端检查前拒绝。"""
        self.configuration.update(repoUrl="https://repository.invalid/project.git", branchName="v1_0")
        with patch("app.services.application_creation.assert_remote_branch_available") as remote_check, \
             self.assertRaisesRegex(ValueError, "规划线程"):
            initialize_application(
                str(self.target), application_id="empty-thread", application_name="材料创建测试",
                configuration=self.configuration, thread_id="", requirement_files=[_file("规则.md", b"# rules\n")],
            )
        remote_check.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_duplicate_upload_does_not_occupy_target(self) -> None:
        """重复文件在创建前置校验中失败，不留下半个应用或覆盖材料。"""
        request = _file("规则.md", b"# rules\n")
        with self.assertRaisesRegex(ValueError, "重复"):
            self.create([request, request])
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
