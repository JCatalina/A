/**
 * 请求封装与竞态防护工具
 */

/**
 * 会话失效统一跳转登录页（兼容无头回归测试环境）
 */
export function handleUnauthorized() {
    if (typeof window !== "undefined" && window.location && typeof window.location.replace === "function") {
        window.location.replace("/login");
    }
}

/**
 * 通用 JSON fetch 封装
 * @param {string} url
 * @param {RequestInit} [options]
 * @returns {Promise<any>}
 */
export async function fetchJson(url, options = {}) {
    const res = await fetch(url, options);
    if (res.status === 401) {
        handleUnauthorized();
        const err = new Error("HTTP 401: Unauthorized");
        err.status = 401;
        throw err;
    }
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

