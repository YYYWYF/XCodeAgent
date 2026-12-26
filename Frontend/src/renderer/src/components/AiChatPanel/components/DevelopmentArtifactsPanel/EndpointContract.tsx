import { ArrowLeftOutlined } from '@ant-design/icons'
import { Alert, Button, Spin } from 'antd'
import { useEffect, useState, type ReactElement } from 'react'
import { readTechnicalDocument } from '../../../../service/applicationPagePlanning'
import { cx } from '../../../../utils'
import { authenticationLabel, methodClass, recordItems, stringItems, textValue, type JsonRecord } from '../DocPanel/TechnicalPlanDocPanelData'
import { EndpointInspector } from '../DocPanel/TechnicalPlanEndpointInspector'
import PageModificationEntry from './PageModificationEntry'
import './EndpointContract.less'

type Target = { apiContractId: string; endpointId: string }
type Detail = { contract: JsonRecord; endpoint: JsonRecord }
type Props = {
  workspaceRoot: string
  target: Target
  catalogLoading?: boolean
  disabledReason?: string
  onBack: () => void
  onModify: (target: Target, label: string) => Promise<void>
}

/** 只读取已确认的技术规划，保留所属分组的类型定义，禁止按名称或同名接口回退。 */
async function readContract(workspaceRoot: string, target: Target): Promise<Detail> {
  const { technicalPlan } = await readTechnicalDocument(workspaceRoot, true)
  const matches = recordItems(technicalPlan.api_contracts)
    .filter((contract) => contract.id === target.apiContractId)
    .flatMap((contract) => recordItems(contract.endpoints)
      .filter((endpoint) => endpoint.id === target.endpointId)
      .map((endpoint) => ({ contract, endpoint })))
  if (matches.length !== 1) throw new Error('已确认的技术规划中没有唯一对应的接口，请刷新产物目录。')
  return matches[0]
}

/** 开发阶段单接口下钻只替换概述，参数、请求体、响应体沿用技术规划的展示组件。 */
export default function EndpointContract({
  workspaceRoot, target, catalogLoading, disabledReason, onBack, onModify
}: Props): ReactElement {
  const { apiContractId, endpointId } = target
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ detail?: Detail; error?: string }>()
  useEffect(() => {
    let cancelled = false
    setResult(undefined)
    if (catalogLoading) return
    void readContract(workspaceRoot, { apiContractId, endpointId }).then(
      (detail) => { if (!cancelled) setResult({ detail }) },
      (error: unknown) => { if (!cancelled) setResult({ error: error instanceof Error ? error.message : String(error) }) }
    )
    return () => { cancelled = true }
  }, [workspaceRoot, apiContractId, endpointId, catalogLoading, attempt])

  const { endpoint, contract } = result?.detail || {}
  const name = textValue(endpoint?.name) || textValue(endpoint?.summary, endpointId)
  const method = textValue(endpoint?.method).toUpperCase()
  const errorCodes = stringItems(endpoint?.error_codes)
  return (
    <article className={cx('page-artifact-overview', 'endpoint-contract')} aria-label="API 契约">
      <header className={cx('endpoint-contract-nav')}>
        <Button type="text" icon={<ArrowLeftOutlined />} onClick={onBack}>返回接口</Button>
        {contract && endpoint && <>
          <span>接口 / {textValue(contract.name, apiContractId)} / {name} / API 契约</span>
          <PageModificationEntry subject="契约" disabledReason={disabledReason} onOpen={() => onModify(target, name)} />
        </>}
      </header>
      {!result ? <div className={cx('development-artifacts-placeholder')} role="status"><Spin />正在读取 API 契约…</div>
        : result.error ? <Alert type="error" showIcon message="API 契约读取失败" description={result.error}
          action={<Button onClick={() => setAttempt((value) => value + 1)}>重新读取</Button>} />
        : contract && endpoint && <>
          <h2><span aria-hidden="true">{'{ }'}</span>{name}<small>API 契约</small></h2>
          <div className={cx('endpoint-contract-path')}>
            <span className={cx('technical-plan-method', methodClass(method))}>{method}</span>
            <code>{textValue(endpoint.path)}</code>
          </div>
          <EndpointInspector contract={contract} endpoint={endpoint} overview={
            <section className={cx('technical-plan-schema-card')} aria-label="接口概述">
              <h3 className={cx('technical-plan-schema-heading')}>接口概述</h3>
              <dl>
                <dt>功能说明</dt><dd>{textValue(endpoint.summary) || '暂未填写'}</dd>
                <dt>鉴权</dt><dd>{authenticationLabel(endpoint.authentication || contract.authentication)}</dd>
                <dt>错误码</dt><dd>{errorCodes.length ? errorCodes.map((code) => <code key={code}>{code}</code>) : '未声明'}</dd>
              </dl>
            </section>
          } />
        </>}
    </article>
  )
}
