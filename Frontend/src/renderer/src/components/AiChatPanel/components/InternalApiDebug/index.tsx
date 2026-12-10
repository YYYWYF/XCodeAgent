import { FileTextOutlined } from '@ant-design/icons'
import { Alert, Button, Empty, Spin } from 'antd'
import { useEffect, useId, useMemo, useState } from 'react'
import type { DevelopmentArtifacts, DevelopmentPlanningApiContract } from '../../../../typings'
import { describeInternalApi, type InternalDebugDefinition, type InternalDebugTarget } from '../../../../service/internalApiDebug'
import { previewServiceInMaintenance } from '../../../../service/previewRuntime'
import type { DebugServiceControl } from '../../hooks/usePreviewRuntime'
import type { DebugSelectionRequest } from '../../types'
import DebugServiceLogs from '../DebugRuntime/DebugServiceLogs'
import DebugServiceStatusButton from '../DebugRuntime/DebugServiceControls'
import InternalApiRequest, { InternalApiRequestBar } from './InternalApiRequest'
import { internalDebugEndpoints, internalDebugService, internalDebugStorageKey } from './internalApiDebugModel'
import './InternalApiDebug.less'

type Props = {
  workspaceRoot: string
  contracts: DevelopmentPlanningApiContract[]
  artifacts?: DevelopmentArtifacts
  selectionRequest?: DebugSelectionRequest
  catalogLoading?: boolean
  catalogError?: string
  onCatalogRetry?: () => void
  control: DebugServiceControl
  logsOpen: boolean
  onLogsOpenChange: (open: boolean) => void
}
type DefinitionState = { key: string; value?: InternalDebugDefinition; error?: string }

/** 展示当前迭代的正式接口、共享后端维护与底部日志。 */
export default function InternalApiDebugPanel({
  workspaceRoot, contracts, artifacts, selectionRequest, catalogLoading, catalogError, onCatalogRetry,
  control, logsOpen, onLogsOpenChange
}: Props) {
  const logsId = useId()
  const [expanded, setExpanded] = useState(false)
  const [definitionState, setDefinitionState] = useState<DefinitionState>()
  const [retry, setRetry] = useState(0)
  const endpoints = useMemo(() => internalDebugEndpoints(contracts, artifacts), [contracts, artifacts])
  // 当前接口即使未开发或已有变更也展示表单，绝不替换成其他接口。
  const selected = endpoints.find((endpoint) => endpoint.key === selectionRequest?.optionKey)
  const contractId = selected?.apiContractId
  const endpointId = selected?.endpointId
  const target = useMemo<InternalDebugTarget | undefined>(() => contractId && endpointId
    ? { workspaceRoot, apiContractId: contractId, endpointId }
    : undefined, [workspaceRoot, contractId, endpointId])
  const definitionKey = JSON.stringify([target, selected?.method, selected?.path, retry])
  const detail = definitionState?.key === definitionKey ? definitionState : undefined
  const definition = detail?.value

  /** 仅接收入口指定接口的定义，目标或迭代变化时取消旧请求。 */
  useEffect(() => {
    if (!target) return
    const abort = new AbortController()
    const timeout = window.setTimeout(() => {
      setDefinitionState({ key: definitionKey, error: '读取接口定义超时，请重试。' })
      abort.abort()
    }, 15_000)
    void describeInternalApi(target, abort.signal).then((value) => {
      if (!abort.signal.aborted) setDefinitionState({ key: definitionKey, value })
    }).catch((error: unknown) => {
      if (!abort.signal.aborted) setDefinitionState({
        key: definitionKey, error: error instanceof Error ? error.message : '读取接口定义失败。'
      })
    }).finally(() => window.clearTimeout(timeout))
    return () => {
      window.clearTimeout(timeout)
      abort.abort()
    }
  }, [target, definitionKey])

  const runtime = control.snapshot?.runtime
  const service = internalDebugService(runtime)
  const canSend = Boolean(selected?.canSend && service && !control.busyLaunchLabel && control.busyStopLayer !== 'backend' &&
    !previewServiceInMaintenance(runtime, 'backend'))
  const showExpanded = logsOpen && expanded
  const endpointsError = catalogError || artifacts?.catalogError

  /** 从完成提示跳转时露出接口请求区，保留普通高度的日志面板。 */
  useEffect(() => {
    if (selectionRequest) setExpanded(false)
  }, [selectionRequest])

  /** 折回日志时保留请求组件，下次展开恢复常规高度。 */
  function toggleLogs(open: boolean): void {
    if (!open) setExpanded(false)
    onLogsOpenChange(open)
  }

  const endpointName = selected && <span className="internal-api-debug__name" title={selected.name}>{selected.name}</span>

  const serviceControls = <>
    <DebugServiceStatusButton control={control} address={service?.base} />
    <Button className="debug-runtime-utility" icon={<FileTextOutlined />}
      aria-expanded={logsOpen} aria-controls={logsOpen ? logsId : undefined}
      onClick={() => toggleLogs(!logsOpen)}>运行日志</Button>
  </>

  return <section className="internal-api-debug" aria-label="接口调试">
    <div className="internal-api-debug__workspace" hidden={showExpanded}>
      <div className="internal-api-debug__scroll">
        {target && definition
          ? <InternalApiRequest key={internalDebugStorageKey(target, definition)} endpointName={endpointName} serviceControls={serviceControls}
              target={target} definition={definition} service={service} canSend={canSend}
              unavailableReason={!selected?.canSend ? '当前接口的开发状态尚不满足发送条件，可先查看和填写请求。' : undefined} />
          : <>
              <InternalApiRequestBar endpointName={endpointName} address={selected} serviceControls={serviceControls} />
              {detail?.error ? <Alert type="error" showIcon message={detail.error}
                action={<Button size="small" onClick={() => setRetry((value) => value + 1)}>重试</Button>} />
                : catalogLoading || target ? <div className="internal-api-debug__placeholder" role="status"><Spin /> 正在读取接口定义…</div>
                : endpointsError ? <Alert type="error" showIcon message={endpointsError}
                  action={onCatalogRetry ? <Button size="small" onClick={onCatalogRetry}>重试</Button> : undefined} />
                : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={selectionRequest
                  ? '当前 API 不在接口目录中，请刷新应用产物后重新打开。'
                  : '请从当前 API 的入口打开调试。'} />}
            </>}
      </div>
    </div>
    {logsOpen && <DebugServiceLogs id={logsId} runtime={runtime} logsExpanded={showExpanded}
      onExpandedChange={setExpanded} onClose={() => toggleLogs(false)} />}
  </section>
}
