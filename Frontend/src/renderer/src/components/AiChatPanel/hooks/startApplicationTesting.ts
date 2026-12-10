import type { TestEntryGate } from '../../../typings'
import type { TestPhaseSessionTarget } from './useChatSessions'
import type { SessionIdentity } from './sessionRuntime'

type TestStartOptions = {
  workflowAction: 'start_testing'
  buildExecutionScope: { type: 'application'; targetId: string }
  selectedPageId: string
  selectedApiContractId: string
  selectedEndpointId: string
  selectedEntityId: string
  sessionIdentity: SessionIdentity
  titleFrom: string
  conversation: false
  onExecutionStarted: () => void
}

/** 从应用完成事实开启独立测试会话；后端接纳前不切阶段，拒绝时清理空会话。 */
export async function startApplicationTesting({ gate, source, createSession, send, enter, rollback }: {
  gate?: TestEntryGate
  source?: SessionIdentity
  createSession: (target: TestPhaseSessionTarget) => Promise<SessionIdentity>
  send: (text: string, options: TestStartOptions) => Promise<boolean>
  enter: () => void
  rollback: (identity: SessionIdentity, source?: SessionIdentity) => Promise<void>
}): Promise<boolean> {
  if (gate?.allowed !== true) return false
  let identity: SessionIdentity | undefined
  let accepted = false
  try {
    identity = await createSession({ targetLabel: '整个应用' })
    await send('开始测试整个应用。', {
      workflowAction: 'start_testing',
      buildExecutionScope: { type: 'application', targetId: 'application' },
      selectedPageId: '', selectedApiContractId: '', selectedEndpointId: '', selectedEntityId: '',
      sessionIdentity: identity, titleFrom: '开始测试', conversation: false,
      onExecutionStarted: () => { accepted = true; enter() }
    })
    return accepted
  } finally {
    if (identity && !accepted) await rollback(identity, source)
  }
}
