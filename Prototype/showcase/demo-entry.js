// 欢迎页演示链接使用的创建路由。
export const showcaseCreateRoute = 'create?showcase';

// 从首屏已显示的项目卡片读取案例的名称、路径和简介，供其它入口复用。
export function readShowcaseProject(row) {
  return {
    name:row.querySelector('.project-copy strong').textContent,
    projectPath:row.querySelector('.project-copy small').textContent,
    description:row.querySelector('.project-description').textContent
  };
}
