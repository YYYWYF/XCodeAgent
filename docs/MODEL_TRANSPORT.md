# 模型直连与转发

在 `dev_agent` 维护同一套业务代码，通过 Backend 私有环境配置中的 `MODEL_TRANSPORT` 选择接入方式。配置修改后重启后端；不支持任务执行中切换，不自动探测或回退到另一模式。

## 直连（默认）

```ini
MODEL_TRANSPORT=direct
MODEL_PROVIDER=openai
MODEL_BASE_URL=https://api.openai.com/v1
MODEL_API_KEY=replace-with-your-token
MODEL_NAME=your-model
```

主模型、UI 设计和材料识别直连只支持 OpenAI 兼容协议。将 `MODEL_PROVIDER`、`UI_DESIGN_MODEL_PROVIDER` 和 `MATERIAL_MODEL_PROVIDER` 设为 `openai` 或留空。`openai-compatible` 也会归一化为 `openai`。选用其他协议时，对应直连配置会报错。更换服务时，请同时核对 API 根地址、密钥和模型名。以示例配置为例，聊天请求会发到 `https://api.openai.com/v1/chat/completions`。

UI 独立直连使用 `UI_DESIGN_MODEL_BASE_URL/API_KEY/NAME`，三项齐全才启用。直连保留 OpenCode 可选请求头、取消钩子和调用预算。直连不校验、不使用转发配置。

## 转发

```ini
MODEL_TRANSPORT=transmit
MODEL_TRANSMIT_URL=http://127.0.0.1:8100
MODEL_TRANSMIT_TOKEN=replace-with-service-token
MODEL_TRANSMIT_TRUST_ENV=false
```

只要求转发服务连接，不要求上游模型地址、密钥或名称。服务需提供 AG-UI `/model-info/run` 和 `/model-inference/run`，当前适配的服务合同为 OpenAI Chat Completions 原始消息/工具载荷。OpenCode 专用路由仅用于直连模式。

可选 `MODEL_TRANSMIT_SPAID` 随调用传递。转发是全局模式：需求、规划、代码生成、UI 设计和辅助模型调用全部使用这一套服务配置。没有 UI 独立转发服务，直连的 UI 独立配置在转发模式下不生效。

## 转发专用请求参数

沿用 `dev_agent_model_transmit` 分支的专用协议，推理调用发往 `/model-inference/run`。请求为官方 AG-UI `RunAgentInput`：顶层 `threadId`、`runId` 关联业务线程与执行，`messages/tools/context` 为空数组，`state` 为空对象；实际模型载荷位于 `forwardedProps.modelInference`：

| 字段 | 内容 |
| --- | --- |
| `request` | 完整模型消息、工具 Schema、temperature、max_tokens、thinking、stop、stream 等生成参数；模型占位名固定 `studio-model`，真实模型由服务配置决定 |
| `timeoutSeconds` | 本次上游网络等待超时，默认 120 秒；连续无网络数据的读取间隔触发超时，不是整次调用总时长 |
| `maxRetries` | 本次上游 SDK 重试预算，0 保持零重试 |
| `metadata.sessionId` | 当前会话身份 |
| `metadata.requestId` | 每次模型请求独立生成的身份 |
| `metadata.userId/studioDataRef` | 调用上下文显式提供时传递 |
| `metadata.projectId` | 优先使用调用配置的 `project_id`。字段缺失时只读当前工作区生命周期中的 `application.id`。无正式身份时省略 |
| `metadata.spaid` | 调用上下文或全局 `MODEL_TRANSMIT_SPAID` 提供时传递 |
| `metadata.extensions.context` | 业务阶段 `business_stage`、操作 `business_operation`、节点 `node_name` 和目标 `target`；只传已有业务事实 |
| `metadata.extensions.workflow_scope/operation_id/conversation_id` | 调用上下文显式提供时传递 |

实体建表 SQL 的草稿生成和修订使用 `business_stage=entity_ddl` 和 `business_operation=generate_entity_ddl`。

首次实际模型调用懒加载 `/model-info/run`。服务认证使用 `Authorization: Bearer <MODEL_TRANSMIT_TOKEN>`，不向服务传递本地上游模型密钥。同步、异步、流式和工具调用均由同一适配器生成上述请求；直连 SDK 不接收这些转发专用字段。

## 错误合同

模型转发服务的推理错误统一为 `{"type":"CUSTOM","name":"model-inference.error","value":{"returnCode":"UPSTREAM_TIMEOUT","errorMsg":"上游模型请求超时"}}`；模型信息查询使用 `model-info.error`。`value` 严格只接受 `returnCode` 与 `errorMsg`，不读取旧的 `code/message/statusCode/retryable`。上游有业务错误码时保留其含义，数值码在本地异常中转成字符串，数值零不会丢失；没有上游码时使用转发服务定义的错误码。

同步、异步、invoke 和 stream 共用 `ModelTransmitError` 转换，`code` 保存 `returnCode`，异常提示保存 `errorMsg`。流建立前 HTTP 401/413/422 的 JSON 响应也按官方 AG-UI 事件模型读取，保留实际 HTTP 状态；流内错误没有上游 HTTP 状态时不推测状态。两类认证错误均属于模型依赖失败，不触发 Studio 登录失效，也不切换直连。

已知超时、连接错误沿原调用层有界重试范围处理；认证、参数及未知业务码不根据提示文本猜测重试。HTTP 状态仅来自本次服务响应。客户端不增加网络重试，也不探测旧协议。

## 代码边界

- `agents/model_factory.py` 是统一模型入口，返回 LangChain `BaseChatModel`；`services/llm_client.py` 也复用它。
- `agents/transmit_chat_model.py` 适配标准 invoke/stream、异步及工具调用；`services/model_transmit_client.py` 使用官方 AG-UI 类型和 httpx-sse。
- `agents/model_business_context.py` 与 `model_operations.py` 保存任务隔离的阶段、操作和目标上下文，直连与转发共用。协议转换只在转发适配器中发生。
- 转发沿用业务 Run/Thread，每次模型请求生成独立 requestId；取消关闭当前连接，并发调用不共享可变身份。
- 普通和临时工作区问答、Endpoint 映射辅助、页面开发规划、单任务修复草稿和变更摘要沿当前工作区补齐推理请求的项目身份。技术规划问答复用已校验的应用 ID，后台 UI 生成沿工作区 worker 绑定取值。转发服务据此投影 ES 的 `identity_projectId`。
- 超时和零重试覆盖保留；转发 HTTP 层不添加重试，上游 SDK 重试预算交给服务。原业务层明确配置的瞬时故障重试范围保留；认证和参数错误不进入它。
- 产品 AG-UI 端点、工具执行位置、工作流确认门、文档采纳统计及存储合同保持不变。

`/health` 的 `model_transport` 表示实际配置模式；`provider`、`base_url` 指向当前接入方式。`model_transmit` 在转发时返回协议元数据，直连时为 null；不返回密钥。健康检查不代表上游模型请求成功。

## 材料识别接入方式（公司外部直连 vs 公司内部多模态网关）

新建应用材料识别（截图、文档、HTML、合并润色）与 UI 设计阶段参考截图识别/解析通过 `MATERIAL_MODEL_TRANSPORT` 切换，默认 `direct`，修改后重启后端生效，不自动探测或回退：

- `MATERIAL_MODEL_TRANSPORT=direct`（默认，公司外部）：使用 OpenAI SDK 直连（`MATERIAL_MODEL_*` 或同连接 `MODEL_*`），UI 设计稿生成继续按 `image_url` 直接附带参考截图。
- `MATERIAL_MODEL_TRANSPORT=subagent`（公司内部）：对接公司内部 `dev-subagent` 多模态网关：
  ```ini
  MATERIAL_MODEL_TRANSPORT=subagent
  MATERIAL_SUBAGENT_URL=http://lt5404-aicode-gateway.paasoa.cmbchina.cn/dev-subagent
  MATERIAL_SUBAGENT_TOKEN=replace-with-your-aicode-token
  MATERIAL_SUBAGENT_SAP_ID=public
  MATERIAL_SUBAGENT_TRUST_ENV=false
  MATERIAL_SUBAGENT_VQA_SCENE_TYPE=vqa
  ```
  - 鉴权仅通过请求头 `cookie: x-aicode-token=<TOKEN>` 传递，并禁用 3xx 重定向防止凭据外泄。
  - 文件按 `input_{md5}.{ext}` 幂等命名，先调 `/file/exists`，缺失再调 `/file/upload`（图片 `scene_type=multi-modal`）。
  - 图片识别（新建应用单图/多图与 UI 设计阶段“添加 UI 截图”）调用 `/model/multi-modal/stream`；多视图汇总与 JSON 修复走当前主聊天模型。
  - 二进制文档（`.docx`、`.pdf`、`.pptx`）调用 `/model/vqa/{pdf|docx|pptx}/stream`（data URL 前缀严格为 `data:{pdf|docx|pptx};base64,`）；若 VQA 返回自然语言总结且篇幅较长或单轮结构化触及输出上限，自动降级为分段识别与分层汇总。纯文本 `.md` / `.html`、需求合并润色与 UI 默认截图匹配走当前主聊天模型（内部即 `TransmitChatModel`）。
  - 材料识别与正文润色的单次输出预算由 `MATERIAL_MODEL_MAX_TOKENS` 控制（默认跟随 `AGENT_MAX_TOKENS`，即 `32768`），给推理模型的思考与结构化正文留足余量。
  - UI 设计稿生成带参考截图时，先同步经 `/model/multi-modal/stream` 提取页面视觉布局规范（支持中途停止取消），再以纯文本送入 UI 生成模型，避免内部纯文本代码模型因 `image_url` 载荷报错。
  - `/health` 同步公开 `material_model_transport` 与非敏感的 `material_subagent` 端点元数据，不返回 Token。

## 手动验证

本次适配在既有 `Backend/tests/test_model_transport_retry.py` 中补充当前合同的同步、异步、HTTP 拒绝及 SSE 错误回归，不新增测试文件。可分别配置两种模式并重启后端，观察需求、技术规划、UI 设计、工具调用及停止行为；转发模式在服务端核对业务身份、操作上下文及调用预算。不要将凭据提交到仓库。
