import type { WorkspaceCodeChangeSet } from './codeChanges'
import type { PreviewAuthorizationAdvisory } from './previewAuthorization'
import type { ToolApproval } from '../service/workspaceTools'
import type {
  RecoveryActionPlan,
  RecoveryFailureDiagnostic
} from '../service/recoveryActionPlan'

export type WorkflowEvent = {
  type: string
  runId?: string
  threadId?: string
  nodeName?: string
  node?: {
    id?: string
    label?: string
  }
  status?: string
  message?: string
  data?: Record<string, unknown>
  timestamp?: string
  attempt?: number
  iterationKind?: string
}

export type WorkflowSummary = {
  status?: string
  message?: string
  failureDiagnostic?: RecoveryFailureDiagnostic
  phase?: string
  previewUrl?: string
  launchResult?: WorkflowLaunchResult
  launchProgress?: WorkflowLaunchProgress
  acceptanceRequest?: WorkflowAcceptanceRequest
  artifacts?: Record<string, string>
  clarification?: WorkflowClarification
  requirementsConfirmed?: boolean
  smallTaskTasks?: WorkflowSmallTask[]
  smallTaskResults?: WorkflowSmallTaskResult[]
  smallTaskHandoff?: WorkflowSmallTaskHandoff
  buildSummary?: WorkflowBuildSummary
  buildTaskPlan?: WorkflowBuildTaskPlan
  buildExecutionScope?: WorkflowBuildExecutionScope
  lastPersistedBuildExecutionScope?: WorkflowBuildExecutionScope
  buildTaskPlanPersisted?: boolean
  buildTaskPlanConfirmation?: WorkflowClarification
  testTarget?: WorkflowTestTarget
  unitTestSummary?: Record<string, unknown>
  unitTestResults?: Array<Record<string, unknown>>
  unitTestReport?: Record<string, unknown>
  unitTestGeneration?: Record<string, unknown>
  unitTestGenerationContext?: Record<string, unknown>
  reviewPhaseConfirmation?: WorkflowClarification
  acceptancePhaseConfirmation?: WorkflowClarification
  testReportResult?: WorkflowTestReportResult
  codeReviewResult?: WorkflowCodeReviewResult
  codeReviewScan?: WorkflowCodeReviewScan
  codeReviewRepair?: WorkflowCodeReviewRepair
  codeReviewRetry?: WorkflowCodeReviewRetry
  unitTestQualityGatePassed?: boolean
  unitTestGatePassed?: boolean
  unitTestNextAction?: string
  unitTestDecision?: 'run' | 'skip' | string
  unitTestBuildCodeChanges?: WorkspaceCodeChangeSet
  unitTestBuildDiffCaptured?: boolean
  unitTestRepairTaskPlan?: Record<string, unknown>
  unitTestRepairAttempts?: Record<string, number>
  unitTestRepairIteration?: number
  unitTestMaxRepairIterations?: number
  repairReturnNode?: 'unit_test' | 'integration_test' | string
  lifecycle?: ApplicationLifecycle
  templatePreparation?: WorkflowTemplatePreparation
  revisionImpact?: WorkflowRevisionImpact
  revisionContinuation?: WorkflowRevisionContinuation
  revisionDraft?: WorkflowRevisionDraft
  productConversationResult?: WorkflowProductConversationResult
  [key: string]: unknown
}

export type WorkflowProductConversationResult = {
  kind:
    | 'chat'
    | 'read_only'
    | 'requirement_change'
    | 'ui_change'
    | 'clarification'
    | 'out_of_scope'
  mutating: boolean
  response: string
  presentation: {
    artifactPresentation: 'preserve' | 'replace_on_revision'
  }
}

/** Template Reconcile V2 durable Attempt 投影；用于刷新后恢复模板准备进度。 */
export type WorkflowTemplatePreparation = {
  operationType: 'UPDATE' | string
  attemptId?: string
  retryOf?: string | null
  status: 'RUNNING' | 'SUCCEEDED' | 'FAILED' | string
  phase: string
  completedOperations: number
  totalOperations: number
  retryable: boolean
  errorCode?: string | null
  errorMessage?: string | null
  startedAt?: string
  updatedAt?: string
  logs?: Array<{
    timestamp: string
    phase: string
    level: 'INFO' | 'ERROR' | string
    message: string
  }>
}

export type WorkflowFormalRevisionBranch =
  | 'design_stage_revision'
  | 'workbench_plan_revision'

export type WorkflowRevisionImpact = {
  interactionId: string
  formalBranch: WorkflowFormalRevisionBranch
  revisionType:
    | 'requirement_scope_change'
    | 'product_behavior_change'
    | 'ui_visual_change'
    | 'technical_contract_change'
    | 'endpoint_implementation_change'
    | 'data_source_change'
  earliestArtifact:
    | 'requirement-spec'
    | 'product-plan'
    | 'ui-design'
    | 'technical-plan'
  affectedArtifacts: string[]
  affectedResources: string[]
  reason: string
  risks: string[]
  /** 只读确认 JSON 的逐条定位证据；不包含 Markdown 文档内容。 */
  evidence: WorkflowContractEvidence[]
  analysisStatus?: 'completed' | 'insufficient_evidence' | string
  status: 'pending' | 'approved' | 'rejected' | 'expired'
}

export type WorkflowContractEvidence = {
  artifactKey: string
  jsonPointer: string
  selector?: Record<string, string>
  artifactSha256?: string
  contractStage: 'requirement_design' | 'planning_design' | string
  existingFact: string
  requestedChange: string
  conflictRelation:
    | 'contradicts'
    | 'removes'
    | 'reassigns'
    | 'modifies'
    | 'preserves'
    | string
  reason: string
}

export type WorkflowRevisionContinuation = {
  changeId: string
  formalBranch: WorkflowFormalRevisionBranch
  action: 'continue_revision_build'
  planningThreadId: string
}

export type WorkflowRevisionDraft = {
  artifactKey: string
  draftSha256: string
  basedOn: Array<{ artifactKey: string; sha256: string }>
  status: 'pending_user_confirmation'
}

export type WorkflowRevisionDraftInteraction = {
  changeId: string
  interactionId: string
  basedOnLifecycleRevision: number
  artifactKey: string
  draftSha256: string
  action: 'confirm' | 'revise' | 'discard'
  feedback?: string
}

/** 项目启动子图通过 AG-UI 实时投影的当前子步骤。 */
export type WorkflowLaunchProgress = {
  stage?: 'structure' | 'backend' | 'frontend' | 'ready' | string
  status?: 'pending' | 'running' | 'completed' | 'skipped' | 'failed' | string
  message?: string
}

export type WorkflowBuildSummary = {
  status?: string
  retryable_failures?: number
  retryable_task_ids?: string[]
  retry_available?: boolean
  recovery_available?: boolean
  recovery_task_ids?: string[]
  recovery_mode?: 'retry' | 'repair' | string
  retry_requested?: boolean
  retry_message?: string
  repairable_failures?: number
  requires_confirmation?: number
  [key: string]: unknown
}

export type WorkflowLaunchPart = {
  status?: string
  message?: string
  preview_url?: string
  reason?: string
  [key: string]: unknown
}

export type WorkflowLaunchResult = {
  attempt_id?: string
  status?: string
  message?: string
  preview_url?: string
  server?: Record<string, unknown>
  backend?: WorkflowLaunchPart
  frontend?: WorkflowLaunchPart
  failed_stage?: string
  authorization_advisory?: PreviewAuthorizationAdvisory | null
  [key: string]: unknown
}

export type WorkflowAcceptanceRequest = {
  status?: string
  message?: string
  preview_url?: string
  server?: Record<string, unknown>
  [key: string]: unknown
}

/** 前后端代码审查节点返回的只读扫描结果。 */
export type WorkflowCodeReviewResult = {
  status?: 'completed' | string
  reviewMode?: 'full' | 'diff'
  reviewFileCount?: number
  skippedFileCount?: number
  summary?: string
  reportPath?: string
  issueCount?: number
  truncated?: boolean
  loadedSkills?: string[]
  targets?: Array<{
    side?: 'frontend' | 'backend' | string
    root?: string
    status?: 'completed' | 'skipped' | string
    scannedFileCount?: number
    warning?: string
  }>
  issues?: Array<{
    id?: string
    side?: 'frontend' | 'backend' | string
    ruleId?: string
    severity?: 'critical' | 'high' | 'medium' | 'low' | string
    title?: string
    summary?: string
    file?: string
    line?: number
  }>
}

/** 代码审查运行期间的瞬态当前文件。 */
export type WorkflowCodeReviewScan = {
  status: 'running'
  currentFile: string
}

/** 测试阶段生成的用户可读 Markdown 报告。 */
export type WorkflowTestReportResult = {
  reportPath?: string
}

/** 代码审查一键修复及独立构建检查状态。 */
export type WorkflowCodeReviewRepair = {
  status?:
    | 'not_required'
    | 'awaiting_user'
    | 'repairing'
    | 'building'
    | 'completed'
    | 'failed'
    | string
  iteration?: number
  maxIterations?: number
  requestedIssueCount?: number
  attemptedIssueIds?: string[]
  summary?: string
  changedFiles?: string[]
  buildChecks?: Array<{
    id?: string
    name?: string
    layer?: string
    status?: 'running' | 'passed' | 'skipped' | 'failed' | string
    evidence?: string
  }>
  failure?: string
}

export type WorkflowAcceptanceAdjustmentType =
  | 'local_fix'
  | 'page_design_change'
  | 'endpoint_change'
  | 'data_source_change'
  | 'project_plan_change'

export type WorkflowAcceptanceAdjustment = {
  type: WorkflowAcceptanceAdjustmentType
  feedback: string
}

export type WorkflowClarificationQuestion = {
  id?: string
  header?: string
  question?: string
  type?: 'choice' | 'text' | 'yesno'
  dimension?: string
  default_assumption?: string
  placeholder?: string
  multiSelect?: boolean
  allowOther?: boolean
  options?: Array<{
    label?: string
    description?: string
    value?: string
  }>
}

export type WorkflowClarificationChoiceAnswer = {
  selected: string | string[]
  other?: string
}

export type WorkflowDetailReviewTarget = {
  target_type: 'page' | 'endpoint' | 'entity'
  target_id: string
  name?: string
  entity_id?: string
  description?: string
  module_id?: string
  data_source_type?: string
  design_stage?: string
  fields?: Array<Record<string, unknown>>
  default_constraints?: Array<Record<string, unknown>>
  table_design?: Record<string, unknown>
  database_design?: Record<string, unknown>
  external_api_design?: WorkflowExternalApiDesign
  related_endpoints?: WorkflowExternalApiEndpointRef[]
  static_design?: Record<string, unknown>
  database_execution?: Record<string, unknown>
  table_operations_executed?: boolean
  business_rules?: Array<Record<string, unknown>>
  relationships?: Array<Record<string, unknown>>
  path?: string
  page_goal?: string
  basic_layout?: Record<string, unknown>
  layout_design?: Record<string, unknown>
  interactions?: string[]
  state_feedback?: Array<Record<string, unknown>>
  operation_interactions?: Array<Record<string, unknown>>
  operation_visibility?: Array<Record<string, unknown>>
  page_navigation?: Array<Record<string, unknown>>
  permissions?: string[]
  states?: string[]
  api_dependencies?: Array<Record<string, unknown>>
  response_bindings?: Array<Record<string, unknown>>
  acceptance_criteria?: string[]
  dependent_pages?: Array<Record<string, unknown>>
  api_contract_id?: string
  endpoint_id?: string
  data_source_id?: string
  method?: string
  summary?: string
  data_usage?: Record<string, unknown>
  endpoint_decision?: Record<string, unknown>
  interface_design?: Record<string, unknown>
  processing_logic?: string[]
  risks?: string[]
}

export type WorkflowEntityDesignOption = {
  value: 'database' | 'external_api' | 'static'
  label: string
  available?: boolean
  description?: string
}

export type WorkflowEntityDesignSummary = {
  stage?: string
  entity_id?: string
  entity_name?: string
  entity_description?: string
  field_count?: number
  default_constraints?: Array<Record<string, unknown>>
  fields?: Array<{
    name: string
    label?: string
    type?: string
    required?: boolean
  }>
  data_source_type?: string
  database_context_ready?: boolean
  data_source_options?: WorkflowEntityDesignOption[]
  ai_suggestions?: {
    assist_type?: string
    operation_id?: string
    text?: string
    messages?: Array<{
      role?: string
      content?: string
    }>
    missing_fields?: {
      table_name?: string
      eligible?: boolean
      fields?: Array<{
        entity_field?: string
        label?: string
        type?: string
        nullable?: boolean
        comment?: string
      }>
    }
    suggestions?: WorkflowEntityDesignSuggestion[]
    source?: string
    note?: string
  }
  database_design?: {
    binding_status?: string
    matched_table?: string | null
    table_count?: number
    binding_count?: number
    difference_count?: number
    operation_count?: number
    table_generation_required?: boolean
    table_generation_approved?: boolean
  }
  external_api_design?: {
    base_url?: string
    base_url_config_key?: string
    timeout_ms?: number
    shared_header_count?: number
    operation_count?: number
    endpoint_binding_count?: number
    operations?: Array<Record<string, unknown>>
  }
  related_endpoints?: WorkflowExternalApiEndpointRef[]
  ddl_execution?: {
    status?: 'completed' | 'failed' | 'already_satisfied'
    table_name?: string
    columns?: string[]
    message?: string
    execution?: Record<string, unknown>
  }
  static_design?: {
    seed_row_count?: number
    field_value_count?: number
  }
  database_execution?: {
    status?: string
    summary?: string
    operation_count?: number
  }
  validation_errors?: string[]
}

export type WorkflowEntityDesignSuggestion = {
  id?: string
  label?: string
  value?: string
  payload?: Record<string, unknown>
  source?: string
  note?: string
}

/** API 设计节点暴露的 Endpoint 字段节点。 */
export type WorkflowApiField = {
  nodeType?: 'endpoint_field'
  id: string
  side: 'request' | 'response'
  location: 'path' | 'query' | 'header' | 'request_body' | 'response_body'
  path: string
  type: string
  required?: boolean
  description?: string
}

/** 数据库查询运算符；文本运算符由下游转换为参数化 LIKE。 */
export type WorkflowApiFilterOperator =
  | 'eq' | 'ne' | 'gt' | 'gte' | 'lt' | 'lte'
  | 'contains' | 'not_contains' | 'starts_with' | 'ends_with'
  | 'in' | 'not_in' | 'between' | 'not_between'

/** 数据库查询运算符；空值判断不需要右值。 */
export type WorkflowApiDatabaseConditionOperator =
  | WorkflowApiFilterOperator
  | 'is_null' | 'is_not_null'

/** Endpoint 绑定数据库时的单一 CRUD 操作。 */
export type WorkflowApiDatabaseOperation = 'insert' | 'select' | 'update' | 'delete'

/** 手动添加的数据库查询条件，可复用接口参数。 */
export type WorkflowApiDatabaseCondition = {
  kind: 'condition'
  sourceType: 'database'
  sourceId: string
  schema: string
  table: string
  column: string
  type: string
  operator: WorkflowApiDatabaseConditionOperator
  right?: WorkflowApiValueRight
  description?: string
}

export type WorkflowApiDatabaseQuery = {
  join: 'and' | 'or'
  items: Array<WorkflowApiDatabaseCondition | { kind: 'group'; join: 'and' | 'or'; items: WorkflowApiDatabaseCondition[] }>
}

/** 数据库新增和修改时的目标列和值来源草稿。 */
export type WorkflowApiDatabaseWriteDraft = {
  sourceType: 'database'
  sourceId: string
  schema: string
  table: string
  column: string
  type: string
  description?: string
  right?: WorkflowApiValueRight
}

/** 已确认的数据库写入列及其请求参数或固定值。 */
export type WorkflowApiDatabaseWrite = Omit<WorkflowApiDatabaseWriteDraft, 'right'> & {
  column: string
  right: WorkflowApiValueRight
}

/** API 设计中的直属 MySQL Source Field 节点。 */
export type WorkflowApiDatabaseFieldNode = {
  nodeType?: 'source_field'
  sourceType: 'database'
  id: string
  sourceId: string
  schema?: string
  table: string
  column: string
  type: string
  usage?: 'read' | 'write'
  description?: string
}

/** API 设计中的外部 Operation Source Field 节点。 */
export type WorkflowApiExternalFieldNode = {
  nodeType?: 'source_field'
  sourceType: 'external_api'
  id: string
  sourceId: string
  directoryId: string
  operationId: string
  section: 'path' | 'query' | 'header' | 'request_body' | 'response_body'
  path: string
  type: string
  description?: string
}

/** 外部 API 请求参数使用的固定值草稿。 */
export type WorkflowApiExternalApiBindingDraft = {
  externalField: Omit<WorkflowApiExternalFieldNode, 'id' | 'nodeType'>
  right?: WorkflowApiValueRight
}

/** 调用前可用的内置上下文，不包含尚未返回的数据源响应。 */
export type WorkflowApiBuiltinField = 'current_user_id' | 'current_time'

/** 用户确认后交给代码生成实现的结构化依赖和自然语言规则。 */
export type WorkflowApiBusinessValue = {
  kind: 'business'
  origin: 'endpoint' | 'builtin' | 'business'
  endpointFields: WorkflowApiEndpointFieldSnapshot[]
  builtinFields: WorkflowApiBuiltinField[]
  businessDescription: string
}

/** 查询、写入、外部入参与业务返回值共用的取值契约。 */
export type WorkflowApiValueRight = { kind: 'endpoint'; endpointField?: WorkflowApiEndpointFieldSnapshot }
  | { kind: 'fixed'; value?: unknown } | WorkflowApiBusinessValue

/** 外部 API 请求参数中被用户删除的非必填字段。 */
export type WorkflowApiSourceField =
  | Omit<WorkflowApiDatabaseFieldNode, 'id' | 'nodeType'>
  | Omit<WorkflowApiExternalFieldNode, 'id' | 'nodeType'>
  | { sourceType: 'static'; path: string; type: string; description?: string }

export type WorkflowApiEndpointFieldSnapshot = Omit<WorkflowApiField, 'id' | 'nodeType'>

/** 一个 Endpoint 字段的一条自包含映射记录。 */
export type WorkflowApiFieldMapping = {
  endpointField: WorkflowApiEndpointFieldSnapshot
  mappingType: 'unconfigured'
} | {
  endpointField: WorkflowApiEndpointFieldSnapshot
  mappingType: 'business_description'
  businessDescription: string
} | {
  endpointField: WorkflowApiEndpointFieldSnapshot
  mappingType: 'value_mapping'
  right: WorkflowApiValueRight
} | {
  endpointField: WorkflowApiEndpointFieldSnapshot
  mappingType: 'source_mapping'
  sourceFields: WorkflowApiSourceField[]
  endpointFields?: WorkflowApiEndpointFieldSnapshot[]
  builtinFields?: WorkflowApiBuiltinField[]
} & ({ processingType: 'direct'; businessDescription?: never } | {
  processingType: 'single_field_description' | 'multi_field_description'
  businessDescription: string
})

/** 可随加载动作往返传递的 Endpoint 字段映射草稿。 */
export type WorkflowApiDesignDraft = {
  composition?: WorkflowApiDesignPayload['plannedComposition']
  apiContractId: string
  endpointId: string
  /** Endpoint 级可选实现指导，不参与字段映射完整性判断。 */
  implementationDescription?: string
  databaseOperation?: WorkflowApiDatabaseOperation
  databaseWrites?: WorkflowApiDatabaseWriteDraft[]
  sourceBinding?: import('./endpointDesign').BindingSelection
  staticData?: Record<string, unknown> | Record<string, unknown>[]
  externalApiBindings?: WorkflowApiExternalApiBindingDraft[]
  databaseJoins?: Array<{ table: string; keys: Array<{ mainColumn: string; right:
    { kind: 'column'; column: string }
  }>; kind: 'left' | 'inner' | null }>
  databaseQuery?: WorkflowApiDatabaseQuery
  fieldMappings: WorkflowApiFieldMapping[]
}

/** API 设计面板提交给独立 Endpoint AG-UI 保存动作的结构化载荷。 */
export type WorkflowApiDesignAction = {
  action: 'confirm'
  apiContractId: string
  endpointId: string
  draft: WorkflowApiDesignDraft
}

/** API 设计节点向前端投影的契约和草稿；来源元数据由独立数据源接口补充。 */
export type WorkflowApiDesignPayload = {
  /** 首次配置业务编排时带入技术规划已确认的资源引用。 */
  tableDesignMode?: 'builtin' | 'external'
  plannedComposition?: {
    tables: Array<{ sourceId: string; table: string }>
    operations: Array<{ sourceId: string; directoryId: string; operationId: string }>
  }
  endpoint: Record<string, unknown> & { apiContractId?: string; id?: string }
  endpointFields: WorkflowApiField[]
  /** 仅供前端将独立数据源目录合并进工作台，不由 /workflow/run 返回。 */
  sources?: Array<Record<string, unknown> & {
    id?: string
    name?: string
    type?: 'database' | 'external_api'
    mode?: string
    metadataSupported?: boolean
    metadataMessage?: string
    directories?: Array<Record<string, unknown>>
  }>
  draft: WorkflowApiDesignDraft
  existingStatus?: Record<string, unknown>
  /** 仅供前端保存独立数据源接口返回的临时元数据，不进入工作流状态。 */
  databaseMetadata?: {
    sourceId?: string
    schema?: string
    table?: string
    tables?: Array<{ name: string; description?: string }>
    columns?: Array<{ name: string; type: string; required?: boolean; description?: string }>
  }
  externalOperation?: {
    sourceId?: string
    sourceName?: string
    directoryId?: string
    directoryName?: string
    operation?: Record<string, unknown>
    fields?: Array<{
      section: string
      path: string
      type: string
      required?: boolean
      description?: string
    }>
  }
}

export type WorkflowDetailReview = {
  pages?: WorkflowDetailReviewTarget[]
  endpoints?: WorkflowDetailReviewTarget[]
  entities?: WorkflowDetailReviewTarget[]
  summary?: {
    page_count?: number
    endpoint_count?: number
    entity_count?: number
    api_contract_count?: number
    missingSelectedPagePlan?: boolean
    missingSelectedEndpointPlan?: boolean
    missingSelectedEntityPlan?: boolean
    selectedPageId?: string
    selectedApiContractId?: string
    selectedEndpointId?: string
    selectedEntityId?: string
    detailTargetType?: 'page' | 'endpoint' | 'entity'
    entityDesign?: WorkflowEntityDesignSummary
  }
}

export type WorkflowEntityDesignAction = {
  action:
    | 'select_data_source'
    | 'submit_static_data'
    | 'submit_bindings'
    | 'approve_table_generation'
    | 'list_tables'
    | 'select_table'
    | 'ai_assist'
    | 'execute_add_columns'
    | 'execute_create_table'
    | 'submit_entity_design'
  entity_id: string
  data_source_type?: 'database' | 'external_api' | 'static'
  table_name?: string
  matched_table?: string
  assist_type?: string
  operation_id?: string
  instruction?: string
  context?: Record<string, unknown>
  fields?: Array<Record<string, unknown>>
  proposal?: Record<string, unknown>
  database_design?: Record<string, unknown>
  external_api_design?: WorkflowExternalApiDesign
  static_design?: Record<string, unknown>
  business_rules?: Array<Record<string, unknown>>
  relationships?: Array<Record<string, unknown>>
  acceptance_criteria?: string[]
  risks?: string[]
  seed_rows?: Array<Record<string, unknown>>
  field_values?: Record<string, string[]>
  bindings?: Array<Record<string, unknown>>
}

/** 外部 API 请求参数的当前公共契约。 */
export type WorkflowExternalApiParameter = {
  name: string
  in: 'path' | 'query'
  type: 'string' | 'number' | 'boolean'
  required: boolean
  example?: unknown
}

/** 外部 API 响应分页语义的当前公共契约。 */
export type WorkflowExternalApiPagination = {
  page_parameter: string
  size_parameter: string
  page_index_base: 0 | 1
}

/** 外部 API 操作与本系统 Endpoint 的稳定关联。 */
export type WorkflowExternalApiEndpointRef = {
  api_contract_id: string
  endpoint_id: string
  method?: string
  path?: string
  summary?: string
}

/** 外部 API 绑定在 AG-UI 动作中的可执行契约。 */
export type WorkflowExternalApiDesign = {
  connection: {
    base_url: string
    base_url_config_key: string
    timeout_ms: number
    headers: Array<{ name: string; value: string }>
  }
  operations: Array<{
    operation_id: string
    name: string
    endpoint_refs: WorkflowExternalApiEndpointRef[]
    connection_override?: {
      base_url?: string
      base_url_config_key?: string
      timeout_ms?: number
    }
    api_info: {
      method: string
      path: string
      parameters: WorkflowExternalApiParameter[]
      headers: Array<{ name: string; value: string }>
      request_body: unknown
      response_body: unknown
    }
    response_handling: {
      entity_payload: boolean
      cardinality: 'object' | 'array' | 'page'
      payload_path: string
      success_status_codes: number[]
      error_message_path?: string
      total_path?: string
      pagination?: WorkflowExternalApiPagination
    }
    field_mappings: Array<{
      entity_field: string
      source_field: string
      rule: 'same_name' | 'nested_match' | 'ai' | 'manual'
    }>
  }>
}

export type WorkflowDetailReviewSubmission = {
  review_status: 'confirmed'
  target_changes: Array<{
    target_type: 'page' | 'endpoint' | 'entity'
    target_id: string
    changes: Record<string, unknown>
  }>
  overall_note?: string
}

export type WorkflowRequirementSpecEdit = Record<string, unknown>

export type WorkflowClarificationAnswer =
  | string
  | string[]
  | WorkflowClarificationChoiceAnswer
  | WorkflowDetailReviewSubmission
  | WorkflowEntityDesignAction
  | WorkflowApiDesignAction
  | WorkflowApiDesignGateAction
  | WorkflowRequirementSpecEdit
  | WorkflowBuildTaskPlanConfirmation
  | Record<string, unknown>

export type ApplicationPlanningAction =
  | 'answer'
  | 'confirm'
  | 'revise'
  | 'ui_action'
  | 'enter_planning'
  | 'confirm_planning_step'
  | 'edit_planning_step'
  | 'prepare_application_template'
  | 'back_to_technical_configuration'
  | 'design_change'

export type WorkflowClarificationAnswers = Record<string, WorkflowClarificationAnswer> & {
  /** 由创建规划 UI 明确写入，不能由确认文案反推。 */
  __applicationPlanningAction?: ApplicationPlanningAction
  /** 单元测试门禁的结构化运行或跳过选择。 */
  unit_test_confirmation?: 'run' | 'skip'
  /** Build 完成后进入测试阶段的唯一结构化确认动作。 */
  test_phase_confirmation?: WorkflowTestPhaseConfirmation
  /** 新建一轮测试的本地操作，由工作台提交独立 AG-UI 执行。 */
  modified_test_entry?: { action: 'start' | 'restart' }
  /** 集成测试通过后进入审查阶段的唯一结构化确认动作。 */
  review_phase_confirmation?: WorkflowReviewPhaseConfirmation
  /** 代码审查完成后进入验收阶段的唯一结构化确认动作。 */
  acceptance_phase_confirmation?: WorkflowAcceptancePhaseConfirmation
  /** 代码审查问题的一键修复动作。 */
  code_review_repair_confirmation?: WorkflowCodeReviewRepairConfirmation
  /** 正式修改影响范围的结构化批准或拒绝动作。 */
  revision_impact_confirmation?: 'approved' | 'rejected'
  /** 正式草稿交互必须携带服务端绑定的 change、revision 与 hash。 */
  revision_draft_interaction?: WorkflowRevisionDraftInteraction
  /** API 开发门禁的映射重新检测动作。 */
  api_design_gate?: WorkflowApiDesignGateAction
}

export type WorkflowApiDesignGateAction = {
  action: 'refresh'
  targetType: 'application' | 'page' | 'endpoint'
  targetId: string
  apiContractId?: string
}

/** 开发完成后恢复测试阶段确认节点的协议答案。 */
export type WorkflowTestPhaseConfirmation = {
  action: 'confirm'
}

/** 集成测试通过后恢复审查阶段确认节点的协议答案。 */
export type WorkflowReviewPhaseConfirmation = {
  action: 'confirm'
  reviewMode: 'full' | 'diff'
}

/** 代码审查完成后恢复验收阶段确认节点的协议答案。 */
export type WorkflowAcceptancePhaseConfirmation = {
  action: 'confirm'
}

/** 审查阶段一键修复只能提交 repair_all。 */
export type WorkflowCodeReviewRepairConfirmation = {
  action: 'repair_all'
}

export type WorkflowBuildTaskPlanConfirmation = {
  mode?: 'build_task_plan_confirmation' | string
  action: 'confirm' | 'abandon' | 'regenerate'
  planningRunId?: string
  draftDigest?: string
}

export type PlanningConversationTarget = 'technical_planning' | 'requirements' | 'ui_confirmation'

export type ApplicationPlanningInteraction = {
  gateId: string
  artifact: 'requirement_spec' | 'requirement_document' | 'ui_designs' | 'technical_plan'
  artifactRevision: string
  action: ApplicationPlanningAction
  request?: string
  retryAdvice?: string
  conversationTarget?: PlanningConversationTarget
  answers?: WorkflowClarificationAnswers
  editedRequirementSpec?: Record<string, unknown>
  requirementSpecFeedback?: string
  uiAction?: Record<string, unknown>
}

export type WorkflowClarificationSelectionGroup = {
  type?: string
  title?: string
  items?: Array<{
    id?: string
    label?: string
    name?: string
    description?: string
  }>
}

/** API 设计门禁返回的目标 Endpoint 全量状态。 */
export type WorkflowApiDesignReadinessItem = {
  api_contract_id?: string
  endpoint_id?: string
  method?: string
  path?: string
  status?: 'confirmed' | 'pending' | 'stale' | string
  designed?: boolean
  reason?: string
}

export type WorkflowClarification = {
  mode?: string
  technicalPlanningStep?: number
  planningAssembly?: boolean
  planningResourceReview?: Record<string, unknown>
  confirmScopeBeforeExecution?: boolean
  clarifiedRequest?: string
  reason?: string
  owner?: 'frontend' | 'backend' | 'fullstack' | string
  requestedPaths?: string[]
  target?: Record<string, unknown>
  diffReviewFileCount?: number
  status?: string
  question_schema?: string
  message?: string
  questions?: WorkflowClarificationQuestion[]
  assumptions?: string[]
  all_unresolved_dimensions?: string[]
  selection_groups?: WorkflowClarificationSelectionGroup[]
  context?: Record<string, unknown>
  review?: WorkflowDetailReview
  approval?: ToolApproval
  database_change_plan?: {
    summary?: string
    statements?: string[]
  }
  missing_entities?: Array<{
    entity_id?: string
    entity_name?: string
  }>
  taskPlan?: WorkflowBuildTaskPlan
  targetReview?: WorkflowBuildTargetReview
  buildExecutionScope?: WorkflowBuildExecutionScope
  draftIdentity?: {
    ownerSessionId?: string | null
    planningRunId?: string
    draftDigest?: string
  }
  testTarget?: WorkflowTestTarget
  confirmationStatus?: 'pending' | 'confirmed' | string
  editableFields?: string[]
  actionValues?: string[]
  errors?: string[]
  apiDesign?: WorkflowApiDesignPayload
  apiDesigns?: WorkflowApiDesignReadinessItem[]
  missingApiDesigns?: Array<Record<string, unknown>>
  developmentTarget?: Record<string, unknown>
  [key: string]: unknown
}

/** 开发完成确认后展示给用户的测试目标摘要。 */
export type WorkflowTestTarget = {
  type: 'page' | 'endpoint' | 'data_source' | 'application' | string
  id: string
  label: string
}

export type WorkflowBuildTaskPlan = {
  revision?: {
    message: string
    changed: string[]
    addedSteps: Array<{ taskId: string; text: string }>
    removedSteps: string[]
  }
  version?: string
  schemaVersion?: string
  status?: 'ready' | 'blocked' | string
  confirmationStatus?: 'pending' | 'confirmed' | string
  summary?: Record<string, unknown>
  reviewTasks?: WorkflowBuildTaskPlanTask[]
  retainedTaskSummary?: WorkflowBuildTaskPlanRetainedSummary
}

export type WorkflowBuildTaskPlanRetainedSummary = {
  total: number
  completed: number
  active: number
  failed: number
  other: number
  statusCounts: Record<string, number>
}

export type WorkflowBuildTargetReviewEndpoint = {
  id: string
  label: string
  apiContractId: string
  method: string
  path: string
  summary: string
  parameters: Array<Record<string, unknown>>
  requestSchemaRef?: string | null
  responseSchemaRef?: string | null
  errorCodes: string[]
  authentication: Record<string, unknown>
  source: {
    artifact: 'technical-plan'
    field: 'api_contracts[].endpoints[]'
  }
}

export type WorkflowBuildTargetReview = {
  target: {
    type: 'page' | 'endpoint' | 'application' | 'data_source' | string
    id: string
    label: string
    path?: string
    description?: string
    acceptanceCriteria?: string[]
    acceptanceSource?: {
      artifact: 'product-plan'
      field: 'pages[].acceptance_criteria'
      runtimeField: 'PageImplementationContract.productAcceptance'
    }
  } & Partial<WorkflowBuildTargetReviewEndpoint>
  relatedEndpoints?: WorkflowBuildTargetReviewEndpoint[]
}

export type WorkflowBackendTaskScope = {
  backendStage?: 'foundation' | 'business' | 'controller'
  coveredEndpoints?: Array<{ id: string; method: string; path: string; summary: string }>
}

export type WorkflowBuildTaskPlanTask = WorkflowBackendTaskScope & {
  id: string
  title: string
  description: string
  reviewRole?: 'new' | 'reused'
  owner?: string
  unit_id?: string
  dependencies?: string[]
  dependencyTitles?: Record<string, string>
  target_files?: string[]
  allowed_paths?: string[]
  change_scope?: Array<Record<string, unknown>>
  deliverables?: Array<Record<string, unknown>>
  businessAcceptanceTexts?: string[]
  revisionSteps?: string[]
  revisionAcceptance?: string[]
  business_acceptance_evidence?: Array<Record<string, unknown>>
  business_acceptance_summary?: Record<string, unknown>
  status?: string
}

export type WorkflowSmallTask = {
  id?: string
  taskId?: string
  owner?: string
  title?: string
  description?: string
  status?: string
  allowedPaths?: string[]
  targetFiles?: string[]
  engineeringAcceptanceChecks?: Array<Record<string, unknown>>
  businessAcceptanceChecks?: Array<Record<string, unknown>>
  businessAcceptanceSummary?: Record<string, unknown>
  dependencies?: string[]
  [key: string]: unknown
}

export type WorkflowSmallTaskResult = {
  taskId?: string
  owner?: string
  status?: string
  summary?: string
  changedFiles?: string[]
  verification?: string[]
  failureReason?: string | null
  failureCode?: 'invalid_agent_output' | null
  escalation?: Record<string, unknown>
  [key: string]: unknown
}

export type WorkflowSmallTaskHandoff = {
  mode?: 'small_task_scope_confirmation' | string
  status?: string
  reason?: string
  requestedPaths?: string[]
  requestedResources?: Array<Record<string, unknown>>
  workflowIntent?: string
  taskIds?: string[]
  [key: string]: unknown
}

export type WorkflowConfirmationArtifact = {
  id: 'requirement_spec' | 'product_plan' | 'technical_plan' | 'project_plan'
  sourceSha256?: string
  name: string
  path: string
  format: 'markdown' | 'json'
  content: string
  contentRef?: import('../service/workflowArtifacts').ArtifactReference
}

export type WorkflowProjectPlanUpdateSection = {
  id: string
  kind: 'page' | 'endpoint'
  title: string
  subtitle?: string
  content: string
}

export type WorkflowProjectPlanUpdate = {
  format: 'markdown'
  readOnly: true
  documentName: string
  status: 'confirmed'
  targetType: 'page' | 'endpoint'
  targetId: string
  summary: {
    pageCount: number
    endpointCount: number
  }
  sections: WorkflowProjectPlanUpdateSection[]
}

export type ApplicationLifecycleStage =
  | 'collecting_requirement'
  | 'analyzing_requirement'
  | 'awaiting_requirement_clarification'
  | 'generating_requirement_document'
  | 'awaiting_requirement_document_confirmation'
  | 'generating_ui_designs'
  | 'awaiting_ui_design_confirmation'
  | 'awaiting_planning_stage_entry'
  | 'generating_technical_plan'
  | 'awaiting_technical_plan_confirmation'
  | 'generating_application_template_files'
  | 'application_template_generation_failed'
  | 'ready_for_workbench'

export type WorkbenchExecutionStatus =
  | 'running'
  | 'stopping'
  | 'awaiting_user'
  | 'failed'
  | 'stopped'
  | 'completed'

export type LifecyclePendingInteraction = {
  id: string
  type: LifecyclePendingInteractionType
  basedOnRevision: number
  payload: Record<string, unknown>
  artifactRefs: Array<Record<string, unknown>>
  createdAt: string
  submittedAt?: string | null
}

/** 当前工作台 execution 支持跨会话恢复的结构化交互类型。 */
export type LifecyclePendingInteractionType =
  | 'requirement_clarification'
  | 'requirement_document_confirmation'
  | 'technical_plan_confirmation'
  | 'entity_source_binding'
  | 'page_design_confirmation'
  | 'task_plan_confirmation'
  | 'impact_confirmation'
  | 'page_acceptance'
  | 'application_acceptance'
  | 'agent_approval'
  | 'repair_scope_confirmation'
  | 'unit_test_confirmation'
  | 'frontend_performance_confirmation'
  | 'test_phase_confirmation'
  | 'review_phase_confirmation'
  | 'code_review_repair_confirmation'
  | 'acceptance_phase_confirmation'
  | 'revision_draft_confirmation'
  | 'plan_adjustment'

export type LifecycleError = {
  code: string
  message: string
  recoverable: boolean
}

export type WorkbenchExecution = {
  developmentPurpose?: 'initial' | 'revision' | null
  developmentTarget?: DevelopmentArtifactTarget | null
  scope: 'application' | 'page' | 'data_source' | 'endpoint'
  targetId: string
  pageId?: string
  threadId: string
  ownerSessionId?: string
  runId: string
  phase: string
  status: WorkbenchExecutionStatus
  resourceKeys?: string[]
  pendingInteraction?: LifecyclePendingInteraction
  error?: LifecycleError
  startedAt: string
  updatedAt: string
}

/** 页面刷新时由 Backend 按磁盘、进程注册表和 Formal 事实解析的 Planning 状态。 */
export type PlanningRefreshState = {
  schemaVersion: 'planning-refresh.v1'
  source: 'pending_plan' | 'none'
  status: 'awaiting_confirmation' | 'idle'
  planningRunId?: string
  workflowRunId?: string
  ownerSessionId?: string | null
  draftDigest?: string
  buildExecutionScope?: WorkflowBuildExecutionScope
  confirmation?: WorkflowClarification
  message: string
}

export type ExecutionRecoveryAvailability =
  | 'ready'
  | 'requires_handler'
  | 'blocked'
  | 'awaiting_user'

export type ExecutionRecoveryCandidate = {
  sourceRunId: string
  ownerSessionId: string
  threadId: string
  executionKind: 'application_planning' | 'workbench'
  workflowScope?: string
  executionStatus: 'interrupted' | 'failed'
  currentNode?: string
  availability: ExecutionRecoveryAvailability
  canContinue: boolean
  reasonCode: string
  message: string
  failureDiagnostic?: RecoveryFailureDiagnostic | null
  recoveryActionPlan: RecoveryActionPlan
  updatedAt: string
}

export type RecoveryReadDiagnostic = {
  diagnosticId: string
  operation: string
  exceptionType: string
  reason: string
  sourceRunId?: string | null
  threadId?: string | null
}

export type ExecutionRecoveryProjection = {
  schemaVersion: 'execution-recovery.v1'
  generatedAt: string
  candidates: ExecutionRecoveryCandidate[]
  error?: {
    code: 'RECOVERY_PROJECTION_READ_FAILED'
    message: string
    diagnostic?: RecoveryReadDiagnostic | null
  } | null
}

export type ExecutionResourceLock = {
  runId: string
  ownerPageId?: string
  mode: 'exclusive'
  role: 'primary' | 'dependency'
  reason: 'primary_target' | 'plan_dependency' | 'repair_expansion'
  acquiredAt: string
}

export type DevelopmentArtifactTarget =
  | { type: 'entity'; entityId: string }
  | { type: 'page'; pageId: string }
  | { type: 'endpoint'; apiContractId: string; endpointId: string }

export type DevelopmentArtifactProgress = {
  deletionReceipt?: { snapshot: string; status: 'blocked' | 'completed'; referencedBy: string[] } | null
  /** 产物节点写入的稳定结论，不用于恢复运行中的会话。 */
  prerequisiteStatus?: 'pending' | 'passed' | 'blocked' | 'failed'
  unitTestStatus?: 'pending' | 'completed' | 'skipped' | 'failed'
  changeStatus?: 'unchanged' | 'changed' | 'unavailable'
  changeReason?: string | null
  checkedChangeId?: string | null
  initialDevelopmentStatus: 'pending' | 'in_progress' | 'completed' | 'skipped'
  skippedAt?: string | null
  skipReason?: string | null
  completedAt?: string | null
  completedRunId?: string | null
  completedThreadId?: string | null
  /**
   * 首次完成时所在的分支名（= 用户看到的版本号，如 v1.0）。
   *
   * completed 事实会跨迭代继承，只靠三档状态分不出"哪些是以前迭代做过的、
   * 哪些是本轮的"。这个字段就是那个被压掉的维度；一旦写下就不再改写。
   */
  completedBranchName?: string | null
  /**
   * 最近一次"开发完成"的运行与线程（每轮开发成功都会刷新）。
   *
   * 与上面的 `completedRunId` / `completedThreadId` 不同：那两个是**首次**完成事实，
   * 用于归属标签，不会被覆盖。重新开发一个已完成目标时刷新最近完成记录，
   * 前端据此判断"本轮运行是否完成了该目标"。
   */
  lastCompletedRunId?: string | null
  lastCompletedThreadId?: string | null
  /** 最后一次完成所用的构建。接口跟随页面开发时引用该页面的执行记录。 */
  lastCompletedBuild?: {
    buildRunId: string
    executionRunId: string
    planSha256: string
    sourcePageId?: string | null
  } | null
}

export type DevelopmentArtifacts = {
  entities: Record<string, DevelopmentArtifactProgress>
  pages: Record<string, DevelopmentArtifactProgress>
  endpoints: Record<string, Record<string, DevelopmentArtifactProgress>>
  /** 当次读取的目录诊断，仅用于展示和现有入口判断，不持久化到 lifecycle。 */
  catalogError?: string | null
}

/**
 * 一个页面在历史迭代里的归属事实（后端按迭代记录算出）。
 *
 * - `designedIn`：最近一次真的产出过设计稿的历史迭代
 * - `plannedButUndesignedIn`：最近一次计划了却没设计的历史迭代
 *
 * 两样都不占的页面不出现在这份映射里（按"本轮新增"处理）。
 */
export type UiDesignIterationOrigin = {
  designedIn?: string
  plannedButUndesignedIn?: string
}

export type TestEntryGate = {
  allowed: boolean
  total: number
  completed: number
  pending: number
  inProgress: number
  blockers: DevelopmentArtifactTarget[]
  reason?: string | null
}

export type ApplicationLifecycle = {
  developmentArtifacts?: DevelopmentArtifacts
  testEntryGate?: TestEntryGate
  application: { id: string; name: string }
  updatedAt: string
  revision: number
  activeRunId?: string
  activeExecutions: Record<string, WorkbenchExecution>
  resourceLocks?: {
    application?: ExecutionResourceLock
    pages: Record<string, ExecutionResourceLock>
    endpoints?: Record<string, ExecutionResourceLock>
    apiContracts: Record<string, ExecutionResourceLock>
    dataSources: Record<string, ExecutionResourceLock>
  }
  error?: LifecycleError
  pendingRevisionImpact?: Record<string, unknown>
  activeFormalRevision?: {
    changeId: string
    formalBranch: WorkflowFormalRevisionBranch
    impactInteractionId: string
    sourceThreadId: string
    sourceRunId: string
    planningThreadId: string
    /** 最近拥有此修订的规划 Run，供缺失恢复入口后的精确收尾使用。 */
    planningRunId?: string | null
    status: string
    currentArtifact?: string | null
    remainingArtifacts?: string[]
    pendingApplicationConfigChanges?: Array<{
      path: 'auth.enable' | 'authorization.enabled' | 'track.enable' | 'apiTrack.enable'
      operation: 'set'
      from: boolean
      to: boolean
      reason: string
      evidence: string
    }>
    [key: string]: unknown
  }
  recovery?: Record<string, unknown>
  extensions: Record<string, unknown> & {
    documentReview?: { status: 'available' | 'blocked'; kind?: string; digest?: string; message?: string } | null
    /** 仅当前会话 Get 返回的已完成选择结果，不作为新的持久化业务状态。 */
    workbenchResult?: {
      runId: string
      threadId: string
      ownerSessionId: string
      startedAt: string
      workflow: WorkflowRunPayload
    } | null
    planningRefresh?: PlanningRefreshState
    executionRecovery?: ExecutionRecoveryProjection
    workbenchProgress?: Record<string, WorkbenchExecution & {
      dagGeneration?: import('../service/agUiAgent').DagGenerationSnapshot
    }>
  }
}

/** 只供本次技术规划展示，不写入会话或确认产物。 */
export type TechnicalPlanningStep = {
  id: string
  timestamp: string
  step: 'generate' | 'validate' | 'repair'
  status: 'running' | 'completed' | 'failed'
  text: string
  markdown?: string
  detail?: string
}

/** 需求文档生成期间模型的实时思考与正式输出过程，仅保存在当前运行内存，不落盘历史。 */
export type RequirementThinkingState = {
  thinkingText: string
  outputText: string
  stage: 'thinking' | 'output' | 'done'
}

export type WorkflowRunPayload = {
  runId: string
  threadId: string
  summary: WorkflowSummary
  events: WorkflowEvent[]
  technicalPlanningOutput?: TechnicalPlanningStep[]
  requirementThinking?: RequirementThinkingState
  confirmationArtifact?: WorkflowConfirmationArtifact
  codeChanges?: WorkspaceCodeChangeSet
  state?: Record<string, unknown>
}

export type WorkflowAction =
  | 'start_testing'
  | 'start_modified_testing'
  | 'retry_code_review'
  | 'retry_template_reconcile'
  | 'start_design_revision'
  | 'start_technical_revision'
  | 'start_revision'
  | 'submit_revision_interaction'
  | 'continue_revision_build'

export type WorkflowCodeReviewRetry = {
  available: true
  target: 'scan' | 'repair'
}

export type WorkflowDesignStageRevisionStart = {
  request: string
  target: Record<string, unknown>
  impact: WorkflowRevisionImpact
  sourceSessionId: string
  sourceConversationThreadId: string
  sourceRunId: string
}

/** TechnicalPlan-only 正式修订进入独立规划会话时使用的前端交接合同。 */
export type WorkflowWorkbenchPlanRevisionStart = WorkflowDesignStageRevisionStart

export type WorkflowDebugOptions = {
  enabled: boolean
  resumeFrom?: string
  buildExecutionScope?: WorkflowBuildExecutionScope
  requirementSpecPath?: string
  projectPlanPath?: string
  workspaceSnapshotPath?: string
  buildTaskPlanPath?: string
}

export type WorkflowDebugStage = 'development' | 'design' | 'planning'
export type ApplicationPlanningDebugStage = Exclude<WorkflowDebugStage, 'development'>

export type WorkflowBuildExecutionScope = {
  type: 'application' | 'page' | 'data_source' | 'endpoint'
  targetId?: string
  apiContractId?: string
}

export type WorkflowBuildToolActivity = {
  callId: string
  tool: 'ls' | 'read_file' | 'glob' | 'grep' | 'write_file' | 'edit_file' | 'delete_file'
  category: 'browse' | 'read' | 'search' | 'write' | 'delete'
  status: 'running' | 'completed' | 'failed'
  message: string
  path?: string
}

export type WorkflowBuildExecutionTask = WorkflowBackendTaskScope & {
  taskRepairEligible?: boolean
  kind?: string
  execution_strategy?: string
  id?: string
  task_id?: string
  unit_id?: string
  owner?: string
  title?: string
  description?: string
  status?: 'pending' | 'running' | 'completed' | 'already_satisfied' | 'failed' | string
  retry_count?: number
  dependencies?: string[]
  dependencyTitles?: Record<string, string>
  change_scope?: Array<Record<string, unknown>>
  deliverables?: Array<Record<string, unknown>>
  dependsOn?: string[]
  targetFiles?: string[]
  target_files?: string[]
  allowedPaths?: string[]
  allowed_paths?: string[]
  engineeringAcceptanceChecks?: Array<Record<string, unknown>>
  engineering_acceptance_checks?: Array<Record<string, unknown>>
  acceptanceEvidence?: Array<Record<string, unknown>>
  acceptance_evidence?: Array<Record<string, unknown>>
  businessAcceptanceChecks?: Array<Record<string, unknown>>
  business_acceptance_checks?: Array<Record<string, unknown>>
  businessAcceptanceEvidence?: Array<Record<string, unknown>>
  business_acceptance_evidence?: Array<Record<string, unknown>>
  businessAcceptanceSummary?: Record<string, unknown>
  business_acceptance_summary?: Record<string, unknown>
  source_refs?: Record<string, unknown>
  failure_category?: string | null
  failure_reason?: string | null
  updated_at?: string
  failure_detail?: Record<string, unknown> | null
  implementation_document?: {
    status: 'updated' | 'unavailable'
    path?: string
    summary: string
  }
  activeToolActivity?: WorkflowBuildToolActivity
}

export type WorkflowBuildExecutionSlice = {
  scope?: WorkflowBuildExecutionScope
  target_unit_ids?: string[]
  unit_ids?: string[]
  task_ids?: string[]
  pending_task_ids?: string[]
  reusable_task_ids?: string[]
  tasks?: WorkflowBuildExecutionTask[]
  summary?: {
    status?: string
    total?: number
    pending?: number
    running?: number
    reused?: number
    completed?: number
    failed?: number
  }
}
