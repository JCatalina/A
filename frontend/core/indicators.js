/**
 * 纯技术指标计算工具函数 (MA / RSI / KDJ / MACD / ATR / EMA)
 */

export function calcMA(data, period) {
    const result = [];
    for (let i = 0; i < data.length; i++) {
        if (i < period - 1) { result.push(null); continue; }
        let sum = 0;
        for (let j = i - period + 1; j <= i; j++) sum += data[j];
        result.push(sum / period);
    }
    return result;
}

export function calcEMA(data, period) {
    const result = [];
    const multiplier = 2 / (period + 1);
    let ema = null;
    for (let i = 0; i < data.length; i++) {
        if (data[i] === null || data[i] === undefined) { result.push(null); continue; }
        if (ema === null) { ema = data[i]; }
        else { ema = (data[i] - ema) * multiplier + ema; }
        result.push(ema);
    }
    return result;
}

export function calcRSI(closes, period) {
    const result = [];
    for (let i = 0; i < closes.length; i++) {
        if (i < period) { result.push(50); continue; }
        let gains = 0, losses = 0;
        for (let j = i - period + 1; j <= i; j++) {
            const diff = closes[j] - closes[j - 1];
            if (diff > 0) gains += diff;
            else losses -= diff;
        }
        const avgGain = gains / period;
        const avgLoss = losses / period;
        const rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
        result.push(100 - 100 / (1 + rs));
    }
    return result;
}

export function calcKDJ(highs, lows, closes, p = 9) {
    const k = [], d = [], j = [];
    let prevK = 50, prevD = 50;
    for (let i = 0; i < closes.length; i++) {
        if (i < p - 1) { k.push(50); d.push(50); j.push(50); continue; }
        const hh = Math.max(...highs.slice(i - p + 1, i + 1));
        const ll = Math.min(...lows.slice(i - p + 1, i + 1));
        const rsv = hh === ll ? 50 : (closes[i] - ll) / (hh - ll) * 100;
        const curK = 2 / 3 * prevK + 1 / 3 * rsv;
        const curD = 2 / 3 * prevD + 1 / 3 * curK;
        const curJ = 3 * curK - 2 * curD;
        k.push(curK); d.push(curD); j.push(curJ);
        prevK = curK; prevD = curD;
    }
    return { k, d, j };
}

export function calcMACD(closes, short = 12, long = 26, signal = 9) {
    const emaShort = calcEMA(closes, short);
    const emaLong = calcEMA(closes, long);
    const dif = emaShort.map((v, i) => (v != null && emaLong[i] != null) ? v - emaLong[i] : null);
    const validDif = dif.filter(v => v !== null);
    const deaRaw = calcEMA(validDif, signal);
    const dea = [];
    let validIdx = 0;
    for (let i = 0; i < dif.length; i++) {
        if (dif[i] === null) { dea.push(null); }
        else { dea.push(deaRaw[validIdx] || 0); validIdx++; }
    }
    const hist = dif.map((v, i) => (v != null && dea[i] != null) ? 2 * (v - dea[i]) : null);
    return { dif, dea, hist };
}

export function calcATR(highs, lows, closes, period = 14) {
    const result = [];
    const trs = [];
    for (let i = 0; i < closes.length; i++) {
        const tr = i === 0
            ? highs[i] - lows[i]
            : Math.max(highs[i] - lows[i], Math.abs(highs[i] - closes[i - 1]), Math.abs(lows[i] - closes[i - 1]));
        trs.push(tr);
        const win = trs.slice(Math.max(0, i - period + 1), i + 1);
        result.push(win.reduce((a, b) => a + b, 0) / win.length);
    }
    return result;
}

