/* LaserAI Private Admin Portal Client Controller */
(() => {
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg) {
    const el = document.getElementById("admin-toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    setTimeout(() => el.classList.add("hidden"), 3000);
  }

  async function adminFetch(url, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (csrfToken) headers["X-CSRF-Token"] = csrfToken;
    const resp = await fetch(url, { credentials: "same-origin", ...options, headers });
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  // --- Login Page ---
  const loginForm = document.getElementById("admin-login-form");
  if (loginForm) {
    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = document.getElementById("login-error");
      errBox.classList.add("hidden");
      const res = await adminFetch("/admin-api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: document.getElementById("email").value,
          password: document.getElementById("password").value,
          totp_code: document.getElementById("totp_code").value || null,
        }),
      });
      if (res.ok) {
        window.location.href = "/";
      } else {
        errBox.textContent = res.data.detail || "Sign-in failed.";
        errBox.classList.remove("hidden");
      }
    });
    return;
  }

  // --- Dashboard Page ---
  function renderTable(headers, rows) {
    if (!rows.length) return "<p class='muted'>No records found.</p>";
    return `<table class="data-table"><thead><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows
      .map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`)
      .join("")}</tbody></table>`;
  }

  async function loadOverview() {
    const days = document.getElementById("overview-days").value || 30;
    const res = await adminFetch(`/admin-api/v1/overview?days=${days}`);
    if (!res.ok) return;
    const d = res.data;
    document.getElementById("overview-kpis").innerHTML = `
      <div class="kpi-card"><span>Total Guest Sessions</span><strong>${d.sessions.total_guest_sessions}</strong></div>
      <div class="kpi-card"><span>Active (24h)</span><strong>${d.sessions.active_guest_sessions_24h}</strong></div>
      <div class="kpi-card"><span>Conversations / Msgs</span><strong>${d.sessions.total_conversations} / ${d.sessions.total_messages}</strong></div>
      <div class="kpi-card"><span>Free-to-Paid Conv.</span><strong>${d.sessions.free_to_paid_conversion_pct}%</strong></div>
      <div class="kpi-card"><span>Credits Sold / Outst.</span><strong>${d.credits.sold.toLocaleString()} / ${d.credits.outstanding.toLocaleString()}</strong></div>
      <div class="kpi-card"><span>AI Requests / Errors</span><strong>${d.ai_provider.total_requests} / ${d.ai_provider.error_requests}</strong></div>
      <div class="kpi-card"><span>Est. AI Cost (USD)</span><strong>$${Number(d.ai_provider.estimated_provider_cost_usd).toFixed(4)}</strong></div>
    `;
    document.getElementById("overview-revenue").innerHTML = renderTable(
      ["Currency", "Gross Verified", "Refunded", "Captured", "Pending", "Failed"],
      (d.payments.by_currency || []).map((r) => [
        esc(r.currency),
        esc(r.gross_formatted),
        esc(r.refunded_formatted),
        r.captured_count,
        r.pending_count,
        r.failed_count,
      ])
    );
    document.getElementById("overview-daily").innerHTML = renderTable(
      ["Day (UTC)", "AI Requests", "Credits Consumed", "Est. Provider Cost (USD)"],
      (d.daily_series || []).map((r) => [esc(r.day), r.requests, r.credits_consumed, `$${Number(r.est_cost_usd).toFixed(4)}`])
    );
  }

  async function loadGuests() {
    const q = document.getElementById("guest-search").value || "";
    const res = await adminFetch(`/admin-api/v1/guests?search=${encodeURIComponent(q)}`);
    if (!res.ok) return;
    const rows = (res.data.guests || []).map((g) => [
      `<code>${esc(g.id)}</code>`,
      esc(g.selected_country || g.detected_country),
      `${g.free_responses_used}`,
      `${g.credit_balance ?? 0}`,
      `${g.conversation_count}`,
      g.is_blocked ? "Blocked" : g.is_revoked ? "Revoked" : "Active",
      `<button class="btn-xs" data-act="block" data-id="${esc(g.id)}" data-blocked="${g.is_blocked ? "0" : "1"}">${g.is_blocked ? "Unblock" : "Block"}</button>
       <button class="btn-xs" data-act="revoke" data-id="${esc(g.id)}">Revoke</button>`,
    ]);
    const container = document.getElementById("guests-table");
    container.innerHTML = renderTable(["Session ID", "Country", "Free Used", "Credits", "Chats", "Status", "Actions"], rows);
    container.querySelectorAll("button[data-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        if (btn.dataset.act === "block") {
          const reason = window.prompt("Audit reason for block/unblock:", "Abuse policy review");
          if (!reason) return;
          await adminFetch(`/admin-api/v1/guests/${id}/block`, {
            method: "POST",
            body: JSON.stringify({ blocked: btn.dataset.blocked === "1", reason }),
          });
        } else {
          await adminFetch(`/admin-api/v1/guests/${id}/revoke`, { method: "POST" });
        }
        showToast("Guest session updated.");
        loadGuests();
      });
    });
  }

  async function loadPayments() {
    const res = await adminFetch("/admin-api/v1/payments");
    if (!res.ok) return;
    document.getElementById("payments-table").innerHTML = renderTable(
      ["Date", "Gateway", "Order ID", "Payment ID", "Amount", "Credits", "Status"],
      (res.data.transactions || []).map((t) => [
        esc(t.created_at.slice(0, 19)),
        esc(t.gateway),
        `<code>${esc(t.provider_order_id)}</code>`,
        `<code>${esc(t.provider_payment_id || "-")}</code>`,
        esc(t.formatted_amount),
        t.credits_allocated,
        esc(t.status),
      ])
    );
    document.getElementById("webhooks-table").innerHTML = renderTable(
      ["Date", "Gateway", "Event Type", "Sig Valid", "Status", "Summary"],
      (res.data.webhooks || []).map((w) => [
        esc(w.created_at.slice(0, 19)),
        esc(w.gateway),
        esc(w.event_type),
        w.signature_valid ? "Yes" : "No",
        esc(w.processing_status),
        esc(w.safe_summary || ""),
      ])
    );
  }

  async function loadCredits() {
    const res = await adminFetch("/admin-api/v1/credits/ledger");
    if (!res.ok) return;
    document.getElementById("ledger-table").innerHTML = renderTable(
      ["Date", "Guest Session", "Type", "Delta", "Balance After", "Reason"],
      (res.data.entries || []).map((e) => [
        esc(e.created_at.slice(0, 19)),
        `<code>${esc(e.guest_session_id)}</code>`,
        esc(e.entry_type),
        e.delta > 0 ? `+${e.delta}` : `${e.delta}`,
        e.balance_after,
        esc(e.reason || ""),
      ])
    );
  }

  async function loadModels() {
    const res = await adminFetch("/admin-api/v1/models");
    if (!res.ok) return;
    const env = res.data.env_configuration_status || {};
    document.getElementById("env-status-grid").innerHTML = Object.entries(env)
      .map(([k, v]) => `<div class="kpi-card"><span>${esc(k)}</span><strong>${esc(String(v))}</strong></div>`)
      .join("");
    document.getElementById("models-table").innerHTML = renderTable(
      ["ID", "Display Name", "Enabled", "Streaming", "Disclosure Policy"],
      (res.data.models || []).map((m) => [
        esc(m.id),
        esc(m.display_name),
        m.is_enabled ? "Yes" : "No",
        m.supports_streaming ? "Yes" : "No",
        esc(m.disclosure_policy),
      ])
    );
  }

  async function loadPlans() {
    const res = await adminFetch("/admin-api/v1/plans");
    if (!res.ok) return;
    document.getElementById("plans-table").innerHTML = renderTable(
      ["ID", "Code", "Name", "Credits", "Active"],
      (res.data.plans || []).map((p) => [esc(p.id), esc(p.code), esc(p.name), p.credits, p.is_active ? "Yes" : "No"])
    );
    document.getElementById("country-pricing-table").innerHTML = renderTable(
      ["Country", "Currency", "Minor Amount", "Gateway", "Enabled", "Example"],
      (res.data.country_pricing || []).map((cp) => [
        esc(cp.country_code),
        esc(cp.currency),
        cp.amount_minor,
        esc(cp.gateway),
        cp.is_enabled ? "Yes" : "No",
        cp.is_example ? "Yes" : "No",
      ])
    );
  }

  async function loadSettings() {
    const res = await adminFetch("/admin-api/v1/settings");
    if (!res.ok) return;
    const s = res.data.settings || {};
    document.getElementById("set-site-name").value = s.site_name || "LaserAI";
    document.getElementById("set-free-limit").value = s.free_successful_responses || "5";
    document.getElementById("set-credit-cost").value = s.credits_per_successful_response || "10";
    document.getElementById("set-guest-ttl").value = s.guest_session_ttl_days || "30";
    document.getElementById("set-retention").value = s.data_retention_days || "90";
    document.getElementById("set-maintenance").value = s.maintenance_mode || "false";
    document.getElementById("set-razorpay").value = s.razorpay_enabled || "true";
    document.getElementById("set-stripe").value = s.stripe_enabled || "false";
  }

  async function loadAudit() {
    const res = await adminFetch("/admin-api/v1/audit");
    if (!res.ok) return;
    document.getElementById("health-summary").innerHTML = `<strong>Database Health:</strong> ${
      res.data.database_healthy ? "Connected & Healthy" : "Degraded"
    }`;
    document.getElementById("audit-table").innerHTML = renderTable(
      ["Timestamp (UTC)", "Actor", "Action", "Target", "Reason"],
      (res.data.audit_logs || []).map((a) => [
        esc(a.created_at.slice(0, 19)),
        esc(a.actor_email || a.actor_type),
        esc(a.action),
        esc(`${a.target_type || ""}:${a.target_id || ""}`),
        esc(a.reason || ""),
      ])
    );
  }

  const loaders = {
    overview: loadOverview,
    guests: loadGuests,
    payments: loadPayments,
    credits: loadCredits,
    models: loadModels,
    plans: loadPlans,
    settings: loadSettings,
    audit: loadAudit,
  };

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
      document.getElementById(`tab-${tab}`)?.classList.remove("hidden");
      loaders[tab]?.();
    });
  });

  document.getElementById("overview-days")?.addEventListener("change", loadOverview);
  document.getElementById("guest-search-btn")?.addEventListener("click", loadGuests);

  document.getElementById("credit-adjust-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await adminFetch("/admin-api/v1/credits/adjust", {
      method: "POST",
      body: JSON.stringify({
        guest_session_id: document.getElementById("adj-guest-id").value.trim(),
        delta: Number(document.getElementById("adj-delta").value),
        reason: document.getElementById("adj-reason").value.trim(),
      }),
    });
    if (res.ok) {
      showToast(`Credits updated. New balance: ${res.data.new_balance}`);
      e.target.reset();
      loadCredits();
    } else {
      showToast(res.data.detail || "Credit adjustment failed.");
    }
  });

  document.getElementById("platform-settings-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await adminFetch("/admin-api/v1/settings", {
      method: "PATCH",
      body: JSON.stringify({
        site_name: document.getElementById("set-site-name").value.trim(),
        free_successful_responses: Number(document.getElementById("set-free-limit").value),
        credits_per_successful_response: Number(document.getElementById("set-credit-cost").value),
        guest_session_ttl_days: Number(document.getElementById("set-guest-ttl").value),
        data_retention_days: Number(document.getElementById("set-retention").value),
        maintenance_mode: document.getElementById("set-maintenance").value === "true",
        razorpay_enabled: document.getElementById("set-razorpay").value === "true",
        stripe_enabled: document.getElementById("set-stripe").value === "true",
        reason: document.getElementById("set-reason").value.trim(),
      }),
    });
    if (res.ok) {
      showToast("Platform settings saved and audited.");
      document.getElementById("set-reason").value = "";
    } else {
      showToast(res.data.detail || "Failed to save settings.");
    }
  });

  document.getElementById("logout-btn")?.addEventListener("click", async () => {
    await adminFetch("/admin-api/v1/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });

  loadOverview();
})();
