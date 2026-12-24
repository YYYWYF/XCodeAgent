import { Alert, Button, Empty, Spin } from 'antd'
import type { ReactElement } from 'react'
import { useEffect, useState } from 'react'
import { readRequirementMaterial, type RequirementMaterialContent } from '../../../../service/requirementMaterials'
import MarkdownContent from '../../../MarkdownContent/MarkdownContent'
import { cx } from '../../../../utils'

type Props = { applicationId: string; workspaceRoot?: string; materialId: string }

/** 读取真实材料并隔离展示；切换或迟到响应不保留上一材料内容，不触发生成和改绑。 */
export default function RequirementMaterialPanel({ applicationId, workspaceRoot, materialId }: Props): ReactElement {
  const identity = JSON.stringify([applicationId, workspaceRoot, materialId])
  const [result, setResult] = useState<{ identity: string; material: RequirementMaterialContent }>()
  const [error, setError] = useState<string>()
  const [loading, setLoading] = useState(false)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setResult(undefined)
    setError(undefined)
    setLoading(false)
    if (!workspaceRoot) return () => controller.abort()
    setLoading(true)
    void readRequirementMaterial({ workspaceRoot, applicationId, materialId }, controller.signal).then((material) => {
      if (!controller.signal.aborted) setResult({ identity, material })
    }).catch((reason) => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '材料读取失败')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [applicationId, workspaceRoot, materialId, identity, revision])
  const material = result?.identity === identity ? result.material : undefined
  if (loading) return <div className={cx('requirement-material-loading')} role="status"><Spin />正在读取材料…</div>
  if (error) return <Alert type="error" showIcon message="需求材料读取失败" description={error}
    action={<Button onClick={() => setRevision((value) => value + 1)}>重新读取</Button>} />
  if (!material) return <Empty description="请选择工作区中的需求材料" />
  const htmlStaticEmpty = material.kind === 'html' && material.previewHasContent === false
  return <section className={cx('requirement-material-panel')} aria-label={`材料：${material.name}`}>
    <p className={cx('requirement-material-path')}>{material.relativePath}</p>
    {material.issues?.length ? <Alert type="warning" showIcon message="材料解析提示" description={material.issues.join('；')} /> : null}
    {material.kind === 'image' ? material.dataUrl
      ? <img className={cx('requirement-material-image')} src={material.dataUrl} alt={material.name} />
      : <Empty description="当前图片无法预览" />
      : htmlStaticEmpty ? (
        <div className={cx('requirement-material-dynamic-html')}>
          <Alert
            type="info"
            showIcon
            message="该 HTML 依赖脚本动态渲染，静态安全预览无可见内容"
            description="为保障桌面端安全，只读材料预览已禁用脚本执行，因此未展示空白画布；以下展示已识别的材料摘要与静态提取内容。"
          />
          {material.observations ? (
            <div className={cx('requirement-material-summary-card')}>
              <h4>已识别摘要</h4>
              <p>{material.observations}</p>
            </div>
          ) : null}
          {material.visualNotes ? (
            <div className={cx('requirement-material-summary-card')}>
              <h4>视觉与布局说明</h4>
              <p>{material.visualNotes}</p>
            </div>
          ) : null}
          {material.extractedText ? (
            <details open>
              <summary>静态提取文本</summary>
              <pre className={cx('requirement-material-text')}>{material.extractedText}</pre>
            </details>
          ) : null}
          {material.content ? (
            <details>
              <summary>查看原始 HTML 源码</summary>
              <pre className={cx('requirement-material-text')}>{material.content}</pre>
            </details>
          ) : null}
        </div>
      ) : material.kind === 'html' && material.htmlPreview ? <iframe className={cx('requirement-material-html')}
        title={material.name} srcDoc={material.htmlPreview.srcDoc} sandbox={material.htmlPreview.sandbox}
        referrerPolicy={material.htmlPreview.referrerPolicy} />
        : material.content || material.extractedText ? <MarkdownContent content={material.content || material.extractedText} />
          : <Empty description="材料中没有可展示的文本" />}
    {material.kind !== 'document' && !htmlStaticEmpty && material.extractedText ? <details><summary>查看提取文本</summary>
      <pre className={cx('requirement-material-text')}>{material.extractedText}</pre></details> : null}
  </section>
}
