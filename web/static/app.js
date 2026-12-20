// Invoice Extractor front end. All document text is inserted with textContent,
// never innerHTML: invoices are untrusted input.
"use strict";

const CONCURRENCY = 3;
const items = []; // { file, card, status: "queued"|"working"|"done"|"error", data, error }
let queue = [];
let running = 0;
let config = { max_file_mb: 10, accept: ".pdf,.png,.jpg,.jpeg,.webp,.heic,.heif", cache_ttl_hours: 24 };

const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  for (const c of children) {
    if (c == null) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function money(value, currency) {
  if (value == null) return "—";
  try {
    if (currency) return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(value);
  } catch (_) { /* unknown currency code: fall through */ }
  return value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function num(value) {
  return value == null ? "" : value.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

// ---------------------------------------------------------------- rendering

function renderCard(item) {
  const { card, file, status } = item;
  card.replaceChildren();
  card.className = "card" + (status === "error" ? " error" : "");

  const head = el("div", { class: "card-head" });
  if (status === "queued") head.append(el("span", { class: "pill" }, "Queued"));
  if (status === "working") head.append(el("span", { class: "spinner", "aria-label": "Processing" }));
  head.append(el("span", { class: "card-name", title: file.name }, file.name));
  if (status === "error") head.append(el("span", { class: "pill err" }, "Failed"));
  if (status === "done") {
    head.append(el("span", { class: "pill" }, item.data.document_type === "salary_slip" ? "Salary slip" : "Invoice"));
    const risk = item.data.authenticity?.risk;
    if (risk === "high") head.append(el("span", { class: "pill err" }, "Possible fake"));
    else if (risk === "review") head.append(el("span", { class: "pill warn" }, "Review authenticity"));
    const warn = item.data.warnings.length > 0;
    head.append(el("span", { class: "pill " + (warn ? "warn" : "ok") }, warn ? "Check" : "OK"));
  }
  card.append(head);

  if (status === "working") card.append(el("div", { class: "card-msg" }, "Reading the document…"));
  if (status === "error") {
    card.append(el("div", { class: "card-msg" }, item.error));
    if (item.retryable) {
      const btn = el("button", { type: "button", class: "retry" }, "Retry");
      btn.addEventListener("click", () => {
        Object.assign(item, { status: "queued", error: null, retryable: false });
        queue.push(item);
        renderCard(item);
        renderSummary();
        pump();
      });
      card.append(btn);
    }
  }
  if (status !== "done") return;

  const isSlip = item.data.document_type === "salary_slip";
  card.append(isSlip ? salaryFields(item.data.salary_slip) : invoiceFields(item.data.invoice));

  if (item.data.warnings.length) {
    card.append(el("ul", { class: "warnings" }, ...item.data.warnings.map((w) => el("li", {}, w))));
  }

  const auth = item.data.authenticity;
  if (auth) card.append(renderAuthenticity(auth));

  if (item.data.extracted_by) {
    card.append(el("p", { class: "ai-label" },
      el("span", { class: "ai-chip" }, "AI"),
      " Extracted by AI. Check values against the original document."));
  }

  card.append(isSlip ? salaryDetails(item.data.salary_slip) : invoiceDetails(item.data.invoice));
}

const field = (label, value, cls = "") =>
  el("div", { class: "field " + cls }, el("dt", {}, label), el("dd", {}, value ?? "—"));

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function amountTable(headers, rows, footer = []) {
  return el("table", {},
    el("thead", {}, el("tr", {}, ...headers.map(([h, cls]) => el("th", cls ? { class: cls } : {}, h)))),
    el("tbody", {}, ...rows, ...footer));
}

function invoiceFields(inv) {
  return el("dl", { class: "fields" },
    field("Vendor", inv.vendor?.name),
    field("Invoice #", inv.invoice_number),
    field("Date", inv.invoice_date),
    field("Due", inv.due_date),
    field("Customer", inv.customer?.name),
    field("Total", money(inv.total, inv.currency), "total"),
  );
}

function invoiceDetails(inv) {
  const rows = inv.line_items.map((li) => el("tr", {},
    el("td", {}, li.description),
    el("td", { class: "num" }, num(li.quantity)),
    el("td", { class: "num" }, li.unit_price == null ? "" : money(li.unit_price, inv.currency)),
    el("td", { class: "num" }, li.amount == null ? "" : money(li.amount, inv.currency))));
  const totals = [["Subtotal", inv.subtotal], ["Discount", inv.discount], ["Shipping", inv.shipping], ["Tax", inv.tax]]
    .filter(([, v]) => v != null)
    .map(([k, v]) => el("tr", {}, el("td", { colspan: "3", class: "num" }, k), el("td", { class: "num" }, money(v, inv.currency))));
  return el("details", {},
    el("summary", {}, plural(inv.line_items.length, "line item")),
    amountTable([["Description"], ["Qty", "num"], ["Unit price", "num"], ["Amount", "num"]], rows, totals),
    inv.notes ? el("p", { class: "card-msg" }, "Notes: " + inv.notes) : null,
  );
}

function salaryFields(s) {
  const period = s.pay_period_start || s.pay_period_end
    ? `${s.pay_period_start ?? "?"} – ${s.pay_period_end ?? "?"}` : null;
  return el("dl", { class: "fields" },
    field("Employer", s.employer?.name),
    field("Employee", s.employee?.name),
    field("Pay period", period),
    field("Paid on", s.pay_date),
    field("Gross pay", money(s.gross_pay, s.currency)),
    field("Deductions", money(s.total_deductions, s.currency)),
    field("Net pay", money(s.net_pay, s.currency), "total"),
  );
}

function salaryDetails(s) {
  const rows = (items) => items.map((it) =>
    el("tr", {}, el("td", {}, it.description), el("td", { class: "num" }, money(it.amount, s.currency))));
  const total = (label, v) => v == null ? [] :
    [el("tr", { class: "subtotal" }, el("td", { class: "num" }, label), el("td", { class: "num" }, money(v, s.currency)))];
  return el("details", {},
    el("summary", {}, `${plural(s.earnings.length, "earning")}, ${plural(s.deductions.length, "deduction")}`),
    amountTable([["Earnings"], ["Amount", "num"]], rows(s.earnings), total("Gross pay", s.gross_pay)),
    amountTable([["Deductions"], ["Amount", "num"]], rows(s.deductions), total("Total deductions", s.total_deductions)),
    s.notes ? el("p", { class: "card-msg" }, "Notes: " + s.notes) : null,
  );
}

const RISK_TEXT = {
  high: ["err", "Possible fake or AI-made document", "Strong signs this document was generated or altered. Confirm it with whoever issued it, through a contact you already trust, before relying on it."],
  review: ["warn", "Authenticity: needs a look", "Some things don't fit a normal document. Worth a second look before relying on it."],
  low: ["ok", "Authenticity: no warning signs", "No signs of AI generation or editing were found."],
};

function renderAuthenticity(auth) {
  const [cls, title, explain] = RISK_TEXT[auth.risk] || RISK_TEXT.review;
  const shown = auth.signals.filter((s) => s.severity !== "info");
  const extra = auth.signals.filter((s) => s.severity === "info");
  const signalList = (list) => el("ul", { class: "signals" },
    ...list.map((s) => el("li", {}, el("span", { class: "src" }, s.source), " ", s.message)));

  const box = el("details", { class: `auth auth-${cls}` });
  if (auth.risk !== "low") box.open = true;
  box.append(...[
    el("summary", {}, title),
    el("p", {}, explain),
    shown.length ? signalList(shown) : null,
    extra.length ? el("p", { class: "muted" }, "Other notes:") : null,
    extra.length ? signalList(extra) : null,
    el("p", { class: "muted" }, auth.note),
  ].filter(Boolean));
  return box;
}

function renderSummary() {
  $("toolbar").hidden = items.length === 0;
  const done = items.filter((i) => i.status === "done").length;
  const failed = items.filter((i) => i.status === "error").length;
  const pending = items.length - done - failed;
  const parts = [`${done} of ${items.length} done`];
  if (failed) parts.push(`${failed} failed`);
  const flagged = items.filter((i) => i.status === "done" && i.data.authenticity?.risk === "high").length;
  if (flagged) parts.push(`${flagged} possible fake${flagged === 1 ? "" : "s"}`);
  if (pending) parts.push(`${pending} in progress`);
  $("summary").textContent = parts.join(" · ");
  $("dl-csv").disabled = $("dl-json").disabled = done === 0;
}

// ---------------------------------------------------------------- uploading

function addFiles(fileList) {
  const allowed = config.accept.split(",");
  for (const file of fileList) {
    const card = el("article");
    const item = { file, card, status: "queued" };
    const ext = "." + (file.name.split(".").pop() || "").toLowerCase();
    if (!allowed.includes(ext)) {
      Object.assign(item, { status: "error", error: "Unsupported file type. Use PDF, PNG, JPG, WEBP or HEIC." });
    } else if (file.size > config.max_file_mb * 1024 * 1024) {
      Object.assign(item, { status: "error", error: `File is larger than ${config.max_file_mb} MB.` });
    } else {
      queue.push(item);
    }
    items.push(item);
    $("results").append(card);
    renderCard(item);
  }
  renderSummary();
  pump();
}

function pump() {
  while (running < CONCURRENCY && queue.length) {
    const item = queue.shift();
    running++;
    upload(item).finally(() => { running--; renderSummary(); pump(); });
  }
}

async function upload(item) {
  item.status = "working";
  renderCard(item);
  const body = new FormData();
  body.append("file", item.file);
  try {
    const res = await fetch("/api/extract", { method: "POST", body });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(payload.detail || `Something went wrong (error ${res.status}). Try again.`);
      // Server-side and rate-limit failures may work on a second try; bad files won't.
      err.retryable = res.status >= 500 || res.status === 429;
      throw err;
    }
    Object.assign(item, { status: "done", data: payload });
  } catch (err) {
    const network = err instanceof TypeError;
    Object.assign(item, {
      status: "error",
      error: network ? "Network error. Check your connection and try again." : err.message,
      retryable: network || Boolean(err.retryable),
    });
  }
  renderCard(item);
}

// ---------------------------------------------------------------- downloads

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = el("a", { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Spreadsheet apps run cells that start with = + - @ as formulas; neutralise them.
function csvCell(v) {
  if (v == null) return "";
  let s = String(v);
  if (typeof v === "string" && /^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

// Same columns as invoice_extractor/rows.py: one row per invoice line / earning / deduction.
const CSV_COLUMNS = ["file", "document_type", "issuer", "recipient", "reference", "date", "period",
  "currency", "line_type", "description", "quantity", "unit_price", "amount",
  "document_total", "authenticity_risk", "extracted_by"];

function csvRows(it) {
  const d = it.data, risk = d.authenticity?.risk ?? "";
  if (d.document_type === "salary_slip") {
    const s = d.salary_slip;
    const period = s.pay_period_start || s.pay_period_end ? `${s.pay_period_start ?? ""} to ${s.pay_period_end ?? ""}` : "";
    const base = [it.file.name, "salary_slip", s.employer?.name, s.employee?.name, s.employee?.employee_id,
      s.pay_date, period, s.currency];
    return [
      ...s.earnings.map((e) => [...base, "earning", e.description, null, null, e.amount, s.net_pay, risk, "AI"]),
      ...s.deductions.map((e) => [...base, "deduction", e.description, null, null, e.amount, s.net_pay, risk, "AI"]),
    ];
  }
  const inv = d.invoice;
  const base = [it.file.name, "invoice", inv.vendor?.name, inv.customer?.name, inv.invoice_number,
    inv.invoice_date, "", inv.currency];
  return inv.line_items.map((li) =>
    [...base, "item", li.description, li.quantity, li.unit_price, li.amount, inv.total, risk, "AI"]);
}

function toCSV() {
  const lines = [CSV_COLUMNS.join(",")];
  for (const it of items) {
    if (it.status !== "done") continue;
    for (const row of csvRows(it)) lines.push(row.map(csvCell).join(","));
  }
  return lines.join("\r\n");
}

function toJSON() {
  const done = items.filter((i) => i.status === "done");
  return JSON.stringify({
    notice: done[0]?.data.extracted_by?.notice ?? "Extracted automatically by an AI model. Check values against the original document.",
    results: done.map((i) => ({
      file: i.file.name,
      document_type: i.data.document_type,
      [i.data.document_type]: i.data.document_type === "salary_slip" ? i.data.salary_slip : i.data.invoice,
      warnings: i.data.warnings,
      authenticity: i.data.authenticity,
      extracted_by: i.data.extracted_by,
    })),
  }, null, 2);
}

// ---------------------------------------------------------------- wiring

async function init() {
  try {
    const res = await fetch("/api/config");
    if (res.ok) config = { ...config, ...(await res.json()) };
  } catch (_) { /* keep defaults */ }

  const input = $("file-input");
  input.accept = config.accept;
  $("drop-hint").textContent = `PDF, PNG, JPG, WEBP or HEIC · up to ${config.max_file_mb} MB each`;
  if (config.cache_ttl_hours > 0) {
    $("privacy").textContent =
      `Files are sent to Google Gemini to be read and are not stored on this site. ` +
      `Invoice results are kept for ${config.cache_ttl_hours} hours so re-uploads are instant; ` +
      `salary slip results are never kept. ` +
      `Salary slips contain personal data: only upload your own, or ones you're allowed to share.`;
  }

  input.addEventListener("change", () => { addFiles(input.files); input.value = ""; });

  const drop = $("drop");
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); }
  });
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => {
    e.preventDefault(); drop.classList.add("over");
  }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); addFiles(e.dataTransfer.files); });
  // Stop the browser from opening a file dropped outside the zone.
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  $("dl-csv").addEventListener("click", () => download("documents.csv", toCSV(), "text/csv"));
  $("dl-json").addEventListener("click", () => download("documents.json", toJSON(), "application/json"));
  $("clear").addEventListener("click", () => {
    queue = [];
    items.length = 0;
    $("results").replaceChildren();
    renderSummary();
  });
}

init();
