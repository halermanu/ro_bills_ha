const RO_BILLS_CARD_VERSION = "1.0.0";

const PROVIDER_COLORS = {
  orange: "#ff7900",
  vodafone: "#e60000",
  digi: "#0055a5",
  retim: "#2e7d32",
  hidroelectrica: "#0284c7",
  nn: "#ea580c",
  allianz_tiriac: "#003781",
  manual: "#64748b",
  custom_email: "#7c3aed",
};

const PROVIDER_NAMES = {
  orange: "Orange România",
  vodafone: "Vodafone România",
  digi: "Digi România",
  retim: "RETIM",
  hidroelectrica: "Hidroelectrica",
  nn: "NN Asigurări / Pensii",
  allianz_tiriac: "Allianz-Țiriac",
  manual: "Manual / Other",
  custom_email: "Custom Email",
};

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeUrl(url) {
  if (!url || typeof url !== "string") return "";
  const trimmed = url.trim();
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  return "";
}

function formatMoney(val, currency = "RON") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  return `${Number(val).toFixed(2)} ${currency || "RON"}`;
}

class RoBillsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {
      title: "RO Bills",
      entity: "",
      default_filter: "unpaid",
      group_by: "provider",
      show_paid: true,
    };
    this._hass = null;
    this._payload = null;
    this._payloadRevision = null;
    this._loading = false;
    this._filter = "unpaid";
    this._groupBy = "provider";
    this._modal = null; // { type: "pay" | "add", billKey?: string, editProfile?: boolean }
    this._toast = "";
  }

  static getConfigElement() {
    return document.createElement("ro-bills-card-editor");
  }

  static getStubConfig() {
    return {
      title: "RO Bills",
      entity: "",
      default_filter: "unpaid",
      group_by: "provider",
      show_paid: true,
    };
  }

  setConfig(config) {
    const raw = config || {};
    this._config = {
      title: raw.title || "RO Bills",
      entity: raw.entity || "",
      default_filter: raw.default_filter || "unpaid",
      group_by: raw.group_by || "provider",
      show_paid: raw.show_paid !== false,
    };
    this._filter = this._config.default_filter;
    this._groupBy = this._config.group_by;
    this._render();
  }

  getCardSize() {
    return 8;
  }

  set hass(hass) {
    this._hass = hass;
    this._ensurePayloadLoaded();
    if (this._modal) {
      return;
    }
    this._render();
  }

  _findHubEntityId() {
    if (!this._hass || !this._hass.states) return null;
    if (this._config.entity && this._hass.states[this._config.entity]) {
      return this._config.entity;
    }
    if (this._hass.states["sensor.ro_bills_hub_total_unpaid"]) {
      return "sensor.ro_bills_hub_total_unpaid";
    }
    return (
      Object.keys(this._hass.states).find((id) => {
        const attrs = this._hass.states[id]?.attributes || {};
        return attrs.transport === "websocket" && Object.prototype.hasOwnProperty.call(attrs, "payload_revision");
      }) || null
    );
  }

  _ensurePayloadLoaded(force = false) {
    if (!this._hass || this._loading) return;
    const entityId = this._findHubEntityId();
    const stateObj = entityId ? this._hass.states[entityId] : null;
    const revision = stateObj?.attributes?.payload_revision ?? "init";
    if (!force && this._payload && this._payloadRevision === revision) {
      return;
    }

    this._loading = true;
    this._hass
      .callWS({ type: "ro_bills/dashboard_payload" })
      .then((payload) => {
        this._payload = payload && typeof payload === "object" ? payload : { bills: [], summary: {} };
        this._payloadRevision = revision;
      })
      .catch(() => {
        // Ignore transient WS errors
      })
      .finally(() => {
        this._loading = false;
        if (!this._modal) {
          this._render();
        }
      });
  }

  _showToast(msg) {
    this._toast = msg;
    this._render();
    window.setTimeout(() => {
      this._toast = "";
      if (!this._modal) this._render();
    }, 2800);
  }

  async _callService(service, data) {
    if (!this._hass) return;
    await this._hass.callService("ro_bills", service, data);
    this._payloadRevision = null;
    this._ensurePayloadLoaded(true);
  }

  _filteredBills() {
    const bills = Array.isArray(this._payload?.bills) ? this._payload.bills : [];
    return bills.filter((bill) => {
      const status = bill.effective_status || bill.status || "unknown";
      if (!this._config.show_paid && status === "paid") return false;
      if (this._filter === "unpaid") return status === "unpaid" || status === "overdue";
      if (this._filter === "overdue") return status === "overdue";
      if (this._filter === "paid") return status === "paid";
      return true;
    });
  }

  _groupBills(bills) {
    const groups = new Map();
    for (const bill of bills) {
      let key = "";
      let label = "";
      if (this._groupBy === "due_date") {
        key = bill.due_date ? bill.due_date.slice(0, 7) : "no_due_date";
        label = bill.due_date ? `Due ${bill.due_date.slice(0, 7)}` : "No due date";
      } else if (this._groupBy === "status") {
        key = bill.effective_status || bill.status || "unknown";
        label = key.toUpperCase();
      } else {
        key = bill.provider || "manual";
        label = bill.provider_name || PROVIDER_NAMES[key] || key;
      }
      if (!groups.has(key)) groups.set(key, { key, label, items: [] });
      groups.get(key).items.push(bill);
    }
    return Array.from(groups.values());
  }

  _copyText(text) {
    if (!text) return;
    navigator.clipboard?.writeText(text).then(
      () => this._showToast("Copied to clipboard"),
      () => this._showToast("Clipboard unavailable")
    );
  }

  _render() {
    if (!this.shadowRoot) return;
    const summary = this._payload?.summary || {};
    const bills = this._filteredBills();
    const groups = this._groupBills(bills);

    const modalHtml = this._renderModal();

    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; font-family: var(--paper-font-body1_-_font-family, sans-serif); }
        ha-card { padding: 16px; color: var(--primary-text-color); }
        .header { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; flex-wrap: wrap; }
        .title-wrap { display: flex; align-items: center; gap: 10px; }
        .title { font-size: 1.2rem; font-weight: 700; margin: 0; }
        .actions { display: flex; gap: 8px; flex-wrap: wrap; }
        button {
          cursor: pointer; border: 1px solid var(--divider-color, #cbd5e1);
          background: var(--secondary-background-color, #f1f5f9);
          color: var(--primary-text-color);
          border-radius: 8px; padding: 6px 12px; font-size: 0.84rem; font-weight: 600;
        }
        button.primary {
          background: var(--primary-color, #03a9f4); color: #fff; border-color: transparent;
        }
        button.success { background: #16a34a; color: #fff; border-color: transparent; }
        button.danger { background: #dc2626; color: #fff; border-color: transparent; }
        button.sm { padding: 4px 9px; font-size: 0.78rem; }
        .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; margin-bottom: 14px; }
        .kpi {
          background: var(--secondary-background-color, rgba(127,127,127,0.08));
          border-radius: 10px; padding: 10px 12px;
        }
        .kpi-label { font-size: 0.75rem; color: var(--secondary-text-color); margin-bottom: 4px; }
        .kpi-val { font-size: 1.15rem; font-weight: 700; }
        .kpi-val.overdue { color: var(--error-color, #dc2626); }
        .toolbar { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
        .chips { display: flex; gap: 6px; flex-wrap: wrap; }
        .chip { border-radius: 999px; padding: 5px 11px; font-size: 0.78rem; }
        .chip.active { background: var(--primary-color, #03a9f4); color: #fff; border-color: transparent; }
        select, input {
          padding: 6px 10px; border-radius: 8px; border: 1px solid var(--divider-color, #cbd5e1);
          background: var(--card-background-color, #fff); color: var(--primary-text-color); font-size: 0.85rem;
        }
        .group { margin-top: 12px; }
        .group-hdr { font-size: 0.86rem; font-weight: 700; color: var(--secondary-text-color); margin-bottom: 6px; text-transform: uppercase; letter-spacing: 0.03em; }
        .bill-row {
          display: flex; justify-content: space-between; align-items: center; gap: 12px;
          padding: 10px 12px; border-radius: 10px; margin-bottom: 8px;
          border: 1px solid var(--divider-color, rgba(127,127,127,0.2));
          flex-wrap: wrap;
        }
        .bill-main { display: flex; flex-direction: column; gap: 3px; min-width: 210px; flex: 1; }
        .bill-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
        .badge {
          display: inline-block; padding: 2px 8px; border-radius: 999px;
          font-size: 0.72rem; font-weight: 700; color: #fff;
        }
        .status-pill {
          font-size: 0.72rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
          text-transform: uppercase;
        }
        .st-unpaid { background: rgba(245, 158, 11, 0.16); color: #d97706; }
        .st-overdue { background: rgba(220, 38, 38, 0.16); color: #dc2626; }
        .st-paid { background: rgba(22, 163, 74, 0.16); color: #16a34a; }
        .bill-meta { font-size: 0.78rem; color: var(--secondary-text-color); }
        .bill-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
        .bill-amount { font-weight: 700; font-size: 1rem; min-width: 90px; text-align: right; }
        .empty { text-align: center; padding: 22px; color: var(--secondary-text-color); font-size: 0.9rem; }
        .modal-backdrop {
          position: fixed; inset: 0; background: rgba(0, 0, 0, 0.55);
          display: flex; align-items: center; justify-content: center; z-index: 9999; padding: 16px;
        }
        .modal {
          background: var(--ha-card-background, var(--card-background-color, #fff));
          color: var(--primary-text-color);
          border-radius: 14px; max-width: 520px; width: 100%; max-height: 90vh; overflow-y: auto;
          padding: 18px; box-shadow: 0 20px 45px rgba(0,0,0,0.35);
        }
        .modal h3 { margin: 0 0 12px 0; font-size: 1.1rem; }
        .field-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 6px 0; border-bottom: 1px solid var(--divider-color, rgba(127,127,127,0.15)); }
        .field-label { font-size: 0.8rem; color: var(--secondary-text-color); }
        .field-val { font-size: 0.86rem; font-weight: 600; word-break: break-all; }
        .qr-box { display: flex; flex-direction: column; align-items: center; padding: 12px; margin: 10px 0; background: #fff; border-radius: 10px; }
        .form-grid { display: grid; gap: 10px; margin-top: 10px; }
        .form-grid label { display: flex; flex-direction: column; gap: 4px; font-size: 0.8rem; color: var(--secondary-text-color); }
        .toast {
          margin-bottom: 10px; padding: 8px 12px; border-radius: 8px;
          background: rgba(3, 169, 244, 0.15); font-size: 0.82rem; font-weight: 600;
        }
      </style>
      <ha-card>
        <div class="header">
          <div class="title-wrap">
            <h2 class="title">${escapeHtml(this._config.title)}</h2>
          </div>
          <div class="actions">
            <button id="btn-refresh">Refresh All</button>
            <button id="btn-add" class="primary">+ Add Bill</button>
          </div>
        </div>
        ${this._toast ? `<div class="toast">${escapeHtml(this._toast)}</div>` : ""}
        <div class="kpis">
          <div class="kpi">
            <div class="kpi-label">Total Due (RON)</div>
            <div class="kpi-val">${escapeHtml(formatMoney(summary.total_unpaid_ron ?? 0, "RON"))}</div>
          </div>
          <div class="kpi">
            <div class="kpi-label">Unpaid Bills</div>
            <div class="kpi-val">${escapeHtml(summary.unpaid_count ?? 0)}</div>
          </div>
          <div class="kpi">
            <div class="kpi-label">Overdue</div>
            <div class="kpi-val ${(summary.overdue_count || 0) > 0 ? "overdue" : ""}">${escapeHtml(summary.overdue_count ?? 0)}</div>
          </div>
          <div class="kpi">
            <div class="kpi-label">Next Due Date</div>
            <div class="kpi-val">${escapeHtml(summary.next_due_date || "-")}</div>
          </div>
        </div>
        <div class="toolbar">
          <div class="chips">
            ${["all", "unpaid", "overdue", "paid"]
              .map(
                (f) =>
                  `<button class="chip ${this._filter === f ? "active" : ""}" data-filter="${f}">${escapeHtml(
                    f.toUpperCase()
                  )}</button>`
              )
              .join("")}
          </div>
          <select id="group-select">
            <option value="provider" ${this._groupBy === "provider" ? "selected" : ""}>Group: Provider</option>
            <option value="due_date" ${this._groupBy === "due_date" ? "selected" : ""}>Group: Due Month</option>
            <option value="status" ${this._groupBy === "status" ? "selected" : ""}>Group: Status</option>
          </select>
        </div>
        ${
          groups.length === 0
            ? `<div class="empty">No matching bills in the local ledger.</div>`
            : groups
                .map(
                  (grp) => `
                  <div class="group">
                    <div class="group-hdr">${escapeHtml(grp.label)} (${grp.items.length})</div>
                    ${grp.items.map((bill) => this._renderBillRow(bill)).join("")}
                  </div>`
                )
                .join("")
        }
      </ha-card>
      ${modalHtml}
    `;

    this._bindEvents();
  }

  _renderBillRow(bill) {
    const color = PROVIDER_COLORS[bill.provider] || "#64748b";
    const status = bill.effective_status || bill.status || "unknown";
    const statusCls = status === "overdue" ? "st-overdue" : status === "paid" ? "st-paid" : "st-unpaid";
    const displayAmt = status === "paid" ? bill.amount : bill.effective_remaining ?? bill.amount;
    const pdf = safeUrl(bill.pdf_url);

    return `
      <div class="bill-row">
        <div class="bill-main">
          <div class="bill-top">
            <span class="badge" style="background:${escapeHtml(color)}">${escapeHtml(bill.provider_name || bill.provider)}</span>
            <strong>${escapeHtml(bill.title || bill.invoice_id || bill.bill_key)}</strong>
            <span class="status-pill ${statusCls}">${escapeHtml(status)}</span>
          </div>
          <div class="bill-meta">
            Account: ${escapeHtml(bill.account_label || bill.account_id)}
            ${bill.due_date ? ` • Due: ${escapeHtml(bill.due_date)}` : ""}
            ${bill.invoice_id ? ` • #${escapeHtml(bill.invoice_id)}` : ""}
          </div>
        </div>
        <div class="bill-right">
          <div class="bill-amount">${escapeHtml(formatMoney(displayAmt, bill.currency))}</div>
          ${pdf ? `<a href="${escapeHtml(pdf)}" target="_blank" rel="noopener noreferrer"><button class="sm">PDF</button></a>` : ""}
          ${
            status !== "paid"
              ? `<button class="sm primary" data-pay="${escapeHtml(bill.bill_key)}">Pay</button>
                 <button class="sm success" data-mark-paid="${escapeHtml(bill.bill_key)}">Mark Paid</button>`
              : `<button class="sm" data-mark-unpaid="${escapeHtml(bill.bill_key)}">Reopen</button>`
          }
        </div>
      </div>
    `;
  }

  _renderModal() {
    if (!this._modal) return "";
    if (this._modal.type === "add") {
      const opts = Object.entries(PROVIDER_NAMES)
        .map(([k, v]) => `<option value="${escapeHtml(k)}">${escapeHtml(v)}</option>`)
        .join("");
      return `
        <div class="modal-backdrop" id="modal-backdrop">
          <div class="modal">
            <h3>Add Manual Bill</h3>
            <form id="add-bill-form" class="form-grid">
              <label>Provider <select name="provider">${opts}</select></label>
              <label>Title <input name="title" required placeholder="e.g. Allianz RCA Golf" /></label>
              <label>Invoice / Policy # <input name="invoice_id" placeholder="Optional" /></label>
              <label>Amount <input name="amount" type="number" step="0.01" min="0.01" required /></label>
              <label>Currency <select name="currency"><option value="RON">RON</option><option value="EUR">EUR</option></select></label>
              <label>Due Date <input name="due_date" type="date" /></label>
              <label>IBAN (optional) <input name="iban" placeholder="RO49AAAA1B31007593840000" /></label>
              <label>Payment URL (optional) <input name="payment_url" placeholder="https://..." /></label>
              <div class="actions" style="justify-content:flex-end;margin-top:8px;">
                <button type="button" id="btn-close-modal">Cancel</button>
                <button type="submit" class="primary">Save Bill</button>
              </div>
            </form>
          </div>
        </div>
      `;
    }

    if (this._modal.type === "pay") {
      const bill = (this._payload?.bills || []).find((b) => b.bill_key === this._modal.billKey);
      if (!bill) return "";
      const pay = bill.payment || {};
      const portalUrl = safeUrl(pay.payment_url);
      const pagoUrl = safeUrl(pay.pago_url);
      const hasValidSvg = typeof pay.qr_svg === "string" && pay.qr_svg.trim().startsWith("<svg");

      return `
        <div class="modal-backdrop" id="modal-backdrop">
          <div class="modal">
            <h3>Pay Bill — ${escapeHtml(bill.provider_name)}</h3>
            <div class="field-row">
              <span class="field-label">Bill</span>
              <span class="field-val">${escapeHtml(bill.title)}</span>
            </div>
            <div class="field-row">
              <span class="field-label">Amount</span>
              <span class="field-val">${escapeHtml(formatMoney(bill.effective_remaining ?? bill.amount, bill.currency))}</span>
            </div>
            <div class="field-row">
              <span class="field-label">Beneficiary</span>
              <span class="field-val">${escapeHtml(pay.beneficiary || "-")}</span>
            </div>
            <div class="field-row">
              <span class="field-label">IBAN</span>
              <span class="field-val">${escapeHtml(pay.iban || "Not configured")}</span>
              ${pay.iban ? `<button class="sm" id="copy-iban">Copy</button>` : ""}
            </div>
            <div class="field-row">
              <span class="field-label">Reference</span>
              <span class="field-val">${escapeHtml(pay.payment_reference || "-")}</span>
              ${pay.payment_reference ? `<button class="sm" id="copy-ref">Copy</button>` : ""}
            </div>
            ${
              hasValidSvg
                ? `<div class="qr-box">
                     <div id="qr-svg-slot"></div>
                     <div style="color:#334155;font-size:0.75rem;margin-top:6px;">
                       ${pay.qr_format === "epc_eur" ? "EPC SEPA QR (EUR)" : "Bank Transfer QR (RON)"}
                     </div>
                   </div>`
                : `<div class="bill-meta" style="margin:10px 0;">Add an IBAN below to generate a scannable bank-transfer QR code.</div>`
            }
            <div class="actions" style="margin-top:12px;">
              ${portalUrl ? `<a href="${escapeHtml(portalUrl)}" target="_blank" rel="noopener noreferrer"><button class="primary">Open Provider Portal</button></a>` : ""}
              ${pagoUrl ? `<a href="${escapeHtml(pagoUrl)}" target="_blank" rel="noopener noreferrer"><button>Open Pago</button></a>` : ""}
              <button class="success" id="modal-mark-paid">Mark Paid</button>
              <button id="toggle-edit-profile">${this._modal.editProfile ? "Hide IBAN Editor" : "Edit IBAN / URL"}</button>
              <button id="btn-close-modal">Close</button>
            </div>
            ${
              this._modal.editProfile
                ? `<form id="edit-profile-form" class="form-grid" style="margin-top:14px;">
                     <label>Beneficiary <input name="beneficiary" value="${escapeHtml(pay.beneficiary || "")}" /></label>
                     <label>IBAN <input name="iban" value="${escapeHtml(pay.iban || "")}" placeholder="RO..." /></label>
                     <label>Payment Portal URL <input name="payment_url" value="${escapeHtml(pay.payment_url || "")}" /></label>
                     <button type="submit" class="primary">Save Payment Profile</button>
                   </form>`
                : ""
            }
          </div>
        </div>
      `;
    }
    return "";
  }

  _bindEvents() {
    const root = this.shadowRoot;
    root.getElementById("btn-refresh")?.addEventListener("click", () => {
      this._callService("refresh_all", {}).then(() => this._showToast("Refreshing providers..."));
    });
    root.getElementById("btn-add")?.addEventListener("click", () => {
      this._modal = { type: "add" };
      this._render();
    });
    root.getElementById("group-select")?.addEventListener("change", (ev) => {
      this._groupBy = ev.target.value;
      this._render();
    });

    root.querySelectorAll("[data-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._filter = btn.getAttribute("data-filter");
        this._render();
      });
    });

    root.querySelectorAll("[data-pay]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._modal = { type: "pay", billKey: btn.getAttribute("data-pay"), editProfile: false };
        this._render();
      });
    });

    root.querySelectorAll("[data-mark-paid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const billKey = btn.getAttribute("data-mark-paid");
        this._callService("mark_bill_paid", { bill_key: billKey, paid: true }).then(() =>
          this._showToast("Marked as paid")
        );
      });
    });

    root.querySelectorAll("[data-mark-unpaid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const billKey = btn.getAttribute("data-mark-unpaid");
        this._callService("mark_bill_paid", { bill_key: billKey, paid: false }).then(() =>
          this._showToast("Reopened bill")
        );
      });
    });

    root.getElementById("btn-close-modal")?.addEventListener("click", () => {
      this._modal = null;
      this._render();
    });
    root.getElementById("modal-backdrop")?.addEventListener("click", (ev) => {
      if (ev.target?.id === "modal-backdrop") {
        this._modal = null;
        this._render();
      }
    });

    if (this._modal?.type === "pay") {
      const bill = (this._payload?.bills || []).find((b) => b.bill_key === this._modal.billKey);
      const qrSlot = root.getElementById("qr-svg-slot");
      if (qrSlot && bill?.payment?.qr_svg && bill.payment.qr_svg.trim().startsWith("<svg")) {
        qrSlot.innerHTML = bill.payment.qr_svg;
      }
      root.getElementById("copy-iban")?.addEventListener("click", () => this._copyText(bill?.payment?.iban));
      root.getElementById("copy-ref")?.addEventListener("click", () => this._copyText(bill?.payment?.payment_reference));
      root.getElementById("modal-mark-paid")?.addEventListener("click", () => {
        this._callService("mark_bill_paid", { bill_key: bill.bill_key, paid: true }).then(() => {
          this._modal = null;
          this._showToast("Bill marked as paid");
        });
      });
      root.getElementById("toggle-edit-profile")?.addEventListener("click", () => {
        this._modal.editProfile = !this._modal.editProfile;
        this._render();
      });
      root.getElementById("edit-profile-form")?.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const fd = new FormData(ev.target);
        this._callService("update_payment_profile", {
          provider: bill.provider,
          beneficiary: String(fd.get("beneficiary") || ""),
          iban: String(fd.get("iban") || ""),
          payment_url: String(fd.get("payment_url") || ""),
        })
          .then(() => {
            this._modal.editProfile = false;
            this._showToast("Payment profile saved");
          })
          .catch((err) => this._showToast(err?.message || "Invalid payment profile"));
      });
    }

    if (this._modal?.type === "add") {
      root.getElementById("add-bill-form")?.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const fd = new FormData(ev.target);
        const payload = {
          provider: String(fd.get("provider") || "manual"),
          title: String(fd.get("title") || ""),
          amount: Number(fd.get("amount")),
          currency: String(fd.get("currency") || "RON"),
        };
        if (fd.get("invoice_id")) payload.invoice_id = String(fd.get("invoice_id"));
        if (fd.get("due_date")) payload.due_date = String(fd.get("due_date"));
        if (fd.get("iban")) payload.iban = String(fd.get("iban"));
        if (fd.get("payment_url")) payload.payment_url = String(fd.get("payment_url"));

        this._callService("add_manual_bill", payload)
          .then(() => {
            this._modal = null;
            this._showToast("Manual bill added");
          })
          .catch((err) => this._showToast(err?.message || "Failed to add bill"));
      });
    }
  }
}

class RoBillsCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
  }

  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
  }

  _emitChange(updates) {
    const newConfig = { ...this._config, ...updates };
    this._config = newConfig;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: newConfig }, bubbles: true, composed: true }));
  }

  _render() {
    if (!this.shadowRoot) return;
    const cfg = this._config || {};
    this.shadowRoot.innerHTML = `
      <style>
        .editor { display: grid; gap: 12px; padding: 8px 0; font-family: sans-serif; }
        label { display: flex; flex-direction: column; gap: 4px; font-size: 0.85rem; }
        input, select { padding: 8px; border-radius: 6px; border: 1px solid #cbd5e1; font-size: 0.9rem; }
        .row { display: flex; align-items: center; gap: 8px; flex-direction: row; }
      </style>
      <div class="editor">
        <label>
          Card Title
          <input id="ed-title" value="${escapeHtml(cfg.title || "RO Bills")}" />
        </label>
        <label>
          Hub Sensor Entity (optional)
          <input id="ed-entity" value="${escapeHtml(cfg.entity || "")}" placeholder="sensor.ro_bills_hub_total_unpaid" />
        </label>
        <label>
          Default Filter
          <select id="ed-filter">
            <option value="unpaid" ${cfg.default_filter === "unpaid" ? "selected" : ""}>Unpaid & Overdue</option>
            <option value="all" ${cfg.default_filter === "all" ? "selected" : ""}>All Bills</option>
            <option value="overdue" ${cfg.default_filter === "overdue" ? "selected" : ""}>Overdue Only</option>
            <option value="paid" ${cfg.default_filter === "paid" ? "selected" : ""}>Paid Only</option>
          </select>
        </label>
        <label>
          Group Bills By
          <select id="ed-group">
            <option value="provider" ${cfg.group_by === "provider" ? "selected" : ""}>Provider</option>
            <option value="due_date" ${cfg.group_by === "due_date" ? "selected" : ""}>Due Month</option>
            <option value="status" ${cfg.group_by === "status" ? "selected" : ""}>Status</option>
          </select>
        </label>
        <label class="row">
          <input id="ed-show-paid" type="checkbox" ${cfg.show_paid !== false ? "checked" : ""} />
          Show paid bills when filtering "All" or "Paid"
        </label>
      </div>
    `;

    const root = this.shadowRoot;
    root.getElementById("ed-title")?.addEventListener("input", (e) => this._emitChange({ title: e.target.value }));
    root.getElementById("ed-entity")?.addEventListener("input", (e) => this._emitChange({ entity: e.target.value }));
    root.getElementById("ed-filter")?.addEventListener("change", (e) => this._emitChange({ default_filter: e.target.value }));
    root.getElementById("ed-group")?.addEventListener("change", (e) => this._emitChange({ group_by: e.target.value }));
    root.getElementById("ed-show-paid")?.addEventListener("change", (e) => this._emitChange({ show_paid: e.target.checked }));
  }
}

if (!customElements.get("ro-bills-card")) {
  customElements.define("ro-bills-card", RoBillsCard);
}
if (!customElements.get("ro-bills-card-editor")) {
  customElements.define("ro-bills-card-editor", RoBillsCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "ro-bills-card")) {
  window.customCards.push({
    type: "ro-bills-card",
    name: "RO Bills Dashboard Card",
    description: "Unified Romanian utility & insurance bills ledger with QR bank transfer and portal pay actions.",
    preview: true,
    documentationURL: "https://github.com/halermanu/ro_bills_ha",
  });
}

console.info(`%c RO-BILLS-CARD %c v${RO_BILLS_CARD_VERSION} `, "background:#0284c7;color:#fff;font-weight:700", "background:#0f172a;color:#fff");
