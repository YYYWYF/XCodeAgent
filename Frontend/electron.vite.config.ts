import { resolve } from 'path'
import { defineConfig } from 'electron-vite'
import react from '@vitejs/plugin-react'
import { macNotificationExecutable } from './scripts/macNotificationIcon'
import styleConfig from './src/renderer/src/config/style.json';

const supportedAppEnvs = ['dev', 'st', 'uat', 'prd'] as const
type AppEnv = (typeof supportedAppEnvs)[number]

const isSupportedAppEnv = (value: string): value is AppEnv =>
  supportedAppEnvs.includes(value as AppEnv)

const appEnv = process.env['APP_ENV'] ?? 'dev'

if (!isSupportedAppEnv(appEnv)) {
  throw new Error(`Unsupported APP_ENV: ${appEnv}`)
}

const appEnvDefine = {
  'process.env.APP_ENV': JSON.stringify(appEnv)
}

const config = defineConfig({
  main: {
    define: appEnvDefine,
    build: {
      rollupOptions: {
        input: { index: resolve('src/main/bootstrap.ts') },
        // 业务入口与引导入口同级，沿用 preload、renderer 和资源的相对路径。
        output: { chunkFileNames: '[name]-[hash].js' }
      }
    }
  },
  preload: {
    define: appEnvDefine
  },
  renderer: {
    build: {
      rollupOptions: {
        input: {
          index: resolve('src/renderer/index.html'),
          login: resolve('src/renderer/login.html'),
          update: resolve('src/renderer/update.html')
        }
      }
    },
    resolve: {
      alias: {
        '@renderer': resolve('src/renderer/src')
      }
    },
    css: {
      preprocessorOptions: {
        less: {
          // 与 cx() 共用 style.json，保证 TSX 类名和 Less 选择器同步换前缀。
          additionalData: `@class-prefix: ${styleConfig.classPrefix};`,
          javascriptEnabled: true,
          // antd v4 的 themes/index.less 用 `@import './@{root-entry-name}.less'`
          // 动态选择主题，但该变量默认未定义，less 4.x 会编译失败并抛出
          // "Cannot read properties of undefined (reading 'message')" 的二次错误。
          // 同时在 Ant Design 的编译入口统一品牌主色，未单独覆写的主按钮和交互态默认使用紫色。
          modifyVars: {
            '@root-entry-name': 'default',
            '@primary-color': '#6b3cf0'
          }
        }
      }
    },
    plugins: [react()]
  }
})

/** 只为源码启动选择带 Studio 通知图标的运行程序，尊重已有的启动路径。 */
export default defineConfig(({ command }) => {
  if (!process.env.ELECTRON_EXEC_PATH) {
    const executable = macNotificationExecutable(command, process.platform, __dirname)
    if (executable) process.env.ELECTRON_EXEC_PATH = executable
  }
  return config
})
