"use strict";

const byId = (id) => document.getElementById(id);
const pages = { overview: "Overview", query: "SQL Assistant", ingestion: "Data Imports",
  vision: "Image Inspection" };
const state = {
  signedIn: false,
  workspaceVersion: 0, dashboardVersion: 0, photoVersion: 0,
  catalog: null, metrics: new Map(), dashboard: null, photo: null, imageData: null,
};
sessionStorage.removeItem("storeops-token");
const sessionEvents = new BroadcastChannel("storeops-session");
sessionEvents.addEventListener("message", () => location.reload());
const number = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });
const money = new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", maximumFractionDigits: 0,
});
const shortMoney = new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", notation: "compact", maximumFractionDigits: 1,
});
const dateFormat = new Intl.DateTimeFormat("en-IN", { month: "short", year: "numeric", timeZone: "UTC" });
const shortDate = new Intl.DateTimeFormat("en-IN", { month: "short", timeZone: "UTC" });
const monthDate = (period) => new Date(period + "-01T00:00:00Z");

function node(tag, content, className) {
  const item = document.createElement(tag);
  if (content != null) item.textContent = content;
  if (className) item.className = className;
  return item;
}

function setStatus(id, text, error = false) {
  const status = byId(id);
  status.textContent = text;
  status.classList.toggle("error", error);
}

function appError(message) {
  byId("app-error").textContent = message;
  byId("app-error").hidden = !message;
}

async function api(path, options = {}) {
  const response = await fetch("/api/" + path, {
    method: options.method || (options.body ? "POST" : "GET"),
    headers: {
      ...(options.body && { "Content-Type": "application/json" }),
      ...options.headers,
    },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "Request failed.");
    error.status = response.status;
    if (response.status === 401 && state.signedIn) location.reload();
    throw error;
  }
  return result;
}

function displayValue(key, value, compact = false) {
  if (value == null) return "—";
  const unit = state.metrics.get(key)?.unit;
  if (unit === "INR") return (compact ? shortMoney : money).format(value);
  return number.format(value) + (unit === "percent" ? "%" : unit === "hours" ? " h" : "");
}

function showPage(page) {
  if (!Object.hasOwn(pages, page)) page = "overview";
  document.querySelectorAll(".page").forEach((section) => { section.hidden = section.id !== page; });
  document.querySelectorAll(".nav-link").forEach((button) => {
    const active = button.dataset.page === page;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  byId("breadcrumb").replaceChildren("Workspace ", node("span", "/"), " " + pages[page]);
  if (page === "overview") drawTrend();
}

function option(value, label) {
  const item = node("option", label);
  item.value = value;
  return item;
}

async function connectWorkspace() {
  const version = ++state.workspaceVersion;
  state.catalog = null;
  state.dashboard = null;
  state.metrics = new Map();
  appError("");
  byId("query-result").hidden = true;
  byId("import-result").hidden = true;
  byId("import-form").hidden = true;
  byId("import-restricted").hidden = true;
  byId("payload").value = "";
  byId("query-form").querySelector("button").disabled = true;
  byId("import-form").querySelector(".primary").disabled = false;
  for (const key of ["query-status", "import-status"]) setStatus(key, "");
  for (const key of ["headline", "category-chart", "sku-table", "suggestions"]) byId(key).replaceChildren();
  for (const key of ["trend-metric", "category-month", "sku-summary"]) byId(key).textContent = "";
  const chart = byId("trend");
  chart.getContext("2d").clearRect(0, 0, chart.width, chart.height);
  chart.setAttribute("aria-label", "Monthly metric chart");
  try {
    const [catalog, definitions] = await Promise.all([api("catalog"), api("metrics")]);
    if (version !== state.workspaceVersion) return;
    state.catalog = catalog;
    state.metrics = new Map(definitions.metrics.map((entry) => [entry.key, entry]));
    byId("period").replaceChildren(...catalog.periods.map((period) =>
      option(period, dateFormat.format(monthDate(period)))));
    byId("period").value = catalog.periods.at(-1);
    byId("category").replaceChildren(option("", "All categories"), ...catalog.categories.map((name) =>
      option(name, name)));
    byId("metric").replaceChildren(...definitions.metrics.map((entry) => option(entry.key, entry.label)));
    const finance = catalog.role === "finance";
    byId("workspace-name").textContent = catalog.store + " · " + (finance ? "Finance" : "Operations");
    byId("metric").value = finance ? "net_sales" : "units";
    byId("question").placeholder = finance ? "Net sales by month" : "Units by month";
    byId("query-form").querySelector("button").disabled = false;
    byId("import-form").hidden = !finance;
    byId("import-restricted").hidden = finance;
    const questions = finance
      ? ["Net sales by month", "Top 5 SKUs by operating profit in 2026-12", "Gross margin by category in 2026-12"]
      : ["Units by month", "Top 5 SKUs by orders in 2026-12", "Return rate by category in 2026-12"];
    byId("suggestions").replaceChildren(...questions.map((question) => {
      const button = node("button", question);
      button.type = "button";
      button.addEventListener("click", () => {
        byId("question").value = question;
        byId("query-form").requestSubmit();
      });
      return button;
    }));
    state.signedIn = true;
    byId("sign-in").hidden = true;
    byId("sidebar").hidden = false;
    byId("workspace-content").hidden = false;
    await loadDashboard();
  } catch (error) {
    if (version !== state.workspaceVersion) return false;
    if (error.status !== 401) setStatus("sign-in-status", error.message, true);
    return false;
  }
  return true;
}

async function loadDashboard() {
  if (!state.catalog) return;
  const workspace = state.workspaceVersion;
  const version = ++state.dashboardVersion;
  appError("");
  const params = new URLSearchParams({
    period: byId("period").value, metric: byId("metric").value, category: byId("category").value,
  });
  try {
    const data = await api("dashboard?" + params);
    if (version !== state.dashboardVersion || workspace !== state.workspaceVersion) return;
    state.dashboard = data;
    showDashboard(data);
  } catch (error) {
    if (version === state.dashboardVersion && workspace === state.workspaceVersion) appError(error.message);
  }
}

function showDashboard(data) {
  byId("headline").replaceChildren(...data.summary.map(({ key, value, previous }) => {
    const tile = node("article", null, "kpi");
    let delta = "No prior month";
    let change = 0;
    const unit = state.metrics.get(key).unit;
    if (previous != null && value != null && (previous !== 0 || unit === "percent")) {
      const difference = value - previous;
      change = unit === "percent" ? difference : difference / Math.abs(previous) * 100;
      delta = (change > 0 ? "+" : "") + number.format(change) +
        (unit === "percent" ? " pp" : "%") + " vs. prior month";
    }
    tile.append(node("p", state.metrics.get(key).label), node("strong", displayValue(key, value, true)),
      node("div", delta, "delta " + (change > 0 ? "up" : change < 0 ? "down" : "")));
    return tile;
  }));
  byId("trend-metric").textContent = state.metrics.get(data.metric).label;
  byId("category-month").textContent = dateFormat.format(monthDate(data.period)) + " · All categories";
  const maximum = Math.max(1, ...data.categories.map(({ value }) => Math.abs(value ?? 0)));
  byId("category-chart").replaceChildren(...data.categories.map(({ category, value }) => {
    const group = node("div");
    const label = node("div", null, "category-row");
    label.append(node("span", category), node("strong", displayValue(data.metric, value, true)));
    const bar = node("meter");
    bar.min = 0;
    bar.max = maximum;
    bar.value = Math.abs(value ?? 0);
    bar.setAttribute("aria-label", category + ": " + displayValue(data.metric, value));
    group.append(label, bar);
    return group;
  }));
  drawTrend();
  showSkus();
}

function drawTrend() {
  const data = state.dashboard;
  const canvas = byId("trend");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!data || !width || !height) return;
  const trend = data.trend.filter((point) => point.value != null);
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.font = "11px system-ui, sans-serif";
  canvas.setAttribute("aria-label", state.metrics.get(data.metric).label + " by month. " +
    trend.map(({ period, value }) => shortDate.format(monthDate(period)) + " " +
      displayValue(data.metric, value)).join(", "));
  if (!trend.length) {
    ctx.fillStyle = "#5c6d65";
    ctx.fillText("No values for this selection.", 20, 30);
    return;
  }
  const values = trend.map(({ value }) => value);
  const min = Math.min(0, ...values);
  const max = Math.max(1, ...values) * 1.12;
  const left = 62, right = width - 19, top = 18, bottom = height - 27;
  const y = (value) => bottom - (value - min) * (bottom - top) / (max - min);
  const x = (index) => trend.length === 1 ? (left + right) / 2
    : left + index * (right - left) / (trend.length - 1);
  for (let index = 0; index <= 4; index += 1) {
    const value = min + (max - min) * index / 4;
    ctx.strokeStyle = "#e5ece4";
    ctx.beginPath();
    ctx.moveTo(left, y(value));
    ctx.lineTo(right, y(value));
    ctx.stroke();
    ctx.fillStyle = "#597065";
    ctx.textAlign = "right";
    ctx.fillText(displayValue(data.metric, value, true), left - 7, y(value) + 4);
  }
  ctx.textAlign = "center";
  const skip = Math.max(1, Math.ceil(trend.length / Math.max(2, (right - left) / 36)));
  trend.forEach(({ period }, index) => {
    if (index % skip === 0) ctx.fillText(shortDate.format(monthDate(period)), x(index), height - 8);
  });
  const line = () => trend.forEach(({ value }, index) => {
    if (index === 0) ctx.moveTo(x(index), y(value));
    else ctx.lineTo(x(index), y(value));
  });
  const gradient = ctx.createLinearGradient(0, top, 0, bottom);
  gradient.addColorStop(0, "#c6e6d1");
  gradient.addColorStop(1, "#f8fcf6");
  ctx.beginPath();
  line();
  ctx.lineTo(x(trend.length - 1), y(0));
  ctx.lineTo(x(0), y(0));
  ctx.closePath();
  ctx.fillStyle = gradient;
  ctx.fill();
  ctx.beginPath();
  line();
  ctx.lineWidth = 2.5;
  ctx.strokeStyle = "#2e7959";
  ctx.stroke();
  trend.forEach(({ value }, index) => {
    ctx.beginPath();
    ctx.arc(x(index), y(value), 3, 0, Math.PI * 2);
    ctx.fillStyle = "#2e7959";
    ctx.fill();
  });
}

function renderTable(target, headers, rows) {
  const table = node("table");
  const head = table.createTHead().insertRow();
  for (const [label, numeric] of headers) {
    const th = node("th", label, numeric ? "numeric" : "");
    th.scope = "col";
    head.append(th);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    values.forEach((value, index) => {
      const cell = row.insertCell();
      if (headers[index][1]) cell.className = "numeric";
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    });
  }
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = headers.length;
    cell.textContent = "No matching records.";
  }
  byId(target).replaceChildren(table);
}

function showSkus() {
  if (!state.dashboard) return;
  const { skus, metric } = state.dashboard;
  const filter = byId("sku-filter").value.trim().toLowerCase();
  const shown = skus.filter(({ name, sku, category }) => (name + " " + sku + " " + category)
    .toLowerCase().includes(filter));
  const features = [...new Set([metric, "units", "orders",
    ...(state.metrics.has("gross_margin") ? ["gross_margin", "operating_profit"] : ["return_rate"])])];
  byId("sku-summary").textContent = shown.length + " of " + skus.length + " SKUs · " +
    state.metrics.size + " available metrics";
  renderTable("sku-table", [["Product"], ["Category"],
    ...features.map((key) => [state.metrics.get(key).label, true])], shown.map((row) => {
    const product = node("span", row.name);
    product.append(node("small", row.sku, "sku-code"));
    return [product, row.category, ...features.map((key) => displayValue(key, row[key]))];
  }));
}

byId("query-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const version = state.workspaceVersion;
  const button = event.currentTarget.querySelector("button");
  if (button.disabled) return;
  button.disabled = true;
  byId("query-result").hidden = true;
  setStatus("query-status", "Planning and running query…");
  try {
    const result = await api("query", { body: { question: byId("question").value } });
    if (version !== state.workspaceVersion) return;
    renderTable("query-table", result.columns.map((field) => [
      field === "value" ? state.metrics.get(result.metric).label : field, field === "value",
    ]), result.rows.map((row) => result.columns.map((field) => field === "value"
      ? displayValue(result.metric, row[field]) : row[field])));
    byId("query-sql").textContent = result.sql + "\n\n" + JSON.stringify(result.parameters, null, 2);
    byId("query-timing").textContent = result.model + " · " + result.elapsed_ms + " ms";
    byId("query-result").hidden = false;
    setStatus("query-status", "");
  } catch (error) {
    if (version === state.workspaceVersion) setStatus("query-status", error.message, true);
  } finally {
    if (version === state.workspaceVersion) button.disabled = false;
  }
});

byId("load-payload").addEventListener("click", () => {
  if (!state.catalog) return;
  const sample = { units: 450, orders: 365, returns: 5, gross_sales: 215000,
    discounts: 16000, refunds: 1500, tax: 9875, ingredient_cost: 58200,
    packaging_cost: 6500, labor_cost: 18500, delivery_cost: 9400, platform_fee: 8200,
    marketing_cost: 5500, waste_cost: 1900, inventory_cost: 2300, rent_allocation: 7700,
    utilities: 3100, payment_fee: 3200, royalty: 9000, support_cost: 850, promo_orders: 85,
    online_orders: 251, stockout_hours: 4, inventory_units: 85 };
  const measures = Object.fromEntries(state.catalog.base_measures.map((key) => [key, sample[key]]));
  byId("payload").value = JSON.stringify({ records: [{
    sku: "SKU-PI01", period: "2026-12", measures,
  }] }, null, 2);
});

byId("import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const version = state.workspaceVersion;
  const button = event.currentTarget.querySelector(".primary");
  button.disabled = true;
  byId("import-result").hidden = true;
  try {
    const body = JSON.parse(byId("payload").value);
    setStatus("import-status", "Queueing import…");
    const queued = await api("ingestions", { body, headers: { "Idempotency-Key": crypto.randomUUID() } });
    if (version !== state.workspaceVersion) return;
    let result = { job_id: queued.job_id, status: "queued" };
    for (let attempt = 0; attempt < 20; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 300));
      if (version !== state.workspaceVersion) return;
      result = await api("ingestions/" + queued.job_id);
      if (version !== state.workspaceVersion) return;
      if (result.status !== "queued") break;
    }
    byId("import-result").textContent = JSON.stringify(result, null, 2);
    byId("import-result").hidden = false;
    setStatus("import-status", result.status === "complete" ? "Import complete."
      : result.error || "Import is queued.", result.status === "failed");
    if (result.status === "complete") await loadDashboard();
  } catch (error) {
    if (version === state.workspaceVersion) setStatus("import-status", error.message, true);
  } finally {
    if (version === state.workspaceVersion) button.disabled = false;
  }
});

function renderPhoto(detections = []) {
  const image = state.photo;
  const canvas = byId("photo-canvas");
  const scale = Math.min(1, 760 / Math.max(image.naturalWidth, image.naturalHeight));
  canvas.width = Math.round(image.naturalWidth * scale);
  canvas.height = Math.round(image.naturalHeight * scale);
  const ctx = canvas.getContext("2d");
  ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
  ctx.lineWidth = Math.max(1, canvas.width / 160);
  for (const detection of detections) {
    const [left, top, right, bottom] = detection.box;
    ctx.strokeStyle = detection.label === "Pepperoni" ? "#b0f081" : "#7addff";
    ctx.strokeRect(left * canvas.width, top * canvas.height, (right - left) * canvas.width,
      (bottom - top) * canvas.height);
  }
  canvas.hidden = false;
  byId("image-placeholder").hidden = true;
}

async function loadPhoto(file) {
  const version = ++state.photoVersion;
  if (file.size > 4 * 1024 * 1024) throw new Error("Images must be under 4 MB.");
  const image = new Image();
  const url = URL.createObjectURL(file);
  try {
    image.src = url;
    await image.decode();
  } finally {
    URL.revokeObjectURL(url);
  }
  const imageData = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(new Error("Could not read the selected image."));
    reader.readAsDataURL(file);
  });
  if (version !== state.photoVersion) return;
  state.photo = image;
  state.imageData = imageData;
  renderPhoto();
  byId("inspect").disabled = false;
  byId("detections").replaceChildren();
  setStatus("vision-status", "Image ready for inspection.");
}

byId("upload-photo").addEventListener("click", () => byId("photo").click());
byId("photo").addEventListener("change", async (event) => {
  const [file] = event.currentTarget.files;
  if (!file) return;
  try {
    await loadPhoto(file);
  } catch (error) {
    byId("inspect").disabled = !state.imageData;
    setStatus("vision-status", error.message, true);
  }
});
byId("sample").addEventListener("click", async () => {
  try {
    const response = await fetch("/inspection-sample.png");
    if (!response.ok) throw new Error("Sample image is unavailable.");
    await loadPhoto(await response.blob());
  } catch (error) {
    setStatus("vision-status", error.message, true);
  }
});
byId("inspect").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const version = state.photoVersion;
  button.disabled = true;
  setStatus("vision-status", "Running detection…");
  try {
    const result = await api("detections", { body: { image: state.imageData } });
    if (version !== state.photoVersion) return;
    renderPhoto(result.detections);
    byId("detections").replaceChildren(...result.detections.map(({ label, confidence }) =>
      node("li", label + " · " + number.format(confidence * 100) + "%")));
    setStatus("vision-status", result.detections.length + " detections · " + result.elapsed_ms + " ms");
  } catch (error) {
    if (version === state.photoVersion) setStatus("vision-status", error.message, true);
  } finally {
    if (version === state.photoVersion) button.disabled = false;
  }
});

byId("token-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  const token = byId("token").value.trim();
  byId("token").value = "";
  button.disabled = true;
  setStatus("sign-in-status", "");
  try {
    await api("session", { body: { token } });
    sessionEvents.postMessage("sign-in");
    if (!await connectWorkspace() && !byId("sign-in-status").textContent) {
      setStatus("sign-in-status", "The sign-in session could not be opened.", true);
    }
  } catch (error) {
    setStatus("sign-in-status", error.message, true);
  } finally {
    button.disabled = false;
  }
});
byId("sign-out").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("session", { method: "DELETE" });
    sessionEvents.postMessage("sign-out");
    location.replace(location.pathname);
  } catch (error) {
    appError(error.message);
    button.disabled = false;
  }
});
document.querySelectorAll(".nav-link").forEach((button) => {
  button.addEventListener("click", () => { location.hash = button.dataset.page; });
});
for (const filter of ["period", "category", "metric"]) byId(filter).addEventListener("change", loadDashboard);
byId("sku-filter").addEventListener("input", showSkus);
window.addEventListener("hashchange", () => showPage(location.hash.slice(1)));
new ResizeObserver(drawTrend).observe(byId("trend").parentElement);
showPage(location.hash.slice(1));
connectWorkspace().finally(() => { byId("token-form").querySelector("button").disabled = false; });
