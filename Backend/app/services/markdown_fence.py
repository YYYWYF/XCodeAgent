"""需求文档和技术规划共用的模型输出外围栏检查。"""

from markdown_it import MarkdownIt


def unwrap_markdown(output: str) -> tuple[str, int]:
    """仅剥离唯一且闭合的 Markdown 外围栏，保留正文行尾并返回首行偏移。"""
    if not output.lstrip().startswith(("```", "~~~")):
        return output, 0
    tokens = MarkdownIt("commonmark").parse(output)
    if len(tokens) != 1 or tokens[0].type != "fence" or tokens[0].info.strip().lower() not in {"", "md", "markdown"}:
        return output, 0
    token = tokens[0]
    start, end = token.map
    lines = output.splitlines(keepends=True)
    # Markdown 解析器可能忽略围栏外的链接定义，不能把额外正文当作排版丢掉。
    if any(line.strip() for line in lines[:start] + lines[end:]):
        raise ValueError("Markdown 围栏外不能附加其他内容。")
    closing = lines[end - 1].strip(" \t\r\n")
    if end <= start + 1 or len(closing) < len(token.markup) or set(closing) != {token.markup[0]}:
        raise ValueError("Markdown 围栏没有闭合。")
    # 逐行修复以模型返回的文本为准，正式原稿则不保留围栏占用的空行。
    return "".join(lines[start + 1:end - 1]), start + 1
