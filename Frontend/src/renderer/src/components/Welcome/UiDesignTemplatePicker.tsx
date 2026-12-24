import { CheckOutlined, EyeOutlined } from '@ant-design/icons'
import { Button, Modal, Typography } from 'antd'
import { useEffect, useMemo, useState } from 'react'
import type { ReactElement } from 'react'
import { getAvailableTemplates } from '../../service/templateService'
import { cx } from '../../utils'
import './UiDesignConfirmationPanel.less'
import './UiDesignTemplatePicker.less'

type Props = {
  open: boolean
  templateId?: string
  /** 产物工作台只记录模板草稿，生成由用户点击操作列按钮另行触发。 */
  deferGeneration?: boolean
  onSelect: (templateId: string) => void
  onClose: () => void
}

/** 共用设计稿模板选择弹窗：点击预览图才放大，点击卡片内按钮选中后由底部确定提交。 */
export default function UiDesignTemplatePicker({ open, templateId, deferGeneration = false, onSelect, onClose }: Props): ReactElement {
  const templates = useMemo(() => getAvailableTemplates(), [])
  const [selectedId, setSelectedId] = useState<string | null>(templateId || null)
  const [previewImage, setPreviewImage] = useState<{ src: string; name: string } | null>(null)

  // 每次打开弹窗时同步外部当前模板并重置临时预览，取消不会保留上次未确认的选择。
  useEffect(() => {
    if (!open) {
      setPreviewImage(null)
      return
    }
    setSelectedId(templateId || null)
    setPreviewImage(null)
  }, [open, templateId])

  // 放大预览开启时按 Esc 仅退出放大预览，避免直接把选模板弹窗一起关掉。
  useEffect(() => {
    if (!previewImage) return
    const handleKeyDown = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape') return
      event.stopPropagation()
      setPreviewImage(null)
    }
    window.addEventListener('keydown', handleKeyDown, true)
    return () => window.removeEventListener('keydown', handleKeyDown, true)
  }, [previewImage])

  /** 底部取消与右上角关闭统一丢弃本次未确认选择。 */
  const handleCancel = (): void => {
    setPreviewImage(null)
    onClose()
  }

  /** 仅在明确点击底部确定后才向调用方回传所选模板。 */
  const handleConfirm = (): void => {
    if (!selectedId) return
    setPreviewImage(null)
    onSelect(selectedId)
  }

  return (
    <Modal
      keyboard={!previewImage}
      open={open}
      title="选择页面模板"
      width={960}
      wrapClassName={cx('ui-design-template-picker-modal')}
      onCancel={handleCancel}
      footer={
        <div className={cx('ui-design-template-picker-footer')}>
          <Button onClick={handleCancel}>取消</Button>
          <Button type="primary" disabled={!selectedId} onClick={handleConfirm}>确定</Button>
        </div>
      }
    >
      <div className={cx('ui-design-template-cards')}>
        {templates.map((template) => {
          const isSelected = selectedId === template.manifest.id
          return (
            <div className={cx('ui-design-template-card', isSelected && 'selected')} key={template.manifest.id}>
              <div className={cx('ui-design-template-thumb')}>
                {template.manifest.previewImage ? (
                  <button
                    type="button"
                    className={cx('ui-design-template-thumb-button')}
                    aria-label={`放大查看${template.manifest.name}预览图`}
                    onClick={() => setPreviewImage({ src: template.manifest.previewImage!, name: template.manifest.name })}
                  >
                    <img src={template.manifest.previewImage} alt={template.manifest.name} draggable={false} />
                    <span className={cx('ui-design-template-thumb-mask')} aria-hidden="true">
                      <span className={cx('ui-design-template-thumb-mask-badge')}>
                        <EyeOutlined className={cx('ui-design-template-thumb-mask-icon')} />
                        <span>点击查看大图</span>
                      </span>
                    </span>
                  </button>
                ) : (
                  <div className={cx('ui-design-template-thumb-empty')}>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无预览图</Typography.Text>
                  </div>
                )}
              </div>
              <div className={cx('ui-design-template-card-body')}>
                <div className={cx('ui-design-template-card-head')}>
                  <Typography.Text className={cx('ui-design-template-name')} strong>{template.manifest.name}</Typography.Text>
                  <Button
                    size="small"
                    className={cx('ui-design-template-select-btn', isSelected && 'is-selected')}
                    icon={isSelected ? <CheckOutlined /> : undefined}
                    aria-pressed={isSelected}
                    onClick={() => setSelectedId(template.manifest.id)}
                  >
                    {isSelected ? '已选择' : '选择'}
                  </Button>
                </div>
                <Typography.Text className={cx('ui-design-template-desc')} title={template.manifest.description} type="secondary">
                  {template.manifest.description}
                </Typography.Text>
              </div>
            </div>
          )
        })}
      </div>
      <Typography.Text className={cx('ui-design-template-picker-hint')}>
        {deferGeneration
          ? '模板只定版式与结构。点击预览图可放大查看，选中模板并点击“确定”后，回到页面点击“生成”才会填入本页真实内容。'
          : '模板只定版式与结构（表格/表单/页签等）。点击预览图可放大查看，选中模板并点击“确定”后，将按所选版式重新生成本页设计稿。'}
      </Typography.Text>
      {previewImage ? (
        <div
          className={cx('ui-design-template-image-zoom')}
          role="dialog"
          aria-modal="true"
          aria-label={`${previewImage.name}预览大图`}
          onClick={() => setPreviewImage(null)}
        >
          <img
            src={previewImage.src}
            alt={`${previewImage.name}预览大图`}
            draggable={false}
            onClick={(event) => event.stopPropagation()}
          />
          <span className={cx('ui-design-template-image-zoom-tip')}>点击空白处或按 Esc 退出放大预览</span>
        </div>
      ) : null}
    </Modal>
  )
}
