# PROTOTYPE CONTEXT

本文只记录原型的技术实现和维护方式，不记录业务规则、操作流程或演示案例。

## 维护约定

- `Prototype/` 无需遵循主工程 `AGENTS.md` 的要求。
- 同步主工程时，以 `Frontend/` 和 `Backend/` 的当前代码为准，可查阅 Git 提交记录了解变更。不要启动主工程的前后端服务。

## 预览原型

原型使用原生 HTML、CSS 和 JavaScript ES 模块，无需安装依赖或构建。在仓库根目录运行以下命令即可预览。

```bash
python Prototype/start.py
```

在 Windows 上，启动和 HTTP 检查都直接在本机执行。Codex 代启动时，使用获准访问本机网络的命令。受限环境里启动的 Python 进程能绑定端口，但从本机访问可能超时；受限环境里的探测也可能看不到正常运行的本机服务。确认本机访问 `http://127.0.0.1:11350/` 返回 HTTP 200 后，打开 [原型首页](http://127.0.0.1:11350/#home)。

遇到 `WinError 10048` 时，先在本机查 `11350` 的监听进程和 HTTP 响应。若已是正常运行的原型，沿用现有服务；若确认是无法访问的同一原型进程，重启该进程并验证原地址；若端口由其他程序占用，报告占用方。默认地址保持为 `11350`。

重复运行命令会复用已启动的原型服务。修改源码后刷新浏览器即可。按 `Ctrl+C` 停止服务。

## 代码组织

- `start.py` 在请求首页时把样式和原生 ES 模块映射内嵌到 HTML 中，刷新即可读取最新源码。欢迎页、新建弹框与工作台共用 `src/app.js` 的路由和事件处理。
- `src/` 和 `showcase/` 中的静态导入使用单行相对路径写法（如 `import { state } from './state.js';`）。按需请求的文件和第三方库用 `document.baseURI` 定位，因为内嵌模块没有文件目录。
- `src/router.js` 解析 URL 的 hash，`src/app.js` 负责页面渲染和事件委托，`src/*-actions.js` 处理具体操作。
- `src/pages/` 存放页面模块，`src/components/` 存放可复用组件。
- `src/state.js` 管理共享状态，`src/data/` 存放数据模型，`showcase/` 存放演示脚本和示例数据。
- `styles/` 存放样式，`assets/` 存放静态资源，`vendor/` 存放第三方库。
