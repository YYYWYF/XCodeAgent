import { Button, Input, Upload } from 'antd'
import type { UploadProps } from 'antd'
import type { ReactElement } from 'react'
import type {
  RequirementDescriptionDocument,
  RequirementDescriptionHtml,
  RequirementDescriptionImage
} from '../../service/requirementDescription'
import { cx } from '../../utils'

const { Dragger } = Upload
export const MAX_SCREENSHOTS = 10
export const MAX_HTML_DOCUMENTS = 10
export const MAX_REQUIREMENT_DOCUMENTS = 5

export type ScreenshotItem = RequirementDescriptionImage & {
  id: string
  sourcePreviewUrl: string
  sourceMediaType: RequirementDescriptionImage['mediaType']
}
export type HtmlDocumentItem = RequirementDescriptionHtml & { id: string }
export type RequirementDocumentItem = RequirementDescriptionDocument & { id: string; size: number }

type Props = {
  screenshots: ScreenshotItem[]
  htmlDocuments: HtmlDocumentItem[]
  requirementDocuments: RequirementDocumentItem[]
  activeHtmlId?: string
  supplement: string
  loading: boolean
  beforeScreenshotUpload: UploadProps['beforeUpload']
  beforeHtmlUpload: UploadProps['beforeUpload']
  beforeDocumentUpload: UploadProps['beforeUpload']
  onRemoveScreenshot: (id: string) => void
  onRemoveHtml: (id: string) => void
  onRemoveDocument: (id: string) => void
  onSelectHtml: (id: string) => void
  onHtmlChange: (content: string) => void
  onSupplementChange: (value: string) => void
}

/** 展示可选的多图片、多 HTML、需求文档与补充说明，所有素材操作交由父组件更新本次草稿。 */
export default function MaterialInputs({
  screenshots,
  htmlDocuments,
  requirementDocuments,
  activeHtmlId,
  supplement,
  loading,
  beforeScreenshotUpload,
  beforeHtmlUpload,
  beforeDocumentUpload,
  onRemoveScreenshot,
  onRemoveHtml,
  onRemoveDocument,
  onSelectHtml,
  onHtmlChange,
  onSupplementChange
}: Props): ReactElement {
  const activeHtml = htmlDocuments.find((document) => document.id === activeHtmlId)

  return (
    <>
      <div className={cx('requirement-generator-intro')}>
        图片、HTML、需求文档和补充说明可自由组合，至少提供一项即可生成。
      </div>
      <div className={cx('requirement-generator-layout')}>
        <section className={cx('requirement-generator-field')}>
          <div className={cx('requirement-generator-section-heading')}>
            <strong>页面截图</strong>
            <span>可选，最多 {MAX_SCREENSHOTS} 张</span>
          </div>
          <Dragger
            aria-label="页面截图上传"
            className={cx(
              'requirement-generator-upload',
              screenshots.length > 0 && 'requirement-generator-upload--selected'
            )}
            accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"
            beforeUpload={beforeScreenshotUpload}
            disabled={loading}
            multiple
            showUploadList={false}
          >
            {screenshots.length > 0 ? (
              <div className={cx('requirement-generator-uploaded')}>
                <div className={cx('requirement-generator-image-grid')}>
                  {screenshots.map((screenshot, index) => (
                    <div className={cx('requirement-generator-image-card')} key={screenshot.id}>
                      <div className={cx('requirement-generator-image')}>
                        <img
                          src={screenshot.previewUrl}
                          alt={`图片 ${index + 1}：${screenshot.name}`}
                        />
                      </div>
                      <div className={cx('requirement-generator-file')}>
                        <span
                          className={cx('requirement-generator-filename')}
                          title={`图片 ${index + 1}：${screenshot.name}`}
                        >
                          图片 {index + 1} · {screenshot.name}
                        </span>
                        <Button
                          type="link"
                          size="small"
                          htmlType="button"
                          disabled={loading}
                          onClick={(event) => {
                            event.stopPropagation()
                            onRemoveScreenshot(screenshot.id)
                          }}
                        >
                          删除
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
                {screenshots.length < MAX_SCREENSHOTS && (
                  <p className="ant-upload-hint">继续点击或拖拽可添加图片</p>
                )}
              </div>
            ) : (
              <>
                <p className="ant-upload-text">点击或拖拽上传页面截图</p>
                <p className="ant-upload-hint">支持多张 PNG、JPEG、WebP，每张最大 5 MiB</p>
              </>
            )}
          </Dragger>
        </section>
        <section className={cx('requirement-generator-field')}>
          <div className={cx('requirement-generator-section-heading')}>
            <strong>HTML 文件</strong>
            <span>可选，最多 {MAX_HTML_DOCUMENTS} 份</span>
          </div>
          <Dragger
            aria-label="HTML 文件上传"
            className={cx(
              'requirement-generator-upload',
              htmlDocuments.length > 0 && 'requirement-generator-upload--selected'
            )}
            accept=".html,.htm,text/html"
            beforeUpload={beforeHtmlUpload}
            disabled={loading}
            multiple
            showUploadList={false}
          >
            {htmlDocuments.length > 0 ? (
              <div className={cx('requirement-generator-uploaded')}>
                <div className={cx('requirement-generator-html-list')}>
                  {htmlDocuments.map((document, index) => (
                    <div
                      className={cx(
                        'requirement-generator-html-item',
                        activeHtmlId === document.id && 'requirement-generator-html-item--active'
                      )}
                      key={document.id}
                    >
                      <span
                        className={cx('requirement-generator-filename')}
                        title={`HTML ${index + 1}：${document.name}`}
                      >
                        HTML {index + 1} · {document.name}
                      </span>
                      <div className={cx('requirement-generator-file-actions')}>
                        <Button
                          type="link"
                          size="small"
                          htmlType="button"
                          disabled={loading}
                          onClick={(event) => {
                            event.stopPropagation()
                            onSelectHtml(document.id)
                          }}
                        >
                          查看/编辑
                        </Button>
                        <Button
                          type="link"
                          size="small"
                          htmlType="button"
                          disabled={loading}
                          onClick={(event) => {
                            event.stopPropagation()
                            onRemoveHtml(document.id)
                          }}
                        >
                          删除
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
                {htmlDocuments.length < MAX_HTML_DOCUMENTS && (
                  <p className="ant-upload-hint">继续点击或拖拽可添加 HTML</p>
                )}
              </div>
            ) : (
              <>
                <p className="ant-upload-text">点击或拖拽上传 HTML 文件</p>
                <p className="ant-upload-hint">支持多份 .html / .htm，单份最多 50 万字符</p>
              </>
            )}
          </Dragger>
          {activeHtml && (
            <div className={cx('requirement-generator-html-editor')}>
              <strong>
                编辑 HTML {htmlDocuments.indexOf(activeHtml) + 1} · {activeHtml.name}
              </strong>
              <Input.TextArea
                aria-label={`HTML ${htmlDocuments.indexOf(activeHtml) + 1} 内容`}
                value={activeHtml.content}
                rows={6}
                disabled={loading}
                onChange={(event) => onHtmlChange(event.target.value)}
              />
            </div>
          )}
        </section>
      </div>
      <section className={cx('requirement-generator-supplement')}>
        <div className={cx('requirement-generator-section-heading')}>
          <strong>需求描述与补充说明</strong>
          <span>可选</span>
        </div>
        <Input.TextArea
          aria-label="需求描述与补充说明"
          value={supplement}
          rows={6}
          disabled={loading}
          placeholder="可粘贴已有需求，或说明生成重点和素材用途。例如：以文档 1 的业务流程为主，结合 HTML 1 补充字段，图片 2 仅参考布局。"
          onChange={(event) => onSupplementChange(event.target.value)}
        />
        <Dragger
          aria-label="需求文档上传"
          className={cx(
            'requirement-generator-document-upload',
            requirementDocuments.length > 0 && 'requirement-generator-upload--selected'
          )}
          accept=".docx,.pdf,.txt,.md,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain,text/markdown"
          beforeUpload={beforeDocumentUpload}
          disabled={loading}
          multiple
          showUploadList={false}
        >
          {requirementDocuments.length > 0 ? (
            <div className={cx('requirement-generator-uploaded')}>
              <div
                className={cx(
                  'requirement-generator-html-list',
                  'requirement-generator-document-list'
                )}
              >
                {requirementDocuments.map((document, index) => (
                  <div className={cx('requirement-generator-html-item')} key={document.id}>
                    <span
                      className={cx('requirement-generator-filename')}
                      title={`文档 ${index + 1}：${document.name}`}
                    >
                      文档 {index + 1} · {document.name}
                    </span>
                    <span className={cx('requirement-generator-document-size')}>
                      {document.size >= 1024 * 1024
                        ? `${(document.size / 1024 / 1024).toFixed(1)} MB`
                        : `${Math.max(1, Math.ceil(document.size / 1024))} KB`}
                    </span>
                    <Button
                      type="link"
                      size="small"
                      htmlType="button"
                      disabled={loading}
                      onClick={(event) => {
                        event.stopPropagation()
                        onRemoveDocument(document.id)
                      }}
                    >
                      删除
                    </Button>
                  </div>
                ))}
              </div>
              {requirementDocuments.length < MAX_REQUIREMENT_DOCUMENTS && (
                <p className="ant-upload-hint">继续点击或拖拽可添加需求文档</p>
              )}
            </div>
          ) : (
            <>
              <p className="ant-upload-text">点击或拖拽上传需求文档</p>
              <p className="ant-upload-hint">
                DOCX、PDF、TXT、MD，最多 {MAX_REQUIREMENT_DOCUMENTS} 份，单份最大 10 MiB
              </p>
            </>
          )}
        </Dragger>
        <p className={cx('requirement-generator-document-note')}>
          生成时提取文档文字并综合分析；扫描版 PDF 需先进行 OCR，加密 PDF 暂不支持。
        </p>
      </section>
    </>
  )
}
