import { safe } from '../state.js';
import { home } from './home.js';
import { icon } from '../components/icons.js';
import { requirementEditor } from '../components/requirement-editor.js';

// 新建应用面向业务同学：只选项目目录、应用方向和基础能力，路由、开发环境、认证参数等留给计划阶段的技术配置。
export function create({ projectPath = '', name = '', description = '' } = {}) {
  return `${home()}<div class="overlay"><form id="create-form" class="dialog">
    <div class="dialog-head"><div><h2>新建应用</h2><p class="muted">描述应用需求并选择要生成的工程。</p></div><a href="#home" class="close" aria-label="关闭">×</a></div>
    <div class="dialog-body create-body">
      <section><h3>项目目录</h3><p class="hint">在创建应用时选择，保存后无法修改。</p><div class="row"><input id="project-path" aria-label="项目目录" required value="${safe(projectPath)}"><button type="button" data-action="choose-folder">选择文件夹</button></div><p class="hint">请输入一个新的项目目录，或选择一个空目录；已有应用目录不能复用。</p></section>
      <section><h3>基础信息</h3><label for="name">应用名称 *</label><input id="name" required value="${safe(name)}">
      <label>应用图标</label><div class="icon-choices" aria-label="应用图标"><label><input type="radio" name="app-icon" value="应用" checked> ${icon('grid')}</label><label><input type="radio" name="app-icon" value="桌面"> ${icon('monitor')}</label><label><input type="radio" name="app-icon" value="数据"> ${icon('data')}</label><label><input type="radio" name="app-icon" value="团队"> ${icon('users')}</label></div>
      <div class="req-create">
        <label id="requirement-description-label" for="description">应用需求描述 *</label>
        <p class="req-editor-hint">可添加 PRD 文档、HTML 原型或老系统 UI 截图；图片材料仅限系统界面截图，请勿上传其他图片。</p>
        ${requirementEditor({}, description)}
      </div>
      </section>
      <section class="create-module create-module-frontend"><div class="row between create-layer"><h3>前端</h3><label class="check"><input type="checkbox" name="generate-frontend" checked>生成前端工程</label></div>
        <div id="create-frontend-config" class="create-module-fields"><p class="hint">页面根路由在计划阶段的技术配置中确认。</p></div>
      </section>
      <section class="create-module create-module-data"><div class="row between create-layer"><h3>后端</h3><label class="check"><input type="checkbox" name="generate-backend" checked>生成后端工程</label></div><input id="module-backend-required" type="hidden" name="module-backend-required" value="on" disabled><div id="create-backend-config" class="create-module-fields"><p class="hint">数据库环境、登录与权限、行内第三方资源在计划阶段配置。</p></div></section>
      <section class="create-module create-module-agent"><div class="row between create-layer"><h3>智能体</h3><label class="check"><input id="create-agent" type="checkbox" name="application-agent">生成智能体工程</label></div></section>
    </div>
    <div class="dialog-foot"><a class="button" href="#home">取消</a><button class="primary">创建并规划页面</button></div>
  </form></div>`;
}
