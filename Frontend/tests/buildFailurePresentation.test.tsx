import assert from 'node:assert/strict'
import { test } from 'node:test'
import { Children, cloneElement, isValidElement } from 'react'
import { Collapse } from 'antd'
import { renderToStaticMarkup } from 'react-dom/server'
import { buildFailurePresentation } from '../src/renderer/src/shared/buildFailurePresentation'
import { taskFailureReason } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/buildExecutionPresentation'
import { BuildExecutionTaskDetails } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/BuildExecutionTaskDetails'
import { canRetryBuildTask } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/BuildTaskRetryButton'
import { canRepairBuildTask } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/buildTaskRepairEligibility'
import type { WorkflowBuildExecutionTask } from '../src/renderer/src/typings'

const task: WorkflowBuildExecutionTask = {
  id: 'page-A', owner: 'frontend', status: 'failed', failure_category: 'model_output_truncated',
  failure_reason: 'Agent did not return the required structured task_results JSON. deepseek-v4-flash 32768 tokens finish_reason=length',
  failure_detail: { execution: { current_step: 1, code_changes_verified: true, changed_files: [] } }
}

test('截断提示来自平台分类，进度与无变更结论要求正式证据', () => {
  const result = buildFailurePresentation(task)!
  assert.match(result.reason, /任务理解阶段达到输出长度上限/)
  assert.match(result.information.join(' '), /Step 1.*尚未进入代码修改阶段.*未产生业务代码修改/)
  assert.doesNotMatch(taskFailureReason(task), /task_results|deepseek|32768|finish_reason/)
  const unknown = buildFailurePresentation({ ...task, failure_detail: undefined })!
  assert.deepEqual(unknown.information, ['代码变更状态待核实'])
  const changed = buildFailurePresentation({
    ...task, failure_detail: { execution: { current_step: 3, code_changes_verified: true, changed_files: ['index.tsx'] } }
  })!
  assert.match(changed.information.join(' '), /Step 3.*已核实 1 个业务文件/)
  assert.doesNotMatch(changed.information.join(' '), /尚未进入|未产生业务/)
})

test('空响应与 JSON 结果失败分别展示，新增失败继续使用原重试资格', () => {
  for (const [category, expected] of [
    ['empty_agent_response', /未返回有效结果/],
    ['invalid_structured_response', /未能正确提交任务执行结果/],
    ['runner_protocol_error', /未能按要求完成/],
    ['model_timeout', /响应超时/],
    ['model_invocation_error', /模型服务暂时无法/],
    ['cancelled', /主动停止/]
  ] as const) {
    const candidate = { ...task, failure_category: category }
    assert.match(taskFailureReason(candidate), expected)
    assert.doesNotMatch(taskFailureReason(candidate), /达到输出长度上限|task_results|deepseek/)
  }
  for (const category of ['model_output_truncated', 'empty_agent_response', 'model_timeout', 'model_invocation_error']) {
    const candidate = { ...task, failure_category: category }
    assert.equal(canRetryBuildTask(candidate), true)
    assert.equal(canRepairBuildTask(candidate), false)
  }
})

test('实际失败详情组件显示安全原因和步骤，不增加恢复按钮', () => {
  const details = BuildExecutionTaskDetails({ task, dependencyNames: [], expanded: true })
  const collapse = Children.toArray(details.props.children).find((child) =>
    isValidElement(child) && child.type === Collapse
  )
  assert.ok(isValidElement<{ defaultActiveKey: string[] }>(collapse))
  // 展开真实组件已有的执行信息面板，SSR 默认折叠时不会渲染其中的详情。
  const markup = renderToStaticMarkup(cloneElement(collapse, { defaultActiveKey: ['metadata'] }))
  assert.match(markup, /任务执行未完成/)
  assert.match(markup, /模型在任务理解阶段达到输出长度上限/)
  assert.match(markup, /Step 1/)
  assert.match(markup, /未产生业务代码修改/)
  assert.doesNotMatch(markup, /task_results|strict_schema|finish_reason|32768|deepseek/)
  assert.doesNotMatch(markup, /继续原操作|切换模型/)
})
