"""使用真实 TypeScript TSX 编译器 AST 检查 JSX 组件引用，消除正则对 TS 泛型的误杀。"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from app.services.workspace_process_registry import workspace_process_registry
from app.workspace.spec_documents import REPOSITORY_ROOT

logger = logging.getLogger(__name__)

# 使用 TypeScript 官方 TSX AST 提取：
# 1) 所有 JSX 真实组件首段标识（如 <ProTable>、<ProForm.Text> -> ProForm）；
# 2) 所有已导入、解构或本地声明的标识（含 import、const/let/var、function、class、enum、函数参数）。
# 泛型实参（useRef<HTMLDivElement>、useState<Set<string>>、<T,>() => ...）不会被解析为 JsxOpeningElement，
# 从而彻底消除正则对合法 TypeScript 语法的误报。
_AST_SCRIPT = r"""
const ts = require(process.argv[1]);
let code = '';
process.stdin.on('data', (d) => { code += d; });
process.stdin.on('end', () => {
  const sf = ts.createSourceFile('Page.tsx', code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const jsxTags = new Set();
  const defined = new Set();
  const runtimeIssues = [];
  const collectBinding = (name) => {
    if (!name) return;
    if (ts.isIdentifier(name)) { defined.add(name.text); return; }
    if (ts.isObjectBindingPattern(name) || ts.isArrayBindingPattern(name)) {
      for (const el of name.elements) {
        if (ts.isBindingElement(el)) collectBinding(el.name);
      }
    }
  };
  const checkSelectOptions = (node, rootTag) => {
    if (rootTag !== 'Select' || !node.attributes) return;
    for (const prop of node.attributes.properties) {
      if (!ts.isJsxAttribute(prop) || prop.name.text !== 'options') continue;
      const init = prop.initializer;
      if (!init || !ts.isJsxExpression(init) || !init.expression || !ts.isArrayLiteralExpression(init.expression)) continue;
      for (const el of init.expression.elements) {
        if (ts.isStringLiteral(el) || ts.isNoSubstitutionTemplateLiteral(el) || ts.isNumericLiteral(el)) {
          const line = sf.getLineAndCharacterOfPosition(el.getStart(sf)).line + 1;
          runtimeIssues.push(
            `L${line} <Select options={[...]}> 中直接传入了原始值 ${JSON.stringify(el.text)}，` +
            `antd v5 Select.options 必须全部为 { label, value } 对象（如 { label: ${JSON.stringify(el.text)}, value: ${JSON.stringify(el.text)} }），` +
            `否则运行时 rc-select 会报 TypeError 白屏。`
          );
          break;
        }
      }
    }
  };
  const walk = (node) => {
    if (ts.isImportDeclaration(node) && node.importClause) {
      const c = node.importClause;
      if (c.name) defined.add(c.name.text);
      if (c.namedBindings) {
        if (ts.isNamespaceImport(c.namedBindings)) defined.add(c.namedBindings.name.text);
        else if (ts.isNamedImports(c.namedBindings)) {
          for (const el of c.namedBindings.elements) defined.add(el.name.text);
        }
      }
    } else if (ts.isVariableDeclaration(node)) {
      collectBinding(node.name);
    } else if ((ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node) || ts.isEnumDeclaration(node)) && node.name) {
      defined.add(node.name.text);
    } else if (ts.isParameter(node)) {
      collectBinding(node.name);
    } else if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      let tag = node.tagName;
      while (ts.isPropertyAccessExpression(tag)) tag = tag.expression;
      if (ts.isIdentifier(tag) && /^[A-Z]/.test(tag.text)) {
        jsxTags.add(tag.text);
        checkSelectOptions(node, tag.text);
      }
    }
    ts.forEachChild(node, walk);
  };
  walk(sf);
  process.stdout.write(JSON.stringify({ jsx: [...jsxTags], defined: [...defined], runtimeIssues }));
});
"""


def _typescript_module_path() -> str | None:
    """定位主 Frontend 工程已安装的 typescript 模块，跨平台（macOS/Windows）安全查找。"""

    direct = REPOSITORY_ROOT / "Frontend" / "node_modules" / "typescript" / "lib" / "typescript.js"
    if direct.is_file():
        return str(direct)
    pnpm_dir = REPOSITORY_ROOT / "Frontend" / "node_modules" / ".pnpm"
    if not pnpm_dir.is_dir():
        return None
    for entry in pnpm_dir.iterdir():
        if entry.name.startswith("typescript@"):
            candidate = entry / "node_modules" / "typescript" / "lib" / "typescript.js"
            if candidate.is_file():
                return str(candidate)
    return None


def inspect_tsx_ast(code: str, builtin_tags: set[str]) -> tuple[list[str], list[str]] | None:
    """用 TypeScript 官方 TSX AST 检测未导入 JSX 组件及高频运行时白屏写法；工具不可用时返回 None。"""

    ts_path = _typescript_module_path()
    if not ts_path or not code.strip():
        return None
    try:
        proc = workspace_process_registry.run(
            ["node", "-e", _AST_SCRIPT, ts_path],
            workspace=REPOSITORY_ROOT,
            input=code,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (subprocess.SubprocessError, OSError, UnicodeError) as exc:
        logger.debug("ui_design_ast_check_fallback %s", exc)
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    jsx = {str(name) for name in (payload.get("jsx") or []) if isinstance(name, str)}
    defined = {str(name) for name in (payload.get("defined") or []) if isinstance(name, str)}
    runtime_issues = [str(item) for item in (payload.get("runtimeIssues") or []) if isinstance(item, str) and item.strip()]
    return sorted(jsx - defined - builtin_tags), runtime_issues


def find_undefined_jsx_refs_ast(code: str, builtin_tags: set[str]) -> list[str] | None:
    """兼容既有调用：仅返回未导入/未定义的 JSX 组件列表。"""

    result = inspect_tsx_ast(code, builtin_tags)
    return None if result is None else result[0]
