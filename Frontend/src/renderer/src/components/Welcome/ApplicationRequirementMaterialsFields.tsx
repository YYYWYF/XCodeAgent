import { Form, Input } from 'antd'
import type { FormInstance } from 'antd'
import type { ReactElement } from 'react'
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

/** 在应用需求描述项内组合编辑器和材料区，同时保持各字段独立注册与校验。 */
export default function ApplicationRequirementMaterialsFields({
  form, disabled, id, value, onChange
}: Props): ReactElement {
  const images = Form.useWatch('requirementImages', form) ?? []
  const files = Form.useWatch('requirementFiles', form) ?? []
  const description = Form.useWatch('senario', form) ?? ''
  const authorizationEnabled = Form.useWatch(['authorization', 'enabled'], form) ?? false
  const context = `用户补充需求：${description}\n权限控制：${authorizationEnabled ? '启用' : '不启用'}`
  return <>
    {/* 隐藏字段只负责注册、重置和校验，材料与描述分别显式回填，避免互相覆盖受控值。 */}
    <Form.Item name="requirementFiles" initialValue={[]} hidden><Input /></Form.Item>
    <Form.Item name="requirementMaterialsMerged" initialValue={false} hidden><Input /></Form.Item>
    <Form.Item name="requirementImages" initialValue={[]} hidden
      dependencies={['requirementFiles', 'requirementMaterialsMerged']}
      rules={[{
        /** 失败、待识别和未合并的材料不能静默略过，必须由用户重试、移除或确认合并。 */
        validator: (_rule, currentImages?: ApplicationDraft['requirementImages']) => {
          const currentFiles = form.getFieldValue('requirementFiles') as ApplicationDraft['requirementFiles'] ?? []
          if ((currentImages?.length ?? 0) > MAX_REQUIREMENT_IMAGES) {
            return Promise.reject(new Error(`UI 截图最多添加 ${MAX_REQUIREMENT_IMAGES} 张，请移除多余截图。`))
          }
          if (currentFiles.length > MAX_REQUIREMENT_FILES || countRequirementFileUnits(currentFiles) > MAX_REQUIREMENT_FILES) {
            return Promise.reject(new Error(`PRD 文档与 HTML 原型合计最多支持 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目），请移除部分材料后再创建。`))
          }
          if (currentImages?.some((image) => image.status !== 'recognized' || !image.evidence) ||
              currentFiles.some((file) => file.status !== 'recognized' || !file.evidence?.entries.length)) {
            return Promise.reject(new Error('请等待材料识别完成，并重试或移除失败材料。'))
          }
          if ((currentImages?.length || currentFiles.length) && !form.getFieldValue('requirementMaterialsMerged')) {
            return Promise.reject(new Error('请点击“材料合并”，将材料摘要整理到需求描述后再创建。'))
          }
          return Promise.resolve()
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
      onDescriptionChange={onChange}
      onMergedChange={(next) => form.setFields([{ name: 'requirementMaterialsMerged', value: next }])}
      disabled={disabled}
    >
      {(uploadActions, materialContent) => <RequirementDescriptionEditor
        id={id} value={value} onChange={onChange} rows={18}
        leadingActions={uploadActions} beforeInput={materialContent} />}
    </RequirementMaterialInputs>
  </>
}
