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
  return <section className={cx('requirement-material-panel')} aria-label={`材料：${material.name}`}>
    <p className={cx('requirement-material-path')}>{material.relativePath}</p>
    {material.issues?.length ? <Alert type="warning" showIcon message="材料解析提示" description={material.issues.join('；')} /> : null}
    {material.kind === 'image' ? material.dataUrl
      ? <img className={cx('requirement-material-image')} src={material.dataUrl} alt={material.name} />
      : <Empty description="当前图片无法预览" />
      : material.kind === 'html' && material.htmlPreview ? <iframe className={cx('requirement-material-html')}
        title={material.name} srcDoc={material.htmlPreview.srcDoc} sandbox={material.htmlPreview.sandbox}
        referrerPolicy={material.htmlPreview.referrerPolicy} />
        : material.content || material.extractedText ? <MarkdownContent content={material.content || material.extractedText} />
          : <Empty description="材料中没有可展示的文本" />}
    {material.kind !== 'document' && material.extractedText ? <details><summary>查看提取文本</summary>
      <pre className={cx('requirement-material-text')}>{material.extractedText}</pre></details> : null}
  </section>
}
