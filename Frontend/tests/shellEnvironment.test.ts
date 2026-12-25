import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  mergePathLists,
  mergeShellEnvironment,
  parseMarkedShellEnv,
  resetShellEnvironmentCache,
  resolvePackagedShellEnvironment
} from '../src/main/shellEnvironment'

test('带随机标记解析忽略 .bashrc 杂讯并保留含 @ 和等号的环境变量值', () => {
  const marker = '__TEST_MARKER__'
  const raw =
    'Welcome to UOS!\n' +
    marker +
    'PATH=/home/@80273431/opt/apache-maven-3.9.16/bin:/usr/bin\0' +
    'JAVA_HOME=/home/@80273431/opt/jdk1.8.0_211\0' +
    'MAVEN_OPTS=-Xmx1024m -Dfile.encoding=UTF-8\0' +
    marker +
    '\nbye\n'
  const parsed = parseMarkedShellEnv(raw, marker)
  assert.deepEqual(parsed, {
    PATH: '/home/@80273431/opt/apache-maven-3.9.16/bin:/usr/bin',
    JAVA_HOME: '/home/@80273431/opt/jdk1.8.0_211',
    MAVEN_OPTS: '-Xmx1024m -Dfile.encoding=UTF-8'
  })
  assert.equal(parseMarkedShellEnv('no marker output', marker), null)
})

test('合并 PATH 时保留用户 Shell 优先级并去重，且不覆盖 Studio 控制与桌面会话变量', () => {
  assert.equal(
    mergePathLists('/home/@80273431/opt/maven/bin:/usr/bin', '/usr/local/bin:/usr/bin:/bin', ':'),
    '/home/@80273431/opt/maven/bin:/usr/bin:/usr/local/bin:/bin'
  )

  const merged = mergeShellEnvironment(
    {
      PATH: '/usr/local/bin:/usr/bin:/bin',
      APP_ENV: 'st',
      DEVAGENTSTUDIO_BACKEND_PORT: '19888',
      DISPLAY: ':0'
    },
    {
      PATH: '/home/@80273431/opt/apache-maven-3.9.16/bin:/usr/bin',
      JAVA_HOME: '/home/@80273431/opt/jdk1.8.0_211',
      MAVEN_HOME: '/home/@80273431/opt/apache-maven-3.9.16',
      NVM_BIN: '/home/@80273431/.nvm/versions/node/v20.19.0/bin',
      APP_ENV: 'dev',
      DEVAGENTSTUDIO_BACKEND_PORT: '8000',
      DISPLAY: ':99'
    }
  )

  assert.equal(
    merged.PATH,
    '/home/@80273431/opt/jdk1.8.0_211/bin:/home/@80273431/opt/apache-maven-3.9.16/bin:/usr/bin:/usr/local/bin:/bin'
  )
  assert.equal(merged.JAVA_HOME, '/home/@80273431/opt/jdk1.8.0_211')
  assert.equal(merged.MAVEN_HOME, '/home/@80273431/opt/apache-maven-3.9.16')
  assert.equal(merged.NVM_BIN, '/home/@80273431/.nvm/versions/node/v20.19.0/bin')
  // Studio 控制变量和桌面会话变量不能被用户 Shell 覆盖。
  assert.equal(merged.APP_ENV, 'st')
  assert.equal(merged.DEVAGENTSTUDIO_BACKEND_PORT, '19888')
  assert.equal(merged.DISPLAY, ':0')
})

test('Linux 优先尝试 -ilc 失败后回退 -lc，Windows 直接透传不执行 Shell 探测', () => {
  resetShellEnvironmentCache()
  const calls: string[][] = []
  const env = resolvePackagedShellEnvironment(
    { PATH: '/usr/bin:/bin', SHELL: '/bin/bash' },
    {
      platform: 'linux',
      bypassCache: true,
      shellPath: '/bin/sh',
      runner: (_shell, args) => {
        calls.push(args)
        if (args[0] === '-ilc') throw new Error('interactive timeout')
        const markerMatch = args[1].match(/printf '%s' '([^']+)'/)
        const marker = markerMatch![1]
        return `${marker}PATH=/home/@80273431/opt/apache-maven-3.9.16/bin:/usr/bin\0MAVEN_HOME=/home/@80273431/opt/apache-maven-3.9.16\0${marker}`
      }
    }
  )
  assert.equal(calls.length, 2)
  assert.equal(calls[0][0], '-ilc')
  assert.equal(calls[1][0], '-lc')
  assert.equal(env.MAVEN_HOME, '/home/@80273431/opt/apache-maven-3.9.16')
  assert.ok(env.PATH?.startsWith('/home/@80273431/opt/apache-maven-3.9.16/bin'))

  // Windows 不执行任何 Shell 探测。
  let calledOnWindows = false
  const winEnv = resolvePackagedShellEnvironment(
    { PATH: 'C:\\Windows\\System32' },
    {
      platform: 'win32',
      bypassCache: true,
      runner: () => {
        calledOnWindows = true
        return ''
      }
    }
  )
  assert.equal(calledOnWindows, false)
  assert.equal(winEnv.PATH, 'C:\\Windows\\System32')
})
