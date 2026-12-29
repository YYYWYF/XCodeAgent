"""使用真实 TypeScript TSX 编译器 AST 检查 JSX 组件、未声明变量及常见运行时白屏写法。"""

from __future__ import annotations

import json
import logging
import subprocess

from app.services.workspace_process_registry import workspace_process_registry
from app.workspace.spec_documents import REPOSITORY_ROOT

logger = logging.getLogger(__name__)

# 使用 TypeScript 官方 TSX AST 执行三项静态检查：
# 1) 未导入/未定义的 JSX 大写组件首段标识（如 <ProTable>、<ProForm.Text> -> ProForm）；
# 2) 作用域感知的未声明运行时标识符（如 ReferenceError: visibleDemands is not defined、漏 import 的 message/Modal）；
# 3) 高频运行时白屏写法（如 antd v5 <Select options={['字符串']}>）。
# 纯类型节点、属性名、JSX 属性名、typeof 表达式和浏览器/ES 标准全局均会被精确排除，消除误报。
_AST_SCRIPT = r"""
const ts = require(process.argv[1]);
const GLOBALS = new Set([
  'undefined', 'NaN', 'Infinity', 'globalThis', 'eval', 'arguments',
  'isFinite', 'isNaN', 'parseFloat', 'parseInt',
  'decodeURI', 'decodeURIComponent', 'encodeURI', 'encodeURIComponent', 'escape', 'unescape',
  'Object', 'Function', 'Boolean', 'Symbol', 'Error', 'AggregateError', 'EvalError',
  'RangeError', 'ReferenceError', 'SyntaxError', 'TypeError', 'URIError',
  'Number', 'BigInt', 'Math', 'Date', 'String', 'RegExp', 'Array',
  'Int8Array', 'Uint8Array', 'Uint8ClampedArray', 'Int16Array', 'Uint16Array',
  'Int32Array', 'Uint32Array', 'Float32Array', 'Float64Array', 'BigInt64Array', 'BigUint64Array',
  'Map', 'Set', 'WeakMap', 'WeakSet', 'ArrayBuffer', 'SharedArrayBuffer', 'DataView', 'Atomics',
  'JSON', 'Promise', 'Proxy', 'Reflect', 'Intl', 'WeakRef', 'FinalizationRegistry', 'Iterator',
  'window', 'self', 'document', 'navigator', 'location', 'history', 'screen', 'performance',
  'console', 'crypto', 'localStorage', 'sessionStorage', 'indexedDB', 'caches',
  'fetch', 'Headers', 'Request', 'Response', 'URL', 'URLSearchParams', 'FormData',
  'Blob', 'File', 'FileReader', 'TextEncoder', 'TextDecoder', 'AbortController', 'AbortSignal',
  'ReadableStream', 'WritableStream', 'TransformStream',
  'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval',
  'requestAnimationFrame', 'cancelAnimationFrame', 'queueMicrotask', 'structuredClone',
  'atob', 'btoa', 'matchMedia', 'getComputedStyle', 'alert', 'confirm', 'prompt',
  'open', 'close', 'print', 'scrollTo', 'scrollBy', 'resizeTo', 'focus', 'blur',
  'Event', 'CustomEvent', 'MouseEvent', 'KeyboardEvent', 'PointerEvent', 'TouchEvent',
  'FocusEvent', 'InputEvent', 'DragEvent', 'WheelEvent', 'ClipboardEvent', 'UIEvent',
  'AnimationEvent', 'TransitionEvent', 'MessageEvent', 'ErrorEvent', 'EventTarget',
  'Node', 'Element', 'HTMLElement', 'HTMLDivElement', 'HTMLInputElement', 'HTMLTextAreaElement',
  'HTMLSelectElement', 'HTMLButtonElement', 'HTMLFormElement', 'HTMLAnchorElement',
  'HTMLImageElement', 'HTMLCanvasElement', 'HTMLTableElement', 'SVGElement', 'Document', 'Window',
  'CSS', 'DOMParser', 'XMLSerializer', 'MutationObserver', 'ResizeObserver', 'IntersectionObserver',
  'PerformanceObserver', 'Audio', 'Image', 'Option', 'Worker', 'WebSocket', 'EventSource',
  'XMLHttpRequest', 'Notification', 'Clipboard', 'Selection', 'Range', 'DOMRect', 'Path2D',
  'CanvasRenderingContext2D', 'React', 'process', 'require', 'module', 'exports', '__DEV__'
]);

let code = '';
process.stdin.on('data', (d) => { code += d; });
process.stdin.on('end', () => {
  const sf = ts.createSourceFile('Page.tsx', code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const jsxTags = new Set();
  const topDefined = new Set();
  const runtimeIssues = [];
  const missingVarFirstLine = new Map();

  const addName = (text, target) => {
    target.add(text);
    topDefined.add(text);
  };

  const collectBinding = (name, target) => {
    if (!name) return;
    if (ts.isIdentifier(name)) { addName(name.text, target); return; }
    if (ts.isObjectBindingPattern(name) || ts.isArrayBindingPattern(name)) {
      for (const el of name.elements) {
        if (ts.isBindingElement(el)) collectBinding(el.name, target);
      }
    }
  };

  const isFunctionLikeScope = (node) => (
    ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node) || ts.isArrowFunction(node)
    || ts.isMethodDeclaration(node) || ts.isGetAccessorDeclaration(node)
    || ts.isSetAccessorDeclaration(node) || ts.isConstructorDeclaration(node)
  );

  const isBlockScope = (node) => (
    ts.isBlock(node) || ts.isForStatement(node) || ts.isForInStatement(node)
    || ts.isForOfStatement(node) || ts.isCaseBlock(node) || ts.isCatchClause(node)
  );

  // 向下穿透同函数内的子块以收集 var 声明提升，遇到嵌套函数边界立即停止。
  const collectHoistedVars = (node, fnSet) => {
    if (!node || ts.isTypeNode(node)) return;
    if (isFunctionLikeScope(node)) return;
    if (ts.isVariableDeclarationList(node) && (node.flags & (ts.NodeFlags.Let | ts.NodeFlags.Const)) === 0) {
      for (const decl of node.declarations) collectBinding(decl.name, fnSet);
    }
    ts.forEachChild(node, (child) => collectHoistedVars(child, fnSet));
  };

  // 从语句列表中提取直接属于当前块/模块作用域的声明（支持同级前向引用与提升）。
  const collectStatementsDecls = (statements, blockSet, fnSet) => {
    if (!statements) return;
    for (const stmt of statements) {
      if (ts.isImportDeclaration(stmt) && stmt.importClause && !stmt.importClause.isTypeOnly) {
        const c = stmt.importClause;
        if (c.name) addName(c.name.text, blockSet);
        if (c.namedBindings) {
          if (ts.isNamespaceImport(c.namedBindings)) addName(c.namedBindings.name.text, blockSet);
          else if (ts.isNamedImports(c.namedBindings)) {
            for (const el of c.namedBindings.elements) {
              if (!el.isTypeOnly) addName(el.name.text, blockSet);
            }
          }
        }
      } else if (ts.isVariableStatement(stmt)) {
        const isVar = (stmt.declarationList.flags & (ts.NodeFlags.Let | ts.NodeFlags.Const)) === 0;
        for (const decl of stmt.declarationList.declarations) {
          collectBinding(decl.name, isVar ? fnSet : blockSet);
        }
      } else if ((ts.isFunctionDeclaration(stmt) || ts.isClassDeclaration(stmt) || ts.isEnumDeclaration(stmt)) && stmt.name) {
        addName(stmt.name.text, blockSet);
      } else {
        // 嵌套 if/for/try/switch 内的 var 提升到当前函数/模块作用域。
        collectHoistedVars(stmt, fnSet);
      }
    }
  };

  const collectScopeDecls = (container, blockSet, fnSet) => {
    if (ts.isSourceFile(container) || ts.isBlock(container)) {
      collectStatementsDecls(container.statements, blockSet, fnSet);
      return;
    }
    if (ts.isCaseBlock(container)) {
      for (const clause of container.clauses) {
        collectStatementsDecls(clause.statements, blockSet, fnSet);
      }
      return;
    }
    if ((ts.isForStatement(container) || ts.isForInStatement(container) || ts.isForOfStatement(container))
      && container.initializer && ts.isVariableDeclarationList(container.initializer)) {
      const isVar = (container.initializer.flags & (ts.NodeFlags.Let | ts.NodeFlags.Const)) === 0;
      for (const decl of container.initializer.declarations) {
        collectBinding(decl.name, isVar ? fnSet : blockSet);
      }
      return;
    }
    if (ts.isCatchClause(container) && container.variableDeclaration) {
      collectBinding(container.variableDeclaration.name, blockSet);
      return;
    }
    if (ts.isClassExpression(container) && container.name) {
      addName(container.name.text, blockSet);
      return;
    }
    if (isFunctionLikeScope(container)) {
      if ((ts.isFunctionExpression(container) || ts.isFunctionDeclaration(container)) && container.name) {
        addName(container.name.text, blockSet);
      }
      if (container.parameters) {
        for (const param of container.parameters) collectBinding(param.name, blockSet);
      }
      if (container.body && ts.isBlock(container.body)) {
        collectStatementsDecls(container.body.statements, blockSet, fnSet);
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

  const isDefinedInChain = (name, scopes) => {
    if (GLOBALS.has(name)) return true;
    for (let i = scopes.length - 1; i >= 0; i--) {
      if (scopes[i].has(name)) return true;
    }
    return false;
  };

  const isFreeValueIdentifier = (id) => {
    const parent = id.parent;
    if (!parent) return false;
    if (ts.isPropertyAccessExpression(parent) && parent.name === id) return false;
    if (ts.isQualifiedName(parent)) return false;
    if (ts.isPropertyAssignment(parent) && parent.name === id) return false;
    if (ts.isBindingElement(parent) && (parent.name === id || parent.propertyName === id)) return false;
    if (ts.isVariableDeclaration(parent) && parent.name === id) return false;
    if (ts.isParameter(parent) && parent.name === id) return false;
    if ((ts.isFunctionDeclaration(parent) || ts.isFunctionExpression(parent)
      || ts.isClassDeclaration(parent) || ts.isClassExpression(parent)
      || ts.isEnumDeclaration(parent) || ts.isEnumMember(parent)
      || ts.isMethodDeclaration(parent) || ts.isPropertyDeclaration(parent)
      || ts.isGetAccessorDeclaration(parent) || ts.isSetAccessorDeclaration(parent))
      && parent.name === id) return false;
    if (ts.isJsxAttribute(parent) && parent.name === id) return false;
    if ((ts.isJsxOpeningElement(parent) || ts.isJsxClosingElement(parent) || ts.isJsxSelfClosingElement(parent))
      && parent.tagName === id) return false;
    if (ts.isLabeledStatement(parent) && parent.label === id) return false;
    if ((ts.isBreakStatement(parent) || ts.isContinueStatement(parent)) && parent.label === id) return false;
    if (ts.isMetaProperty(parent)) return false;
    if (ts.isTypeOfExpression(parent) && parent.expression === id) return false;
    if (ts.isExportSpecifier(parent)) {
      const exportDecl = parent.parent && parent.parent.parent;
      if (exportDecl && exportDecl.moduleSpecifier) return false;
      if (parent.propertyName && parent.name === id) return false;
    }
    return true;
  };

  const walk = (node, scopes, fnScope) => {
    if (!node) return;
    if (ts.isTypeNode(node) || ts.isInterfaceDeclaration(node) || ts.isTypeAliasDeclaration(node)
      || ts.isTypeParameterDeclaration(node) || ts.isImportDeclaration(node)) {
      return;
    }
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      let tag = node.tagName;
      while (ts.isPropertyAccessExpression(tag)) tag = tag.expression;
      if (ts.isIdentifier(tag) && /^[A-Z]/.test(tag.text)) {
        jsxTags.add(tag.text);
        checkSelectOptions(node, tag.text);
      }
    }
    if (isFunctionLikeScope(node)) {
      const local = new Set();
      collectScopeDecls(node, local, local);
      const nextScopes = [...scopes, local];
      if (node.parameters) {
        for (const p of node.parameters) {
          // 参数默认值或解构默认值中的表达式需要在当前函数作用域中检查。
          walk(p.name, nextScopes, local);
          if (p.initializer) walk(p.initializer, nextScopes, local);
        }
      }
      if (node.body) {
        if (ts.isBlock(node.body)) {
          ts.forEachChild(node.body, (child) => walk(child, nextScopes, local));
        } else {
          walk(node.body, nextScopes, local);
        }
      }
      return;
    }
    if (ts.isClassExpression(node)) {
      const local = new Set();
      collectScopeDecls(node, local, fnScope);
      const nextScopes = [...scopes, local];
      ts.forEachChild(node, (child) => walk(child, nextScopes, fnScope));
      return;
    }
    if (isBlockScope(node)) {
      const local = new Set();
      collectScopeDecls(node, local, fnScope);
      const nextScopes = [...scopes, local];
      ts.forEachChild(node, (child) => walk(child, nextScopes, fnScope));
      return;
    }
    if (ts.isIdentifier(node) && isFreeValueIdentifier(node)) {
      if (!isDefinedInChain(node.text, scopes) && !missingVarFirstLine.has(node.text)) {
        const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
        missingVarFirstLine.set(node.text, line);
      }
    }
    ts.forEachChild(node, (child) => walk(child, scopes, fnScope));
  };

  const rootScope = new Set();
  collectScopeDecls(sf, rootScope, rootScope);
  ts.forEachChild(sf, (child) => walk(child, [rootScope], rootScope));

  const missingVars = [...missingVarFirstLine.entries()]
    .map(([name, line]) => ({ name, line }))
    .sort((a, b) => a.line - b.line || a.name.localeCompare(b.name));

  process.stdout.write(JSON.stringify({
    jsx: [...jsxTags],
    defined: [...topDefined],
    runtimeIssues,
    missingVars,
  }));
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
    """用 TypeScript 官方 TSX AST 检测未导入 JSX 组件、未声明变量及高频白屏写法；工具不可用时返回 None。"""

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
    missing_jsx = sorted(jsx - defined - builtin_tags)
    missing_jsx_set = set(missing_jsx)
    runtime_issues = [str(item) for item in (payload.get("runtimeIssues") or []) if isinstance(item, str) and item.strip()]
    for entry in payload.get("missingVars") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        line = entry.get("line")
        if not isinstance(name, str) or not name or name in missing_jsx_set or name in builtin_tags:
            continue
        prefix = f"L{line} " if isinstance(line, int) and line > 0 else ""
        runtime_issues.append(
            f"{prefix}引用了未声明的变量或标识 `{name}`，运行时会抛出 ReferenceError: {name} is not defined 白屏；"
            f"请补充对应定义/import 或修正变量名。"
        )
    return missing_jsx, runtime_issues


def find_undefined_jsx_refs_ast(code: str, builtin_tags: set[str]) -> list[str] | None:
    """兼容既有调用：仅返回未导入/未定义的 JSX 组件列表。"""

    result = inspect_tsx_ast(code, builtin_tags)
    return None if result is None else result[0]
