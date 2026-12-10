import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import PageArtifactDescription from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactDescription'

test('页面说明使用真实用途和信息项，主要功能行没有图标，不增加验收或技术区域', () => {
  const page = {
    goal: '在当前页查看订单并了解处理进度。',
    informationItems: [
      { id: 'list', label: '订单列表', description: '展示订单编号和状态。' },
      { id: 'detail', label: '订单详情', description: '展示选中订单的详细内容。' },
      { id: 'feedback', label: '查询提示', description: '没有订单时显示暂无订单。' }
    ]
  }
  const html = renderToStaticMarkup(createElement(PageArtifactDescription, { page }))
  for (const label of ['页面说明', '页面用途', '主要功能', page.goal,
    ...page.informationItems.flatMap((item) => [item.label, item.description])]) {
    assert.ok(html.includes(label), label)
  }
  assert.equal((html.match(/<dt>/g) || []).length, 3)
  assert.ok(html.indexOf('订单列表') < html.indexOf('订单详情'))
  const functions = html.slice(html.indexOf('<dl'), html.indexOf('</dl>'))
  assert.doesNotMatch(functions, /anticon|<svg|<img/)
  assert.doesNotMatch(html, /验收|关联接口|页头|页脚|API|JSON/)
})

test('缺少用途或功能说明时明确展示未记录，不推断页面能力', () => {
  const empty = renderToStaticMarkup(createElement(PageArtifactDescription, {
    page: { goal: '', informationItems: [] }
  }))
  assert.match(empty, /暂未记录页面用途/)
  assert.match(empty, /暂未记录主要功能/)
  assert.doesNotMatch(empty, /<dt>/)
  const missingDescription = renderToStaticMarkup(createElement(PageArtifactDescription, {
    page: { goal: '查看订单', informationItems: [{ id: 'orders', label: '订单列表', description: '' }] }
  }))
  assert.match(missingDescription, /暂未记录功能说明/)
})
