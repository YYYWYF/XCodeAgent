import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import PlanningStopNotice, { planningStopInProgress } from '../src/renderer/src/components/AiChatPanel/components/PlanningStopNotice'

test('规划停止等待后端退出及同步时，只显示等待提示，不提前显示报错、输入框或继续', () => {
  assert.equal(planningStopInProgress({ endRequested: true, transportState: 'running' }), true)
  assert.equal(planningStopInProgress({ endRequested: true, transportState: 'reconciling' }), true)
  assert.equal(planningStopInProgress({ endRequested: false, transportState: 'idle' }, true), true)
  assert.equal(planningStopInProgress({ endRequested: true, transportState: 'idle' }), false)
  assert.equal(planningStopInProgress({ endRequested: false, transportState: 'idle' }), false)
  const markup = renderToStaticMarkup(createElement(PlanningStopNotice))
  assert.match(markup, /role="status"/)
  assert.match(markup, /aria-busy="true"/)
  assert.match(markup, /正在等待 AI 任务退出/)
  assert.doesNotMatch(markup, /role="alert"|network error|重试结束任务|继续生成|textarea|agent-error-card/)
})
