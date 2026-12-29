import assert from 'node:assert/strict'
import { test } from 'node:test'
import { useState, type ReactElement } from 'react'
import { act, create, type ReactTestRenderer, type ReactTestInstance } from 'react-test-renderer'
import { Form, Popover, Tooltip, type FormInstance } from 'antd'
import RequirementDescriptionEditor from '../src/renderer/src/components/RequirementDescriptionEditor'
import {
  FULL_REQUIREMENTS_TEMPLATE,
  MAX_REQUIREMENT_DESCRIPTION_LENGTH,
  PAGE_REQUIREMENTS_TEMPLATE,
  WARN_REQUIREMENT_DESCRIPTION_LENGTH
} from '../src/renderer/src/constants/applicationRequirements'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import { buildApplicationSchema } from '../src/renderer/src/components/Welcome/utils'
import type { ApplicationDraft } from '../src/renderer/src/typings'

/** 按可见文本或无文字按钮的无障碍名称定位并触发操作。 */
function click(root: ReactTestRenderer, label: string): void {
  const buttons = root.root.findAllByType('button').filter((node) =>
    node.children.join('') === label || node.props['aria-label'] === label)
  assert.equal(buttons.length, 1, `应存在唯一可见按钮：${label}`)
  act(() => buttons[0].props.onClick())
}

/** 读取主输入框或放大编辑框，保留真实组件的受控更新链路。 */
function input(root: ReactTestRenderer, expanded = false): ReactTestInstance {
  return root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === (expanded ? '放大编辑需求内容' : '应用需求描述'))!
}

/** 按浮层标题定位确认和取消操作。 */
function modal(root: ReactTestRenderer, title: string): ReactTestInstance {
  return root.root.findAllByType('section').find((node) => node.props.title === title)!
}

test('受控编辑器支持安全插入、连续页面、常驻指引及可取消的放大编辑', () => {
  let root!: ReactTestRenderer
  let setExternal!: (value: string) => void
  /** 由父组件持有唯一正式需求值，测试所有编辑操作的回填。 */
  function Host(): ReactElement {
    const [value, setValue] = useState('')
    setExternal = setValue
    return <RequirementDescriptionEditor value={value} onChange={setValue} />
  }
  act(() => { root = create(<Host />) })
  try {
    click(root, '插入需求模板')
    assert.equal(input(root).props.value, FULL_REQUIREMENTS_TEMPLATE)
    act(() => input(root).props.onChange({ target: { value: '用户需求\n\n\n' } }))
    click(root, '插入需求模板')
    assert.equal(input(root).props.value, '用户需求\n\n\n')
    click(root, '取消')
    assert.equal(input(root).props.value, '用户需求\n\n\n')
    click(root, '插入需求模板')
    click(root, '追加模板')
    assert.equal(input(root).props.value, `用户需求\n\n\n${FULL_REQUIREMENTS_TEMPLATE}`)
    click(root, '插入需求模板')
    click(root, '替换内容')
    assert.equal(input(root).props.value, FULL_REQUIREMENTS_TEMPLATE)
    click(root, '+ 添加页面')
    click(root, '+ 添加页面')
    const pages = `${FULL_REQUIREMENTS_TEMPLATE}\n\n${PAGE_REQUIREMENTS_TEMPLATE}\n\n${PAGE_REQUIREMENTS_TEMPLATE}`
    assert.equal(input(root).props.value, pages)
    const guide = root.root.findByType(Popover)
    assert.deepEqual(guide.props.trigger, ['hover', 'focus'])
    assert.ok(guide.props.content)
    assert.equal(guide.findByType('button').props.onClick, undefined)
    const operationHints = root.root.findAllByType(Tooltip)
    assert.equal(operationHints.length, 2)
    assert.match(operationHints[0].props.title, /追加或替换/)
    assert.match(operationHints[1].props.title, /保留已填写/)
    assert.equal(input(root).props.value, pages)
    const expandButton = root.root.findAllByType('button').find((node) => node.props['aria-label'] === '放大编辑')!
    assert.equal(expandButton.children.length, 0, '放大编辑使用纯图标，不占用按钮文案空间')
    assert.equal(expandButton.props.title, '放大编辑')
    click(root, '放大编辑')
    act(() => input(root, true).props.onChange({ target: { value: '未确认内容' } }))
    assert.equal(input(root).props.value, pages)
    act(() => modal(root, '放大编辑应用需求描述').props.onCancel())
    assert.equal(input(root).props.value, pages)
    click(root, '放大编辑')
    act(() => input(root, true).props.onChange({ target: { value: '最终需求' } }))
    // 放大弹窗内的操作只更新临时草稿，确认前不得泄漏到正式值。
    const expanded = modal(root, '放大编辑应用需求描述')
    act(() => expanded.findAllByType('button').find((node) => node.children.join('') === '插入需求模板')!.props.onClick())
    click(root, '取消')
    assert.equal(input(root, true).props.value, '最终需求')
    act(() => expanded.findAllByType('button').find((node) => node.children.join('') === '插入需求模板')!.props.onClick())
    click(root, '追加模板')
    assert.equal(input(root, true).props.value, `最终需求\n\n${FULL_REQUIREMENTS_TEMPLATE}`)
    assert.equal(input(root).props.value, pages)
    act(() => input(root, true).props.onChange({ target: { value: '最终需求' } }))
    act(() => expanded.findAllByType('button').find((node) => node.children.join('') === '+ 添加页面')!.props.onClick())
    assert.equal(input(root).props.value, pages)
    assert.equal(input(root, true).props.value, `最终需求\n\n${PAGE_REQUIREMENTS_TEMPLATE}`)
    act(() => modal(root, '放大编辑应用需求描述').props.onOk())
    assert.equal(input(root).props.value, `最终需求\n\n${PAGE_REQUIREMENTS_TEMPLATE}`)
    act(() => setExternal('父层更新'))
    assert.equal(input(root).props.value, '父层更新')
    for (const button of root.root.findAllByType('button')) assert.equal(button.props.type, 'button')
  } finally { act(() => root.unmount()) }
})

test('只读与禁用模式隐藏全部操作，且不能通过输入回调修改内容', () => {
  for (const props of [{ readOnly: true }, { disabled: true }]) {
    let changes = 0, root!: ReactTestRenderer
    act(() => { root = create(<RequirementDescriptionEditor value="原需求" {...props} onChange={() => { changes++ }} />) })
    try {
      assert.equal(root.root.findAllByType('button').length, 0)
      act(() => input(root).props.onChange({ target: { value: '改动' } }))
      assert.equal(changes, 0)
      assert.equal(input(root).props.value, '原需求')
      assert.equal(input(root).props.readOnly, !!props.readOnly)
      assert.equal(input(root).props.disabled, !!props.disabled)
    } finally { act(() => root.unmount()) }
  }
})

test('真实 Form.Item 保持必填校验并将最终需求交给现有创建配置转换', async () => {
  let form!: FormInstance<ApplicationDraft>, root!: ReactTestRenderer
  const previousWindow = globalThis.window
  // Ant Design 的响应式订阅需要 matchMedia；测试不模拟 Form 存储或校验。
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} })
  } })
  /** 按创建页相同方式将编辑器注册到 senario 字段。 */
  function FormHost(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    return <Form form={form} initialValues={{ ...initialApplicationDraft, senario: '' }}>
      <Form.Item name="senario" rules={[{ required: true, whitespace: true, message: '请输入应用需求描述' }]}>
        <RequirementDescriptionEditor />
      </Form.Item>
    </Form>
  }
  try {
    await act(async () => { root = create(<FormHost />) })
    await act(async () => { await assert.rejects(form.validateFields(['senario'])) })
    act(() => input(root).props.onChange({ target: { value: '   ' } }))
    await act(async () => { await assert.rejects(form.validateFields(['senario'])) })
    click(root, '插入需求模板')
    click(root, '放大编辑')
    act(() => input(root, true).props.onChange({ target: { value: '创建时提交的最终需求' } }))
    act(() => modal(root, '放大编辑应用需求描述').props.onOk())
    await act(async () => { await form.validateFields(['senario']) })
    assert.equal(form.getFieldValue('senario'), '创建时提交的最终需求')
    assert.equal(buildApplicationSchema({ ...initialApplicationDraft, ...form.getFieldsValue(true) }).senario, '创建时提交的最终需求')
    act(() => form.setFieldsValue({ senario: '父表单回填' }))
    assert.equal(input(root).props.value, '父表单回填')
  } finally {
    act(() => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: previousWindow })
  }
})

test('需求输入框实时计数、12,000 字温和提醒与 20,000 字硬上限在主框和放大弹窗同步生效', () => {
  let root!: ReactTestRenderer
  let setExternal!: (value: string) => void
  /** 受控承载编辑器，覆盖手动输入、超限截断与外部超长回填删减。 */
  function Host(): ReactElement {
    const [value, setValue] = useState('')
    setExternal = setValue
    return <RequirementDescriptionEditor value={value} onChange={setValue} />
  }
  act(() => { root = create(<Host />) })
  try {
    assert.equal(input(root).props.maxLength, MAX_REQUIREMENT_DESCRIPTION_LENGTH)
    const countText = (): string => root.root.findAllByType('span')
      .find((node) => String(node.props.className).includes('requirement-editor-count'))!.children.join('')
    assert.equal(countText(), '0 / 20,000 字')
    assert.equal(root.root.findAll((node) => String(node.props.className).includes('requirement-editor-length-hint')).length, 0)

    // 达到 12,000 字提醒阈值时展示温和提示，不阻断继续编辑。
    act(() => input(root).props.onChange({ target: { value: '需'.repeat(WARN_REQUIREMENT_DESCRIPTION_LENGTH) } }))
    assert.equal(countText(), '12,000 / 20,000 字')
    const warnHint = root.root.find((node) => String(node.props.className).includes('requirement-editor-length-hint'))
    assert.equal(warnHint.props.role, 'status')
    assert.match(warnHint.children.join(''), /PRD 文档/)

    // 超出 20,000 字的输入与追加模板都会被截断至 20,000 字上限。
    act(() => input(root).props.onChange({ target: { value: '需'.repeat(MAX_REQUIREMENT_DESCRIPTION_LENGTH + 500) } }))
    assert.equal(input(root).props.value.length, MAX_REQUIREMENT_DESCRIPTION_LENGTH)
    assert.equal(countText(), '20,000 / 20,000 字')
    click(root, '+ 添加页面')
    assert.equal(input(root).props.value.length, MAX_REQUIREMENT_DESCRIPTION_LENGTH)

    // 放大编辑弹窗同样施加 20,000 字硬上限并实时显示计数。
    click(root, '放大编辑')
    assert.equal(input(root, true).props.maxLength, MAX_REQUIREMENT_DESCRIPTION_LENGTH)
    act(() => input(root, true).props.onChange({ target: { value: '改'.repeat(MAX_REQUIREMENT_DESCRIPTION_LENGTH + 80) } }))
    assert.equal(input(root, true).props.value.length, MAX_REQUIREMENT_DESCRIPTION_LENGTH)
    act(() => modal(root, '放大编辑应用需求描述').props.onCancel())

    // 外部回填若超出 20,000 字，展示错误提醒并允许用户平滑删减。
    act(() => setExternal('超'.repeat(MAX_REQUIREMENT_DESCRIPTION_LENGTH + 20)))
    assert.equal(countText(), '20,020 / 20,000 字')
    const errorHint = root.root.findByProps({ role: 'alert' })
    assert.match(errorHint.children.join(''), /超过 20,000 字上限/)
    act(() => input(root).props.onChange({ target: { value: '超'.repeat(MAX_REQUIREMENT_DESCRIPTION_LENGTH + 5) } }))
    assert.equal(input(root).props.value.length, MAX_REQUIREMENT_DESCRIPTION_LENGTH + 5, '删减超长内容时不应强行跳切')
  } finally {
    act(() => root.unmount())
  }
})
