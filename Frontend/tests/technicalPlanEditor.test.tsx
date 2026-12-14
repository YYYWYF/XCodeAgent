import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { createElement } from 'react'
import { installRendererDom } from './rendererDomHarness'
import DocPanel from '../src/renderer/src/components/AiChatPanel/components/DocPanel'

test('技术规划复用原文编辑器，失败保留输入，取消撤销，成功退出，已确认只读', async (context) => {
  context.after(installRendererDom())
  let view!: ReactTestRenderer
  const sent: string[] = []
  const original = '# 技术规划\n'
  const modified = original + '## 架构'
  /** 模拟工作流传入的新版本、暂时无版本的中间帧和正式快照。 */
  function panel(digest?: string, confirmed = false) {
    return createElement(DocPanel, {
      content: original, structuredDocument: 'technical-plan', technicalSourceSha256: digest,
      technicalPlan: {
        architecture: {}, entities: [], api_contracts: [], pages: [],
        confirmation_status: confirmed ? 'confirmed' : 'pending_user_confirmation'
      },
      productPlan: { pages: [] },
      onSaveTechnicalPlan: async (markdown: string) => {
        sent.push(markdown)
        return sent.length === 2
      }
    })
  }
  /** 按真实按钮的可访问名称获取操作入口。 */
  function button(name: string) {
    const target = view.root.findAllByType('button').find(item =>
      item.props['aria-label'] === name || item.findAllByType('span').some(span => span.children.join('').replace(/\s/g, '') === name)
    )
    assert.ok(target, name)
    return target
  }
  /** 使用原文输入框模拟键盘编辑。 */
  function typeSource() {
    act(() => view.root.findByType('textarea').props.onChange({ target: { value: modified } }))
  }
  await act(async () => { view = create(panel('one')) })
  act(() => button('编辑').props.onClick())
  assert.equal(button('保存').props.disabled, true)
  typeSource()
  await act(async () => { await button('保存').props.onClick() })
  act(() => view.update(panel()))
  act(() => view.update(panel('one')))
  assert.equal(view.root.findByType('textarea').props.value, modified)
  act(() => button('取消修改').props.onClick())
  act(() => button('编辑').props.onClick())
  assert.equal(view.root.findByType('textarea').props.value, original)
  typeSource()
  await act(async () => { await button('保存').props.onClick() })
  assert.deepEqual(sent, [modified, modified])
  assert.equal(view.root.findAllByType('textarea').length, 0)
  act(() => view.update(panel('two', true)))
  act(() => button('原文').props.onClick())
  assert.equal(view.root.findByType('textarea').props.readOnly, true)
  act(() => view.unmount())
})
