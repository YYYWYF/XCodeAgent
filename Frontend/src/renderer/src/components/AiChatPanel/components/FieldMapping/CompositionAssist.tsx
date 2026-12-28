import { Alert, Button, Input, Space } from 'antd'
import { useEffect, useRef, useState, type ReactElement } from 'react'
import { requestComposition, type CompositionContext } from '../../../../service/endpointDesigns'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { hasRules } from './CompositionRules'

/** 建议与本次资源及原文绑定，切换接口或修改依据时取消请求，避免覆盖用户的最新编辑。 */
export default function CompositionAssist({ context, source, disabled, onApply }: {
  context: CompositionContext
  source: SourceChoice
  disabled: boolean
  onApply: (rules: string) => void
}): ReactElement {
  const [feedback, setFeedback] = useState('')
  const [question, setQuestion] = useState('')
  const [error, setError] = useState('')
  const [proposal, setProposal] = useState('')
  const [loading, setLoading] = useState(false)
  const pending = useRef<AbortController>()
  useEffect(() => () => pending.current?.abort(), [])

  /** 将回复连同上轮问题交给编排助手，生成结果只在用户采用后进入编辑区。 */
  async function generate(): Promise<void> {
    if (disabled || pending.current) return
    const controller = new AbortController()
    pending.current = controller
    setLoading(true)
    setError('')
    try {
      const result = await requestComposition(context, source, feedback.trim(), question, controller.signal)
      if (controller.signal.aborted) return
      setQuestion(result.question || '')
      setProposal(result.rules || '')
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '生成编排逻辑失败，请重试。')
    } finally {
      pending.current = undefined
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  return <div className="binding-composition-assist">
    {question && <Alert type="warning" showIcon message="请补充编排信息" description={question} />}
    {error && <Alert type="error" showIcon message={error} />}
    {proposal ? <>
      <strong>AI 编排建议</strong>
      <div className="binding-composition-proposal">{proposal}</div>
      <Space>
        <Button type="primary" disabled={disabled} onClick={() => onApply(proposal)}>采用建议</Button>
        <Button onClick={() => setProposal('')}>放弃建议</Button>
      </Space>
    </> : <>
      <Input.TextArea aria-label="编排要求" placeholder="补充编排要求（选填），如先查商品，再按编码查询库存"
        value={feedback} maxLength={4000} autoSize={{ minRows: 2, maxRows: 6 }} disabled={disabled || loading}
        onChange={event => setFeedback(event.target.value)} />
      <Button type="primary" loading={loading} disabled={disabled || (!!question && !feedback.trim())}
        onClick={() => void generate()}>{hasRules(source.rules || '') ? 'AI 修改编排逻辑' : 'AI 生成编排逻辑'}</Button>
    </>}
  </div>
}
