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

在 Windows 本机启动服务，确认 `http://127.0.0.1:11350/` 返回 HTTP 200 后，用 Codex 内置浏览器打开 [原型首页](http://127.0.0.1:11350/#home)。若沙箱无法访问，请在本机检查，保持端口 `11350`。

重复运行命令会复用已启动的原型服务。修改源码后刷新浏览器即可。按 `Ctrl+C` 停止服务。

## 代码组织

- `index.html` 加载样式和入口模块 `src/entry.js`，后者按需加载 `src/app.js`。
- `src/router.js` 解析 URL 的 hash，`src/app.js` 负责页面渲染和事件委托，`src/*-actions.js` 处理具体操作。
- `src/pages/` 存放页面模块，`src/components/` 存放可复用组件。
- `src/state.js` 管理共享状态，`src/data/` 存放数据模型，`showcase/` 存放演示脚本和示例数据。
- `styles/` 存放样式，`assets/` 存放静态资源，`vendor/` 存放第三方库。
