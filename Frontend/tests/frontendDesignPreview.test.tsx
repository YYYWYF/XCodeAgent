import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import MarkdownContent from '../src/renderer/src/components/MarkdownContent/MarkdownContent'
import FrontendDesignPreview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/FrontendDesignPreview'
import { frontendDesignPreview } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/frontendDesignPreviewContent'

test('页面开发提供查看详细设计入口', () => {
  const html = renderToStaticMarkup(createElement(FrontendDesignPreview, { workspaceRoot: '/workspace', pending: true }))
  assert.match(html, /查看详细设计/)
})

test('前端详细设计预览保留内嵌技术标题、状态表和流程，隐藏平台元数据', () => {
  const markdown = `# Frontend Implementation Design
## Shared Module: asset-summary-cards
### Files
| Path | Action | Responsibility |
| --- | --- | --- |
| frontend/src/components/Cards.tsx | add | 资产汇总卡片 |
## Page: employees
### Technical Decisions
#### 查询归属
使用受控分页。
### State and Data Flow
| 状态 | 所有者 |
| --- | --- |
| query | 页面 |

筛选事件 → query → 列表

\`\`\`mermaid
flowchart LR
A --> B
\`\`\`

<!-- frontend-design: Input Fingerprint
internal-page-fingerprint
-->
<!-- frontend-design: Exports
internal-legacy-symbol
-->`
  const html = renderToStaticMarkup(createElement(MarkdownContent, { content: frontendDesignPreview(markdown) }))
  assert.match(html, /<h1>前端详细设计<\/h1>/)
  assert.match(html, /<h2>公共模块：asset-summary-cards<\/h2>/)
  assert.match(html, /<th>文件职责<\/th>/)
  assert.match(html, /<h4>查询归属<\/h4>/)
  assert.match(html, /<table>[\s\S]*所有者/)
  assert.match(html, /筛选事件 → query → 列表/)
  assert.match(html, /flowchart LR/)
  assert.doesNotMatch(html, /frontend-design:|internal-page-fingerprint|internal-legacy-symbol/)
})

test('历史详细设计预览隐藏旧章节，保留后续页面与设计内容', () => {
  const markdown = `## 页面：orders
### 直接引用
| private-source | private-target |
### Exports
| path | private-symbol |
### 技术决策
保留现有查询。
### 输入指纹（Input Fingerprint）
legacy-secret-fingerprint
## Page: customers
### Verification
核对状态归属。`
  const result = frontendDesignPreview(markdown)
  assert.match(result, /保留现有查询。/)
  assert.match(result, /## 页面：customers\n### 验证\n核对状态归属。/)
  assert.doesNotMatch(result, /private-|legacy-secret-fingerprint|直接引用|Exports/)
})
