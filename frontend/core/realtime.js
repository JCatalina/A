/**
 * 前端实时 SSE 推送客户端（零外部依赖，全站单连接）
 *
 * 职责：
 * 1. 维护单条 EventSource("/api/stream/updates")，接收后端 SWR/调度器推送的数据版本变更；
 * 2. 将频道更新按 120ms 防抖分发给订阅者，配合活跃 Tab 判定实现「切 Tab 瞬开 + 后台算完无感秒更」；
 * 3. 在切 Tab 时上报当前活跃页签至 /api/stream/active-tab，让后端按需加速当前页、降频冷门页；
 * 4. 在无 EventSource / 无头回归测试环境中自动降级为安全 no-op。
 */

let es = null;
let connected = false;
let shouldBeConnected = false;
let reconnectTimer = null;
let hidePauseTimer = null;
let reconnectAttempt = 0;
let visBound = false;
let currentTab = "index";
let tabReportTimer = null;
let lastReportedTab = "";

const subscriptions = new Map(); // id -> { match, handler, debounceMs, timer, lastPayload }
let subSeq = 0;
const statusListeners = new Set();
const channelVersions = new Map();

function hasEventSource() {
    return typeof EventSource === "function";
}

function isPageHidden() {
    return typeof document !== "undefined" && document.visibilityState === "hidden";
}

function setConnected(next) {
    const val = Boolean(next);
    if (connected === val) return;
    connected = val;
    for (const fn of [...statusListeners]) {
        try { fn(connected); } catch (_) {}
    }
}

function buildMatcher(pattern) {
    if (Array.isArray(pattern)) {
        const matchers = pattern.map(buildMatcher);
        return (ch) => matchers.some((m) => m(ch));
    }
    const p = String(pattern || "");
    if (!p || p === "*") return () => true;
    if (p.endsWith("*")) {
        const prefix = p.slice(0, -1);
        return (ch) => ch.startsWith(prefix);
    }
    return (ch) => ch === p;
}

function dispatchChannelEvent(payload) {
    if (!payload || !payload.channel) return;
    const ch = String(payload.channel);
    const ver = Number(payload.version || 0);
    const prevVer = channelVersions.get(ch) || 0;
    if (ver > 0 && ver <= prevVer) return;
    if (ver > 0) channelVersions.set(ch, ver);

    for (const sub of subscriptions.values()) {
        if (!sub.match(ch)) continue;
        sub.lastPayload = payload;
        if (sub.timer) clearTimeout(sub.timer);
        sub.timer = setTimeout(() => {
            sub.timer = null;
            const latest = sub.lastPayload;
            sub.lastPayload = null;
            try {
                sub.handler(latest);
            } catch (err) {
                console.warn("[realtime] subscriber error:", ch, err);
            }
        }, sub.debounceMs);
    }
}

function handleSnapshot(snapshot) {
    if (!snapshot || typeof snapshot !== "object") return;
    const versions = snapshot.versions && typeof snapshot.versions === "object"
        ? snapshot.versions
        : snapshot;
    for (const [ch, v] of Object.entries(versions)) {
        const num = Number(v || 0);
        if (num > 0) channelVersions.set(ch, Math.max(channelVersions.get(ch) || 0, num));
    }
}

function scheduleReconnect() {
    if (!shouldBeConnected || isPageHidden() || !hasEventSource()) return;
    if (reconnectTimer) return;
    const delays = [1500, 3000, 6000, 12000, 25000];
    const delay = delays[Math.min(reconnectAttempt, delays.length - 1)];
    reconnectAttempt += 1;
    reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        openStream();
    }, delay);
}

function closeStream() {
    if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
    }
    if (es) {
        try { es.close(); } catch (_) {}
        es = null;
    }
    setConnected(false);
}

function openStream() {
    if (!shouldBeConnected || !hasEventSource() || isPageHidden()) return;
    if (es) return;
    try {
        const qs = currentTab ? `?tab=${encodeURIComponent(currentTab)}` : "";
        const stream = new EventSource(`/api/stream/updates${qs}`);
        es = stream;

        stream.addEventListener("open", () => {
            reconnectAttempt = 0;
            setConnected(true);
        });

        const onHandshake = (ev) => {
            reconnectAttempt = 0;
            setConnected(true);
            try {
                handleSnapshot(JSON.parse(ev.data || "{}"));
            } catch (_) {}
        };
        stream.addEventListener("hello", onHandshake);
        stream.addEventListener("snapshot", onHandshake);

        stream.addEventListener("update", (ev) => {
            try {
                dispatchChannelEvent(JSON.parse(ev.data || "{}"));
            } catch (_) {}
        });

        stream.onerror = () => {
            if (es === stream) {
                try { stream.close(); } catch (_) {}
                es = null;
            }
            setConnected(false);
            scheduleReconnect();
        };
    } catch (_) {
        setConnected(false);
        scheduleReconnect();
    }
}

function bindVisibilityOnce() {
    if (visBound || typeof document === "undefined" || typeof document.addEventListener !== "function") return;
    visBound = true;
    document.addEventListener("visibilitychange", () => {
        if (!shouldBeConnected) return;
        if (isPageHidden()) {
            if (hidePauseTimer) clearTimeout(hidePauseTimer);
            hidePauseTimer = setTimeout(() => {
                hidePauseTimer = null;
                if (isPageHidden()) closeStream();
            }, 15000);
        } else {
            if (hidePauseTimer) {
                clearTimeout(hidePauseTimer);
                hidePauseTimer = null;
            }
            if (!es) {
                reconnectAttempt = 0;
                openStream();
            }
            reportActiveTab(currentTab, true);
        }
    });
}

/**
 * 启动全站 SSE 推送连接
 */
export function connectRealtime() {
    shouldBeConnected = true;
    bindVisibilityOnce();
    if (!hasEventSource()) return;
    openStream();
}

/**
 * 主动断开 SSE 推送（供测试清理或退出登录使用）
 */
export function disconnectRealtime() {
    shouldBeConnected = false;
    if (hidePauseTimer) {
        clearTimeout(hidePauseTimer);
        hidePauseTimer = null;
    }
    if (tabReportTimer) {
        clearTimeout(tabReportTimer);
        tabReportTimer = null;
    }
    closeStream();
}

/**
 * 当前 SSE 长连接是否处于在线状态
 */
export function isRealtimeConnected() {
    return connected;
}

/**
 * 订阅 SSE 在线状态变化
 * @param {(connected: boolean) => void} fn
 * @returns {() => void}
 */
export function onRealtimeStatus(fn) {
    if (typeof fn !== "function") return () => {};
    statusListeners.add(fn);
    return () => statusListeners.delete(fn);
}

/**
 * 订阅指定频道（支持精确名、前缀通配如 "macro:*" 或频道数组）
 * @param {string | string[]} pattern
 * @param {(payload: {channel: string, version: number, ts: number, meta?: object}) => void} handler
 * @param {{debounceMs?: number}} [opts]
 * @returns {() => void}
 */
export function subscribeChannel(pattern, handler, opts = {}) {
    if (typeof handler !== "function") return () => {};
    const id = ++subSeq;
    const sub = {
        match: buildMatcher(pattern),
        handler,
        debounceMs: Number.isFinite(opts.debounceMs) ? opts.debounceMs : 120,
        timer: null,
        lastPayload: null,
    };
    subscriptions.set(id, sub);
    return () => {
        if (sub.timer) clearTimeout(sub.timer);
        subscriptions.delete(id);
    };
}

/**
 * 上报当前激活工作区至后端，用于盘中按需加速当前页与降频冷门页
 * @param {string} tabKey
 * @param {boolean} [force=false]
 */
export function reportActiveTab(tabKey, force = false) {
    const next = String(tabKey || "index").trim() || "index";
    currentTab = next;
    if (!force && next === lastReportedTab) return;
    if (typeof fetch !== "function" || !hasEventSource()) return;

    if (tabReportTimer) clearTimeout(tabReportTimer);
    tabReportTimer = setTimeout(() => {
        tabReportTimer = null;
        lastReportedTab = currentTab;
        try {
            fetch(`/api/stream/active-tab?tab=${encodeURIComponent(currentTab)}`, {
                method: "POST",
                keepalive: true,
            }).catch(() => {});
        } catch (_) {}
    }, 100);
}

/**
 * 供无头回归测试注入模拟推送事件，验证前端订阅路由逻辑
 * @param {{channel: string, version?: number, ts?: number, meta?: object}} payload
 */
export function __emitRealtimeForTest(payload) {
    dispatchChannelEvent({
        version: (channelVersions.get(payload?.channel) || 0) + 1,
        ts: Date.now() / 1000,
        ...(payload || {}),
    });
}
