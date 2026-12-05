import { createElement, type ReactNode } from 'react'

export const feedback = { success: [] as unknown[], errors: [] as unknown[], modal: [] as unknown[], values: {} as unknown, fills: [] as unknown[] }
const form = {
  /** 表单校验结果由测试场景提供，保存编排仍执行真实组件代码。 */
  validateFields: async () => feedback.values,
  /** 记录真实保存回调的表单回填。 */
  setFieldsValue: (value: unknown) => { feedback.fills.push(value) }
}
export const Form = { useForm: () => [form] }
export const message = {
  /** 记录成功反馈，核对一次保存只提示一次。 */
  success: (value: unknown) => { feedback.success.push(value) },
  /** 记录安全失败提示，不挂载全局 portal。 */
  error: (value: unknown) => { feedback.errors.push(value) }
}
export const Modal = { success: (value: unknown) => { feedback.modal.push(value) } }

/** 保留交互按钮与回调，省略 Ant Design 自身的浏览器布局。 */
export function Button({ children, onClick, disabled, loading, ...props }: { children?: ReactNode; onClick?: () => void; disabled?: boolean; loading?: boolean; [key: string]: unknown }) {
  return createElement('button', { ...props, onClick, disabled, 'data-loading': loading }, children)
}
/** 在测试树中保留非阻断提醒的真实内容。 */
export function Alert({ message: title, description }: { message: ReactNode; description?: ReactNode }) {
  return createElement('aside', { role: 'alert' }, title, description)
}
/** 仅为设置页的锚点提供宿主容器。 */
export function Anchor({ children }: { children?: ReactNode }) { return createElement('nav', null, children) }
Anchor.Link = () => null
/** 保留标题而不引入字体与布局测量。 */
function Title({ children }: { children?: ReactNode }) { return createElement('h4', null, children) }
export const Typography = { Title }
/** 图标不是本次保存行为测试的目标。 */
export function SaveOutlined() { return null }
export const AppstoreOutlined = SaveOutlined, LockOutlined = SaveOutlined, SettingOutlined = SaveOutlined, CloseOutlined = SaveOutlined
/** 表单字段校验属于既有测试，此处隔离表单布局以测试真实保存及刷新链路。 */
export default function ApplicationForm() { return createElement('form') }
