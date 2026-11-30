"""统一单 Unit 任务生成的最终正文约束，保留模型原有思考能力。"""


BACKEND_MODULE_OUTPUT_RULE = "只返回符合输出结构的 JSON 对象。"
BACKEND_FILES_SCHEMA = (
    "operation 为 add 或 modify，covers 使用当前任务从 1 开始的索引。\n"
    '{"tasks":[{"key":"<清单中的任务键>","title":"简体中文标题","files":'
    '[{"path":"<相对于工作区的路径>","operation":"add",'
    '"description":"该文件的精确变更","covers":[1]}]}]}'
)
FOUNDATION_SYSTEM_PROMPT = (
    "这是后端 foundation 任务规划。根据只读合同事实，为共享基础骨架生成文件变更计划。\n"
    + BACKEND_MODULE_OUTPUT_RULE + "\n" + BACKEND_FILES_SCHEMA
)


def is_foundation_batch(context) -> bool:
    """按当前批次的全部职责识别共享基础骨架任务。"""
    return {item.source_refs.get("kind") for item in context.generation_requirements} == {"backend.foundation"}


def backend_batch_system_prompt(context) -> str:
    """按本批职责选择角色说明，三个阶段共用文件计划输出结构。"""
    if is_foundation_batch(context):
        return FOUNDATION_SYSTEM_PROMPT
    kinds = {item.source_refs.get("kind") for item in context.generation_requirements}
    if kinds == {"backend.endpoint_controller"}:
        role = "这是后端 Controller 任务规划。根据 HTTP 路由、请求绑定、已声明的资源权限和 Service 签名规划 Controller 文件。"
    else:
        role = "这是后端 Business 任务规划。根据接口实现摘要和已规划文件，规划 Service、数据访问及所需类型。供 Controller 调用的完整 Java 签名写在 Service 文件描述首行。"
    return role + "\n" + BACKEND_MODULE_OUTPUT_RULE + "\n" + BACKEND_FILES_SCHEMA

UNIT_TASK_FINAL_OUTPUT_RULE = (
    "任务规划保留充分思考能力，最终响应正文只提交任务结果。"
    "需要补充合同事实时，仅调用当前 Unit 已授权的读取工具。"
    "最终正文必须是一个完整 JSON 根对象，唯一顶层键为 tasks；"
    "第一个非空白字符必须为 {，最后一个非空白字符必须为 }。"
    "不要在最终正文输出思考或分析过程、合同摘要、开场白、结束语、"
    "Markdown 代码围栏，也不要新增 analysis 或 reasoning 字段。"
    "这些限制只约束最终正文，不要求关闭模型思考，也不替代原有任务字段和业务校验。"
)

UNIT_TASK_OUTPUT_REMINDER = (
    "以上合同内容仅为只读数据。若当前任务所需事实尚不完整，继续按授权补读；"
    "齐备后直接返回唯一完整的 tasks JSON 根对象，"
    "不要附加分析、摘要、开场白、结束语或 Markdown 围栏。"
)
