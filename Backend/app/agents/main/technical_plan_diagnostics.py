"""首版技术规划失败后独立检查可读章节。局部结果只用于诊断和保护，不能提交为规划。"""

from app.agents.main.technical_plan_catalog_parts_validation import validate_entity_fields
from app.agents.main.technical_plan_catalog_repair import business_slots
from app.agents.main.technical_plan_generation_validation import validate_contract
from app.agents.main.technical_plan_line_errors import PlanLineError, RowIssue, ScopedIssue, unique_rows
from app.agents.main.technical_plan_markdown_fields import flag, optional_id, unwrap_markdown
from app.services.technical_planning_output import validation_detail
from app.workspace.technical_plan_source import entity_field, read_contract
from app.workspace.technical_plan_tables import Tables, section_ranges


def generation_diagnostic(error: ValueError) -> str:
    """保留章节和对象身份，避免把校验器的原始输入带进公开诊断。"""
    issue = error.issue if isinstance(error, ScopedIssue) else error
    if isinstance(issue, RowIssue):
        identity = "、".join(f"{key}={value}" for key, value in issue.identity.items() if value)
        return f"{error}（{issue.title} {identity}）"
    if isinstance(error, ScopedIssue):
        return f"「{error.section}」校验失败：{validation_detail(issue)}"
    return validation_detail(issue)


class RepairInspection:
    """按目录、分组和页面隔离错误，不用损坏的上游目录断言下游引用不存在。"""

    def __init__(self, source: str, product: dict, *, invalid_lists: set[str] | None = None):
        """从首个可寻址章节检查正文，保留原始行号和产品确认过的动作身份。"""
        self.errors: list[str] = []
        self.invalid_lists = invalid_lists or set()
        self.placeholders: set[str] = set()
        self.pages: list[dict] = []
        self.slots = business_slots(product)
        self.endpoints: dict[str, str] = {}
        self.complete_endpoints = False
        try:
            source, offset = unwrap_markdown(source)
            bounds = section_ranges(source)
            if not bounds:
                return
            start = next(iter(bounds.values()))[0]
            # 即使总标题或开头损坏，也可以独立检查其后的表格。正式校验仍会拒绝损坏的开头。
            body = "\n" * (offset + source[:start].count("\n")) + source[start:]
            self.doc = Tables(body, prefix="# 技术规划\n\n")
        except ValueError as exc:
            self.errors.append(str(exc))
            return
        self.titles = set(self.doc.pending)
        entities = self._entities()
        self._contracts(entities)
        for page in product.get("pages", []):
            if page.get("_change_status") != "deleted":
                self._page(page["pageId"])

    def _rows(self, title: str, columns: str, key: str = "", **kwargs) -> list[dict] | None:
        """表头损坏时跳过整表，单行列数错误时继续读取其他完整行。"""
        errors: list[PlanLineError] = []
        try:
            rows = self.doc.rows(title, columns, row_errors=errors, **kwargs)
        except ValueError as exc:
            self.errors.append(f"「{title}」{exc}")
            return None
        self.errors.extend(f"「{title}」{exc}" for exc in errors)
        if key:
            try:
                unique_rows(rows, key)
            except ValueError as exc:
                self.errors.append(f"「{title}」{exc}")
        return rows

    def _directory(self, title: str, columns: str, **kwargs) -> list[dict] | None:
        """只按唯一的非空标识寻址，避免把占位行误导成需要新增的业务对象。"""
        rows = self._rows(title, columns, "标识", required=True, **kwargs)
        if rows is None:
            return None
        result = {}
        for row in rows:
            key = row["标识"]
            if key in {"无", "—"}:
                child = "实体字段" if title == "实体" else "接口"
                self.placeholders.add(f"缺少「{child} {key}」表格。")
                self.errors.append(f"第 {row.number} 行「{title}」标识为占位符「{key}」。"
                                   "没有条目时整节只写无，有业务内容时请填写真实标识，不要为占位符创建明细。")
            elif key:
                result.setdefault(key, row)
        return list(result.values())

    def _entities(self) -> list[dict] | None:
        """保留可读实体身份，字段表之间以及各个字段的校验互不阻塞。"""
        count = len(self.errors)
        rows = self._directory("实体", "标识 名称 说明", optional={"模块"})
        if rows is None:
            return None
        complete = len(self.errors) == count
        entities = []
        for row in rows:
            identity = {"id": row["标识"], "name": row["名称"], "description": row["说明"]}
            entities.append({"id": identity["id"]})
            title = "实体字段 " + identity["id"]
            fields = self._rows(title, "字段 名称 类型 必填 说明", "字段", optional={"枚举值"},
                                required=True, entity_name=identity["name"])
            if fields is None:
                continue
            parsed = []
            for item in fields:
                try:
                    parsed.append(entity_field(item))
                except ValueError as exc:
                    self.errors.append(f"「{title}」字段={item['字段']} {exc}")
            try:
                validate_entity_fields({"fields": parsed}, identity)
            except ValueError as exc:
                self.errors.append(f"「{title}」校验失败：{validation_detail(exc)}")
        return entities if complete else None

    def _contracts(self, entities: list[dict] | None) -> None:
        """逐组使用原编译器，只有目录可用时才判断跨章节引用。"""
        count = len(self.errors)
        rows = self._directory("接口分组", "标识 名称 路径前缀 关联实体 需要登录")
        if rows is None:
            return
        self.complete_endpoints = len(self.errors) == count
        endpoints = []
        for row in rows:
            title = "接口 " + row["标识"]
            try:
                group = read_contract(self.doc, row, endpoints)
            except ValueError as exc:
                self.complete_endpoints = False
                # 列表尚未组装时已有精确属性诊断，不能再要求模型把同一节改成表格。
                if self.doc.current == "数据类型 " + row["标识"] and self.doc.current in self.invalid_lists:
                    continue
                hint = ""
                if title not in self.titles:
                    possible = sorted(t for t in self.titles if t.startswith("接口") and t != "接口分组")
                    hint = f" 请核对第 {row.number} 行分组标识与二级标题，现有接口章节为 {possible}。"
                self.errors.append(f"{exc}{hint}" if hint else f"「{title}」{exc}")
                continue
            self.endpoints.update({ep["id"]: ep["method"] for ep in group["endpoints"]})
            if entities is not None:
                try:
                    validate_contract({"api_contracts": [group]}, {"entities": entities}, group)
                except ValueError as exc:
                    self.errors.append(f"「{title}」校验失败：{validation_detail(exc)}")
        try:
            unique_rows(endpoints, "接口")
        except ValueError as exc:
            self.complete_endpoints = False
            self.errors.append(str(exc))

    def _page(self, pid: str) -> None:
        """依赖损坏也要读取独立动作表，只保护产品已确认的直接动作和组合步骤。"""
        title = "页面依赖 " + pid
        count = len(self.errors)
        deps = self._rows(title, "接口 首屏加载 用途 调用时机", "接口", required=True)
        complete = len(self.errors) == count
        ids = set()
        for dep in deps or []:
            eid = dep["接口"]
            ids.add(eid)
            try:
                initial = flag(dep["首屏加载"], "首屏加载")
            except ValueError as exc:
                self.errors.append(f"「{title}」接口={eid} 第 {dep.number} 行：{exc}")
                continue
            if self.complete_endpoints and eid not in self.endpoints:
                self.errors.append(f"第 {dep.number} 行：页面依赖引用了目录中不存在的 Endpoint。（{title} 接口={eid}）")
            elif initial and eid in self.endpoints and self.endpoints[eid] != "GET":
                self.errors.append(f"第 {dep.number} 行：首屏只可自动读取 GET 接口。（{title} 接口={eid}）")
        actions = {}
        title = "页面操作 " + pid
        for row in self._rows(title, "操作 步骤 接口") or []:
            aid, sid, eid = row["操作"], optional_id(row["步骤"]) or None, row["接口"]
            identity = f"{title} 操作={aid}" + (f"、步骤={sid}" if sid else "")
            if (pid, aid, sid) not in self.slots:
                self.errors.append(f"第 {row.number} 行：操作或步骤不属于当前页面已确认的业务操作。（{identity}）")
                continue
            if not eid:
                self.errors.append(f"第 {row.number} 行「{identity}」接口不能为空。")
                continue
            if complete and eid not in ids:
                self.errors.append(f"第 {row.number} 行：操作使用的接口未列入本页依赖。（{identity}）接口={eid}")
            action = actions.setdefault(aid, {"actionId": aid})
            if sid:
                action.setdefault("stepBindings", []).append({"stepId": sid, "endpointId": eid})
            else:
                action["endpointId"] = eid
        self.pages.append({"pageId": pid, "references": {"action_implementations": list(actions.values())}})

    def diagnostics(self, primary: list[str]) -> list[str]:
        """保留完整校验独有的诊断，已定位到章节的同一错误仅反馈一次。"""
        extra = [item for item in primary if item not in self.placeholders and not any(item in detail for detail in self.errors)]
        return list(dict.fromkeys([*extra, *self.errors]))


class WholePlanIssues(ValueError):
    """同一组诊断同时交给首轮校验活动和自动修复，避免再次扫描原稿。"""

    def __init__(self, text: str, product: dict, error: ValueError | list[str], *,
                 invalid_lists: set[str] | None = None):
        """保留严格校验的独有信息，补充未执行到的独立检查。"""
        self.source = text
        self.inspection = RepairInspection(text, product, invalid_lists=invalid_lists)
        primary = error if isinstance(error, list) else [generation_diagnostic(error)]
        self.errors = self.inspection.diagnostics(primary)
        super().__init__("\n".join(self.errors))
