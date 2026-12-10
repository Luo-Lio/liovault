/**
 * 伪造 fetch 的 JSON 响应，不产生网络请求。
 * @param {any} body - JSON 响应内容。
 * @param {number} [status=200] - HTTP 状态码。
 * @returns {{ok: boolean, status: number, json: () => Promise<any>}} 响应对象。
 */
export function res(body, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body }
}
