"""统一受控前端的工具注册、当前能力及拒绝恢复方向。"""


def registered_tool_names(scope):
    """图编译时注册任务并集，运行时仍按当前能力过滤和授权。"""
    names = {"read_file", "grep", "code_graph_context"}
    operations = {item["operation"] for packet in scope.packets for item in packet["change_scope"]}
    if operations & {"add", "modify", "write"}:
        names.update({"write_file", "edit_file"})
    if "delete" in operations:
        names.add("delete_file")
    if not scope.task_level:
        names.update({"advance_frontend_step", "complete_frontend_task"})
    return frozenset(names)


def current_tool_names(scope):
    """从活动步骤和实际文件操作派生模型可见且执行层可接受的能力。"""
    if scope.current is None:
        return frozenset()
    names = {"read_file"}
    if scope.task_level or scope.step == 1:
        names.update({"grep", "code_graph_context"})
    operations = set(scope.writable().values())
    if operations & {"add", "modify", "write"}:
        names.update({"write_file", "edit_file"})
    if "delete" in operations:
        names.add("delete_file")
    if not scope.task_level:
        names.add("complete_frontend_task" if scope.step == 4 else "advance_frontend_step")
    return frozenset(names)


def require_tool(scope, name):
    """执行入口与模型绑定共用当前能力，不依赖模型遵守提示词。"""
    if name not in current_tool_names(scope):
        raise ValueError(f"当前步骤不允许工具 {name}；可用工具：{', '.join(sorted(current_tool_names(scope)))}")


def recovery_action(scope, name, path):
    """只建议真实获准的替代读取；其余拒绝不得引导扩权或自动推进。"""
    if name == "grep" and path != "@invalid":
        try:
            scope.authorize("read_file", path)
        except (ValueError, PermissionError):
            pass
        else:
            return "使用 read_file 按必要范围核对同一路径；已有信息充分时继续当前职责。", ("read_file", path)
    if name in {"write_file", "edit_file", "delete_file"} and name not in current_tool_names(scope):
        return "本步禁止该修改；完成当前只读职责后调用获准控制工具，不得提前写入。", None
    return "仅按当前平台能力和精确授权路径纠正；必要信息仍缺失时如实报告阻塞，不扩大搜索。", None


def capability_prompt(scope):
    """向模型解释与执行层相同的操作边界，约束通用 Memory/Skill 指引。"""
    names = current_tool_names(scope)
    search = "grep/代码图仅核对授权业务文件，Skill 参考用 read_file。" if "grep" in names else "本步不提供 grep/代码图，必要参考只能用 read_file。"
    return ("当前可用工具：" + ", ".join(sorted(names)) + "。" + search
            + "Memory 和 Skills 仅为只读参考，不执行脚本、不写入记忆，不因通用指引扩大文件权限。"
            + "控制工具必须真实调用；文字声称已调用不产生步骤推进或完成回执。")
