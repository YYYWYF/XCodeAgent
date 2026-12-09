const sensitive = /auth|cookie|passw|passwd|pwd|secret|token|api.?key|credential|session.?id|signature|密码|令牌|密钥|凭据/i

/** 识别仅在请求地址预览中遮盖值的参数名称。 */
export function isSensitiveDebugField(name: string): boolean {
  return sensitive.test(name)
}
