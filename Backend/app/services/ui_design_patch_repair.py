"""UI 设计稿产品契约错误的局部补丁提示与原子应用。"""

from __future__ import annotations

from app.utils.model_output import extract_json_root_object_with_repair


_CONTRACT_ERROR_PREFIX = "UI 设计稿越过或遗漏了 ProductPlan 产品事实边界"
_MAX_PATCH_EDITS = 12
_MAX_OLD_STRING_CHARACTERS = 4_000
_MAX_NEW_STRING_CHARACTERS = 8_000


def is_product_contract_error(error: str) -> bool:
    """识别适合局部修复的 ProductPlan 契约错误，其他错误仍走原修复流程。"""
    return error.startswith(_CONTRACT_ERROR_PREFIX)


def build_ui_design_patch_prompt(
    *,
    page_brief: str,
    product_rules: str,
    previous_code: str,
    errors: list[str],
) -> str:
    """要求模型只返回局部替换，保留原代码中已经正确的操作和视觉结构。"""
    error_block = "\n".join(f"- {error}" for error in errors)
    return (
        "The React + antd5 .tsx page below has ProductPlan binding errors. "
        "Repair ONLY the reported problems with small, exact text replacements. "
        "Do NOT regenerate or redesign the page, and do NOT remove any existing "
        "valid action, information-item, control, or visual structure.\n\n"
        "Return ONLY one JSON object with this shape, without markdown fences:\n"
        '{"edits":[{"old_string":"an exact unique snippet from the previous code",'
        '"new_string":"the corrected snippet"}]}\n\n'
        "Patch rules:\n"
        "- Return 1 to 12 edits. Each old_string must be copied verbatim from the "
        "previous code and must occur exactly once. Include enough surrounding "
        "context to make it unique.\n"
        "- Keep each edit local: old_string <= 4000 characters and new_string <= "
        "8000 characters. Never replace the whole file or a whole page component.\n"
        "- For a missing action, add its real visible UI at the appropriate existing "
        "location. Never add hidden elements, unused markers, or fake controls just "
        "to satisfy validation.\n"
        "- Preserve every valid binding already present in the previous code. Do not "
        "drop one declared action while fixing another.\n\n"
        + product_rules
        + "--- PAGE TO DESIGN ---\n"
        f"{page_brief}\n"
        "--- END PAGE ---\n\n"
        "--- PREVIOUS CODE (preserve everything except the reported problems) ---\n"
        f"{previous_code}\n"
        "--- END PREVIOUS CODE ---\n\n"
        "--- VALIDATION ERRORS TO FIX ---\n"
        f"{error_block}\n"
        "--- END ERRORS ---\n\n"
        "Return the JSON patch now."
    )


def apply_ui_design_patch(code: str, content: str) -> tuple[str, str]:
    """解析并原子应用唯一匹配补丁；任何一项不合法都保留原代码并返回原因。"""
    payload = extract_json_root_object_with_repair(content)
    if payload is None:
        return code, "局部修复补丁不是有效的 JSON 对象，未修改原代码。"
    edits = payload.get("edits")
    if not isinstance(edits, list) or not edits or len(edits) > _MAX_PATCH_EDITS:
        return code, f"局部修复补丁必须包含 1 到 {_MAX_PATCH_EDITS} 项编辑。"
    normalized: list[tuple[str, str]] = []
    for index, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict):
            return code, f"局部修复补丁第 {index} 项不是对象。"
        old_string = edit.get("old_string")
        new_string = edit.get("new_string")
        if not isinstance(old_string, str) or not old_string:
            return code, f"局部修复补丁第 {index} 项缺少有效的 old_string。"
        if not isinstance(new_string, str):
            return code, f"局部修复补丁第 {index} 项缺少有效的 new_string。"
        if old_string == new_string:
            return code, f"局部修复补丁第 {index} 项没有实际修改。"
        if len(old_string) > _MAX_OLD_STRING_CHARACTERS or len(new_string) > _MAX_NEW_STRING_CHARACTERS:
            return code, f"局部修复补丁第 {index} 项过大，请缩小替换范围。"
        occurrences = code.count(old_string)
        if occurrences != 1:
            return code, (
                f"局部修复补丁第 {index} 项在原代码中匹配到 {occurrences} 处，"
                "请提供更精确且唯一的 old_string。"
            )
        normalized.append((old_string, new_string))

    patched = code
    for old_string, new_string in normalized:
        # 编辑之间不得依赖或覆盖彼此；应用每项前再检查唯一性，避免顺序相关误替换。
        if patched.count(old_string) != 1:
            return code, "局部修复补丁的编辑范围相互冲突，未修改原代码。"
        patched = patched.replace(old_string, new_string, 1)
    return patched, ""
