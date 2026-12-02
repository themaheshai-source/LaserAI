/* LaserAI Public User App — Apple Glass UI, Smooth Processing Animation & Browser Local Storage */
(() => {
  const state = {
    me: null,
    conversations: [],
    activeConversationId: null,
    messages: [],
    isSending: false,
    countryCode: "IN",
  };

  const els = {
    sidebar: document.getElementById("sidebar"),
    backdrop: document.getElementById("sidebar-backdrop"),
    menuBtn: document.getElementById("menu-btn"),
    closeSidebarBtn: document.getElementById("close-sidebar-btn"),
    newChatBtn: document.getElementById("new-chat-btn"),
    convList: document.getElementById("conversation-list"),
    activeTitle: document.getElementById("active-chat-title"),
    emptyState: document.getElementById("empty-state"),
    messagesContainer: document.getElementById("messages-container"),
    chatFeed: document.getElementById("chat-feed"),
    chatForm: document.getElementById("chat-form"),
    messageInput: document.getElementById("message-input"),
    sendBtn: document.getElementById("send-btn"),
    sendArrow: document.querySelector("#send-btn .send-arrow"),
    sendSpinner: document.querySelector("#send-btn .send-spinner"),
    modelSelect: document.getElementById("model-select"),
    chatError: document.getElementById("chat-error"),
    maintenanceBanner: document.getElementById("maintenance-banner"),
    openWalletBtn: document.getElementById("open-wallet-btn"),
    topbarUpgradeBtn: document.getElementById("topbar-upgrade-btn"),
    themeToggleBtn: document.getElementById("theme-toggle-btn"),
    upgradeModal: document.getElementById("upgrade-modal"),
    upgradeSubtitle: document.getElementById("upgrade-subtitle"),
    countrySelect: document.getElementById("country-select"),
    plansContainer: document.getElementById("plans-container"),
    paymentStatus: document.getElementById("payment-status"),
    walletModal: document.getElementById("wallet-modal"),
    walletStats: document.getElementById("wallet-stats"),
    walletTransactions: document.getElementById("wallet-transactions"),
    walletLedger: document.getElementById("wallet-ledger"),
  };

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatInlineMarkdown(escapedText) {
    let s = escapedText;
    // Inline code
    s = s.replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>');
    // Safe http/https links
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    // Bold + Italic
    s = s.replace(/\*\*\*([^*]+)\*\*\*/g, "<strong><em>$1</em></strong>");
    // Bold
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    // Italic
    s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    return s;
  }

  function renderMarkdownBlocks(rawSegment) {
    const lines = rawSegment.replace(/\r\n/g, "\n").split("\n");
    let out = "";
    let inUl = false;
    let inOl = false;
    let inTable = false;
    let tableRows = [];

    const closeLists = () => {
      if (inUl) { out += "</ul>"; inUl = false; }
      if (inOl) { out += "</ol>"; inOl = false; }
    };
    const flushTable = () => {
      if (!inTable || !tableRows.length) return;
      const cleanCells = (row) => row.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => formatInlineMarkdown(escapeHtml(c.trim())));
      const header = cleanCells(tableRows[0]);
      const bodyRows = tableRows.slice(1).filter((r) => !/^\|?[\s:-]+(\|[\s:-]+)+\|?$/.test(r.trim()));
      out += '<div class="md-table-wrap"><table class="md-table"><thead><tr>' +
        header.map((h) => `<th>${h}</th>`).join("") +
        "</tr></thead><tbody>" +
        bodyRows.map((r) => "<tr>" + cleanCells(r).map((c) => `<td>${c}</td>`).join("") + "</tr>").join("") +
        "</tbody></table></div>";
      inTable = false;
      tableRows = [];
    };

    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) {
        closeLists();
        flushTable();
        continue;
      }

      // Markdown table row
      if (line.includes("|") && (/^\|.*\|$/.test(line) || line.split("|").length >= 3)) {
        closeLists();
        inTable = true;
        tableRows.push(line);
        continue;
      } else {
        flushTable();
      }

      // Horizontal rule
      if (/^([-*_]){3,}$/.test(line)) {
        closeLists();
        out += '<hr class="md-hr"/>';
        continue;
      }

      // Headings (# to ####)
      const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
      if (hMatch) {
        closeLists();
        const level = Math.min(4, Math.max(2, hMatch[1].length + 1));
        out += `<h${level} class="md-h${level}">${formatInlineMarkdown(escapeHtml(hMatch[2]))}</h${level}>`;
        continue;
      }

      // Blockquote
      const bqMatch = line.match(/^>\s?(.*)$/);
      if (bqMatch) {
        closeLists();
        out += `<blockquote class="md-quote">${formatInlineMarkdown(escapeHtml(bqMatch[1]))}</blockquote>`;
        continue;
      }

      // Unordered list (- or *)
      const ulMatch = line.match(/^[-*•]\s+(.+)$/);
      if (ulMatch) {
        if (inOl) { out += "</ol>"; inOl = false; }
        if (!inUl) { out += '<ul class="md-list">'; inUl = true; }
        out += `<li>${formatInlineMarkdown(escapeHtml(ulMatch[1]))}</li>`;
        continue;
      }

      // Ordered list (1. )
      const olMatch = line.match(/^\d+\.\s+(.+)$/);
      if (olMatch) {
        if (inUl) { out += "</ul>"; inUl = false; }
        if (!inOl) { out += '<ol class="md-list">'; inOl = true; }
        out += `<li>${formatInlineMarkdown(escapeHtml(olMatch[1]))}</li>`;
        continue;
      }

      closeLists();
      out += `<p class="md-p">${formatInlineMarkdown(escapeHtml(line))}</p>`;
    }
    closeLists();
    flushTable();
    return out;
  }

  function renderSafeMarkdown(rawText) {
    const text = String(rawText || "");
    const parts = text.split(/```([a-zA-Z0-9_+-]*)\r?\n([\s\S]*?)```/g);
    let html = "";
    for (let i = 0; i < parts.length; i++) {
      if (i % 3 === 0) {
        if (parts[i].trim()) html += renderMarkdownBlocks(parts[i]);
      } else if (i % 3 === 1) {
        const lang = escapeHtml(parts[i] || "code");
        const code = escapeHtml(parts[i + 1] || "");
        html += `
          <div class="code-block-wrap">
            <div class="code-block-header">
              <span>${lang}</span>
              <button type="button" class="code-copy-btn">Copy code</button>
            </div>
            <pre><code>${code}</code></pre>
          </div>`;
        i++;
      }
    }
    return html || `<p class="md-p">${escapeHtml(text)}</p>`;
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  function showError(msg) {
    if (!msg) {
      els.chatError.classList.add("hidden");
      els.chatError.textContent = "";
      return;
    }
    els.chatError.textContent = msg;
    els.chatError.classList.remove("hidden");
  }

  function updateMaintenanceUI() {
    if (!state.me) return;
    els.maintenanceBanner?.classList.toggle("hidden", !state.me.maintenance_mode);
  }

  function setSendingUI(sending) {
    state.isSending = sending;
    els.sendBtn.disabled = sending;
    els.sendArrow?.classList.toggle("hidden", sending);
    els.sendSpinner?.classList.toggle("hidden", !sending);
  }

  function appendThinkingIndicator() {
    removeThinkingIndicator();
    const row = document.createElement("div");
    row.id = "ergo-thinking-indicator";
    row.className = "thinking-row";
    row.innerHTML = `
      <div class="thinking-card">
        <div class="thinking-top">
          <div class="thinking-orb" aria-hidden="true"></div>
          <div class="thinking-label">
            <span>Ergo is thinking</span>
            <span class="thinking-dots"><span></span><span></span><span></span></span>
          </div>
        </div>
        <div class="shimmer-lines">
          <div class="shimmer-bar w-90"></div>
          <div class="shimmer-bar w-65"></div>
        </div>
      </div>
    `;
    els.messagesContainer.appendChild(row);
    els.chatFeed.scrollTop = els.chatFeed.scrollHeight;
  }

  function removeThinkingIndicator() {
    document.getElementById("ergo-thinking-indicator")?.remove();
  }

  function renderConversations() {
    els.convList.innerHTML = "";
    for (const c of state.conversations) {
      const item = document.createElement("div");
      item.className = "conv-item" + (c.id === state.activeConversationId ? " active" : "");
      const titleSpan = document.createElement("span");
      titleSpan.className = "conv-title";
      titleSpan.textContent = c.title;
      titleSpan.addEventListener("click", () => loadConversation(c.id));

      const actions = document.createElement("div");
      actions.className = "conv-actions";
      const renameBtn = document.createElement("button");
      renameBtn.type = "button";
      renameBtn.title = "Rename";
      renameBtn.textContent = "✎";
      renameBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        renameConversationPrompt(c);
      });
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.title = "Delete";
      delBtn.textContent = "×";
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteConversationAction(c.id);
      });

      actions.append(renameBtn, delBtn);
      item.append(titleSpan, actions);
      els.convList.appendChild(item);
    }
  }

  function renderMessages() {
    const hasMessages = state.messages.length > 0;
    els.emptyState.classList.toggle("hidden", hasMessages);
    els.messagesContainer.innerHTML = "";

    state.messages.forEach((m, idx) => {
      const row = document.createElement("div");
      row.className = `msg-row ${m.role}`;
      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.innerHTML =
        m.role === "assistant"
          ? renderSafeMarkdown(m.content)
          : escapeHtml(m.content).replace(/\n/g, "<br/>");
      row.appendChild(bubble);

      if (m.role === "assistant") {
        const meta = document.createElement("div");
        meta.className = "msg-meta";
        const label = document.createElement("span");
        label.textContent = "Ergo";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.textContent = "Copy";
        copyBtn.addEventListener("click", () => {
          navigator.clipboard?.writeText(m.content || "");
          copyBtn.textContent = "Copied";
          setTimeout(() => (copyBtn.textContent = "Copy"), 1200);
        });
        meta.append(label, copyBtn);

        if (idx === state.messages.length - 1 && !state.isSending) {
          const regenBtn = document.createElement("button");
          regenBtn.type = "button";
          regenBtn.textContent = "Regenerate";
          regenBtn.addEventListener("click", () => sendPrompt(lastUserMessageText(), true));
          meta.appendChild(regenBtn);
        }
        row.appendChild(meta);
      }
      els.messagesContainer.appendChild(row);
    });

    els.messagesContainer.querySelectorAll(".code-copy-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const codeEl = btn.closest(".code-block-wrap")?.querySelector("code");
        if (codeEl) {
          navigator.clipboard?.writeText(codeEl.textContent || "");
          btn.textContent = "Copied";
          setTimeout(() => (btn.textContent = "Copy code"), 1200);
        }
      });
    });

    els.chatFeed.scrollTop = els.chatFeed.scrollHeight;
  }

  function lastUserMessageText() {
    for (let i = state.messages.length - 1; i >= 0; i--) {
      if (state.messages[i].role === "user") return state.messages[i].content;
    }
    return "";
  }

  async function refreshMeAndConversations() {
    const meRes = await apiFetch("/api/v1/guest/me");
    if (meRes.ok) {
      state.me = meRes.data;
      state.countryCode = meRes.data.country_code || "IN";
      if (els.countrySelect) els.countrySelect.value = state.countryCode;
      updateMaintenanceUI();
    }
    const convRes = await apiFetch("/api/v1/conversations");
    if (convRes.ok) {
      state.conversations = convRes.data.conversations || [];
      renderConversations();
    }
  }

  async function loadConversation(convId) {
    showError("");
    const res = await apiFetch(`/api/v1/conversations/${convId}`);
    if (!res.ok) {
      showError(res.data.detail || "Unable to load conversation.");
      return;
    }
    state.activeConversationId = res.data.conversation.id;
    state.messages = res.data.conversation.messages || [];
    els.activeTitle.textContent = res.data.conversation.title;
    renderConversations();
    renderMessages();
    closeMobileSidebar();
  }

  async function renameConversationPrompt(conv) {
    const next = window.prompt("Rename conversation:", conv.title);
    if (!next || !next.trim()) return;
    const res = await apiFetch(`/api/v1/conversations/${conv.id}`, {
      method: "PATCH",
      body: JSON.stringify({ title: next.trim() }),
    });
    if (res.ok) {
      await refreshMeAndConversations();
      if (state.activeConversationId === conv.id) els.activeTitle.textContent = next.trim();
    }
  }

  async function deleteConversationAction(convId) {
    if (!window.confirm("Delete this conversation?")) return;
    const res = await apiFetch(`/api/v1/conversations/${convId}`, { method: "DELETE" });
    if (res.ok) {
      if (state.activeConversationId === convId) {
        state.activeConversationId = null;
        state.messages = [];
        els.activeTitle.textContent = "Ergo";
        renderMessages();
      }
      await refreshMeAndConversations();
    }
  }

  async function sendPrompt(text, regenerate = false) {
    const clean = (text || "").trim();
    if (!clean || state.isSending) return;

    showError("");
    setSendingUI(true);

    if (!regenerate) {
      state.messages.push({ role: "user", content: clean });
      renderMessages();
    }
    appendThinkingIndicator();

    const idemKey = `ui_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
    const res = await apiFetch("/api/v1/chat", {
      method: "POST",
      body: JSON.stringify({
        conversation_id: state.activeConversationId,
        message: clean,
        model_id: els.modelSelect.value || "ergo",
        idempotency_key: idemKey,
        regenerate,
      }),
    });

    removeThinkingIndicator();
    setSendingUI(false);

    if (res.status === 402 && res.data.error === "upgrade_required") {
      if (!regenerate) state.messages.pop();
      renderMessages();
      openUpgradeModal(res.data.message);
      return;
    }

    if (!res.ok) {
      if (!regenerate) state.messages.pop();
      renderMessages();
      showError(res.data.detail || "Ergo could not generate a response right now. Please try again.");
      return;
    }

    state.activeConversationId = res.data.conversation_id;
    state.messages.push(res.data.assistant_message);
    if (state.me) {
      state.me.free_responses_used = res.data.free_responses_used;
      state.me.free_responses_remaining = res.data.free_responses_remaining;
      state.me.credit_balance = res.data.credit_balance;
    }
    renderMessages();
    await refreshMeAndConversations();
  }

  async function openUpgradeModal(customMessage) {
    els.upgradeSubtitle.textContent =
      customMessage || "Unlock a one-time credit pack to keep chatting with Ergo seamlessly.";
    els.paymentStatus.classList.add("hidden");
    els.upgradeModal.classList.remove("hidden");
    await loadPlans(state.countryCode);
  }

  async function loadPlans(countryCode) {
    els.plansContainer.innerHTML = "<p>Loading plans...</p>";
    const res = await apiFetch(`/api/v1/plans?country=${encodeURIComponent(countryCode)}`);
    if (!res.ok) {
      els.plansContainer.innerHTML = "<p>Unable to load plans right now.</p>";
      return;
    }
    const plans = res.data.plans || [];
    if (!plans.length) {
      els.plansContainer.innerHTML = "<p>No payment plans are currently enabled for this region.</p>";
      return;
    }
    els.plansContainer.innerHTML = "";
    for (const p of plans) {
      const card = document.createElement("div");
      card.className = "plan-card";
      card.innerHTML = `
        <div class="plan-top">
          <strong>${escapeHtml(p.name)}</strong>
          <span class="plan-price">${escapeHtml(p.formatted_price)}</span>
        </div>
        <div>${Number(p.credits).toLocaleString()} credits (~${Number(p.approx_responses).toLocaleString()} Ergo responses)</div>
        <div class="modal-footnote">${escapeHtml(p.description)} · One-time purchase via ${escapeHtml(p.gateway.toUpperCase())}</div>
      `;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-upgrade-full";
      btn.textContent = `Continue (${p.formatted_price})`;
      btn.addEventListener("click", () => startCheckout(p));
      card.appendChild(btn);
      els.plansContainer.appendChild(card);
    }
  }

  function setPaymentStatus(text) {
    els.paymentStatus.textContent = text;
    els.paymentStatus.classList.remove("hidden");
  }

  async function startCheckout(plan) {
    setPaymentStatus("Creating secure order...");
    if (plan.gateway === "razorpay") {
      const orderRes = await apiFetch("/api/v1/payments/razorpay/order", {
        method: "POST",
        body: JSON.stringify({ plan_code: plan.code, country_code: state.countryCode }),
      });
      if (!orderRes.ok) {
        setPaymentStatus(orderRes.data.detail || "Could not create Razorpay order.");
        return;
      }
      if (typeof window.Razorpay === "undefined") {
        setPaymentStatus("Razorpay checkout script is unavailable in this browser.");
        return;
      }
      const o = orderRes.data;
      const rzp = new window.Razorpay({
        key: o.razorpay_key_id,
        amount: o.amount_minor,
        currency: o.currency,
        name: "LaserAI",
        description: `${o.plan_name} (${Number(o.credits).toLocaleString()} credits)`,
        order_id: o.provider_order_id,
        handler: async (resp) => {
          setPaymentStatus("Verifying payment...");
          const ver = await apiFetch("/api/v1/payments/razorpay/verify", {
            method: "POST",
            body: JSON.stringify({
              razorpay_order_id: resp.razorpay_order_id,
              razorpay_payment_id: resp.razorpay_payment_id,
              razorpay_signature: resp.razorpay_signature,
            }),
          });
          if (ver.ok) {
            setPaymentStatus(`Payment verified! ${Number(ver.data.credit_balance).toLocaleString()} credits ready.`);
            await refreshMeAndConversations();
          } else {
            setPaymentStatus(ver.data.detail || "Payment verification failed.");
          }
        },
        modal: { ondismiss: () => setPaymentStatus("Checkout closed before completion.") },
      });
      rzp.open();
    } else if (plan.gateway === "stripe") {
      const res = await apiFetch("/api/v1/payments/stripe/checkout", {
        method: "POST",
        body: JSON.stringify({ plan_code: plan.code, country_code: state.countryCode }),
      });
      if (!res.ok || !res.data.checkout_url) {
        setPaymentStatus(res.data.detail || "Stripe checkout is unavailable.");
        return;
      }
      window.location.href = res.data.checkout_url;
    }
  }

  async function openWalletModal() {
    els.walletModal.classList.remove("hidden");
    const res = await apiFetch("/api/v1/wallet");
    if (!res.ok) return;
    const w = res.data;
    els.walletStats.innerHTML = `
      <div class="stat-tile"><span>Balance</span><strong>${Number(w.balance).toLocaleString()}</strong></div>
      <div class="stat-tile"><span>Purchased</span><strong>${Number(w.total_purchased).toLocaleString()}</strong></div>
      <div class="stat-tile"><span>Used</span><strong>${Number(w.total_consumed).toLocaleString()}</strong></div>
    `;
    const txs = w.transactions || [];
    els.walletTransactions.innerHTML = txs.length
      ? `<table class="mini-table"><thead><tr><th>Date</th><th>Amount</th><th>Credits</th><th>Status</th></tr></thead><tbody>${txs
          .map(
            (t) =>
              `<tr><td>${escapeHtml(t.created_at.slice(0, 10))}</td><td>${escapeHtml(t.formatted_amount)}</td><td>${t.credits_allocated}</td><td>${escapeHtml(t.status)}</td></tr>`
          )
          .join("")}</tbody></table>`
      : "<p class='modal-footnote'>No payment transactions yet.</p>";

    const led = w.ledger || [];
    els.walletLedger.innerHTML = led.length
      ? `<table class="mini-table"><thead><tr><th>Date</th><th>Type</th><th>Delta</th><th>Balance</th></tr></thead><tbody>${led
          .map(
            (e) =>
              `<tr><td>${escapeHtml(e.created_at.slice(0, 10))}</td><td>${escapeHtml(e.entry_type)}</td><td>${e.delta > 0 ? "+" : ""}${e.delta}</td><td>${e.balance_after}</td></tr>`
          )
          .join("")}</tbody></table>`
      : "<p class='modal-footnote'>No ledger entries yet.</p>";
  }

  function closeMobileSidebar() {
    els.sidebar.classList.remove("open");
    els.backdrop.classList.add("hidden");
  }

  // --- Free-Plan Browser Local Storage (IndexedDB + localStorage) ---
  const LOCAL_DB_NAME = "laserai_free_uploads_db";
  const LOCAL_STORE_NAME = "uploads";
  const MAX_LOCAL_FILE_BYTES = 10 * 1024 * 1024;
  const TEXT_EXTS = new Set(["txt", "md", "py", "js", "ts", "json", "csv", "html", "css", "sql", "yaml", "yml", "xml", "log"]);
  let localAttachments = [];

  function openLocalUploadDB() {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) return reject(new Error("IndexedDB unavailable"));
      const req = window.indexedDB.open(LOCAL_DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(LOCAL_STORE_NAME)) {
          db.createObjectStore(LOCAL_STORE_NAME, { keyPath: "id" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function saveFileToBrowserStorage(file) {
    if (file.size > MAX_LOCAL_FILE_BYTES) {
      throw new Error(`File '${file.name}' exceeds 10 MB browser storage limit.`);
    }
    const id = `loc_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const ext = (file.name.split(".").pop() || "").toLowerCase();
    let textExcerpt = "";
    if (TEXT_EXTS.has(ext) || (file.type || "").startsWith("text/")) {
      textExcerpt = (await file.text()).slice(0, 4000);
    }
    const record = {
      id, name: file.name, type: file.type || "application/octet-stream",
      size: file.size, textExcerpt, storage: "browser_local",
      savedAt: new Date().toISOString(), blob: file,
    };
    try {
      const db = await openLocalUploadDB();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(LOCAL_STORE_NAME, "readwrite");
        tx.objectStore(LOCAL_STORE_NAME).put(record);
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (_) {}
    localAttachments.push({ id, name: record.name, size: record.size, textExcerpt, storage: "browser_local" });
    try {
      localStorage.setItem("laserai_local_uploads_meta", JSON.stringify(localAttachments));
    } catch (_) {}
    renderAttachmentsTray();
  }

  async function removeLocalAttachment(id) {
    localAttachments = localAttachments.filter((a) => a.id !== id);
    try {
      localStorage.setItem("laserai_local_uploads_meta", JSON.stringify(localAttachments));
      const db = await openLocalUploadDB();
      const tx = db.transaction(LOCAL_STORE_NAME, "readwrite");
      tx.objectStore(LOCAL_STORE_NAME).delete(id);
    } catch (_) {}
    renderAttachmentsTray();
  }

  function renderAttachmentsTray() {
    const tray = document.getElementById("attachments-tray");
    if (!tray) return;
    if (!localAttachments.length) {
      tray.classList.add("hidden");
      tray.innerHTML = "";
      return;
    }
    tray.classList.remove("hidden");
    tray.innerHTML = "";
    for (const a of localAttachments) {
      const kb = Math.max(1, Math.round((a.size || 0) / 1024));
      const chip = document.createElement("div");
      chip.className = "attach-chip";
      chip.innerHTML = `<span>${escapeHtml(a.name)} (${kb} KB)</span><span class="attach-badge">Local</span>`;
      const rm = document.createElement("button");
      rm.type = "button";
      rm.title = "Remove";
      rm.textContent = "×";
      rm.addEventListener("click", () => removeLocalAttachment(a.id));
      chip.appendChild(rm);
      tray.appendChild(chip);
    }
  }

  try {
    const saved = JSON.parse(localStorage.getItem("laserai_local_uploads_meta") || "[]");
    if (Array.isArray(saved)) {
      localAttachments = saved;
      renderAttachmentsTray();
    }
  } catch (_) {}

  const attachBtn = document.getElementById("attach-file-btn");
  const fileInput = document.getElementById("file-upload-input");
  if (attachBtn && fileInput) {
    attachBtn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", async () => {
      showError("");
      for (const file of Array.from(fileInput.files || [])) {
        try {
          await saveFileToBrowserStorage(file);
        } catch (err) {
          showError(err.message || "Could not store file in browser storage.");
        }
      }
      fileInput.value = "";
    });
  }

  // Auto-grow textarea
  els.messageInput.addEventListener("input", () => {
    els.messageInput.style.height = "auto";
    els.messageInput.style.height = Math.min(els.messageInput.scrollHeight, 180) + "px";
  });

  // Event bindings
  els.menuBtn?.addEventListener("click", () => {
    els.sidebar.classList.add("open");
    els.backdrop.classList.remove("hidden");
  });
  els.closeSidebarBtn?.addEventListener("click", closeMobileSidebar);
  els.backdrop?.addEventListener("click", closeMobileSidebar);

  els.newChatBtn.addEventListener("click", () => {
    state.activeConversationId = null;
    state.messages = [];
    els.activeTitle.textContent = "Ergo";
    showError("");
    renderConversations();
    renderMessages();
    closeMobileSidebar();
    els.messageInput.focus();
  });

  els.chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    let val = els.messageInput.value;
    if (localAttachments.length) {
      const notes = localAttachments
        .map((a) =>
          a.textExcerpt
            ? `[Attached file: ${a.name}]\n${a.textExcerpt}`
            : `[Attached file: ${a.name} (${Math.max(1, Math.round(a.size / 1024))} KB)]`
        )
        .join("\n\n");
      val = `${val}\n\n${notes}`;
    }
    els.messageInput.value = "";
    els.messageInput.style.height = "auto";
    sendPrompt(val, false);
  });

  els.messageInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      els.chatForm.requestSubmit();
    }
  });

  document.querySelectorAll(".suggestion-chip").forEach((chip) => {
    chip.addEventListener("click", () => sendPrompt(chip.dataset.prompt || "", false));
  });

  els.topbarUpgradeBtn?.addEventListener("click", () => openUpgradeModal());
  els.openWalletBtn?.addEventListener("click", openWalletModal);

  els.countrySelect?.addEventListener("change", async () => {
    state.countryCode = els.countrySelect.value;
    await apiFetch("/api/v1/guest/country", {
      method: "POST",
      body: JSON.stringify({ country_code: state.countryCode }),
    });
    await loadPlans(state.countryCode);
  });

  document.querySelectorAll(".modal-close").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.close);
      if (target) target.classList.add("hidden");
    });
  });

  els.themeToggleBtn.addEventListener("click", () => {
    const root = document.documentElement;
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    localStorage.setItem("laserai_theme", next);
  });

  const savedTheme = localStorage.getItem("laserai_theme");
  if (savedTheme === "dark" || savedTheme === "light") {
    document.documentElement.setAttribute("data-theme", savedTheme);
  }

  refreshMeAndConversations();
})();
