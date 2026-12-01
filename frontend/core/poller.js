/**
 * 智能分域轮询器：仅在页面可见且工作区处于当前激活 Tab 时触发对应轮询任务
 */

const globalJobs = new Map();
const workspaceJobs = new Map();
let started = false;
let currentActiveTab = "index";
let workspacePaused = false;
let globalBound = false;

function isPageVisible() {
    if (typeof document === "undefined") return true;
    return document.visibilityState !== "hidden";
}

function runSafe(fn, key) {
    try {
        const res = fn();
        if (res && typeof res.catch === "function") {
            res.catch((err) => console.warn(`[poller] job "${key}" failed:`, err));
        }
    } catch (err) {
        console.warn(`[poller] job "${key}" threw:`, err);
    }
}

function createTimerForJob(job, shouldRun) {
    if (job.timerId) {
        clearInterval(job.timerId);
    }
    job.timerId = setInterval(() => {
        if (!started || !isPageVisible()) return;
        if (shouldRun()) {
            runSafe(job.fn, job.key);
        }
    }, job.intervalMs);
}

/**
 * 注册全局定时轮询任务（如顶部三大指数行情条）
 * @param {string} key
 * @param {Function} fn
 * @param {number} intervalMs
 */
export function registerGlobal(key, fn, intervalMs) {
    const existing = globalJobs.get(key);
    if (existing?.timerId) clearInterval(existing.timerId);
    const job = { key, fn, intervalMs, timerId: null };
    globalJobs.set(key, job);
    if (started) {
        createTimerForJob(job, () => true);
    }
}

/**
 * 注册工作区级轮询任务（仅当 activeTab === tabKey 时执行）
 * @param {string} tabKey
 * @param {Function} fn
 * @param {number} intervalMs
 * @param {string} [jobKey]
 */
export function registerWorkspace(tabKey, fn, intervalMs, jobKey = `${tabKey}:${workspaceJobs.size}`) {
    const existing = workspaceJobs.get(jobKey);
    if (existing?.timerId) clearInterval(existing.timerId);
    const job = { key: jobKey, tabKey, fn, intervalMs, timerId: null };
    workspaceJobs.set(jobKey, job);
    if (started) {
        createTimerForJob(job, () => !workspacePaused && currentActiveTab === job.tabKey);
    }
}

/**
 * 暂停或恢复全部工作区级自动轮询（历史回放模式下暂停，避免实时数据覆盖历史）
 * @param {boolean} paused
 */
export function setWorkspacePollingPaused(paused) {
    workspacePaused = Boolean(paused);
}

/**
 * 通知轮询器当前已切换至哪个工作区
 * @param {string} tabKey
 */
export function notifyTabActivated(tabKey) {
    currentActiveTab = tabKey || "index";
}

/**
 * 手动执行一轮当前状态匹配的轮询（主要用于测试与可见恢复）
 * @param {{includeGlobal?: boolean, activeTab?: string}} [opts]
 */
export function tickPoller(opts = {}) {
    const active = opts.activeTab ?? currentActiveTab;
    if (!isPageVisible()) return;
    if (opts.includeGlobal !== false) {
        for (const job of globalJobs.values()) {
            runSafe(job.fn, job.key);
        }
    }
    if (!workspacePaused) {
        for (const job of workspaceJobs.values()) {
            if (job.tabKey === active) {
                runSafe(job.fn, job.key);
            }
        }
    }
}

/**
 * 启动轮询调度与页面可见性监听
 */
export function startPoller() {
    if (started) return;
    started = true;
    for (const job of globalJobs.values()) {
        createTimerForJob(job, () => true);
    }
    for (const job of workspaceJobs.values()) {
        createTimerForJob(job, () => !workspacePaused && currentActiveTab === job.tabKey);
    }
    if (!globalBound && typeof document !== "undefined" && typeof document.addEventListener === "function") {
        globalBound = true;
        document.addEventListener("visibilitychange", () => {
            if (isPageVisible() && started) {
                tickPoller({ includeGlobal: true });
            }
        });
    }
}

/**
 * 停止并重置所有定时器（供测试清理使用）
 */
export function resetPoller() {
    started = false;
    workspacePaused = false;
    for (const job of globalJobs.values()) {
        if (job.timerId) clearInterval(job.timerId);
    }
    for (const job of workspaceJobs.values()) {
        if (job.timerId) clearInterval(job.timerId);
    }
    globalJobs.clear();
    workspaceJobs.clear();
    currentActiveTab = "index";
}

