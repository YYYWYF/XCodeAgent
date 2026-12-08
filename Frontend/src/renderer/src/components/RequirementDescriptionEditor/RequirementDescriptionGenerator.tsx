import { Alert, Button, Input, Modal, Upload } from 'antd'
import type { UploadProps } from 'antd'
import { useEffect, useRef, useState, type ReactElement } from 'react'
import { generateRequirementDescription } from '../../service/requirementDescription'
import { cx } from '../../utils'
import MaterialInputs, {
  MAX_HTML_DOCUMENTS,
  MAX_REQUIREMENT_DOCUMENTS,
  MAX_SCREENSHOTS,
  type HtmlDocumentItem,
  type RequirementDocumentItem,
  type ScreenshotItem
} from './MaterialInputs'
import {
  MAX_HTML_CHARACTERS,
  modelScreenshotBudget,
  optimizeScreenshot,
  readHtmlDocument,
  readRequirementDocument,
  readScreenshot
} from './materialReaders'

const MAX_SUPPLEMENT_CHARACTERS = 100_000

type Props = {
  open: boolean
  hasExistingContent: boolean
  onClose: () => void
  onApply: (description: string) => void
}

/** 提供多截图、多 HTML、需求文档与补充说明输入，以及需求生成预览和显式回填。 */
export default function RequirementDescriptionGenerator({
  open,
  hasExistingContent,
  onClose,
  onApply
}: Props): ReactElement {
  const [screenshots, setScreenshots] = useState<ScreenshotItem[]>([])
  const [htmlDocuments, setHtmlDocuments] = useState<HtmlDocumentItem[]>([])
  const [requirementDocuments, setRequirementDocuments] = useState<RequirementDocumentItem[]>([])
  const [activeHtmlId, setActiveHtmlId] = useState<string>()
  const [supplement, setSupplement] = useState('')
  const [result, setResult] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const abortRef = useRef<AbortController>()
  const feedbackRef = useRef<HTMLDivElement>(null)
  const nextMaterialIdRef = useRef(1)
  const hasMaterial =
    screenshots.length > 0 ||
    htmlDocuments.some((document) => document.content.trim()) ||
    requirementDocuments.length > 0 ||
    Boolean(supplement.trim())

  useEffect(() => {
    if (open) return
    abortRef.current?.abort()
    setScreenshots([])
    setHtmlDocuments([])
    setRequirementDocuments([])
    setActiveHtmlId(undefined)
    setSupplement('')
    setResult('')
    setError('')
    setLoading(false)
  }, [open])

  useEffect(() => () => abortRef.current?.abort(), [])

  useEffect(() => {
    setElapsedSeconds(0)
    if (!loading) return
    const startedAt = Date.now()
    const timer = setInterval(() => {
      setElapsedSeconds(Math.floor((Date.now() - startedAt) / 1000))
    }, 1000)
    return () => clearInterval(timer)
  }, [loading])

  useEffect(() => {
    if (!result && !error) return
    // 生成结果或失败原因出现后，将其滚动到弹窗可视区域，避免停留在上传列表底部。
    feedbackRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [result, error])

  /** 素材变化后废弃旧结果，防止把上一次正文误回填到当前需求。 */
  function resetOutput(): void {
    setResult('')
    setError('')
  }

  /** 读取并追加截图；整批超过数量上限时不接收该批文件。 */
  const beforeScreenshotUpload: UploadProps['beforeUpload'] = async (file, fileList) => {
    resetOutput()
    if (screenshots.length + fileList.length > MAX_SCREENSHOTS) {
      if (file === fileList[0]) setError(`最多上传 ${MAX_SCREENSHOTS} 张页面截图，请减少后重试。`)
      return Upload.LIST_IGNORE
    }
    try {
      const screenshot = await readScreenshot(file)
      const id = `screenshot-${nextMaterialIdRef.current++}`
      setScreenshots((current) => [...current, { ...screenshot, id }])
    } catch (caughtError) {
      setError(caughtError instanceof Error ? caughtError.message : '截图读取失败。')
    }
    return Upload.LIST_IGNORE
  }

  /** 读取并追加 HTML 文件，自动选中最新文件供用户查看或编辑。 */
  const beforeHtmlUpload: UploadProps['beforeUpload'] = async (file, fileList) => {
    resetOutput()
    if (htmlDocuments.length + fileList.length > MAX_HTML_DOCUMENTS) {
      if (file === fileList[0]) setError(`最多上传 ${MAX_HTML_DOCUMENTS} 份 HTML，请减少后重试。`)
      return Upload.LIST_IGNORE
    }
    try {
      const document = await readHtmlDocument(file)
      const id = `html-${nextMaterialIdRef.current++}`
      setHtmlDocuments((current) => [...current, { ...document, id }])
      setActiveHtmlId(id)
    } catch (caughtError) {
      setError(caughtError instanceof Error ? caughtError.message : 'HTML 文件读取失败。')
    }
    return Upload.LIST_IGNORE
  }

  /** 读取并追加需求文档，文档正文在生成时由后端按实际格式提取。 */
  const beforeDocumentUpload: UploadProps['beforeUpload'] = async (file, fileList) => {
    resetOutput()
    if (requirementDocuments.length + fileList.length > MAX_REQUIREMENT_DOCUMENTS) {
      if (file === fileList[0])
        setError(`最多上传 ${MAX_REQUIREMENT_DOCUMENTS} 份需求文档，请减少后重试。`)
      return Upload.LIST_IGNORE
    }
    try {
      const document = await readRequirementDocument(file)
      const id = `document-${nextMaterialIdRef.current++}`
      setRequirementDocuments((current) => [...current, { ...document, id, size: file.size }])
    } catch (caughtError) {
      setError(caughtError instanceof Error ? caughtError.message : '需求文档读取失败。')
    }
    return Upload.LIST_IGNORE
  }

  /** 删除指定截图，其余素材和编号顺序保持不变。 */
  function removeScreenshot(id: string): void {
    setScreenshots((current) => current.filter((screenshot) => screenshot.id !== id))
    resetOutput()
  }

  /** 删除指定 HTML，并在正在编辑该文件时切换到剩余第一份。 */
  function removeHtml(id: string): void {
    const remaining = htmlDocuments.filter((document) => document.id !== id)
    setHtmlDocuments(remaining)
    if (activeHtmlId === id) setActiveHtmlId(remaining[0]?.id)
    resetOutput()
  }

  /** 删除指定需求文档，不影响手动填写的补充说明。 */
  function removeRequirementDocument(id: string): void {
    setRequirementDocuments((current) => current.filter((document) => document.id !== id))
    resetOutput()
  }

  /** 更新选中 HTML 的可编辑源码，不上传或保存到工作区。 */
  function updateActiveHtml(content: string): void {
    if (!activeHtmlId) return
    setHtmlDocuments((current) =>
      current.map((document) =>
        document.id === activeHtmlId ? { ...document, content } : document
      )
    )
    resetOutput()
  }

  /** 取消本次请求并关闭弹窗，未确认的结果不会进入需求编辑器。 */
  function close(): void {
    abortRef.current?.abort()
    onClose()
  }

  /** 调用 AG-UI 综合全部素材生成正文，失败后保留素材供修改重试。 */
  async function generate(): Promise<void> {
    if (!hasMaterial || loading) return
    const blankHtml = htmlDocuments.find((document) => !document.content.trim())
    if (blankHtml) {
      setError(`HTML ${htmlDocuments.indexOf(blankHtml) + 1} 内容不能为空，请补充或删除。`)
      return
    }
    const oversizedHtml = htmlDocuments.find(
      (document) => document.content.trim().length > MAX_HTML_CHARACTERS
    )
    if (oversizedHtml) {
      setError(`HTML 文件“${oversizedHtml.name}”不能超过 50 万字符。`)
      return
    }
    if (supplement.trim().length > MAX_SUPPLEMENT_CHARACTERS) {
      setError('补充说明不能超过 10 万字符，请精简后重试。')
      return
    }
    const controller = new AbortController()
    abortRef.current = controller
    setLoading(true)
    setError('')
    setResult('')
    try {
      // 生成前从原始图片按当前总张数重新分配压缩预算，后续追加图片也不会突破总预算。
      const screenshotBudget = modelScreenshotBudget(screenshots.length)
      const optimizedScreenshots = await Promise.all(
        screenshots.map(async (screenshot) => ({
          ...screenshot,
          ...(await optimizeScreenshot(
            screenshot.sourcePreviewUrl,
            screenshot.sourceMediaType,
            screenshotBudget
          ))
        }))
      )
      setResult(
        await generateRequirementDescription({
          htmlDocuments,
          screenshots: optimizedScreenshots,
          requirementDocuments,
          supplement: supplement.trim(),
          signal: controller.signal
        })
      )
    } catch (caughtError) {
      if (!controller.signal.aborted)
        setError(caughtError instanceof Error ? caughtError.message : '需求描述生成失败。')
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = undefined
        setLoading(false)
      }
    }
  }

  /** 只有用户点击回填按钮才更新外层受控编辑器。 */
  function apply(): void {
    if (!result.trim() || loading) return
    onApply(result.trim())
    onClose()
  }

  return (
    <Modal
      title={result ? '需求描述已生成' : '综合素材生成需求描述'}
      open={open}
      onCancel={close}
      width={1040}
      getContainer={false}
      destroyOnClose
      maskClosable={false}
      zIndex={1150}
      wrapClassName={cx('requirement-editor-overlay', 'requirement-generator-modal')}
      footer={
        result
          ? [
              <Button key="cancel" htmlType="button" onClick={close}>
                取消
              </Button>,
              <Button key="back" htmlType="button" onClick={() => setResult('')}>
                返回修改素材
              </Button>,
              <Button key="apply" type="primary" htmlType="button" onClick={apply}>
                {hasExistingContent ? '覆盖并回填' : '回填到需求描述'}
              </Button>
            ]
          : [
              <Button key="cancel" htmlType="button" onClick={close}>
                取消
              </Button>,
              <Button
                key="generate"
                type="primary"
                htmlType="button"
                loading={loading}
                disabled={!hasMaterial || loading}
                onClick={() => void generate()}
              >
                {loading ? '正在生成…' : '生成需求描述'}
              </Button>
            ]
      }
    >
      <div ref={feedbackRef}>
        {result ? (
          <section className={cx('requirement-generator-result')}>
            <div className={cx('requirement-generator-result-heading')}>
              <strong>需求描述已生成</strong>
              <span>请检查正文，确认后点击右下角按钮回填。</span>
            </div>
            {hasExistingContent && (
              <div className={cx('requirement-generator-warning')}>
                回填将覆盖当前输入框中的已有内容。
              </div>
            )}
            <Input.TextArea aria-label="生成的需求描述" value={result} readOnly rows={18} />
          </section>
        ) : (
          <>
            {loading && (
              <div className={cx('requirement-generator-progress')} role="status">
                {`正在解析素材并生成需求描述，已等待 ${elapsedSeconds} 秒。素材较多时首个响应可能需要几分钟，请不要关闭弹窗。`}
              </div>
            )}
            {error && (
              <Alert
                className={cx('requirement-generator-message')}
                type="error"
                message="需求描述生成失败"
                description={error}
              />
            )}
            <MaterialInputs
              screenshots={screenshots}
              htmlDocuments={htmlDocuments}
              requirementDocuments={requirementDocuments}
              activeHtmlId={activeHtmlId}
              supplement={supplement}
              loading={loading}
              beforeScreenshotUpload={beforeScreenshotUpload}
              beforeHtmlUpload={beforeHtmlUpload}
              beforeDocumentUpload={beforeDocumentUpload}
              onRemoveScreenshot={removeScreenshot}
              onRemoveHtml={removeHtml}
              onRemoveDocument={removeRequirementDocument}
              onSelectHtml={setActiveHtmlId}
              onHtmlChange={updateActiveHtml}
              onSupplementChange={(value) => {
                setSupplement(value)
                resetOutput()
              }}
            />
          </>
        )}
      </div>
    </Modal>
  )
}
