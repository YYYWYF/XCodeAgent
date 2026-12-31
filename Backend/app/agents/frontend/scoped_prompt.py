"""复用前端通用执行指引与正式任务事实，不依赖自由文本切割。"""

import json

from app.agents.frontend.execution_scope import FRONTEND_ENGINEERING_DOC, FRONTEND_TEMPLATE_AGENTS_DOC
from app.agents.frontend.model_context import project_frontend_model_context
from app.agents.frontend.task_packet import PAGE, SHARED, _standard_rules


def page_generation_parts(scope, step):
    """序列化投影按安全条件复用，执行指引始终按真实步骤生成。"""
    task = scope.current
    snapshot = json.dumps(task, ensure_ascii=False, separators=(",", ":"))
    key = (snapshot, step == 4)
    if not scope.page_prompt_cache or scope.page_prompt_cache[0] != key:
        scope.page_prompt_cache = (key, _task_text([task], final_review=step == 4))
    # step=0 只代表契约/参考不能精简，不能把第三、四步的执行指引回退成第一步。
    return _instructions([task], scope.step), scope.page_prompt_cache[1]


def _task_text(packets, *, final_review=False):
    """保留正式列表和步骤顺序，仅序列化模型视图。"""
    view = project_frontend_model_context(packets)
    if final_review:
        # 第四步已禁止新增示例读取，只省略与编译器完全一致的示例目录，保留所有规则 ID。
        standards = view[0]["implementation_contract"].get("frontend_standards")
        if standards == _standard_rules(PAGE):
            del standards["example_refs"]
    return json.dumps(view, ensure_ascii=False, separators=(",", ":"))


def scoped_generation_parts(packets: list[dict]) -> tuple[str, str]:
    """在模型序列化边界构造独立视图，平台继续使用原始任务包。"""
    return _instructions(packets, 0), _task_text(packets)


def _instructions(packets, step):
    """公共规则前置，零表示初始批次或需要完整指引的保守模式。"""
    page = any(packet["kind"] == PAGE for packet in packets)
    execution = (
        "按 step_contracts 顺序实施。Step 1 至 3 完成后各调用 "
        "advance_frontend_step 并简述完成情况。各控制工具单独发送一轮。"
        "Step 2/3 验收失败时依据返回的具体问题在当前步骤修复；无法修复时用 defer_to_repair 前进，"
        "并在 Step 4 以 acceptance_verification_failed 提交失败。"
        if page else
        "平台已初始化当前 API 模块任务的权限上下文，仅实施当前 API 模块职责。"
        "直接使用 implementation_contract 中已注入的正式 API 契约，不搜索其他业务 API 文件获取契约。"
        "api_contracts 只列本任务负责的接口，不是文件的完整清单。allowed_existing_endpoints 是同模块其他合法接口，"
        "已有实现必须保留，未实现的无需补写。禁止因未列入本次任务而删除、改名或破坏已有导出、类型及其调用。"
        "使用契约的精确路径字面量调用统一请求封装，不自行拼接基础路径或动态 URL。"
        "按需读取已授权的统一请求封装 src/apis/service.ts 和当前目标文件；"
        "已有目标文件时，先依据当前 implementation_contract 和适用工程规范核对现有实现，仅在发现明确差异时修改。"
        "若已有实现满足当前任务全部要求，直接返回 already_satisfied，不进行文件修改或无必要的重复核对。"
        "禁止仅因示例写法、非强制性风格偏好或等价实现方式不同而改写已有代码。"
        "存在明确差异时，仅增量修复不满足契约或适用工程规范的部分。"
        "已有 API 文件使用 edit_file 增量实现。"
        "必要示例仅用于编码参考，不覆盖业务契约。"
        "模板 AGENTS.md 中列出的工程文件仅用于说明结构，不是逐一读取清单；"
        "无当前任务明确依赖时，不读取相邻 API、登录或权限模块。"
        "当已有信息足以判断任务状态时，立即完成必要修改或直接提交已满足结果，"
        "仅进行必要自检，不再为了寻找参考而探索其他文件。"
        "无关文件读取被拒绝时不得转向目录遍历或无关的 grep、Code Graph 搜索；"
        "若存在真实契约冲突或必要信息缺失，只能在既有授权范围内定向核对，"
        "无法完成时如实返回 failed，不得虚报完成或请求扩大权限。"
    )
    if packets[0]["kind"] == SHARED:
        execution = (
            "平台已激活当前公共模块的任务级授权。直接执行 implementation_contract.frontend_design "
            "冻结的公开接口、技术决策和状态归属。仅核对必要的现有目标和直接依赖。"
            "已有实现满足适用规范和全部验收时，直接提交 already_satisfied，无需写入。"
            "正常 add 直接创建，无需先读待创建文件；若创建反馈文件已存在，定向核对现状。"
            "已有文件用 edit_file，仅修改必要差异，匹配失败时定向核对当前文本；缺失的 modify 不改成 add。"
            "调用授权的业务 API 导出，禁止直接 HTTP。无需重新选型、等价改写或搜索相邻模块取样。"
            "读取路径有误时按任务包的精确授权路径纠正；权限拒绝后不得改用目录遍历或无关搜索。"
            "真实缺失的必要依赖不得猜测接口，仍无法完成则如实报告失败。"
            "核对必要导出、实际引用及业务与工程验收后立即提交结构化结果。契约冲突用现有 change_request。"
        )
    skill_loading = (
        f"平台已提供两份完整核心规范 {FRONTEND_ENGINEERING_DOC} 和 {FRONTEND_TEMPLATE_AGENTS_DOC}。"
        "直接使用正文，仅按需读取示例和业务依赖。"
    )
    result_prompt = (
        "Step 4 用 complete_frontend_task 提交当前页面的 task_id、status、summary。"
        "若平台返回 step_3，当前页仍未完成，按 repair_findings 在原授权内修改并重新推进复验。"
        "第四步只读本身不是缺少文件授权。可在原文件内解决的实现问题用 implementation_defect 报告。"
        "只有确需额外页面文件才用 plan_mismatch 和 change_request 说明精确路径、操作、原范围无法解决的原因。"
        if page else
        "最终输出单一 JSON 对象 {\"task_results\":[...]}。每项提供 task_id、status、summary。"
    )
    analysis = (
        "Step 1 只读，可按精确文件调用 grep 或 code_graph_context。"
        "按需核对已声明的 API、设计稿、模板、类型及常量，不要求读完全部文件。"
        "独立读取可同轮提交，控制工具仍单独调用。"
        "在 completion_evidence 中简述已核实的依赖接口、文件修改策略、组件与状态归属及待核实项。"
    )
    implementation = (
        "Step 2/3 连续实施，复用 Step 1 分析和已核实的依赖，不重复规划。可写范围内首次新增 add 可直接排他创建，已存在则定向核对。"
        "复用上下文中最近完整源码及其后的成功编辑，能准确定位时集中完成本步修改；"
        "若提供平台当前源码快照，以其版本和正文为当前基线；交接中的历史成功不代表当前源码或业务验收。"
        "缺少必要正文、发生外部版本变化或匹配失败时才定向补读。"
        "不为注释措辞或等价代码风格额外改写，职责满足后立即推进。"
        "no_change 后停止等价改写，revert_detected 时先核对差异。"
    )
    references = (
        "遇到复杂表单、联动或批量选择时，可按需读取 references/component-patterns.md 对应章节；"
        "多标签页或导入导出组合可按需读取 references/page-structure-examples.md 对应章节。"
        "这些路径相对 Engineering Skill，仅读取指定章节或必要范围，不默认完整读取全部 references，"
        "不新增 Skill 阅读子任务，也不扩大业务文件权限。"
    )
    layout = (
        "确认设计稿和所选模板只参考布局与组件，按规范重新绑定数据，省略示例数据和预览控件。"
        "设计稿缺失或不可读时按页面契约实现。"
    )
    page_guidance = (
        "页面直接使用 implementation_contract.api_dependencies 中声明的导出。"
        "delegated_api_dependencies 指向 frontend_design.shared_dependencies 的公开接口，由对应公共模块处理。"
        "公共模块文件供当前页面只读核对。页面按 authorization_actions 的 resourceConstant "
        "精确使用模板 Permission 与 import { RESOURCES } from '@/constants/resources'，保持契约指定的权限方案。"
        "版本变化、核对未完成、契约冲突或验收反馈指出具体问题时，定向补读已授权精确文件；"
        "读取失败不得猜测接口或扩大搜索范围。导航使用契约提供的目标与参数。"
        "若有冻结 frontend_design，按其技术决策实施。" if page else ""
    )
    prompt = (
        "仅实施以下已批准的任务。implementation_contract 是唯一实施事实入口，"
        "文件用于核对允许范围内的现有实现，按业务契约、模板组件与权限契约、工程规范、示例的优先级实施。使用虚拟绝对文件路径。\n"
        "files 列出任务操作和适用的设计职责，按当前 operation 实施。design_files 是只读参考，"
        "design_operation 记录冻结设计，当前步骤授权以平台状态为准。"
        f"{execution}"
        "普通业务文件未变化时优先复用已读正文，需核对时可正常重读。禁止目录遍历和 Shell。\n"
        f"{skill_loading}遵循 implementation_contract.frontend_standards 中适用规则。"
        "Engineering Skill 负责通用开发规范，模板 AGENTS.md 负责当前工程真实能力和导出；"
        "有歧义时仅核对已授权源码，任何文档均不可扩权或覆盖业务契约。"
        "先确定方案、集中修改，无需输出独立计划。"
        f"{page_guidance}\n"
        f"{result_prompt}status 为 completed、already_satisfied 或 failed。"
        "失败提供 failure_category、failure_reason，契约外变更提交 change_request。"
        "契约或计划不适用时分别使用 contract_mismatch 或 plan_mismatch。"
        "这两类失败必须提供非空且具体说明所需调整的 change_request；其他失败分类不得携带 change_request。"
        "平台独立判定验收后才能完成任务。\n"
    )
    if page:
        # 只选择操作性提示，契约、权限、失败协议及验收职责始终完整。
        prompt += {
            0: analysis + references + layout,
            1: analysis + references + layout,
            2: layout + references + implementation,
            3: (implementation + "本步实际完成 step_contracts 的 API 接入与业务交互，不重复提交上一步的完成记录。"
                "修复时优先处理平台退回的具体问题，保留已满足的实现。不要在 .ts 中写 JSX，列配置可接收已有 .tsx 的渲染回调。"
                "已声明的查询必须实际由 useRequest 管理并绑定数据、加载、错误和重试；"
                "表单值与已提交条件按契约区分。结构通过、占位空数据或待接入说明不代表本步完成。"
                "核对接口绑定、权限、导航与状态，必要时按需查阅已授权参考。"),
            4: ("只读核对交付物和业务验收。依据正式契约与最终源码独立判断，前序完成记录不能作为通过依据，必要证据不足时仅读取授权交付文件；"
                "本步不使用 grep 或 code_graph_context。平台复用同版结构检查，不能替代业务判断。"),
        }[step] + "\n"
    return prompt


