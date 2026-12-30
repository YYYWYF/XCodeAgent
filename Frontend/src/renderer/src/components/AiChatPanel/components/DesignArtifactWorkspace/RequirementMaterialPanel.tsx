import { CheckOutlined, CopyOutlined } from '@ant-design/icons'
import { Alert, Button, Empty, Spin, message } from 'antd'
import type { ReactElement } from 'react'
import { useEffect, useRef, useState } from 'react'
import { readRequirementMaterial, type RequirementMaterialContent } from '../../../../service/requirementMaterials'
import MarkdownContent from '../../../MarkdownContent/MarkdownContent'
import { extractScreenshotDetails } from '../../../RequirementDescriptionEditor/screenshotEvidenceDetails'
import { cx } from '../../../../utils'
import MaterialHtmlPreview from './MaterialHtmlPreview'

type Props = { applicationId: string; workspaceRoot?: string; materialId: string }
type MaterialViewTab = 'recognition' | 'preview' | 'original'

/** 按材料类型返回「原始内容」Tab 的清晰标签。 */
function originalTabLabel(kind: RequirementMaterialContent['kind']): string {
  if (kind === 'html') return 'HTML 源码'
  if (kind === 'image') return '原图'
  return '文档原文'
}

/** 渲染新建应用同款的可读识别结果卡片（润色摘要、视觉说明及截图结构化明细）。 */
function RecognitionResultView({ material }: { material: RequirementMaterialContent }): ReactElement {
  const summary = (material.observations || (material.kind === 'image' ? material.extractedText : '') || '').trim()
  const visualNotes = (material.visualNotes || '').trim()
  const details = material.kind === 'image' ? extractScreenshotDetails(material.recognition) : undefined
  const hasStructured = Boolean(
    details && (
      details.visibleInformation.length ||
      details.visibleControls.length ||
      details.modules.length ||
      details.entities.length ||
      details.businessFlows.length ||
      details.acceptanceCriteria.length
    )
  )
  if (!summary && !visualNotes && !material.pageName && !hasStructured) {
    return <Empty description="暂无识别结果" />
  }
  return (
    <div className={cx('requirement-material-recognition-view')}>
      {material.pageName ? (
        <div className={cx('requirement-material-summary-card')}>
          <h4>参考页面名</h4>
          <p>{material.pageName}</p>
        </div>
      ) : null}
      {summary ? (
        <div className={cx('requirement-material-summary-card')}>
          <h4>识别结果</h4>
          <p>{summary}</p>
        </div>
      ) : null}
      {visualNotes ? (
        <div className={cx('requirement-material-summary-card')}>
          <h4>视觉与布局说明</h4>
          <p>{visualNotes}</p>
        </div>
      ) : null}
      {hasStructured && details ? (
        <div className={cx('requirement-material-summary-card')}>
          <h4>界面与业务明细</h4>
          <div className={cx('requirement-material-detail-list')}>
            {details.visibleInformation.length ? (
              <p><strong>可见信息项：</strong>{details.visibleInformation.join('、')}</p>
            ) : null}
            {details.visibleControls.length ? (
              <p><strong>可见控件与操作：</strong>{details.visibleControls.join('、')}</p>
            ) : null}
            {details.modules.length ? (
              <p><strong>功能模块：</strong>{details.modules.join('；')}</p>
            ) : null}
            {details.entities.length ? (
              <p><strong>业务对象：</strong>{details.entities.join('；')}</p>
            ) : null}
            {details.businessFlows.length ? (
              <p><strong>业务流程：</strong>{details.businessFlows.join('；')}</p>
            ) : null}
            {details.acceptanceCriteria.length ? (
              <p><strong>验收要点：</strong>{details.acceptanceCriteria.join('；')}</p>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  )
}

/** 读取真实材料并按「识别结果 / 原始内容」双 Tab 清晰展示；切换材料重置选中 Tab，不触发生成或改绑。 */
export default function RequirementMaterialPanel({ applicationId, workspaceRoot, materialId }: Props): ReactElement {
  const identity = JSON.stringify([applicationId, workspaceRoot, materialId])
  const [result, setResult] = useState<{ identity: string; material: RequirementMaterialContent }>()
  const [error, setError] = useState<string>()
  const [loading, setLoading] = useState(false)
  const [revision, setRevision] = useState(0)
  const [activeTab, setActiveTab] = useState<MaterialViewTab>('recognition')
  const [copied, setCopied] = useState(false)
  const copiedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => () => {
    if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setResult(undefined)
    setError(undefined)
    setLoading(false)
    setCopied(false)
    if (!workspaceRoot) return () => controller.abort()
    setLoading(true)
    void readRequirementMaterial({ workspaceRoot, applicationId, materialId }, controller.signal).then((material) => {
      if (!controller.signal.aborted) {
        setResult({ identity, material })
        // 截图默认先看原图，PRD 与 HTML 默认先看润色后的识别结果。
        setActiveTab(material.kind === 'image' ? 'original' : 'recognition')
      }
    }).catch((reason) => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '材料读取失败')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [applicationId, workspaceRoot, materialId, identity, revision])

  const material = result?.identity === identity ? result.material : undefined
  if (loading) return <div className={cx('requirement-material-loading')} role="status"><Spin />正在读取材料…</div>
  if (error) {
    return (
      <Alert
        type="error"
        showIcon
        message="需求材料读取失败"
        description={error}
        action={<Button onClick={() => setRevision((value) => value + 1)}>重新读取</Button>}
      />
    )
  }
  if (!material) return <Empty description="请选择工作区中的需求材料" />

  /** 复制完整原始 HTML 源码到剪贴板。 */
  const copySource = async (): Promise<void> => {
    const source = material.content || ''
    if (!source) return
    try {
      const electronClipboard = window.devAgentStudio?.clipboard
      if (electronClipboard?.writeText) {
        await electronClipboard.writeText(source)
      } else if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(source)
      } else {
        throw new Error('剪贴板不可用')
      }
      setCopied(true)
      message.success('HTML 源码已复制')
      if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current)
      copiedTimerRef.current = setTimeout(() => setCopied(false), 2000)
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : '复制失败，请重试')
    }
  }

  const tabs: Array<{ key: MaterialViewTab; label: string }> = material.kind === 'image'
    ? [
        { key: 'original', label: originalTabLabel(material.kind) },
        { key: 'recognition', label: '识别结果' }
      ]
    : material.kind === 'html'
      ? [
          { key: 'recognition', label: '识别结果' },
          { key: 'preview', label: '页面预览' },
          { key: 'original', label: originalTabLabel(material.kind) }
        ]
      : [
          { key: 'recognition', label: '识别结果' },
          { key: 'original', label: originalTabLabel(material.kind) }
        ]

  const htmlSourceLines = material.kind === 'html' && material.content
    ? material.content.split(/\r\n|\r|\n/).length
    : 0

  return (
    <section className={cx('requirement-material-panel')} aria-label={`材料：${material.name}`}>
      <div className={cx('requirement-material-tabs')} role="tablist" aria-label="材料内容视图切换">
        {tabs.map((tab) => {
          const selected = activeTab === tab.key
          return (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={selected}
              className={cx('requirement-material-tab', selected && 'is-active')}
              onClick={() => setActiveTab(tab.key)}
            >
              {tab.label}
            </button>
          )
        })}
      </div>

      <div className={cx('requirement-material-tab-panel')} role="tabpanel">
        {activeTab === 'recognition' ? (
          <RecognitionResultView material={material} />
        ) : activeTab === 'preview' && material.kind === 'html' ? (
          <MaterialHtmlPreview
            materialId={material.materialId}
            name={material.name}
            html={material.content}
          />
        ) : material.kind === 'image' ? (
          material.dataUrl ? (
            <img className={cx('requirement-material-image')} src={material.dataUrl} alt={material.name} />
          ) : (
            <Empty description="当前图片无法预览" />
          )
        ) : material.kind === 'html' ? (
          material.content ? (
            <div className={cx('requirement-material-source-wrap')}>
              <div className={cx('requirement-material-source-toolbar')}>
                <span>{`共 ${htmlSourceLines} 行`}</span>
                <Button
                  className={cx('requirement-material-source-copy')}
                  icon={copied ? <CheckOutlined /> : <CopyOutlined />}
                  onClick={() => void copySource()}
                  size="small"
                  type="text"
                >
                  {copied ? '已复制' : '复制源码'}
                </Button>
              </div>
              <pre className={cx('requirement-material-source-code')}>{material.content}</pre>
            </div>
          ) : (
            <Empty description="HTML 原文为空" />
          )
        ) : material.content || material.extractedText ? (
          <div className={cx('requirement-material-doc-content')}>
            <MarkdownContent content={material.content || material.extractedText} />
          </div>
        ) : (
          <Empty description="材料中没有可展示的内容" />
        )}
      </div>
    </section>
  )
}
