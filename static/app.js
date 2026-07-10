"use strict";

const MAX_CSV_BYTES = 5 * 1024 * 1024;
const MAX_CSV_ROWS = 10000;
const state = {
  bars: [],
  demoBars: [],
  demoConfig: null,
  result: null,
  config: null,
  configHash: "",
  stateRevision: 0,
  dataSource: "deterministic_demo",
  pine: "",
  webhookUrl: "",
  customData: false,
  dirty: false,
  online: false
};
const byId = (id) => document.getElementById(id);
let toastTimer;

document.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  window.addEventListener("resize", () => state.result && renderCharts(state.result));
  await bootstrap();
});

function bindEvents() {
  byId("config-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    await runBacktest();
  });
  byId("config-form").addEventListener("input", markDirty);
  byId("symbol").addEventListener("input", (event) => {
    const upper = event.target.value.toUpperCase();
    if (upper !== event.target.value) event.target.value = upper;
  });
  byId("upload-button").addEventListener("click", () => byId("csv-file").click());
  byId("csv-file").addEventListener("change", handleCsvUpload);
  byId("reset-data").addEventListener("click", async () => {
    if (state.demoConfig) fillConfig(state.demoConfig);
    await runBacktest({
      bars: state.demoBars.map((bar) => ({ ...bar })),
      customData: false,
      uploadStatus: "已恢复确定性示例行情"
    });
  });
  byId("copy-pine").addEventListener("click", () => {
    if (!requireFreshResult()) return;
    copyText(state.pine, "Pine 脚本已复制");
  });
  byId("copy-webhook").addEventListener("click", () =>
    copyText(state.webhookUrl, "Webhook URL 已复制")
  );
  byId("test-webhook").addEventListener("click", sendTestWebhook);
  byId("refresh-alerts").addEventListener("click", loadAlerts);
}

async function bootstrap() {
  try {
    const payload = await api("/api/bootstrap");
    setOnline(true);
    state.demoBars = (payload.demo_bars || payload.bars).map((bar) => ({ ...bar }));
    state.demoConfig = payload.demo_config || payload.config;
    state.bars = payload.bars.map((bar) => ({ ...bar }));
    state.configHash = payload.config_hash;
    state.stateRevision = payload.state_revision;
    state.dataSource = payload.data_source;
    state.customData = payload.data_source !== "deterministic_demo";
    state.webhookUrl = payload.webhook_url;
    fillConfig(payload.config);
    applyResult(payload);
    byId("webhook-url").value = state.webhookUrl;
    await loadAlerts();
  } catch (error) {
    setOnline(false);
    setConfigState("服务离线", "error");
    showToast(error.message, true);
  }
}

async function runBacktest(options = {}) {
  if (!state.online) {
    showToast("服务离线，无法运行回测", true);
    return false;
  }
  const button = byId("run-backtest");
  const candidateBars = options.bars || state.bars;
  const candidateCustomData = options.customData ?? state.customData;
  setBusy(true);
  button.querySelector("span").textContent = "计算中…";
  try {
    const payload = await api("/api/backtest", {
      method: "POST",
      body: JSON.stringify({
        config: readConfig(),
        bars: candidateBars,
        state_revision: state.stateRevision,
        data_source: candidateCustomData ? "user_supplied" : "deterministic_demo"
      })
    });
    state.bars = payload.bars;
    state.customData = candidateCustomData;
    applyResult(payload);
    if (options.uploadStatus) byId("upload-status").textContent = options.uploadStatus;
    showToast("回测完成，报警逻辑已更新");
    return true;
  } catch (error) {
    if (error.network) setOnline(false);
    if (error.code === "state_conflict" && state.online) {
      await bootstrap();
      showToast("策略已由另一个本地进程更新，页面已刷新", true);
      return false;
    }
    state.dirty = true;
    setConfigState(error.network ? "服务离线 · 旧结果" : "回测失败 · 旧结果", "error");
    showToast(error.message, true);
    return false;
  } finally {
    setBusy(false);
    button.querySelector("span").textContent = "运行回测";
  }
}

function applyResult(payload) {
  state.config = payload.config;
  state.configHash = payload.config_hash || payload.result?.config_hash || state.configHash;
  state.stateRevision = payload.state_revision ?? state.stateRevision;
  state.dataSource = payload.data_source || state.dataSource;
  state.customData = state.dataSource !== "deterministic_demo";
  state.result = payload.result;
  state.pine = payload.pine_script;
  state.dirty = false;
  setConfigState("已应用", "applied");
  renderHeader(payload.result.latest_state);
  renderMetrics(payload.result.metrics);
  renderSignals(payload.result.signals || []);
  renderLatest(payload.result.latest_state);
  renderCharts(payload.result);
  byId("pine-code").textContent = state.pine;
  byId("bar-count").textContent = `${state.bars.length.toLocaleString("zh-CN")} 根 K 线`;
  byId("data-source").textContent = state.dataSource === "deterministic_demo"
    ? "确定性示例快照（非实时）"
    : state.dataSource === "user_supplied"
      ? "用户提供的持久化 CSV 快照"
      : "持久化数据快照（来源未标记）";
  byId("chart-title").textContent = `${state.config.symbol} · 离线价格与均线`;
}

function fillConfig(config) {
  byId("symbol").value = config.symbol;
  byId("timeframe").value = config.timeframe;
  byId("currency").value = config.currency;
  byId("fast-period").value = config.fast_period;
  byId("slow-period").value = config.slow_period;
  byId("initial-capital").value = config.initial_capital;
  byId("position-pct").value = config.position_pct;
  byId("commission-bps").value = config.commission_bps;
  byId("slippage-bps").value = config.slippage_bps;
}

function readConfig() {
  return {
    strategy_id: "sma_cross_v1",
    symbol: byId("symbol").value.trim().toUpperCase(),
    timeframe: byId("timeframe").value.trim(),
    currency: "USD",
    fast_period: Number(byId("fast-period").value),
    slow_period: Number(byId("slow-period").value),
    initial_capital: Number(byId("initial-capital").value),
    position_pct: Number(byId("position-pct").value),
    commission_bps: Number(byId("commission-bps").value),
    slippage_bps: Number(byId("slippage-bps").value)
  };
}

function markDirty() {
  if (!state.config) return;
  state.dirty = configFingerprint(readConfig()) !== configFingerprint(state.config);
  setConfigState(state.dirty ? "参数未应用" : "已应用", state.dirty ? "dirty" : "applied");
}

function configFingerprint(config) {
  const keys = [
    "strategy_id", "symbol", "timeframe", "currency", "fast_period",
    "slow_period", "initial_capital", "position_pct", "commission_bps",
    "slippage_bps"
  ];
  return JSON.stringify(keys.map((key) => config[key]));
}

function requireFreshResult() {
  if (!state.result || state.dirty) {
    showToast("请先成功运行回测，再使用当前脚本或报警", true);
    return false;
  }
  return true;
}

function setConfigState(text, className) {
  const element = byId("config-state");
  element.textContent = text;
  element.className = `version ${className}`;
}

function setOnline(online) {
  state.online = online;
  const status = byId("service-status");
  status.classList.toggle("offline", !online);
  byId("service-status-text").textContent = online ? "服务在线" : "服务离线";
  for (const id of ["run-backtest", "test-webhook", "refresh-alerts", "upload-button", "reset-data", "csv-file"]) {
    byId(id).disabled = !online;
  }
}

function setBusy(busy) {
  for (const id of ["run-backtest", "test-webhook", "refresh-alerts", "upload-button", "reset-data", "csv-file"]) {
    byId(id).disabled = busy || !state.online;
  }
}

function renderHeader(latest) {
  byId("hero-symbol").textContent = latest.symbol;
  byId("as-of").textContent = `截至 ${latest.as_of}`;
  const badge = byId("trend-badge");
  badge.className = `trend ${String(latest.trend).toLowerCase()}`;
  badge.textContent = latest.trend === "BULLISH"
    ? "多头排列"
    : latest.trend === "BEARISH" ? "空头排列" : "指标预热";
}

function renderMetrics(metrics) {
  setSigned(byId("metric-return"), metrics.total_return_pct, true);
  byId("metric-final").textContent = `期末权益 ${money(metrics.final_equity)}`;
  const drawdown = Number(metrics.max_drawdown_pct);
  byId("metric-drawdown").textContent = drawdown === 0 ? "0%" : `-${number(drawdown)}%`;
  byId("metric-drawdown").className = drawdown > 10 ? "negative" : "";
  byId("metric-trades").textContent = String(metrics.trade_count);
  byId("metric-win-rate").textContent = `胜率 ${number(metrics.win_rate_pct)}%`;
  byId("metric-alerts").textContent = String(metrics.alert_count);
  byId("metric-exposure").textContent = `持仓暴露 ${number(metrics.exposure_pct)}%`;
  byId("buy-hold").textContent = `买入持有 ${signed(metrics.buy_hold_return_pct)}%`;
}

function renderLatest(latest) {
  byId("latest-close").textContent = number(latest.close);
  byId("latest-averages").textContent = latest.fast == null
    ? "预热中"
    : `${number(latest.fast)} / ${number(latest.slow)}`;
  byId("latest-position").textContent = `${latest.position_qty.toLocaleString("zh-CN")} 股（模拟）`;
  const signal = latest.last_signal;
  byId("latest-signal").textContent = signal
    ? `${eventName(signal.event_type)} · ${signal.timestamp}`
    : "暂无";
}

function renderSignals(signals) {
  const body = byId("signals-body");
  body.replaceChildren();
  if (!signals.length) {
    body.appendChild(emptyTableRow("当前参数没有产生交叉信号"));
    return;
  }
  for (const signal of signals.slice().reverse()) {
    const row = document.createElement("tr");
    appendCell(row, signal.timestamp);
    const eventCell = document.createElement("td");
    const tag = document.createElement("span");
    tag.className = `event-tag ${signal.event_type.toLowerCase()}`;
    tag.textContent = eventName(signal.event_type);
    eventCell.appendChild(tag);
    row.appendChild(eventCell);
    appendCell(row, number(signal.price_hint));
    appendCell(row, `${number(signal.fast)} / ${number(signal.slow)}`);
    appendCell(
      row,
      signal.execution_timestamp
        ? `${signal.execution_timestamp} · ${number(signal.execution_price)}`
        : "等待下一根 K 线"
    );
    appendCell(row, statusName(signal.status));
    body.appendChild(row);
  }
}

function emptyTableRow(text) {
  const row = document.createElement("tr");
  const cell = document.createElement("td");
  cell.colSpan = 6;
  cell.className = "empty";
  cell.textContent = text;
  row.appendChild(cell);
  return row;
}

function appendCell(row, text) {
  const cell = document.createElement("td");
  cell.textContent = String(text ?? "");
  row.appendChild(cell);
}

function renderCharts(result) {
  drawLineChart(
    byId("price-chart"),
    [
      { values: result.series.closes, color: "#74f5b6", width: 2.2, dash: [] },
      { values: result.series.fast, color: "#ff9e58", width: 1.3, dash: [7, 4] },
      { values: result.series.slow, color: "#70a8ff", width: 1.3, dash: [2, 3] }
    ],
    result.series.timestamps,
    false
  );
  drawLineChart(
    byId("equity-chart"),
    [{ values: result.equity_curve.map((point) => point.equity), color: "#74f5b6", width: 2, dash: [] }],
    result.equity_curve.map((point) => point.timestamp),
    true
  );
}

function drawLineChart(canvas, datasets, labels, fill) {
  const rect = canvas.getBoundingClientRect();
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.max(1, Math.floor(rect.width * ratio));
  canvas.height = Math.max(1, Math.floor(rect.height * ratio));
  const context = canvas.getContext("2d");
  context.scale(ratio, ratio);
  const width = rect.width;
  const height = rect.height;
  const pad = { left: 14, right: 58, top: 16, bottom: 27 };
  const values = datasets.flatMap((dataset) =>
    dataset.values.filter((value) => Number.isFinite(value))
  );
  if (!values.length) return;
  let min = Math.min(...values);
  let max = Math.max(...values);
  const spread = Math.max(max - min, Math.abs(max) * 0.02, 1);
  min -= spread * 0.08;
  max += spread * 0.08;
  const x = (index) => pad.left + index * (width - pad.left - pad.right) / Math.max(labels.length - 1, 1);
  const y = (value) => pad.top + (max - value) * (height - pad.top - pad.bottom) / (max - min);

  context.font = "10px ui-sans-serif";
  context.fillStyle = "#789087";
  context.strokeStyle = "rgba(194,230,216,.09)";
  context.lineWidth = 1;
  context.setLineDash([]);
  for (let index = 0; index < 5; index += 1) {
    const value = max - index * (max - min) / 4;
    const pointY = y(value);
    context.beginPath();
    context.moveTo(pad.left, pointY);
    context.lineTo(width - pad.right, pointY);
    context.stroke();
    context.fillText(number(value), width - pad.right + 8, pointY + 3);
  }
  [0, Math.floor((labels.length - 1) / 2), labels.length - 1].forEach((index, position) => {
    context.fillStyle = "#789087";
    context.textAlign = position === 0 ? "left" : position === 2 ? "right" : "center";
    context.fillText(String(labels[index] || "").slice(0, 10), x(index), height - 6);
  });
  context.textAlign = "left";

  for (const dataset of datasets) {
    context.beginPath();
    context.setLineDash(dataset.dash || []);
    let started = false;
    dataset.values.forEach((value, index) => {
      if (!Number.isFinite(value)) {
        started = false;
        return;
      }
      const pointX = x(index);
      const pointY = y(value);
      if (!started) {
        context.moveTo(pointX, pointY);
        started = true;
      } else {
        context.lineTo(pointX, pointY);
      }
    });
    context.strokeStyle = dataset.color;
    context.lineWidth = dataset.width;
    context.lineJoin = "round";
    context.lineCap = "round";
    context.stroke();
    context.setLineDash([]);
    if (fill) {
      context.lineTo(x(dataset.values.length - 1), height - pad.bottom);
      context.lineTo(x(0), height - pad.bottom);
      context.closePath();
      const gradient = context.createLinearGradient(0, pad.top, 0, height - pad.bottom);
      gradient.addColorStop(0, "rgba(116,245,182,.2)");
      gradient.addColorStop(1, "rgba(116,245,182,0)");
      context.fillStyle = gradient;
      context.fill();
    }
  }
}

async function handleCsvUpload(event) {
  const file = event.target.files[0];
  if (!file) return;
  try {
    if (file.size > MAX_CSV_BYTES) throw new Error("CSV 不能超过 5 MB");
    const bars = parseCsv(await file.text());
    if (bars.length < 3) throw new Error("CSV 至少需要 3 行数据");
    await runBacktest({
      bars,
      customData: true,
      uploadStatus: `已载入 ${file.name} · ${bars.length} 根 K 线`
    });
  } catch (error) {
    showToast(`CSV 读取失败：${error.message}`, true);
  } finally {
    event.target.value = "";
  }
}

function parseCsv(text) {
  const records = parseCsvRecords(text.replace(/^\uFEFF/, ""));
  if (records.length < 2) throw new Error("文件没有数据行");
  if (records.length - 1 > MAX_CSV_ROWS) throw new Error(`CSV 不能超过 ${MAX_CSV_ROWS} 行`);
  const headers = records[0].map((header) => header.trim().toLowerCase());
  const indexOf = (...names) => {
    const index = headers.findIndex((header) => names.includes(header));
    if (index < 0) throw new Error(`缺少列：${names[0]}`);
    return index;
  };
  const columns = {
    timestamp: indexOf("timestamp", "date", "time"),
    open: indexOf("open", "o"),
    high: indexOf("high", "h"),
    low: indexOf("low", "l"),
    close: indexOf("close", "c"),
    volume: headers.findIndex((header) => ["volume", "vol", "v"].includes(header)),
    symbol: indexOf("symbol"),
    timeframe: indexOf("timeframe")
  };
  return records.slice(1).map((values, index) => {
    const rowNumber = index + 2;
    const bar = {
      timestamp: values[columns.timestamp]?.trim(),
      open: numericCsvValue(values[columns.open], rowNumber, "open"),
      high: numericCsvValue(values[columns.high], rowNumber, "high"),
      low: numericCsvValue(values[columns.low], rowNumber, "low"),
      close: numericCsvValue(values[columns.close], rowNumber, "close"),
      volume: columns.volume >= 0
        ? numericCsvValue(values[columns.volume], rowNumber, "volume")
        : 0
    };
    bar.symbol = values[columns.symbol]?.trim();
    bar.timeframe = values[columns.timeframe]?.trim();
    return bar;
  });
}

function parseCsvRecords(text) {
  const records = [];
  let record = [];
  let field = "";
  let quoted = false;
  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];
    if (character === '"') {
      if (quoted && text[index + 1] === '"') {
        field += '"';
        index += 1;
      } else if (!quoted && field.length > 0) {
        throw new Error("CSV 引号位置无效");
      } else {
        quoted = !quoted;
      }
    } else if (character === "," && !quoted) {
      record.push(field);
      field = "";
    } else if ((character === "\n" || character === "\r") && !quoted) {
      if (character === "\r" && text[index + 1] === "\n") index += 1;
      record.push(field);
      if (record.some((value) => value.trim() !== "")) records.push(record);
      record = [];
      field = "";
    } else {
      field += character;
    }
  }
  if (quoted) throw new Error("CSV 存在未闭合引号");
  record.push(field);
  if (record.some((value) => value.trim() !== "")) records.push(record);
  return records;
}

function numericCsvValue(value, row, column) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) throw new Error(`第 ${row} 行 ${column} 不是数字`);
  return numeric;
}

async function sendTestWebhook() {
  if (!requireFreshResult()) return;
  const button = byId("test-webhook");
  button.disabled = true;
  const now = new Date();
  const config = state.config;
  try {
    const payload = {
      schema: "tv.signal.v1",
      source_event_id: `${state.configHash}:browser:${config.symbol}:${now.getTime()}:TEST`,
      strategy_id: config.strategy_id,
      config_hash: state.configHash,
      symbol: config.symbol,
      timeframe: config.timeframe,
      bar_time: now.getTime(),
      event_type: "TEST",
      price_hint: state.result.latest_state.close
    };
    const response = await api(state.webhookUrl, {
      method: "POST",
      body: JSON.stringify(payload)
    });
    showToast(response.duplicate ? "重复报警已安全去重" : "测试报警已接收，不会下单");
    await loadAlerts();
  } catch (error) {
    if (error.network) setOnline(false);
    showToast(error.message, true);
  } finally {
    button.disabled = !state.online;
  }
}

async function loadAlerts() {
  if (!state.online) return;
  try {
    const payload = await api("/api/alerts?limit=20");
    const list = byId("alert-log");
    list.replaceChildren();
    if (!payload.items.length) {
      const empty = document.createElement("li");
      empty.className = "empty";
      empty.textContent = "暂无报警";
      list.appendChild(empty);
      return;
    }
    for (const item of payload.items) {
      const entry = document.createElement("li");
      const content = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = `${eventName(item.event_type)} · ${item.symbol}`;
      const eventId = document.createElement("span");
      eventId.textContent = item.source_event_id;
      content.append(title, eventId);
      const time = document.createElement("time");
      time.textContent = formatTime(item.received_at);
      entry.append(content, time);
      list.appendChild(entry);
    }
  } catch (error) {
    if (error.network) setOnline(false);
    showToast(error.message, true);
  }
}

async function api(url, options = {}) {
  let response;
  try {
    response = await fetch(url, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) }
    });
  } catch (cause) {
    const error = new Error("无法连接本地服务");
    error.network = true;
    error.cause = cause;
    throw error;
  }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.error?.message || `请求失败 (${response.status})`);
    error.status = response.status;
    error.code = payload.error?.code;
    throw error;
  }
  return payload;
}

async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(message);
  } catch {
    showToast("浏览器未允许复制，请手动选择文本", true);
  }
}

function showToast(message, error = false) {
  const toast = byId("toast");
  toast.textContent = message;
  toast.className = `toast show${error ? " error" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.className = "toast"; }, 4000);
}

function setSigned(element, value, percent = false) {
  element.textContent = `${signed(value)}${percent ? "%" : ""}`;
  element.className = Number(value) >= 0 ? "positive" : "negative";
}

function signed(value) {
  const numeric = Number(value);
  return `${numeric > 0 ? "+" : ""}${number(numeric)}`;
}

function number(value) {
  return Number(value ?? 0).toLocaleString("zh-CN", {
    maximumFractionDigits: 2,
    minimumFractionDigits: 0
  });
}

function money(value) {
  try {
    return new Intl.NumberFormat("zh-CN", {
      style: "currency",
      currency: state.config?.currency || "USD",
      maximumFractionDigits: 0
    }).format(Number(value ?? 0));
  } catch {
    return `${state.config?.currency || ""} ${number(value)}`.trim();
  }
}

function eventName(event) {
  return ({ ENTRY_LONG: "多头进入", EXIT_LONG: "多头退出", TEST: "测试报警" })[event] || "未知事件";
}

function statusName(status) {
  return ({
    simulated_executed: "已模拟执行",
    pending_next_bar: "待下一根",
    pending_no_next_bar: "等待新行情",
    ignored_position_state: "持仓状态忽略",
    ignored_insufficient_capital: "资金不足"
  })[status] || "未知状态";
}

function formatTime(value) {
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      month: "2-digit", day: "2-digit", hour: "2-digit",
      minute: "2-digit", second: "2-digit"
    }).format(new Date(value));
  } catch {
    return String(value);
  }
}
