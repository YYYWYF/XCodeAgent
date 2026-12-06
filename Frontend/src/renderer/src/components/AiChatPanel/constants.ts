import type { ChatCopy } from './types'

// 对话与右侧工作区默认各占一半，切换内容后保留用户拖动调整的比例。
export const DEFAULT_ASSISTANT_PANEL_RATIO = 0.5
// 开发阶段为左侧文档留出更多空间，右侧对话默认占三成。
export const DEVELOPMENT_ASSISTANT_PANEL_RATIO = 0.3
export const MIN_ASSISTANT_PANEL_RATIO = 0.3
export const MIN_RIGHT_PANEL_RATIO = 0.2
export const SPLIT_HANDLE_WIDTH = 10

export const chatCopy: ChatCopy = {
  frontend: {
    title: '应用开发助手',
    description: '通过 Workflow 统一推进需求判断、计划、构建、验证和交付。',
    placeholder: '描述你想微调的页面或 API，例如修改文案、样式或接口逻辑…',
    label: 'Workflow 输出'
  },
  backend: {
    title: '应用开发助手',
    description: '通过 Workflow 统一推进接口、数据模型、服务逻辑和验证。',
    placeholder: '描述你想微调的页面或 API，例如修改文案、样式或接口逻辑…',
    label: 'Workflow 输出'
  }
}
