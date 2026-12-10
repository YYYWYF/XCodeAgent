import { PictureOutlined } from '@ant-design/icons'
import { randomUUID } from '@ag-ui/client'
import { Button, Input, Select } from 'antd'
import { useContext, useEffect, useRef, useState } from 'react'
import type { ChangeEvent, ReactElement } from 'react'
import {
  MAX_REQUIREMENT_IMAGES,
  MAX_REQUIREMENT_IMAGE_BYTES,
  REQUIREMENT_IMAGE_ACCEPT,
  recognizeRequirementImage,
  requirementImageMediaType,
  RequirementMaterialReferencesContext
} from '../../service/requirementMaterials'
import type { RequirementMaterialBinding, RequirementMaterialReference } from '../../service/requirementMaterials'
import type { RequirementImageDraft } from '../../typings'
import { cx } from '../../utils'

type Props = {
  id?: string
  value?: RequirementImageDraft[]
  onChange?: (value: RequirementImageDraft[]) => void
  disabled?: boolean
}

/** 管理新建表单中的临时文件和识图回执，不把原图写入应用配置。 */
export default function RequirementImageInputs({ id, value = [], onChange, disabled }: Props): ReactElement {
  const picker = useRef<HTMLInputElement>(null)
  const active = useRef<AbortController | null>(null)
  const [selectionError, setSelectionError] = useState('')
  const [progress, setProgress] = useState('')
  const recognizing = value.some((image) => image.status === 'recognizing')
  const blocked = disabled || recognizing

  useEffect(() => {
    // 关闭弹窗或换出组件时停止请求；迟到回包不会写进下一次新建表单。
    return () => { active.current?.abort() }
  }, [])

  /** 追加显式选中的文件，跳过重复和超限项，不自动发送图片。 */
  function selectImages(event: ChangeEvent<HTMLInputElement>): void {
    const files = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (blocked || active.current || !files.length) return
    const next = [...value]
    const notices = new Set<string>()
    for (const file of files) {
      if (!requirementImageMediaType(file) || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) {
        notices.add('仅支持不超过 8 MB 的 PNG、JPG 或 WebP 截图。')
        continue
      }
      if (next.some(({ file: picked }) => picked.name === file.name && picked.size === file.size && picked.lastModified === file.lastModified)) continue
      if (next.length >= MAX_REQUIREMENT_IMAGES) {
        notices.add(`最多添加 ${MAX_REQUIREMENT_IMAGES} 张截图。`)
        break
      }
      next.push({ id: randomUUID(), file, status: 'pending' })
    }
    setSelectionError([...notices].join(' '))
    onChange?.(next)
  }

  /** 仅替换当前图片条目；其余文件的选择和成功结果原样保留。 */
  function updateImage(next: RequirementImageDraft): void {
    onChange?.(value.map((image) => image.id === next.id ? next : image))
  }

  /** 同一表单串行执行图片请求，失败只标记当前文件，允许单独重试。 */
  async function recognize(image: RequirementImageDraft): Promise<void> {
    if (blocked || active.current) return
    const controller = new AbortController()
    active.current = controller
    setProgress('正在读取截图…')
    updateImage({ ...image, status: 'recognizing', error: undefined })
    try {
      const evidence = await recognizeRequirementImage(image.file, controller.signal, setProgress)
      if (!controller.signal.aborted) updateImage({ ...image, status: 'recognized', evidence, error: undefined })
    } catch (error) {
      if (!controller.signal.aborted) {
        updateImage({
          ...image, status: 'failed',
          error: error instanceof Error ? error.message : '截图识别失败，请重试。'
        })
      }
    } finally {
      if (active.current === controller) {
        active.current = null
        if (!controller.signal.aborted) setProgress('')
      }
    }
  }

  /** 手动停止只撤销在途读取，保留文件供用户再次识别。 */
  function stop(image: RequirementImageDraft): void {
    active.current?.abort()
    active.current = null
    setProgress('')
    updateImage({ ...image, status: 'pending' })
  }

  /** 移除不用的截图和对应结果，不影响已填写的文字需求。 */
  function remove(imageId: string): void {
    if (blocked) return
    setSelectionError('')
    onChange?.(value.filter((image) => image.id !== imageId))
  }

  return (
    <div className={cx('requirement-materials')}>
      <input id={id} ref={picker} type="file" accept={REQUIREMENT_IMAGE_ACCEPT} multiple hidden disabled={blocked} onChange={selectImages} />
      <div className={cx('requirement-material-toolbar')}>
        <Button htmlType="button" icon={<PictureOutlined />} disabled={blocked || value.length >= MAX_REQUIREMENT_IMAGES}
          onClick={() => picker.current?.click()}>
          添加截图
        </Button>
        <span>{value.length}/{MAX_REQUIREMENT_IMAGES} · PNG、JPG、WebP · 每张最多 8 MB</span>
      </div>
      <p className={cx('requirement-material-hint')}>
        可只用截图，也可补充文字。点击识别会将截图发送给已配置的材料模型，请先遮盖敏感信息。
      </p>
      {selectionError && <p className={cx('requirement-material-error')} role="alert">{selectionError}</p>}
      {value.length > 0 && (
        <ul className={cx('requirement-material-list')}>
          {value.map((image) => (
            <li key={image.id} className={cx('requirement-material-row')}>
              <div className={cx('requirement-material-toolbar')}>
                <strong className={cx('requirement-material-name')} title={image.file.name}>{image.file.name}</strong>
                {image.status === 'recognizing' ? (
                  <Button htmlType="button" size="small" onClick={() => stop(image)}>停止识别</Button>
                ) : image.status !== 'recognized' && (
                  <Button htmlType="button" size="small" disabled={blocked} onClick={() => void recognize(image)}>
                    {image.status === 'failed' ? '重试识别' : '识别'}
                  </Button>
                )}
                <Button htmlType="button" size="small" disabled={blocked} onClick={() => remove(image.id)}>移除</Button>
              </div>
              {image.status === 'recognizing' && <p className={cx('requirement-material-hint')} role="status">{progress}</p>}
              {image.error && <p className={cx('requirement-material-error')} role="alert">{image.error}</p>}
              {image.status === 'recognized' && image.evidence && (
                <div className={cx('requirement-material-evidence')}>
                  <label>
                    <span>参考页面名（可修改）</span>
                    <Input value={image.evidence.pageName} maxLength={100} disabled={blocked}
                      placeholder="与规划中的页面同名时，用作布局参考"
                      onChange={(event) => {
                        if (!blocked && image.evidence) updateImage({ ...image, evidence: { ...image.evidence, pageName: event.target.value } })
                      }} />
                  </label>
                  <p><strong>识别到的内容：</strong>{image.evidence.observations}</p>
                  {image.evidence.visualNotes && <p><strong>视觉参考：</strong>{image.evidence.visualNotes}</p>}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

type ReferencePage = { pageId: string; name: string; path?: string }

/** 将后端选项对应到选择器值，失效的手动目标保留待处理状态。 */
function bindingSelection(reference: RequirementMaterialReference): string {
  return reference.mode === 'manual'
    ? (reference.pageId ? `page:${reference.pageId}` : 'missing')
    : reference.mode
}

/** 将选择器值转回明确的业务操作，不提交显示名称或图片内容。 */
function referenceBinding(imageIndex: number, value: string): RequirementMaterialBinding | undefined {
  if (value === 'auto' || value === 'ignore') return { imageIndex, mode: value }
  if (value.startsWith('page:')) return { imageIndex, mode: 'manual', pageId: value.slice(5) }
  return undefined
}

/** 在当前 UI 审阅卡展示布局摘要、自动匹配结果及手动绑定入口。 */
export function UiDesignScreenshotReferences({ pages, disabled }: { pages: ReferencePage[]; disabled?: boolean }): ReactElement | null {
  const controller = useContext(RequirementMaterialReferencesContext)
  const [expanded, setExpanded] = useState(false)
  if (!controller) return null
  const { current, references, loading, savingIndex, error, retry, setBinding } = controller
  if (!current || (!references?.length && !loading && !error)) return null
  const byId = new Map(pages.map((page) => [page.pageId, page]))
  const options = [
    { value: 'auto', label: '自动匹配' },
    { value: 'ignore', label: '不作为布局参考' },
    ...pages.map((page) => ({ value: `page:${page.pageId}`, label: page.path ? `${page.name} · ${page.path}` : page.name }))
  ]
  const referenceCount = references?.filter(({ pageId }) => pageId && byId.has(pageId)).length ?? 0
  const awaiting = loading || savingIndex !== undefined
  const editable = !disabled && !awaiting
  return (
    <section className={cx('ui-design-materials')} aria-label="截图布局参考">
      <div className={cx('ui-design-material-toolbar')}>
        <Button type="default" size="small" icon={<PictureOutlined />} aria-expanded={expanded}
          onClick={() => setExpanded((open) => !open)}>
          截图布局参考{references?.length ? ` · ${referenceCount}/${references.length} 已关联` : ''}
        </Button>
        {loading && <span role="status">正在读取…</span>}
        {savingIndex !== undefined && <span role="status">正在保存关联…</span>}
        {!awaiting && references?.length ? <span>保存后仅在下次生成或换一换时使用</span> : null}
      </div>
      {error && (
        <div className={cx('ui-design-material-toolbar')}>
          <span className={cx('ui-design-material-error')} role="alert">{error}</span>
          <Button size="small" disabled={awaiting} onClick={retry}>重新读取</Button>
        </div>
      )}
      {expanded && Boolean(references?.length) && (
        <ul className={cx('ui-design-material-list')}>
          {references?.map((reference) => {
            const { imageIndex, pageName, visualNotes, mode, pageId } = reference
            const target = pageId ? byId.get(pageId) : undefined
            const status = !visualNotes ? '未识别到布局摘要' : target ? `下次生成参考：${target.name}`
              : mode === 'ignore' ? '已停用' : mode === 'manual' ? '原指定页面已不可用' : '未匹配到唯一同名页面'
            return (
              <li key={imageIndex}>
                <div className={cx('ui-design-material-toolbar')}>
                  <strong>截图 {imageIndex + 1}{pageName ? ` · ${pageName}` : ''}</strong>
                  <span>{status}</span>
                </div>
                {visualNotes && (
                  <>
                    <p>{visualNotes}</p>
                    <Select
                      size="small" aria-label={`截图 ${imageIndex + 1} 的关联页面`}
                      disabled={!editable} loading={savingIndex === imageIndex}
                      value={bindingSelection(reference)}
                      options={mode === 'manual' && !pageId
                        ? [...options, { value: 'missing', label: '原指定页面已不可用', disabled: true }]
                        : options}
                      onChange={(value: string) => {
                        const binding = referenceBinding(imageIndex, value)
                        if (editable && binding) setBinding(binding)
                      }}
                    />
                  </>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

/** 预览与确认行只标记下次生成会读取的依据，不表示当前稿已使用截图。 */
export function UiDesignScreenshotReferenceBadge({ pageId }: { pageId: string }): ReactElement | null {
  const controller = useContext(RequirementMaterialReferencesContext)
  const count = controller?.current && controller.references?.filter((reference) => reference.pageId === pageId).length
  if (!count) return null
  return (
    <span className={cx('ui-design-material-badge')} title={`下次生成或换一换将参考 ${count} 张截图的布局摘要；选模板不使用截图。`}>
      <PictureOutlined /> 截图参考{count > 1 ? ` ${count}` : ''}
    </span>
  )
}
