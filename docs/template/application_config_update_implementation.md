# 应用配置直接更新实施记录

实施日期：2026-12-05。依据 `XCodeAgent_应用配置更新机制精简_Codex实施方案.md`，实施时保留原有未跟踪方案文件，未提交 Git commit。

## 当前行为

应用设置与 AI 配置卡共用 `applyConfigChanges`。模块级工作区 Set 在任何请求前同步占用，通过 `useSyncExternalStore` 驱动两个入口；同工作区重复调用立即失败，不复用旧 Promise、不排队。锁覆盖 apply、设置页附加保存和磁盘刷新，`finally` 释放；AI 原业务续跑在锁释放后开始。

后端只接受 `/application-config/run` 的 `apply`，保留原 AG-UI 事件、快照键和结果信封。进程内工作区锁立即拒绝重复请求，Windows 使用规范化路径键。执行顺序是：读最新配置、合并白名单值及合法性检查、核对已安装能力、按实际变化保存 application.json、按差异安装能力、直接更新工程参数。同值提交仍核对工程同步，不递增未变化配置的 revision。

配置层不再保留操作 ID、客户端预期版本、摘要、本地 pending、操作记录、get/resume/preview 动作、阶段恢复及参数 journal。不读取或删除历史记录；模板 V4 自身的事务及恢复保持原实现。

设置页附加保存保留凭据加密、数据库信息和首页索引行为；`settingsOnly` 经原 IPC 传入，在主进程最后读取的当前配置上只合并 datasource，保留受管字段、分支、生命周期和 Managed Database 系统事实。普通保存也保留磁盘最新 repoUrl。AI 卡只提取当前授权字段，不因配置 revision 刷新而重建草稿。

AI 继续保留原 configRequestId、thread 和原请求校验以及取消路径；服务端核验最新配置、明确能力前置条件、实际已安装能力和参数同步事实，不只相信客户端 applied，也不要求用户编辑后的合法标量等于 AI 建议值。

## 修改文件及职责

- Backend：`protocols/application_config_operation.py`、`services/application_config_orchestrator.py`、`services/config_operation_state.py`：单次 apply、请求互斥、最新值合并及脱敏诊断。
- Backend：`services/application_parameter_updater/{__init__,service,editors}.py`：直接定点更新、只读同步事实核验、精确目标及缺失键诊断，保留 CRLF、非受管内容、路径校验和单文件原子替换。
- Backend：`protocols/direct_modification.py`、`services/application_config_prerequisite.py`、`graph/nodes/direct_modification.py`：删除配置事务续跑依赖，保留原会话身份和主意图缓存。
- Frontend：`service/applicationConfigOperation.ts`、`pages/useApplicationConfigRefresh.ts`：共享瞬时状态及统一刷新。
- Frontend：`components/SettingsPage/{SettingsPage.tsx,settingsConfigChanges.ts}`，删除 `useSettingsConfigRecovery.ts`：设置页有效值提交及移除恢复入口。
- Frontend：`components/AiChatPanel/components/WorkflowRunCard/{ApplicationConfigPrerequisiteCard.tsx,index.tsx}`、`components/AiChatPanel/hooks/useWorkflowConversation.ts`、`service/agUiAgent.ts`：配置卡授权范围、共享状态和原业务续跑。
- Frontend：`components/Welcome/applicationService.ts`、`service/applicationStorage.ts`、`main/index.ts`、`preload/index.d.ts`、`renderer/src/window.d.ts`：附加保存范围及 IPC 写入边界。
- Tests：后端 `test_application_config_orchestrator.py`、`test_application_parameter_updater.py`、`test_config_surface_gate.py`、`test_direct_modification.py`；前端 `applicationConfigCard.test.tsx`、`applicationConfigRecovery.test.ts`、`applicationPersistence.test.ts`、`settingsConfigApply.test.tsx`。真实 Engine 手工脚本 `manual_config_stability_e2e.py` 同步为当前合同。
- `docs/CODEBASE_INDEX.md`：更新接口、存储边界及验证入口。

## 已执行验证

在 Backend 执行：

```sh
LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false .venv/bin/python -m unittest tests.test_application_config_orchestrator tests.test_application_parameter_updater tests.test_config_surface_gate tests.test_application_config_prerequisite tests.test_initial_administrators tests.test_direct_modification tests.test_template_update_v4 tests.test_template_update_v4_transaction
```

143 项通过。覆盖最新值覆盖、同值同步、重复拒绝、失败释放、缺失 State、旧记录不阻断、参数部分成功重提、非受管内容及换行保留、管理员约束、会话继续身份和工程事实保护、模板 V4 原安全事务。最后补充读取错误目标信息后，再次执行 `test_application_parameter_updater`，10 项通过。Windows 无 fchmod 的测试属于模拟，不代表 Windows 主机验证。

在 Frontend 执行 `pnpm test:application-config`：40 项通过；`pnpm build` 通过（包含 node/web TypeScript 检查及 Electron/Vite 打包）。构建有既有动态/静态混合导入提示，无构建错误。网络失败用例会输出 SDK 的预期错误日志，断言通过。

执行变更 Python 文件及手工脚本的 `python3 -m py_compile`：通过。`git diff --check`：通过。

启动现有 `scripts/start-backend.sh` 后执行 `curl -sS http://127.0.0.1:8000/health`：status=ok，配置接口能力元数据 actions=[apply]。启动前未监听、热重载中的短暂连接失败均已复查恢复。

## 验证缺口及边界

- Electron 实机、浅深主题视觉检查未完成：Computer Use 返回 `Sky Computer Use service startup request failed`。未使用浏览器替代 Electron 验证。本次未修改主题颜色或增加新视觉组件。
- 没有可用 Windows 主机，未完成 Windows 实机测试或打包；保留原路径/字节/原子替换机制并覆盖无 fchmod 模拟。
- 真实外部模板服务联调脚本仅更新和编译，未执行；模板安装使用已有本地 V4 ZIP/fixture 验证。
- 配置更新允许部分成功：application.json、模板能力和参数文件之间没有全局回滚。失败后可直接重新提交最新值，已写入文件不会恢复旧内容。
- 后端锁只在当前单进程有效，不保证外部编辑器、Electron 其他写入或其他服务进程之间的全局原子性。单文件替换用于防止截断，不代表跨服务并发控制。
- 已安装能力仍不支持卸载；这条业务限制保留。
