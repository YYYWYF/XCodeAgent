import { state } from './state.js';
import { showcaseCreateRoute } from '../showcase/demo-entry.js';

// 演示入口和普通入口共用创建表单，地址只决定是否预填案例。
export function isShowcaseCreation() {
  return location.hash === `#${showcaseCreateRoute}`;
}

// 读取当前原型页面路由；工作台需要已创建或已打开的项目，未知、空路由或无项目的工作台地址回到欢迎页。
export function currentRoute() {
  const route = location.hash.slice(1);
  if (isShowcaseCreation()) return 'create';
  if (route === 'workbench') return state.hasProject ? 'workbench' : 'home';
  return ['home','create','open'].includes(route) ? route : 'home';
}
