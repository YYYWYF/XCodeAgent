import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import InternalApiDebugPanel from '../src/renderer/src/components/AiChatPanel/components/InternalApiDebug'
import { internalDebugEndpoints } from '../src/renderer/src/components/AiChatPanel/components/InternalApiDebug/internalApiDebugModel'
import type { DebugServiceControl } from '../src/renderer/src/components/AiChatPanel/hooks/usePreviewRuntime'
import type { DevelopmentArtifacts, DevelopmentPlanningApiContract } from '../src/renderer/src/typings'

const contracts: DevelopmentPlanningApiContract[] = [{
  id: 'articles', label: '文章', endpoints: [
    { id: 'list', name: '文章列表', method: 'GET', path: '/api/articles', summary: '' },
    { id: 'detail', name: '文章详情', method: 'GET', path: '/api/articles/{id}', summary: '' }
  ]
}]

/** 当前接口未完成、有变更或缺少状态时，仍显示自身名称与路径，不切到已完成的其他接口。 */
function checkCurrentEndpoint(progress?: DevelopmentArtifacts['endpoints'][string][string], deleted = false): void {
  const artifacts: DevelopmentArtifacts = { pages: {}, entities: {}, endpoints: { articles: {
    list: { initialDevelopmentStatus: 'completed', changeStatus: 'unchanged' },
    ...(progress ? { detail: progress } : {})
  } } }
  const currentContracts = contracts.map((contract) => ({ ...contract, endpoints: contract.endpoints.map((endpoint) =>
    endpoint.id === 'detail' && deleted ? { ...endpoint, changeStatus: 'deleted' as const } : endpoint) }))
  const endpoints = internalDebugEndpoints(currentContracts, artifacts)
  assert.equal(endpoints.find((item) => item.endpointId === 'detail')?.canSend, false)
  assert.equal(endpoints.find((item) => item.endpointId === 'list')?.canSend, true)
  /** 只读渲染不启动或发送请求。 */
  const noop = (): void => {}
  const control: DebugServiceControl = {
    open: false, setOpen: noop, busy: false, error: '', blockedReason: '',
    onRestart: noop, onStop: noop, onDiagnose: noop, onRestartBackend: noop, onDiagnoseBackend: noop
  }
  const html = renderToStaticMarkup(createElement(InternalApiDebugPanel, {
    workspaceRoot: '/workspace', contracts: currentContracts, artifacts, control, logsOpen: false, onLogsOpenChange: noop,
    selectionRequest: { scope: 'workspace', requestKey: 'detail', optionKey: JSON.stringify(['articles', 'detail']) }
  }))
  assert.match(html, /文章详情/)
  assert.match(html, /\/api\/articles\/\{id\}/)
  assert.match(html, /正在读取接口定义/)
  assert.doesNotMatch(html, /文章列表|role="combobox"|暂不可调试/)
}

checkCurrentEndpoint()
checkCurrentEndpoint({ initialDevelopmentStatus: 'pending', changeStatus: 'unchanged' })
checkCurrentEndpoint({ initialDevelopmentStatus: 'completed', changeStatus: 'changed' })
checkCurrentEndpoint({ initialDevelopmentStatus: 'completed', changeStatus: 'changed' }, true)
