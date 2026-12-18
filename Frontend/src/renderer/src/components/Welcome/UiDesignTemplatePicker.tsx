import { EyeOutlined } from '@ant-design/icons'
import { Modal, Typography } from 'antd'
import { useMemo, useState } from 'react'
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

/** 共用设计稿模板选择与悬浮预览；是否立即生成由调用方明确决定。 */
export default function UiDesignTemplatePicker({ open, templateId, deferGeneration = false, onSelect, onClose }: Props): ReactElement {
  const templates = useMemo(() => getAvailableTemplates(), [])
  const [previewImage, setPreviewImage] = useState<string | null>(null)
  return (
    <Modal cancelText="取消" footer={null} open={open} title="选择页面模板" width={960}
      wrapClassName={cx('ui-design-template-picker-modal')}
      onCancel={() => { setPreviewImage(null); onClose() }}>
      <div className={cx('ui-design-template-cards')}>
        {templates.map((template) => (
          <div className={cx('ui-design-template-card', templateId === template.manifest.id && 'selected')}
            key={template.manifest.id} onClick={() => { setPreviewImage(null); onSelect(template.manifest.id) }}>
            <div className={cx('ui-design-template-thumb')}
              onMouseEnter={() => setPreviewImage(template.manifest.previewImage || null)}
              onMouseLeave={() => setPreviewImage(null)}>
              {template.manifest.previewImage ? <>
                <img src={template.manifest.previewImage} alt={template.manifest.name} draggable={false} />
                <div className={cx('ui-design-template-thumb-mask')}>
                  <EyeOutlined className={cx('ui-design-template-thumb-mask-icon')} />
                </div>
              </> : <div className={cx('ui-design-template-thumb-empty')}>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>暂无预览图</Typography.Text>
              </div>}
            </div>
            <div className={cx('ui-design-template-card-body')}>
              <Typography.Text className={cx('ui-design-template-name')} strong>{template.manifest.name}</Typography.Text>
              <Typography.Text className={cx('ui-design-template-desc')} title={template.manifest.description} type="secondary">
                {template.manifest.description}
              </Typography.Text>
            </div>
          </div>
        ))}
      </div>
      <Typography.Text className={cx('ui-design-template-picker-hint')}>
        {deferGeneration
          ? '模板只定版式与结构。选择后返回当前页面，点击“生成”才会填入本页真实内容；选择模板本身不会启动生成。'
          : '模板只定版式与结构（表格/表单/页签等），点击后由Studio把本页真实信息与操作填入该版式，需重新生成一次，期间该页显示「生成中」。内容与「换一换」一致，只是版式由你指定。'}
      </Typography.Text>
      {previewImage ? <div className={cx('ui-design-template-image-zoom')}>
        <img src={previewImage} alt="模板预览" draggable={false} />
      </div> : null}
    </Modal>
  )
}
