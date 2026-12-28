"""把 Bootstrap 和后端模块职责投影为任务规划规则。"""

from __future__ import annotations

import re

from app.services.unit_generation_contracts import UnitGenerationContext
from app.services.builtin_skills import (
    SPRINGBOOT_TEMPLATE_BOUNDARY_SKILL_NAME,
    resolve_builtin_skills_root,
)
from app.services.unit_task_manifest import (
    BACKEND_MODULE_PREFIX, PHYSICAL_SOURCE_TYPES, backend_bootstrap_task_id, backend_stage_manifest,
)


def _bootstrap_rules(context: UnitGenerationContext) -> tuple[str, ...]:
    """保留单任务输出合同，按本轮来源提供简短配置检查项。"""

    source_values = [
        requirement.source_refs.get("data_source_type")
        for requirement in context.generation_requirements
    ]
    if (
        not source_values
        or any(not isinstance(source, str) or source not in PHYSICAL_SOURCE_TYPES for source in source_values)
        or any(
            requirement.source_refs.get("kind") != "backend.bootstrap"
            for requirement in context.generation_requirements
        )
    ):
        raise ValueError(
            "backend:bootstrap 必须只包含 database/external_api 的 "
            "backend.bootstrap 增量职责。"
        )
    source_types = set(source_values)
    rules = [
        "You are a Java backend task planner for a Java 8 and Spring Boot project.",
        f"Emit exactly one root Task with id `{backend_bootstrap_task_id(context)}` and dependencies "
        "`[]`. Cover every current backend.bootstrap requirement in this Task and declare one "
        "exact backend.bootstrap deliverable per requirement.",
        f"Use unit_id `{context.unit_id}`, owner `backend`, task_type `backend.code` and status "
        "`pending`. target_files, allowed_paths and change_scope must list the same exact "
        "workspace-relative files; deliverable paths must stay within them. Give each deliverable "
        "a unique stable ID under the task ID. Use add for missing files and modify for existing files. "
        "Write titles and descriptions in Simplified Chinese.",
        "Include the applicable checks below in the task description. Use the backend directory "
        "tree to identify concrete target files and combine checks for the same file. "
        "Plan configuration checks without assuming that existing configuration is missing.",
        "### Shared Maven checks\n"
        "- Check common dependencies and annotation processor configuration in pom.xml.",
    ]
    # 公共检查只出现一次，混合来源在同一个任务中先列数据库再列外部 API 检查。
    if "database" in source_types:
        rules.append(
            "### Database checks\n"
            "- Check database Maven dependencies in pom.xml.\n"
            "- Check database connection configuration in application.yml and application-dev.yml.\n"
            "- Check MyBatis-Plus pagination configuration."
        )
    if "external_api" in source_types:
        rules.append(
            "### External API checks\n"
            "- Check Spring Cloud dependency management and OpenFeign dependencies in pom.xml.\n"
            "- Check the @EnableFeignClients annotation on the Spring Boot application class "
            "or existing integration configuration."
        )
    return tuple(rules)


def _backend_common_rules(stages: set[str]) -> tuple[str, ...]:
    """声明 Endpoint 级路径、命名、描述和权限边界。"""

    if stages == {"controller"}:
        return (
            "Plan only the module Controller under backend/src/main/java. Resolve its package from "
            "Application.java and neighboring classes. Modify an existing Controller in place, "
            "preserving its other handlers; use add for a missing file. The tree gives paths only. "
            "Write concise Simplified Chinese titles and file descriptions.",
        )
    return (
        "Plan business files only under backend/src/main/java or backend/src/main/resources. "
        "Resolve the base package from Application.java or neighboring classes in the backend tree; "
        "resolve module and type names from the current interface.",
        "Path selection:\n"
        "- Existing implementation: modify its exact existing path and preserve existing members. "
        "Prefer reuse over a second implementation of the same responsibility.\n"
        "- New implementation: use the resolved module root + the layout directory + filename. "
        "Existing flat packages do not define the layout for new responsibilities.\n"
        "- Resolve one module root consistently from the backend tree and confirmed contracts; "
        "do not mechanically turn an API identifier such as product_api into a package name.\n"
        "- Directory migration is outside this plan. A directory listing proves existence, not method "
        "signatures or implementation compatibility.\n"
        "- Use add for missing files and modify for existing files or files created by earlier module tasks.",
        "Write concise Simplified Chinese file descriptions. Reference the confirmed schema, table or "
        "mapping instead of copying fields, paths or another layer's algorithm.",
        "Do not change auth/common infrastructure, AuthConstants, authorization services or invent "
        "request-derived permission checks/data rules.",
    )


def _module_layout_rules(sources: set[str], stages: set[str]) -> tuple[str, ...]:
    """从现有规范的文件清单投影目录表，不内联示例工程树或修改 Skill。"""

    reference = (
        resolve_builtin_skills_root() / SPRINGBOOT_TEMPLATE_BOUNDARY_SKILL_NAME
        / "references" / "module-layout.md"
    )
    # 只读取随应用发布的固定规范，不访问业务工作区，也不从任务候选反推目录规则。
    layout = reference.read_text(encoding="utf-8")
    directories: dict[str, list[str]] = {}
    database_prefixes = ("infrastructure/po/", "infrastructure/mapper/", "infrastructure/repository/",
                         "domain/repository/", "resources/mapper/")
    # 只读取编号文件表；相同目录的请求/响应 DTO 合并为一行，保留原规范的目录位置。
    for line in layout.splitlines():
        if not re.match(r"^\|\s*\d+\s*\|", line):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        match = re.fullmatch(r"`([^`]+)`", cells[1])
        if match is None:
            raise ValueError("module-layout.md 文件清单缺少精确路径。")
        path = match[1]
        if "database" not in sources and path.startswith(database_prefixes):
            continue
        directory = path.rsplit("/", 1)[0]
        if stages == {"foundation"} and directory not in {
            "infrastructure/po", "infrastructure/mapper", "domain/repository",
            "infrastructure/repository/impl",
        }:
            continue
        if stages == {"controller"} and directory != "adapter/web":
            continue
        if stages == {"business"} and directory == "adapter/web":
            continue
        directories.setdefault(directory, []).append(cells[-1])
    if "external_api" in sources and stages != {"controller"}:
        directories.update({
            "infrastructure/client": ["Client"], "infrastructure/client/dto": ["Upstream transport DTO"],
            "infrastructure/client/config": ["Client-local configuration, if needed"],
            "infrastructure/client/adapter": ["Transport adapter, if needed"],
        })
        if stages == {"foundation"}:
            directories.pop("infrastructure/client/dto")
            directories.pop("infrastructure/client/adapter")
    if not directories:
        raise ValueError("module-layout.md 缺少可投影的模块目录清单。")
    rows = ["| File role | Directory |", "| --- | --- |"]
    rows.extend(f"| {' / '.join(roles)} | `{directory}` |" for directory, roles in directories.items())
    mapper_note = " resources/mapper is relative to backend/src/main." if any(
        path.startswith("resources/mapper") for path in directories
    ) else ""
    return ("Use these module-relative directories for required new files." + mapper_note + "\n" + "\n".join(rows),)


def _foundation_rules(sources: set[str]) -> tuple[str, ...]:
    """定义共享基础骨架的文件边界与复用要求。"""

    rules = []
    if "database" in sources:
        rules.append("Plan the table-mapped PO, BaseMapper<PO>, and empty Repository interface and "
                     "RepositoryImpl skeleton (implements the interface; mapper injection if needed). "
                     "Leave existing members intact. All Endpoint method signatures and implementations, "
                     "including existence checks, save, queries and conversions, belong to business.")
    if "external_api" in sources:
        rules.append("Plan the shared Client skeleton and connection configuration only. "
                     "Operation methods, transport DTOs and adaptation belong to business.")
    return tuple(rules)


def _repository_rules() -> tuple[str, ...]:
    """定义 database 分支的 Endpoint repository 职责边界。"""

    return (
        "Repository business work: plan matching domain Repository signatures and RepositoryImpl methods "
        "for the planned reads and writes, with necessary domain results and PO "
        "conversions. Keep PO, MyBatis Page and wrappers inside infrastructure; domain interfaces must not "
        "import infrastructure or application DTOs. Use BaseMapper and LambdaQueryWrapper/LambdaUpdateWrapper "
        "for ordinary single-table CRUD, filters, count, pagination, sorting, LIKE and IN. Custom Mapper/XML "
        "requires a confirmed join, aggregation, UNION, subquery, window/database-specific SQL or documented "
        "performance need BaseMapper cannot express clearly; state the reason. No placeholder XML.",
    )


def _upstream_rules() -> tuple[str, ...]:
    """定义 external_api 分支的 Endpoint upstream 职责边界。"""

    return (
        "Complete the Client method and transport DTOs for the upstream operation, preserving "
        "Path/Query/Header/body locations, names, types, "
        "required flags, optional/unmapped parameters and nested request/response structure. Reuse the same "
        "method/DTOs for the same operation. "
        "Omit unmapped optional request targets; keep their declarations. "
        "Keep shared headers in existing configuration and transport adaptation in upstream. "
        "Retain the selected upstream call even with no "
        "parameter bindings or source-mapped response fields. Add no unrelated persistence work.",
    )


def _service_rules(sources: set[str]) -> tuple[str, ...]:
    """定义统一 service 对字段映射、组合和业务说明的职责边界。"""

    rules = [
        "Each business task implements one Endpoint's methods and required types, not an exclusive set "
        "of classes. Reuse shared file paths and methods from earlier batch summaries. "
        "Default to one module ApplicationService and one module Assembler, "
        "adding separately named methods for different Endpoints rather than generating an "
        "Endpoint-specific Service or Assembler for each operation. "
        "Reuse compatible existing classes without renaming or migrating them. Split shared classes only "
        "when confirmed responsibility boundaries require it, and state the reason in the file description.",
        "The first responsible business task creates a missing shared class with only its own methods; "
        "later tasks modify the same path, append their own methods and preserve prior methods and injected "
        "dependencies. Do not move business implementations into foundation or merge Endpoint tasks. "
        "Reuse domain entities and error enums across the module. Share converters only for matching "
        "source, target and semantics. Keep unrelated source types and access layers separate.",
        "Reuse request/response DTOs only when fields, types, validation and "
        "business semantics match, otherwise keep distinct DTOs and mapping methods in the shared Assembler. "
        "Keep internal DTOs separate from "
        "source models. Service owns business decisions, source composition and response mapping.",
        "When a confirmed business failure needs BizException, plan the concrete module "
        "domain/exception/<Module>ErrorCode.java enum implementing IBizErrorCode using the declared "
        "error codes. Reuse/extend it and include its path/covers; never reference a missing type. "
        "Prefer business-task ownership and throwing in ApplicationService, preserving explicit existing conventions.",
    ]
    if "database" in sources:
        rules.append("Service uses domain Repository interfaces, never PO, Mapper or RepositoryImpl. "
                     "Share PO-to-domain converters in infrastructure and compose API results in application.")
    if "external_api" in sources:
        rules.append("Reuse transport DTOs and adapters for the same upstream contract. "
                     "Group Client methods by connection, keeping each operation's bindings separate.")
    return tuple(rules)


def _field_planning_rules(sources: set[str]) -> tuple[str, ...]:
    """按来源概括字段实现职责，格式与空值语义直接引用已确认契约。"""

    rules = ["Use sourceBinding and confirmed fieldMappings as the authority for mapped endpoints. "
             "「请求字段绑定」按位置和路径处理入参，"
             "不自动写入、透传或返回。「返回绑定」区分直取、固定值和业务加工，保留依赖、类型和数组元素对应关系。"
             "同一接口内完成所有映射，不逐字段拆任务。"]
    if "database" in sources:
        rules.append("以 databaseOperation 决定读写，按「查询规则」保留条件分组与运算符，仅写入「写入规则」指定的列。"
                     "更新、删除必须有有效条件。联查以已选主表为起点，同一关联的键对在 ON 内用 AND 合并，"
                     "保留 LEFT/INNER 语义，结果筛选独立处理。")
    if "external_api" in sources:
        rules.append("以 externalApiBindings（上游入参绑定）区分路径、查询、请求头和请求体。"
                     "先组装入参，再调用已选操作，最后按返回绑定处理上游响应。")
    if "static" in sources:
        rules.append("静态接口只用本接口的 staticData、请求和已确认规则。保留根数组、嵌套列表和字面值，"
                     "复用 Service 和 DTO，不规划数据库、上游调用或另造样例数据。")
    rules.append("按接口字段定义处理类型、格式、必填性和可空性。仅指出影响实现的未决事项，"
                 "避免自行补充默认值、时区或校验逻辑。")
    return tuple(rules)


def _composition_rules() -> tuple[str, ...]:
    """约束单接口编排的调用链、数据依赖和边界，避免把缺少映射误判为缺少设计。"""
    return (
        "对标记「业务编排（已确认）」的接口，以编排规则和 API 契约为依据，在该接口唯一的 Business 任务内完成全部步骤。"
        "不要求字段映射、单一 CRUD、查询规则或上游入参绑定，不为单表、单次调用或分支拆出额外任务。",
        "按规则规划 Service 的执行顺序、前置校验、分支和循环；明确每步输入来自请求还是前序结果，"
        "说明数据库访问、上游参数位置、结果关联与响应组装，以及空结果、失败和事务边界。只规划已确认的行为。",
        "仅使用当前接口快照中的表和操作，复用 Foundation 的 Repository 与 Client 骨架。"
        "多张表不代表必须联查，调用条件和次数由规则决定。无物理来源时只做业务计算。"
        "规则与契约或快照冲突时指出具体缺口，不擅自增加资源或推断字段。",
    )


def _controller_rules() -> tuple[str, ...]:
    """概括 HTTP 适配职责，按最终路由规划并仅列出已声明的资源权限。"""

    return (
        "The shared Controller task follows the scoped Business tasks. Plan HTTP routing, "
        "request binding, BeeResponseEntity wrapping and delegation to the completed Service.",
        "Describe routes by HTTP method and effective full path. Account for existing class-level "
        "mappings when specifying method annotations; preserve compatible handlers and other routes.",
        "对「接口资源权限」中已绑定资源的接口，引用前序授权任务准备的对应常量。",
    )


def resolve_backend_unit_task_rules(
    context: UnitGenerationContext,
) -> tuple[str, ...]:
    """按 Bootstrap 或后端模块清单选择本轮阶段及来源的规则。"""

    if context.unit_id == "backend:bootstrap":
        return _bootstrap_rules(context)
    if not context.unit_id.startswith(BACKEND_MODULE_PREFIX):
        raise ValueError(f"Backend Unit {context.unit_id} 没有模块任务规划规则。")
    manifest = backend_stage_manifest(context)
    if not manifest:
        raise ValueError(f"后端模块 Unit {context.unit_id} 缺少增量职责。")
    kinds = {spec["kind"] for item in manifest for spec in item["deliverables"]}
    stages = {item["stage"] for item in manifest}
    sources = {source for item in manifest for source in item["data_source_types"]}
    composed = {item.source_refs["endpoint_id"] for item in context.generation_requirements
                if item.source_refs.get("composition")}
    rules = [
        "### Common paths and file descriptions",
        *_backend_common_rules(stages),
        *_module_layout_rules(sources, stages),
    ]
    if "database" in sources and stages & {"foundation", "business"}:
        rules.append("Plan persistence code against the confirmed existing tables.")
    if "foundation" in stages:
        foundation_sources = {source for item in manifest if item["stage"] == "foundation"
                              for source in item["data_source_types"]}
        rules.extend(("### foundation — shared skeletons", *_foundation_rules(foundation_sources)))
        if composed:
            rules.append("按已选资源快照合并模块骨架：每张物理表复用一套持久化骨架，同一上游连接复用 Client。"
                         "只处理本批出现的资源，不按操作重复建 Client，不在 Foundation 实现编排步骤。")
    if "business" in stages:
        business_sources = {source for item in manifest if item["stage"] == "business"
                            for source in item["data_source_types"]}
        rules.append("### business — one Endpoint per task")
        rules.append("Business owns Service and its supporting types. Leave Controller files, HTTP handlers, "
                     "route registration and response wrapping to the controller task. For the callable Service, "
                     "put the complete Java method signature (including return and parameter types) alone on "
                     "the first description line; put implementation decisions on subsequent lines.")
        rules.append("Start shared file descriptions with the exact methods added or reused. "
                     "Expand only nontrivial conversions and business constraints.")
        rules.extend(_service_rules(business_sources))
        if "runiu" in business_sources:
            rules.append("孺牛接口按已确认顺序一一映射 ReleaseConfirmItem，复用模板类型，调用一次 "
                         "RuNiuApplicationService.createRuNiuTicket，Service 向 Controller 返回 boolean。"
                         "不生成 HTTP Client、工单响应 DTO 或模板改动。")
        if "backend.repository" in kinds:
            rules.extend(_repository_rules())
        if "backend.upstream" in kinds:
            rules.extend(_upstream_rules())
        if composed:
            rules.extend(_composition_rules())
        mapped = [item for item in manifest if item["stage"] == "business"
                  and "runiu" not in item["data_source_types"]
                  and not composed.intersection(item["endpoint_ids"])]
        if mapped:
            if composed:
                rules.append("以下字段绑定规则仅适用于非业务编排接口。")
            rules.extend(_field_planning_rules({source for item in mapped for source in item["data_source_types"]}))
    if "controller" in stages:
        rules.extend(("### controller — shared web adapter", *_controller_rules()))
        if "runiu" in sources:
            rules.append("仅对清单标记的孺牛接口，根据 Service 返回的 boolean 直接返回模板 RuNiuResponse，"
                         "不再包装 BeeResponseEntity。其余接口沿用标准包装。")
    return tuple(rules)
