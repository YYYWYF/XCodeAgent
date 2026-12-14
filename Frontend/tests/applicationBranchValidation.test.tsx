import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { ReactElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Form, type FormInstance } from 'antd'
import ApplicationForm from '../src/renderer/src/components/Welcome/ApplicationForm'
import BranchNameFeedback from '../src/renderer/src/components/BranchNameFeedback'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import type { ApplicationDraft } from '../src/renderer/src/typings'
import { validateBranchName } from '../src/renderer/src/service/repositoryBranch'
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
