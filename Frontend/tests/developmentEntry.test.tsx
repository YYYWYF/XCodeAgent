import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { phaseEntryRightPanelLayout } from '../src/renderer/src/components/AiChatPanel/hooks/useAssistantPreviewLayout'
import { useDevelopmentArtifactDetail } from '../src/renderer/src/components/AiChatPanel/hooks/useDevelopmentArtifactDetail'
import type { DevelopmentPlanningApiContract, DevelopmentPlanningPageOption } from '../src/renderer/src/typings'

test('进入开发时显示应用产物，目录空时不选，优先首个页面，其次首个接口，刷新保留手动选择', async () => {
  assert.equal(phaseEntryRightPanelLayout('development', 'hidden'), 'split')
  const orders = { key: 'orders', pageId: 'orders', label: '订单', path: '/orders', purpose: '', designed: false }
  const detail = { ...orders, key: 'detail', pageId: 'detail', label: '详情', path: '/detail' }
  const apiContracts: DevelopmentPlanningApiContract[] = [
    { id: 'empty', label: '/empty', endpoints: [] },
    { id: '/orders', label: '/orders', endpoints: [
      { apiContractId: 'orders', id: 'list', method: 'GET', path: '/orders/list', summary: '' },
      { apiContractId: 'orders', id: 'get', method: 'GET', path: '/orders/get', summary: '' }
    ] }
  ]
  let result!: ReturnType<typeof useDevelopmentArtifactDetail>
  let root: ReactTestRenderer | undefined
  /** 模拟目录分批到达，使用与工作台相同的选择逻辑。 */
  function Probe(props: { pages: DevelopmentPlanningPageOption[]; apiContracts: DevelopmentPlanningApiContract[] }): null {
    result = useDevelopmentArtifactDetail({ applicationId: 'app', ...props,
      setRightPanel: () => undefined, setRightPanelLayout: () => undefined })
    return null
  }
  try {
    await act(async () => { root = create(createElement(Probe, { pages: [], apiContracts: [] })) })
    assert.equal(result.artifactOutlineProps.selectedPageId, '')
    assert.equal(result.artifactOutlineProps.selectedApiEndpointKey, '')
    assert.equal(result.artifactOutlineProps.selectedEntityId, '')
    assert.equal(result.artifactOutlineProps.selectedDocumentKey, undefined)
    await act(async () => root!.update(createElement(Probe, { pages: [], apiContracts })))
    assert.deepEqual(result.apiTarget, { apiContractId: 'orders', endpointId: 'list' })
    await act(async () => root!.update(createElement(Probe, { pages: [orders, detail], apiContracts })))
    assert.equal(result.artifactOutlineProps.selectedPageId, 'orders')
    assert.equal(result.apiTarget, undefined)
    await act(async () => result.artifactOutlineProps.onPageSelect(detail))
    await act(async () => root!.update(createElement(Probe, { pages: [orders, detail], apiContracts })))
    assert.equal(result.artifactOutlineProps.selectedPageId, 'detail')
  } finally {
    await act(async () => root?.unmount())
  }
})
