/**
 * ECharts 实例生命周期与自适应 ResizeObserver 管理
 */

const chartRegistry = new Map();
const observerRegistry = new Map();

function ensureContainerSize(el) {
    if (!el) return;
    if (el.clientWidth <= 0) {
        el.style.width = "100%";
    }
}

/**
 * 获取或初始化指定 DOM 上的 ECharts 实例，并挂载防抖 ResizeObserver
 * @param {string|HTMLElement} target DOM id 或元素
 * @returns {any|null}
 */
export function getOrInitChart(target) {
    if (typeof echarts === "undefined") return null;
    const el = typeof target === "string" ? document.getElementById(target) : target;
    if (!el) return null;

    const existing = chartRegistry.get(el) || echarts.getInstanceByDom(el);
    if (existing) {
        if (!chartRegistry.has(el)) chartRegistry.set(el, existing);
        return existing;
    }

    ensureContainerSize(el);
    const inst = echarts.init(el);
    chartRegistry.set(el, inst);

    if (typeof ResizeObserver !== "undefined" && !observerRegistry.has(el)) {
        const ro = new ResizeObserver(() => {
            if (el.clientWidth > 0 && el.clientHeight > 0 && !inst.isDisposed?.()) {
                try {
                    inst.resize();
                } catch (_) {
                    // 忽略卸载过程中的尺寸异常
                }
            }
        });
        ro.observe(el);
        observerRegistry.set(el, ro);
    }

    return inst;
}

/**
 * 获取已存在的 ECharts 实例
 * @param {string|HTMLElement} target
 */
export function getChart(target) {
    const el = typeof target === "string" ? document.getElementById(target) : target;
    if (!el) return null;
    return chartRegistry.get(el) || (typeof echarts !== "undefined" ? echarts.getInstanceByDom(el) : null);
}

/**
 * 销毁并清理指定的 ECharts 实例与 ResizeObserver
 * @param {string|HTMLElement} target
 */
export function disposeChart(target) {
    const el = typeof target === "string" ? document.getElementById(target) : target;
    if (!el) return;
    const ro = observerRegistry.get(el);
    if (ro) {
        ro.disconnect();
        observerRegistry.delete(el);
    }
    const inst = chartRegistry.get(el);
    if (inst && !inst.isDisposed?.()) {
        try {
            inst.dispose();
        } catch (_) {
            // ignore
        }
    }
    chartRegistry.delete(el);
}

/**
 * 批量调整指定容器集合中的 ECharts 尺寸
 * @param {Array<string|HTMLElement>} targets
 */
export function resizeCharts(targets = []) {
    for (const t of targets) {
        const inst = getChart(t);
        if (inst && !inst.isDisposed?.()) {
            try {
                inst.resize();
            } catch (_) {
                // ignore
            }
        }
    }
}

/**
 * 调整所有当前挂载且可见的 ECharts 实例尺寸
 */
export function resizeAllCharts() {
    for (const [el, inst] of chartRegistry.entries()) {
        if (!el || !el.isConnected || inst.isDisposed?.()) continue;
        if (el.clientWidth > 0 && el.clientHeight > 0) {
            try {
                inst.resize();
            } catch (_) {
                // ignore
            }
        }
    }
}

