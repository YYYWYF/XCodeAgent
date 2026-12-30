/** 需求材料 HTML 原型的隔离沙盒协议地址与预处理工具。 */

export const MATERIAL_HTML_FRAME_URL = 'devagentstudio-design://runtime/material-html-frame.html'

export const MATERIAL_HTML_SANDBOX_CSP =
  "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; " +
  "img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; " +
  "base-uri 'none'; form-action 'none';"

const META_REFRESH_PATTERN = /<meta\b[^>]*http-equiv\s*=\s*(?:"refresh"|'refresh'|refresh)[^>]*>/gi

/** 构造在原型脚本前执行的隔离兜底脚本：模拟内存存储、拦截外链跳转并上报运行时错误。 */
function buildSandboxPreludeScript(nonce: string): string {
  const safeNonce = JSON.stringify(nonce)
  return `<script>(function(){'use strict';var N=${safeNonce};` +
    `function memStorage(){var s=Object.create(null);return{` +
    `get length(){return Object.keys(s).length;},` +
    `key:function(i){var k=Object.keys(s);return i>=0&&i<k.length?k[i]:null;},` +
    `getItem:function(k){k=String(k);return Object.prototype.hasOwnProperty.call(s,k)?s[k]:null;},` +
    `setItem:function(k,v){s[String(k)]=String(v);},` +
    `removeItem:function(k){delete s[String(k)];},` +
    `clear:function(){s=Object.create(null);}};} ` +
    `['localStorage','sessionStorage'].forEach(function(name){try{void window[name];}catch(_){` +
    `var m=memStorage();try{Object.defineProperty(window,name,{configurable:true,enumerable:true,get:function(){return m;}});}catch(_e){}}});` +
    `try{void document.cookie;}catch(_){var c='';try{Object.defineProperty(document,'cookie',{configurable:true,enumerable:true,get:function(){return c;},set:function(v){c=String(v);}});}catch(_e){}}` +
    `try{var ps=history.pushState,rs=history.replaceState;` +
    `history.pushState=function(){try{return ps.apply(history,arguments);}catch(_){}};` +
    `history.replaceState=function(){try{return rs.apply(history,arguments);}catch(_){}};}catch(_){}` +
    `document.addEventListener('click',function(e){var path=e.composedPath?e.composedPath():[e.target];` +
    `for(var i=0;i<path.length;i++){var el=path[i];if(el&&el.tagName==='A'&&el.getAttribute){` +
    `var href=(el.getAttribute('href')||'').trim();if(href&&href[0]!=='#'){e.preventDefault();return;}}}},true);` +
    `function reportErr(msg){try{window.parent.postMessage({type:'material-html-runtime-error',nonce:N,error:String(msg||'未知脚本错误')},'*');}catch(_){}}` +
    `window.addEventListener('error',function(e){reportErr((e&&e.message)||'脚本运行异常');});` +
    `window.addEventListener('unhandledrejection',function(e){var r=e&&e.reason;reportErr((r&&r.message)||String(r||'未处理的异步异常'));});` +
    `window.addEventListener('DOMContentLoaded',function(){try{window.parent.postMessage({type:'material-html-rendered',nonce:N,ok:true},'*');}catch(_){}});` +
    `})();</script>`
}

/** 将严格离线 CSP 与沙盒兜底脚本注入用户 HTML 头部，保留原 DOCTYPE 与标准模式。 */
export function injectHtmlSandboxPrelude(rawHtml: string, nonce: string): string {
  const sanitized = rawHtml.replace(META_REFRESH_PATTERN, '')
  const prelude = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${MATERIAL_HTML_SANDBOX_CSP}">${buildSandboxPreludeScript(nonce)}`

  // 优先在 <head> 开标签后注入（限定在正文/脚本前，避免误匹配脚本字符串中的 <head>）。
  const boundaryMatch = sanitized.match(/<(?:body|script)\b/i)
  const searchEnd = boundaryMatch?.index ?? sanitized.length
  const headSlice = sanitized.slice(0, searchEnd)
  const headMatch = headSlice.match(/<head(?:\s[^>]*)?>/i)
  if (headMatch && headMatch.index !== undefined) {
    const insertAt = headMatch.index + headMatch[0].length
    return `${sanitized.slice(0, insertAt)}${prelude}${sanitized.slice(insertAt)}`
  }

  const htmlMatch = headSlice.match(/<html(?:\s[^>]*)?>/i)
  if (htmlMatch && htmlMatch.index !== undefined) {
    const insertAt = htmlMatch.index + htmlMatch[0].length
    return `${sanitized.slice(0, insertAt)}<head>${prelude}</head>${sanitized.slice(insertAt)}`
  }

  const doctypeMatch = headSlice.match(/^\s*<!doctype\b[^>]*>/i)
  if (doctypeMatch && doctypeMatch.index !== undefined) {
    const insertAt = doctypeMatch.index + doctypeMatch[0].length
    return `${sanitized.slice(0, insertAt)}<head>${prelude}</head>${sanitized.slice(insertAt)}`
  }

  return `<!doctype html><html><head>${prelude}</head><body>${sanitized}</body></html>`
}
