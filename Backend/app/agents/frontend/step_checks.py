"""前端步骤检查只消费当前已授权的任务文件与 API 依赖。"""

import os

from app.agents.guarded_files import file_revision, file_views_match
from app.services.frontend_step_acceptance import evaluate_frontend_page

MAX_PAGE_REPAIRS = 3
_IMPLEMENTATION_ERRORS = {
    "implementation_defect", "implementation_failure", "acceptance_failed", "acceptance_verification_failed",
    "business_acceptance_failed", "compile_error", "type_error", "runtime_error", "test_failure", "lint_failure", "no_file_changes",
}


class FrontendStepChecks:
    """保存最近的检查证据与读取版本，供 Step 4 核对。"""

    def __init__(self, scope):
        """绑定当前运行的动态只读范围。"""
        self.scope = scope
        self.versions: dict[str, tuple | None] = {}
        self.results: list[dict] = []
        self.repair_round = 0
        self.repair_findings: list[dict] = []

    def reopen(self, report: dict, failures: list[dict]) -> dict | None:
        """第四步只记录缺陷，下一轮模型调用在原第三步权限内修复。"""
        scope = self.scope
        if (self.repair_round >= MAX_PAGE_REPAIRS or report.get("change_request")
                or not any(item["operation"] in {"add", "modify", "write"}
                           for item in scope.current["change_scope"])):
            return None
        issues = list(failures)
        if report.get("status") == "failed" and report.get("failure_category") in _IMPLEMENTATION_ERRORS:
            issues.append({"rule_id": "FE-PAGE-REVIEW", "status": "failed",
                           "message": report["failure_reason"][:2000]})
        if not issues:
            return None
        self.repair_round += 1
        self.repair_findings = issues[:10]
        # 撤回第三步完成记录，防止交接时把已经被驳回的实现当成完成证据。
        del scope.evidence[scope.current["id"]][2:]
        scope.step = 3
        scope.record("frontend_step_transition", step_transition="repair_frontend_step",
                     previous_step=4, from_step=4, to_step=3, source="platform",
                     reason=issues[0]["rule_id"], evidence_ids=[])
        return {"step": "step_3", "repair_round": self.repair_round, "max_rounds": MAX_PAGE_REPAIRS,
                "acceptance_failures": self.repair_findings, "writable_files": sorted(scope.writable()),
                "next_action": "请在原授权内定向修复上述问题，再推进到第四步复验。确需额外文件时说明原因和精确路径。"}

    def _version(self, path: str) -> tuple | None:
        """先验证当前读权限，再取得文件版本。"""
        try:
            _, physical = self.scope.authorize("read_file", path)
            return file_revision(physical.stat())
        except (OSError, ValueError):
            return None

    def _read(self, path: str) -> bytes:
        """读取用于验收的有界文件，并拒绝检查期间出现的版本漂移。"""
        _, physical = self.scope.authorize("read_file", path)
        path_info = physical.stat()
        self.versions[path] = file_revision(path_info)
        fd = os.open(physical, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            fd_info = os.fstat(stream.fileno())
            if not file_views_match(path_info, fd_info):
                raise ValueError("打开文件时身份或内容元数据不一致")
            data = stream.read(512_001)
            # 同类查询分别校验，保留句柄 ctime 对读取期间真实修改的检测。
            if file_revision(os.fstat(stream.fileno())) != file_revision(fd_info):
                raise ValueError("读取期间文件版本已变化")
        if self._version(path) != self.versions[path]:
            raise ValueError("检查期间文件版本已变化")
        return data

    def run(self, *, structure_only: bool = False) -> list[dict]:
        """使用任务包中的页面入口、目标及直接依赖检查当前磁盘内容。"""
        task = self.scope.current
        contract = task["implementation_contract"]
        steps = f"step_{self.scope.step}"
        entry = contract["page_entry"]
        if not structure_only:
            self.versions.clear()
        sources: dict[str, bytes] = {}

        def read(path: str) -> bytes:
            """同一次检查复用原始快照，避免入口的结构与请求规则读取不同版本。"""
            if path not in sources:
                sources[path] = self._read(path)
            return sources[path]

        dependencies = contract["api_dependencies"]
        direct = {(item["api_contract_id"], item["endpoint_id"])
                  for module in dependencies for item in module["endpoints"]}
        common = {
            "task_id": task["id"], "step_id": steps, "entry": entry,
            "targets": [item["path"] for item in task["change_scope"]
                        if item["operation"] != "delete" and item["path"].endswith((".ts", ".tsx"))],
            "queries": [{"api_contract_id": api["id"], "endpoint_id": endpoint["id"],
                         "path": endpoint["path"]}
                        for api in contract.get("api_contracts", []) for endpoint in api["endpoints"]
                        if endpoint.get("method") == "GET" and endpoint.get("path")
                        and (not contract.get("frontend_design") or (api["id"], endpoint["id"]) in direct)],
            "dependencies": dependencies, "read": read,
        }
        findings = evaluate_frontend_page(**common, structure_only=True)
        if not structure_only:
            findings.extend(evaluate_frontend_page(**common))
            self.results = findings
        for item in findings:
            self.scope.record("frontend_acceptance_rule_result", **{
                key: value for key, value in item.items() if key not in {"task_id", "step_id"}
            })
        return findings

    def final(self) -> list[dict]:
        """当 Step 3 后文件发生变化时，使用最新只读快照重新检查。"""
        if not self.results or any(self._version(path) != version
                                   for path, version in self.versions.items()):
            return self.run()
        return self.results

    def design_findings(self) -> list[dict]:
        """在最终只读步骤以真实源码核对设计文件、导出及引用。"""
        from app.services.frontend_design_verification import verify_frontend_design

        task = self.scope.current
        design = task["implementation_contract"].get("frontend_design")
        if not design:
            return []

        def read(path):
            """复用执行权限和文件版本校验，避免扩大验收读取范围。"""
            data = self._read("/" + path)
            if len(data) > 512_000:
                raise ValueError(f"设计文件超过验收大小上限：{path}。")
            return data.decode("utf-8")

        api_paths = tuple(item["path"].removeprefix("/")
                          for item in task["implementation_contract"]["api_dependencies"])
        return [{"rule_id": "FE-DESIGN-CONSISTENCY", "status": "failed", "message": error}
                for error in verify_frontend_design(design, read, api_paths)]

    def clear(self) -> None:
        """释放上一个任务的全部检查证据。"""
        self.versions.clear()
        self.results.clear()
        self.repair_round = 0
        self.repair_findings = []
