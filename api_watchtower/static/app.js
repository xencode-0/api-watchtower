"use strict";

const REFRESH = 10000;
const WINDOWS = ["1h", "24h", "7d", "30d"];
const STATES = { up: "Up", down: "Down", paused: "Paused", unknown: "Waiting" };
const ERRORS = { timeout: "Timeout", dns: "DNS", connection: "Connection", tls: "Certificate", status: "Status", content: "Content", config: "Setup" };
const ALERTS = { down: ["down", "Down"], recovered: ["up", "Recovered"], slow: ["slow", "Slow"], normal: ["up", "Normal speed"] };
const DELIVERY = { none: "Dashboard only", sent: "Webhook sent", failed: "Webhook failed" };

const state = { view: "endpoints", endpoint: null, window: "24h", editing: null };
const $ = (id) => document.getElementById(id);

/** Build an element. Text is always set as text, so names and answers cannot inject markup. */
function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((child) => child !== null));
  return node;
}

const button = (label, onclick, kind = "") => el("button", { class: `button ${kind}`, type: "button", onclick }, label);
const milliseconds = (value) => (value === null ? "–" : `${Math.round(value).toLocaleString("en")} ms`);
const percent = (value) => (value === null ? "–" : `${value === 100 ? "100" : Math.min(value, 99.99).toFixed(2)}%`);

function clock(seconds, withDate = true) {
  const options = { hour: "2-digit", minute: "2-digit", hour12: false };
  if (withDate) Object.assign(options, { month: "short", day: "numeric" });
  return new Date(seconds * 1000).toLocaleString("en-GB", options);
}

function duration(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return "under 1 min";
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  return `${Math.floor(minutes / 1440)} d ${Math.floor((minutes % 1440) / 60)} h`;
}

function showError(message, id = "message") {
  $(id).textContent = message;
  $(id).hidden = !message;
}

async function api(path, method = "GET", body = {}) {
  const options = method === "GET" ? {} : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("The dashboard server does not answer. Is it still running?");
  }
  if (response.status === 204) return null;
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error || "The request failed");
  return answer;
}

function statusLabel(endpoint) {
  return endpoint.slow ? el("span", { class: "status slow" }, "Slow") : el("span", { class: `status ${endpoint.state}` }, STATES[endpoint.state]);
}

function stats(items) {
  return el("section", { class: "panel stats" }, ...items.map(([label, value, note]) =>
    el("div", {}, el("span", {}, label), el("strong", {}, value), note ? el("small", {}, ` ${note}`) : null)));
}

/* Endpoint list */

function strip(buckets) {
  return el("div", { class: "strip", "aria-hidden": "true" }, ...buckets.map((bucket) => {
    const kind = !bucket.checks ? "empty" : !bucket.failed ? "ok" : bucket.failed === bucket.checks ? "bad" : "some";
    return el("i", { class: kind, title: `${clock(bucket.start)}: ${bucket.checks} checks, ${bucket.failed} failed` });
  }));
}

function renderList(data) {
  const { endpoints } = data;
  if (!endpoints.length) {
    return [el("section", { class: "panel empty" },
      el("h2", {}, "Nothing is monitored yet"),
      el("p", { class: "muted" }, "Add an endpoint that you own or have permission to monitor."),
      button("Add endpoint", () => openEditor(null), "primary"))];
  }
  const active = endpoints.filter((endpoint) => endpoint.state !== "paused");
  const checks = endpoints.reduce((sum, endpoint) => sum + endpoint.summary.checks, 0);
  const failed = endpoints.reduce((sum, endpoint) => sum + endpoint.summary.failed, 0);
  const rows = endpoints.map((endpoint) =>
    el("button", { class: "endpoint", type: "button", onclick: () => openEndpoint(endpoint.id) },
      statusLabel(endpoint),
      el("div", { class: "name" }, el("b", {}, endpoint.name), el("span", { class: "mono" }, endpoint.url)),
      strip(endpoint.buckets),
      el("span", { class: "num" }, percent(endpoint.summary.uptime)),
      el("span", { class: "num p95" }, milliseconds(endpoint.summary.p95_ms))));
  return [
    stats([
      ["Up now", String(active.filter((endpoint) => endpoint.state === "up").length), `of ${active.length}`],
      ["Uptime, 24 hours", percent(checks ? (100 * (checks - failed)) / checks : null)],
      ["Failed checks", failed.toLocaleString("en"), `of ${checks.toLocaleString("en")}`],
      ["Webhook alerts", data.webhook ? "On" : "Off"],
    ]),
    el("section", { class: "panel" },
      el("header", {}, el("h2", {}, "Endpoints"), el("span", { class: "muted" }, "Last 24 hours"),
        el("div", { class: "right" }, ...exportLinks("window=24h"))),
      el("div", { class: "endpoint head" }, ...["Status", "Endpoint", "Checks"].map((text) => el("span", {}, text)),
        el("span", { class: "num" }, "Uptime"), el("span", { class: "num" }, "p95")),
      ...rows),
  ];
}

const exportLinks = (query) => ["csv", "json"].map((kind) =>
  el("a", { class: "button", href: `/api/export.${kind}?${query}`, download: "" }, kind.toUpperCase()));

/* One endpoint */

function table(headings, rows, emptyText) {
  if (!rows.length) return el("div", { class: "body muted" }, emptyText);
  return el("table", {}, el("thead", {}, el("tr", {}, ...headings.map((text) => el("th", {}, text)))),
    el("tbody", {}, ...rows.map((cells) => el("tr", {}, ...cells.map((cell) => el("td", cell instanceof Node ? {} : { class: "wrap" }, cell))))));
}

function renderEndpoint(endpoint) {
  const { summary } = endpoint;
  const windows = el("div", { class: "segmented", role: "group", "aria-label": "Period" }, ...WINDOWS.map((name) =>
    el("button", { type: "button", "aria-pressed": String(state.window === name), onclick: () => { state.window = name; refresh(); } }, name)));
  const time = (at) => el("span", { class: "nowrap" }, clock(at));
  return [
    button("Back to all endpoints", () => openView("endpoints"), "quiet back"),
    el("div", { class: "detail-head" },
      el("div", { class: "title" }, el("h1", {}, endpoint.name), statusLabel(endpoint), el("div", { class: "url mono" }, `${endpoint.method} ${endpoint.url}`)),
      windows,
      button("Check now", () => checkNow(endpoint.id)),
      button("Edit", () => openEditor(endpoint))),
    stats([
      ["Uptime", percent(summary.uptime), `${summary.checks.toLocaleString("en")} checks`],
      ["Average latency", milliseconds(summary.average_ms)],
      ["Median", milliseconds(summary.p50_ms)],
      ["95th percentile", milliseconds(summary.p95_ms)],
    ]),
    el("section", { class: "panel" },
      el("header", {}, el("h2", {}, "Latency"), el("span", { class: "muted" }, "Average of successful checks, in ms. Red marks show failed checks."),
        el("div", { class: "right" }, ...exportLinks(`window=${state.window}&endpoint=${endpoint.id}`))),
      el("div", { class: "body" }, latencyChart(endpoint.buckets, { limit: endpoint.slow_ms, formatTime: (at) => clock(at, state.window !== "1h") }))),
    el("div", { class: "two" },
      el("section", { class: "panel" }, el("header", {}, el("h2", {}, "Downtime")),
        table(["Started", "Length", "Reason"], endpoint.incidents.map((incident) => [
          time(incident.started_at),
          incident.ended_at ? duration(incident.ended_at - incident.started_at) : el("span", { class: "status down" }, `${duration(endpoint.end - incident.started_at)} so far`),
          incident.reason]), "No downtime in this period.")),
      el("section", { class: "panel" }, el("header", {}, el("h2", {}, "Errors")),
        table(["Kind", "Detail", "Count", "Latest"], endpoint.errors.map((item) => [ERRORS[item.error] ?? item.error, item.detail, String(item.count), time(item.last_at)]),
          "No errors in this period."))),
    el("section", { class: "panel" }, el("header", {}, el("h2", {}, "Recent checks")),
      el("div", { class: "scroll" }, table(["Time", "Result", "Status", "Latency", "Detail"], endpoint.recent.map((check) => [
        time(check.at), el("span", { class: `status ${check.ok ? "up" : "down"}` }, check.ok ? "OK" : "Failed"),
        String(check.status ?? "–"), milliseconds(check.latency_ms), check.detail || "–"]), "No checks yet. The first one runs within a few seconds."))),
  ];
}

async function checkNow(id) {
  try {
    await api(`/api/endpoints/${id}/check`, "POST");
    await refresh();
  } catch (error) {
    showError(error.message);
  }
}

/* Alerts */

function renderAlerts(alerts, endpoints) {
  const names = new Map(endpoints.map((endpoint) => [endpoint.id, endpoint.name]));
  return [el("section", { class: "panel" }, el("header", {}, el("h2", {}, "Alerts"), el("span", { class: "muted" }, "Newest first")),
    el("div", { class: "scroll" }, table(["Time", "Kind", "Endpoint", "Message", "Delivery"], alerts.map((alert) => [
      el("span", { class: "nowrap" }, clock(alert.created_at)),
      el("span", { class: `status ${ALERTS[alert.kind][0]}` }, ALERTS[alert.kind][1]),
      names.get(alert.endpoint_id) ?? "–", alert.message, DELIVERY[alert.delivery]]), "No alerts yet.")))];
}

/* Editor */

function openEditor(endpoint) {
  state.editing = endpoint;
  const form = $("form");
  form.reset();
  $("editor-title").textContent = endpoint ? `Edit ${endpoint.name}` : "Add endpoint";
  $("delete").hidden = !endpoint;
  $("delete").textContent = "Delete";
  for (const field of form.elements) {
    if (!endpoint || !(field.name in endpoint)) continue;
    if (field.type === "checkbox") field.checked = endpoint[field.name];
    else field.value = endpoint[field.name];
  }
  togglePermission();
  showError("", "form-error");
  $("editor").showModal();
}

/** Permission is asked for a new address, not when other settings change. */
function togglePermission() {
  $("permission").hidden = Boolean(state.editing) && $("form").elements.url.value.trim() === state.editing.url;
}

async function saveEndpoint(event) {
  event.preventDefault();
  const body = {};
  for (const field of $("form").elements) {
    if (!field.name) continue;
    if (field.type === "checkbox") body[field.name] = field.checked;
    else if (field.type === "number") body[field.name] = field.value === "" ? null : Number(field.value);
    else body[field.name] = field.value;
  }
  try {
    const { editing } = state;
    await api(editing ? `/api/endpoints/${editing.id}` : "/api/endpoints", editing ? "PUT" : "POST", body);
    $("editor").close();
    await refresh();
  } catch (error) {
    showError(error.message, "form-error");
  }
}

async function deleteEndpoint() {
  // The first press asks, the second one deletes.
  if ($("delete").textContent === "Delete") {
    $("delete").textContent = "Delete with all history?";
    return;
  }
  try {
    await api(`/api/endpoints/${state.editing.id}`, "DELETE");
    $("editor").close();
    openView("endpoints");
  } catch (error) {
    showError(error.message, "form-error");
  }
}

/* Navigation and refresh */

function openView(view) {
  state.view = view;
  state.endpoint = null;
  refresh();
  window.scrollTo(0, 0);
}

function openEndpoint(id) {
  state.view = "endpoints";
  state.endpoint = id;
  refresh();
  window.scrollTo(0, 0);
}

let latest = 0;

async function refresh() {
  const ticket = ++latest;
  try {
    const overview = await api("/api/overview");
    let content;
    if (state.view === "alerts") {
      content = renderAlerts(await api("/api/alerts"), overview.endpoints);
      if (overview.unseen_alerts) await api("/api/alerts/seen", "POST");
      overview.unseen_alerts = 0;
    } else if (state.endpoint !== null) {
      content = renderEndpoint(await api(`/api/endpoints/${state.endpoint}?window=${state.window}`));
    } else {
      content = renderList(overview);
    }
    if (ticket !== latest) return; // a newer refresh has started
    $("view").replaceChildren(...content);
    $("unseen").textContent = overview.unseen_alerts;
    $("unseen").hidden = !overview.unseen_alerts;
    for (const view of ["endpoints", "alerts"]) $(`tab-${view}`).setAttribute("aria-selected", String(state.view === view));
    showError("");
  } catch (error) {
    if (ticket === latest) showError(error.message);
  }
}

$("add").addEventListener("click", () => openEditor(null));
$("cancel").addEventListener("click", () => $("editor").close());
$("delete").addEventListener("click", deleteEndpoint);
$("form").addEventListener("submit", saveEndpoint);
$("form").elements.url.addEventListener("input", togglePermission);
$("tab-endpoints").addEventListener("click", () => openView("endpoints"));
$("tab-alerts").addEventListener("click", () => openView("alerts"));
setInterval(() => {
  // Do not redraw under someone who is reading a tooltip or filling in the form.
  if (!document.hidden && !$("editor").open && !document.querySelector(".chart:hover")) refresh();
}, REFRESH);
refresh();
