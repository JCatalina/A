/**
 * 请求封装与竞态防护工具
 */

/**
 * 通用 JSON fetch 封装
 * @param {string} url
 * @param {RequestInit} [options]
 * @returns {Promise<any>}
 */
export async function fetchJson(url, options = {}) {
    const res = await fetch(url, options);
    if (!res.ok) {
        const text = await res.text().catch(() => "");
        const err = new Error(`HTTP ${res.status}: ${text || res.statusText}`);
        err.status = res.status;
        throw err;
    }
    return res.json();
}

/**
 * 创建请求令牌守卫，自动丢弃被新请求抢占的过期异步响应
 */
export function createRequestGuard() {
    let seq = 0;
    return {
        next() {
            seq += 1;
            return seq;
        },
        isLatest(token) {
            return token === seq;
        },
        current() {
            return seq;
        },
    };
}

