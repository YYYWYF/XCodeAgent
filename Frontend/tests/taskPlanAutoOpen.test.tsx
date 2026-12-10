import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, type ComponentProps } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { installRendererDom } from './rendererDomHarness'

test('页面与接口生成后打开当前草稿一次，刷新不重开，新版本仍须打开确认', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  try {
    for (const subject of ['页面', '接口'] as const) {
      const opened: string[] = []
      const flow: ComponentProps<typeof PageDevelopmentFlow>['flow'] = {
        stage: 'planning', status: 'awaiting_confirmation', action: 'confirm',
        confirmation: {
          taskPlan: { reviewTasks: [] },
          draftIdentity: { planningRunId: 'plan', draftDigest: 'first' }
        }
      }
      const props: ComponentProps<typeof PageDevelopmentFlow> = {
        subject, flow,
        processTarget: { workspaceRoot: '/workspace', type: subject === '页面' ? 'page' : 'endpoint',
          targetId: 'orders', ...(subject === '接口' ? { apiContractId: 'sales' } : {}) },
        onAction: () => { opened.push('first') }
      }
      await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
        ...props, runtime: { stage: 'planning' }
      })) })
      assert.deepEqual(opened, [], '生成期间不能打开旧计划')
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, submitting: true })))
      assert.deepEqual(opened, [], '等生成请求收尾后再打开')
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, props)))
      assert.deepEqual(opened, ['first'])
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, {
        ...props, flow: { ...flow }, onAction: () => { opened.push('refresh') }
      })))
      assert.deepEqual(opened, ['first'], '关闭标签或父组件刷新不能重复弹开')
      const revised = { ...flow, confirmation: { ...flow.confirmation!,
        draftIdentity: { planningRunId: 'plan', draftDigest: 'revised' } } }
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, {
        ...props, flow: revised, disabledReason: '其他任务运行中'
      })))
      assert.deepEqual(opened, ['first'])
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, {
        ...props, flow: revised, onAction: () => { opened.push('revised') }
      })))
      assert.deepEqual(opened, ['first', 'revised'])
      for (const otherFlow of [
        { ...revised, status: 'needs_regeneration' as const, action: 'regenerate' as const },
        { ...revised, status: 'ready' as const, action: 'continue_build' as const },
        { ...revised, confirmation: undefined }
      ]) {
        await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, flow: otherFlow })))
      }
      assert.deepEqual(opened, ['first', 'revised'], '自动展示不能触发重新生成或开发')
      await act(async () => mounted!.unmount())
      mounted = undefined
    }
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})
