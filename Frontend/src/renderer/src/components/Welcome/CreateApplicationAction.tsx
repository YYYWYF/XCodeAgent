import { PlusOutlined } from '@ant-design/icons'
import { Form, message, Modal } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { useBranchNameValidation } from '../../hooks/useBranchNameValidation'
import { MAX_REQUIREMENT_DESCRIPTION_LENGTH } from '../../constants/applicationRequirements'
import { initializeApplication } from '../../service/applicationLifecycle'
import { validateBranchName, validateRepoUrl } from '../../service/repositoryBranch'
import { prepareRequirementImageUploads } from '../../service/requirementMaterials'
import { prepareRequirementFileUploads } from '../../service/requirementMaterialFiles'
import { createPagePlanningThreadId } from '../../service/applicationPagePlanning'
import { emitApplicationVersionCreated, emitTelemetryEvent } from '../../service/telemetry'
import { encryptSensitiveDatasourceFields } from '../../service/databaseCredentialCrypto'
import type { ApplicationConfig, ApplicationDraft, ApplicationLifecycle } from '../../typings'
import { cx } from '../../utils'
import ApplicationForm from './ApplicationForm'
import { validateRequirementMaterialsError } from './ApplicationRequirementMaterialsFields'
import WelcomeActionCard from './WelcomeActionCard'
import WelcomeModalTitle from './WelcomeModalTitle'
import './ApplicationFormModal.less'
import './WelcomeModal.less'
import { saveApplication } from './applicationService'
import { buildApplicationSchema, createApplicationId, formatError, pathBasename } from './utils'

type Props = {
  onStartPlanning: (
    application: ApplicationConfig,
    threadId: string,
    lifecycle: ApplicationLifecycle
  ) => void
  theme: 'dark' | 'light'
}

/** 按新建应用表单的全部校验规则计算「创建并规划页面」按钮的禁用原因；返回 null 表示已全部通过。 */
export function getCreateApplicationDisabledReason(input: {
  projectPath: string
  appName: string
  senario: string
  primaryColor: string
  repoUrl: string
  branchName: string
  requirementImages: ApplicationDraft['requirementImages']
  requirementFiles: ApplicationDraft['requirementFiles']
  branchChecking: boolean
  branchError?: string | null
}): string | null {
  const materialError = validateRequirementMaterialsError(
    input.requirementImages ?? [],
    input.requirementFiles ?? []
  )
  if (materialError) return materialError
  if (!input.projectPath.trim()) return '请选择项目创建位置'
  if (!input.appName.trim()) return '请填写应用名称'
  if (input.senario.length > MAX_REQUIREMENT_DESCRIPTION_LENGTH) {
    return `应用需求描述最多支持 ${MAX_REQUIREMENT_DESCRIPTION_LENGTH.toLocaleString('en-US')} 字，请精简后再创建。`
  }
  const repoError = validateRepoUrl(input.repoUrl)
  if (repoError) return repoError
  if (!input.branchName.trim()) return '请输入版本号'
  const branchFormatError = validateBranchName(input.branchName)
  if (branchFormatError) return branchFormatError
  if (input.branchChecking) return '正在校验版本号分支…'
  if (input.branchError) return input.branchError
  if (!/^#[0-9a-fA-F]{6}$/.test(input.primaryColor)) return '主题色必须是 #RRGGBB 格式'
  return null
}

// 创建应用基础配置，并把新应用交给独立的全屏规划页。
export default function CreateApplicationAction({ onStartPlanning, theme }: Props): JSX.Element {
  const [form] = Form.useForm<ApplicationDraft>()
  const [modalOpen, setModalOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const creatingRef = useRef(false)
  const [selectingParent, setSelectingParent] = useState(false)
  const creationIdentity = useRef({ id: createApplicationId(), threadId: createPagePlanningThreadId() })
  const branchEdited = useRef(false)
  const projectPathValue = Form.useWatch('projectPath', form) ?? ''
  const appNameValue = Form.useWatch('appName', form) ?? ''
  const senarioValue = Form.useWatch('senario', form) ?? ''
  const primaryColorValue = Form.useWatch(['theme', 'primaryColor'], form) ?? '#6b3cf0'
  const branchName = Form.useWatch('branchName', form) ?? 'v1_0'
  const repoUrl = Form.useWatch('repoUrl', form) ?? ''
  const requirementImages = Form.useWatch('requirementImages', form) ?? []
  const requirementFiles = Form.useWatch('requirementFiles', form) ?? []
  const branchValidation = useBranchNameValidation({
    enabled: modalOpen, repoUrl, branchName, localNames: [], suggestionBase: 'v1_0', includeBase: true
  })
  const createDisabledReason = getCreateApplicationDisabledReason({
    projectPath: projectPathValue,
    appName: appNameValue,
    senario: senarioValue,
    primaryColor: primaryColorValue,
    repoUrl,
    branchName,
    requirementImages,
    requirementFiles,
    branchChecking: branchValidation.checking,
    branchError: branchValidation.error
  })
  useEffect(() => {
    // 只调整未手动修改的默认值；用户输入后只展示推荐，不再自动覆盖。
    if (modalOpen && !branchEdited.current && !creating && branchValidation.suggestion) {
      // 只更新分支字段，避免整体合并重建管理员数组、清除提交后刚显示的校验错误。
      form.setFields([{ name: 'branchName', value: branchValidation.suggestion }])
    }
  }, [modalOpen, creating, branchValidation.suggestion, form])

  // 打开应用基础配置弹窗。
  const openModal = (): void => {
    setModalOpen(true)
  }

  // 调用桌面端目录选择器填写项目创建位置。
  const handleSelectProjectParent = async (): Promise<void> => {
    setSelectingParent(true)
    try {
      const workspaceApi = window.devAgentStudio?.workspace
      if (!workspaceApi?.selectDirectory) {
        message.warning('当前环境不能打开系统目录选择器，请在桌面客户端中使用。')
        return
      }

      const result = await workspaceApi.selectDirectory({ title: '选择新应用的创建位置' })
      if (!result.canceled && result.path) {
        form.setFieldsValue({ projectPath: result.path })
      }
    } catch (error) {
      message.error(formatError(error, '选择文件夹失败'))
    } finally {
      setSelectingParent(false)
    }
  }

  // 完整创建成功后才保存首页索引，并进入规划页。
  const handleCreateApplication = async (): Promise<void> => {
    if (creatingRef.current) return
    creatingRef.current = true
    setCreating(true)
    try {
      try {
        await form.validateFields()
      } catch {
        // 表单校验失败时就地展示错误并给出顶部轻提示；隐藏材料字段映射回可见的 senario 区域滚动定位。
        const hiddenMaterialFields = new Set(['requirementImages', 'requirementFiles'])
        const invalidFields = form.getFieldsError().filter((field) => field.errors.length > 0)
        const firstInvalidField = invalidFields.find((field) => !hiddenMaterialFields.has(String(field.name[0]))) ?? invalidFields[0]
        if (firstInvalidField) {
          const targetField = hiddenMaterialFields.has(String(firstInvalidField.name[0]))
            ? ['senario']
            : firstInvalidField.name
          try {
            form.scrollToField(targetField, { block: 'center' })
          } catch {
            // 非完整浏览器 DOM 环境可能不支持滚动定位，不能把表单校验误报成创建异常。
          }
          if (firstInvalidField.errors[0]) {
            message.warning(firstInvalidField.errors[0])
          }
        }
        return
      }
      // 关闭能力的字段未挂载，校验结果只含已注册字段；提交仍须保留完整初始化草稿。
      const values = form.getFieldsValue(true) as ApplicationDraft
      if (!window.devAgentStudio?.isElectron) {
        throw new Error('当前环境不能创建本地项目目录，请在桌面客户端中使用。')
      }

      const projectPath = values.projectPath.trim()
      // 点击确认时复检，冲突或查询失败保留弹窗与输入，不创建目录。
      if (!(await branchValidation.validate())) return
      const schema = buildApplicationSchema(values)
      const persistedSchema = await encryptSensitiveDatasourceFields(schema)
      const planningThreadId = creationIdentity.current.threadId
      const application: ApplicationConfig = {
        ...persistedSchema,
        id: creationIdentity.current.id,
        name: persistedSchema.appName,
        workspaceRoot: projectPath,
        projectParentPath: '',
        projectDirectoryName: pathBasename(projectPath),
        source: 'new',
        legacyTheme: 'custom',
        legacyLayout: 'side-nav',
        enableTabs: false,
        pages: ['默认页面'],
        defaultPage: '默认页面',
        hasDynamicRoutes: false,
        lastOpenedAt: Date.now()
      }
      // 仅提交已成功识别的材料，未识别或识别失败的材料忽略且不进入设计阶段上下文。
      const recognizedImages = (values.requirementImages ?? []).filter(
        (image) => image.status === 'recognized' && Boolean(image.evidence)
      )
      const recognizedFiles = (values.requirementFiles ?? []).filter(
        (file) => file.status === 'recognized' && Boolean(file.evidence?.entries.length)
      )
      const imageUploads = await prepareRequirementImageUploads(recognizedImages)
      const fileUploads = await prepareRequirementFileUploads(recognizedFiles)
      const created = await initializeApplication(application, persistedSchema, planningThreadId, imageUploads, fileUploads)
      const persistedApplication = await saveApplication({ ...created.application, planningThreadId })
      // 业务功能埋点：新建应用完成
      emitTelemetryEvent({
        record_id: `application_created:${persistedApplication.id}`,
        identity: { project_id: persistedApplication.id },
        data: { event_name: 'application_created', payload: { creation_source: 'new_app' } }
      }, persistedApplication.workspaceRoot || projectPath)
      emitApplicationVersionCreated(persistedApplication)

      setModalOpen(false)
      onStartPlanning(persistedApplication, planningThreadId, created.lifecycle)
      creationIdentity.current = { id: createApplicationId(), threadId: createPagePlanningThreadId() }
    } catch (error) {
      message.error(formatError(error, '创建应用失败'))
    } finally {
      creatingRef.current = false
      setCreating(false)
    }
  }

  return (
    <>
      <WelcomeActionCard
        buttonIcon={<PlusOutlined />}
        buttonLabel="新建应用"
        description="配置应用名称、主题和项目位置，开始规划页面。"
        icon={<PlusOutlined />}
        onClick={openModal}
        primary
        title="新建应用"
      />

      <Modal
        afterClose={() => {
          form.resetFields()
          branchEdited.current = false
        }}
        cancelText="取消"
        confirmLoading={creating}
        destroyOnClose
        maskClosable={false}
        maskTransitionName=""
        okText="创建并规划页面"
        okButtonProps={{
          disabled: Boolean(createDisabledReason),
          title: createDisabledReason ?? undefined
        }}
        cancelButtonProps={{ disabled: creating }}
        closable={!creating}
        onCancel={() => { if (!creatingRef.current) setModalOpen(false) }}
        onOk={handleCreateApplication}
        open={modalOpen}
        style={{ top: 24 }}
        title={
          <WelcomeModalTitle
            description="定义应用骨架、创建位置和基础能力"
            icon={<PlusOutlined />}
            title="新建应用"
          />
        }
        transitionName=""
        width={860}
        wrapClassName={cx('welcome-modal', 'create-application-modal', `theme-${theme}`)}
      >
        <ApplicationForm
          form={form}
          branchValidation={branchValidation}
          onBranchNameEdited={() => { branchEdited.current = true }}
          disabled={creating}
          onSelectProjectParent={handleSelectProjectParent}
          selectingParent={selectingParent}
        />
      </Modal>
    </>
  )
}
