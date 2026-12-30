import { Form, Input } from 'antd'
import type { FormInstance } from 'antd'
import { useEffect, type ReactElement } from 'react'
import { MAX_REQUIREMENT_IMAGES } from '../../service/requirementMaterials'
import { MAX_REQUIREMENT_FILES, countRequirementFileUnits } from '../../service/requirementMaterialFiles'
import type { ApplicationDraft } from '../../typings'
import RequirementDescriptionEditor from '../RequirementDescriptionEditor'
import RequirementMaterialInputs from '../RequirementDescriptionEditor/MaterialInputs'

type Props = {
  form: FormInstance<ApplicationDraft>
  disabled?: boolean
  id?: string
  value?: string
  onChange?: (value: string) => void
}

/**
 * 校验材料状态是否允许提交创建：
 * - 只要有正在识别或排队等待识别的材料即阻断创建；
 * - 识别失败或未成功识别的材料忽略，不阻断创建且不进入规划上下文；
 * - 已识别成功的材料仍受 4 张截图 / 64 份展开条目硬上限约束。
 */
export function validateRequirementMaterialsError(
  currentImages: ApplicationDraft['requirementImages'] = [],
  currentFiles: ApplicationDraft['requirementFiles'] = []
): string | null {
  const recognizing = [...currentImages, ...currentFiles].some(
    (item) => item.status === 'recognizing' || item.status === 'pending'
  )
  if (recognizing) {
    return '材料正在识别中，请等待识别完成后再创建。'
  }
  const recognizedImages = currentImages.filter((image) => image.status === 'recognized' && Boolean(image.evidence))
  if (recognizedImages.length > MAX_REQUIREMENT_IMAGES) {
    return `UI 截图最多添加 ${MAX_REQUIREMENT_IMAGES} 张，请移除多余截图。`
  }
  const recognizedFiles = currentFiles.filter(
    (file) => file.status === 'recognized' && Boolean(file.evidence?.entries.length)
  )
  if (recognizedFiles.length > MAX_REQUIREMENT_FILES || countRequirementFileUnits(recognizedFiles) > MAX_REQUIREMENT_FILES) {
    return `PRD 文档与 HTML 原型合计最多支持 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目），请移除部分材料后再创建。`
  }
  return null
}

/** 在应用需求描述项内组合编辑器和材料区，同时保持各字段独立注册与校验。 */
export default function ApplicationRequirementMaterialsFields({
  form, disabled, id, value, onChange
}: Props): ReactElement {
  const images = Form.useWatch('requirementImages', form) ?? []
  const files = Form.useWatch('requirementFiles', form) ?? []
  const description = Form.useWatch('senario', form) ?? ''
  const authorizationEnabled = Form.useWatch(['authorization', 'enabled'], form) ?? false
  const context = `用户补充需求：${description}\n权限控制：${authorizationEnabled ? '启用' : '不启用'}`

  // form.setFields 不会触发 AntD dependencies 重校验；材料状态变化时主动刷新已展示的 senario 错误。
  useEffect(() => {
    if (form.getFieldError('senario').length > 0) {
      void form.validateFields(['senario']).catch(() => {})
    }
  }, [form, images, files])

  return <>
    {/* 隐藏字段只负责注册、重置和校验，材料与描述分别显式维护，避免互相覆盖受控值。 */}
    <Form.Item name="requirementFiles" initialValue={[]} hidden><Input /></Form.Item>
    <Form.Item name="requirementImages" initialValue={[]} hidden
      dependencies={['requirementFiles']}
      rules={[{
        /** 仅阻断仍在识别中的材料及超限已识别材料，失败材料自动忽略不阻断。 */
        validator: (_rule, currentImages?: ApplicationDraft['requirementImages']) => {
          const currentFiles = form.getFieldValue('requirementFiles') as ApplicationDraft['requirementFiles'] ?? []
          const error = validateRequirementMaterialsError(currentImages ?? [], currentFiles)
          return error ? Promise.reject(new Error(error)) : Promise.resolve()
        }
      }]}
    ><Input /></Form.Item>
    <RequirementMaterialInputs
      value={images}
      onChange={(next) => form.setFields([{ name: 'requirementImages', value: next }])}
      files={files}
      onFilesChange={(next) => form.setFields([{ name: 'requirementFiles', value: next }])}
      description={value ?? description}
      recognitionContext={context}
      disabled={disabled}
    >
      {(uploadActions, materialContent) => <RequirementDescriptionEditor
        id={id} value={value} onChange={onChange} rows={18}
        leadingActions={uploadActions} beforeInput={materialContent} />}
    </RequirementMaterialInputs>
  </>
}
