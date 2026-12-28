import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { ReactElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Form, type FormInstance } from 'antd'
import ApplicationForm from '../src/renderer/src/components/Welcome/ApplicationForm'
import BranchNameFeedback from '../src/renderer/src/components/BranchNameFeedback'
import PublishBranchModal from '../src/renderer/src/components/PublishBranchModal'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import type { ApplicationDraft } from '../src/renderer/src/typings'
import { canRenameCurrentBranch, validateBranchName } from '../src/renderer/src/service/repositoryBranch'
import { installRendererDom } from './rendererDomHarness'

test('码云地址已填写但版本号为空时只保留一个校验来源', async () => {
  const restoreDom = installRendererDom()
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} })
  })
  let root: ReactTestRenderer | undefined
  let form!: FormInstance<ApplicationDraft>
  /** 使用真实字段规则与分支反馈，复现创建页同一时刻的表单状态。 */
  function Host(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    const branchName = Form.useWatch('branchName', form) ?? ''
    return <ApplicationForm form={form} initialValues={{
      ...initialApplicationDraft,
      repoUrl: 'https://gitee.com/example/project.git', branchName: ''
    }} branchValidation={{
      checking: false, error: validateBranchName(branchName) || '远端查询失败',
      existingNames: [], suggestion: undefined, retry: () => {}, validate: async () => false
    }} />
  }
  try {
    await act(async () => { root = create(<Host />) })
    await act(async () => { await assert.rejects(form.validateFields(['branchName'])) })
    assert.deepEqual(form.getFieldError('branchName'), ['请输入版本号'])
    assert.equal(root.root.findAllByType(BranchNameFeedback).length, 0, '字段已提示时不再渲染重复分支错误')
    await act(async () => {
      form.setFieldsValue({ branchName: 'v1_0' })
      await form.validateFields(['branchName'])
    })
    assert.equal(root.root.findAllByType(BranchNameFeedback).length, 1, '合法名称仍保留远端错误反馈')
    assert.match(JSON.stringify(root.toJSON()), /远端查询失败/)
  } finally {
    if (root) await act(async () => root!.unmount())
    restoreDom()
  }
})

test('当前未发布且未被派生的分支允许改名，已发布或已派生分支锁定不可改名', async () => {
  assert.equal(canRenameCurrentBranch({ branchName: 'v1_0', branches: [] }).allowed, true)
  assert.equal(
    canRenameCurrentBranch({
      branchName: 'v1_0',
      branches: [{ name: 'v1_0', createdAt: 1, lifecycle: {} as never }]
    }).allowed,
    true
  )
  const published = canRenameCurrentBranch({
    branchName: 'v1_0',
    branches: [{ name: 'v1_0', createdAt: 1, lifecycle: {} as never, gitRef: { commitSha: '1234567' } as never }]
  })
  assert.equal(published.allowed, false)
  assert.match(published.reason || '', /已成功推送发布/)

  const derived = canRenameCurrentBranch({
    branchName: 'v1_0',
    branches: [
      { name: 'v1_0', createdAt: 1, lifecycle: {} as never },
      { name: 'v1_1', createdAt: 2, baseBranch: 'v1_0', lifecycle: {} as never }
    ]
  })
  assert.equal(derived.allowed, false)
  assert.match(derived.reason || '', /已有后续迭代分支基于当前分支派生/)

  const restoreDom = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  /** 用设置态真实表单验证分支名字段在允许改名时直接展示输入框，锁定时退回只读文本。 */
  function SettingsHost({ allowed, reason }: { allowed: boolean; reason?: string }): ReactElement {
    const [form] = Form.useForm<ApplicationDraft>()
    return (
      <ApplicationForm
        form={form}
        mode="settings"
        initialValues={{ ...initialApplicationDraft, branchName: 'v1_0' }}
        branchRename={{ allowed, reason }}
      />
    )
  }
  try {
    await act(async () => { root = create(<SettingsHost allowed={true} />) })
    const branchInput = root!.root.findAll((node) => node.type === 'input' && node.props['aria-label'] === '分支名')
    assert.equal(branchInput.length, 1, '允许改名时设置页直接渲染可编辑分支名输入框，不再嵌套弹窗')
    assert.equal(branchInput[0].props.value, 'v1_0')

    await act(async () => { root!.update(<SettingsHost allowed={false} reason="当前分支已成功推送发布，不支持直接改名" />) })
    const lockedInput = root!.root.findAll((node) => node.type === 'input' && node.props['aria-label'] === '分支名')
    assert.equal(lockedInput.length, 0, '已发布或已派生分支锁定为只读展示')
    assert.match(JSON.stringify(root!.toJSON()), /当前分支已成功推送发布/)
  } finally {
    if (root) await act(async () => root!.unmount())
    restoreDom()
  }
})

test('提交推送分叉冲突时未发布分支同时提供修改分支名与删除远端分支入口', async () => {
  const restoreDom = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  const renderModal = (canRenameBranch: boolean) => (
    <PublishBranchModal
      workspaceRoot="/tmp/ws"
      isBuiltinDatabase={false}
      branchName="v1_0"
      description="首次提交"
      prefix="REQ-1 #comment feat"
      repoUrl="https://gitee.com/demo/app.git"
      branchConflict={true}
      canRenameBranch={canRenameBranch}
      localBranchNames={['v1_0']}
      generating={null}
      onStopDescriptionGeneration={() => {}}
      onDescriptionChange={() => {}}
      onPrefixChange={() => {}}
      onBranchConflictResolved={() => {}}
      onCancel={() => {}}
      onGenerate={async () => undefined}
    />
  )
  try {
    await act(async () => { root = create(renderModal(true)) })
    const branchInput = root!.root.findAll((node) => node.type === 'input' && node.props['aria-label'] === '新分支名')
    assert.equal(branchInput.length, 1, '未发布分支冲突时应在冲突卡内直接提供行内新分支名输入框，不再二次弹窗')
    const buttons = root!.root.findAllByType(Button).map((item) => String(item.props.children))
    assert.ok(buttons.includes('确认改名'))
    assert.ok(buttons.includes('删除远端分支'))

    await act(async () => { root!.update(renderModal(false)) })
    const lockedInput = root!.root.findAll((node) => node.type === 'input' && node.props['aria-label'] === '新分支名')
    assert.equal(lockedInput.length, 0, '已发布分支冲突时不展示直接改名输入框')
    const lockedButtons = root!.root.findAllByType(Button).map((item) => String(item.props.children))
    assert.ok(!lockedButtons.includes('确认改名'))
    assert.ok(lockedButtons.includes('删除远端分支'))
  } finally {
    if (root) await act(async () => root!.unmount())
    restoreDom()
  }
})
