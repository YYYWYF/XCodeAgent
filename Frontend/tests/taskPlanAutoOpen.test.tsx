import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, type ComponentProps } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { installRendererDom } from './rendererDomHarness'

test('页面和接口的生成、刷新和修订均不打开右栏也不执行，只有显式点击触发各自动作', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  try {
    for (const subject of ['页面', '接口'] as const) {
      const actions: string[] = []
      const flow: ComponentProps<typeof PageDevelopmentFlow>['flow'] = {
        stage: 'planning', status: 'awaiting_confirmation', action: 'confirm',
        confirmation: {
          taskPlan: { reviewTasks: Array.from({ length: 8 }, (_, i) => ({
            id: String(i), title: '开发项' + i, description: '处理分页', status: 'pending'
          })) },
          draftIdentity: { planningRunId: 'plan', draftDigest: 'first' }
        }
      }
      const props: ComponentProps<typeof PageDevelopmentFlow> = {
        subject, flow,
        processTarget: { workspaceRoot: '/workspace', type: subject === '页面' ? 'page' : 'endpoint',
          targetId: 'orders', ...(subject === '接口' ? { apiContractId: 'sales' } : {}) },
        planControls: { refreshing: false, onAdjust: () => actions.push('adjust'), onRegenerate: () => actions.push('regenerate'), reload: () => undefined },
        onAction: () => actions.push('confirm')
      }
      /** 从最新渲染结果定位原生操作，检查禁用状态和实际点击。 */
      const button = (label: string) => mounted!.root.findAllByType('button').find((node) =>
        node.children.some((child) => typeof child === 'object' && child.children.includes(label)))!
      await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
        ...props, runtime: { stage: 'planning' }
      })) })
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, submitting: true })))
      assert.ok(button('确认并执行任务').props.disabled)
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, props)))
      assert.deepEqual(actions, [])
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /开发项7/)
      await act(async () => button('查看其余 2 个任务').props.onClick())
      assert.match(JSON.stringify(mounted!.toJSON()), /开发项7/)
      await act(async () => button('AI调整任务').props.onClick())
      assert.deepEqual(actions, ['adjust'])
      const issue = { stage: 'planning' as const, message: '正式基线发生变化', confirmationDigest: 'first' }
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, issue })))
      assert.match(JSON.stringify(mounted!.toJSON()), /正式基线发生变化/)
      const revised = { ...flow, confirmation: { ...flow.confirmation!,
        draftIdentity: { planningRunId: 'plan', draftDigest: 'revised' } } }
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, flow: revised, issue })))
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /正式基线发生变化/)
      assert.deepEqual(actions, ['adjust'])
      await act(async () => button('确认并执行任务').props.onClick())
      assert.deepEqual(actions, ['adjust', 'confirm'])
      for (const constraints of [
        { disabledReason: '其他任务运行中' },
        { flow: { ...flow, confirmation: undefined } },
        { planControls: { ...props.planControls!, refreshing: true } },
        { planControls: { ...props.planControls!, error: '概览读取失败' } }
      ]) {
        await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, ...constraints })))
        assert.ok(button('确认并执行任务').props.disabled)
      }
      await act(async () => mounted!.unmount())
      mounted = undefined
    }
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})
